import asyncio
import ipaddress
import json
import math
import re
import time
from typing import Any, Optional

from app.checkers.base import CheckerResult, evaluate_resource_status
from app.checkers.validation import clamp_int
from app.redaction import _scrub_error_text, describe_error

VALID_AUTH_METHODS = frozenset({"ntlm", "negotiate", "basic"})
# `$` is in the name of each named SQL Server instance. The script puts names in single quotes, where
# PowerShell reads it as plain text; a quote of any kind must stay out.
SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9._ $-]{1,128}$")
MAX_SERVICES = 25
MAX_OUTPUT_BYTES = 131072
WINRM_CONNECT_TIMEOUT_MAX = 4

_HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def validate_host(host: str) -> str:
    if not isinstance(host, str):
        raise ValueError("Invalid host")
    cleaned = host.strip()
    if not cleaned or len(cleaned) > 253:
        raise ValueError("Invalid host")
    if any(ch in cleaned for ch in ("\x00", "%", "\r", "\n")):
        raise ValueError("Invalid host")
    try:
        ipaddress.ip_address(cleaned)
        return cleaned
    except ValueError:
        if not _HOST_RE.fullmatch(cleaned):
            raise ValueError("Invalid host") from None
        return cleaned


def validate_service_names(services: Any) -> list[str]:
    if services is None:
        return []
    if not isinstance(services, (list, tuple)):
        raise ValueError("Services must be a list of service names")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in services:
        if not isinstance(item, str):
            raise ValueError("Each service name must be a string")
        name = item.strip()
        if not name:
            continue
        if not SERVICE_NAME_RE.fullmatch(name):
            raise ValueError(f"Invalid Windows service name: {name!r}")
        if name not in seen:
            seen.add(name)
            cleaned.append(name)
        if len(cleaned) > MAX_SERVICES:
            raise ValueError(f"At most {MAX_SERVICES} Windows services may be monitored")
    return cleaned


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _build_collection_script(services: list[str]) -> str:
    svc_list = validate_service_names(services)
    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        "$script:qerr = @()",
        "function Q($q) {",
        "  try { return @(([wmisearcher]$q).Get()) }",
        "  catch {",
        "    try { return @(Get-WmiObject -Query $q -ErrorAction Stop) }",
        "    catch { $script:qerr += [string]$_.Exception.Message; return @() }",
        "  }",
        "}",
        "function P($o, $k) {",
        "  if ($null -eq $o) { return $null }",
        "  try {",
        "    if ($o.Properties -and $o.Properties[$k]) { return $o.Properties[$k].Value }",
        "  } catch {}",
        "  return $o.$k",
        "}",
        "$idle = $null",
        "$load = $null",
        "$perf = Q \"SELECT PercentIdleTime FROM Win32_PerfFormattedData_PerfOS_Processor WHERE Name='_Total'\" | Select-Object -First 1",
        "$idleVal = P $perf 'PercentIdleTime'",
        "if ($null -ne $idleVal) {",
        "  $idle = [double]$idleVal",
        "} else {",
        "  $loads = @(Q 'SELECT LoadPercentage FROM Win32_Processor' | ForEach-Object { P $_ 'LoadPercentage' } | Where-Object { $null -ne $_ } | ForEach-Object { [double]$_ })",
        "  if ($loads.Count -gt 0) { $load = ($loads | Measure-Object -Average).Average }",
        "}",
        "$os = Q 'SELECT TotalVisibleMemorySize, FreePhysicalMemory, LastBootUpTime, CSName, Caption FROM Win32_OperatingSystem' | Select-Object -First 1",
        "$cs = Q 'SELECT NumberOfLogicalProcessors FROM Win32_ComputerSystem' | Select-Object -First 1",
        "$uptime_s = $null",
        "$bootRaw = P $os 'LastBootUpTime'",
        "if ($bootRaw) {",
        "  try { $boot = [System.Management.ManagementDateTimeConverter]::ToDateTime([string]$bootRaw) }",
        "  catch { try { $boot = $os.ConvertToDateTime($bootRaw) } catch { $boot = $null } }",
        "  if ($boot) { $uptime_s = [math]::Max(0, [math]::Floor(((Get-Date) - $boot).TotalSeconds)) }",
        "}",
        "$disks = @(Q 'SELECT DeviceID, VolumeName, Size, FreeSpace FROM Win32_LogicalDisk WHERE DriveType=3' | ForEach-Object {",
        "  [ordered]@{",
        "    device_id = P $_ 'DeviceID'",
        "    volume_name = P $_ 'VolumeName'",
        "    size = P $_ 'Size'",
        "    free_space = P $_ 'FreeSpace'",
        "  }",
        "})",
    ]
    if svc_list:
        quoted = ", ".join(f"'{name}'" for name in svc_list)
        lines.extend([
            f"$wanted = @({quoted})",
            "$all_svc = @{}",
            "Q 'SELECT Name, DisplayName, State, StartMode FROM Win32_Service' | ForEach-Object {",
            "  $sn = P $_ 'Name'",
            "  if ($sn) { $all_svc[([string]$sn).ToLowerInvariant()] = $_ }",
            "}",
            "$services = @($wanted | ForEach-Object {",
            "  $hit = $all_svc[$_.ToLowerInvariant()]",
            "  if ($hit) {",
            "    [ordered]@{",
            "      name = P $hit 'Name'",
            "      display_name = P $hit 'DisplayName'",
            "      status = P $hit 'State'",
            "      start_mode = P $hit 'StartMode'",
            "    }",
            "  } else {",
            "    [ordered]@{",
            "      name = $_",
            "      display_name = $_",
            "      status = 'NotFound'",
            "      start_mode = ''",
            "    }",
            "  }",
            "})",
        ])
    else:
        lines.append("$services = @()")

    lines.extend([
        "$payload = [ordered]@{",
        "  cpu_idle_percent = $idle",
        "  cpu_load_percent = $load",
        "  mem_total_kb = P $os 'TotalVisibleMemorySize'",
        "  mem_free_kb = P $os 'FreePhysicalMemory'",
        "  uptime_seconds = $uptime_s",
        "  hostname = P $os 'CSName'",
        "  os_name = P $os 'Caption'",
        "  cpu_cores = P $cs 'NumberOfLogicalProcessors'",
        "  disks = $disks",
        "  services = $services",
        "  errors = @($script:qerr | Where-Object { $_ } | Select-Object -Unique | Select-Object -First 3)",
        "}",
        "$payload | ConvertTo-Json -Depth 4 -Compress",
    ])
    return "\n".join(lines)


def _format_uptime(seconds: Optional[float]) -> Optional[str]:
    if seconds is None or seconds < 0:
        return None
    total_minutes = int(seconds) // 60
    days, rem = divmod(total_minutes, 1440)
    hours, minutes = divmod(rem, 60)
    return f"{days}d {hours}h {minutes}m"


def _parse_metrics_payload(raw_stdout: str, requested_services: list[str]) -> dict[str, Any]:
    if not isinstance(raw_stdout, str):
        raise ValueError("Invalid WinRM response payload")
    if len(raw_stdout.encode("utf-8", errors="replace")) > MAX_OUTPUT_BYTES:
        raise ValueError("WinRM response exceeded maximum allowed size")

    text = raw_stdout.strip()
    if not text:
        raise ValueError("Empty WinRM response payload")
    if not text.startswith("{"):
        start = text.find("{")
        if start < 0:
            raise ValueError("WinRM response did not contain JSON")
        text = text[start:]

    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("WinRM JSON response must be an object")

    cpu_idle = _to_float(data.get("cpu_idle_percent"))
    cpu_load = _to_float(data.get("cpu_load_percent"))
    if cpu_idle is not None:
        cpu_percent: Optional[float] = round(max(0.0, min(100.0, 100.0 - cpu_idle)), 1)
    elif cpu_load is not None:
        cpu_percent = round(max(0.0, min(100.0, cpu_load)), 1)
    else:
        cpu_percent = None

    mem_total_kb = _to_float(data.get("mem_total_kb"))
    mem_free_kb = _to_float(data.get("mem_free_kb"))
    if mem_total_kb is not None and mem_total_kb > 0 and mem_free_kb is not None:
        mem_used_kb = max(0.0, mem_total_kb - mem_free_kb)
        mem_percent: Optional[float] = round(max(0.0, min(100.0, (mem_used_kb / mem_total_kb) * 100.0)), 1)
        ram_total_gb: Optional[float] = round(mem_total_kb / (1024.0 * 1024.0), 2)
    else:
        mem_percent = None
        ram_total_gb = None

    raw_cores = _to_float(data.get("cpu_cores"))
    cpu_cores = int(raw_cores) if raw_cores is not None and raw_cores > 0 else None

    raw_disks = data.get("disks")
    if isinstance(raw_disks, dict):
        disk_items = [raw_disks]
    elif isinstance(raw_disks, list):
        disk_items = raw_disks
    else:
        disk_items = []

    disks: list[dict[str, Any]] = []
    for item in disk_items:
        if not isinstance(item, dict):
            continue
        size_bytes = _to_float(item.get("size"))
        if size_bytes is None or size_bytes <= 0:
            continue
        free_bytes = _to_float(item.get("free_space"))
        if free_bytes is None:
            continue  # unknown is not full
        free_bytes = max(0.0, min(size_bytes, free_bytes))
        used_bytes = size_bytes - free_bytes
        device_id = str(item.get("device_id") or "").strip()
        volume_name = str(item.get("volume_name") or "").strip()
        disks.append({
            "mount": device_id,
            "filesystem": volume_name,
            "size_gb": round(size_bytes / (1024.0 ** 3), 2),
            "used_gb": round(used_bytes / (1024.0 ** 3), 2),
            "used_percent": round(max(0.0, min(100.0, (used_bytes / size_bytes) * 100.0)), 1),
        })

    disk_percent = max((d["used_percent"] for d in disks), default=None)
    disk_total_gb = round(sum(d["size_gb"] for d in disks), 2) if disks else None

    uptime = _format_uptime(_to_float(data.get("uptime_seconds")))
    hostname = str(data["hostname"]).strip() if data.get("hostname") else None
    os_name = str(data["os_name"]).strip() if data.get("os_name") else None

    raw_services = data.get("services")
    if isinstance(raw_services, dict):
        svc_items = [raw_services]
    elif isinstance(raw_services, list):
        svc_items = raw_services
    else:
        svc_items = []

    services: list[dict[str, str]] = []
    seen_lower: set[str] = set()
    for item in svc_items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        seen_lower.add(name.lower())
        services.append({
            "name": name,
            "display_name": str(item.get("display_name") or name).strip(),
            "status": str(item.get("status") or "Unknown").strip(),
            "start_mode": str(item.get("start_mode") or "").strip(),
        })

    for req_name in requested_services:
        if req_name.lower() not in seen_lower:
            services.append({
                "name": req_name,
                "display_name": req_name,
                "status": "NotFound",
                "start_mode": "",
            })

    services_down = [s["name"] for s in services if str(s.get("status", "")).lower() != "running"]

    raw_errors = data.get("errors")
    errors = [
        str(e).strip() for e in (raw_errors if isinstance(raw_errors, list) else [])
        if isinstance(e, str) and e.strip()
    ]
    if cpu_percent is None and mem_percent is None and disk_percent is None and errors:
        raise ValueError("; ".join(errors[:2]))

    return {
        "cpu_percent": cpu_percent,
        "mem_percent": mem_percent,
        "disk_percent": disk_percent,
        "ram_total_gb": ram_total_gb,
        "disk_total_gb": disk_total_gb,
        "cpu_cores": cpu_cores,
        "disks": disks,
        "uptime": uptime,
        "hostname": hostname,
        "os_name": os_name,
        "os_type": os_name or "Windows",
        "services": services,
        "services_down": services_down,
    }


def _scrub_password(message: str, password: Optional[str]) -> str:
    if password and len(password) >= 4:
        return message.replace(password, "***")
    return message


def _format_streams_error(streams: Any, password: Optional[str]) -> str:
    items = getattr(streams, "error", None) or []
    parts = []
    for err in items:
        text = " ".join(str(err).split())
        if text:
            parts.append(text)
        if len(parts) >= 3:
            break
    if not parts:
        return "WinRM command failed"
    combined = _scrub_password(_scrub_error_text("; ".join(parts)), password)
    return combined[:300]


def _check_winrm_sync(
    host: str,
    username: str,
    password: Optional[str] = None,
    port: int = 5986,
    auth_method: str = "ntlm",
    use_ssl: bool = True,
    ignore_tls: bool = False,
    services: Optional[list[str]] = None,
    timeout: int = 4,
) -> CheckerResult:
    try:
        clean_host = validate_host(host)
        auth = (auth_method or "ntlm").strip().lower()
        if auth not in VALID_AUTH_METHODS:
            raise ValueError(f"Unsupported WinRM auth method: {auth}")
        if isinstance(port, bool):
            raise ValueError("Invalid port")
        port_num = int(port)
        if not 1 <= port_num <= 65535:
            raise ValueError("Invalid port")
        svc_list = validate_service_names(services)
    except (TypeError, ValueError) as exc:
        return CheckerResult("down", 0.0, _scrub_password(str(exc), password))

    connect_timeout = clamp_int(timeout, WINRM_CONNECT_TIMEOUT_MAX, 1, WINRM_CONNECT_TIMEOUT_MAX)
    # Keep read_timeout > operation_timeout and under the API's 18s test budget.
    operation_timeout = 12
    read_timeout = 15
    script = _build_collection_script(svc_list)

    start = time.monotonic()
    client = None
    try:
        from pypsrp.client import Client

        client = Client(
            clean_host,
            username=username,
            password=password or "",
            port=port_num,
            ssl=bool(use_ssl),
            cert_validation=not bool(ignore_tls),
            auth=auth,
            connection_timeout=connect_timeout,
            read_timeout=read_timeout,
            operation_timeout=operation_timeout,
        )
        output, streams, had_errors = client.execute_ps(script)
        elapsed_ms = round((time.monotonic() - start) * 1000, 2)
        if had_errors and not (output or "").strip():
            return CheckerResult("down", elapsed_ms, _format_streams_error(streams, password))

        details = _parse_metrics_payload(output, svc_list)
        services_down = details["services_down"]
        if services_down:
            status = "critical"
            error = f"Windows service not running: {', '.join(services_down)}"
        else:
            status, error = evaluate_resource_status(
                details["cpu_percent"] if details["cpu_percent"] is not None else 0.0,
                details["mem_percent"] if details["mem_percent"] is not None else 0.0,
                details["disk_percent"] if details["disk_percent"] is not None else 0.0,
            )
        return CheckerResult(status=status, response_time_ms=elapsed_ms, error=error, details=details)
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - start) * 1000, 2)
        return CheckerResult("down", elapsed_ms, _scrub_password(describe_error(exc), password))
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


async def check_winrm(
    host: str,
    username: str,
    password: Optional[str] = None,
    port: int = 5986,
    auth_method: str = "ntlm",
    use_ssl: bool = True,
    ignore_tls: bool = False,
    services: Optional[list[str]] = None,
    timeout: int = 4,
) -> CheckerResult:
    return await asyncio.to_thread(
        _check_winrm_sync,
        host=host,
        username=username,
        password=password,
        port=port,
        auth_method=auth_method,
        use_ssl=use_ssl,
        ignore_tls=ignore_tls,
        services=services,
        timeout=timeout,
    )
