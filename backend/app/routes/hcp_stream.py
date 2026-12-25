import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth.security import require_editor, require_viewer
from app.database import get_db
from app.models.hcp import HcpTenant
from app.redaction import describe_error
from app.services import hcp_log_service
from app.services.hcp_service import NAME
from app.services.hcp_stream_service import (
    fetch_hcp_node_statistics,
    fetch_hcp_services_statistics,
    get_stream_investigation_insights,
    get_stream_overview,
    get_traffic_by_bucket,
    latest_nodes,
    latest_probes,
    run_all_synthetic_probes,
    run_synthetic_namespace_probe,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/hcp/{hcp_id}/stream", tags=["HCP Data Stream"])


def _get_hcp(hcp_id: str, db: Session = Depends(get_db)) -> HcpTenant:
    hcp = db.query(HcpTenant).filter(HcpTenant.id == hcp_id).first()
    if not hcp:
        raise HTTPException(status_code=404, detail="HCP endpoint not found")
    return hcp


@router.get("/overview", dependencies=[Depends(require_viewer)])
def get_hcp_stream_overview(
    hours: int = Query(24, ge=1, le=168), hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db),
):
    return get_stream_overview(hcp, db, hours=hours)


@router.get("/nodes", dependencies=[Depends(require_viewer)])
def get_hcp_nodes_telemetry(
    hours: int = Query(24, ge=1, le=168), hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db),
):
    """The last reading of every node, and its CPU and I/O wait peaks in the period."""
    return {"nodes": latest_nodes(hcp.id, db, hours)}


@router.post("/nodes/poll", dependencies=[Depends(require_editor)])
async def poll_hcp_nodes_now(hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db)):
    try:
        return await fetch_hcp_node_statistics(hcp, db)
    except Exception as e:
        logger.warning("Failed polling HCP node statistics for %s: %s", hcp.id, describe_error(e))
        raise HTTPException(status_code=502, detail="HCP did not return node statistics.")


@router.get("/services", dependencies=[Depends(require_viewer)])
async def get_hcp_services_telemetry(hcp: HcpTenant = Depends(_get_hcp)):
    """Background services of HCP, such as tiering, and objects examined per second."""
    try:
        return {"services": await fetch_hcp_services_statistics(hcp)}
    except Exception as e:
        logger.warning("Failed querying HCP service statistics for %s: %s", hcp.id, describe_error(e))
        raise HTTPException(status_code=502, detail="Could not query HCP service statistics.")


@router.get("/tenants", dependencies=[Depends(require_viewer)])
def get_hcp_tenant_streams(
    hours: int = Query(24, ge=1, le=168), hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db),
):
    """Traffic per bucket, from the ingested access logs."""
    return get_traffic_by_bucket(hcp.id, db, hours)


@router.get("/probes", dependencies=[Depends(require_viewer)])
def get_hcp_probes(hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db)):
    """The last probe of every bucket, failures first."""
    probes = latest_probes(hcp.id, db)
    return {"total": len(probes), "answered": sum(1 for p in probes if p["success"]), "probes": probes[:50]}


@router.post("/probes/run", dependencies=[Depends(require_editor)])
async def trigger_hcp_probes_now(
    tenant_name: Optional[str] = None,
    namespace_name: Optional[str] = None,
    hcp: HcpTenant = Depends(_get_hcp),
    db: Session = Depends(get_db),
):
    if tenant_name and namespace_name:
        if not (NAME.fullmatch(tenant_name) and NAME.fullmatch(namespace_name)):
            raise HTTPException(status_code=422, detail="This is not a name of a tenant or bucket.")
        return {"single_probe": await run_synthetic_namespace_probe(hcp, tenant_name, namespace_name, db)}
    return await run_all_synthetic_probes(hcp, db)


@router.get("/investigation", dependencies=[Depends(require_viewer)])
def get_hcp_investigation(
    hours: int = Query(48, ge=1, le=168), hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db),
):
    """Busiest clients, errors and slowest requests from the access logs."""
    return get_stream_investigation_insights(hcp, db, hours=hours)


@router.post("/logs/ingest", dependencies=[Depends(require_editor)])
def start_hcp_log_ingest(hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db)):
    """Fetch and read the access logs of yesterday and today in the background."""
    return hcp_log_service.start(db, hcp).to_dict()


@router.get("/logs/latest", dependencies=[Depends(require_viewer)])
def get_latest_hcp_log_ingest(hcp: HcpTenant = Depends(_get_hcp), db: Session = Depends(get_db)):
    job = hcp_log_service.latest_job(db, hcp.id)
    return {"job": job.to_dict() if job else None}
