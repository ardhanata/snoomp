import asyncio
import os
import logging
import json
import datetime
import redis
from celery import Celery
from celery.signals import worker_init
from sqlalchemy.orm import Session

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL") or os.getenv("REDIS_URL")
if not CELERY_BROKER_URL or CELERY_BROKER_URL.lower() in ("none", "false", ""):
    CELERY_BROKER_URL = "redis://127.0.0.1:6379/0"
celery_app = Celery("snoomp_worker", broker=CELERY_BROKER_URL, backend=CELERY_BROKER_URL)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    result_expires=300,
)

# Redis client for publishing live updates (with safe in-process fallback)
REDIS_URL = os.getenv("REDIS_URL")
if REDIS_URL and REDIS_URL.lower() not in ("none", "false", ""):
    try:
        redis_client = redis.Redis.from_url(REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
    except Exception:
        redis_client = None
else:
    redis_client = None

from app import vault
from app.database import SessionLocal, engine
from app.models.target import Target
from app.models.heartbeat import Heartbeat
from app.models.metrics import SystemMetrics
from app.models.incident import Incident
from app.checkers.http import check_http
from app.checkers.ping import check_icmp
from app.checkers.snmp import check_snmp
from app.checkers.ssh import CPU_SAMPLE_SECONDS, check_ssh
from app.checkers.winrm import check_winrm
from app.checkers.tcp import check_tcp
from app.checkers.dns import check_dns
from app.checkers.db_check import check_postgres
from app.checkers.mongodb import check_mongodb
from app.checkers.redis_check import check_redis
from app.checkers.validation import clamp_float, clamp_int
from app.notifications import discord
from app.redaction import describe_error, silence_request_urls
from app.services import incidents, links
from app.services.push import overdue_error
from app.services.settings_store import get_section

silence_request_urls()


@worker_init.connect
def _open_vault(**_):
    """Stop at once without the right master key: otherwise every check would report bad credentials."""
    try:
        vault.current()
    except vault.VaultError as exc:
        logger.critical("Snoomp cannot start: %s", exc)
        raise SystemExit(1) from None
    finally:
        engine.dispose()  # the child processes must not share this connection


# Seconds. Workspace rule: 3-4 for external databases, so dead hosts do not use up the workers.
DB_CHECK_TIMEOUT = 4

# Last resort for a check stuck in a driver that ignores its own timeouts. Well above the
# slowest legitimate run (a check plus delivery to several alert channels).
CHECK_HARD_LIMIT = 180

def _attach_icmp_ping_latency(res, host: str | None, port: int | None = None) -> None:
    """Overwrites response_time_ms with pure ICMP ping latency when the host is reachable.
    Prevents heavy metric collection (e.g. SSH commands, DB statistics, SNMP walks) from inflating
    network response time metrics. With `port`, a host that refuses ping gets the time to open that port."""
    if getattr(res, "status", None) in ("up", "warning", "critical") and host:
        try:
            ping_res = check_icmp(host=host, count=1, timeout=1)
            if ping_res.status == "up":
                res.response_time_ms = ping_res.response_time_ms
                return
            if port:
                opened = check_tcp(host=host, port=port, timeout=2)
                if opened.status == "up":
                    res.response_time_ms = opened.response_time_ms
        except Exception:
            pass

async def execute_checker(target: Target, credential=None) -> dict:
    """Executes the correct check based on target type and custom config."""
    cfg = target.check_config(credential)
    t_type = target.type.lower()
    
    if t_type == "http":
        res = await check_http(
            host=target.host,
            path=target.path or "/",
            port=target.port,
            timeout=clamp_float(cfg.get("timeout"), 10, 1, 30),
            scheme=cfg.get("scheme", "http"),
            method=cfg.get("method", "GET"),
            headers=cfg.get("headers"),
            body=cfg.get("body"),
            accepted_status_codes=cfg.get("accepted_status_codes"),
            ignore_tls=cfg.get("ignore_tls", False)
        )
        return res.to_dict()
        
    elif t_type == "ping":
        res = await asyncio.to_thread(
            check_icmp,
            host=target.host,
            count=clamp_int(cfg.get("count"), 3, 1, 5),
            timeout=clamp_int(cfg.get("timeout"), 2, 1, 5)
        )
        return res.to_dict()
        
    elif t_type == "tcp":
        res = await asyncio.to_thread(
            check_tcp,
            host=target.host,
            port=target.port or 80,
            timeout=clamp_int(cfg.get("timeout"), 5, 1, 15)
        )
        return res.to_dict()
        
    elif t_type == "dns":
        res = await asyncio.to_thread(
            check_dns,
            hostname=target.host,
            dns_server=cfg.get("dns_server"),
            resolve_type=cfg.get("resolve_type", "A"),
            timeout=clamp_int(cfg.get("timeout"), 5, 1, 10)
        )
        return res.to_dict()
        
    elif t_type == "db":
        res = await asyncio.to_thread(
            check_postgres,
            connection_string=cfg.get("connection_string", ""),
            query=cfg.get("query", "SELECT 1"),
            timeout=clamp_int(cfg.get("timeout"), DB_CHECK_TIMEOUT, 1, 4)
        )
        await asyncio.to_thread(_attach_icmp_ping_latency, res, target.host)
        return res.to_dict()
        
    elif t_type == "mongodb":
        res = await asyncio.to_thread(
            check_mongodb,
            connection_string=cfg.get("connection_string", ""),
            timeout=clamp_int(cfg.get("timeout"), DB_CHECK_TIMEOUT, 1, 4)
        )
        await asyncio.to_thread(_attach_icmp_ping_latency, res, target.host)
        return res.to_dict()
        
    elif t_type == "redis":
        res = await asyncio.to_thread(
            check_redis,
            connection_string=cfg.get("connection_string", ""),
            timeout=clamp_int(cfg.get("timeout"), DB_CHECK_TIMEOUT, 1, 4)
        )
        await asyncio.to_thread(_attach_icmp_ping_latency, res, target.host)
        return res.to_dict()
        
    elif t_type == "snmp":
        res = await check_snmp(
            host=target.host,
            community=cfg.get("community", "public"),
            port=target.port or 161
        )
        await asyncio.to_thread(_attach_icmp_ping_latency, res, target.host)
        return res.to_dict()
        
    elif t_type == "ssh":
        res = await check_ssh(
            host=target.host,
            username=cfg.get("username", "root"),
            password=cfg.get("password"),
            private_key=cfg.get("private_key"),
            port=target.port or 22,
            timeout=clamp_int(cfg.get("timeout"), 15, 1, 30),
            host_key=cfg.get("host_key") or cfg.get("known_hosts"),
            require_host_key=bool(cfg.get("require_host_key")),
            target_id=target.id,
            redis_conn=redis_client,
            sample_ttl=max(CPU_SAMPLE_SECONDS, 3 * (getattr(target, "check_interval", None) or 60)),
        )
        await asyncio.to_thread(_attach_icmp_ping_latency, res, target.host)
        return res.to_dict()

    elif t_type == "winrm":
        use_ssl = bool(cfg.get("use_ssl", True))
        port = target.port or (5986 if use_ssl else 5985)
        res = await check_winrm(
            host=target.host,
            username=cfg.get("username", ""),
            password=cfg.get("password"),
            port=port,
            auth_method=cfg.get("auth_method", "ntlm"),
            use_ssl=use_ssl,
            ignore_tls=bool(cfg.get("ignore_tls", False)),
            services=cfg.get("services") or [],
            timeout=clamp_int(cfg.get("timeout"), 4, 1, 4),
        )
        # The Windows firewall refuses ping by default.
        await asyncio.to_thread(_attach_icmp_ping_latency, res, target.host, port)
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
        logger.warning("Could not read the incident history of %s: %s", target_id, describe_error(exc))
        return None


def _sanitize_alert_error(error: str | None, max_len: int = 300) -> str:
    if not error:
        return ""
    text = str(error).replace("`", "'").replace("\r", " ").replace("\n", " ")
    return " ".join(text.split())[:max_len]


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
    link = links.monitor_url(target.id)
    safe_error = _sanitize_alert_error(error)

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
                if safe_error:
                    body += f"\n**Error**: `{safe_error}`"
                if duration_s is not None:
                    body += f"\n**Downtime**: {int(duration_s)}s"
                if link:
                    body += f"\n**Open in Snoomp**: {link}"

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
                        delivered = dispatch_notification(
                            n.type,
                            n.config_json_raw(),
                            title,
                            body,
                            status=new_status,
                            monitor_data=monitor_info
                        )
                        if delivered:
                            logger.info(f"Alert delivered via channel '{n.name}' ({n.type}) for target {target.name}")
                        else:
                            logger.error(f"Channel '{n.name}' ({n.type}) did not accept the alert for target {target.name}")
                    except Exception as exc:
                        logger.error(f"Failed delivering alert via '{n.name}': {describe_error(exc)}")
        finally:
            if close_session:
                session.close()
    except Exception as e:
        logger.error(f"Notification channels dispatch failed for {target.name}: {describe_error(e)}")

    # Discord fallback webhook
    try:
        discord.notify_status_change(
            target_name=target.name,
            host=target.host,
            target_type=target.type,
            prev_status=prev_status,
            new_status=new_status,
            response_time_ms=response_time_ms,
            error=safe_error or None,
            duration_s=duration_s,
            was_critical=_was_critical(db, target.id) if db is not None and new_status.lower() == "up" else None,
            url=link,
        )
    except Exception as e:
        logger.error(f"Discord notification failed for {target.name}: {describe_error(e)}")

    # Legacy per-target Apprise URIs
    try:
        from app.services.notification_service import send_apprise_notification
        cfg = target.config_json_raw()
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
            if safe_error:
                body += f"\n**Error**: `{safe_error}`"
            if duration_s is not None:
                body += f"\n**Downtime**: {int(duration_s)}s"
            if link:
                body += f"\n**Open in Snoomp**: {link}"
            send_apprise_notification(uris, title, body, status=new_status)
    except Exception as e:
        logger.error(f"Legacy Apprise notification failed: {describe_error(e)}")

@celery_app.task(time_limit=60, soft_time_limit=45)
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


@celery_app.task(time_limit=180, soft_time_limit=150)
def send_scheduled_report_task(schedule_id: str):
    """Deliver a scheduled report using its own database session."""
    from app.services.report_schedules import deliver_scheduled_report

    db: Session = SessionLocal()
    try:
        return deliver_scheduled_report(db, schedule_id)
    finally:
        db.close()


@celery_app.task(time_limit=CHECK_HARD_LIMIT, soft_time_limit=CHECK_HARD_LIMIT - 15)
def run_check_task(target_id: str):
    """Celery task to run health check and log time-series data."""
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
            refused = None
        else:
            refused = None
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                res_dict = loop.run_until_complete(execute_checker(target))
            except vault.VaultError as exc:
                # A fault of Snoomp, not an outage of the monitored system.
                logger.error("Credentials of %s: %s", target.name, exc)
                res_dict = {"status": "warning", "response_time_ms": 0.0, "error": exc.public}
                refused = exc.public
            except Exception as exc:  # noqa: BLE001 — without a result the monitor keeps its last status
                refused = f"Snoomp could not run this check: {describe_error(exc)}"
                logger.error("%s: %s", target.name, refused)
                res_dict = {"status": "warning", "response_time_ms": 0.0, "error": refused}
            finally:
                loop.close()
                asyncio.set_event_loop(None)
            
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
            escalated, breach = (status, error) if refused else _thresholds.apply(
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
            logger.warning("Threshold evaluation skipped for %s: %s", target_id, describe_error(exc))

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
        if target.type.lower() in ["snmp", "ssh", "winrm", "db", "mongodb", "redis", "http"] and status in ["up", "warning", "critical", "degraded"]:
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
                is_host = target.type.lower() in ["snmp", "ssh", "winrm"]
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
                
        # One incident and one alert per problem, after enough failed checks in a row
        change = incidents.record_transition(
            db, target, status, incidents.retries_of(target, get_section("defaults", db)))
        db.commit()
        if change:
            trigger_alerts(
                target, change.previous, status,
                response_time_ms=response_time_ms,
                error=None if status == "up" else error,
                duration_s=change.downtime_seconds,
                db=db,
            )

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
            logger.debug(f"Redis publish failed for target {target_id}: {describe_error(e)}")
        
        logger.info(f"Check completed for target {target.name} ({target_id}): Status {status.upper()}")
        
    except Exception as e:
        db.rollback()
        logger.error(f"Error executing run_check_task for target_id {target_id}: {describe_error(e)}")
    finally:
        db.close()
