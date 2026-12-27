"""Availability per time slot: the figures behind the Cockpit and the public status pages."""
import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.status_page  # noqa: F401 — registers its table
from app.database import Base
from app.models.heartbeat import Heartbeat
from app.models.heartbeat_hour import HeartbeatHour
from app.models.incident import Incident
from app.models.metrics import SystemMetrics
from app.models.status_page import StatusPage
from app.models.target import Target
from app.routes import status_pages
from app.routes.dashboard import get_fleet
from app.services import history

NOW = datetime.datetime(2026, 12, 24, 13, 20)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    status_pages._public_cache.clear()
    history._cache.clear()
    yield session
    session.close()


def beat(target, at, status="up", ms=10.0):
    return Heartbeat(target_id=target, status=status, response_time_ms=ms, checked_at=at)


def test_hours_are_counted_once_and_the_open_hour_again(db):
    start = NOW - datetime.timedelta(days=2, hours=3)
    db.add_all([beat("a", start), beat("a", start, "down", 0), beat("a", start, "critical", 30),
                beat("b", NOW - datetime.timedelta(minutes=10))])
    db.commit()
    assert history.update_hours(db, NOW) == 2
    first = db.query(HeartbeatHour).filter_by(target_id="a").one()
    assert (first.checks, first.down, first.warn, first.ms_sum, first.ms_count) == (3, 1, 1, 40.0, 2)
    assert first.hour == start.replace(minute=0)

    db.add(beat("b", NOW, "down", 0))
    db.commit()
    history.update_hours(db, NOW)
    history.update_hours(db, NOW)
    db.expire_all()
    assert [(h.checks, h.down) for h in db.query(HeartbeatHour).filter_by(target_id="b")] == [(2, 1)]
    assert db.query(HeartbeatHour).count() == 2


def test_hours_outlive_their_heartbeats_but_not_forever(db):
    db.add_all([beat("a", NOW), beat("a", NOW - datetime.timedelta(days=100))])
    db.add(HeartbeatHour(target_id="a", hour=NOW - datetime.timedelta(days=401), checks=1, down=0, warn=0, ms_sum=0, ms_count=0))
    db.commit()
    history.update_hours(db, NOW - datetime.timedelta(days=402))
    db.query(HeartbeatHour).filter(HeartbeatHour.hour < NOW - datetime.timedelta(days=400)).delete()
    history.update_hours(db, NOW)
    db.query(Heartbeat).delete()
    db.commit()
    history.update_hours(db, NOW)
    assert db.query(HeartbeatHour).count() == 1   # the day-100 row stays


@pytest.mark.parametrize("hours,seconds,count", [(24, 1800, 48), (168, 10800, 56), (720, 86400, 30)])
def test_slots_start_at_round_local_times(hours, seconds, count):
    start, size, number = history.period_start(hours, NOW)
    assert (size, number) == (seconds, count)
    last = start + datetime.timedelta(seconds=size * (number - 1))
    assert last <= NOW < last + datetime.timedelta(seconds=size)
    local = start + history.WIB
    assert (local.hour * 3600 + local.minute * 60) % min(size, 86400) == 0


@pytest.mark.parametrize("from_heartbeats", [True, False])
def test_both_sources_give_the_same_slots(db, from_heartbeats):
    start = NOW.replace(hour=0, minute=0)
    db.add_all([beat("a", start, "down", 0), beat("a", start + datetime.timedelta(minutes=59)),
                beat("a", start + datetime.timedelta(hours=3, minutes=1), "warning", 20),
                beat("b", start - datetime.timedelta(minutes=1)), beat("b", start + datetime.timedelta(hours=6))])
    db.commit()
    history.update_hours(db, NOW)
    found = history.buckets(db, start, 3 * 3600, 2, from_heartbeats=from_heartbeats)
    assert found == {"a": {"down": [0.5, 0.0], "warn": [0.0, 1.0], "ms": [10.0, 20.0],
                             "planned": [False, False], "checks": 3, "failed": 1}}
    assert history.buckets(db, start, 3 * 3600, 2, ["b"], from_heartbeats) == {}


def test_problems_end_when_the_next_one_begins(db):
    def incident(target, status, hours_ago, resolved=None):
        db.add(Incident(target_id=target, from_status="x", to_status=status,
                        started_at=NOW - datetime.timedelta(hours=hours_ago),
                        resolved_at=None if resolved is None else NOW - datetime.timedelta(hours=resolved)))
    incident("a", "warning", 5)          # became down, and was never closed itself
    incident("a", "down", 4, resolved=3)
    incident("a", "up", 3, resolved=3)
    incident("b", "down", 90)            # older than the period, still open
    incident("c", "warning", 95)         # older than the period and over
    incident("c", "down", 94, resolved=93)
    db.commit()
    found = history.problems(db, NOW - datetime.timedelta(hours=24))
    hour = lambda n: (NOW - datetime.timedelta(hours=n)).isoformat() + "Z"  # noqa: E731
    assert [(p["target_id"], p["status"], p["started_at"], p["ended_at"]) for p in found] == [
        ("a", "down", hour(4), hour(3)), ("a", "warning", hour(5), hour(4)), ("b", "down", hour(90), None)]


def test_fleet_has_resources_of_hosts_only(db):
    now = datetime.datetime.now(datetime.timezone.utc)
    db.add_all([Target(id="host", name="h", type="ssh", host="x", tags=[], config_json={"thresholds": {"disk_warn": 70}}),
                Target(id="old", name="o", type="snmp", host="x", tags=[]),
                Target(id="base", name="d", type="db", host="x", tags=[]),
                SystemMetrics(target_id="host", disk_percent=81.26, checked_at=now),
                SystemMetrics(target_id="old", disk_percent=50, checked_at=now - datetime.timedelta(hours=2)),
                SystemMetrics(target_id="base", disk_percent=100, checked_at=now),
                beat("host", datetime.datetime.utcnow())])
    db.commit()
    fleet = get_fleet(24, db)
    assert list(fleet["resources"]) == ["host"]
    assert fleet["resources"]["host"].keys() == {"disk"}
    assert (fleet["resources"]["host"]["disk"]["value"], fleet["resources"]["host"]["disk"]["warn"]) == (81.3, 70)
    assert fleet["monitors"]["host"]["down"][-1] == 0.0
    with pytest.raises(Exception, match="hours must be"):
        get_fleet(5, db)


def test_public_page_shows_outages_but_no_internal_details(db):
    now = datetime.datetime.utcnow()
    db.add_all([Target(id="a", name="A", type="ssh", host="10.9.9.9", tags=[]),
                Target(id="p", name="P", type="ping", host="10.9.9.8", tags=[], enabled=False),
                Target(id="z", name="Z", type="ping", host="10.9.9.7", tags=[]),
                Heartbeat(target_id="a", status="down", checked_at=now, error="login of oracle@10.9.9.9 failed"),
                beat("p", now, "down"), beat("z", now, "down"),
                Incident(target_id="a", from_status="up", to_status="down", started_at=now),
                Incident(target_id="a", from_status="up", to_status="warning", started_at=now - datetime.timedelta(hours=1)),
                Incident(target_id="z", from_status="up", to_status="down", started_at=now),
                StatusPage(name="Page", slug="page", monitor_ids=["a", "p"], is_public=True),
                StatusPage(name="Hidden", slug="hidden", monitor_ids=["z"], is_public=False)])
    db.commit()
    history.update_hours(db)
    page = status_pages.get_public_status_page("page", db)
    aliases = {m["name"]: m["id"] for m in page["monitors"]}
    assert [m["status"] for m in page["monitors"]] == ["down", "paused"]
    assert page["history"]["days"][aliases["A"]]["down"][-1] == 1.0 and page["history"]["days"][aliases["A"]]["uptime"] == 0.0
    assert [o["target_id"] for o in page["history"]["outages"]] == [aliases["A"]]
    assert "a" not in page["history"]["days"]
    assert "10.9.9" not in str(page) and "oracle" not in str(page)

    pages = status_pages.list_public_status_pages(db)["pages"]
    assert pages == [{"name": "Page", "slug": "page", "description": None, "services": 1, "down": 1, "degraded": 0}]


def test_clear_cache_during_load_prevents_stale_write_and_prunes_locks():
    history._cache.clear()
    history._locks.clear()

    def load_stale():
        history.clear_cache()
        return "stale"

    assert history.cached("k1", 60, load_stale) == "stale"
    assert "k1" not in history._cache
    assert "k1" not in history._locks

    assert history.cached("k2", 0.0, lambda: "v") == "v"
    assert history.cached("k3", 60, lambda: "fresh") == "fresh"
    assert "k2" not in history._locks
    history.clear_cache()
    history._locks.clear()


def test_maintenance_changed_runs_even_if_recount_fails(db, monkeypatch):
    import types
    from app.models.maintenance import Maintenance
    from app.routes import maintenance as maint_route

    target = Target(id="t1", name="T1", type="ping", host="h", tags=[])
    db.add(target)
    db.commit()
    calls = []
    monkeypatch.setattr(maint_route.history, "recount", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(maint_route, "_changed", lambda: calls.append("changed"))
    now = datetime.datetime.utcnow()
    body = maint_route.MaintenanceIn(
        reason="Late patch",
        starts_at=now - datetime.timedelta(hours=1),
        ends_at=now + datetime.timedelta(hours=1),
        target_ids=["t1"],
        late_reason="Emergency fix",
    )
    admin = types.SimpleNamespace(username="admin", role="admin")
    result = maint_route.create_maintenance(body, db=db, user=admin)
    assert result["late"] is True
    assert calls == ["changed"]
    assert db.query(Maintenance).count() == 1
