"""Push monitors: status from pushed metrics, alerts, and hosts that go silent."""
import asyncio
import datetime
import json
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import worker.tasks as tasks
from app.database import Base
from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.metrics import SystemMetrics
from app.models.target import Target
from app.routes import dashboard
from app.routes.dashboard import receive_push_heartbeat
from app.services import push

_PUSH_TOKEN = "test-push-token-12345"


class _FakeRequest:
    def __init__(self, payload=None, token=_PUSH_TOKEN, method=None, headers=None):
        self._body = json.dumps(payload).encode("utf-8") if payload else b""
        self.method = method or ("POST" if payload is not None else "GET")
        req_headers = {}
        if token is not None:
            req_headers["x-push-token"] = token
        if headers:
            req_headers.update({k.lower(): v for k, v in headers.items()})
        self.headers = req_headers
        self.query_params = {}

    async def stream(self):
        if self._body:
            yield self._body


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    dashboard._push_hits.clear()
    with patch("app.routes.dashboard.publish_update"), \
            patch.object(tasks.send_transition_alert_task, "delay") as session.alert, \
            patch.object(tasks, "redis_client", None):
        yield session
    session.close()


def _target(db, age_seconds=0, **config):
    old = datetime.datetime.utcnow() - datetime.timedelta(seconds=age_seconds)
    cfg = {"push_token": _PUSH_TOKEN, **config}
    target = Target(name="cron", type="push", host="h", check_interval=60, enabled=True, tags=[],
                    config_json=cfg, created_at=old, updated_at=old)
    db.add(target)
    db.commit()
    return target


def _push(db, target, **payload):
    req = _FakeRequest(payload=payload or None, token=_PUSH_TOKEN)
    return asyncio.run(receive_push_heartbeat(target.id, req, db))


def _latest(db, target):
    return db.query(Heartbeat).filter_by(target_id=target.id).order_by(Heartbeat.checked_at.desc(), Heartbeat.id.desc()).first()


def _check(db, target):
    """The worker's scheduled check, on the test database."""
    with patch.object(tasks, "SessionLocal", return_value=db), patch.object(db, "close"), \
            patch.object(tasks, "trigger_alerts") as alerts:
        tasks.run_check_task(target.id)
    return alerts


def test_full_metrics_store_a_plain_status(db):
    target = _target(db)
    _push(db, target, cpu_percent=12.5, mem_percent=45.0, disk_percent=30.0, uptime="5 days")
    assert _latest(db, target).status == "up"
    assert db.query(Incident).count() == 0
    db.alert.assert_not_called()


def test_critical_then_recovery_opens_and_closes_an_incident_with_alerts(db):
    target = _target(db)
    _push(db, target, cpu_percent=99, mem_percent=99, disk_percent=99)
    beat = _latest(db, target)
    assert beat.status == "critical" and "CPU 99.0%" in beat.error
    incident = db.query(Incident).one()
    assert (incident.to_status, incident.resolved_at) == ("critical", None)
    assert db.alert.call_args[0][1:3] == ("up", "critical")

    _push(db, target, cpu_percent=5, mem_percent=5, disk_percent=5)
    db.refresh(incident)
    assert _latest(db, target).status == "up" and incident.resolved_at is not None
    assert db.alert.call_args[0][1:3] == ("critical", "up")
    assert db.alert.call_count == 2


def test_monitor_thresholds_apply(db):
    target = _target(db, thresholds={"cpu_warn": 10, "cpu_crit": 20})
    _push(db, target, cpu=15)
    assert _latest(db, target).status == "warning"


@pytest.mark.parametrize("name", ["cpu", "cpu_percent"])
def test_zero_is_a_reading(db, name):
    target = _target(db)
    _push(db, target, **{name: 0})
    assert db.query(SystemMetrics).one().cpu_percent == 0


@pytest.mark.parametrize("value", ["abc", "nan", [1]])
def test_non_numeric_metric_is_rejected(db, value):
    target = _target(db)
    with pytest.raises(HTTPException) as err:
        _push(db, target, cpu_percent=value)
    assert err.value.status_code == 400
    assert db.query(Heartbeat).count() == 0


def test_silent_host_goes_down_and_recovers(db):
    target = _target(db, age_seconds=600)
    alerts = _check(db, target)
    beat = _latest(db, target)
    assert beat.status == "down" and "No push received" in beat.error
    assert alerts.call_args[0][1:3] == ("up", "down")

    # Still silent: recorded again, but not alerted again.
    assert not _check(db, target).called

    _push(db, target)
    assert _latest(db, target).status == "up"
    assert db.alert.call_args[0][1:3] == ("down", "up")


def test_worker_leaves_a_reporting_host_alone(db):
    target = _target(db, age_seconds=600)
    _push(db, target, cpu_percent=99, mem_percent=1, disk_percent=1)
    assert not _check(db, target).called
    assert db.query(Heartbeat).count() == 1 and _latest(db, target).status == "critical"


def _assert_utc_now(value):
    sent = datetime.datetime.fromisoformat(value)
    assert sent.utcoffset() == datetime.timedelta(0)
    assert abs(datetime.datetime.now(datetime.timezone.utc) - sent) < datetime.timedelta(minutes=1)


def test_live_updates_carry_the_time_zone(db):
    """Without it, browsers in Jakarta drew the newest point seven hours in the past."""
    with patch("app.routes.dashboard.publish_update") as publish:
        _push(db, _target(db))
    _assert_utc_now(publish.call_args[0][0]["checked_at"])

    silent = _target(db, age_seconds=600)
    with patch.object(tasks, "SessionLocal", return_value=db), patch.object(db, "close"), \
            patch.object(tasks, "trigger_alerts"), patch.object(tasks, "redis_client") as redis:
        tasks.run_check_task(silent.id)
    _assert_utc_now(json.loads(redis.publish.call_args[0][1])["checked_at"])


def test_grace_period():
    assert push.grace_seconds(10) == 120
    assert push.grace_seconds(300) == 600


def test_alert_task_uses_the_normal_alert_path(db):
    target = _target(db)
    with patch.object(tasks, "SessionLocal", return_value=db), patch.object(tasks, "trigger_alerts") as alerts:
        tasks.send_transition_alert_task(target.id, "up", "critical", "CPU", None)
    assert alerts.call_args[0][1:3] == ("up", "critical")
