import asyncio
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.auth.security import require_admin
from app.database import SessionLocal, get_db
from app.models.hcp import HcpTenant
from app.models.report_schedule import ReportSchedule
from app.models.target import Target
from app.models.user import User
from app.services.email_service import _EMAIL_RE, is_smtp_configured
from app.services.report_schedules import EXECUTIVE_PERIODS, deliver_scheduled_report

router = APIRouter(prefix="/api/report-schedules", tags=["Report Schedules"])


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


class ReportScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    report_type: Literal["fleet", "executive", "monitor", "utilization", "hcp_cluster", "hcp_tenant"]
    target_id: Optional[str] = None
    hcp_id: Optional[str] = None
    tenant_name: Optional[str] = Field(default=None, max_length=128)
    period: Literal["24h", "7d", "30d", "90d"] = "24h"
    frequency: Literal["daily", "weekly", "monthly"] = "daily"
    day_of_week: Optional[int] = Field(default=None, ge=0, le=6)
    day_of_month: Optional[int] = Field(default=None, ge=1, le=28)
    hour_wib: int = Field(default=7, ge=0, le=23)
    recipients: List[str] = Field(min_length=1, max_length=20)
    enabled: bool = True

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if _has_control_chars(value):
                raise ValueError("Name must not contain control characters.")
        return value

    @field_validator("target_id", "hcp_id", "tenant_name", mode="before")
    @classmethod
    def _clean_optional_text(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if _has_control_chars(value):
                raise ValueError("Field must not contain control characters.")
            return value or None
        return value

    @field_validator("recipients")
    @classmethod
    def _clean_recipients(cls, values: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen: set[str] = set()
        for raw in values:
            if not isinstance(raw, str) or _has_control_chars(raw):
                raise ValueError("Invalid recipient email.")
            addr = raw.strip().lower()
            if not addr:
                continue
            if len(addr) > 254 or any(ch.isspace() for ch in addr) or not _EMAIL_RE.match(addr):
                raise ValueError(f"Invalid recipient email: {addr}")
            if addr not in seen:
                seen.add(addr)
                cleaned.append(addr)
        if not cleaned:
            raise ValueError("Enter at least one valid recipient email.")
        if len(cleaned) > 20:
            raise ValueError("At most 20 recipients are allowed.")
        return cleaned

    @model_validator(mode="after")
    def _validate_combinations(self):
        if self.frequency == "weekly" and self.day_of_week is None:
            raise ValueError("day_of_week is required for weekly schedules.")
        if self.frequency == "monthly" and self.day_of_month is None:
            raise ValueError("day_of_month is required for monthly schedules.")
        if self.report_type == "executive" and self.period not in EXECUTIVE_PERIODS:
            raise ValueError("Executive reports require period 7d, 30d, or 90d.")
        if self.report_type in ("monitor", "utilization") and not self.target_id:
            raise ValueError("target_id is required for monitor and utilization reports.")
        if self.report_type in ("hcp_cluster", "hcp_tenant") and not self.hcp_id:
            raise ValueError("hcp_id is required for HCP reports.")
        return self


def _verify_references(db: Session, payload: ReportScheduleIn) -> None:
    if payload.report_type in ("monitor", "utilization"):
        if not db.query(Target.id).filter_by(id=payload.target_id).first():
            raise HTTPException(status_code=404, detail="Target not found.")
    elif payload.report_type in ("hcp_cluster", "hcp_tenant"):
        if not db.query(HcpTenant.id).filter_by(id=payload.hcp_id).first():
            raise HTTPException(status_code=404, detail="HCP endpoint not found.")


def _apply_payload(schedule: ReportSchedule, payload: ReportScheduleIn) -> None:
    schedule.name = payload.name
    schedule.report_type = payload.report_type
    schedule.target_id = payload.target_id if payload.report_type in ("monitor", "utilization") else None
    schedule.hcp_id = payload.hcp_id if payload.report_type in ("hcp_cluster", "hcp_tenant") else None
    schedule.tenant_name = payload.tenant_name if payload.report_type == "hcp_tenant" else None
    schedule.period = payload.period
    schedule.frequency = payload.frequency
    schedule.day_of_week = payload.day_of_week if payload.frequency == "weekly" else None
    schedule.day_of_month = payload.day_of_month if payload.frequency == "monthly" else None
    schedule.hour_wib = payload.hour_wib
    schedule.recipients = payload.recipients
    schedule.enabled = payload.enabled


def _run_send_in_thread(schedule_id: str) -> dict:
    # Request-scoped SQLAlchemy sessions cannot cross threads safely.
    worker_db = SessionLocal()
    try:
        return deliver_scheduled_report(worker_db, schedule_id, by_hand=True)
    finally:
        worker_db.close()


@router.get("", dependencies=[Depends(require_admin)])
@router.get("/", dependencies=[Depends(require_admin)], include_in_schema=False)
def list_report_schedules(db: Session = Depends(get_db)):
    rows = db.query(ReportSchedule).order_by(ReportSchedule.created_at.desc(), ReportSchedule.name.asc()).all()
    return {"schedules": [row.to_dict() for row in rows], "smtp_configured": is_smtp_configured()}


@router.post("", status_code=status.HTTP_201_CREATED)
@router.post("/", status_code=status.HTTP_201_CREATED, include_in_schema=False)
def create_report_schedule(
    payload: ReportScheduleIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _verify_references(db, payload)
    schedule = ReportSchedule(created_by=user.username)
    _apply_payload(schedule, payload)
    db.add(schedule)
    db.commit()
    db.refresh(schedule)
    return schedule.to_dict()


@router.put("/{schedule_id}", dependencies=[Depends(require_admin)])
def update_report_schedule(
    schedule_id: str,
    payload: ReportScheduleIn,
    db: Session = Depends(get_db),
):
    schedule = db.query(ReportSchedule).filter_by(id=schedule_id).first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Report schedule not found.")
    _verify_references(db, payload)
    _apply_payload(schedule, payload)
    db.commit()
    db.refresh(schedule)
    return schedule.to_dict()


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_admin)])
def delete_report_schedule(schedule_id: str, db: Session = Depends(get_db)):
    schedule = db.query(ReportSchedule).filter_by(id=schedule_id).first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Report schedule not found.")
    db.delete(schedule)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{schedule_id}/send-now", dependencies=[Depends(require_admin)])
async def send_report_schedule_now(schedule_id: str, db: Session = Depends(get_db)):
    exists = db.query(ReportSchedule.id).filter_by(id=schedule_id).first()
    if not exists:
        raise HTTPException(status_code=404, detail="Report schedule not found.")
    result = await asyncio.to_thread(_run_send_in_thread, schedule_id)
    if not result.get("ok"):
        raise HTTPException(
            status_code=502,
            detail=result.get("error") or "Failed to send scheduled report.",
        )
    return result
