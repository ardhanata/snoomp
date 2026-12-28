import base64
import logging
import re
from typing import Any, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.auth.security import get_current_user, require_admin, require_viewer
from app.database import get_db
from app.services import settings_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["Settings"])


# Validation lives here rather than in the client so a direct API caller cannot
# store a set of thresholds the UI would refuse to accept.

class SlaSettings(BaseModel):
    normal: float = Field(ge=0, le=100)
    warning: float = Field(ge=0, le=100)
    critical: float = Field(ge=0, le=100)

    @field_validator("critical")
    @classmethod
    def _descending(cls, critical, info):
        normal = info.data.get("normal")
        warning = info.data.get("warning")
        if normal is not None and warning is not None:
            if not (normal > warning > critical):
                raise ValueError(
                    "SLA targets must descend: normal > warning > critical "
                    f"(got {normal} > {warning} > {critical})"
                )
        return critical


class ThresholdSettings(BaseModel):
    cpu_warn: Optional[float] = Field(default=None, ge=0, le=100)
    cpu_crit: Optional[float] = Field(default=None, ge=0, le=100)
    mem_warn: Optional[float] = Field(default=None, ge=0, le=100)
    mem_crit: Optional[float] = Field(default=None, ge=0, le=100)
    disk_warn: Optional[float] = Field(default=None, ge=0, le=100)
    disk_crit: Optional[float] = Field(default=None, ge=0, le=100)
    latency_warn: Optional[float] = Field(default=None, ge=0)
    latency_crit: Optional[float] = Field(default=None, ge=0)

    @field_validator("cpu_crit", "mem_crit", "disk_crit", "latency_crit")
    @classmethod
    def _crit_above_warn(cls, crit, info):
        warn = info.data.get(info.field_name.replace("_crit", "_warn"))
        if crit is not None and warn is not None and crit < warn:
            raise ValueError(
                f"{info.field_name} ({crit}) must be at or above "
                f"{info.field_name.replace('_crit', '_warn')} ({warn})"
            )
        return crit


class DiscordSettings(BaseModel):
    enabled: bool = False
    webhook_critical: str = ""
    webhook_warning: str = ""
    oncall_role_id: str = ""

    @field_validator("webhook_critical", "webhook_warning")
    @classmethod
    def _valid_webhook(cls, url: str):
        url = (url or "").strip()
        # The sentinel means "unchanged" — settings_store resolves it.
        if not url or url == settings_store.REDACTED:
            return url
        from app.notifications.discord import is_valid_webhook
        if not is_valid_webhook(url):
            raise ValueError(
                "Must be a Discord webhook URL, e.g. "
                "https://discord.com/api/webhooks/<id>/<token>"
            )
        return url

    @field_validator("oncall_role_id")
    @classmethod
    def _numeric_role(cls, value: str):
        value = (value or "").strip()
        if value and not value.isdigit():
            raise ValueError("On-call role ID must be numeric (Discord snowflake)")
        return value


class DefaultsSettings(BaseModel):
    check_interval: int = Field(default=60, ge=10, le=86400)
    retries: int = Field(default=0, ge=0, le=99)
    request_timeout: int = Field(default=10, ge=1, le=60)
    monitor_type: str = "http"
    environment_tag: str = ""
    retention_days: int = Field(default=90, ge=1, le=3650)
    public_url: str = Field(default="", max_length=200)

    @field_validator("public_url")
    @classmethod
    def _address(cls, value: str):
        value = (value or "").strip().rstrip("/")
        if value and not re.fullmatch(r"https?://[^\s/?#@]+(/[^\s?#]*)?", value):
            raise ValueError("The address must start with http:// or https://")
        return value


class AppearanceSettings(BaseModel):
    theme_preset: str = "default"
    brand_name: str = "Snoomp"
    brand_logo: str = ""
    accent_color: str = ""
    up_color: str = ""
    down_color: str = ""
    warn_color: str = ""
    chart_1: str
    chart_2: str
    chart_3: str
    tag_colors: Optional[dict[str, str]] = None

    @field_validator("theme_preset")
    @classmethod
    def _valid_preset(cls, value: str):
        preset = (value or "default").strip().lower()
        if preset not in settings_store.THEME_PRESETS:
            raise ValueError(f"Unknown theme preset '{value}'. Choose one of: {', '.join(settings_store.THEME_PRESETS)}.")
        return preset

    @field_validator("brand_name")
    @classmethod
    def _valid_brand_name(cls, value: str):
        cleaned = (value or "").strip()
        if not cleaned or len(cleaned) > 40:
            raise ValueError("Brand name must be between 1 and 40 characters.")
        if any(ch in cleaned for ch in ("\r", "\n", "\x00", "<", ">")):
            raise ValueError("Brand name must not contain control characters or angle brackets.")
        return cleaned

    @field_validator("brand_logo")
    @classmethod
    def _valid_brand_logo(cls, value: str):
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        if len(cleaned) > 90000:
            raise ValueError("Logo data exceeds the maximum allowed size.")
        if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
            raise ValueError("Logo value must not contain control characters.")
        if cleaned.startswith("data:"):
            lower = cleaned.lower()
            if lower.startswith("data:image/png;base64,"):
                b64 = cleaned.split(",", 1)[1]
                expected_kind = "png"
            elif lower.startswith("data:image/webp;base64,"):
                b64 = cleaned.split(",", 1)[1]
                expected_kind = "webp"
            else:
                raise ValueError("Only PNG or WebP data URIs are allowed for logos.")
            try:
                raw = base64.b64decode(b64, validate=True)
            except ValueError as exc:
                raise ValueError("Logo base64 data is invalid.") from exc
            if len(raw) > 65536:
                raise ValueError("Logo image must be 64 KB or smaller.")
            is_png = raw.startswith(b"\x89PNG\r\n\x1a\n")
            is_webp = len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
            if expected_kind == "png" and not is_png:
                raise ValueError("Logo file contents do not match PNG format.")
            if expected_kind == "webp" and not is_webp:
                raise ValueError("Logo file contents do not match WebP format.")
            return cleaned
        if cleaned.startswith("/") and not cleaned.startswith("//"):
            parsed = urlparse(cleaned)
        else:
            parsed = urlparse(cleaned)
            if parsed.scheme not in ("https", "http") or not parsed.netloc:
                raise ValueError("Logo URL must use https://, http://, a single-leading '/' path, or a PNG/WebP data URI.")
        if parsed.path.lower().endswith(".svg"):
            raise ValueError("SVG logos are not allowed.")
        return cleaned

    @field_validator("accent_color", "up_color", "down_color", "warn_color")
    @classmethod
    def _optional_hex(cls, value: str):
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        if len(cleaned) != 7 or not cleaned.startswith("#"):
            raise ValueError("Color must be a 7-character hex value like #3b82f6.")
        int(cleaned[1:], 16)
        return cleaned.lower()

    @field_validator("chart_1", "chart_2", "chart_3")
    @classmethod
    def _hex(cls, value: str):
        value = (value or "").strip()
        if len(value) != 7 or not value.startswith("#"):
            raise ValueError("Color must be a 7-character hex value like #3b82f6.")
        int(value[1:], 16)  # raises ValueError on non-hex
        return value.lower()

    @field_validator("tag_colors")
    @classmethod
    def _validate_tag_colors(cls, value: Optional[dict[str, str]]):
        if value is None:
            return value
        allowed_presets = {"violet", "teal", "magenta", "indigo", "sky", "slate"}
        cleaned = {}
        for tag, preset in value.items():
            if not isinstance(tag, str) or not isinstance(preset, str):
                continue
            p = preset.strip().lower()
            if p in allowed_presets:
                cleaned[tag.strip().lower()] = p
            elif len(p) == 7 and p.startswith("#"):
                try:
                    int(p[1:], 16)
                    cleaned[tag.strip().lower()] = p
                except ValueError:
                    raise ValueError(
                        f"Invalid tag color '{preset}'. Must be a preset ({', '.join(sorted(allowed_presets))}) or a valid 7-character hex code like #3b82f6."
                    )
            else:
                raise ValueError(
                    f"Invalid tag color '{preset}'. Must be a preset ({', '.join(sorted(allowed_presets))}) or a valid 7-character hex code like #3b82f6."
                )
        return cleaned


_SECTION_MODELS = {
    "sla": SlaSettings,
    "thresholds": ThresholdSettings,
    "discord": DiscordSettings,
    "defaults": DefaultsSettings,
    "appearance": AppearanceSettings,
}


class SettingsUpdate(BaseModel):
    """Partial update — send only the sections you are changing."""
    sla: Optional[dict[str, Any]] = None
    thresholds: Optional[dict[str, Any]] = None
    discord: Optional[dict[str, Any]] = None
    defaults: Optional[dict[str, Any]] = None
    appearance: Optional[dict[str, Any]] = None


@router.get("/")
def read_settings(
    db: Session = Depends(get_db),
    _user=Depends(require_viewer),
):
    """
    Instance settings, secrets redacted.

    Readable by any authenticated user: the dashboard needs the SLA block to
    color uptime badges, and the appearance block to draw charts.
    """
    return settings_store.get_all(db)


@router.put("/")
def update_settings(
    payload: SettingsUpdate,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """
    Write one or more sections. Admin only — these are instance-wide.

    Each section is validated by its own model before anything is written, so a
    request that fails halfway does not leave settings partly applied.
    """
    incoming = payload.model_dump(exclude_none=True)
    if not incoming:
        raise HTTPException(status_code=400, detail="No settings supplied")

    validated: dict[str, dict] = {}
    for section, values in incoming.items():
        model = _SECTION_MODELS.get(section)
        if model is None:
            raise HTTPException(status_code=400, detail=f"Unknown section '{section}'")
        current = settings_store.get_section(section, db)
        merged = {**settings_store.DEFAULTS[section], **current, **values}
        try:
            validated[section] = model(**merged).model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"{section}: {exc}") from exc

    for section, values in validated.items():
        settings_store.save(section, values, db)

    logger.info("Settings updated: %s", ", ".join(validated))
    return settings_store.get_all(db)


@router.post("/discord/test")
def test_discord(
    _db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """Send a test message to each configured webhook and report what Discord answered."""
    from app.notifications import discord

    cfg = settings_store.discord_config()
    if not cfg["enabled"]:
        raise HTTPException(status_code=400, detail="Discord alerts are disabled")
    if not cfg["webhook_critical"] and not cfg["webhook_warning"]:
        raise HTTPException(status_code=400, detail="No webhook URL configured")

    results = discord.send_test(user.username)
    if any(results.values()):
        detail = " ".join(
            f"{channel.capitalize()} channel: {reason or 'delivered'}." for channel, reason in results.items()
        )
        raise HTTPException(status_code=502, detail=detail)

    detail = f"Discord accepted the test message for: {', '.join(results)}."
    if "warning" not in results:
        detail += " No warning webhook is set, so warnings go to the critical channel."
    return {"ok": True, "detail": detail}
