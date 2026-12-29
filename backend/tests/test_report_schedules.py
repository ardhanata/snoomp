import datetime
import email
import ssl
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.security import get_current_user
from app.database import Base, get_db
from app.models.report_schedule import ReportSchedule
from app.models.target import Target
from app.models.user import User
from app.routes import report_schedules as route_mod
from app.services import email_service, report_schedules


def _make_app_and_session(role: str = "admin"):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    user = User(id="u1", username="tester", role=role, hashed_password="x", is_active=True)

    app = FastAPI()
    app.include_router(route_mod.router)

    def _override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app), db, Session


def test_is_due_wib_daily_weekly_monthly_and_idempotency():
    # 2026-12-28 00:00 UTC == 2026-12-28 07:00 WIB (Monday, weekday=0, day=28)
    now_utc = datetime.datetime(2026, 12, 28, 0, 5)

    daily = ReportSchedule(name="d", report_type="fleet", period="24h", frequency="daily", hour_wib=7, recipients=["a@example.com"], enabled=True)
    assert report_schedules.is_due(daily, now_utc) is True
    assert report_schedules.is_due(daily, datetime.datetime(2026, 12, 28, 1, 0)) is False

    # Already ran today in WIB
    daily.last_run_at = datetime.datetime(2026, 12, 27, 23, 30)  # 2026-12-28 06:30 WIB
    assert report_schedules.is_due(daily, now_utc) is False

    # Disabled never runs
    daily.last_run_at = None
    daily.enabled = False
    assert report_schedules.is_due(daily, now_utc) is False

    weekly = ReportSchedule(name="w", report_type="fleet", period="7d", frequency="weekly", day_of_week=0, hour_wib=7, recipients=["a@example.com"], enabled=True)
    assert report_schedules.is_due(weekly, now_utc) is True
    weekly.day_of_week = 1
    assert report_schedules.is_due(weekly, now_utc) is False

    monthly = ReportSchedule(name="m", report_type="executive", period="30d", frequency="monthly", day_of_month=28, hour_wib=7, recipients=["a@example.com"], enabled=True)
    assert report_schedules.is_due(monthly, now_utc) is True
    monthly.day_of_month = 1
    assert report_schedules.is_due(monthly, now_utc) is False


@pytest.mark.parametrize("role", ["viewer", "editor"])
def test_report_schedules_require_admin(role):
    client, db, _ = _make_app_and_session(role=role)
    try:
        assert client.get("/api/report-schedules").status_code == 403
        assert client.post(
            "/api/report-schedules",
            json={"name": "Daily", "report_type": "fleet", "period": "24h", "frequency": "daily", "hour_wib": 7, "recipients": ["ops@example.com"]},
        ).status_code == 403
        assert client.delete("/api/report-schedules/missing").status_code == 403
        assert client.post("/api/report-schedules/missing/send-now").status_code == 403
    finally:
        db.close()


def test_report_schedules_crud_and_validation():
    client, db, _ = _make_app_and_session(role="admin")
    try:
        t = Target(id="t1", name="Web01", type="http", host="example.com", check_interval=60, enabled=True, config_json={})
        db.add(t)
        db.commit()

        # Invalid email / newline injection rejected
        bad = client.post(
            "/api/report-schedules",
            json={"name": "Bad", "report_type": "fleet", "period": "24h", "frequency": "daily", "hour_wib": 7, "recipients": ["ops@example.com\r\nBcc: evil@x.com"]},
        )
        assert bad.status_code == 422

        # Executive rejects 24h period
        bad_exec = client.post(
            "/api/report-schedules",
            json={"name": "Exec", "report_type": "executive", "period": "24h", "frequency": "daily", "hour_wib": 7, "recipients": ["ops@example.com"]},
        )
        assert bad_exec.status_code == 422

        # Missing target returns 404
        missing_target = client.post(
            "/api/report-schedules",
            json={"name": "Mon", "report_type": "monitor", "target_id": "nope", "period": "7d", "frequency": "daily", "hour_wib": 7, "recipients": ["ops@example.com"]},
        )
        assert missing_target.status_code == 404

        created = client.post(
            "/api/report-schedules",
            json={"name": "Morning Fleet", "report_type": "monitor", "target_id": "t1", "period": "7d", "frequency": "weekly", "day_of_week": 1, "hour_wib": 8, "recipients": ["Ops@Example.com", "ops@example.com"]},
        )
        assert created.status_code == 201
        data = created.json()
        assert data["recipients"] == ["ops@example.com"]
        sid = data["id"]

        listed = client.get("/api/report-schedules")
        assert listed.status_code == 200
        assert len(listed.json()["schedules"]) == 1

        updated = client.put(
            f"/api/report-schedules/{sid}",
            json={"name": "Updated Fleet", "report_type": "fleet", "period": "24h", "frequency": "daily", "hour_wib": 9, "recipients": ["ops@example.com"], "enabled": False},
        )
        assert updated.status_code == 200
        assert updated.json()["name"] == "Updated Fleet"
        assert updated.json()["target_id"] is None
        assert updated.json()["day_of_week"] is None

        deleted = client.delete(f"/api/report-schedules/{sid}")
        assert deleted.status_code == 204
    finally:
        db.close()


def test_send_email_with_attachment_tls_and_sanitization(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_FROM", "snoomp@example.com")
    monkeypatch.setenv("SMTP_TLS", "true")

    sent_messages = []
    mock_server = MagicMock()
    mock_server.__enter__.return_value = mock_server
    mock_server.send_message.side_effect = lambda msg, *_args, **_kwargs: sent_messages.append(msg)

    with patch("smtplib.SMTP", return_value=mock_server):
        ok = email_service.send_email_with_attachment(
            recipients=["ops@example.com"],
            subject="Daily\r\nInjected Subject",
            body="Report attached.",
            attachment_bytes=b"%PDF-1.4\nfake",
            attachment_filename="../evil name?.pdf",
        )

    assert ok is True
    assert mock_server.starttls.called
    tls_ctx = mock_server.starttls.call_args.kwargs["context"]
    assert isinstance(tls_ctx, ssl.SSLContext)
    assert tls_ctx.verify_mode == ssl.CERT_REQUIRED
    assert tls_ctx.check_hostname is True
    assert tls_ctx.minimum_version == ssl.TLSVersion.TLSv1_2

    msg = email.message_from_bytes(sent_messages[0].as_bytes())
    assert "\r" not in msg["Subject"] and "\n" not in msg["Subject"]
    parts = [p for p in msg.walk() if p.get_content_disposition() == "attachment"]
    assert len(parts) == 1
    assert "/" not in parts[0].get_filename()
    assert parts[0].get_filename().endswith(".pdf")


@pytest.mark.parametrize("report_type,period", [("fleet", "24h"), ("executive", "7d"), ("monitor", "7d"), ("utilization", "7d")])
def test_deliver_scheduled_report_builds_real_pdf(report_type, period):
    _, db, _ = _make_app_and_session(role="admin")
    try:
        t = Target(id="t1", name="App01", type="http", host="example.com", check_interval=60, enabled=True, config_json={})
        db.add(t)
        s = ReportSchedule(
            id=f"s-{report_type}",
            name=f"Test {report_type}",
            report_type=report_type,
            target_id="t1" if report_type in ("monitor", "utilization") else None,
            period=period,
            frequency="daily",
            hour_wib=7,
            recipients=["ops@example.com"],
            enabled=True,
        )
        db.add(s)
        db.commit()

        captured = {}

        def _fake_send(recipients, subject, body, attachment_bytes, attachment_filename):
            captured["bytes"] = attachment_bytes
            captured["filename"] = attachment_filename
            captured["recipients"] = recipients
            return True

        with patch.object(report_schedules, "send_email_with_attachment", side_effect=_fake_send):
            res = report_schedules.deliver_scheduled_report(db, s.id)

        assert res["ok"] is True
        assert captured["bytes"].startswith(b"%PDF-")
        assert captured["filename"].endswith(".pdf")
        db.refresh(s)
        assert s.last_status == "ok"
        assert s.last_error is None
    finally:
        db.close()


@pytest.mark.parametrize("failure", [None, RuntimeError("refused")])
def test_a_report_sent_by_hand_does_not_replace_the_scheduled_one(monkeypatch, failure):
    """A test in the morning made the scheduled report skip that day, and a monthly one the whole month."""
    client, db, session = _make_app_and_session(role="admin")
    try:
        s = ReportSchedule(id="s", name="Fleet", report_type="fleet", period="24h", frequency="daily", hour_wib=7,
                           recipients=["ops@example.com"], enabled=True)
        db.add(s)
        db.commit()
        sent = []

        def send(**mail):
            sent.append(mail)
            if failure:
                raise failure

        monkeypatch.setattr(report_schedules, "send_email_with_attachment", send)
        monkeypatch.setattr("app.routes.report_schedules.SessionLocal", session)
        answer = client.post("/api/report-schedules/s/send-now")
        assert (answer.status_code, len(sent)) == (502 if failure else 200, 1)
        db.refresh(s)
        assert (s.last_run_at, s.last_status, s.last_error) == (None, None, None)
        now = datetime.datetime.utcnow()
        s.hour_wib = (now + datetime.timedelta(hours=7)).hour
        assert report_schedules.is_due(s, now)
    finally:
        db.close()


def test_deliver_scheduled_report_records_sanitized_error():
    _, db, _ = _make_app_and_session(role="admin")
    try:
        s = ReportSchedule(
            id="s-err",
            name="Err Fleet",
            report_type="fleet",
            period="24h",
            frequency="daily",
            hour_wib=7,
            recipients=["ops@example.com"],
            enabled=True,
        )
        db.add(s)
        db.commit()

        with patch.object(
            report_schedules,
            "send_email_with_attachment",
            side_effect=RuntimeError("failed contacting https://secret-token@smtp.example.com?password=abc"),
        ):
            res = report_schedules.deliver_scheduled_report(db, s.id)

        assert res["ok"] is False
        assert "secret-token" not in res["error"]
        assert "password=abc" not in res["error"]
        db.refresh(s)
        assert s.last_status == "error"
        assert s.last_error is not None
    finally:
        db.close()
