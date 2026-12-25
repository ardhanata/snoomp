"""
Batched time-series retention pruning. Small transactions avoid long write
locks on SQLite and heavy bloat on Postgres before autovacuum catches up.
"""

import datetime
import logging

from sqlalchemy import delete, func, select

from app.database import SessionLocal
from app.models.heartbeat import Heartbeat
from app.models.metrics import SystemMetrics

logger = logging.getLogger(__name__)

#: Rows removed per transaction.
BATCH_SIZE = 5_000

#: Cap batches per run so an initial large backlog cannot monopolize the scheduler.
MAX_BATCHES_PER_RUN = 40


#: HCP node readings and probes. The page shows seven days at most; the 223 buckets of one cluster
#: add 64,000 rows a day.
HCP_RETENTION = datetime.timedelta(days=14)
#: What Snoomp stored from the HCP access logs. The logs on HCP are not touched.
HCP_LOG_RETENTION = datetime.timedelta(days=90)


def purge_hcp_history(now: datetime.datetime | None = None) -> int:
    """Delete HCP node readings and probes after 14 days, access log data after 90. Never raises."""
    from app.models.hcp_stream import HcpLogIngestJob, HcpNodeMetric, HcpStreamAggregate, HcpSyntheticProbeResult

    now = now or datetime.datetime.utcnow()
    removed = 0
    db = SessionLocal()
    try:
        for model, column, keep in (
            (HcpNodeMetric, HcpNodeMetric.timestamp, HCP_RETENTION),
            (HcpSyntheticProbeResult, HcpSyntheticProbeResult.timestamp, HCP_RETENTION),
            (HcpStreamAggregate, HcpStreamAggregate.interval_start, HCP_LOG_RETENTION),
            (HcpLogIngestJob, HcpLogIngestJob.started_at, HCP_LOG_RETENTION),
        ):
            removed += _prune_model(db, model, now - keep, column)
        if removed:
            logger.info("Removed %d old rows of HCP history", removed)
    except Exception as exc:  # noqa: BLE001 — housekeeping must never be fatal
        db.rollback()
        logger.error("HCP history purge failed: %s: %s", type(exc).__name__, exc)
    finally:
        db.close()
    return removed


#: The change log
AUDIT_RETENTION = datetime.timedelta(days=365)


def purge_audit_log(now: datetime.datetime | None = None) -> int:
    """Delete entries of the change log after a year. Never raises."""
    from app.models.audit import AuditEntry

    db = SessionLocal()
    try:
        return _prune_model(db, AuditEntry, (now or datetime.datetime.utcnow()) - AUDIT_RETENTION, AuditEntry.at)
    except Exception as exc:  # noqa: BLE001 — housekeeping must never be fatal
        db.rollback()
        logger.error("Change log purge failed: %s: %s", type(exc).__name__, exc)
        return 0
    finally:
        db.close()


def _cutoff_for(model, days: int) -> datetime.datetime:
    """
    Build a naive or aware cutoff matching checked_at's column timezone so Postgres
    does not reinterpret naive values in the session timezone.
    """
    column_type = model.__table__.c.checked_at.type
    if getattr(column_type, "timezone", False):
        return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    return datetime.datetime.utcnow() - datetime.timedelta(days=days)


def _prune_model(db, model, cutoff: datetime.datetime, column=None) -> int:
    column = model.checked_at if column is None else column
    removed = 0
    for _ in range(MAX_BATCHES_PER_RUN):
        # Select the ids first: SQLite does not support DELETE ... LIMIT, and
        # doing it this way behaves identically on both supported backends.
        ids = db.execute(
            select(model.id)
            .where(column < cutoff)
            .limit(BATCH_SIZE)
        ).scalars().all()

        if not ids:
            break

        db.execute(delete(model).where(model.id.in_(ids)))
        db.commit()
        removed += len(ids)

        if len(ids) < BATCH_SIZE:
            break

    return removed


def purge_old_data(retention_days: int | None = None) -> dict[str, int]:
    """
    Delete heartbeats and metrics past defaults.retention_days (or explicit days).
    Never raises so retention failures cannot take down the scheduler.
    """
    db = SessionLocal()
    try:
        if retention_days is None:
            from app.services.settings_store import get_section
            retention_days = int(get_section("defaults", db).get("retention_days") or 0)

        if retention_days <= 0:
            logger.debug("Retention disabled (retention_days=%s)", retention_days)
            return {"heartbeats": 0, "metrics": 0}

        hb_cutoff = _cutoff_for(Heartbeat, retention_days)

        # Abort if every heartbeat predates the cutoff: likely a wrong clock or setting.
        newest = db.execute(select(func.max(Heartbeat.checked_at))).scalar()
        if newest is not None and newest < hb_cutoff:
            logger.error(
                "Refusing to purge: newest heartbeat (%s) predates the cutoff (%s). "
                "Check retention_days and the system clock.", newest, hb_cutoff,
            )
            return {"heartbeats": 0, "metrics": 0}

        heartbeats = _prune_model(db, Heartbeat, hb_cutoff)
        # Plain DELETEs serve both SQLite and Postgres; TimescaleDB drop_chunks()
        # would be faster if system_metrics grows large.
        metrics = _prune_model(db, SystemMetrics, _cutoff_for(SystemMetrics, retention_days))

        if heartbeats or metrics:
            logger.info(
                "Retention purge removed %d heartbeats and %d metric rows older than %s",
                heartbeats, metrics, hb_cutoff.isoformat(),
            )
        return {"heartbeats": heartbeats, "metrics": metrics}

    except Exception as exc:  # noqa: BLE001 — housekeeping must never be fatal
        logger.error("Retention purge failed: %s: %s", type(exc).__name__, exc)
        try:
            db.rollback()
        except Exception:
            pass
        return {"heartbeats": 0, "metrics": 0}
    finally:
        db.close()
