"""The change log, for administrators. It has no route that changes or deletes an entry."""
import csv
import datetime
import io
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import String, cast, or_
from sqlalchemy.orm import Session

from app import audit
from app.auth.security import require_admin
from app.database import get_db
from app.models.audit import AuditEntry

router = APIRouter(prefix="/api/audit", tags=["Change log"], dependencies=[Depends(require_admin)])

PAGE = 50
_LONGEST_EXPORT = 50_000
_WIB = datetime.timezone(datetime.timedelta(hours=7))


def _filtered(
    q: str = Query("", max_length=100), actor: str = Query("", max_length=100), kind: str = Query("", max_length=50),
    since: Optional[datetime.date] = None, until: Optional[datetime.date] = None, db: Session = Depends(get_db),
):
    """The entries that match. `since` and `until` are days in WIB, both included."""
    found = db.query(AuditEntry)
    if q.strip():
        text = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        found = found.filter(or_(*(c.ilike(text, escape="\\") for c in (
            AuditEntry.object_name, AuditEntry.actor, AuditEntry.ip, cast(AuditEntry.changes, String)))))
    if actor:
        found = found.filter(AuditEntry.actor == actor)
    if kind:
        found = found.filter(AuditEntry.object_type == kind)
    if since:
        found = found.filter(AuditEntry.at >= _midnight(since))
    if until and until < datetime.date.max:
        found = found.filter(AuditEntry.at < _midnight(until + datetime.timedelta(days=1)))
    return found.order_by(AuditEntry.id.desc())


def _midnight(day: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time(), _WIB).astimezone(datetime.timezone.utc).replace(tzinfo=None)


@router.get("")
def list_entries(before: Optional[int] = None, found=Depends(_filtered), db: Session = Depends(get_db)):
    """Newest first. `before` is the id of the last entry of the previous page."""
    if before is not None:
        found = found.filter(AuditEntry.id < before)
    rows: List[AuditEntry] = found.limit(PAGE + 1).all()
    return {
        "items": [{
            "id": e.id, "at": e.at.isoformat() + "Z", "actor": e.actor, "ip": e.ip, "action": e.action,
            "type": e.object_type, "object_id": e.object_id, "name": e.object_name, "changes": e.changes or [],
        } for e in rows[:PAGE]],
        "more": len(rows) > PAGE,
        "actors": sorted(a for (a,) in db.query(AuditEntry.actor).distinct()),
        "kinds": sorted(k for (k,) in db.query(AuditEntry.object_type).distinct()),
    }


def _text(value: Any) -> str:
    if value is None or value == "" or value == []:
        return "empty"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def _describe(entry: dict) -> str:
    if entry.get("secret"):
        return f"{entry['field']}: (not recorded)"
    if "old" not in entry:
        return f"{entry['field']}: {_text(entry.get('new'))}"
    return f"{entry['field']}: {_text(entry['old'])} -> {_text(entry.get('new'))}"


def _cell(value: Any) -> str:
    """A spreadsheet runs a cell that begins with one of these as a formula."""
    text = str(value or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/export")
def export_entries(found=Depends(_filtered), db: Session = Depends(get_db)):
    audit.record(db, "exported", "Change log", "Change log")
    db.commit()
    name = f"snoomp-change-log-{datetime.datetime.now(_WIB):%Y-%m-%d}.csv"

    def generate():
        out = io.StringIO()
        writer = csv.writer(out)
        # The mark makes Excel read the file as UTF-8.
        out.write("\ufeff")
        writer.writerow(["Time (WIB)", "User", "Address", "Action", "Type", "Name", "Changes"])
        yield out.getvalue()
        out.seek(0)
        out.truncate(0)
        for e in found.limit(_LONGEST_EXPORT).yield_per(1000):
            at = e.at.replace(tzinfo=datetime.timezone.utc).astimezone(_WIB)
            writer.writerow([at.strftime("%Y-%m-%d %H:%M:%S"), *map(_cell, (
                e.actor, e.ip, e.action, e.object_type, e.object_name, "; ".join(map(_describe, e.changes or []))))])
            yield out.getvalue()
            out.seek(0)
            out.truncate(0)

    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
