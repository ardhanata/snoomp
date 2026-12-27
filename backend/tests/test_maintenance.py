"""Planned maintenance leaves the figures and sends no alerts; every problem can get a cause."""
import datetime

import pytest
from fastapi.testclient import TestClient

from app.auth.security import create_access_token, token_claims
from app.database import get_db
from app.main import app
from app.models.heartbeat import Heartbeat
from app.models.heartbeat_hour import HeartbeatHour
from app.models.incident import Incident
from app.models.maintenance import Maintenance, MaintenanceTarget
from app.models.status_page import StatusPage
from app.models.target import Target
from app.models.user import User
from app.reports import build_executive_report
from app.routes.dashboard import get_stats, get_target_report
from app.routes.status_pages import _public_cache, get_public_status_page
from app.services import executive, history, incidents, maintenance
from app.services.dashboard import compile_initial_data, uptime_24h
from tests.test_push_monitors import db  # noqa: F401 — fixture

NOW = datetime.datetime.utcnow().replace(microsecond=0)
minutes = lambda n: datetime.timedelta(minutes=n)  # noqa: E731


@pytest.fixture(autouse=True)
def fresh():
    history.clear_cache()
    _public_cache.clear()


def monitor(db, name="a", statuses=(), step=1, until=NOW):  # noqa: F811
    """One check per `step` minutes; the last one is at `until`."""
    db.add(Target(id=name, name=name.upper(), type="ping", host="h", tags=["span"], check_interval=60))
    for i, status in enumerate(reversed(statuses)):
        db.add(Heartbeat(target_id=name, status=status, response_time_ms=0 if status == "down" else 10, checked_at=until - minutes(i * step)))
    db.commit()


def plan(db, start, end, *targets):  # noqa: F811
    m = Maintenance(reason="Patch", starts_at=NOW + minutes(start), ends_at=NOW + minutes(end), created_by="x")
    db.add(m)
    db.flush()
    db.add_all(MaintenanceTarget(maintenance_id=m.id, target_id=t) for t in targets or ("a",))
    db.commit()
    return m


def test_every_figure_leaves_out_the_maintenance(db):  # noqa: F811
    monitor(db, "a", ["up"] * 60 + ["down"] * 60 + ["up"] * 60)
    monitor(db, "b", ["up"] * 170 + ["down"] * 10)
    plan(db, -121, -59)
    history.update_hours(db, NOW)

    for hours in (24, 168, 720):
        found = history.period(db, hours, NOW)
        assert history.availability(found, ["a"]) == 100, hours
        assert history.availability(found, ["b"]) == pytest.approx(170 / 180 * 100), hours
    assert uptime_24h(db, ["a", "b"]) == {"a": 100.0, "b": 94.44}
    assert history.months(db, 1, NOW)[0]["uptime_pct"] == pytest.approx((100 + 170 / 180 * 100) / 2, abs=0.6)
    report = get_target_report("a", 24, db)
    assert (report["uptime_pct"], report["failures"], report["total_downtime_sec"], report["outages"]) == (100, 0, 0, [])
    assert report["maintenance_checks"] == 62 and report["total_checks"] == 118


def test_a_time_with_only_maintenance_is_not_an_outage_and_not_available(db):  # noqa: F811
    monitor(db, "a", ["down"] * 30, until=NOW - minutes(200))
    plan(db, -240, -190)
    history.update_hours(db, NOW)
    item = history.period(db, 24, NOW)["a"]
    assert item["checks"] == item["failed"] == 0 and any(item["planned"]) and set(item["down"]) == {None}
    assert history.availability({"a": item}) is None
    summary = executive.summary(db, "7d", NOW)
    assert summary["all"]["availability"] is None
    db.add(StatusPage(name="p", slug="p", monitor_ids=["a"], is_public=True))
    db.commit()
    page = get_public_status_page("p", db)
    alias_a = page["monitors"][0]["id"]
    assert page["history"]["days"][alias_a]["uptime"] is None


def step(db, status, at):  # noqa: F811
    db.add(Heartbeat(target_id="a", status=status, checked_at=at))
    db.flush()
    change = incidents.record_transition(db, db.get(Target, "a"), status, 1)
    db.commit()
    return change


def test_no_alert_in_maintenance_and_a_new_problem_after_it(db):  # noqa: F811
    monitor(db, "a", ["up"], until=NOW - minutes(30))
    m = plan(db, -10, 10)
    assert [step(db, "down", NOW - minutes(n)) for n in (5, 4, 3)] == [None] * 3
    assert db.query(Incident).count() == 0

    m.ends_at = datetime.datetime.utcnow() - datetime.timedelta(seconds=1)
    db.commit()
    first = datetime.datetime.utcnow()
    assert step(db, "down", first) is None            # the first check that counts
    assert step(db, "down", first + minutes(1)).previous == "up"
    assert db.query(Incident).one().started_at == first


def test_a_recovery_in_maintenance_ends_the_earlier_problem(db):  # noqa: F811
    monitor(db, "a", ["down"], until=NOW - minutes(30))
    db.add(Incident(target_id="a", from_status="up", to_status="down", started_at=NOW - minutes(30)))
    plan(db, -10, 10)
    assert step(db, "up", NOW).previous == "down"
    assert db.query(Incident).filter(Incident.resolved_at.is_(None)).count() == 0


def test_the_pages_know_about_it(db):  # noqa: F811
    monitor(db, "a", ["down"])
    monitor(db, "b", ["down"])
    plan(db, -5, 5)
    plan(db, 60, 120, "b")
    items = {i["id"]: i["maintenance"] for i in compile_initial_data(db)}
    assert [len(items[k]) for k in "ab"] == [1, 1]
    stats = get_stats(db)["status_summary"]
    assert (stats["down"], stats["maintenance"]) == (1, 1)
    db.add(StatusPage(name="p", slug="p", monitor_ids=["b", "a"], is_public=True))
    db.commit()
    page = get_public_status_page("p", db)
    aliases = {m["name"]: m["id"] for m in page["monitors"]}
    assert [m["status"] for m in page["monitors"]] == ["down", "maintenance"]
    assert [w["target_ids"] for w in page["history"]["maintenance"]] == [[aliases["A"]], [aliases["B"]]]


# -- the API ---------------------------------------------------------------------------------
@pytest.fixture
def call(db):  # noqa: F811
    app.dependency_overrides[get_db] = lambda: db
    tokens = {}
    for role in ("admin", "editor", "viewer"):
        user = User(username=role, hashed_password="x", role=role)
        db.add(user)
        db.flush()
        tokens[role] = create_access_token(token_claims(user))
    db.commit()
    client = TestClient(app)

    def run(method, path, role="editor", **body):
        return client.request(method, path, headers={"Authorization": f"Bearer {tokens[role]}"}, json=body or None)
    yield run
    app.dependency_overrides.pop(get_db, None)


def times(start, end):
    now = datetime.datetime.now(datetime.timezone.utc)
    return {"starts_at": (now + minutes(start)).isoformat(), "ends_at": (now + minutes(end)).isoformat()}


BODY = {"reason": "Patch the database", "target_ids": ["a"]}


@pytest.mark.parametrize("role,start,end,extra,code", [
    ("viewer", 10, 20, {}, 403),
    ("editor", 10, 20, {}, 201),
    ("editor", -1, 20, {}, 201),                              # "now", with time to fill in the form
    ("editor", 20, 10, {}, 422),
    ("editor", 10, 60 * 24 * 31, {}, 422),
    ("editor", 10, 20, {"target_ids": ["gone"]}, 422),
    ("editor", -30, 20, {"late_reason": "Forgot it"}, 403),
    ("admin", -30, 20, {}, 422),
    ("admin", -30, 20, {"late_reason": "Forgot it"}, 201),
    ("admin", -60 * 24 * 8, 20, {"late_reason": "Forgot it"}, 422),
])
def test_who_can_plan_what(db, call, role, start, end, extra, code):  # noqa: F811
    monitor(db)
    body = {**BODY, **times(start, end), **extra}
    assert call("POST", "/api/maintenance", role, **body).status_code == code


def test_late_maintenance_corrects_the_past_and_deleting_it_restores_it(db, call):  # noqa: F811
    monitor(db, "a", ["up"] * 180 + ["down"] * 60, until=NOW)
    db.add(Incident(target_id="a", from_status="up", to_status="down", started_at=NOW - minutes(59)))
    db.commit()
    history.update_hours(db, NOW)
    share = lambda: history.availability(history.period(db, 168, NOW))  # noqa: E731
    assert share() == 75
    made = call("POST", "/api/maintenance", "admin", **BODY, **times(-61, -2), late_reason="Approved by phone").json()
    assert made["late"] and made["state"] == "ended" and made["late_reason"] == "Approved by phone"
    assert share() > 98
    assert history.problems(db, NOW - minutes(300)) == []
    assert db.query(Incident).one().resolved_at is not None
    assert call("GET", "/api/incidents").json()["items"][0]["planned"] is True
    assert call("DELETE", f"/api/maintenance/{made['id']}").status_code == 403
    assert call("DELETE", f"/api/maintenance/{made['id']}", "admin").status_code == 204
    assert share() == 75


def test_recount_keeps_hours_without_heartbeats(db):  # noqa: F811
    monitor(db, "a", ["up"] * 5, until=NOW)
    old = (NOW - minutes(60 * 48)).replace(minute=0, second=0)
    db.add(HeartbeatHour(target_id="a", hour=old, checks=60, down=1, warn=0, ms_sum=0, ms_count=0))
    db.commit()
    history.recount(db, old - minutes(60), old + minutes(120))
    assert db.query(HeartbeatHour).filter_by(hour=old).one().checks == 60


def test_change_extend_and_end(db, call):  # noqa: F811
    monitor(db)
    made = call("POST", "/api/maintenance", **BODY, **times(30, 60)).json()
    path = f"/api/maintenance/{made['id']}"
    assert call("POST", f"{path}/end").status_code == 409
    assert call("PUT", path, **{**BODY, "reason": "Other work"}, **times(40, 70)).json()["reason"] == "Other work"
    db.get(Maintenance, made["id"]).starts_at = NOW - minutes(5)
    db.commit()
    longer = call("PUT", path, **{**BODY, "reason": "Changed later"}, **times(0, 90)).json()
    assert longer["reason"] == "Other work" and longer["state"] == "active" and longer["ends_at"] > made["ends_at"]
    assert call("PUT", path, **BODY, **times(-9, -1)).status_code == 422
    assert call("POST", f"{path}/end").json()["state"] == "ended"
    assert call("PUT", path, **BODY, **times(0, 90)).status_code == 409


def test_one_cause_for_many_problems(db, call):  # noqa: F811
    for name in "abc":
        monitor(db, name)
        db.add(Incident(target_id=name, from_status="up", to_status="down", started_at=NOW - minutes(9), resolved_at=NOW))
    db.add_all([
        Incident(target_id="a", from_status="down", to_status="up", started_at=NOW),
        Incident(target_id="gone", from_status="up", to_status="warning", started_at=NOW - minutes(60 * 24 * 90))])
    db.commit()
    found = call("GET", "/api/incidents", "viewer").json()
    assert (found["total"], found["open"], found["unexplained"]) == (4, 1, 4)     # the old one is still open
    assert found["items"][-1]["name"] == "Deleted monitor"
    ids = [i["id"] for i in found["items"] if i["status"] == "down"]
    assert call("PUT", "/api/incidents", "viewer", ids=ids, cause="Network").status_code == 403
    assert call("PUT", "/api/incidents", ids=ids, cause="Gremlins").status_code == 422
    assert call("PUT", "/api/incidents", ids=ids, owner="nobody").status_code == 422
    assert call("PUT", "/api/incidents", ids=ids, cause="Network", note=" Core switch ", owner="admin").json() == {"updated": 3}
    call("PUT", "/api/incidents", ids=ids[:1], owner="")
    after = call("GET", "/api/incidents?explained=yes&kind=down&q=switch").json()
    assert after["matching"] == 3 and {i["note"] for i in after["items"]} == {"Core switch"}
    assert sorted(i["owner"] or "" for i in after["items"]) == ["", "admin", "admin"]
    assert {i["updated_by"] for i in after["items"]} == {"editor"}
    assert call("GET", "/api/incidents?q=100%25").json()["matching"] == 0
    assert call("GET", "/api/incidents?target_id=b&state=ended").json()["matching"] == 1
    assert call("GET", "/api/incidents/people").json() == ["admin", "editor"]
    outages = executive.outages(db, "7d")
    assert {o["cause"] for o in outages["longest"]} == {"Network"}
    assert build_executive_report([], {}, outages=outages).startswith(b"%PDF")
