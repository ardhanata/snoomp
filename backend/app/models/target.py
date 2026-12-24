import datetime
import uuid
from typing import Any, List, Optional
from sqlalchemy import Column, String, Integer, Boolean, DateTime, JSON
from sqlalchemy.orm import validates
from app.database import Base
from app.redaction import redact_target_config


def normalize_tags(raw_tags: Any) -> List[str]:
    """
    Normalizes tags: converts to lowercase, strips whitespace,
    removes empty entries, and deduplicates while preserving order.
    Accepts list of strings or comma-separated string.
    """
    if not raw_tags:
        return []
    if isinstance(raw_tags, str):
        raw_tags = raw_tags.split(",")
    seen = set()
    result = []
    for t in raw_tags:
        if isinstance(t, str):
            clean = t.strip().lower()
            if clean and clean not in seen:
                seen.add(clean)
                result.append(clean)
    return result


#: Tags that say where a monitor is or which stage it serves, not to which system it belongs.
_NOT_A_SYSTEM = frozenset({
    "dc", "drc", "prod", "production", "staging", "stag", "dev", "development", "test", "uat"})


def system_of(tags: Any) -> Optional[str]:
    """The system of a monitor: its first tag that is not a site or an environment. Same rule as the pages."""
    return next((t for t in normalize_tags(tags) if t not in _NOT_A_SYSTEM), None)


class Target(Base):
    __tablename__ = "targets"

    # Using string UUID for ID compatibility
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    type = Column(String, nullable=False)  # http, ping, tcp, dns, push, snmp, ssh, db
    host = Column(String, nullable=False)
    port = Column(Integer, nullable=True)
    path = Column(String, nullable=True)
    check_interval = Column(Integer, default=60, nullable=False)  # seconds
    enabled = Column(Boolean, default=True, nullable=False)
    tags = Column(JSON, nullable=True)  # List of string tags e.g. ["prod", "web"]
    config_json = Column(JSON, nullable=True)  # custom configuration options
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)

    @validates("tags")
    def validate_tags(self, key, value):
        return normalize_tags(value)

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "host": self.host,
            "port": self.port,
            "path": self.path,
            "check_interval": self.check_interval,
            "enabled": self.enabled,
            "tags": normalize_tags(self.tags),
            # The placeholder lets the frontend tell "has a value" from "empty".
            "config_json": redact_target_config(self.config_json),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }

    def config_json_raw(self):
        """Return the unredacted config_json — only for checker internals, never for API."""
        return self.config_json or {}

