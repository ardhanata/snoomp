import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.security import get_current_user
from app.database import Base, get_db
from app.models.status_page import StatusPage
from app.models.user import User
from app.reports import build_fleet_report, build_hcp_cluster_report
from app.routes import settings as settings_routes
from app.routes import status_pages as status_pages_routes


def _png_data_uri(size=(16, 16), color=(37, 99, 235, 255)) -> str:
    buf = BytesIO()
    Image.new("RGBA", size, color).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _webp_data_uri(size=(16, 16), color=(16, 185, 129, 255)) -> str:
    buf = BytesIO()
    Image.new("RGBA", size, color).save(buf, format="WEBP")
    return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _make_client(role: str = "admin"):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    user = User(id="u1", username="admin", role=role, hashed_password="x", is_active=True)

    app = FastAPI()
    app.include_router(settings_routes.router)
    app.include_router(status_pages_routes.router)

    def _override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app), db


def test_appearance_settings_accept_valid_branding_and_tokens():
    client, db = _make_client()
    try:
        png = _png_data_uri()
        webp = _webp_data_uri()
        for logo in (png, webp, "https://example.com/logo.png", "/assets/logo.png", ""):
            res = client.put(
                "/api/settings/",
                json={
                    "appearance": {
                        "theme_preset": "noc-dark",
                        "brand_name": "Acme Ops",
                        "brand_logo": logo,
                        "accent_color": "#0EA5E9",
                        "up_color": "#22C55E",
                        "down_color": "#F87171",
                        "warn_color": "#FBBF24",
                    }
                },
            )
            assert res.status_code == 200, res.text
            app_cfg = res.json()["appearance"]
            assert app_cfg["theme_preset"] == "noc-dark"
            assert app_cfg["brand_name"] == "Acme Ops"
            assert app_cfg["accent_color"] == "#0ea5e9"
            assert app_cfg["brand_logo"] == logo
    finally:
        db.close()


@pytest.mark.parametrize(
    "bad_appearance",
    [
        {"theme_preset": "neon-rainbow"},
        {"brand_name": "<script>alert(1)</script>"},
        {"brand_name": "   "},
        {"brand_name": "x" * 41},
        {"brand_logo": "data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode()},
        {"brand_logo": "https://example.com/evil.svg"},
        {"brand_logo": "https://example.com/evil.svg?v=1"},
        {"brand_logo": "javascript:alert(1)"},
        {"brand_logo": "data:text/html;base64,PGh0bWw+"},
        {"brand_logo": "data:image/png;base64," + base64.b64encode(b"not-a-real-png").decode()},
        {"brand_logo": "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 66000).decode()},
        {"accent_color": "blue"},
        {"up_color": "#12345g"},
    ],
)
def test_appearance_settings_reject_unsafe_values(bad_appearance):
    client, db = _make_client()
    try:
        res = client.put("/api/settings/", json={"appearance": bad_appearance})
        assert res.status_code == 422, f"Expected 422 for {bad_appearance}, got {res.status_code}: {res.text}"
    finally:
        db.close()


def test_pdf_reports_render_with_custom_branding_and_png_or_webp_logo():
    for logo in (_png_data_uri(), _webp_data_uri(), ""):
        brand = {
            "brand_name": "Acme Monitor",
            "brand_logo": logo,
            "accent_color": "#0ea5e9",
        }
        fleet_pdf = build_fleet_report([], [], 99.9, "All monitors", period="the last 24 hours", brand=brand)
        assert fleet_pdf.startswith(b"%PDF-")

        hcp_meta = SimpleNamespace(name="Cluster1", host="hcp.example.com", port=9090, site="DC")
        hcp_data = {
            "status": "ok",
            "cluster": {"storage_used_formatted": "1.2 TB", "object_count": 4200},
            "tenants_summary": {"total_count": 1, "healthy_count": 1, "warning_count": 0, "critical_count": 0},
            "tenants": [{"name": "t1", "status": "ok", "storage_used_formatted": "1.2 TB", "object_count": 4200}],
            "namespaces": [],
        }
        hcp_pdf = build_hcp_cluster_report(hcp_meta, hcp_data, brand=brand)
        assert hcp_pdf.startswith(b"%PDF-")


def test_public_status_page_exposes_only_safe_branding():
    client, db = _make_client()
    try:
        client.put(
            "/api/settings/",
            json={
                "discord": {
                    "enabled": True,
                    "webhook_critical": "https://discord.com/api/webhooks/123456/secret-token",
                },
                "appearance": {
                    "theme_preset": "emerald",
                    "brand_name": "Status Co",
                    "brand_logo": _png_data_uri(),
                    "accent_color": "#10b981",
                },
            },
        )
        db.add(StatusPage(id="p1", name="Public", slug="main", monitor_ids=[], is_public=True))
        db.commit()

        idx = client.get("/api/status-pages/public")
        assert idx.status_code == 200
        body = idx.json()
        assert body["branding"]["brand_name"] == "Status Co"
        assert body["branding"]["theme_preset"] == "emerald"
        assert body["branding"]["accent_color"] == "#10b981"
        assert "webhook_critical" not in str(body)
        assert "secret-token" not in str(body)

        detail = client.get("/api/status-pages/public/main")
        assert detail.status_code == 200
        dbody = detail.json()
        assert dbody["branding"]["brand_name"] == "Status Co"
        assert "secret-token" not in str(dbody)
    finally:
        db.close()
