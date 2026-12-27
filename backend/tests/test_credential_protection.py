"""Reset links, session revocation, hidden secrets, and credentials bound to their host."""
import logging
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

import app.models.hcp_stream  # noqa: F401 — registers its tables
from app.auth.security import create_access_token, get_password_hash
from app.database import Base, get_db
from app.main import app
from app.models.hcp import HcpTenant
from app.models.notification import Notification
from app.models.target import Target
from app.models.user import User
from app.redaction import REDACTED, TokenLogFilter, describe_error, restore_target_config
from app.routes import auth
from app.services.hcp_stream_service import derive_namespace_endpoint


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    for name, role in (("root", "admin"), ("ed", "editor"), ("vi", "viewer")):
        db.add(User(username=name, email=f"{name}@x.id", role=role, hashed_password=get_password_hash("Lama12345")))
    db.commit()

    def override():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override
    monkeypatch.setattr("app.websockets.SessionLocal", Session)
    monkeypatch.setattr("app.websockets.compile_initial_data", lambda db: [])
    for store in (
        auth._login_attempts,
        auth._user_failures,
        auth._forgot_attempts,
        auth._forgot_user_attempts,
        auth._known_good_ips,
    ):
        store.clear()
    client = TestClient(app)
    client.db = db
    yield client
    db.close()
    app.dependency_overrides.pop(get_db, None)


def _as(name, **claims):
    return {"Authorization": f"Bearer {create_access_token({'sub': name, **claims})}"}


def _login(client, name, password):
    return client.post("/api/auth/login", data={"username": name, "password": password})


# -- reset links ---------------------------------------------------------------
FORGED = {"Origin": "https://evil.example", "Host": "evil.example"}


def test_reset_link_ignores_request_headers(env, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://snoomp.example/")
    with patch("app.routes.auth.send_password_reset_email", return_value=True) as send:
        env.post("/api/auth/forgot-password", json={"identifier": "vi"}, headers=FORGED)
    assert send.call_args[0][1].startswith("https://snoomp.example/reset-password?token=")


def test_no_reset_email_without_app_url(env, monkeypatch):
    monkeypatch.delenv("APP_URL", raising=False)
    with patch("app.routes.auth.send_password_reset_email") as send:
        reply = env.post("/api/auth/forgot-password", json={"identifier": "vi"}, headers=FORGED)
    assert reply.status_code == 200 and "reset link is on its way" in reply.json()["message"]
    send.assert_not_called()


def test_reset_token_is_not_logged(env, monkeypatch, caplog):
    monkeypatch.setenv("APP_URL", "https://snoomp.example")
    monkeypatch.setenv("SMTP_HOST", "")
    with caplog.at_level(logging.DEBUG):
        env.post("/api/auth/forgot-password", json={"identifier": "vi"})
    token = env.db.query(User).filter_by(username="vi").one().reset_token
    assert token and token not in caplog.text


def test_access_log_masks_tokens():
    record = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s" %d',
                               ("1.2.3.4", "GET", "/api/ws?token=abc.def&x=1", 200), None)
    TokenLogFilter().filter(record)
    assert record.getMessage() == '1.2.3.4 - "GET /api/ws?token=***&x=1" 200'

    msg_record = logging.LogRecord("uvicorn.access", 20, "", 0, 'GET /reset?token=secret123', None, None)
    TokenLogFilter().filter(msg_record)
    assert "secret123" not in msg_record.getMessage()

    dict_record = logging.LogRecord("uvicorn.access", 20, "", 0, 'GET %(path)s', ({"path": "/ws?token=xyz999&a=1"},), None)
    TokenLogFilter().filter(dict_record)
    assert "xyz999" not in dict_record.getMessage()
    assert "token=***" in dict_record.getMessage()


def test_restore_target_config_matches_notifications_by_id():
    old = {"notifications": [
        {"id": "a", "apprise_uri": "tgram://A/1"},
        {"id": "b", "apprise_uri": "tgram://B/2"},
    ]}
    # Reordered and first deleted: "b" must still receive B's URI, never A's.
    new = {"notifications": [{"id": "b", "apprise_uri": REDACTED}]}
    assert restore_target_config(new, old)["notifications"] == [{"id": "b", "apprise_uri": "tgram://B/2"}]

    # Legacy without IDs: length mismatch must NOT copy secrets by wrong index.
    old_legacy = {"notifications": [{"apprise_uri": "tgram://A/1"}, {"apprise_uri": "tgram://B/2"}]}
    new_legacy = {"notifications": [{"apprise_uri": REDACTED}]}
    assert restore_target_config(new_legacy, old_legacy)["notifications"] == []


def test_describe_error_strips_request_urls():
    import httpx

    req = httpx.Request("POST", "https://discord.com/api/webhooks/1/SECRET")
    err = httpx.ConnectError("Failed for https://discord.com/api/webhooks/1/SECRET", request=req)
    assert "SECRET" not in describe_error(err)
    assert "SECRET" not in describe_error(httpx.InvalidURL("https://discord.com/api/webhooks/1/SECRET"))
    assert "SECRET" not in describe_error(httpx.UnsupportedProtocol("tgram://SECRET/1"))


# -- sessions ------------------------------------------------------------------
def test_changing_the_password_revokes_other_sessions(env):
    old = {"Authorization": "Bearer " + _login(env, "vi", "Lama12345").json()["access_token"]}
    legacy = _as("vi")   # issued before the version claim existed
    assert env.get("/api/auth/me", headers=old).status_code == 200
    assert env.get("/api/auth/me", headers=legacy).status_code == 200

    # Changing only the email keeps the session.
    assert env.put("/api/auth/me", json={"email": "new@x.id", "current_password": "Lama12345"}, headers=old).json()["access_token"] is None
    assert env.get("/api/auth/me", headers=old).status_code == 200

    fresh = env.put("/api/auth/me", json={"password": "Baru12345", "current_password": "Lama12345"}, headers=old).json()["access_token"]
    assert env.get("/api/auth/me", headers=old).status_code == 401
    assert env.get("/api/auth/me", headers=legacy).status_code == 401
    assert env.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh}"}).status_code == 200


def test_reset_revokes_api_and_websocket_sessions(env, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://snoomp.example")
    token = _login(env, "vi", "Lama12345").json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    ticket = env.post("/api/auth/ws-ticket", headers=headers).json()["ticket"]
    with env.websocket_connect(f"/api/ws?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "initial_state"

    stale_ticket = env.post("/api/auth/ws-ticket", headers=headers).json()["ticket"]
    with patch("app.routes.auth.send_password_reset_email", return_value=True) as send:
        env.post("/api/auth/forgot-password", json={"identifier": "vi"})
    reset = send.call_args[0][1].split("token=")[1]
    assert env.post("/api/auth/reset-password", json={"token": reset, "new_password": "Baru12345"}).status_code == 200

    assert env.get("/api/auth/me", headers=headers).status_code == 401
    assert env.post("/api/auth/ws-ticket", headers=headers).status_code == 401
    with pytest.raises(WebSocketDisconnect) as closed:
        with env.websocket_connect(f"/api/ws?ticket={stale_ticket}") as ws:
            ws.receive_json()
    assert closed.value.code == 1008


# -- hidden secrets ------------------------------------------------------------
def test_viewer_sees_no_channel_urls_and_admin_can_still_save_and_test(env):
    secret = "https://discord.com/api/webhooks/1/RAHASIA"
    channel = Notification(name="ops", type="discord", config_json={
        "discordWebhookUrl": secret, "appriseURL": "tgram://RAHASIA/1", "discordUsername": "bot"})
    env.db.add(channel)
    env.db.commit()

    listed = env.get("/api/notifications", headers=_as("vi"))
    assert "RAHASIA" not in listed.text
    config = listed.json()[0]["config"]
    assert config["discordWebhookUrl"] == REDACTED and config["discordUsername"] == "bot"

    body = {"config": {**config, "discordUsername": "bot2"}}
    assert env.put(f"/api/notifications/{channel.id}", json=body, headers=_as("root")).status_code == 200
    env.db.refresh(channel)
    assert channel.config_json_raw()["discordWebhookUrl"] == secret
    assert channel.config_json_raw()["discordUsername"] == "bot2"

    with patch("app.routes.notifications.test_notification_channel", return_value={"success": True}) as send:
        env.post("/api/notifications/test", headers=_as("root"),
                 json={"name": "ops", "type": "discord", "config": config, "notification_id": channel.id})
    assert send.call_args.kwargs["cfg"]["discordWebhookUrl"] == secret


def _monitor(client, type_="http", host="app.local", port=None, **config):
    target = Target(name="m", type=type_, host=host, port=port, check_interval=60, enabled=True, tags=[], config_json=config)
    client.db.add(target)
    client.db.commit()
    return target


def _body(client, target, **changes):
    current = client.get(f"/api/targets/{target.id}", headers=_as("ed")).json()
    return {k: current[k] for k in ("name", "type", "host", "port", "check_interval", "enabled", "tags", "config_json")} | changes


def test_monitor_secrets_are_hidden_and_survive_a_round_trip(env):
    config = {"scheme": "https", "headers": {"Authorization": "Bearer RAHASIA"},
              "notifications": [{"apprise_uri": "tgram://RAHASIA/1"}]}
    target = _monitor(env, **config)
    assert "RAHASIA" not in env.get(f"/api/targets/{target.id}", headers=_as("vi")).text

    reply = env.put(f"/api/targets/{target.id}", json=_body(env, target, name="renamed"), headers=_as("ed"))
    assert reply.status_code == 200 and "RAHASIA" not in reply.text
    env.db.refresh(target)
    assert target.name == "renamed" and target.config_json_raw() == config


# -- credentials stay with their host --------------------------------------------
@pytest.mark.parametrize("type_,config,change", [
    ("ssh", {"username": "root", "password": "p"}, {"host": "evil.example"}),
    ("ssh", {"username": "root", "password": "p"}, {"port": 2222}),
    ("snmp", {"community": "c"}, {"host": "evil.example"}),
    ("http", {"headers": {"Authorization": "x"}}, {"host": "evil.example"}),
    ("ssh", {"password": "p"}, {"host": "evil.example", "type": "ping"}),
])
def test_moving_a_monitor_needs_its_secret_again(env, type_, config, change):
    target = _monitor(env, type_, **config)
    body = _body(env, target, **change)
    assert env.put(f"/api/targets/{target.id}", json=body, headers=_as("ed")).status_code == 400
    with patch("app.routes.targets.execute_checker", new=AsyncMock()) as run:
        assert env.post(f"/api/targets/test?target_id={target.id}", json=body, headers=_as("ed")).status_code == 400
    run.assert_not_called()
    env.db.refresh(target)
    assert (target.host, target.config_json_raw()) == ("app.local", config)


def test_scheme_cannot_smuggle_another_host(env):
    target = _monitor(env, headers={"Authorization": "x"})
    body = _body(env, target)
    body["config_json"]["scheme"] = "https://evil.example/?"
    assert env.put(f"/api/targets/{target.id}", json=body, headers=_as("ed")).status_code == 400


def test_allowed_monitor_changes(env):
    target = _monitor(env, "ssh", username="root", password="p")
    moved = _body(env, target, host="new.local", config_json={"username": "root", "password": "typed"})
    assert env.put(f"/api/targets/{target.id}", json=moved, headers=_as("ed")).status_code == 200
    same = _body(env, target, port=22)   # the default port, written out
    assert env.put(f"/api/targets/{target.id}", json=same, headers=_as("ed")).status_code == 200
    env.db.refresh(target)
    assert target.config_json_raw()["password"] == "typed"

    # An SSH key is never sent to the host, so it may follow the monitor.
    keyed = _monitor(env, "ssh", username="root", private_key="KEY")
    assert env.put(f"/api/targets/{keyed.id}", json=_body(env, keyed, host="b.local"), headers=_as("ed")).status_code == 200


@pytest.mark.parametrize("password", ["", REDACTED])
def test_moving_an_hcp_endpoint_needs_the_password(env, password):
    tenant = HcpTenant(name="h", host="admin.hcp.local", port=9090, tenant_name="t", username="u", password="RAHASIA")
    env.db.add(tenant)
    env.db.commit()
    body = {"name": "h", "host": "evil.example", "port": 9090, "tenant_name": "t", "username": "u", "password": password}
    assert env.put(f"/api/hcp/tenants/{tenant.id}", json=body, headers=_as("ed")).status_code == 400
    with patch("app.services.hcp_service.query_hcp_tenant_mapi", new=AsyncMock()) as query:
        reply = env.post("/api/hcp/test", json={**body, "existing_tenant_id": tenant.id}, headers=_as("ed"))
    assert reply.status_code == 400
    query.assert_not_called()

    assert env.put(f"/api/hcp/tenants/{tenant.id}", json={**body, "host": "admin.hcp.local"}, headers=_as("ed")).status_code == 200
    env.db.refresh(tenant)
    assert tenant.password == "RAHASIA"


@pytest.mark.parametrize("tenant,namespace", [("evil.example/", "ns"), ("t", "evil.example#"), ("t", "a@evil"), ("t", "ns\n")])
def test_probe_names_cannot_change_the_host(tenant, namespace):
    if namespace == "ns\n":   # surrounding whitespace is trimmed, not rejected
        assert derive_namespace_endpoint(tenant, namespace, "admin.hcp.local") == "https://ns.t.hcp.local"
        return
    with pytest.raises(ValueError):
        derive_namespace_endpoint(tenant, namespace, "admin.hcp.local")
