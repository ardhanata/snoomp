"""
Metric utilization reporting service.

Aggregates time-series system and database engine metrics (CPU, RAM, Disk,
load averages, database connections, cache hit ratios) into summary statistics,
saturation analysis, and downsampled timeline intervals for reporting.
"""

from __future__ import annotations

import datetime
import random
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.metrics import SystemMetrics
from app.models.target import Target
from app.services import thresholds
from app.services.settings_store import get_section


def _metric_stats(samples: List[Tuple[float, datetime.datetime]]) -> Optional[Dict[str, Any]]:
    """Compute summary statistics (current, avg, min, max/peak, p95, peak_time) for metric series."""
    if not samples:
        return None
    vals = [v for v, _ in samples]
    vals_sorted = sorted(vals)
    n = len(vals)
    cur_val = vals[-1]
    avg_val = sum(vals) / n
    min_val = vals_sorted[0]
    max_val = vals_sorted[-1]
    p95_val = vals_sorted[min(n - 1, int(n * 0.95))]

    peak_ts: Optional[str] = None
    for v, ts in samples:
        if v == max_val:
            peak_ts = ts.isoformat() if ts else None
            break

    return {
        "current": round(cur_val, 2),
        "avg": round(avg_val, 2),
        "min": round(min_val, 2),
        "max": round(max_val, 2),
        "p95": round(p95_val, 2),
        "samples": n,
        "peak_time": peak_ts,
    }


_MAX_EXACT_SAMPLES = 4096


class _RunningStats:
    """Track count, avg, min, max, current in O(1) memory with reservoir sampling for p95."""

    def __init__(self, max_exact: int = _MAX_EXACT_SAMPLES):
        self._max_exact = max_exact
        self._rng = random.Random(0)
        self.count = 0
        self.total = 0.0
        self.min_val = 0.0
        self.max_val = 0.0
        self.current = 0.0
        self.peak_ts: Optional[str] = None
        self._reservoir: List[float] = []

    def add(self, value: float, ts: Optional[datetime.datetime]) -> None:
        self.count += 1
        self.total += value
        self.current = value
        if self.count == 1:
            self.min_val = value
            self.max_val = value
            self.peak_ts = ts.isoformat() if ts else None
        else:
            if value < self.min_val:
                self.min_val = value
            if value > self.max_val:
                self.max_val = value
                self.peak_ts = ts.isoformat() if ts else None

        if len(self._reservoir) < self._max_exact:
            self._reservoir.append(value)
        else:
            j = self._rng.randint(0, self.count - 1)
            if j < self._max_exact:
                self._reservoir[j] = value

    def __bool__(self) -> bool:
        return self.count > 0

    def to_dict(self) -> Optional[Dict[str, Any]]:
        if not self.count:
            return None
        vals_sorted = sorted(self._reservoir)
        m = len(vals_sorted)
        p95_val = vals_sorted[min(m - 1, int(m * 0.95))]
        return {
            "current": round(self.current, 2),
            "avg": round(self.total / self.count, 2),
            "min": round(self.min_val, 2),
            "max": round(self.max_val, 2),
            "p95": round(p95_val, 2),
            "samples": self.count,
            "peak_time": self.peak_ts,
        }


class _Breaches:
    """
    Times at which one resource was above its limit. Samples in a row are one time, with its peak:
    a disk that is full for a month is one finding and not 43,000.
    """

    def __init__(self, metric: str, warn: Optional[float], crit: Optional[float]):
        self.metric, self.warn, self.crit = metric, warn, crit
        self.count = self.warnings = self.criticals = 0
        self.recent: deque = deque(maxlen=_LISTED)
        self._open: Optional[Dict[str, Any]] = None

    def add(self, value: float, at: datetime.datetime) -> None:
        critical = self.crit is not None and value >= self.crit
        if not critical and (self.warn is None or value < self.warn):
            self._open = None
            return
        self.criticals += critical
        self.warnings += not critical
        if self._open is None:
            self.count += 1
            self._open = {"timestamp": at.isoformat(), "metric": self.metric, "value": 0.0}
            self.recent.append(self._open)
        entry = self._open
        entry["until"] = at.isoformat()
        if value >= entry["value"]:
            entry.update(
                value=round(value, 1), severity="critical" if critical else "warning", threshold=self.crit if critical else self.warn)

    @property
    def level(self) -> int:
        return 2 if self.criticals else 1 if self.warnings else 0


#: Times above a limit with their details in the report
_LISTED = 25


def _aware(moment: datetime.datetime) -> datetime.datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


def get_target_utilization_report(target_id: str, hours: int = 168, db: Session = None) -> Dict[str, Any]:
    """
    Generate comprehensive utilization report for a monitor over the specified hours window.
    """
    hours = max(1, min(hours, 24 * 400))
    target = db.query(Target).filter_by(id=target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    now = datetime.datetime.now(datetime.timezone.utc)
    window_start = now - datetime.timedelta(hours=hours)

    in_period = db.query(SystemMetrics).filter(
        SystemMetrics.target_id == target_id, SystemMetrics.checked_at >= window_start)
    newest = in_period.order_by(SystemMetrics.checked_at.desc()).first()

    is_metric_target = target.type.lower() in ["ssh", "snmp", "winrm", "push", "db", "mongodb", "redis"]

    if newest is None:
        return {
            "target_id": target_id,
            "target_name": target.name or target_id,
            "target_host": target.host or "",
            "target_type": target.type.lower(),
            "range_hours": hours,
            "has_metrics": False,
            "supports_metrics": is_metric_target,
            "total_samples": 0,
            "message": (
                "The server sent no figures in this period."
                if is_metric_target
                else "This type of monitor does not read the CPU, memory and disk of a server."
            ),
            "verdict": "No data",
            "verdict_level": "nodata",
            "verdict_summary": "No figures in this period.",
            "cpu": None,
            "memory": None,
            "disk": None,
            "host_info": {},
            "partitions": [],
            "database": None,
            "spikes": [],
            "saturation": {
                "cpu_warning_pct": 0.0,
                "cpu_critical_pct": 0.0,
                "mem_warning_pct": 0.0,
                "mem_critical_pct": 0.0,
                "disk_warning_pct": 0.0,
                "disk_critical_pct": 0.0,
                "total_spikes": 0,
            },
            "timeline": [],
        }

    # Database checks store connections and operations in these columns, not percentages.
    has_resources = target.type.lower() in thresholds.RESOURCE_METRIC_TYPES
    limits = thresholds.resolve(target.config_json, get_section("thresholds", db))
    names = {"cpu": "CPU", "mem": "Memory", "disk": "Disk"}
    samples: Dict[str, _RunningStats] = {k: _RunningStats() for k in names}
    breaches = {k: _Breaches(label, limits[f"{k}_warn"], limits[f"{k}_crit"]) for k, label in names.items()}

    bucket_count = {24: 24, 168: 14, 720: 30, 2160: 30}.get(hours, 30)
    bucket_seconds = (hours * 3600) / bucket_count
    # Per-bucket [count, total, max_val] accumulators.
    buckets: List[Dict[str, List[float]]] = [{k: [0, 0.0, 0.0] for k in names} for _ in range(bucket_count)]

    db_conns = _RunningStats()
    db_cache_hits = _RunningStats()
    db_ops = _RunningStats()
    counted: Optional[Tuple[float, datetime.datetime]] = None
    total_n = 0

    # Read in parts: 90 days are 130,000 samples, and their details do not fit in memory at once.
    columns = [SystemMetrics.checked_at, SystemMetrics.cpu_percent, SystemMetrics.mem_percent, SystemMetrics.disk_percent]
    if not has_resources:
        columns.append(SystemMetrics.details_json)
    for row in in_period.with_entities(*columns).order_by(SystemMetrics.checked_at).yield_per(2000):
        at = _aware(row[0])
        total_n += 1
        if has_resources:
            bucket = buckets[min(bucket_count - 1, max(0, int((at - window_start).total_seconds() // bucket_seconds)))]
            for key, value in zip(names, row[1:4]):
                if value is not None:
                    value = max(0.0, float(value))
                    samples[key].add(value, at)
                    breaches[key].add(value, at)
                    acc = bucket[key]
                    if acc[0] == 0 or value > acc[2]:
                        acc[2] = value
                    acc[0] += 1
                    acc[1] += value
            continue
        details = row[4] if isinstance(row[4], dict) else {}
        for series, key in ((db_conns, "connections_current"), (db_cache_hits, "cache_hit_ratio"), (db_ops, "ops_per_sec")):
            if isinstance(details.get(key), (int, float)):
                series.add(float(details[key]), at)
        counter = details.get("ops_total")
        if isinstance(counter, (int, float)):
            # MongoDB counts from its start; a lower number means that it was restarted.
            if counted and counter >= counted[0] and at > counted[1]:
                db_ops.add((counter - counted[0]) / (at - counted[1]).total_seconds(), at)
            counted = (counter, at)

    cpu_stats, mem_stats, disk_stats = (samples[k].to_dict() for k in names)
    latest_details = newest.details_json if isinstance(newest.details_json, dict) else {}
    latest_uptime = newest.uptime

    from app.checkers.ssh import parse_uptime_str
    raw_uptime = latest_uptime or latest_details.get("uptime") or None
    host_uptime = parse_uptime_str(raw_uptime) if raw_uptime else None
    host_info = {
        "uptime": host_uptime,
        "cpu_cores": latest_details.get("cpu_cores"),
        "ram_total_gb": latest_details.get("ram_total_gb"),
        "disk_total_gb": latest_details.get("disk_total_gb"),
        "load_1min": latest_details.get("load_1min"),
        "load_percent": latest_details.get("load_percent"),
        "os_type": latest_details.get("os_type") or latest_details.get("os"),
    }

    partitions: List[Dict[str, Any]] = []
    raw_disks = latest_details.get("disks") or []
    if isinstance(raw_disks, list):
        for d in raw_disks:
            if isinstance(d, dict):
                mount = d.get("mount") or d.get("filesystem") or "/"

                # Size in GB: preserve 0.0 or small floats
                raw_sz = d.get("size_gb") if d.get("size_gb") is not None else d.get("total_gb")
                try:
                    size_gb = float(raw_sz) if raw_sz is not None else None
                except (ValueError, TypeError):
                    size_gb = None

                # Used percent: check all known variants (use_pct, percent, used_percent)
                pct_val = d.get("use_pct")
                if pct_val is None:
                    pct_val = d.get("percent")
                if pct_val is None:
                    pct_val = d.get("used_percent")
                try:
                    use_pct = float(pct_val) if pct_val is not None else 0.0
                except (ValueError, TypeError):
                    use_pct = 0.0

                # Used space in GB: check explicit field or compute from size_gb * (use_pct / 100)
                raw_used = d.get("used_gb")
                try:
                    used_gb = float(raw_used) if raw_used is not None else None
                except (ValueError, TypeError):
                    used_gb = None

                if used_gb is None and size_gb is not None:
                    used_gb = round(size_gb * (use_pct / 100.0), 4)

                partitions.append({
                    "mount": mount,
                    "size_gb": size_gb,
                    "used_gb": used_gb,
                    "use_pct": round(use_pct, 1),
                    "fstype": d.get("fstype") or "local",
                })
        partitions.sort(key=lambda p: float(p.get("use_pct") or 0.0), reverse=True)

    database_summary = None
    if target.type.lower() in ["db", "mongodb", "redis"] or db_conns or db_cache_hits:
        database_summary = {
            "connections": db_conns.to_dict(),
            "cache_hit_ratio": db_cache_hits.to_dict(),
            "ops_per_sec": db_ops.to_dict(),
        }

    share = lambda n: round(n / total_n * 100, 2) if total_n else 0.0  # noqa: E731
    saturation: Dict[str, Any] = {"total_spikes": sum(b.count for b in breaches.values())}
    for key, b in breaches.items():
        saturation[f"{key}_warning_pct"], saturation[f"{key}_critical_pct"] = share(b.warnings), share(b.criticals)

    level = max(b.level for b in breaches.values())
    crossed = [b.metric for b in breaches.values() if b.level == level]
    if not has_resources:
        verdict, verdict_level = "Database figures", "database"
        verdict_summary = "This monitor reads the database. For the CPU, memory and disk, use an SSH or SNMP monitor."
    elif not any(samples.values()):
        verdict, verdict_level, verdict_summary = "No data", "nodata", "The server sent no CPU, memory or disk figures."
    elif level == 2:
        verdict, verdict_level, verdict_summary = "Critical limit crossed", "critical", f"Above the critical limit: {', '.join(crossed)}."
    elif level == 1:
        verdict, verdict_level, verdict_summary = "Warning limit crossed", "warning", f"Above the warning limit: {', '.join(crossed)}."
    else:
        verdict, verdict_level, verdict_summary = "Below all limits", "optimal", "CPU, memory and disk stayed below their limits."

    timeline = []
    for i, b in enumerate(buckets if has_resources else []):
        entry: Dict[str, Any] = {
            "start": (window_start + datetime.timedelta(seconds=bucket_seconds * i)).isoformat(),
            "samples": max(int(v[0]) for v in b.values())}
        for key, acc in b.items():
            count, total, max_val = int(acc[0]), acc[1], acc[2]
            entry[f"avg_{key}"] = round(total / count, 1) if count else None
            entry[f"max_{key}"] = round(max_val, 1) if count else None
        timeline.append(entry)

    recent_spikes = sorted((e for b in breaches.values() for e in b.recent), key=lambda e: e["timestamp"], reverse=True)[:_LISTED]

    return {
        "target_id": target_id,
        "target_name": target.name or target_id,
        "target_host": target.host or "",
        "target_type": target.type.lower(),
        "range_hours": hours,
        "has_metrics": True,
        "supports_metrics": True,
        "total_samples": total_n,
        "verdict": verdict,
        "verdict_level": verdict_level,
        "verdict_summary": verdict_summary,
        "cpu": cpu_stats,
        "memory": mem_stats,
        "disk": disk_stats,
        "host_info": host_info,
        "partitions": partitions,
        "database": database_summary,
        "spikes": recent_spikes,
        "saturation": saturation,
        "limits": limits,
        "timeline": timeline,
    }
