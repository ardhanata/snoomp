import uuid
import json
import os
import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict, Any

from app.database import get_db
from app.models.status_page import StatusPage
from app.models.credential import Credential
from app.models.target import Target, normalize_tags
from app.auth.security import require_editor, require_viewer
from app.redaction import restore_target_config, reuses_secret_on_new_endpoint
from app.scheduler.runner import add_target_job, remove_target_job
from app.routes.credentials import usable, without_login
from app.services.dashboard import compile_initial_data
from app.services.incidents import end_open
from app.websockets import publish_update
from worker.tasks import execute_checker

router = APIRouter(prefix="/api/targets", tags=["Targets"])

class TargetCreateUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    type: str = Field(..., pattern="^(http|ping|tcp|dns|push|snmp|ssh|db|mongodb|redis)$")
    host: str = Field(...)
    port: Optional[int] = None
    path: Optional[str] = None
    check_interval: int = Field(60, ge=10, le=86400)
    enabled: bool = True
    tags: List[str] = []
    config_json: Dict[str, Any] = {}
    #: Shared credential. An update without this field keeps the current one.
    credential_id: Optional[str] = None

    @field_validator("tags", mode="before")
    @classmethod
    def validate_tags(cls, v):
        return normalize_tags(v)



@router.get("", dependencies=[Depends(require_viewer)])
@router.get("/", dependencies=[Depends(require_viewer)])
def list_targets(db: Session = Depends(get_db)):
    return compile_initial_data(db)

@router.get("/{target_id}", dependencies=[Depends(require_viewer)])
def get_target(target_id: str, db: Session = Depends(get_db)):
    target = db.query(Target).filter(Target.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")
    return target.to_dict()

@router.post("", dependencies=[Depends(require_editor)])
def create_target(target_in: TargetCreateUpdate, request: Request, db: Session = Depends(get_db)):
    cfg = dict(target_in.config_json or {})
    if "notification_ids" not in cfg:
        from app.models.notification import Notification
        default_notifs = db.query(Notification).filter(
            Notification.is_default.is_(True),
            Notification.active.is_(True)
        ).all()
        if default_notifs:
            cfg["notification_ids"] = [n.id for n in default_notifs]

    cfg = _with_credential(target_in, target_in.credential_id, cfg, db)
    target = Target(
        id=str(uuid.uuid4()),
        credential_id=target_in.credential_id or None,
        name=target_in.name,
        type=target_in.type,
        host=target_in.host,
        port=target_in.port,
        path=target_in.path,
        check_interval=target_in.check_interval,
        enabled=target_in.enabled,
        tags=normalize_tags(target_in.tags),
        config_json=cfg
    )
    db.add(target)
    db.commit()
    db.refresh(target)
    
    # Register to dynamic scheduler if enabled
    if target.enabled and hasattr(request.app.state, "scheduler"):
        add_target_job(request.app.state.scheduler, target)
        
    publish_update({"type": "reload"})

    return target.to_dict()

def _with_credential(target_in: TargetCreateUpdate, credential_id: Optional[str], cfg: Dict[str, Any], db: Session) -> Dict[str, Any]:
    """The config without its own sign-in, if the monitor uses a shared credential that permits its address."""
    if not credential_id:
        return cfg
    usable(db, credential_id, target_in.type, target_in.host)
    return without_login(cfg, target_in.type)


def _wanted_credential(target_in: TargetCreateUpdate, existing: Target) -> Optional[str]:
    return (target_in.credential_id if "credential_id" in target_in.model_fields_set else existing.credential_id) or None


def _merge_secrets(existing: Target, target_in: TargetCreateUpdate, stored: Dict[str, Any]) -> Dict[str, Any]:
    """Submitted config with placeholders replaced by the stored secrets."""
    if reuses_secret_on_new_endpoint(existing, target_in.type, target_in.host, target_in.port, target_in.config_json):
        raise HTTPException(
            status_code=400,
            detail="The address of this monitor changed. Enter its password, community string or headers again.",
        )
    return restore_target_config(target_in.config_json, stored)


@router.put("/{target_id}", dependencies=[Depends(require_editor)])
def update_target(target_id: str, target_in: TargetCreateUpdate, request: Request, db: Session = Depends(get_db)):
    target = db.query(Target).filter(Target.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")

    credential_id = _wanted_credential(target_in, target)
    target_in.config_json = _with_credential(target_in, credential_id, target_in.config_json, db)
    new_cfg = _merge_secrets(target, target_in, target.config_json)

    target.name = target_in.name
    target.type = target_in.type
    target.host = target_in.host
    target.port = target_in.port
    target.path = target_in.path
    target.check_interval = target_in.check_interval
    target.enabled = target_in.enabled
    target.tags = normalize_tags(target_in.tags)

    target.config_json = new_cfg
    target.credential_id = credential_id
    if not target.enabled:
        end_open(db, target.id)

    db.commit()
    db.refresh(target)
    
    # Update scheduler job
    if hasattr(request.app.state, "scheduler"):
        if target.enabled:
            add_target_job(request.app.state.scheduler, target)
        else:
            remove_target_job(request.app.state.scheduler, target.id)
            
    publish_update({"type": "reload"})

    return target.to_dict()

@router.delete("/{target_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_editor)])
def delete_target(target_id: str, request: Request, db: Session = Depends(get_db)):
    target = db.query(Target).filter(Target.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")
        
    for page in db.query(StatusPage):
        if target_id in (page.monitor_ids or []):
            page.monitor_ids = [i for i in page.monitor_ids if i != target_id]
    end_open(db, target_id)
    db.delete(target)
    db.commit()
    
    # Remove from scheduler
    if hasattr(request.app.state, "scheduler"):
        remove_target_job(request.app.state.scheduler, target_id)

    publish_update({"type": "reload"})

@router.post("/test", dependencies=[Depends(require_editor)])
async def test_target_connection(
    target_in: TargetCreateUpdate,
    target_id: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """Executes a one-off immediate test connection without saving to the DB."""
    # Merge redacted secrets if testing an existing saved target
    credential_id = target_in.credential_id or None
    existing = db.query(Target).filter(Target.id == target_id).first() if target_id else None
    if existing:
        credential_id = _wanted_credential(target_in, existing)
    target_in.config_json = _with_credential(target_in, credential_id, target_in.config_json, db)
    shared = db.get(Credential, credential_id) if credential_id else None
    cfg = dict(target_in.config_json or {})
    if target_id:
        if existing:
            cfg = _merge_secrets(existing, target_in, existing.config_json_raw())

    temp_target = Target(
        id="test-temp",
        name=target_in.name,
        type=target_in.type,
        host=target_in.host,
        port=target_in.port,
        path=target_in.path,
        enabled=True,
        config_json=cfg
    )
    
    try:
        # Cap test timeout to prevent long-running probes from hanging the request
        res = await asyncio.wait_for(execute_checker(temp_target, shared), timeout=18.0)
        return res
    except asyncio.TimeoutError:
        return {
            "status": "down",
            "response_time_ms": 0.0,
            "error": "Connection test timed out after 18s (check credentials, port, or firewall)",
            "details": {}
        }
    except Exception as e:
        return {
            "status": "down",
            "response_time_ms": 0.0,
            "error": f"Connection test failed: {str(e)}",
            "details": {}
        }

@router.post("/{target_id}/refresh", dependencies=[Depends(require_editor)])
def refresh_target(target_id: str, db: Session = Depends(get_db)):
    """Triggers an immediate background check for the monitor."""
    from worker.tasks import run_check_task
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")
    run_check_task.delay(target.id)
    return {"status": "ok", "message": "Check queued"}

