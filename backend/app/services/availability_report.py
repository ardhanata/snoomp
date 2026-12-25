"""Availability of one monitor over a period, for its report on the page and as a PDF."""
import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func, not_
from sqlalchemy.orm import Session

from app.models.heartbeat import Heartbeat
from app.models.heartbeat_hour import HeartbeatHour
from app.services import history, maintenance

#: Outages with their details in the report. The count has all of them.
LISTED = 100
#: An outage that began long before the period can end in it.
_LOOK_BACK = history.KEEP


def _moment(text: Optional[str]) -> Optional[datetime.datetime]:
    return datetime.datetime.fromisoformat(text.rstrip("Z")) if text else None


def _iso(moment: Optional[datetime.datetime]) -> Optional[str]:
    return moment.isoformat() + "Z" if moment else None


def _slow_response(db: Session, target_id: str, start: datetime.datetime, windows) -> Optional[float]:
    """95% of the responses were faster than this. The database sorts them."""
    query = db.query(Heartbeat.response_time_ms).filter(
        Heartbeat.target_id == target_id, Heartbeat.checked_at >= start, Heartbeat.status != "down", Heartbeat.response_time_ms > 0)
    if windows:
        query = query.filter(not_(maintenance.condition(windows, Heartbeat.target_id, Heartbeat.checked_at)))
    count = query.count()
    return query.order_by(Heartbeat.response_time_ms).offset(min(count - 1, int(count * 0.95))).limit(1).scalar() if count else None


def _error(db: Session, target_id: str, began: datetime.datetime, ended: Optional[datetime.datetime]) -> Optional[str]:
    query = db.query(Heartbeat.error).filter(
        Heartbeat.target_id == target_id, Heartbeat.checked_at >= began - datetime.timedelta(seconds=1),
        Heartbeat.status == "down", Heartbeat.error.isnot(None))
    if ended:
        query = query.filter(Heartbeat.checked_at < ended)
    return query.order_by(Heartbeat.checked_at).limit(1).scalar()


def build(db: Session, target_id: str, hours: int, now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """
    `hours` is one of history.PERIODS. The figures come from the same counts, and the outages from
    the same list, as on all other pages. Without checks the availability is None, never 100%.
    """
    now = now or datetime.datetime.utcnow()
    start, seconds, count = history.period_start(hours, now)
    recent = hours == 24
    item = history.buckets(db, start, seconds, count, [target_id], from_heartbeats=recent).get(target_id)
    availability = history.availability({target_id: item}) if item else None
    windows = maintenance.windows(db, start, now, target_id)

    hour_rows = db.query(HeartbeatHour).filter(HeartbeatHour.target_id == target_id, HeartbeatHour.hour >= start)
    if recent:
        watched = sum(v is not None for v in item["down"]) * seconds if item else 0
        planned = db.query(func.count()).select_from(Heartbeat).filter(
            Heartbeat.target_id == target_id, Heartbeat.checked_at >= start,
            maintenance.condition(windows, Heartbeat.target_id, Heartbeat.checked_at)).scalar() if windows else 0
    else:
        watched = hour_rows.filter(HeartbeatHour.checks > 0).count() * 3600
        planned = hour_rows.with_entities(func.sum(HeartbeatHour.planned)).scalar() or 0
    watched = min(watched, (now - start).total_seconds())
    since = db.query(func.min(HeartbeatHour.hour)).filter(HeartbeatHour.target_id == target_id).scalar()

    outages: List[Dict[str, Any]] = []
    for p in history.problems(db, start - _LOOK_BACK, [target_id]):
        began, ended = _moment(p["started_at"]), _moment(p["ended_at"])
        if p["status"] == "down" and (ended is None or ended > start):
            outages.append({"began": began, "ended": ended, "cause": p["cause"]})
    lengths = [(o["ended"] - o["began"]).total_seconds() for o in outages if o["ended"]]
    downtime = watched * (100 - availability) / 100 if availability is not None else 0
    slow = _slow_response(db, target_id, start, windows)
    known = [(ms, i) for i, ms in enumerate(item["ms"]) if ms is not None] if item else []

    return {
        "target_id": target_id,
        "range_hours": hours,
        "total_checks": item["checks"] if item else 0,
        "maintenance_checks": int(planned),
        "uptime_pct": None if availability is None else round(availability, 4),
        "downtime_pct": None if availability is None else round(100 - availability, 4),
        "total_downtime_sec": round(downtime),
        "failures": len(outages),
        "mttr_min": round(sum(lengths) / len(lengths) / 60, 1) if lengths else None,
        "mtbf_hours": round((watched - downtime) / 3600 / len(outages)) if outages else None,
        "avg_response_ms": round(sum(ms for ms, _ in known) / len(known), 1) if known else None,
        "p95_response_ms": None if slow is None else round(slow, 1),
        # Only if the monitor is younger than the period
        "data_since": _iso(since) if since and since > start + datetime.timedelta(hours=max(1, seconds // 3600)) else None,
        "bucket_ms": seconds * 1000,
        "timeline": [{
            "start": _iso(start + datetime.timedelta(seconds=seconds * i)),
            "uptime_pct": None if not item or item["down"][i] is None else round((1 - item["down"][i]) * 100, 3),
            "avg_latency": item["ms"][i] if item else None,
        } for i in range(count)],
        "outages": [{
            "started": _iso(o["began"]), "ended": _iso(o["ended"]), "cause": o["cause"],
            "error": _error(db, target_id, o["began"], o["ended"]),
        } for o in outages[:LISTED]],
    }
