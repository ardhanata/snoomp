"""Names and error texts come from users and hosts; no character in them may break a PDF."""
import types

import pytest

from app.reports import hcp_pdf, pdf

NASTY = "srv <b> & </para> <font color='x'>"
TARGET = types.SimpleNamespace(name=NASTY, host=NASTY, port=1, type="ssh")


def _is_pdf(data):
    return data.startswith(b"%PDF")


def test_monitor_report():
    assert _is_pdf(pdf.build_monitor_report(TARGET, {
        "uptime_pct": 99, "range_hours": 24, "timeline": [],
        "outages": [{"started": "2026-12-01T00:00:00Z", "ended": None, "error": NASTY}]}))


@pytest.mark.parametrize("has_metrics", [True, False])
def test_utilization_report(has_metrics):
    assert _is_pdf(pdf.build_utilization_report(TARGET, {
        "has_metrics": has_metrics, "message": NASTY, "range_hours": 24, "verdict": NASTY, "verdict_summary": NASTY,
        "partitions": [{"mount": NASTY, "fstype": NASTY, "size_gb": 1, "used_gb": 1, "use_pct": 50}],
        "spikes": [{"timestamp": "2026-12-01T00:00:00Z", "metric": "CPU", "value": 99, "threshold": 90, "severity": "critical", "note": NASTY}]}))


def test_fleet_and_executive_reports():
    monitors = [{"name": NASTY, "host": NASTY, "type": "ssh", "status": "down", "enabled": True, "availability": 10,
                 "response_time_ms": 5, "tags": [NASTY]}]
    incidents = [{"target_name": NASTY, "from_status": NASTY, "to_status": NASTY, "started_at": "2026-12-01T00:00:00Z"}]
    hcp = [{"id": "h", "name": NASTY, "problems": [{"state": "critical", "name": NASTY, "text": NASTY}] * 20}]
    assert _is_pdf(pdf.build_fleet_report(monitors, incidents, 99.9, NASTY, hcp=hcp))
    assert _is_pdf(pdf.build_executive_report(monitors, {"hcp": hcp}, 99.9))


def test_hcp_reports():
    hcp = types.SimpleNamespace(host=NASTY, port=9090, site=NASTY, name=NASTY)
    row = {"name": NASTY, "tenant_name": NASTY, "status": "critical", "used_percent": 99, "storage_used_bytes": 1}
    assert _is_pdf(hcp_pdf.build_hcp_cluster_report(hcp, {"cluster": {}, "tenants": [row], "namespaces": [row]}))
    assert _is_pdf(hcp_pdf.build_hcp_tenant_report(hcp, NASTY, {"tenant": {}, "namespaces": [row]}))


def test_text_is_shown_literally():
    assert pdf._cell("a <b> & c").getPlainText() == "a <b> & c"


def test_kpis_escape_markup():
    table = pdf._kpis([(NASTY, NASTY, NASTY, None)])
    assert table is not None


def test_executive_uses_period_outages_mttr(monkeypatch):
    import re
    from reportlab.pdfgen.textobject import PDFTextObject

    drawn = []
    original = PDFTextObject._formatText
    monkeypatch.setattr(PDFTextObject, "_formatText", lambda self, text: drawn.append(text) or original(self, text))
    data = pdf.build_executive_report(
        [],
        {"mttr": {"minutes": 999, "sample_size": 7}},
        99.9,
        period="the last 7 days",
        outages={"count": 2, "mean_minutes": 12.0, "longest": [
            {"name": "a", "started_at": "2026-12-01T00:00:00Z", "minutes": 12, "open": False},
            {"name": "b", "started_at": "2026-12-02T00:00:00Z", "minutes": 10, "open": True},
        ]},
    )
    assert _is_pdf(data)
    text = re.sub(r"\s+", " ", " ".join(t.decode() if isinstance(t, bytes) else t for t in drawn))
    assert "12 min" in text and "999 min" not in text
    assert "Snoomp Enterprise" not in text


def test_cluster_report_of_an_endpoint_with_one_tenant(monkeypatch):
    """Its stored figures have a tenant and no cluster, and the report said 0 B and 0 tenants."""
    shown = {}

    class Gauge(hcp_pdf.CapacityHeroGauge):
        def __init__(self, **values):
            shown.update(values)
            super().__init__(**values)

    monkeypatch.setattr(hcp_pdf, "CapacityHeroGauge", Gauge)
    tenant = {"name": "alpha", "status": "warning", "storage_used_bytes": 7, "storage_used_formatted": "7 TB",
              "hard_quota_formatted": "8 TB", "used_percent": 88.0, "object_count": 5}
    hcp = types.SimpleNamespace(name="hcp", host="hcp", port=9090, site=None)
    data = {"status": "warning", "tenant": tenant, "namespaces": [{"name": "b", "tenant_name": "alpha"}]}
    assert _is_pdf(hcp_pdf.build_hcp_cluster_report(hcp, data))
    assert (shown["used_str"], shown["hard_str"], shown["used_pct"], shown["tenant_count"]) == ("7 TB", "8 TB", 88.0, 1)
