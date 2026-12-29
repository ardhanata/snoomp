import asyncio
import datetime
import functools
import re
import socket
import ssl
import time
import urllib.request
from typing import Any, Dict, List, Optional

import httpcore
import httpx
from cryptography import x509
from cryptography.x509.oid import NameOID

from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int

DEGRADED_THRESHOLD_MS = 5000
MAX_REDIRECTS = 10
MAX_BODY_BYTES = 1 * 1024 * 1024
_ALLOWED_SCHEMES = ("http", "https")
_ALLOWED_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_URL_IN_TEXT = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)(?:[^\s/]+@)?([^\s/?#'\"),]+)([^\s'\"),]*)")
_BEARER_TOKEN = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_QUERY_TOKEN = re.compile(r"\b(token|access_token|api_key|apikey|key|secret|password|auth)=[^\s&'\"),]+", re.IGNORECASE)


@functools.lru_cache(maxsize=2)
def _ssl_context(verify: bool) -> ssl.SSLContext:
    """Cached: reading the certificate authorities takes some 20 ms."""
    return httpx.create_ssl_context(verify=verify)


class _Steps:
    """Time in ms that the request spent on each step, over all redirects."""

    def __init__(self) -> None:
        self.dns = self.tcp = self.tls = 0.0


class _Timed:
    """Counts the time of a block that fails too."""

    def __init__(self, steps: _Steps, step: str) -> None:
        self.steps, self.step = steps, step

    def __enter__(self) -> None:
        self.start = time.monotonic()

    def __exit__(self, *_exc) -> None:
        setattr(self.steps, self.step, getattr(self.steps, self.step) + (time.monotonic() - self.start) * 1000)


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, stream: httpcore.AsyncNetworkStream, steps: _Steps) -> None:
        self._stream, self._steps = stream, steps

    async def read(self, max_bytes: int, timeout: Optional[float] = None) -> bytes:
        return await self._stream.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: Optional[float] = None) -> None:
        await self._stream.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._stream.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None) -> httpcore.AsyncNetworkStream:
        with _Timed(self._steps, "tls"):
            stream = await self._stream.start_tls(ssl_context, server_hostname, timeout)
        return _Stream(stream, self._steps)

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _Backend(httpcore.AsyncNetworkBackend):
    """Resolves names itself, to measure the lookup apart from the connection."""

    def __init__(self, steps: _Steps) -> None:
        self._steps, self._network = steps, httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        with _Timed(self._steps, "dns"):
            try:
                found = await asyncio.wait_for(
                    asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout)
            except asyncio.TimeoutError:
                raise httpcore.ConnectTimeout(f"The name {host} was not resolved in time") from None
            except OSError as exc:
                raise httpcore.ConnectError(str(exc)) from exc
        with _Timed(self._steps, "tcp"):
            addresses = list(dict.fromkeys(item[4][0] for item in found))
            for address in addresses:
                try:
                    stream = await self._network.connect_tcp(address, port, timeout, local_address, socket_options)
                    return _Stream(stream, self._steps)
                except (httpcore.ConnectError, httpcore.ConnectTimeout):
                    if address == addresses[-1]:
                        raise
        raise httpcore.ConnectError(f"The name {host} has no address")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._network.connect_unix_socket(path, timeout, socket_options)

    async def sleep(self, seconds: float) -> None:
        await self._network.sleep(seconds)


def _client(verify: bool, timeout: float, steps: _Steps) -> httpx.AsyncClient:
    context = _ssl_context(verify)
    if urllib.request.getproxies():
        # Through a proxy all of the time counts as "Server".
        return httpx.AsyncClient(verify=context, timeout=timeout, follow_redirects=False)
    transport = httpx.AsyncHTTPTransport(verify=context)
    transport._pool = httpcore.AsyncConnectionPool(ssl_context=context, network_backend=_Backend(steps))
    return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False)


def _name(name: x509.Name) -> str:
    for oid in (NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME):
        found = name.get_attributes_for_oid(oid)
        if found:
            return str(found[0].value)
    return name.rfc4514_string()


def read_certificate(response: httpx.Response) -> Optional[Dict[str, str]]:
    """None if the connection was not encrypted."""
    stream = response.extensions.get("network_stream")
    connection = stream.get_extra_info("ssl_object") if stream else None
    content = connection.getpeercert(binary_form=True) if connection else None
    if not content:
        return None
    cert = x509.load_der_x509_certificate(content)
    return {
        "subject": _name(cert.subject), "issuer": _name(cert.issuer),
        "issued_at": cert.not_valid_before_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at": cert.not_valid_after_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def days_until(moment: str) -> int:
    end = datetime.datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ")
    return max(0, (end - datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)).days)


def _timing(steps: _Steps, answered_ms: float, total_ms: float) -> Dict[str, Any]:
    """The steps add up to the response time."""
    phases = {
        "DNS Lookup": steps.dns, "TCP Connect": steps.tcp, "TLS Handshake": steps.tls,
        "Server": max(0.0, answered_ms - steps.dns - steps.tcp - steps.tls), "Download": max(0.0, total_ms - answered_ms),
    }
    slowest = max(phases, key=phases.get)
    dns, tcp, tls, ttfb, transfer = (round(v, 1) for v in phases.values())
    return {
        "dns_ms": dns, "tcp_ms": tcp, "tls_ms": tls, "ttfb_ms": ttfb, "transfer_ms": transfer, "total_ms": round(total_ms, 1),
        "bottleneck": slowest, "bottleneck_pct": round(phases[slowest] / total_ms * 100, 1) if total_ms else 0.0,
    }


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    scheme = url.scheme.lower()
    default_port = 443 if scheme == "https" else 80
    return (scheme, (url.host or "").lower(), url.port or default_port)


def _format_origin(url: httpx.URL) -> str:
    host = url.host or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_part = f":{url.port}" if url.port else ""
    return f"{url.scheme}://{host}{port_part}"


def _scrub_error(msg: str) -> str:
    text = _URL_IN_TEXT.sub(lambda m: f"{m.group(1)}{m.group(2)}", msg)
    text = _BEARER_TOKEN.sub(r"\1 ***", text)
    text = _QUERY_TOKEN.sub(r"\1=***", text)
    return text[:400]


async def check_http(
    host: str,
    path: str = "/",
    port: int | None = None,
    timeout: int = 10,
    scheme: str = "http",
    method: str = "GET",
    headers: Dict[str, str] | None = None,
    body: str | None = None,
    accepted_status_codes: List[int] | None = None,
    ignore_tls: bool = False
) -> CheckerResult:
    scheme_l = scheme.lower() if isinstance(scheme, str) else ""
    if scheme_l not in _ALLOWED_SCHEMES:
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid URL scheme")
    method_u = method.upper() if isinstance(method, str) else ""
    if method_u not in _ALLOWED_METHODS:
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid HTTP method")
    if not isinstance(host, str) or not host or any(c in host for c in "@/?#\r\n\x00") or any(c.isspace() for c in host):
        return CheckerResult(status="down", response_time_ms=0.0, error="Invalid host")
    if port is not None:
        if isinstance(port, bool):
            return CheckerResult(status="down", response_time_ms=0.0, error="Invalid port")
        try:
            port_num = int(port)
        except (TypeError, ValueError):
            return CheckerResult(status="down", response_time_ms=0.0, error="Invalid port")
        if not 1 <= port_num <= 65535:
            return CheckerResult(status="down", response_time_ms=0.0, error="Invalid port")
        port_str = f":{port_num}"
    else:
        port_str = ""

    timeout = clamp_int(timeout, 10, 1, 30)
    clean_path = path if path.startswith("/") else f"/{path}"
    safe_path = clean_path.split("?", 1)[0].split("#", 1)[0]
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # an IPv6 address
    url = f"{scheme_l}://{host}{port_str}{clean_path}"
    accepted_status_codes = accepted_status_codes or [200, 201, 202, 301, 302]

    details: Dict[str, Any] = {"url": f"{scheme_l}://{host}{port_str}{safe_path}"}
    steps = _Steps()
    client = _client(not ignore_tls, timeout, steps)
    answered: Optional[float] = None
    start = time.monotonic()

    def elapsed() -> float:
        return (time.monotonic() - start) * 1000

    def failed(error: str) -> CheckerResult:
        total = elapsed()
        details["timing"] = _timing(steps, answered or total, total)
        return CheckerResult(status="down", response_time_ms=round(total, 2), error=error, details=details)

    async def _run():
        nonlocal answered
        initial_origin = _origin(httpx.URL(url))
        cur_url = url
        cur_method = method_u
        cur_headers = dict(headers or {})
        cur_body: Optional[bytes] = body.encode("utf-8") if body else None
        redirected = False

        async with client:
            for hop in range(MAX_REDIRECTS + 1):
                request = client.build_request(cur_method, cur_url, headers=cur_headers, content=cur_body)
                response = await client.send(request, stream=True)
                answered = elapsed()
                certificate = read_certificate(response)

                if response.status_code in _REDIRECT_STATUSES and "location" in response.headers:
                    if hop >= MAX_REDIRECTS:
                        await response.aclose()
                        return None, None, 0.0, False, f"Too many redirects (>{MAX_REDIRECTS})"
                    next_url = response.url.join(response.headers["location"])
                    await response.aclose()
                    if next_url.scheme.lower() not in _ALLOWED_SCHEMES or not next_url.host:
                        return None, None, 0.0, False, "Redirect to unsupported URL scheme"
                    # Strip caller headers and body on any cross-origin redirect to prevent credential leaks.
                    if _origin(next_url) != initial_origin:
                        cur_headers = {}
                        cur_body = None
                    if response.status_code == 303 and cur_method not in ("GET", "HEAD"):
                        cur_method = "GET"
                        cur_body = None
                    elif response.status_code in (301, 302) and cur_method == "POST":
                        cur_method = "GET"
                        cur_body = None
                    cur_url = str(next_url)
                    redirected = True
                    continue

                try:
                    if not response.is_stream_consumed:
                        read_bytes = 0
                        async for chunk in response.aiter_raw(chunk_size=16384):
                            read_bytes += len(chunk)
                            if read_bytes >= MAX_BODY_BYTES:
                                break
                    total = elapsed()
                finally:
                    await response.aclose()
                return response, certificate, total, redirected, None

        return None, None, 0.0, False, f"Too many redirects (>{MAX_REDIRECTS})"

    try:
        response, certificate, total, redirected, err = await asyncio.wait_for(_run(), timeout=timeout + 2)
    except asyncio.TimeoutError:
        return failed(f"Timeout: no answer in {timeout} s")
    except httpx.TimeoutException as exc:
        msg = _scrub_error(str(exc)) if str(exc) else ""
        return failed(f"Timeout: {msg}" if msg else f"Timeout: no answer in {timeout} s")
    except Exception as exc:  # noqa: BLE001 — whatever goes wrong, the monitor is down
        raw_err = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" in raw_err:
            details["valid_ssl"] = False
        return failed(_scrub_error(raw_err) if raw_err else type(exc).__name__)

    if err is not None:
        return failed(err)

    details["status_code"] = response.status_code
    details["timing"] = _timing(steps, answered, total)
    if redirected:
        details["redirected_to"] = _format_origin(response.url)
    if certificate:
        details["certificate"] = certificate
        if not ignore_tls:
            details["valid_ssl"] = True
            details["ssl_expiry_days"] = days_until(certificate["expires_at"])

    if response.status_code not in accepted_status_codes:
        return CheckerResult(
            status="down", response_time_ms=round(total, 2), error=f"Unaccepted status code: {response.status_code}", details=details)
    return CheckerResult(
        status="degraded" if total > DEGRADED_THRESHOLD_MS else "up", response_time_ms=round(total, 2), details=details)
