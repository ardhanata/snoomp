"""Links from an alert back to the page in Snoomp that shows the problem."""
import logging
import os
from typing import Optional
from urllib.parse import quote, urlsplit

logger = logging.getLogger(__name__)


def base_url() -> Optional[str]:
    """Address of Snoomp as people open it. From Preferences, else APP_URL; None if neither is set."""
    try:
        from app.services.settings_store import get_section
        address = get_section("defaults").get("public_url")
    except Exception as exc:  # noqa: BLE001 — an alert without a link is better than no alert
        logger.warning("Could not read the address of Snoomp: %s", exc)
        address = None
    address = (address or "").strip().rstrip("/")
    if address:
        return address
    # The example .env has localhost, which opens nothing on the computer of the reader.
    address = os.getenv("APP_URL", "").strip().rstrip("/")
    return None if urlsplit(address).hostname in (None, "localhost", "127.0.0.1", "::1") else address


def monitor_url(target_id: str) -> Optional[str]:
    base = base_url()
    return f"{base}/?monitor={quote(str(target_id), safe='')}" if base else None


def hcp_url(hcp_id: str) -> Optional[str]:
    base = base_url()
    return f"{base}/?view=hcp&hcp={quote(str(hcp_id), safe='')}" if base else None
