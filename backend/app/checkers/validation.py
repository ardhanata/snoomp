import math
import re
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

_URL_USERINFO = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/]+@")
_KV_PASSWORD = re.compile(
    r"""(\b(?:password|pwd)\s*=\s*)(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|[^\s;,]+)""",
    re.IGNORECASE,
)
_LIBPQ_KV = re.compile(
    r"""\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(?:'((?:\\.|[^'\\])*)'|([^\s]+))"""
)
_LIBPQ_UNESCAPE = re.compile(r"\\(.)")

_PG_FORBIDDEN_PARAMS = frozenset({
    "sslkey", "sslcert", "sslrootcert", "sslcrl", "sslcrldir",
    "passfile", "service", "servicefile", "options",
    "connect_timeout", "target_session_attrs",
})
_REDIS_FORBIDDEN_PARAMS = frozenset({
    "ssl_keyfile", "ssl_certfile", "ssl_ca_certs", "ssl_ca_path",
    "socket_timeout", "socket_connect_timeout", "unix_socket_path",
})
_MONGO_FORBIDDEN_PARAMS = frozenset({
    "tlscafile", "tlscertificatekeyfile", "tlscrlfile",
    "ssl_ca_certs", "ssl_certfile", "ssl_keyfile",
    "timeoutms", "serverselectiontimeoutms", "connecttimeoutms", "sockettimeoutms",
})
_MONGO_FORBIDDEN_AUTH = frozenset({"MONGODB-OIDC", "MONGODB-AWS", "GSSAPI"})

_MAX_ERROR_LEN = 400


def clamp_int(val: Any, default: int, low: int, high: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        if isinstance(val, float) and not math.isfinite(val):
            return default
        num = int(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, num))


def clamp_float(val: Any, default: float, low: float, high: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return max(low, min(high, num))


def sanitize_db_error(msg: str, connection_string: str = "") -> str:
    text = str(msg) if msg is not None else ""
    if connection_string:
        text = text.replace(connection_string, "[redacted]")
        stripped = connection_string.strip()
        if stripped and stripped != connection_string:
            text = text.replace(stripped, "[redacted]")
    text = _URL_USERINFO.sub(r"\1***@", text)
    text = _KV_PASSWORD.sub(r"\1***", text)
    return text[:_MAX_ERROR_LEN]


def _has_control_chars(value: str) -> bool:
    return "\x00" in value or "\r" in value or "\n" in value


def _is_unix_socket_host(value: str) -> bool:
    for part in value.split(","):
        if unquote(part.strip()).startswith("/"):
            return True
    return False


def validate_postgres_conn_str(conn_str: str) -> str:
    if not isinstance(conn_str, str):
        raise ValueError("Invalid PostgreSQL connection string")
    if _has_control_chars(conn_str):
        raise ValueError("Invalid PostgreSQL connection string")
    s = conn_str.strip()
    if not s:
        raise ValueError("Invalid PostgreSQL connection string")

    if "://" in s:
        parsed = urlsplit(s)
        if parsed.scheme.lower() not in ("postgresql", "postgres"):
            raise ValueError("Invalid PostgreSQL connection string")
        host = parsed.hostname
        if not host:
            raise ValueError("Invalid PostgreSQL connection string")
        decoded_host = unquote(host)
        if decoded_host.startswith("/") or "/" in decoded_host:
            raise ValueError("Invalid PostgreSQL connection string")
        for key, value in parse_qsl(parsed.query, keep_blank_values=True):
            k = key.lower()
            if k in _PG_FORBIDDEN_PARAMS:
                raise ValueError("Invalid PostgreSQL connection string")
            if k == "host" and _is_unix_socket_host(value):
                raise ValueError("Invalid PostgreSQL connection string")
        return s

    pos = 0
    matched_any = False
    while pos < len(s):
        if s[pos:].isspace():
            break
        match = _LIBPQ_KV.match(s, pos)
        if not match:
            raise ValueError("Invalid PostgreSQL connection string")
        matched_any = True
        pos = match.end()
        key = match.group(1).lower()
        raw_val = match.group(2)
        value = _LIBPQ_UNESCAPE.sub(r"\1", raw_val) if raw_val is not None else match.group(3)
        if key in _PG_FORBIDDEN_PARAMS:
            raise ValueError("Invalid PostgreSQL connection string")
        if key == "host" and _is_unix_socket_host(value):
            raise ValueError("Invalid PostgreSQL connection string")
        # libpq re-parses URI-valued dbname strings, which would bypass URI checks.
        if key == "dbname" and "://" in value:
            raise ValueError("Invalid PostgreSQL connection string")

    if not matched_any:
        raise ValueError("Invalid PostgreSQL connection string")
    return s


def validate_redis_conn_str(conn_str: str) -> str:
    if not isinstance(conn_str, str):
        raise ValueError("Invalid Redis connection string")
    if _has_control_chars(conn_str):
        raise ValueError("Invalid Redis connection string")
    s = conn_str.strip()
    if not s:
        raise ValueError("Invalid Redis connection string")

    parsed = urlsplit(s)
    if parsed.scheme.lower() not in ("redis", "rediss"):
        raise ValueError("Invalid Redis connection string")
    host = parsed.hostname
    if not host or "/" in unquote(host):
        raise ValueError("Invalid Redis connection string")
    for key, _ in parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() in _REDIS_FORBIDDEN_PARAMS:
            raise ValueError("Invalid Redis connection string")
    return s


def validate_mongodb_conn_str(conn_str: str) -> str:
    if not isinstance(conn_str, str):
        raise ValueError("Invalid MongoDB connection string")
    if _has_control_chars(conn_str):
        raise ValueError("Invalid MongoDB connection string")
    s = conn_str.strip()
    if not s:
        raise ValueError("Invalid MongoDB connection string")

    parsed = urlsplit(s)
    if parsed.scheme.lower() not in ("mongodb", "mongodb+srv"):
        raise ValueError("Invalid MongoDB connection string")
    netloc = parsed.netloc
    host_part = netloc.rsplit("@", 1)[-1] if "@" in netloc else netloc
    if not host_part or "/" in unquote(host_part):
        raise ValueError("Invalid MongoDB connection string")
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        k = key.lower()
        if k in _MONGO_FORBIDDEN_PARAMS or k == "authmechanismproperties":
            raise ValueError("Invalid MongoDB connection string")
        if k == "authmechanism" and value.strip().upper() in _MONGO_FORBIDDEN_AUTH:
            raise ValueError("Invalid MongoDB connection string")
    return s
