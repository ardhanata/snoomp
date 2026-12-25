"""Hardening checked by the vulnerability test (VT): headers, docs, proxy trust, login limits, passwords."""
import importlib
import os
import sys
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.net as net


# -- client address behind a proxy -------------------------------------------
def _request(peer, headers=None):
    return types.SimpleNamespace(client=types.SimpleNamespace(host=peer), headers=headers or {})


def test_forwarding_headers_ignored_unless_peer_is_a_trusted_proxy(monkeypatch):
    monkeypatch.setattr(net, "TRUSTED_PROXIES", ())
    assert net.client_ip(_request("203.0.113.9", {"x-forwarded-for": "1.2.3.4", "x-real-ip": "5.6.7.8"})) == "203.0.113.9"

    monkeypatch.setattr(net, "TRUSTED_PROXIES", net._parse("127.0.0.1, 172.16.0.0/12, bogus"))
    assert net.client_ip(_request("172.23.0.1", {"x-real-ip": "10.1.2.3"})) == "10.1.2.3"
    # Without X-Real-IP: the right-most address not added by a trusted proxy, not a spoofed left-most one.
    assert net.client_ip(_request("127.0.0.1", {"x-forwarded-for": "6.6.6.6, 10.1.2.3, 172.23.0.1"})) == "10.1.2.3"
    assert net.client_ip(_request("198.51.100.7", {"x-real-ip": "10.1.2.3"})) == "198.51.100.7"


# -- password rules -----------------------------------------------------------
def test_password_rules():
    from app.routes.auth import ResetPasswordRequest, UserCreate, UserUpdate

    for weak in ("short1", "lettersonly", "1234567890", "a1" * 40):
        with pytest.raises(ValidationError):
            UserCreate(username="someone", password=weak)
        with pytest.raises(ValidationError):
            ResetPasswordRequest(token="x" * 20, new_password=weak)
    assert UserCreate(username="someone", password="Monitor2026").password == "Monitor2026"
    assert UserUpdate(password=None).password is None
    with pytest.raises(ValidationError):
        UserUpdate(password="abcdefgh")


# -- login limits and timing --------------------------------------------------
@pytest.fixture
def login_db(monkeypatch):
    from app.database import Base
    from app.models.audit import AuditEntry
    from app.models.user import User
    from app.routes import auth

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[User.__table__, AuditEntry.__table__])
    session = sessionmaker(bind=engine)()
    session.add(User(username="admin", hashed_password=auth.get_password_hash("Monitor2026"), role="admin", is_active=True))
    session.commit()
    for store in (auth._login_attempts, auth._user_failures):
        store.clear()
    yield session, auth
    session.close()


def _form(username, password):
    return types.SimpleNamespace(username=username, password=password)


def test_failed_logins_lock_the_username_whatever_the_address(login_db, monkeypatch):
    session, auth = login_db
    checked = []
    real_verify = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda p, h: checked.append(h) or real_verify(p, h))

    # Unknown username: the password is still checked (against a dummy hash), so timing does not tell.
    with pytest.raises(HTTPException) as err:
        auth.login(_request("10.0.0.1"), _form("nobody", "x"), session)
    assert err.value.status_code == 401 and checked == [auth._DUMMY_HASH]

    # Ten wrong guesses from ten different addresses still lock "admin".
    for n in range(auth._USER_MAX):
        with pytest.raises(HTTPException) as err:
            auth.login(_request(f"10.0.1.{n}"), _form("admin", "wrong"), session)
        assert err.value.status_code == 401
    with pytest.raises(HTTPException) as err:
        auth.login(_request("10.0.2.1"), _form("ADMIN", "Monitor2026"), session)
    assert err.value.status_code == 429

    # A spoofed X-Forwarded-For does not reset the per-address count.
    auth._user_failures.clear()
    for n in range(auth._LOGIN_MAX):
        with pytest.raises(HTTPException):
            auth.login(_request("10.0.3.1", {"x-forwarded-for": f"9.9.9.{n}"}), _form(f"user{n}", "wrong"), session)
    with pytest.raises(HTTPException) as err:
        auth.login(_request("10.0.3.1", {"x-forwarded-for": "9.9.9.200"}), _form("admin", "Monitor2026"), session)
    assert err.value.status_code == 429

    auth._login_attempts.clear()
    assert auth.login(_request("10.0.4.1"), _form("admin", "Monitor2026"), session)["role"] == "admin"


# -- the app as a scanner sees it ---------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><head><script>var t = 1;</script></head><body>app</body></html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("do not serve")
    monkeypatch.setenv("FRONTEND_DIST", str(dist))
    monkeypatch.delenv("SNOOMP_API_DOCS", raising=False)
    sys.modules.pop("app.main", None)
    main = importlib.import_module("app.main")
    yield TestClient(main.app)
    sys.modules.pop("app.main", None)


def test_headers_docs_and_paths(client):
    page = client.get("/")
    assert page.status_code == 200
    headers = page.headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "SAMEORIGIN"
    assert "strict-origin" in headers["referrer-policy"]
    csp = headers["content-security-policy"]
    assert "default-src 'self'" in csp and "object-src 'none'" in csp and "frame-ancestors 'self'" in csp
    assert "'sha256-" in csp and "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    assert "server" not in headers or "uvicorn" not in headers["server"].lower()

    # Headers on API replies and on the Core System page too, without duplicates.
    api = client.get("/api/version")
    assert api.headers["x-content-type-options"] == "nosniff"
    tv = client.get("/dashboard/coresystem/")
    assert tv.status_code == 200 and tv.headers.get_list("x-content-type-options") == ["nosniff"]

    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).headers["content-type"].startswith("text/html")   # SPA page, not the docs
        assert "swagger" not in client.get(path).text.lower()

    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt", "/..%2fsecret.txt"):
        assert "do not serve" not in client.get(path).text

    assert client.get("/api/system/check-updates").status_code == 401
    assert client.get("/api/system/check-updates?force=true").status_code == 401
