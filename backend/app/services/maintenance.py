"""Planned maintenance: which checks and problems belong to it."""
import datetime
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models.incident import Incident
from app.models.maintenance import Maintenance, MaintenanceTarget


class Window(NamedTuple):
    id: int
    reason: str
    starts_at: datetime.datetime
    ends_at: datetime.datetime
    targets: FrozenSet[str]


def windows(
    db: Session, start: datetime.datetime, end: Optional[datetime.datetime] = None, target_id: Optional[str] = None,
) -> List[Window]:
    """Maintenance that overlaps the time from `start` to `end`, earliest first."""
    query = db.query(Maintenance).filter(Maintenance.ends_at > start)
    if end is not None:
        query = query.filter(Maintenance.starts_at < end)
    if target_id is not None:
        query = query.join(MaintenanceTarget, MaintenanceTarget.maintenance_id == Maintenance.id).filter(
            MaintenanceTarget.target_id == target_id)
    found = query.order_by(Maintenance.starts_at, Maintenance.id).all()
    if not found:
        return []
    members: Dict[int, set] = {}
    for row in db.query(MaintenanceTarget).filter(MaintenanceTarget.maintenance_id.in_([m.id for m in found])):
        members.setdefault(row.maintenance_id, set()).add(row.target_id)
    return [Window(m.id, m.reason, m.starts_at, m.ends_at, frozenset(members.get(m.id, ()))) for m in found]


def condition(found: Iterable[Window], target_column, time_column):
    """SQL: the row belongs to one of these windows. Needs at least one."""
    return or_(*(
        and_(target_column.in_(w.targets), time_column >= w.starts_at, time_column < w.ends_at) for w in found))


def covers(found: Iterable[Window], target_id: str, moment: datetime.datetime) -> bool:
    return any(w.starts_at <= moment < w.ends_at and target_id in w.targets for w in found)


def ahead(db: Session, now: Optional[datetime.datetime] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Current and coming maintenance of each monitor, for the pages."""
    result: Dict[str, List[Dict[str, Any]]] = {}
    for w in windows(db, now or datetime.datetime.utcnow()):
        entry = {
            "id": w.id, "reason": w.reason,
            "starts_at": w.starts_at.isoformat() + "Z", "ends_at": w.ends_at.isoformat() + "Z",
        }
        for target_id in w.targets:
            result.setdefault(target_id, []).append(entry)
    return result


def end_problems(db: Session, window: Window, now: datetime.datetime) -> None:
    """
    End the open problems that began in a window that was added late. If a monitor is still down
    after the maintenance, that is a new problem with its own alert.
    """
    for incident in db.query(Incident).filter(
        Incident.target_id.in_(window.targets), Incident.resolved_at.is_(None),
        Incident.started_at >= window.starts_at, Incident.started_at < window.ends_at,
    ):
        incident.resolved_at = max(incident.started_at, min(now, window.ends_at))
