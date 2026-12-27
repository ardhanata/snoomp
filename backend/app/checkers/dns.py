import ipaddress
import time
import dns.resolver
from app.checkers.base import CheckerResult
from app.checkers.validation import clamp_int

_ALLOWED_RECORD_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "PTR", "SOA", "SRV", "CAA")


def check_dns(
    hostname: str,
    dns_server: str | None = None,
    resolve_type: str = "A",
    timeout: int = 5
) -> CheckerResult:
    """Performs a DNS query for hostname using a specific record type (A, AAAA, MX, TXT, etc.)."""
    timeout = clamp_int(timeout, 5, 1, 10)
    rtype = resolve_type.upper() if isinstance(resolve_type, str) else ""
    details = {
        "hostname": hostname,
        "resolve_type": rtype,
        "dns_server": dns_server or "system"
    }
    if rtype not in _ALLOWED_RECORD_TYPES:
        return CheckerResult(status="down", response_time_ms=0.0, error="Unsupported DNS record type", details=details)

    nameserver = None
    if dns_server:
        try:
            nameserver = str(ipaddress.ip_address(dns_server))
        except ValueError:
            return CheckerResult(status="down", response_time_ms=0.0, error="Invalid DNS server address", details=details)
        details["dns_server"] = nameserver

    start = time.monotonic()
    try:
        resolver = dns.resolver.Resolver()
        if nameserver:
            resolver.nameservers = [nameserver]
        resolver.lifetime = timeout
        
        answers = resolver.resolve(hostname, rtype)
        elapsed = (time.monotonic() - start) * 1000
        
        records = [str(rdata) for rdata in answers]
        details["records"] = records
        
        return CheckerResult(
            status="up",
            response_time_ms=round(elapsed, 2),
            details=details
        )
        
    except dns.resolver.NXDOMAIN:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error="DNS Record not found (NXDOMAIN)", details=details)
    except dns.resolver.Timeout:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error="DNS Query Timeout", details=details)
    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckerResult(status="down", response_time_ms=round(elapsed, 2), error=str(e), details=details)
