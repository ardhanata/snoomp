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

from app import audit
from app.database import get_db
from app.auth.security import require_admin
from app.models.credential import Credential, DEFAULT_PORTS
from app.models.hcp import HcpTenant
from app.models.target import Target
from app.redaction import (
    REDACTED,
    describe_error,
    redact_target_config,
    restore_target_config,
    reuses_channel_secret_on_new_destination,
    reuses_secret_on_new_endpoint,
)
from app.models.notification import Notification
from app.models.status_page import StatusPage
from app.models.setting import Setting
from app.scheduler.runner import sync_target_jobs
from app.services.incidents import end_open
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


def _port_set(allowed_ports: Any, kind: Optional[str]) -> Optional[set]:
    if not allowed_ports:
        default_port = DEFAULT_PORTS.get((kind or "").lower())
        return {default_port} if default_port is not None else set()
    if not isinstance(allowed_ports, list):
        return None
    out = set()
    for p in allowed_ports:
        if isinstance(p, bool):
            return None
        try:
            out.add(int(p))
        except (TypeError, ValueError):
            return None
    return out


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
        "generator": "Snoomp",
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
                    "credential_id": t.credential_id,
                }
                for t in targets
            ],
            # Which secrets exist, but not the secrets
            "credentials": [{
                "id": c.id,
                "name": c.name,
                "kind": c.kind,
                "username": c.username,
                "allowed_hosts": c.allowed_hosts or [],
                "allowed_ports": c.allowed_ports,
                "ssh_host_keys": c.ssh_host_keys,
                "secrets": {k: REDACTED for k, v in (c.secret_json or {}).items() if v},
            } for c in db.query(Credential)],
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

    audit.record(db, "exported", "Backup", filename)
    db.commit()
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
        logger.warning("Rejected invalid backup JSON upload: %s", describe_error(e))
        raise HTTPException(status_code=400, detail="Invalid JSON file format.")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid backup file: missing root 'data' object")

    audit.pause(db)
    imported_counts = {"targets": 0, "notifications": 0, "status_pages": 0, "hcp_tenants": 0, "settings": 0}

    try:
        # The file has no credentials, so those of the same monitor, channel or endpoint stay. They are
        # still encrypted here, and stay valid because the id does not change.
        old_targets = {
            t.id: Target(
                type=t.type,
                host=t.host,
                port=t.port,
                path=t.path,
                config_json=t.config_json or {},
                credential_id=t.credential_id,
            )
            for t in db.query(Target)
        }
        old_credentials = {
            c.id: (c.secret_json or {}, c.allowed_hosts or [], c.allowed_ports, c.ssh_host_keys, c.kind)
            for c in db.query(Credential)
        }
        old_channels = {n.id: (n.type, n.config_json or {}, n.config_json_raw() or {}) for n in db.query(Notification)}
        old_hcp = {
            h.id: ((h.host or "").strip().lower(), h.port, bool(h.ignore_tls), h.password_stored)
            for h in db.query(HcpTenant)
        }
        old_settings = {s.key: s.value_json or {} for s in db.query(Setting)}
        #: Without its credentials an item stays off, or it would report an outage and lock accounts
        incomplete = []

        # Clean existing records if replace mode
        if mode == "replace":
            db.query(StatusPage).delete()
            db.query(Target).delete()
            if "credentials" in data:
                db.query(Credential).delete()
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
            old_channel = old_channels.get(nid)
            if old_channel is not None:
                old_type, old_sealed, old_raw = old_channel
                keep_secrets = not reuses_channel_secret_on_new_destination(
                    old_type, old_raw, n_data.get("type", old_type), submitted
                )
                n_config = _without_placeholders(submitted, old_sealed if keep_secrets else {})
            else:
                n_config = _without_placeholders(submitted, {})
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

        # Restore shared credentials
        credential_ids = {}
        for c_data in data.get("credentials", []):
            cid, name = c_data.get("id"), c_data.get("name", "Restored credential")
            hosts = [h for h in c_data.get("allowed_hosts") or [] if isinstance(h, str)]
            ports = c_data.get("allowed_ports")
            host_keys = c_data.get("ssh_host_keys")
            kind = c_data.get("kind", "ssh")
            old_cred = old_credentials.get(cid)
            if old_cred is not None:
                stored, permitted, old_ports, old_host_keys, old_kind = old_cred
                new_port_set = _port_set(ports, kind)
                old_port_set = _port_set(old_ports, old_kind)
                # Keep stored secrets only when scope and pinned host keys do not widen or change.
                if (
                    kind != old_kind
                    or not set(hosts) <= set(permitted)
                    or new_port_set is None
                    or old_port_set is None
                    or not new_port_set <= old_port_set
                    or (host_keys or {}) != (old_host_keys or {})
                ):
                    stored = {}
            else:
                stored = {}
            wanted = c_data.get("secrets") or {}
            secrets = {k: v for k, v in _without_placeholders(wanted, stored).items() if v}
            if set(secrets) != set(wanted) or not secrets:
                incomplete.append(name)
            c = db.query(Credential).filter((Credential.id == cid) | (Credential.name == name)).first()
            if c is None:
                c = Credential(id=cid)
                db.add(c)
            elif c.id != cid:
                # The same name with another id: another credential, which stays as it is.
                credential_ids[cid] = c.id
                continue
            c.name, c.kind, c.username = name, kind, c_data.get("username")
            c.allowed_hosts, c.secret_json = hosts, secrets
            c.allowed_ports = ports if isinstance(ports, list) else None
            c.ssh_host_keys = host_keys if isinstance(host_keys, dict) else None
            db.flush()
            credential_ids[cid] = c.id

        # Restore targets
        for t_data in data.get("targets", []):
            tid = t_data.get("id")
            submitted, old = t_data.get("config_json") or {}, old_targets.get(tid)
            # A password goes only to the address it was entered for, also when a file says otherwise.
            same = old is not None and not reuses_secret_on_new_endpoint(
                old,
                t_data.get("type", old.type),
                t_data.get("host", old.host),
                t_data.get("port", old.port),
                submitted,
                path=t_data.get("path", old.path),
            )
            shared_id = t_data["credential_id"] if "credential_id" in t_data else old.credential_id if old else None
            shared_id = credential_ids.get(shared_id, shared_id)
            shared = db.get(Credential, shared_id) if shared_id else None
            target_port = t_data.get("port", old.port if old else None)
            if shared_id and not (
                shared
                and shared.secret_json
                and shared.kind == t_data.get("type")
                and shared.permits(t_data.get("host"), port=target_port)
            ):
                incomplete.append(t_data.get("name", "Restored Target"))
                t_data = {**t_data, "enabled": False}
                shared = None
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
                    credential_id=shared.id if shared else None,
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
                target.credential_id = shared.id if shared else None
                if not target.enabled:
                    end_open(db, target.id)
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
                old_host, old_port, old_ignore_tls, stored = old_hcp.get(values.get("id"), (None, None, False, ""))
                new_host = (values.get("host") or "").strip().lower()
                tls_downgrade = bool(values.get("ignore_tls", old_ignore_tls)) and not old_ignore_tls
                same_hcp = (
                    old_host is not None
                    and (old_host, old_port) == (new_host, values.get("port"))
                    and not tls_downgrade
                )
                values["password"] = stored if same_hcp else ""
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

        audit.record(db, "imported", "Backup", file.filename or "Backup", [
            audit.fact("Mode", mode), *(audit.fact(k.replace("_", " ").capitalize(), n) for k, n in imported_counts.items() if n)])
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
            "incomplete": list(dict.fromkeys(incomplete)),
            "message": f"Successfully restored {imported_counts['targets']} target(s), {imported_counts['notifications']} notification(s), and {imported_counts['status_pages']} status page(s)."
        }

    except Exception as e:
        db.rollback()
        logger.error("Failed importing backup: %s", describe_error(e))
        raise HTTPException(status_code=500, detail="Could not restore the backup. Check the server logs.")
