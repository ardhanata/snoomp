"""Credentials are encrypted in the database, whatever code writes them, and open only where they belong."""
import base64
import io
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import vault, vault_cli
from app.auth.security import create_access_token, token_claims
from app.database import Base, get_db
from app.main import app
from app.models.hcp import HcpTenant
from app.models.heartbeat import Heartbeat
from app.models.notification import Notification
from app.models.setting import Setting
from app.models.target import Target
from app.models.user import User
from app.models.vault_key import VaultKey
from app.redaction import REDACTED
from app.services import settings_store

SECRET = "S3cret-value"
HOOK = f"https://discord.com/api/webhooks/1/{SECRET}"
TARGET = {
    "password": SECRET, "private_key": SECRET, "community": SECRET, "connection_string": f"postgresql://u:{SECRET}@h/d",
    "headers": {"Authorization": f"Bearer {SECRET}", "X-Empty": ""}, "username": "monitor",
    "notifications": [{"apprise_uri": f"json://{SECRET}"}, {"apprise_uri": f"slack://{SECRET}"}], "chat_id": 12345,
}
KEY = b"k" * 32


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False)
    for module in ("app.database.SessionLocal", "app.vault_cli.SessionLocal", "app.services.settings_store.SessionLocal"):
        monkeypatch.setattr(module, maker)
    monkeypatch.setattr(vault_cli, "engine", engine)
    session = maker()
    vault.load(session)
    yield session
    session.close()


def fill(db):
    db.add_all([
        Target(id="t", name="T", type="ssh", host="h", tags=[], config_json=TARGET),
        Notification(id="n", name="N", type="discord", config_json={"discordWebhookUrl": HOOK, "username": "bot"}),
        HcpTenant(id="p", name="H", host="h", username="u", password=SECRET),
        Setting(key="discord", value_json={"enabled": True, "webhook_critical": HOOK, "webhook_warning": ""}),
        Setting(key="sla", value_json={"normal": 99.9}),
    ])
    db.commit()


def dump(db) -> str:
    """Everything the database holds, as a stolen copy of it would show."""
    return "\n".join(
        str(tuple(row)) for table in Base.metadata.sorted_tables for row in db.execute(text(f'SELECT * FROM "{table.name}"')))


def test_no_secret_is_in_the_database_and_all_are_readable(db):
    fill(db)
    assert SECRET not in dump(db) and "12345" not in dump(db)
    db.expire_all()
    assert db.get(Target, "t").config_json_raw() == TARGET
    assert db.get(Target, "t").config_json["username"] == "monitor"
    assert db.get(Notification, "n").config_json_raw() == {"discordWebhookUrl": HOOK, "username": "bot"}
    assert db.get(HcpTenant, "p").password == SECRET
    assert settings_store.get_section("discord", db)["webhook_critical"] == HOOK
    assert vault.PREFIX not in json.dumps([db.get(Target, "t").to_dict(), db.get(Notification, "n").to_dict(),
                                           db.get(HcpTenant, "p").to_dict(), settings_store.get_all(db)], default=str)


def test_a_row_without_an_id_gets_one_before_the_encryption(db):
    target = Target(name="T", type="ssh", host="h", tags=[], config_json={"password": SECRET})
    db.add(target)
    db.commit()
    assert target.id and target.config_json_raw()["password"] == SECRET


def test_an_edit_keeps_what_does_not_change(db):
    fill(db)
    target = db.get(Target, "t")
    before = target.config_json["password"]
    target.config_json = {**target.config_json, "private_key": "new", "notifications": target.config_json["notifications"][1:]}
    db.commit()
    assert target.config_json["password"] == before
    raw = target.config_json_raw()
    assert (raw["private_key"], raw["password"], raw["notifications"]) == ("new", SECRET, TARGET["notifications"][1:])


def test_a_copied_or_changed_value_does_not_open(db):
    fill(db)
    db.add(Target(id="evil", name="E", type="ssh", host="mine", tags=[], config_json={"password": db.get(Target, "t").config_json["password"]}))
    db.commit()
    with pytest.raises(vault.VaultError) as error:
        db.get(Target, "evil").config_json_raw()
    assert SECRET not in str(error.value)
    stored = db.get(HcpTenant, "p").password_stored
    for broken in (stored[:-6] + "AAAAA=", "enc:1:9:AAAA", "enc:1:x", "enc:1:1:%%", "enc:1:1:"):
        with pytest.raises(vault.VaultError):
            vault.unseal(broken, "hcp_tenants/p/password")


@pytest.mark.parametrize("content", [None, b"", b"short", base64.b64encode(b"x" * 32)])
def test_snoomp_does_not_start_without_the_right_key(db, tmp_path, monkeypatch, content):
    file = tmp_path / "kek"
    if content is not None:
        file.write_bytes(content)
    monkeypatch.setenv("SNOOMP_KEK_FILE", str(file))
    with pytest.raises(vault.VaultError):
        vault.load(db)
    assert db.query(VaultKey).count() == 1


def test_missing_data_keys_are_not_replaced(db):
    fill(db)
    db.query(VaultKey).delete()
    db.commit()
    with pytest.raises(vault.VaultError, match="full database backup"):
        vault.load(db)


def run(*args):
    return vault_cli.main(list(args))


def test_existing_plain_text_is_encrypted_and_a_cut_off_run_continues(db, monkeypatch, capsys):
    fill(db)
    assert run("decrypt-all") == 0 and run("status") == 1
    db.expire_all()
    assert dump(db).count(SECRET) > 8
    assert db.get(Target, "t").config_json_raw() == TARGET          # still readable before the migration

    real, calls = vault.Vault.seal, []

    def stops(self, value, where):
        calls.append(where)
        if len(calls) > 8:
            raise KeyboardInterrupt
        return real(self, value, where)

    monkeypatch.setattr(vault.Vault, "seal", stops)
    with pytest.raises(KeyboardInterrupt):
        run("encrypt-existing")
    monkeypatch.setattr(vault.Vault, "seal", real)
    db.rollback()
    assert run("encrypt-existing") == 0 and run("encrypt-existing") == 0
    assert "All credentials are encrypted" in capsys.readouterr().out
    db.expire_all()
    assert SECRET not in dump(db) and db.get(Target, "t").config_json_raw() == TARGET


def test_change_of_both_keys(db, monkeypatch, tmp_path):
    fill(db)
    old_process = vault.current()
    assert run("rotate-key") == 0
    vault.install(old_process)                                        # still runs with the old key
    db.expire_all()
    assert db.get(HcpTenant, "p").password == SECRET                  # and learns the new one
    vault.install(old_process)
    db.get(HcpTenant, "p").password = "late"
    db.commit()
    assert run("delete-old-keys") == 0
    db.expire_all()
    assert [k.version for k in db.query(VaultKey)] == [2]
    assert db.get(HcpTenant, "p").password == "late"

    new = base64.b64encode(b"n" * 32)
    monkeypatch.setattr("sys.stdin", type("In", (), {"buffer": io.BytesIO(new)}))
    assert run("rewrap") == 0
    assert run("status") == 2                                         # the old master key opens nothing now
    (tmp_path / "kek").write_bytes(new)
    monkeypatch.setenv("SNOOMP_KEK_FILE", str(tmp_path / "kek"))
    assert run("status") == 0


def test_after_the_loss_of_the_master_key(db, monkeypatch, tmp_path):
    fill(db)
    (tmp_path / "kek").write_bytes(base64.b64encode(b"n" * 32))
    monkeypatch.setenv("SNOOMP_KEK_FILE", str(tmp_path / "kek"))
    assert run("forget-credentials") == 1 and run("status") == 2
    assert run("forget-credentials", "--yes") == 0
    db.expire_all()
    target = db.get(Target, "t")
    assert target.name == "T" and target.config_json["username"] == "monitor" and target.config_json["password"] == ""


def test_an_unreadable_credential_is_not_an_outage(db, monkeypatch):
    from worker import tasks

    monkeypatch.setattr(tasks, "SessionLocal", lambda: db)
    monkeypatch.setattr(tasks, "trigger_alerts", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "redis_client", None)
    db.add(Target(id="t", name="T", type="ssh", host="h", tags=[], config_json={"password": "enc:1:1:AAAA"}))
    db.commit()
    monkeypatch.setattr(db, "close", lambda: None)
    tasks.run_check_task("t")
    beat = db.query(Heartbeat).one()
    assert (beat.status, beat.error) == ("warning", vault.UNREADABLE)


def test_one_unreadable_webhook_does_not_reset_the_other_settings(db):
    db.add_all([Setting(key="sla", value_json={"normal": 98.0}), Setting(key="discord", value_json={"webhook_critical": "enc:1:1:AAAA", "enabled": True})])
    db.commit()
    settings = settings_store.get_all_raw(db)
    assert settings["sla"]["normal"] == 98.0 and settings["discord"]["webhook_critical"] == "" and settings["discord"]["enabled"]


# -- through the API ---------------------------------------------------------------------------
@pytest.fixture
def api(db):
    app.dependency_overrides[get_db] = lambda: db
    user = User(username="a", email="a@b.co", hashed_password="x", role="admin")
    db.add(user)
    db.commit()
    client = TestClient(app, headers={"Authorization": f"Bearer {create_access_token(token_claims(user))}"})
    yield client
    app.dependency_overrides.pop(get_db, None)


def load(api, content, mode="replace"):
    reply = api.post(f"/api/backup/import?mode={mode}", files={"file": ("b.json", io.BytesIO(json.dumps(content).encode()), "application/json")})
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_the_export_has_no_credentials_and_the_import_keeps_them(db, api):
    fill(db)
    reply = api.get("/api/backup/export")
    assert SECRET not in reply.text and vault.PREFIX not in reply.text and REDACTED in reply.json()["data"]["targets"][0]["config_json"]["password"]
    for mode in ("merge", "replace"):
        assert load(api, reply.json(), mode)["incomplete"] == []
        db.expire_all()
        assert db.get(Target, "t").config_json_raw() == TARGET and db.get(Target, "t").enabled
        assert db.get(Notification, "n").config_json_raw()["discordWebhookUrl"] == HOOK
        assert db.get(HcpTenant, "p").password == SECRET
        assert settings_store.get_section("discord", db)["webhook_critical"] == HOOK


def test_an_import_elsewhere_leaves_incomplete_items_off(db, api):
    fill(db)
    content = api.get("/api/backup/export").json()
    for model in (Target, Notification, HcpTenant, Setting):
        db.query(model).delete()
    db.commit()
    assert sorted(load(api, content)["incomplete"]) == ["H", "N", "T"]
    assert (db.get(Target, "t").enabled, db.get(Notification, "n").active, db.get(HcpTenant, "p").enabled) == (False, False, False)
    assert REDACTED not in dump(db)


def test_an_import_cannot_send_a_password_to_another_address(db, api):
    fill(db)
    content = api.get("/api/backup/export").json()
    content["data"]["targets"][0]["host"] = content["data"]["hcp_tenants"][0]["host"] = "attacker"
    assert sorted(load(api, content)["incomplete"]) == ["H", "T"]
    assert db.get(Target, "t").config_json_raw()["password"] == "" and db.get(HcpTenant, "p").password == ""


def test_an_old_export_with_plain_text_is_encrypted_on_import(db, api):
    load(api, {"data": {"targets": [{"id": "o", "name": "O", "type": "ssh", "host": "h", "config_json": {"password": SECRET}}]}})
    assert SECRET not in dump(db) and db.get(Target, "o").config_json_raw()["password"] == SECRET


def test_create_edit_and_test_a_monitor(db, api, monkeypatch):
    body = {"name": "T", "type": "ssh", "host": "h", "check_interval": 60, "enabled": False, "config_json": {"password": SECRET, "username": "m"}}
    made = api.post("/api/targets", json=body).json()
    assert made["config_json"]["password"] == REDACTED
    seen = []

    async def checker(target, _shared=None):
        seen.append(target.config_json_raw()["password"])
        return {"status": "up"}

    monkeypatch.setattr("app.routes.targets.execute_checker", checker)
    hidden = {**body, "name": "T2", "config_json": {"password": REDACTED, "username": "m"}}
    assert api.post(f"/api/targets/test?target_id={made['id']}", json=hidden).json()["status"] == "up"
    assert api.put(f"/api/targets/{made['id']}", json=hidden).status_code == 200
    db.expire_all()
    assert seen == [SECRET] and db.get(Target, made["id"]).config_json_raw()["password"] == SECRET
    assert SECRET not in dump(db)


def test_the_reset_link_is_not_in_the_database(db, api, monkeypatch):
    links = []
    monkeypatch.setenv("APP_URL", "https://snoomp.example")
    monkeypatch.setattr("app.routes.auth.send_password_reset_email", lambda _to, url: links.append(url) or True)
    assert api.post("/api/auth/forgot-password", json={"identifier": "a"}).status_code == 200
    token = links[0].rpartition("token=")[2]
    assert token not in dump(db)
    assert api.get(f"/api/auth/verify-reset-token?token={token}").json()["username"] == "a"
    stored = db.query(User).one().reset_token
    assert api.get(f"/api/auth/verify-reset-token?token={stored}").status_code == 400
