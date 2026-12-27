import hashlib
import re
import secrets
import threading
import datetime
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, ConfigDict, field_validator
from typing import List, Optional
import time as _time
from collections import defaultdict
import logging

from app import audit, websockets
from app.database import get_db
from app.models.user import User
from app.auth.security import (
    get_password_hash,
    verify_password,
    create_access_token,
    revoke_sessions,
    set_password,
    token_claims,
    get_current_user,
    require_admin
)
from app.services import links
from app.services.email_service import send_password_reset_email
from app.net import client_ip as _client_ip, rate_limit_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])

_rate_limit_lock = threading.Lock()
_LOGIN_WINDOW = 5 * 60
_LOGIN_MAX = 5
_login_attempts: dict[str, list] = defaultdict(list)

# Cross-IP per-username cap slows distributed guessing; known-good IPs bypass it.
_USER_WINDOW = 15 * 60
_USER_MAX = 10
_user_failures: dict[str, list[float]] = defaultdict(list)

_KNOWN_GOOD_TTL = 30 * 24 * 60 * 60
_known_good_ips: dict[str, dict[str, float]] = defaultdict(dict)

# Dummy hash keeps unknown-username response time similar to a real bcrypt check.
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

_FORGOT_WINDOW = 15 * 60
_FORGOT_MAX = 5
_FORGOT_USER_MAX = 3
_forgot_attempts: dict[str, list[float]] = defaultdict(list)
_forgot_user_attempts: dict[str, list[float]] = defaultdict(list)

def _get_client_ip(request: Request) -> str:
    # Forwarding headers only count when sent by a trusted proxy (see app/net.py).
    return _client_ip(request)

_MAX_TRACKED_KEYS = 10_000


def _entry_ts(entry) -> float:
    return entry[0] if isinstance(entry, tuple) else entry


def _entry_user(entry) -> Optional[str]:
    return entry[1] if isinstance(entry, tuple) else None


def _prune_store(store: dict[str, list], window: float, now: float) -> None:
    stale = [k for k, ts in store.items() if not ts or now - _entry_ts(ts[-1]) >= window]
    for k in stale:
        store.pop(k, None)
    if len(store) > _MAX_TRACKED_KEYS:
        excess = len(store) - _MAX_TRACKED_KEYS
        for k in list(store)[:excess]:
            store.pop(k, None)


def _is_known_good(user_key: str, rl_key: str, now: float) -> bool:
    seen = _known_good_ips.get(user_key)
    if not seen:
        return False
    ts = seen.get(rl_key)
    if ts is None:
        return False
    if now - ts >= _KNOWN_GOOD_TTL:
        seen.pop(rl_key, None)
        if not seen:
            _known_good_ips.pop(user_key, None)
        return False
    return True


def _record_known_good(user_key: str, rl_key: str, now: float) -> None:
    seen = _known_good_ips.setdefault(user_key, {})
    seen[rl_key] = now
    if len(seen) > 100:
        oldest = min(seen, key=seen.get)
        seen.pop(oldest, None)
    if len(_known_good_ips) > _MAX_TRACKED_KEYS:
        for k in list(_known_good_ips)[:len(_known_good_ips) - _MAX_TRACKED_KEYS]:
            _known_good_ips.pop(k, None)


def _check_rate_limit(rl_key: str):
    now = _time.monotonic()
    with _rate_limit_lock:
        if len(_login_attempts) >= _MAX_TRACKED_KEYS:
            _prune_store(_login_attempts, _LOGIN_WINDOW, now)
        attempts = [e for e in _login_attempts.get(rl_key, ()) if now - _entry_ts(e) < _LOGIN_WINDOW]
        if attempts:
            _login_attempts[rl_key] = attempts
        else:
            _login_attempts.pop(rl_key, None)
        if len(attempts) >= _LOGIN_MAX:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts, please try again later",
            )


def _record_failed_attempt(rl_key: str, username: Optional[str] = None):
    now = _time.monotonic()
    entry = (now, _user_key(username)) if username is not None else now
    with _rate_limit_lock:
        if len(_login_attempts) >= _MAX_TRACKED_KEYS:
            _prune_store(_login_attempts, _LOGIN_WINDOW, now)
        _login_attempts.setdefault(rl_key, []).append(entry)


def _clear_rate_limit(rl_key: str):
    with _rate_limit_lock:
        _login_attempts.pop(rl_key, None)


def _user_key(username: str) -> str:
    return (username or "").strip().lower()


def _check_user_limit(username: str):
    now = _time.monotonic()
    key = _user_key(username)
    with _rate_limit_lock:
        if len(_user_failures) >= _MAX_TRACKED_KEYS:
            _prune_store(_user_failures, _USER_WINDOW, now)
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
    key = _user_key(username)
    with _rate_limit_lock:
        if len(_user_failures) >= _MAX_TRACKED_KEYS:
            _prune_store(_user_failures, _USER_WINDOW, now)
        _user_failures.setdefault(key, []).append(now)


def _reserve_user_attempt(username: str) -> tuple[float, str]:
    now = _time.monotonic()
    key = _user_key(username)
    with _rate_limit_lock:
        if len(_user_failures) >= _MAX_TRACKED_KEYS:
            _prune_store(_user_failures, _USER_WINDOW, now)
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
        _user_failures.setdefault(key, []).append(now)
        return now, key


def _release_reserved_attempt(rl_key: Optional[str], user_key: str, reserved_at: float) -> None:
    with _rate_limit_lock:
        if rl_key is not None:
            entries = _login_attempts.get(rl_key)
            if entries:
                for i, entry in enumerate(entries):
                    if _entry_ts(entry) == reserved_at and _entry_user(entry) == user_key:
                        entries.pop(i)
                        break
                if not entries:
                    _login_attempts.pop(rl_key, None)
        user_entries = _user_failures.get(user_key)
        if user_entries:
            try:
                user_entries.remove(reserved_at)
            except ValueError:
                pass
            if not user_entries:
                _user_failures.pop(user_key, None)


def _reserve_login_attempt(rl_key: str, username: str) -> tuple[float, str]:
    now = _time.monotonic()
    user_key = _user_key(username)
    with _rate_limit_lock:
        if len(_login_attempts) >= _MAX_TRACKED_KEYS:
            _prune_store(_login_attempts, _LOGIN_WINDOW, now)
        ip_attempts = [e for e in _login_attempts.get(rl_key, ()) if now - _entry_ts(e) < _LOGIN_WINDOW]
        if ip_attempts:
            _login_attempts[rl_key] = ip_attempts
        else:
            _login_attempts.pop(rl_key, None)
        if len(ip_attempts) >= _LOGIN_MAX:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts, please try again later",
            )

        if len(_user_failures) >= _MAX_TRACKED_KEYS:
            _prune_store(_user_failures, _USER_WINDOW, now)
        user_attempts = [t for t in _user_failures.get(user_key, ()) if now - t < _USER_WINDOW]
        if user_attempts:
            _user_failures[user_key] = user_attempts
        else:
            _user_failures.pop(user_key, None)
        # Skip cross-IP username lockout for IPs that recently authenticated as this user.
        if not _is_known_good(user_key, rl_key, now) and len(user_attempts) >= _USER_MAX:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts, please try again later",
            )

        # Reserve before bcrypt runs so concurrent attempts cannot bypass the cap.
        _login_attempts.setdefault(rl_key, []).append((now, user_key))
        _user_failures.setdefault(user_key, []).append(now)
        return now, user_key


def _check_forgot_rate_limit(rl_key: str):
    now = _time.monotonic()
    with _rate_limit_lock:
        if len(_forgot_attempts) >= _MAX_TRACKED_KEYS:
            _prune_store(_forgot_attempts, _FORGOT_WINDOW, now)
        attempts = [t for t in _forgot_attempts.get(rl_key, ()) if now - t < _FORGOT_WINDOW]
        if len(attempts) >= _FORGOT_MAX:
            _forgot_attempts[rl_key] = attempts
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many password reset requests. Please try again later.",
            )
        attempts.append(now)
        _forgot_attempts[rl_key] = attempts


def _allow_forgot_identifier(identifier_key: str) -> bool:
    now = _time.monotonic()
    with _rate_limit_lock:
        if len(_forgot_user_attempts) >= _MAX_TRACKED_KEYS:
            _prune_store(_forgot_user_attempts, _FORGOT_WINDOW, now)
        attempts = [t for t in _forgot_user_attempts.get(identifier_key, ()) if now - t < _FORGOT_WINDOW]
        if len(attempts) >= _FORGOT_USER_MAX:
            _forgot_user_attempts[identifier_key] = attempts
            return False
        attempts.append(now)
        _forgot_user_attempts[identifier_key] = attempts
        return True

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
    rl_key = rate_limit_key(client_ip)
    reserved_at, user_key = _reserve_login_attempt(rl_key, form_data.username)

    user = db.query(User).filter(User.username == form_data.username).first()
    password_ok = verify_password(form_data.password, user.hashed_password if user else _DUMMY_HASH)
    if not user or not password_ok:
        # Unknown usernames are omitted from audit logs in case a password was typed there.
        _log_sign_in(db, "sign-in failed", user.username if user else "unknown user", client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        _release_reserved_attempt(rl_key, user_key, reserved_at)
        _log_sign_in(db, "sign-in refused", user.username, client_ip)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user"
        )

    with _rate_limit_lock:
        _record_known_good(user_key, rl_key, reserved_at)
        # Clear only this user's failures so other accounts attacked from the same IP stay counted.
        kept = [e for e in _login_attempts.get(rl_key, ()) if _entry_user(e) != user_key]
        if kept:
            _login_attempts[rl_key] = kept
        else:
            _login_attempts.pop(rl_key, None)
        _user_failures.pop(user_key, None)

    access_token = create_access_token(data=token_claims(user))
    user.last_login_at = datetime.datetime.utcnow()
    _log_sign_in(db, "signed in", user.username, client_ip)
    return {"access_token": access_token, "token_type": "bearer", "role": user.role, "password_temporary": bool(user.password_temporary)}

@router.post("/logout")
def logout(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    revoke_sessions(current_user)
    audit.record(db, "signed out", "Session", current_user.username)
    db.commit()
    try:
        websockets.revoke_user_sessions(current_user.username)
    except Exception:
        logger.debug("Could not revoke WebSocket sessions for '%s'", current_user.username)
    return {"message": "Signed out"}

@router.post("/ws-ticket")
def create_ws_ticket(current_user: User = Depends(get_current_user)):
    ticket = websockets.issue_ticket(current_user.username, current_user.token_version or 0)
    return {"ticket": ticket, "expires_in": 60}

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
        # Millisecond timestamp avoids collisions and invalidates tokens of deleted same-name users.
        token_version=int(_time.time() * 1000),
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
    reserved_at, user_key = _reserve_user_attempt(current_user.username)
    if not verify_password(user_in.current_password or "", current_user.hashed_password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The current password is not correct.")
    _release_reserved_attempt(None, user_key, reserved_at)

    if user_in.email is not None:
        clean_email = user_in.email or None
        _check_email_is_free(db, clean_email, current_user.id)
        if clean_email != current_user.email:
            current_user.email = clean_email
            current_user.reset_token = None
            current_user.reset_token_expires = None

    if user_in.password:
        if user_in.password == user_in.current_password:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The new password must be different.")
        set_password(current_user, user_in.password)
        current_user.password_temporary = False
        current_user.reset_token = None
        current_user.reset_token_expires = None

    db.commit()
    db.refresh(current_user)
    with _rate_limit_lock:
        _user_failures.pop(user_key, None)
    result = AccountUpdateResponse.model_validate(current_user)
    if user_in.password:
        result.access_token = create_access_token(data=token_claims(current_user))
    return result

def _send_reset_email_task(email: str, reset_url: str, username: str) -> None:
    if not send_password_reset_email(email, reset_url):
        logger.warning("Password reset email for user '%s' was not sent", username)

@router.post("/forgot-password")
def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    rl_key = rate_limit_key(_get_client_ip(request))
    _check_forgot_rate_limit(rl_key)

    # Constant generic message prevents account and email enumeration.
    generic_msg = (
        "If an account matches what you entered, a reset link is on its way. "
        "Open it on this device to choose a new password."
    )

    identifier = body.identifier.strip()
    identifier_key = identifier.lower()
    if not _allow_forgot_identifier(identifier_key):
        return {"message": generic_msg}

    user = db.query(User).filter(
        (User.username == identifier) | (User.email == identifier_key)
    ).first()

    if not user or not user.is_active or not user.email:
        return {"message": generic_msg}

    if user.email.lower() != identifier_key and not _allow_forgot_identifier(user.email.lower()):
        return {"message": generic_msg}

    # Never derive reset links from request headers controlled by the caller.
    app_url = links.base_url()
    if not app_url:
        logger.error("Password reset requested but Snoomp has no address (Preferences, Defaults, or APP_URL); no email sent")
        return {"message": generic_msg}

    token = secrets.token_urlsafe(32)
    user.reset_token = _token_hash(token)
    user.reset_token_expires = datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    db.commit()

    reset_url = f"{app_url}/reset-password?token={token}"
    # Defer SMTP delivery so response timing does not distinguish existing accounts.
    background_tasks.add_task(_send_reset_email_task, user.email, reset_url, user.username)

    return {"message": generic_msg}


def _token_hash(token: str) -> str:
    """The database holds only this, so a dump has no link that still works. The token is random: no salt."""
    return hashlib.sha256(token.encode()).hexdigest()


@router.get("/verify-reset-token")
def verify_reset_token(request: Request, token: str, db: Session = Depends(get_db)):
    rl_key = rate_limit_key(_get_client_ip(request))
    _check_rate_limit(rl_key)

    clean_token = token.strip()
    if not clean_token:
        _record_failed_attempt(rl_key)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The reset link is not valid. Request a new link.")

    user = db.query(User).filter(User.reset_token == _token_hash(clean_token)).first()
    if not user or not user.is_active or not user.reset_token_expires or user.reset_token_expires < datetime.datetime.utcnow():
        _record_failed_attempt(rl_key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is not valid. Request a new link."
        )
    return {"valid": True, "username": user.username}

@router.post("/reset-password")
def reset_password(request: Request, body: ResetPasswordRequest, db: Session = Depends(get_db)):
    client_ip = _get_client_ip(request)
    rl_key = rate_limit_key(client_ip)
    _check_rate_limit(rl_key)

    clean_token = body.token.strip()
    user = db.query(User).filter(User.reset_token == _token_hash(clean_token)).first()
    if not user or not user.is_active or not user.reset_token_expires or user.reset_token_expires < datetime.datetime.utcnow():
        _record_failed_attempt(rl_key)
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

    _clear_rate_limit(rl_key)
    with _rate_limit_lock:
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
    email_changed = False
    if body.email is not None:
        clean_email = body.email or None
        _check_email_is_free(db, clean_email, user.id)
        if clean_email != user.email:
            user.email = clean_email
            email_changed = True
    if body.password:
        set_password(user, body.password)
        user.password_temporary = True
        with _rate_limit_lock:
            _user_failures.pop(_user_key(user.username), None)
    if (body.role or user.role) != user.role or (body.is_active is not None and body.is_active != user.is_active):
        # Open sessions end because pages keep the role they signed in with.
        user.token_version = (user.token_version or 0) + 1
        user.role = body.role or user.role
        user.is_active = user.is_active if body.is_active is None else body.is_active
    if not user.is_active or body.password or email_changed:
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
