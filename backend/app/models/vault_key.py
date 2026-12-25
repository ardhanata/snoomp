import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, LargeBinary

from app.database import Base


class VaultKey(Base):
    """A data key, wrapped by the master key. The master key is never in the database."""
    __tablename__ = "vault_keys"

    version = Column(Integer, primary_key=True, autoincrement=False)
    wrapped = Column(LargeBinary, nullable=False)
    active = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
