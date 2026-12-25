"""Every problem of every monitor, with its cause and who works on it."""
import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import case, func, not_, or_
from sqlalchemy.orm import Session

from app import audit
from app.auth.security import require_editor, require_viewer
from app.database import get_db
from app.models.incident import CAUSES, Incident
from app.models.target import Target, system_of
from app.models.user import User
from app.services import findings, history, maintenance

router = APIRouter(prefix="/api/incidents", tags=["Incidents"])

_PAGE = 100


@router.get("", dependencies=[Depends(require_viewer)])
def list_incidents(
    hours: int = 720, state: Literal["all", "open", "ended"] = "all", kind: Literal["all", "down", "limit"] = "all",
    explained: Literal["all", "yes", "no"] = "all", target_id: Optional[str] = None, q: str = "", offset: int = 0,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Problems that began in the period or are still open, newest first, 100 at a time."""
    now = datetime.datetime.utcnow()
    since = now - datetime.timedelta(hours=max(1, min(hours, 24 * 400)))
    is_open = Incident.resolved_at.is_(None)
    query = (
        db.query(Incident, Target).outerjoin(Target, Target.id == Incident.target_id)
        .filter(Incident.to_status.notin_(("up", "off")), or_(Incident.started_at >= since, is_open))
    )
    if target_id:
        query = query.filter(Incident.target_id == target_id)
    if q.strip():
        text = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.filter(or_(*(
            c.ilike(f"%{text}%", escape="\\") for c in (Target.name, Target.host, Incident.note, Incident.owner))))
    if kind != "all":
        query = query.filter(Incident.to_status == "down" if kind == "down" else Incident.to_status != "down")

    count = lambda condition: func.coalesce(func.sum(case((condition, 1), else_=0)), 0)  # noqa: E731
    explained_rule = Incident.cause.isnot(None)
    # The totals are for the period and the search, so that the filters below them do not change them.
    total, still_open, unexplained = query.with_entities(func.count(), count(is_open), count(not_(explained_rule))).one()

    if state != "all":
        query = query.filter(is_open if state == "open" else not_(is_open))
    if explained != "all":
        query = query.filter(explained_rule if explained == "yes" else not_(explained_rule))
    matching = query.count()
    rows = (
        query.order_by(Incident.started_at.desc(), Incident.id.desc())
        .offset(max(0, offset)).limit(_PAGE).all()
    )
    planned = maintenance.windows(db, min((i.started_at for i, _ in rows), default=now))
    found = findings.explain(db, [
        {"target_id": i.target_id, "status": i.to_status, "started_at": i.started_at, "ended_at": i.resolved_at} for i, _ in rows])
    return {
        "total": total, "open": still_open, "unexplained": unexplained, "matching": matching, "page": _PAGE,
        "items": [{
            "id": i.id, "target_id": i.target_id, "status": i.to_status,
            "name": t.name if t else "Deleted monitor", "host": t.host if t else "", "exists": t is not None,
            "system": (system_of(t.tags) if t else None) or "",
            "started_at": i.started_at.isoformat() + "Z",
            "ended_at": i.resolved_at.isoformat() + "Z" if i.resolved_at else None,
            "planned": maintenance.covers(planned, i.target_id, i.started_at),
            "cause": i.cause, "note": i.note, "owner": i.owner, "finding": finding,
            "updated_by": i.updated_by, "updated_at": i.updated_at.isoformat() + "Z" if i.updated_at else None,
        } for (i, t), finding in zip(rows, found)],
    }


@router.get("/people", dependencies=[Depends(require_editor)])
def list_people(db: Session = Depends(get_db)) -> List[str]:
    """Who can work on a problem: the active users that can change something."""
    return [name for (name,) in db.query(User.username).filter(
        User.is_active.is_(True), User.role.in_(("admin", "editor"))).order_by(User.username)]


class IncidentsUpdate(BaseModel):
    """Only the fields that are sent change. An empty value clears one."""
    ids: List[int] = Field(min_length=1, max_length=500)
    cause: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=2000)
    owner: Optional[str] = Field(default=None, max_length=100)


@router.put("")
def update_incidents(body: IncidentsUpdate, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """One cause often stops many monitors, so one call can explain many problems."""
    changes = {k: (v or "").strip() or None for k, v in body.model_dump(exclude={"ids"}, exclude_unset=True).items()}
    if not changes:
        raise HTTPException(status_code=422, detail="There is nothing to change.")
    if changes.get("cause") and changes["cause"] not in CAUSES:
        raise HTTPException(status_code=422, detail=f"The cause must be one of: {', '.join(CAUSES)}.")
    if changes.get("owner") and not db.query(User.id).filter_by(username=changes["owner"], is_active=True).first():
        raise HTTPException(status_code=422, detail="This user does not exist.")
    updated = db.query(Incident).filter(Incident.id.in_(body.ids)).update(
        {**changes, "updated_by": user.username, "updated_at": datetime.datetime.utcnow()}, synchronize_session=False)
    if not updated:
        raise HTTPException(status_code=404, detail="These incidents do not exist.")
    names = [name for (name,) in db.query(Target.name).filter(
        Target.id.in_(db.query(Incident.target_id).filter(Incident.id.in_(body.ids)))).order_by(Target.name)]
    audit.record(db, "changed", "Incident", names[0] if updated == 1 and names else f"{updated} incidents", [
        *(audit.fact(k.capitalize(), v) for k, v in changes.items()),
        *([audit.fact("Monitors", names)] if updated > 1 else [])], body.ids[0] if updated == 1 else None)
    db.commit()
    history.clear_cache()
    return {"updated": updated}
