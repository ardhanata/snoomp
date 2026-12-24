from sqlalchemy import Column, DateTime, Float, Integer, String

from app.database import Base


class HeartbeatHour(Base):
    """
    Checks of one monitor in one hour (UTC), counted from the heartbeats.

    A month of one fleet is millions of heartbeats but only some ten thousand of these rows, so
    pages can show 90 days without reading the heartbeats.
    """
    __tablename__ = "heartbeat_hours"

    target_id = Column(String, primary_key=True)
    hour = Column(DateTime, primary_key=True, index=True)
    checks = Column(Integer, nullable=False)
    down = Column(Integer, nullable=False)
    #: warning, degraded and critical: the monitor answered, but a limit was crossed
    warn = Column(Integer, nullable=False)
    ms_sum = Column(Float, nullable=False)
    ms_count = Column(Integer, nullable=False)
