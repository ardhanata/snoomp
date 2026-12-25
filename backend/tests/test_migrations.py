"""The database of a new Snoomp, of an older one, and of the code must be the same."""
import datetime

import pytest
from sqlalchemy import create_engine, inspect, text

from app import migrate


@pytest.fixture
def engine(database_url):
    """An empty database beside the one of the other tests."""
    server = create_engine(database_url, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text("DROP DATABASE IF EXISTS migrations_test WITH (FORCE)"))
        connection.execute(text("CREATE DATABASE migrations_test"))
    made = create_engine(server.url.set(database="migrations_test"))
    yield made
    made.dispose()
    with server.connect() as connection:
        connection.execute(text("DROP DATABASE migrations_test WITH (FORCE)"))
    server.dispose()


def run(engine, *statements):
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def rows(engine, query):
    with engine.connect() as connection:
        return connection.execute(text(query)).all()


def test_a_new_database_agrees_with_the_code(engine):
    """Fails when a model changes without a migration: alembic revision --autogenerate -m "text"."""
    migrate.upgrade(engine)
    with engine.connect() as connection:
        assert migrate.differences(connection) == []


#: What the versions before 1.7.0 did not have.
OLDER = (
    "DROP TABLE alembic_version, vault_keys, audit_log, maintenance, maintenance_targets, certificate_warnings",
    "ALTER TABLE targets DROP COLUMN credential_id",
    "DROP TABLE credentials",
    "ALTER TABLE users DROP COLUMN email, DROP COLUMN password_temporary, DROP COLUMN token_version, DROP COLUMN last_login_at",
    "ALTER TABLE incidents DROP COLUMN cause, DROP COLUMN note, DROP COLUMN owner, DROP COLUMN updated_by, DROP COLUMN updated_at",
    "ALTER TABLE heartbeat_hours DROP COLUMN planned",
    "ALTER TABLE hcp_stream_aggregates DROP COLUMN duration_counts",
    "ALTER TABLE hcp_log_ingest_jobs DROP COLUMN findings",
    "ALTER TABLE hcp_tenants ALTER COLUMN is_cluster DROP NOT NULL, ALTER COLUMN is_cluster SET DEFAULT false",
    "DROP INDEX ix_heartbeats_target_checked",
)
DATA = (
    """INSERT INTO targets (id, name, type, host, check_interval, enabled, tags, created_at, updated_at) VALUES
       ('push', 'a', 'push', 'h', 60, true, '["PROD", " prod ", "Span"]', now(), now()),
       ('off', 'b', 'ping', 'h', 60, false, null, now(), now())""",
    "INSERT INTO heartbeats (target_id, status, checked_at) VALUES ('push', '(critical,\"x\")', now()), ('off', 'down', '2026-01-02')",
    """INSERT INTO incidents (target_id, from_status, to_status, started_at) VALUES
       ('push', 'up', '(down,)', '2026-01-01'), ('push', 'down', 'critical', '2026-01-03'), ('off', 'up', 'down', '2026-01-01')""",
    """INSERT INTO hcp_tenants (id, name, host, port, tenant_name, is_cluster, username, password, ignore_tls, enabled, check_interval,
       last_status, created_at, updated_at) VALUES ('h', 'h', 'h', 1, 't', null, 'u', 'p', true, true, 60, 'up', now(), now())""",
    """INSERT INTO users (username, hashed_password, role, is_active, reset_token, created_at)
       VALUES ('admin', 'x', 'admin', true, 'the-token-itself', now())""",
)


def test_an_older_database_becomes_the_same_and_keeps_its_data(engine):
    migrate.upgrade(engine)
    run(engine, *OLDER, *DATA)
    migrate.upgrade(engine)

    with engine.connect() as connection:
        assert migrate.differences(connection) == []
    assert "ix_heartbeats_target_checked" in {i["name"] for i in inspect(engine).get_indexes("heartbeats")}
    assert rows(engine, "SELECT tags FROM targets WHERE id = 'push'") == [(["prod", "span"],)]
    assert set(rows(engine, "SELECT target_id, status FROM heartbeats")) == {("push", "critical"), ("off", "down")}
    # The last problem of a monitor in operation stays open; the others get their end.
    assert rows(engine, "SELECT target_id, to_status, resolved_at FROM incidents ORDER BY id") == [
        ("push", "down", datetime.datetime(2026, 1, 3)), ("push", "critical", None), ("off", "down", datetime.datetime(2026, 1, 2))]
    assert rows(engine, "SELECT is_cluster FROM hcp_tenants") == [(False,)]
    assert rows(engine, "SELECT reset_token, token_version, password_temporary FROM users") == [(None, 0, False)]


def test_a_second_start_changes_nothing(engine, monkeypatch):
    migrate.upgrade(engine)
    monkeypatch.setattr(migrate.command, "upgrade", lambda *_: pytest.fail("ran again"))
    migrate.upgrade(engine)


def test_after_a_rollback_a_newer_database_stays_as_it_is(engine, caplog):
    migrate.upgrade(engine)
    run(engine, "UPDATE alembic_version SET version_num = '9999'")
    migrate.upgrade(engine)
    assert rows(engine, "SELECT version_num FROM alembic_version") == [("9999",)] and "newer version" in caplog.text


def test_a_migration_that_fails_leaves_the_database_as_it_was(engine):
    migrate.upgrade(engine)
    run(engine, *OLDER, *DATA)
    # Two people with one name cannot be: the new unique index stops the migration near its end.
    run(engine, "DROP INDEX ix_users_username", "INSERT INTO users (username, hashed_password, role, is_active, created_at) "
                "VALUES ('admin', 'x', 'admin', true, now())")
    with pytest.raises(Exception, match="ix_users_username"):
        migrate.upgrade(engine)
    assert "credentials" not in inspect(engine).get_table_names()
    assert rows(engine, "SELECT count(*) FROM targets") == [(2,)]


def test_the_status_command(engine, monkeypatch, capsys):
    monkeypatch.setattr("app.database.engine", engine)
    monkeypatch.setattr("sys.argv", ["migrate", "status"])
    migrate.upgrade(engine)
    assert migrate.main() == 0 and "agrees with the code" in capsys.readouterr().out
    run(engine, "ALTER TABLE targets DROP COLUMN port")
    assert migrate.main() == 1 and "port" in capsys.readouterr().out
