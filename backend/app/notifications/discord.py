"""
Discord webhook notifier for Snoomp status transitions.

Routes alerts to two channels by severity (see docs/DISCORD-SERVER-BLUEPRINT.md):

    #alerts-critical  DOWN transitions. Mentions the OnCall role.
    #alerts-warning   degraded / warning / SSL expiry. Never mentions.

Discord allows roughly 5 requests per 2 seconds per webhook. A network partition
that takes 40 monitors down at once will blow through that from several Celery
workers in parallel and silently drop alerts, so transitions are pushed to a
Redis list and drained by a single batched flusher (up to 10 embeds per request,
which is Discord's per-message ceiling). If Redis is unavailable — the native
Windows deployment mode — alerts fall back to a direct paced send.

Configuration is global, via environment variables:

    DISCORD_ALERTS_ENABLED      1 / true to enable (default: off)
    DISCORD_WEBHOOK_CRITICAL    webhook URL for #alerts-critical
    DISCORD_WEBHOOK_WARNING     webhook URL for #alerts-warning
    DISCORD_ONCALL_ROLE_ID      numeric role ID pinged on critical alerts
    DISCORD_QUEUE_MAX           max queued alerts per channel (default: 500)
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urlparse

import httpx

from app.redaction import describe_error

logger = logging.getLogger(__name__)

# Constants
SEVERITY_CRITICAL = "critical"
SEVERITY_WARNING = "warning"
SEVERITY_RECOVERED = "recovered"

# Statuses that open an incident, mapped to the severity used for routing.
_STATUS_SEVERITY = {
    "down": SEVERITY_CRITICAL,
    "critical": SEVERITY_CRITICAL,
    "off": SEVERITY_CRITICAL,
    "degraded": SEVERITY_WARNING,
    "warning": SEVERITY_WARNING,
    "up": SEVERITY_RECOVERED,
}

CRITICAL_STATUSES = tuple(s for s, severity in _STATUS_SEVERITY.items() if severity == SEVERITY_CRITICAL)

_EMBED_COLOR = {
    SEVERITY_CRITICAL: 15548997,   # red
    SEVERITY_WARNING: 16098851,    # amber
    SEVERITY_RECOVERED: 3066993,   # green
}

_TITLE_TAG = {
    SEVERITY_CRITICAL: "DOWN",
    SEVERITY_WARNING: "DEGRADED",
    SEVERITY_RECOVERED: "RECOVERED",
}

# Discord hard limits
MAX_EMBEDS_PER_MESSAGE = 10
MAX_FIELD_VALUE = 1024
MAX_DESCRIPTION = 4096
MAX_ERROR_CHARS = 500
MAX_TOTAL_EMBED_CHARS = 5800

#: Cells in the bar of an HCP quota; fits on one line on a phone.
QUOTA_BAR_CELLS = 20

# Pacing: stay under ~5 requests / 2s per webhook with headroom.
MAX_REQUESTS_PER_FLUSH = 4
INTER_REQUEST_DELAY = 0.45

QUEUE_KEY = "snoomp:discord:queue:{channel}"

_WEBHOOK_RE = re.compile(
    r"^/api(?:/v\d+)?/webhooks/\d+/[\w-]+$"
)


# Configuration helpers
def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def is_valid_webhook(url: str | None) -> bool:
    """
    Accept only real Discord webhook URLs.

    A mistyped or attacker-supplied URL here would receive every hostname,
    error string, and SLA figure Snoomp produces, so this is a whitelist of
    host plus path shape rather than a generic URL check.
    """
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.hostname not in {"discord.com", "discordapp.com", "ptb.discord.com",
                               "canary.discord.com"}:
        return False
    return bool(_WEBHOOK_RE.match(parsed.path))


def _resolved_config() -> dict:
    """
    Settings-table config, falling back to the DISCORD_* environment variables.

    Imported lazily and defensively: this module is loaded by the Celery worker,
    which must keep delivering alerts even if the settings table is unreachable
    or has not been created yet on a freshly upgraded install.
    """
    try:
        from app.services.settings_store import discord_config
        return discord_config()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Settings unavailable, using environment only: %s", exc)
        return {
            "enabled": _env_flag("DISCORD_ALERTS_ENABLED", False),
            "webhook_critical": (os.getenv("DISCORD_WEBHOOK_CRITICAL") or "").strip(),
            "webhook_warning": (os.getenv("DISCORD_WEBHOOK_WARNING") or "").strip(),
            "oncall_role_id": (os.getenv("DISCORD_ONCALL_ROLE_ID") or "").strip(),
        }


def webhook_for(channel: str) -> str | None:
    """Resolve a channel name ('critical' / 'warning') to its webhook URL."""
    if channel not in ("critical", "warning"):
        return None

    cfg = _resolved_config()
    url = cfg.get(f"webhook_{channel}", "")
    if not url:
        # Fall back to the critical webhook so a half-configured install still
        # delivers warnings rather than dropping them on the floor.
        if channel == "warning":
            url = cfg.get("webhook_critical", "")
        if not url:
            return None

    if not is_valid_webhook(url):
        logger.error(
            "Configured %s webhook is not a valid Discord URL; refusing to send. "
            "Expected https://discord.com/api/webhooks/<id>/<token>", channel
        )
        return None
    return url


def alerts_enabled() -> bool:
    """True if either the settings table or DISCORD_ALERTS_ENABLED turns it on."""
    return bool(_resolved_config().get("enabled"))


def severity_for(status: str) -> str:
    return _STATUS_SEVERITY.get((status or "").lower(), SEVERITY_WARNING)


# Alert payload
@dataclass
class DiscordAlert:
    target_name: str
    host: str
    target_type: str
    prev_status: str
    new_status: str
    response_time_ms: float | None = None
    error: str | None = None
    duration_s: float | None = None
    uptime_30d: float | None = None
    #: For a recovery: whether the monitor was down at any point since it was last up.
    was_critical: bool | None = None
    #: Page in Snoomp that shows the problem.
    url: str | None = None
    #: HCP quota only: tenant, bucket (None for a quota of the tenant), used, limit, left,
    #: percent and tenant_usage. limit, left and percent are None without a quota.
    quota: dict[str, Any] | None = None
    occurred_at: str = field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat()
    )

    @property
    def severity(self) -> str:
        return severity_for(self.new_status)

    @property
    def channel(self) -> str:
        """
        A recovery goes where the alarm went, so every DOWN in #alerts-critical gets its
        RECOVERED there, also when the monitor passed through a warning on the way up.
        """
        if self.severity == SEVERITY_RECOVERED:
            critical = self.was_critical
            if critical is None:
                critical = severity_for(self.prev_status) != SEVERITY_WARNING
            return "critical" if critical else "warning"
        return "critical" if self.severity == SEVERITY_CRITICAL else "warning"

    def to_json(self) -> str:
        # An older version discards an alert with a key that it does not know.
        return json.dumps({k: v for k, v in self.__dict__.items() if k != "quota" or v is not None})

    @classmethod
    def from_json(cls, raw: str | bytes) -> "DiscordAlert":
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return cls(**json.loads(raw))

    def to_embed(self) -> dict[str, Any]:
        if (self.target_type or "").startswith("hcp "):
            return self._hcp_embed()

        sev = self.severity
        tag = _TITLE_TAG[sev]

        fields = [
            {"name": "Host", "value": _clip(self.host or "-", 100), "inline": True},
            {"name": "Protocol", "value": (self.target_type or "-").upper(), "inline": True},
            {
                "name": "Transition",
                "value": f"{(self.prev_status or '?').upper()} -> {(self.new_status or '?').upper()}",
                "inline": True,
            },
        ]

        if self.response_time_ms is not None:
            fields.append({
                "name": "Response",
                "value": f"{self.response_time_ms:.0f} ms",
                "inline": True,
            })
        if self.duration_s is not None:
            fields.append({
                "name": "Downtime",
                "value": _human_duration(self.duration_s),
                "inline": True,
            })
        if self.uptime_30d is not None:
            fields.append({
                "name": "Uptime 30d",
                "value": f"{self.uptime_30d:.2f}%",
                "inline": True,
            })

        embed: dict[str, Any] = {
            "title": f"{tag} - {_clip(self.target_name or 'unknown', 200)}",
            "color": _EMBED_COLOR[sev],
            "fields": fields,
            "timestamp": self.occurred_at,
            "footer": {"text": "Snoomp"},
        }
        if self.url:
            embed["url"] = self.url
        if self.error:
            clean_error = _clip(str(self.error).replace("`", "'"), MAX_ERROR_CHARS)
            embed["description"] = _clip(f"```{clean_error}```", MAX_DESCRIPTION)
        return embed

    def _hcp_embed(self) -> dict[str, Any]:
        """
        Storage is not a server that is up or down, so the space comes first. All of it is in the
        description: on a phone Discord gives each field two lines, which made the card a screen long.
        """
        sev = self.severity
        tag = _TITLE_TAG[sev] if sev == SEVERITY_RECOVERED else self.new_status.upper()
        title = _clip(self.target_name or "unknown", 200)
        about: list[str] = []

        if self.quota:
            q = self.quota
            name = f"{q['tenant']} / {q['bucket']}" if q["bucket"] else f"Tenant {q['tenant']}"
            title = _clip(name, 200)
            if q["percent"] is None:
                title += " has no quota now"
                lines = [f"**{q['used']} used**, no quota"]
            else:
                title += f" is {q['percent']:g}% full"
                # Rounded down: only a full quota has a full bar.
                filled = int(min(q["percent"], 100) * QUOTA_BAR_CELLS / 100)
                lines = [
                    f"`{'█' * filled}{'░' * (QUOTA_BAR_CELLS - filled)}`",
                    f"**{q['left']} left** of {q['limit']}",
                    f"{q['used']} used",
                ]
            usage = f", {q['tenant_usage']}" if q["tenant_usage"] else ""
            about.append(f"**Tenant:** {_plain(q['tenant'])}{usage}")
            if q["bucket"]:
                about.append(f"**Bucket:** {_plain(q['bucket'])}")
        else:
            lines = [_plain(self.error, MAX_ERROR_CHARS)] if self.error else []

        about.append(f"**Status:** {_storage_state(self.new_status)}, "
                     f"was {_storage_state(self.prev_status).lower()}")

        embed: dict[str, Any] = {
            "title": f"{tag} - {title}",
            "description": "\n".join([*lines, "", *about] if lines else about),
            "color": _EMBED_COLOR[sev],
            "timestamp": self.occurred_at,
            "footer": {"text": "Snoomp"},
        }
        if self.url:
            embed["url"] = self.url
        return embed


def _plain(text: str, limit: int = 100) -> str:
    """Clipped, and with the characters that Discord reads as markdown escaped."""
    return re.sub(r"([\\*_~`|<>\[\]])", r"\\\1", _clip(text, limit))


def _storage_state(status: str) -> str:
    return "Normal" if status == "up" else (status or "unknown").capitalize()


def _embed_chars(embed: dict[str, Any]) -> int:
    total = len(embed.get("title") or "") + len(embed.get("description") or "")
    total += len((embed.get("footer") or {}).get("text") or "")
    total += len((embed.get("author") or {}).get("name") or "")
    for item in embed.get("fields") or ():
        total += len(item.get("name") or "") + len(item.get("value") or "")
    return total


def _clip(text: str, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _human_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


# Message assembly
def build_message(alerts: list[DiscordAlert]) -> dict[str, Any]:
    """
    Pack up to MAX_EMBEDS_PER_MESSAGE alerts into one webhook payload.

    Only critical (not recovered) alerts mention the OnCall role, and the
    mention is emitted once per message regardless of how many alerts it
    carries — 40 pings for one partition is how an alert channel gets muted.
    """
    embeds: list[dict[str, Any]] = []
    included: list[DiscordAlert] = []
    total_chars = 0
    for alert in alerts[:MAX_EMBEDS_PER_MESSAGE]:
        embed = alert.to_embed()
        size = _embed_chars(embed)
        if embeds and total_chars + size > MAX_TOTAL_EMBED_CHARS:
            break
        embeds.append(embed)
        included.append(alert)
        total_chars += size
    payload: dict[str, Any] = {"embeds": embeds}

    role_id = _resolved_config().get("oncall_role_id", "")
    needs_ping = any(a.severity == SEVERITY_CRITICAL for a in included)

    if needs_ping and role_id.isdigit():
        down = sum(1 for a in included if a.severity == SEVERITY_CRITICAL)
        suffix = f" - {down} critical alerts" if down > 1 else ""
        payload["content"] = f"<@&{role_id}>{suffix}"
        payload["allowed_mentions"] = {"parse": [], "roles": [role_id]}
    else:
        # Explicitly suppress mentions so a monitor named "@everyone" can't page the server.
        payload["allowed_mentions"] = {"parse": []}

    return payload


class _DeliveryError(str):
    permanent: bool

    def __new__(cls, message: str, *, permanent: bool = False) -> "_DeliveryError":
        obj = super().__new__(cls, message)
        obj.permanent = permanent
        return obj


def _post(url: str, payload: dict[str, Any], client: httpx.Client | None = None) -> bool | None:
    """Return True when accepted, False for transient errors, or None for permanent 4xx rejections."""
    err = _deliver(url, payload, client)
    if err is None:
        return True
    if getattr(err, "permanent", False):
        return None
    return False


def _deliver(url: str, payload: dict[str, Any], client: httpx.Client | None = None) -> str | None:
    """Send one message. Returns None when Discord accepted it, otherwise the reason."""
    owns = client is None
    client = client or httpx.Client(timeout=10.0)
    try:
        for _ in range(3):
            resp = client.post(url, json=payload)
            if resp.status_code == 429:
                try:
                    retry_after = float(resp.json().get("retry_after", 1.0))
                except Exception:
                    retry_after = 1.0
                logger.warning("Discord rate limited, sleeping %.2fs", retry_after)
                time.sleep(min(retry_after, 5.0) + 0.1)
                continue
            if resp.status_code >= 400:
                logger.error("Discord webhook rejected payload: %s %s",
                             resp.status_code, resp.text[:300])
                if resp.status_code in (401, 404):
                    return _DeliveryError(f"the webhook no longer exists (HTTP {resp.status_code})")
                return _DeliveryError(
                    f"Discord refused the message (HTTP {resp.status_code})",
                    permanent=400 <= resp.status_code < 500,
                )
            return None
        logger.error("Discord webhook exhausted rate-limit retries")
        return "Discord rate-limited the request; try again in a minute"
    except httpx.HTTPError as exc:
        logger.error("Discord webhook transport error: %s", describe_error(exc))
        return "could not reach Discord"
    finally:
        if owns:
            client.close()


def send_test(requested_by: str) -> dict[str, str | None]:
    """
    Send a test message to each configured webhook, without the queue so the outcome is known.

    Returns {channel: None if accepted, otherwise the reason}.
    """
    cfg = _resolved_config()
    results: dict[str, str | None] = {}
    for channel, status in (("critical", "down"), ("warning", "warning")):
        if not cfg.get(f"webhook_{channel}"):
            continue
        url = webhook_for(channel)
        if not url:
            results[channel] = "the stored address is not a Discord webhook"
            continue
        results[channel] = _deliver(url, build_message([DiscordAlert(
            target_name="Snoomp test alert",
            host="snoomp.local",
            target_type="http",
            prev_status="up",
            new_status=status,
            error=f"Test alert requested from Preferences by {requested_by}",
        )]))
    return results


# Queue
def _redis():
    """Return a Redis client, or None if unreachable (native Windows mode)."""
    try:
        url = os.getenv("REDIS_URL")
        if not url or url.lower() in ("none", "false", ""):
            return None
        import redis
        conn = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
        conn.ping()
        return conn
    except Exception as exc:
        logger.debug("Redis unavailable for Discord queue: %s", exc)
        return None


def enqueue(alert: DiscordAlert) -> bool:
    """
    Queue an alert for the next flush.

    Returns True if the alert was queued or sent. Never raises — a notification
    failure must not roll back the incident write that triggered it.
    """
    if not alerts_enabled():
        return False

    channel = alert.channel
    if not webhook_for(channel):
        logger.warning("Discord alerts enabled but no webhook configured for %s", channel)
        return False

    conn = _redis()
    if conn is None:
        # No Redis: send immediately. Single-process deployment, so the 5/2s
        # ceiling is not realistically reachable.
        return send_now([alert])

    try:
        key = QUEUE_KEY.format(channel=channel)
        max_len = int(os.getenv("DISCORD_QUEUE_MAX", "500"))
        pipe = conn.pipeline()
        pipe.rpush(key, alert.to_json())
        pipe.ltrim(key, -max_len, -1)   # drop oldest on overflow
        pipe.execute()
        return True
    except Exception as exc:
        logger.error("Failed to queue Discord alert, sending directly: %s", exc)
        return send_now([alert])


def send_now(alerts: list[DiscordAlert]) -> bool:
    """Send alerts immediately, bypassing the queue. Used as the no-Redis path."""
    if not alerts:
        return True
    by_channel: dict[str, list[DiscordAlert]] = {}
    for a in alerts:
        by_channel.setdefault(a.channel, []).append(a)

    ok = True
    with httpx.Client(timeout=10.0) as client:
        for channel, group in by_channel.items():
            url = webhook_for(channel)
            if not url:
                ok = False
                continue
            for i in range(0, len(group), MAX_EMBEDS_PER_MESSAGE):
                batch = group[i: i + MAX_EMBEDS_PER_MESSAGE]
                ok = bool(_post(url, build_message(batch), client)) and ok
                time.sleep(INTER_REQUEST_DELAY)
    return ok


def flush(max_requests_per_channel: int = MAX_REQUESTS_PER_FLUSH) -> int:
    """
    Drain queued alerts and deliver them in batches.

    Called on an interval by the scheduler. Sends at most
    `max_requests_per_channel` requests per channel per invocation so a large
    backlog drains over several cycles instead of tripping the rate limit;
    anything left stays queued. Returns the number of alerts delivered.
    """
    if not alerts_enabled():
        return 0

    conn = _redis()
    if conn is None:
        return 0

    delivered = 0
    with httpx.Client(timeout=10.0) as client:
        for channel in ("critical", "warning"):
            url = webhook_for(channel)
            if not url:
                continue

            key = QUEUE_KEY.format(channel=channel)
            for request_no in range(max_requests_per_channel):
                raw = _pop_batch(conn, key, MAX_EMBEDS_PER_MESSAGE)
                if not raw:
                    break

                pairs: list[tuple[DiscordAlert, bytes]] = []
                for item in raw:
                    try:
                        pairs.append((DiscordAlert.from_json(item), item))
                    except Exception as exc:
                        logger.error("Discarding malformed queued alert: %s", exc)
                if not pairs:
                    continue

                batch: list[tuple[DiscordAlert, bytes]] = []
                overflow: list[bytes] = []
                total_chars = 0
                for idx, (alert, item) in enumerate(pairs):
                    size = _embed_chars(alert.to_embed())
                    if batch and total_chars + size > MAX_TOTAL_EMBED_CHARS:
                        overflow = [raw_item for _, raw_item in pairs[idx:]]
                        break
                    batch.append((alert, item))
                    total_chars += size

                # Push overflow before sending so any transient requeue keeps FIFO order.
                if overflow:
                    try:
                        conn.lpush(key, *reversed(overflow))
                    except Exception:
                        logger.error("Lost %d Discord alerts on overflow requeue", len(overflow))

                alerts = [alert for alert, _ in batch]
                res = _post(url, build_message(alerts), client)
                if res is True:
                    delivered += len(alerts)
                elif res is None:
                    if len(batch) > 1:
                        stopped = False
                        for idx, (alert, raw_item) in enumerate(batch):
                            item_res = _post(url, build_message([alert]), client)
                            if item_res is True:
                                delivered += 1
                            elif item_res is None:
                                logger.error("Dropping permanently rejected Discord alert: %s", alert.target_name)
                            else:
                                requeue = [item for _, item in batch[idx:]]
                                try:
                                    conn.lpush(key, *reversed(requeue))
                                except Exception:
                                    logger.error("Lost %d Discord alerts on requeue", len(requeue))
                                stopped = True
                                break
                        if stopped:
                            break
                    else:
                        logger.error("Dropping permanently rejected Discord alert: %s", alerts[0].target_name)
                else:
                    batch_raw = [item for _, item in batch]
                    try:
                        conn.lpush(key, *reversed(batch_raw))
                    except Exception:
                        logger.error("Lost %d Discord alerts on requeue", len(batch_raw))
                    break

                if request_no < max_requests_per_channel - 1:
                    time.sleep(INTER_REQUEST_DELAY)

    if delivered:
        logger.info("Flushed %d Discord alert(s)", delivered)
    return delivered


def _pop_batch(conn, key: str, count: int) -> list[bytes]:
    """Atomically pop up to `count` items from the head of the list."""
    pipe = conn.pipeline()
    pipe.lrange(key, 0, count - 1)
    pipe.ltrim(key, count, -1)
    items, _ = pipe.execute()
    return list(items or [])


def queue_depth() -> dict[str, int]:
    """Current queue depth per channel. For diagnostics and health endpoints."""
    conn = _redis()
    if conn is None:
        return {}
    out = {}
    for channel in ("critical", "warning"):
        try:
            out[channel] = int(conn.llen(QUEUE_KEY.format(channel=channel)))
        except Exception:
            out[channel] = -1
    return out


def notify_status_change(
    *,
    target_name: str,
    host: str,
    target_type: str,
    prev_status: str,
    new_status: str,
    response_time_ms: float | None = None,
    error: str | None = None,
    duration_s: float | None = None,
    was_critical: bool | None = None,
    url: str | None = None,
    quota: dict[str, Any] | None = None,
) -> bool:
    """Build and queue an alert from a status transition. Never raises."""
    try:
        if not alerts_enabled():
            return False
        return enqueue(DiscordAlert(
            target_name=target_name,
            host=host,
            target_type=target_type,
            prev_status=prev_status,
            new_status=new_status,
            response_time_ms=response_time_ms,
            error=error,
            duration_s=duration_s,
            was_critical=was_critical,
            url=url,
            quota=quota,
        ))
    except Exception as exc:
        logger.error("Discord notification failed for %s: %s", target_name, exc)
        return False
