"""Users that an administrator manages, and the change log."""
import csv
import datetime
import io
import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import websockets
from app.auth.security import get_password_hash
from app.database import get_db
from app.main import app
from app.models.audit import AuditEntry
from app.models.incident import Incident
from app.models.target import Target
from app.models.user import User
from app.routes import auth
from app.services import retention
from tests.test_vault import SECRET, db  # noqa: F401 — fixture

FIRST, OWN = "Sementara1", "Milik-saya1"


@pytest.fixture
def client(db, monkeypatch):  # noqa: F811
    app.dependency_overrides[get_db] = lambda: db
    for store in (
        auth._login_attempts,
        auth._user_failures,
        auth._forgot_attempts,
        auth._forgot_user_attempts,
        auth._known_good_ips,
    ):
        store.clear()
    for role in ("admin", "editor", "viewer"):
        db.add(User(username=role, hashed_password=_HASH, role=role))
    db.commit()
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


_HASH = get_password_hash(OWN)


def sign_in(client, name, password=OWN):
    return client.post("/api/auth/login", data={"username": name, "password": password})


def as_user(client, name, password=OWN):
    token = sign_in(client, name, password).json()["access_token"]

    def call(method, path, **body):
        return client.request(method, f"/api{path}", json=body or None, headers={"Authorization": f"Bearer {token}"})

    call.token = token
    return call


def log(db, **where):  # noqa: F811
    return [(e.actor, e.action, e.object_type, e.object_name) for e in db.query(AuditEntry).filter_by(**where).order_by(AuditEntry.id)]


def changes(db):  # noqa: F811
    entry = db.query(AuditEntry).order_by(AuditEntry.id.desc()).first()
    return {c["field"]: "secret" if c.get("secret") else (c["old"], c["new"]) if "old" in c else c["new"] for c in entry.changes}


# -- users -------------------------------------------------------------------------------------
def test_a_new_user_must_replace_the_password_first(client, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(websockets, "SessionLocal", lambda: db)
    monkeypatch.setattr(websockets, "compile_initial_data", lambda _db: [])
    admin = as_user(client, "admin")
    made = admin("POST", "/auth/register", username="budi", password=FIRST, role="editor", email="Budi@X.id")
    assert made.json()["email"] == "budi@x.id" and made.json()["password_temporary"]

    assert sign_in(client, "budi", FIRST).json()["password_temporary"]
    budi = as_user(client, "budi", FIRST)
    assert budi("GET", "/auth/me").status_code == 200
    assert budi("GET", "/targets").status_code == 403
    assert budi("POST", "/auth/ws-ticket").status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/ws?token={budi.token}") as ws:
            ws.receive_json()
    assert budi("PUT", "/auth/me", password=FIRST, current_password=FIRST).status_code == 400   # not the same again
    assert budi("PUT", "/auth/me", password=OWN, current_password=FIRST).status_code == 200
    assert budi("GET", "/auth/me").status_code == 401
    budi = as_user(client, "budi")
    assert budi("GET", "/targets").status_code == 200
    ticket = budi("POST", "/auth/ws-ticket").json()["ticket"]
    with client.websocket_connect(f"/api/ws?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "initial_state"


def test_names_and_addresses_are_unique_and_valid(client):
    admin = as_user(client, "admin")
    new = {"password": FIRST, "role": "viewer"}
    assert admin("POST", "/auth/register", username="Admin", **new).status_code == 409
    assert admin("POST", "/auth/register", username="a b c", **new).status_code == 422
    assert admin("POST", "/auth/register", username="budi", email="budi", **new).status_code == 422
    assert admin("POST", "/auth/register", username="budi", email="b@x.id", **new).status_code == 200
    assert admin("POST", "/auth/register", username="budi2", email="B@x.id", **new).status_code == 409
    assert admin("POST", "/auth/register", username="budi3", password="pendek", role="viewer").status_code == 422


def test_a_change_of_access_ends_open_sessions(client, db):  # noqa: F811
    admin, editor, viewer = (as_user(client, n) for n in ("admin", "editor", "viewer"))
    ids = {u.username: u.id for u in db.query(User)}
    assert admin("PUT", f"/auth/users/{ids['editor']}", email="e@x.id").status_code == 200
    assert editor("GET", "/auth/me").status_code == 200      # an address is not access
    assert admin("PUT", f"/auth/users/{ids['editor']}", role="viewer").json()["role"] == "viewer"
    assert editor("GET", "/auth/me").status_code == 401
    assert admin("PUT", f"/auth/users/{ids['viewer']}", is_active=False).status_code == 200
    assert viewer("GET", "/auth/me").status_code == 401
    assert sign_in(client, "viewer").status_code == 400
    assert admin("PUT", f"/auth/users/{ids['viewer']}", is_active=True, password=FIRST).status_code == 200
    assert sign_in(client, "viewer", FIRST).json()["password_temporary"]


def test_one_administrator_always_stays_and_only_administrators_manage(client, db):  # noqa: F811
    admin, editor = as_user(client, "admin"), as_user(client, "editor")
    ids = {u.username: u.id for u in db.query(User)}
    assert admin("PUT", f"/auth/users/{ids['admin']}", role="viewer").status_code == 400
    assert admin("DELETE", f"/auth/users/{ids['admin']}").status_code == 400
    for method, path in (("GET", "/auth/users"), ("PUT", f"/auth/users/{ids['viewer']}"), ("DELETE", f"/auth/users/{ids['viewer']}"),
                         ("GET", "/audit"), ("GET", "/audit/export")):
        assert editor(method, path, **({"role": "admin"} if method == "PUT" else {})).status_code == 403
    assert admin("DELETE", "/auth/users/999").status_code == 404


def test_the_token_of_a_deleted_user_does_not_fit_a_new_one(client, db):  # noqa: F811
    admin, old = as_user(client, "admin"), as_user(client, "editor")
    assert admin("DELETE", f"/auth/users/{db.query(User).filter_by(username='editor').one().id}").status_code == 204
    admin("POST", "/auth/register", username="editor", password=FIRST, role="admin")
    assert old("GET", "/auth/me").status_code == 401


def test_own_account_needs_the_current_password(client):
    viewer = as_user(client, "viewer")
    assert viewer("PUT", "/auth/me", email="thief@x.id").status_code == 400
    assert viewer("PUT", "/auth/me", password="Curian-123", current_password="salah").status_code == 400
    assert viewer("PUT", "/auth/me", email="v@x.id", current_password=OWN).json()["email"] == "v@x.id"
    for _ in range(12):
        last = viewer("PUT", "/auth/me", email="v2@x.id", current_password="salah")
    assert last.status_code == 429


def test_an_open_page_gets_no_data_after_the_account_is_disabled(client, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(websockets, "_SESSION_CHECK_SECONDS", 0.05)
    allowed = [True]
    monkeypatch.setattr(websockets, "_session_valid", lambda _user, _tv: allowed[0])
    monkeypatch.setattr(websockets, "compile_initial_data", lambda _db: [])
    ticket = websockets.issue_ticket("viewer", 0)
    with client.websocket_connect(f"/api/ws?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "initial_state"
        ws.send_text("ping")
        assert ws.receive_text() == "pong"
        allowed[0] = False
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1008


# -- change log ----------------------------------------------------------------------------------
def monitor(**more):
    return {"name": "db1", "type": "ssh", "host": "10.1.0.1", "enabled": False, "config_json": {"username": "root", "password": SECRET}, **more}


def test_monitor_changes_name_the_person_and_never_show_a_secret(client, db):  # noqa: F811
    editor = as_user(client, "editor")
    made = editor("POST", "/targets", **monitor()).json()
    assert log(db)[-1] == ("editor", "created", "Monitor", "db1")
    assert changes(db)["Password"] == "secret" and changes(db)["Address"] == "10.1.0.1"

    kept = made["config_json"]
    editor("PUT", f"/targets/{made['id']}", **monitor(host="10.1.0.1", check_interval=30, config_json=kept))
    assert changes(db) == {"Check interval": (60, 30)}
    count = db.query(AuditEntry).count()
    editor("PUT", f"/targets/{made['id']}", **monitor(check_interval=30, config_json=kept))
    editor("PUT", f"/targets/{made['id']}", **monitor(check_interval=30))       # the same password, entered again
    assert db.query(AuditEntry).count() == count
    editor("PUT", f"/targets/{made['id']}", **monitor(check_interval=30, config_json={"username": "root", "password": SECRET + "2"}))
    assert changes(db) == {"Password": "secret"}
    editor("DELETE", f"/targets/{made['id']}")
    assert log(db)[-1] == ("editor", "deleted", "Monitor", "db1")
    assert SECRET not in json.dumps([e.changes for e in db.query(AuditEntry)])
    assert {e.ip for e in db.query(AuditEntry)} == {"testclient"}


def test_work_of_snoomp_itself_is_not_logged(client, db):  # noqa: F811
    db.info.clear()
    db.add(Target(name="x", type="ping", host="h"))
    db.commit()
    assert log(db) == []


def test_a_change_that_is_rolled_back_leaves_no_entry(client, db):  # noqa: F811
    from app import audit
    audit.set_actor(db, "admin", None)
    db.add(Target(name="x", type="ping", host="h"))
    db.flush()
    assert len(log(db)) == 1
    db.rollback()
    assert log(db) == []


def test_settings_channels_and_pages_use_names(client, db):  # noqa: F811
    admin = as_user(client, "admin")
    admin("PUT", "/settings/", sla={"normal": 99.8})
    admin("PUT", "/settings/", sla={"normal": 99.5}, discord={"webhook_critical": "https://discord.com/api/webhooks/1/RAHASIA"})
    assert ("admin", "changed", "Setting", "SLA") in log(db) and ("admin", "changed", "Setting", "Discord") in log(db)
    assert "RAHASIA" not in json.dumps([e.changes for e in db.query(AuditEntry)])

    made = admin("POST", "/targets", **monitor()).json()
    page = admin("POST", "/status-pages/", name="DJPB", slug="djpb", monitor_ids=[made["id"]])
    assert page.status_code in (200, 201) and changes(db)["Monitors"] == ["db1"]


def test_one_entry_for_many_monitors(client, db):  # noqa: F811
    admin = as_user(client, "admin")
    ids = [admin("POST", "/targets", **monitor(name=f"db{i}")).json()["id"] for i in range(3)]
    shared = admin("POST", "/credentials", name="Linux", kind="ssh", username="m", password=SECRET, allowed_hosts=["10.1.0.0/16"]).json()
    before = db.query(AuditEntry).count()
    assert admin("POST", f"/credentials/{shared['id']}/monitors", target_ids=ids).status_code == 200
    assert db.query(AuditEntry).count() == before + 1 and changes(db) == {"Used for": ["db0", "db1", "db2"]}
    # The next change is logged as usual.
    admin("PUT", f"/targets/{ids[0]}", **monitor(name="db0", config_json={}, check_interval=90))
    assert changes(db) == {"Check interval": (60, 90)}

    rows = [Incident(target_id=i, from_status="up", to_status="down") for i in ids]
    db.add_all(rows)
    db.commit()
    assert admin("PUT", "/incidents", ids=[r.id for r in rows], cause="Network").status_code == 200
    assert log(db)[-1][2:] == ("Incident", "3 incidents") and changes(db) == {"Cause": "Network", "Monitors": ["db0", "db1", "db2"]}


def test_maintenance_and_backup(client, db):  # noqa: F811
    admin = as_user(client, "admin")
    target = admin("POST", "/targets", **monitor()).json()
    now = datetime.datetime.utcnow()
    at = lambda hours: (now + datetime.timedelta(hours=hours)).isoformat() + "Z"  # noqa: E731
    body = {"reason": "Patch", "starts_at": at(1), "ends_at": at(2), "target_ids": [target["id"]]}
    made = admin("POST", "/maintenance", **body).json()
    assert log(db)[-1] == ("admin", "created", "Maintenance", "Patch") and changes(db)["Monitors"] == ["db1"]
    admin("PUT", f"/maintenance/{made['id']}", **{**body, "ends_at": at(3)})
    assert list(changes(db)) == ["End"]
    admin("DELETE", f"/maintenance/{made['id']}")
    assert log(db)[-1][1] == "deleted"

    file = admin("GET", "/backup/export")
    assert log(db)[-1][1:3] == ("exported", "Backup")
    before = db.query(AuditEntry).count()
    reply = client.post("/api/backup/import?mode=replace", files={"file": ("b.json", file.content)}, headers={"Authorization": f"Bearer {admin.token}"})
    assert reply.status_code == 200
    assert db.query(AuditEntry).count() == before + 1 and changes(db)["Mode"] == "replace"


def test_sign_ins(client, db):  # noqa: F811
    sign_in(client, "viewer", "salah")
    sign_in(client, "MyPassword1", "x")
    sign_in(client, "viewer")
    assert log(db) == [
        ("viewer", "sign-in failed", "Session", "viewer"), ("unknown user", "sign-in failed", "Session", "unknown user"),
        ("viewer", "signed in", "Session", "viewer")]
    assert db.query(User).filter_by(username="viewer").one().last_login_at


def test_search_pages_and_export(client, db):  # noqa: F811
    admin = as_user(client, "admin")
    for i in range(60):
        db.add(AuditEntry(actor="budi", action="changed", object_type="Monitor", object_name="=cmd()" if i == 0 else f"m{i}",
                          changes=[{"field": "Address", "old": "10.0.0.1", "new": f"10.0.1.{i}"}], at=datetime.datetime(2026, 1, 31, 18)))
    db.commit()
    first = admin("GET", "/audit?actor=budi").json()
    assert len(first["items"]) == 50 and first["more"] and first["actors"] == ["admin", "budi"]
    rest = admin("GET", f"/audit?actor=budi&before={first['items'][-1]['id']}").json()
    assert len(rest["items"]) == 10 and not rest["more"]
    assert [e["name"] for e in admin("GET", "/audit?q=10.0.1.59").json()["items"]] == ["m59"]
    assert admin("GET", "/audit?q=%25").json()["items"] == []
    # 18:00 UTC is the next day in WIB
    assert admin("GET", "/audit?actor=budi&until=2026-01-31").json()["items"] == []
    assert admin("GET", "/audit?actor=budi&since=2026-02-01&until=2026-02-01").json()["items"]
    rows = list(csv.reader(io.StringIO(admin("GET", "/audit/export?actor=budi").text.lstrip("\ufeff"))))
    assert len(rows) == 61 and rows[-1][0] == "2026-02-01 01:00:00" and rows[-1][5] == "'=cmd()" and rows[1][6] == "Address: 10.0.0.1 -> 10.0.1.59"


def test_entries_go_after_a_year(db, monkeypatch):  # noqa: F811
    now = datetime.datetime(2026, 12, 25)
    for days in (400, 300):
        db.add(AuditEntry(actor="a", action="changed", object_type="User", object_name=str(days), at=now - datetime.timedelta(days=days)))
    db.commit()
    monkeypatch.setattr(retention, "SessionLocal", lambda: db)
    assert retention.purge_audit_log(now) == 1
    assert [e.object_name for e in db.query(AuditEntry)] == ["300"]
