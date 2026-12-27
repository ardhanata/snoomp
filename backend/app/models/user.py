import datetime
from sqlalchemy import BigInteger, Column, Integer, String, Boolean, DateTime
from app.database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, unique=True, index=True, nullable=True)
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="viewer", nullable=False)  # admin, editor, viewer
    is_active = Column(Boolean, default=True, nullable=False)
    reset_token = Column(String, nullable=True, index=True)
    reset_token_expires = Column(DateTime, nullable=True)
    # Raised on every password change; tokens carrying an older number are rejected.
    token_version = Column(BigInteger, default=0, server_default="0", nullable=False)
    #: An administrator chose the password: the person must replace it before anything else.
    password_temporary = Column(Boolean, default=False, server_default="false", nullable=False)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "role": self.role,
            "is_active": self.is_active,
            "password_temporary": bool(self.password_temporary),
            "last_login_at": self.last_login_at.isoformat() + "Z" if self.last_login_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
