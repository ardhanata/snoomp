"""One credential for many monitors: it goes only to permitted addresses, and only administrators manage it."""
import asyncio
import io
import json

import pytest
from fastapi.testclient import TestClient

from app import vault
from app.auth.security import create_access_token, token_claims
from app.database import get_db
from app.main import app
from app.models.credential import Credential, permits
from app.models.heartbeat import Heartbeat
from app.models.target import Target
from app.models.user import User
from app.redaction import REDACTED
from tests.test_vault import SECRET, db, dump  # noqa: F401 — fixture

BODY = {"name": "Linux monitoring", "kind": "ssh", "username": "monitor", "password": SECRET, "allowed_hosts": ["10.1.0.0/16", "db.local"]}


@pytest.fixture
def api(db):  # noqa: F811
    app.dependency_overrides[get_db] = lambda: db
    clients = {}
    for role in ("admin", "editor", "viewer"):
        user = User(username=role, hashed_password="x", role=role)
        db.add(user)
        db.flush()
        clients[role] = TestClient(app, headers={"Authorization": f"Bearer {create_access_token(token_claims(user))}"})
    db.commit()

    def call(method, path, role="admin", **body):
        return clients[role].request(method, f"/api{path}", json=body or None)

    call.admin = clients["admin"]
    yield call
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def seen(monkeypatch):
    """What the SSH check would send, and where."""
    calls = []

    async def check(**options):
        from app.checkers.base import CheckerResult
        calls.append(options)
        return CheckerResult(status="up", response_time_ms=1.0)

    monkeypatch.setattr("worker.tasks.check_ssh", check)
    monkeypatch.setattr("worker.tasks._attach_icmp_ping_latency", lambda *a: None)
    return calls


def monitor(host="10.1.2.3", **more):
    return {"name": host, "type": "ssh", "host": host, "enabled": False, "config_json": {"username": "root", "password": "own"}, **more}


@pytest.mark.parametrize("rules,host,expected", [
    (["10.1.0.0/16"], "10.1.255.1", True), (["10.1.0.0/16"], "10.2.0.1", False), (["10.1.0.5"], "10.1.0.5", True),
    (["db.local"], "DB.local.", True), (["db.local"], "xdb.local", False), (["*.local"], "a.b.local", True),
    (["*.local"], "local", False), (["*.local"], "evil-local", False), (["10.1.0.0/16"], "10.1.0.1.evil.com", False),
    (["10.1.0.1"], "10.1.0.1.evil.com", False), (["10.1.0.0/16"], "167837953", False), (["10.0.0.0/8"], "::ffff:10.1.0.1", False),
    ([], "10.1.0.1", False), (["10.1.0.0/16"], "", False)])
def test_permitted_addresses(rules, host, expected):
    assert permits(rules, host) is expected


@pytest.mark.parametrize("change,code", [
    ({}, 201), ({"password": ""}, 422), ({"username": " "}, 422), ({"allowed_hosts": []}, 422), ({"allowed_hosts": [" "]}, 422),
    ({"allowed_hosts": ["0.0.0.0/0"]}, 422), ({"allowed_hosts": ["10.1.0.999"]}, 422), ({"allowed_hosts": ["*"]}, 422),
    ({"allowed_hosts": ["a b"]}, 422), ({"kind": "db"}, 422)])
def test_entry_is_checked(api, change, code):
    assert api("POST", "/credentials", **{**BODY, **change}).status_code == code


def test_roles_and_secrets(db, api):  # noqa: F811
    for role in ("editor", "viewer"):
        assert api("POST", "/credentials", role, **BODY).status_code == 403
    made = api("POST", "/credentials", **BODY).json()
    assert made["secrets"] == ["password"] and api("POST", "/credentials", **BODY).status_code == 409
    listed = api("GET", "/credentials", "editor")
    assert listed.json()[0]["name"] == BODY["name"] and SECRET not in listed.text and vault.PREFIX not in listed.text
    assert api("GET", "/credentials", "viewer").status_code == 403
    for role in ("editor", "viewer"):
        assert api("PUT", f"/credentials/{made['id']}", role, **BODY).status_code == 403
        assert api("DELETE", f"/credentials/{made['id']}", role).status_code == 403
    assert SECRET not in dump(db)


def test_one_change_of_the_password_is_for_all_monitors(db, api, seen):  # noqa: F811
    from worker.tasks import execute_checker

    made = api("POST", "/credentials", **BODY).json()
    ids = [api("POST", "/targets", "editor", **monitor(h, credential_id=made["id"])).json()["id"] for h in ("10.1.0.1", "db.local")]
    assert "own" not in json.dumps(db.get(Target, ids[0]).config_json) and db.get(Target, ids[0]).config_json.get("username") is None
    assert api("GET", "/credentials").json()[0]["monitors"] == 2

    def check():
        seen.clear()
        for i in ids:
            asyncio.run(execute_checker(db.get(Target, i)))
        return {(c["host"], c["username"], c["password"]) for c in seen}

    assert check() == {("10.1.0.1", "monitor", SECRET), ("db.local", "monitor", SECRET)}
    assert api("PUT", f"/credentials/{made['id']}", **{**BODY, "password": REDACTED, "username": "ops"}).status_code == 200
    db.expire_all()
    assert {c[1:] for c in check()} == {("ops", SECRET)}
    api("PUT", f"/credentials/{made['id']}", **{**BODY, "password": "changed"})
    db.expire_all()
    assert {c[2] for c in check()} == {"changed"}


def test_the_password_goes_nowhere_else(db, api, seen, monkeypatch):  # noqa: F811
    from worker import tasks

    made = api("POST", "/credentials", **BODY).json()
    refused = api("POST", "/targets", "editor", **monitor("8.8.8.8", credential_id=made["id"]))
    assert refused.status_code == 400 and "8.8.8.8" in refused.json()["detail"]
    assert api("POST", "/targets/test", "editor", **monitor("8.8.8.8", credential_id=made["id"])).status_code == 400
    assert api("POST", "/targets", "editor", **{**monitor(credential_id=made["id"]), "type": "snmp"}).status_code == 400
    target = api("POST", "/targets", "editor", **monitor(credential_id=made["id"])).json()
    # With and without the field in the request, also for another type
    for body in (monitor("evil.com", credential_id=made["id"]), monitor("evil.com"), {**monitor("evil.com"), "type": "snmp"}):
        assert api("PUT", f"/targets/{target['id']}", "editor", **body).status_code == 400
        assert api("POST", f"/targets/test?target_id={target['id']}", "editor", **body).status_code == 400
    # Even if the row was changed in the database itself
    monkeypatch.setattr(tasks, "SessionLocal", lambda: db)
    monkeypatch.setattr(tasks, "trigger_alerts", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "redis_client", None)
    monkeypatch.setattr(db, "close", lambda: None)
    row = db.get(Target, target["id"])
    row.host, row.enabled = "evil.com", True
    db.commit()
    tasks.run_check_task(target["id"])
    beat = db.query(Heartbeat).one()
    assert seen == [] and beat.status == "warning" and beat.error.endswith("does not permit the address evil.com")


def test_an_update_without_the_field_keeps_the_credential(db, api):  # noqa: F811
    made = api("POST", "/credentials", **BODY).json()
    target = api("POST", "/targets", "editor", **monitor(credential_id=made["id"])).json()
    api("PUT", f"/targets/{target['id']}", "editor", **monitor())                                 # pause, tags and so on
    assert db.get(Target, target["id"]).credential_id == made["id"]
    own = api("PUT", f"/targets/{target['id']}", "editor", **monitor(credential_id=None)).json()
    assert own["credential_id"] is None and db.get(Target, target["id"]).config_json_raw()["password"] == "own"


def test_change_and_deletion_while_in_use(api):
    made = api("POST", "/credentials", **BODY).json()
    path = f"/credentials/{made['id']}"
    api("POST", "/targets", **monitor(credential_id=made["id"]))
    narrowed = api("PUT", path, **{**BODY, "allowed_hosts": ["db.local"]})
    assert narrowed.status_code == 409 and "10.1.2.3" in narrowed.json()["detail"]
    assert api("PUT", path, **{**BODY, "kind": "snmp", "community": "x"}).status_code == 422
    assert api("DELETE", path).status_code == 409
    for target in api("GET", "/targets").json():
        api("DELETE", f"/targets/{target['id']}")
    assert api("DELETE", path).status_code == 204


def test_existing_monitors_change_together_or_not_at_all(db, api):  # noqa: F811
    made = api("POST", "/credentials", **BODY).json()
    ids = [api("POST", "/targets", **monitor(h)).json()["id"] for h in ("10.1.0.1", "10.1.0.2", "8.8.8.8")]
    path = f"/credentials/{made['id']}/monitors"
    assert api("POST", path, "editor", target_ids=ids[:2]).status_code == 403
    refused = api("POST", path, target_ids=ids)
    assert refused.status_code == 400 and "8.8.8.8" in refused.json()["detail"]
    db.expire_all()
    assert {t.credential_id for t in db.query(Target)} == {None}
    assert api("POST", path, target_ids=ids[:2]).json()["monitors"] == 2
    db.expire_all()
    assert "password" not in db.get(Target, ids[0]).config_json and db.get(Target, ids[2]).config_json_raw()["password"] == "own"


def test_values_can_be_tried_before_they_are_saved(db, api, seen):  # noqa: F811
    target = api("POST", "/targets", **monitor()).json()["id"]
    assert api("POST", "/credentials/test", **BODY, target_id=target).json() == {"ok": True, "error": None}
    made = api("POST", "/credentials", **BODY).json()
    api("POST", "/credentials/test", **{**BODY, "password": "", "username": "ops"}, id=made["id"], target_id=target)
    assert [(c["username"], c["password"]) for c in seen] == [("monitor", SECRET), ("ops", SECRET)]
    assert api("POST", "/credentials/test", **{**BODY, "allowed_hosts": ["db.local"]}, target_id=target).status_code == 400
    assert api("POST", "/credentials/test", "editor", **BODY, target_id=target).status_code == 403
    assert db.query(Credential).count() == 1 and db.get(Credential, made["id"]).username == "monitor"


def test_credential_test_decrypts_monitor_config(db, api, seen):  # noqa: F811
    m = monitor(config_json={
        "username": "root",
        "password": "own",
        "headers": {"Authorization": "Bearer secret-header"},
        "notifications": [{"id": "n1", "apprise_uri": "tgram://tok/123"}],
    })
    target_id = api("POST", "/targets", **m).json()["id"]
    stored = db.get(Target, target_id)
    assert vault.PREFIX in json.dumps(stored.config_json)
    reply = api("POST", "/credentials/test", **BODY, target_id=target_id)
    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "error": None}


def load(api, content, mode):
    file = {"file": ("b.json", io.BytesIO(json.dumps(content).encode()), "application/json")}
    return api.admin.post(f"/api/backup/import?mode={mode}", files=file).json()


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_export_and_import(db, api, mode):  # noqa: F811
    made = api("POST", "/credentials", **BODY).json()
    target = api("POST", "/targets", **{**monitor(credential_id=made["id"]), "enabled": True}).json()["id"]
    exported = api("GET", "/backup/export")
    assert SECRET not in exported.text and vault.PREFIX not in exported.text
    content = exported.json()
    assert load(api, content, mode)["incomplete"] == []
    db.expire_all()
    assert db.get(Target, target).check_config()["password"] == SECRET and db.get(Target, target).enabled

    # A file from before shared credentials says nothing about them.
    old = json.loads(exported.text)
    del old["data"]["credentials"], old["data"]["targets"][0]["credential_id"]
    assert load(api, old, mode)["incomplete"] == []
    db.expire_all()
    assert db.get(Target, target).credential_id == made["id"]

    # A changed file cannot open the way to another address.
    content["data"]["credentials"][0]["allowed_hosts"].append("evil.com")
    content["data"]["targets"][0]["host"] = "evil.com"
    assert load(api, content, mode)["incomplete"] == [BODY["name"], "10.1.2.3"]
    db.expire_all()
    assert db.get(Credential, made["id"]).secrets() == {} and not db.get(Target, target).enabled
