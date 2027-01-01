"""Scheduled HCP sync: keeps figures current and reports each quota change once."""
import asyncio
import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.hcp_stream  # noqa: F401 — registers its tables
from app.database import Base
from app.models.hcp import HcpTenant
from app.notifications import discord
from app.services import hcp_sync

NOW = datetime.datetime(2026, 12, 24, 9, 0)
GB = 1024 ** 3


def cluster(bucket="ok", percent=10, quota="ok", **flags):
    item = {"storage_used_formatted": "9 GB", "hard_quota_formatted": "10 GB", "used_percent": percent,
            "storage_used_bytes": 9 * GB, "hard_quota_bytes": 10 * GB}
    return {
        "status": "ok", "response_time_ms": 5.0, "is_cluster": True,
        "tenants": [{"name": "ben", "status": bucket, "quota_status": quota, **item, **flags}],
        "namespaces": [] if flags else [{"name": "2026", "tenant_name": "ben", "status": bucket, **item}],
    }


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    db.add(HcpTenant(id="a", name="djpb", host="h", is_cluster=True, username="u", password="p"))
    db.commit()
    alerts, messages, reply = [], [], {}

    async def query(**login):
        if isinstance(reply["value"], Exception):
            raise reply["value"]
        return reply["value"]

    monkeypatch.setattr("app.database.SessionLocal", Session)
    monkeypatch.setattr(hcp_sync.hcp_service, "query_hcp_cluster_mapi", query)
    monkeypatch.setattr(discord, "alerts_enabled", lambda: True)
    monkeypatch.setattr(discord, "enqueue", lambda alert: alerts.append(alert) or True)
    monkeypatch.setattr("app.services.notification_service.notify_default_channels",
                        lambda db, status, title, body: messages.append((status, body)) or 1)

    def run(value, minutes=0):
        reply["value"] = value
        alerts.clear(), messages.clear()
        hcp = db.get(HcpTenant, "a")
        asyncio.run(hcp_sync.sync(hcp, db, NOW + datetime.timedelta(minutes=minutes)))
        return [(a.target_name, a.new_status, a.channel) for a in alerts]

    run.db, run.messages, run.reply, run.alerts = db, messages, reply, alerts
    return run


def test_each_change_is_reported_once(env):
    name = "HCP ben / 2026"
    assert env(cluster()) == [] and env.messages == []
    assert env(cluster("warning", 90)) == [(name, "warning", "warning")]
    assert env.messages == [("warning", f"WARNING: {name}, 9 GB of 10 GB used (90%)")]
    assert env(cluster("warning", 91)) == []
    assert env(cluster("critical", 97)) == [(name, "critical", "critical")]
    assert env(cluster("warning", 90)) == [(name, "warning", "warning")]
    # The alarm was in the critical channel, so the recovery goes there.
    assert env(cluster()) == [(name, "up", "critical")]
    assert env(cluster()) == []


def test_full_buckets_do_not_raise_an_alarm_for_the_tenant(env):
    assert [a[0] for a in env(cluster("warning", 90, quota="ok"))] == ["HCP ben / 2026"]
    assert env(cluster("warning", 90, quota="warning")) == [("HCP ben", "warning", "warning")]


def test_discord_gets_the_figures_of_a_quota(env):
    figures = {"tenant": "ben", "used": "9 GB", "limit": "10 GB", "left": "1.00 GB", "percent": 97}
    env(cluster("critical", 97, quota="warning"))
    assert [a.quota for a in env.alerts] == [
        {**figures, "bucket": None, "tenant_usage": None},
        {**figures, "bucket": "2026", "tenant_usage": "9 GB of 10 GB used (97%)"},
    ]


def test_discord_gets_no_percentage_without_a_quota(env):
    env(cluster("critical", 97))
    unlimited = cluster()
    for item in unlimited["tenants"] + unlimited["namespaces"]:
        item.update(hard_quota_bytes=None, hard_quota_formatted="Unlimited", used_percent=0.0)
    env(unlimited)
    assert [a.quota for a in env.alerts] == [{
        "tenant": "ben", "bucket": "2026", "used": "9 GB", "limit": None, "left": None, "percent": None,
        "tenant_usage": "9 GB used, no quota"}]


@pytest.mark.parametrize("flags", [{"fetch_failed": True}, {"namespaces_accessible": False}])
def test_no_answer_is_no_change(env, flags):
    env(cluster("warning", 90))
    assert env(cluster(**flags)) == []
    assert env(cluster("warning", 90)) == []


def test_bucket_error_is_no_change(env):
    broken = cluster("warning", 0)
    broken["namespaces"][0]["error"] = "timeout"
    assert env(broken) == []
    env(cluster("critical", 97))
    assert env(broken) == []
    assert env(cluster()) == [("HCP ben / 2026", "up", "critical")]


def test_failure_keeps_the_figures_and_their_age(env):
    env(cluster("warning", 90))
    assert env(TimeoutError(), 30) == []
    hcp = env.db.get(HcpTenant, "a")
    assert hcp.last_sync_at == NOW and hcp.last_error == "TimeoutError" and hcp.last_status == "down"
    assert hcp.metrics_cache["namespaces"][0]["used_percent"] == 90
    assert env(TimeoutError(), 90) == [("HCP djpb sync", "warning", "warning")]
    assert env.alerts[0].quota is None
    assert env(TimeoutError(), 120) == []
    assert env(cluster("warning", 90), 150) == [("HCP djpb sync", "up", "warning")]
    assert env.db.get(HcpTenant, "a").last_error is None
    assert env(cluster("warning", 90), 180) == []


def test_job_skips_disabled_endpoints_and_survives_a_failure(env, monkeypatch):
    env.db.add(HcpTenant(id="b", name="off", host="h", username="u", password="p", enabled=False))
    env.db.add(HcpTenant(id="c", name="last", host="h", username="u", password="p"))
    env.db.commit()
    seen = []

    async def sync(hcp, db):
        seen.append(hcp.id)
        if len(seen) == 1:
            raise RuntimeError("database")

    monkeypatch.setattr(hcp_sync, "sync", sync)
    hcp_sync.sync_all()
    assert sorted(seen) == ["a", "c"]


def test_quota_alert_does_not_say_down():
    alert = discord.DiscordAlert("HCP ben", "h", "hcp quota", "up", "critical")
    assert alert.to_embed()["title"] == "CRITICAL - HCP ben"


def test_never_synced_endpoint_alerts_when_stale(env):
    hcp = env.db.get(HcpTenant, "a")
    hcp.created_at = NOW - datetime.timedelta(minutes=90)
    hcp.last_sync_at = None
    env.db.commit()
    assert env(TimeoutError(), 0) == [("HCP djpb sync", "warning", "warning")]
    assert "No storage data yet" in env.messages[0][1]


def test_sync_returns_false_if_deleted_during_read(env, monkeypatch):
    hcp = env.db.get(HcpTenant, "a")

    async def delete_then_answer(**login):
        env.db.query(HcpTenant).filter_by(id="a").delete()
        env.db.commit()
        return cluster()

    monkeypatch.setattr(hcp_sync.hcp_service, "query_hcp_cluster_mapi", delete_then_answer)
    assert asyncio.run(hcp_sync.sync(hcp, env.db, NOW)) is False
