"""Hiding stored credentials in API replies, and putting them back when a client returns the placeholder."""
import logging
import re
from typing import Any, Optional

import httpx

#: Sent to clients in place of a stored secret; coming back it means "unchanged".
REDACTED = "••••••••"

TARGET_SECRET_KEYS = frozenset({
    "password", "private_key", "connection_string",
    "community", "bot_token", "webhook_url", "chat_id",
})

#: Credentials a checker sends to the monitor's own host. The others name their own
#: destination (connection_string, webhook_url) or never leave this server (private_key).
_SENT_TO_HOST = ("password", "community")

_DEFAULT_PORTS = {"ssh": 22, "snmp": 161}


def _headers(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _channels(value: Any) -> list:
    return value if isinstance(value, list) else []


def redact_target_config(cfg: Optional[dict]) -> dict:
    """Copy of a monitor's config_json that is safe to return from the API."""
    safe = {k: REDACTED if k in TARGET_SECRET_KEYS and v else v for k, v in (cfg or {}).items()}
    if isinstance(safe.get("headers"), dict):
        safe["headers"] = {k: REDACTED if v else v for k, v in safe["headers"].items()}
    if isinstance(safe.get("notifications"), list):
        safe["notifications"] = [
            {**n, "apprise_uri": REDACTED} if isinstance(n, dict) and n.get("apprise_uri") else n
            for n in safe["notifications"]
        ]
    return safe


def restore_target_config(new: Optional[dict], old: Optional[dict]) -> dict:
    """Replace placeholders in `new` with the secrets stored in `old`."""
    new, old = dict(new or {}), old or {}
    for key, value in new.items():
        if value == REDACTED:
            new[key] = old.get(key, "")
    if isinstance(new.get("headers"), dict):
        stored = _headers(old.get("headers"))
        new["headers"] = {k: stored.get(k, "") if v == REDACTED else v for k, v in new["headers"].items()}
    if isinstance(new.get("notifications"), list):
        stored_channels = _channels(old.get("notifications"))
        by_id = {
            c["id"]: c for c in stored_channels
            if isinstance(c, dict) and c.get("id")
        }
        has_ids = bool(by_id) or any(isinstance(c, dict) and c.get("id") for c in new["notifications"])
        same_length = len(new["notifications"]) == len(stored_channels)
        restored = []
        for i, channel in enumerate(new["notifications"]):
            if isinstance(channel, dict) and channel.get("apprise_uri") == REDACTED:
                cid = channel.get("id")
                if cid and cid in by_id:
                    before = by_id[cid]
                elif not has_ids and same_length:
                    before = stored_channels[i]
                else:
                    before = None
                uri = before.get("apprise_uri") if isinstance(before, dict) else None
                if not uri:
                    continue
                channel = {**channel, "apprise_uri": uri}
            restored.append(channel)
        new["notifications"] = restored
    return new


def _endpoint(type_: str, host: str, port: Optional[int], cfg: dict) -> tuple:
    kind = (type_ or "").lower()
    scheme = str(cfg.get("scheme") or "http").lower() if kind == "http" else ""
    return (host or "").strip().lower(), port or _DEFAULT_PORTS.get(kind), scheme


def reuses_secret_on_new_endpoint(old_target: Any, type_: str, host: str, port: Optional[int], cfg: Optional[dict]) -> bool:
    """
    True when a stored credential would be sent to an address it was not entered for.

    Otherwise anyone who may edit a monitor could read its password by pointing the
    monitor at a server they control.
    """
    cfg = cfg or {}
    placeholders = any(cfg.get(k) == REDACTED for k in _SENT_TO_HOST) or \
        REDACTED in _headers(cfg.get("headers")).values()
    if not placeholders:
        return False
    before = _endpoint(old_target.type, old_target.host, old_target.port, old_target.config_json or {})
    return _endpoint(type_, host, port, cfg) != before


_WEBHOOK_URL = re.compile(r"webhook.*url", re.IGNORECASE)
_URI_KEYS = frozenset({"url", "urls", "uri", "uris", "appriseurl", "apprise_url", "apprise_urls", "apprise_uri"})


def is_secret_url_key(key: str) -> bool:
    """Webhook and Apprise addresses carry their token inside the URL."""
    return key.lower() in _URI_KEYS or bool(_WEBHOOK_URL.search(key))


_CHANNEL_SECRETS = tuple(name.lower() for name in (
    "password", "telegramBotToken", "pushoverapptoken", "pushoveruserkey", "gotifyapplicationToken",
    "webhookAdditionalHeaders", "token", "secret", "key",
))


def is_channel_secret(key: str) -> bool:
    """True for the fields of a notification channel that are credentials."""
    return is_secret_url_key(key) or any(name in key.lower() for name in _CHANNEL_SECRETS)


def silence_request_urls() -> None:
    """
    Stop httpx from logging every request with its full address.

    Discord, Slack and Telegram addresses contain their token. Call this in every process that
    turns on INFO logging.
    """
    logging.getLogger("httpx").setLevel(logging.WARNING)


_URL_IN_ERROR = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\",)>]+", re.IGNORECASE)


def describe_error(exc: Exception) -> str:
    """Text of a delivery error. httpx puts the address, token included, in its errors."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} {exc.response.reason_phrase}".strip()
    if isinstance(exc, httpx.InvalidURL):
        return f"{type(exc).__name__}: invalid URL"
    if isinstance(exc, httpx.UnsupportedProtocol):
        return f"{type(exc).__name__}: unsupported protocol"
    if isinstance(exc, httpx.RequestError):
        message = _TOKEN_PARAM.sub(r"\1***", _URL_IN_ERROR.sub("<url>", str(exc)))
        return f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return f"{type(exc).__name__}: {exc}"


_TOKEN_PARAM = re.compile(r"([?&]token=)[^&\s\"]+")


class TokenLogFilter:
    """Logging filter: strips `token=` query values (reset links, WebSocket sign-in) from access logs."""

    def filter(self, record) -> bool:
        if isinstance(record.msg, str):
            record.msg = _TOKEN_PARAM.sub(r"\1***", record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_PARAM.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        elif isinstance(record.args, dict):
            record.args = {
                k: _TOKEN_PARAM.sub(r"\1***", v) if isinstance(v, str) else v
                for k, v in record.args.items()
            }
        return True
