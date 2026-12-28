"""
Effective alarm thresholds: target.config_json["thresholds"] -> global settings -> DEFAULTS.
Evaluated in the worker after checks return so latency ceilings apply uniformly.
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: Ordered worst-first. Used to decide whether an escalation is real.
_SEVERITY = ["up", "warning", "degraded", "critical", "down", "off"]

#: Types whose cpu/mem/disk readings are genuine percentages. DB checkers reuse
#: those keys for unrelated quantities (cache hit ratio, op counts, connections).
RESOURCE_METRIC_TYPES = frozenset({"snmp", "ssh", "push", "winrm"})

_KEYS = (
    "cpu_warn", "cpu_crit",
    "mem_warn", "mem_crit",
    "disk_warn", "disk_crit",
    "latency_warn", "latency_crit",
)


def _num(value: Any) -> float | None:
    """Coerce to float, treating blanks and junk as 'not configured'."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def resolve(target_cfg: dict | None, global_thresholds: dict | None) -> dict[str, float | None]:
    """Merge a monitor's overrides onto the fleet-wide values."""
    from app.services.settings_store import DEFAULTS

    base = dict(DEFAULTS["thresholds"])
    if global_thresholds:
        for k in _KEYS:
            if k in global_thresholds:
                base[k] = global_thresholds[k]

    overrides = ((target_cfg or {}).get("thresholds")) or {}
    for k in _KEYS:
        # Empty form strings mean "inherit", not zero.
        if k in overrides:
            v = _num(overrides[k])
            if v is not None:
                base[k] = v

    return {k: _num(base.get(k)) for k in _KEYS}


def _worst(a: str, b: str) -> str:
    try:
        return a if _SEVERITY.index(a) >= _SEVERITY.index(b) else b
    except ValueError:
        return b


def evaluate(
    status: str,
    response_time_ms: float | None,
    details: dict | None,
    thresholds: dict[str, float | None],
    target_type: str | None = None,
) -> tuple[str, str | None]:
    """
    Escalate status on threshold breaches. Resource ceilings apply only to
    RESOURCE_METRIC_TYPES; latency applies to all types. Never de-escalates.
    """
    # Connectivity failures outrank resource pressure; details may be stale or empty.
    if status in ("down", "off"):
        return status, None

    details = details or {}
    breaches: list[str] = []
    is_resource_type = (target_type or "").lower() in RESOURCE_METRIC_TYPES

    # Recompute host types from "up" so checker fallback limits (80/95) never act
    # as a floor that blocks looser per-monitor overrides.
    result = "up" if is_resource_type else status

    def check(label: str, value: Any, warn_key: str, crit_key: str, unit: str) -> None:
        nonlocal result
        v = _num(value)
        if v is None:
            return
        crit = thresholds.get(crit_key)
        warn = thresholds.get(warn_key)
        if crit is not None and v >= crit:
            result = _worst(result, "critical")
            breaches.append(f"{label} {v:.1f}{unit} ≥ {crit:g}{unit}")
        elif warn is not None and v >= warn:
            result = _worst(result, "warning")
            breaches.append(f"{label} {v:.1f}{unit} ≥ {warn:g}{unit}")

    if is_resource_type:
        check("CPU", details.get("cpu_percent"), "cpu_warn", "cpu_crit", "%")
        check("Memory", details.get("mem_percent"), "mem_warn", "mem_crit", "%")
        check("Disk", details.get("disk_percent"), "disk_warn", "disk_crit", "%")

    latency_breached = False
    v_lat = _num(response_time_ms)
    if v_lat is not None:
        crit_lat = thresholds.get("latency_crit")
        warn_lat = thresholds.get("latency_warn")
        if crit_lat is not None and v_lat >= crit_lat:
            result = _worst(result, "critical")
            breaches.append(f"Latency {v_lat:.1f}ms ≥ {crit_lat:g}ms")
            latency_breached = True
        elif warn_lat is not None and v_lat >= warn_lat:
            result = _worst(result, "warning")
            breaches.append(f"Latency {v_lat:.1f}ms ≥ {warn_lat:g}ms")
            latency_breached = True

    timing = details.get("timing") if isinstance(details, dict) else None
    if latency_breached and isinstance(timing, dict) and "bottleneck" in timing:
        c_ms = timing.get("connect_ms")
        e_ms = timing.get("exec_ms")
        b_label = timing.get("bottleneck")
        if c_ms is not None and e_ms is not None:
            breaches.append(f"Slowest step: {b_label} (connect: {c_ms}ms, exec: {e_ms}ms)")
        elif timing.get("bottleneck_pct") is not None:
            breaches.append(f"Slowest step: {b_label} ({timing['bottleneck_pct']:.0f}% of the time)")

    reason = "Threshold exceeded: " + ", ".join(breaches) if breaches else None

    # Keep stopped Windows services critical even when CPU/RAM/Disk stay below limits.
    if (target_type or "").lower() == "winrm":
        services_down = [
            str(s) for s in (details.get("services_down") or [])
            if isinstance(s, str) and s.strip()
        ]
        if services_down:
            result = _worst(result, "critical")
            svc_msg = f"Windows service not running: {', '.join(services_down)}"
            reason = f"{svc_msg}; {reason}" if reason else svc_msg

    if is_resource_type:
        # Never report better than the checker's own connectivity verdict.
        return _worst(result, "up"), reason
    return (result, reason) if breaches else (status, None)


def apply(target, status: str, response_time_ms: float | None, details: dict | None,
          global_thresholds: dict | None = None) -> tuple[str, str | None]:
    try:
        th = resolve(target.config_json or {}, global_thresholds)
        return evaluate(status, response_time_ms, details, th,
                        target_type=getattr(target, "type", None))
    except Exception as exc:  # noqa: BLE001 — a bad threshold must not drop a check
        logger.warning("Threshold evaluation failed for %s: %s", getattr(target, "id", "?"), exc)
        return status, None
