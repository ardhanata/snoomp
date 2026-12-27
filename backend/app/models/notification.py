import datetime
import uuid
from sqlalchemy import Column, String, Boolean, DateTime, JSON
from app import vault
from app.database import Base
from app.redaction import REDACTED, is_channel_secret

_PUBLIC_CHANNEL_FIELDS = frozenset({
    "discordUsername", "discordPrefixMessage", "username", "telegramChatID",
    "slackchannel", "slackusername", "smtpHost", "smtpPort", "smtpUsername",
    "smtpFrom", "smtpTo", "smtpSecure", "httpMethod", "webhookContentType",
    "opsgenieRegion", "matrixRoom", "mattermostChannel", "twilioFromPhone",
    "twilioToPhone", "title",
})

class Notification(Base):
    """
    Notification alert channel powered by the Apprise alert engine.
    Supports Discord, Telegram, Slack, Email (SMTP), Webhook, Teams,
    Gotify, Ntfy, Pushover, Apprise URIs, and 80+ providers.
    """
    __tablename__ = "notifications"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    type = Column(String, nullable=False)  # telegram, discord, slack, smtp, webhook, teams, gotify, ntfy, pushover, apprise
    is_default = Column(Boolean, default=False, nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    config_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        # Redact secrets in API responses so credentials are never leaked
        raw_cfg = self.config_json or {}
        safe_cfg = {}
        for k, v in raw_cfg.items():
            if v and (is_channel_secret(k) or k not in _PUBLIC_CHANNEL_FIELDS):
                safe_cfg[k] = REDACTED
            else:
                safe_cfg[k] = v

        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "is_default": self.is_default,
            "active": self.active,
            "config": safe_cfg,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def config_json_raw(self):
        """config_json with the credentials readable. Only to send alerts, never for the API."""
        return vault.map_channel(self.config_json, self.id, vault.unseal)


vault.protect(Notification, "config_json", vault.map_channel, new_id=lambda: str(uuid.uuid4()))
