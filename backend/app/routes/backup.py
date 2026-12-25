"""
Backup and restore router for Snoomp.
Atomic JSON export and import using standard library tools.
"""
import datetime
import json
import logging
from typing import Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status, Query, UploadFile, File
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.security import require_admin
from app.models.hcp import HcpTenant
from app.models.target import Target
from app.redaction import REDACTED, redact_target_config, restore_target_config, reuses_secret_on_new_endpoint
from app.models.notification import Notification
from app.models.status_page import StatusPage
from app.models.setting import Setting
from app.scheduler.runner import sync_target_jobs
from app.services import backups, settings_store
from app.websockets import publish_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/backup", tags=["Backup & Restore"])


_HCP_FIELDS = (
    "id", "name", "host", "port", "tenant_name", "is_cluster", "username", "password", "ignore_tls", "site",
    "enabled", "check_interval",
)


@router.get("/status")
def backup_status(_user=Depends(require_admin)):
    """The daily database backup, as written by the backup container."""
    return backups.status()


def _without_placeholders(cfg: Dict[str, Any], stored: Dict[str, Any]) -> Dict[str, Any]:
    """A flat config with each placeholder replaced by the stored value, or left out."""
    return {k: stored.get(k, "") if v == REDACTED else v for k, v in cfg.items()}


def _covers(submitted: Dict[str, Any], stored: Dict[str, Any]) -> bool:
    """True if every placeholder has a stored value."""
    if any(v == REDACTED and not stored.get(k) for k, v in submitted.items()):
        return False
    headers, old_headers = submitted.get("headers"), stored.get("headers") or {}
    return not isinstance(headers, dict) or all(v != REDACTED or old_headers.get(k) for k, v in headers.items())


def _has_placeholder(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_placeholder(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_placeholder(v) for v in value)
    return value == REDACTED


@router.get("/export")
def export_backup(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """
    Export all Snoomp configurations (targets, notifications, status pages, HCP endpoints, settings) as JSON,
    without credentials: they have the placeholder of the API. The daily database backup has them, encrypted.
    """
    targets = db.query(Target).all()
    notifications = db.query(Notification).all()
    status_pages = db.query(StatusPage).all()
    settings = db.query(Setting).all()

    backup_payload = {
        "version": "1.0",
        "generator": "Snoomp Enterprise Observability",
        "exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "data": {
            "targets": [
                {
                    "id": t.id,
                    "name": t.name,
                    "type": t.type,
                    "host": t.host,
                    "port": t.port,
                    "path": t.path,
                    "check_interval": t.check_interval,
                    "enabled": t.enabled,
                    "tags": t.tags or [],
                    "config_json": redact_target_config(t.config_json),
                }
                for t in targets
            ],
            "notifications": [
                {
                    "id": n.id,
                    "name": n.name,
                    "type": n.type,
                    "is_default": n.is_default,
                    "active": n.active,
                    "config_json": n.to_dict()["config"],
                }
                for n in notifications
            ],
            "status_pages": [
                {
                    "id": sp.id,
                    "name": sp.name,
                    "slug": sp.slug,
                    "description": sp.description,
                    "monitor_ids": sp.monitor_ids or [],
                    "is_public": sp.is_public,
                    "logo_url": sp.logo_url,
                    "custom_css": sp.custom_css,
                }
                for sp in status_pages
            ],
            "hcp_tenants": [
                {**{key: getattr(h, key) for key in _HCP_FIELDS if key != "password"}, "password": REDACTED}
                for h in db.query(HcpTenant)
            ],
            "settings": [
                {
                    "key": s.key,
                    "value_json": settings_store.redact({s.key: s.value_json})[s.key],
                }
                for s in settings
            ],
        },
    }

    content = json.dumps(backup_payload, indent=2, ensure_ascii=False)
    date_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    filename = f"snoomp-backup-{date_str}.json"

    logger.info("Admin '%s' generated backup archive (%d targets, %d notifications)",
                _user.username, len(targets), len(notifications))

    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.post("/import")
async def import_backup(
    request: Request,
    file: Optional[UploadFile] = File(None),
    mode: str = Query("merge", pattern="^(merge|replace)$"),
    db: Session = Depends(get_db),
    _user=Depends(require_admin)
):
    """
    Import and restore Snoomp configurations from backup JSON.
    mode="merge": upserts records without deleting unreferenced items.
    mode="replace": wipes existing targets, notifications, status pages, settings and loads backup.
    """
    if not file:
        raise HTTPException(status_code=400, detail="Backup file is required")

    try:
        raw_bytes = await file.read()
        payload = json.loads(raw_bytes.decode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON file format: {str(e)}")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid backup file: missing root 'data' object")

    imported_counts = {"targets": 0, "notifications": 0, "status_pages": 0, "hcp_tenants": 0, "settings": 0}

    try:
        # The file has no credentials, so those of the same monitor, channel or endpoint stay. They are
        # still encrypted here, and stay valid because the id does not change.
        old_targets = {t.id: Target(type=t.type, host=t.host, port=t.port, config_json=t.config_json or {}) for t in db.query(Target)}
        old_channels = {n.id: n.config_json or {} for n in db.query(Notification)}
        old_hcp = {h.id: (h.host, h.port, h.password_stored) for h in db.query(HcpTenant)}
        old_settings = {s.key: s.value_json or {} for s in db.query(Setting)}
        #: Without its credentials an item stays off, or it would report an outage and lock accounts
        incomplete = []

        # Clean existing records if replace mode
        if mode == "replace":
            db.query(StatusPage).delete()
            db.query(Target).delete()
            db.query(Notification).delete()
            db.query(Setting).delete()
            # Backups from before 1.7 have no HCP endpoints; keep the current ones then.
            if "hcp_tenants" in data:
                db.query(HcpTenant).delete()
            db.flush()

        # Restore notifications
        for n_data in data.get("notifications", []):
            nid = n_data.get("id")
            submitted = n_data.get("config_json") or {}
            n_config = _without_placeholders(submitted, old_channels.get(nid, {}))
            if any(v == REDACTED and not n_config[k] for k, v in submitted.items()):
                incomplete.append(n_data.get("name", "Restored Channel"))
                n_data = {**n_data, "active": False}
            notif = db.query(Notification).filter_by(id=nid).first() if nid else None
            if not notif:
                notif = Notification(
                    id=nid,
                    name=n_data.get("name", "Restored Channel"),
                    type=n_data.get("type", "apprise"),
                    is_default=bool(n_data.get("is_default", False)),
                    active=bool(n_data.get("active", True)),
                    config_json=n_config,
                )
                db.add(notif)
            else:
                notif.name = n_data.get("name", notif.name)
                notif.type = n_data.get("type", notif.type)
                notif.is_default = bool(n_data.get("is_default", notif.is_default))
                notif.active = bool(n_data.get("active", notif.active))
                notif.config_json = n_config
            imported_counts["notifications"] += 1

        db.flush()

        # Restore targets
        for t_data in data.get("targets", []):
            tid = t_data.get("id")
            submitted, old = t_data.get("config_json") or {}, old_targets.get(tid)
            # A password goes only to the address it was entered for, also when a file says otherwise.
            same = old is not None and not reuses_secret_on_new_endpoint(
                old, t_data.get("type", old.type), t_data.get("host", old.host), t_data.get("port", old.port), submitted)
            t_config = restore_target_config(submitted, old.config_json if same else {})
            if _has_placeholder(submitted) and (not same or not _covers(submitted, old.config_json)):
                incomplete.append(t_data.get("name", "Restored Target"))
                t_data = {**t_data, "enabled": False}
            target = db.query(Target).filter_by(id=tid).first() if tid else None
            if not target:
                target = Target(
                    id=tid,
                    name=t_data.get("name", "Restored Target"),
                    type=t_data.get("type", "http"),
                    host=t_data.get("host", "localhost"),
                    port=t_data.get("port"),
                    path=t_data.get("path"),
                    check_interval=int(t_data.get("check_interval", 60)),
                    enabled=bool(t_data.get("enabled", True)),
                    tags=t_data.get("tags") or [],
                    config_json=t_config,
                )
                db.add(target)
            else:
                target.name = t_data.get("name", target.name)
                target.type = t_data.get("type", target.type)
                target.host = t_data.get("host", target.host)
                target.port = t_data.get("port", target.port)
                target.path = t_data.get("path", target.path)
                target.check_interval = int(t_data.get("check_interval", target.check_interval))
                target.enabled = bool(t_data.get("enabled", target.enabled))
                target.tags = t_data.get("tags") or []
                target.config_json = t_config
            imported_counts["targets"] += 1

        db.flush()

        # Restore status pages
        for sp_data in data.get("status_pages", []):
            spid = sp_data.get("id")
            slug = sp_data.get("slug", "restored-page")
            sp = db.query(StatusPage).filter((StatusPage.id == spid) | (StatusPage.slug == slug)).first()
            if not sp:
                sp = StatusPage(
                    id=spid,
                    name=sp_data.get("name", "Restored Status Page"),
                    slug=slug,
                    description=sp_data.get("description"),
                    monitor_ids=sp_data.get("monitor_ids") or [],
                    is_public=bool(sp_data.get("is_public", True)),
                    logo_url=sp_data.get("logo_url"),
                    custom_css=sp_data.get("custom_css"),
                )
                db.add(sp)
            else:
                sp.name = sp_data.get("name", sp.name)
                sp.slug = slug
                sp.description = sp_data.get("description", sp.description)
                sp.monitor_ids = sp_data.get("monitor_ids") or []
                sp.is_public = bool(sp_data.get("is_public", sp.is_public))
                sp.logo_url = sp_data.get("logo_url", sp.logo_url)
                sp.custom_css = sp_data.get("custom_css", sp.custom_css)
            imported_counts["status_pages"] += 1

        db.flush()

        # Restore HCP endpoints
        for h_data in data.get("hcp_tenants", []):
            values = {key: h_data[key] for key in _HCP_FIELDS if h_data.get(key) is not None}
            if values.get("password") == REDACTED:
                host, port, stored = old_hcp.get(values.get("id"), (None, None, ""))
                values["password"] = stored if (host, port) == (values.get("host"), values.get("port")) else ""
                if not values["password"]:
                    incomplete.append(values.get("name", "HCP"))
                    values["enabled"] = False
            hcp = db.query(HcpTenant).filter_by(id=values.get("id")).first()
            if hcp:
                for key, value in values.items():
                    setattr(hcp, key, value)
            else:
                db.add(HcpTenant(**values))
            imported_counts["hcp_tenants"] += 1

        db.flush()

        # Restore settings
        for s_data in data.get("settings", []):
            key = s_data.get("key")
            if not key:
                continue
            value = s_data.get("value_json")
            if isinstance(value, dict):
                value = _without_placeholders(value, old_settings.get(key, {}))
            setting = db.query(Setting).filter_by(key=key).first()
            if not setting:
                setting = Setting(key=key, value_json=value)
                db.add(setting)
            else:
                setting.value_json = value
            imported_counts["settings"] += 1

        db.commit()
        if hasattr(request.app.state, "scheduler"):
            sync_target_jobs(request.app.state.scheduler, db)
        publish_update({"type": "reload"})

        logger.info(
            "Admin '%s' restored backup (mode=%s): %d targets, %d notifications, %d status pages, %d settings",
            _user.username, mode, imported_counts["targets"], imported_counts["notifications"],
            imported_counts["status_pages"], imported_counts["settings"]
        )

        return {
            "success": True,
            "mode": mode,
            "imported": imported_counts,
            "stats": {
                "targets": imported_counts["targets"],
                "notification_channels": imported_counts["notifications"],
                "status_pages": imported_counts["status_pages"],
                "hcp_endpoints": imported_counts["hcp_tenants"],
                "settings": imported_counts["settings"],
            },
            "incomplete": incomplete,
            "message": f"Successfully restored {imported_counts['targets']} target(s), {imported_counts['notifications']} notification(s), and {imported_counts['status_pages']} status page(s)."
        }

    except Exception as e:
        db.rollback()
        logger.error("Failed importing backup: %s", e)
        raise HTTPException(status_code=500, detail=f"Database transaction failed during restore: {str(e)}")
