import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String

from app.database import Base


class Maintenance(Base):
    """Planned work. Checks of its monitors in this time do not count, and problems send no alert."""
    __tablename__ = "maintenance"

    id = Column(Integer, primary_key=True, autoincrement=True)
    reason = Column(String, nullable=False)
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False, index=True)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    #: Added by an administrator after the work began, with the explanation
    late = Column(Boolean, default=False, nullable=False)
    late_reason = Column(String, nullable=True)


class MaintenanceTarget(Base):
    __tablename__ = "maintenance_targets"

    maintenance_id = Column(Integer, primary_key=True)
    target_id = Column(String, primary_key=True, index=True)
