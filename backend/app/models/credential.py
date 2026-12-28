import datetime
import ipaddress
import re
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Column, DateTime, String

from app import vault
from app.database import Base

#: What a shared credential replaces in the config of a monitor
LOGIN_FIELDS = {
    "ssh": ("username", "password", "private_key"),
    "snmp": ("community",),
    "winrm": ("username", "password"),
}
DEFAULT_PORTS = {"ssh": 22, "snmp": 161, "winrm": 5986}
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)


class Credential(Base):
    """One sign-in for many monitors. It goes only to the addresses that an administrator permits."""
    __tablename__ = "credentials"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False, unique=True)
    kind = Column(String, nullable=False)  # ssh, snmp
    username = Column(String, nullable=True)
    #: Encrypted: password and private_key, or community
    secret_json = Column(JSON, nullable=False, default=dict)
    #: Addresses, networks (10.100.0.0/16), host names and *.domain
    allowed_hosts = Column(JSON, nullable=False, default=list)
    allowed_ports = Column(JSON, nullable=True)
    ssh_host_keys = Column(JSON, nullable=True)
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)

    def secrets(self) -> Dict[str, Any]:
        return vault.map_credential(self.secret_json, self.id, vault.unseal)

    def login(self) -> Dict[str, Any]:
        """The readable sign-in, with the names that the checks use."""
        values = {**self.secrets(), "username": self.username}
        return {field: values.get(field) or None for field in LOGIN_FIELDS[self.kind]}

    def permits(self, host: str, port: Optional[int] = None) -> bool:
        return permits(self.allowed_hosts or [], host) and permits_port(self.allowed_ports, self.kind, port)

    def host_key_for(self, host: str, port: Optional[int] = None) -> Optional[str]:
        keys = self.ssh_host_keys
        if not isinstance(keys, dict) or not keys:
            return None
        h = (host or "").strip().lower().rstrip(".")
        effective_port = port if port is not None else DEFAULT_PORTS.get((self.kind or "").lower(), 22)
        for candidate in (f"{h}:{effective_port}", h, "*"):
            val = keys.get(candidate)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None


vault.protect(Credential, "secret_json", vault.map_credential, new_id=lambda: str(uuid.uuid4()))


def permits_port(allowed_ports: Optional[List[int]], kind: Optional[str], port: Optional[int]) -> bool:
    default_port = DEFAULT_PORTS.get((kind or "").lower())
    if isinstance(port, bool):
        return False
    try:
        effective = int(port) if port is not None else default_port
    except (TypeError, ValueError):
        return False
    if not allowed_ports:
        return effective == default_port
    normalized = set()
    for p in allowed_ports:
        if isinstance(p, bool):
            continue
        try:
            normalized.add(int(p))
        except (TypeError, ValueError):
            continue
    return effective in normalized


def permits(allowed: List[str], host: str) -> bool:
    """
    True if `host` is in the list. A name is never resolved: whoever controls the DNS could then
    choose where the password goes.
    """
    if not isinstance(host, str) or not host:
        return False
    if "\x00" in host or "%" in host or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in host):
        return False
    host = host.lower().rstrip(".")
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if len(host) > 253 or not _HOSTNAME_RE.fullmatch(host):
            return False
        for rule in allowed:
            if not isinstance(rule, str):
                continue
            norm = rule.strip().lower().rstrip(".")
            if not norm:
                continue
            if host == norm or (norm.startswith("*.") and len(norm) > 2 and host.endswith(norm[1:])):
                return True
        return False
    for rule in allowed:
        if not isinstance(rule, str):
            continue
        try:
            if address in ipaddress.ip_network(rule.strip(), strict=False):
                return True
        except ValueError:
            continue
    return False
