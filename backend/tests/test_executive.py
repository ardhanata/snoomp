"""Figures of the Executive summary."""
import datetime

import pytest
from fastapi import HTTPException

from app.coresystem import service
from app.models.heartbeat_hour import HeartbeatHour
from app.models.incident import Incident
from app.models.target import Target
from app.routes.dashboard import get_executive
from app.services import executive
from tests.test_history import db  # noqa: F401 — fixture

NOW = datetime.datetime(2026, 12, 25, 3, 30)   # 10:30 in Jakarta
HOUR = datetime.timedelta(hours=1)


@pytest.mark.parametrize("name,first,days,label", [
    ("30d", "2026-11-26", 30, "the last 30 days"), ("q4", "2026-10-01", 86, "quarter 4 of 2026"),
    ("q1", "2026-01-01", 90, "quarter 1 of 2026"), ("year", "2026-01-01", 52 * 7, "2026")])
def test_periods_are_days_in_jakarta(name, first, days, label):
    p = executive.period_of(name, NOW)
    assert (p.start + 7 * HOUR).isoformat() == f"{first}T00:00:00"
    assert (p.seconds * p.count / 86400, p.label) == (days, label)
    assert p.end == min(NOW, p.start + datetime.timedelta(days=days))


def test_a_quarter_that_did_not_begin_is_the_one_of_last_year():
    assert executive.period_of("q3", datetime.datetime(2027, 2, 1)).label == "quarter 3 of 2026"
    # 31 Dec 18:00 UTC is already 1 January in Jakarta.
    assert executive.period_of("q1", datetime.datetime(2026, 12, 31, 18)).label == "quarter 1 of 2027"


def test_systems_against_the_period_before(db):  # noqa: F811
    db.add_all([Target(id="a", name="A", type="ping", host="1", tags=["prod", "span"]),
                Target(id="b", name="B", type="ping", host="2", tags=["span"]),
                Target(id="n", name="N", type="ping", host="3", tags=[]),
                Target(id="off", name="O", type="ping", host="4", tags=["soa"], enabled=False)])

    def hours(target, start, count, down):
        db.add_all([HeartbeatHour(target_id=target, hour=start + HOUR * i, checks=60, down=down, warn=0, ms_sum=600, ms_count=60)
                    for i in range(count)])
    day = datetime.datetime(2026, 12, 24, 17)
    hours("a", day - 24 * HOUR, 24, 6)                          # 90%
    hours("b", day - 24 * HOUR, 24, 0)
    hours("a", day - 40 * datetime.timedelta(days=1), 5, 30)    # the 30 days before: 50%
    for began, ended in [(20, 19), (10, 5)]:
        db.add(Incident(target_id="a", from_status="up", to_status="down", started_at=day - began * HOUR, resolved_at=day - ended * HOUR))
    db.add(Incident(target_id="b", from_status="up", to_status="critical", started_at=day - HOUR, resolved_at=day))
    db.commit()

    s = executive.summary(db, "30d", NOW)
    assert (s["all"]["availability"], s["all"]["previous"]) == (95.0, 50.0)
    systems = {x["tag"]: x for x in s["systems"]}
    assert set(systems) == {"span", ""} and systems["span"]["monitors"] == ["a", "b"]
    assert systems["span"]["watched_minutes"] == 24 * 60
    assert systems["span"]["down"][-2] == 0.05 and systems[""]["availability"] is None
    assert (s["outages"]["count"], s["outages"]["mean_minutes"], sum(s["outages"]["per_slot"])) == (2, 180, 2)
    assert [(o["name"], o["system"], o["minutes"]) for o in s["outages"]["longest"]] == [("A", "span", 300), ("A", "span", 60)]


def test_unknown_period(db):  # noqa: F811
    with pytest.raises(HTTPException):
        get_executive("q5", db)


def test_core_system_status(monkeypatch):
    def card(name, **counts):
        return {"name": name, "total": 3, "down": 0, "critical": 0, "warning": 0, "unknown": 0, **counts}
    body = {"stale": False, "data": {"systems": [card("SPAN"), card("SAKTI", warning=1), card("MPN", down=1), card("GAJIWEB", total=0)]}}
    monkeypatch.setattr(service, "payload", lambda since=None: body)
    assert [s["state"] for s in service.status_now()] == ["normal", "warning", "critical", "unknown"]
    body["stale"] = True
    assert {s["state"] for s in service.status_now()} == {"unknown"}
    body["data"] = None
    assert service.status_now() == []
