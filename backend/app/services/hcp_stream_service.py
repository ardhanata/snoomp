import asyncio
import logging
import re
import time
import datetime
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple
import httpx
from sqlalchemy.orm import Session
from sqlalchemy import and_, func

from app.models.hcp import HcpTenant
from app.models.hcp_stream import (
    HcpNodeMetric,
    HcpSyntheticProbeResult,
    HcpStreamAggregate,
)
from app.services.hcp_log_service import PROBE_PATH, percentile
from app.services.hcp_service import _as_str, _get_bounded, generate_hcp_auth_header

logger = logging.getLogger(__name__)

SERVICES_CACHE_TTL_SEC = 60.0
_services_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_services_locks: Dict[str, asyncio.Lock] = {}

#: /mapi/nodes/statistics reports network rates in KB per second, although the names say bytes.
#: Found by comparison with the bytes in the access logs.
NODE_RATE_UNIT = 1024

#: Nodes are read every minute, so five minutes is several missed rounds.
NODE_SILENT_AFTER = datetime.timedelta(minutes=5)
#: A node that has not reported for this long is taken to be removed.
NODE_FORGOTTEN_AFTER = datetime.timedelta(days=7)
#: Buckets are probed every five minutes.
PROBE_CURRENT = datetime.timedelta(hours=1)

#: Any answer below 500 shows that HCP is serving requests, a refusal included.
_answered = HcpSyntheticProbeResult.status_code.between(1, 499)


_HCP_NAME = re.compile(r"^[A-Za-z0-9._-]+\Z")


def derive_namespace_endpoint(tenant_name: str, namespace_name: str, cluster_host: str, port: int = 443) -> str:
    """
    Constructs the standard HCP S3/REST HTTP URL for a namespace.
    Translates 'admin.hcp.corp.internal' -> 'tenant.hcp.corp.internal'.
    """
    clean_host = (cluster_host or "").strip()
    base_host = clean_host[6:] if clean_host.lower().startswith("admin.") else clean_host
    clean_tenant = tenant_name.strip()
    clean_ns = namespace_name.strip()
    # A name must not be able to send the request to another host ("evil.example/" would).
    if not _HCP_NAME.match(clean_tenant) or not _HCP_NAME.match(clean_ns):
        raise ValueError("Invalid HCP tenant or namespace name")
    port_suffix = f":{port}" if port and port not in (80, 443) else ""
    return f"https://{clean_ns}.{clean_tenant}.{base_host}{port_suffix}"


async def fetch_hcp_node_statistics(hcp: HcpTenant, db: Session) -> Dict[str, Any]:
    """
    Queries /mapi/nodes/statistics on the HCP cluster and stores historical node metrics.
    Captures CPU user/system %, I/O wait, open connections, and front-end read/write bytes/sec.
    """
    auth = generate_hcp_auth_header(hcp.username, hcp.password)
    headers = {
        "Authorization": auth,
        "Accept": "application/json",
    }
    url = f"https://{hcp.host}:{hcp.port}/mapi/nodes/statistics"

    async with httpx.AsyncClient(verify=not hcp.ignore_tls, timeout=8.0) as client:
        resp = await _get_bounded(client, url, headers)
        if resp.status_code in (401, 403):
            raise PermissionError(f"HCP did not accept the username or password (HTTP {resp.status_code}).")
        resp.raise_for_status()
        data = resp.json()

    nodes_obj = data.get("nodes") if isinstance(data, dict) else None
    raw_nodes = nodes_obj.get("node", []) if isinstance(nodes_obj, dict) else []
    if isinstance(raw_nodes, dict):
        raw_nodes = [raw_nodes]

    now = datetime.datetime.utcnow()
    nodes_summary = []
    total_frontend_read = 0.0
    total_frontend_written = 0.0
    total_conns = 0

    for item in raw_nodes:
        node_num = int(item.get("nodeNumber", 0))
        fe_ips = item.get("frontendIpAddresses", {}).get("ipAddress", [])
        fe_ip = fe_ips[0] if fe_ips else None
        be_ip = item.get("backendIpAddress")

        cpu_u = float(item.get("cpuUser", 0.0))
        cpu_s = float(item.get("cpuSystem", 0.0))
        cpu_tot = round(cpu_u + cpu_s, 2)
        io_w = float(item.get("ioWait", 0.0))
        swap = float(item.get("swapOut", 0.0))

        http_conn = int(item.get("openHttpConnections", 0))
        https_conn = int(item.get("openHttpsConnections", 0))
        max_http = int(item.get("maxHttpConnections", 255))
        max_https = int(item.get("maxHttpsConnections", 255))

        fe_read = float(item.get("frontEndBytesRead", 0.0)) * NODE_RATE_UNIT
        fe_written = float(item.get("frontEndBytesWritten", 0.0)) * NODE_RATE_UNIT
        be_read = float(item.get("backEndBytesRead", 0.0)) * NODE_RATE_UNIT
        be_written = float(item.get("backEndBytesWritten", 0.0)) * NODE_RATE_UNIT

        metric_record = HcpNodeMetric(
            hcp_id=hcp.id,
            node_number=node_num,
            frontend_ip=fe_ip,
            backend_ip=be_ip,
            cpu_user=cpu_u,
            cpu_system=cpu_s,
            cpu_total=cpu_tot,
            io_wait=io_w,
            swap_out=swap,
            open_http_connections=http_conn,
            open_https_connections=https_conn,
            max_http_connections=max_http,
            max_https_connections=max_https,
            frontend_bytes_read=fe_read,
            frontend_bytes_written=fe_written,
            backend_bytes_read=be_read,
            backend_bytes_written=be_written,
            timestamp=now,
        )
        db.add(metric_record)

        total_frontend_read += fe_read
        total_frontend_written += fe_written
        total_conns += (http_conn + https_conn)

        nodes_summary.append(metric_record.to_dict())

    db.commit()

    # Sort nodes by node_number ascending
    nodes_summary.sort(key=lambda n: n["node_number"])

    total_mb_sec = round((total_frontend_read + total_frontend_written) / (1024 * 1024), 2)
    avg_cpu = round(sum(n["cpu_total"] for n in nodes_summary) / max(1, len(nodes_summary)), 2)
    avg_io_wait = round(sum(n["io_wait"] for n in nodes_summary) / max(1, len(nodes_summary)), 2)

    return {
        "timestamp": now.isoformat() + "Z",
        "total_nodes": len(nodes_summary),
        "cluster_frontend_mb_per_sec": total_mb_sec,
        "cluster_total_connections": total_conns,
        "cluster_avg_cpu_percent": avg_cpu,
        "cluster_avg_io_wait_percent": avg_io_wait,
        "nodes": nodes_summary,
    }


def _prune_services_cache(now: float) -> None:
    stale = [k for k, (ts, _) in _services_cache.items() if now - ts >= SERVICES_CACHE_TTL_SEC]
    for k in stale:
        _services_cache.pop(k, None)
        lock = _services_locks.get(k)
        if lock is not None and not lock.locked():
            _services_locks.pop(k, None)


async def fetch_hcp_services_statistics(hcp: HcpTenant) -> List[Dict[str, Any]]:
    """
    Queries /mapi/services/statistics to inspect background service execution,
    tiering throughput, and objects examined per second.
    """
    now = time.monotonic()
    _prune_services_cache(now)
    cached = _services_cache.get(hcp.id)
    if cached is not None and now - cached[0] < SERVICES_CACHE_TTL_SEC:
        return cached[1]

    lock = _services_locks.setdefault(hcp.id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _services_cache.get(hcp.id)
        if cached is not None and now - cached[0] < SERVICES_CACHE_TTL_SEC:
            return cached[1]

        auth = generate_hcp_auth_header(hcp.username, hcp.password)
        headers = {"Authorization": auth, "Accept": "application/json"}
        url = f"https://{hcp.host}:{hcp.port}/mapi/services/statistics"

        async with httpx.AsyncClient(verify=not hcp.ignore_tls, timeout=8.0) as client:
            resp = await _get_bounded(client, url, headers)
            if not resp.is_success:
                return []
            data = resp.json()

        services_obj = data.get("services") if isinstance(data, dict) else None
        raw_services = services_obj.get("service", []) if isinstance(services_obj, dict) else []
        if isinstance(raw_services, dict):
            raw_services = [raw_services]
        elif not isinstance(raw_services, list):
            return []

        result = []
        for s in raw_services:
            if not isinstance(s, dict):
                continue
            result.append({
                "name": _as_str(s.get("name"), "Unknown"),
                "state": _as_str(s.get("state"), "UNKNOWN"),
                "performance_level": _as_str(s.get("performanceLevel"), "NORMAL"),
                "objects_examined": int(s.get("objectsExamined", 0)),
                "objects_examined_per_second": float(s.get("objectsExaminedPerSecond", 0.0)),
                "objects_serviced": int(s.get("objectsServiced", 0)),
                "objects_serviced_per_second": float(s.get("objectsServicedPerSecond", 0.0)),
            })
        _services_cache[hcp.id] = (time.monotonic(), result)
        return result


async def run_synthetic_namespace_probe(
    hcp: HcpTenant,
    tenant_name: str,
    namespace_name: str,
    db: Session,
    timeout_sec: float = 4.0,
) -> Dict[str, Any]:
    """
    Ask HCP for an object that does not exist and record whether, and how fast, it answers.

    No credentials are sent. The management account has no access to the data of most buckets, so
    sending it got tens of thousands of refusals a day and said nothing about the bucket.
    """
    t0 = time.perf_counter()
    status_code = 0
    error_msg = None
    try:
        probe_url = f"{derive_namespace_endpoint(tenant_name, namespace_name, hcp.host)}{PROBE_PATH}"
        async with httpx.AsyncClient(verify=not hcp.ignore_tls, timeout=timeout_sec) as client:
            resp = await client.head(probe_url, headers={"User-Agent": "Snoomp-HCP-Probe/1.0"})
        status_code = resp.status_code
        if status_code >= 500:
            error_msg = f"HCP sent error {status_code}"
    except httpx.TimeoutException:
        error_msg = f"No answer in {timeout_sec:g} seconds"
    except Exception as e:  # noqa: BLE001 — recorded as the result of the probe
        error_msg = f"No connection: {e or type(e).__name__}"
    success = 0 < status_code < 500

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    probe_record = HcpSyntheticProbeResult(
        hcp_id=hcp.id,
        tenant_name=tenant_name,
        namespace_name=namespace_name,
        operation="HEAD",
        status_code=status_code,
        latency_ms=elapsed_ms,
        success=success,
        error_message=error_msg,
        timestamp=datetime.datetime.utcnow(),
    )
    db.add(probe_record)
    db.commit()

    return probe_record.to_dict()


async def run_all_synthetic_probes(hcp: HcpTenant, db: Session) -> Dict[str, Any]:
    """
    Probes every discovered namespace, five at a time.
    """
    namespaces = []
    if hcp.metrics_cache and "namespaces" in hcp.metrics_cache:
        namespaces = hcp.metrics_cache["namespaces"]

    sem = asyncio.Semaphore(5)

    async def probe_bound(ns_dict: Dict[str, Any]) -> Dict[str, Any]:
        async with sem:
            t_name = ns_dict.get("tenant_name") or hcp.tenant_name
            ns_name = ns_dict.get("name") or "default"
            return await run_synthetic_namespace_probe(hcp, t_name, ns_name, db)

    results = await asyncio.gather(*(probe_bound(ns) for ns in namespaces))

    return {
        "total_probed": len(results),
        "successful_probes": sum(1 for r in results if r["success"]),
        "results": results,
    }


def latest_nodes(hcp_id: str, db: Session, hours: int, now: Optional[datetime.datetime] = None) -> List[Dict[str, Any]]:
    """The last reading of every node, whether it still reports, and its peaks in the period."""
    now = now or datetime.datetime.utcnow()
    last = (
        db.query(HcpNodeMetric.node_number.label("node"), func.max(HcpNodeMetric.timestamp).label("at"))
        .filter(HcpNodeMetric.hcp_id == hcp_id, HcpNodeMetric.timestamp >= now - NODE_FORGOTTEN_AFTER)
        .group_by(HcpNodeMetric.node_number).subquery()
    )
    peaks = {
        node: (cpu, io) for node, cpu, io in
        db.query(HcpNodeMetric.node_number, func.max(HcpNodeMetric.cpu_total), func.max(HcpNodeMetric.io_wait))
        .filter(HcpNodeMetric.hcp_id == hcp_id, HcpNodeMetric.timestamp >= now - datetime.timedelta(hours=hours))
        .group_by(HcpNodeMetric.node_number)
    }
    nodes = {}
    for row in db.query(HcpNodeMetric).join(last, and_(
        HcpNodeMetric.node_number == last.c.node, HcpNodeMetric.timestamp == last.c.at,
    )).filter(HcpNodeMetric.hcp_id == hcp_id):
        cpu, io = peaks.get(row.node_number, (None, None))
        nodes[row.node_number] = {
            **row.to_dict(),
            "reporting": now - row.timestamp <= NODE_SILENT_AFTER,
            "cpu_peak": cpu if cpu is None else round(cpu, 2),
            "io_wait_peak": io if io is None else round(io, 2),
        }
    return [nodes[n] for n in sorted(nodes)]


def latest_probes(hcp_id: str, db: Session, now: Optional[datetime.datetime] = None) -> List[Dict[str, Any]]:
    """The last probe of every bucket: failures first, then the slowest."""
    since = (now or datetime.datetime.utcnow()) - PROBE_CURRENT
    P = HcpSyntheticProbeResult
    last = (
        db.query(P.tenant_name.label("tenant"), P.namespace_name.label("bucket"), func.max(P.timestamp).label("at"))
        .filter(P.hcp_id == hcp_id, P.timestamp >= since).group_by(P.tenant_name, P.namespace_name).subquery()
    )
    rows = db.query(P).join(last, and_(
        P.tenant_name == last.c.tenant, P.namespace_name == last.c.bucket, P.timestamp == last.c.at,
    )).filter(P.hcp_id == hcp_id)
    return sorted((r.to_dict() for r in rows), key=lambda p: (p["success"], -p["latency_ms"]))


def _summary(rows: List[HcpStreamAggregate], seconds: float) -> Dict[str, Any]:
    total = sum(a.requests_count for a in rows)
    durations: Counter = Counter()
    by_class: Counter = Counter()
    for a in rows:
        by_class[a.status_class] += a.requests_count
        for ms, n in (a.duration_counts or {}).items():
            durations[int(ms)] += n
    return {
        "total_requests": total,
        "requests_per_sec": round(total / seconds, 3) if seconds else None,
        **{f"share_{c}_percent": round(by_class[c] / total * 100, 2) for c in ("2xx", "3xx", "4xx", "5xx")},
        "mb_out": round(sum(a.bytes_out for a in rows) / 1024 ** 2, 2),
        "p50_latency_ms": percentile(durations, 0.50),
        "p95_latency_ms": percentile(durations, 0.95),
    }


def _log_rows(hcp_id: str, db: Session, hours: int) -> Tuple[List[HcpStreamAggregate], Dict[str, Any]]:
    """Traffic rows of the period, and which part of the period the ingested logs cover."""
    rows = db.query(HcpStreamAggregate).filter(
        HcpStreamAggregate.hcp_id == hcp_id,
        HcpStreamAggregate.interval_end > datetime.datetime.utcnow() - datetime.timedelta(hours=hours),
    ).all()
    ends: Dict[datetime.datetime, datetime.datetime] = {}
    for a in rows:
        ends[a.interval_start] = max(ends.get(a.interval_start, a.interval_end), a.interval_end)
    coverage = {
        "from": min(ends).isoformat() + "Z" if ends else None,
        "to": max(ends.values()).isoformat() + "Z" if ends else None,
        "seconds": sum((end - start).total_seconds() for start, end in ends.items()),
    }
    return rows, coverage


def get_traffic_by_bucket(hcp_id: str, db: Session, hours: int) -> Dict[str, Any]:
    rows, coverage = _log_rows(hcp_id, db, hours)
    buckets: Dict[Tuple[str, str], List[HcpStreamAggregate]] = {}
    for a in rows:
        buckets.setdefault((a.tenant_name, a.namespace_name), []).append(a)
    streams = [
        {"tenant_name": tenant, "namespace_name": bucket, **_summary(group, coverage["seconds"])}
        for (tenant, bucket), group in buckets.items()
    ]
    streams.sort(key=lambda x: -x["total_requests"])
    return {"streams": streams, "coverage": coverage}


def _buckets(count: int) -> str:
    return f"{count} bucket{'' if count == 1 else 's'}"


def _flagged_tenants(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Tenants that need attention, with the reason HCP or the quota gave."""
    full: Counter = Counter()
    unread: Counter = Counter()
    for bucket in metrics.get("namespaces") or []:
        if bucket.get("error"):
            unread[bucket.get("tenant_name")] += 1
        elif bucket.get("status") in ("warning", "critical"):
            full[bucket.get("tenant_name")] += 1
    flagged = []
    for t in metrics.get("tenants") or []:
        name = t.get("name")
        if t.get("fetch_failed"):
            flagged.append({"name": name, "kind": "unreadable", "reason": (t.get("error") or "HCP did not answer").split(" for url")[0]})
            continue
        if not t.get("namespaces_accessible"):
            flagged.append({"name": name, "kind": "no_access",
                            "reason": "HCP does not show its buckets"})
        quota = []
        if t.get("quota_status") in ("warning", "critical"):
            quota.append(f"{t.get('used_percent')}% of the tenant quota used")
        if full[name]:
            quota.append(f"{_buckets(full[name])} above the soft quota")
        if quota:
            flagged.append({"name": name, "kind": "quota", "reason": ", ".join(quota)})
        if unread[name]:
            flagged.append({"name": name, "kind": "unreadable",
                            "reason": f"No data for {_buckets(unread[name])}"})
    return flagged


def get_stream_overview(hcp: HcpTenant, db: Session, hours: int = 24) -> Dict[str, Any]:
    """Traffic from the access logs, whether HCP answers the probes, its nodes, and tenants to look at."""
    rows, coverage = _log_rows(hcp.id, db, hours)

    P = HcpSyntheticProbeResult
    in_period = (P.hcp_id == hcp.id, P.timestamp >= datetime.datetime.utcnow() - datetime.timedelta(hours=hours))
    probes = db.query(func.count(P.id)).filter(*in_period).scalar()
    answered, latency = db.query(func.count(P.id), func.avg(P.latency_ms)).filter(*in_period, _answered).one()

    nodes = latest_nodes(hcp.id, db, hours)
    reporting = [n for n in nodes if n["reporting"]]
    return {
        "traffic": _summary(rows, coverage["seconds"]) if rows else None,
        "coverage": coverage,
        "probe": {
            "total": probes,
            "answered": answered,
            "answered_percent": round(answered / probes * 100, 2) if probes else None,
            "avg_latency_ms": round(latency, 1) if latency is not None else None,
        },
        "nodes": {
            "known": len(nodes),
            "reporting": len(reporting),
            "connections": sum(n["total_connections"] for n in reporting) if reporting else None,
            "frontend_bytes_per_sec": sum(n["frontend_bytes_read"] + n["frontend_bytes_written"] for n in reporting),
        },
        "flagged_tenants": _flagged_tenants(hcp.metrics_cache or {}),
    }


def get_stream_investigation_insights(hcp: HcpTenant, db: Session, hours: int = 48) -> Dict[str, Any]:
    """Busiest clients in the period; errors and slowest requests from the last ingest."""
    from app.models.hcp_stream import HcpLogIngestJob

    rows, coverage = _log_rows(hcp.id, db, hours)
    clients: Dict[str, Dict[str, Any]] = {}
    for a in rows:
        c = clients.setdefault(a.client_ip, {"client_ip": a.client_ip, "requests": 0, "errors": 0, "mb_out": 0.0})
        c["requests"] += a.requests_count
        c["mb_out"] += a.bytes_out / 1024 ** 2
        if a.status_code >= 400:
            c["errors"] += a.requests_count
    top = sorted(clients.values(), key=lambda c: -c["requests"])[:8]
    for c in top:
        c["error_rate_percent"] = round(c["errors"] / c["requests"] * 100, 1)
        c["mb_out"] = round(c["mb_out"], 2)

    job = (db.query(HcpLogIngestJob)
           .filter(HcpLogIngestJob.hcp_id == hcp.id, HcpLogIngestJob.status == "completed",
                   HcpLogIngestJob.records_processed > 0)
           .order_by(HcpLogIngestJob.started_at.desc()).first())
    findings = (job.findings if job else None) or {}
    since = (datetime.datetime.utcnow() - datetime.timedelta(hours=hours)).isoformat()
    slowest = []
    for r in findings.get("slowest", []):
        if r["time"] >= since:
            mb, seconds = r["bytes_out"] / 1024 ** 2, r["duration_ms"] / 1000
            slowest.append({**r, "mb_out": round(mb, 2),
                            # Uploads return next to nothing, so a speed would be meaningless.
                            "mb_per_sec": round(mb / seconds, 2) if seconds and r["method"] == "GET" and mb >= 1 else None})
    return {
        "coverage": coverage,
        "top_clients": top,
        "errors": [e for e in findings.get("errors", []) if e["last_seen"] >= since][:12],
        "slowest": slowest[:10],
    }
