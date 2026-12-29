import datetime
import hmac
import json
import logging
import threading
import time
import redis
import os
from fastapi import APIRouter, Depends, HTTPException, Query, status, Request
from sqlalchemy.orm import Session
from sqlalchemy import func, case
from typing import List, Optional, Dict, Any

from app import vault
from app.checkers.validation import (
    validate_mongodb_conn_str,
    validate_postgres_conn_str,
    validate_redis_conn_str,
)
from app.database import get_db
from app.models.target import Target
from app.models.heartbeat import Heartbeat
from app.models.heartbeat_hour import HeartbeatHour
from app.models.metrics import SystemMetrics
from app.models.incident import Incident
from app.auth.security import require_viewer, require_editor
from app.redaction import describe_error
from app.services import thresholds as threshold_service
from app.services import availability_report, executive, findings, hcp_sync, history, incidents, maintenance, watchdog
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
    
    now = datetime.datetime.utcnow()
    planned = maintenance.windows(db, now, now)
    in_maintenance = {t.id for t in targets if t.enabled and maintenance.covers(planned, t.id, now)}

    latest = recent_heartbeats(db, [t.id for t in targets if t.enabled], limit=1)
    for t in targets:
        if not t.enabled or t.id in in_maintenance:
            continue

        if t.id in latest:
            status = latest[t.id][0].status.lower()
            if status == "up":
                up_count += 1
            elif status == "down":
                down_count += 1
            elif status in ("warning", "degraded"):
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
            "critical": critical_count,
            "maintenance": len(in_maintenance),
        },
        "monitoring": watchdog.status(db).to_dict(),
    }

#: Hard ceiling on rows returned in one call, whatever the caller asks for.
_MAX_HEARTBEAT_ROWS = 5000
# A chart is an SVG path with one coordinate pair per point; past a few hundred
# points the browser pays far more than the extra detail is worth. A 24h window
# at a 10s check interval is 8,640 rows.
_MAX_METRIC_POINTS = 500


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
def get_target_metrics(
    target_id: str,
    hours: int = Query(default=24, ge=1, le=2160),
    db: Session = Depends(get_db),
):
    """Returns system metrics time-series (CPU, RAM, Disk) for SNMP/SSH/DB monitors."""
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
    if hours <= 24:
        bucket_seconds = max(60, (hours * 3600) // _MAX_METRIC_POINTS)
    else:
        bucket_seconds = 3600 if hours <= 168 else 21600

    # Stream scalar columns without details_json so large windows stay bounded in memory.
    rows = (
        db.query(
            SystemMetrics.checked_at,
            SystemMetrics.cpu_percent,
            SystemMetrics.mem_percent,
            SystemMetrics.disk_percent,
        )
        .filter(SystemMetrics.target_id == target_id)
        .filter(SystemMetrics.checked_at >= since)
        .order_by(SystemMetrics.checked_at.asc())
        .yield_per(2000)
    )

    buckets: Dict[int, List[float]] = {}
    for checked_at, cpu, mem, disk in rows:
        if not checked_at:
            continue
        aware = (
            checked_at.replace(tzinfo=datetime.timezone.utc)
            if checked_at.tzinfo is None
            else checked_at
        )
        bucket_ts = int(aware.timestamp() // bucket_seconds) * bucket_seconds
        b = buckets.get(bucket_ts)
        if b is None:
            b = [0.0, 0, 0.0, 0, 0.0, 0]
            buckets[bucket_ts] = b
        if cpu is not None:
            b[0] += max(0.0, float(cpu))
            b[1] += 1
        if mem is not None:
            b[2] += max(0.0, float(mem))
            b[3] += 1
        if disk is not None:
            b[4] += max(0.0, float(disk))
            b[5] += 1

    if not buckets:
        return []

    result = []
    for b_ts in sorted(buckets):
        cpu_sum, cpu_n, mem_sum, mem_n, disk_sum, disk_n = buckets[b_ts]
        dt_str = datetime.datetime.fromtimestamp(b_ts, tz=datetime.timezone.utc).isoformat()
        result.append({
            "id": b_ts,
            "target_id": target_id,
            "checked_at": dt_str,
            "cpu_percent": round(cpu_sum / cpu_n, 1) if cpu_n else None,
            "mem_percent": round(mem_sum / mem_n, 1) if mem_n else None,
            "disk_percent": round(disk_sum / disk_n, 1) if disk_n else None,
            "details_json": {},
        })
    return result

@router.get("/sla-trend", dependencies=[Depends(require_viewer)])
def get_sla_trend(months: int = 6, db: Session = Depends(get_db)):
    """
    Availability of the fleet per calendar month and over the last 30 days, and the problems of HCP.

    A month without checks has `uptime_pct: null`, so the page can show a gap and not 0%.
    """
    months = max(1, min(months, 13))

    def load() -> Dict[str, Any]:
        now = datetime.datetime.utcnow()
        buckets = history.months(db, months, now)
        active = {row.id for row in db.query(Target.id).filter(Target.enabled.is_(True))}
        recent = {t: item for t, item in history.period(db, 720, now).items() if t in active}
        current = history.availability(recent)
        first = db.query(func.min(HeartbeatHour.hour)).scalar()
        return {
            "months": months,
            "buckets": buckets,
            "first_heartbeat_at": first.isoformat() + "Z" if first else None,
            "covered_months": sum(1 for b in buckets if b["checks"] > 0),
            "last_30_days": {
                "availability": None if current is None else round(current, 3),
                "monitors": {
                    t: round(history.availability({t: item}), 3) for t, item in recent.items() if item["checks"]},
            },
            "mttr": _fleet_mttr(db, now - datetime.timedelta(days=30)),
            "hcp": hcp_sync.overview(db, now),
        }

    return history.cached(("sla-trend", months), 45, load)


def _fleet_mttr(db: Session, since: datetime.datetime) -> Dict[str, Any]:
    """
    Mean time to recovery across the fleet, from resolved incidents.

    Returns `minutes: None` when nothing has resolved in the window — the
    caller must render that as "no data", not as zero. A dashboard claiming
    0-minute recovery is worse than one admitting it doesn't know yet.
    """
    planned = maintenance.windows(db, since)
    resolved = [r for r in (
        db.query(Incident.target_id, Incident.started_at, Incident.resolved_at)
        .filter(
            Incident.resolved_at.isnot(None),
            Incident.started_at >= since,
            Incident.to_status == "down",
        )
        .all()
    ) if not maintenance.covers(planned, r.target_id, r.started_at)]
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


def _check_period(hours: int) -> None:
    if hours not in history.PERIODS:
        raise HTTPException(status_code=422, detail=f"hours must be one of {sorted(history.PERIODS)}")


@router.get("/targets/{target_id}/report", dependencies=[Depends(require_viewer)])
def get_target_report(target_id: str, hours: int = 168, db: Session = Depends(get_db)):
    """Availability report for one monitor."""
    _check_period(hours)
    if db.get(Target, target_id) is None:
        raise HTTPException(status_code=404, detail="Target not found")
    return availability_report.build(db, target_id, hours)


@router.get("/targets/{target_id}/utilization-report", dependencies=[Depends(require_viewer)])
def get_target_utilization_report_endpoint(target_id: str, hours: int = 168, db: Session = Depends(get_db)):
    """
    Metric utilization report for one monitor, aggregated server-side.
    Provides CPU, Memory, Disk, Database, and saturation statistics.
    """
    _check_period(hours)
    return history.cached(
        ("utilization", target_id, hours),
        45,
        lambda: get_target_utilization_report(target_id=target_id, hours=hours, db=db),
    )


#: Earlier problems with a finding on the Cockpit; the Incidents page has it for all.
_EXPLAINED = 50


@router.get("/fleet", dependencies=[Depends(require_viewer)])
def get_fleet(hours: int = 24, db: Session = Depends(get_db)):
    """Availability, response times, problems and resource use of every monitor, for the Cockpit."""
    _check_period(hours)

    def load() -> Dict[str, Any]:
        now = datetime.datetime.utcnow()
        start, seconds, count = history.period_start(hours, now)
        problems = history.problems(db, start)
        open_now = [p for p in problems if not p["ended_at"]]
        findings.add_to(db, [*open_now, *[p for p in problems if p["ended_at"]][:_EXPLAINED]])
        return {
            "hours": hours,
            "start": start.isoformat() + "Z",
            "bucket_seconds": seconds,
            "bucket_count": count,
            "monitors": history.buckets(db, start, seconds, count, from_heartbeats=hours == 24),
            "problems": problems,
            "resources": latest_resources(db),
            "hcp": hcp_sync.overview(db, now),
        }

    return history.cached(("fleet", hours), 45, load)


@router.get("/executive", dependencies=[Depends(require_viewer)])
def get_executive(period: str = "30d", db: Session = Depends(get_db)):
    """Every system against its SLA in a period, compared with the period before."""
    try:
        executive.period_of(period)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return history.cached(("executive", period), 45, lambda: executive.summary(db, period))


_PUSH_ALLOWED_KEYS = frozenset({
    "cpu", "cpu_percent", "memory", "mem_percent", "disk", "disk_percent",
    "uptime", "hostname", "msg",
})
_PUSH_STRING_FIELDS = ("uptime", "hostname", "msg")
_PUSH_MAX_STR_LEN = 200
_PUSH_MAX_PAYLOAD_BYTES = 32 * 1024
_PUSH_RATE_LIMIT = 30
_PUSH_RATE_WINDOW = 60.0
_push_rate_lock = threading.Lock()
_push_hits: Dict[str, List[float]] = {}


def _extract_push_token(request: Request) -> str:
    header = request.headers.get("x-push-token")
    if header:
        return header.strip()
    query_tok = (request.query_params.get("token") or "").strip()
    if query_tok:
        return query_tok
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _check_push_rate(target_id: str) -> None:
    now = time.monotonic()
    cutoff = now - _PUSH_RATE_WINDOW
    with _push_rate_lock:
        for stale_id in [k for k, ts in _push_hits.items() if not ts or ts[-1] < cutoff]:
            _push_hits.pop(stale_id, None)
        hits = [t for t in _push_hits.get(target_id, ()) if t >= cutoff]
        if len(hits) >= _PUSH_RATE_LIMIT:
            _push_hits[target_id] = hits
            raise HTTPException(status_code=429, detail="Too many push heartbeats")
        hits.append(now)
        _push_hits[target_id] = hits


def _record_push(target: Target, payload: Optional[Dict[str, Any]], db: Session) -> Dict[str, Any]:
    target_id = target.id
    cpu = None
    mem = None
    disk = None
    uptime = None
    details: Dict[str, Any] = {"push_received": True}

    if payload:
        filtered = {k: v for k, v in payload.items() if k in _PUSH_ALLOWED_KEYS}
        try:
            cpu = read_metric(filtered, "cpu", "cpu_percent")
            mem = read_metric(filtered, "memory", "mem_percent")
            disk = read_metric(filtered, "disk", "disk_percent")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if "uptime" in filtered and not isinstance(filtered["uptime"], str):
            raise HTTPException(status_code=400, detail="uptime must be a string")
        for field in _PUSH_STRING_FIELDS:
            if field in filtered and isinstance(filtered[field], str):
                filtered[field] = filtered[field][:_PUSH_MAX_STR_LEN]

        uptime = filtered.get("uptime")
        details.update(filtered)
        details["push_received"] = True

        clamped_cpu = max(0.0, min(100.0, cpu)) if cpu is not None else None
        clamped_mem = max(0.0, min(100.0, mem)) if mem is not None else None
        clamped_disk = max(0.0, min(100.0, disk)) if disk is not None else None
        for key, value in (("cpu_percent", clamped_cpu), ("mem_percent", clamped_mem), ("disk_percent", clamped_disk)):
            if value is not None:
                details[key] = value
        for raw_key, value in (("cpu", clamped_cpu), ("memory", clamped_mem), ("disk", clamped_disk)):
            if raw_key in details and value is not None:
                details[raw_key] = value
    else:
        clamped_cpu = None
        clamped_mem = None
        clamped_disk = None

    # Same thresholds as SSH and SNMP monitors: the monitor's own, then the fleet-wide ones.
    status_val, error = threshold_service.apply(
        target, "up", 0.0, details, global_thresholds=get_section("thresholds", db)
    )

    hb = Heartbeat(
        target_id=target_id,
        status=status_val,
        response_time_ms=0.0,
        error=error,
        msg=PUSH_RECEIVED_MSG,
    )
    db.add(hb)
    db.flush()

    if clamped_cpu is not None or clamped_mem is not None or clamped_disk is not None:
        metric_row = SystemMetrics(
            target_id=target_id,
            cpu_percent=clamped_cpu,
            mem_percent=clamped_mem,
            disk_percent=clamped_disk,
            uptime=uptime,
            details_json=details,
        )
        db.add(metric_row)

    change = incidents.record_transition(db, target, status_val, incidents.retries_of(target, get_section("defaults", db)))
    db.commit()

    if change:
        # Delivery can take seconds, so the worker does it and the pushing host is not kept waiting.
        try:
            from worker.tasks import send_transition_alert_task
            send_transition_alert_task.delay(target_id, change.previous, status_val, error, change.downtime_seconds)
        except Exception:
            logger.exception("Could not queue alert for push target %s", target_id)

    update_payload = {
        "target_id": target_id,
        "status": status_val,
        "response_time_ms": 0.0,
        "error": error,
        "details": details,
        "metrics": details or None,
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    publish_update(update_payload)

    return {"status": "ok", "message": "Heartbeat registered"}


# Push endpoint authenticated by each target's dedicated push_token.
@router.api_route("/push/{target_id}", methods=["GET", "POST"])
async def receive_push_heartbeat(target_id: str, request: Request, db: Session = Depends(get_db)):
    """Push monitor endpoint accepting GET or POST requests with optional JSON metrics."""
    target = db.query(Target).filter_by(id=target_id).first()
    if not target or not target.enabled or target.type.lower() != "push":
        raise HTTPException(status_code=404, detail="Active push target not found")

    try:
        stored_token = target.config_json_raw().get("push_token")
    except vault.VaultError:
        raise
    provided_token = _extract_push_token(request)
    if (
        not isinstance(stored_token, str)
        or not stored_token
        or not provided_token
        or not hmac.compare_digest(provided_token, stored_token)
    ):
        raise HTTPException(status_code=401, detail="Invalid push token")

    _check_push_rate(target_id)

    payload: Optional[Dict[str, Any]] = None
    if request.method in ("POST", "PUT"):
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > _PUSH_MAX_PAYLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Payload too large")
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid Content-Length header")

        # Stream the body so FastAPI never buffers an unbounded payload before size checks run.
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > _PUSH_MAX_PAYLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Payload too large")
        body = bytes(chunks).strip()
        if body:
            try:
                parsed = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                raise HTTPException(status_code=400, detail="Invalid JSON payload")
            if not isinstance(parsed, dict):
                raise HTTPException(status_code=400, detail="Payload must be a JSON object")
            payload = parsed

    return _record_push(target, payload, db)


def _scalar(val: Any) -> Any:
    return val if isinstance(val, (str, int, float, bool)) else None


@router.get("/targets/{target_id}/db-engine-status")
def get_db_engine_status(
    target_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(require_viewer),
):
    """Fetches real-time database details and slow logs directly from the target database."""
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    t_type = target.type.lower()
    if t_type not in ("db", "mongodb", "redis"):
        raise HTTPException(status_code=400, detail="Diagnostics only supported for PostgreSQL, MongoDB, and Redis targets")

    is_viewer = current_user.role == "viewer"

    try:
        raw_conn_str = target.check_config().get("connection_string", "")
    except vault.VaultError:
        raise
    if not raw_conn_str:
        raise HTTPException(status_code=400, detail="Connection URI not configured for this target")

    try:
        if t_type == "db":
            conn_str = validate_postgres_conn_str(raw_conn_str)
        elif t_type == "mongodb":
            conn_str = validate_mongodb_conn_str(raw_conn_str)
        else:
            conn_str = validate_redis_conn_str(raw_conn_str)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def load() -> Dict[str, Any]:
        if t_type == "db":
            import psycopg2
            import psycopg2.extras
            conn = None
            try:
                conn = psycopg2.connect(
                    conn_str,
                    connect_timeout=3,
                    options="-c statement_timeout=4000",
                )
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
                    cursor.execute("SELECT version()")
                    version_full = cursor.fetchone()["version"]

                    cursor.execute("SELECT pg_postmaster_start_time()")
                    uptime_start = cursor.fetchone()["pg_postmaster_start_time"]
                    uptime_seconds = None
                    if uptime_start:
                        uptime_seconds = (datetime.datetime.now(uptime_start.tzinfo) - uptime_start).total_seconds()

                    cursor.execute("""
                        SELECT sum(pg_database_size(datname)) / (1024.0 * 1024.0) AS total_mb,
                               count(*) AS db_count
                        FROM pg_database WHERE datistemplate = false
                    """)
                    size_row = cursor.fetchone()
                    total_server_mb = round(float(size_row["total_mb"] or 0), 2)
                    db_count = size_row["db_count"]

                    cursor.execute("SELECT count(*) AS active FROM pg_stat_activity WHERE state IS NOT NULL")
                    active_conns = cursor.fetchone()["active"]
                    cursor.execute("SELECT setting::int FROM pg_settings WHERE name = 'max_connections'")
                    max_conns = cursor.fetchone()["setting"]

                    cursor.execute("""
                        SELECT name, setting, unit FROM pg_settings 
                        WHERE name IN ('shared_buffers', 'effective_cache_size', 'work_mem', 'maintenance_work_mem')
                    """)
                    server_config = {}
                    for cr in cursor.fetchall():
                        val = int(cr["setting"])
                        unit = cr["unit"] or ""
                        if unit == "8kB":
                            server_config[cr["name"]] = f"{round(val * 8 / 1024)} MB"
                        elif unit == "kB":
                            server_config[cr["name"]] = f"{round(val / 1024)} MB"
                        else:
                            server_config[cr["name"]] = f"{val} {unit}".strip()

                    if is_viewer:
                        slow_queries = []
                    else:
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

                    payload = {
                        "type": "postgresql",
                        "info": {
                            "version": _scalar(version_full),
                            "uptime_start": _scalar(uptime_start.isoformat() if uptime_start else None),
                            "uptime_seconds": _scalar(uptime_seconds),
                            "storage_size_mb": _scalar(total_server_mb),
                            "database_count": _scalar(db_count),
                            "active_connections": _scalar(active_conns),
                            "max_connections": _scalar(max_conns),
                            "shared_buffers": _scalar(server_config.get("shared_buffers")),
                            "effective_cache_size": _scalar(server_config.get("effective_cache_size")),
                            "work_mem": _scalar(server_config.get("work_mem")),
                        },
                        "slow_queries": slow_queries,
                        "tables": databases,
                        "tablespaces": tablespaces,
                    }
                    if is_viewer:
                        payload["queries_hidden"] = True
                    return payload
            finally:
                if conn is not None:
                    conn.close()

        elif t_type == "mongodb":
            from pymongo import MongoClient
            client = None
            try:
                client = MongoClient(
                    conn_str,
                    serverSelectionTimeoutMS=3000,
                    connectTimeoutMS=3000,
                    socketTimeoutMS=4000,
                )
                server_status = client.admin.command("serverStatus")

                if is_viewer:
                    in_progress = []
                else:
                    current_ops = client.admin.command("currentOp", {"$all": True})
                    in_progress = []
                    for op in current_ops.get("inprog", []):
                        if op.get("secs_running", 0) > 1 and op.get("op") != "none":
                            in_progress.append({
                                "pid": op.get("opid"),
                                "usename": op.get("appName", "N/A"),
                                "client_addr": op.get("client", "N/A"),
                                "state": op.get("op"),
                                "duration_sec": op.get("secs_running"),
                                "query": str(op.get("command", {})),
                            })

                total_storage_mb = 0
                tables_info = []
                try:
                    for db_name in client.list_database_names():
                        db_stats = client[db_name].command("dbStats")
                        size_mb = round(db_stats.get("storageSize", 0) / (1024 * 1024), 2)
                        total_storage_mb += size_mb
                        tables_info.append({"table_name": db_name, "total_size": f"{size_mb} MB"})
                except Exception:
                    tables_info = []

                admin_stats = client.admin.command("dbStats")
                connections = server_status.get("connections", {})
                mem = server_status.get("mem", {})

                payload = {
                    "type": "mongodb",
                    "info": {
                        "version": _scalar(server_status.get("version")),
                        "uptime_seconds": _scalar(server_status.get("uptime")),
                        "storage_size_mb": _scalar(round(total_storage_mb, 2)),
                        "database_count": _scalar(len(tables_info)),
                        "active_connections": _scalar(connections.get("current", 0)),
                        "max_connections": _scalar(connections.get("current", 0) + connections.get("available", 0)),
                        "shared_buffers": _scalar(f"{mem.get('resident', 0)} MB"),
                        "effective_cache_size": _scalar(f"{mem.get('virtual', 0)} MB"),
                        "objects_count": _scalar(admin_stats.get("objects", 0)),
                        "collections_count": _scalar(admin_stats.get("collections", 0)),
                    },
                    "slow_queries": in_progress[:15],
                    "tables": sorted(tables_info, key=lambda x: float(x["total_size"].replace(" MB", "")), reverse=True),
                }
                if is_viewer:
                    payload["queries_hidden"] = True
                return payload
            finally:
                if client is not None:
                    client.close()

        else:
            r = None
            try:
                r = redis.Redis.from_url(
                    conn_str,
                    socket_timeout=3,
                    socket_connect_timeout=3,
                )
                info = r.info()
                if is_viewer:
                    formatted_slowlog = []
                else:
                    formatted_slowlog = []
                    for entry in r.slowlog_get(num=15):
                        formatted_slowlog.append({
                            "pid": entry.get("id"),
                            "usename": "Redis Client",
                            "client_addr": "N/A",
                            "state": "SLOWLOG",
                            "duration_sec": entry.get("duration", 0) / 1000000.0,
                            "query": " ".join(
                                c.decode("utf-8", errors="ignore") if isinstance(c, bytes) else str(c)
                                for c in entry.get("command", [])
                            ),
                        })

                payload = {
                    "type": "redis",
                    "info": {
                        "version": _scalar(info.get("redis_version")),
                        "uptime_seconds": _scalar(info.get("uptime_in_seconds")),
                        "used_memory_human": _scalar(info.get("used_memory_human")),
                        "peak_memory_human": _scalar(info.get("used_memory_peak_human")),
                    },
                    "slow_queries": formatted_slowlog,
                    "tables": [
                        {"table_name": f"DB {k.replace('db', '')}", "total_size": f"{v.get('keys', 0)} keys"}
                        for k, v in info.items() if k.startswith("db") and isinstance(v, dict)
                    ],
                }
                if is_viewer:
                    payload["queries_hidden"] = True
                return payload
            finally:
                if r is not None:
                    r.close()

    try:
        return history.cached(("db_engine", target_id, is_viewer), 15, load)
    except (HTTPException, vault.VaultError):
        raise
    except Exception as e:
        logger.warning("Failed to query database engine diagnostics for target %s: %s", target_id, describe_error(e))
        raise HTTPException(status_code=500, detail="Could not query database engine diagnostics.")
