"""Imports every model, so that Base.metadata has all tables."""
from app.models import (  # noqa: F401
    audit, certificate, credential, hcp, hcp_stream, heartbeat, heartbeat_hour, incident, maintenance,
    metrics, notification, report_schedule, setting, status_page, target, user, vault_key,
)
