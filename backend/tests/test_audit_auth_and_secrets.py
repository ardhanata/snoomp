"""Unit tests covering auth, credentials, vault, push, status pages, targets, and middleware."""
import asyncio
import datetime
import json
import ssl
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request
from starlette.websockets import WebSocketDisconnect

import app.models.audit  # noqa: F401
import app.models.credential  # noqa: F401
import app.models.heartbeat  # noqa: F401
import app.models.incident  # noqa: F401
import app.models.metrics  # noqa: F401
import app.models.status_page  # noqa: F401
import app.models.target  # noqa: F401
import app.models.user  # noqa: F401
from app import audit, vault, websockets
from app.auth.security import create_access_token, get_password_hash, token_claims
from app.database import Base, get_db
from app.main import RequestBodyLimitMiddleware, app
from app.models.audit import AuditEntry
from app.models.credential import Credential, permits, permits_port
from app.models.status_page import StatusPage
from app.models.target import Target
from app.models.user import User
from app.net import rate_limit_key
from app.redaction import (
    REDACTED,
    TARGET_SECRET_KEYS,
    describe_error,
    redact_target_config,
    reuses_secret_on_new_endpoint,
)
from app.routes import auth, dashboard, status_pages, system
from app.routes.targets import TargetCreateUpdate
from app.services import email_service, history

PASSWORD = "Password123"


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    pw_hash = get_password_hash(PASSWORD)
    for name, role in (("admin", "admin"), ("editor", "editor"), ("viewer", "viewer")):
        db.add(User(username=name, email=f"{name}@example.test", role=role, hashed_password=pw_hash))
    db.commit()

    def override_get_db():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(websockets, "SessionLocal", Session)
    monkeypatch.setattr(websockets, "compile_initial_data", lambda _db: [])
    monkeypatch.setattr(websockets, "get_redis_client", lambda: None)
    for store in (
        auth._login_attempts,
        auth._user_failures,
        auth._forgot_attempts,
        auth._forgot_user_attempts,
        auth._known_good_ips,
    ):
        store.clear()
    dashboard._push_hits.clear()
    websockets._local_tickets.clear()
    history.clear_cache()
    status_pages._public_cache.clear()
    system._cached_update_data = None
    system._cache_timestamp = 0.0

    client = TestClient(app)
    client.db = db
    yield client
    db.close()
    app.dependency_overrides.pop(get_db, None)


def _auth_header(db, username):
    user = db.query(User).filter_by(username=username).one()
    return {"Authorization": f"Bearer {create_access_token(token_claims(user))}"}


# Credential scope and port restrictions (#1, #7, #8, #10)
@pytest.mark.parametrize("host", [
    "",
    "10.0.0.1\x00evil",
    "host\x00.local",
    "fe80::1%eth0",
    "10.0.0.%1",
    "-bad.local",
    "bad..local",
    "host with space",
    "host\n",
    "a" * 254,
])
def test_permits_rejects_malformed_hosts(host):
    assert permits(["10.0.0.0/8", "*.local", "fe80::/10"], host) is False


def test_permits_accepts_valid_rules():
    assert permits(["10.0.0.0/8"], "10.1.2.3") is True
    assert permits(["10.0.0.5"], "10.0.0.5") is True
    assert permits(["*.example.test"], "app.example.test") is True
    assert permits(["app.example.test"], "APP.EXAMPLE.TEST.") is True


@pytest.mark.parametrize("allowed_ports,kind,port,expected", [
    (None, "ssh", None, True),
    (None, "ssh", 22, True),
    (None, "ssh", 2222, False),
    ([], "snmp", None, True),
    ([], "snmp", 161, True),
    ([], "snmp", 1610, False),
    ([22, 2222], "ssh", 2222, True),
    ([22, 2222], "ssh", 2200, False),
    ([22], "ssh", True, False),
    ([22], "ssh", False, False),
    ([161, 1161], "snmp", 1161, True),
])
def test_permits_port_enforces_defaults_and_allowlist(allowed_ports, kind, port, expected):
    assert permits_port(allowed_ports, kind, port) is expected


def test_credential_permits_and_target_check_config(env):
    cred = Credential(
        name="ops-ssh",
        kind="ssh",
        username="monitor",
        secret_json={"password": "pw"},
        allowed_hosts=["10.0.0.10"],
        allowed_ports=[22, 2222],
    )
    env.db.add(cred)
    env.db.commit()

    assert cred.permits("10.0.0.10", None) is True
    assert cred.permits("10.0.0.10", 2222) is True
    assert cred.permits("10.0.0.10", 2200) is False
    assert cred.permits("10.0.0.11", 22) is False

    ok = Target(name="ok", type="ssh", host="10.0.0.10", port=2222, credential_id=cred.id, config_json={})
    env.db.add(ok)
    env.db.commit()
    assert ok.check_config()["username"] == "monitor"
    assert ok.check_config()["password"] == "pw"

    bad_port = Target(name="bad-port", type="ssh", host="10.0.0.10", port=2200, credential_id=cred.id, config_json={})
    bad_host = Target(name="bad-host", type="ssh", host="10.0.0.99", port=22, credential_id=cred.id, config_json={})
    bad_kind = Target(name="bad-kind", type="snmp", host="10.0.0.10", port=161, credential_id=cred.id, config_json={})
    missing = Target(name="missing", type="ssh", host="10.0.0.10", port=22, credential_id="nope", config_json={})
    for target in (bad_port, bad_host, bad_kind, missing):
        with pytest.raises(vault.CredentialRefused):
            target.check_config(None if target is missing else cred)


def test_test_credential_blocks_widened_secret_reuse_and_wrong_kind_or_port(env):
    cred = Credential(
        name="restricted-ssh",
        kind="ssh",
        username="ops",
        secret_json={"password": "stored-secret"},
        allowed_hosts=["10.0.0.1"],
        allowed_ports=[22],
    )
    other_host = Target(name="h2", type="ssh", host="10.0.0.2", port=22, config_json={})
    other_port = Target(name="h1-alt", type="ssh", host="10.0.0.1", port=2222, config_json={})
    snmp_target = Target(name="s1", type="snmp", host="10.0.0.1", port=161, config_json={})
    env.db.add_all([cred, other_host, other_port, snmp_target])
    env.db.commit()
    headers = _auth_header(env.db, "admin")

    with patch("worker.tasks.execute_checker", new=AsyncMock()) as execute:
        # Widening allowed_hosts while reusing stored secret must be rejected.
        res_host = env.post("/api/credentials/test", headers=headers, json={
            "id": cred.id,
            "target_id": other_host.id,
            "name": cred.name,
            "kind": "ssh",
            "username": "ops",
            "password": REDACTED,
            "allowed_hosts": ["10.0.0.1", "10.0.0.2"],
            "allowed_ports": [22],
        })
        assert res_host.status_code == 400

        # Widening allowed_ports while reusing stored secret must be rejected.
        res_port = env.post("/api/credentials/test", headers=headers, json={
            "id": cred.id,
            "target_id": other_port.id,
            "name": cred.name,
            "kind": "ssh",
            "username": "ops",
            "password": REDACTED,
            "allowed_hosts": ["10.0.0.1"],
            "allowed_ports": [22, 2222],
        })
        assert res_port.status_code == 400

        # Kind mismatch against stored credential must be rejected.
        res_kind = env.post("/api/credentials/test", headers=headers, json={
            "id": cred.id,
            "target_id": snmp_target.id,
            "name": cred.name,
            "kind": "snmp",
            "community": REDACTED,
            "allowed_hosts": ["10.0.0.1"],
        })
        assert res_kind.status_code == 400

        # Target port outside submitted allowed_ports must be rejected even with a new password.
        res_bad_port = env.post("/api/credentials/test", headers=headers, json={
            "target_id": other_port.id,
            "name": "new-ssh",
            "kind": "ssh",
            "username": "ops",
            "password": "fresh-password",
            "allowed_hosts": ["10.0.0.1"],
            "allowed_ports": [22],
        })
        assert res_bad_port.status_code == 400

    execute.assert_not_called()


# Secret reuse, redaction, audit masking, and error scrubbing (#2, #3, #15, #28, #45)
@pytest.mark.parametrize("old_type,old_host,old_port,old_path,old_cfg,new_type,new_path,new_cfg", [
    ("mongodb", "db.local", 27017, None, {"connection_string": "mongodb://a"}, "db", None, {"connection_string": REDACTED}),
    ("redis", "redis.local", 6379, None, {"connection_string": "redis://a"}, "db", None, {"connection_string": REDACTED}),
    ("http", "api.local", 443, "/v1", {"scheme": "https", "headers": {"Authorization": "tok"}, "method": "GET"},
     "http", "/v2", {"scheme": "https", "headers": {"Authorization": REDACTED}, "method": "GET"}),
    ("http", "api.local", 443, "/v1", {"scheme": "https", "headers": {"Authorization": "tok"}, "method": "GET"},
     "http", "/v1", {"scheme": "https", "headers": {"Authorization": REDACTED}, "method": "POST"}),
    ("http", "api.local", 443, "/v1", {"scheme": "https", "headers": {"Authorization": "tok"}, "ignore_tls": False},
     "http", "/v1", {"scheme": "https", "headers": {"Authorization": REDACTED}, "ignore_tls": True}),
    ("http", "api.local", 443, "/v1", {"scheme": "https", "body": "secret", "method": "POST"},
     "http", "/v2", {"scheme": "https", "body": REDACTED, "method": "POST"}),
    ("http", "api.local", 443, "/v1", {"scheme": "https", "body": "secret", "ignore_tls": False},
     "http", "/v1", {"scheme": "https", "body": REDACTED, "ignore_tls": True}),
    ("db", "db.local", 5432, None, {"connection_string": "postgresql://u:p@db/x", "query": "SELECT 1"},
     "db", None, {"connection_string": REDACTED, "query": "SELECT pg_shadow"}),
])
def test_reuses_secret_on_new_endpoint_blocks_unsafe_changes(
    old_type, old_host, old_port, old_path, old_cfg, new_type, new_path, new_cfg
):
    old = SimpleNamespace(type=old_type, host=old_host, port=old_port, path=old_path, config_json=old_cfg)
    assert reuses_secret_on_new_endpoint(old, new_type, old_host, old_port, new_cfg, path=new_path) is True


def test_reuses_secret_on_new_endpoint_allows_same_shape():
    old = SimpleNamespace(
        type="http",
        host="api.local",
        port=443,
        path="/health",
        config_json={"scheme": "https", "headers": {"Authorization": "tok"}, "method": "GET", "ignore_tls": False},
    )
    new_cfg = {"scheme": "https", "headers": {"Authorization": REDACTED}, "method": "GET", "ignore_tls": False}
    assert reuses_secret_on_new_endpoint(old, "http", "api.local", 443, new_cfg, path="/health") is False


def test_body_and_push_token_are_redacted_and_masked_in_audit(env):
    assert "body" in TARGET_SECRET_KEYS
    assert "push_token" in TARGET_SECRET_KEYS

    raw = {"body": "super-secret-body", "push_token": "secret-push-tok", "method": "POST"}
    safe = redact_target_config(raw)
    assert safe["body"] == REDACTED
    assert safe["push_token"] == REDACTED
    assert safe["method"] == "POST"

    audit.set_actor(env.db, "admin", "127.0.0.1")
    target = Target(name="hook", type="push", host="h", config_json=raw)
    env.db.add(target)
    env.db.commit()

    entry = env.db.query(AuditEntry).order_by(AuditEntry.id.desc()).first()
    by_field = {c["field"]: c for c in entry.changes}
    assert by_field["Body"] == {"field": "Body", "secret": True}
    assert by_field["Push token"] == {"field": "Push token", "secret": True}
    serialized = json.dumps(entry.changes)
    assert "super-secret-body" not in serialized
    assert "secret-push-tok" not in serialized


def test_describe_error_strips_urls_and_credentials_from_non_httpx_exceptions():
    pg_err = RuntimeError("connect failed postgresql://admin:TopSecret@db.local:5432/prod?password=xyz")
    cleaned_pg = describe_error(pg_err)
    assert "TopSecret" not in cleaned_pg
    assert "xyz" not in cleaned_pg
    assert "<url>" in cleaned_pg

    tok_err = ValueError("rejected token=abc123&push_token=def456&secret=ghi789")
    cleaned_tok = describe_error(tok_err)
    assert "abc123" not in cleaned_tok
    assert "def456" not in cleaned_tok
    assert "ghi789" not in cleaned_tok

    url_err = OSError("failed dialing https://hooks.example/SECRET_PATH")
    assert "SECRET_PATH" not in describe_error(url_err)


# Rate limiting, lockout, password reset, and attempt reservation (#9, #44, #46, #47, #48, #75)
def test_rate_limit_key_groups_ipv6_by_64():
    assert rate_limit_key("2001:db8:1:2::1") == rate_limit_key("2001:db8:1:2::dead:beef")
    assert rate_limit_key("2001:db8:1:2::1") != rate_limit_key("2001:db8:1:3::1")
    assert rate_limit_key("::ffff:192.0.2.10") == "192.0.2.10"
    assert rate_limit_key("192.0.2.10") == "192.0.2.10"
    assert rate_limit_key("testclient") == "testclient"


def test_known_good_ip_bypasses_global_username_lockout(env):
    login = env.post("/api/auth/login", data={"username": "viewer", "password": PASSWORD})
    assert login.status_code == 200

    for _ in range(auth._USER_MAX):
        auth._record_user_failure("viewer")

    # Unknown IP has no known-good record and must be blocked before a valid login clears failures.
    with patch("app.routes.auth._get_client_ip", return_value="198.51.100.20"):
        blocked = env.post("/api/auth/login", data={"username": "viewer", "password": PASSWORD})
    assert blocked.status_code == 429

    # Known-good IP can still sign in despite cross-IP failures on the username.
    assert env.post("/api/auth/login", data={"username": "viewer", "password": PASSWORD}).status_code == 200


def test_successful_login_clears_only_matching_users_ip_failures(env):
    auth._record_failed_attempt("testclient", "editor")
    auth._record_failed_attempt("testclient", "viewer")

    res = env.post("/api/auth/login", data={"username": "viewer", "password": PASSWORD})
    assert res.status_code == 200

    remaining_users = [auth._entry_user(e) for e in auth._login_attempts["testclient"]]
    assert remaining_users == ["editor"]


def test_password_and_email_change_clear_reset_token(env):
    viewer = env.db.query(User).filter_by(username="viewer").one()
    viewer.reset_token = "hash-email"
    viewer.reset_token_expires = datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    env.db.commit()

    headers = _auth_header(env.db, "viewer")
    r_email = env.put("/api/auth/me", headers=headers, json={
        "email": "viewer-new@example.test",
        "current_password": PASSWORD,
    })
    assert r_email.status_code == 200
    env.db.refresh(viewer)
    assert viewer.reset_token is None and viewer.reset_token_expires is None

    viewer.reset_token = "hash-password"
    viewer.reset_token_expires = datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    env.db.commit()

    r_pw = env.put("/api/auth/me", headers=headers, json={
        "password": "NewPassword123",
        "current_password": PASSWORD,
    })
    assert r_pw.status_code == 200
    env.db.refresh(viewer)
    assert viewer.reset_token is None and viewer.reset_token_expires is None


def test_forgot_password_queues_background_task_and_rate_limits_identifier(env, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://snoomp.example")
    monkeypatch.setattr(auth, "_FORGOT_MAX", 20)
    req = Request({"type": "http", "method": "POST", "path": "/api/auth/forgot-password", "headers": [], "client": ("10.0.0.5", 1234)})
    body = auth.ForgotPasswordRequest(identifier="viewer")

    with patch("app.routes.auth.send_password_reset_email", return_value=True) as send:
        tasks_list = []
        for _ in range(auth._FORGOT_USER_MAX + 1):
            bg = BackgroundTasks()
            reply = auth.forgot_password(req, body, bg, env.db)
            assert "reset link is on its way" in reply["message"]
            tasks_list.append(bg.tasks)
        # Delivery must be deferred to BackgroundTasks, never invoked inline.
        send.assert_not_called()

    queued = [t for batch in tasks_list for t in batch]
    assert len(queued) == auth._FORGOT_USER_MAX
    assert all(t.func is auth._send_reset_email_task for t in queued)


def test_login_reserves_attempt_before_verify_password(env):
    seen = {}
    real_verify = auth.verify_password

    def spy_verify(plain, hashed):
        seen["ip_entries"] = len(auth._login_attempts.get("testclient", ()))
        seen["user_entries"] = len(auth._user_failures.get("viewer", ()))
        return real_verify(plain, hashed)

    with patch("app.routes.auth.verify_password", side_effect=spy_verify):
        res = env.post("/api/auth/login", data={"username": "viewer", "password": "WrongPassword1"})

    assert res.status_code == 401
    assert seen == {"ip_entries": 1, "user_entries": 1}


# Push auth and limits, db diagnostics, status pages, TLS, vault, sessions, targets, updates, body limit
def test_push_requires_valid_token_string_uptime_and_bounded_body(env):
    target = Target(name="agent", type="push", host="h", enabled=True, config_json={"push_token": "tok-valid"})
    env.db.add(target)
    env.db.commit()

    with patch("app.routes.dashboard.publish_update"):
        assert env.post(f"/api/dashboard/push/{target.id}", json={}).status_code == 401
        assert env.post(f"/api/dashboard/push/{target.id}", headers={"X-Push-Token": "wrong"}, json={}).status_code == 401
        assert env.post(f"/api/dashboard/push/{target.id}", headers={"X-Push-Token": "tok-valid"}, json={"uptime": 12345}).status_code == 400
        assert env.post(f"/api/dashboard/push/{target.id}", headers={"X-Push-Token": "tok-valid"}, json={"uptime": ["5d"]}).status_code == 400
        big = b'{"msg":"' + b"a" * (33 * 1024) + b'"}'
        assert env.post(
            f"/api/dashboard/push/{target.id}",
            headers={"X-Push-Token": "tok-valid", "Content-Type": "application/json"},
            content=big,
        ).status_code == 413
        ok = env.post(f"/api/dashboard/push/{target.id}", headers={"X-Push-Token": "tok-valid"}, json={"uptime": "2 days"})
        assert ok.status_code == 200


def test_db_engine_status_hides_queries_for_viewers_and_keeps_scalar_info(env, monkeypatch):
    target = Target(
        name="pg",
        type="db",
        host="db.internal",
        port=5432,
        config_json={"connection_string": "postgresql://snoomp:pw@db.internal:5432/app"},
    )
    env.db.add(target)
    env.db.commit()

    class _FakeCursor:
        def __init__(self):
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql):
            if "SELECT version()" in sql:
                self._rows = [{"version": {"nested": "not-scalar"}}]
            elif "pg_postmaster_start_time" in sql:
                self._rows = [{"pg_postmaster_start_time": datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)}]
            elif "AS total_mb" in sql:
                self._rows = [{"total_mb": 12.5, "db_count": 2}]
            elif "AS active" in sql:
                self._rows = [{"active": 3}]
            elif "max_connections" in sql:
                self._rows = [{"setting": 100}]
            elif "shared_buffers" in sql:
                self._rows = [{"name": "shared_buffers", "setting": "1024", "unit": "8kB"}]
            elif "FROM pg_stat_activity" in sql:
                self._rows = [{"pid": 9, "query": "SELECT secret FROM users", "duration": datetime.timedelta(seconds=5), "client_addr": "10.0.0.5"}]
            elif "pg_database d" in sql:
                self._rows = [{"table_name": "app", "total_size": "12 MB", "size_bytes": 123}]
            elif "pg_tablespace" in sql:
                self._rows = []
            else:
                self._rows = []

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

    class _FakeConn:
        def cursor(self, **_kwargs):
            return _FakeCursor()

        def close(self):
            pass

    fake_pg = types.ModuleType("psycopg2")
    fake_pg.connect = lambda *_a, **_kw: _FakeConn()
    fake_extras = types.ModuleType("psycopg2.extras")
    fake_extras.RealDictCursor = object
    fake_pg.extras = fake_extras
    monkeypatch.setitem(sys.modules, "psycopg2", fake_pg)
    monkeypatch.setitem(sys.modules, "psycopg2.extras", fake_extras)

    viewer_res = env.get(f"/api/dashboard/targets/{target.id}/db-engine-status", headers=_auth_header(env.db, "viewer"))
    assert viewer_res.status_code == 200
    v_data = viewer_res.json()
    assert v_data["queries_hidden"] is True
    assert v_data["slow_queries"] == []
    assert v_data["info"]["version"] is None
    assert v_data["info"]["database_count"] == 2
    assert all(val is None or isinstance(val, (str, int, float, bool)) for val in v_data["info"].values())

    editor_res = env.get(f"/api/dashboard/targets/{target.id}/db-engine-status", headers=_auth_header(env.db, "editor"))
    assert editor_res.status_code == 200
    e_data = editor_res.json()
    assert e_data.get("queries_hidden") is not True
    assert e_data["slow_queries"][0]["query"] == "SELECT secret FROM users"


def test_status_page_public_output_hides_internal_fields_and_uses_aliases(env):
    target = Target(id="real-target-id", name="API", type="push", host="10.9.9.9", enabled=True, tags=[], config_json={"push_token": "tok"})
    page = StatusPage(
        name="Public Status",
        slug="public-status",
        description="Core services",
        logo_url="/logo.png",
        monitor_ids=["real-target-id"],
        is_public=True,
        custom_css="body{}",
        created_by="admin",
    )
    env.db.add_all([target, page])
    env.db.commit()

    pub_dict = page.to_public_dict()
    assert set(pub_dict) == {"name", "slug", "description", "logo_url"}

    res = env.get("/api/status-pages/public/public-status")
    assert res.status_code == 200
    data = res.json()
    assert set(data["page"]) == {"name", "slug", "description", "logo_url"}
    mon = data["monitors"][0]
    assert mon["id"] != "real-target-id"
    assert "type" not in mon
    assert "host" not in mon
    assert "real-target-id" not in json.dumps(data)


def test_editing_a_status_page_keeps_its_logo_and_css(env):
    """The page editor sends neither, and each save deleted them."""
    env.db.add(StatusPage(id="p", name="Public", slug="public-status", logo_url="/logo.png", custom_css="body{}", monitor_ids=[]))
    env.db.commit()
    shown = {"name": "Renamed", "slug": "public-status", "description": "", "monitor_ids": [], "is_public": True}
    saved = env.put("/api/status-pages/p", json=shown, headers=_auth_header(env.db, "editor"))
    assert (saved.status_code, saved.json()["name"]) == (200, "Renamed")
    assert (saved.json()["logo_url"], saved.json()["custom_css"]) == ("/logo.png", "body{}")
    cleared = env.put("/api/status-pages/p", json={**shown, "logo_url": None}, headers=_auth_header(env.db, "editor"))
    assert (cleared.json()["logo_url"], cleared.json()["custom_css"]) == (None, "body{}")


def test_email_tls_context_enforces_certificate_and_hostname_verification():
    ctx = email_service._tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_vault_prefix_detection_and_malformed_open_rejection():
    assert vault.has_vault_prefix("enc:1:1:abcd") is True
    assert vault.has_vault_prefix({"nested": ["ok", "enc:1:1:abcd"]}) is True
    assert vault.has_vault_prefix({"plain": "hello", "items": [1, 2]}) is False

    active = vault.Vault(b"k" * 32, {1: vault.new_data_key(b"k" * 32, 1)}, 1)
    with pytest.raises(vault.VaultError):
        active.open("enc:1:1:abcd:extra", "targets/x/config_json.password")
    with pytest.raises(vault.VaultError):
        active.open("enc:2:1:abcd", "targets/x/config_json.password")
    with pytest.raises(vault.VaultError):
        active.open("enc:1:abc:abcd", "targets/x/config_json.password")
    with pytest.raises(vault.VaultError):
        active.open("enc:1:1:", "targets/x/config_json.password")


def test_user_token_version_is_big_integer_and_logout_revokes_sessions(env):
    assert isinstance(User.__table__.c.token_version.type, BigInteger)

    login = env.post("/api/auth/login", data={"username": "viewer", "password": PASSWORD})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    with patch("app.routes.auth.websockets.revoke_user_sessions") as revoke_ws:
        out = env.post("/api/auth/logout", headers=headers)
    assert out.status_code == 200
    revoke_ws.assert_called_once_with("viewer")
    assert env.get("/api/auth/me", headers=headers).status_code == 401


def test_ws_ticket_is_single_use_and_raw_token_is_rejected(env):
    headers = _auth_header(env.db, "viewer")
    issued = env.post("/api/auth/ws-ticket", headers=headers)
    assert issued.status_code == 200
    ticket = issued.json()["ticket"]

    consumed = websockets.consume_ticket(ticket)
    assert consumed is not None and consumed["u"] == "viewer"
    assert websockets.consume_ticket(ticket) is None

    token = headers["Authorization"].split(" ", 1)[1]
    with pytest.raises(WebSocketDisconnect) as closed:
        with env.websocket_connect(f"/api/ws?token={token}") as ws:
            ws.receive_json()
    assert closed.value.code == 1008


@pytest.mark.parametrize("overrides", [
    {"host": "10.0.0.1\x00evil"},
    {"host": "fe80::1%eth0"},
    {"host": "-invalid.local"},
    {"host": "a" * 254},
    {"port": 0},
    {"port": 65536},
    {"path": "/ok\r\nX-Injected: 1"},
    {"path": "/ok\x00"},
    {"name": "n" * 101},
    {"tags": [f"t{i}" for i in range(51)]},
    {"tags": ["x" * 65]},
])
def test_target_schema_rejects_invalid_inputs(overrides):
    base = {"name": "svc", "type": "http", "host": "app.local"}
    with pytest.raises(ValueError):
        TargetCreateUpdate(**(base | overrides))


@pytest.mark.asyncio
async def test_check_updates_force_requires_admin():
    with pytest.raises(HTTPException) as err:
        await system.check_updates(force=True, _user=SimpleNamespace(role="viewer"))
    assert err.value.status_code == 403


def test_target_per_monitor_apprise_uri_requires_admin(env):
    editor_headers = _auth_header(env.db, "editor")
    admin_headers = _auth_header(env.db, "admin")
    payload = {
        "name": "app",
        "type": "http",
        "host": "app.local",
        "check_interval": 60,
        "enabled": True,
        "tags": [],
        "config_json": {"notifications": [{"id": "n1", "apprise_uri": "tgram://tok/1"}]},
    }
    assert env.post("/api/targets", headers=editor_headers, json=payload).status_code == 403

    created = env.post("/api/targets", headers=admin_headers, json=payload)
    assert created.status_code == 200
    target_id = created.json()["id"]

    # Editor may keep the existing redacted notification unchanged, but not alter or drop it.
    kept = {**payload, "name": "app-renamed", "config_json": {"notifications": [{"id": "n1", "apprise_uri": REDACTED}]}}
    assert env.put(f"/api/targets/{target_id}", headers=editor_headers, json=kept).status_code == 200
    assert env.put(f"/api/targets/{target_id}", headers=editor_headers, json=payload).status_code == 403
    dropped = {**payload, "config_json": {"notifications": []}}
    assert env.put(f"/api/targets/{target_id}", headers=editor_headers, json=dropped).status_code == 403


def _run_body_limit(path, headers, chunks):
    async def inner(scope, receive, send):
        while True:
            msg = await receive()
            if not msg.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = RequestBodyLimitMiddleware(inner)
    scope = {"type": "http", "method": "POST", "path": path, "headers": headers}
    queue = [{"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1} for i, chunk in enumerate(chunks)]
    if not queue:
        queue = [{"type": "http.request", "body": b"", "more_body": False}]
    sent = []

    async def receive():
        return queue.pop(0) if queue else {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"]


def test_request_body_limit_middleware_rejects_oversized_and_invalid_bodies():
    assert _run_body_limit("/api/targets", [(b"content-length", str(2 * 1024 * 1024 + 1).encode())], [b""]) == 413
    assert _run_body_limit("/api/dashboard/push/abc", [(b"content-length", b"70000")], [b""]) == 413
    assert _run_body_limit("/api/dashboard/push/abc", [], [b"a" * 40000, b"b" * 30000]) == 413
    assert _run_body_limit("/api/targets", [(b"content-length", b"10"), (b"content-length", b"20")], [b""]) == 400
    assert _run_body_limit("/api/dashboard/push/abc", [], [b"ok"]) == 200
