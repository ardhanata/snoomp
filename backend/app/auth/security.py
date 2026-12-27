import os
import datetime
import secrets
import jwt
from typing import Optional, List
import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app import audit
from app.database import get_db
from app.models.user import User
from app.net import client_ip

JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    raise RuntimeError("JWT_SECRET environment variable is required — generate one with: python -c \"import secrets; print(secrets.token_urlsafe(64))\"")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 1440))

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))
    except Exception:
        return False

def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')

def create_access_token(data: dict, expires_delta: Optional[datetime.timedelta] = None) -> str:
    to_encode = data.copy()
    now = datetime.datetime.now(datetime.timezone.utc)
    if expires_delta is not None:
        expire = now + expires_delta
    else:
        expire = now + datetime.timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"iat": now, "exp": expire})
    to_encode.setdefault("jti", secrets.token_urlsafe(12))
    to_encode.setdefault("typ", "access")
    encoded_jwt = jwt.encode(to_encode, JWT_SECRET, algorithm=ALGORITHM)
    return encoded_jwt

def token_claims(user: User) -> dict:
    """Claims for a signed-in user. `tv` ties the token to the current password."""
    return {"sub": user.username, "tv": user.token_version or 0}

def user_from_token(token: str, db: Session) -> Optional[User]:
    """The active user a token belongs to, or None if it is invalid, expired or revoked."""
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except jwt.PyJWTError:
        return None
    # Legacy tokens omit typ, so only explicit non-access types are rejected.
    if payload.get("typ") not in (None, "access"):
        return None
    username = payload.get("sub")
    if not username:
        return None
    user = db.query(User).filter(User.username == username).first()
    if user is None or not user.is_active:
        return None
    # Tokens issued before this claim existed count as version 0.
    if payload.get("tv", 0) != (user.token_version or 0):
        return None
    return user

def revoke_sessions(user: User) -> None:
    user.token_version = (user.token_version or 0) + 1

def set_password(user: User, new_password: str) -> None:
    """Store a new password, clear reset tokens, and revoke existing sessions."""
    user.hashed_password = get_password_hash(new_password)
    user.reset_token = None
    user.reset_token_expires = None
    revoke_sessions(user)

# Temporary-password accounts may still inspect/change their password or sign out.
_TEMP_PASSWORD_PATHS = frozenset({"/api/auth/me", "/api/auth/logout"})


def get_current_user(request: Request, token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Sign in to continue.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    user = user_from_token(token, db)
    if user is None:
        raise credentials_exception
    if user.password_temporary and request.url.path not in _TEMP_PASSWORD_PATHS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Choose your own password first.")
    audit.set_actor(db, user.username, client_ip(request))
    return user

class RoleChecker:
    def __init__(self, allowed_roles: List[str]):
        self.allowed_roles = allowed_roles

    def __call__(self, current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in self.allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action."
            )
        return current_user

require_admin = RoleChecker(["admin"])
require_editor = RoleChecker(["admin", "editor"])
require_viewer = RoleChecker(["admin", "editor", "viewer"])
