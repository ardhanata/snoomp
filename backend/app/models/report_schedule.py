import datetime
import uuid

from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, String

from app.database import Base


class ReportSchedule(Base):
    """Recurring emailed PDF report definition."""
    __tablename__ = "report_schedules"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    report_type = Column(String, nullable=False)  # fleet, executive, monitor, utilization, hcp_cluster, hcp_tenant
    target_id = Column(String, nullable=True)
    hcp_id = Column(String, nullable=True)
    tenant_name = Column(String, nullable=True)
    period = Column(String, nullable=False, default="24h")  # 24h, 7d, 30d, 90d
    frequency = Column(String, nullable=False, default="daily")  # daily, weekly, monthly
    day_of_week = Column(Integer, nullable=True)  # 0-6 (Mon-Sun)
    day_of_month = Column(Integer, nullable=True)  # 1-28
    hour_wib = Column(Integer, nullable=False, default=7)  # 0-23
    recipients = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    last_run_at = Column(DateTime, nullable=True)
    last_status = Column(String, nullable=True)
    last_error = Column(String, nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
        nullable=False,
    )

    def to_dict(self) -> dict:
        def _iso(val):
            return val.isoformat() + "Z" if val is not None else None

        return {
            "id": self.id,
            "name": self.name,
            "report_type": self.report_type,
            "target_id": self.target_id,
            "hcp_id": self.hcp_id,
            "tenant_name": self.tenant_name,
            "period": self.period,
            "frequency": self.frequency,
            "day_of_week": self.day_of_week,
            "day_of_month": self.day_of_month,
            "hour_wib": self.hour_wib,
            "recipients": list(self.recipients or []),
            "enabled": bool(self.enabled),
            "last_run_at": _iso(self.last_run_at),
            "last_status": self.last_status,
            "last_error": self.last_error,
            "created_by": self.created_by,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }
