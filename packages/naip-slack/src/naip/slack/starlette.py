"""The Starlette (and FastAPI) route for Slack's interactive requests. Needs the `[starlette]` extra.

    app.add_route("/slack/interactive", interactive_endpoint(slack), methods=["POST"])

The endpoint reads the body on the event loop (stopping at `max_body_bytes`), then runs `dispatch` in Starlette's
thread pool, so a slow `before_ack` or Slack call stalls only its own request.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from naip.slack.interactions import Reply, SlackInteractions


def interactive_endpoint(interactions: SlackInteractions) -> Callable[[Request], Awaitable[Response]]:
    async def endpoint(request: Request) -> Response:
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > interactions.max_body_bytes:
                return Response(status_code=413)
            chunks.append(chunk)
        reply: Reply = await run_in_threadpool(interactions.dispatch, dict(request.headers), b"".join(chunks))
        if reply.body is not None:
            return JSONResponse(reply.body, status_code=reply.status)
        return Response(status_code=reply.status)
    return endpoint
