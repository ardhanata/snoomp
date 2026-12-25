"""What Snoomp says about the cause of a problem, from its own checks."""
import datetime

import pytest

from app.models.heartbeat import Heartbeat
from app.models.incident import CAUSES, Incident
from app.models.metrics import SystemMetrics
from app.models.target import Target
from app.services import findings, thresholds
from tests.test_vault import db  # noqa: F401 — fixture

NOW = datetime.datetime(2026, 12, 25, 3)
SILENT = "Connection timeout after 5 seconds"


def monitor(db, name, host=None, tags=(), type="ping", error=None, minutes=0, **more):  # noqa: F811
    """With an error, the monitor is down from `minutes` after NOW."""
    db.add(Target(id=name, name=name, type=type, host=host or name, tags=list(tags), config_json={}, created_at=NOW - datetime.timedelta(days=9), **more))
    if error:
        at = NOW + datetime.timedelta(minutes=minutes)
        db.add_all([Heartbeat(target_id=name, status="down", error=error, checked_at=at),
                    Incident(target_id=name, from_status="up", to_status="down", started_at=at)])
    db.commit()


def find(db, name="a", status="down"):  # noqa: F811
    return findings.explain(db, [{"target_id": name, "status": status, "started_at": NOW, "ended_at": None}])[0]


@pytest.mark.parametrize("error,cause,text", [
    ("[Errno 111] Connect call failed ('10.0.0.1', 22)", "Application", "on port 22: the service does not run"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired (_ssl.c:1006)", "Application", "has expired"),
    ("Unaccepted status code: 503", "Application", "application behind it did not (HTTP 503)"),
    ("Unaccepted status code: 500", "Application", "HTTP 500"),
    ("[Errno -2] Name or service not known", "Network", "(DNS)"),
    ("SSH Auth Failed: Permission denied for user x on host y", "Change or release", "refused the sign-in"),
    ("MongoDB Connection Failed: Authentication failed.", "Change or release", "refused the sign-in"),
    ("[Errno 113] No route to host", "Network", "no network path"),
    ('Database Connection Failed: FATAL: sorry, too many clients already', "Database", "no free connections"),
    ("Something else entirely", None, "The check failed: Something else entirely"),
])
def test_errors_in_plain_words(db, error, cause, text):  # noqa: F811
    monitor(db, "a", type="ssh", port=22, error=error)
    found = find(db)
    assert found["cause"] == cause and text in found["text"]
    assert cause is None or cause in CAUSES


def test_the_service_or_the_server(db):  # noqa: F811
    monitor(db, "a", host="10.1", type="tcp", error=SILENT)
    monitor(db, "ping", host="10.1")
    assert find(db) == {"cause": "Application", "text": "The server did not answer. The server was on, because ping still answered."}
    db.add(Incident(target_id="ping", from_status="up", to_status="down", started_at=NOW + datetime.timedelta(minutes=1)))
    db.commit()
    assert find(db) == {"cause": "Server", "text": "The server did not answer. All checks of this server failed."}


def test_many_at_once_share_a_cause(db):  # noqa: F811
    for n in range(8):
        monitor(db, f"m{n}", error=SILENT, minutes=n % 3)
    monitor(db, "ok")
    assert find(db, "m0") == {
        "cause": "Network", "text": "The server did not answer. 8 of 9 monitors failed at the same time."}


def test_one_system_or_one_site(db):  # noqa: F811
    for n in range(3):
        monitor(db, f"s{n}", tags=["span", "prod"], error=SILENT)
    for n in range(20):
        monitor(db, f"ok{n}")
    assert "All 3 monitors of span failed at the same time." in find(db, "s0")["text"]
    for n, system in enumerate(("x", "y", "z")):
        monitor(db, f"d{n}", tags=[system, "drc"], error=SILENT)
    db.query(Incident).filter(Incident.target_id.like("s%")).delete(synchronize_session=False)
    db.commit()
    assert "2 other monitors failed at the same time, all at DRC." in find(db, "d0")["text"]


def test_slow_and_silent_monitors_of_many_systems_share_a_cause(db):  # noqa: F811
    slow = "Threshold exceeded: Latency 2400.0ms ≥ 2000ms"
    for n in range(4):
        monitor(db, f"silent{n}", tags=["soa", "prod"], error=SILENT)
        monitor(db, f"slow{n}", tags=["mis", "dev"], type="http")
        db.add_all([Heartbeat(target_id=f"slow{n}", status="critical", error=slow, checked_at=NOW),
                    Incident(target_id=f"slow{n}", from_status="up", to_status="critical", started_at=NOW)])
    for n in range(30):
        monitor(db, f"ok{n}")
    text = "7 other monitors in 2 systems had a problem at the same time"
    for name, status in (("slow0", "critical"), ("silent0", "down")):
        found = find(db, name, status)
        assert found["cause"] == "Network" and text in found["text"], found


def test_one_slow_monitor_shows_its_slowest_step(db):  # noqa: F811
    details = {"timing": {"bottleneck": "Server", "bottleneck_pct": 97.6}}
    status, error = thresholds.evaluate("up", 1200, details, {"latency_warn": 1000}, "http")
    monitor(db, "a", type="http")
    db.add(Heartbeat(target_id="a", status=status, checked_at=NOW, error=error))
    db.commit()
    assert find(db, status="warning") == {"cause": "Application", "text": (
        "Above the limit: Latency 1200.0ms ≥ 1000ms. The slowest step was Server (98% of the time).")}
    old = "Threshold exceeded: Latency 1200.0ms ≥ 1000ms, Phase Root Cause: PowerShell CIM Query (connect: 5ms, exec: 1190ms)"
    assert findings.read_error(old, db.get(Target, "a")).cause == "Server"


def test_an_outage_at_another_time_is_not_evidence(db):  # noqa: F811
    monitor(db, "a", error=SILENT)
    monitor(db, "b", error=SILENT, minutes=30)
    monitor(db, "c")
    assert find(db) == {"cause": None, "text": "The server did not answer."}


def test_only_one_monitor(db):  # noqa: F811
    monitor(db, "a", error=SILENT)
    for n in range(4):
        monitor(db, f"ok{n}")
    assert find(db)["cause"] == "Server" and "Only this monitor failed" in find(db)["text"]


def test_the_load_before(db):  # noqa: F811
    monitor(db, "a", type="ssh", error=SILENT)
    db.add(SystemMetrics(target_id="a", mem_percent=98.6, cpu_percent=20, disk_percent=50,
                         checked_at=(NOW - datetime.timedelta(minutes=2)).replace(tzinfo=datetime.timezone.utc)))
    db.commit()
    assert find(db) == {"cause": "Server", "text": "The server did not answer. Memory was at 99% just before."}


def test_a_limit_is_named(db):  # noqa: F811
    monitor(db, "a", type="ssh")
    db.add(Heartbeat(target_id="a", status="critical", error="Threshold exceeded: Disk 96.0% ≥ 95%", checked_at=NOW))
    db.commit()
    assert find(db, status="critical") == {"cause": "Storage", "text": "Above the limit: Disk 96.0% ≥ 95%."}


def test_without_evidence_it_says_so(db):  # noqa: F811
    monitor(db, "a")
    assert find(db) == {"cause": None, "text": "The error of this check is not stored."}
    assert find(db, "deleted") is None
