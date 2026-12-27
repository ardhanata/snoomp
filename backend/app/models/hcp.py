import datetime
import uuid
from typing import Any, Dict, Optional
from sqlalchemy import Column, String, Integer, Boolean, DateTime, JSON, Float
from app import vault
from app.database import Base
from app.redaction import REDACTED


class HcpTenant(Base):
    __tablename__ = "hcp_tenants"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    host = Column(String, nullable=False)
    port = Column(Integer, default=9090, nullable=False)
    tenant_name = Column(String, default="*", nullable=False)
    is_cluster = Column(Boolean, default=False, nullable=False)
    username = Column(String, nullable=False)
    #: Encrypted. Read it through `password`.
    password_stored = Column("password", String, nullable=False)
    ignore_tls = Column(Boolean, default=False, nullable=False)
    site = Column(String, nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)
    check_interval = Column(Integer, default=300, nullable=False)

    last_status = Column(String, default="pending", nullable=False)
    last_sync_at = Column(DateTime, nullable=True)
    last_response_time_ms = Column(Float, nullable=True)
    last_error = Column(String, nullable=True)
    metrics_cache = Column(JSON, nullable=True)

    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)

    @property
    def password(self) -> str:
        return vault.map_password(self.password_stored, self.id, vault.unseal)

    @password.setter
    def password(self, value: str) -> None:
        self.password_stored = value

    def to_dict(self, include_metrics: bool = True) -> Dict[str, Any]:
        raw_username = self.username or ""
        hide_username = raw_username.strip().upper().startswith("HCP ") or ":" in raw_username
        data = {
            "id": self.id,
            "name": self.name,
            "host": self.host,
            "port": self.port,
            "tenant_name": self.tenant_name,
            "is_cluster": bool(self.is_cluster),
            "username": REDACTED if hide_username else self.username,
            "password": REDACTED if self.password_stored else "",
            "ignore_tls": self.ignore_tls,
            "site": self.site,
            "enabled": self.enabled,
            "check_interval": self.check_interval,
            "last_status": self.last_status,
            "last_sync_at": self.last_sync_at.isoformat() if self.last_sync_at else None,
            "last_response_time_ms": self.last_response_time_ms,
            "last_error": self.last_error,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_metrics:
            data["metrics"] = self.metrics_cache or {}
        return data


vault.protect(HcpTenant, "password_stored", vault.map_password, new_id=lambda: str(uuid.uuid4()))
