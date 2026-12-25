"""Warns before the certificate of an HTTPS monitor expires. An expired one makes the monitor go down by itself."""
import datetime
import logging
from typing import Dict, Optional

from sqlalchemy.orm import Session

from app.models.certificate import CertificateWarning
from app.models.metrics import SystemMetrics
from app.models.target import Target
from app.services.links import monitor_url
from app.services.watchdog import send

logger = logging.getLogger(__name__)

#: A warning goes out when this many days or fewer remain.
LIMITS = (30, 7)
DAILY_HOUR = 8  # WIB
_READ_WITHIN = datetime.timedelta(days=1)


def limit_for(days: int) -> Optional[int]:
    return min((limit for limit in LIMITS if days <= limit), default=None)


def days_left(db: Session, now: datetime.datetime) -> Dict[str, int]:
    """Days until the certificate expires, for each enabled HTTPS monitor whose certificate was read lately."""
    cutoff = (
        now.astimezone(datetime.timezone.utc).replace(tzinfo=None) - _READ_WITHIN
        if now.tzinfo else now - _READ_WITHIN
    )
    found = {}
    for target in db.query(Target).filter(Target.enabled.is_(True), Target.type == "http"):
        details = (
            db.query(SystemMetrics.details_json)
            .filter(SystemMetrics.target_id == target.id, SystemMetrics.checked_at >= cutoff)
            .order_by(SystemMetrics.checked_at.desc()).limit(1).scalar()
        )
        days = (details or {}).get("ssl_expiry_days")
        if isinstance(days, int):
            found[target.id] = days
    return found


def check(db: Session, now: Optional[datetime.datetime] = None) -> int:
    """Send one message about every certificate that crossed a limit. Returns how many it names."""
    left = days_left(db, now or datetime.datetime.now(datetime.timezone.utc))
    warned = {row.target_id: row for row in db.query(CertificateWarning)}
    due = []
    for target_id, days in left.items():
        limit, row = limit_for(days), warned.get(target_id)
        if limit is None:
            if row:
                db.delete(row)  # renewed
        elif row is None or limit < row.days:
            due.append((days, target_id, limit))
    if due:
        due.sort()
        names = dict(db.query(Target.id, Target.name))
        lines = []
        for days, target_id, _ in due:
            link = monitor_url(target_id)
            lines.append(f"{names[target_id]}: {days} {'day' if days == 1 else 'days'} left" + (f" ({link})" if link else ""))
        title = "⚠️ A certificate expires soon" if len(due) == 1 else f"⚠️ {len(due)} certificates expire soon"
        if send(db, "warning", title, "\n".join(lines), subject="Certificates", kind="certificate"):
            for _, target_id, limit in due:
                db.merge(CertificateWarning(target_id=target_id, days=limit))
        else:
            # Not stored, so the next daily run tries again.
            logger.error("The certificate warning reached no channel. Set a default notification channel.")
    db.commit()
    return len(due)


def check_job() -> None:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        check(db)
    except Exception:  # noqa: BLE001 — a failed run must not stop the scheduler
        logger.exception("The certificate check failed")
    finally:
        db.close()
