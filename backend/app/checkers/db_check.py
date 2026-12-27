import time
import re
import psycopg2
from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int, sanitize_db_error, validate_postgres_conn_str

_MAX_QUERY_LEN = 500
_SQL_COMMENTS = re.compile(r"--|/\*|\*/")
_SELECT_START = re.compile(r"^SELECT\b", re.IGNORECASE)
_DANGEROUS_SQL = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|EXECUTE|CALL|"
    r"INTO|WITH|DO|LOCK|"
    r"pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|"
    r"pg_read_file|pg_read_binary_file|pg_ls_dir|pg_stat_file|"
    r"lo_import|lo_export|lo_get|lo_put|set_config|"
    r"dblink|dblink_exec|query_to_xml|pg_sleep|pg_advisory_lock"
    r")\b|\bFOR\s+(?:NO\s+KEY\s+)?UPDATE\b|\bFOR\s+(?:KEY\s+)?SHARE\b",
    re.IGNORECASE,
)


def _validate_query(query: str) -> str:
    if not isinstance(query, str) or "\x00" in query:
        raise ValueError("Verification query must be a SELECT statement")
    q = query.strip()
    if not q or len(q) > _MAX_QUERY_LEN:
        raise ValueError("Verification query exceeds allowed length")
    if _SQL_COMMENTS.search(q):
        raise ValueError("SQL comments are not allowed in verification query")
    if q.endswith(";"):
        q = q[:-1].strip()
    if ";" in q:
        raise ValueError("Multi-statement queries are not allowed")
    if not _SELECT_START.match(q):
        raise ValueError("Verification query must be a SELECT statement")
    if _DANGEROUS_SQL.search(q):
        raise ValueError("Query contains a disallowed SQL keyword or function")
    return q

# Budget for all server-wide stats combined; a missing stat does not mark the DB down.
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
    start = time.monotonic()
    conn = None
    timeout = clamp_int(timeout, 3, 1, 4)
    try:
        conn_str = validate_postgres_conn_str(connection_string)
        query = _validate_query(query)

        conn = psycopg2.connect(conn_str, connect_timeout=timeout, **_KEEPALIVE)
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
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
                "query_ok": res is not None,
                "connections_current": conn_count,
                "mem_resident_mb": total_db_size,
                "db_count": db_count,
                "cache_hit_ratio": hit_ratio,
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
            error=f"Database Connection Failed: {sanitize_db_error(str(e), connection_string)}"
        )
    finally:
        if conn is not None:
            conn.close()
