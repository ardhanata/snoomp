import hashlib
import os
import secrets
import datetime
from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, ConfigDict, field_validator
from typing import List, Optional
import time as _time
from collections import defaultdict
import logging

from app.database import get_db
from app.models.user import User
from app.auth.security import (
    get_password_hash,
    verify_password,
    create_access_token,
    set_password,
    token_claims,
    get_current_user,
    require_admin
)
from app.services import links
from app.services.email_service import send_password_reset_email
from app.net import client_ip as _client_ip

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])

# Rate limit failed attempts per IP (max 5 per 5 minutes)
_LOGIN_WINDOW = 5 * 60  # 5 minutes
_LOGIN_MAX = 5
_login_attempts: dict[str, list[float]] = defaultdict(list)

# Failed logins per username across all addresses (max 10 per 15 minutes): stops password
# guessing spread over many addresses. Successful logins do not count.
_USER_WINDOW = 15 * 60
_USER_MAX = 10
_user_failures: dict[str, list[float]] = defaultdict(list)

# Compared against when the username does not exist, so the reply takes as long as a real check
# and response time does not reveal which usernames exist.
_DUMMY_HASH = get_password_hash(secrets.token_urlsafe(16))

PASSWORD_MIN = 8
PASSWORD_MAX = 128


def _check_password_rules(value: Optional[str]) -> Optional[str]:
    if value is None:
        return value
    if not any(c.isalpha() for c in value) or not any(c.isdigit() for c in value):
        raise ValueError("Password must contain at least one letter and one number")
    if len(value.encode("utf-8")) > 72:
        raise ValueError("Password is too long")
    return value

# Rate limit password reset requests per IP to prevent spam (max 5 per 15 minutes)
_FORGOT_WINDOW = 15 * 60
_FORGOT_MAX = 5
_forgot_attempts: dict[str, list[float]] = defaultdict(list)

def _get_client_ip(request: Request) -> str:
    # Forwarding headers only count when they come from a trusted proxy (see app/net.py).
    return _client_ip(request)

def _check_rate_limit(ip: str):
    now = _time.monotonic()
    attempts = _login_attempts[ip]
    _login_attempts[ip] = [t for t in attempts if now - t < _LOGIN_WINDOW]
    if len(_login_attempts[ip]) >= _LOGIN_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts, please try again later",
        )

def _record_failed_attempt(ip: str):
    now = _time.monotonic()
    _login_attempts[ip].append(now)

def _clear_rate_limit(ip: str):
    _login_attempts.pop(ip, None)

def _user_key(username: str) -> str:
    return (username or "").strip().lower()

def _check_user_limit(username: str):
    now = _time.monotonic()
    key = _user_key(username)
    _user_failures[key] = [t for t in _user_failures[key] if now - t < _USER_WINDOW]
    if len(_user_failures[key]) >= _USER_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts, please try again later",
        )

def _record_user_failure(username: str):
    _user_failures[_user_key(username)].append(_time.monotonic())

def _check_forgot_rate_limit(ip: str):
    now = _time.monotonic()
    attempts = _forgot_attempts[ip]
    _forgot_attempts[ip] = [t for t in attempts if now - t < _FORGOT_WINDOW]
    if len(_forgot_attempts[ip]) >= _FORGOT_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset requests. Please try again later.",
        )
    _forgot_attempts[ip].append(now)

class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    email: Optional[str] = Field(None, max_length=255)
    password: str = Field(..., min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)
    role: str = Field("viewer", pattern="^(admin|editor|viewer)$")

    _password_rules = field_validator("password")(_check_password_rules)

class UserUpdate(BaseModel):
    email: Optional[str] = Field(None, max_length=255)
    password: Optional[str] = Field(None, min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)

    _password_rules = field_validator("password")(_check_password_rules)

class UserResponse(BaseModel):
    id: int
    username: str
    email: Optional[str] = None
    role: str
    is_active: bool

    model_config = ConfigDict(from_attributes=True)

class AccountUpdateResponse(UserResponse):
    # Set after a password change: it replaces the token this session was using.
    access_token: Optional[str] = None

class Token(BaseModel):
    access_token: str
    token_type: str
    role: str

class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(..., min_length=1, max_length=255)

class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=10)
    new_password: str = Field(..., min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)

    _password_rules = field_validator("new_password")(_check_password_rules)

@router.post("/login", response_model=Token)
def login(request: Request, form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    client_ip = _get_client_ip(request)
    _check_rate_limit(client_ip)
    _check_user_limit(form_data.username)

    user = db.query(User).filter(User.username == form_data.username).first()
    password_ok = verify_password(form_data.password, user.hashed_password if user else _DUMMY_HASH)
    if not user or not password_ok:
        _record_failed_attempt(client_ip)
        _record_user_failure(form_data.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user"
        )
        
    _clear_rate_limit(client_ip)
    _user_failures.pop(_user_key(form_data.username), None)

    access_token = create_access_token(data=token_claims(user))
    return {"access_token": access_token, "token_type": "bearer", "role": user.role}

@router.post("/register", response_model=UserResponse, dependencies=[Depends(require_admin)])
def register_user(user_in: UserCreate, db: Session = Depends(get_db)):
    existing = db.query(User).filter(User.username == user_in.username).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already registered"
        )
        
    clean_email = user_in.email.strip().lower() if user_in.email else None
    if clean_email:
        existing_email = db.query(User).filter(User.email == clean_email).first()
        if existing_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered to another account"
            )

    hashed_password = get_password_hash(user_in.password)
    user = User(
        username=user_in.username,
        email=clean_email,
        hashed_password=hashed_password,
        role=user_in.role
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user

@router.get("/me", response_model=UserResponse)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user

@router.put("/me", response_model=AccountUpdateResponse)
def update_current_user(user_in: UserUpdate, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user_in.email is not None:
        clean_email = user_in.email.strip().lower() or None
        if clean_email:
            existing = db.query(User).filter(User.email == clean_email, User.id != current_user.id).first()
            if existing:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Email already in use by another account"
                )
        current_user.email = clean_email

    if user_in.password:
        set_password(current_user, user_in.password)

    db.commit()
    db.refresh(current_user)
    result = AccountUpdateResponse.model_validate(current_user)
    if user_in.password:
        result.access_token = create_access_token(data=token_claims(current_user))
    return result

@router.post("/forgot-password")
def forgot_password(request: Request, body: ForgotPasswordRequest, db: Session = Depends(get_db)):
    client_ip = _get_client_ip(request)
    _check_forgot_rate_limit(client_ip)

    identifier = body.identifier.strip()
    user = db.query(User).filter(
        (User.username == identifier) | (User.email == identifier.lower())
    ).first()

    # Constant generic message to prevent account and email enumeration
    generic_msg = (
        "If an account matches what you entered, a reset link is on its way. "
        "Open it on this device to choose a new password."
    )

    if not user or not user.is_active or not user.email:
        return {"message": generic_msg}

    # The link must never be built from request headers: whoever sends the request controls them.
    app_url = links.base_url()
    if not app_url:
        logger.error("Password reset requested but Snoomp has no address (Preferences, Defaults, or APP_URL); no email sent")
        return {"message": generic_msg}

    token = secrets.token_urlsafe(32)
    user.reset_token = _token_hash(token)
    user.reset_token_expires = datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    db.commit()

    reset_url = f"{app_url}/reset-password?token={token}"
    if not send_password_reset_email(user.email, reset_url):
        logger.warning("Password reset email for user '%s' was not sent", user.username)

    return {"message": generic_msg}


def _token_hash(token: str) -> str:
    """The database holds only this, so a dump has no link that still works. The token is random: no salt."""
    return hashlib.sha256(token.encode()).hexdigest()


@router.get("/verify-reset-token")
def verify_reset_token(token: str, db: Session = Depends(get_db)):
    clean_token = token.strip()
    if not clean_token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The reset link is invalid or has already been used. Request a new one to continue.")

    user = db.query(User).filter(User.reset_token == _token_hash(clean_token)).first()
    if not user or not user.reset_token_expires or user.reset_token_expires < datetime.datetime.utcnow():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is invalid or has already been used. Request a new one to continue."
        )
    return {"valid": True, "username": user.username}

@router.post("/reset-password")
def reset_password(request: Request, body: ResetPasswordRequest, db: Session = Depends(get_db)):
    client_ip = _get_client_ip(request)
    _check_rate_limit(client_ip)

    clean_token = body.token.strip()
    user = db.query(User).filter(User.reset_token == _token_hash(clean_token)).first()
    if not user or not user.reset_token_expires or user.reset_token_expires < datetime.datetime.utcnow():
        _record_failed_attempt(client_ip)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is invalid or has already been used. Request a new one to continue."
        )

    set_password(user, body.new_password)
    user.reset_token = None
    user.reset_token_expires = None
    db.commit()

    _clear_rate_limit(client_ip)
    return {"message": "Password updated successfully. Sign in with your new password."}

@router.get("/users", response_model=List[UserResponse], dependencies=[Depends(require_admin)])
def list_users(db: Session = Depends(get_db)):
    return db.query(User).all()

@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_admin)])
def delete_user(user_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    if current_user.id == user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete your own account"
        )
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    db.delete(user)
    db.commit()
