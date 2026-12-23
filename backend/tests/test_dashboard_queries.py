"""Dashboard and public status page: right figures from a fixed number of queries."""
import datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.status_page  # noqa: F401 — registers its table
from app.database import Base
from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.metrics import SystemMetrics
from app.models.status_page import StatusPage
from app.models.target import Target
from app.routes import status_pages
from app.routes.dashboard import get_recent_incidents, get_stats
from app.services import dashboard

NOW = datetime.datetime.utcnow()


def _ago(minutes):
    return NOW - datetime.timedelta(minutes=minutes)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    session.queries = []
    event.listen(engine, "before_cursor_execute", lambda *a: session.queries.append(a[2]))
    status_pages._public_cache.clear()
    yield session
    session.close()


def _target(db, id_, type_="ping", **kwargs):
    db.add(Target(id=id_, name=id_.upper(), type=type_, host="10.0.0.1", tags=[], **kwargs))


def test_initial_data_figures(db):
    _target(db, "a", "ssh")
    _target(db, "b")
    _target(db, "new")
    _target(db, "off", enabled=False)
    # 40 recent checks, newest last inserted first, plus one down check outside the 24 hours
    db.add_all(Heartbeat(target_id="a", status="down" if m < 10 else "up", response_time_ms=m, checked_at=_ago(m), error=f"e{m}")
               for m in range(40))
    db.add(Heartbeat(target_id="a", status="down", checked_at=_ago(25 * 60)))
    db.add(Heartbeat(target_id="b", status="critical", checked_at=_ago(1)))
    db.add_all([SystemMetrics(target_id="a", details_json={"cpu_percent": 1}, checked_at=_ago(5)),
                SystemMetrics(target_id="a", details_json=None, cpu_percent=7, checked_at=_ago(2)),
                SystemMetrics(target_id="b", details_json={"x": 1}, checked_at=_ago(2))])
    db.commit()

    items = {i["id"]: i for i in dashboard.compile_initial_data(db)}
    a = items["a"]
    assert (a["status"], a["response_time_ms"], a["error"], a["uptime_24h"]) == ("down", 0, "e0", 75.0)
    assert [h["status"] for h in a["recent_heartbeats"]] == ["up"] * 20 + ["down"] * 10
    assert a["metrics"]["cpu_percent"] == 7
    assert (items["b"]["status"], items["b"]["uptime_24h"], items["b"]["metrics"]) == ("critical", 100.0, None)
    assert (items["new"]["status"], items["new"]["uptime_24h"], items["new"]["recent_heartbeats"]) == ("down", 0.0, [])
    assert items["off"]["status"] == "off"


def test_query_count_does_not_grow_with_monitors(db):
    def count():
        db.expire_all()
        db.queries.clear()
        dashboard.compile_initial_data(db)
        get_stats(db)
        get_recent_incidents(20, db)
        return len(db.queries)

    for n in range(3):
        _target(db, f"t{n}", "ssh")
        db.add(Incident(target_id=f"t{n}", from_status="up", to_status="down"))
    db.commit()
    few = count()
    for n in range(3, 60):
        _target(db, f"t{n}", "ssh")
        db.add(Incident(target_id=f"t{n}", from_status="up", to_status="down"))
    db.commit()
    assert count() == few


def test_more_monitors_than_one_statement_holds(db):
    for n in range(230):
        _target(db, f"t{n}")
        db.add(Heartbeat(target_id=f"t{n}", status="up", checked_at=_ago(1)))
    db.commit()
    assert all(i["status"] == "up" for i in dashboard.compile_initial_data(db))


def test_no_monitors(db):
    assert dashboard.compile_initial_data(db) == []


def test_stats_and_incident_names(db):
    _target(db, "a")
    _target(db, "b")
    db.add_all([Heartbeat(target_id="a", status="down", checked_at=_ago(9)), Heartbeat(target_id="a", status="up", checked_at=_ago(1)),
                Incident(target_id="a", from_status="up", to_status="down"), Incident(target_id="gone", from_status="up", to_status="down")])
    db.commit()
    assert get_stats(db)["status_summary"] == {"up": 1, "down": 1, "warning": 0, "critical": 0}
    assert {i["target_name"] for i in get_recent_incidents(20, db)} == {"A", "Unknown Target"}
    assert len(get_recent_incidents(-5, db)) == 1


def test_public_page_is_cached_but_never_after_it_becomes_private(db):
    for id_ in ("a", "b"):
        _target(db, id_)
    db.add(Heartbeat(target_id="b", status="up", response_time_ms=5, checked_at=_ago(1)))
    page = StatusPage(name="P", slug="p", monitor_ids=["b", "gone", "a"], is_public=True)
    db.add(page)
    db.commit()

    first = status_pages.get_public_status_page("p", db)
    assert [(m["name"], m["status"]) for m in first["monitors"]] == [("B", "up"), ("A", "unknown")]
    assert "10.0.0.1" not in str(first)
    assert first["monitors"][0]["recent_heartbeats"][0]["checked_at"].endswith("Z")

    db.queries.clear()
    status_pages.get_public_status_page("p", db)
    assert not any("heartbeats" in q for q in db.queries)

    page.is_public = False
    db.commit()
    with pytest.raises(status_pages.HTTPException) as err:
        status_pages.get_public_status_page("p", db)
    assert err.value.status_code == 404
