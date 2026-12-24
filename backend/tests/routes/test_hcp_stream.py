import datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.database import Base, get_db
from app.models.user import User
from app.models.hcp import HcpTenant
from app.models.hcp_stream import (
    HcpNodeMetric,
    HcpSyntheticProbeResult,
)
from app.services import hcp_stream_service
from app.services.hcp_stream_service import _flagged_tenants
from app.auth.security import create_access_token, get_password_hash

TEST_DB_URL = "sqlite:///:memory:"
engine = create_engine(TEST_DB_URL, connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db():
    app.dependency_overrides[get_db] = override_get_db
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    user = User(
        username="stream_admin",
        email="stream_admin@example.com",
        hashed_password=get_password_hash("streampass"),
        role="admin",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.close()
    yield
    Base.metadata.drop_all(bind=engine)
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def auth_headers():
    token = create_access_token({"sub": "stream_admin", "role": "admin"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_hcp():
    db = TestingSessionLocal()
    hcp = HcpTenant(
        name="Stream Cluster",
        host="admin.hcp.internal",
        port=9090,
        tenant_name="*",
        is_cluster=True,
        username="sysadmin",
        password="secretpassword",
        metrics_cache={
            "namespaces": [
                {"name": "ns-finance", "tenant_name": "finance"},
                {"name": "ns-ops", "tenant_name": "operations"},
            ],
            "tenants": [
                {"name": "finance", "status": "ok", "namespaces_accessible": True},
                {"name": "restricted-tenant", "status": "warning", "namespaces_accessible": False},
            ],
        },
    )
    db.add(hcp)
    db.commit()
    db.refresh(hcp)
    hcp_id = hcp.id
    db.close()
    return hcp_id


NOW = datetime.datetime.utcnow()


def _db_with(*rows):
    db = TestingSessionLocal()
    db.add_all(rows)
    db.commit()
    db.close()


def _get(client, headers, hcp_id, view):
    response = client.get(f"/api/hcp/{hcp_id}/stream/{view}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _node(hcp_id, number, minutes_ago, cpu=10.0):
    return HcpNodeMetric(hcp_id=hcp_id, node_number=number, frontend_ip=f"10.242.50.{number}", cpu_total=cpu,
                         frontend_bytes_read=1024.0 ** 2, timestamp=NOW - datetime.timedelta(minutes=minutes_ago))


def _probe(hcp_id, bucket, status, minutes_ago=1, latency=10.0):
    return HcpSyntheticProbeResult(hcp_id=hcp_id, tenant_name="finance", namespace_name=bucket, status_code=status,
                                   latency_ms=latency, success=False,
                                   timestamp=NOW - datetime.timedelta(minutes=minutes_ago))


def test_no_data_is_not_shown_as_healthy(client, auth_headers, test_hcp):
    data = _get(client, auth_headers, test_hcp, "overview")
    assert data["traffic"] is None
    assert data["probe"]["answered_percent"] is None
    assert data["nodes"] == {"known": 0, "reporting": 0, "connections": None, "frontend_mb_per_sec": None}


def test_flagged_tenants_say_why():
    ok = {"namespaces_accessible": True, "quota_status": "ok"}
    flagged = _flagged_tenants({
        "tenants": [
            {"name": "fine", **ok}, {"name": "closed", "namespaces_accessible": False, "status": "warning"},
            {"name": "slow", "fetch_failed": True, "error": "timeout", "namespaces_accessible": False},
            {"name": "full", "namespaces_accessible": True, "quota_status": "critical", "used_percent": 96.0},
            {"name": "bucketfull", **ok, "status": "warning"}, {"name": "partly", **ok, "status": "warning"},
        ],
        "namespaces": [
            {"tenant_name": "bucketfull", "status": "warning"},
            {"tenant_name": "partly", "status": "warning", "error": "timeout"},
        ],
    })
    assert [(f["name"], f["kind"], f["reason"]) for f in flagged] == [
        ("closed", "no_access", "HCP does not let this account list its buckets"),
        ("slow", "unreadable", "timeout"),
        ("full", "quota", "96.0% of the tenant quota used"),
        ("bucketfull", "quota", "1 bucket(s) over the soft quota"),
        ("partly", "unreadable", "The figures of 1 bucket(s) could not be read"),
    ]


def test_all_nodes_with_their_address_and_state(client, auth_headers, test_hcp):
    _db_with(*(_node(test_hcp, n, 1) for n in range(101, 111)), _node(test_hcp, 101, 60, cpu=80.0),
             _node(test_hcp, 111, 30), _node(test_hcp, 112, 60 * 24 * 8))
    nodes = {n["node_number"]: n for n in _get(client, auth_headers, test_hcp, "nodes")["nodes"]}
    assert sorted(nodes) == list(range(101, 112))   # 112 has been silent for 8 days
    assert nodes[101]["frontend_ip"] == "10.242.50.101"
    assert (nodes[101]["cpu_total"], nodes[101]["cpu_peak"]) == (10.0, 80.0)
    assert nodes[101]["timestamp"].endswith("Z")
    assert [n for n, d in nodes.items() if not d["reporting"]] == [111]
    overview = _get(client, auth_headers, test_hcp, "overview")["nodes"]
    assert (overview["known"], overview["reporting"]) == (11, 10)
    assert overview["frontend_mb_per_sec"] == 10.0   # the silent node does not count


def test_reachability_counts_every_probe_and_any_answer(client, auth_headers, test_hcp):
    _db_with(*(_probe(test_hcp, f"b{i}", 403) for i in range(150)), _probe(test_hcp, "gone", 0, latency=4000.0),
             _probe(test_hcp, "broken", 503), _probe(test_hcp, "b0", 0, minutes_ago=6))
    probe = _get(client, auth_headers, test_hcp, "overview")["probe"]
    assert (probe["total"], probe["answered"], probe["avg_latency_ms"]) == (153, 150, 10.0)
    latest = _get(client, auth_headers, test_hcp, "probes")
    assert (latest["total"], latest["answered"]) == (152, 150)
    assert [p["namespace_name"] for p in latest["probes"][:2]] == ["gone", "broken"]


@pytest.mark.parametrize("answer,success,status,message", [
    (httpx.Response(403), True, 403, None), (httpx.Response(302), True, 302, None),
    (httpx.Response(503), False, 503, "HCP answered with server error 503"),
    (httpx.ReadTimeout(""), False, 0, "No answer within 4 s"),
    (httpx.ConnectError("refused"), False, 0, "No connection: refused"),
])
def test_probe_sends_no_credentials(client, auth_headers, test_hcp, monkeypatch, answer, success, status, message):
    seen = []

    def handle(request):
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    real = httpx.AsyncClient
    monkeypatch.setattr(hcp_stream_service.httpx, "AsyncClient",
                        lambda verify, timeout: real(transport=httpx.MockTransport(handle)))
    response = client.post(f"/api/hcp/{test_hcp}/stream/probes/run", headers=auth_headers).json()
    assert (response["total_probed"], response["successful_probes"]) == (2, 2 if success else 0)
    assert {(r["success"], r["status_code"], r["error_message"]) for r in response["results"]} == {
        (success, status, message)}
    assert len(seen) == 2 and not any("authorization" in r.headers for r in seen)


def test_viewers_cannot_start_work(client, test_hcp):
    db = TestingSessionLocal()
    if not db.query(User).filter_by(username="stream_viewer").first():
        db.add(User(username="stream_viewer", email="v@example.com", hashed_password="x", role="viewer"))
        db.commit()
    db.close()
    headers = {"Authorization": f"Bearer {create_access_token({'sub': 'stream_viewer'})}"}
    assert client.get(f"/api/hcp/{test_hcp}/stream/logs/latest", headers=headers).json() == {"job": None}
    for path in ("logs/ingest", "nodes/poll", "probes/run"):
        assert client.post(f"/api/hcp/{test_hcp}/stream/{path}", headers=headers).status_code == 403
