import asyncio

from naip.obs import asgi


def test_request_event_uses_route_template_and_status(monkeypatch):
    seen = []
    monkeypatch.setattr(asgi, "record_request", lambda *a: seen.append(a))

    class Route:
        path = "/items/{item_id}"

    async def app(scope, receive, send):
        scope["route"] = Route()
        await send({"type": "http.response.start", "status": 404})

    async def send(message):
        pass

    mw = asgi.RequestEvents(app)
    asyncio.run(mw({"type": "http", "path": "/items/secret-42", "method": "GET"}, None, send))
    assert seen[0][:3] == ("/items/{item_id}", "GET", 404)

    async def bare(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})

    asyncio.run(asgi.RequestEvents(bare, known_paths={"/ping"})({"type": "http", "path": "/ping", "method": "GET"},
                                                                  None, send))
    asyncio.run(asgi.RequestEvents(bare)({"type": "http", "path": "/u/bob", "method": "GET"}, None, send))
    assert [s[0] for s in seen[1:]] == ["/ping", "other"]
