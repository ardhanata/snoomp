"""Availability over time: per monitor and time bucket, for the Cockpit and the public status pages."""
import datetime
import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import Integer, and_, case, cast, delete, func, insert, literal, not_, select, text
from sqlalchemy.orm import Session

from app.models.heartbeat import Heartbeat
from app.models.heartbeat_hour import HeartbeatHour
from app.models.incident import Incident
from app.models.target import Target
from app.services import maintenance

logger = logging.getLogger(__name__)

HOUR = datetime.timedelta(hours=1)
#: Days on the pages are days in Jakarta.
WIB = datetime.timedelta(hours=7)
WARN = ("warning", "degraded", "critical")
#: Longer than the heartbeats themselves are kept. 80 monitors are 700,000 rows a year.
KEEP = datetime.timedelta(days=400)

#: Period in hours: seconds per bucket. A day comes from the heartbeats, the rest from the hours.
PERIODS = {24: 1800, 168: 3 * 3600, 720: 24 * 3600, 2160: 24 * 3600}


def _epoch(db: Session, column):
    if db.get_bind().dialect.name == "postgresql":
        return func.extract("epoch", column)
    return cast(func.strftime("%s", column), Integer)


def _bucket(db: Session, column, start: datetime.datetime, seconds: int):
    offset = _epoch(db, column) - int(start.replace(tzinfo=datetime.timezone.utc).timestamp())
    if db.get_bind().dialect.name == "postgresql":
        return cast(func.floor(offset / seconds), Integer)
    return cast(offset / seconds, Integer)


def _count(condition):
    return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)


def _heartbeat_columns(windows: List[maintenance.Window]) -> tuple:
    """Checks that count, down, warnings, sum and number of response times, and checks in maintenance."""
    if windows:
        planned = maintenance.condition(windows, Heartbeat.target_id, Heartbeat.checked_at)
        counts = not_(planned)
        checks, planned_checks = _count(counts), _count(planned)
    else:
        counts, checks, planned_checks = literal(True), func.count(), literal(0)
    answered = and_(counts, Heartbeat.status != "down", Heartbeat.response_time_ms > 0)
    return (
        checks, _count(and_(counts, Heartbeat.status == "down")), _count(and_(counts, Heartbeat.status.in_(WARN))),
        func.coalesce(func.sum(case((answered, Heartbeat.response_time_ms), else_=0.0)), 0.0), _count(answered),
        planned_checks,
    )


def _hour_columns() -> tuple:
    return tuple(func.sum(c) for c in (
        HeartbeatHour.checks, HeartbeatHour.down, HeartbeatHour.warn, HeartbeatHour.ms_sum, HeartbeatHour.ms_count,
        HeartbeatHour.planned))


# -- hourly counts ---------------------------------------------------------------------------
def update_hours(db: Session, now: Optional[datetime.datetime] = None) -> int:
    """
    Count the heartbeats since the last run, one day at a time. The first run counts all of them.

    The last counted hour and the one before are counted again: they were not complete.
    """
    now = now or datetime.datetime.utcnow()
    last = db.execute(select(func.max(HeartbeatHour.hour))).scalar()
    start = last - HOUR if last else db.execute(select(func.min(Heartbeat.checked_at))).scalar()
    if start is None:
        return 0
    written = _count_hours(db, start, now)
    db.execute(delete(HeartbeatHour).where(HeartbeatHour.hour < now - KEEP))
    db.commit()
    return written


#: Advisory lock key serializing hourly rollup writes across PostgreSQL workers.
_COUNT_HOURS_LOCK_ID = 7_369_100_001


def _count_hours(db: Session, start: datetime.datetime, now: datetime.datetime) -> int:
    start = start.replace(minute=0, second=0, microsecond=0)
    is_postgres = getattr(db.get_bind().dialect, "name", None) == "postgresql"
    written = 0
    while start <= now:
        end = start + datetime.timedelta(days=1)
        if is_postgres:
            db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _COUNT_HOURS_LOCK_ID})
        bucket = _bucket(db, Heartbeat.checked_at, start, 3600).label("bucket")
        rows = db.execute(
            select(Heartbeat.target_id, bucket, *_heartbeat_columns(maintenance.windows(db, start, end)))
            .where(Heartbeat.checked_at >= start, Heartbeat.checked_at < end)
            .group_by(Heartbeat.target_id, bucket)
        ).all()
        db.execute(delete(HeartbeatHour).where(HeartbeatHour.hour >= start, HeartbeatHour.hour < end))
        if rows:
            db.execute(insert(HeartbeatHour), [
                {"target_id": r[0], "hour": start + HOUR * r[1], "checks": r[2], "down": r[3], "warn": r[4],
                 "ms_sum": float(r[5]), "ms_count": r[6], "planned": r[7]} for r in rows])
        db.commit()
        written += len(rows)
        start = end
    return written


def recount(db: Session, start: datetime.datetime, end: datetime.datetime) -> None:
    """Count these hours again, because maintenance was added or deleted after the fact."""
    # Hours whose heartbeats are deleted cannot be counted again; they stay as they are.
    oldest = db.execute(select(func.min(Heartbeat.checked_at))).scalar()
    if oldest is None:
        return
    if oldest > start:
        start = oldest.replace(minute=0, second=0, microsecond=0) + HOUR
    if start < end:
        _count_hours(db, start, end)


def update_hours_job() -> None:
    """Scheduled job."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        update_hours(db)
    except Exception as exc:  # noqa: BLE001 — the next run counts the same hours
        db.rollback()
        logger.error("Counting heartbeats per hour failed: %s: %s", type(exc).__name__, exc)
    finally:
        db.close()


# -- buckets ---------------------------------------------------------------------------------
def buckets(
    db: Session, start: datetime.datetime, seconds: int, count: int,
    target_ids: Optional[Iterable[str]] = None, from_heartbeats: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """
    Per monitor: share of checks that were down and share with a warning in each bucket (None
    without checks), average response time, and the totals of the whole period. Checks in planned
    maintenance do not count; `planned` marks the buckets that have nothing else.
    """
    model, column, columns = (
        (Heartbeat, Heartbeat.checked_at, _heartbeat_columns(
            maintenance.windows(db, start, start + datetime.timedelta(seconds=seconds * count)))) if from_heartbeats
        else (HeartbeatHour, HeartbeatHour.hour, _hour_columns())
    )
    bucket = _bucket(db, column, start, seconds).label("bucket")
    query = select(model.target_id, bucket, *columns).where(
        column >= start, column < start + datetime.timedelta(seconds=seconds * count))
    if target_ids is not None:
        query = query.where(model.target_id.in_(list(target_ids)))
    found: Dict[str, Dict[str, Any]] = {}
    for target, index, checks, down, warn, ms_sum, ms_count, planned in db.execute(query.group_by(model.target_id, bucket)):
        item = found.setdefault(target, {
            "down": [None] * count, "warn": [None] * count, "ms": [None] * count, "planned": [False] * count,
            "checks": 0, "failed": 0})
        if not checks:
            item["planned"][index] = bool(planned)
            continue
        item["down"][index] = round(down / checks, 3)
        item["warn"][index] = round(warn / checks, 3)
        item["ms"][index] = round(float(ms_sum) / ms_count, 1) if ms_count else None
        item["checks"] += int(checks)
        item["failed"] += int(down)
    return found


def period_start(hours: int, now: datetime.datetime) -> Tuple[datetime.datetime, int, int]:
    """Start, seconds per bucket and number of buckets; the last bucket is the current one."""
    seconds = PERIODS[hours]
    epoch = datetime.datetime(1970, 1, 1) - WIB
    current = epoch + datetime.timedelta(seconds=(now - epoch).total_seconds() // seconds * seconds)
    count = hours * 3600 // seconds
    return current - datetime.timedelta(seconds=seconds * (count - 1)), seconds, count


def availability(found: Dict[str, Dict[str, Any]], target_ids: Optional[Iterable[str]] = None) -> Optional[float]:
    """
    Availability of a group of monitors, in percent. All pages and reports use this rule:

    a check counts against it only if the monitor was down. A warning or a critical limit does not,
    because the monitor answered. Every monitor has the same weight, whatever its check interval.
    """
    shares = [
        1 - item["failed"] / item["checks"] for target, item in found.items()
        if item["checks"] and (target_ids is None or target in target_ids)
    ]
    return sum(shares) / len(shares) * 100 if shares else None


def period(db: Session, hours: int, now: Optional[datetime.datetime] = None) -> Dict[str, Dict[str, Any]]:
    """`buckets` for one of the PERIODS, up to now."""
    start, seconds, count = period_start(hours, now or datetime.datetime.utcnow())
    return buckets(db, start, seconds, count, from_heartbeats=hours == 24)


def months(db: Session, count: int, now: Optional[datetime.datetime] = None) -> List[Dict[str, Any]]:
    """Availability per calendar month in Jakarta, oldest first. None in a month without checks."""
    first = ((now or datetime.datetime.utcnow()) + WIB).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    starts = [first]
    for _ in range(count - 1):
        starts.insert(0, (starts[0] - datetime.timedelta(days=1)).replace(day=1))
    after = (first + datetime.timedelta(days=32)).replace(day=1)
    existing = {row.id for row in db.query(Target.id)}
    result = []
    for start, end in zip(starts, starts[1:] + [after]):
        found = buckets(db, start - WIB, int((end - start).total_seconds()), 1)
        found = {target: item for target, item in found.items() if target in existing}
        times = [item["ms"][0] for item in found.values() if item["ms"][0] is not None]
        value = availability(found)
        result.append({
            "period": f"{start:%Y-%m}",
            "label": f"{start:%b}",
            "uptime_pct": None if value is None else round(value, 3),
            "checks": sum(item["checks"] for item in found.values()),
            "avg_response_ms": round(sum(times) / len(times), 1) if times else None,
        })
    return result


# -- problems --------------------------------------------------------------------------------
def problems(
    db: Session, since: datetime.datetime, target_ids: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Problems that began after `since` or are still open, newest first.

    Only the last of several problems in a row gets an end when the monitor recovers. The others
    ended when the next one began. Problems in planned maintenance are not in the list.
    """
    planned = maintenance.windows(db, since)
    newest = select(func.max(Incident.id)).group_by(Incident.target_id)
    query = select(Incident).where(
        (Incident.started_at >= since) | (Incident.resolved_at.is_(None) & Incident.id.in_(newest)))
    if target_ids is not None:
        query = query.where(Incident.target_id.in_(list(target_ids)))
    later: Dict[str, datetime.datetime] = {}
    found = []
    for incident in db.execute(query.order_by(Incident.started_at.desc(), Incident.id.desc())).scalars():
        ends = [e for e in (incident.resolved_at, later.get(incident.target_id)) if e]
        end = min(ends) if ends else None
        later[incident.target_id] = incident.started_at
        if incident.to_status in ("up", "off") or maintenance.covers(planned, incident.target_id, incident.started_at):
            continue
        found.append({
            "target_id": incident.target_id, "status": incident.to_status, "cause": incident.cause,
            "started_at": incident.started_at.isoformat() + "Z", "ended_at": end.isoformat() + "Z" if end else None,
        })
    return found


# -- cache -----------------------------------------------------------------------------------
_cache: Dict[Any, Tuple[float, Any]] = {}
_locks: Dict[Any, Tuple[threading.Lock, int]] = {}
_guard = threading.Lock()
_generation = 0


def clear_cache() -> None:
    """After a change that the pages must show at once."""
    global _generation
    with _guard:
        _generation += 1
        _cache.clear()


def cached(key: Any, seconds: float, load: Callable[[], Any]) -> Any:
    """Many open pages ask for the same history; one of them reads it and the others wait."""
    with _guard:
        now = time.monotonic()
        for old in [k for k, (until, _) in list(_cache.items()) if until < now]:
            _cache.pop(old, None)
        for old_key, (_, waiters) in list(_locks.items()):
            if old_key != key and old_key not in _cache and waiters == 0:
                _locks.pop(old_key, None)
        lock, waiters = _locks.get(key) or (threading.Lock(), 0)
        _locks[key] = (lock, waiters + 1)
    try:
        with lock:
            with _guard:
                hit = _cache.get(key)
                if hit and hit[0] >= time.monotonic():
                    return hit[1]
                gen = _generation
            value = load()
            with _guard:
                if _generation == gen:
                    _cache[key] = (time.monotonic() + seconds, value)
            return value
    finally:
        with _guard:
            cur_lock, waiters = _locks.get(key, (lock, 1))
            if waiters <= 1 and key not in _cache and cur_lock is lock:
                _locks.pop(key, None)
            elif cur_lock is lock:
                _locks[key] = (lock, waiters - 1)
