import datetime
import ipaddress
import uuid
from typing import Any, Dict, List

from sqlalchemy import JSON, Column, DateTime, String

from app import vault
from app.database import Base

#: What a shared credential replaces in the config of a monitor
LOGIN_FIELDS = {"ssh": ("username", "password", "private_key"), "snmp": ("community",)}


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
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)

    def secrets(self) -> Dict[str, Any]:
        return vault.map_credential(self.secret_json, self.id, vault.unseal)

    def login(self) -> Dict[str, Any]:
        """The readable sign-in, with the names that the checks use."""
        values = {**self.secrets(), "username": self.username}
        return {field: values.get(field) or None for field in LOGIN_FIELDS[self.kind]}

    def permits(self, host: str) -> bool:
        return permits(self.allowed_hosts or [], host)


vault.protect(Credential, "secret_json", vault.map_credential, new_id=lambda: str(uuid.uuid4()))


def permits(allowed: List[str], host: str) -> bool:
    """
    True if `host` is in the list. A name is never resolved: whoever controls the DNS could then
    choose where the password goes.
    """
    host = (host or "").strip().lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return any(host == rule or (rule.startswith("*.") and host.endswith(rule[1:])) for rule in allowed)
    for rule in allowed:
        try:
            if address in ipaddress.ip_network(rule):
                return True
        except ValueError:
            continue  # a name
    return False
