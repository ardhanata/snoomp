"""Unit tests covering audit fixes across HCP, notifications, Discord, PDF, and reports."""

import asyncio
import datetime
import gzip
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.hcp import HcpTenant
from app.models.notification import Notification
from app.notifications import discord
from app.redaction import REDACTED, reuses_channel_secret_on_new_destination
from app.reports import hcp_pdf, pdf
from app.routes import hcp as hcp_routes
from app.routes import reports as report_routes
from app.services import hcp_log_service as logs
from app.services import hcp_service
from app.services import hcp_stream_service
from app.services import notification_service
from app.services import utilization_report


class _FakeRedis:
    def __init__(self):
        self.lists: dict[str, list[bytes]] = {}

    def rpush(self, key, *vals):
        self.lists.setdefault(key, []).extend(
            v.encode("utf-8") if isinstance(v, str) else v for v in vals
        )

    def lpush(self, key, *vals):
        items = [v.encode("utf-8") if isinstance(v, str) else v for v in vals]
        self.lists.setdefault(key, [])[0:0] = list(reversed(items))

    def lrange(self, key, start, end):
        lst = self.lists.get(key, [])
        return lst[start:] if end == -1 else lst[start:end + 1]

    def ltrim(self, key, start, end):
        lst = self.lists.get(key, [])
        self.lists[key] = lst[start:] if end == -1 else lst[start:end + 1]

    def llen(self, key):
        return len(self.lists.get(key, []))

    def pipeline(self):
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, conn: _FakeRedis):
        self.conn = conn
        self.ops = []

    def lrange(self, *args):
        self.ops.append(("lrange", args))
        return self

    def ltrim(self, *args):
        self.ops.append(("ltrim", args))
        return self

    def execute(self):
        return [getattr(self.conn, name)(*args) for name, args in self.ops]


def _make_sqlite_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    return Session(), engine


def _paragraph_texts(node) -> list[str]:
    found: list[str] = []
    if hasattr(node, "text") and isinstance(node.text, str):
        found.append(node.text)
    elif isinstance(node, (list, tuple)):
        for item in node:
            found.extend(_paragraph_texts(item))
    elif hasattr(node, "_cellvalues"):
        for row in node._cellvalues:
            found.extend(_paragraph_texts(row))
    return found


def test_hcp_log_read_rejects_oversized_newlineless_stream(monkeypatch):
    monkeypatch.setattr(logs, "MAX_LINE_BYTES", 128)
    monkeypatch.setattr(logs, "MAX_UNCOMPRESSED_BYTES", 512)
    traffic = logs.Traffic({})
    payload = gzip.compress(b"A" * 600)

    with pytest.raises(logs.IngestError, match="maximum uncompressed size limit"):
        logs._read("access.log.gz", io.BytesIO(payload), traffic)


def test_hcp_log_read_counts_oversized_line_as_unreadable(monkeypatch):
    monkeypatch.setattr(logs, "MAX_LINE_BYTES", 128)
    monkeypatch.setattr(logs, "MAX_UNCOMPRESSED_BYTES", 4096)
    traffic = logs.Traffic({})
    valid = b'10.0.0.1 - app [08/Dec/2015:07:28:44 +0700] "GET /bucket/obj HTTP/1.1" 200 10 tenant@hs3 5\n'
    stream = io.BytesIO(b"X" * 200 + b"\n" + valid)

    logs._read("access.log", stream, traffic)
    assert traffic.unreadable == 1
    assert traffic.records == 1


@pytest.mark.parametrize(
    "target,path,expected",
    [
        ("tenant@hs3", "/bad%00bucket/obj", ("tenant", logs.UNKNOWN_BUCKET)),
        ("tenant@hs3", f"/{'b' * 256}/obj", ("tenant", logs.UNKNOWN_BUCKET)),
        ("tenant@hs3", "/.hidden/obj", ("tenant", logs.UNKNOWN_BUCKET)),
        ("bad/tenant@hs3", "/bucket/obj", ("(none)", logs.UNKNOWN_BUCKET)),
        (f"{'t' * 256}@hs3", "/bucket/obj", ("(none)", logs.UNKNOWN_BUCKET)),
        (".hidden.tenant@hs3", "/obj", ("(none)", logs.UNKNOWN_BUCKET)),
        (f"bucket.{'t' * 256}@hs3", "/obj", ("(none)", "bucket")),
        ("tenant@hs3", "/valid-bucket/obj", ("tenant", "valid-bucket")),
    ],
)
def test_hcp_log_place_rejects_invalid_names(target, path, expected):
    assert logs._place(target, path, {}) == expected


def test_hcp_log_parse_record_guards():
    assert logs.parse_record(
        '10.0.0.1 - - [08/Dec/2015:07:28:44 +0700] "GET /b/k\x00 HTTP/1.1" 200 10 t@hs3 5'
    ) is None
    assert logs.parse_record(
        '10.0.0.1 - - [08/Dec/2015:07:28:44 +0700] "GET /b/k" "fake HTTP/1.1" 200 10 t@hs3 5'
    ) is None
    assert logs.parse_record(
        '10.0.0.1 - - [08/Dec/2015:07:28:44 +0700] "GET /b/k HTTP/1.1" 200 10 t@hs3 5 trailing'
    ) is None
    huge_digits = "9" * 5000
    assert logs.parse_record(
        f'10.0.0.1 - - [08/Dec/2015:07:28:44 +0700] "GET /b/k HTTP/1.1" 200 {huge_digits} t@hs3 5'
    ) is None
    assert logs.parse_record(
        f'10.0.0.1 - - [08/Dec/2015:07:28:44 +0700] "GET /b/k HTTP/1.1" 200 10 t@hs3 {huge_digits}'
    ) is None
    assert logs.parse_record(
        '10.0.0.1 - - [99/Dec/2015:07:28:44 +0700] "GET /b/k HTTP/1.1" 200 10 t@hs3 5'
    ) is None


def test_generate_hcp_auth_header_does_not_passthrough_token_username():
    # The helper encodes username instead of treating it as a prebuilt HCP header.
    token = "HCP bGdyZWVu:2a9d119df47ff993b662a8ef36f9ea20"
    header = hcp_service.generate_hcp_auth_header(token, "pw")
    assert header != token
    assert header.startswith("HCP ")
    assert not header.startswith("HCP HCP ")


def test_hcp_tenant_to_dict_redacts_legacy_token_username():
    prefixed = HcpTenant(
        id="t1",
        name="legacy-1",
        host="hcp.local",
        port=9090,
        tenant_name="fin",
        username="HCP bGdyZWVu:2a9d119df47ff993b662a8ef36f9ea20",
        password_stored="secret",
    )
    colon = HcpTenant(
        id="t2",
        name="legacy-2",
        host="hcp.local",
        port=9090,
        tenant_name="fin",
        username="user:token",
        password_stored="secret",
    )
    normal = HcpTenant(
        id="t3",
        name="normal",
        host="hcp.local",
        port=9090,
        tenant_name="fin",
        username="monitor",
        password_stored="secret",
    )

    assert prefixed.to_dict(include_metrics=False)["username"] == REDACTED
    assert colon.to_dict(include_metrics=False)["username"] == REDACTED
    assert normal.to_dict(include_metrics=False)["username"] == "monitor"


@pytest.mark.parametrize("bad_host", ["hcp.local\nevil.com", "hcp.local\r\nevil.com", "fe80::1%eth0", "bad/host"])
def test_hcp_schemas_reject_invalid_host(bad_host):
    with pytest.raises(ValidationError):
        hcp_routes.HcpTenantCreateUpdate(
            name="demo", host=bad_host, username="admin", password="pw"
        )
    with pytest.raises(ValidationError):
        hcp_routes.HcpTestPayload(host=bad_host, username="admin", password="pw")


@pytest.mark.parametrize("bad_user", ["HCP b64:deadbeef", "hcp abc:123", "user:secret"])
def test_hcp_schemas_reject_token_in_username(bad_user):
    with pytest.raises(ValidationError):
        hcp_routes.HcpTenantCreateUpdate(
            name="demo", host="hcp.local", username=bad_user, password="pw"
        )
    with pytest.raises(ValidationError):
        hcp_routes.HcpTestPayload(host="hcp.local", username=bad_user, password="pw")


def test_require_same_endpoint_rejects_tls_downgrade():
    tenant = HcpTenant(host="hcp.local", port=9090, ignore_tls=False)
    hcp_routes._require_same_endpoint(tenant, "hcp.local", 9090, ignore_tls=False)

    with pytest.raises(HTTPException) as exc:
        hcp_routes._require_same_endpoint(tenant, "hcp.local", 9090, ignore_tls=True)
    assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc_host:
        hcp_routes._require_same_endpoint(tenant, "other.local", 9090, ignore_tls=False)
    assert exc_host.value.status_code == 400


def test_hcp_filter_names_and_as_str():
    raw = ["valid-1", "valid-1", ".hidden", "bad/name", "a?b", "x" * 256, "", "ok_2", "ok.3"]
    assert hcp_service._filter_names(raw, 2) == ["valid-1", "ok_2"]
    assert hcp_service._filter_names("not-a-list", 10) == []

    assert hcp_service._as_str({"nested": 1}) == ""
    assert hcp_service._as_str(["list-val"]) == ""
    assert hcp_service._as_str({"nested": 1}, "fallback") == "fallback"
    assert hcp_service._as_str("gold") == "gold"
    assert len(hcp_service._as_str("z" * 400)) == 255


@pytest.mark.asyncio
async def test_query_hcp_tenant_mapi_sanitizes_non_scalar_service_plan_and_hash_scheme():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/tenants/fin"):
            return httpx.Response(200, json={"hardQuota": "10 GB", "softQuota": 80})
        if path.endswith("/tenants/fin/statistics"):
            return httpx.Response(200, json={"storageCapacityUsed": 100})
        if path.endswith("/tenants/fin/namespaces"):
            return httpx.Response(200, json={"name": ["bucket-a"]})
        if path.endswith("/namespaces/bucket-a"):
            return httpx.Response(
                200,
                json={
                    "hardQuota": "5 GB",
                    "softQuota": 80,
                    "servicePlan": {"unexpected": "dict"},
                    "hashScheme": ["unexpected", "list"],
                },
            )
        return httpx.Response(200, json={"storageCapacityUsed": 10, "objectCount": 1})

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    with patch(
        "app.services.hcp_service.httpx.AsyncClient",
        side_effect=lambda *args, **kwargs: real_client(*args, transport=transport, **kwargs),
    ):
        result = await hcp_service.query_hcp_tenant_mapi("hcp.local", 9090, "fin", "u", "p", True)

    ns = result["namespaces"][0]
    assert ns["service_plan"] == ""
    assert ns["hash_scheme"] == ""


@pytest.mark.asyncio
async def test_get_bounded_rejects_oversized_responses():
    class _OversizedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a" * 60
            yield b"b" * 60

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/content-length":
            return httpx.Response(200, headers={"content-length": "500"}, content=b"small")
        if request.url.path == "/stream":
            return httpx.Response(200, stream=_OversizedStream())
        return httpx.Response(200, headers={"content-length": "2"}, content=b"ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="exceeded size limit"):
            await hcp_service._get_bounded(client, "https://hcp.local/content-length", {}, max_bytes=100)
        with pytest.raises(ValueError, match="exceeded size limit"):
            await hcp_service._get_bounded(client, "https://hcp.local/stream", {}, max_bytes=100)
        ok = await hcp_service._get_bounded(client, "https://hcp.local/ok", {}, max_bytes=100)
        assert ok.content == b"ok"
        assert "content-encoding" not in ok.headers


@pytest.mark.asyncio
async def test_fetch_hcp_services_statistics_caches_results(monkeypatch):
    monkeypatch.setattr(hcp_stream_service, "_services_cache", {})
    monkeypatch.setattr(hcp_stream_service, "_services_locks", {})
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(
            200,
            json={
                "services": {
                    "service": [
                        {
                            "name": "Scavenger",
                            "state": "RUNNING",
                            "performanceLevel": {"bad": True},
                            "objectsExamined": 10,
                            "objectsExaminedPerSecond": 2.5,
                            "objectsServiced": 5,
                            "objectsServicedPerSecond": 1.0,
                        }
                    ]
                }
            },
        )

    hcp = HcpTenant(id="cache-test", name="c", host="hcp.local", port=9090, username="u", password_stored="p")
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    with patch(
        "app.services.hcp_stream_service.httpx.AsyncClient",
        side_effect=lambda *args, **kwargs: real_client(*args, transport=transport, **kwargs),
    ):
        first = await hcp_stream_service.fetch_hcp_services_statistics(hcp)
        second = await hcp_stream_service.fetch_hcp_services_statistics(hcp)

    assert calls["count"] == 1
    assert first == second
    assert first[0]["name"] == "Scavenger"
    assert first[0]["performance_level"] == "NORMAL"


def test_discord_embed_sanitizes_backticks_and_clips_before_fences():
    alert = discord.DiscordAlert(
        target_name="api",
        host="api.local",
        target_type="http",
        prev_status="up",
        new_status="down",
        error="boom ```@everyone``` " + "e" * 800,
    )
    desc = alert.to_embed()["description"]
    assert desc.startswith("```")
    assert desc.endswith("```")
    inner = desc[3:-3]
    assert "`" not in inner
    assert len(inner) <= discord.MAX_ERROR_CHARS


def test_discord_build_message_enforces_max_total_embed_chars(monkeypatch):
    monkeypatch.setattr(discord, "_resolved_config", lambda: {"oncall_role_id": ""})
    alerts = [
        discord.DiscordAlert(
            target_name=f"svc-{i}-" + "n" * 200,
            host="h" * 100,
            target_type="http",
            prev_status="up",
            new_status="warning",
            error="x" * 600,
        )
        for i in range(10)
    ]
    msg = discord.build_message(alerts)
    total = sum(discord._embed_chars(e) for e in msg["embeds"])
    assert 1 <= len(msg["embeds"]) < 10
    assert total <= discord.MAX_TOTAL_EMBED_CHARS
    assert msg["allowed_mentions"] == {"parse": []}


def test_discord_flush_isolates_permanent_4xx(monkeypatch):
    fake = _FakeRedis()
    webhook = "https://discord.com/api/webhooks/123456789/abcDEF-token_123"
    monkeypatch.setattr(discord, "_redis", lambda: fake)
    monkeypatch.setattr(discord, "alerts_enabled", lambda: True)
    monkeypatch.setattr(discord, "webhook_for", lambda ch: webhook)

    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(400, text="bad"))) as client:
        err = discord._deliver(webhook, {"embeds": []}, client)
        assert isinstance(err, discord._DeliveryError)
        assert err.permanent is True
        assert discord._post(webhook, {"embeds": []}, client) is None

    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404, text="missing"))) as client:
        err_404 = discord._deliver(webhook, {"embeds": []}, client)
        assert err_404.permanent is False

    key = discord.QUEUE_KEY.format(channel="critical")
    for name in ("good-1", "bad-400", "good-2"):
        fake.rpush(
            key,
            discord.DiscordAlert(
                target_name=name,
                host="h.local",
                target_type="http",
                prev_status="up",
                new_status="down",
            ).to_json(),
        )

    def fake_post(url, payload, client=None):
        titles = [e["title"] for e in payload["embeds"]]
        if len(titles) > 1 or any("bad-400" in t for t in titles):
            return None
        return True

    monkeypatch.setattr(discord, "_post", fake_post)
    assert discord.flush() == 2
    assert fake.llen(key) == 0


def test_notification_to_dict_allow_list_hides_sensitive_and_unknown_fields():
    notif = Notification(
        id="n1",
        name="ops",
        type="ntfy",
        is_default=False,
        active=True,
        config_json={
            "ntfytopic": "secret-topic",
            "ntfyserverurl": "https://ntfy.internal",
            "gotifyserverurl": "https://gotify.internal",
            "unknownSecret": "should-not-leak",
            "smtpHost": "smtp.example.com",
            "telegramChatID": "12345",
        },
    )
    cfg = notif.to_dict()["config"]
    assert cfg["ntfytopic"] == REDACTED
    assert cfg["ntfyserverurl"] == REDACTED
    assert cfg["gotifyserverurl"] == REDACTED
    assert cfg["unknownSecret"] == REDACTED
    assert cfg["smtpHost"] == "smtp.example.com"
    assert cfg["telegramChatID"] == "12345"


def test_reuses_channel_secret_on_new_destination():
    base = {"smtpHost": "smtp.example.com", "smtpPort": 587, "smtpSecure": True, "smtpPassword": "secret"}

    assert reuses_channel_secret_on_new_destination(
        "smtp", base, "webhook", {"webhookURL": "https://evil.example", "smtpPassword": REDACTED}
    )
    assert reuses_channel_secret_on_new_destination(
        "smtp", base, "smtp", {"smtpHost": "other.example.com", "smtpPassword": REDACTED}
    )
    assert reuses_channel_secret_on_new_destination(
        "smtp", base, "smtp", {"smtpPort": 25, "smtpPassword": REDACTED}
    )
    assert reuses_channel_secret_on_new_destination(
        "smtp", base, "smtp", {"smtpSecure": False, "smtpPassword": REDACTED}
    )
    assert not reuses_channel_secret_on_new_destination(
        "smtp", base, "smtp", {"smtpHost": "smtp.example.com", "smtpPort": "587", "smtpPassword": REDACTED}
    )


def test_build_apprise_uri_smtp_tls_defaults():
    base = {"smtpHost": "mail.example.com", "smtpPort": 587, "smtpTo": "ops@example.com"}
    assert notification_service.build_apprise_uri("smtp", base).startswith("mailtos://")
    assert notification_service.build_apprise_uri("smtp", {**base, "smtpSecure": None}).startswith("mailtos://")
    assert notification_service.build_apprise_uri("smtp", {**base, "smtpSecure": True}).startswith("mailtos://")
    assert notification_service.build_apprise_uri("smtp", {**base, "smtpSecure": False}).startswith("mailto://")


def test_notification_escaping_and_discord_link_neutralization():
    with patch.object(notification_service, "send_direct_telegram", return_value=True) as mock_tg:
        assert notification_service.dispatch_notification(
            "telegram",
            {"telegramBotToken": "tok", "telegramChatID": "42"},
            "<script>alert(1)</script>",
            "<b>body</b> & more",
        )
    sent_html = mock_tg.call_args.args[2]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in sent_html
    assert "&lt;b&gt;body&lt;/b&gt; &amp; more" in sent_html

    captured = {}

    def capture_handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.read())
        return httpx.Response(200, json={})

    real_client = httpx.Client
    transport = httpx.MockTransport(capture_handler)
    with patch(
        "app.services.notification_service.httpx.Client",
        side_effect=lambda *args, **kwargs: real_client(*args, transport=transport, **kwargs),
    ):
        assert notification_service.send_direct_slack(
            "https://hooks.slack.com/services/a/b/c",
            "<T&1>",
            "<B&2>",
        )
        slack_att = captured["payload"]["attachments"][0]
        assert "&lt;T&amp;1&gt;" in slack_att["title"]
        assert "&lt;B&amp;2&gt;" in slack_att["text"]

        assert notification_service.send_direct_discord(
            "https://discord.com/api/webhooks/1/tok",
            "[click](https://evil.example)",
            "see [here](https://phish.example)",
        )
        discord_embed = captured["payload"]["embeds"][0]
        assert discord_embed["title"] == "click (https://evil.example)"
        assert discord_embed["description"] == "see here (https://phish.example)"
        assert captured["payload"]["allowed_mentions"] == {"parse": []}


def test_hcp_tenant_report_pdf_rejects_other_tenant_on_single_endpoint():
    db, engine = _make_sqlite_session()
    try:
        db.add(
            HcpTenant(
                id="single-1",
                name="Finance",
                host="fin.hcp.local",
                port=9090,
                tenant_name="finance",
                is_cluster=False,
                username="u",
                password_stored="p",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as exc:
            asyncio.run(report_routes.hcp_tenant_report_pdf("single-1", tenant_name="other", db=db))
        assert exc.value.status_code == 404
    finally:
        db.close()
        engine.dispose()


def test_pdf_helpers_clip_long_text():
    cell = pdf._cell("A" * 500)
    assert cell.text.endswith("...")
    assert len(cell.text) <= 202

    kpi_table = pdf._kpis([("L" * 100, "V" * 100, "S" * 200, None)])
    kpi_texts = _paragraph_texts(kpi_table)
    assert all(t.endswith("...") for t in kpi_texts)
    assert len(kpi_texts[0]) <= 42
    assert len(kpi_texts[1]) <= 50
    assert len(kpi_texts[2]) <= 82

    masthead = pdf._masthead("kind", "T" * 300, "S" * 300, ["right"])
    mast_texts = _paragraph_texts(masthead[0])
    assert any(t.startswith("T") and t.endswith("...") and len(t) <= 122 for t in mast_texts)
    assert any(t.startswith("S") and t.endswith("...") and len(t) <= 162 for t in mast_texts)


def test_build_utilization_report_caps_partitions():
    captured_rows = []
    real_table = pdf._table

    def spy_table(header, rows, widths, aligns=None):
        if header and header[0] == "Mount point":
            captured_rows.append(rows)
        return real_table(header, rows, widths, aligns)

    partitions = [
        {"mount": f"/mnt/{i}", "fstype": "ext4", "size_gb": 100.0, "used_gb": 10.0, "use_pct": 10.0}
        for i in range(pdf.MAX_PARTITION_ROWS + 15)
    ]
    report = {
        "range_hours": 168,
        "has_metrics": True,
        "verdict": "Below all limits",
        "verdict_level": "optimal",
        "cpu": {"current": 10.0, "avg": 10.0, "min": 5.0, "max": 20.0, "p95": 18.0},
        "partitions": partitions,
    }
    target = SimpleNamespace(name="srv-1", host="10.0.0.1", port=22, type="ssh")
    with patch.object(pdf, "_table", side_effect=spy_table):
        data = pdf.build_utilization_report(target, report)

    assert data.startswith(b"%PDF-")
    assert len(captured_rows) == 1
    assert len(captured_rows[0]) == pdf.MAX_PARTITION_ROWS + 1
    assert "and 15 more" in captured_rows[0][-1][0].text


def test_hcp_pdf_caps_table_rows():
    captured: dict[str, list] = {}
    real_table = hcp_pdf._table

    def spy_table(header, rows, widths, aligns=None):
        captured[" / ".join(header[:2])] = rows
        return real_table(header, rows, widths, aligns)

    extra = 7
    total = hcp_pdf.MAX_HCP_TABLE_ROWS + extra
    tenants = [
        {
            "name": f"tenant-{i}",
            "storage_used_bytes": 1024,
            "storage_used_formatted": "1 KB",
            "hard_quota_formatted": "10 KB",
            "used_percent": 10.0,
            "object_count": 1,
            "status": "ok",
            "namespaces_accessible": True,
        }
        for i in range(total)
    ]
    namespaces = [
        {
            "tenant_name": "tenant-0",
            "name": f"bucket-{i}",
            "storage_used_bytes": 1024,
            "storage_used_formatted": "1 KB",
            "hard_quota_bytes": 2048,
            "hard_quota_formatted": "2 KB",
            "used_percent": 90.0,
            "soft_quota_pct": 85.0,
            "tenant_used_percent": 1.0,
            "object_count": 1,
            "status": "warning",
        }
        for i in range(total)
    ]
    hcp = SimpleNamespace(name="cluster-a", host="admin.hcp.local", port=9090, site="dc1")
    cluster_data = {
        "status": "warning",
        "cluster": {"storage_used_formatted": "1 MB", "hard_quota_formatted": "10 MB", "used_percent": 10.0, "object_count": total},
        "tenants_summary": {"healthy_count": total, "warning_count": 0, "critical_count": 0},
        "tenants": tenants,
        "namespaces": namespaces,
    }
    with patch.object(hcp_pdf, "_table", side_effect=spy_table):
        cluster_pdf = hcp_pdf.build_hcp_cluster_report(hcp, cluster_data)
        assert cluster_pdf.startswith(b"%PDF-")
        assert len(captured["Tenant / Bucket"]) == hcp_pdf.MAX_HCP_TABLE_ROWS + 1
        assert f"and {extra} more" in captured["Tenant / Bucket"][-1][0].text
        assert len(captured["Tenant / Used"]) == hcp_pdf.MAX_HCP_TABLE_ROWS + 1
        assert f"and {extra} more" in captured["Tenant / Used"][-1][0].text

        tenant_pdf = hcp_pdf.build_hcp_tenant_report(
            hcp,
            "tenant-0",
            {"status": "warning", "tenant": tenants[0], "namespaces": namespaces},
        )
        assert tenant_pdf.startswith(b"%PDF-")
        assert len(captured["Bucket / Used"]) == hcp_pdf.MAX_HCP_TABLE_ROWS + 1
        assert f"and {extra} more" in captured["Bucket / Used"][-1][0].text


def test_reports_with_pdf_slot_returns_429_when_exhausted(monkeypatch):
    sem = threading.BoundedSemaphore(2)
    monkeypatch.setattr(report_routes, "_PDF_SLOTS", sem)
    assert sem.acquire(blocking=False)
    assert sem.acquire(blocking=False)
    try:
        with pytest.raises(HTTPException) as exc:
            report_routes._with_pdf_slot(lambda: b"pdf")
        assert exc.value.status_code == 429
    finally:
        sem.release()
        sem.release()

    assert report_routes._with_pdf_slot(lambda: b"ok") == b"ok"


def test_running_stats_matches_small_inputs_and_bounds_reservoir():
    base = datetime.datetime(2026, 1, 1, 0, 0, 0)
    small = [(float((i * 7) % 100), base + datetime.timedelta(minutes=i)) for i in range(25)]
    running = utilization_report._RunningStats()
    for val, ts in small:
        running.add(val, ts)
    assert running.to_dict() == utilization_report._metric_stats(small)

    bounded = utilization_report._RunningStats(max_exact=100)
    values = [float(i % 1000) for i in range(5000)]
    for i, val in enumerate(values):
        bounded.add(val, base + datetime.timedelta(seconds=i))
    result = bounded.to_dict()
    assert len(bounded._reservoir) == 100
    assert result["samples"] == 5000
    assert result["min"] == min(values)
    assert result["max"] == max(values)
    assert result["current"] == values[-1]
