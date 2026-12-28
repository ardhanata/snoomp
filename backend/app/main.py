import os
import json
import logging
import asyncio
import time
import secrets
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app import vault
from app.database import init_db, SessionLocal, get_db
from app.services.dashboard import compile_initial_data
from app.models.user import User
from app.models.target import Target
from app.models.heartbeat import Heartbeat
from app.models.metrics import SystemMetrics
from app.models.status_page import StatusPage
from app.auth.security import get_password_hash
from app.redaction import TokenLogFilter, silence_request_urls
from app.services.watchdog import Watchdog
from app.scheduler import start_scheduler, stop_scheduler
from app.routes import auth, targets, dashboard
from app.routes import status_pages, settings, notifications, backup, reports, system, hcp, hcp_stream
from app.routes import audit as audit_routes, credentials, incidents, maintenance, report_schedules
from app import websockets
from app.coresystem import routes as coresystem_routes, service as coresystem_service

logging.basicConfig(level=logging.INFO)
silence_request_urls()
logger = logging.getLogger(__name__)


def _init_db_with_retry(max_retries: int = 10, base_delay: float = 2.0):
    """The database can start later than Snoomp. Another fault does not go away, so it stops the start."""
    for attempt in range(1, max_retries + 1):
        try:
            init_db()
            return
        except OperationalError as e:
            if attempt == max_retries:
                raise
            delay = min(base_delay * attempt, 15)
            logger.warning("Database not ready (attempt %d of %d): %s. Next attempt in %.0f s", attempt, max_retries, e, delay)
            time.sleep(delay)

@asynccontextmanager
async def lifespan(app: FastAPI):
    _init_db_with_retry()
    
    db = SessionLocal()
    try:
        vault.load(db)
        plain = sum(count["plain"] for count in vault.survey(db, None).values())
    except vault.VaultError as exc:
        logger.critical("Snoomp cannot start: %s", exc)
        raise
    finally:
        db.close()
    if plain:
        logger.warning("%d credentials are plain text in the database. Run: python -m app.vault encrypt-existing", plain)

    db = SessionLocal()
    try:
        user_count = db.query(User).count()
        admin_email = os.environ.get("SNOOMP_ADMIN_EMAIL", "").strip().lower() or None
        if user_count == 0:
            env_password = os.environ.get("SNOOMP_ADMIN_PASSWORD")
            from_env = bool(env_password)
            initial_password = env_password if from_env else secrets.token_urlsafe(16)
            admin_pwd = get_password_hash(initial_password)
            admin_user = User(
                username="admin",
                email=admin_email,
                hashed_password=admin_pwd,
                role="admin",
                is_active=True,
                password_temporary=not from_env,
            )
            db.add(admin_user)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                logger.info("Admin account already created by another worker")
            else:
                print(f"\n{'='*60}")
                print("  SNOOMP FIRST-RUN: Admin account created")
                print("  Username: admin")
                if from_env:
                    print("  Password: initialized from SNOOMP_ADMIN_PASSWORD")
                else:
                    # Print generated password once to stdout, never to logger.
                    print(f"  Password: {initial_password}")
                if admin_email:
                    print(f"  Email: {admin_email}")
                if not from_env:
                    print("  Change this password immediately after first login.")
                print(f"{'='*60}\n")
                if from_env:
                    logger.info("Default admin user created from SNOOMP_ADMIN_PASSWORD")
                else:
                    logger.info("Default admin user created (password printed to stdout)")
        elif admin_email:
            admin_user = db.query(User).filter(User.username == "admin", User.email == None).first()
            if admin_user:
                admin_user.email = admin_email
                db.commit()
                logger.info("Admin email updated from SNOOMP_ADMIN_EMAIL")
    finally:
        db.close()
        
    app.state.scheduler = start_scheduler()
    
    # Core System TV dashboard (AppMan collector). Never fatal; disabled without APPMAN_APIKEY.
    coresystem_service.start()

    listener_task = asyncio.create_task(websockets.redis_listener())

    # Alerts when checks stop, without help from the worker or Redis
    self_check = Watchdog()
    self_check.start()
    
    yield
    
    self_check.stop()
    stop_scheduler(app.state.scheduler)
    listener_task.cancel()
    try:
        await listener_task
    except asyncio.CancelledError:
        pass

def get_app_version() -> str:
    """Read the version baked into the image at /VERSION (see Dockerfile)."""
    for vf in ("/VERSION", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "VERSION")):
        try:
            with open(vf, "r") as f:
                return f.read().strip()
        except OSError:
            continue
    return "unknown"

# Reset links and WebSocket sign-in carry tokens in the URL; keep them out of the server log.
for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(TokenLogFilter())

# Interactive API docs (/docs, /redoc, /openapi.json) are off unless SNOOMP_API_DOCS=true:
# in production they only map the API for whoever finds them.
_api_docs = os.getenv("SNOOMP_API_DOCS", "false").lower() == "true"
app = FastAPI(
    title="Snoomp API",
    description="Enterprise Health & Resource Monitoring Tool API",
    version=get_app_version(),
    lifespan=lifespan,
    docs_url="/docs" if _api_docs else None,
    redoc_url="/redoc" if _api_docs else None,
    openapi_url="/openapi.json" if _api_docs else None,
)

_BODY_LIMIT_DEFAULT = 2 * 1024 * 1024
_BODY_LIMIT_PUSH = 64 * 1024
_BODY_LIMIT_BACKUP_IMPORT = 120 * 1024 * 1024


class _BodyTooLarge(BaseException):
    pass


def _body_limit_for_path(path: str) -> int:
    if path.startswith("/api/dashboard/push/"):
        return _BODY_LIMIT_PUSH
    if path == "/api/backup/import":
        return _BODY_LIMIT_BACKUP_IMPORT
    return _BODY_LIMIT_DEFAULT


class RequestBodyLimitMiddleware:
    """Enforce per-path request body byte limits without buffering."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = _body_limit_for_path(scope.get("path", ""))
        headers = scope.get("headers") or ()
        content_length_values = [v for k, v in headers if k.lower() == b"content-length"]
        if content_length_values:
            try:
                parsed_lengths = {int(v.decode("latin-1").strip()) for v in content_length_values}
                if len(parsed_lengths) != 1:
                    raise ValueError("conflicting content-length headers")
                declared = next(iter(parsed_lengths))
                if declared < 0:
                    raise ValueError("negative content-length")
            except (ValueError, UnicodeDecodeError):
                response = JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
                await response(scope, receive, send)
                return
            if declared > limit:
                response = JSONResponse(status_code=413, content={"detail": "Request body too large."})
                await response(scope, receive, send)
                return

        total_bytes = 0
        response_started = False

        async def send_wrapper(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        async def receive_wrapper():
            nonlocal total_bytes
            message = await receive()
            if message["type"] == "http.request":
                total_bytes += len(message.get("body", b""))
                if total_bytes > limit:
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, receive_wrapper, send_wrapper)
        except _BodyTooLarge:
            if not response_started:
                response = JSONResponse(status_code=413, content={"detail": "Request body too large."})
                await response(scope, receive, send)


# Added before CORS and security headers so Starlette wraps 413/400 replies with both.
app.add_middleware(RequestBodyLimitMiddleware)

# CORS: explicit origin allowlist from environment, not wildcard.
_allowed_origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://localhost:8008").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(auth.router)
app.include_router(targets.router)
app.include_router(dashboard.router)
app.include_router(status_pages.router)
app.include_router(settings.router)
app.include_router(notifications.router)
@app.exception_handler(vault.VaultError)
async def _credentials_unreadable(_request, exc: vault.VaultError):
    logger.error("Credentials: %s", exc)
    return JSONResponse(status_code=500, content={"detail": exc.public + "."})


app.include_router(incidents.router)
app.include_router(credentials.router)
app.include_router(audit_routes.router)
app.include_router(maintenance.router)
app.include_router(backup.router)
app.include_router(reports.router)
app.include_router(report_schedules.router)
app.include_router(websockets.router)
app.include_router(system.router)
app.include_router(system.health_router)
app.include_router(hcp.router)
app.include_router(hcp_stream.router)
app.include_router(coresystem_routes.router)

@app.get("/api/version")
def get_version():
    return {"version": get_app_version(), "name": "Snoomp Enterprise Observability"}

def _find_frontend_dist() -> str | None:
    """
    Locate the built frontend at FRONTEND_DIST or /app/frontend_dist.
    Fails loudly instead of falling back so stale bundles are never served.
    """
    path = os.getenv("FRONTEND_DIST", "/app/frontend_dist")
    if os.path.isfile(os.path.join(path, "index.html")):
        return os.path.abspath(path)

    logger.warning(
        "No frontend build at %s (index.html missing). Serving API only. "
        "Set FRONTEND_DIST or rebuild the image.", path
    )
    return None

_frontend_dist = _find_frontend_dist()
if _frontend_dist:
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse
    logger.info("Serving frontend static assets from %s", _frontend_dist)
    # Content-hashed assets can be cached forever; index.html must never be cached
    # or browsers keep requesting old bundle hashes.
    _IMMUTABLE = "public, max-age=31536000, immutable"
    _NO_STORE = "no-cache, no-store, must-revalidate"

    class _ImmutableStatics(StaticFiles):
        def file_response(self, *args, **kwargs):
            resp = super().file_response(*args, **kwargs)
            resp.headers["Cache-Control"] = _IMMUTABLE
            return resp

    _assets_path = os.path.join(_frontend_dist, "assets")
    if os.path.exists(_assets_path):
        app.mount("/assets", _ImmutableStatics(directory=_assets_path), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        if full_path.startswith("api/") or full_path == "api" or full_path.startswith("ws"):
            raise HTTPException(status_code=404, detail="Not Found")

        # Resolve the real path and refuse anything outside the build folder ("../", encoded or not).
        target_file = os.path.realpath(os.path.join(_frontend_dist, full_path))
        inside = target_file.startswith(os.path.realpath(_frontend_dist) + os.sep)
        if full_path and inside and os.path.isfile(target_file):
            # Cache hashed build assets forever; revalidate everything else.
            immutable = full_path.startswith("assets/")
            return FileResponse(
                target_file,
                headers={"Cache-Control": _IMMUTABLE if immutable else _NO_STORE},
            )

        return FileResponse(
            os.path.join(_frontend_dist, "index.html"),
            headers={"Cache-Control": _NO_STORE},
        )
else:
    @app.get("/")
    def read_root():
        return {"name": "Snoomp Monitor API", "status": "running", "version": get_app_version()}




# Security headers last, so they wrap every route including the SPA and the Core System page.
from app.security_headers import SecurityHeadersMiddleware, build_csp, inline_script_hashes  # noqa: E402

app.add_middleware(SecurityHeadersMiddleware, csp=build_csp(inline_script_hashes(
    os.path.join(_frontend_dist, "index.html") if _frontend_dist else None,
    coresystem_service.INDEX_FILE,
)))
