import time
import redis
from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int, sanitize_db_error, validate_redis_conn_str


def check_redis(connection_string: str, timeout: int = 3) -> CheckerResult:
    """Verifies connection to Redis and retrieves performance metrics."""
    start = time.monotonic()
    r = None
    timeout = clamp_int(timeout, 3, 1, 4)
    try:
        conn_str = validate_redis_conn_str(connection_string)
        r = redis.Redis.from_url(conn_str, socket_timeout=timeout, socket_connect_timeout=timeout)
        r.ping()
        elapsed = (time.monotonic() - start) * 1000
        
        info = r.info()
        
        total_keys = 0
        for key in info.keys():
            if key.startswith("db") and isinstance(info[key], dict):
                total_keys += info[key].get("keys", 0)
                
        connected_clients = info.get("connected_clients", 0)
        ops_per_sec = info.get("instantaneous_ops_per_sec", 0)
        used_mem_bytes = info.get("used_memory", 0)
        used_mem_mb = round(used_mem_bytes / (1024 * 1024), 2)
        
        details = {
            "version": info.get("redis_version", "Unknown"),
            "uptime_seconds": info.get("uptime_in_seconds", 0),
            "ops_per_sec": ops_per_sec,
            "connections_current": connected_clients,
            "mem_resident_mb": used_mem_mb,
            "total_keys": total_keys,
            "mem_fragmentation_ratio": info.get("mem_fragmentation_ratio", 0.0),
            # Legacy generic metric mapping for history storage.
            "cpu_percent": 0.0,
            "mem_percent": float(max(0, connected_clients)),
            "disk_percent": float(max(0.0, min(100.0, ops_per_sec / 10.0)))
        }
        
        return CheckerResult(
            status="up",
            response_time_ms=round(elapsed, 2),
            details=details
        )
    except redis.exceptions.NoPermissionError:
        # Redis answered and accepted the sign-in, so it is not down.
        return CheckerResult(
            status="warning",
            response_time_ms=round((time.monotonic() - start) * 1000, 2),
            error="Redis answers, but this account may not read the statistics. It needs the commands PING and INFO."
        )
    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(
            status="down",
            response_time_ms=round(elapsed, 2),
            error=f"Redis Connection Failed: {sanitize_db_error(str(e), connection_string)}"
        )
    finally:
        if r is not None:
            try:
                r.close()
            except Exception:
                pass
