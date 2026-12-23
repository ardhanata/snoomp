"""Snoomp must say so when it stops checking."""
import datetime
from unittest.mock import patch

import pytest
from fastapi import Response
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.heartbeat import Heartbeat
from app.models.notification import Notification
from app.models.target import Target
from app.routes.dashboard import get_stats
from app.routes.system import health
from app.services import watchdog

NOW = datetime.datetime(2026, 12, 23, 12, 0)


def _ago(**kwargs):
    return NOW - datetime.timedelta(**kwargs)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(watchdog, "_started_at", _ago(days=40))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    session.add(Target(id="a", name="A", type="ssh", host="h", check_interval=60, enabled=True, tags=[]))
    session.add(Notification(name="ops", type="webhook", config_json={"webhookURL": "http://x"}, is_default=True, active=True))
    session.commit()
    yield session
    session.close()


def _beat(db, when, target="a"):
    db.add(Heartbeat(target_id=target, status="up", checked_at=when))
    db.commit()


@pytest.fixture
def sent():
    with patch("app.services.notification_service.dispatch_notification", return_value=True) as send, \
            patch("app.notifications.discord.alerts_enabled", return_value=False):
        yield send


def test_running_while_checks_arrive(db):
    _beat(db, _ago(minutes=4))
    assert watchdog.status(db, NOW).running
    assert not watchdog.status(db, NOW + datetime.timedelta(minutes=2)).running


def test_push_heartbeats_do_not_hide_a_dead_worker(db):
    db.add(Target(id="p", name="P", type="push", host="h", check_interval=60, enabled=True, tags=[]))
    _beat(db, _ago(hours=1))
    _beat(db, _ago(seconds=5), target="p")
    assert not watchdog.status(db, NOW).running


def test_slow_monitors_get_three_rounds(db):
    db.query(Target).update({"check_interval": 3600})
    _beat(db, _ago(hours=2))
    assert watchdog.status(db, NOW).running
    assert not watchdog.status(db, NOW + datetime.timedelta(hours=2)).running


def test_nothing_to_check_is_fine(db):
    db.query(Target).update({"enabled": False})
    db.commit()
    assert watchdog.status(db, NOW).running


def test_first_checks_after_a_start_get_time(db, monkeypatch):
    _beat(db, _ago(days=33))
    monkeypatch.setattr(watchdog, "_started_at", _ago(minutes=3))
    assert watchdog.status(db, NOW).running
    assert not watchdog.status(db, NOW + datetime.timedelta(minutes=3)).running


def test_one_alert_a_reminder_and_a_recovery(db, sent):
    dog = watchdog.Watchdog()
    _beat(db, _ago(minutes=1))
    dog.tick(db, NOW)
    sent.assert_not_called()

    dog.tick(db, NOW + datetime.timedelta(minutes=10))
    dog.tick(db, NOW + datetime.timedelta(minutes=11))
    assert sent.call_count == 1
    assert sent.call_args.kwargs["status"] == "down" and "23 Dec 2026, 18:59 WIB" in sent.call_args[0][3]

    dog.tick(db, NOW + datetime.timedelta(hours=13))
    assert sent.call_count == 2

    later = NOW + datetime.timedelta(hours=14)
    _beat(db, later)
    dog.tick(db, later)
    dog.tick(db, later)
    assert sent.call_count == 3 and sent.call_args.kwargs["status"] == "up"


def test_undelivered_alert_is_tried_again(db, sent):
    sent.side_effect = RuntimeError("no route")
    dog = watchdog.Watchdog()
    dog.tick(db, NOW)
    dog.tick(db, NOW)
    assert sent.call_count == 2


def test_health_and_dashboard_report_it(db):
    _beat(db, _ago(days=33))
    response = Response()
    assert health(response, db) == {"status": "checks stopped"} and response.status_code == 503
    monitoring = get_stats(db)["monitoring"]
    assert monitoring["running"] is False and monitoring["last_check"].endswith("Z")

    _beat(db, datetime.datetime.utcnow())
    response = Response()
    assert health(response, db) == {"status": "ok"} and response.status_code == 200
