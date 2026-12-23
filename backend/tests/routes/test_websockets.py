from app.websockets import router

def test_websocket_router_exists():
    assert any(route.path == "/api/ws" for route in router.routes)


def test_listener_reconnects_and_refreshes_browsers(monkeypatch):
    import asyncio
    from app import websockets

    sent, connections = [], []

    class PubSub:
        def __init__(self, number):
            self.number = number

        async def subscribe(self, channel):
            if self.number == 1:
                raise ConnectionError("still down")

        async def listen(self):
            yield {"type": "subscribe", "data": 1}
            yield {"type": "message", "data": "not json"}
            yield {"type": "message", "data": '{"target_id": "%d"}' % self.number}
            if self.number == 0:
                raise ConnectionError("dropped")
            await asyncio.sleep(60)

    class Client:
        def __init__(self):
            connections.append(self)
            self.number = len(connections) - 1

        def pubsub(self):
            return PubSub(self.number)

        async def close(self):
            pass

    async def broadcast(message):
        sent.append(message)

    monkeypatch.setattr(websockets, "REDIS_URL", "redis://test")
    monkeypatch.setattr(websockets, "_RECONNECT_MIN_SECONDS", 0.01)
    monkeypatch.setattr(websockets.async_redis, "from_url", lambda *a, **k: Client())
    monkeypatch.setattr(websockets, "_load_initial_state", lambda: ["state"])
    monkeypatch.setattr(websockets.manager, "broadcast", broadcast)

    async def run():
        task = asyncio.create_task(websockets.redis_listener())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if len(sent) == 3:
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert sent == [
        {"type": "target_update", "data": {"target_id": "0"}},
        {"type": "initial_state", "data": ["state"]},
        {"type": "target_update", "data": {"target_id": "2"}},
    ]
