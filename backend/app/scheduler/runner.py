import datetime
import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.database import SessionLocal
from app.models.target import Target
from app.services.push import grace_seconds

logger = logging.getLogger(__name__)


#: A queued check that waited longer than this, or longer than its interval, is not worth running.
_QUEUE_LIMIT = 120


def _make_job(target_id: str, check_interval: int = 60) -> None:
    """
    Queue a check on the Celery worker.
    Broker dispatch errors are logged as faults instead of falling back in-process.
    """
    try:
        from worker.tasks import run_check_task
        # Otherwise a worker that was stopped first runs every check it missed.
        run_check_task.apply_async(args=[target_id], expires=max(check_interval or 60, _QUEUE_LIMIT))
    except Exception:
        logger.exception("Could not queue check for target %s — is the Celery broker reachable?", target_id)

def _flush_discord_alerts() -> None:
    """
    Drain the Discord alert queue in the API process so a single flusher batches
    alerts and avoids tripping Discord's 5-req/2s webhook limit during outages.
    """
    try:
        from app.notifications import discord
        discord.flush()
    except Exception as e:
        logger.error(f"Discord alert flush failed: {e}")


def _purge_old_data() -> None:
    """Apply the retention window. Housekeeping: never fatal."""
    try:
        from app.services.retention import purge_audit_log, purge_hcp_history, purge_old_data
        purge_old_data()
        purge_hcp_history()
        purge_audit_log()
    except Exception as e:
        logger.error(f"Retention purge failed: {e}")


def _poll_all_hcp_nodes() -> None:
    try:
        import asyncio
        from app.database import SessionLocal
        from app.models.hcp import HcpTenant
        from app.services.hcp_stream_service import fetch_hcp_node_statistics
        db = SessionLocal()
        try:
            endpoints = db.query(HcpTenant).filter_by(enabled=True).all()
            for ep in endpoints:
                try:
                    asyncio.run(fetch_hcp_node_statistics(ep, db))
                except Exception as ex:
                    # A failed commit leaves the session unusable for the remaining endpoints.
                    db.rollback()
                    logger.warning("Failed to poll HCP node stats for endpoint %s: %s", ep.id, ex)
        finally:
            db.close()
    except Exception as e:
        logger.error("HCP node statistics polling job error: %s", e)


def _run_all_hcp_probes() -> None:
    try:
        import asyncio
        from app.database import SessionLocal
        from app.models.hcp import HcpTenant
        from app.services.hcp_stream_service import run_all_synthetic_probes
        db = SessionLocal()
        try:
            endpoints = db.query(HcpTenant).filter_by(enabled=True).all()
            for ep in endpoints:
                try:
                    asyncio.run(run_all_synthetic_probes(ep, db))
                except Exception as ex:
                    # A failed commit leaves the session unusable for the remaining endpoints.
                    db.rollback()
                    logger.warning("Failed to run HCP synthetic probes for endpoint %s: %s", ep.id, ex)
        finally:
            db.close()
    except Exception as e:
        logger.error("HCP synthetic probes job error: %s", e)


def _check_scheduled_reports() -> None:
    try:
        from app.services.report_schedules import dispatch_due_schedules
        db = SessionLocal()
        try:
            dispatch_due_schedules(db)
        finally:
            db.close()
    except Exception as e:
        logger.error("Scheduled report dispatch failed: %s", e)


def start_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler()
    db = SessionLocal()
    try:
        targets = db.query(Target).filter_by(enabled=True).all()
        
        for i, target in enumerate(targets):
            # Offset initial checks to prevent thundering herd
            initial_run_time = datetime.datetime.now() + datetime.timedelta(seconds=i * 1.5)
            if (target.type or "").lower() == "push":
                # Pushes could not arrive while Snoomp was down, so give hosts time to report again.
                initial_run_time += datetime.timedelta(seconds=grace_seconds(target.check_interval))
            
            scheduler.add_job(
                func=_make_job,
                trigger=IntervalTrigger(seconds=target.check_interval),
                args=[target.id, target.check_interval],
                id=f"check_{target.id}",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                next_run_time=initial_run_time,
                misfire_grace_time=30,
            )
            logger.info(f"Scheduled target job: {target.name} ({target.id}) every {target.check_interval}s")
    except Exception as e:
        logger.error(f"Error starting scheduler: {e}")
    finally:
        db.close()

    # Discord alert flusher. Cheap no-op when DISCORD_ALERTS_ENABLED is unset.
    import os
    flush_interval = int(os.getenv("DISCORD_FLUSH_INTERVAL", "10"))
    scheduler.add_job(
        func=_flush_discord_alerts,
        trigger=IntervalTrigger(seconds=flush_interval),
        id="discord_alert_flush",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=30,
        coalesce=True,
    )
    logger.info(f"Scheduled Discord alert flusher every {flush_interval}s")

    # Hourly retention purge avoids large daily backlogs; skipped at boot.
    import datetime as _dt
    scheduler.add_job(
        func=_purge_old_data,
        trigger=IntervalTrigger(hours=1),
        id="retention_purge",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=600,
        coalesce=True,
        next_run_time=_dt.datetime.now() + _dt.timedelta(minutes=5),
    )
    logger.info("Scheduled retention purge every hour")

    # Checks per hour, for the history of the Cockpit and the status pages
    from app.services import history
    scheduler.add_job(
        func=history.update_hours_job,
        trigger=IntervalTrigger(minutes=5),
        id="heartbeat_hours",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=300,
        coalesce=True,
        next_run_time=_dt.datetime.now() + _dt.timedelta(seconds=20),
    )

    scheduler.add_job(
        func=_poll_all_hcp_nodes,
        trigger=IntervalTrigger(seconds=60),
        id="hcp_node_metrics_poll",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=30,
        coalesce=True,
        next_run_time=_dt.datetime.now() + _dt.timedelta(seconds=15),
    )
    logger.info("Scheduled HCP node statistics polling every 60s")

    scheduler.add_job(
        func=_run_all_hcp_probes,
        trigger=IntervalTrigger(seconds=300),
        id="hcp_synthetic_probes_run",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=60,
        coalesce=True,
        next_run_time=_dt.datetime.now() + _dt.timedelta(seconds=30),
    )
    logger.info("Scheduled HCP synthetic namespace probes every 300s")

    from app.services import hcp_sync
    scheduler.add_job(
        func=hcp_sync.sync_all,
        trigger=IntervalTrigger(seconds=hcp_sync.SYNC_EVERY.total_seconds()),
        id="hcp_storage_sync",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=600,
        coalesce=True,
        next_run_time=_dt.datetime.now() + _dt.timedelta(seconds=60),
    )
    logger.info("Scheduled HCP storage sync every %s", hcp_sync.SYNC_EVERY)

    # HCP access logs: one read a day, two more tries, then one warning
    from app.services import hcp_log_service
    for job_id, func, hours in (
        ("hcp_log_read", hcp_log_service.read_daily, ",".join(map(str, hcp_log_service.DAILY_HOURS))),
        ("hcp_log_check", hcp_log_service.check_daily, str(hcp_log_service.DAILY_CHECK_HOUR)),
    ):
        scheduler.add_job(
            func=func,
            trigger=CronTrigger(hour=hours, minute=0, timezone=hcp_log_service.WIB),
            id=job_id,
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=600,
            coalesce=True,
        )
    # Daily: certificates that expire soon, and whether last night's database backup is there
    from app.services import backups, certificates
    for job_id, func, hour in (
        ("certificate_check", certificates.check_job, certificates.DAILY_HOUR),
        ("backup_check", backups.check_job, backups.DAILY_CHECK_HOUR),
    ):
        scheduler.add_job(
            func=func, trigger=CronTrigger(hour=hour, minute=0, timezone=hcp_log_service.WIB),
            id=job_id, replace_existing=True, max_instances=1, misfire_grace_time=3600, coalesce=True,
        )
    logger.info("Scheduled HCP access log read at %s:00 WIB", hcp_log_service.DAILY_HOURS)

    scheduler.add_job(
        func=_check_scheduled_reports,
        trigger=CronTrigger(minute=0, timezone=hcp_log_service.WIB),
        id="report_schedules_dispatch",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=600,
        coalesce=True,
    )
    logger.info("Scheduled report dispatch every hour on the hour (WIB)")

    scheduler.start()
    logger.info(f"Scheduler started with {len(scheduler.get_jobs())} jobs.")
    return scheduler

def stop_scheduler(scheduler: BackgroundScheduler) -> None:
    scheduler.shutdown(wait=False)
    logger.info("Scheduler stopped.")

def add_target_job(scheduler: BackgroundScheduler, target: Target, delay: float | None = 0) -> None:
    """
    Check the monitor after `delay` seconds and then at its interval. None waits one interval, which can
    be a whole day, so it is only for a change that the check does not depend on.
    """
    wait = target.check_interval if delay is None else delay
    scheduler.add_job(
        func=_make_job,
        trigger=IntervalTrigger(seconds=target.check_interval),
        args=[target.id, target.check_interval],
        id=f"check_{target.id}",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=30,
        coalesce=True,
        next_run_time=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=wait),
    )
    logger.info(f"Dynamically scheduled/updated job for target {target.name} ({target.id})")

def remove_target_job(scheduler: BackgroundScheduler, target_id: str) -> None:
    try:
        scheduler.remove_job(f"check_{target_id}")
        logger.info(f"Dynamically removed job for target {target_id}")
    except Exception:
        pass


def sync_target_jobs(scheduler: BackgroundScheduler, db) -> None:
    """Make the check jobs match the monitors in the database, after an import changed many at once."""
    enabled = {t.id: t for t in db.query(Target).filter(Target.enabled.is_(True))}
    for job in scheduler.get_jobs():
        if job.id.startswith("check_") and job.id[len("check_"):] not in enabled:
            scheduler.remove_job(job.id)
    for number, target in enumerate(enabled.values()):
        add_target_job(scheduler, target, delay=number * 1.5)  # not all at once
