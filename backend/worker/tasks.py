import os
import logging
import json
import datetime
import redis
from celery import Celery
from sqlalchemy.orm import Session

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL") or os.getenv("REDIS_URL")
if not CELERY_BROKER_URL or CELERY_BROKER_URL.lower() in ("none", "false", ""):
    CELERY_BROKER_URL = "redis://127.0.0.1:6379/0"
celery_app = Celery("snoomp_worker", broker=CELERY_BROKER_URL, backend=CELERY_BROKER_URL)

# Redis client for publishing live updates (with safe in-process fallback)
REDIS_URL = os.getenv("REDIS_URL")
if REDIS_URL and REDIS_URL.lower() not in ("none", "false", ""):
    try:
        redis_client = redis.Redis.from_url(REDIS_URL)
    except Exception:
        redis_client = None
else:
    redis_client = None

import sys
sys.path.append("/workspace")

from app.database import SessionLocal
from app.models.target import Target
from app.models.heartbeat import Heartbeat
from app.models.metrics import SystemMetrics
from app.models.incident import Incident
from app.checkers.http import check_http
from app.checkers.ping import check_icmp
from app.checkers.snmp import check_snmp
from app.checkers.ssh import check_ssh
from app.checkers.tcp import check_tcp
from app.checkers.dns import check_dns
from app.checkers.db_check import check_postgres
from app.checkers.mongodb import check_mongodb
from app.checkers.redis_check import check_redis
from app.notifications import discord
from app.redaction import silence_request_urls
from app.services.push import overdue_error

silence_request_urls()

# Seconds. Workspace rule: 3-4 for external databases, so dead hosts do not use up the workers.
DB_CHECK_TIMEOUT = 4

# Last resort for a check stuck in a driver that ignores its own timeouts. Well above the
# slowest legitimate run (a check plus delivery to several alert channels).
CHECK_HARD_LIMIT = 180

def _attach_icmp_ping_latency(res, host: str | None) -> None:
    """Overwrites response_time_ms with pure ICMP ping latency when the host is reachable.
    Prevents heavy metric collection (e.g. SSH commands, DB statistics, SNMP walks) from inflating
    network response time metrics."""
    if getattr(res, "status", None) in ("up", "warning", "critical") and host:
        try:
            ping_res = check_icmp(host=host, count=1, timeout=1)
            if ping_res.status == "up":
                res.response_time_ms = ping_res.response_time_ms
        except Exception:
            pass

async def execute_checker(target: Target) -> dict:
    """Executes the correct check based on target type and custom config."""
    cfg = target.config_json or {}
    t_type = target.type.lower()
    
    if t_type == "http":
        res = await check_http(
            host=target.host,
            path=target.path or "/",
            port=target.port,
            timeout=cfg.get("timeout", 10),
            scheme=cfg.get("scheme", "http"),
            method=cfg.get("method", "GET"),
            headers=cfg.get("headers"),
            body=cfg.get("body"),
            accepted_status_codes=cfg.get("accepted_status_codes"),
            ignore_tls=cfg.get("ignore_tls", False)
        )
        return res.to_dict()
        
    elif t_type == "ping":
        res = check_icmp(
            host=target.host,
            count=cfg.get("count", 3),
            timeout=cfg.get("timeout", 2)
        )
        return res.to_dict()
        
    elif t_type == "tcp":
        res = check_tcp(
            host=target.host,
            port=target.port or 80,
            timeout=cfg.get("timeout", 5)
        )
        return res.to_dict()
        
    elif t_type == "dns":
        res = check_dns(
            hostname=target.host,
            dns_server=cfg.get("dns_server"),
            resolve_type=cfg.get("resolve_type", "A"),
            timeout=cfg.get("timeout", 5)
        )
        return res.to_dict()
        
    elif t_type == "db":
        res = check_postgres(
            connection_string=cfg.get("connection_string", ""),
            query=cfg.get("query", "SELECT 1"),
            timeout=cfg.get("timeout", DB_CHECK_TIMEOUT)
        )
        _attach_icmp_ping_latency(res, target.host)
        return res.to_dict()
        
    elif t_type == "mongodb":
        res = check_mongodb(
            connection_string=cfg.get("connection_string", ""),
            timeout=cfg.get("timeout", DB_CHECK_TIMEOUT)
        )
        _attach_icmp_ping_latency(res, target.host)
        return res.to_dict()
        
    elif t_type == "redis":
        res = check_redis(
            connection_string=cfg.get("connection_string", ""),
            timeout=cfg.get("timeout", DB_CHECK_TIMEOUT)
        )
        _attach_icmp_ping_latency(res, target.host)
        return res.to_dict()
        
    elif t_type == "snmp":
        res = await check_snmp(
            host=target.host,
            community=cfg.get("community", "public"),
            port=target.port or 161
        )
        _attach_icmp_ping_latency(res, target.host)
        return res.to_dict()
        
    elif t_type == "ssh":
        res = await check_ssh(
            host=target.host,
            username=cfg.get("username", "root"),
            password=cfg.get("password"),
            private_key=cfg.get("private_key"),
            port=target.port or 22,
            timeout=cfg.get("timeout", 15),
            target_id=target.id,
            redis_conn=redis_client
        )
        _attach_icmp_ping_latency(res, target.host)
        return res.to_dict()
        
    elif t_type == "push":
        # Passive: there is nothing to connect to. run_check_task looks for missing pushes.
        return {"status": "up", "response_time_ms": 0.0, "details": {"push": "waiting"}}
        
    return {"status": "down", "response_time_ms": 0.0, "error": f"Unknown target type: {target.type}"}

def _was_critical(db: Session, target_id: str) -> bool | None:
    """Whether a monitor that just recovered was down since it was last up. None if unknown."""
    try:
        history = db.query(Incident.id).filter(Incident.target_id == target_id)
        ups = history.filter(Incident.to_status == "up").order_by(Incident.id.desc()).limit(2).all()
        if not ups:
            return None
        since = ups[1].id if len(ups) > 1 else 0
        return history.filter(
            Incident.id > since, Incident.id < ups[0].id,
            Incident.to_status.in_(discord.CRITICAL_STATUSES),
        ).first() is not None
    except Exception as exc:  # noqa: BLE001 — only decides the channel, the alert must still go out
        logger.warning("Could not read the incident history of %s: %s", target_id, exc)
        return None


def trigger_alerts(
    target: Target,
    prev_status: str,
    new_status: str,
    response_time_ms: float = None,
    error: str = None,
    duration_s: float = None,
    db: Session = None,
):
    """
    Fan a status transition out to configured notification channels.
    Dispatches via Apprise multi-channel alert engine.
    """
    # Notification channels dispatch (Apprise engine)
    try:
        from app.models.notification import Notification
        from app.services.notification_service import dispatch_notification

        session = db or SessionLocal()
        close_session = (db is None)
        try:
            cfg = target.config_json or {}
            notif_ids = cfg.get("notification_ids") or []

            notifs = []
            if notif_ids:
                notifs = session.query(Notification).filter(
                    Notification.id.in_(notif_ids),
                    Notification.active.is_(True)
                ).all()

            # If no target-specific channels, fallback to default channels
            if not notifs:
                notifs = session.query(Notification).filter(
                    Notification.is_default.is_(True),
                    Notification.active.is_(True)
                ).all()

            if notifs:
                tag = "RECOVERED" if new_status.lower() == "up" else new_status.upper()
                emoji = "✅" if new_status.lower() == "up" else ("⚠️" if new_status.lower() in ("warning", "degraded") else "🔴")
                title = f"{emoji} [{tag}] {target.name}"
                now_str = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                body = (
                    f"**Target**: {target.name} (`{target.host}`)\n"
                    f"**Type**: `{target.type.upper()}`\n"
                    f"**Status**: `{prev_status.upper()}` ➔ `{new_status.upper()}`\n"
                    f"**Time**: {now_str} UTC"
                )
                if response_time_ms is not None:
                    body += f"\n**Response Time**: {response_time_ms:.1f}ms"
                if error:
                    body += f"\n**Error**: `{error}`"
                if duration_s is not None:
                    body += f"\n**Downtime**: {int(duration_s)}s"

                monitor_info = {
                    "id": target.id,
                    "name": target.name,
                    "type": target.type,
                    "host": target.host,
                    "status": new_status,
                    "prev_status": prev_status
                }

                for n in notifs:
                    try:
                        dispatch_notification(
                            n.type,
                            n.config_json_raw(),
                            title,
                            body,
                            status=new_status,
                            monitor_data=monitor_info
                        )
                        logger.info(f"Alert delivered via channel '{n.name}' ({n.type}) for target {target.name}")
                    except Exception as exc:
                        logger.error(f"Failed delivering alert via '{n.name}': {exc}")
        finally:
            if close_session:
                session.close()
    except Exception as e:
        logger.error(f"Notification channels dispatch failed for {target.name}: {e}")

    # Discord fallback webhook
    try:
        discord.notify_status_change(
            target_name=target.name,
            host=target.host,
            target_type=target.type,
            prev_status=prev_status,
            new_status=new_status,
            response_time_ms=response_time_ms,
            error=error,
            duration_s=duration_s,
            was_critical=_was_critical(db, target.id) if db is not None and new_status.lower() == "up" else None,
        )
    except Exception as e:
        logger.error(f"Discord notification failed for {target.name}: {e}")

    # Legacy per-target Apprise URIs
    try:
        from app.services.notification_service import send_apprise_notification
        cfg = target.config_json or {}
        notifications = cfg.get("notifications", [])
        uris = [item.get("apprise_uri") for item in notifications if item.get("apprise_uri")]
        if uris:
            tag = "RECOVERED" if new_status.lower() == "up" else new_status.upper()
            emoji = "✅" if new_status.lower() == "up" else ("⚠️" if new_status.lower() in ("warning", "degraded") else "🔴")
            title = f"{emoji} [{tag}] {target.name}"
            now_str = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            body = (
                f"**Target**: {target.name} (`{target.host}`)\n"
                f"**Type**: `{target.type.upper()}`\n"
                f"**Event**: Status transitioned from `{prev_status.upper()}` to `{new_status.upper()}`\n"
                f"**Time**: {now_str} UTC"
            )
            if response_time_ms is not None:
                body += f"\n**Response Time**: {response_time_ms:.1f}ms"
            if error:
                body += f"\n**Error**: `{error}`"
            if duration_s is not None:
                body += f"\n**Downtime**: {int(duration_s)}s"
            send_apprise_notification(uris, title, body, status=new_status)
    except Exception as e:
        logger.error(f"Legacy Apprise notification failed: {e}")

@celery_app.task
def send_transition_alert_task(target_id: str, prev_status: str, new_status: str,
                               error: str = None, duration_s: float = None):
    """Deliver the alert for a status change recorded by the API (push monitors)."""
    db: Session = SessionLocal()
    try:
        target = db.query(Target).filter_by(id=target_id).first()
        if target:
            trigger_alerts(target, prev_status, new_status, error=error, duration_s=duration_s, db=db)
    finally:
        db.close()


@celery_app.task(time_limit=CHECK_HARD_LIMIT)
def run_check_task(target_id: str):
    """Celery task to run health check and log time-series data."""
    import asyncio
    
    db: Session = SessionLocal()
    try:
        target = db.query(Target).filter_by(id=target_id).first()
        if not target or not target.enabled:
            return
            
        if target.type.lower() == "push":
            # The host's own pushes record its status; only silence is recorded here.
            overdue = overdue_error(target, db)
            if overdue is None:
                return
            res_dict = {"status": "down", "response_time_ms": 0.0, "error": overdue, "details": {}}
        else:
            # As Celery runs in a sync execution block, we run the async method executing
            # checkers in a new event loop.
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                res_dict = loop.run_until_complete(execute_checker(target))
            finally:
                loop.close()
            
        status = res_dict.get("status", "down")
        response_time_ms = res_dict.get("response_time_ms", 0.0)
        error = res_dict.get("error")
        details = res_dict.get("details", {})

        # Apply alarm thresholds.
        #
        # Done here rather than inside each checker for three reasons: every
        # checker signature stays untouched, latency ceilings get a home (a
        # checker cannot see its own measured response time), and there is one
        # place where a reading becomes a status instead of six.
        try:
            from app.services import thresholds as _thresholds
            from app.services.settings_store import get_section as _get_section
            escalated, breach = _thresholds.apply(
                target, status, response_time_ms, details,
                global_thresholds=_get_section("thresholds", db),
            )
            if escalated != status:
                logger.info(
                    "Threshold re-evaluation for %s: %s -> %s (%s)",
                    target.name, status, escalated, breach or "within limits",
                )
                # For host types the resolver is authoritative, so a stale
                # breach message from the checker's hardcoded pass must go with
                # the status it justified — otherwise a host that just dropped
                # back under its own ceiling still displays "Threshold
                # exceeded: CPU at 85.0%".
                if _thresholds.RESOURCE_METRIC_TYPES.__contains__((target.type or "").lower()) \
                        and status not in ("down", "off"):
                    error = breach
                else:
                    # Keep a connectivity error if there is one; a breach
                    # reason adds context, it does not replace a real failure.
                    error = error or breach
                status = escalated
        except Exception as exc:  # noqa: BLE001 — never drop a check over this
            logger.warning("Threshold evaluation skipped for %s: %s", target_id, exc)

        # Query previous status
        prev_hb = (
            db.query(Heartbeat)
            .filter_by(target_id=target_id)
            .order_by(Heartbeat.checked_at.desc())
            .first()
        )
        prev_status = prev_hb.status if prev_hb else "up" # Default assuming UP
        
        # Record heartbeat log
        hb = Heartbeat(
            target_id=target_id,
            status=status,
            response_time_ms=response_time_ms,
            error=error,
            msg=res_dict.get("msg")
        )
        db.add(hb)
        db.flush()
        
        # Store time-series metrics for host and database monitors
        if target.type.lower() in ["snmp", "ssh", "db", "mongodb", "redis", "http"] and status in ["up", "warning", "critical", "degraded"]:
            # Extract CPU/RAM/Disk & DB details
            cpu = details.get("cpu_percent")
            if cpu is None:
                cpu = details.get("queries_per_sec") or details.get("ops_per_sec") or details.get("qps")

            mem = details.get("mem_percent")
            if mem is None:
                mem = details.get("active_connections") or details.get("connected_clients")

            disk = details.get("disk_percent")
            if disk is None:
                disk = details.get("cache_hit_ratio") or details.get("buffer_cache_hit_ratio")

            uptime = details.get("uptime")
            
            if cpu is not None or mem is not None or disk is not None or bool(details):
                is_host = target.type.lower() in ["snmp", "ssh"]
                safe_cpu = max(0.0, min(100.0, float(cpu))) if (cpu is not None and is_host) else (max(0.0, float(cpu)) if cpu is not None else None)
                safe_mem = max(0.0, min(100.0, float(mem))) if (mem is not None and is_host) else (max(0.0, float(mem)) if mem is not None else None)
                safe_disk = max(0.0, min(100.0, float(disk))) if disk is not None else None
                metric_row = SystemMetrics(
                    target_id=target_id,
                    cpu_percent=safe_cpu,
                    mem_percent=safe_mem,
                    disk_percent=safe_disk,
                    uptime=uptime,
                    details_json=details
                )
                db.add(metric_row)
                
        # Handle incident transitions
        if prev_status != status:
            now = datetime.datetime.utcnow()
            
            # Transition to a DOWN/Warning status
            if status in ["down", "degraded", "warning", "critical", "off"]:
                # Open new incident
                incident = Incident(
                    target_id=target_id,
                    from_status=prev_status,
                    to_status=status,
                    started_at=now
                )
                db.add(incident)
                db.commit()

                # Send alert notifications
                trigger_alerts(
                    target, prev_status, status,
                    response_time_ms=response_time_ms,
                    error=error,
                    db=db,
                )

            # Transition to UP (recovered)
            elif status == "up":
                # Find the unresolved incident
                open_inc = (
                    db.query(Incident)
                    .filter_by(target_id=target_id)
                    .filter(Incident.resolved_at.is_(None))
                    .order_by(Incident.started_at.desc())
                    .first()
                )
                downtime_s = None
                if open_inc:
                    open_inc.resolved_at = now
                    if open_inc.started_at:
                        downtime_s = (now - open_inc.started_at).total_seconds()

                # Create a recovery transition record
                recovery = Incident(
                    target_id=target_id,
                    from_status=prev_status,
                    to_status=status,
                    started_at=now,
                    resolved_at=now
                )
                db.add(recovery)
                db.commit()
                
                # Send recovery notifications
                trigger_alerts(
                    target, prev_status, status,
                    response_time_ms=response_time_ms,
                    duration_s=downtime_s,
                    db=db,
                )
            else:
                db.commit()
        else:
            db.commit()
            
        # Broadcast WebSocket update via Redis channel
        update_payload = {
            "target_id": target_id,
            "status": status,
            "response_time_ms": response_time_ms,
            "error": error,
            "details": details,
            "metrics": details,
            # With the offset: browsers read a time without one as local time.
            "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat()
        }
        try:
            if redis_client:
                redis_client.publish("snoomp_updates", json.dumps(update_payload))
        except Exception as e:
            logger.debug(f"Redis publish failed for target {target_id}: {e}")
        
        logger.info(f"Check completed for target {target.name} ({target_id}): Status {status.upper()}")
        
    except Exception as e:
        db.rollback()
        logger.error(f"Error executing run_check_task for target_id {target_id}: {e}", exc_info=True)
    finally:
        db.close()
