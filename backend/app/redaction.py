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
    "body", "push_token",
})

# Keep private_key out of this list: same-type SSH host changes are allowed to carry it.
_SENT_TO_HOST = ("password", "community", "body")

_DEFAULT_PORTS = {"http": 80, "https": 443, "ssh": 22, "snmp": 161, "winrm": 5986}
_UNSET = object()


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
    kind = (type_ or "").strip().lower()
    scheme = str(cfg.get("scheme") or "http").strip().lower() if kind == "http" else ""
    default_port = _DEFAULT_PORTS.get(scheme) if kind == "http" else _DEFAULT_PORTS.get(kind)
    return kind, (host or "").strip().lower(), port if port is not None else default_port, scheme


def _has_any_secret_placeholder(cfg: dict) -> bool:
    if any(cfg.get(k) == REDACTED for k in TARGET_SECRET_KEYS):
        return True
    if REDACTED in _headers(cfg.get("headers")).values():
        return True
    return any(isinstance(n, dict) and n.get("apprise_uri") == REDACTED for n in _channels(cfg.get("notifications")))


def reuses_secret_on_new_endpoint(
    old_target: Any,
    type_: str,
    host: str,
    port: Optional[int],
    cfg: Optional[dict],
    path: Any = _UNSET,
) -> bool:
    """
    True when a stored credential would be sent to an address or request shape it was not entered for.

    Otherwise anyone who may edit a monitor could exfiltrate its secret by redirecting the check.
    """
    cfg = cfg or {}
    old_cfg = old_target.config_json or {}
    kind = (type_ or "").strip().lower()
    old_kind = (old_target.type or "").strip().lower()

    if _has_any_secret_placeholder(cfg) and kind != old_kind:
        return True

    has_header_placeholder = REDACTED in _headers(cfg.get("headers")).values()
    placeholders = (
        any(cfg.get(k) == REDACTED for k in _SENT_TO_HOST)
        or has_header_placeholder
        or cfg.get("connection_string") == REDACTED
    )
    if not placeholders:
        return False
    before = _endpoint(old_target.type, old_target.host, old_target.port, old_cfg)
    if _endpoint(type_, host, port, cfg) != before:
        return True

    if kind == "http" and (has_header_placeholder or cfg.get("body") == REDACTED):
        if not old_cfg.get("ignore_tls") and bool(cfg.get("ignore_tls")):
            return True
        if path is not _UNSET and (path or "") != (old_target.path or ""):
            return True
        if (cfg.get("method") or "GET").upper() != (old_cfg.get("method") or "GET").upper():
            return True
        if (
            has_header_placeholder
            and cfg.get("body") is not None
            and cfg.get("body") != REDACTED
            and (cfg.get("body") or "") != (old_cfg.get("body") or "")
        ):
            return True

    if kind == "db" and cfg.get("connection_string") == REDACTED:
        if (cfg.get("query") or "SELECT 1").strip() != (old_cfg.get("query") or "SELECT 1").strip():
            return True

    if kind == "winrm" and cfg.get("password") == REDACTED:
        if not old_cfg.get("ignore_tls") and bool(cfg.get("ignore_tls")):
            return True
        if old_cfg.get("use_ssl", True) and not bool(cfg.get("use_ssl", True)):
            return True
        old_auth = (old_cfg.get("auth_method") or "ntlm").strip().lower()
        new_auth = (cfg.get("auth_method") or "ntlm").strip().lower()
        if new_auth == "basic" and old_auth != "basic":
            return True

    return False


_WEBHOOK_URL = re.compile(r"webhook.*url", re.IGNORECASE)
_URI_KEYS = frozenset({"url", "urls", "uri", "uris", "appriseurl", "apprise_url", "apprise_urls", "apprise_uri"})


def is_secret_url_key(key: str) -> bool:
    """Webhook and Apprise addresses carry their token inside the URL."""
    return key.lower() in _URI_KEYS or bool(_WEBHOOK_URL.search(key))


_CHANNEL_SECRETS = tuple(name.lower() for name in (
    "password", "telegramBotToken", "pushoverapptoken", "pushoveruserkey", "gotifyapplicationToken",
    "webhookAdditionalHeaders", "token", "secret", "key",
    "ntfytopic", "ntfyserverurl", "gotifyserverurl", "matrixserver", "mattermostserver", "twilioaccountsid",
))

_CHANNEL_DEST_KEYS = (
    "smtpHost", "smtpPort", "gotifyserverurl", "ntfyserverurl",
    "matrixServer", "mattermostServer", "opsgenieRegion",
    "webhookURL", "discordWebhookUrl", "slackwebhookURL",
    "teamsWebhookURL", "appriseURL", "url", "uri",
)


def _norm_dest_value(key: str, value: Any) -> str:
    if value is None:
        return ""
    if key == "smtpPort":
        try:
            return str(int(value))
        except (TypeError, ValueError):
            return str(value).strip().lower()
    return str(value).strip().lower()


def reuses_channel_secret_on_new_destination(
    old_type: str, old_cfg: Optional[dict], new_type: str, submitted_cfg: dict
) -> bool:
    """True when a redacted channel secret would be sent to a changed destination or without TLS."""
    submitted_cfg = submitted_cfg or {}
    old_cfg = old_cfg or {}
    if REDACTED not in submitted_cfg.values():
        return False
    old_kind = (old_type or "").strip().lower()
    new_kind = (new_type or "").strip().lower()
    if new_kind != old_kind:
        return True
    for key in _CHANNEL_DEST_KEYS:
        if key in submitted_cfg and submitted_cfg[key] != REDACTED:
            if _norm_dest_value(key, submitted_cfg[key]) != _norm_dest_value(key, old_cfg.get(key)):
                return True
    if old_kind == "smtp" or "smtpHost" in old_cfg or "smtpHost" in submitted_cfg:
        old_tls = True if old_cfg.get("smtpSecure") is None else bool(old_cfg.get("smtpSecure"))
        if "smtpSecure" in submitted_cfg and old_tls and not bool(submitted_cfg["smtpSecure"]):
            return True
    return False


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
_ERROR_SECRET_PARAM = re.compile(
    r"((?:^|[?&\s,;\"'(])(?:password|pwd|token|apikey|api_key|push_token|ticket|access_token|secret)=)[^&\s\"'),;]+",
    re.IGNORECASE,
)


def _scrub_error_text(text: str) -> str:
    cleaned = _URL_IN_ERROR.sub("<url>", text)
    cleaned = _TOKEN_PARAM.sub(r"\1***", cleaned)
    return _ERROR_SECRET_PARAM.sub(r"\1***", cleaned)


def describe_error(exc: Exception) -> str:
    """Text of a delivery error with URLs and embedded credentials removed."""
    public = getattr(exc, "public", None)
    if public:
        return str(public)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} {exc.response.reason_phrase}".strip()
    if isinstance(exc, httpx.InvalidURL):
        return f"{type(exc).__name__}: invalid URL"
    if isinstance(exc, httpx.UnsupportedProtocol):
        return f"{type(exc).__name__}: unsupported protocol"
    message = _scrub_error_text(str(exc))
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


_TOKEN_PARAM = re.compile(
    r"([?&](?:token|ticket|push_token|apikey|api_key|access_token|secret|password)=)[^&\s\"')]+",
    re.IGNORECASE,
)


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
