import asyncio
import os
import time
import re
import logging
import json
import redis
import asyncssh
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import NonCallableMock
from app.checkers.base import CheckerResult, evaluate_resource_status

logger = logging.getLogger(__name__)

_memory_cpustat_cache = {}

# Opening the TCP connection. Without it an unreachable host holds a worker until the
# operating system gives up, about two minutes.
CONNECT_TIMEOUT = 4
# Everything together: connections, sign-in, commands and the retry.
MIN_TOTAL_TIMEOUT = 20
MAX_SSH_OUTPUT_BYTES = 256 * 1024
MAX_SSH_STDERR_BYTES = 4 * 1024
MAX_DISKS = 64

#: `df` ends with an error when one mount is not readable, although it prints the others.
LINUX_COMMAND = (
    "(uptime -p 2>/dev/null || uptime) && free -m && (df -h -P || true) && cat /proc/stat && cat /proc/loadavg && nproc"
)

WINDOWS_COMMAND = 'powershell -NoProfile -Command "$cpu=(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average; $os=Get-CimInstance Win32_OperatingSystem; Write-Output CPU_PCT=$cpu; Write-Output MEM_TOTAL=$([math]::Round($os.TotalVisibleMemorySize/1024,1)); Write-Output MEM_FREE=$([math]::Round($os.FreePhysicalMemory/1024,1)); Get-CimInstance Win32_LogicalDisk | ForEach-Object { if ($_.DriveType -eq 3 -and $_.Size -gt 0 -and $_.FreeSpace -ne $null) { $u=[math]::Round(($_.Size - $_.FreeSpace)/$_.Size * 100,1); $s=[math]::Round($_.Size/1GB,1); Write-Output DISK=$($_.DeviceID)~$($_.VolumeName)~$s~$u } }"'

#: Read-only images are always 100% full, and the page does not list the system mounts.
_IMAGE_FILESYSTEMS = ("/dev/loop", "/dev/sr", "composefs")
_SYSTEM_MOUNTS = ("/dev/", "/sys/", "/run/", "/snap/", "/var/lib/snapd/")

#: How long the last CPU counters stay, at least. A slow monitor needs them for longer than its interval.
CPU_SAMPLE_SECONDS = 180

_BARE_KEY_PREFIXES = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-", "sk-ssh-", "sk-ecdsa-")


def _resolve_known_hosts(host_key: Optional[str] = None, require_host_key: bool = False):
    raw = (host_key or "").strip()
    if raw:
        try:
            if raw.startswith(_BARE_KEY_PREFIXES):
                keys = [
                    asyncssh.import_public_key(line.strip())
                    for line in raw.splitlines()
                    if line.strip()
                ]
                return (keys, [], [])
            return asyncssh.import_known_hosts(raw)
        except Exception as e:
            raise ValueError(f"Invalid SSH host key: {e}") from e

    known_hosts_path = os.getenv("SNOOMP_SSH_KNOWN_HOSTS", "").strip()
    if known_hosts_path:
        try:
            return asyncssh.read_known_hosts(known_hosts_path)
        except Exception as e:
            raise ValueError(f"Failed to read SSH known_hosts file: {e}") from e

    if require_host_key or os.getenv("SNOOMP_SSH_STRICT_HOST_KEY", "").lower() in ("1", "true", "yes"):
        raise ValueError("SSH host key is not configured for this monitor")

    logger.warning("SSH host key verification disabled; configure host_key or SNOOMP_SSH_KNOWN_HOSTS")
    return None


def _slice_output(value: Any, limit: int) -> str:
    if not value:
        return ""
    raw = value if isinstance(value, bytes) else str(value).encode("utf-8", errors="replace")
    return raw[:limit].decode("utf-8", errors="replace")


async def _read_stream_bounded(stream: Any, limit: int) -> bytes:
    if stream is None:
        return b""
    chunks: list[bytes] = []
    total = 0
    while total < limit:
        chunk = await stream.read(limit - total)
        if not chunk:
            break
        data = chunk if isinstance(chunk, bytes) else chunk.encode("utf-8", errors="replace")
        remaining = limit - total
        if len(data) > remaining:
            data = data[:remaining]
        chunks.append(data)
        total += len(data)
    return b"".join(chunks)


async def _run_bounded(conn: Any, command: str, timeout: int) -> SimpleNamespace:
    # Skip unittest.mock objects because attribute access synthesizes create_process.
    create_proc = None if isinstance(conn, NonCallableMock) else getattr(conn, "create_process", None)
    if not callable(create_proc):
        result = await conn.run(command, timeout=timeout)
        return SimpleNamespace(
            stdout=_slice_output(getattr(result, "stdout", ""), MAX_SSH_OUTPUT_BYTES),
            stderr=_slice_output(getattr(result, "stderr", ""), MAX_SSH_STDERR_BYTES),
            exit_status=getattr(result, "exit_status", None),
        )

    proc_kwargs = {"encoding": None} if isinstance(conn, asyncssh.SSHClientConnection) else {}
    proc_obj = create_proc(command, **proc_kwargs)
    proc = None
    try:
        async def _execute():
            nonlocal proc
            proc = await proc_obj.__aenter__() if hasattr(proc_obj, "__aenter__") else await proc_obj
            stdout_bytes, stderr_bytes = await asyncio.gather(
                _read_stream_bounded(proc.stdout, MAX_SSH_OUTPUT_BYTES),
                _read_stream_bounded(proc.stderr, MAX_SSH_STDERR_BYTES),
            )
            exit_status = getattr(proc, "exit_status", None)
            truncated = len(stdout_bytes) >= MAX_SSH_OUTPUT_BYTES or len(stderr_bytes) >= MAX_SSH_STDERR_BYTES
            # Skip waiting when output hit the cap so a flooding remote process cannot stall cleanup.
            if exit_status is None and not truncated and callable(getattr(proc, "wait", None)):
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1)
                    exit_status = getattr(proc, "exit_status", None)
                except Exception:
                    pass
            return SimpleNamespace(
                stdout=stdout_bytes.decode("utf-8", errors="replace"),
                stderr=stderr_bytes.decode("utf-8", errors="replace"),
                exit_status=exit_status,
            )

        return await asyncio.wait_for(_execute(), timeout=timeout)
    finally:
        target = proc or proc_obj
        if target is not None and callable(getattr(target, "close", None)):
            try:
                target.close()
            except Exception:
                pass
        if proc is not None and callable(getattr(proc, "wait_closed", None)):
            try:
                await asyncio.wait_for(proc.wait_closed(), timeout=1)
            except Exception:
                pass

def parse_proc_stat(output: str) -> tuple[int, int] | None:
    """
    Parses the 'cpu ' line from /proc/stat.
    Line format: cpu  user nice system idle iowait irq softirq steal guest guest_nice
    Returns (total, idle) where:
    - total = sum of user, nice, system, idle, iowait, irq, softirq, steal
    - idle = idle field alone (matches sar/nmon's Idle% column; iowait is NOT folded into idle)
    """
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("cpu "):
            parts = line.split()[1:]
            fields = []
            for p in parts:
                try:
                    fields.append(int(p))
                except ValueError:
                    pass
            if len(fields) >= 4:
                # user(0), nice(1), system(2), idle(3), iowait(4), irq(5), softirq(6), steal(7)
                total = sum(fields[:8])
                idle_val = fields[3]
                return total, idle_val
    return None

def calculate_proc_stat_cpu_percent(
    target_key: str,
    curr_total: int,
    curr_idle: int,
    ttl: int = CPU_SAMPLE_SECONDS,
    redis_conn=None
) -> float | None:
    """
    Calculates stateful delta cpu_percent = 100 * (1 - delta_idle / delta_total) across check polls.
    Caches (timestamp, total, idle) sample in Redis under key 'ssh_cpustat:{target_key}'.
    Falls back to memory cache if Redis is unavailable.
    """
    now = time.time()
    prev_sample = None

    if redis_conn:
        try:
            raw = redis_conn.get(f"ssh_cpustat:{target_key}")
            if raw:
                prev_sample = json.loads(raw if isinstance(raw, str) else raw.decode('utf-8'))
        except Exception as e:
            logger.debug(f"Redis get failed for ssh_cpustat:{target_key}: {e}")
            prev_sample = _memory_cpustat_cache.get(target_key)
    else:
        try:
            redis_url = os.getenv("REDIS_URL")
            if redis_url and redis_url.lower() not in ("none", "false", ""):
                r = redis.Redis.from_url(redis_url, socket_timeout=2)
                raw = r.get(f"ssh_cpustat:{target_key}")
                if raw:
                    prev_sample = json.loads(raw if isinstance(raw, str) else raw.decode('utf-8'))
            else:
                prev_sample = _memory_cpustat_cache.get(target_key)
        except Exception:
            prev_sample = _memory_cpustat_cache.get(target_key)

    curr_sample = {"ts": now, "total": curr_total, "idle": curr_idle}
    if redis_conn:
        try:
            redis_conn.setex(f"ssh_cpustat:{target_key}", ttl, json.dumps(curr_sample))
        except Exception as e:
            logger.debug(f"Redis setex failed for ssh_cpustat:{target_key}: {e}")
            _memory_cpustat_cache[target_key] = curr_sample
    else:
        try:
            redis_url = os.getenv("REDIS_URL")
            if redis_url and redis_url.lower() not in ("none", "false", ""):
                r = redis.Redis.from_url(redis_url, socket_timeout=2)
                r.setex(f"ssh_cpustat:{target_key}", ttl, json.dumps(curr_sample))
            else:
                _memory_cpustat_cache[target_key] = curr_sample
        except Exception:
            _memory_cpustat_cache[target_key] = curr_sample

    if prev_sample:
        prev_ts = prev_sample.get("ts", 0)
        prev_total = prev_sample.get("total", 0)
        prev_idle = prev_sample.get("idle", 0)

        elapsed = now - prev_ts
        delta_total = curr_total - prev_total
        delta_idle = curr_idle - prev_idle

        # Accept delta only within ttl + 60s with non-negative idle change.
        if 1.0 <= elapsed <= (ttl + 60) and delta_total > 0 and delta_idle >= 0:
            cpu_pct = 100.0 * (1.0 - (delta_idle / delta_total))
            return max(0.0, min(100.0, round(cpu_pct, 2)))

    return None

def _can_fill_up(filesystem: str, mount: str) -> bool:
    return not filesystem.startswith(_IMAGE_FILESYSTEMS) and not f"{mount}/".startswith(_SYSTEM_MOUNTS)


def _parse_df_size_to_gb(size_str: str) -> float:
    """Converts df human-readable size string (e.g. '95G', '3.2G', '5.0M', '150K', '0') to float GB."""
    if not size_str or size_str == "-":
        return 0.0
    try:
        num_match = re.findall(r'[\d\.]+', size_str)
        if num_match:
            num_val = float(num_match[0])
            unit = size_str.replace(num_match[0], '').strip().upper()
            if 'T' in unit:
                return round(num_val * 1024, 4)
            elif 'M' in unit:
                return round(num_val / 1024, 4)
            elif 'K' in unit:
                return round(num_val / (1024 * 1024), 6)
            else:
                return round(num_val, 4)
    except Exception:
        pass
    return 0.0

def parse_uptime_str(line: str) -> str:
    # Clean uptime extractor; strips load averages/users and normalizes HH:MM
    if not line or line.lower() == "unknown":
        return "unknown"
    match = re.search(r'\bup\s+(.*?)(?:,\s+\d+\s+user|,\s+load average|$)', line)
    raw = match.group(1).strip() if match else line.strip()
    return re.sub(r'\b(\d{1,2}):(\d{2})\b', r'\1 hours', raw)

def parse_metrics_output(
    output: str, target_id: str | None = None, redis_conn=None, sample_ttl: int = CPU_SAMPLE_SECONDS,
) -> dict:
    """Parses output of LINUX_COMMAND."""
    output = output[:MAX_SSH_OUTPUT_BYTES]
    metrics = {
        "uptime": "unknown",
        "cpu_percent": 0.0,
        "load_1min": 0.0,
        "load_percent": 0.0,
        "mem_percent": None,
        "disk_percent": None,
        "cpu_cores": 1,
        "ram_total_gb": None,
        "disk_total_gb": None,
        "disks": []
    }

    lines = [l.strip() for l in output.splitlines() if l.strip()]
    if not lines:
        return metrics

    # Matches uptime -p ("up ...") or standard uptime output.
    for line in lines:
        if line.startswith("up ") or ("up" in line and ("user" in line or "load average" in line)):
            metrics["uptime"] = parse_uptime_str(line)[:128]
            break

    for line in lines:
        if line.startswith("Mem:"):
            parts = line.split()
            if len(parts) < 3:
                continue
            total = float(parts[1])
            used = float(parts[2])
            
            # Use 'available' if present (Linux kernel 3.14+)
            available = None
            if len(parts) >= 7:
                try:
                    available = float(parts[6])
                except (ValueError, IndexError):
                    pass
                
            if available is not None:
                actual_used = total - available
            else:
                # Fallback for old free output format
                buf_match = re.search(r'-\/\+\s+buffers\/cache:\s+(\d+)', output)
                if buf_match:
                    actual_used = float(buf_match.group(1))
                else:
                    actual_used = used
                    
            metrics["mem_percent"] = max(0.0, min(100.0, round((actual_used / total) * 100, 2)))
            metrics["ram_total_gb"] = round(total / 1024, 1)

    # -P gives POSIX single-line rows.
    parsed_disks = []
    total_disk_gb = 0.0
    fullest = None

    for line in lines:
        parts = line.split()
        if len(parts) >= 6 and parts[4].endswith('%'):
            pct_str = parts[4].rstrip('%')
            mount_point = parts[5]
            filesystem = parts[0]

            if not pct_str.isdigit():
                continue

            used_pct = float(pct_str)
            if _can_fill_up(filesystem, mount_point):
                fullest = max(fullest or 0.0, min(100.0, used_pct))
            if len(parsed_disks) >= MAX_DISKS:
                continue
            size_str = parts[1]
            used_str = parts[2] if len(parts) >= 3 else ""

            size_gb = _parse_df_size_to_gb(size_str)
            if used_str and used_str != "-":
                used_gb = _parse_df_size_to_gb(used_str)
            else:
                used_gb = round(size_gb * (used_pct / 100.0), 4)

            parsed_disks.append({
                "filesystem": filesystem[:128],
                "mount": mount_point[:256],
                "size_gb": round(size_gb, 2) if size_gb >= 0.1 else round(size_gb, 4),
                "used_gb": round(used_gb, 2) if used_gb >= 0.1 else round(used_gb, 4),
                "used_percent": used_pct,
                "use_pct": used_pct
            })

            total_disk_gb += size_gb

    if parsed_disks:
        metrics["disks"] = parsed_disks
        metrics["disk_percent"] = fullest
        metrics["disk_total_gb"] = round(total_disk_gb, 1)

    try:
        metrics["cpu_cores"] = int(lines[-1])
    except (IndexError, ValueError):
        metrics["cpu_cores"] = 1
    if metrics["cpu_cores"] <= 0:
        metrics["cpu_cores"] = 1

    load_1min = 0.0
    loadavg_line = ""
    if len(lines) >= 2:
        if re.match(r'^\d+\.\d+\s+\d+\.\d+\s+\d+\.\d+', lines[-2]):
            loadavg_line = lines[-2]
        elif re.match(r'^\d+\.\d+\s+\d+\.\d+\s+\d+\.\d+', lines[-1]):
            loadavg_line = lines[-1]
    if not loadavg_line:
        for line in lines:
            if re.match(r'^\d+\.\d+\s+\d+\.\d+\s+\d+\.\d+', line):
                loadavg_line = line
                break

    loadavg_match = re.search(r'^(\d+\.\d+)\s+(\d+\.\d+)\s+(\d+\.\d+)', loadavg_line if loadavg_line else output)
    if loadavg_match:
        load_1min = float(loadavg_match.group(1))
    else:
        load_match = re.search(r'load average:\s*(\d+\.\d+)', output)
        if load_match:
            load_1min = float(load_match.group(1))

    load_percent = max(0.0, min(100.0, round((load_1min / metrics["cpu_cores"]) * 100, 2)))
    metrics["load_1min"] = round(load_1min, 2)
    metrics["load_percent"] = load_percent

    stat_sample = parse_proc_stat(output)
    delta_cpu = None
    if stat_sample and target_id:
        curr_total, curr_idle = stat_sample
        delta_cpu = calculate_proc_stat_cpu_percent(target_id, curr_total, curr_idle, ttl=sample_ttl, redis_conn=redis_conn)

    if delta_cpu is not None:
        metrics["cpu_percent"] = delta_cpu
    else:
        # Fallback when no prior /proc/stat sample exists (first poll, reboot, or missing file).
        metrics["cpu_percent"] = load_percent

    return metrics

def parse_windows_metrics_output(output: str) -> dict:
    """Parses output of PowerShell CIM metric query on Windows hosts."""
    output = output[:MAX_SSH_OUTPUT_BYTES]
    metrics = {
        "uptime": "Windows Server Host",
        "cpu_percent": 0.0,
        "mem_percent": None,
        "disk_percent": None,
        "cpu_cores": 1,
        "ram_total_gb": None,
        "disk_total_gb": None,
        "disks": []
    }
    
    parsed_disks = []
    total_disk_gb = 0.0
    fullest = None

    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("CPU_PCT="):
            try:
                metrics["cpu_percent"] = max(0.0, min(100.0, round(float(line.split("=")[1]), 2)))
            except Exception:
                pass
        elif line.startswith("MEM_TOTAL="):
            try:
                metrics["ram_total_gb"] = max(0.0, round(float(line.split("=")[1]), 1))
            except Exception:
                pass
        elif line.startswith("MEM_FREE="):
            try:
                free_mb = float(line.split("=")[1])
                total_mb = (metrics["ram_total_gb"] or 0) * 1024
                if total_mb > 0:
                    metrics["mem_percent"] = max(0.0, min(100.0, round(((total_mb - free_mb) / total_mb) * 100, 2)))
            except Exception:
                pass
        elif line.startswith("DISK="):
            if len(parsed_disks) >= MAX_DISKS:
                continue
            try:
                parts = line.split("=")[1].split("~")
                if len(parts) >= 4:
                    drive = parts[0]
                    label = parts[1] or "Local Disk"
                    size_gb = max(0.0, float(parts[2])) if parts[2] else 0.0
                    used_pct = max(0.0, min(100.0, float(parts[3]))) if parts[3] else 0.0
                    used_gb = round(size_gb * (used_pct / 100.0), 2)

                    parsed_disks.append({
                        "filesystem": label[:128],
                        "mount": drive[:256],
                        "size_gb": size_gb,
                        "used_gb": used_gb,
                        "used_percent": used_pct,
                        "use_pct": used_pct
                    })
                    total_disk_gb += size_gb
                    fullest = max(fullest or 0.0, used_pct)
            except Exception:
                pass

    if parsed_disks:
        metrics["disks"] = parsed_disks
        metrics["disk_percent"] = fullest
        metrics["disk_total_gb"] = round(total_disk_gb, 1)

    return metrics

async def check_ssh(
    host: str,
    username: str,
    timeout: int = 10,
    host_key: Optional[str] = None,
    require_host_key: bool = False,
    **kwargs,
) -> CheckerResult:
    """SSH check that always finishes within a fixed time, however the host misbehaves."""
    timeout = max(1, min(30, int(timeout)))
    total = max(MIN_TOTAL_TIMEOUT, timeout + CONNECT_TIMEOUT)
    start = time.monotonic()
    try:
        return await asyncio.wait_for(
            _check_ssh(
                host,
                username,
                timeout=timeout,
                deadline=start + total,
                host_key=host_key,
                require_host_key=require_host_key,
                **kwargs,
            ),
            timeout=total,
        )
    except asyncio.TimeoutError:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(status="down", response_time_ms=round(elapsed, 2),
                             error=f"SSH check timed out after {total}s")


async def _check_ssh(
    host: str,
    username: str,
    password: str | None = None,
    private_key: str | None = None,
    port: int = 22,
    timeout: int = 10,
    deadline: float = float("inf"),
    target_id: str | None = None,
    redis_conn: Any = None,
    host_key: Optional[str] = None,
    require_host_key: bool = False,
    sample_ttl: int = CPU_SAMPLE_SECONDS,
) -> CheckerResult:
    """Async check using asyncssh supporting both Linux and Windows SSH hosts."""
    start = time.monotonic()
    client_keys = []
    if private_key:
        try:
            key = asyncssh.import_private_key(private_key)
            client_keys.append(key)
        except Exception as ke:
            return CheckerResult(
                status="down",
                response_time_ms=0.0,
                error=f"Invalid SSH private key: {ke}"
            )

    try:
        known_hosts = _resolve_known_hosts(host_key, require_host_key)
    except ValueError as he:
        return CheckerResult(
            status="down",
            response_time_ms=0.0,
            error=str(he),
        )

    # Retry once on transient login/handshake timeouts to prevent false flapping on 60s polls
    # Sign-in keeps its longer limit: busy hosts answer at once but can take seconds to authenticate.
    last_err = None
    for attempt in range(2):
        login_timeout = min(max(15, timeout), deadline - time.monotonic())
        if attempt and login_timeout < 2:
            break
        connected = False
        try:
            t_conn_start = time.monotonic()
            async with asyncssh.connect(
                host,
                port=port,
                username=username,
                password=password,
                client_keys=client_keys,
                known_hosts=known_hosts,
                config=None,
                agent_path=None,
                connect_timeout=min(CONNECT_TIMEOUT, timeout),
                login_timeout=login_timeout
            ) as conn:
                connected = True
                t_conn_end = time.monotonic()
                connect_ms = round((t_conn_end - t_conn_start) * 1000, 1)

                t_exec_start = time.monotonic()
                result = await _run_bounded(conn, LINUX_COMMAND, timeout=timeout)
                t_exec_end = time.monotonic()
                exec_ms = round((t_exec_end - t_exec_start) * 1000, 1)
                elapsed = (t_exec_end - start) * 1000

                timing = {
                    "connect_ms": connect_ms,
                    "exec_ms": exec_ms,
                    "total_ms": round(elapsed, 1),
                    "bottleneck": "SSH Handshake & Auth" if connect_ms >= exec_ms else "Remote Process Execution"
                }

                if result.exit_status == 0:
                    metrics = parse_metrics_output(
                        result.stdout, target_id=target_id or host, redis_conn=redis_conn, sample_ttl=sample_ttl)
                    metrics["timing"] = timing
                    status, err = evaluate_resource_status(metrics["cpu_percent"], metrics["mem_percent"], metrics["disk_percent"])
                    return CheckerResult(
                        status=status,
                        response_time_ms=round(connect_ms, 2) if connect_ms > 0 else round(elapsed, 2),
                        error=err,
                        details=metrics
                    )
                else:
                    t_win_start = time.monotonic()
                    win_result = await _run_bounded(conn, WINDOWS_COMMAND, timeout=timeout)
                    t_win_end = time.monotonic()
                    win_exec_ms = round((t_win_end - t_win_start) * 1000, 1)
                    elapsed = (t_win_end - start) * 1000
                    timing = {
                        "connect_ms": connect_ms,
                        "exec_ms": win_exec_ms,
                        "total_ms": round(elapsed, 1),
                        "bottleneck": "SSH Handshake & Auth" if connect_ms >= win_exec_ms else "PowerShell CIM Query"
                    }
                    if win_result.exit_status == 0:
                        metrics = parse_windows_metrics_output(win_result.stdout)
                        metrics["timing"] = timing
                        status, err = evaluate_resource_status(metrics["cpu_percent"], metrics["mem_percent"], metrics["disk_percent"])
                        return CheckerResult(
                            status=status,
                            response_time_ms=round(connect_ms, 2) if connect_ms > 0 else round(elapsed, 2),
                            error=err,
                            details=metrics
                        )
                    
                    return CheckerResult(
                        status="down",
                        response_time_ms=round(elapsed, 2),
                        error=f"SSH check failed (Linux exit code {result.exit_status}, Windows exit code {win_result.exit_status})",
                        details={"exit_status": result.exit_status, "stderr": result.stderr[:200], "timing": timing}
                    )
        except asyncssh.HostKeyNotVerifiable as e:
            elapsed = (time.monotonic() - start) * 1000
            return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error=f"SSH Host Key Verification Failed: {e}")
        except asyncssh.PermissionDenied as e:
            elapsed = (time.monotonic() - start) * 1000
            return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error=f"SSH Auth Failed: {e}")
        except asyncio.TimeoutError:
            # asyncio and asyncssh leave the message empty.
            elapsed = (time.monotonic() - start) * 1000
            if connected:
                return CheckerResult(status="down", response_time_ms=round(elapsed, 2),
                                     error=f"SSH command timed out after {timeout}s")
            last_err = f"SSH connection to {host}:{port} timed out"
        except Exception as e:
            last_err = e
            if attempt == 0 and ("timeout" in str(e).lower() or "connection" in str(e).lower()):
                continue
            elapsed = (time.monotonic() - start) * 1000
            return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error=str(e))

    elapsed = (time.monotonic() - start) * 1000
    return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error=str(last_err))
