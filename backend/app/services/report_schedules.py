import asyncio
import datetime
import logging
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import not_
from sqlalchemy.orm import Session

from app.models.hcp import HcpTenant
from app.models.incident import Incident
from app.models.report_schedule import ReportSchedule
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
from app.routes.reports import (
    _PERIOD_NAMES,
    _filename,
    _mark_maintenance,
    _sla_target,
    _with_availability,
)
from app.services import executive, findings, hcp_sync, history, maintenance
from app.services.dashboard import compile_initial_data
from app.services.email_service import send_email_with_attachment
from app.services.hcp_service import query_hcp_cluster_mapi, query_hcp_tenant_mapi
from app.services.settings_store import get_section
from app.services.utilization_report import get_target_utilization_report

logger = logging.getLogger(__name__)

PERIOD_HOURS = {"24h": 24, "7d": 168, "30d": 720, "90d": 2160}
REPORT_TYPES = frozenset({"fleet", "executive", "monitor", "utilization", "hcp_cluster", "hcp_tenant"})
FREQUENCIES = frozenset({"daily", "weekly", "monthly"})
EXECUTIVE_PERIODS = frozenset({"7d", "30d", "90d"})


def _to_wib(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt + history.WIB


def _brand_name(brand: Dict[str, Any]) -> str:
    return (brand.get("brand_name") or "Snoomp").strip() or "Snoomp"


def is_due(schedule: ReportSchedule, now_utc: datetime.datetime) -> bool:
    if not schedule.enabled:
        return False
    now_wib = _to_wib(now_utc)
    if schedule.hour_wib != now_wib.hour:
        return False
    if schedule.frequency == "daily":
        pass
    elif schedule.frequency == "weekly":
        if schedule.day_of_week != now_wib.weekday():
            return False
    elif schedule.frequency == "monthly":
        if schedule.day_of_month != now_wib.day:
            return False
    else:
        return False

    if schedule.last_run_at is not None and _to_wib(schedule.last_run_at).date() == now_wib.date():
        return False
    return True


def _build_hcp_cluster_pdf(hcp: HcpTenant, brand: Dict[str, Any]) -> tuple[bytes, str]:
    cluster_data = hcp.metrics_cache
    if not cluster_data:
        if hcp.is_cluster:
            cluster_data = asyncio.run(
                query_hcp_cluster_mapi(
                    host=hcp.host,
                    port=hcp.port,
                    username=hcp.username,
                    password=hcp.password,
                    ignore_tls=hcp.ignore_tls,
                    timeout_sec=8.0,
                )
            )
        else:
            single_data = asyncio.run(
                query_hcp_tenant_mapi(
                    host=hcp.host,
                    port=hcp.port,
                    tenant_name=hcp.tenant_name,
                    username=hcp.username,
                    password=hcp.password,
                    ignore_tls=hcp.ignore_tls,
                    timeout_sec=8.0,
                )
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

    hcp_meta = SimpleNamespace(name=hcp.name, host=hcp.host, port=hcp.port, site=hcp.site)
    pdf = build_hcp_cluster_report(hcp_meta, cluster_data, brand=brand)
    return pdf, _filename("hcp-cluster", hcp_meta.name or hcp_meta.host)


def _build_hcp_tenant_pdf(hcp: HcpTenant, requested_tenant: Optional[str], brand: Dict[str, Any]) -> tuple[bytes, str, str]:
    tenant_name = (requested_tenant or hcp.tenant_name or "").strip()
    if not tenant_name:
        raise ValueError("Tenant name is required for an HCP tenant report.")

    tenant_data = None
    if hcp.metrics_cache:
        if not hcp.is_cluster and (hcp.tenant_name or "").lower() == tenant_name.lower():
            tenant_data = hcp.metrics_cache
        elif hcp.is_cluster:
            cached_tenants = hcp.metrics_cache.get("tenants", [])
            match = next((t for t in cached_tenants if (t.get("name") or "").lower() == tenant_name.lower()), None)
            if match:
                matched_namespaces = [
                    ns for ns in hcp.metrics_cache.get("namespaces", [])
                    if (ns.get("tenant_name") or "").lower() == tenant_name.lower()
                ]
                tenant_data = {
                    "status": match.get("status", "ok"),
                    "tenant": match,
                    "namespaces": matched_namespaces,
                }

    if not tenant_data or not tenant_data.get("namespaces"):
        try:
            tenant_data = asyncio.run(
                query_hcp_tenant_mapi(
                    host=hcp.host,
                    port=hcp.port,
                    tenant_name=tenant_name,
                    username=hcp.username,
                    password=hcp.password,
                    ignore_tls=hcp.ignore_tls,
                    timeout_sec=8.0,
                )
            )
        except Exception as exc:
            if not tenant_data:
                raise
            logger.warning("Using cached HCP tenant data for %r after refresh error: %s", tenant_name, describe_error(exc))

    hcp_meta = SimpleNamespace(name=hcp.name, host=hcp.host, port=hcp.port, site=hcp.site)
    pdf = build_hcp_tenant_report(hcp_meta, tenant_name, tenant_data, brand=brand)
    return pdf, _filename("hcp-tenant", tenant_name), tenant_name


def generate_report_pdf(db: Session, schedule: ReportSchedule) -> tuple[bytes, str, str]:
    brand = get_section("appearance", db)
    name = _brand_name(brand)
    report_type = schedule.report_type
    period = schedule.period if schedule.period in PERIOD_HOURS else "24h"
    hours = PERIOD_HOURS[period]

    if report_type == "fleet":
        monitors: List[Dict[str, Any]] = compile_initial_data(db)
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
            "target_id": i.target_id,
            "status": i.to_status,
            "ended_at": i.resolved_at.isoformat() + "Z" if i.resolved_at else None,
            "target_name": names[i.target_id],
            "from_status": i.from_status,
            "to_status": i.to_status,
            "cause": i.cause,
            "started_at": i.started_at.isoformat() + "Z" if i.started_at else None,
        } for i in incidents]

        findings.add_to(db, incident_rows)
        pdf = build_fleet_report(
            monitors,
            incident_rows,
            _sla_target(db),
            "All monitors",
            period=_PERIOD_NAMES[hours],
            hcp=hcp_sync.overview(db),
            brand=brand,
        )
        return pdf, _filename("fleet"), f"{name}: {schedule.name} (Fleet, {period})"

    if report_type == "executive":
        exec_period = period if period in EXECUTIVE_PERIODS else "7d"
        label = executive.period_of(exec_period).label
        found = executive.monitor_availability(db, exec_period)
        monitors = compile_initial_data(db)
        for m in monitors:
            m["availability"] = found.get(m["id"]) if m.get("enabled") is not False else None
        _mark_maintenance(monitors, db)
        pdf = build_executive_report(
            monitors,
            get_sla_trend(months=6, db=db),
            _sla_target(db),
            label,
            executive.outages(db, exec_period),
            brand=brand,
        )
        return pdf, _filename("executive-summary"), f"{name}: {schedule.name} (Executive, {exec_period})"

    if report_type == "monitor":
        target = db.query(Target).filter_by(id=schedule.target_id).first()
        if not target:
            raise LookupError("Target not found.")
        report = get_target_report(target_id=target.id, hours=hours, db=db)
        pdf = build_monitor_report(target, report, _sla_target(db), brand=brand)
        return pdf, _filename("availability", target.name or target.id), f"{name}: {schedule.name} ({target.name or target.id}, {period})"

    if report_type == "utilization":
        target = db.query(Target).filter_by(id=schedule.target_id).first()
        if not target:
            raise LookupError("Target not found.")
        report = get_target_utilization_report(target_id=target.id, hours=hours, db=db)
        pdf = build_utilization_report(target, report, brand=brand)
        return pdf, _filename("utilization", target.name or target.id), f"{name}: {schedule.name} (Utilization {target.name or target.id}, {period})"

    if report_type == "hcp_cluster":
        hcp = db.query(HcpTenant).filter_by(id=schedule.hcp_id).first()
        if not hcp:
            raise LookupError("HCP endpoint not found.")
        pdf, filename = _build_hcp_cluster_pdf(hcp, brand)
        return pdf, filename, f"{name}: {schedule.name} (HCP Cluster {hcp.name or hcp.host})"

    if report_type == "hcp_tenant":
        hcp = db.query(HcpTenant).filter_by(id=schedule.hcp_id).first()
        if not hcp:
            raise LookupError("HCP endpoint not found.")
        pdf, filename, tenant_name = _build_hcp_tenant_pdf(hcp, schedule.tenant_name, brand)
        return pdf, filename, f"{name}: {schedule.name} (HCP Tenant {tenant_name})"

    raise ValueError(f"Unsupported report type: {report_type}")


def deliver_scheduled_report(db: Session, schedule_id: str) -> dict:
    schedule = db.query(ReportSchedule).filter_by(id=schedule_id).first()
    if not schedule:
        raise LookupError("Report schedule not found.")

    recipients = list(schedule.recipients or [])
    brand_name = _brand_name(get_section("appearance", db))
    now_utc = datetime.datetime.utcnow()
    wib_stamp = _to_wib(now_utc).strftime("%Y-%m-%d %H:%M WIB")

    try:
        pdf_bytes, filename, subject = generate_report_pdf(db, schedule)
        body = (
            f"{brand_name} scheduled report\n\n"
            f"Report: {schedule.name}\n"
            f"Type: {schedule.report_type}\n"
            f"Period: {schedule.period}\n"
            f"Generated: {wib_stamp}\n"
        )
        send_email_with_attachment(
            recipients=recipients,
            subject=subject,
            body=body,
            attachment_bytes=pdf_bytes,
            attachment_filename=filename,
        )
    except Exception as exc:
        err = describe_error(exc)[:300]
        logger.warning("Scheduled report %s failed: %s", schedule_id, err)
        db.rollback()
        refreshed = db.query(ReportSchedule).filter_by(id=schedule_id).first()
        if refreshed is not None:
            refreshed.last_run_at = datetime.datetime.utcnow()
            refreshed.last_status = "error"
            refreshed.last_error = err
            db.commit()
        return {"ok": False, "error": err}

    schedule.last_run_at = datetime.datetime.utcnow()
    schedule.last_status = "ok"
    schedule.last_error = None
    db.commit()
    return {"ok": True, "filename": filename, "recipients": len(recipients)}


def dispatch_due_schedules(db: Session, enqueue_fn: Optional[Callable[[str], Any]] = None) -> list[str]:
    now_utc = datetime.datetime.utcnow()
    rows = db.query(ReportSchedule).filter(ReportSchedule.enabled.is_(True)).all()
    due = [row for row in rows if is_due(row, now_utc)]
    if not due:
        return []

    if enqueue_fn is None:
        from worker.tasks import send_scheduled_report_task
        enqueue_fn = send_scheduled_report_task.delay

    dispatched: list[str] = []
    for schedule in due:
        try:
            enqueue_fn(schedule.id)
            dispatched.append(schedule.id)
        except Exception:
            logger.exception("Failed to dispatch scheduled report %s", schedule.id)
    return dispatched
