import os
import json
import logging
import asyncio
import redis.asyncio as async_redis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from app.database import SessionLocal
from app.services.dashboard import compile_initial_data

logger = logging.getLogger(__name__)

router = APIRouter()
REDIS_URL = os.getenv("REDIS_URL")

_RECONNECT_MIN_SECONDS = 1.0
_RECONNECT_MAX_SECONDS = 30.0
_SESSION_CHECK_SECONDS = 60

class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info(f"New WebSocket connection. Total active: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            logger.info(f"WebSocket disconnected. Total active: {len(self.active_connections)}")

    async def broadcast(self, message: dict):
        # Copy: clients connect and leave while a send is awaited.
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                pass

manager = ConnectionManager()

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

def _may_listen(token: str) -> bool:
    from app.auth.security import user_from_token

    db = SessionLocal()
    try:
        user = user_from_token(token, db)
        return user is not None and not user.password_temporary
    finally:
        db.close()


async def _close_when_revoked(websocket: WebSocket, token: str) -> None:
    """An open page must not get data after its account is disabled, its role changes or its sign-in expires."""
    while True:
        await asyncio.sleep(_SESSION_CHECK_SECONDS)
        try:
            allowed = await asyncio.to_thread(_may_listen, token)
        except Exception as exc:  # noqa: BLE001 — the database is away for a moment
            logger.warning("Session check of a WebSocket failed: %s", exc)
            continue
        if not allowed:
            manager.disconnect(websocket)
            await websocket.close(code=1008)
            return


@router.websocket("/api/ws")
async def websocket_endpoint(websocket: WebSocket):
    token = websocket.query_params.get("token")
    if not token:
        await websocket.close(code=1008)
        return
    if not _may_listen(token):
        await websocket.close(code=1008)
        return

    await manager.connect(websocket)
    guard = asyncio.create_task(_close_when_revoked(websocket, token))

    db = SessionLocal()
    try:
        initial_data = compile_initial_data(db)
        await websocket.send_json({
            "type": "initial_state",
            "data": initial_data
        })
    except Exception as e:
        logger.error(f"Error compiling initial WebSocket state: {e}")
    finally:
        db.close()
        
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception as e:
        logger.error(f"WebSocket connection error: {e}")
        manager.disconnect(websocket)
    finally:
        guard.cancel()
