import time
from pymongo import MongoClient
from pymongo.errors import OperationFailure
from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int, sanitize_db_error, validate_mongodb_conn_str


#: The server refuses a command because the account does not have the right to it.
_UNAUTHORIZED = 13


def check_mongodb(connection_string: str, timeout: int = 3) -> CheckerResult:
    """Verifies connection to MongoDB and retrieves key server status metrics."""
    start = time.monotonic()
    client = None
    timeout = clamp_int(timeout, 3, 1, 4)
    limit_ms = int(timeout * 1000)
    try:
        conn_str = validate_mongodb_conn_str(connection_string)
        client = MongoClient(
            conn_str,
            serverSelectionTimeoutMS=limit_ms,
            connectTimeoutMS=limit_ms,
            socketTimeoutMS=limit_ms,
        )
        # ismaster is cheap and checks connectivity.
        status_info = client.admin.command("ismaster")
        elapsed = (time.monotonic() - start) * 1000
        
        server_status = client.admin.command("serverStatus")
        
        opcounters = server_status.get("opcounters", {})
        total_ops = (
            opcounters.get("insert", 0) +
            opcounters.get("query", 0) +
            opcounters.get("update", 0) +
            opcounters.get("delete", 0) +
            opcounters.get("getmore", 0) +
            opcounters.get("command", 0)
        )
        
        connections = server_status.get("connections", {})
        mem = server_status.get("mem", {})
        
        details = {
            "version": server_status.get("version", "Unknown"),
            "uptime_seconds": server_status.get("uptime", 0),
            "ops_total": total_ops,
            "ops_insert": opcounters.get("insert", 0),
            "ops_query": opcounters.get("query", 0),
            "ops_update": opcounters.get("update", 0),
            "ops_delete": opcounters.get("delete", 0),
            "connections_current": connections.get("current", 0),
            "connections_available": connections.get("available", 0),
            "mem_resident_mb": mem.get("resident", 0),
            "mem_virtual_mb": mem.get("virtual", 0),
            # Legacy generic metric mapping for history storage.
            "cpu_percent": 0.0,
            "mem_percent": float(max(0, connections.get("current", 0))),
            "disk_percent": float(max(0.0, min(100.0, (total_ops % 1000) / 10.0)))
        }
        
        return CheckerResult(
            status="up",
            response_time_ms=round(elapsed, 2),
            details=details
        )
    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        if isinstance(e, OperationFailure) and e.code == _UNAUTHORIZED:
            # MongoDB answered, so it is not down.
            return CheckerResult(
                status="warning",
                response_time_ms=round(elapsed, 2),
                error="MongoDB answers, but this account may not read the statistics. It needs the role clusterMonitor."
            )
        return CheckerResult(
            status="down",
            response_time_ms=round(elapsed, 2),
            error=f"MongoDB Connection Failed: {sanitize_db_error(str(e), connection_string)}"
        )
    finally:
        if client is not None:
            client.close()
