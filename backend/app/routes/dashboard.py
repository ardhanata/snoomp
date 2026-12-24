import datetime
import json
import logging
import redis
import os
from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.orm import Session
from sqlalchemy import func, case
from typing import List, Optional, Dict, Any

from app.database import get_db
from app.models.target import Target
from app.models.heartbeat import Heartbeat
from app.models.metrics import SystemMetrics
from app.models.incident import Incident
from app.auth.security import require_viewer, require_editor
from app.services import thresholds as threshold_service
from app.services import history, watchdog
from app.services.dashboard import latest_resources, recent_heartbeats
from app.services.push import PUSH_RECEIVED_MSG, read_metric
from app.services.settings_store import get_section
from app.services.utilization_report import get_target_utilization_report
from app.websockets import publish_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/dashboard", tags=["Dashboard"])

@router.get("/stats", dependencies=[Depends(require_viewer)])
def get_stats(db: Session = Depends(get_db)):
    """Returns aggregated stats for all monitor targets."""
    targets = db.query(Target).all()
    
    total = len(targets)
    active = sum(1 for t in targets if t.enabled)
    paused = total - active
    
    # We find the latest status of each enabled target
    up_count = 0
    down_count = 0
    warning_count = 0
    critical_count = 0
    
    latest = recent_heartbeats(db, [t.id for t in targets if t.enabled], limit=1)
    for t in targets:
        if not t.enabled:
            continue

        if t.id in latest:
            status = latest[t.id][0].status.lower()
            if status == "up":
                up_count += 1
            elif status == "down":
                down_count += 1
            elif status == "warning":
                warning_count += 1
            elif status == "critical":
                critical_count += 1
        else:
            # If no heartbeat, default to down/unknown
            down_count += 1
            
    return {
        "total_targets": total,
        "active_targets": active,
        "paused_targets": paused,
        "status_summary": {
            "up": up_count,
            "down": down_count,
            "warning": warning_count,
            "critical": critical_count
        },
        "monitoring": watchdog.status(db).to_dict(),
    }

#: Hard ceiling on rows returned in one call, whatever the caller asks for.
_MAX_HEARTBEAT_ROWS = 5000
# A chart is an SVG path with one coordinate pair per point; past a few hundred
# points the browser pays far more than the extra detail is worth. A 24h window
# at a 10s check interval is 8,640 rows.
_MAX_METRIC_POINTS = 500
_MAX_INCIDENTS = 500


@router.get("/targets/{target_id}/heartbeats", dependencies=[Depends(require_viewer)])
def get_target_heartbeats(
    target_id: str,
    limit: int = 50,
    hours: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """
    Heartbeats for one monitor, newest-first internally and returned oldest-first.

    `hours` filters server-side. Without it, callers wanting a time window had
    to guess a row count from the check interval and discard the overshoot
    client-side — a 90-day report pulled ~130k rows to render a few hundred.

    `limit` still applies as a safety ceiling in both modes.
    """
    query = db.query(Heartbeat).filter(Heartbeat.target_id == target_id)

    if hours is not None:
        hours = max(1, min(hours, 24 * 400))
        cutoff = datetime.datetime.utcnow() - datetime.timedelta(hours=hours)
        query = query.filter(Heartbeat.checked_at >= cutoff)

    effective_limit = max(1, min(limit, _MAX_HEARTBEAT_ROWS))
    heartbeats = query.order_by(Heartbeat.checked_at.desc()).limit(effective_limit).all()

    return [hb.to_dict() for hb in reversed(heartbeats)]

@router.get("/targets/{target_id}/metrics", dependencies=[Depends(require_viewer)])
def get_target_metrics(target_id: str, hours: int = 24, db: Session = Depends(get_db)):
    """Returns system metrics time-series (CPU, RAM, Disk) for SNMP/SSH/DB monitors."""
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
    
    raw_metrics = (
        db.query(SystemMetrics)
        .filter(SystemMetrics.target_id == target_id)
        .filter(SystemMetrics.checked_at >= since)
        .order_by(SystemMetrics.checked_at.asc())
        .all()
    )
    if not raw_metrics:
        return []

    if hours <= 24:
        # Short windows stay raw while they are small enough to render cheaply;
        # only a dense series gets bucketed, sized so the result lands near the cap.
        if len(raw_metrics) <= _MAX_METRIC_POINTS:
            return [m.to_dict() for m in raw_metrics]
        bucket_seconds = max(60, (hours * 3600) // _MAX_METRIC_POINTS)
    else:
        # Downsample metrics for multi-day timeframes (1h buckets for 7d, 6h buckets for 30d)
        bucket_seconds = 3600 if hours <= 168 else 21600
    buckets: Dict[int, Dict[str, List[float]]] = {}
    for m in raw_metrics:
        if not m.checked_at:
            continue
        ts = m.checked_at.timestamp()
        bucket_ts = int(ts // bucket_seconds) * bucket_seconds
        if bucket_ts not in buckets:
            buckets[bucket_ts] = {"cpus": [], "mems": [], "disks": [], "details": {}}
        if m.cpu_percent is not None: buckets[bucket_ts]["cpus"].append(max(0.0, m.cpu_percent))
        if m.mem_percent is not None: buckets[bucket_ts]["mems"].append(max(0.0, m.mem_percent))
        if m.disk_percent is not None: buckets[bucket_ts]["disks"].append(max(0.0, m.disk_percent))

        # Carry the numeric fields out of details_json through the bucketing.
        # Database monitors chart from these (connections, cache hit ratio,
        # ops/sec, database size); without this they simply vanish the moment
        # the user switches from 24h to 7d.
        for k, v in (m.details_json or {}).items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            buckets[bucket_ts]["details"].setdefault(k, []).append(float(v))

    result = []
    for b_ts in sorted(buckets.keys()):
        b = buckets[b_ts]
        dt_str = datetime.datetime.fromtimestamp(b_ts, tz=datetime.timezone.utc).isoformat()
        result.append({
            "id": b_ts,
            "target_id": target_id,
            "checked_at": dt_str,
            "cpu_percent": round(sum(b["cpus"]) / len(b["cpus"]), 1) if b["cpus"] else None,
            "mem_percent": round(sum(b["mems"]) / len(b["mems"]), 1) if b["mems"] else None,
            "disk_percent": round(sum(b["disks"]) / len(b["disks"]), 1) if b["disks"] else None,
            "details_json": {
                k: round(sum(vals) / len(vals), 2)
                for k, vals in b["details"].items() if vals
            },
        })
    return result

def _month_starts(count: int, now: datetime.datetime) -> List[datetime.datetime]:
    """The first instant of each of the last `count` months, oldest first."""
    anchor = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    starts = []
    for _ in range(count):
        starts.append(anchor)
        # Step back one month by landing on the previous month's last day.
        anchor = (anchor - datetime.timedelta(days=1)).replace(day=1)
    return list(reversed(starts))


@router.get("/sla-trend", dependencies=[Depends(require_viewer)])
def get_sla_trend(months: int = 6, db: Session = Depends(get_db)):
    """
    Fleet-wide availability per calendar month.

    Aggregated in SQL rather than client-side on purpose: at a 60s interval,
    52 monitors over six months is roughly 13 million heartbeats. The old
    Executive chart sidestepped this by hardcoding five of its six data points.

    Months with no heartbeats return `uptime_pct: null` so the UI can render a
    gap instead of implying 0% availability for a period that predates the
    deployment.
    """
    months = max(1, min(months, 24))
    now = datetime.datetime.utcnow()
    starts = _month_starts(months, now)
    window_start = starts[0]

    # date_trunc is Postgres-only; SQLite dev databases need strftime.
    if db.bind.dialect.name == "postgresql":
        bucket = func.to_char(func.date_trunc("month", Heartbeat.checked_at), "YYYY-MM")
    else:
        bucket = func.strftime("%Y-%m", Heartbeat.checked_at)

    rows = (
        db.query(
            bucket.label("period"),
            func.count(Heartbeat.id).label("checks"),
            func.sum(
                case((Heartbeat.status.in_(("down", "critical")), 1), else_=0)
            ).label("down_checks"),
            func.avg(Heartbeat.response_time_ms).label("avg_ms"),
        )
        .filter(Heartbeat.checked_at >= window_start)
        .group_by(bucket)
        .all()
    )
    by_period = {r.period: r for r in rows}

    earliest = db.query(func.min(Heartbeat.checked_at)).scalar()

    buckets = []
    for start in starts:
        period = start.strftime("%Y-%m")
        row = by_period.get(period)
        checks = int(row.checks) if row else 0
        if checks > 0:
            down = int(row.down_checks or 0)
            uptime = round(((checks - down) / checks) * 100, 3)
            avg_ms = round(float(row.avg_ms), 1) if row.avg_ms is not None else None
        else:
            uptime, avg_ms = None, None

        buckets.append({
            "period": period,
            "label": start.strftime("%b"),
            "uptime_pct": uptime,
            "checks": checks,
            "avg_response_ms": avg_ms,
        })

    return {
        "months": months,
        "buckets": buckets,
        # Lets the UI say "3 months of data" instead of drawing empty months
        # as though availability were unknown for a reason.
        "first_heartbeat_at": earliest.isoformat() + "Z" if earliest else None,
        "covered_months": sum(1 for b in buckets if b["checks"] > 0),
        "mttr": _fleet_mttr(db, window_start),
    }


def _fleet_mttr(db: Session, since: datetime.datetime) -> Dict[str, Any]:
    """
    Mean time to recovery across the fleet, from resolved incidents.

    Returns `minutes: None` when nothing has resolved in the window — the
    caller must render that as "no data", not as zero. A dashboard claiming
    0-minute recovery is worse than one admitting it doesn't know yet.
    """
    resolved = (
        db.query(Incident.started_at, Incident.resolved_at)
        .filter(
            Incident.resolved_at.isnot(None),
            Incident.started_at >= since,
            Incident.to_status.in_(("down", "critical")),
        )
        .all()
    )
    if not resolved:
        return {"minutes": None, "sample_size": 0}

    total_sec = sum(
        (r.resolved_at - r.started_at).total_seconds()
        for r in resolved
        if r.resolved_at and r.started_at
    )
    return {
        "minutes": round((total_sec / len(resolved)) / 60, 1),
        "sample_size": len(resolved),
    }


#: Statuses that count as an outage. Note `critical` is included — the previous
#: client-side calculation counted "up" as `status != 'down'`, so critical
#: heartbeats inflated uptime while simultaneously opening an outage entry in
#: the incident log. The two disagreed; this is the consistent definition.
_DOWN_STATUSES = frozenset({"down", "critical"})


def _report_bucket_count(hours: int) -> int:
    """Readable number of chart buckets for a given window."""
    if hours <= 24:
        return 12
    if hours <= 168:
        return 7
    return 30


@router.get("/targets/{target_id}/report", dependencies=[Depends(require_viewer)])
def get_target_report(target_id: str, hours: int = 168, db: Session = Depends(get_db)):
    """
    Availability report for one monitor, aggregated server-side.

    Replaces a client-side calculation that derived a row limit from the check
    interval, fetched that many heartbeats, then filtered and reduced them in
    the browser — roughly 130k rows over the wire for a 90-day report.

    Only four columns are read, and a single pass produces every figure.
    """
    hours = max(1, min(hours, 24 * 400))
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    now = datetime.datetime.utcnow()
    window_start = now - datetime.timedelta(hours=hours)
    interval_sec = target.check_interval or 60

    rows = (
        db.query(
            Heartbeat.checked_at,
            Heartbeat.status,
            Heartbeat.response_time_ms,
            Heartbeat.error,
        )
        .filter(Heartbeat.target_id == target_id, Heartbeat.checked_at >= window_start)
        .order_by(Heartbeat.checked_at.asc())
        .all()
    )

    bucket_count = _report_bucket_count(hours)
    bucket_ms = (hours * 3600 * 1000) / bucket_count
    buckets = [{"up": 0, "down": 0, "lat_sum": 0.0, "lat_n": 0} for _ in range(bucket_count)]

    latencies: List[float] = []
    down_checks = 0
    failures = 0
    outages: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    prev_down = False

    for checked_at, status, response_ms, error in rows:
        is_down = (status or "").lower() in _DOWN_STATUSES

        if is_down:
            down_checks += 1
            if not prev_down:
                failures += 1
                current = {"started": checked_at, "ended": None, "error": error}
        elif current is not None:
            current["ended"] = checked_at
            outages.append(current)
            current = None
        prev_down = is_down

        idx = int((checked_at - window_start).total_seconds() * 1000 // bucket_ms)
        if 0 <= idx < bucket_count:
            b = buckets[idx]
            b["down" if is_down else "up"] += 1
            if response_ms and response_ms > 0:
                b["lat_sum"] += response_ms
                b["lat_n"] += 1

        if response_ms and response_ms > 0:
            latencies.append(response_ms)

    # An outage still open at the end of the window has no recovery timestamp.
    if current is not None:
        outages.append(current)

    total = len(rows)
    uptime_pct = ((total - down_checks) / total * 100) if total else 100.0
    total_downtime_sec = down_checks * interval_sec

    latencies.sort()
    avg_latency = (sum(latencies) / len(latencies)) if latencies else None
    p95_latency = (
        latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else None
    )

    timeline = []
    for i, b in enumerate(buckets):
        checks = b["up"] + b["down"]
        timeline.append({
            "start": (window_start + datetime.timedelta(milliseconds=bucket_ms * i)).isoformat() + "Z",
            "checks": checks,
            "uptime_pct": round(b["up"] / checks * 100, 3) if checks else None,
            "avg_latency": round(b["lat_sum"] / b["lat_n"], 1) if b["lat_n"] else None,
        })

    return {
        "target_id": target_id,
        "range_hours": hours,
        "total_checks": total,
        "uptime_pct": round(uptime_pct, 4),
        "downtime_pct": round(100 - uptime_pct, 4),
        "total_downtime_sec": total_downtime_sec,
        "failures": failures,
        "mttr_min": round((total_downtime_sec / 60) / failures) if failures else 0,
        "mtbf_hours": (
            round(((total - down_checks) * interval_sec / 3600) / failures) if failures else hours
        ),
        "avg_response_ms": round(avg_latency, 1) if avg_latency is not None else None,
        "p95_response_ms": round(p95_latency, 1) if p95_latency is not None else None,
        "bucket_ms": bucket_ms,
        "timeline": timeline,
        # Latest first, matching how the report table reads.
        "outages": [
            {
                "started": o["started"].isoformat() + "Z",
                "ended": o["ended"].isoformat() + "Z" if o["ended"] else None,
                "error": o["error"],
            }
            for o in reversed(outages)
        ],
    }


@router.get("/targets/{target_id}/utilization-report", dependencies=[Depends(require_viewer)])
def get_target_utilization_report_endpoint(target_id: str, hours: int = 168, db: Session = Depends(get_db)):
    """
    Metric utilization report for one monitor, aggregated server-side.
    Provides CPU, Memory, Disk, Database, and saturation statistics.
    """
    return get_target_utilization_report(target_id=target_id, hours=hours, db=db)


@router.get("/fleet", dependencies=[Depends(require_viewer)])
def get_fleet(hours: int = 24, db: Session = Depends(get_db)):
    """Availability, response times, problems and resource use of every monitor, for the Cockpit."""
    if hours not in history.PERIODS:
        raise HTTPException(status_code=422, detail=f"hours must be one of {sorted(history.PERIODS)}")

    def load() -> Dict[str, Any]:
        now = datetime.datetime.utcnow()
        start, seconds, count = history.period_start(hours, now)
        return {
            "hours": hours,
            "start": start.isoformat() + "Z",
            "bucket_seconds": seconds,
            "bucket_count": count,
            "monitors": history.buckets(db, start, seconds, count, from_heartbeats=hours == 24),
            "problems": history.problems(db, start),
            "resources": latest_resources(db),
        }

    return history.cached(("fleet", hours), 45, load)


@router.get("/incidents", dependencies=[Depends(require_viewer)])
def get_recent_incidents(limit: int = 20, db: Session = Depends(get_db)):
    """Returns the most recent incidents and outages."""
    incidents = (
        db.query(Incident)
        .order_by(Incident.started_at.desc())
        .limit(max(1, min(limit, _MAX_INCIDENTS)))
        .all()
    )
    
    # Map target names to incidents
    ids = {inc.target_id for inc in incidents}
    names = dict(db.query(Target.id, Target.name).filter(Target.id.in_(ids)).all())
    result = []
    for inc in incidents:
        item = inc.to_dict()
        item["target_name"] = names.get(inc.target_id, "Unknown Target")
        result.append(item)
        
    return result

# F9: Payload allowlist and size cap for push endpoint
_PUSH_ALLOWED_KEYS = frozenset({
    "cpu", "cpu_percent", "memory", "mem_percent", "disk", "disk_percent",
    "uptime", "hostname", "msg", "status", "push_received",
})
_PUSH_MAX_PAYLOAD_BYTES = 32 * 1024  # 32 KB

# Push endpoint: publicly accessible (or optionally secured by query token, but target_id acts as token)
@router.api_route("/push/{target_id}", methods=["GET", "POST"])
def receive_push_heartbeat(target_id: str, request: Request = None, payload: Dict[str, Any] = None, db: Session = Depends(get_db)):
    """
    Public push monitor endpoint. 
    Accepts GET or POST requests. Can accept JSON metrics for CPU, RAM, and Disk.
    """
    target = db.query(Target).filter_by(id=target_id).first()
    if not target or not target.enabled or target.type.lower() != "push":
        raise HTTPException(status_code=404, detail="Active push target not found")
        
    cpu = None
    mem = None
    disk = None
    uptime = None
    details = {"push_received": True}
    
    # If payload is provided (POST JSON)
    if payload:
        # F9: Reject oversized payloads
        import sys
        if sys.getsizeof(str(payload)) > _PUSH_MAX_PAYLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Payload too large")

        # F9: Only keep allowed keys
        filtered = {k: v for k, v in payload.items() if k in _PUSH_ALLOWED_KEYS}

        # Check standard names: cpu, cpu_percent, memory, mem_percent, disk, disk_percent
        try:
            cpu = read_metric(filtered, "cpu", "cpu_percent")
            mem = read_metric(filtered, "memory", "mem_percent")
            disk = read_metric(filtered, "disk", "disk_percent")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        uptime = filtered.get("uptime")
        details.update(filtered)
        # Thresholds and charts read the *_percent names whichever spelling the host sent.
        for key, value in (("cpu_percent", cpu), ("mem_percent", mem), ("disk_percent", disk)):
            if value is not None:
                details[key] = value

    # Same thresholds as SSH and SNMP monitors: the monitor's own, then the fleet-wide ones.
    status, error = threshold_service.apply(
        target, "up", 0.0, details, global_thresholds=get_section("thresholds", db)
    )
        
    # Query previous status
    prev_hb = (
        db.query(Heartbeat)
        .filter_by(target_id=target_id)
        .order_by(Heartbeat.checked_at.desc())
        .first()
    )
    prev_status = prev_hb.status if prev_hb else "up"
    
    # Log Heartbeat
    hb = Heartbeat(
        target_id=target_id,
        status=status,
        response_time_ms=0.0,
        error=error,
        msg=PUSH_RECEIVED_MSG
    )
    db.add(hb)
    db.flush()
    
    # Log metrics if provided
    if cpu is not None or mem is not None or disk is not None:
        metric_row = SystemMetrics(
            target_id=target_id,
            cpu_percent=max(0.0, min(100.0, cpu)) if cpu is not None else None,
            mem_percent=max(0.0, min(100.0, mem)) if mem is not None else None,
            disk_percent=max(0.0, min(100.0, disk)) if disk is not None else None,
            uptime=str(uptime) if uptime is not None else None,
            details_json=details
        )
        db.add(metric_row)
        
    # Handle Incident Transitions
    downtime_s = None
    if prev_status != status:
        now = datetime.datetime.utcnow()
        if status in ["down", "degraded", "warning", "critical"]:
            incident = Incident(
                target_id=target_id,
                from_status=prev_status,
                to_status=status,
                started_at=now
            )
            db.add(incident)
        elif status == "up":
            open_inc = (
                db.query(Incident)
                .filter_by(target_id=target_id)
                .filter(Incident.resolved_at.is_(None))
                .order_by(Incident.started_at.desc())
                .first()
            )
            if open_inc:
                open_inc.resolved_at = now
                if open_inc.started_at:
                    downtime_s = (now - open_inc.started_at).total_seconds()
            recovery = Incident(
                target_id=target_id,
                from_status=prev_status,
                to_status=status,
                started_at=now,
                resolved_at=now
            )
            db.add(recovery)
            
    db.commit()

    if prev_status != status:
        # Delivery can take seconds, so the worker does it and the pushing host is not kept waiting.
        try:
            from worker.tasks import send_transition_alert_task
            send_transition_alert_task.delay(target_id, prev_status, status, error, downtime_s)
        except Exception:
            logger.exception("Could not queue alert for push target %s", target_id)
    
    # Publish to Redis for WebSockets
    update_payload = {
        "target_id": target_id,
        "status": status,
        "response_time_ms": 0.0,
        "error": error,
        "details": details,
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat()
    }
    publish_update(update_payload)
    
    return {"status": "ok", "message": "Heartbeat registered"}

@router.get("/targets/{target_id}/db-engine-status", dependencies=[Depends(require_viewer)])
def get_db_engine_status(target_id: str, db: Session = Depends(get_db)):
    """Fetches real-time database details and slow logs directly from the target database."""
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
        
    t_type = target.type.lower()
    cfg = target.config_json or {}
    conn_str = cfg.get("connection_string", "")
    
    if not conn_str:
        raise HTTPException(status_code=400, detail="Connection URI not configured for this target")
        
    try:
        if t_type == "db":
            # PostgreSQL Engine Diagnostics
            import psycopg2
            import psycopg2.extras
            with psycopg2.connect(conn_str, connect_timeout=5) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
                    # Version
                    cursor.execute("SELECT version()")
                    version_full = cursor.fetchone()["version"]
                    
                    # Uptime
                    cursor.execute("SELECT pg_postmaster_start_time()")
                    uptime_start = cursor.fetchone()["pg_postmaster_start_time"]
                    uptime_seconds = None
                    if uptime_start:
                        import datetime as dt
                        uptime_seconds = (dt.datetime.now(uptime_start.tzinfo) - uptime_start).total_seconds()
                    
                    # Total server size across all databases
                    cursor.execute("""
                        SELECT sum(pg_database_size(datname)) / (1024.0 * 1024.0) AS total_mb,
                               count(*) AS db_count
                        FROM pg_database WHERE datistemplate = false
                    """)
                    size_row = cursor.fetchone()
                    total_server_mb = round(float(size_row["total_mb"] or 0), 2)
                    db_count = size_row["db_count"]
                    
                    # Connection statistics
                    cursor.execute("SELECT count(*) AS active FROM pg_stat_activity WHERE state IS NOT NULL")
                    active_conns = cursor.fetchone()["active"]
                    cursor.execute("SELECT setting::int FROM pg_settings WHERE name = 'max_connections'")
                    max_conns = cursor.fetchone()["setting"]
                    
                    # Server configuration parameters
                    cursor.execute("""
                        SELECT name, setting, unit FROM pg_settings 
                        WHERE name IN ('shared_buffers', 'effective_cache_size', 'work_mem', 'maintenance_work_mem')
                    """)
                    config_rows = cursor.fetchall()
                    server_config = {}
                    for cr in config_rows:
                        val = int(cr["setting"])
                        unit = cr["unit"] or ""
                        if unit == "8kB":
                            server_config[cr["name"]] = f"{round(val * 8 / 1024)} MB"
                        elif unit == "kB":
                            server_config[cr["name"]] = f"{round(val / 1024)} MB"
                        else:
                            server_config[cr["name"]] = f"{val} {unit}".strip()
                    
                    # Active slow queries (> 1s) and long-idle connection leaks (> 3m)
                    cursor.execute("""
                        SELECT pid, usename, datname, client_addr, application_name, state, 
                               COALESCE(now() - query_start, now() - state_change) AS duration, query 
                        FROM pg_stat_activity 
                        WHERE (
                            (state = 'active' AND (now() - query_start) > interval '1 second')
                            OR (state = 'idle' AND (now() - state_change) > interval '3 minutes')
                        )
                          AND pid <> pg_backend_pid()
                          AND query NOT LIKE '%pg_stat_activity%'
                        ORDER BY duration DESC 
                        LIMIT 25
                    """)
                    slow_queries = cursor.fetchall()
                    for sq in slow_queries:
                        if sq.get("duration"):
                            sq["duration_sec"] = sq["duration"].total_seconds()
                            del sq["duration"]
                        if sq.get("client_addr"):
                            sq["client_addr"] = str(sq["client_addr"])
                            
                    # List all databases with sizes
                    cursor.execute("""
                        SELECT d.datname AS table_name,
                               pg_size_pretty(pg_database_size(d.datname)) AS total_size,
                               pg_database_size(d.datname) AS size_bytes
                        FROM pg_database d
                        WHERE d.datistemplate = false
                        ORDER BY pg_database_size(d.datname) DESC
                    """)
                    databases = cursor.fetchall()
                    for db_row in databases:
                        db_row.pop("size_bytes", None)

                    # List tablespaces with size and location
                    tablespaces = []
                    try:
                        cursor.execute("""
                            SELECT spcname AS tablespace_name,
                                   pg_size_pretty(pg_tablespace_size(oid)) AS size,
                                   COALESCE(NULLIF(pg_tablespace_location(oid), ''), 'pg_default') AS location
                            FROM pg_tablespace
                            ORDER BY pg_tablespace_size(oid) DESC
                        """)
                        tablespaces = cursor.fetchall()
                    except Exception:
                        tablespaces = []
                    
                    return {
                        "type": "postgresql",
                        "info": {
                            "version": version_full,
                            "uptime_start": uptime_start.isoformat() if uptime_start else None,
                            "uptime_seconds": uptime_seconds,
                            "storage_size_mb": total_server_mb,
                            "database_count": db_count,
                            "active_connections": active_conns,
                            "max_connections": max_conns,
                            "shared_buffers": server_config.get("shared_buffers"),
                            "effective_cache_size": server_config.get("effective_cache_size"),
                            "work_mem": server_config.get("work_mem"),
                        },
                        "slow_queries": slow_queries,
                        "tables": databases,
                        "tablespaces": tablespaces
                    }
                    
        elif t_type == "mongodb":
            # MongoDB Engine Diagnostics
            from pymongo import MongoClient
            client = MongoClient(conn_str, serverSelectionTimeoutMS=3000)
            server_status = client.admin.command("serverStatus")
            
            # Fetch current running operations
            current_ops = client.admin.command("currentOp", {"$all": True})
            in_progress = []
            for op in current_ops.get("inprog", []):
                # Filter client queries/commands taking > 1 second
                if op.get("secs_running", 0) > 1 and op.get("op") != "none":
                    in_progress.append({
                        "pid": op.get("opid"),
                        "usename": op.get("appName", "N/A"),
                        "client_addr": op.get("client", "N/A"),
                        "state": op.get("op"),
                        "duration_sec": op.get("secs_running"),
                        "query": str(op.get("command", {}))
                    })
                    
            # Fetch storage stats for all databases
            total_storage_mb = 0
            tables_info = []
            
            try:
                dbs = client.list_database_names()
                for db_name in dbs:
                    db_stats = client[db_name].command("dbStats")
                    size_mb = round(db_stats.get("storageSize", 0) / (1024 * 1024), 2)
                    total_storage_mb += size_mb
                    tables_info.append({"table_name": db_name, "total_size": f"{size_mb} MB"})
            except Exception:
                tables_info = []

            # Admin DB for global objects count
            admin_stats = client.admin.command("dbStats")
            
            client.close()
            
            connections = server_status.get("connections", {})
            mem = server_status.get("mem", {})
            
            return {
                "type": "mongodb",
                "info": {
                    "version": server_status.get("version"),
                    "uptime_seconds": server_status.get("uptime"),
                    "storage_size_mb": round(total_storage_mb, 2),
                    "database_count": len(tables_info),
                    "active_connections": connections.get("current", 0),
                    "max_connections": connections.get("current", 0) + connections.get("available", 0),
                    "shared_buffers": f"{mem.get('resident', 0)} MB",
                    "effective_cache_size": f"{mem.get('virtual', 0)} MB",
                    "objects_count": admin_stats.get("objects", 0),
                    "collections_count": admin_stats.get("collections", 0)
                },
                "slow_queries": in_progress[:15],
                "tables": sorted(tables_info, key=lambda x: float(x["total_size"].replace(" MB", "")), reverse=True)
            }
            
        elif t_type == "redis":
            # Redis Engine Diagnostics
            import redis
            r = redis.Redis.from_url(conn_str, socket_timeout=3)
            info = r.info()
            
            # Fetch slowlog entries
            slowlog = r.slowlog_get(num=15)
            formatted_slowlog = []
            for entry in slowlog:
                # Redis returns: {id, start_time, duration, command}
                formatted_slowlog.append({
                    "pid": entry.get("id"),
                    "usename": "Redis Client",
                    "client_addr": "N/A",
                    "state": "SLOWLOG",
                    "duration_sec": entry.get("duration", 0) / 1000000.0, # convert microseconds to seconds
                    "query": " ".join([c.decode("utf-8", errors="ignore") if isinstance(c, bytes) else str(c) for c in entry.get("command", [])])
                })
                
            return {
                "type": "redis",
                "info": {
                    "version": info.get("redis_version"),
                    "uptime_seconds": info.get("uptime_in_seconds"),
                    "used_memory_human": info.get("used_memory_human"),
                    "peak_memory_human": info.get("used_memory_peak_human")
                },
                "slow_queries": formatted_slowlog,
                "tables": [{"table_name": f"DB {k.replace('db', '')}", "total_size": f"{v.get('keys', 0)} keys"} for k, v in info.items() if k.startswith("db") and isinstance(v, dict)]
            }
            
        else:
            raise HTTPException(status_code=400, detail="Diagnostics only supported for PostgreSQL, MongoDB, and Redis targets")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to query database engine diagnostics: {str(e)}")
