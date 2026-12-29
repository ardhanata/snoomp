from dataclasses import dataclass, field
from typing import Optional, Any

@dataclass
class CheckerResult:
    status: str                          # up, down, degraded, warning, critical, off
    response_time_ms: float
    error: Optional[str] = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "response_time_ms": self.response_time_ms,
            "error": self.error,
            "details": self.details,
        }

# Fallback limits for the checker pass; authoritative evaluation runs in
# app/services/thresholds.py where fleet settings and monitor overrides exist.
CPU_WARN, CPU_CRIT = 80.0, 95.0
MEM_WARN, MEM_CRIT = 85.0, 95.0
DISK_WARN, DISK_CRIT = 85.0, 95.0


def evaluate_resource_status(
    cpu: float | None,
    mem: float | None,
    disk: float | None,
    thresholds: dict[str, float | None] | None = None,
) -> tuple[str, str | None]:
    """Classify resource readings. Keys match app/services/thresholds.py; None disables a check, and a reading of None is unknown."""
    t = thresholds or {}

    def limit(key: str, fallback: float) -> float | None:
        # Explicit None means "no ceiling"; a missing key means "use default".
        if key in t:
            return t[key]
        return fallback

    cpu_warn, cpu_crit = limit("cpu_warn", CPU_WARN), limit("cpu_crit", CPU_CRIT)
    mem_warn, mem_crit = limit("mem_warn", MEM_WARN), limit("mem_crit", MEM_CRIT)
    disk_warn, disk_crit = limit("disk_warn", DISK_WARN), limit("disk_crit", DISK_CRIT)

    def over(value: float | None, ceiling: float | None) -> bool:
        return value is not None and ceiling is not None and value >= ceiling

    reasons = []
    if over(cpu, cpu_warn) or over(cpu, cpu_crit): reasons.append(f"CPU at {cpu:.1f}%")
    if over(mem, mem_warn) or over(mem, mem_crit): reasons.append(f"Memory at {mem:.1f}%")
    if over(disk, disk_warn) or over(disk, disk_crit): reasons.append(f"Disk at {disk:.1f}%")

    if over(cpu, cpu_crit) or over(mem, mem_crit) or over(disk, disk_crit):
        return "critical", f"Threshold exceeded: {', '.join(reasons)}"
    if over(cpu, cpu_warn) or over(mem, mem_warn) or over(disk, disk_warn):
        return "warning", f"Threshold exceeded: {', '.join(reasons)}"
    return "up", None
