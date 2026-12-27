import hashlib
import os
import json
import logging
import asyncio
import secrets
import threading
import time
from typing import Optional
from urllib.parse import urlsplit
import redis.asyncio as async_redis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from app.database import SessionLocal
from app.services import links
from app.services.dashboard import compile_initial_data

logger = logging.getLogger(__name__)

router = APIRouter()
REDIS_URL = os.getenv("REDIS_URL")

_RECONNECT_MIN_SECONDS = 1.0
_RECONNECT_MAX_SECONDS = 30.0
_SESSION_CHECK_SECONDS = 60

_TICKET_TTL_SEC = 60
_TICKET_PREFIX = "ws_ticket:"
_MAX_LOCAL_TICKETS = 10_000
_GETDEL_LUA = "local v = redis.call('GET', KEYS[1]); if v then redis.call('DEL', KEYS[1]); end; return v"

WS_MAX_CONNECTIONS = 200
WS_MAX_CONNECTIONS_PER_USER = 10
_SEND_TIMEOUT_SECONDS = 5.0
_MAX_FRAME_BYTES = 1024

_local_tickets_lock = threading.Lock()
_local_tickets: dict[str, str] = {}

class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[WebSocket, str] = {}
        self._pending: dict[WebSocket, str] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    async def connect(self, websocket: WebSocket, username: str) -> bool:
        total = len(self.active_connections) + len(self._pending)
        user_total = sum(1 for owner in self.active_connections.values() if owner == username) + sum(
            1 for owner in self._pending.values() if owner == username
        )
        if total >= WS_MAX_CONNECTIONS or user_total >= WS_MAX_CONNECTIONS_PER_USER:
            await websocket.close(code=1013)
            return False
        self._pending[websocket] = username
        try:
            self._loop = asyncio.get_running_loop()
            await websocket.accept()
            self.active_connections[websocket] = username
        finally:
            self._pending.pop(websocket, None)
        logger.info("New WebSocket connection. Total active: %d", len(self.active_connections))
        return True

    def disconnect(self, websocket: WebSocket):
        if self.active_connections.pop(websocket, None) is not None:
            logger.info("WebSocket disconnected. Total active: %d", len(self.active_connections))

    async def _send_one(self, websocket: WebSocket, message: dict) -> None:
        try:
            await asyncio.wait_for(websocket.send_json(message), timeout=_SEND_TIMEOUT_SECONDS)
        except Exception:
            self.disconnect(websocket)
            try:
                await websocket.close(code=1011)
            except Exception:
                pass

    async def broadcast(self, message: dict):
        # Snapshot sockets so connects/disconnects during awaits cannot mutate iteration.
        sockets = list(self.active_connections)
        if not sockets:
            return
        await asyncio.gather(*(self._send_one(ws, message) for ws in sockets), return_exceptions=True)

    async def _close_user_sockets(self, username: str) -> None:
        targets = [ws for ws, owner in list(self.active_connections.items()) if owner == username]
        for ws in targets:
            self.disconnect(ws)
            try:
                await ws.close(code=1008)
            except Exception:
                pass

    def revoke_user_sessions(self, username: str) -> None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is not None:
            running_loop.create_task(self._close_user_sockets(username))
            return
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._close_user_sockets(username), loop)

manager = ConnectionManager()


def revoke_user_sessions(username: str) -> None:
    manager.revoke_user_sessions(username)


def _ticket_hash(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def issue_ticket(username: str, token_version: int) -> str:
    ticket = secrets.token_urlsafe(32)
    digest = _ticket_hash(ticket)
    payload = json.dumps({"u": username, "tv": int(token_version or 0), "exp": time.time() + _TICKET_TTL_SEC})
    r = get_redis_client()
    if r:
        try:
            r.set(f"{_TICKET_PREFIX}{digest}", payload, ex=_TICKET_TTL_SEC)
            return ticket
        except Exception as e:
            logger.warning("Redis ticket store failed (%s), using in-memory fallback", e)
    now = time.time()
    with _local_tickets_lock:
        if len(_local_tickets) >= _MAX_LOCAL_TICKETS:
            expired = []
            for k, raw in _local_tickets.items():
                try:
                    if json.loads(raw).get("exp", 0) <= now:
                        expired.append(k)
                except ValueError:
                    expired.append(k)
            for k in expired:
                _local_tickets.pop(k, None)
            if len(_local_tickets) >= _MAX_LOCAL_TICKETS:
                for k in list(_local_tickets)[:len(_local_tickets) - _MAX_LOCAL_TICKETS + 1]:
                    _local_tickets.pop(k, None)
        _local_tickets[digest] = payload
    return ticket


def consume_ticket(ticket: str) -> Optional[dict]:
    if not ticket or not isinstance(ticket, str):
        return None
    digest = _ticket_hash(ticket)
    key = f"{_TICKET_PREFIX}{digest}"
    raw = None
    r = get_redis_client()
    if r:
        try:
            if hasattr(r, "getdel"):
                raw = r.getdel(key)
            else:
                raw = r.eval(_GETDEL_LUA, 1, key)
        except Exception as e:
            # Older Redis versions lack GETDEL; fall back to atomic Lua GET+DEL.
            try:
                raw = r.eval(_GETDEL_LUA, 1, key)
            except Exception as lua_exc:
                logger.warning("Redis ticket consume failed (%s; %s)", e, lua_exc)
                raw = None
    if raw is None:
        with _local_tickets_lock:
            raw = _local_tickets.pop(digest, None)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("exp", 0) < time.time():
        return None
    if not data.get("u") or not isinstance(data.get("tv"), int):
        return None
    return data

_sync_redis_client = None

def get_redis_client():
    global _sync_redis_client
    if _sync_redis_client is None and REDIS_URL and REDIS_URL.lower() not in ("none", "false", ""):
        try:
            import redis
            _sync_redis_client = redis.Redis.from_url(REDIS_URL, socket_timeout=2)
        except Exception as e:
            logger.warning(f"Could not connect synchronous Redis client: {e}")
            _sync_redis_client = None
    return _sync_redis_client

def publish_update(payload: dict, channel: str = "snoomp_updates") -> None:
    """Safely publish an event to Redis pub/sub, with in-memory WebSocket broadcast fallback."""
    r = get_redis_client()
    if r:
        try:
            r.publish(channel, json.dumps(payload))
            return
        except Exception as e:
            logger.debug(f"Redis publish to '{channel}' failed ({e}), falling back to in-memory broadcast")

    # In-process WebSocket broadcast fallback (standalone/testing)
    if manager.active_connections:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                if payload.get("type") == "reload":
                    db = SessionLocal()
                    try:
                        refreshed = compile_initial_data(db)
                        asyncio.create_task(manager.broadcast({"type": "initial_state", "data": refreshed}))
                    finally:
                        db.close()
                elif payload.get("type") == "hcp_reload":
                    asyncio.create_task(manager.broadcast(payload))
                else:
                    asyncio.create_task(manager.broadcast({"type": "target_update", "data": payload}))
        except Exception:
            pass

def _load_initial_state() -> list:
    db = SessionLocal()
    try:
        return compile_initial_data(db)
    finally:
        db.close()


async def _broadcast_state() -> None:
    try:
        data = await asyncio.to_thread(_load_initial_state)
        await manager.broadcast({"type": "initial_state", "data": data})
    except Exception as e:
        logger.error(f"Error compiling refreshed state in listener: {e}")


async def _listen_once(on_subscribed) -> None:
    """Subscribe and relay updates until the connection breaks."""
    r = async_redis.from_url(REDIS_URL, socket_connect_timeout=2, socket_keepalive=True)
    try:
        pubsub = r.pubsub()
        await pubsub.subscribe("snoomp_updates")
        await on_subscribed()
        async for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                data = json.loads(message["data"])
            except ValueError:
                logger.warning("Ignoring malformed message on snoomp_updates")
                continue
            if isinstance(data, dict) and data.get("type") == "reload":
                await _broadcast_state()
            elif isinstance(data, dict) and data.get("type") == "hcp_reload":
                await manager.broadcast(data)
            else:
                await manager.broadcast({"type": "target_update", "data": data})
    finally:
        await r.close()


async def redis_listener():
    """Relay Redis updates to browsers, reconnecting for as long as the app runs."""
    if not REDIS_URL or REDIS_URL.lower() in ("none", "false", ""):
        logger.info("REDIS_URL not configured. Running WebSockets in standalone in-memory broadcast mode.")
        return

    logger.info("Initializing Redis pub/sub listener...")
    delay = _RECONNECT_MIN_SECONDS
    was_interrupted = False

    async def on_subscribed():
        nonlocal delay, was_interrupted
        delay = _RECONNECT_MIN_SECONDS
        if was_interrupted:
            logger.info("Redis listener reconnected.")
            was_interrupted = False
            # Updates published during the gap are gone, so send browsers the current state.
            await _broadcast_state()

    while True:
        try:
            await _listen_once(on_subscribed)
            reason = "subscription ended"
        except asyncio.CancelledError:
            logger.info("Redis listener cancelled.")
            raise
        except Exception as e:
            reason = str(e)
        was_interrupted = True
        logger.warning("Redis listener interrupted (%s), retrying in %.0fs", reason, delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, _RECONNECT_MAX_SECONDS)

def _normalize_origin(value: str) -> Optional[str]:
    parsed = urlsplit((value or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _is_origin_allowed(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    normalized = _normalize_origin(origin)
    if not normalized:
        return False
    req_host = (websocket.headers.get("host") or "").strip().lower()
    if req_host and urlsplit(normalized).netloc.lower() == req_host:
        return True
    allowed_env = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://localhost:8008")
    for entry in allowed_env.split(","):
        if normalized == _normalize_origin(entry):
            return True
    base = links.base_url()
    if base and normalized == _normalize_origin(base):
        return True
    return False


def _session_valid(username: str, token_version: int) -> bool:
    from app.models.user import User

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        if user is None or not user.is_active or user.password_temporary:
            return False
        return (user.token_version or 0) == token_version
    finally:
        db.close()


def _may_listen(token: str) -> bool:
    from app.auth.security import user_from_token

    db = SessionLocal()
    try:
        user = user_from_token(token, db)
        return user is not None and not user.password_temporary
    finally:
        db.close()


async def _close_when_revoked(websocket: WebSocket, username: str, token_version: int) -> None:
    """Close an open socket once its account is disabled, temporary, or token version changes."""
    while True:
        await asyncio.sleep(_SESSION_CHECK_SECONDS)
        try:
            allowed = await asyncio.to_thread(_session_valid, username, token_version)
        except Exception as exc:  # noqa: BLE001 — database may be momentarily unavailable
            logger.warning("Session check of a WebSocket failed: %s", exc)
            continue
        if not allowed:
            manager.disconnect(websocket)
            try:
                await websocket.close(code=1008)
            except Exception:
                pass
            return


@router.websocket("/api/ws")
async def websocket_endpoint(websocket: WebSocket):
    if not _is_origin_allowed(websocket):
        await websocket.close(code=1008)
        return

    # Reject raw bearer tokens in query strings; clients must exchange them for a ticket.
    if websocket.query_params.get("token") is not None:
        await websocket.close(code=1008)
        return

    ticket = websocket.query_params.get("ticket")
    if not ticket:
        await websocket.close(code=1008)
        return

    data = await asyncio.to_thread(consume_ticket, ticket)
    if not data:
        await websocket.close(code=1008)
        return

    username = data["u"]
    token_version = data["tv"]
    if not await asyncio.to_thread(_session_valid, username, token_version):
        await websocket.close(code=1008)
        return

    if not await manager.connect(websocket, username):
        return

    guard = asyncio.create_task(_close_when_revoked(websocket, username, token_version))

    try:
        initial_data = await asyncio.to_thread(_load_initial_state)
        await websocket.send_json({
            "type": "initial_state",
            "data": initial_data,
        })
    except Exception as e:
        logger.error("Error compiling initial WebSocket state: %s", e)

    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw) > _MAX_FRAME_BYTES:
                manager.disconnect(websocket)
                await websocket.close(code=1009)
                return
            if raw == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception as e:
        logger.error("WebSocket connection error: %s", e)
        manager.disconnect(websocket)
    finally:
        guard.cancel()
