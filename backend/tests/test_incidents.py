"""An alert goes out after enough failed checks in a row, not at the first one."""
import datetime

import pytest

import worker.tasks as tasks
from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.maintenance import Maintenance, MaintenanceTarget
from app.models.target import Target
from app.services import incidents
from tests.test_push_monitors import _check, _latest, _push, _target, db  # noqa: F401 — fixture

START = datetime.datetime(2026, 12, 24, 12, 0)


def run(db, statuses, retries):  # noqa: F811
    """Alerts as (check number, previous, new), with one check per minute."""
    target = Target(id="t", name="t", type="ping", host="h", tags=[])
    db.add(target)
    alerts = []
    for number, status in enumerate(statuses, start=1):
        db.add(Heartbeat(target_id="t", status=status, checked_at=START + datetime.timedelta(minutes=number)))
        db.flush()
        change = incidents.record_transition(db, target, status, retries)
        db.commit()
        if change:
            alerts.append((number, change.previous, status))
    return alerts


D, W, C, U = "down", "warning", "critical", "up"


@pytest.mark.parametrize("statuses,retries,expected", [
    ([U, D, D, U], 0, [(2, U, D), (4, D, U)]),
    ([U, D, U, D, U], 2, []),
    ([U, D, D, D, D, U], 2, [(4, U, D), (6, D, U)]),
    ([D, D, D], 2, [(3, U, D)]),
    ([U, W, W, D, D, U], 1, [(3, U, W), (5, W, D), (6, D, U)]),
    ([U, W, W, W, D, W], 1, [(3, U, W)]),             # one bad check inside a warning
    ([U, D, W, W], 1, [(3, U, W)]),                   # both were at least a warning
    ([U, D, D, W, U], 1, [(3, U, D), (4, D, W), (5, W, U)]),
])
def test_alerts(db, statuses, retries, expected):  # noqa: F811
    assert run(db, statuses, retries) == expected


def test_the_incident_begins_with_the_first_failed_check(db):  # noqa: F811
    run(db, [U, D, D, D], 2)
    assert db.query(Incident).one().started_at == START + datetime.timedelta(minutes=2)


@pytest.mark.parametrize("own,general,expected", [
    (None, 2, 2), (0, 2, 0), ("3", 0, 3), (200, 0, 99), (-1, 0, 0), ("x", 2, 2), ("", 1, 1), (None, None, 0)])
def test_own_number_goes_before_the_general_one(own, general, expected):
    config = {} if own is None else {"retries": own}
    assert incidents.retries_of(Target(id="t", config_json=config), {"retries": general}) == expected


def test_push_and_worker_use_it(db):  # noqa: F811
    target = _target(db, retries=1)
    _push(db, target, cpu=99)
    assert _latest(db, target).status == "critical" and not db.alert.called
    _push(db, target, cpu=99)
    assert db.alert.call_args[0][1:3] == ("up", "critical")

    silent = _target(db, age_seconds=600, retries=1)
    assert not _check(db, silent).called
    assert _check(db, silent).call_args[0][1:3] == ("up", "down")
    assert tasks.incidents is incidents


def fail_after(db, gap, **window):  # noqa: F811
    """Two failures, `gap` without checks, then one more. Returns the target and the time of the last one."""
    now = datetime.datetime.utcnow()
    target = Target(id="t", name="t", type="ping", host="h", tags=[], check_interval=60)
    db.add(target)
    if window:
        m = Maintenance(reason="Patch", starts_at=now - window["start"], ends_at=now - window["end"], created_by="x")
        db.add(m)
        db.flush()
        db.add(MaintenanceTarget(maintenance_id=m.id, target_id="t"))
    for age in (gap + datetime.timedelta(minutes=1), gap, datetime.timedelta(0)):
        db.add(Heartbeat(target_id="t", status=D, checked_at=now - age))
    db.commit()
    return target, now


def test_a_failure_before_a_pause_does_not_confirm_one_after_it(db):  # noqa: F811
    target, _ = fail_after(db, datetime.timedelta(days=3))
    assert incidents.record_transition(db, target, D, 2) is None
    assert db.query(Incident).count() == 0


def test_a_short_maintenance_starts_the_count_again(db):  # noqa: F811
    minutes = lambda n: datetime.timedelta(minutes=n)  # noqa: E731
    target, now = fail_after(db, minutes(10), start=minutes(9), end=minutes(1))
    assert incidents.record_transition(db, target, D, 1) is None
    db.add(Heartbeat(target_id="t", status=D, checked_at=now + minutes(1)))
    db.commit()
    assert incidents.record_transition(db, target, D, 1)
    db.commit()
    assert db.query(Incident).one().started_at == now


def test_slow_monitors_still_count(db):  # noqa: F811
    target = Target(id="t", name="t", type="ping", host="h", tags=[], check_interval=3600)
    db.add(target)
    now = datetime.datetime.utcnow()
    db.add_all(Heartbeat(target_id="t", status=D, checked_at=now - datetime.timedelta(hours=h)) for h in (2, 1, 0))
    db.commit()
    assert incidents.record_transition(db, target, D, 2)


def test_short_five_minute_pause_does_not_bridge_pre_pause_failures(db):  # noqa: F811
    minutes = lambda n: datetime.timedelta(minutes=n)  # noqa: E731
    now = datetime.datetime.utcnow()
    target = Target(id="t", name="t", type="ping", host="h", tags=[], check_interval=60)
    db.add(target)
    db.add(Incident(target_id="t", from_status="up", to_status=D, started_at=now - minutes(7), resolved_at=now - minutes(5)))
    db.add_all([
        Heartbeat(target_id="t", status=D, checked_at=now - minutes(6)),
        Heartbeat(target_id="t", status=D, checked_at=now - minutes(5.5)),
        Heartbeat(target_id="t", status=D, checked_at=now),
    ])
    db.commit()
    assert incidents.record_transition(db, target, D, 1) is None
    db.add(Heartbeat(target_id="t", status=D, checked_at=now + minutes(1)))
    db.commit()
    assert incidents.record_transition(db, target, D, 1)
    db.commit()
    assert db.query(Incident).order_by(Incident.id.desc()).first().started_at == now
