"""Decides when a failed check becomes an incident with an alert, and when that incident ends."""
import datetime
import logging
from typing import Any, NamedTuple, Optional

from sqlalchemy import not_
from sqlalchemy.orm import Session

from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.target import Target
from app.services import maintenance

logger = logging.getLogger(__name__)

#: One missed check is often the network. `retries` more must fail before the alert.
MAX_RETRIES = 99
#: Checks with a longer time between them are not in a row; for slow monitors, three intervals.
_BREAK = datetime.timedelta(minutes=15)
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


def end_open(db: Session, target_id: str, moment: Optional[datetime.datetime] = None) -> None:
    """End what is still open: the next problem took its place, or nobody watches the monitor now."""
    moment = moment or datetime.datetime.utcnow()
    for incident in db.query(Incident).filter(Incident.target_id == target_id, Incident.resolved_at.is_(None)):
        incident.resolved_at = max(moment, incident.started_at)


def _in_a_row(beats, interval: int, floor: Optional[datetime.datetime]) -> list:
    """
    The newest checks without a break. After a pause, maintenance or a stop of Snoomp the count starts
    again, or an old failure would confirm a new one and move the start of the incident back.
    """
    longest = max(datetime.timedelta(seconds=3 * interval), _BREAK)
    row = []
    for beat in beats:
        if (floor and beat.checked_at < floor) or (row and row[-1].checked_at - beat.checked_at > longest):
            break
        row.append(beat)
    return row


def record_transition(db: Session, target: Target, status: str, retries: int) -> Optional[Transition]:
    """
    Open or close the incident for the check that was just recorded. Returns what to alert, or None.

    Call it after the heartbeat is flushed. A problem counts when `retries` + 1 checks in a row were
    at least as bad as this one. A recovery counts at once. Checks in planned maintenance open no
    incident: a monitor that is still down afterwards is a new problem from that moment.
    """
    now = datetime.datetime.utcnow()
    # One check of a monitor at a time from here to the commit. Two that end together would both find no
    # open incident and send the alert twice. key_share: both already hold that lock from their heartbeat.
    db.query(Target.id).filter(Target.id == target.id).with_for_update(key_share=True).first()
    # The checks before a problem are at most this old: as many as `retries`, once a day at the slowest.
    windows = maintenance.windows(db, now - datetime.timedelta(days=30), now, target.id)
    if status != "up" and maintenance.covers(windows, target.id, now):
        return None
    beats = db.query(Heartbeat.status, Heartbeat.checked_at).filter(Heartbeat.target_id == target.id)
    if windows:
        beats = beats.filter(not_(maintenance.condition(windows, Heartbeat.target_id, Heartbeat.checked_at)))
    beats = (
        beats.order_by(Heartbeat.checked_at.desc(), Heartbeat.id.desc())
        .limit(retries + 1)
        .all()
    )
    last = (
        db.query(Incident.to_status, Incident.resolved_at).filter(Incident.target_id == target.id)
        .order_by(Incident.id.desc()).first()
    )
    window_end = max((w.ends_at for w in windows if w.ends_at <= now), default=None)
    paused_at = last.resolved_at if last and last.to_status != "up" and last.resolved_at is not None else None
    floor = max((t for t in (window_end, paused_at) if t is not None), default=None)
    beats = _in_a_row(beats, target.check_interval or 60, floor)
    # A problem that ended without a recovery belongs to a monitor that was paused: start again.
    known = last.to_status if last and (last.to_status == "up" or last.resolved_at is None) else "up"
    if status == known:
        return None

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
    began = beats[-1].checked_at
    end_open(db, target.id, began)
    db.add(Incident(target_id=target.id, from_status=known, to_status=status, started_at=began))
    return Transition(known, None)
