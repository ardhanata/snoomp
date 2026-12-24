"""Watches the daily database backup that the `backup` container writes (scripts/db-backup.sh)."""
import datetime
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

DAILY_CHECK_HOUR = 6  # WIB, five hours after the backup
MAX_AGE = datetime.timedelta(hours=26)


def status(now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """The newest backup. `available` is False where the backup folder is not mounted."""
    folder = Path(os.getenv("SNOOMP_BACKUP_DIR") or "/app/backups")
    empty = {"available": False, "ok": False, "last_at": None, "size": None, "count": 0, "error": None}
    if not folder.is_dir():
        return empty
    try:
        files = [f.stat() for f in folder.glob("snoomp-*.dump")]
        failed = folder / "last-error.txt"
        error = failed.read_text(errors="replace").strip()[:300] if failed.is_file() else None
    except OSError as exc:
        return {**empty, "available": True, "error": f"The backup folder is not readable: {exc.strerror}"}
    if not files:
        return {**empty, "available": True, "error": error}
    newest = max(files, key=lambda f: f.st_mtime)
    last = datetime.datetime.fromtimestamp(newest.st_mtime, datetime.timezone.utc).replace(tzinfo=None)
    fresh = (now or datetime.datetime.utcnow()) - last <= MAX_AGE
    return {
        "available": True, "ok": fresh and not error, "last_at": last.isoformat() + "Z",
        "size": newest.st_size, "count": len(files), "error": error,
    }


def check_job() -> None:
    from app.database import SessionLocal
    from app.services.watchdog import send

    found = status()
    if not found["available"] or found["ok"]:
        return
    body = [
        f"Last backup: {found['last_at'][:16].replace('T', ' ')} UTC." if found["last_at"] else "There is no backup yet.",
        found["error"], "Look at: docker compose logs --tail 50 backup",
    ]
    db = SessionLocal()
    try:
        send(db, "warning", "⚠️ The daily database backup did not complete", "\n".join(filter(None, body)))
    except Exception:  # noqa: BLE001
        logger.exception("The backup warning could not be sent")
    finally:
        db.close()
