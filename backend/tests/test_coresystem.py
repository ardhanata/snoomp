"""Core System dashboard: CSV import into the coresystem schema, trend query, and public routes."""
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.coresystem import routes, service
from app.coresystem.store import PgWarehouse

HOUR = 3600 * 1000
T0 = 1793466000000  # 2026-11-01 00:00 WIB


@pytest.fixture
def engine(request):
    """CORESYSTEM_TEST_DB points at a scratch database; otherwise use the testcontainers Postgres."""
    url = os.environ.get("CORESYSTEM_TEST_DB")
    eng = create_engine(url) if url else request.getfixturevalue("db_engine")
    with eng.begin() as db:
        db.execute(text("DROP SCHEMA IF EXISTS coresystem CASCADE"))
    yield eng


def write(path, header, rows):
    path.write_text(header + "\n" + "\n".join(",".join(map(str, r)) for r in rows) + "\n", encoding="utf-8")
    return path


def test_server_csv_builds_system_summary(engine, tmp_path):
    store = PgWarehouse(engine)
    header = "level,system,resid,metric,ts,total,samples,min,max"
    rows = [
        ("h", "SPAN", 101, "cpu", T0, 100, 10, 1, 20),
        ("h", "SPAN", 102, "cpu", T0, 300, 10, 5, 60),
        ("h", "SPAN", 101, "disk", T0, 500, 10, 40, 60),   # 50%: counted
        ("h", "SPAN", 102, "disk", T0, 900, 10, 85, 95),   # 90%: above 80%, excluded
        ("h", "SAKTI", 101, "cpu", T0, 100, 10, 1, 20),    # same server in a second system
    ]
    folder = tmp_path / "import"
    folder.mkdir()
    write(folder / "server.csv", header, rows)
    store.import_folder(str(folder))
    assert (folder / "server.csv.selesai").exists()

    # Importing the same rows again replaces them instead of duplicating.
    write(folder / "again.csv", header, rows)
    store.import_folder(str(folder))

    trend = store.query(T0 - HOUR, T0 + HOUR, ["SPAN", "SAKTI"])
    assert trend["granularity"]["cpu"] == "h"
    assert trend["series"]["cpu"]["SPAN"] == [[T0, 20.0, 60.0]]      # (100+300)/(10+10)
    assert trend["series"]["disk"]["SPAN"] == [[T0, 50.0, 60.0]]     # 90% server left out
    assert trend["series"]["cpu"]["SAKTI"] == [[T0, 10.0, 20.0]]
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM coresystem.fact_server")).scalar() == 4  # server 101 cpu stored once
    assert store.info() == {"from": T0, "to": T0}


def test_summary_csv_and_bad_files(engine, tmp_path):
    store = PgWarehouse(engine)
    folder = tmp_path / "import"
    folder.mkdir()
    write(folder / "summary.csv", "level,system,metric,ts,avg,min,max,servers", [("d", "MPN", "mem", T0, 31.5, 10, 70, 59)])
    write(folder / "broken.csv", "level,system;DROP TABLE x", [("h", "SPAN")])
    store.import_folder(str(folder))
    assert (folder / "summary.csv.selesai").exists()
    assert (folder / "broken.csv.gagal").exists()
    # A 30-day window reads daily rows.
    trend = store.query(T0 - 15 * 24 * HOUR, T0 + 15 * 24 * HOUR, ["MPN"])
    assert trend["series"]["mem"]["MPN"] == [[T0, 31.5, 70.0]]


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    monkeypatch.setattr(service, "trend", lambda *args: {"from": args[0], "to": args[1]})
    return TestClient(app)


def test_routes_are_public_and_validate(client):
    redirect = client.get("/dashboard/coresystem", follow_redirects=False)
    assert redirect.status_code == 308
    assert redirect.headers["location"] == "/dashboard/coresystem/"

    page = client.get("/dashboard/coresystem/")
    assert page.status_code == 200
    assert "Core System Monitoring" in page.text
    assert page.headers["cache-control"] == "no-store"

    data = client.get("/dashboard/coresystem/api/data")
    assert data.status_code == 200
    assert "data" in data.json()

    assert client.get("/dashboard/coresystem/api/trend", params={"from": 10, "to": 20}).status_code == 200
    assert client.get("/dashboard/coresystem/api/trend", params={"from": 20, "to": 10}).status_code == 400
    assert client.get("/dashboard/coresystem/api/trend", params={"from": 10, "to": 20, "cfrom": 5}).status_code == 400
