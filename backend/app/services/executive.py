"""Figures of the Executive summary: each system against its SLA in one period, and the period before."""
import datetime
import logging
from typing import Any, Dict, List, NamedTuple, Optional

from sqlalchemy.orm import Session

from app.models.target import Target, system_of
from app.services import findings, hcp_sync, history
from app.services.settings_store import get_section

logger = logging.getLogger(__name__)

DAY = 86400
LONGEST = 5


class Period(NamedTuple):
    label: str
    start: datetime.datetime
    seconds: int
    count: int
    now: datetime.datetime

    @property
    def end(self) -> datetime.datetime:
        return min(self.now, self.start + datetime.timedelta(seconds=self.seconds * self.count))


def period_of(name: str, now: Optional[datetime.datetime] = None) -> Period:
    """
    7d, 30d, 90d, year, or q1 to q4. A quarter is the latest one that has begun. Raises ValueError.

    Quarters and years are those of Jakarta; the current one ends today.
    """
    now = now or datetime.datetime.utcnow()
    if name in ("7d", "30d", "90d"):
        hours = int(name[:-1]) * 24
        return Period(f"the last {name[:-1]} days", *history.period_start(hours, now), now)
    local = now + history.WIB
    if name == "year":
        first, after, label, seconds = local.replace(month=1, day=1), None, f"{local.year}", 7 * DAY
    elif name in ("q1", "q2", "q3", "q4"):
        quarter = int(name[1])
        month = quarter * 3 - 2
        year = local.year if month <= local.month else local.year - 1
        first = local.replace(year=year, month=month, day=1)
        after = (first + datetime.timedelta(days=95)).replace(day=1)
        label, seconds = f"quarter {quarter} of {year}", DAY
    else:
        raise ValueError("period must be 7d, 30d, 90d, year or q1 to q4")
    first = first.replace(hour=0, minute=0, second=0, microsecond=0)
    until = local if after is None else min(local, after.replace(hour=0, minute=0, second=0, microsecond=0))
    count = max(1, -(-int((until - first).total_seconds()) // seconds))
    return Period(label, first - history.WIB, seconds, count, now)


def _mean(items: List[Dict[str, Any]], key: str, index: int) -> Optional[float]:
    known = [item[key][index] for item in items if item[key][index] is not None]
    return sum(known) / len(known) if known else None


def _group(ids: List[str], now: Dict[str, Any], before: Dict[str, Any], period: Period) -> Dict[str, Any]:
    items = [now[i] for i in ids if i in now]
    availability = history.availability(now, ids)
    # Time that was watched: Snoomp may have started, or a monitor may have been added, inside the period.
    watched = sum(
        min(sum(v is not None for v in item["down"]) * period.seconds, (period.end - period.start).total_seconds())
        for item in items) / len(items) if items else 0
    down = [_mean(items, "down", i) for i in range(period.count)]
    return {
        "availability": None if availability is None else round(availability, 3),
        "previous": None if (old := history.availability(before, ids)) is None else round(old, 3),
        "watched_minutes": round(watched / 60, 1),
        "down": [None if v is None else round(v, 4) for v in down],
        "warn": [None if (v := _mean(items, "warn", i)) is None else round(v, 4) for i in range(period.count)],
        "ms": [None if (v := _mean(items, "ms", i)) is None else round(v, 1) for i in range(period.count)],
    }


def _outages(db: Session, period: Period, names: Dict[str, str], systems: Dict[str, str]) -> Dict[str, Any]:
    def moment(text: str) -> datetime.datetime:
        return datetime.datetime.fromisoformat(text.rstrip("Z"))

    starts = [0] * period.count
    found = []
    for p in history.problems(db, period.start, list(names)):
        began = moment(p["started_at"])
        if p["status"] != "down" or not period.start <= began < period.end:
            continue
        starts[min(period.count - 1, int((began - period.start).total_seconds() // period.seconds))] += 1
        ended = moment(p["ended_at"]) if p["ended_at"] else None
        found.append({
            "target_id": p["target_id"], "name": names[p["target_id"]], "system": systems[p["target_id"]],
            "started_at": p["started_at"], "ended_at": p["ended_at"], "cause": p["cause"], "open": ended is None,
            "minutes": round(((ended or period.now) - began).total_seconds() / 60, 1),
        })
    closed = [o["minutes"] for o in found if not o["open"]]
    longest = sorted(found, key=lambda o: -o["minutes"])[:LONGEST]
    findings.add_to(db, longest)
    return {
        "count": len(found), "per_slot": starts,
        "mean_minutes": round(sum(closed) / len(closed), 1) if closed else None,
        "longest": longest,
    }


def _core_systems() -> List[Dict[str, str]]:
    try:
        from app.coresystem import service
        return service.status_now()
    except Exception as exc:  # noqa: BLE001 — AppMan must not take this page down
        logger.warning("Core System status is not available: %s", type(exc).__name__)
        return []


def summary(db: Session, name: str, now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    period = period_of(name, now)
    targets = db.query(Target).filter(Target.enabled.is_(True)).all()
    systems: Dict[str, List[str]] = {}
    system_name = {}
    for target in targets:
        system_name[target.id] = system_of(target.tags) or ""
        systems.setdefault(system_name[target.id], []).append(target.id)
    ids = [t.id for t in targets]

    current = history.buckets(db, period.start, period.seconds, period.count, ids)
    length = datetime.timedelta(seconds=period.seconds * period.count)
    before = history.buckets(db, period.start - length, period.seconds, period.count, ids)
    everything = _group(ids, current, before, period)
    everything["previous_down"] = [
        None if (v := _mean(list(before.values()), "down", i)) is None else round(v, 4) for i in range(period.count)]
    return {
        "period": name, "label": period.label,
        "start": period.start.isoformat() + "Z", "end": period.end.isoformat() + "Z",
        "bucket_seconds": period.seconds, "bucket_count": period.count,
        "sla": get_section("sla", db)["normal"],
        "all": everything,
        "systems": [{"tag": tag, "monitors": members, **_group(members, current, before, period)}
                    for tag, members in systems.items()],
        "outages": _outages(db, period, {t.id: t.name for t in targets}, system_name),
        "hcp": hcp_sync.overview(db),
        "core_systems": _core_systems(),
    }


def outages(db: Session, name: str) -> Dict[str, Any]:
    """Outages of the active monitors in a period, for the report."""
    targets = db.query(Target).filter(Target.enabled.is_(True)).all()
    return _outages(db, period_of(name), {t.id: t.name for t in targets}, {t.id: system_of(t.tags) or "" for t in targets})


def monitor_availability(db: Session, name: str) -> Dict[str, float]:
    """Availability of each monitor in a period, for the report."""
    period = period_of(name)
    found = history.buckets(db, period.start, period.seconds, period.count)
    return {target: history.availability({target: item}) for target, item in found.items()}
