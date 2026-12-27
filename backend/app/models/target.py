import datetime
import uuid
from typing import Any, List, Optional
from sqlalchemy import Column, ForeignKey, String, Integer, Boolean, DateTime, JSON
from sqlalchemy.orm import relationship, validates
from app import vault
from app.database import Base
from app.models.credential import Credential, DEFAULT_PORTS, permits, permits_port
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
            clean = t.strip().lower()[:64]
            if clean and clean not in seen:
                seen.add(clean)
                result.append(clean)
                if len(result) >= 50:
                    break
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
    #: Shared credential that this monitor uses in place of its own
    credential_id = Column(String, ForeignKey("credentials.id", ondelete="RESTRICT"), nullable=True, index=True)
    credential = relationship(Credential)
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
            "credential_id": self.credential_id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }

    def config_json_raw(self):
        """config_json with the credentials readable. Only for checks and alerts, never for the API."""
        return vault.map_target(self.config_json, self.id, vault.unseal)

    def check_config(self, shared: Optional[Credential] = None) -> dict:
        """The config for a check, with the sign-in of the shared credential if there is one."""
        shared = shared or (self.credential if self.credential_id else None)
        if shared is None:
            if self.credential_id:
                raise vault.CredentialRefused("The shared credential of this monitor does not exist")
            return self.config_json_raw()
        # Also here, not only when a person saves the monitor: this is where the password leaves Snoomp.
        if (shared.kind or "").lower() != (self.type or "").lower() or not permits(shared.allowed_hosts or [], self.host):
            raise vault.CredentialRefused(f"The credential '{shared.name}' does not permit the address {self.host}")
        if not permits_port(shared.allowed_ports, shared.kind, self.port):
            shown_port = self.port if self.port is not None else DEFAULT_PORTS.get((shared.kind or "").lower())
            raise vault.CredentialRefused(f"The credential '{shared.name}' does not permit port {shown_port}")
        merged = {**self.config_json_raw(), **shared.login()}
        if (shared.kind or "").lower() == "ssh" and shared.ssh_host_keys:
            pinned = shared.host_key_for(self.host, self.port)
            if pinned:
                merged["host_key"] = pinned
            else:
                merged["require_host_key"] = True
        return merged


vault.protect(Target, "config_json", vault.map_target, new_id=lambda: str(uuid.uuid4()))

