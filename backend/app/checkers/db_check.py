import time
import re
import psycopg2
from app.checkers.base import CheckerResult

# F4: Allowlist — only single, read-only SELECT statements
_DANGEROUS_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|EXECUTE|CALL)\b",
    re.IGNORECASE,
)

def _validate_query(query: str) -> str:
    """Reject anything that isn't a single read-only SELECT."""
    q = query.strip().rstrip(";").strip()
    if not q.upper().startswith("SELECT"):
        raise ValueError(f"Verification query must be a SELECT statement, got: {q[:40]}")
    if ";" in q:
        raise ValueError("Multi-statement queries are not allowed")
    if _DANGEROUS_SQL.search(q):
        raise ValueError("Query contains a disallowed SQL keyword")
    return q

# Seconds for all the server-wide statistics together. Sizing a large server is slower than
# the check itself, and a missing statistic does not mean the database is down.
STATS_BUDGET = 8

# Notice a server that vanished after connecting; statement_timeout only runs on its side.
_KEEPALIVE = {"keepalives": 1, "keepalives_idle": 5, "keepalives_interval": 2, "keepalives_count": 3}


def _limit_statements(cursor, seconds: float) -> None:
    # SET LOCAL rather than a connection option, which PgBouncer refuses.
    cursor.execute("SET LOCAL statement_timeout = %s", (max(1, int(seconds * 1000)),))


def _stat(conn, sql: str, deadline: float):
    """One statistic, or None when it fails or the budget is spent."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        with conn.cursor() as cursor:
            _limit_statements(cursor, remaining)
            cursor.execute(sql)
            return cursor.fetchone()[0]
    except Exception:
        # A failed statement aborts the transaction and would fail the next ones too.
        conn.rollback()
        return None


def check_postgres(connection_string: str, query: str = "SELECT 1", timeout: int = 3) -> CheckerResult:
    """Verifies connection to a PostgreSQL database and runs a verification query."""
    start = time.monotonic()
    conn = None
    try:
        query = _validate_query(query)

        # Establish connection with timeout
        # psycopg2 takes connect_timeout in seconds as part of connection string or parameter
        # Let's clean/append connect_timeout to the connection string
        conn_str = connection_string
        if "connect_timeout" not in conn_str:
            separator = " " if " " in conn_str else "&" if "?" in conn_str else "?"
            # Standard DSN string uses spaces, URI uses query params
            if conn_str.startswith("postgresql://") or conn_str.startswith("postgres://"):
                if "?" in conn_str:
                    conn_str += f"&connect_timeout={timeout}"
                else:
                    conn_str += f"?connect_timeout={timeout}"
            else:
                conn_str += f" connect_timeout={timeout}"
                
        conn = psycopg2.connect(conn_str, **_KEEPALIVE)
        with conn.cursor() as cursor:
            _limit_statements(cursor, timeout)
            cursor.execute(query)
            res = cursor.fetchone()
        query_elapsed = (time.monotonic() - start) * 1000

        # Server-wide figures, not only the connected database
        deadline = time.monotonic() + STATS_BUDGET
        conn_count = max(0, int(_stat(conn, "SELECT count(*) FROM pg_stat_activity WHERE state IS NOT NULL", deadline) or 0))
        db_count = _stat(conn, "SELECT count(*) FROM pg_database WHERE datistemplate = false", deadline) or 0
        hit_ratio = _stat(conn, """
            SELECT (sum(heap_blks_hit) * 100.0) / nullif(sum(heap_blks_hit) + sum(heap_blks_read), 0)
            FROM pg_statio_user_tables
        """, deadline)
        hit_ratio = max(0.0, min(100.0, round(float(hit_ratio), 2))) if hit_ratio is not None else 100.0
        # Last, because it is the slow one
        size_mb = _stat(conn, """
            SELECT sum(pg_database_size(datname)) / (1024.0 * 1024.0)
            FROM pg_database
            WHERE datistemplate = false
        """, deadline)
        total_db_size = max(0.0, float(round(size_mb, 2))) if size_mb is not None else 0.0

        return CheckerResult(
            status="up",
            response_time_ms=round(query_elapsed, 2),
            details={
                "query_result": str(res[0]) if res else "None",
                "connections_current": conn_count,
                "mem_resident_mb": total_db_size,
                "db_count": db_count,
                "cache_hit_ratio": hit_ratio,
                # Map metrics to standard percents for history saving
                "cpu_percent": 0.0,
                "mem_percent": float(conn_count),
                "disk_percent": float(hit_ratio)
            }
        )
    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(
            status="down",
            response_time_ms=round(elapsed, 2),
            error=f"Database Connection Failed: {str(e)}"
        )
    finally:
        if conn is not None:
            conn.close()
