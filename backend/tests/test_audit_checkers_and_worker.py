"""Unit tests for checker, worker, findings, and coresystem security hardening."""
import asyncio
import json
import time
import urllib.error
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import asyncssh
import dns.resolver
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import worker.tasks as tasks
from app.checkers import db_check, dns, http, ping, ssh, tcp
from app.checkers.base import CheckerResult
from app.checkers.validation import (
    clamp_float,
    clamp_int,
    sanitize_db_error,
    validate_mongodb_conn_str,
    validate_postgres_conn_str,
    validate_redis_conn_str,
)
from app.coresystem import engine as cs_engine
from app.coresystem import routes as cs_routes
from app.coresystem import service as cs_service
from app.coresystem.store import PgWarehouse
from app.services import findings


@pytest.mark.parametrize("query", [
    "SELECT 1 -- trailing comment",
    "SELECT /* block */ 1",
    "SELECT 1 INTO tmp_table",
    "WITH cte AS (SELECT 1) SELECT * FROM cte",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT pg_terminate_backend(1234)",
    "SELECT dblink('host=evil', 'SELECT 1')",
    "SELECT " + "1" * 500,
    "SELECT 1; SELECT 2",
    "DELETE FROM targets",
    "SELECT 1\x00",
])
def test_validate_query_rejects_unsafe_sql(query):
    with pytest.raises(ValueError):
        db_check._validate_query(query)


def test_validate_query_accepts_simple_select():
    assert db_check._validate_query("  SELECT 1; ") == "SELECT 1"


def test_check_postgres_sets_read_only_and_omits_query_result():
    executed = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            executed.append((sql, params))
            self._last_sql = sql

        def fetchone(self):
            return ("secret-row",) if getattr(self, "_last_sql", "") == "SELECT 1" else (1,)

    class FakeConn:
        def __init__(self):
            self.closed = False

        def cursor(self):
            return FakeCursor()

        def rollback(self):
            pass

        def close(self):
            self.closed = True

    conn = FakeConn()
    with patch.object(db_check.psycopg2, "connect", return_value=conn):
        result = db_check.check_postgres("postgresql://user:pw@db.local/app", "SELECT 1", timeout=3)

    sql_lines = [sql for sql, _ in executed]
    assert result.status == "up"
    assert conn.closed
    assert "SET TRANSACTION READ ONLY" in sql_lines
    assert sql_lines.index("SET TRANSACTION READ ONLY") < sql_lines.index("SELECT 1")
    assert result.details["query_ok"] is True
    assert "query_result" not in result.details
    assert "secret-row" not in str(result.details)


@pytest.mark.parametrize("conn_str", [
    "postgresql://u:p@db.local/app?sslkey=/etc/key",
    "postgresql://u:p@db.local/app?options=-c%20search_path=evil",
    "postgresql://u:p@db.local/app?connect_timeout=999",
    "postgresql://u:p@db.local/app?host=/tmp",
    "postgresql:///app?host=/tmp",
    "host=/tmp dbname=app user=u",
    "host=db.local sslkey=/etc/key dbname=app",
    "host=db.local options='-c statement_timeout=0' dbname=app",
    "host=db.local connect_timeout=99 dbname=app",
    "host=db.local dbname='postgresql://evil/app'",
])
def test_validate_postgres_conn_str_rejects_dangerous_options(conn_str):
    with pytest.raises(ValueError):
        validate_postgres_conn_str(conn_str)


def test_validate_postgres_conn_str_accepts_valid_inputs():
    uri = "postgresql://u:p@db.local:5432/app"
    assert validate_postgres_conn_str(uri) == uri
    kv = "host=db.local port=5432 dbname=app user=u"
    assert validate_postgres_conn_str(kv) == kv


@pytest.mark.parametrize("conn_str", [
    "unix:///var/run/redis/redis.sock",
    "redis://cache.local:6379/0?ssl_keyfile=/etc/key",
    "redis://cache.local:6379/0?socket_timeout=99",
    "redis://cache.local:6379/0?unix_socket_path=/tmp/r.sock",
])
def test_validate_redis_conn_str_rejects_dangerous_options(conn_str):
    with pytest.raises(ValueError):
        validate_redis_conn_str(conn_str)


def test_validate_redis_conn_str_accepts_valid_url():
    uri = "rediss://:pw@cache.local:6379/0"
    assert validate_redis_conn_str(uri) == uri


@pytest.mark.parametrize("conn_str", [
    "mongodb://db.local/app?tlsCAFile=/etc/ca.pem",
    "mongodb://db.local/app?timeoutMS=99999",
    "mongodb://db.local/app?authMechanism=MONGODB-OIDC",
    "mongodb://db.local/app?authMechanism=MONGODB-AWS",
    "mongodb://evil%2Ftmp/app",
    "mongodb://db.local/app?authMechanismProperties=TOKEN_RESOURCE:x",
])
def test_validate_mongodb_conn_str_rejects_dangerous_options(conn_str):
    with pytest.raises(ValueError):
        validate_mongodb_conn_str(conn_str)


def test_validate_mongodb_conn_str_accepts_valid_url():
    uri = "mongodb+srv://u:p@cluster.local/app"
    assert validate_mongodb_conn_str(uri) == uri


@pytest.mark.parametrize("raw,preserved", [
    ("postgresql://alice:s3cr3t@db.local/app Authentication failed", "Authentication failed"),
    ("password='super secret' FATAL: sorry, too many clients already", "too many clients"),
    ("pwd=hunter2 canceling statement due to statement timeout", "statement timeout"),
])
def test_sanitize_db_error_redacts_secrets_and_keeps_reason(raw, preserved):
    cleaned = sanitize_db_error(raw, "postgresql://alice:s3cr3t@db.local/app")
    assert preserved in cleaned
    assert "s3cr3t" not in cleaned
    assert "super secret" not in cleaned
    assert "hunter2" not in cleaned


def test_sanitize_db_error_redacts_exact_connection_string():
    conn = "redis://user:topsecret@cache.local:6379/0"
    cleaned = sanitize_db_error(f"failed connecting to {conn}", conn)
    assert "topsecret" not in cleaned
    assert "[redacted]" in cleaned


def test_http_strips_headers_and_body_on_cross_origin_redirect(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({
            "url": str(request.url),
            "method": request.method,
            "headers": dict(request.headers),
            "body": request.content,
        })
        if request.url.host == "origin-a.example":
            return httpx.Response(302, headers={"Location": "https://origin-b.example/target"})
        return httpx.Response(200, content=b"ok")

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    monkeypatch.setattr(http, "_client", lambda verify, timeout, steps: mock_client)

    result = asyncio.run(http.check_http(
        "origin-a.example",
        path="/start?token=secret123&api_key=key456",
        method="POST",
        headers={"Authorization": "Bearer tok", "X-Custom": "value"},
        body="payload-data",
    ))

    assert result.status == "up"
    assert len(seen) == 2
    assert seen[0]["headers"]["authorization"] == "Bearer tok"
    assert seen[0]["headers"]["x-custom"] == "value"
    assert seen[0]["body"] == b"payload-data"
    assert "authorization" not in seen[1]["headers"]
    assert "x-custom" not in seen[1]["headers"]
    assert seen[1]["body"] == b""
    assert result.details["redirected_to"] == "https://origin-b.example"
    assert result.details["url"] == "http://origin-a.example/start"
    assert "secret123" not in str(result.details)
    assert "key456" not in str(result.details)


def test_http_follows_http_to_https_redirect(monkeypatch):
    seen_urls = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.scheme == "http":
            return httpx.Response(301, headers={"Location": "https://same.example/home"})
        return httpx.Response(200, content=b"ok")

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    monkeypatch.setattr(http, "_client", lambda verify, timeout, steps: mock_client)

    result = asyncio.run(http.check_http("same.example", path="/"))
    assert result.status == "up"
    assert seen_urls == ["http://same.example/", "https://same.example/home"]
    assert result.details["redirected_to"] == "https://same.example"


def test_http_stops_draining_body_past_max_body_bytes(monkeypatch):
    chunk_size = 16384
    chunk_count = (http.MAX_BODY_BYTES // chunk_size) * 4
    consumed = {"bytes": 0}

    class LargeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(chunk_count):
                consumed["bytes"] += chunk_size
                yield b"x" * chunk_size

        async def aclose(self):
            pass

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=LargeStream())

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    monkeypatch.setattr(http, "_client", lambda verify, timeout, steps: mock_client)

    result = asyncio.run(http.check_http("stream.example"))
    assert result.status == "up"
    assert consumed["bytes"] >= http.MAX_BODY_BYTES
    assert consumed["bytes"] < chunk_size * chunk_count


@pytest.mark.parametrize("kwargs,expected_error", [
    ({"host": "ok.example", "scheme": "file"}, "Invalid URL scheme"),
    ({"host": "ok.example", "scheme": "ftp"}, "Invalid URL scheme"),
    ({"host": "user@ok.example"}, "Invalid host"),
    ({"host": "ok.example/path"}, "Invalid host"),
    ({"host": "bad host"}, "Invalid host"),
    ({"host": ""}, "Invalid host"),
    ({"host": "ok.example", "port": 0}, "Invalid port"),
    ({"host": "ok.example", "port": 65536}, "Invalid port"),
    ({"host": "ok.example", "port": True}, "Invalid port"),
    ({"host": "ok.example", "port": "abc"}, "Invalid port"),
])
def test_http_rejects_invalid_target_parameters(kwargs, expected_error):
    result = asyncio.run(http.check_http(**kwargs))
    assert result.status == "down"
    assert result.error == expected_error


def test_ssh_resolve_known_hosts_formats_and_fail_closed(monkeypatch):
    monkeypatch.delenv("SNOOMP_SSH_KNOWN_HOSTS", raising=False)
    monkeypatch.delenv("SNOOMP_SSH_STRICT_HOST_KEY", raising=False)

    bare_key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode("ascii").strip()

    parsed_bare = ssh._resolve_known_hosts(bare_key)
    assert len(parsed_bare[0]) == 1

    known_hosts_line = f"server.example {bare_key}"
    parsed_kh = ssh._resolve_known_hosts(known_hosts_line)
    assert parsed_kh is not None

    with pytest.raises(ValueError, match="Invalid SSH host key"):
        ssh._resolve_known_hosts("ssh-ed25519 not-a-valid-key")

    with pytest.raises(ValueError, match="not configured"):
        ssh._resolve_known_hosts(None, require_host_key=True)


def test_ssh_does_not_retry_host_key_verification_failure(monkeypatch):
    monkeypatch.delenv("SNOOMP_SSH_KNOWN_HOSTS", raising=False)
    monkeypatch.delenv("SNOOMP_SSH_STRICT_HOST_KEY", raising=False)
    attempts = 0

    def fail_host_key(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise asyncssh.HostKeyNotVerifiable("host key mismatch")

    monkeypatch.setattr(ssh.asyncssh, "connect", fail_host_key)
    result = asyncio.run(ssh.check_ssh("10.0.0.1", "monitor", password="pw", timeout=5))

    assert attempts == 1
    assert result.status == "down"
    assert "SSH Host Key Verification Failed" in result.error


def test_ssh_parse_metrics_output_caps_disks_and_truncates():
    long_uptime = "up " + "9" * 300
    long_fs = "/dev/" + "a" * 250
    long_mount = "/" + "m" * 400
    disk_lines = [f"{long_fs} 100G 50G 50G 50% {long_mount}_{i}" for i in range(ssh.MAX_DISKS + 15)]
    base = "\n".join([
        long_uptime,
        "Mem: 8000 4000 4000",
        *disk_lines,
        "cpu  100 0 100 800 0 0 0 0",
        "1.00 1.00 1.00 1/100 1234",
        "4",
    ])
    padding = "\n" + ("x" * (ssh.MAX_SSH_OUTPUT_BYTES + 100))
    trailing_disk = "\n/dev/should_not_appear 500G 250G 250G 50% /late"

    metrics = ssh.parse_metrics_output(base + padding + trailing_disk)
    assert len(metrics["disks"]) == ssh.MAX_DISKS
    assert len(metrics["uptime"]) <= 128
    assert len(metrics["disks"][0]["filesystem"]) <= 128
    assert len(metrics["disks"][0]["mount"]) <= 256
    assert all(d["mount"] != "/late" for d in metrics["disks"])


def test_clamp_int_and_clamp_float_bounds():
    assert clamp_int(0, 5, 1, 10) == 1
    assert clamp_int(99, 5, 1, 10) == 10
    assert clamp_int(4, 5, 1, 10) == 4
    assert clamp_int(None, 5, 1, 10) == 5
    assert clamp_int(True, 5, 1, 10) == 5
    assert clamp_int(float("nan"), 5, 1, 10) == 5
    assert clamp_int(float("inf"), 5, 1, 10) == 5
    assert clamp_int("bad", 5, 1, 10) == 5

    assert clamp_float(0.1, 2.0, 1.0, 5.0) == 1.0
    assert clamp_float(9.5, 2.0, 1.0, 5.0) == 5.0
    assert clamp_float(3.25, 2.0, 1.0, 5.0) == 3.25
    assert clamp_float(None, 2.0, 1.0, 5.0) == 2.0
    assert clamp_float(False, 2.0, 1.0, 5.0) == 2.0
    assert clamp_float(float("nan"), 2.0, 1.0, 5.0) == 2.0
    assert clamp_float(float("-inf"), 2.0, 1.0, 5.0) == 2.0
    assert clamp_float("bad", 2.0, 1.0, 5.0) == 2.0


@pytest.mark.parametrize("bad_host", ["-c 1 127.0.0.1", "host;id", "a" * 254, "", "host name"])
def test_ping_rejects_invalid_host(bad_host):
    result = ping.check_icmp(bad_host)
    assert result.status == "down"
    assert result.error == "Invalid host"


def test_ping_clamps_count_and_timeout(monkeypatch):
    calls = []

    def fake_ping(host, count, timeout, privileged):
        calls.append((host, count, timeout, privileged))
        return SimpleNamespace(is_alive=True, avg_rtt=1.5, packet_loss=0.0)

    monkeypatch.setattr(ping, "ping", fake_ping)
    assert ping.check_icmp("127.0.0.1", count=99, timeout=99).status == "up"
    assert ping.check_icmp("127.0.0.1", count=0, timeout=-3).status == "up"
    assert calls == [
        ("127.0.0.1", 5, 5, False),
        ("127.0.0.1", 1, 1, False),
    ]


def test_tcp_clamps_timeout_and_rejects_invalid_port(monkeypatch):
    timeouts = []

    class DummySock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_connect(addr, timeout):
        timeouts.append((addr, timeout))
        return DummySock()

    monkeypatch.setattr(tcp.socket, "create_connection", fake_connect)
    assert tcp.check_tcp("127.0.0.1", 80, timeout=999).status == "up"
    assert tcp.check_tcp("127.0.0.1", 80, timeout=0).status == "up"
    assert timeouts == [(("127.0.0.1", 80), 15), (("127.0.0.1", 80), 1)]

    for bad_port in (0, 65536, True, "bad"):
        res = tcp.check_tcp("127.0.0.1", bad_port)
        assert res.status == "down"
        assert res.error == "Invalid port"
    assert len(timeouts) == 2


def test_dns_clamps_timeout_and_rejects_axfr_and_any(monkeypatch):
    lifetimes = []

    class FakeResolver:
        def __init__(self):
            self.nameservers = []
            self.lifetime = None

        def resolve(self, hostname, rtype):
            lifetimes.append((hostname, rtype, self.lifetime))
            return ["127.0.0.1"]

    import dns.resolver as dns_resolver
    monkeypatch.setattr(dns_resolver, "Resolver", FakeResolver)
    assert dns.check_dns("example.com", resolve_type="A", timeout=999).status == "up"
    assert dns.check_dns("example.com", resolve_type="A", timeout=0).status == "up"
    assert lifetimes == [("example.com", "A", 10), ("example.com", "A", 1)]

    for rtype in ("AXFR", "ANY", "any"):
        res = dns.check_dns("example.com", resolve_type=rtype)
        assert res.status == "down"
        assert res.error == "Unsupported DNS record type"


def test_worker_execute_checker_clamps_timeouts_and_uses_to_thread(monkeypatch):
    threaded_calls = []
    captured = {}

    async def fake_to_thread(func, *args, **kwargs):
        threaded_calls.append(func.__name__)
        return func(*args, **kwargs)

    def ok_result(name, fn_name):
        def _inner(**kwargs):
            captured[name] = kwargs
            return CheckerResult(status="up", response_time_ms=1.0)
        _inner.__name__ = fn_name
        return _inner

    async def http_stub(**kwargs):
        captured["http"] = kwargs
        return CheckerResult(status="up", response_time_ms=1.0)

    async def ssh_stub(**kwargs):
        captured["ssh"] = kwargs
        return CheckerResult(status="up", response_time_ms=1.0)

    monkeypatch.setattr(tasks.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(tasks, "_attach_icmp_ping_latency", lambda res, host: None)
    monkeypatch.setattr(tasks, "check_http", http_stub)
    monkeypatch.setattr(tasks, "check_ssh", ssh_stub)
    monkeypatch.setattr(tasks, "check_icmp", ok_result("ping", "check_icmp"))
    monkeypatch.setattr(tasks, "check_tcp", ok_result("tcp", "check_tcp"))
    monkeypatch.setattr(tasks, "check_dns", ok_result("dns", "check_dns"))
    monkeypatch.setattr(tasks, "check_postgres", ok_result("db", "check_postgres"))
    monkeypatch.setattr(tasks, "check_mongodb", ok_result("mongodb", "check_mongodb"))
    monkeypatch.setattr(tasks, "check_redis", ok_result("redis", "check_redis"))

    cases = [
        ("http", {"timeout": 999}),
        ("ping", {"count": 999, "timeout": 999}),
        ("tcp", {"timeout": 999}),
        ("dns", {"timeout": 999}),
        ("db", {"timeout": 999, "connection_string": "postgresql://h/db"}),
        ("mongodb", {"timeout": 999, "connection_string": "mongodb://h/db"}),
        ("redis", {"timeout": 999, "connection_string": "redis://h:6379/0"}),
        ("ssh", {"timeout": 999, "username": "root"}),
    ]

    for t_type, cfg in cases:
        target = SimpleNamespace(
            id=f"id-{t_type}",
            type=t_type,
            host="127.0.0.1",
            path="/",
            port=None,
            check_config=lambda _cred, c=cfg: c,
        )
        res = asyncio.run(tasks.execute_checker(target))
        assert res["status"] == "up"

    assert captured["http"]["timeout"] == 30
    assert captured["ping"]["count"] == 5 and captured["ping"]["timeout"] == 5
    assert captured["tcp"]["timeout"] == 15
    assert captured["dns"]["timeout"] == 10
    assert captured["db"]["timeout"] == 4
    assert captured["mongodb"]["timeout"] == 4
    assert captured["redis"]["timeout"] == 4
    assert captured["ssh"]["timeout"] == 30

    for sync_name in ("check_icmp", "check_tcp", "check_dns", "check_postgres", "check_mongodb", "check_redis"):
        assert sync_name in threaded_calls


def test_findings_read_error_fast_on_repeated_credential_and_matches_ssh_host_key():
    target = SimpleNamespace(port=22, type="ssh")
    payload = "credential " * 5000 + "x"
    start = time.monotonic()
    reading = findings.read_error(payload, target)
    elapsed = time.monotonic() - start
    assert elapsed < 0.2
    assert reading.text

    for msg in (
        "SSH Host Key Verification Failed: host key mismatch",
        "SSH host key is not configured for this monitor",
    ):
        found = findings.read_error(msg, target)
        assert found.cause == "Change or release"
        assert "host key" in found.text.lower()


def test_sanitize_alert_error_strips_backticks_newlines_and_clips():
    raw = "boom `secret`\r\nline two\n\tline three " + ("x" * 400)
    sanitized = tasks._sanitize_alert_error(raw)
    assert "`" not in sanitized
    assert "\n" not in sanitized
    assert "\r" not in sanitized
    assert len(sanitized) == 300
    assert sanitized.startswith("boom 'secret' line two line three ")
    assert tasks._sanitize_alert_error("a\nb\nc", max_len=3) == "a b"
    assert tasks._sanitize_alert_error(None) == ""
    assert tasks._sanitize_alert_error("") == ""


def test_coresystem_default_config_uses_https():
    cfg_path = Path(__file__).resolve().parent.parent / "app" / "coresystem" / "config.default.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert cfg["appmanUrl"].startswith("https://")


def test_coresystem_trend_rejects_oversized_compare_span(monkeypatch):
    app = FastAPI()
    app.include_router(cs_routes.router)
    monkeypatch.setattr(cs_service, "trend", lambda *args: {"from": args[0], "to": args[1]})
    client = TestClient(app)

    cstart = 1_000_000
    cend = cstart + cs_routes._MAX_SPAN + 1
    resp = client.get(
        "/dashboard/coresystem/api/trend",
        params={"from": 1_000_000, "to": 2_000_000, "cfrom": cstart, "cto": cend},
    )
    assert resp.status_code == 400


def test_coresystem_appman_scrubs_apikey_from_errors(monkeypatch):
    secret = "appman-secret-key-xyz"
    api = cs_engine.AppMan("https://appman.local:9090", secret, timeout=5, calls_per_minute=1000)
    monkeypatch.setattr(api.limiter, "wait", lambda: None)

    def raise_url_error(url, timeout):
        raise urllib.error.URLError(f"cannot reach {url}")

    api.opener = SimpleNamespace(open=raise_url_error)
    with pytest.raises(cs_engine.AppManError) as exc_info:
        api.get("ListMGDetails", groupId="1")
    assert secret not in str(exc_info.value)
    assert "apikey=" not in str(exc_info.value).lower()

    class FakeResp:
        def __enter__(self):
            return BytesIO(json.dumps({"response-code": f"bad-{secret}"}).encode("utf-8"))

        def __exit__(self, *exc):
            return False

    api.opener = SimpleNamespace(open=lambda url, timeout: FakeResp())
    with pytest.raises(cs_engine.AppManError) as exc_info:
        api.get("ListMGDetails", groupId="1")
    assert secret not in str(exc_info.value)


@pytest.mark.parametrize("header", [
    "level,System,metric,ts,avg,min,max,servers",
    "level,system,metric,ts,avg,min,max,servers,level",
    "level,syst\u00e9m,metric,ts,avg,min,max,servers",
    "level,system;DROP TABLE x",
    'level,"system\n",metric,ts,avg,min,max,servers',
    "",
])
def test_coresystem_store_rejects_invalid_csv_columns(tmp_path, header):
    store = PgWarehouse.__new__(PgWarehouse)
    store._load = MagicMock(side_effect=AssertionError("_load must not be called"))
    csv_file = tmp_path / "bad.csv"
    csv_file.write_text(header + "\nh,SPAN,cpu,1,10,1,20,1\n", encoding="utf-8")

    with pytest.raises(ValueError):
        store.import_csv(str(csv_file))


def test_coresystem_store_accepts_strict_ascii_csv_columns(tmp_path):
    store = PgWarehouse.__new__(PgWarehouse)
    store._load = MagicMock(return_value=1)
    csv_file = tmp_path / "good.csv"
    csv_file.write_text("level,system,metric,ts,avg,min,max,servers\nh,SPAN,cpu,1,10,1,20,1\n", encoding="utf-8")

    kind, rows = store.import_csv(str(csv_file))
    assert (kind, rows) == ("ringkasan sistem", 1)
    store._load.assert_called_once()
