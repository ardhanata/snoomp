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
    assert "base64" not in page.text                        # fonts and logos are separate cached files
    assert page.headers["cache-control"] == "no-cache"
    again = client.get("/dashboard/coresystem/", headers={"If-None-Match": page.headers["etag"]})
    assert again.status_code == 304 and again.content == b""

    font = re.search(r'href="(assets/[^"]+\.woff2)"', page.text).group(1)
    logo = re.search(r'"(assets/logo-span\.[0-9a-f]{10}\.png)"', page.text).group(1)
    for url, kind in ((font, "font/woff2"), (logo, "image/png")):
        response = client.get("/dashboard/coresystem/" + url)
        assert response.status_code == 200 and response.headers["content-type"] == kind
        assert "immutable" in response.headers["cache-control"]
    for bad in ("assets/../routes.py", "assets/index.html", "assets/logo-span.0000000000.png", "assets/%2e%2e%2fschema.py"):
        assert client.get("/dashboard/coresystem/" + bad).status_code == 404

    data = client.get("/dashboard/coresystem/api/data")
    assert data.status_code == 200
    assert "data" in data.json()
    assert client.get("/dashboard/coresystem/api/data", params={"since": -1}).status_code == 422

    assert client.get("/dashboard/coresystem/api/trend", params={"from": 10, "to": 20}).status_code == 200
    assert client.get("/dashboard/coresystem/api/trend", params={"from": 20, "to": 10}).status_code == 400
    assert client.get("/dashboard/coresystem/api/trend", params={"from": 10, "to": 20, "cfrom": 5}).status_code == 400


# -- live recording ---------------------------------------------------------
import re
import threading

from app.coresystem.service import live_samples

H0 = T0 / 1000 + 3 * 3600          # 2026-11-01 03:00 WIB, in epoch seconds


def test_live_samples_accumulate_per_hour_and_day(engine):
    store = PgWarehouse(engine)
    members = [(201, "SPAN"), (202, "SPAN")]
    store.record_live([(201, "cpu", 10.0, H0 + 60), (202, "cpu", 30.0, H0 + 60)], members)
    store.record_live([(201, "cpu", 20.0, H0 + 120), (201, "disk", 85.0, H0 + 120), (202, "disk", 40.0, H0 + 120)], members)

    with engine.connect() as db:
        row = db.execute(text("SELECT total, samples, min, max, src FROM coresystem.fact_server "
                              "WHERE level = 'h' AND resid = 201 AND metric = 'cpu'")).one()
        assert tuple(row) == (30.0, 2, 10.0, 20.0, "l")
        day = db.execute(text("SELECT (extract(epoch FROM ts) * 1000)::bigint FROM coresystem.fact_server "
                              "WHERE level = 'd' AND resid = 201 AND metric = 'cpu'")).scalar()
    assert day == T0                                           # midnight WIB

    trend = store.query(T0, T0 + 6 * 3600 * 1000, ["SPAN"])
    hour = int(H0 * 1000)
    assert trend["series"]["cpu"]["SPAN"] == [[hour, 20.0, 30.0]]  # (10+30+20)/3
    assert trend["series"]["disk"]["SPAN"] == [[hour, 40.0, 40.0]]  # 85% server left out


def test_live_never_changes_archive_and_archive_replaces_live(engine, tmp_path):
    store = PgWarehouse(engine)
    folder = tmp_path / "import"
    folder.mkdir()
    hour = int(H0 * 1000)
    store.record_live([(301, "mem", 50.0, H0 + 60), (301, "mem", 50.0, H0 + 7200)], [(301, "MPN")])
    write(folder / "a.csv", "level,system,resid,metric,ts,total,samples,min,max",
          [("h", "MPN", 301, "mem", hour, 400, 10, 30, 50)])
    store.import_folder(str(folder))
    with engine.connect() as db:
        rows = db.execute(text("SELECT ts, total, samples, src FROM coresystem.fact_server "
                               "WHERE level = 'h' AND resid = 301 ORDER BY ts")).all()
    # The live row in the archived hour and its neighbour within one hour are replaced; the later one stays.
    assert [(r.total, r.samples, r.src) for r in rows] == [(400.0, 10, "a"), (50.0, 1, "l")]

    store.record_live([(301, "mem", 90.0, H0 + 30)], [(301, "MPN")])
    with engine.connect() as db:
        archived = db.execute(text("SELECT total, samples FROM coresystem.fact_server "
                                   "WHERE level = 'h' AND resid = 301 AND ts = to_timestamp(:t)"), {"t": H0}).one()
    assert tuple(archived) == (400.0, 10)


class FakeCollector:
    def __init__(self):
        self.lock = threading.Lock()
        self.server_type = re.compile("^(linux|windows)", re.I)
        self.systems = [("GAJIWEB", ["1", "2", "3", "4"])]
        self.items = {i: {"TYPE": "Linux"} for i in "1234"}
        self.items["4"]["MANAGED"] = "false"
        self.restored = set()
        mon = lambda **kw: {"availability": "up", "type": "Linux", "managed": True, "cpu": 5.0, "mem": 6.0, "disk": 7.0,
                            "seen": {"cpu": 100, "mem": 100, "disk": 100}, **kw}
        self.metrics = {
            "1": (100, mon()),
            "2": (100, mon(availability="down")),
            "3": (100, mon(type="Oracle-DB")),            # not a disk type
            "4": (100, mon()),                             # unmanaged
        }

    def is_unmanaged(self, resource_id):
        return self.items[resource_id].get("MANAGED") == "false"


def test_live_samples_selection():
    collector = FakeCollector()
    config = {"diskMonitorTypes": ["Linux", "Windows"]}
    samples, members, seen = live_samples(collector, config, {})
    assert sorted(samples) == [(1, "cpu", 5.0, 100), (1, "disk", 7.0, 100), (1, "mem", 6.0, 100),
                               (3, "cpu", 5.0, 100), (3, "mem", 6.0, 100)]
    assert sorted(members) == [(1, "GAJIWEB"), (2, "GAJIWEB"), (3, "GAJIWEB")]
    # Nothing new since the last recording: a carried-over value is not recorded twice.
    assert live_samples(collector, config, seen)[0] == []
    # Values loaded from state.json after a restart were recorded before it.
    collector.restored = {"1", "3"}
    assert live_samples(collector, config, {})[0] == []


def test_disk_level_keeps_a_fixed_server_set(engine, tmp_path):
    store = PgWarehouse(engine)
    folder = tmp_path / "import"
    folder.mkdir()
    day = 24 * HOUR
    t1 = T0 + day
    rows = [
        ("d", "SPAN", 1, "disk", T0, 500, 10, 0, 0), ("d", "SPAN", 1, "disk", t1, 520, 10, 0, 0),   # 50 -> 52
        ("d", "SPAN", 2, "disk", T0, 700, 10, 0, 0), ("d", "SPAN", 2, "disk", t1, 850, 10, 0, 0),   # 70 -> 85, stays in
        ("d", "SPAN", 3, "disk", T0 + 5 * day, 100, 10, 0, 0),                                    # appears later, left out
        ("d", "SPAN", 4, "disk", T0, 900, 10, 0, 0), ("d", "SPAN", 4, "disk", t1, 910, 10, 0, 0),   # starts at 90%, left out
    ]
    write(folder / "disk.csv", "level,system,resid,metric,ts,total,samples,min,max", rows)
    store.import_folder(str(folder))
    level = store.disk_level(T0, T0 + 5 * day, ["SPAN", "MPN"], "d")
    # Starting average of servers 1 and 2 is 60%; then 60 + mean(+2, +15) = 68.5%, highest 85%.
    assert level["SPAN"] == [[T0, 60.0, 70.0], [t1, 68.5, 85.0]]
    assert level["MPN"] == []
    # A later period picks its own server set at its own start: server 2 is above 80% there.
    assert store.disk_level(t1, t1, ["SPAN"], "d")["SPAN"] == [[t1, 52.0, 52.0]]


# -- alarm delay ------------------------------------------------------------
from app.coresystem import engine as cs_engine


def test_problems_show_only_after_alarm_delay(tmp_path, monkeypatch):
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(cs_engine.time, "time", lambda: clock["now"])
    items = {"7": {"RESOURCEID": "7", "DISPLAYNAME": "APP1", "TYPE": "Linux", "AVAILABILITYSTATUS": "down", "HEALTHSTATUS": "critical"},
             "8": {"RESOURCEID": "8", "DISPLAYNAME": "APP2", "TYPE": "Linux", "AVAILABILITYSTATUS": "up", "HEALTHSTATUS": "warning"},
             "9": {"RESOURCEID": "9", "DISPLAYNAME": "APP3", "TYPE": "Linux", "AVAILABILITYSTATUS": "up", "HEALTHSTATUS": "clear"}}
    monkeypatch.setattr(cs_engine, "group_monitors", lambda api, gid, visited: list(items.values()))
    config = {"systems": [{"name": "SPAN", "groupIds": [1]}], "serverTypePattern": "^linux",
              "diskMonitorTypes": ["Linux"], "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), None)

    def state():
        collector.refresh_status()
        with collector.lock:
            card = cs_engine.build_snapshot(config, collector.merged())["systems"][0]
        return card["down"], card["critical"], card["warning"]

    assert state() == (0, 0, 0)                 # down and warning just started: nothing shown yet
    clock["now"] += 9 * 60
    assert state() == (0, 0, 0)
    clock["now"] += 2 * 60                      # 11 minutes: both shown
    assert state() == (1, 1, 1)
    items["7"].update(AVAILABILITYSTATUS="up", HEALTHSTATUS="clear")
    items["8"].update(HEALTHSTATUS="critical")  # warning turned critical: the timer keeps running
    assert state() == (0, 1, 0)
    items["7"].update(AVAILABILITYSTATUS="down")  # recovered then down again: the timer starts over
    clock["now"] += 60
    assert state() == (0, 1, 0)

    # Option kept for those who want a sign right away: pending problems show as warnings.
    collector.alarm_pending_as = "warning"
    assert state() == (0, 1, 1)


def test_live_disk_level_ignores_servers_missing_after_restart(tmp_path):
    config = {"systems": [], "serverTypePattern": "^linux", "diskMonitorTypes": ["Linux"],
              "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), None)
    collector.systems = [("SAKTI", ["1", "2", "3"])]
    collector.history = [
        {"t": 1, "systems": {}, "disk": {"1": 30.0, "2": 70.0, "3": 90.0}},   # server 3 starts above 80%: left out
        {"t": 2, "systems": {}, "disk": {"1": 31.0, "2": 70.0, "3": 91.0}},
        {"t": 3, "systems": {}, "disk": {"1": 31.0}},                         # right after a restart: server 2 not read yet
        {"t": 4, "systems": {}, "disk": {"1": 31.0, "2": 71.0}},
    ]
    level = collector.live_disk_level()
    # Start 50% (servers 1 and 2); server 2 missing at t=3 does not pull the average to 31%.
    assert level["SAKTI"] == [[1, 50.0, 70.0], [2, 50.5, 70.0], [3, 51.0, 31.0], [4, 51.0, 71.0]]


def test_live_history_waits_until_every_disk_is_read(tmp_path, monkeypatch):
    clock = {"now": 2_000_000.0}
    monkeypatch.setattr(cs_engine.time, "time", lambda: clock["now"])
    config = {"systems": [], "serverTypePattern": "^(linux|windows)", "diskMonitorTypes": ["Linux"],
              "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), None)
    collector.start = lambda: None
    up = lambda i, kind="Linux", state="up": {"RESOURCEID": i, "DISPLAYNAME": i, "TYPE": kind, "AVAILABILITYSTATUS": state, "HEALTHSTATUS": "clear"}
    collector.items = {"1": up("1"), "2": up("2"), "3": up("3", state="down"), "4": up("4", kind="Windows 2016")}
    collector.systems = [("SPAN", ["1", "2", "3", "4"])]
    monitor = lambda i: {"id": i, "name": i, "type": "Linux", "managed": True, "availability": "up", "health": "clear",
                         "cpu": 5.0, "mem": 5.0, "swap": 0.0, "disk": 40.0, "seen": {"cpu": clock["now"], "mem": clock["now"], "disk": clock["now"]}}

    clock["now"] += 30
    collector.metrics = {"1": (clock["now"], monitor("1"))}
    collector.attempted = {"1": clock["now"]}
    collector.record_history()
    assert collector.history == [] and collector.waiting_for_disks() == {"SPAN": 1}   # server 2 not read yet

    clock["now"] += 30
    collector.metrics["2"] = (clock["now"], monitor("2"))
    collector.attempted["2"] = clock["now"]                                           # 3 is down, 4 is not a disk type
    collector.metrics["3"] = (clock["now"], {**monitor("3"), "availability": "down", "disk": None})
    collector.metrics["4"] = (clock["now"], {**monitor("4"), "type": "Windows 2016"})
    collector.record_history()
    assert len(collector.history) == 1 and collector.warm
    assert collector.history[0]["disk"] == {"1": 40.0, "2": 40.0}


def test_live_history_stops_waiting_after_the_limit(tmp_path, monkeypatch):
    clock = {"now": 3_000_000.0}
    monkeypatch.setattr(cs_engine.time, "time", lambda: clock["now"])
    config = {"systems": [], "serverTypePattern": "^linux", "diskMonitorTypes": ["Linux"],
              "diskAboveExclusive": 0, "diskBelowExclusive": 80, "warmupSeconds": 600}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), None)
    collector.items = {"1": {"RESOURCEID": "1", "TYPE": "Linux", "AVAILABILITYSTATUS": "up", "HEALTHSTATUS": "clear"}}
    collector.systems = [("SPAN", ["1"])]
    collector.record_history()
    assert not collector.warm
    clock["now"] += 601
    collector.record_history()
    assert collector.warm                      # gives up waiting; normal coverage rules apply again


def test_live_disk_level_keeps_older_points_without_per_server_data(tmp_path):
    config = {"systems": [], "serverTypePattern": "^linux", "diskMonitorTypes": ["Linux"],
              "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), None)
    collector.systems = [("MPN", ["1"])]
    collector.history = [
        {"t": 1, "systems": {"MPN": {"disk": 12.0, "diskMax": 20.0}}},           # written by an older version
        {"t": 2, "systems": {"MPN": {"disk": 12.5, "diskMax": 20.0}}, "disk": {"1": 12.5}},
    ]
    assert collector.live_disk_level()["MPN"] == [[1, 12.0, 20.0], [2, 12.5, 12.5]]


# -- restart and payload size -------------------------------------------------
class NoWarehouse:
    def info(self):
        return None


def test_restart_shows_last_state_until_fresh_values_arrive(tmp_path, monkeypatch):
    clock = {"now": 4_000_000.0}
    monkeypatch.setattr(cs_engine.time, "time", lambda: clock["now"])
    items = {"7": {"RESOURCEID": "7", "DISPLAYNAME": "APP1", "TYPE": "Linux", "AVAILABILITYSTATUS": "down", "HEALTHSTATUS": "critical"},
             "8": {"RESOURCEID": "8", "DISPLAYNAME": "APP2", "TYPE": "Linux", "AVAILABILITYSTATUS": "up", "HEALTHSTATUS": "clear"}}
    monkeypatch.setattr(cs_engine, "group_monitors", lambda api, gid, visited: list(items.values()))
    config = {"systems": [{"name": "SPAN", "groupIds": [1]}], "serverTypePattern": "^linux", "metricExpireSeconds": 900,
              "diskMonitorTypes": ["Linux"], "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    history = str(tmp_path / "history.json")
    first = cs_engine.Collector(None, config, history, NoWarehouse())
    assert first.payload("")["data"] is None             # nothing saved yet: nothing to show
    first.refresh_status()
    first.metrics["8"] = (clock["now"], {**cs_engine.parse_monitor(items["8"]), "cpu": 42.0,
                                         "seen": {"cpu": clock["now"]}})
    first.save_state(force=True)

    clock["now"] += 2 * 3600                              # down for two hours, longer than metricExpireSeconds
    second = cs_engine.Collector(None, config, history, NoWarehouse())
    payload = second.payload("")
    card = payload["data"]["systems"][0]
    assert payload["stale"] and card["cpuAvg"] == 42.0   # last values right away, marked as old
    assert second.coverage() == (0, 2)                   # but not counted as fresh
    assert second.disk_per_server() == {}
    # APP1 was already down for two hours: red right away, no new ten-minute wait.
    second.refresh_status()
    card = second.payload("")["data"]["systems"][0]
    assert card["down"] == 1 and not second.payload("")["stale"]

    (tmp_path / "state.json").write_text("{broken")
    assert cs_engine.Collector(None, config, history, NoWarehouse()).payload("")["data"] is None


def test_payload_sends_history_only_when_it_changed(tmp_path):
    config = {"systems": [], "serverTypePattern": "^linux", "diskMonitorTypes": ["Linux"],
              "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), NoWarehouse())
    collector.history = [{"t": 5, "systems": {}, "disk": {}}, {"t": 9, "systems": {}, "disk": {}}]
    full = collector.payload("")
    assert full["historyLast"] == 9 and len(full["history"]) == 2 and "liveDiskLevel" in full
    same = collector.payload("", 9)
    assert "history" not in same and "liveDiskLevel" not in same
    assert len(collector.payload("", 5)["history"]) == 2


def test_data_is_gzipped(client, monkeypatch):
    monkeypatch.setattr(service, "payload", lambda since=None: {"data": None, "history": [{"t": t} for t in range(500)]})
    response = client.get("/dashboard/coresystem/api/data", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert len(response.json()["history"]) == 500
    plain = client.get("/dashboard/coresystem/api/data", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and len(plain.json()["history"]) == 500


def test_last_values_stay_when_appman_stops_answering(tmp_path, monkeypatch):
    clock = {"now": 5_000_000.0}
    monkeypatch.setattr(cs_engine.time, "time", lambda: clock["now"])
    items = {"8": {"RESOURCEID": "8", "DISPLAYNAME": "APP2", "TYPE": "Linux", "AVAILABILITYSTATUS": "up", "HEALTHSTATUS": "clear"},
             "9": {"RESOURCEID": "9", "DISPLAYNAME": "APP3", "TYPE": "Linux", "AVAILABILITYSTATUS": "up", "HEALTHSTATUS": "clear"}}
    monkeypatch.setattr(cs_engine, "group_monitors", lambda api, gid, visited: list(items.values()))
    config = {"systems": [{"name": "SPAN", "groupIds": [1]}], "serverTypePattern": "^linux", "metricExpireSeconds": 900,
              "diskMonitorTypes": ["Linux"], "diskAboveExclusive": 0, "diskBelowExclusive": 80}
    collector = cs_engine.Collector(None, config, str(tmp_path / "history.json"), NoWarehouse())
    collector.refresh_status()
    metric = lambda value: {**cs_engine.parse_monitor(items["8"]), "cpu": value, "seen": {"cpu": clock["now"]}}
    collector.metrics = {"8": (clock["now"], metric(40.0)), "9": (clock["now"], metric(20.0))}
    clock["now"] += 3600                                  # nothing answered for an hour
    payload = collector.payload("")
    assert payload["stale"] and payload["data"]["systems"][0]["cpuAvg"] == 30.0
    assert collector.coverage() == (0, 2)                 # still not fresh for history
    collector.metrics["9"] = (clock["now"], metric(20.0))  # others answer again, server 8 does not
    clock["now"] += 1000
    collector.metrics["9"] = (clock["now"], metric(20.0))
    assert collector.payload("")["data"]["systems"][0]["cpuAvg"] == 20.0   # server 8 expired
