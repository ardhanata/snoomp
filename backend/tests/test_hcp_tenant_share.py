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
    bucket, = asyncio.run(hcp_service.query_hcp_tenant_mapi("hcp", 9090, "ben", "u", "p"))["namespaces"]
    assert bucket["error"]

    from app.services.hcp_sync import _quota_states
    before = {"ben / limited": {"status": "critical", "was_critical": True, "detail": ""}}
    states = _quota_states({"tenant": {"name": "ben"}, "namespaces": [bucket]}, before)
    assert states["ben / limited"]["status"] == "critical"
