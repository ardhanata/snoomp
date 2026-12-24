"""Certificates that expire soon, the daily database backup, and the end of problems nobody closed."""
import datetime
import os

import pytest

import app.services.watchdog as watchdog
from app.models.certificate import CertificateWarning
from app.models.hcp import HcpTenant
from app.models.incident import Incident
from app.models.metrics import SystemMetrics
from app.models.target import Target
from app.services import backups, certificates, incidents
from app.services.links import base_url
from tests.test_incidents import START, run
from tests.test_push_monitors import db  # noqa: F401 — fixture

NOW = datetime.datetime(2026, 12, 25, 1, 0)


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(certificates, "send", lambda db, status, title, body, **_: messages.append((title, body)) or 1)
    return messages


def read(db, days, target_id="t", enabled=True, age_hours=0):  # noqa: F811
    db.merge(Target(id=target_id, name=target_id.upper(), type="http", host="h", tags=[], enabled=enabled))
    db.add(SystemMetrics(
        target_id=target_id, checked_at=NOW - datetime.timedelta(hours=age_hours),
        details_json={"ssl_expiry_days": days} if days is not None else {}))
    db.commit()


def test_each_limit_is_announced_once(db, sent):  # noqa: F811
    result = []
    for days in (31, 30, 29, 8, 7, 1, 90, 30):
        db.query(SystemMetrics).delete()
        read(db, days)
        result.append(certificates.check(db, NOW))
    assert result == [0, 1, 0, 0, 1, 0, 0, 1]      # renewed at 90, so the limits start again


def test_one_message_names_all_the_soonest_first(db, sent):  # noqa: F811
    for name, days in (("a", 20), ("b", 1), ("c", 200), ("d", None)):
        read(db, days, name)
    read(db, 3, "paused", enabled=False)
    read(db, 3, "old", age_hours=48)
    certificates.check(db, NOW)
    (title, body), = sent
    assert title.endswith("2 certificates expire soon")
    assert [line.split(" left")[0] for line in body.splitlines()] == ["B: 1 day", "A: 20 days"]


def test_a_warning_that_reached_nobody_is_sent_again(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(certificates, "send", lambda *a, **k: 0)
    read(db, 5)
    certificates.check(db, NOW)
    assert db.query(CertificateWarning).count() == 0


def make(folder, age_hours, now):
    file = folder / f"snoomp-{age_hours}.dump"
    file.write_bytes(b"12345")
    moment = (now - datetime.timedelta(hours=age_hours)).replace(tzinfo=datetime.timezone.utc).timestamp()
    os.utime(file, (moment, moment))


def test_backup_state(tmp_path, monkeypatch):
    monkeypatch.setenv("SNOOMP_BACKUP_DIR", str(tmp_path / "none"))
    assert backups.status(NOW)["available"] is False
    monkeypatch.setenv("SNOOMP_BACKUP_DIR", str(tmp_path))
    assert backups.status(NOW)["ok"] is False
    make(tmp_path, 30, NOW)
    assert backups.status(NOW)["ok"] is False
    make(tmp_path, 5, NOW)
    found = backups.status(NOW)
    assert found["ok"] and found["count"] == 2 and found["size"] == 5 and found["last_at"] == "2026-12-24T20:00:00Z"
    (tmp_path / "last-error.txt").write_text("Not enough disk space\n")
    assert backups.status(NOW)["ok"] is False and backups.status(NOW)["error"] == "Not enough disk space"


@pytest.mark.parametrize("age,messages", [(5, 0), (30, 1)])
def test_a_missing_backup_is_announced(db, tmp_path, monkeypatch, age, messages):  # noqa: F811
    monkeypatch.setenv("SNOOMP_BACKUP_DIR", str(tmp_path))
    make(tmp_path, age, datetime.datetime.utcnow())
    calls = []
    monkeypatch.setattr(watchdog, "send", lambda *a, **k: calls.append(a))
    backups.check_job()
    assert len(calls) == messages


def test_a_worse_problem_ends_the_one_before(db):  # noqa: F811
    run(db, ["up", "warning", "down", "down", "up"], 0)
    minute = lambda n: START + datetime.timedelta(minutes=n)  # noqa: E731
    warning, down, up = db.query(Incident).order_by(Incident.id)
    assert (warning.started_at, warning.resolved_at) == (minute(2), minute(3))
    assert down.started_at == minute(3) and down.resolved_at is not None and up.to_status == "up"


@pytest.mark.parametrize("after,expected", [("up", None), ("down", ("up", None))])
def test_a_paused_monitor_starts_again(db, after, expected):  # noqa: F811
    run(db, ["up", "down"], 0)
    incidents.end_open(db, "t")
    db.commit()
    from app.models.heartbeat import Heartbeat
    db.add(Heartbeat(target_id="t", status=after))
    db.flush()
    assert incidents.record_transition(db, db.get(Target, "t"), after, 0) == expected


@pytest.mark.parametrize("env,expected", [
    ("https://snoomp.example/", "https://snoomp.example"), ("http://localhost:8008", None), ("", None)])
def test_address_from_the_environment(db, monkeypatch, env, expected):  # noqa: F811
    monkeypatch.setenv("APP_URL", env)
    assert base_url() == expected
