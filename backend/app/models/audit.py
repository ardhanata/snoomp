import datetime

from sqlalchemy import JSON, Column, DateTime, Integer, String

from app.database import Base


class AuditEntry(Base):
    """Who changed what. Entries are only added; the retention job deletes them after a year."""
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False, index=True)
    #: Username. The name stays when the account is deleted.
    actor = Column(String, nullable=False, index=True)
    ip = Column(String, nullable=True)
    action = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    object_id = Column(String, nullable=True)
    object_name = Column(String, nullable=False)
    #: [{"field", "old", "new"}], or {"field", "secret": true} without the values
    changes = Column(JSON, nullable=False, default=list)
