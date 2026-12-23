"""A host that hangs must not hold a worker: every check has an upper bound."""
import asyncio
import re
import time
from unittest.mock import MagicMock, patch

import asyncssh
import pytest

import worker.tasks as tasks
from app.checkers import db_check, mongodb, ssh


def _run(coro):
    start = time.monotonic()
    return asyncio.run(coro), time.monotonic() - start


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(ssh, "CONNECT_TIMEOUT", 0.2)
    monkeypatch.setattr(ssh, "MIN_TOTAL_TIMEOUT", 3)


def test_ssh_unreachable_host_is_down_after_two_short_attempts(monkeypatch, fast):
    attempts = []

    async def never(self, *args, **kwargs):
        attempts.append(1)
        await asyncio.sleep(60)

    monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", never)
    result, took = _run(ssh.check_ssh("10.9.9.9", "u", password="p"))
    assert result.status == "down" and result.error == "SSH connection to 10.9.9.9:22 timed out"
    assert len(attempts) == 2 and took < 2


def test_ssh_silent_server_stays_within_the_total(fast):
    async def go():
        async def silent(reader, writer):
            await asyncio.sleep(60)
        server = await asyncio.start_server(silent, "127.0.0.2", 0)
        try:
            return await ssh.check_ssh("127.0.0.2", "u", password="p", timeout=1, port=server.sockets[0].getsockname()[1])
        finally:
            server.close()

    result, took = _run(go())
    assert result.status == "down" and result.error
    assert took < 4


def test_ssh_hanging_command_is_reported(monkeypatch):
    class Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def run(self, command, timeout):
            raise asyncssh.TimeoutError(None, command, None, None, None, None, "", "")

    monkeypatch.setattr(ssh.asyncssh, "connect", lambda *a, **k: Conn())
    result, _ = _run(ssh.check_ssh("10.9.9.9", "u", password="p", timeout=7))
    assert result.status == "down" and result.error == "SSH command timed out after 7s"


def test_ssh_sign_in_keeps_its_longer_limit(monkeypatch):
    seen = {}

    def connect(*args, **kwargs):
        seen.update(kwargs)
        raise asyncssh.PermissionDenied("no")

    monkeypatch.setattr(ssh.asyncssh, "connect", connect)
    _run(ssh.check_ssh("10.9.9.9", "u", password="p", timeout=15))
    assert seen["connect_timeout"] == 4 and 14 < seen["login_timeout"] <= 15


def test_mongodb_limits_every_phase_and_closes_after_a_failure():
    client = MagicMock()
    client.admin.command.side_effect = RuntimeError("boom")
    with patch.object(mongodb, "MongoClient", return_value=client) as create:
        assert mongodb.check_mongodb("mongodb://h", timeout=3).status == "down"
    for option in ("serverSelectionTimeoutMS", "connectTimeoutMS", "socketTimeoutMS"):
        assert create.call_args.kwargs[option] == 3000
    client.close.assert_called_once()


class _Postgres:
    """Just enough of a connection to script which statements fail."""

    def __init__(self, failing):
        self.failing, self.aborted, self.closed, self.limits = failing, False, False, []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self.aborted:
            raise RuntimeError("current transaction is aborted")
        if sql.startswith("SET LOCAL"):
            self.limits.append(params[0])
        elif re.search(self.failing, sql):
            self.aborted = True
            raise RuntimeError("canceling statement due to statement timeout")

    def fetchone(self):
        return (7,)

    def rollback(self):
        self.aborted = False

    def close(self):
        self.closed = True


def _check_postgres(failing):
    conn = _Postgres(failing)
    with patch.object(db_check.psycopg2, "connect", return_value=conn):
        return conn, db_check.check_postgres("postgresql://h/db", "SELECT 1", timeout=3)


def test_postgres_slow_query_is_down_and_connection_closed():
    conn, result = _check_postgres("SELECT 1$")
    assert result.status == "down" and "statement timeout" in result.error
    assert conn.limits == [3000] and conn.closed


def test_postgres_failed_statistic_does_not_blank_the_others():
    conn, result = _check_postgres("pg_stat_activity")
    assert result.status == "up" and conn.closed
    assert result.details["connections_current"] == 0
    assert result.details["db_count"] == 7 and result.details["mem_resident_mb"] == 7.0


def test_worker_defaults():
    assert 3 <= tasks.DB_CHECK_TIMEOUT <= 4
    assert tasks.run_check_task.time_limit == tasks.CHECK_HARD_LIMIT
