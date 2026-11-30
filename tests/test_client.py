"""PostOffice client tests against the in-process host (full wrapper loop)."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web

from mercury_composable import (
    AppException,
    Body,
    FunctionRegistry,
    PostOffice,
    app_config,
    load_config,
)
from mercury_composable.trace import trace_context


def build_registry() -> FunctionRegistry:
    registry = FunctionRegistry()

    async def echo(headers: dict[str, str], body: Body):
        return {"headers": headers, "body": body}

    async def whoami(_headers: dict[str, str], _body: Body):
        from mercury_composable import get_trace
        info = get_trace()
        assert info is not None
        return {"trace_id": info.trace_id, "trace_path": info.trace_path, "cid": info.cid}

    registry.register("client.echo", echo)
    registry.register("client.whoami", whoami)
    return registry


@pytest_asyncio.fixture
async def endpoint(serve: Callable[[FunctionRegistry], AbstractAsyncContextManager[str]]) -> AsyncIterator[str]:
    async with serve(build_registry()) as base:
        yield f"{base}/api/event"


async def test_rpc_round_trip(endpoint: str):
    async with PostOffice(endpoint=endpoint) as po:
        reply = await po.request("client.echo", body={"hello": "world"},
                                 headers={"h1": "v1"}, timeout_ms=5000)
    assert reply.get_status() == 200
    assert reply.body["body"] == {"hello": "world"}
    assert reply.body["headers"]["h1"] == "v1"


async def test_trace_context_propagates_through_client(endpoint: str):
    with trace_context("trace-777", "TEST /client", cid="cid-42"):
        async with PostOffice(endpoint=endpoint) as po:
            reply = await po.request("client.whoami", body={}, timeout_ms=5000)
    assert reply.body == {"trace_id": "trace-777", "trace_path": "TEST /client", "cid": "cid-42"}


async def test_error_reply_is_returned_not_raised(endpoint: str):
    async with PostOffice(endpoint=endpoint) as po:
        reply = await po.request("no.such.route", body={}, timeout_ms=5000)
    assert reply.get_status() == 404
    assert reply.body == "Route no.such.route not found"


async def test_drop_n_forget_ack(endpoint: str):
    async with PostOffice(endpoint=endpoint) as po:
        ack = await po.send("client.echo", body={"fire": "forget"}, timeout_ms=5000)
    assert ack.get_status() == 202
    assert ack.body["delivered"] is True


GUARDED_YAML = """\
rest:
  - service: "event.api.service"
    methods: ['POST']
    url: "/api/event"
    authentication: "client.guard"
"""


@pytest_asyncio.fixture
async def guarded(tmp_path: Path, serve: Callable[[FunctionRegistry], AbstractAsyncContextManager[str]]
                  ) -> AsyncIterator[str]:
    """A peer whose /api/event sits behind a REST automation entry with an authentication
    function that lets nobody through: the entry answers for the Event API, in JSON."""
    resources = tmp_path / "app" / "resources"
    resources.mkdir(parents=True)
    (resources / "rest.yaml").write_text(GUARDED_YAML, encoding="utf-8")
    load_config(app_dir=str(tmp_path / "app"))
    app_config().set("rest.automation", True)
    registry = build_registry()

    async def guard(_headers: dict[str, str], _body: Body):
        return False

    registry.register("client.guard", guard)
    try:
        async with serve(registry) as base:
            yield f"{base}/api/event"
    finally:
        load_config()


async def test_an_edge_level_rest_error_is_the_failure_it_carries(guarded: str):
    """The peer's edge answered for the Event API - JSON, not an envelope: request() and send()
    return the failure it carries, as stream() and the engines' client do."""
    async with PostOffice(endpoint=guarded) as po:
        reply = await po.request("client.echo", body={"hello": "world"}, timeout_ms=5000)
        assert reply.get_status() == 401
        assert reply.body == "Unauthorized"
        ack = await po.send("client.echo", body={"fire": "forget"}, timeout_ms=5000)
        assert ack.get_status() == 401
        assert ack.body == "Unauthorized"
        streamed = [segment async for segment in po.stream("client.echo", body={}, timeout_ms=5000)]
        assert [(s.get_status(), s.body) for s in streamed] == [(401, "Unauthorized")]


async def test_a_reply_that_is_neither_an_envelope_nor_a_rest_error_is_still_raised():
    """A peer that answers something else - a proxy's page, JSON that is no error body - is not
    read as a failure the function sent: the call raises, as it did."""
    async def page(_request: web.Request) -> web.Response:
        return web.json_response({"type": "notice", "message": "maintenance"}, status=503)

    app = web.Application()
    app.router.add_post("/api/event", page)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        async with PostOffice(endpoint=f"http://127.0.0.1:{runner.addresses[0][1]}/api/event") as po:
            with pytest.raises(AppException) as raised:
                await po.request("client.echo", body={}, timeout_ms=5000)
    finally:
        await runner.cleanup()
    assert raised.value.status == 503
    assert raised.value.message.startswith("Invalid event-over-http response - ")
