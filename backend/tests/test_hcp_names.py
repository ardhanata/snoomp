"""The name of an HCP tenant or bucket goes into an address that gets the credentials of HCP."""
import httpx
import pytest

from app.models.hcp import HcpTenant
from app.services import hcp_service
from tests.test_shared_credentials import api, db  # noqa: F401 — fixtures

BAD = ["../nodes/statistics", "a/b", "a?x=1", "a#b", "..", "%2e%2e", "a b", ""]


@pytest.fixture
def asked(monkeypatch):
    urls = []

    class Client(httpx.AsyncClient):
        def __init__(self, **_options):
            super().__init__(transport=httpx.MockTransport(lambda r: urls.append(str(r.url)) or httpx.Response(500)))

    monkeypatch.setattr("httpx.AsyncClient", Client)
    return urls


@pytest.mark.asyncio
@pytest.mark.parametrize("name", BAD)
async def test_only_a_name_reaches_hcp(asked, name):
    with pytest.raises(LookupError):
        await hcp_service.query_hcp_tenant_mapi("h", 9090, name, "u", "p")
    assert asked == []


def endpoint(db, **cache):  # noqa: F811
    hcp = HcpTenant(name="H", host="h", tenant_name="*", is_cluster=True, username="u", password="p", metrics_cache=cache or None)
    db.add(hcp)
    db.commit()
    return hcp.id


def test_viewers_get_reports_of_known_tenants_only(api, db, asked):  # noqa: F811
    known = endpoint(db, tenants=[{"name": "ben"}], namespaces=[{"name": "b", "tenant_name": "ben"}])
    assert api("GET", f"/reports/hcp/{known}/tenant.pdf?tenant_name=ben", "viewer").status_code == 200
    assert api("GET", f"/reports/hcp/{known}/tenant.pdf?tenant_name=other", "viewer").status_code == 404
    new = endpoint(db)
    reply = api("GET", f"/reports/hcp/{new}/tenant.pdf?tenant_name=../nodes/statistics", "viewer")
    assert reply.status_code == 502 and asked == []
    # HCP answers with an error: its address must not be in the reply
    reply = api("GET", f"/reports/hcp/{new}/tenant.pdf?tenant_name=ben", "viewer")
    assert reply.json()["detail"] == "HCP did not send the data of this tenant." and len(asked) == 1


def test_a_probe_goes_only_to_a_bucket(api, db, asked):  # noqa: F811
    hcp = endpoint(db)
    for tenant, bucket in (("t", "evil.example/"), ("t/x", "b")):
        assert api("POST", f"/hcp/{hcp}/stream/probes/run?tenant_name={tenant}&namespace_name={bucket}").status_code == 422
    assert asked == []


def test_the_page_of_a_push_monitor_has_its_figures(api, db, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr("app.routes.dashboard.publish_update", sent.append)
    made = api("POST", "/targets", name="p", type="push", host="h", config_json={}).json()
    assert api("POST", f"/dashboard/push/{made['id']}?token={made['push_token']}", cpu=12, memory=34).status_code == 200
    assert sent[-1]["metrics"]["cpu_percent"] == 12
    listed = next(t for t in api("GET", "/targets").json() if t["id"] == made["id"])
    assert listed["metrics"]["mem_percent"] == 34
