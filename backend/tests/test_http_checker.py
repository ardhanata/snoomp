"""HTTP checks against real servers on this machine: steps, redirects and certificates."""
import asyncio
import datetime
import ssl

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.checkers import http
from app.checkers.http import check_http


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    monkeypatch.setattr(http.urllib.request, "getproxies", lambda: {})


@pytest.fixture
def tls(tmp_path, monkeypatch):
    """A server context with a certificate of 75 days, and a client that trusts it."""
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=75, hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(key, hashes.SHA256()))
    pem = tmp_path / "server.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(pem)
    trusting, original = ssl.create_default_context(cafile=str(pem)), http._ssl_context
    monkeypatch.setattr(http, "_ssl_context", lambda verify: trusting if verify else original(False))
    server.trust = lambda: monkeypatch.setattr(http, "_ssl_context", original)  # back to the usual authorities
    return server


async def serve(status="200 OK", headers="", wait=0.0, context=None):
    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(wait)
        writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 2\r\nConnection: close\r\n{headers}\r\nok".encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=context)
    return server, server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
async def test_the_steps_add_up_to_the_response_time():
    server, port = await serve(wait=0.15)
    async with server:
        result = await check_http("localhost", port=port)
    timing = result.details["timing"]
    assert result.status == "up" and "certificate" not in result.details and timing["tls_ms"] == 0
    assert sum(timing[k] for k in ("dns_ms", "tcp_ms", "tls_ms", "ttfb_ms", "transfer_ms")) == pytest.approx(result.response_time_ms, abs=0.5)
    assert timing["ttfb_ms"] >= 150


def test_the_slowest_step_is_the_bottleneck():
    # Fixed times: a pause of the test process can make any real step the slowest.
    steps = http._Steps()
    steps.dns, steps.tcp, steps.tls = 5.0, 10.0, 20.0
    slow_server, slow_download = http._timing(steps, 200.0, 210.0), http._timing(steps, 40.0, 100.0)
    assert (slow_server["bottleneck"], slow_server["ttfb_ms"], slow_server["bottleneck_pct"]) == ("Server", 165.0, 78.6)
    assert (slow_download["bottleneck"], slow_download["transfer_ms"]) == ("Download", 60.0)


@pytest.mark.asyncio
async def test_the_certificate_of_an_https_monitor(tls):
    server, port = await serve(context=tls)
    async with server:
        result = await check_http("localhost", port=port, scheme="https")
    assert result.status == "up" and result.details["valid_ssl"] is True and result.details["ssl_expiry_days"] == 75
    assert result.details["certificate"]["subject"] == "localhost" and result.details["timing"]["tls_ms"] > 0


@pytest.mark.asyncio
async def test_the_certificate_after_a_redirect_from_http(tls):
    secure, secure_port = await serve(context=tls)
    plain, port = await serve("301 Moved Permanently", f"Location: https://localhost:{secure_port}/login?token=abc\r\n")
    async with secure, plain:
        result = await check_http("localhost", port=port)
    assert result.status == "up" and result.details["ssl_expiry_days"] == 75
    assert result.details["redirected_to"] == f"https://localhost:{secure_port}"
    assert "abc" not in str(result.details)


@pytest.mark.asyncio
async def test_a_certificate_that_is_not_trusted(tls):
    server, port = await serve(context=tls)
    tls.trust()
    async with server:
        refused = await check_http("localhost", port=port, scheme="https")
        ignored = await check_http("localhost", port=port, scheme="https", ignore_tls=True)
    assert refused.status == "down" and refused.details["valid_ssl"] is False and "CERTIFICATE" in refused.error
    # Shown, but without a warning before it expires
    assert ignored.status == "up" and ignored.details["certificate"]["issuer"] == "localhost"
    assert "ssl_expiry_days" not in ignored.details and "valid_ssl" not in ignored.details


@pytest.mark.asyncio
async def test_status_codes_and_timeouts():
    broken, port = await serve("503 Service Unavailable")
    slow, slow_port = await serve(wait=3)
    async with broken, slow:
        assert (await check_http("localhost", port=port)).error == "Unaccepted status code: 503"
        assert (await check_http("localhost", port=port, accepted_status_codes=[503])).status == "up"
        late = await check_http("localhost", port=slow_port, timeout=1)
    assert late.status == "down" and late.error.startswith("Timeout") and late.details["timing"]["bottleneck"] == "Server"


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_unresolvable_host_is_down(scheme):
    result = await check_http(host="no-such-host.invalid", scheme=scheme, timeout=3)
    assert result.status == "down"
    assert result.error


@pytest.mark.asyncio
async def test_closed_port_is_down():
    server, port = await serve()
    server.close()
    await server.wait_closed()
    result = await check_http("127.0.0.1", port=port, timeout=3)
    assert result.status == "down" and result.error


@pytest.mark.asyncio
async def test_a_proxy_is_still_used(monkeypatch):
    proxy, port = await serve()
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(http.urllib.request, "getproxies", lambda: {"http": f"http://127.0.0.1:{port}"})
    async with proxy:
        assert (await check_http("only-through-the-proxy.invalid")).status == "up"
