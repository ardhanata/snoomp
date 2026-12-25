"""
The database of version 1.6.1 with the changes up to 1.7.0. It is the start for a new Snoomp, and it
brings a database of any version before to the same form: those versions had no numbers.

The tables are written out here and not read from the models, which change later.
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None

TABLES = sa.MetaData()

sa.Table(
    "audit_log", TABLES,
    sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
    sa.Column("at", sa.DateTime(), nullable=False),
    sa.Column("actor", sa.String(), nullable=False),
    sa.Column("ip", sa.String(), nullable=True),
    sa.Column("action", sa.String(), nullable=False),
    sa.Column("object_type", sa.String(), nullable=False),
    sa.Column("object_id", sa.String(), nullable=True),
    sa.Column("object_name", sa.String(), nullable=False),
    sa.Column("changes", sa.JSON(), nullable=False),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_audit_log_actor", "actor"),
    sa.Index("ix_audit_log_at", "at"),
)
sa.Table(
    "certificate_warnings", TABLES,
    sa.Column("target_id", sa.String(), nullable=False),
    sa.Column("days", sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint("target_id"),
)
sa.Table(
    "credentials", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("name", sa.String(), nullable=False),
    sa.Column("kind", sa.String(), nullable=False),
    sa.Column("username", sa.String(), nullable=True),
    sa.Column("secret_json", sa.JSON(), nullable=False),
    sa.Column("allowed_hosts", sa.JSON(), nullable=False),
    sa.Column("updated_by", sa.String(), nullable=True),
    sa.Column("updated_at", sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("name"),
)
sa.Table(
    "hcp_tenants", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("name", sa.String(), nullable=False),
    sa.Column("host", sa.String(), nullable=False),
    sa.Column("port", sa.Integer(), nullable=False),
    sa.Column("tenant_name", sa.String(), nullable=False),
    sa.Column("is_cluster", sa.Boolean(), nullable=False),
    sa.Column("username", sa.String(), nullable=False),
    sa.Column("password", sa.String(), nullable=False),
    sa.Column("ignore_tls", sa.Boolean(), nullable=False),
    sa.Column("site", sa.String(), nullable=True),
    sa.Column("enabled", sa.Boolean(), nullable=False),
    sa.Column("check_interval", sa.Integer(), nullable=False),
    sa.Column("last_status", sa.String(), nullable=False),
    sa.Column("last_sync_at", sa.DateTime(), nullable=True),
    sa.Column("last_response_time_ms", sa.Float(), nullable=True),
    sa.Column("last_error", sa.String(), nullable=True),
    sa.Column("metrics_cache", sa.JSON(), nullable=True),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.Column("updated_at", sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint("id"),
)
sa.Table(
    "heartbeat_hours", TABLES,
    sa.Column("target_id", sa.String(), nullable=False),
    sa.Column("hour", sa.DateTime(), nullable=False),
    sa.Column("checks", sa.Integer(), nullable=False),
    sa.Column("down", sa.Integer(), nullable=False),
    sa.Column("warn", sa.Integer(), nullable=False),
    sa.Column("ms_sum", sa.Float(), nullable=False),
    sa.Column("ms_count", sa.Integer(), nullable=False),
    sa.Column("planned", sa.Integer(), server_default="0", nullable=False),
    sa.PrimaryKeyConstraint("target_id", "hour"),
    sa.Index("ix_heartbeat_hours_hour", "hour"),
)
sa.Table(
    "heartbeats", TABLES,
    sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column("target_id", sa.String(), nullable=False),
    sa.Column("status", sa.String(), nullable=False),
    sa.Column("response_time_ms", sa.Float(), nullable=True),
    sa.Column("checked_at", sa.DateTime(), nullable=False),
    sa.Column("error", sa.String(), nullable=True),
    sa.Column("msg", sa.String(), nullable=True),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_heartbeats_checked_at", "checked_at"),
    sa.Index("ix_heartbeats_target_checked", "target_id", "checked_at"),
    sa.Index("ix_heartbeats_target_id", "target_id"),
)
sa.Table(
    "incidents", TABLES,
    sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
    sa.Column("target_id", sa.String(), nullable=False),
    sa.Column("from_status", sa.String(), nullable=False),
    sa.Column("to_status", sa.String(), nullable=False),
    sa.Column("started_at", sa.DateTime(), nullable=False),
    sa.Column("resolved_at", sa.DateTime(), nullable=True),
    sa.Column("cause", sa.String(), nullable=True),
    sa.Column("note", sa.String(), nullable=True),
    sa.Column("owner", sa.String(), nullable=True),
    sa.Column("updated_by", sa.String(), nullable=True),
    sa.Column("updated_at", sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_incidents_target_id", "target_id"),
)
sa.Table(
    "maintenance", TABLES,
    sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
    sa.Column("reason", sa.String(), nullable=False),
    sa.Column("starts_at", sa.DateTime(), nullable=False),
    sa.Column("ends_at", sa.DateTime(), nullable=False),
    sa.Column("created_by", sa.String(), nullable=False),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.Column("late", sa.Boolean(), nullable=False),
    sa.Column("late_reason", sa.String(), nullable=True),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_maintenance_ends_at", "ends_at"),
)
sa.Table(
    "maintenance_targets", TABLES,
    sa.Column("maintenance_id", sa.Integer(), nullable=False),
    sa.Column("target_id", sa.String(), nullable=False),
    sa.PrimaryKeyConstraint("maintenance_id", "target_id"),
    sa.Index("ix_maintenance_targets_target_id", "target_id"),
)
sa.Table(
    "notifications", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("name", sa.String(), nullable=False),
    sa.Column("type", sa.String(), nullable=False),
    sa.Column("is_default", sa.Boolean(), nullable=False),
    sa.Column("active", sa.Boolean(), nullable=False),
    sa.Column("config_json", sa.JSON(), nullable=False),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.Column("updated_at", sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint("id"),
)
sa.Table(
    "settings", TABLES,
    sa.Column("key", sa.String(), nullable=False),
    sa.Column("value_json", sa.JSON(), nullable=True),
    sa.Column("updated_at", sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint("key"),
)
sa.Table(
    "status_pages", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("name", sa.String(), nullable=False),
    sa.Column("slug", sa.String(), nullable=False),
    sa.Column("description", sa.String(), nullable=True),
    sa.Column("monitor_ids", sa.JSON(), nullable=False),
    sa.Column("is_public", sa.Boolean(), nullable=True),
    sa.Column("logo_url", sa.String(), nullable=True),
    sa.Column("custom_css", sa.String(), nullable=True),
    sa.Column("created_by", sa.String(), nullable=True),
    sa.Column("created_at", sa.DateTime(), nullable=True),
    sa.Column("updated_at", sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("slug"),
)
sa.Table(
    "system_metrics", TABLES,
    sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column("target_id", sa.String(), nullable=False),
    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("cpu_percent", sa.Float(), nullable=True),
    sa.Column("mem_percent", sa.Float(), nullable=True),
    sa.Column("disk_percent", sa.Float(), nullable=True),
    sa.Column("uptime", sa.String(), nullable=True),
    sa.Column("details_json", sa.JSON(), nullable=True),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_system_metrics_checked_at", "checked_at"),
    sa.Index("ix_system_metrics_target_id", "target_id"),
)
sa.Table(
    "users", TABLES,
    sa.Column("id", sa.Integer(), nullable=False),
    sa.Column("username", sa.String(), nullable=False),
    sa.Column("email", sa.String(), nullable=True),
    sa.Column("hashed_password", sa.String(), nullable=False),
    sa.Column("role", sa.String(), nullable=False),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    sa.Column("reset_token", sa.String(), nullable=True),
    sa.Column("reset_token_expires", sa.DateTime(), nullable=True),
    sa.Column("token_version", sa.Integer(), server_default="0", nullable=False),
    sa.Column("password_temporary", sa.Boolean(), server_default="false", nullable=False),
    sa.Column("last_login_at", sa.DateTime(), nullable=True),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_users_email", "email", unique=True),
    sa.Index("ix_users_id", "id"),
    sa.Index("ix_users_reset_token", "reset_token"),
    sa.Index("ix_users_username", "username", unique=True),
)
sa.Table(
    "vault_keys", TABLES,
    sa.Column("version", sa.Integer(), autoincrement=False, nullable=False),
    sa.Column("wrapped", sa.LargeBinary(), nullable=False),
    sa.Column("active", sa.Boolean(), nullable=False),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint("version"),
)
sa.Table(
    "hcp_log_ingest_jobs", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("hcp_id", sa.String(), nullable=False),
    sa.Column("status", sa.String(), nullable=False),
    sa.Column("records_processed", sa.Integer(), nullable=False),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("findings", sa.JSON(), nullable=True),
    sa.Column("started_at", sa.DateTime(), nullable=False),
    sa.Column("completed_at", sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(["hcp_id"], ["hcp_tenants.id"], ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_hcp_log_ingest_jobs_hcp_id", "hcp_id"),
)
sa.Table(
    "hcp_node_metrics", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("hcp_id", sa.String(), nullable=False),
    sa.Column("node_number", sa.Integer(), nullable=False),
    sa.Column("frontend_ip", sa.String(), nullable=True),
    sa.Column("backend_ip", sa.String(), nullable=True),
    sa.Column("cpu_user", sa.Float(), nullable=False),
    sa.Column("cpu_system", sa.Float(), nullable=False),
    sa.Column("cpu_total", sa.Float(), nullable=False),
    sa.Column("io_wait", sa.Float(), nullable=False),
    sa.Column("swap_out", sa.Float(), nullable=False),
    sa.Column("open_http_connections", sa.Integer(), nullable=False),
    sa.Column("open_https_connections", sa.Integer(), nullable=False),
    sa.Column("max_http_connections", sa.Integer(), nullable=False),
    sa.Column("max_https_connections", sa.Integer(), nullable=False),
    sa.Column("frontend_bytes_read", sa.Float(), nullable=False),
    sa.Column("frontend_bytes_written", sa.Float(), nullable=False),
    sa.Column("backend_bytes_read", sa.Float(), nullable=False),
    sa.Column("backend_bytes_written", sa.Float(), nullable=False),
    sa.Column("timestamp", sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(["hcp_id"], ["hcp_tenants.id"], ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_hcp_node_metrics_hcp_id", "hcp_id"),
    sa.Index("ix_hcp_node_metrics_node_number", "node_number"),
    sa.Index("ix_hcp_node_metrics_timestamp", "timestamp"),
)
sa.Table(
    "hcp_stream_aggregates", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("hcp_id", sa.String(), nullable=False),
    sa.Column("tenant_name", sa.String(), nullable=False),
    sa.Column("namespace_name", sa.String(), nullable=False),
    sa.Column("client_ip", sa.String(), nullable=True),
    sa.Column("http_method", sa.String(), nullable=False),
    sa.Column("status_class", sa.String(), nullable=False),
    sa.Column("status_code", sa.Integer(), nullable=False),
    sa.Column("requests_count", sa.Integer(), nullable=False),
    sa.Column("bytes_in", sa.Float(), nullable=False),
    sa.Column("bytes_out", sa.Float(), nullable=False),
    sa.Column("duration_ms_avg", sa.Float(), nullable=False),
    sa.Column("duration_ms_p50", sa.Float(), nullable=False),
    sa.Column("duration_ms_p95", sa.Float(), nullable=False),
    sa.Column("duration_counts", sa.JSON(), nullable=True),
    sa.Column("interval_start", sa.DateTime(), nullable=False),
    sa.Column("interval_end", sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(["hcp_id"], ["hcp_tenants.id"], ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_hcp_stream_aggregates_client_ip", "client_ip"),
    sa.Index("ix_hcp_stream_aggregates_hcp_id", "hcp_id"),
    sa.Index("ix_hcp_stream_aggregates_interval_start", "interval_start"),
    sa.Index("ix_hcp_stream_aggregates_namespace_name", "namespace_name"),
    sa.Index("ix_hcp_stream_aggregates_tenant_name", "tenant_name"),
)
sa.Table(
    "hcp_synthetic_probe_results", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("hcp_id", sa.String(), nullable=False),
    sa.Column("tenant_name", sa.String(), nullable=False),
    sa.Column("namespace_name", sa.String(), nullable=False),
    sa.Column("node_number", sa.Integer(), nullable=True),
    sa.Column("operation", sa.String(), nullable=False),
    sa.Column("status_code", sa.Integer(), nullable=False),
    sa.Column("latency_ms", sa.Float(), nullable=False),
    sa.Column("success", sa.Boolean(), nullable=False),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("timestamp", sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(["hcp_id"], ["hcp_tenants.id"], ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_hcp_synthetic_probe_results_hcp_id", "hcp_id"),
    sa.Index("ix_hcp_synthetic_probe_results_namespace_name", "namespace_name"),
    sa.Index("ix_hcp_synthetic_probe_results_tenant_name", "tenant_name"),
    sa.Index("ix_hcp_synthetic_probe_results_timestamp", "timestamp"),
)
sa.Table(
    "targets", TABLES,
    sa.Column("id", sa.String(), nullable=False),
    sa.Column("name", sa.String(), nullable=False),
    sa.Column("type", sa.String(), nullable=False),
    sa.Column("host", sa.String(), nullable=False),
    sa.Column("port", sa.Integer(), nullable=True),
    sa.Column("path", sa.String(), nullable=True),
    sa.Column("check_interval", sa.Integer(), nullable=False),
    sa.Column("enabled", sa.Boolean(), nullable=False),
    sa.Column("tags", sa.JSON(), nullable=True),
    sa.Column("config_json", sa.JSON(), nullable=True),
    sa.Column("credential_id", sa.String(), nullable=True),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.Column("updated_at", sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(["credential_id"], ["credentials.id"], ondelete="RESTRICT"),
    sa.PrimaryKeyConstraint("id"),
    sa.Index("ix_targets_credential_id", "credential_id"),
)

#: Values for the rows that exist before one of these columns.
FILL = {("hcp_tenants", "is_cluster"): sa.false()}


def upgrade() -> None:
    connection = op.get_bind()
    found = sa.inspect(connection)
    before = {name: {c["name"]: c for c in found.get_columns(name)} for name in found.get_table_names() if name in TABLES.tables}

    if "hcp_stream_aggregates" in before and "duration_counts" not in before["hcp_stream_aggregates"]:
        # They counted each read of a log again. The logs can be read from HCP once more.
        op.execute("DELETE FROM hcp_stream_aggregates")

    TABLES.create_all(connection)
    for name, columns in before.items():
        for column in TABLES.tables[name].columns:
            fill = FILL.get((name, column.name))
            if column.name not in columns:
                op.add_column(name, sa.Column(
                    column.name, column.type, *(sa.ForeignKey(k.target_fullname, ondelete=k.ondelete) for k in column.foreign_keys),
                    nullable=column.nullable, server_default=fill if fill is not None else column.server_default))
            if fill is not None:
                # An older version added it with a default and without NOT NULL.
                op.execute(sa.update(TABLES.tables[name]).where(column.is_(None)).values({column.name: fill}))
                op.alter_column(name, column.name, nullable=False, server_default=None)
        for index in TABLES.tables[name].indexes:
            index.create(connection, checkfirst=True)

    if before:
        repair(connection)


def repair(connection: sa.Connection) -> None:
    """Faults that versions before 1.7.0 left in the data."""
    # The reset token itself was stored; now it is a hash of 64 characters.
    op.execute("UPDATE users SET reset_token = NULL WHERE length(reset_token) <> 64")

    # Push monitors had "(up,)" as their status. The next push would look like a change and send an alert.
    for table, column in (("heartbeats", "status"), ("incidents", "from_status"), ("incidents", "to_status")):
        op.execute(
            f"UPDATE {table} SET {column} = substring({column} from '^[(]([a-z]+)') "
            f"WHERE {column} ~ '^[(][a-z]+,' AND target_id IN (SELECT id FROM targets WHERE type = 'push')")

    # Problems without an end: replaced by a later one, or of a monitor that is off or deleted.
    op.execute("""
        UPDATE incidents i SET resolved_at = GREATEST(i.started_at, n.next_at)
        FROM (SELECT id, LEAD(started_at) OVER (PARTITION BY target_id ORDER BY id) AS next_at FROM incidents) n
        WHERE n.id = i.id AND i.resolved_at IS NULL AND n.next_at IS NOT NULL""")
    op.execute("""
        UPDATE incidents i SET resolved_at = GREATEST(i.started_at, COALESCE(
            (SELECT MAX(h.checked_at) FROM heartbeats h WHERE h.target_id = i.target_id), i.started_at))
        WHERE i.resolved_at IS NULL AND NOT EXISTS (SELECT 1 FROM targets t WHERE t.id = i.target_id AND t.enabled)""")

    targets = TABLES.tables["targets"]
    for id_, tags in connection.execute(sa.select(targets.c.id, targets.c.tags)).all():
        names = tags.split(",") if isinstance(tags, str) else tags or []
        clean = list(dict.fromkeys(t.strip().lower() for t in names if isinstance(t, str) and t.strip()))
        if tags and clean != tags:
            connection.execute(targets.update().where(targets.c.id == id_).values(tags=clean))
