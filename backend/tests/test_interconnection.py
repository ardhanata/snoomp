"""The pages, the reports and the alerts tell the same story and point to each other."""
import datetime
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import worker.tasks as tasks
from app.models.hcp import HcpTenant
from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.status_page import StatusPage
from app.models.target import Target, system_of
from app.routes import reports
from app.routes.dashboard import get_executive, get_fleet, get_sla_trend, get_target_report
from app.routes.settings import DefaultsSettings
from app.services import hcp_sync, history, links
from tests.test_history import db  # noqa: F401 — fixture

NOW = datetime.datetime.utcnow()


@pytest.fixture
def fleet(db):  # noqa: F811
    """a: 1 of 4 checks down. b: critical all the time. p: down, but paused."""
    db.add_all([Target(id="a", name="A", type="ping", host="1", tags=["prod", "span"]),
                Target(id="b", name="B", type="ssh", host="2", tags=["span"]),
                Target(id="p", name="P", type="ping", host="3", tags=["soa"], enabled=False)])
    for minute, a in enumerate(["down", "up", "up", "up"], start=1):
        at = NOW - datetime.timedelta(minutes=10 - minute)
        db.add_all([Heartbeat(target_id="a", status=a, response_time_ms=5, checked_at=at),
                    Heartbeat(target_id="p", status="down", checked_at=at)])
        db.add_all([Heartbeat(target_id="b", status="critical", response_time_ms=5, checked_at=at)])
    db.commit()
    history.update_hours(db)
    return db


def test_all_pages_give_the_same_availability(fleet):
    seen = {}

    def keep(name):
        def build(monitors, *args, **kwargs):
            seen[name] = [m["availability"] for m in monitors if m["enabled"]]
            return b"%PDF"
        return build

    with patch.object(reports, "build_fleet_report", keep("fleet")), \
            patch.object(reports, "build_executive_report", keep("executive")):
        reports.fleet_report_pdf(24, "", "", fleet)
        reports.executive_report_pdf(6, "30d", fleet)
    trend = get_sla_trend(6, fleet)
    cockpit = history.availability(get_fleet(720, fleet)["monitors"], ["a", "b"])
    assert cockpit == 87.5 == get_executive("30d", fleet)["all"]["availability"]
    assert trend["last_30_days"] == {"availability": 87.5, "monitors": {"a": 75.0, "b": 100.0}}
    assert sorted(seen["fleet"]) == sorted(seen["executive"]) == [75.0, 100.0]
    assert get_target_report("b", 24, fleet)["uptime_pct"] == 100
    assert get_target_report("a", 24, fleet)["uptime_pct"] == 75


def test_months_are_calendar_months_in_jakarta(db):  # noqa: F811
    db.add(Target(id="a", name="A", type="ping", host="1", tags=[]))
    # 31 Oct 18:00 UTC is already November in Jakarta; "gone" was deleted.
    for target, at, status in [("a", datetime.datetime(2026, 10, 31, 18), "down"), ("a", datetime.datetime(2026, 11, 5), "up"),
                               ("gone", datetime.datetime(2026, 11, 5), "down")]:
        db.add(Heartbeat(target_id=target, status=status, checked_at=at))
    db.commit()
    now = datetime.datetime(2026, 12, 3)
    history.update_hours(db, now)
    assert [(m["period"], m["uptime_pct"], m["checks"]) for m in history.months(db, 3, now)] == [
        ("2026-10", None, 0), ("2026-11", 50.0, 2), ("2026-12", None, 0)]


def test_report_of_a_page_or_a_selection(fleet):
    fleet.add(StatusPage(id="s", name="SPAN page", slug="s", monitor_ids=["a"], is_public=True))
    fleet.add(Incident(target_id="b", from_status="up", to_status="critical", started_at=NOW))
    fleet.commit()
    calls = []

    def build(monitors, incidents, sla, scope, period, hcp, brand=None):
        calls.append(([m["id"] for m in monitors], len(incidents), scope, period))
        return b"%PDF"

    with patch.object(reports, "build_fleet_report", build):
        reports.fleet_report_pdf(24, "", "s", fleet)
        reports.fleet_report_pdf(168, "b,unknown", "", fleet)
        with pytest.raises(HTTPException):
            reports.fleet_report_pdf(24, "", "none", fleet)
        with pytest.raises(HTTPException):
            reports.fleet_report_pdf(5, "", "", fleet)
    assert calls == [(["a"], 0, "SPAN page", "the last 24 hours"), (["b"], 1, "1 of 3 monitors", "the last 7 days")]


def test_reports_build(fleet):
    assert reports.fleet_report_pdf(720, "", "", fleet).body.startswith(b"%PDF")
    assert reports.executive_report_pdf(6, "q1", fleet).body.startswith(b"%PDF")


def test_hcp_problems(db):  # noqa: F811
    alarms = {"t / full": {"status": "critical", "detail": "9 GB of 9 GB used (100%)"}, "t / a": {"status": "warning", "detail": "x"}}
    login = dict(host="h", username="u", password="p")
    db.add_all([
        HcpTenant(id="ok", name="ok", last_sync_at=NOW, metrics_cache={"quota_alarms": alarms}, **login),
        HcpTenant(id="blip", name="blip", last_sync_at=NOW, last_error="timeout", **login),
        HcpTenant(id="old", name="old", last_sync_at=NOW - datetime.timedelta(hours=3), last_error="timeout", **login),
        HcpTenant(id="off", name="off", enabled=False, last_error="x", **login)])
    db.commit()
    found = {h["id"]: [(p["state"], p["name"]) for p in h["problems"]] for h in hcp_sync.overview(db, NOW)}
    assert found == {"ok": [("critical", "t / full"), ("warning", "t / a")], "blip": [], "old": [("warning", "old")]}
    assert get_fleet(24, db)["hcp"][0]["id"] == "blip"


def test_links(monkeypatch):
    monkeypatch.setattr("app.services.settings_store.get_section", lambda name, db=None: {"public_url": ""})
    assert links.monitor_url("a") is None
    monkeypatch.setenv("APP_URL", "http://env/")
    assert links.monitor_url("a b") == "http://env/?monitor=a%20b"
    monkeypatch.setattr("app.services.settings_store.get_section", lambda name, db=None: {"public_url": "http://10.1.1.1:8008"})
    assert links.hcp_url("x") == "http://10.1.1.1:8008/?view=hcp&hcp=x"


@pytest.mark.parametrize("value,ok", [
    ("", True), ("http://10.1.1.1:8008/", True), ("https://snoomp.kemenkeu.go.id", True),
    ("javascript:alert(1)", False), ("10.1.1.1", False), ("http://a b", False), ("http://u:p@h", False)])
def test_address_of_snoomp(value, ok):
    if ok:
        assert DefaultsSettings(public_url=value).public_url == value.rstrip("/")
    else:
        with pytest.raises(ValueError):
            DefaultsSettings(public_url=value)


def test_alert_has_the_link(db):  # noqa: F811
    target = Target(id="a", name="A", type="ping", host="1", tags=[], config_json={"notifications": [{"apprise_uri": "x://"}]})
    with patch.object(links, "monitor_url", return_value="http://s/?monitor=a"), \
            patch.object(tasks.discord, "notify_status_change") as discord, \
            patch("app.services.notification_service.send_apprise_notification") as apprise:
        tasks.trigger_alerts(target, "up", "down", db=db)
    assert discord.call_args.kwargs["url"] == "http://s/?monitor=a"
    assert "http://s/?monitor=a" in apprise.call_args[0][2]
    from app.notifications.discord import DiscordAlert
    alert = DiscordAlert("A", "1", "ping", "up", "down", url="http://s")
    assert DiscordAlert.from_json(alert.to_json()).to_embed()["url"] == "http://s"
    assert "url" not in DiscordAlert("A", "1", "ping", "up", "down").to_embed()


def test_deleted_monitor_leaves_the_status_pages(test_client, db_session):
    from app.auth.security import get_password_hash
    from app.models.user import User
    db_session.add(User(username="linkadmin", hashed_password=get_password_hash("testpass"), role="admin"))
    db_session.add_all([Target(id="gone", name="G", type="ping", host="1", tags=[]),
                        StatusPage(id="lp", name="L", slug="lp", monitor_ids=["gone", "x"], is_public=True)])
    db_session.commit()
    token = test_client.post("/api/auth/login", data={"username": "linkadmin", "password": "testpass"}).json()["access_token"]
    assert test_client.delete("/api/targets/gone", headers={"Authorization": f"Bearer {token}"}).status_code == 204
    db_session.expire_all()
    assert db_session.get(StatusPage, "lp").monitor_ids == ["x"]


@pytest.mark.parametrize("tags,system", [(["DC", "prod", "SPAN"], "span"), (["dev"], None), (None, None)])
def test_system_of_a_monitor(tags, system):
    assert system_of(tags) == system
