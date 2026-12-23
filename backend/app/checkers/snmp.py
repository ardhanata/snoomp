import os
import asyncio
import time
import logging
from app.checkers.base import CheckerResult, evaluate_resource_status

logger = logging.getLogger(__name__)

try:
    from pysnmp.hlapi.v3arch.asyncio import (
        get_cmd as getCmd, next_cmd as nextCmd, bulk_cmd as bulkCmd,
        SnmpEngine, CommunityData, UdpTransportTarget,
        ContextData, ObjectType, ObjectIdentity,
    )
except ImportError:
    try:
        from pysnmp.hlapi.asyncio import (
            getCmd, nextCmd, bulkCmd,
            SnmpEngine, CommunityData, UdpTransportTarget,
            ContextData, ObjectType, ObjectIdentity,
        )
    except ImportError:
        getCmd = nextCmd = bulkCmd = None
        SnmpEngine = CommunityData = UdpTransportTarget = None
        ContextData = ObjectType = ObjectIdentity = None

async def _make_target(h, p, timeout_sec=3, retries_cnt=1):
    if hasattr(UdpTransportTarget, 'create'):
        return await UdpTransportTarget.create((h, p), timeout=timeout_sec, retries=retries_cnt)
    return UdpTransportTarget((h, p), timeout=timeout_sec, retries=retries_cnt)

def _get_mock_metrics() -> dict:
    import random
    # Generate realistic looking metrics
    return {
        "cpu_percent": round(random.uniform(5.0, 45.0), 2),
        "mem_percent": round(random.uniform(30.0, 75.0), 2),
        "disk_percent": round(random.uniform(40.0, 65.0), 2),
        "uptime": "5 days, 14 hours",
        "cpu_cores": 8,
        "ram_total_gb": 16.0,
        "disk_total_gb": 100.0
    }

PROCESSOR_LOAD_OID = "1.3.6.1.2.1.25.3.3.1.2"
DEVICE_TYPE_OID = "1.3.6.1.2.1.25.3.2.1.2"
DEVICE_IS_PROCESSOR = "1.3.6.1.2.1.25.3.1.3"

_ROWS_PER_REQUEST = 64
_MAX_REQUESTS = 16


def _oid_text(value) -> str:
    """Dotted form of an OID, whether it arrives as a MIB object or a plain value."""
    return str(value.get_oid()) if hasattr(value, "get_oid") else str(value)


async def _walk(engine, community: str, host: str, port: int, base_oid: str) -> list:
    """Values of one table column. Returns what was read so far if the agent stops answering."""
    base = tuple(int(n) for n in base_oid.split("."))
    values, last = [], base
    use_bulk = True
    try:
        target = await _make_target(host, port, timeout_sec=2, retries_cnt=0)
        requests = 0
        while requests < (_MAX_REQUESTS if use_bulk else _ROWS_PER_REQUEST):
            requests += 1
            args = (engine, CommunityData(community), target, ContextData())
            request = ObjectType(ObjectIdentity(".".join(map(str, last))))
            if use_bulk:
                error, status, _, rows = await bulkCmd(*args, 0, _ROWS_PER_REQUEST, request)
            else:
                error, status, _, rows = await nextCmd(*args, request)
            if error or status or not rows:
                if use_bulk and not values and status and not error:
                    # The agent answered but does not support GETBULK.
                    use_bulk, requests = False, 0
                    continue
                return values
            for row in rows:
                oid = tuple(int(n) for n in _oid_text(row[0]).split("."))
                # Past the column, or the same OID again: the end of the agent's data.
                if oid[:len(base)] != base or oid <= last:
                    return values
                values.append(row[1])
                last = oid
    except Exception as e:
        logger.debug(f"SNMP walk of {base_oid} failed for {host}: {e}")
    return values


async def check_snmp(host: str, community: str = "public", port: int = 161) -> CheckerResult:
    """Check server metrics via SNMP (CPU, Memory, Disk, Uptime)"""
    use_mock = os.getenv("USE_SNMP_MOCK", "false").lower() == "true" or getCmd is None

    if use_mock or host in ["127.0.0.1", "localhost"]:
        metrics = _get_mock_metrics()
        status, err = evaluate_resource_status(metrics["cpu_percent"], metrics["mem_percent"], metrics["disk_percent"])
        return CheckerResult(status=status, response_time_ms=0.0, error=err, details=metrics)

    engine = SnmpEngine()
    try:

        # OIDs (UCD-SNMP-MIB / HOST-RESOURCES-MIB)
        # CPU: use ssCpuUser + ssCpuSystem for true % (not load average)
        CPU_USER_OID   = "1.3.6.1.4.1.2021.11.9.0"      # ssCpuUser  - % user-space CPU
        CPU_SYS_OID    = "1.3.6.1.4.1.2021.11.10.0"     # ssCpuSystem - % kernel CPU
        MEM_TOTAL_OID  = "1.3.6.1.4.1.2021.4.5.0"       # memTotalReal (kB)
        MEM_AVAIL_OID  = "1.3.6.1.4.1.2021.4.6.0"       # memAvailReal (kB) - physical free RAM (.4.11.0 was memTotalFree which includes swap)
        DISK_PCT_OID   = "1.3.6.1.4.1.2021.9.1.9.1"     # dskPercent.1 (Partition /)
        UPTIME_OID     = "1.3.6.1.2.1.25.1.1.0"         # hrSystemUptime
        DISK_TOTAL_OID = "1.3.6.1.4.1.2021.9.1.6.1"     # dskTotal.1 (kB, Partition /)
        MEM_BUFFER_OID = "1.3.6.1.4.1.2021.4.14.0"      # memBuffer (kB)
        MEM_CACHED_OID = "1.3.6.1.4.1.2021.4.15.0"      # memCached (kB)

        start = time.monotonic()
        target_obj = await _make_target(host, port, timeout_sec=3, retries_cnt=1)
        error_indication, error_status, _, var_binds = await getCmd(
            engine,
            CommunityData(community),
            target_obj,
            ContextData(),
            ObjectType(ObjectIdentity(CPU_USER_OID)),   # [0] ssCpuUser
            ObjectType(ObjectIdentity(CPU_SYS_OID)),    # [1] ssCpuSystem
            ObjectType(ObjectIdentity(MEM_TOTAL_OID)),  # [2] memTotalReal
            ObjectType(ObjectIdentity(MEM_AVAIL_OID)),  # [3] memAvailReal
            ObjectType(ObjectIdentity(DISK_PCT_OID)),   # [4] dskPercent.1
            ObjectType(ObjectIdentity(UPTIME_OID)),     # [5] hrSystemUptime
            ObjectType(ObjectIdentity(DISK_TOTAL_OID)), # [6] dskTotal.1
            ObjectType(ObjectIdentity(MEM_BUFFER_OID)), # [7] memBuffer
            ObjectType(ObjectIdentity(MEM_CACHED_OID)), # [8] memCached
        )
            
        elapsed = (time.monotonic() - start) * 1000
        latency = round(elapsed, 2)

        if error_indication or error_status:
            return CheckerResult(
                status="down",
                response_time_ms=latency,
                error=str(error_indication or error_status),
            )

        # Parse CPU: ssCpuUser [0] + ssCpuSystem [1]
        # These are integer percentages (0-100), directly representing real CPU usage
        # Matches what `top` shows as %us + %sy
        try:
            cpu_user = int(var_binds[0][1])
            cpu_sys  = int(var_binds[1][1])
            cpu = max(0.0, min(100.0, round(float(cpu_user + cpu_sys), 2)))
        except (IndexError, ValueError, TypeError):
            cpu = 0.0
        
        # Calculate memory percentage and total RAM size [2][3] + optional buffers [7], cached [8]
        try:
            mem_total = int(var_binds[2][1])
            mem_avail = int(var_binds[3][1])
            mem_buffer = 0
            mem_cached = 0
            if len(var_binds) > 7:
                try:
                    mem_buffer = int(var_binds[7][1])
                except (IndexError, ValueError, TypeError):
                    mem_buffer = 0
            if len(var_binds) > 8:
                try:
                    mem_cached = int(var_binds[8][1])
                except (IndexError, ValueError, TypeError):
                    mem_cached = 0

            # Effective free = avail + buffer + cached; if that exceeds total, memAvailReal already represents MemAvailable
            effective_free = mem_avail + mem_buffer + mem_cached
            if effective_free > mem_total or effective_free < 0:
                effective_free = min(mem_total, max(0, mem_avail))

            actual_used = max(0, mem_total - effective_free)
            mem_percent = max(0.0, min(100.0, round((actual_used / mem_total) * 100, 2))) if mem_total > 0 else 0.0
            ram_total_gb = max(0.0, round(mem_total / 1024 / 1024, 1))
        except (IndexError, ValueError, TypeError):
            mem_percent = 0.0
            ram_total_gb = 0.0
            
        # Parse disk percentage [4] and total disk size [6]
        try:
            disk_percent = max(0.0, min(100.0, round(float(str(var_binds[4][1])), 2)))
            disk_total = int(var_binds[6][1])
            disk_total_gb = max(0.0, round(disk_total / 1024 / 1024, 1))
        except (IndexError, ValueError, TypeError):
            disk_percent = 0.0
            disk_total_gb = 0.0

        # Parse uptime [5]
        try:
            uptime_ticks = int(var_binds[5][1])
            # timeticks is in 1/100 of a second
            uptime_seconds = max(0, uptime_ticks // 100)
            uptime_days = uptime_seconds // 86400
            uptime_hours = (uptime_seconds % 86400) // 3600
            uptime_mins = (uptime_seconds % 3600) // 60
            if uptime_days > 0:
                uptime_str = f"{uptime_days} days, {uptime_hours} hours"
            elif uptime_hours > 0:
                uptime_str = f"{uptime_hours} hours, {uptime_mins} mins"
            else:
                uptime_str = f"{uptime_mins} mins"
        except (IndexError, ValueError, TypeError):
            uptime_str = "unknown"

        # One hrProcessorLoad row per core; hrDeviceTable for agents without that table
        cores = len(await _walk(engine, community, host, port, PROCESSOR_LOAD_OID))
        if cores == 0:
            devices = await _walk(engine, community, host, port, DEVICE_TYPE_OID)
            cores = sum(1 for value in devices if _oid_text(value) == DEVICE_IS_PROCESSOR)
        cores = max(1, cores)

        metrics = {
            "cpu_percent": cpu, 
            "mem_percent": mem_percent, 
            "disk_percent": disk_percent,
            "uptime": uptime_str,
            "cpu_cores": cores,
            "ram_total_gb": ram_total_gb,
            "disk_total_gb": disk_total_gb
        }
        
        status, err = evaluate_resource_status(metrics["cpu_percent"], metrics["mem_percent"], metrics["disk_percent"])
        return CheckerResult(
            status=status, 
            response_time_ms=latency, 
            error=err,
            details=metrics
        )

    except Exception as e:
        logger.error(f"SNMP check failed for host {host}: {e}")
        return CheckerResult(status="down", response_time_ms=0.0, error=str(e))
    finally:
        # Otherwise its timer outlives the event loop: "Task was destroyed but it is pending!"
        engine.close_dispatcher()
