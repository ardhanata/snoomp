"""Reports of one monitor over up to 90 days."""
import datetime
import re

import pytest
from reportlab.pdfgen.textobject import PDFTextObject

from app.models.heartbeat import Heartbeat
from app.models.heartbeat_hour import HeartbeatHour
from app.models.incident import Incident
from app.models.maintenance import Maintenance, MaintenanceTarget
from app.models.metrics import SystemMetrics
from app.models.setting import Setting
from app.models.target import Target
from app.reports.pdf import build_monitor_report, build_utilization_report
from app.services import availability_report, executive, history
from app.services.utilization_report import get_target_utilization_report
from tests.test_vault import db  # noqa: F401 — fixture

NOW = datetime.datetime(2026, 12, 25, 3)
DAY = datetime.timedelta(days=1)


@pytest.fixture
def pdf_text(monkeypatch):
    """Runs a report builder and gives the text that it draws. The fonts in the file hide it from a search."""
    drawn = []
    original = PDFTextObject._formatText
    monkeypatch.setattr(PDFTextObject, "_formatText", lambda self, text: drawn.append(text) or original(self, text))

    def build(builder, *args):
        drawn.clear()
        assert builder(*args).startswith(b"%PDF-")
        return re.sub(r"\s+", " ", " ".join(t.decode() if isinstance(t, bytes) else t for t in drawn))

    return build


def target(db, **more):  # noqa: F811
    t = Target(**{"id": "a", "name": "A", "type": "ssh", "host": "h", "tags": [], "config_json": {}, **more})
    db.add(t)
    db.commit()
    return t


def hours(db, days, down_hours=()):  # noqa: F811
    """One row per hour, 60 checks each, for the last `days`."""
    first = NOW - days * DAY
    for i in range(days * 24):
        db.add(HeartbeatHour(target_id="a", hour=first + datetime.timedelta(hours=i), checks=60, down=60 if i in down_hours else 0,
                             warn=0, ms_sum=600, ms_count=60, planned=0))
    db.commit()


def test_90_days_come_from_the_hours_and_agree_with_the_executive_summary(db, pdf_text):  # noqa: F811
    target(db)
    hours(db, 100, down_hours=range(1200, 1212))
    began = NOW - 100 * DAY + datetime.timedelta(hours=1200)
    db.add_all([
        Incident(target_id="a", from_status="up", to_status="down", started_at=began, resolved_at=began + DAY / 2, cause="Network"),
        Heartbeat(target_id="a", status="down", checked_at=began, error="Connection refused"),
        # Before the period
        Incident(target_id="a", from_status="up", to_status="down", started_at=NOW - 95 * DAY, resolved_at=NOW - 94 * DAY)])
    db.commit()

    report = availability_report.build(db, "a", 2160, NOW)
    assert len(report["timeline"]) == 90 and report["data_since"] is None
    assert report["uptime_pct"] == round(history.availability(history.period(db, 2160, NOW)), 4)
    assert executive.summary(db, "90d", NOW)["all"]["availability"] == round(report["uptime_pct"], 3)
    assert report["total_downtime_sec"] == 12 * 3600 and report["mttr_min"] == 720 and report["failures"] == 1
    assert report["outages"][0]["cause"] == "Network" and "refused the connection" in report["outages"][0]["finding"]["text"]
    text = pdf_text(build_monitor_report, db.get(Target, "a"), report)
    assert "last 90 days" in text and "Network" in text


def test_a_monitor_without_checks_is_not_available_100_percent(db, pdf_text):  # noqa: F811
    t = target(db)
    report = availability_report.build(db, "a", 720, NOW)
    assert report["uptime_pct"] is None and report["mttr_min"] is None and report["mtbf_hours"] is None
    text = pdf_text(build_monitor_report, t, report)
    assert "No qualifying checks" in text and "100" not in text and "SLA" not in text


def test_a_young_monitor_shows_since_when(db, pdf_text):  # noqa: F811
    t = target(db)
    hours(db, 10)
    report = availability_report.build(db, "a", 2160, NOW)
    assert report["uptime_pct"] == 100 and report["data_since"] == (NOW - 10 * DAY).isoformat() + "Z"
    assert report["mtbf_hours"] is None and "15 Dec 2026 to" in pdf_text(build_monitor_report, t, report)


def test_an_outage_that_began_before_the_period_is_in_the_report(db):  # noqa: F811
    target(db)
    hours(db, 30)
    db.add(Incident(target_id="a", from_status="up", to_status="down", started_at=NOW - 9 * DAY, resolved_at=NOW - 5 * DAY))
    db.commit()
    assert availability_report.build(db, "a", 168, NOW)["failures"] == 1
    assert availability_report.build(db, "a", 24, NOW)["failures"] == 0


def test_maintenance_is_not_an_outage(db):  # noqa: F811
    target(db)
    hours(db, 30)
    m = Maintenance(reason="Patch", starts_at=NOW - 2 * DAY, ends_at=NOW - DAY, created_by="x")
    db.add(m)
    db.flush()
    db.add_all([MaintenanceTarget(maintenance_id=m.id, target_id="a"),
                Incident(target_id="a", from_status="up", to_status="down", started_at=NOW - 1.5 * DAY, resolved_at=NOW - DAY)])
    db.commit()
    assert availability_report.build(db, "a", 720, NOW)["failures"] == 0


def test_the_slowest_responses(db):  # noqa: F811
    target(db)
    for i in range(1, 101):
        db.add(Heartbeat(target_id="a", status="up", response_time_ms=i, checked_at=NOW - datetime.timedelta(minutes=i)))
    db.commit()
    assert availability_report.build(db, "a", 24, NOW)["p95_response_ms"] == 96


# -- utilisation ---------------------------------------------------------------------------------
def samples(db, values, **more):  # noqa: F811
    now = datetime.datetime.now(datetime.timezone.utc)
    for i, v in enumerate(values):
        db.add(SystemMetrics(target_id="a", checked_at=now - datetime.timedelta(minutes=len(values) - i), **{
            "cpu_percent": v, "mem_percent": 50, "disk_percent": 60, **more}))
    db.commit()


def test_times_above_the_limits_of_the_monitor(db, pdf_text):  # noqa: F811
    db.add(Setting(key="thresholds", value_json={"cpu_warn": 70, "cpu_crit": 90}))
    t = target(db, config_json={"thresholds": {"cpu_warn": 75}})
    samples(db, [10, 72, 76, 95, 80, 20, 78, 30])
    report = get_target_utilization_report("a", 24, db)
    assert report["saturation"]["total_spikes"] == 2 and report["verdict_level"] == "critical"
    newest, oldest = report["spikes"]
    assert (oldest["value"], oldest["severity"], oldest["threshold"]) == (95, "critical", 90)
    assert (newest["value"], newest["severity"], newest["threshold"]) == (78, "warning", 75)
    assert "95.0%" in pdf_text(build_utilization_report, t, report)


def test_a_full_disk_is_one_finding(db):  # noqa: F811
    target(db)
    samples(db, [10] * 200, disk_percent=99)
    report = get_target_utilization_report("a", 24, db)
    assert report["saturation"]["total_spikes"] == 1 and report["saturation"]["disk_critical_pct"] == 100
    assert report["verdict_summary"] == "Above the critical limit: Disk."


def test_connections_of_a_database_are_not_a_percentage(db, pdf_text):  # noqa: F811
    t = target(db, type="db")
    samples(db, [950, 990], mem_percent=400, disk_percent=100, details_json={"connections_current": 400, "cache_hit_ratio": 99.9})
    report = get_target_utilization_report("a", 24, db)
    assert report["cpu"] is None and report["saturation"]["total_spikes"] == 0 and report["verdict_level"] == "database"
    assert report["database"]["connections"]["max"] == 400
    text = pdf_text(build_utilization_report, t, report)
    assert "990" not in text and "CRITICAL" not in text


def test_the_figures_that_the_database_checks_send(db):  # noqa: F811
    """Uses the names of the checkers themselves, so that a new name cannot leave the report empty."""
    target(db, type="mongodb")
    now = datetime.datetime.now(datetime.timezone.utc)
    for minute, operations in ((3, 1000), (2, 1600), (1, 60), (0, 660)):       # restarted before the third
        db.add(SystemMetrics(target_id="a", checked_at=now - datetime.timedelta(minutes=minute),
                             details_json={"connections_current": 7, "ops_total": operations}))
    db.commit()
    figures = get_target_utilization_report("a", 24, db)["database"]
    assert figures["connections"]["avg"] == 7
    assert figures["ops_per_sec"]["samples"] == 2 and figures["ops_per_sec"]["max"] == 10
    for name in ("db_check", "mongodb", "redis_check"):
        assert '"connections_current"' in open(f"app/checkers/{name}.py").read()


def test_partitions_without_a_used_size(db):  # noqa: F811
    t = target(db)
    samples(db, [20], uptime="5 days", details_json={"disks": [
        {"mount": "/", "size_gb": 100.0, "used_percent": 45.0}, {"mount": "/data", "size_gb": 400.0, "used_gb": 340.0, "use_pct": 85.0}]})
    report = get_target_utilization_report("a", 24, db)
    assert [(p["mount"], p["used_gb"]) for p in report["partitions"]] == [("/data", 340.0), ("/", 45.0)]
    assert report["host_info"]["cpu_cores"] is None       # not reported, so not 1
    assert build_utilization_report(t, report).startswith(b"%PDF-")


def test_no_figures(db):  # noqa: F811
    target(db, type="http")
    report = get_target_utilization_report("a", 24, db)
    assert not report["has_metrics"] and report["verdict"] == "No data"


@pytest.mark.parametrize("hours", [1, 48, 9600])
def test_only_the_offered_periods(db, hours):  # noqa: F811
    from fastapi import HTTPException

    from app.routes.dashboard import get_target_report
    target(db)
    with pytest.raises(HTTPException) as refused:
        get_target_report("a", hours, db)
    assert refused.value.status_code == 422
