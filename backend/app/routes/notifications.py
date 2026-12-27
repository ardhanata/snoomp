import logging
from typing import Dict, Any, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import audit, vault
from app.database import get_db
from app.auth.security import require_admin, require_viewer
from app.models.notification import Notification
from app.redaction import REDACTED, reuses_channel_secret_on_new_destination
from app.models.target import Target
from app.services.notification_service import (
    test_notification_channel,
    validate_apprise_uris,
    get_apprise_service_catalog,
)
from app.websockets import publish_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])

class AppriseValidateRequest(BaseModel):
    uris: Any

class NotificationCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    type: str = Field(..., min_length=1, max_length=64)
    config: Dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False
    active: bool = True
    apply_existing: bool = False

class NotificationUpdateRequest(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    is_default: Optional[bool] = None
    active: Optional[bool] = None
    apply_existing: bool = False

class NotificationTestRequest(BaseModel):
    name: str = "Test Channel"
    type: str
    config: Dict[str, Any] = Field(default_factory=dict)
    # The saved channel being edited, so its hidden secrets can be used in the test.
    notification_id: Optional[str] = None


@router.get("/apprise/services", response_model=List[Dict[str, Any]])
def list_apprise_services(_user=Depends(require_viewer)):
    """Return catalog of all 140+ native notification services supported by Apprise."""
    return get_apprise_service_catalog()


@router.post("/apprise/validate", response_model=Dict[str, Any])
def validate_apprise(payload: AppriseValidateRequest, _user=Depends(require_admin)):
    """Validate syntax and parseability of one or more Apprise destination URIs."""
    return validate_apprise_uris(payload.uris)


@router.get("", response_model=List[Dict[str, Any]])
def list_notifications(db: Session = Depends(get_db), _user=Depends(require_viewer)):
    """List all configured notification channels."""
    notifs = db.query(Notification).order_by(Notification.created_at.asc()).all()
    return [n.to_dict() for n in notifs]


@router.get("/{notification_id}", response_model=Dict[str, Any])
def get_notification(notification_id: str, db: Session = Depends(get_db), _user=Depends(require_viewer)):
    """Get single notification channel by ID."""
    notif = db.query(Notification).filter_by(id=notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification channel not found")
    return notif.to_dict()


def _reject_vault_prefix(config: Optional[Dict[str, Any]]) -> None:
    if config and vault.has_vault_prefix(config):
        raise HTTPException(status_code=400, detail=f"Values starting with {vault.PREFIX} cannot be submitted.")


@router.post("", response_model=Dict[str, Any], status_code=status.HTTP_201_CREATED)
def create_notification(
    payload: NotificationCreateRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin)
):
    """Create a new notification channel using Apprise alert engine."""
    _reject_vault_prefix(payload.config)
    notif = Notification(
        name=payload.name.strip(),
        type=payload.type.strip().lower(),
        is_default=payload.is_default,
        active=payload.active,
        config_json=payload.config or {},
    )
    db.add(notif)
    db.flush()

    # Apply new notification channel to all existing targets if requested
    modified = []
    if payload.apply_existing:
        targets = db.query(Target).all()
        to_update = [t for t in targets if notif.id not in (t.config_json or {}).get("notification_ids", [])]
        if to_update:
            with audit.summary(db, "changed", "Notification channel", notif.name, object_id=notif.id) as changes:
                for t in to_update:
                    cfg = dict(t.config_json or {})
                    notif_ids = list(cfg.get("notification_ids") or [])
                    notif_ids.append(notif.id)
                    cfg["notification_ids"] = notif_ids
                    t.config_json = cfg
                    modified.append(t.name)
                changes.append(audit.fact("Applied to", modified))

    db.commit()
    db.refresh(notif)
    if modified:
        publish_update({"type": "reload"})
    logger.info("Notification channel '%s' (%s) created by %s", notif.name, notif.type, _user.username)
    return notif.to_dict()


def _merge_config(stored: Optional[Dict[str, Any]], submitted: Dict[str, Any]) -> Dict[str, Any]:
    """Submitted settings over the stored ones; a placeholder keeps the stored secret."""
    return {**(stored or {}), **{k: v for k, v in submitted.items() if v != REDACTED}}


@router.put("/{notification_id}", response_model=Dict[str, Any])
def update_notification(
    notification_id: str,
    payload: NotificationUpdateRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin)
):
    """Update an existing notification channel."""
    notif = db.query(Notification).filter_by(id=notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification channel not found")

    _reject_vault_prefix(payload.config)
    old_type = notif.type
    old_raw = notif.config_json_raw()
    new_type = payload.type if payload.type is not None else old_type
    if reuses_channel_secret_on_new_destination(old_type, old_raw, new_type, payload.config or {}):
        raise HTTPException(status_code=400, detail="Channel type or destination changed. Enter credentials again.")

    if payload.name is not None:
        notif.name = payload.name.strip()
    if payload.type is not None:
        notif.type = payload.type.strip().lower()
    if payload.is_default is not None:
        notif.is_default = payload.is_default
    if payload.active is not None:
        notif.active = payload.active
    if payload.config is not None:
        notif.config_json = _merge_config(notif.config_json, payload.config)

    modified = []
    if payload.apply_existing:
        targets = db.query(Target).all()
        to_update = [t for t in targets if notif.id not in (t.config_json or {}).get("notification_ids", [])]
        if to_update:
            with audit.summary(db, "changed", "Notification channel", notif.name, object_id=notif.id) as changes:
                for t in to_update:
                    cfg = dict(t.config_json or {})
                    notif_ids = list(cfg.get("notification_ids") or [])
                    notif_ids.append(notif.id)
                    cfg["notification_ids"] = notif_ids
                    t.config_json = cfg
                    modified.append(t.name)
                changes.append(audit.fact("Applied to", modified))

    db.commit()
    db.refresh(notif)
    if modified:
        publish_update({"type": "reload"})
    logger.info("Notification channel '%s' updated by %s", notif.name, _user.username)
    return notif.to_dict()


@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification(
    notification_id: str,
    db: Session = Depends(get_db),
    _user=Depends(require_admin)
):
    """Delete a notification channel and dissociate from monitors."""
    notif = db.query(Notification).filter_by(id=notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification channel not found")

    # Clean up reference from all targets
    modified = []
    targets = db.query(Target).all()
    to_update = [t for t in targets if notification_id in ((t.config_json or {}).get("notification_ids") or [])]
    if to_update:
        with audit.summary(db, "changed", "Notification channel", notif.name, object_id=notif.id) as changes:
            for t in to_update:
                cfg = dict(t.config_json or {})
                cfg["notification_ids"] = [nid for nid in cfg.get("notification_ids", []) if nid != notification_id]
                t.config_json = cfg
                modified.append(t.name)
            changes.append(audit.fact("Removed from", modified))

    db.delete(notif)
    db.commit()
    if modified:
        publish_update({"type": "reload"})
    logger.info("Notification channel '%s' deleted by %s", notif.name, _user.username)
    return None


@router.post("/test", response_model=Dict[str, Any])
def test_notification(
    payload: NotificationTestRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin)
):
    """Send immediate test alert to verify notification channel settings."""
    _reject_vault_prefix(payload.config)
    cfg = payload.config
    if payload.notification_id:
        saved = db.query(Notification).filter_by(id=payload.notification_id).first()
        if not saved:
            raise HTTPException(status_code=404, detail="Notification channel not found")
        saved_raw = saved.config_json_raw()
        if reuses_channel_secret_on_new_destination(saved.type, saved_raw, payload.type, payload.config or {}):
            raise HTTPException(status_code=400, detail="Channel type or destination changed. Enter credentials again.")
        cfg = _merge_config(saved_raw, cfg)
    result = test_notification_channel(
        notif_type=payload.type,
        name=payload.name,
        cfg=cfg
    )
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message", "Test alert delivery failed"))
    return result
