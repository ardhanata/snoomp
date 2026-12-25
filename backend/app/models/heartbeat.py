import datetime
from sqlalchemy import Column, String, Float, DateTime, BigInteger, Index, Integer
from app.database import Base

#: SQLite auto-assigns primary keys only for INTEGER PRIMARY KEY; BigInteger renders
#: as BIGINT and fails NOT NULL. Postgres still gets BIGSERIAL via the base type.
AutoBigInt = BigInteger().with_variant(Integer, "sqlite")


class Heartbeat(Base):
    __tablename__ = "heartbeats"

    id = Column(AutoBigInt, primary_key=True, autoincrement=True)
    target_id = Column(String, index=True, nullable=False)
    status = Column(String, nullable=False)  # up, down, degraded, maintenance, off
    response_time_ms = Column(Float, default=0.0)
    checked_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False, index=True)
    error = Column(String, nullable=True)
    msg = Column(String, nullable=True)

    # Composite index serves per-target reads ordered by checked_at; standalone
    # checked_at index serves fleet-wide SLA trend queries and retention pruning.
    __table_args__ = (
        Index("ix_heartbeats_target_checked", "target_id", "checked_at"),
    )

    def to_dict(self):
        return {
            "id": self.id,
            "target_id": self.target_id,
            "status": self.status,
            "response_time_ms": self.response_time_ms,
            "checked_at": self.checked_at.isoformat() + "Z" if self.checked_at else None,
            "error": self.error,
            "msg": self.msg
        }
