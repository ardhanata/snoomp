"""Push monitors: the monitored host calls us, so silence is the failure signal."""
import datetime
import math
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models.heartbeat import Heartbeat
from app.models.target import Target

#: Marks heartbeats that came from the host itself, not from the overdue check.
PUSH_RECEIVED_MSG = "Push heartbeat received"

_MIN_GRACE_SECONDS = 120


def grace_seconds(check_interval: Optional[int]) -> int:
    """How long a push monitor may stay silent: two intervals, at least two minutes."""
    return max(2 * (check_interval or 60), _MIN_GRACE_SECONDS)


def overdue_error(target: Target, db: Session, now: Optional[datetime.datetime] = None) -> Optional[str]:
    """Reason text when the host has been silent for too long, otherwise None."""
    now = now or datetime.datetime.utcnow()
    last_push = (
        db.query(Heartbeat.checked_at)
        .filter(Heartbeat.target_id == target.id, Heartbeat.msg == PUSH_RECEIVED_MSG)
        .order_by(Heartbeat.checked_at.desc())
        .limit(1)
        .scalar()
    )
    # updated_at restarts the clock for a monitor that was just created, edited or resumed.
    since = max((t for t in (last_push, target.updated_at) if t is not None), default=now)
    silent = (now - since).total_seconds()
    grace = grace_seconds(target.check_interval)
    if silent <= grace:
        return None
    return f"No push received for {int(silent)}s (limit {grace}s)"


def read_metric(payload: dict[str, Any], *names: str) -> Optional[float]:
    """First of `names` present in the payload as a finite number. Raises ValueError otherwise."""
    for name in names:
        value = payload.get(name)
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number") from None
        if not math.isfinite(number):
            raise ValueError(f"{name} must be a number")
        return number
    return None
