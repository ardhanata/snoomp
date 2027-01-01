"""
Unit tests for app/notifications/discord.py.

Pure unit tests: no containers, no network. Redis and the HTTP POST are both
substituted, so these run in milliseconds and are safe in CI without Docker.
"""

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.notifications import discord


WEBHOOK = "https://discord.com/api/webhooks/123456789/abcDEF-token_123"
WEBHOOK_2 = "https://discord.com/api/webhooks/987654321/zyxWVU-token_987"


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------
class FakeRedis:
    """Just enough Redis for the queue: rpush/lpush/lrange/ltrim/llen + pipeline."""

    def __init__(self):
        self.lists: dict[str, list[bytes]] = {}

    def ping(self):
        return True

    def rpush(self, key, *vals):
        self.lists.setdefault(key, []).extend(
            v.encode() if isinstance(v, str) else v for v in vals
        )

    def lpush(self, key, *vals):
        # Redis LPUSH prepends each value in turn, so LPUSH k a b c yields
        # [c, b, a]. Modelling this matters: the requeue path relies on it to
        # restore original ordering.
        items = [v.encode() if isinstance(v, str) else v for v in vals]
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
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, r):
        self.r = r
        self.ops = []

    def rpush(self, *a):
        self.ops.append(("rpush", a)); return self

    def lpush(self, *a):
        self.ops.append(("lpush", a)); return self

    def lrange(self, *a):
        self.ops.append(("lrange", a)); return self

    def ltrim(self, *a):
        self.ops.append(("ltrim", a)); return self

    def execute(self):
        return [getattr(self.r, name)(*args) for name, args in self.ops]


@pytest.fixture
def fake_redis(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(discord, "_redis", lambda: r)
    return r


class DummyClient:
    """Stand-in for httpx.Client so tests never build a real connection pool."""

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass

    def post(self, *a, **kw):
        raise AssertionError("real POST attempted in a unit test")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """
    Every test in this module is offline.

    Without this, constructing httpx.Client picks up ambient proxy environment
    variables and can fail before any request is even made.
    """
    monkeypatch.setattr(discord.httpx, "Client", DummyClient)
    monkeypatch.setattr(discord.time, "sleep", lambda *_: None)


@pytest.fixture
def sent(monkeypatch):
    """Capture outbound webhook payloads instead of posting them."""
    captured = []

    def _fake_post(url, payload, client=None):
        captured.append((url, payload))
        return True

    monkeypatch.setattr(discord, "_post", _fake_post)
    return captured


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("DISCORD_ALERTS_ENABLED", "1")
    monkeypatch.setenv("DISCORD_WEBHOOK_CRITICAL", WEBHOOK)
    monkeypatch.setenv("DISCORD_WEBHOOK_WARNING", WEBHOOK_2)
    monkeypatch.delenv("DISCORD_ONCALL_ROLE_ID", raising=False)


def make_alert(name="soa-osb-01", status="down", **kw):
    return discord.DiscordAlert(
        target_name=name,
        host=kw.pop("host", "10.0.0.11"),
        target_type=kw.pop("target_type", "ssh"),
        prev_status=kw.pop("prev_status", "up"),
        new_status=status,
        **kw,
    )


# --------------------------------------------------------------------------
# Webhook URL validation
# --------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    WEBHOOK,
    "https://discord.com/api/v10/webhooks/123/abc-DEF_456",
    "https://canary.discord.com/api/webhooks/123/tok",
    "https://discordapp.com/api/webhooks/123/tok",
])
def test_valid_webhooks_accepted(url):
    assert discord.is_valid_webhook(url)


@pytest.mark.parametrize("url", [
    None,
    "",
    "http://discord.com/api/webhooks/123/tok",          # not https
    "https://evil.example.com/api/webhooks/123/tok",    # wrong host
    "https://discord.com/api/webhooks/123",             # no token
    "https://discord.com/login",                        # not a webhook path
    "https://discord.com.evil.io/api/webhooks/1/t",     # host suffix trick
    "not a url",
])
def test_invalid_webhooks_rejected(url):
    assert not discord.is_valid_webhook(url)


def test_malformed_webhook_env_is_refused(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_CRITICAL", "https://evil.example.com/hook")
    assert discord.webhook_for("critical") is None


def test_warning_falls_back_to_critical_webhook(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_CRITICAL", WEBHOOK)
    monkeypatch.delenv("DISCORD_WEBHOOK_WARNING", raising=False)
    assert discord.webhook_for("warning") == WEBHOOK


# --------------------------------------------------------------------------
# Severity routing
# --------------------------------------------------------------------------
@pytest.mark.parametrize("status,severity", [
    ("down", discord.SEVERITY_CRITICAL),
    ("critical", discord.SEVERITY_CRITICAL),
    ("off", discord.SEVERITY_CRITICAL),
    ("degraded", discord.SEVERITY_WARNING),
    ("warning", discord.SEVERITY_WARNING),
    ("up", discord.SEVERITY_RECOVERED),
    ("DOWN", discord.SEVERITY_CRITICAL),
])
def test_severity_mapping(status, severity):
    assert discord.severity_for(status) == severity


@pytest.mark.parametrize("prev, new, was_critical, channel", [
    ("up", "down", None, "critical"),
    ("up", "warning", None, "warning"),
    ("down", "up", None, "critical"),
    ("warning", "up", None, "warning"),
    ("warning", "up", False, "warning"),
    ("warning", "up", True, "critical"),    # down, then warning, then up
    ("down", "up", True, "critical"),
])
def test_recovery_goes_to_the_channel_that_raised_the_alarm(prev, new, was_critical, channel):
    alert = make_alert(status=new, prev_status=prev, was_critical=was_critical)
    assert alert.channel == channel
    assert discord.DiscordAlert.from_json(alert.to_json()).channel == channel


@pytest.mark.parametrize("before, steps, channel", [
    ([], ["warning"], "warning"),
    ([], ["down"], "critical"),
    ([], ["down", "warning"], "critical"),
    ([], ["warning", "critical", "warning"], "critical"),
    (["down", "up"], ["warning"], "warning"),    # an earlier outage does not count
])
def test_recovery_channel_from_the_incident_history(enabled, fake_redis, before, steps, channel):
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.models.incident import Incident
    from app.models.notification import Notification
    from worker.tasks import trigger_alerts

    engine = create_engine("sqlite://")
    Incident.__table__.create(engine)
    Notification.__table__.create(engine)
    target = SimpleNamespace(id="t1", name="db-01", host="10.0.0.5", type="ssh", config_json={})
    with Session(engine) as db:
        previous = "up"
        db.add(Incident(target_id="other", from_status="up", to_status="down"))
        for status in [*before, *steps, "up"]:
            db.add(Incident(target_id="t1", from_status=previous, to_status=status))
            db.flush()
            last, previous = previous, status
        db.commit()
        trigger_alerts(target, last, "up", db=db)
    assert [key.rsplit(":", 1)[1] for key, items in fake_redis.lists.items() if items] == [channel]


# --------------------------------------------------------------------------
# Embeds
# --------------------------------------------------------------------------
def test_embed_shape_and_color():
    embed = make_alert(status="down", response_time_ms=4021.4,
                       error="connection timeout after 4s").to_embed()

    assert embed["title"].startswith("DOWN - soa-osb-01")
    assert embed["color"] == 15548997
    assert "connection timeout" in embed["description"]
    names = {f["name"]: f["value"] for f in embed["fields"]}
    assert names["Protocol"] == "SSH"
    assert names["Transition"] == "UP -> DOWN"
    assert names["Response"] == "4021 ms"


def test_recovered_embed_is_green_and_reports_downtime():
    embed = make_alert(status="up", prev_status="down", duration_s=930).to_embed()
    assert embed["title"].startswith("RECOVERED")
    assert embed["color"] == 3066993
    names = {f["name"]: f["value"] for f in embed["fields"]}
    assert names["Downtime"] == "15m 30s"


def test_long_fields_are_clipped():
    embed = make_alert(name="x" * 400, error="e" * 6000).to_embed()
    assert len(embed["title"]) <= 210
    assert len(embed["description"]) <= discord.MAX_DESCRIPTION


def test_embed_roundtrips_through_json():
    original = make_alert(response_time_ms=12.5, duration_s=60)
    restored = discord.DiscordAlert.from_json(original.to_json())
    assert restored.to_embed() == original.to_embed()


# --------------------------------------------------------------------------
# HCP storage
# --------------------------------------------------------------------------
def quota_alert(status="critical", prev_status="up", **figures):
    quota = {"tenant": "tenant-a", "bucket": "archive", "used": "582.00 GB", "limit": "600.00 GB",
             "left": "18.00 GB", "percent": 97.0,
             "tenant_usage": "4.20 TB of 5.00 TB used (84%)", **figures}
    return make_alert("HCP tenant-a / archive", status, prev_status=prev_status, host="admin.hcp.example",
                      target_type="hcp quota", error="582.00 GB of 600.00 GB used (97.0%)", quota=quota)


def test_quota_alert_leads_with_the_space():
    embed = quota_alert().to_embed()
    assert embed["title"] == "CRITICAL - tenant-a / archive is 97% full"
    assert embed["description"].split("\n") == [
        "`███████████████████░`",
        "**18.00 GB left** of 600.00 GB",
        "582.00 GB used",
        "",
        "**Tenant:** tenant-a, 4.20 TB of 5.00 TB used (84%)",
        "**Bucket:** archive",
        "**Status:** Critical, was normal",
    ]
    # Discord on a phone gives each field two lines of its own.
    assert not embed.get("fields")


def test_quota_alert_for_a_tenant_has_no_bucket():
    embed = quota_alert("warning", bucket=None, percent=90.5, tenant_usage=None).to_embed()
    assert embed["title"] == "WARNING - Tenant tenant-a is 90.5% full"
    assert "\n**Tenant:** tenant-a\n" in embed["description"]
    assert "Bucket" not in embed["description"]


@pytest.mark.parametrize("percent,filled", [(0.0, 0), (42.5, 8), (99.99, 19), (100.0, 20), (104.2, 20)])
def test_quota_bar_is_full_only_when_the_quota_is(percent, filled):
    bar = quota_alert(percent=percent).to_embed()["description"].split("\n")[0]
    assert bar == f"`{'█' * filled}{'░' * (20 - filled)}`"


def test_quota_recovery_shows_the_space_and_the_old_state():
    embed = quota_alert("up", "critical", percent=42.5, left="345.00 GB", used="255.00 GB").to_embed()
    assert embed["title"] == "RECOVERED - tenant-a / archive is 42.5% full"
    assert embed["color"] == 3066993
    assert "**345.00 GB left**" in embed["description"]
    assert embed["description"].endswith("**Status:** Normal, was critical")


def test_quota_that_was_removed():
    embed = quota_alert("up", "critical", percent=None, limit=None, left=None).to_embed()
    assert embed["title"] == "RECOVERED - tenant-a / archive has no quota now"
    assert embed["description"].startswith("**582.00 GB used**, no quota\n\n")


@pytest.mark.parametrize("target_type", ["hcp quota", "hcp access logs"])
def test_hcp_alert_without_figures_shows_its_text(target_type):
    """A failed sync, unread access logs, and quota alerts that were queued by an older version."""
    queued = json.dumps({
        "target_name": "HCP main sync", "host": "admin.hcp.example", "target_type": target_type,
        "prev_status": "up", "new_status": "warning", "response_time_ms": None, "error": "No data since 09:00",
        "duration_s": None, "uptime_30d": None, "was_critical": False, "url": None,
        "occurred_at": "2026-12-24T09:00:00+00:00",
    })
    embed = discord.DiscordAlert.from_json(queued).to_embed()
    assert embed["title"] == "WARNING - HCP main sync"
    assert embed["description"] == (
        "No data since 09:00\n\n**Status:** Warning, was normal")
    assert "admin.hcp.example" not in json.dumps(embed)


def test_hcp_names_are_not_read_as_markdown():
    description = quota_alert(bucket="a_b_*c*").to_embed()["description"]
    assert r"**Bucket:** a\_b\_\*c\*" in description


def test_quota_figures_survive_the_queue():
    alert = quota_alert()
    assert discord.DiscordAlert.from_json(alert.to_json()).to_embed() == alert.to_embed()


def test_other_alerts_are_queued_without_quota():
    """A version that does not know the key would discard the alert."""
    assert "quota" not in json.loads(make_alert().to_json())


# --------------------------------------------------------------------------
# Message assembly
# --------------------------------------------------------------------------
def test_oncall_pinged_once_regardless_of_alert_count(monkeypatch):
    monkeypatch.setenv("DISCORD_ONCALL_ROLE_ID", "555")
    msg = discord.build_message([make_alert(f"host-{i}") for i in range(8)])
    assert msg["content"].count("<@&555>") == 1
    assert "8 critical alerts" in msg["content"]


def test_recovered_alerts_do_not_ping(monkeypatch):
    monkeypatch.setenv("DISCORD_ONCALL_ROLE_ID", "555")
    msg = discord.build_message([make_alert(status="up", prev_status="down")])
    assert "content" not in msg


def test_warning_alerts_do_not_ping(monkeypatch):
    monkeypatch.setenv("DISCORD_ONCALL_ROLE_ID", "555")
    msg = discord.build_message([make_alert(status="degraded")])
    assert "content" not in msg


def test_mentions_are_always_constrained(monkeypatch):
    # A monitor named "@everyone" must not be able to page the server.
    monkeypatch.delenv("DISCORD_ONCALL_ROLE_ID", raising=False)
    msg = discord.build_message([make_alert(name="@everyone")])
    assert msg["allowed_mentions"] == {"parse": []}


def test_message_respects_discord_embed_ceiling():
    msg = discord.build_message([make_alert(f"h{i}") for i in range(25)])
    assert len(msg["embeds"]) == discord.MAX_EMBEDS_PER_MESSAGE


# --------------------------------------------------------------------------
# Queue and flush
# --------------------------------------------------------------------------
def test_enqueue_is_a_noop_when_disabled(monkeypatch, fake_redis):
    monkeypatch.delenv("DISCORD_ALERTS_ENABLED", raising=False)
    assert discord.enqueue(make_alert()) is False
    assert fake_redis.lists == {}


def test_enqueue_routes_to_the_right_queue(enabled, fake_redis):
    discord.enqueue(make_alert(status="down"))
    discord.enqueue(make_alert(status="degraded"))

    assert fake_redis.llen("snoomp:discord:queue:critical") == 1
    assert fake_redis.llen("snoomp:discord:queue:warning") == 1


def test_queue_is_capped(enabled, fake_redis, monkeypatch):
    monkeypatch.setenv("DISCORD_QUEUE_MAX", "5")
    for i in range(20):
        discord.enqueue(make_alert(f"host-{i}"))

    key = "snoomp:discord:queue:critical"
    assert fake_redis.llen(key) == 5
    # Oldest dropped, newest retained.
    kept = [json.loads(x)["target_name"] for x in fake_redis.lists[key]]
    assert kept == [f"host-{i}" for i in range(15, 20)]


def test_flush_batches_ten_alerts_per_request(enabled, fake_redis, sent):
    for i in range(10):
        discord.enqueue(make_alert(f"host-{i}"))

    delivered = discord.flush()

    assert delivered == 10
    assert len(sent) == 1                      # one request, not ten
    url, payload = sent[0]
    assert url == WEBHOOK
    assert len(payload["embeds"]) == 10
    assert fake_redis.llen("snoomp:discord:queue:critical") == 0


def test_flush_paces_a_large_backlog_across_cycles(enabled, fake_redis, sent):
    # 40 monitors dropping at once is the scenario that breaks a naive sender.
    for i in range(40):
        discord.enqueue(make_alert(f"host-{i}"))

    first = discord.flush()
    assert first == 40 if discord.MAX_REQUESTS_PER_FLUSH >= 4 else first
    assert len(sent) <= discord.MAX_REQUESTS_PER_FLUSH

    # Anything beyond the per-cycle cap stays queued rather than being dropped.
    for i in range(40, 80):
        discord.enqueue(make_alert(f"host-{i}"))
    before = fake_redis.llen("snoomp:discord:queue:critical")
    discord.flush()
    after = fake_redis.llen("snoomp:discord:queue:critical")
    assert after < before


def test_failed_delivery_requeues_instead_of_dropping(enabled, fake_redis, monkeypatch):
    monkeypatch.setattr(discord, "_post", lambda *a, **k: False)

    for i in range(3):
        discord.enqueue(make_alert(f"host-{i}"))
    assert discord.flush() == 0

    key = "snoomp:discord:queue:critical"
    assert fake_redis.llen(key) == 3
    order = [json.loads(x)["target_name"] for x in fake_redis.lists[key]]
    assert order == ["host-0", "host-1", "host-2"]   # order preserved


def test_malformed_queue_entry_is_discarded_not_fatal(enabled, fake_redis, sent):
    fake_redis.rpush("snoomp:discord:queue:critical", "{not json")
    discord.enqueue(make_alert("good-host"))

    assert discord.flush() == 1
    assert sent[0][1]["embeds"][0]["title"].endswith("good-host")


def test_flush_without_redis_is_a_noop(enabled, monkeypatch):
    monkeypatch.setattr(discord, "_redis", lambda: None)
    assert discord.flush() == 0


def test_enqueue_without_redis_sends_directly(enabled, monkeypatch, sent):
    monkeypatch.setattr(discord, "_redis", lambda: None)
    assert discord.enqueue(make_alert()) is True
    assert len(sent) == 1


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------
def test_notify_status_change_never_raises(monkeypatch, enabled):
    def boom():
        raise RuntimeError("redis exploded")
    monkeypatch.setattr(discord, "_redis", boom)

    assert discord.notify_status_change(
        target_name="db-01", host="10.0.0.5", target_type="db",
        prev_status="up", new_status="down",
    ) is False


def test_notify_status_change_queues(enabled, fake_redis):
    assert discord.notify_status_change(
        target_name="db-01", host="10.0.0.5", target_type="db",
        prev_status="up", new_status="down", error="pg: too many connections",
    ) is True

    raw = fake_redis.lists["snoomp:discord:queue:critical"][0]
    assert json.loads(raw)["error"] == "pg: too many connections"


# --------------------------------------------------------------------------
# Test button
# --------------------------------------------------------------------------
def answer(monkeypatch, statuses):
    """Make Discord answer with a status, or an exception, per webhook URL."""
    calls = []

    class Client(DummyClient):
        def post(self, url, json=None):
            calls.append((url, json))
            if isinstance(statuses[url], Exception):
                raise statuses[url]
            return httpx.Response(statuses[url], text="x", request=httpx.Request("POST", url))

    monkeypatch.setattr(discord.httpx, "Client", Client)
    return calls


def test_button_sends_to_both_webhooks(enabled, monkeypatch):
    calls = answer(monkeypatch, {WEBHOOK: 204, WEBHOOK_2: 204})
    assert discord.send_test("admin") == {"critical": None, "warning": None}
    assert [url for url, _ in calls] == [WEBHOOK, WEBHOOK_2]


def test_button_reports_each_failure_without_the_address(enabled, monkeypatch):
    answer(monkeypatch, {WEBHOOK: httpx.ConnectTimeout("timed out"), WEBHOOK_2: 404})
    results = discord.send_test("admin")
    assert "could not reach Discord" in results["critical"]
    assert "no longer exists" in results["warning"]
    assert "discord.com" not in str(results)


def test_button_endpoint(enabled, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.routes import settings

    config = {"enabled": True, "webhook_critical": WEBHOOK, "webhook_warning": "", "oncall_role_id": ""}
    monkeypatch.setattr(settings.settings_store, "discord_config", lambda: config)
    admin = SimpleNamespace(username="admin")

    answer(monkeypatch, {WEBHOOK: 204})
    assert "warnings go to the critical channel" in settings.test_discord(None, admin)["detail"]

    answer(monkeypatch, {WEBHOOK: 404})
    with pytest.raises(HTTPException) as failed:
        settings.test_discord(None, admin)
    assert failed.value.status_code == 502
    assert "no longer exists" in failed.value.detail


# --------------------------------------------------------------------------
# Tokens stay out of the logs
# --------------------------------------------------------------------------
@pytest.mark.parametrize("module", ["app.main", "worker.tasks"])
def test_request_addresses_are_not_logged(module):
    """In a fresh process, because the log level is set when the module is loaded."""
    code = (
        f"import {module}, httpx\n"
        "client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(204)))\n"
        "client.post('https://discord.com/api/webhooks/1/SECRET-TOKEN')\n"
        "import logging; logging.getLogger('app').info('logging works')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.returncode == 0, out.stderr
    assert "logging works" in out.stderr
    assert "SECRET-TOKEN" not in out.stdout + out.stderr


def test_failed_channel_test_hides_the_address(monkeypatch, caplog):
    from app.services import notification_service as service

    def refuse(url, *a, **kw):
        response = httpx.Response(404, request=httpx.Request("POST", url))
        response.raise_for_status()

    monkeypatch.setattr(service, "send_direct_webhook", lambda cfg, *a: refuse(cfg["webhookURL"]))
    monkeypatch.setattr(service, "build_apprise_uri", lambda *a: None)
    with caplog.at_level("INFO"):
        result = service.test_notification_channel("webhook", "n", {"webhookURL": "https://h.example/SECRET-TOKEN"})
    assert result["success"] is False
    assert "HTTP 404" in caplog.text
    assert "SECRET-TOKEN" not in caplog.text + result["message"]
