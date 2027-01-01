"""
Keeps the storage figures of HCP endpoints current and reports quotas that fill up.

The figures used to change only when someone pressed Sync Now, so the page could show usage
from weeks ago without saying so, and a bucket could fill up without an alert.
"""
import asyncio
import datetime
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.hcp import HcpTenant
from app.redaction import describe_error
from app.services import hcp_service, history

logger = logging.getLogger(__name__)

#: One cluster sync is several hundred requests to HCP.
SYNC_EVERY = datetime.timedelta(minutes=30)
#: Two scheduled syncs missed in a row, with room for a slow one.
STALE_AFTER = datetime.timedelta(minutes=75)

ALARM = ("warning", "critical")


async def _read(hcp: HcpTenant) -> Dict[str, Any]:
    login = dict(
        host=hcp.host, port=hcp.port, username=hcp.username, password=hcp.password,
        ignore_tls=hcp.ignore_tls, timeout_sec=8.0,
    )
    if hcp.is_cluster:
        return await hcp_service.query_hcp_cluster_mapi(**login)
    return await hcp_service.query_hcp_tenant_mapi(tenant_name=hcp.tenant_name, **login)


def _usage(item: Dict[str, Any]) -> str:
    return (f"{item.get('storage_used_formatted')} of {item.get('hard_quota_formatted')} used "
            f"({item.get('used_percent')}%)")


def _figures(tenant: Dict[str, Any], bucket: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """What a Discord alert shows of a quota, or None. A bucket alert also says how full its tenant is."""
    item = bucket or tenant
    used, limit = item.get("storage_used_bytes"), item.get("hard_quota_bytes")
    if used is None:
        return None
    figures = {
        "tenant": tenant["name"],
        "bucket": bucket.get("name") if bucket else None,
        "used": item.get("storage_used_formatted"),
        "limit": item.get("hard_quota_formatted") if limit else None,
        "left": hcp_service.format_bytes(max(0, limit - used)) if limit else None,
        "percent": item.get("used_percent") if limit else None,
        "tenant_usage": None,
    }
    if bucket and tenant.get("storage_used_formatted"):
        figures["tenant_usage"] = (
            _usage(tenant) if tenant.get("hard_quota_bytes") else f"{tenant['storage_used_formatted']} used, no quota")
    return figures


def _quota_states(metrics: Dict[str, Any], before: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """
    Quota state of every tenant and bucket, by name.

    What HCP did not answer for keeps its previous state: a timeout is neither a full
    bucket nor one that has space again.
    """
    tenants = metrics.get("tenants") or [metrics.get("tenant") or {}]
    failed = {t.get("name") for t in tenants if t.get("fetch_failed")}
    # Includes a tenant whose bucket list was refused this time.
    no_buckets = failed | {t.get("name") for t in tenants if t.get("namespaces_accessible") is False}
    states: Dict[str, Dict[str, Any]] = {
        name: old for name, old in before.items() if name.split(" / ")[0] in no_buckets
    }

    def add(name: str, item: Dict[str, Any], status: str, quota: Optional[Dict[str, Any]]) -> None:
        old = before.get(name, {})
        states[name] = {
            "status": status,
            "was_critical": status == "critical" or bool(old.get("was_critical") and status != "ok"),
            "detail": _usage(item),
            "quota": quota,
        }

    for tenant in tenants:
        if tenant.get("name") and tenant["name"] not in failed:
            add(tenant["name"], tenant, tenant.get("quota_status") or "ok", _figures(tenant))
    by_name = {t.get("name"): t for t in tenants}
    fallback = tenants[0].get("name")
    for bucket in metrics.get("namespaces") or []:
        owner = bucket.get("tenant_name") or fallback
        name = f"{owner} / {bucket.get('name')}"
        if bucket.get("error") or (bucket.get("status") or "").lower() == "error":
            if name in before:
                states[name] = before[name]
        else:
            add(name, bucket, bucket.get("status") or "ok",
                _figures(by_name.get(owner) or {"name": owner}, bucket))
    return states


def _short_error(error: Exception) -> str:
    if isinstance(error, (PermissionError, LookupError)):
        return str(error) or type(error).__name__
    described = describe_error(error).rstrip(": ").strip()
    return described or type(error).__name__


def announce(
    hcp_id: str,
    hcp_name: str,
    hcp_host: str,
    changes: List[Dict[str, Any]],
    about: str = "quota",
) -> None:
    from app.database import SessionLocal
    from app.notifications import discord
    from app.services.links import hcp_url
    from app.services.notification_service import notify_default_channels

    if not changes:
        return
    link = hcp_url(hcp_id)
    for change in changes:
        discord.notify_status_change(
            target_name=change["name"], host=hcp_host, target_type=f"hcp {about}",
            prev_status=change["old"], new_status=change["new"], error=change["detail"],
            was_critical=change["was_critical"], url=link, quota=change.get("quota"),
        )
    # One message for the other channels: a sync can find many changes at once.
    worst = next((s for s in ("critical", "warning") if any(c["new"] == s for c in changes)), "up")
    lines = [f"{c['new'].upper()}: {c['name']}, {c['detail']}" for c in changes]
    if link:
        lines.append(f"Open in Snoomp: {link}")
    notify_db = SessionLocal()
    try:
        notify_default_channels(notify_db, worst, f"HCP {about}: {hcp_name}", "\n".join(lines))
    finally:
        notify_db.close()


def overview(db: Session, now: Optional[datetime.datetime] = None) -> List[Dict[str, Any]]:
    """Every enabled endpoint with its problems, worst first, for the pages that show the whole fleet."""
    from app.services.hcp_stream_service import latest_nodes

    now = now or datetime.datetime.utcnow()
    found = []
    for hcp in db.query(HcpTenant).filter(HcpTenant.enabled.is_(True)).order_by(HcpTenant.name):
        problems = [
            {"state": alarm["status"], "name": name, "text": alarm.get("detail") or ""}
            for name, alarm in ((hcp.metrics_cache or {}).get("quota_alarms") or {}).items()
        ]
        if hcp.last_error and (hcp.last_sync_at is None or now - hcp.last_sync_at > STALE_AFTER):
            problems.append({"state": "warning", "name": hcp.name, "text": "Snoomp cannot read the storage data"})
        if hcp.is_cluster:
            problems += [
                {"state": "critical", "name": f"{hcp.name}, node {node['node_number']}", "text": "The node does not report"}
                for node in latest_nodes(hcp.id, db, 1, now) if not node["reporting"]
            ]
        problems.sort(key=lambda p: (p["state"] != "critical", p["name"]))
        found.append({"id": hcp.id, "name": hcp.name, "problems": problems})
    return found


def _changes(before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
    changes = []
    for name, state in after.items():
        old = before.get(name, {"status": "ok"})
        if state["status"] == old["status"] or (state["status"] not in ALARM and old["status"] not in ALARM):
            continue
        changes.append({
            "name": f"HCP {name}",
            "old": "up" if old["status"] == "ok" else old["status"],
            "new": "up" if state["status"] == "ok" else state["status"],
            "was_critical": bool(old.get("was_critical") or state["was_critical"]),
            "detail": state["detail"],
            "quota": state.get("quota"),
        })
    return changes


async def sync(hcp: HcpTenant, db: Session, now: Optional[datetime.datetime] = None) -> bool:
    """Read one endpoint, store the result and report what changed. Returns whether HCP answered."""
    from app.websockets import publish_update

    hcp_id = hcp.id
    error: Optional[Exception] = None
    metrics: Dict[str, Any] = {}
    try:
        metrics = await asyncio.wait_for(_read(hcp), timeout=120.0 if hcp.is_cluster else 30.0)
    except Exception as exc:  # noqa: BLE001 — shown on the page as last_error
        error = exc
    now = now or datetime.datetime.utcnow()
    # Sync Now and the scheduled sync can overlap; the lock keeps them from sending an alert twice.
    locked = db.query(HcpTenant).filter_by(id=hcp_id).with_for_update().first()
    if locked is None:
        return False
    hcp = locked
    previous = dict(hcp.metrics_cache or {})
    changes: List[Dict[str, Any]] = []

    if error is None:
        before = previous.get("quota_alarms") or {}
        states = _quota_states(metrics, before)
        changes = _changes(before, states)
        if previous.get("sync_alerted"):
            changes.append({"name": f"HCP {hcp.name} sync", "old": "warning", "new": "up",
                            "was_critical": False, "detail": "The storage data is current again"})
        # Only what is in alarm has to be remembered.
        metrics["quota_alarms"] = {n: s for n, s in states.items() if s["status"] in ALARM}
        hcp.metrics_cache = metrics
        hcp.last_status = metrics["status"]
        hcp.last_response_time_ms = metrics["response_time_ms"]
        hcp.last_sync_at = now
        hcp.last_error = None
    else:
        # last_sync_at stays: it says how old the figures on the page are.
        logger.warning("Sync of HCP endpoint '%s' failed: %s: %s", hcp.name, type(error).__name__, error)
        hcp.last_status = "down"
        hcp.last_error = _short_error(error)
        since = hcp.last_sync_at or hcp.created_at
        if since and now - since > STALE_AFTER and not previous.get("sync_alerted"):
            detail = (
                f"No storage data since {hcp.last_sync_at:%d %b %H:%M} UTC. Snoomp cannot monitor the quotas"
                if hcp.last_sync_at else "No storage data yet. Snoomp cannot monitor the quotas"
            )
            changes = [{"name": f"HCP {hcp.name} sync", "old": "up", "new": "warning", "was_critical": False,
                        "detail": detail}]
            hcp.metrics_cache = {**previous, "sync_alerted": True}

    hcp_name, hcp_host = hcp.name, hcp.host
    db.commit()
    history.clear_cache()
    # Mail and chat servers can be slow; the API must keep answering.
    await asyncio.to_thread(announce, hcp_id, hcp_name, hcp_host, changes)
    publish_update({"type": "hcp_reload"})
    return error is None


def sync_all() -> None:
    """Scheduled job."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        ids = [row.id for row in db.query(HcpTenant.id).filter(HcpTenant.enabled.is_(True))]
        for id_ in ids:
            try:
                hcp = db.get(HcpTenant, id_)
                if hcp is not None:
                    asyncio.run(sync(hcp, db))
            except Exception as exc:  # noqa: BLE001 — one endpoint must not stop the others
                db.rollback()
                logger.error("Sync of HCP endpoint %s failed: %s", id_, exc)
    finally:
        db.close()
