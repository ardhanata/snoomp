import datetime as dt
from typing import Any, Iterable

from sqlalchemy import case, func, not_, select, union_all
from sqlalchemy.orm import Session
from app.models.target import Target
from app.models.heartbeat import Heartbeat
from app.models.metrics import SystemMetrics
from app.services import maintenance

_METRIC_TYPES = frozenset({"snmp", "ssh", "winrm", "push", "db", "mongodb", "redis", "http"})

# Monitors per statement in _latest_rows.
_CHUNK = 100


def _latest_rows(db: Session, target_ids: Iterable[str], model: Any, columns: tuple, limit: int) -> dict[str, list]:
    """
    Newest `limit` rows of each monitor, newest first, keyed by monitor id.

    One small index lookup per monitor, sent together. A window function over the table
    would read every monitor's whole history instead.
    """
    ids = list(target_ids)
    found: dict[str, list] = {}
    for start in range(0, len(ids), _CHUNK):
        newest = [
            select(
                select(model.target_id, model.checked_at, *columns)
                .where(model.target_id == target_id)
                .order_by(model.checked_at.desc())
                .limit(limit)
                .subquery()
            )
            for target_id in ids[start:start + _CHUNK]
        ]
        for row in db.execute(union_all(*newest)):
            found.setdefault(row.target_id, []).append(row)
    for rows in found.values():
        rows.sort(key=lambda r: r.checked_at, reverse=True)
    return found


def recent_heartbeats(db: Session, target_ids: Iterable[str], limit: int = 30) -> dict[str, list]:
    return _latest_rows(
        db, target_ids, Heartbeat, (Heartbeat.status, Heartbeat.response_time_ms, Heartbeat.error), limit
    )


def uptime_24h(db: Session, target_ids: Iterable[str]) -> dict[str, float]:
    """
    Percentage of checks in the last 24 hours that were not down. Checks in planned maintenance do
    not count, and monitors without checks are absent.
    """
    cutoff = dt.datetime.utcnow() - dt.timedelta(hours=24)
    windows = maintenance.windows(db, cutoff)
    counts = [not_(maintenance.condition(windows, Heartbeat.target_id, Heartbeat.checked_at))] if windows else []
    rows = db.execute(
        select(
            Heartbeat.target_id,
            func.count().label("checks"),
            func.sum(case((Heartbeat.status != "down", 1), else_=0)).label("up"),
        )
        .where(Heartbeat.target_id.in_(list(target_ids)), Heartbeat.checked_at >= cutoff, *counts)
        .group_by(Heartbeat.target_id)
    )
    return {row.target_id: round(row.up / row.checks * 100, 2) for row in rows}


def latest_resources(db: Session) -> dict[str, dict[str, Any]]:
    """CPU, memory and disk use of each host that reported in the last hour, and the limits that apply."""
    from app.services import thresholds
    from app.services.settings_store import get_section

    hosts = [t for t in db.query(Target).filter(Target.enabled.is_(True))
             if (t.type or "").lower() in thresholds.RESOURCE_METRIC_TYPES]
    if not hosts:
        return {}
    limits = get_section("thresholds", db)
    rows = _latest_rows(db, [t.id for t in hosts], SystemMetrics,
                        (SystemMetrics.cpu_percent, SystemMetrics.mem_percent, SystemMetrics.disk_percent), 1)
    oldest = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
    found = {}
    for t in hosts:
        row = rows.get(t.id, [None])[0]
        if row is None:
            continue
        at = row.checked_at if row.checked_at.tzinfo else row.checked_at.replace(tzinfo=dt.timezone.utc)
        if at < oldest:
            continue
        limit = thresholds.resolve(t.config_json, limits)
        found[t.id] = {
            key: {"value": max(0.0, round(value, 1)), "warn": limit[f"{key}_warn"], "crit": limit[f"{key}_crit"]}
            for key, value in (("cpu", row.cpu_percent), ("mem", row.mem_percent), ("disk", row.disk_percent))
            if value is not None
        }
    return found


def compile_initial_data(db: Session) -> list:
    targets_list = db.query(Target).all()
    ids = [t.id for t in targets_list]
    recent = recent_heartbeats(db, ids)
    planned = maintenance.ahead(db)
    uptime = uptime_24h(db, ids)
    metric_rows = _latest_rows(
        db, [t.id for t in targets_list if t.type.lower() in _METRIC_TYPES], SystemMetrics,
        (SystemMetrics.details_json, SystemMetrics.cpu_percent, SystemMetrics.mem_percent,
         SystemMetrics.disk_percent, SystemMetrics.uptime),
        1,
    )

    initial_data = []
    for t in targets_list:
        beats = recent.get(t.id, [])
        latest_hb = beats[0] if beats else None

        # Latest metrics for SNMP/SSH/DBs/HTTP
        metrics = None
        if t.id in metric_rows:
            latest_metric = metric_rows[t.id][0]
            metrics = latest_metric.details_json or {
                "cpu_percent": latest_metric.cpu_percent,
                "mem_percent": latest_metric.mem_percent,
                "disk_percent": latest_metric.disk_percent,
                "uptime": latest_metric.uptime
            }

        item = t.to_dict()
        item["status"] = latest_hb.status if latest_hb else "down" if t.enabled else "off"
        item["response_time_ms"] = latest_hb.response_time_ms if latest_hb else 0.0
        item["error"] = latest_hb.error if latest_hb else None
        item["metrics"] = metrics
        # Current and coming; the page compares the times itself, so it needs no message at the start.
        item["maintenance"] = planned.get(t.id, [])
        item["uptime_24h"] = uptime.get(t.id, 0.0)
        # Recent 30 heartbeats for sidebar mini bars
        item["recent_heartbeats"] = [{"status": h.status} for h in reversed(beats)]
        initial_data.append(item)
    return initial_data
