import socket
import time
from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int


def check_tcp(host: str, port: int, timeout: int = 5) -> CheckerResult:
    """Checks if a TCP port is open and returns the connection latency."""
    timeout = clamp_int(timeout, 5, 1, 15)
    if isinstance(port, bool):
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid port", details={"port": port})
    try:
        port_num = int(port)
    except (TypeError, ValueError):
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid port", details={"port": port})
    if not 1 <= port_num <= 65535:
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid port", details={"port": port_num})

    start = time.monotonic()
    try:
        with socket.create_connection((host, port_num), timeout=timeout):
            elapsed = (time.monotonic() - start) * 1000
            return CheckerResult(
                status="up",
                response_time_ms=round(elapsed, 2),
                details={"port": port_num}
            )
    except socket.timeout:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(
            status="down",
            response_time_ms=round(elapsed, 2),
            error=f"Connection timeout after {timeout} seconds",
            details={"port": port_num}
        )
    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(
            status="down",
            response_time_ms=round(elapsed, 2),
            error=str(e),
            details={"port": port_num}
        )
