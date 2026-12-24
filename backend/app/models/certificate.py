from sqlalchemy import Column, Integer, String

from app.database import Base


class CertificateWarning(Base):
    """The last warning sent about the certificate of a monitor, so that each is sent once."""
    __tablename__ = "certificate_warnings"

    target_id = Column(String, primary_key=True)
    #: The limit in days that the warning was about
    days = Column(Integer, nullable=False)
