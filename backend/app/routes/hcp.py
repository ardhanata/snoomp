import asyncio
import ipaddress
import logging
import re
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app import vault
from app.database import get_db
from app.auth.security import require_viewer, require_editor
from app.models.hcp import HcpTenant
from app.redaction import REDACTED, describe_error
from app.services import hcp_service, hcp_sync, history
from app.websockets import publish_update

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/hcp", tags=["HCP Object Storage"])

_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def _validate_host(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or "%" in cleaned:
        raise ValueError("Host must be a valid hostname or IP address.")
    try:
        ipaddress.ip_address(cleaned)
        return cleaned
    except ValueError:
        pass
    if not _HOSTNAME_RE.fullmatch(cleaned):
        raise ValueError("Host must be a valid hostname or IP address.")
    return cleaned


def _validate_username(value: str) -> str:
    cleaned = value.strip()
    if cleaned.upper().startswith("HCP ") or ":" in cleaned:
        raise ValueError("Username must not start with 'HCP ' or contain ':'.")
    return cleaned


def _reject_sealed_password(password: str) -> None:
    if password.startswith(vault.PREFIX):
        raise HTTPException(
            status_code=400,
            detail="Password must not start with the internal encryption prefix.",
        )


class HcpTenantCreateUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(9090, ge=1, le=65535)
    tenant_name: str = Field("*", max_length=100)
    is_cluster: bool = False
    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(...)
    ignore_tls: bool = False
    site: Optional[str] = None
    enabled: bool = True
    check_interval: int = Field(300, ge=30, le=86400)

    @field_validator("host")
    @classmethod
    def check_host(cls, v: str) -> str:
        return _validate_host(v)

    @field_validator("username")
    @classmethod
    def check_username(cls, v: str) -> str:
        return _validate_username(v)


class HcpTestPayload(BaseModel):
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(9090, ge=1, le=65535)
    tenant_name: str = Field("*", max_length=100)
    is_cluster: bool = False
    username: str = Field(..., min_length=1)
    password: str = Field(...)
    ignore_tls: bool = False
    existing_tenant_id: Optional[str] = None

    @field_validator("host")
    @classmethod
    def check_host(cls, v: str) -> str:
        return _validate_host(v)

    @field_validator("username")
    @classmethod
    def check_username(cls, v: str) -> str:
        return _validate_username(v)


@router.get("/tenants", dependencies=[Depends(require_viewer)])
def list_hcp_tenants_endpoint(db: Session = Depends(get_db)):
    """List all configured HCP tenants with their cached storage and quota metrics."""
    tenants = db.query(HcpTenant).order_by(HcpTenant.created_at.desc()).all()
    return [t.to_dict(include_metrics=True) for t in tenants]


@router.get("/tenants/{tenant_id}", dependencies=[Depends(require_viewer)])
def get_hcp_tenant(tenant_id: str, db: Session = Depends(get_db)):
    """Get single HCP tenant details and full namespace metrics."""
    tenant = db.query(HcpTenant).filter(HcpTenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="HCP tenant not found")
    return tenant.to_dict(include_metrics=True)


@router.post("/tenants", dependencies=[Depends(require_editor)])
async def create_hcp_tenant(payload: HcpTenantCreateUpdate, db: Session = Depends(get_db)):
    """Create a new HCP tenant or cluster endpoint and perform initial discovery sync."""
    _reject_sealed_password(payload.password)
    effective_tenant = "*" if payload.is_cluster else (payload.tenant_name.strip() or "default")
    tenant = HcpTenant(
        name=payload.name,
        host=payload.host.strip(),
        port=payload.port,
        tenant_name=effective_tenant,
        is_cluster=payload.is_cluster,
        username=payload.username.strip(),
        password=payload.password,
        ignore_tls=payload.ignore_tls,
        site=payload.site.strip().lower() if payload.site else None,
        enabled=payload.enabled,
        check_interval=payload.check_interval,
    )
    db.add(tenant)
    db.commit()
    db.refresh(tenant)

    if tenant.enabled:
        await hcp_sync.sync(tenant, db)
        db.refresh(tenant)

    history.clear_cache()
    publish_update({"type": "hcp_reload"})
    return tenant.to_dict(include_metrics=True)


def _keeps_password(submitted: str) -> bool:
    return not submitted or submitted == REDACTED


def _require_same_endpoint(tenant: HcpTenant, host: str, port: int, ignore_tls: bool = False) -> None:
    """The stored password may only be sent to the address it was entered for."""
    if (host.strip().lower(), port) != ((tenant.host or "").strip().lower(), tenant.port):
        raise HTTPException(
            status_code=400,
            detail="The host or port changed. Enter the password again.",
        )
    if ignore_tls and not tenant.ignore_tls:
        raise HTTPException(
            status_code=400,
            detail="TLS verification was turned off. Enter the password again.",
        )


@router.put("/tenants/{tenant_id}", dependencies=[Depends(require_editor)])
async def update_hcp_tenant(tenant_id: str, payload: HcpTenantCreateUpdate, db: Session = Depends(get_db)):
    """Update HCP tenant configuration and merge credentials if redacted."""
    tenant = db.query(HcpTenant).filter(HcpTenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="HCP tenant not found")

    _reject_sealed_password(payload.password)
    if _keeps_password(payload.password):
        _require_same_endpoint(tenant, payload.host, payload.port, payload.ignore_tls)

    tenant.name = payload.name
    tenant.host = payload.host.strip()
    tenant.port = payload.port
    tenant.is_cluster = payload.is_cluster
    tenant.tenant_name = "*" if payload.is_cluster else (payload.tenant_name.strip() or "default")
    tenant.username = payload.username.strip()

    if not _keeps_password(payload.password):
        tenant.password = payload.password

    tenant.ignore_tls = payload.ignore_tls
    tenant.site = payload.site.strip().lower() if payload.site else None
    tenant.enabled = payload.enabled
    tenant.check_interval = payload.check_interval

    db.commit()
    db.refresh(tenant)

    history.clear_cache()
    publish_update({"type": "hcp_reload"})
    return tenant.to_dict(include_metrics=True)


@router.delete("/tenants/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_editor)])
def delete_hcp_tenant(tenant_id: str, db: Session = Depends(get_db)):
    """Delete an HCP tenant configuration."""
    tenant = db.query(HcpTenant).filter(HcpTenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="HCP tenant not found")

    db.delete(tenant)
    db.commit()
    history.clear_cache()
    publish_update({"type": "hcp_reload"})
    return


@router.post("/tenants/{tenant_id}/sync", dependencies=[Depends(require_editor)])
async def sync_hcp_tenant(tenant_id: str, db: Session = Depends(get_db)):
    """Forces an immediate live refresh of HCP storage and quota metrics."""
    tenant = db.query(HcpTenant).filter(HcpTenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="HCP tenant not found")

    await hcp_sync.sync(tenant, db)
    db.refresh(tenant)
    return tenant.to_dict(include_metrics=True)


@router.post("/test", dependencies=[Depends(require_editor)])
async def test_hcp_connection(payload: HcpTestPayload, db: Session = Depends(get_db)):
    """Executes a live verification probe against HCP MAPI endpoint without modifying DB."""
    pwd = payload.password
    _reject_sealed_password(pwd)
    if _keeps_password(pwd) and payload.existing_tenant_id:
        existing = db.query(HcpTenant).filter(HcpTenant.id == payload.existing_tenant_id).first()
        if existing:
            _require_same_endpoint(existing, payload.host, payload.port, payload.ignore_tls)
            pwd = existing.password

    try:
        if payload.is_cluster:
            tenants = await asyncio.wait_for(
                hcp_service.list_hcp_tenants(
                    host=payload.host.strip(),
                    port=payload.port,
                    username=payload.username.strip(),
                    password=pwd,
                    ignore_tls=payload.ignore_tls,
                    timeout_sec=5.0,
                ),
                timeout=15.0,
            )
            sample_names = ", ".join(tenants[:6])
            suffix = "..." if len(tenants) > 6 else ""
            return {
                "status": "ok",
                "message": f"Connected. {len(tenants)} tenants found.",
                "discovered_tenants": tenants,
            }

        effective_tenant = payload.tenant_name.strip() or "default"
        res = await asyncio.wait_for(
            hcp_service.query_hcp_tenant_mapi(
                host=payload.host.strip(),
                port=payload.port,
                tenant_name=effective_tenant,
                username=payload.username.strip(),
                password=pwd,
                ignore_tls=payload.ignore_tls,
                timeout_sec=5.0,
            ),
            timeout=15.0,
        )
        ns_count = len(res.get("namespaces", []))
        used_fmt = res.get("tenant", {}).get("storage_used_formatted", "0 B")
        quota_fmt = res.get("tenant", {}).get("hard_quota_formatted", "Unlimited")
        ms = res.get("response_time_ms", 0)

        return {
            "status": "ok",
            "message": f"Connected. {ns_count} buckets found.",
            "details": res,
        }
    except PermissionError as pe:
        return {
            "status": "down",
            "error": str(pe),
            "response_time_ms": 0.0,
        }
    except LookupError as le:
        return {
            "status": "down",
            "error": str(le),
            "response_time_ms": 0.0,
        }
    except Exception as e:
        logger.warning("HCP connection test to %r:%s failed: %s", payload.host, payload.port, describe_error(e))
        return {
            "status": "down",
            "error": "Could not connect to the HCP Management API. Check the host, port, and TLS settings.",
            "response_time_ms": 0.0,
        }
