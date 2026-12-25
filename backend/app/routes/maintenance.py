"""Planned maintenance. It must be entered before it starts; only an administrator can add it later."""
import datetime
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app import audit
from app.auth.security import require_editor, require_viewer
from app.database import get_db
from app.models.maintenance import Maintenance, MaintenanceTarget
from app.models.target import Target
from app.models.user import User
from app.services import history, maintenance
from app.websockets import publish_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/maintenance", tags=["Maintenance"])

LONGEST = datetime.timedelta(days=30)
#: How far back an administrator can add maintenance
LATE_LIMIT = datetime.timedelta(days=7)
#: Filling in the form takes a moment; "now" is still on time.
GRACE = datetime.timedelta(minutes=2)
_LISTED = datetime.timedelta(days=90)


class MaintenanceIn(BaseModel):
    reason: str = Field(min_length=3, max_length=200)
    starts_at: datetime.datetime
    ends_at: datetime.datetime
    target_ids: List[str] = Field(min_length=1, max_length=1000)
    late_reason: Optional[str] = Field(default=None, max_length=300)

    @field_validator("reason", "late_reason", mode="before")
    @classmethod
    def _trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _utc(cls, value: datetime.datetime) -> datetime.datetime:
        if value.tzinfo:
            value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return value


def _to_dict(m: Maintenance, targets: List[str], now: datetime.datetime) -> Dict[str, Any]:
    return {
        "id": m.id, "reason": m.reason, "target_ids": targets,
        "starts_at": m.starts_at.isoformat() + "Z", "ends_at": m.ends_at.isoformat() + "Z",
        "state": "ended" if m.ends_at <= now else "active" if m.starts_at <= now else "planned",
        "created_by": m.created_by, "late": m.late, "late_reason": m.late_reason,
    }


def _get(db: Session, maintenance_id: int) -> Maintenance:
    found = db.get(Maintenance, maintenance_id)
    if found is None:
        raise HTTPException(status_code=404, detail="This maintenance does not exist.")
    return found


def _members(db: Session, maintenance_id: int) -> List[str]:
    return [t for (t,) in db.query(MaintenanceTarget.target_id).filter_by(maintenance_id=maintenance_id)]


def _set_members(db: Session, m: Maintenance, target_ids: List[str]) -> None:
    known = {t for (t,) in db.query(Target.id).filter(Target.id.in_(target_ids))}
    if not known:
        raise HTTPException(status_code=422, detail="Select at least one monitor.")
    db.query(MaintenanceTarget).filter_by(maintenance_id=m.id).delete()
    db.add_all(MaintenanceTarget(maintenance_id=m.id, target_id=t) for t in known)
    db.flush()


def _check_length(starts_at: datetime.datetime, ends_at: datetime.datetime) -> None:
    if ends_at <= starts_at:
        raise HTTPException(status_code=422, detail="The end must be after the start.")
    if ends_at - starts_at > LONGEST:
        raise HTTPException(status_code=422, detail="Maintenance can be 30 days at most.")


def _facts(db: Session, m: Maintenance) -> Dict[str, Any]:
    """What the change log compares."""
    names = [n for (n,) in db.query(Target.name).filter(Target.id.in_(_members(db, m.id))).order_by(Target.name)]
    return {"Reason": m.reason, "Start": m.starts_at, "End": m.ends_at, "Monitors": names}


def _log(db: Session, action: str, m: Maintenance, before: Dict[str, Any], after: Dict[str, Any]) -> None:
    changes = [audit.change(k, before.get(k), after.get(k)) if before else audit.fact(k, after[k])
               for k in {**before, **after} if before.get(k) != after.get(k)]
    audit.record(db, action, "Maintenance", m.reason, changes, m.id)


def _changed() -> None:
    history.clear_cache()
    publish_update({"type": "reload"})


def _recount_safely(db: Session, start: datetime.datetime, end: datetime.datetime, maintenance_id: int) -> None:
    try:
        history.recount(db, start, end)
    except Exception:
        db.rollback()
        logger.exception("Recounting history for maintenance %s failed", maintenance_id)


@router.get("", dependencies=[Depends(require_viewer)])
def list_maintenance(db: Session = Depends(get_db)):
    """Planned and active maintenance, and what ended in the last 90 days. Newest first."""
    now = datetime.datetime.utcnow()
    found = (
        db.query(Maintenance).filter(Maintenance.ends_at > now - _LISTED)
        .order_by(Maintenance.starts_at.desc(), Maintenance.id.desc()).all()
    )
    members: Dict[int, List[str]] = {}
    for row in db.query(MaintenanceTarget).filter(MaintenanceTarget.maintenance_id.in_([m.id for m in found])):
        members.setdefault(row.maintenance_id, []).append(row.target_id)
    return [_to_dict(m, members.get(m.id, []), now) for m in found]


@router.post("", status_code=201)
def create_maintenance(body: MaintenanceIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    now = datetime.datetime.utcnow()
    _check_length(body.starts_at, body.ends_at)
    late = body.starts_at < now - GRACE
    if late:
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="The start is in the past. Only an administrator can add maintenance that has started.")
        if body.starts_at < now - LATE_LIMIT:
            raise HTTPException(status_code=422, detail="The start can be 7 days ago at most.")
        if not body.late_reason or len(body.late_reason) < 3:
            raise HTTPException(status_code=422, detail="Explain why this maintenance was not planned before it started.")
    m = Maintenance(
        reason=body.reason, starts_at=body.starts_at, ends_at=body.ends_at, created_by=user.username,
        late=late, late_reason=body.late_reason if late else None)
    db.add(m)
    db.flush()
    _set_members(db, m, body.target_ids)
    if late:
        for window in maintenance.windows(db, m.starts_at, m.ends_at):
            if window.id == m.id:
                maintenance.end_problems(db, window, now)
    _log(db, "created", m, {}, {**_facts(db, m), **({"Added after the start": m.late_reason} if late else {})})
    db.commit()
    m_id = m.id
    if late:
        _recount_safely(db, m.starts_at, min(now, m.ends_at), m_id)
    logger.info("Maintenance %s added by %s%s", m_id, user.username, " after it started" if late else "")
    _changed()
    return _to_dict(m, _members(db, m_id), now)


@router.put("/{maintenance_id}")
def update_maintenance(
    maintenance_id: int, body: MaintenanceIn, db: Session = Depends(get_db), user: User = Depends(require_editor),
):
    """Before the start everything can change. After it only the end can, and only to a time still ahead."""
    now = datetime.datetime.utcnow()
    m = _get(db, maintenance_id)
    if m.ends_at <= now:
        raise HTTPException(status_code=409, detail="This maintenance has ended.")
    before = _facts(db, m)
    if m.starts_at <= now:
        if body.ends_at < now:
            raise HTTPException(status_code=422, detail="The new end must be in the future.")
        _check_length(m.starts_at, body.ends_at)
        m.ends_at = body.ends_at
    else:
        if body.starts_at < now - GRACE:
            raise HTTPException(status_code=422, detail="The start must be in the future.")
        _check_length(body.starts_at, body.ends_at)
        m.reason, m.starts_at, m.ends_at = body.reason, body.starts_at, body.ends_at
        _set_members(db, m, body.target_ids)
    _log(db, "changed", m, before, _facts(db, m))
    db.commit()
    logger.info("Maintenance %s changed by %s", m.id, user.username)
    _changed()
    return _to_dict(m, _members(db, m.id), now)


@router.post("/{maintenance_id}/end")
def end_maintenance(maintenance_id: int, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """The work is complete: from now on checks count again and problems send alerts."""
    now = datetime.datetime.utcnow()
    m = _get(db, maintenance_id)
    if not m.starts_at <= now < m.ends_at:
        raise HTTPException(status_code=409, detail="This maintenance is not active.")
    _log(db, "ended", m, {"End": m.ends_at}, {"End": now})
    m.ends_at = now
    db.commit()
    logger.info("Maintenance %s ended by %s", m.id, user.username)
    _changed()
    return _to_dict(m, _members(db, m.id), now)


@router.delete("/{maintenance_id}", status_code=204)
def delete_maintenance(maintenance_id: int, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Cancel what has not started. An administrator can also delete the rest; its checks then count again."""
    now = datetime.datetime.utcnow()
    m = _get(db, maintenance_id)
    started, starts_at, ends_at = m.starts_at <= now, m.starts_at, m.ends_at
    if started and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only an administrator can delete maintenance that has started.")
    _log(db, "deleted", m, _facts(db, m), {})
    db.query(MaintenanceTarget).filter_by(maintenance_id=m.id).delete()
    db.delete(m)
    db.commit()
    if started:
        _recount_safely(db, starts_at, min(now, ends_at), maintenance_id)
    logger.info("Maintenance %s deleted by %s", maintenance_id, user.username)
    _changed()
