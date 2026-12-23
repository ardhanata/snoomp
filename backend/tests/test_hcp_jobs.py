"""One HCP endpoint that cannot be saved must not stop the others."""
import app.models.hcp_stream  # noqa: F401 — registers its tables
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.hcp import HcpTenant
from app.models.heartbeat import Heartbeat
from app.scheduler import runner


@pytest.mark.parametrize("job,function", [
    ("_poll_all_hcp_nodes", "fetch_hcp_node_statistics"), ("_run_all_hcp_probes", "run_all_synthetic_probes")])
def test_job_continues_after_a_failed_commit(monkeypatch, job, function):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    for name in ("first", "second"):
        db.add(HcpTenant(name=name, host="h", port=9090, tenant_name="t", username="u", password="p", enabled=True))
    db.commit()

    async def poll(endpoint, session):
        name = endpoint.name
        session.add(Heartbeat(target_id=None if name == "first" else name, status="up"))   # target_id is required
        session.commit()

    monkeypatch.setattr("app.database.SessionLocal", Session)
    monkeypatch.setattr(f"app.services.hcp_stream_service.{function}", poll)
    getattr(runner, job)()
    assert [h.target_id for h in db.query(Heartbeat)] == ["second"]
