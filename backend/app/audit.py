"""
The change log: who changed what, when and from which address.

A session that belongs to a signed-in person has that person in `session.info`. Each flush of such a
session writes its changes here, in the same transaction, so no route can forget it and a change that
is rolled back leaves no entry. Work that Snoomp does on its own (checks, syncs) has no person and is
not logged. Secrets are named, never shown.
"""
import datetime
import re
import uuid
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app import vault
from app.models.audit import AuditEntry
from app.models.credential import Credential
from app.models.hcp import HcpTenant
from app.models.notification import Notification
from app.models.report_schedule import ReportSchedule
from app.models.setting import Setting
from app.models.status_page import StatusPage
from app.models.target import Target
from app.models.user import User
from app.redaction import TARGET_SECRET_KEYS, is_channel_secret

_ACTOR = "actor"
_PAUSED = "audit_paused"
_LONGEST_TEXT = 200
_LONGEST_LIST = 20

#: What each type is called, and the columns that people can change
_TRACKED = {
    Target: ("Monitor", {
        "name": "Name", "type": "Type", "host": "Address", "port": "Port", "path": "Path", "check_interval": "Check interval",
        "enabled": "Active", "tags": "Tags", "config_json": "", "credential_id": "Shared credential"}),
    Credential: ("Credential", {
        "name": "Name", "kind": "Type", "username": "Username",
        "allowed_hosts": "Permitted addresses", "allowed_ports": "Permitted ports",
        "ssh_host_keys": "SSH host keys", "secret_json": ""}),
    Notification: ("Notification channel", {
        "name": "Name", "type": "Type", "is_default": "Default", "active": "Active", "config_json": ""}),
    ReportSchedule: ("Report schedule", {
        "name": "Name", "report_type": "Report type", "period": "Period", "frequency": "Frequency",
        "day_of_week": "Day of week", "day_of_month": "Day of month", "hour_wib": "Hour (WIB)",
        "recipients": "Recipients", "enabled": "Active"}),
    StatusPage: ("Status page", {
        "name": "Name", "slug": "Address", "description": "Description", "monitor_ids": "Monitors", "is_public": "Public",
        "logo_url": "Logo", "custom_css": "Custom CSS"}),
    HcpTenant: ("HCP connection", {
        "name": "Name", "host": "Address", "port": "Port", "tenant_name": "Tenant", "is_cluster": "Cluster",
        "username": "Username", "password_stored": "Password", "ignore_tls": "Ignore certificate errors", "site": "Site",
        "enabled": "Active", "check_interval": "Check interval"}),
    Setting: ("Setting", {"value_json": ""}),
    User: ("User", {"email": "Email", "role": "Role", "is_active": "Active", "hashed_password": "Password"}),
}
_SETTING_NAMES = {
    "sla": "SLA", "thresholds": "Thresholds", "discord": "Discord", "defaults": "Defaults", "appearance": "Appearance"}
#: Fields of a config that hold secrets inside a list or an object
_SECRET_GROUPS = {"headers", "notifications"}
_SECRET_COLUMNS = {"hashed_password", "password_stored"}
_LISTS_OF_IDS = {"notification_ids": Notification, "monitor_ids": Target, "credential_id": Credential}


# -- who ---------------------------------------------------------------------------------------
def set_actor(db: Session, username: str, ip: Optional[str]) -> None:
    db.info[_ACTOR] = (username, ip)


def pause(db: Session) -> None:
    """The caller writes one entry for all that this session changes from now on."""
    db.info[_PAUSED] = True


@contextmanager
def summary(db: Session, action: str, object_type: str, name: str, changes: Optional[List[dict]] = None, object_id: Any = None):
    """One entry in place of one for each row that the block changes. `changes` can be filled inside it."""
    changes = [] if changes is None else changes
    db.flush()
    pause(db)
    try:
        yield changes
        db.flush()
    finally:
        db.info.pop(_PAUSED, None)
    record(db, action, object_type, name, changes, object_id)


def record(db: Session, action: str, object_type: str, name: str, changes: Optional[List[dict]] = None, object_id: Any = None) -> None:
    """An entry for something that is not the edit of one row. It is saved with the next commit."""
    if _ACTOR not in db.info:
        return
    actor, ip = db.info[_ACTOR]
    db.add(AuditEntry(
        actor=actor, ip=ip, action=action, object_type=object_type, object_name=_short(name) or "",
        object_id=str(object_id) if object_id is not None else None, changes=changes or []))


def change(field: str, old: Any = None, new: Any = None) -> dict:
    return {"field": field, "old": _short(old), "new": _short(new)}


def fact(field: str, value: Any) -> dict:
    """Something that has no previous value."""
    return {"field": field, "new": _short(value)}


# -- what --------------------------------------------------------------------------------------
_AUDIT_SECRET_PARAM = re.compile(
    r"([?&](?:token|apikey|api_key|push_token|ticket)=)[^&\s\"')]+",
    re.IGNORECASE,
)


def _scrub(text: str) -> str:
    return _AUDIT_SECRET_PARAM.sub(r"\1***", text)


def _short(value: Any) -> Any:
    """A value for people to read. JSON types only."""
    if isinstance(value, datetime.datetime):
        return value.isoformat() + "Z"
    if isinstance(value, str):
        cleaned = _scrub(value)
        return cleaned[:_LONGEST_TEXT] + "…" if len(cleaned) > _LONGEST_TEXT else cleaned
    if isinstance(value, dict):
        return _scrub(", ".join(f"{k}: {v}" for k, v in value.items()))[:_LONGEST_TEXT]
    if isinstance(value, (list, tuple, set)):
        items = [_scrub(str(v)) for v in value]
        more = len(items) - _LONGEST_LIST
        return items[:_LONGEST_LIST] + ([f"{more} more"] if more > 0 else [])
    return value


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict, tuple)) and not value)


def _same(old: Any, new: Any, in_config: bool) -> bool:
    if _empty(old) and _empty(new):
        return True
    # A form writes "off" for a switch that the stored config does not have.
    if in_config and (_empty(old) or old is False) and (_empty(new) or new is False):
        return True
    return old == new


def _open(value: Any, where: str) -> Any:
    try:
        return vault.unseal(value, where)
    except vault.VaultError:
        return value


def _is_secret(model, key: str) -> bool:
    if model is Credential:
        return True
    if model is Notification:
        return is_channel_secret(key)
    if model is Setting:
        return key.startswith("webhook_")
    return key in TARGET_SECRET_KEYS or key in _SECRET_GROUPS


_MAPPERS = {Target: vault.map_target, Credential: vault.map_credential, Notification: vault.map_channel, Setting: vault.map_setting}


def _readable(db: Session, key: str, value: Any) -> Any:
    """Names in place of ids."""
    model = _LISTS_OF_IDS.get(key)
    if model is None or not value:
        return value
    ids = value if isinstance(value, list) else [value]
    names = {row.id: row.name for row in db.new if isinstance(row, model)}
    names.update(db.query(model.id, model.name).filter(model.id.in_(ids)).all())
    found = [names.get(i, "deleted") for i in ids]
    return found if isinstance(value, list) else found[0]


def _config_changes(db: Session, model, row_id: str, old: Any, new: Any, created: bool) -> List[dict]:
    if not isinstance(old or {}, dict) or not isinstance(new or {}, dict):
        return [] if old == new else [change("Value", old, new)]
    # Opened only to compare: a value that is encrypted again is not a change.
    before, after = (_MAPPERS[model](v or {}, row_id, _open) for v in (old, new))
    found = []
    for key in dict.fromkeys([*before, *after]):
        a, b = before.get(key), after.get(key)
        if _same(a, b, True):
            continue
        label = key.replace("_ids", "s").replace("_", " ").capitalize()
        found.append({"field": label, "secret": True} if _is_secret(model, key)
                     else fact(label, _readable(db, key, b)) if created
                     else change(label, _readable(db, key, a), _readable(db, key, b)))
    return found


def _row_changes(db: Session, row, created: bool) -> List[dict]:
    model = type(row)
    state, found = inspect(row), []
    for column, label in _TRACKED[model][1].items():
        if created and column == "name":
            continue  # the entry already has it
        history = state.attrs[column].history
        if not history.has_changes():
            continue
        old = None if created or not history.deleted else history.deleted[0]
        new = history.added[0] if history.added else None
        if not label:
            found += _config_changes(db, model, getattr(row, "id", None) or row.__mapper__.primary_key_from_instance(row)[0], old, new, created)
        elif column in _SECRET_COLUMNS:
            opened = [_open(v, f"hcp_tenants/{row.id}/password") for v in (old, new)] if model is HcpTenant else (old, new)
            if opened[0] != opened[1]:
                found.append({"field": label, "secret": True})
        elif not _same(old, new, False):
            found.append(fact(label, _readable(db, column, new)) if created else change(label, _readable(db, column, old), _readable(db, column, new)))
    return found


def _name(row) -> str:
    if isinstance(row, Setting):
        return _SETTING_NAMES.get(row.key, row.key)
    return row.username if isinstance(row, User) else row.name


def _before_flush(db: Session, _context, _instances) -> None:
    if _ACTOR not in db.info or db.info.get(_PAUSED):
        return
    entries = []
    with db.no_autoflush:
        for rows, action in ((list(db.new), "created"), (list(db.dirty), "changed"), (list(db.deleted), "deleted")):
            for row in rows:
                if type(row) not in _TRACKED:
                    continue
                if action == "created" and hasattr(row, "id") and row.id is None and not isinstance(row, User):
                    row.id = str(uuid.uuid4())  # the entry needs it before the insert makes one
                changes = [] if action == "deleted" else _row_changes(db, row, action == "created")
                if action == "changed" and not changes:
                    continue
                entries.append((action, _TRACKED[type(row)][0], _name(row), changes, getattr(row, "id", None)))
    for action, object_type, name, changes, object_id in entries:
        # A setting has its row from the first save on; for people it always existed.
        record(db, "changed" if object_type == "Setting" else action, object_type, name, changes, object_id)


event.listen(Session, "before_flush", _before_flush)
