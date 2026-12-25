import time
from pymongo import MongoClient
from app.checkers.base import CheckerResult

def check_mongodb(connection_string: str, timeout: int = 3) -> CheckerResult:
    """Verifies connection to MongoDB and retrieves key server status metrics."""
    start = time.monotonic()
    client = None
    limit_ms = int(timeout * 1000)
    try:
        client = MongoClient(
            connection_string,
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
        return CheckerResult(
            status="down",
            response_time_ms=round(elapsed, 2),
            error=f"MongoDB Connection Failed: {str(e)}"
        )
    finally:
        if client is not None:
            client.close()
