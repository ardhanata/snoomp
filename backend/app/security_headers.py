"""Security headers on every HTTP response.

Set in the app itself so they are present whichever proxy sits in front, and
the proxy does not have to repeat them (duplicate headers are a scan finding of
their own). HSTS is left to the HTTPS proxy, since only it knows the request
came in over TLS.

The pages carry a few small inline scripts (the theme switch in the main
index.html, the Core System TV page). Rather than allowing all inline script,
their SHA-256 hashes are read from the built HTML at start-up and listed in the
Content-Security-Policy.
"""
import base64
import hashlib
import logging
import os
import re

logger = logging.getLogger(__name__)

_INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


def inline_script_hashes(*html_files):
    hashes = []
    for path in html_files:
        if not path or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as handle:
            for body in _INLINE_SCRIPT.findall(handle.read()):
                digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
                hashes.append(f"'sha256-{digest}'")
    return sorted(set(hashes))


def build_csp(script_hashes):
    return "; ".join([
        "default-src 'self'",
        "script-src 'self' " + " ".join(script_hashes) if script_hashes else "script-src 'self'",
        # Inline style attributes are used throughout the React UI; fonts come from Google Fonts.
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "img-src 'self' data: blob:",
        "connect-src 'self' ws: wss:",
        "frame-ancestors 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ])


class SecurityHeadersMiddleware:
    """Plain ASGI middleware (no response buffering, safe for streaming and WebSockets)."""

    def __init__(self, app, csp: str):
        self.app = app
        self.headers = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"SAMEORIGIN"),
            (b"referrer-policy", b"strict-origin-when-cross-origin"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"content-security-policy", csp.encode()),
        ]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [(n, v) for n, v in self.headers if n not in present]
                message = {**message, "headers": list(message.get("headers", [])) + extra}
            await send(message)

        await self.app(scope, receive, send_with_headers)
