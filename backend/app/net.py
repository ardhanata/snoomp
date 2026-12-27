"""Client address behind a reverse proxy.

Forwarding headers (X-Real-IP, X-Forwarded-For) are only believed when the
request comes from an address listed in TRUSTED_PROXIES. Otherwise anyone could
send a different made-up address on every request and slip past per-address
limits such as the login lockout.

TRUSTED_PROXIES is a comma-separated list of addresses or networks. It is empty
by default: no proxy is trusted and the direct peer address is used. Set it only
when the app port is reachable from the proxy alone (SNOOMP_BIND_IP=127.0.0.1).
"""
import ipaddress
import logging
import os

from starlette.requests import HTTPConnection

logger = logging.getLogger(__name__)


def _parse(value: str):
    networks = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            networks.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            logger.warning("TRUSTED_PROXIES: ignoring invalid entry %r", part)
    return tuple(networks)


TRUSTED_PROXIES = _parse(os.getenv("TRUSTED_PROXIES", ""))


def _parse_ip(value: str):
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _is_trusted(address: str) -> bool:
    ip = _parse_ip(address)
    return ip is not None and any(ip in network for network in TRUSTED_PROXIES)


def client_ip(request: HTTPConnection) -> str:
    peer = request.client.host if request.client else "unknown"
    if not _is_trusted(peer):
        return peer
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip and _parse_ip(real_ip) is not None:
        return real_ip
    # Walk X-Forwarded-For from the right: the last address not added by a trusted proxy is the client.
    hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    for hop in reversed(hops):
        if _parse_ip(hop) is None:
            continue
        if not _is_trusted(hop):
            return hop
    return peer


def rate_limit_key(address: str) -> str:
    """Bucket key for rate limits; collapses IPv6 addresses to their /64 prefix."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)
