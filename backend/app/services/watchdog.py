"""
Notices when Snoomp itself stops checking.

The worker once stopped for 33 days. Every monitor kept its last status, so the dashboard looked
healthy and no alert was sent. This runs in the API process, in its own thread, and delivers its
alerts directly, so it does not depend on the worker, the scheduler or Redis.
"""
import datetime
import logging
import threading
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.heartbeat import Heartbeat
from app.models.notification import Notification
from app.models.target import Target

logger = logging.getLogger(__name__)

CHECK_EVERY_SECONDS = 60
MIN_SILENCE = datetime.timedelta(minutes=5)
REMIND_EVERY = datetime.timedelta(hours=12)

_started_at = datetime.datetime.utcnow()


@dataclass
class Status:
    running: bool
    last_check: Optional[datetime.datetime] = None

    def to_dict(self) -> dict:
        return {
            "running": self.running,
            "last_check": self.last_check.isoformat() + "Z" if self.last_check else None,
        }


def status(db: Session, now: Optional[datetime.datetime] = None) -> Status:
    """Whether checks are still being recorded."""
    now = now or datetime.datetime.utcnow()
    # Push monitors are left out: the API records those, so they say nothing about the worker.
    checked = (Target.enabled.is_(True), func.lower(Target.type) != "push")
    shortest = db.query(func.min(Target.check_interval)).filter(*checked).scalar()
    if shortest is None:
        return Status(running=True)

    # Three missed rounds of the most frequent monitor, at least five minutes.
    allowed = max(MIN_SILENCE, datetime.timedelta(seconds=3 * shortest))
    last_check = (
        db.query(Heartbeat.checked_at)
        .filter(Heartbeat.target_id.in_(db.query(Target.id).filter(*checked)))
        .order_by(Heartbeat.checked_at.desc())
        .limit(1)
        .scalar()
    )
    # After a start, the first checks get the same time to arrive.
    since = max(last_check or _started_at, _started_at)
    return Status(running=now - since <= allowed, last_check=last_check)


def _wib(moment: datetime.datetime) -> str:
    return (moment + datetime.timedelta(hours=7)).strftime("%d %b %Y, %H:%M WIB")


def _send(db: Session, new_status: str, title: str, body: str) -> int:
    """Deliver to every default channel and the Discord integration. Returns how many accepted it."""
    from app.notifications import discord
    from app.services.notification_service import dispatch_notification

    delivered = 0
    channels = db.query(Notification).filter(Notification.is_default.is_(True), Notification.active.is_(True)).all()
    for channel in channels:
        try:
            if dispatch_notification(channel.type, channel.config_json_raw(), title, body, status=new_status):
                delivered += 1
        except Exception as exc:  # noqa: BLE001 — one broken channel must not silence the others
            logger.error("Watchdog alert via '%s' failed: %s", channel.name, exc)
    try:
        if discord.alerts_enabled() and discord.send_now([discord.DiscordAlert(
            target_name="Snoomp monitoring", host="snoomp", target_type="self-check",
            prev_status="up" if new_status == "down" else "down", new_status=new_status, error=body,
        )]):
            delivered += 1
    except Exception as exc:  # noqa: BLE001
        logger.error("Watchdog alert via Discord failed: %s", exc)
    return delivered


class Watchdog:
    def __init__(self) -> None:
        self.alerted_at: Optional[datetime.datetime] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def tick(self, db: Session, now: Optional[datetime.datetime] = None) -> None:
        now = now or datetime.datetime.utcnow()
        current = status(db, now)
        if current.running:
            if self.alerted_at is not None:
                self.alerted_at = None
                _send(db, "up", "✅ Snoomp is checking again", "Monitor checks have resumed.")
            return
        if self.alerted_at is not None and now - self.alerted_at < REMIND_EVERY:
            return

        last = _wib(current.last_check) if current.last_check else "never"
        logger.error("No monitor check is being recorded. Last check: %s", last)
        delivered = _send(
            db, "down", "🔴 Snoomp has stopped checking",
            f"No monitor check is being recorded. Last check: {last}.\n"
            "Statuses on the dashboard are out of date and outages are not reported.\n"
            "Look at the worker: docker compose ps; docker compose logs --tail 50 worker",
        )
        if delivered:
            self.alerted_at = now
        else:
            # Tried again on the next round.
            logger.error("The watchdog alert reached no channel. Set a default notification channel.")

    def _run(self) -> None:
        while not self._stop.wait(CHECK_EVERY_SECONDS):
            try:
                db = SessionLocal()
                try:
                    self.tick(db)
                finally:
                    db.close()
            except Exception:  # noqa: BLE001 — the watchdog must outlive any single failure
                logger.exception("Watchdog round failed")

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
