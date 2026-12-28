"""
PDF report downloads.

Each endpoint returns a finished application/pdf with a Content-Disposition
attachment header, so the browser downloads a file rather than opening a print
dialog. Metrics are computed here from the same helpers the dashboard uses, so
the document and the screen cannot disagree.
"""

import asyncio
import datetime
import hashlib
import logging
import re
import threading
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import not_
from sqlalchemy.orm import Session

from app.auth.security import require_viewer
from app.database import get_db
from app.models.hcp import HcpTenant
from app.models.incident import Incident
from app.models.status_page import StatusPage
from app.models.target import Target
from app.redaction import describe_error
from app.reports import (
    build_executive_report,
    build_fleet_report,
    build_hcp_cluster_report,
    build_hcp_tenant_report,
    build_monitor_report,
    build_utilization_report,
)
from app.routes.dashboard import get_sla_trend, get_target_report
from app.services import executive, findings, hcp_sync, history, maintenance
from app.services.dashboard import compile_initial_data
from app.services.hcp_service import query_hcp_cluster_mapi, query_hcp_tenant_mapi
from app.services.settings_store import get_section
from app.services.utilization_report import get_target_utilization_report

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reports", tags=["reports"])

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_PDF_SLOTS = threading.BoundedSemaphore(2)


def _with_pdf_slot(fn):
    """Limit concurrent PDF renders so bursts cannot exhaust worker threads or memory."""
    if not _PDF_SLOTS.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Too many reports are being generated. Try again in a moment.")
    try:
        return fn()
    finally:
        _PDF_SLOTS.release()


def _filename(*parts: str) -> str:
    """Filesystem-safe, sortable filename: leading date, then the subject."""
    stamp = (datetime.datetime.utcnow() + history.WIB).strftime("%Y%m%d-%H%M")
    slug = "-".join(_SAFE.sub("-", p).strip("-") for p in parts if p).strip("-")
    return f"snoomp-{slug}-{stamp}.pdf"[:120]


def _pdf(data: bytes, filename: str) -> Response:
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            # The report is a point-in-time snapshot; a cached copy would be wrong.
            "Cache-Control": "no-store",
        },
    )


_PERIOD_NAMES = {24: "the last 24 hours", 168: "the last 7 days", 720: "the last 30 days", 2160: "the last 90 days"}


def _sla_target(db: Session) -> float:
    """
    Instance SLA target from settings.

    Settings are key/value with a JSON payload, and the SLA block is one key
    holding {normal, warning, critical}. Falls back to the documented default
    rather than failing the download — a report with the default target is more
    useful than no report.
    """
    try:
        from app.models.setting import Setting
        row = db.query(Setting).filter(Setting.key == "sla").first()
        if row and isinstance(row.value_json, dict):
            value = row.value_json.get("normal")
            if value is not None:
                return float(value)
    except Exception:
        pass
    return 99.9


def _brand_key(brand: Optional[dict]) -> tuple:
    if not isinstance(brand, dict):
        return ("Snoomp", "", "")
    logo = brand.get("brand_logo") or ""
    logo_digest = hashlib.sha256(logo.encode("utf-8")).hexdigest()[:16] if isinstance(logo, str) and logo else ""
    return (brand.get("brand_name") or "Snoomp", brand.get("accent_color") or "", logo_digest)


@router.get("/targets/{target_id}.pdf", dependencies=[Depends(require_viewer)])
def monitor_report_pdf(target_id: str, hours: int = 168, db: Session = Depends(get_db)):
    """Availability report for one monitor."""
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    brand = get_section("appearance", db)

    def _build() -> bytes:
        report = get_target_report(target_id=target_id, hours=hours, db=db)
        return build_monitor_report(target, report, _sla_target(db), brand=brand)

    pdf = history.cached(("pdf_monitor", target_id, hours, _brand_key(brand)), 30, lambda: _with_pdf_slot(_build))
    return _pdf(pdf, _filename("availability", target.name or target_id))


@router.get("/targets/{target_id}/utilization.pdf", dependencies=[Depends(require_viewer)])
def monitor_utilization_pdf(target_id: str, hours: int = 168, db: Session = Depends(get_db)):
    """Metric utilization report for one monitor."""
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    if hours not in history.PERIODS:
        raise HTTPException(status_code=422, detail=f"hours must be one of {sorted(history.PERIODS)}")
    brand = get_section("appearance", db)

    def _build() -> bytes:
        report = get_target_utilization_report(target_id=target_id, hours=hours, db=db)
        return build_utilization_report(target, report, brand=brand)

    pdf = history.cached(("pdf_util", target_id, hours, _brand_key(brand)), 30, lambda: _with_pdf_slot(_build))
    return _pdf(pdf, _filename("utilization", target.name or target_id))


def _with_availability(monitors: List[Dict[str, Any]], db: Session, hours: int) -> List[Dict[str, Any]]:
    """Adds the availability of each active monitor, by the same rule as the pages."""
    found = history.period(db, hours)
    for m in monitors:
        m["availability"] = history.availability(found, [m["id"]]) if m.get("enabled") is not False else None
    return monitors


def _mark_maintenance(monitors: List[Dict[str, Any]], db: Session) -> None:
    now = datetime.datetime.utcnow()
    windows = maintenance.windows(db, now, now)
    for m in monitors:
        if m.get("enabled") is not False and maintenance.covers(windows, m["id"], now):
            m["status"] = "maintenance"


@router.get("/fleet.pdf", dependencies=[Depends(require_viewer)])
def fleet_report_pdf(hours: int = 24, ids: str = "", page: str = "", db: Session = Depends(get_db)):
    """Health report of all monitors, of the monitors in `ids`, or of those on one status page."""
    if hours not in history.PERIODS:
        raise HTTPException(status_code=422, detail=f"hours must be one of {sorted(history.PERIODS)}")
    status_page = None
    wanted = None
    if page:
        status_page = db.query(StatusPage).filter_by(id=page).first()
        if status_page is None:
            raise HTTPException(status_code=404, detail="Status page not found")
        wanted = set(status_page.monitor_ids or [])
    elif ids:
        wanted = set(ids.split(","))

    ids_key = tuple(sorted(wanted)) if wanted is not None and not page else ()
    brand = get_section("appearance", db)

    def _build() -> bytes:
        monitors: List[Dict[str, Any]] = compile_initial_data(db)
        total, scope = len(monitors), "All monitors"
        if status_page is not None:
            scope = status_page.name
        if wanted is not None:
            monitors = [m for m in monitors if m["id"] in wanted]
            if not page:
                scope = f"{len(monitors)} of {total} monitors"
        _with_availability(monitors, db, hours)
        _mark_maintenance(monitors, db)

        names = {m["id"]: m["name"] for m in monitors}
        since = datetime.datetime.utcnow() - datetime.timedelta(hours=hours)
        planned = maintenance.windows(db, since)
        incident_query = db.query(Incident).filter(Incident.target_id.in_(names), Incident.started_at >= since)
        if planned:
            incident_query = incident_query.filter(not_(maintenance.condition(planned, Incident.target_id, Incident.started_at)))
        incidents = incident_query.order_by(Incident.started_at.desc(), Incident.id.desc()).limit(25).all()
        incident_rows = [{
            "target_id": i.target_id, "status": i.to_status, "ended_at": i.resolved_at.isoformat() + "Z" if i.resolved_at else None,
            "target_name": names[i.target_id],
            "from_status": i.from_status,
            "to_status": i.to_status,
            "cause": i.cause,
            "started_at": i.started_at.isoformat() + "Z" if i.started_at else None,
        } for i in incidents]

        findings.add_to(db, incident_rows)
        return build_fleet_report(
            monitors, incident_rows, _sla_target(db), scope, period=_PERIOD_NAMES[hours],
            hcp=hcp_sync.overview(db) if wanted is None else [], brand=brand)

    pdf = history.cached(("pdf_fleet", hours, ids_key, page, _brand_key(brand)), 30, lambda: _with_pdf_slot(_build))
    return _pdf(pdf, _filename("fleet"))


@router.get("/executive.pdf", dependencies=[Depends(require_viewer)])
def executive_report_pdf(months: int = 6, period: str = "30d", db: Session = Depends(get_db)):
    """Executive availability summary."""
    try:
        label = executive.period_of(period).label
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    brand = get_section("appearance", db)

    def _build() -> bytes:
        found = executive.monitor_availability(db, period)
        monitors: List[Dict[str, Any]] = compile_initial_data(db)
        for m in monitors:
            m["availability"] = found.get(m["id"]) if m.get("enabled") is not False else None
        _mark_maintenance(monitors, db)
        return build_executive_report(
            monitors, get_sla_trend(months=months, db=db), _sla_target(db), label, executive.outages(db, period),
            brand=brand)

    pdf = history.cached(("pdf_exec", months, period, _brand_key(brand)), 30, lambda: _with_pdf_slot(_build))
    return _pdf(pdf, _filename("executive-summary"))


@router.get("/hcp/{hcp_id}/cluster.pdf", dependencies=[Depends(require_viewer)])
async def hcp_cluster_report_pdf(hcp_id: str, db: Session = Depends(get_db)):
    """Cluster-wide capacity, quota threshold watchlist, and tenant directory PDF report."""
    hcp = db.query(HcpTenant).filter_by(id=hcp_id).first()
    if not hcp:
        raise HTTPException(status_code=404, detail="HCP endpoint not found")

    cluster_data = hcp.metrics_cache
    if not cluster_data:
        try:
            if hcp.is_cluster:
                cluster_data = await query_hcp_cluster_mapi(
                    host=hcp.host,
                    port=hcp.port,
                    username=hcp.username,
                    password=hcp.password,
                    ignore_tls=hcp.ignore_tls,
                    timeout_sec=8.0,
                )
            else:
                single_data = await query_hcp_tenant_mapi(
                    host=hcp.host,
                    port=hcp.port,
                    tenant_name=hcp.tenant_name,
                    username=hcp.username,
                    password=hcp.password,
                    ignore_tls=hcp.ignore_tls,
                    timeout_sec=8.0,
                )
                t_info = single_data.get("tenant", {})
                cluster_data = {
                    "status": single_data.get("status", "ok"),
                    "cluster": {
                        "storage_used_formatted": t_info.get("storage_used_formatted", "0 B"),
                        "object_count": t_info.get("object_count", 0),
                    },
                    "tenants_summary": {"total_count": 1, "healthy_count": 1, "warning_count": 0, "critical_count": 0},
                    "tenants": [t_info],
                    "namespaces": single_data.get("namespaces", []),
                }
        except Exception as e:
            logger.warning("Report of HCP cluster %r failed: %s", hcp.name or hcp.host, describe_error(e))
            known = isinstance(e, (PermissionError, LookupError))
            raise HTTPException(status_code=502, detail=str(e) if known else "HCP did not send the data of this cluster.")

    brand = get_section("appearance", db)
    hcp_meta = SimpleNamespace(name=hcp.name, host=hcp.host, port=hcp.port, site=hcp.site)
    if not _PDF_SLOTS.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Too many reports are being generated. Try again in a moment.")
    try:
        pdf = await asyncio.to_thread(build_hcp_cluster_report, hcp_meta, cluster_data, brand=brand)
    finally:
        _PDF_SLOTS.release()
    return _pdf(pdf, _filename("hcp-cluster", hcp_meta.name or hcp_meta.host))


@router.get("/hcp/{hcp_id}/tenant.pdf", dependencies=[Depends(require_viewer)])
async def hcp_tenant_report_pdf(
    hcp_id: str,
    tenant_name: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Tenant S3 quota envelope, bucket breakdown, and object statistics PDF report."""
    hcp = db.query(HcpTenant).filter_by(id=hcp_id).first()
    if not hcp:
        raise HTTPException(status_code=404, detail="HCP endpoint not found")

    target_tenant = (tenant_name or "").strip()
    if not target_tenant:
        if not hcp.is_cluster:
            target_tenant = hcp.tenant_name
        else:
            raise HTTPException(status_code=400, detail="Choose a tenant for this cluster report.")
    if not hcp.is_cluster and target_tenant.lower() != (hcp.tenant_name or "").strip().lower():
        raise HTTPException(status_code=404, detail="This endpoint is not configured for that tenant.")

    tenant_data = None
    if hcp.metrics_cache:
        if not hcp.is_cluster and (hcp.tenant_name.lower() == target_tenant.lower()):
            tenant_data = hcp.metrics_cache
        elif hcp.is_cluster:
            cached_tenants = hcp.metrics_cache.get("tenants", [])
            if cached_tenants and not any((t.get("name") or "").lower() == target_tenant.lower() for t in cached_tenants):
                raise HTTPException(status_code=404, detail="This cluster has no such tenant.")
            match = next((t for t in cached_tenants if (t.get("name") or "").lower() == target_tenant.lower()), None)
            if match:
                matched_namespaces = [
                    ns for ns in hcp.metrics_cache.get("namespaces", [])
                    if (ns.get("tenant_name") or "").lower() == target_tenant.lower()
                ]
                tenant_data = {
                    "status": match.get("status", "ok"),
                    "tenant": match,
                    "namespaces": matched_namespaces,
                }

    if not tenant_data or not tenant_data.get("namespaces"):
        try:
            tenant_data = await query_hcp_tenant_mapi(
                host=hcp.host,
                port=hcp.port,
                tenant_name=target_tenant,
                username=hcp.username,
                password=hcp.password,
                ignore_tls=hcp.ignore_tls,
                timeout_sec=8.0,
            )
        except Exception as e:
            logger.warning("Report of HCP tenant %r failed: %s", target_tenant, describe_error(e))
            if not tenant_data:
                known = isinstance(e, (PermissionError, LookupError))
                raise HTTPException(status_code=502, detail=str(e) if known else "HCP did not send the data of this tenant.")

    brand = get_section("appearance", db)
    hcp_meta = SimpleNamespace(name=hcp.name, host=hcp.host, port=hcp.port, site=hcp.site)
    if not _PDF_SLOTS.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Too many reports are being generated. Try again in a moment.")
    try:
        pdf = await asyncio.to_thread(build_hcp_tenant_report, hcp_meta, target_tenant, tenant_data, brand=brand)
    finally:
        _PDF_SLOTS.release()
    return _pdf(pdf, _filename("hcp-tenant", target_tenant))
