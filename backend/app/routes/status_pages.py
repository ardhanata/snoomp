import datetime
import time
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from typing import List, Optional
from pydantic import BaseModel

from app.database import get_db
from app.models.status_page import StatusPage
from app.models.target import Target, normalize_tags
from app.auth.security import require_viewer, require_editor, get_current_user
from app.services import history, maintenance
from app.services.dashboard import recent_heartbeats, uptime_24h

router = APIRouter(prefix="/api/status-pages", tags=["Status Pages"])


class StatusPageCreate(BaseModel):
    name: str
    slug: str
    description: Optional[str] = None
    monitor_ids: List[str] = []
    is_public: bool = True
    logo_url: Optional[str] = None
    custom_css: Optional[str] = None

class StatusPageUpdate(StatusPageCreate):
    pass


@router.get("/", dependencies=[Depends(require_viewer)])
def list_status_pages(db: Session = Depends(get_db)):
    """List all status pages."""
    pages = db.query(StatusPage).all()
    return [p.to_dict() for p in pages]


@router.post("/", dependencies=[Depends(require_editor)])
def create_status_page(payload: StatusPageCreate, db: Session = Depends(get_db)):
    """Create a new status page."""
    # Check slug uniqueness
    existing = db.query(StatusPage).filter_by(slug=payload.slug).first()
    if existing:
        raise HTTPException(status_code=409, detail=f"Another status page uses the slug '{payload.slug}'.")

    page = StatusPage(
        name=payload.name,
        slug=payload.slug,
        description=payload.description,
        monitor_ids=payload.monitor_ids,
        is_public=payload.is_public,
        logo_url=payload.logo_url,
        custom_css=payload.custom_css,
    )
    db.add(page)
    db.commit()
    db.refresh(page)
    return page.to_dict()


@router.put("/{page_id}", dependencies=[Depends(require_editor)])
def update_status_page(page_id: str, payload: StatusPageUpdate, db: Session = Depends(get_db)):
    """Update an existing status page."""
    page = db.query(StatusPage).filter_by(id=page_id).first()
    if not page:
        raise HTTPException(status_code=404, detail="Status page not found.")

    # Check slug uniqueness (excluding self)
    conflict = db.query(StatusPage).filter(StatusPage.slug == payload.slug, StatusPage.id != page_id).first()
    if conflict:
        raise HTTPException(status_code=409, detail=f"Another status page uses the slug '{payload.slug}'.")

    page.name = payload.name
    page.slug = payload.slug
    page.description = payload.description
    page.monitor_ids = payload.monitor_ids
    page.is_public = payload.is_public
    page.logo_url = payload.logo_url
    page.custom_css = payload.custom_css
    page.updated_at = datetime.datetime.utcnow()

    db.commit()
    db.refresh(page)
    return page.to_dict()


@router.delete("/{page_id}", dependencies=[Depends(require_editor)])
def delete_status_page(page_id: str, db: Session = Depends(get_db)):
    """Delete a status page."""
    page = db.query(StatusPage).filter_by(id=page_id).first()
    if not page:
        raise HTTPException(status_code=404, detail="Status page not found.")
    db.delete(page)
    db.commit()
    return {"detail": "Deleted."}


# The page is public and refreshes itself, so many visitors must not mean many identical queries.
# Only monitor data is kept: whether the page is public is checked on every request.
_PUBLIC_CACHE_SECONDS = 15
_public_cache: dict[tuple, tuple[float, list]] = {}


def _public_monitors(monitor_ids: List[str], db: Session) -> list:
    now = time.monotonic()
    key = tuple(monitor_ids)
    cached = _public_cache.get(key)
    if cached and now - cached[0] < _PUBLIC_CACHE_SECONDS:
        return cached[1]

    targets = {t.id: t for t in db.query(Target).filter(Target.id.in_(monitor_ids))}
    shown = [targets[mid] for mid in monitor_ids if mid in targets]
    ids = [t.id for t in shown]
    recent = recent_heartbeats(db, ids)
    uptime = uptime_24h(db, ids)
    moment = datetime.datetime.utcnow()
    planned = {t for w in maintenance.windows(db, moment, moment) if w.starts_at <= moment for t in w.targets}
    monitors = []
    for target in shown:
        beats = recent.get(target.id, [])
        latest = beats[0] if beats else None
        monitors.append({
            "id": target.id,
            "name": target.name,
            "type": target.type,
            "tags": normalize_tags(target.tags),
            # F10: host intentionally omitted — internal IPs must not leak to public pages
            "status": "paused" if not target.enabled else "maintenance" if target.id in planned
            else latest.status if latest else "unknown",
            "response_time_ms": latest.response_time_ms if latest else 0,
            "uptime_24h": uptime.get(target.id, 0.0),
            "recent_heartbeats": [
                {"status": h.status, "checked_at": h.checked_at.isoformat() + "Z"}
                for h in reversed(beats)
            ],
        })

    for old in [k for k, (at, _) in list(_public_cache.items()) if now - at >= _PUBLIC_CACHE_SECONDS]:
        _public_cache.pop(old, None)
    _public_cache[key] = (now, monitors)
    return monitors


#: Days of history on a public page, and days of the outage list.
_HISTORY_DAYS = 90
_OUTAGE_DAYS = 14
#: How far ahead a public page announces maintenance
_MAINTENANCE_DAYS = 14


def _public_history(monitor_ids: List[str], db: Session) -> dict:
    """Availability per day and the outages. Only outages: a full disk is not news for the public."""
    def load() -> dict:
        now = datetime.datetime.utcnow()
        today = (now + history.WIB).replace(hour=0, minute=0, second=0, microsecond=0) - history.WIB
        start = today - datetime.timedelta(days=_HISTORY_DAYS - 1)
        found = history.buckets(db, start, 86400, _HISTORY_DAYS, monitor_ids)
        since = today - datetime.timedelta(days=_OUTAGE_DAYS - 1)
        return {
            "start": start.isoformat() + "Z",
            "days": {
                target: {
                    "down": item["down"], "warn": item["warn"],
                    "planned": item["planned"],
                    "uptime": round((1 - item["failed"] / item["checks"]) * 100, 2) if item["checks"] else None,
                } for target, item in found.items()
            },
            "outage_days": _OUTAGE_DAYS,
            "outages": [
                {k: v for k, v in p.items() if k != "cause"}  # the cause is for the team, not for the public
                for p in history.problems(db, since, monitor_ids) if p["status"] == "down"
            ],
            "maintenance": [
                {"id": w.id, "reason": w.reason, "target_ids": [m for m in monitor_ids if m in w.targets],
                 "starts_at": w.starts_at.isoformat() + "Z", "ends_at": w.ends_at.isoformat() + "Z"}
                for w in maintenance.windows(db, now, now + datetime.timedelta(days=_MAINTENANCE_DAYS))
                if w.targets.intersection(monitor_ids)
            ],
        }

    return history.cached(("public", tuple(monitor_ids)), 60, load)


@router.get("/public")
def list_public_status_pages(db: Session = Depends(get_db)):
    """The public pages and how many of their services have a problem. No authentication required."""
    pages = db.query(StatusPage).filter_by(is_public=True).order_by(StatusPage.name).all()
    result = []
    for page in pages:
        states = [m["status"] for m in _public_monitors(page.monitor_ids or [], db) if m["status"] != "paused"]
        result.append({
            "name": page.name, "slug": page.slug, "description": page.description,
            "services": len(states),
            "down": states.count("down"),
            "degraded": sum(1 for s in states if s in history.WARN),
        })
    return {"pages": result}


@router.get("/public/{slug}")
def get_public_status_page(slug: str, db: Session = Depends(get_db)):
    """
    Public status page data — no authentication required.
    Returns page info plus current status of each selected monitor.
    """
    page = db.query(StatusPage).filter_by(slug=slug, is_public=True).first()
    if not page:
        raise HTTPException(status_code=404, detail="Status page not found.")

    monitors_data = _public_monitors(page.monitor_ids or [], db)

    return {
        "page": page.to_dict(),
        "monitors": monitors_data,
        "history": _public_history(page.monitor_ids or [], db),
        "generated_at": datetime.datetime.utcnow().isoformat() + "Z",
    }
