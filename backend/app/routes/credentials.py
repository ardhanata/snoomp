"""Shared credentials: administrators manage them, editors only choose one for a monitor."""
import asyncio
import ipaddress
import logging
import re
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import audit
from app.auth.security import require_admin, require_editor
from app.database import get_db
from app.models.credential import LOGIN_FIELDS, Credential, permits
from app.models.target import Target
from app.models.user import User
from app.redaction import REDACTED
from app.websockets import publish_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/credentials", tags=["Credentials"])

_NAME = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")
_LOOKS_LIKE_ADDRESS = re.compile(r"^[\d./]+$")


class CredentialIn(BaseModel):
    """An empty or hidden secret means: keep the stored one."""
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["ssh", "snmp"]
    username: Optional[str] = Field(default=None, max_length=100)
    password: Optional[str] = Field(default=None, max_length=1000)
    private_key: Optional[str] = Field(default=None, max_length=20000)
    community: Optional[str] = Field(default=None, max_length=200)
    allowed_hosts: List[str] = Field(min_length=1, max_length=200)

    @field_validator("name", "username", mode="before")
    @classmethod
    def _trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("allowed_hosts")
    @classmethod
    def _hosts(cls, values: List[str]) -> List[str]:
        rules = []
        for value in values:
            rule = value.strip().lower().rstrip(".")
            if not rule:
                continue
            try:
                network = ipaddress.ip_network(rule, strict=False)
            except ValueError:
                if _LOOKS_LIKE_ADDRESS.match(rule) or not _NAME.match(rule):
                    raise ValueError(f"'{value.strip()}' is not an address, a network or a host name") from None
            else:
                if network.prefixlen < (8 if network.version == 4 else 32):
                    raise ValueError(f"The network {rule} is too large. The smallest prefix is /8")
                rule = str(network.network_address) if network.num_addresses == 1 else str(network)
            if rule not in rules:
                rules.append(rule)
        if not rules:
            raise ValueError("Enter at least one permitted address")
        return rules


class CredentialTest(CredentialIn):
    id: Optional[str] = None
    target_id: str


class MonitorsIn(BaseModel):
    target_ids: List[str] = Field(min_length=1, max_length=1000)


def _to_dict(c: Credential, monitors: int) -> Dict[str, Any]:
    stored = c.secret_json or {}
    return {
        "id": c.id, "name": c.name, "kind": c.kind, "username": c.username, "allowed_hosts": c.allowed_hosts or [],
        # Only which secrets exist, never a value
        "secrets": [field for field in LOGIN_FIELDS[c.kind] if stored.get(field)],
        "monitors": monitors, "updated_by": c.updated_by, "updated_at": c.updated_at.isoformat() + "Z",
    }


def _get(db: Session, credential_id: str) -> Credential:
    found = db.get(Credential, credential_id)
    if found is None:
        raise HTTPException(status_code=404, detail="This credential does not exist.")
    return found


def _users(db: Session, credential_id: str) -> List[Target]:
    return db.query(Target).filter(Target.credential_id == credential_id).order_by(Target.name).all()


def _names(targets: List[Target]) -> str:
    more = len(targets) - 5
    return ", ".join(t.name for t in targets[:5]) + (f" and {more} more" if more > 0 else "")


def _apply(c: Credential, body: CredentialIn, stored: Dict[str, Any]) -> None:
    """Put the submitted values on `c`. `stored` has the secrets that were not entered again."""
    secrets = {}
    for field in LOGIN_FIELDS[body.kind]:
        if field != "username":
            value = getattr(body, field)
            secrets[field] = stored.get(field) if value in (None, "", REDACTED) else value
    c.name, c.kind, c.allowed_hosts = body.name, body.kind, body.allowed_hosts
    c.username = body.username if body.kind == "ssh" else None
    c.secret_json = {k: v for k, v in secrets.items() if v}
    if body.kind == "ssh" and not c.username:
        raise HTTPException(status_code=422, detail="Enter the username.")
    if not c.secret_json:
        raise HTTPException(
            status_code=422, detail="Enter a password or a private key." if body.kind == "ssh" else "Enter the community string.")


def _check_name(db: Session, name: str, own_id: Optional[str]) -> None:
    other = db.query(Credential.id).filter(func.lower(Credential.name) == name.lower(), Credential.id != (own_id or "")).first()
    if other:
        raise HTTPException(status_code=409, detail="Another credential has this name.")


def usable(db: Session, credential_id: str, kind: str, host: str) -> Credential:
    """The credential for a monitor of this type and address, or an error that says why not."""
    found = db.get(Credential, credential_id)
    if found is None:
        raise HTTPException(status_code=400, detail="This shared credential does not exist.")
    if found.kind != kind:
        raise HTTPException(status_code=400, detail=f"The credential '{found.name}' is for {found.kind.upper()} monitors.")
    if not found.permits(host):
        raise HTTPException(
            status_code=400,
            detail=f"The credential '{found.name}' does not permit the address {host}. An administrator can add it.")
    return found


def without_login(config: Dict[str, Any], kind: str) -> Dict[str, Any]:
    """A monitor with a shared credential keeps no sign-in of its own."""
    return {k: v for k, v in (config or {}).items() if k not in LOGIN_FIELDS.get(kind, ())}


@router.get("", dependencies=[Depends(require_editor)])
def list_credentials(db: Session = Depends(get_db)):
    counts = dict(
        db.query(Target.credential_id, func.count()).filter(Target.credential_id.isnot(None)).group_by(Target.credential_id))
    return [_to_dict(c, counts.get(c.id, 0)) for c in db.query(Credential).order_by(func.lower(Credential.name))]


@router.post("", status_code=201)
def create_credential(body: CredentialIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    _check_name(db, body.name, None)
    c = Credential(updated_by=user.username)
    _apply(c, body, {})
    db.add(c)
    db.commit()
    logger.info("Credential '%s' created by %s", c.name, user.username)
    return _to_dict(c, 0)


@router.put("/{credential_id}")
def update_credential(
    credential_id: str, body: CredentialIn, db: Session = Depends(get_db), user: User = Depends(require_admin),
):
    c = _get(db, credential_id)
    if body.kind != c.kind:
        raise HTTPException(status_code=422, detail="The type of a credential cannot change.")
    _check_name(db, body.name, c.id)
    users = _users(db, c.id)
    outside = [t for t in users if not permits(body.allowed_hosts, t.host)]
    if outside:
        raise HTTPException(status_code=409, detail=f"These monitors use the credential, and their addresses are not in the list: {_names(outside)}.")
    _apply(c, body, c.secret_json or {})
    c.updated_by = user.username
    db.commit()
    logger.info("Credential '%s' changed by %s", c.name, user.username)
    return _to_dict(c, len(users))


@router.delete("/{credential_id}", status_code=204)
def delete_credential(credential_id: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, credential_id)
    users = _users(db, c.id)
    if users:
        raise HTTPException(status_code=409, detail=f"Monitors still use this credential: {_names(users)}.")
    db.delete(c)
    db.commit()
    logger.info("Credential '%s' deleted by %s", c.name, user.username)


@router.post("/{credential_id}/monitors")
def use_for_monitors(
    credential_id: str, body: MonitorsIn, db: Session = Depends(get_db), user: User = Depends(require_admin),
):
    """Change these monitors to the shared credential. All or none; their own passwords are deleted."""
    c = _get(db, credential_id)
    targets = db.query(Target).filter(Target.id.in_(body.target_ids)).order_by(Target.name).all()
    wrong = [t for t in targets if t.type != c.kind or not c.permits(t.host)]
    if wrong or not targets:
        raise HTTPException(status_code=400, detail=(
            f"Nothing changed. The credential does not permit: {_names(wrong)}." if wrong else "Select at least one monitor."))
    names = [audit.fact("Used for", [t.name for t in targets])]
    with audit.summary(db, "changed", "Credential", c.name, names, c.id):
        for target in targets:
            target.config_json = without_login(target.config_json, target.type)
            target.credential_id = c.id
    db.commit()
    logger.info("Credential '%s' set for %d monitors by %s", c.name, len(targets), user.username)
    publish_update({"type": "reload"})
    return _to_dict(c, len(_users(db, c.id)))


@router.post("/test")
async def test_credential(body: CredentialTest, db: Session = Depends(get_db), _user: User = Depends(require_admin)):
    """Try the entered values on one monitor before they are saved for all of them."""
    from worker.tasks import execute_checker

    monitor = db.get(Target, body.target_id)
    if monitor is None or monitor.type != body.kind:
        raise HTTPException(status_code=400, detail="Select a monitor of the same type.")
    if not permits(body.allowed_hosts, monitor.host):
        raise HTTPException(status_code=400, detail=f"The address {monitor.host} of this monitor is not in the list.")
    trial = Credential(id="trial")
    _apply(trial, body, _get(db, body.id).secrets() if body.id else {})
    probe = Target(
        id="trial", name=monitor.name, type=monitor.type, host=monitor.host, port=monitor.port, enabled=True,
        config_json=without_login(monitor.config_json_raw(), monitor.type))
    try:
        result = await asyncio.wait_for(execute_checker(probe, trial), timeout=18)
    except asyncio.TimeoutError:
        result = {"status": "down", "error": "No answer in 18 seconds"}
    return {"ok": result["status"] != "down", "error": result.get("error") if result["status"] == "down" else None}
