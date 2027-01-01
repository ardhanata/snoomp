"""Buckets without a quota of their own are measured against the tenant's quota."""
import asyncio

import httpx
import pytest

from app.reports.hcp_pdf import build_hcp_tenant_report
from app.services import hcp_service

TB = 1024 ** 4


def query(monkeypatch, tenant_quota):
    replies = {
        "/mapi/tenants/ben": {"hardQuota": tenant_quota, "softQuota": 85},
        "/mapi/tenants/ben/statistics": {"storageCapacityUsed": 3 * TB, "objectCount": 5},
        "/mapi/tenants/ben/namespaces": {"name": ["open", "limited", "tiny"]},
        "/mapi/tenants/ben/namespaces/open": {"hardQuota": "-1"},
        "/mapi/tenants/ben/namespaces/open/statistics": {"storageCapacityUsed": 2 * TB},
        "/mapi/tenants/ben/namespaces/limited": {"hardQuota": "2 TB"},
        "/mapi/tenants/ben/namespaces/limited/statistics": {"storageCapacityUsed": TB},
        "/mapi/tenants/ben/namespaces/tiny": {"hardQuota": "-1"},
        "/mapi/tenants/ben/namespaces/tiny/statistics": {"storageCapacityUsed": 100 * 1024 ** 2},
    }
    real = httpx.AsyncClient

    def client(**kw):
        kw.pop("verify", None)
        return real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=replies[r.url.path])), **kw)

    monkeypatch.setattr(hcp_service.httpx, "AsyncClient", client)
    data = asyncio.run(hcp_service.query_hcp_tenant_mapi("hcp", 9090, "ben", "u", "p"))
    return data, {ns["name"]: ns for ns in data["namespaces"]}


def test_share_of_tenant_quota(monkeypatch):
    _, ns = query(monkeypatch, "8 TB")
    assert ns["open"]["hard_quota_bytes"] is None
    assert ns["open"]["tenant_used_percent"] == 25.0
    assert ns["open"]["tenant_quota_formatted"] == "8.00 TB"
    assert (ns["limited"]["used_percent"], ns["limited"]["tenant_used_percent"]) == (50.0, 12.5)
    assert 0 < ns["tiny"]["tenant_used_percent"] < 0.01


def test_no_share_when_the_tenant_has_no_quota(monkeypatch):
    _, ns = query(monkeypatch, "-1")
    assert {n["tenant_used_percent"] for n in ns.values()} == {None}


@pytest.mark.parametrize("quota", ["8 TB", "-1"])
def test_tenant_report(monkeypatch, quota):
    data, _ = query(monkeypatch, quota)
    for ns in data["namespaces"][:1]:   # metrics cached before the share was added
        del ns["tenant_used_percent"]
    assert build_hcp_tenant_report(object(), "ben", data).startswith(b"%PDF")


@pytest.mark.parametrize("broken", ["limited", "limited/statistics"])
@pytest.mark.parametrize("failure", [503, httpx.ReadTimeout("")])
def test_a_bucket_without_an_answer_is_not_empty(monkeypatch, broken, failure):
    """It counted as 0 bytes used, which ended the alarm of a full bucket with a false recovery."""
    def answer(request):
        path = request.url.path
        if path.endswith(f"/namespaces/{broken}"):
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure)
        if path.endswith("/namespaces"):
            return httpx.Response(200, json={"name": ["limited"]})
        return httpx.Response(200, json={"hardQuota": "2 TB", "storageCapacityUsed": 2 * TB})

    real = httpx.AsyncClient
    monkeypatch.setattr(hcp_service.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    data = asyncio.run(hcp_service.query_hcp_tenant_mapi("hcp", 9090, "ben", "u", "p"))
    bucket, = data["namespaces"]
    assert bucket["error"]
    assert bucket["status"] == "error"
    assert data["tenant"]["warning_namespaces_count"] == 0
    assert data["tenant"]["error_namespaces_count"] == 1
    assert data["namespaces_summary"]["warning_count"] == 0
    assert data["namespaces_summary"]["error_count"] == 1
    assert data["namespaces_summary"]["healthy_count"] == 0

    from app.services.hcp_sync import _quota_states
    before = {"ben / limited": {"status": "critical", "was_critical": True, "detail": ""}}
    states = _quota_states({"tenant": {"name": "ben"}, "namespaces": [bucket]}, before)
    assert states["ben / limited"]["status"] == "critical"


def test_bucket_connect_timeout_retries_and_succeeds(monkeypatch):
    attempts = {"stats": 0}

    def answer(request):
        path = request.url.path
        if path.endswith("/namespaces/limited/statistics"):
            attempts["stats"] += 1
            if attempts["stats"] == 1:
                raise httpx.ConnectTimeout("timed out")
            return httpx.Response(200, json={"storageCapacityUsed": TB, "objectCount": 12})
        if path.endswith("/namespaces"):
            return httpx.Response(200, json={"name": ["limited"]})
        if path.endswith("/namespaces/limited"):
            return httpx.Response(200, json={"hardQuota": "2 TB", "softQuota": 85})
        return httpx.Response(200, json={"hardQuota": "8 TB", "storageCapacityUsed": TB})

    real = httpx.AsyncClient
    monkeypatch.setattr(hcp_service.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    data = asyncio.run(hcp_service.query_hcp_tenant_mapi("hcp", 9090, "ben", "u", "p"))
    bucket, = data["namespaces"]
    assert attempts["stats"] == 2
    assert "error" not in bucket
    assert bucket["status"] == "ok"
    assert bucket["storage_used_bytes"] == TB


def test_cluster_sync_shares_single_http_client(monkeypatch):
    clients_created = 0

    def answer(request):
        path = request.url.path
        if path == "/mapi/tenants":
            return httpx.Response(200, json={"name": ["t1", "t2"]})
        if path.endswith("/namespaces"):
            return httpx.Response(200, json={"name": ["b1"]})
        return httpx.Response(200, json={"hardQuota": "2 TB", "storageCapacityUsed": TB})

    real = httpx.AsyncClient

    def make_client(**kw):
        nonlocal clients_created
        clients_created += 1
        kw.pop("verify", None)
        return real(transport=httpx.MockTransport(answer), **kw)

    monkeypatch.setattr(hcp_service.httpx, "AsyncClient", make_client)
    cluster = asyncio.run(hcp_service.query_hcp_cluster_mapi("hcp", 9090, "admin", "p"))
    assert clients_created == 1
    assert cluster["cluster"]["total_tenants"] == 2
    assert cluster["namespaces_summary"]["error_count"] == 0


def _pdf_text(pdf: bytes) -> bytes:
    import base64
    import re
    import zlib
    chunks = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        raw = match.group(1).strip()
        if raw.endswith(b"~>"):
            raw = raw[:-2]
        for candidate in (lambda b: zlib.decompress(base64.a85decode(b)), zlib.decompress):
            try:
                chunks.append(candidate(raw))
                break
            except Exception:
                continue
        else:
            chunks.append(raw)
    return b"\n".join(chunks)


def test_cluster_report_excludes_errored_buckets_from_breaches():
    from app.reports.hcp_pdf import build_hcp_cluster_report, build_hcp_tenant_report

    cluster_data = {
        "status": "ok",
        "cluster": {
            "storage_used_formatted": "0 B",
            "hard_quota_formatted": "10 TB",
            "used_percent": 0.0,
            "object_count": 0,
        },
        "tenants_summary": {"healthy_count": 1, "warning_count": 0, "critical_count": 0},
        "tenants": [{"name": "ben", "status": "ok", "storage_used_formatted": "0 B",
                     "hard_quota_formatted": "10 TB", "used_percent": 0.0, "namespaces_accessible": True}],
        "namespaces": [{"name": "broken", "tenant_name": "ben", "status": "warning",
                        "error": "ConnectTimeout", "used_percent": 0.0}],
    }
    pdf = build_hcp_cluster_report(type("H", (), {"name": "hcp", "host": "hcp", "site": "dc"})(), cluster_data)
    assert pdf.startswith(b"%PDF")
    text = _pdf_text(pdf)
    assert b"Every readable bucket is below its soft quota; no data for 1 bucket" in text
    assert b"broken" not in text

    tenant_pdf = build_hcp_tenant_report(
        type("H", (), {"name": "hcp", "host": "hcp", "site": "dc"})(),
        "ben",
        {"status": "ok", "tenant": cluster_data["tenants"][0], "namespaces": cluster_data["namespaces"]},
    )
    assert tenant_pdf.startswith(b"%PDF")
    t_text = _pdf_text(tenant_pdf)
    broken_section = t_text.split(b"(broken)")[1]
    assert b"No data" in broken_section
    assert b"No quota" not in broken_section
    assert b"Warning" not in broken_section


def test_cluster_report_redesign_free_space_no_access_and_empty_summary():
    from app.reports.hcp_pdf import build_hcp_cluster_report

    cluster_data = {
        "status": "ok",
        "cluster": {
            "storage_used_bytes": 36 * TB,
            "storage_used_formatted": "36.00 TB",
            "hard_quota_bytes": 600 * TB,
            "hard_quota_formatted": "600.00 TB",
            "used_percent": 6.0,
            "object_count": 1200,
        },
        "tenants_summary": {"healthy_count": 2, "warning_count": 0, "critical_count": 0},
        "tenants": [
            {"name": "active-tenant", "status": "ok", "storage_used_bytes": 36 * TB,
             "storage_used_formatted": "36.00 TB", "hard_quota_formatted": "500.00 TB",
             "used_percent": 7.2, "object_count": 1200, "namespaces_accessible": True},
            {"name": "idle-tenant", "status": "ok", "storage_used_bytes": 0,
             "storage_used_formatted": "0 B", "hard_quota_formatted": "100.00 TB",
             "used_percent": 0.0, "object_count": 0, "namespaces_accessible": False},
        ],
        "namespaces": [{"name": "b1", "tenant_name": "active-tenant", "status": "ok",
                        "storage_used_bytes": 36 * TB, "used_percent": 7.2}],
    }
    pdf = build_hcp_cluster_report(type("H", (), {"name": "hcp", "host": "hcp", "site": "dc"})(), cluster_data)
    text = _pdf_text(pdf)
    assert b"564.00 TB" in text
    assert b"Not limited" not in text
    assert b"worst state" not in text
    assert b"All 2 tenants and 1 buckets within quota" in text or b"All 2 tenants and 1 bucket" in text
    assert b"Delegated" not in text
    assert b"Restricted" not in text
    assert b"active-tenant" in text
    assert b"1 empty tenant" in text
    assert b"idle-tenant" in text
    assert b"/Count 2" in pdf  # Summary page 1 + tenant condition list page 2


def test_quota_states_preserves_alarm_when_status_error_has_no_message():
    from app.services.hcp_sync import _quota_states

    before = {"ben / limited": {"status": "critical", "was_critical": True, "detail": "95% used"}}
    metrics = {
        "tenant": {"name": "ben", "quota_status": "ok"},
        "namespaces": [{"name": "limited", "tenant_name": "ben", "status": "error"}],
    }
    states = _quota_states(metrics, before)
    assert states["ben / limited"]["status"] == "critical"
