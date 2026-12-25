import hashlib
import re
import secrets
import datetime
from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, ConfigDict, field_validator
from typing import List, Optional
import time as _time
from collections import defaultdict
import logging

from app import audit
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


_USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+$")


def _check_username(value: str) -> str:
    value = value.strip()
    if not _USERNAME.match(value):
        raise ValueError("Use only letters, numbers, dots, hyphens and underscores in the username")
    return value


def _check_email(value: Optional[str]) -> Optional[str]:
    """None is "do not change", an empty text is "no address"."""
    if value is None:
        return None
    value = value.strip().lower()
    if value and not _EMAIL.match(value):
        raise ValueError("The email address is not valid")
    return value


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

_MAX_TRACKED_KEYS = 10_000


def _prune_store(store: dict[str, list[float]], window: float, now: float) -> None:
    stale = [k for k, ts in store.items() if not ts or now - ts[-1] >= window]
    for k in stale:
        store.pop(k, None)
    if len(store) > _MAX_TRACKED_KEYS:
        excess = len(store) - _MAX_TRACKED_KEYS
        for k in list(store)[:excess]:
            store.pop(k, None)


def _check_rate_limit(ip: str):
    now = _time.monotonic()
    if len(_login_attempts) >= _MAX_TRACKED_KEYS:
        _prune_store(_login_attempts, _LOGIN_WINDOW, now)
    attempts = [t for t in _login_attempts.get(ip, ()) if now - t < _LOGIN_WINDOW]
    if attempts:
        _login_attempts[ip] = attempts
    else:
        _login_attempts.pop(ip, None)
    if len(attempts) >= _LOGIN_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts, please try again later",
        )

def _record_failed_attempt(ip: str):
    now = _time.monotonic()
    if len(_login_attempts) >= _MAX_TRACKED_KEYS:
        _prune_store(_login_attempts, _LOGIN_WINDOW, now)
    _login_attempts.setdefault(ip, []).append(now)

def _clear_rate_limit(ip: str):
    _login_attempts.pop(ip, None)

def _user_key(username: str) -> str:
    return (username or "").strip().lower()

def _check_user_limit(username: str):
    now = _time.monotonic()
    if len(_user_failures) >= _MAX_TRACKED_KEYS:
        _prune_store(_user_failures, _USER_WINDOW, now)
    key = _user_key(username)
    attempts = [t for t in _user_failures.get(key, ()) if now - t < _USER_WINDOW]
    if attempts:
        _user_failures[key] = attempts
    else:
        _user_failures.pop(key, None)
    if len(attempts) >= _USER_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts, please try again later",
        )

def _record_user_failure(username: str):
    now = _time.monotonic()
    if len(_user_failures) >= _MAX_TRACKED_KEYS:
        _prune_store(_user_failures, _USER_WINDOW, now)
    _user_failures.setdefault(_user_key(username), []).append(now)

def _check_forgot_rate_limit(ip: str):
    now = _time.monotonic()
    if len(_forgot_attempts) >= _MAX_TRACKED_KEYS:
        _prune_store(_forgot_attempts, _FORGOT_WINDOW, now)
    attempts = [t for t in _forgot_attempts.get(ip, ()) if now - t < _FORGOT_WINDOW]
    if len(attempts) >= _FORGOT_MAX:
        _forgot_attempts[ip] = attempts
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset requests. Please try again later.",
        )
    attempts.append(now)
    _forgot_attempts[ip] = attempts

class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    email: Optional[str] = Field(None, max_length=255)
    password: str = Field(..., min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)
    role: str = Field("viewer", pattern="^(admin|editor|viewer)$")

    _username_rules = field_validator("username")(_check_username)
    _email_rules = field_validator("email")(_check_email)
    _password_rules = field_validator("password")(_check_password_rules)

class UserUpdate(BaseModel):
    email: Optional[str] = Field(None, max_length=255)
    password: Optional[str] = Field(None, min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)
    #: Needed for each change: an open screen must not be enough to take over an account.
    current_password: Optional[str] = Field(None, max_length=PASSWORD_MAX)

    _email_rules = field_validator("email")(_check_email)
    _password_rules = field_validator("password")(_check_password_rules)

class UserChange(BaseModel):
    """What an administrator can change. Only the fields that are sent change."""
    email: Optional[str] = Field(None, max_length=255)
    role: Optional[str] = Field(None, pattern="^(admin|editor|viewer)$")
    is_active: Optional[bool] = None
    password: Optional[str] = Field(None, min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)

    _email_rules = field_validator("email")(_check_email)
    _password_rules = field_validator("password")(_check_password_rules)

class UserResponse(BaseModel):
    id: int
    username: str
    email: Optional[str] = None
    role: str
    is_active: bool
    password_temporary: Optional[bool] = False
    last_login_at: Optional[datetime.datetime] = None
    created_at: Optional[datetime.datetime] = None

    model_config = ConfigDict(from_attributes=True)

class AccountUpdateResponse(UserResponse):
    # Set after a password change: it replaces the token this session was using.
    access_token: Optional[str] = None

class Token(BaseModel):
    access_token: str
    token_type: str
    role: str
    #: The person must choose a password before Snoomp shows anything.
    password_temporary: bool = False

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
        # A name that does not exist is not recorded: people sometimes type their password there.
        _log_sign_in(db, "sign-in failed", user.username if user else "unknown user", client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        _log_sign_in(db, "sign-in refused", user.username, client_ip)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user"
        )
        
    _clear_rate_limit(client_ip)
    _user_failures.pop(_user_key(form_data.username), None)

    access_token = create_access_token(data=token_claims(user))
    user.last_login_at = datetime.datetime.utcnow()
    _log_sign_in(db, "signed in", user.username, client_ip)
    return {"access_token": access_token, "token_type": "bearer", "role": user.role, "password_temporary": bool(user.password_temporary)}

def _log_sign_in(db: Session, action: str, username: str, ip: str) -> None:
    audit.set_actor(db, username, ip)
    audit.record(db, action, "Session", username)
    db.commit()

@router.post("/register", response_model=UserResponse, dependencies=[Depends(require_admin)])
def register_user(user_in: UserCreate, db: Session = Depends(get_db)):
    """The administrator gives the password to the person, who must replace it at the first sign-in."""
    if db.query(User.id).filter(func.lower(User.username) == user_in.username.lower()).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Another user has this username.")
    clean_email = user_in.email or None
    _check_email_is_free(db, clean_email, None)

    hashed_password = get_password_hash(user_in.password)
    user = User(
        username=user_in.username,
        email=clean_email,
        hashed_password=hashed_password,
        role=user_in.role,
        password_temporary=True,
        # Not 0: a token of a deleted user with the same name must not work again.
        token_version=int(_time.time()),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user

def _check_email_is_free(db: Session, email: Optional[str], own_id: Optional[int]) -> None:
    if email and db.query(User).filter(User.email == email, User.id != (own_id or 0)).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Another user has this email address.")

@router.get("/me", response_model=UserResponse)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user

@router.put("/me", response_model=AccountUpdateResponse)
def update_current_user(user_in: UserUpdate, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _check_user_limit(current_user.username)
    if not verify_password(user_in.current_password or "", current_user.hashed_password):
        _record_user_failure(current_user.username)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The current password is not correct.")

    if user_in.email is not None:
        clean_email = user_in.email or None
        _check_email_is_free(db, clean_email, current_user.id)
        current_user.email = clean_email

    if user_in.password:
        if user_in.password == user_in.current_password:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The new password must be different.")
        set_password(current_user, user_in.password)
        current_user.password_temporary = False

    db.commit()
    db.refresh(current_user)
    _user_failures.pop(_user_key(current_user.username), None)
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
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The reset link is not valid. Request a new link.")

    user = db.query(User).filter(User.reset_token == _token_hash(clean_token)).first()
    if not user or not user.is_active or not user.reset_token_expires or user.reset_token_expires < datetime.datetime.utcnow():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is not valid. Request a new link."
        )
    return {"valid": True, "username": user.username}

@router.post("/reset-password")
def reset_password(request: Request, body: ResetPasswordRequest, db: Session = Depends(get_db)):
    client_ip = _get_client_ip(request)
    _check_rate_limit(client_ip)

    clean_token = body.token.strip()
    user = db.query(User).filter(User.reset_token == _token_hash(clean_token)).first()
    if not user or not user.is_active or not user.reset_token_expires or user.reset_token_expires < datetime.datetime.utcnow():
        _record_failed_attempt(client_ip)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is not valid. Request a new link."
        )

    audit.set_actor(db, user.username, client_ip)
    set_password(user, body.new_password)
    user.password_temporary = False
    user.reset_token = None
    user.reset_token_expires = None
    db.commit()

    _clear_rate_limit(client_ip)
    _user_failures.pop(_user_key(user.username), None)
    return {"message": "Password updated successfully. Sign in with your new password."}

@router.get("/users", response_model=List[UserResponse], dependencies=[Depends(require_admin)])
def list_users(db: Session = Depends(get_db)):
    return db.query(User).order_by(func.lower(User.username)).all()

def _other_user(db: Session, user_id: int, current_user: User) -> User:
    """The user to change. An administrator cannot lock themselves out, so one administrator always stays."""
    if current_user.id == user_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot change your own access. Another administrator can.")
    # Locked: two administrators could remove each other at the same moment.
    admins = db.query(User).filter(User.role == "admin", User.is_active.is_(True)).order_by(User.id).with_for_update().populate_existing().all()
    if current_user.id not in {a.id for a in admins}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are no longer an administrator.")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This user does not exist.")
    return user

@router.put("/users/{user_id}", response_model=UserResponse)
def change_user(user_id: int, body: UserChange, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    user = _other_user(db, user_id, current_user)
    if body.email is not None:
        _check_email_is_free(db, body.email or None, user.id)
        user.email = body.email or None
    if body.password:
        set_password(user, body.password)
        user.password_temporary = True
        # An administrator helps someone who is locked out.
        _user_failures.pop(_user_key(user.username), None)
    if (body.role or user.role) != user.role or (body.is_active is not None and body.is_active != user.is_active):
        # Open sessions end, because pages keep the role they signed in with.
        user.token_version = (user.token_version or 0) + 1
        user.role = body.role or user.role
        user.is_active = user.is_active if body.is_active is None else body.is_active
    if not user.is_active or body.password:
        user.reset_token = user.reset_token_expires = None
    db.commit()
    db.refresh(user)
    logger.info("User '%s' changed by %s", user.username, current_user.username)
    return user

@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    user = _other_user(db, user_id, current_user)
    db.delete(user)
    db.commit()
    logger.info("User %s deleted by %s", user_id, current_user.username)
