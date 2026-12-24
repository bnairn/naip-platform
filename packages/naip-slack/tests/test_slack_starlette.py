from __future__ import annotations

import asyncio
import threading

import httpx
from slack_helpers import Runner, make, signed
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from naip.slack import typed_confirm
from naip.slack.starlette import interactive_endpoint
from naip.slack.testing import click_payload, typed_submission


def _app(slack) -> Starlette:
    async def ping(request):
        return PlainTextResponse("pong")
    return Starlette(routes=[Route("/slack/interactive", interactive_endpoint(slack), methods=["POST"]),
                             Route("/ping", ping)])


def test_a_signed_click_returns_200_and_the_after_work_goes_to_the_runner() -> None:
    runner, order = Runner(), []
    slack = make(run_after=runner)
    slack.on_action("stop", before_ack=lambda i: order.append("before"), after_ack=lambda i: order.append("after"))
    typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="p", run=lambda i: order.append("run"))
    client = TestClient(_app(slack))
    headers, body = signed(click_payload("stop"))
    response = client.post("/slack/interactive", content=body, headers=headers)
    assert response.status_code == 200 and response.content == b""
    assert order == ["before"] and len(runner.work) == 1
    runner.run_all()
    assert order == ["before", "after"]

    headers, body = signed(typed_submission("resume", "RESUME"))
    response = client.post("/slack/interactive", content=body, headers=headers)
    assert response.status_code == 200 and response.json() == {"response_action": "clear"}
    runner.run_all()
    assert order[-1] == "run"


def test_bad_signatures_and_large_bodies_through_the_route() -> None:
    slack = make(max_body_bytes=2000)
    client = TestClient(_app(slack))
    headers, body = signed(click_payload("stop"))
    assert len(body) < 2000
    assert client.post("/slack/interactive", content=body + b"x", headers=headers).status_code == 401
    assert client.post("/slack/interactive", content=b"x" * 5000, headers=headers).status_code == 413


def test_a_blocked_request_does_not_block_the_event_loop() -> None:
    entered, release = threading.Event(), threading.Event()

    def wait(i):
        entered.set()
        assert release.wait(10)

    slack = make()
    slack.on_action("slow", before_ack=wait)
    app = _app(slack)
    headers, body = signed(click_payload("slow"))

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = asyncio.create_task(client.post("/slack/interactive", content=body, headers=headers))
            for _ in range(500):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set() and not first.done()
            pong = await asyncio.wait_for(client.get("/ping"), 5)
            assert pong.text == "pong" and not first.done()
            release.set()
            assert (await asyncio.wait_for(first, 10)).status_code == 200

    try:
        asyncio.run(scenario())
    finally:
        release.set()
