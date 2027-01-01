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


@pytest.mark.parametrize("text, shown", [
    ("10.20.0.11:5432", "10.20.0.11"),
    ("https://app.example.com:8443/health?a=1:2", "https://app.example.com/health?a=1:2"),
    ("db-01:5432 refused it", "db-01 refused it"),
    ("localhost:22: no answer", "localhost: no answer"),
    ("[2001:db8::1]:5432", "[2001:db8::1]"),
    ("2001:db8:10:20::5432", "2001:db8:10:20::5432"),
    ("fe80:1234:5678::1", "fe80:1234:5678::1"),
    ("01 Jan 2027, 14:50:10", "01 Jan 2027, 14:50:10"),
    ("2027-01-01T14:50:10Z", "2027-01-01T14:50:10Z"),
    ("Switch port 12", "Switch port 12"),
])
def test_addresses_lose_their_port(text, shown):
    assert pdf.without_port(text) == shown


@pytest.mark.parametrize("cause, shown", [
    ("Connect call failed ('10.20.0.11', 47321)", "Connect call failed ('10.20.0.11')"),
    ("[Errno 111] Connect call failed ('::1', 47321, 0, 0)", "[Errno 111] Connect call failed ('::1')"),
    ('connection to server at "db-01", port 47321 failed: refused', 'connection to server at "db-01" failed: refused'),
    ("The server is on, but it refused the connection on port 47321: the service does not run, or its port is closed.",
     "The server is on, but it refused the connection: the service does not run, or its port is closed."),
    ("TCP port 47321 is closed", "TCP port is closed"),
    ("HTTP 502 after 30 s", "HTTP 502 after 30 s"),
])
def test_causes_lose_any_port(cause, shown):
    assert pdf._cause({"cause": cause}) == shown
    assert pdf._cause({"finding": {"text": cause}}) == shown


def test_no_report_shows_a_port(monkeypatch):
    from reportlab.pdfgen.textobject import PDFTextObject

    drawn = []
    original = PDFTextObject._formatText
    monkeypatch.setattr(PDFTextObject, "_formatText", lambda self, text: drawn.append(text) or original(self, text))

    port, when = 47321, "2026-12-01T00:00:00Z"
    address = f"srv.example.com:{port}"
    error = f"Cannot connect to host {address} ('10.20.0.11', {port}) on port {port}"
    target = types.SimpleNamespace(name=address, host="srv.example.com", port=port, type="tcp")
    with_port_in_host = types.SimpleNamespace(name="v6", host=f"[2001:db8::1]:{port}", port=port, type="tcp")
    monitor = {"name": address, "host": address, "type": "tcp", "status": "down", "enabled": True, "availability": 90,
               "response_time_ms": 5, "tags": ["payments"]}
    hcp_row = {"name": "alpha", "tenant_name": "alpha", "status": "critical", "used_percent": 99, "storage_used_bytes": 1}
    endpoint = types.SimpleNamespace(name=address, host=f"admin.{address}", port=port, site="dc")
    problems = [{"problems": [{"state": "critical", "name": address, "text": error}]}]
    outage = {"uptime_pct": 99, "range_hours": 24, "timeline": [], "failures": 2, "outages": [
        {"started": when, "ended": when, "cause": error}, {"started": when, "ended": None, "finding": {"text": error}}]}
    spikes = {"has_metrics": True, "range_hours": 24, "spikes": [], "partitions": []}
    reports = [
        pdf.build_monitor_report(target, outage), pdf.build_monitor_report(with_port_in_host, outage),
        pdf.build_utilization_report(target, spikes), pdf.build_utilization_report(target, {"message": error}),
        pdf.build_fleet_report([monitor], [{"target_name": address, "from_status": "up", "to_status": "down", "started_at": when, "cause": error}],
                               hcp=problems),
        pdf.build_executive_report([monitor], {"hcp": problems}, outages={"count": 1, "mean_minutes": 1, "longest": [
            {"name": address, "started_at": when, "minutes": 1, "open": False, "cause": error}]}),
        hcp_pdf.build_hcp_cluster_report(endpoint, {"cluster": {}, "tenants": [hcp_row], "namespaces": [hcp_row]}),
        hcp_pdf.build_hcp_tenant_report(endpoint, "alpha", {"tenant": {}, "namespaces": [hcp_row]}),
    ]
    text = " ".join(t.decode("latin-1") if isinstance(t, bytes) else str(t) for t in drawn)
    assert "srv.example.com" in text and "2001:db8::1" in text
    assert str(port) not in text
    assert not any(str(port).encode() in report for report in reports)  # the title of the file


def test_redesigned_fleet_utilization_and_executive_labels(monkeypatch):
    from reportlab.pdfgen.textobject import PDFTextObject

    drawn = []
    original = PDFTextObject._formatText
    monkeypatch.setattr(PDFTextObject, "_formatText", lambda self, text: drawn.append(text) or original(self, text))

    def render(fn, *args, **kwargs):
        drawn.clear()
        assert _is_pdf(fn(*args, **kwargs))
        return " ".join(t.decode("latin-1") if isinstance(t, bytes) else str(t) for t in drawn)

    fleet_text = render(
        pdf.build_fleet_report,
        [{"name": "web-alpha", "host": "10.99.88.77", "type": "http", "status": "up",
          "enabled": True, "availability": 95.0, "response_time_ms": 12}],
        [],
        99.9,
    )
    assert "SLA shortfall" in fleet_text
    assert "10.99.88.77" not in fleet_text
    assert "Points below" not in fleet_text

    util_text = render(
        pdf.build_utilization_report,
        types.SimpleNamespace(name="srv-1", host="10.0.0.1", port=22, type="ssh"),
        {"has_metrics": True, "range_hours": 24, "cpu": {"current": 10, "avg": 10, "p95": 10, "max": 10},
         "partitions": [{"mount": "/var/data", "fstype": "xfs", "size_gb": 100.0, "used_gb": 40.0, "use_pct": 40.0}]},
    )
    assert "/var/data" in util_text
    assert "xfs" not in util_text

    exec_text = render(pdf.build_executive_report, [], {}, 99.9)
    assert "Monthly average" in exec_text
    assert "Avg recovery time" in exec_text
    assert "Average of the months" not in exec_text
