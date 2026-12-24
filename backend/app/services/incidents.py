"""Decides when a failed check becomes an incident with an alert, and when that incident ends."""
import datetime
import logging
from typing import Any, NamedTuple, Optional

from sqlalchemy.orm import Session

from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.target import Target

logger = logging.getLogger(__name__)

#: One missed check is often the network. `retries` more must fail before the alert.
MAX_RETRIES = 10
_SEVERITY = {"up": 0, "warning": 1, "degraded": 1, "critical": 2, "down": 3, "off": 3}


class Transition(NamedTuple):
    previous: str
    downtime_seconds: Optional[float]


def _severity(status: str) -> int:
    return _SEVERITY.get(status, 3)


def retries_of(target: Target, defaults: dict[str, Any]) -> int:
    """Failed checks to wait for after the first one: the monitor's own number, else the general one."""
    for source in (target.config_json or {}, defaults or {}):
        value = source.get("retries")
        if value is None or value == "":
            continue
        try:
            return max(0, min(MAX_RETRIES, int(value)))
        except (TypeError, ValueError):
            logger.warning("Monitor %s: %r is not a number of retries", target.id, value)
    return 0


def record_transition(db: Session, target: Target, status: str, retries: int) -> Optional[Transition]:
    """
    Open or close the incident for the check that was just recorded. Returns what to alert, or None.

    Call it after the heartbeat is flushed. A problem counts when `retries` + 1 checks in a row were
    at least as bad as this one. A recovery counts at once.
    """
    beats = (
        db.query(Heartbeat.status, Heartbeat.checked_at)
        .filter(Heartbeat.target_id == target.id)
        .order_by(Heartbeat.checked_at.desc(), Heartbeat.id.desc())
        .limit(retries + 1)
        .all()
    )
    last = (
        db.query(Incident.to_status).filter(Incident.target_id == target.id)
        .order_by(Incident.id.desc()).first()
    )
    known = last.to_status if last else "up"
    if status == known:
        return None

    now = datetime.datetime.utcnow()
    if status == "up":
        opened = (
            db.query(Incident)
            .filter(Incident.target_id == target.id, Incident.resolved_at.is_(None))
            .order_by(Incident.started_at.desc(), Incident.id.desc()).first()
        )
        downtime = None
        if opened:
            opened.resolved_at = now
            if opened.started_at:
                downtime = (now - opened.started_at).total_seconds()
        db.add(Incident(target_id=target.id, from_status=known, to_status="up", started_at=now, resolved_at=now))
        return Transition(known, downtime)

    if len(beats) <= retries or any(_severity(beat.status) < _severity(status) for beat in beats):
        return None
    # The problem began with the first of these checks, not with the alert.
    db.add(Incident(target_id=target.id, from_status=known, to_status=status, started_at=beats[-1].checked_at))
    return Transition(known, None)
