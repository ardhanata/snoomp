import uuid
import ipaddress
import re
import secrets
import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict, Any

from app import vault
from app.database import get_db
from app.models.status_page import StatusPage
from app.models.credential import Credential
from app.models.target import Target, normalize_tags
from app.models.user import User
from app.auth.security import require_editor, require_viewer
from app.redaction import REDACTED, describe_error, restore_target_config, reuses_secret_on_new_endpoint
from app.scheduler.runner import add_target_job, remove_target_job
from app.routes.credentials import usable, without_login
from app.services.dashboard import compile_initial_data
from app.services.incidents import end_open
from app.websockets import publish_update
from worker.tasks import execute_checker

router = APIRouter(prefix="/api/targets", tags=["Targets"])

_HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


class TargetCreateUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    type: str = Field(..., pattern="^(http|ping|tcp|dns|push|snmp|ssh|winrm|db|mongodb|redis)$")
    host: str = Field(...)
    port: Optional[int] = Field(None, ge=1, le=65535)
    path: Optional[str] = Field(None, max_length=2048)
    check_interval: int = Field(60, ge=10, le=86400)
    enabled: bool = True
    tags: List[str] = []
    config_json: Dict[str, Any] = {}
    # Shared credential. An update without this field keeps the current one.
    credential_id: Optional[str] = None

    @field_validator("host")
    @classmethod
    def validate_host(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned or len(cleaned) > 253:
            raise ValueError("Host must be between 1 and 253 characters")
        if "\x00" in cleaned or "%" in cleaned:
            raise ValueError("Invalid host")
        try:
            ipaddress.ip_address(cleaned)
            return cleaned
        except ValueError:
            if not _HOST_RE.fullmatch(cleaned):
                raise ValueError("Invalid host")
            return cleaned

    @field_validator("path")
    @classmethod
    def validate_path(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and ("\r" in v or "\n" in v or "\x00" in v):
            raise ValueError("Path must not contain control characters")
        return v

    @field_validator("tags", mode="before")
    @classmethod
    def validate_tags(cls, v):
        if isinstance(v, list):
            if len(v) > 50:
                raise ValueError("A monitor can have at most 50 tags")
            for item in v:
                if isinstance(item, str) and len(item.strip()) > 64:
                    raise ValueError("Each tag must be at most 64 characters")
        elif isinstance(v, str):
            parts = [p.strip() for p in v.split(",") if p.strip()]
            if len(parts) > 50:
                raise ValueError("A monitor can have at most 50 tags")
            if any(len(part) > 64 for part in parts):
                raise ValueError("Each tag must be at most 64 characters")
        return normalize_tags(v)


def _validate_config(cfg: Dict[str, Any], target_type: str) -> None:
    if vault.has_vault_prefix(cfg):
        raise HTTPException(status_code=400, detail="Configuration values must not use a reserved encryption prefix.")
    timeout = cfg.get("timeout")
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise HTTPException(status_code=400, detail="Timeout must be between 1 and 60 seconds.")
    count = cfg.get("count")
    if count is not None:
        if isinstance(count, bool) or not isinstance(count, (int, float)) or count <= 0 or count > 10:
            raise HTTPException(status_code=400, detail="Count must be between 1 and 10.")
    if target_type.lower() == "http" and cfg.get("scheme") is not None:
        scheme = cfg.get("scheme")
        if not isinstance(scheme, str) or scheme.strip().lower() not in ("http", "https"):
            raise HTTPException(status_code=400, detail="HTTP scheme must be 'http' or 'https'.")
    if target_type.lower() == "winrm":
        from app.checkers.winrm import VALID_AUTH_METHODS, validate_service_names

        if cfg.get("auth_method") is not None:
            auth = cfg.get("auth_method")
            if not isinstance(auth, str) or auth.strip().lower() not in VALID_AUTH_METHODS:
                raise HTTPException(status_code=400, detail="WinRM auth method must be ntlm, negotiate, or basic.")
        for flag in ("use_ssl", "ignore_tls"):
            if cfg.get(flag) is not None and not isinstance(cfg.get(flag), bool):
                raise HTTPException(status_code=400, detail=f"{flag} must be a boolean.")
        if cfg.get("services") is not None:
            try:
                validate_service_names(cfg.get("services"))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None


def _apprise_entries(cfg: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(cfg, dict):
        return []
    notifs = cfg.get("notifications")
    if not isinstance(notifs, list):
        return []
    return [n for n in notifs if isinstance(n, dict) and n.get("apprise_uri")]


def _check_apprise_admin(
    user: User,
    submitted_cfg: Dict[str, Any],
    existing_cfg: Optional[Dict[str, Any]] = None,
) -> None:
    if user.role == "admin":
        return
    submitted = _apprise_entries(submitted_cfg)
    existing = _apprise_entries(existing_cfg)
    if any(n.get("apprise_uri") != REDACTED for n in submitted) or len(submitted) != len(existing):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can add or change monitor notification addresses.",
        )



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

@router.post("")
def create_target(
    target_in: TargetCreateUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_editor),
):
    cfg = dict(target_in.config_json or {})
    _validate_config(cfg, target_in.type)
    _check_apprise_admin(current_user, cfg)
    if "notification_ids" not in cfg:
        from app.models.notification import Notification
        default_notifs = db.query(Notification).filter(
            Notification.is_default.is_(True),
            Notification.active.is_(True)
        ).all()
        if default_notifs:
            cfg["notification_ids"] = [n.id for n in default_notifs]

    plain_token: Optional[str] = None
    if target_in.type.lower() == "push":
        existing_tok = cfg.get("push_token")
        if not existing_tok or existing_tok == REDACTED:
            plain_token = secrets.token_urlsafe(32)
            cfg["push_token"] = plain_token
        elif isinstance(existing_tok, str):
            plain_token = existing_tok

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
    
    if target.enabled and hasattr(request.app.state, "scheduler"):
        add_target_job(request.app.state.scheduler, target)
        
    publish_update({"type": "reload"})

    result = target.to_dict()
    if plain_token is not None:
        result["push_token"] = plain_token
    return result

def _with_credential(target_in: TargetCreateUpdate, credential_id: Optional[str], cfg: Dict[str, Any], db: Session) -> Dict[str, Any]:
    """The config without its own sign-in, if the monitor uses a shared credential that permits its address and port."""
    if not credential_id:
        return cfg
    usable(db, credential_id, target_in.type, target_in.host, target_in.port)
    return without_login(cfg, target_in.type)


def _wanted_credential(target_in: TargetCreateUpdate, existing: Target) -> Optional[str]:
    return (target_in.credential_id if "credential_id" in target_in.model_fields_set else existing.credential_id) or None


def _merge_secrets(existing: Target, target_in: TargetCreateUpdate, stored: Dict[str, Any]) -> Dict[str, Any]:
    """Submitted config with placeholders replaced by the stored secrets."""
    if reuses_secret_on_new_endpoint(
        existing, target_in.type, target_in.host, target_in.port, target_in.config_json, path=target_in.path
    ):
        raise HTTPException(
            status_code=400,
            detail="The address of this monitor changed. Enter its password, community string or headers again.",
        )
    return restore_target_config(target_in.config_json, stored)


@router.put("/{target_id}")
def update_target(
    target_id: str,
    target_in: TargetCreateUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_editor),
):
    target = db.query(Target).filter(Target.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")

    _validate_config(target_in.config_json, target_in.type)
    _check_apprise_admin(current_user, target_in.config_json, target.config_json)
    credential_id = _wanted_credential(target_in, target)
    target_in.config_json = _with_credential(target_in, credential_id, target_in.config_json, db)
    new_cfg = _merge_secrets(target, target_in, target.config_json)

    if target_in.type.lower() == "push":
        existing_token = target.config_json_raw().get("push_token")
        submitted_token = new_cfg.get("push_token")
        if not submitted_token or submitted_token == REDACTED:
            new_cfg["push_token"] = existing_token or secrets.token_urlsafe(32)

    # A new name or tag needs no new check; a tag can change on every monitor at once.
    check_now = (
        not target.enabled
        or (target.type, target.host, target.port, target.path, target.check_interval, target.credential_id)
        != (target_in.type, target_in.host, target_in.port, target_in.path, target_in.check_interval, credential_id)
        or target.config_json != new_cfg
    )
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
    
    if hasattr(request.app.state, "scheduler"):
        if target.enabled:
            add_target_job(request.app.state.scheduler, target, delay=0 if check_now else None)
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
    _validate_config(target_in.config_json, target_in.type)
    credential_id = target_in.credential_id or None
    existing = db.query(Target).filter(Target.id == target_id).first() if target_id else None
    if target_id and existing is None:
        raise HTTPException(status_code=404, detail="Target not found")
    if existing:
        credential_id = _wanted_credential(target_in, existing)
    target_in.config_json = _with_credential(target_in, credential_id, target_in.config_json, db)
    shared = db.get(Credential, credential_id) if credential_id else None
    cfg = dict(target_in.config_json or {})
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
        res = await asyncio.wait_for(execute_checker(temp_target, shared), timeout=18.0)
        if isinstance(res, dict) and isinstance(res.get("details"), dict):
            res["details"] = {k: v for k, v in res["details"].items() if k != "query_result"}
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
            "error": f"Connection test failed: {describe_error(e)}",
            "details": {}
        }


@router.get("/{target_id}/push-token", dependencies=[Depends(require_editor)])
def get_push_token(target_id: str, db: Session = Depends(get_db)):
    target = db.query(Target).filter(Target.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")
    if target.type.lower() != "push":
        raise HTTPException(status_code=400, detail="Target monitor is not a push monitor")
    raw = target.config_json_raw()
    token = raw.get("push_token")
    if not token:
        token = secrets.token_urlsafe(32)
        target.config_json = {**raw, "push_token": token}
        db.commit()
    return {"push_token": token}


@router.post("/{target_id}/push-token/rotate", dependencies=[Depends(require_editor)])
def rotate_push_token(target_id: str, db: Session = Depends(get_db)):
    target = db.query(Target).filter(Target.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")
    if target.type.lower() != "push":
        raise HTTPException(status_code=400, detail="Target monitor is not a push monitor")
    new_token = secrets.token_urlsafe(32)
    target.config_json = {**target.config_json_raw(), "push_token": new_token}
    db.commit()
    return {"push_token": new_token}

@router.post("/{target_id}/refresh", dependencies=[Depends(require_editor)])
def refresh_target(target_id: str, db: Session = Depends(get_db)):
    from worker.tasks import run_check_task
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target monitor not found")
    run_check_task.delay(target.id)
    return {"status": "ok", "message": "Check queued"}

