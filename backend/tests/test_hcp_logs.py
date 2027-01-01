"""Access logs of HCP: reading the package, and what the page shows from it."""
import datetime
import gzip
import io
import tarfile
import time
import zipfile
from collections import Counter

import httpx
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.hcp_stream  # noqa: F401 — registers its tables
from app.database import Base
from app.models.hcp import HcpTenant
from app.models.hcp_stream import HcpLogIngestJob, HcpNodeMetric, HcpStreamAggregate, HcpSyntheticProbeResult
from app.services import hcp_log_service as logs
from app.services import retention
from app.services.hcp_stream_service import (
    get_stream_investigation_insights, get_stream_overview, get_traffic_by_bucket,
)

MB = 1024 ** 2
WIB = datetime.timezone(datetime.timedelta(hours=7))


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr("app.database.SessionLocal", Session)
    monkeypatch.setattr("app.database.engine", engine)
    db = Session()
    db.add(HcpTenant(id="h", name="hcp", host="admin.hcp", username="u", password="p", is_cluster=True, metrics_cache={
        "namespaces": [{"tenant_name": "ben", "name": n} for n in ("dokumen", "backup")]}))
    db.commit()
    return db


def line(hours_ago=2.0, ip="10.1.1.5", user="app", request="GET /dokumen/a HTTP/1.1", status=200, size=MB,
         target="ben@hs3", ms=100):
    when = datetime.datetime.now(WIB) - datetime.timedelta(hours=hours_ago)
    return f'{ip} - {user} [{when:%d/%b/%Y:%H:%M:%S %z}] "{request}" {status} {size} {target} {ms}'


def tar(files, mode="w:xz"):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode=mode) as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return data.getvalue()


def package(lines, **extra):
    access = tar({"http_gateway_request/1.log.0": gzip.compress("\n".join(lines).encode()),
                  "mapi_gateway_request/1.log.0": line(request="GET /mapi/tenants HTTP/1.1", target="-").encode(),
                  "admin_request/1.log.0": line(request="GET /console HTTP/1.1", target="-").encode()})
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("logs/101.tar.xz", tar({"101/access.tar.xz": access}))
        for name, content in extra.items():
            archive.writestr(name.replace("__", "."), content)
    data.seek(0)
    return data


def ingest(db, lines):
    traffic = logs.read_package(package(lines), logs._known_buckets(db.get(HcpTenant, "h")))
    logs.store(db, "h", traffic)
    db.add(HcpLogIngestJob(hcp_id="h", status="completed", records_processed=traffic.records,
                           findings=traffic.findings()))
    db.commit()
    return traffic


# The records are the examples of the hcplogs documentation.
@pytest.mark.parametrize("record,tenant,bucket,path", [
    ('192.168.0.110 - filesUser [08/Dec/2015:07:29:05 +0100] "GET /rest/files/testfile/1.1" 200 1024 files.aw21 9',
     "aw21", "files", "/rest/files/testfile/1.1"),
    ('192.168.0.220 - swiftuser [07/Dec/2015:21:14:38 +0100] "GET /swift/v1/swifttest/test1?limit=10000 HTTP/1.1" '
     '200 530000 test1.swifttest 5750', "swifttest", "test1", "/swift/v1/swifttest/test1"),
    ('192.168.0.43 - s3user [08/Dec/2015:07:28:44 +0100] "GET /73-created-01?prefix=&max-keys=1000 HTTP/1.1" '
     '200 575 xyz@hs3 166', "xyz", "73-created-01", "/73-created-01"),
])
def test_documented_records(record, tenant, bucket, path):
    parsed = logs.parse_record(record)
    assert (parsed["tenant_name"], parsed["namespace_name"], parsed["path"]) == (tenant, bucket, path)


def test_record_fields():
    parsed = logs.parse_record(
        '10.0.0.1 - - [08/Dec/2015:07:28:44 +0700] "PUT /b/my file?X-Amz-Signature=secret HTTP/1.1" 413 - xyz@hs3 166')
    assert parsed["time"] == datetime.datetime(2015, 12, 8, 0, 28, 44)
    assert (parsed["method"], parsed["path"], parsed["user"]) == ("PUT", "/b/my file", "")
    assert (parsed["status_code"], parsed["bytes_out"], parsed["duration_ms"]) == (413, 0, 166)
    assert logs.parse_record("not a record") is None


@pytest.mark.parametrize("path,bucket", [
    ("/", logs.BUCKET_LIST), ("/dokumen/x", "dokumen"), ("/2026/12/x.pdf", logs.UNKNOWN_BUCKET)])
def test_bucket_of_an_s3_request(path, bucket):
    assert logs._place("ben@hs3", path, {"ben": {"dokumen"}}) == ("ben", bucket)


def test_percentiles():
    assert logs.percentile(Counter({10: 90, 5000: 10}), 0.5) == 10
    assert logs.percentile(Counter({10: 90, 5000: 10}), 0.95) == 5000
    assert logs.percentile(Counter(), 0.95) is None
    assert [logs._rounded(ms) for ms in (0, 7, 99, 123, 5750)] == [0, 7, 99, 120, 5800]


def test_traffic_counts_data_access_once(env):
    lines = ([line(20)] * 80 + [line(2, "10.1.1.6", request="GET /backup/b HTTP/1.1", ms=5000)] * 10
             + [line(request="HEAD /rest/.snoomp-probe-check HTTP/1.1", status=403)] * 7)
    for _ in range(2):   # the same package twice
        assert ingest(env, lines).records == 90
    day = get_stream_overview(env.get(HcpTenant, "h"), env, 24)["traffic"]
    assert (day["total_requests"], day["mb_out"]) == (90, 90.0)
    assert (day["p50_latency_ms"], day["p95_latency_ms"]) == (100, 5000)
    assert get_stream_overview(env.get(HcpTenant, "h"), env, 6)["traffic"]["total_requests"] == 10
    streams = get_traffic_by_bucket("h", env, 24)["streams"]
    assert [(s["tenant_name"], s["namespace_name"], s["total_requests"]) for s in streams] == [
        ("ben", "dokumen", 80), ("ben", "backup", 10)]


def test_findings(env):
    ingest(env, [line(request=f"PUT /backup/{i} HTTP/1.1", status=403, size=0, user="siti") for i in range(60)]
           + [line(request="PUT /backup/besar HTTP/1.1", status=413, size=0)]
           + [line(ms=100, size=MB)] * 3 + [line(ms=4000, size=8 * MB, request="GET /dokumen/lama HTTP/1.1")])
    found = get_stream_investigation_insights(env.get(HcpTenant, "h"), env, 24)
    assert {"status_code": 413, "path": "/backup/besar", "user_name": "app", "count": 1}.items() <= next(
        e for e in found["errors"] if e["status_code"] == 413).items()
    refused = [e for e in found["errors"] if e["status_code"] == 403]
    assert [(e["user_name"], e["namespace_name"], e["count"]) for e in refused] == [("siti", "backup", 60)]
    slowest = found["slowest"][0]
    assert (slowest["path"], slowest["duration_ms"], slowest["mb_per_sec"]) == ("/dokumen/lama", 4000, 2.0)
    assert found["top_clients"][0]["errors"] == 61


def test_damaged_and_unknown_content_is_reported():
    traffic = logs.read_package(package([line(), "something else"], rusak__tar__xz=b"no archive"), {})
    assert (traffic.records, traffic.unreadable, traffic.broken_archives) == (1, 1, 1)


def test_diagnostics_record_files_and_sanitize_samples():
    bad_lines = [
        f'bad-line-{i} "GET /obj/key?X-Amz-Signature=supersecret{i} extra=leak HTTP/1.1" Authorization: Bearer topsecret{i}\n'
        for i in range(7)
    ]
    traffic = logs.read_package(package(bad_lines, notes__txt=b"ignored"), {})
    assert traffic.unreadable == 7
    assert traffic.matched_file_count == 1
    assert traffic.skipped_file_count >= 1
    assert any("http_gateway_request/1.log.0" in f for f in traffic.matched_files)
    assert any("notes.txt" in f for f in traffic.skipped_files)
    assert len(traffic.unreadable_samples) == logs.MAX_SAMPLES_PER_FILE
    for _src, sample in traffic.unreadable_samples:
        assert "supersecret" not in sample
        assert "leak" not in sample
        assert "topsecret" not in sample
        assert "?..." in sample

    # Verify global sample cap across multiple files (max 5 total, max 2 per file)
    multi = logs.Traffic({})
    for idx in range(4):
        for j in range(3):
            multi.add_line(f"unknown {idx}-{j}?token=secret", source=f"file-{idx}.log")
    assert len(multi.unreadable_samples) == logs.MAX_UNREADABLE_SAMPLES
    assert all("secret" not in s for _, s in multi.unreadable_samples)

    # Verify head+tail preservation on long lines, URL userinfo & control-char redaction
    long_line = "START " + ("x" * 500) + " https://alice:pw@example.internal/p\r\nTAIL_TOKEN_END"
    sanitized = logs._sanitize_sample(long_line)
    assert sanitized.startswith("START ")
    assert sanitized.endswith("TAIL_TOKEN_END")
    assert "pw@" not in sanitized
    assert "\r" not in sanitized and "\n" not in sanitized


@pytest.fixture
def hcp_server(monkeypatch):
    server = {"ready": False, "calls": [], "package": package([line()] * 5).getvalue(), "download": 200, "drop": {},
              "refuse": False, "prepares": True, "cancel": 200}

    def handle(request):
        server["calls"].append(request.url.path)
        if server["drop"].get(request.url.path, 0) > 0:
            server["drop"][request.url.path] -= 1
            raise httpx.ConnectTimeout("")
        if request.method == "POST" and request.url.path == "/mapi/logs":
            assert "cancel" in request.url.params
            server["calls"].append("cancel")
            server["ready"] = False
            return httpx.Response(server["cancel"], headers={"x-hcp-errormessage": "busy"})
        if request.url.path == "/mapi/logs":
            return httpx.Response(200, json={"readyForStreaming": server["ready"]})
        body = request.content.decode()
        if request.url.path == "/mapi/logs/prepare":
            if "<logPrepare><startDate>" not in body or server["refuse"]:
                return httpx.Response(400, headers={"x-hcp-errormessage": "Invalid request"})
            server["ready"] = server["prepares"]
            return httpx.Response(200)
        assert "<content>ACCESS</content></logDownload>" in body
        return httpx.Response(server["download"], content=server["package"], headers={"x-hcp-errormessage": "busy"})

    monkeypatch.setattr(logs, "_client", lambda hcp, timeout: httpx.AsyncClient(
        base_url="https://h", transport=httpx.MockTransport(handle)))
    return server


def _finish(db):
    for _ in range(200):
        db.expire_all()
        job = logs.latest_job(db, "h")
        if job.status not in logs.ACTIVE:
            return job
        time.sleep(0.02)
    raise AssertionError("the ingest did not finish")


def test_ingest_runs_in_the_background(env, hcp_server):
    logs.start(env, env.get(HcpTenant, "h"))
    job = _finish(env)
    assert (job.status, job.records_processed, job.error_message) == ("completed", 5, None)
    calls = hcp_server["calls"]
    assert calls.index("/mapi/logs/prepare") < calls.index("/mapi/logs/download") < calls.index("cancel")
    assert calls.count("cancel") == 1 and job.findings["package"] is None


def test_a_package_from_elsewhere_is_left_alone(env, hcp_server):
    hcp_server["ready"] = True
    logs.start(env, env.get(HcpTenant, "h"))
    job = _finish(env)
    assert job.status == "failed" and "not from Snoomp" in job.error_message
    assert set(hcp_server["calls"]) == {"/mapi/logs"}


@pytest.mark.parametrize("status,findings", [
    ("completed", {"errors": [], "slowest": []}),                     # read before packages were recorded
    ("failed", {"package": {"first_day": "2026-12-23"}}),             # cut off by a restart
])
def test_own_old_package_is_replaced(env, hcp_server, status, findings):
    env.add(HcpLogIngestJob(hcp_id="h", status=status, findings=findings,
                            started_at=datetime.datetime.utcnow() - datetime.timedelta(days=1)))
    env.add(HcpLogIngestJob(hcp_id="h", status="failed", error_message="HCP did not answer",
                            started_at=datetime.datetime.utcnow() - datetime.timedelta(hours=1)))
    env.commit()
    hcp_server["ready"] = True
    logs.start(env, env.get(HcpTenant, "h"))
    assert _finish(env).status == "completed"
    calls = [c for c in hcp_server["calls"] if c != "/mapi/logs"]
    assert calls == ["cancel", "/mapi/logs/prepare", "/mapi/logs/download", "cancel"]


def test_figures_are_kept_if_the_package_cannot_be_removed(env, hcp_server):
    hcp_server["cancel"] = 500
    logs.start(env, env.get(HcpTenant, "h"))
    job = _finish(env)
    assert (job.status, job.records_processed) == ("completed", 5)
    assert job.error_message == "HCP did not remove the prepared logs: busy (HTTP 500)"
    assert job.findings["package"]   # so that the next ingest removes it


def test_incomplete_earlier_days_are_left_out():
    today = datetime.datetime.now(WIB).date()
    lines = [line(0)] * 3 + [line(24 * 5)] * 4
    assert logs.read_package(package(lines), {}, today).records == 3
    assert logs.read_package(package(lines), {}).records == 7


def test_failed_download_is_explained(env, hcp_server):
    hcp_server["download"] = 500
    logs.start(env, env.get(HcpTenant, "h"))
    job = _finish(env)
    assert (job.status, job.error_message) == ("failed", "The download did not start: busy (HTTP 500)")


@pytest.mark.parametrize("path", ["/mapi/logs", "/mapi/logs/prepare", "/mapi/logs/download"])
def test_a_dropped_connection_does_not_end_the_ingest(env, hcp_server, monkeypatch, path):
    monkeypatch.setattr(logs, "POLL_SECONDS", 0.01)
    hcp_server["drop"] = {path: 2}
    logs.start(env, env.get(HcpTenant, "h"))
    job = _finish(env)
    assert (job.status, job.records_processed, job.error_message) == ("completed", 5, None)
    assert hcp_server["calls"].count(path) >= 3


def test_refused_and_ignored_requests_end_soon(env, hcp_server, monkeypatch):
    monkeypatch.setattr(logs, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(logs, "IDLE_PATIENCE", datetime.timedelta(seconds=0.05))
    hcp_server["prepares"] = False
    logs.start(env, env.get(HcpTenant, "h"))
    assert _finish(env).error_message == "HCP did not start the log preparation"
    hcp_server["refuse"] = True
    logs.start(env, env.get(HcpTenant, "h"))
    assert _finish(env).error_message == "HCP did not prepare the logs: Invalid request (HTTP 400)"


def test_unreachable_hcp_is_explained(env, hcp_server, monkeypatch):
    monkeypatch.setattr(logs, "CONNECT_PATIENCE", datetime.timedelta(0))
    hcp_server["drop"] = {"/mapi/logs": 99}
    logs.start(env, env.get(HcpTenant, "h"))
    assert _finish(env).error_message == "HCP (h:443) did not answer (log status)"


def test_only_one_ingest_at_a_time_and_restart(env, monkeypatch):
    monkeypatch.setattr(logs, "_run", lambda *a: None)
    first = logs.start(env, env.get(HcpTenant, "h"))
    assert logs.start(env, env.get(HcpTenant, "h")).id == first.id
    logs._running.clear()   # what a restart does
    assert logs.latest_job(env, "h").status == "failed"
    assert logs.start(env, env.get(HcpTenant, "h")).id != first.id
    logs._running.clear()


def test_a_job_that_ends_during_the_query_is_not_interrupted(env, monkeypatch):
    monkeypatch.setattr(logs, "_run", lambda *a: None)
    job = logs.start(env, env.get(HcpTenant, "h"))

    class EndsWhileReading:
        def __getattr__(self, name):
            return getattr(env, name)

        def query(self, *a):
            result = env.query(*a).filter(HcpLogIngestJob.id == job.id).all()
            logs._running.discard(job.id)
            return type("Q", (), {"filter": lambda self, *a: result})()

    logs._close_interrupted(EndsWhileReading(), "h")
    assert job.status == "preparing"


def _at(hour):
    return datetime.datetime.now(WIB).replace(hour=hour, minute=0, second=0, microsecond=0)


def _job(env, status, hour, error=None):
    env.add(HcpLogIngestJob(hcp_id="h", status=status, error_message=error,
                            started_at=_at(hour).astimezone(datetime.timezone.utc).replace(tzinfo=None)))
    env.commit()


@pytest.mark.parametrize("jobs,starts", [
    ([], 1), ([("completed", 1)], 1), ([("failed", 2)], 1), ([("completed", 2)], 0),
    ([("failed", 2), ("completed", 3)], 0),
])
def test_daily_read_starts_until_one_succeeded(env, monkeypatch, jobs, starts):
    env.add(HcpTenant(id="t", name="one tenant", host="x", username="u", password="p", is_cluster=False))
    env.add(HcpTenant(id="off", name="off", host="x", username="u", password="p", is_cluster=True, enabled=False))
    for job in jobs:
        _job(env, *job)
    started = []
    monkeypatch.setattr(logs, "start", lambda db, hcp: started.append(hcp.id))
    logs.read_daily(_at(4))
    assert started == ["h"] * starts


@pytest.mark.parametrize("jobs,expected", [
    ([("completed", 3)], None),
    ([("failed", 2, "a"), ("failed", 4, "HCP did not answer (log status)")], "HCP did not answer (log status)"),
    ([], "The read did not start"),
])
def test_one_warning_if_every_daily_read_failed(env, monkeypatch, jobs, expected):
    sent, other = [], []
    monkeypatch.setattr("app.notifications.discord.notify_status_change", lambda **k: sent.append(k))
    monkeypatch.setattr("app.services.notification_service.notify_default_channels", lambda *a: other.append(a[1:]))
    for job in jobs:
        _job(env, *job)
    logs.check_daily(_at(6))
    if expected is None:
        assert not sent and not other
    else:
        assert [s["error"] for s in sent] == [f"Snoomp did not read the access logs today. {expected}"]
        assert sent[0]["new_status"] == "warning" and other[0][1] == "HCP access logs: hcp"


def test_days_are_those_of_hcp_and_not_of_the_container(env, hcp_server, monkeypatch):
    """At 02:00 WIB it is still yesterday in UTC."""
    class Night(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime(2026, 12, 25, 2, 0, tzinfo=WIB).astimezone(tz)

    asked = []
    monkeypatch.setattr(logs.datetime, "datetime", Night)
    monkeypatch.setattr(logs, "_prepare_body", lambda a, b: asked.append((a.isoformat(), b.isoformat())) or "x")
    logs.start(env, env.get(HcpTenant, "h"))
    _finish(env)
    assert asked == [("2026-12-24", "2026-12-25")]


def test_scheduled_hours():
    from apscheduler.triggers.cron import CronTrigger

    trigger = CronTrigger(hour=",".join(map(str, logs.DAILY_HOURS)), minute=0, timezone=logs.WIB)
    at, found = datetime.datetime(2026, 12, 24, 12, tzinfo=datetime.timezone.utc), []
    for _ in range(4):
        at = trigger.get_next_fire_time(None, at) + datetime.timedelta(seconds=1)
        found.append(at.astimezone(datetime.timezone.utc).strftime("%d %H:%M"))
    assert found == ["24 19:00", "24 20:00", "24 21:00", "25 19:00"]


def test_history_is_kept_14_and_90_days(env, monkeypatch):
    monkeypatch.setattr(retention, "SessionLocal", sessionmaker(bind=env.get_bind()))
    now = datetime.datetime.utcnow()
    for days in (1, 13, 15, 40):
        at = now - datetime.timedelta(days=days)
        env.add(HcpNodeMetric(hcp_id="h", node_number=101, timestamp=at))
        env.add(HcpSyntheticProbeResult(hcp_id="h", tenant_name="t", namespace_name="n", status_code=403, timestamp=at))
    for days in (40, 89, 91):
        at = now - datetime.timedelta(days=days)
        env.add(HcpStreamAggregate(hcp_id="h", tenant_name="t", namespace_name="n", status_class="2xx",
                                   status_code=200, interval_start=at, interval_end=at))
        env.add(HcpLogIngestJob(hcp_id="h", status="completed", started_at=at))
    env.commit()
    assert retention.purge_hcp_history(now) == 6
    assert (env.query(HcpNodeMetric).count(), env.query(HcpSyntheticProbeResult).count()) == (2, 2)
    assert (env.query(HcpStreamAggregate).count(), env.query(HcpLogIngestJob).count()) == (2, 2)


def test_node_rates_are_stored_in_bytes(env, monkeypatch):
    """HCP reports them in KB per second."""
    import asyncio

    from app.services import hcp_stream_service as stream

    answer = {"nodes": {"node": [{"nodeNumber": 101, "frontEndBytesRead": 2048.0, "frontEndBytesWritten": 1024.0}]}}
    real = httpx.AsyncClient
    monkeypatch.setattr(stream.httpx, "AsyncClient", lambda **_: real(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answer))))
    asyncio.run(stream.fetch_hcp_node_statistics(env.get(HcpTenant, "h"), env))
    row = env.query(HcpNodeMetric).one()
    assert (row.frontend_bytes_read, row.frontend_bytes_written) == (2 * MB, MB)


def test_broken_archive_preserves_missing_hours(env):
    base = datetime.datetime(2026, 12, 24, 1, 0)
    for h in (1, 2, 3):
        env.add(HcpStreamAggregate(
            hcp_id="h", tenant_name="ben", namespace_name="dokumen", status_class="2xx",
            status_code=200, requests_count=10, interval_start=base.replace(hour=h),
            interval_end=base.replace(hour=h) + datetime.timedelta(hours=1),
        ))
    env.commit()
    traffic = logs.Traffic({}, None)
    traffic.broken_archives = 1
    traffic.records = 2
    traffic.first = base.replace(hour=1)
    traffic.last = base.replace(hour=3, minute=5)
    traffic.groups[(base.replace(hour=1), "ben", "dokumen", "10.0.0.1", "GET", 200)] = {
        "requests": 1, "bytes": 100, "ms": 10, "durations": Counter({10: 1})}
    traffic.groups[(base.replace(hour=3), "ben", "dokumen", "10.0.0.1", "GET", 200)] = {
        "requests": 1, "bytes": 100, "ms": 10, "durations": Counter({10: 1})}
    logs.store(env, "h", traffic)
    env.commit()
    kept_hour2 = env.query(HcpStreamAggregate).filter_by(interval_start=base.replace(hour=2)).one()
    assert kept_hour2.requests_count == 10
    assert env.query(HcpStreamAggregate).count() == 3


def test_traffic_caps_fold_overflow_into_other(monkeypatch):
    monkeypatch.setattr(logs, "MAX_GROUPS", 2)
    monkeypatch.setattr(logs, "MAX_ERRORS", 1)
    traffic = logs.Traffic({}, None)
    for i in range(5):
        traffic.add_line(line(hours_ago=2, ip=f"10.0.0.{i}", user=f"u{i}", status=403))
    assert traffic.records == 5
    assert any(logs.OTHER in k for k in traffic.groups)
    assert any(logs.OTHER in k for k in traffic.errors)
    assert sum(e["count"] for e in traffic.errors.values()) == 5


def test_archive_entry_and_uncompressed_caps_raise(monkeypatch):
    monkeypatch.setattr(logs, "MAX_ARCHIVE_ENTRIES", 1)
    with pytest.raises(logs.IngestError, match="too many files"):
        logs.read_package(package([line()]), {})

    monkeypatch.setattr(logs, "MAX_ARCHIVE_ENTRIES", 50_000)
    monkeypatch.setattr(logs, "MAX_UNCOMPRESSED_BYTES", 10)
    with pytest.raises(logs.IngestError, match="uncompressed size"):
        logs.read_package(package([line()]), {})


def test_unexpected_ingest_error_is_sanitized(env, monkeypatch):
    async def boom(hcp, job, db):
        raise RuntimeError("secret internal traceback details")

    monkeypatch.setattr(logs, "ingest", boom)
    logs.start(env, env.get(HcpTenant, "h"))
    job = _finish(env)
    assert job.status == "failed"
    assert "secret" not in job.error_message
    assert "unexpected error" in job.error_message
