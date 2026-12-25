import os
import logging
from sqlalchemy import create_engine, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

logger = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is required. Example: "
        "postgresql://snoomp_admin:<password>@db:5432/snoomp_db"
    )
if DATABASE_URL.startswith("sqlite"):
    raise RuntimeError(
        "SQLite is no longer supported. Snoomp requires PostgreSQL (TimescaleDB "
        "recommended) for the system_metrics hypertable."
    )

# pool_pre_ping recycles connections dropped by the database or an idle-timeout
# proxy — without it the first request after a DB restart fails.
engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=1800)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

#: Indexes that must exist on already-provisioned databases. Both Postgres and
#: SQLite support "CREATE INDEX IF NOT EXISTS", so no dialect branching needed.
_REQUIRED_INDEXES = (
    ("ix_heartbeats_checked_at",
     "CREATE INDEX IF NOT EXISTS ix_heartbeats_checked_at ON heartbeats (checked_at)"),
    ("ix_heartbeats_target_checked",
     "CREATE INDEX IF NOT EXISTS ix_heartbeats_target_checked ON heartbeats (target_id, checked_at)"),
)


def _ensure_indexes():
    """Create missing indexes on an existing schema. Never fatal."""
    db = SessionLocal()
    try:
        for name, ddl in _REQUIRED_INDEXES:
            try:
                db.execute(text(ddl))
                db.commit()
            except Exception as e:  # noqa: BLE001 — an index is not worth a boot failure
                db.rollback()
                logger.warning("Could not create index %s: %s: %s", name, type(e).__name__, e)
        logger.info("Index check complete.")
    finally:
        db.close()


def _migrate_lowercase_tags():
    """Ensure any existing targets have normalized lowercase tags in DB."""
    db = SessionLocal()
    try:
        from app.models.target import Target, normalize_tags
        targets = db.query(Target).filter(Target.tags.isnot(None)).all()
        changed = False
        for t in targets:
            cleaned = normalize_tags(t.tags)
            if t.tags != cleaned:
                t.tags = cleaned
                changed = True
        if changed:
            db.commit()
            logger.info("Migrated existing monitor tags to normalized lowercase in DB.")
    except Exception as e:
        db.rollback()
        logger.warning(f"Tag migration skipped: {e}")
    finally:
        db.close()


def _ensure_user_columns():
    """Ensure email and password reset columns exist on users table without external migrations."""
    db = SessionLocal()
    try:
        from sqlalchemy import inspect
        inspector = inspect(engine)
        if "users" in inspector.get_table_names():
            cols = {c["name"] for c in inspector.get_columns("users")}
            if "email" not in cols:
                db.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR;"))
                try:
                    db.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);"))
                except Exception:
                    pass
            if "reset_token" not in cols:
                db.execute(text("ALTER TABLE users ADD COLUMN reset_token VARCHAR;"))
                try:
                    db.execute(text("CREATE INDEX IF NOT EXISTS ix_users_reset_token ON users (reset_token);"))
                except Exception:
                    pass
            if "reset_token_expires" not in cols:
                db.execute(text("ALTER TABLE users ADD COLUMN reset_token_expires TIMESTAMP;"))
            if "token_version" not in cols:
                db.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0;"))
            if "password_temporary" not in cols:
                db.execute(text("ALTER TABLE users ADD COLUMN password_temporary BOOLEAN NOT NULL DEFAULT false;"))
            if "last_login_at" not in cols:
                db.execute(text("ALTER TABLE users ADD COLUMN last_login_at TIMESTAMP;"))
            # Older versions stored the token itself; now it is a SHA-256 hash of 64 characters.
            db.execute(text("UPDATE users SET reset_token = NULL WHERE length(reset_token) <> 64;"))
            db.commit()
    except Exception as e:
        db.rollback()
        logger.warning("User table column verification skipped: %s", e)
    finally:
        db.close()


def _repair_push_statuses():
    """
    Push heartbeats were stored as "(up,)" or '(critical,"...")' instead of the bare status.
    Left alone, the first push after the upgrade would look like a status change and send an alert.
    """
    if engine.dialect.name != "postgresql":
        return
    db = SessionLocal()
    try:
        for table, column in (("heartbeats", "status"), ("incidents", "from_status"), ("incidents", "to_status")):
            db.execute(text(
                f"UPDATE {table} SET {column} = substring({column} from '^[(]([a-z]+)') "
                f"WHERE {column} ~ '^[(][a-z]+,' AND target_id IN (SELECT id FROM targets WHERE type = 'push')"
            ))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning("Push status repair skipped: %s", e)
    finally:
        db.close()


def _ensure_hcp_columns():
    """Ensure is_cluster column exists on hcp_tenants table without external migrations."""
    db = SessionLocal()
    try:
        from sqlalchemy import inspect
        inspector = inspect(engine)
        if "hcp_tenants" in inspector.get_table_names():
            cols = {c["name"] for c in inspector.get_columns("hcp_tenants")}
            if "is_cluster" not in cols:
                db.execute(text("ALTER TABLE hcp_tenants ADD COLUMN is_cluster BOOLEAN DEFAULT FALSE;"))
                db.commit()
    except Exception as e:
        db.rollback()
        logger.warning("HCP tenants table column verification skipped: %s", e)
    finally:
        db.close()


def _ensure_hcp_log_columns():
    """
    Add the columns the corrected access log figures need.

    Rows from before them are removed: they put a day of requests in one hour, counted every ingest
    again and included management API calls. The logs can be read from HCP again.
    """
    from sqlalchemy import inspect

    db = SessionLocal()
    try:
        columns = {
            table: {c["name"] for c in inspect(engine).get_columns(table)}
            for table in ("hcp_stream_aggregates", "hcp_log_ingest_jobs")
        }
        if "duration_counts" not in columns["hcp_stream_aggregates"]:
            db.execute(text("DELETE FROM hcp_stream_aggregates"))
            db.execute(text("ALTER TABLE hcp_stream_aggregates ADD COLUMN duration_counts JSON"))
        if "findings" not in columns["hcp_log_ingest_jobs"]:
            db.execute(text("ALTER TABLE hcp_log_ingest_jobs ADD COLUMN findings JSON"))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("HCP access log columns could not be added: %s", e)
    finally:
        db.close()


def _ensure_target_columns():
    """Not caught: without this column no monitor can be read."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as connection:
        connection.execute(text(
            "ALTER TABLE targets ADD COLUMN IF NOT EXISTS credential_id VARCHAR REFERENCES credentials (id) ON DELETE RESTRICT"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_targets_credential_id ON targets (credential_id)"))


def _ensure_incident_columns():
    """Cause, note and owner of a problem, and the checks per hour that were in planned maintenance."""
    if engine.dialect.name != "postgresql":
        return
    db = SessionLocal()
    try:
        for column, kind in (("cause", "VARCHAR"), ("note", "VARCHAR"), ("owner", "VARCHAR"),
                             ("updated_by", "VARCHAR"), ("updated_at", "TIMESTAMP")):
            db.execute(text(f"ALTER TABLE incidents ADD COLUMN IF NOT EXISTS {column} {kind}"))
        db.execute(text("ALTER TABLE heartbeat_hours ADD COLUMN IF NOT EXISTS planned INTEGER NOT NULL DEFAULT 0"))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("Incident columns could not be added: %s", e)
    finally:
        db.close()


def _close_replaced_incidents():
    """
    Give an end to problems that never got one: those replaced by a later problem of the same
    monitor, and those of a monitor that is paused or deleted.
    """
    if engine.dialect.name != "postgresql":
        return
    db = SessionLocal()
    try:
        replaced = db.execute(text("""
            UPDATE incidents i SET resolved_at = GREATEST(i.started_at, n.next_at)
            FROM (SELECT id, LEAD(started_at) OVER (PARTITION BY target_id ORDER BY id) AS next_at FROM incidents) n
            WHERE n.id = i.id AND i.resolved_at IS NULL AND n.next_at IS NOT NULL
        """)).rowcount
        unwatched = db.execute(text("""
            UPDATE incidents i SET resolved_at = GREATEST(i.started_at, COALESCE(
                (SELECT MAX(h.checked_at) FROM heartbeats h WHERE h.target_id = i.target_id), i.started_at))
            WHERE i.resolved_at IS NULL AND NOT EXISTS (SELECT 1 FROM targets t WHERE t.id = i.target_id AND t.enabled)
        """)).rowcount
        db.commit()
        if replaced or unwatched:
            logger.info("Ended %d replaced problems and %d of paused or deleted monitors", replaced, unwatched)
    except Exception as e:
        db.rollback()
        logger.warning("Old incidents could not be ended: %s", e)
    finally:
        db.close()


def init_db():
    # Import models to ensure they are registered on Base
    from app.models.user import User
    from app.models.target import Target
    from app.models.metrics import SystemMetrics
    from app.models.heartbeat import Heartbeat
    from app.models.incident import Incident
    from app.models.heartbeat_hour import HeartbeatHour  # noqa: F401
    from app.models.certificate import CertificateWarning  # noqa: F401
    from app.models.maintenance import Maintenance, MaintenanceTarget  # noqa: F401
    from app.models.credential import Credential  # noqa: F401
    from app.models.audit import AuditEntry  # noqa: F401
    from app.models.vault_key import VaultKey  # noqa: F401
    from app.models.setting import Setting
    from app.models.notification import Notification
    from app.models.hcp import HcpTenant
    from app.models.hcp_stream import (
        HcpNodeMetric,
        HcpSyntheticProbeResult,
        HcpStreamAggregate,
        HcpLogIngestJob,
    )

    Base.metadata.create_all(bind=engine)
    logger.info("Database tables created successfully.")

    _ensure_indexes()
    _ensure_target_columns()
    _ensure_user_columns()
    _ensure_hcp_columns()
    _ensure_hcp_log_columns()
    _repair_push_statuses()
    _ensure_incident_columns()
    _close_replaced_incidents()
    _migrate_lowercase_tags()

    # TimescaleDB extension/hypertable queries are Postgres-only
    if engine.dialect.name == "postgresql":
        db = SessionLocal()
        try:
            db.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;"))
            db.commit()
            logger.info("TimescaleDB extension verified/enabled.")

            db.execute(text("""
                SELECT create_hypertable('system_metrics', 'checked_at', if_not_exists => TRUE);
            """))
            db.commit()
            logger.info("TimescaleDB hypertable for system_metrics verified/created.")
        except Exception as e:
            logger.warning(f"TimescaleDB hypertable init skipped (standard Postgres?): {type(e).__name__}: {e}")
            db.rollback()
        finally:
            db.close()
