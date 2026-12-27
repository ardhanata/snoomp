import subprocess
import time
import re
from icmplib import ping, SocketPermissionError
from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int

_HOST_PATTERN = re.compile(r"^[a-zA-Z0-9._:-]+$")


def _is_valid_host(host: str) -> bool:
    return isinstance(host, str) and bool(host) and len(host) <= 253 and not host.startswith("-") and bool(_HOST_PATTERN.fullmatch(host))


def _ping_subprocess(host: str, count: int = 3, timeout_sec: int = 2) -> CheckerResult:
    """Fallback ping using system ping command."""
    count = clamp_int(count, 3, 1, 5)
    timeout_sec = clamp_int(timeout_sec, 2, 1, 5)
    if not _is_valid_host(host):
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid host")

    start = time.monotonic()

    # '--' stops iputils-ping from treating a host as a flag.
    cmd = ["ping", "-c", str(count), "-W", str(timeout_sec), "--", host]

    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout_sec * count + 1)
        elapsed = (time.monotonic() - start) * 1000
        
        if res.returncode == 0:
            avg_rtt = elapsed / count if count > 0 else 0.0
            match = re.search(r'(?:Average = |/)([\d\.]+)(?:ms)?', res.stdout)
            if match:
                avg_rtt = float(match.group(1))
                    
            return CheckerResult(
                status="up",
                response_time_ms=round(elapsed, 2),
                details={"avg_rtt": round(avg_rtt, 2), "method": "subprocess"}
            )
        else:
            return CheckerResult(
                status="down",
                response_time_ms=round(elapsed, 2),
                error=res.stderr or f"Ping command exited with code {res.returncode}",
                details={"output": res.stdout[:100]}
            )
    except subprocess.TimeoutExpired:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error="Subprocess timeout expired")
    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error=str(e))

def check_icmp(host: str, count: int = 3, timeout: int = 2) -> CheckerResult:
    """Sends ICMP echo requests using icmplib, falling back to subprocess if permissions fail."""
    count = clamp_int(count, 3, 1, 5)
    timeout = clamp_int(timeout, 2, 1, 5)
    if not _is_valid_host(host):
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid host")
    try:
        # privileged=False uses UDP sockets (available on most modern OS)
        result = ping(host, count=count, timeout=timeout, privileged=False)
        if result.is_alive:
            return CheckerResult(
                status="up",
                response_time_ms=round(result.avg_rtt, 2),
                details={"packet_loss": result.packet_loss, "method": "icmplib"}
            )
        return CheckerResult(
            status="down",
            response_time_ms=0.0,
            error="Host unreachable",
            details={"packet_loss": result.packet_loss, "method": "icmplib"}
        )
    except SocketPermissionError:
        # Subprocess ping inherits system user permissions.
        return _ping_subprocess(host, count, timeout)
    except Exception:
        return _ping_subprocess(host, count, timeout)
