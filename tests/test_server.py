"""Event API host tests: engine-mirrored semantics over real HTTP."""

import asyncio
import base64
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import aiohttp
import msgpack
import pytest
import pytest_asyncio
from aiohttp.test_utils import make_mocked_request

from mercury_composable import (
    AppConfig,
    AppException,
    Body,
    EventEnvelope,
    EventStreamWriter,
    FunctionRegistry,
    PostOffice,
    annotate_trace,
    get_trace,
)
from mercury_composable.event_stream import SseParser
from mercury_composable.server import AccessLogger, Platform, _ttl, server_port

OCTET = "application/octet-stream"
Serve = Callable[[FunctionRegistry], AbstractAsyncContextManager[str]]


def build_registry() -> FunctionRegistry:
    registry = FunctionRegistry()

    async def echo(headers: dict[str, str], body: Body):
        return {"headers": headers, "body": body}

    def upper(_headers: dict[str, str], body: Body):  # sync handler runs in the executor
        info = get_trace()
        text = body.get("text", "") if isinstance(body, dict) else ""
        return {"text": str(text).upper(),
                "trace_id": info.trace_id if info else None,
                "cid": info.cid if info else None}

    async def annotated(_headers: dict[str, str], _body: Body):
        annotate_trace("checked", "yes")
        return {"ok": True}

    async def app_error(_headers: dict[str, str], _body: Body):
        raise AppException(400, "missing 'text'")

    async def boom(_headers: dict[str, str], _body: Body):
        raise RuntimeError("kaboom")

    async def slow(_headers: dict[str, str], _body: Body):
        await asyncio.sleep(5)
        return {"late": True}

    async def secret(_headers: dict[str, str], _body: Body):
        return {"secret": True}

    registry.register("unit.echo", echo)
    registry.register("unit.upper", upper)
    registry.register("unit.annotated", annotated)
    registry.register("unit.app.error", app_error)
    registry.register("unit.boom", boom)
    registry.register("unit.slow", slow)
    registry.register("unit.secret", secret, private=True)
    return registry


@pytest_asyncio.fixture
async def server_url(serve: Callable[[FunctionRegistry], AbstractAsyncContextManager[str]]) -> AsyncIterator[str]:
    async with serve(build_registry()) as base:
        yield base


async def post_event(url: str, event: EventEnvelope, *, ttl: str = "10000",
                     extra: dict[str, str] | None = None) -> tuple[int, EventEnvelope]:
    headers = {"content-type": OCTET, "x-ttl": ttl}
    headers.update(extra or {})
    async with (
        aiohttp.ClientSession() as session,
        session.post(f"{url}/api/event", data=event.to_bytes(), headers=headers) as response,
    ):
        return response.status, EventEnvelope.from_bytes(await response.read())


async def test_rpc_success_with_exec_time(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="unit.echo", body={"a": 1}))
    assert status == 200
    assert reply.get_status() == 200
    assert reply.body["body"] == {"a": 1}
    assert reply.sender == "unit.echo"
    assert reply.exec_time is not None
    assert reply.exec_time >= 0


async def test_sync_handler_sees_trace_context(server_url: str):
    event = EventEnvelope(to="unit.upper", body={"text": "hello"})
    event.set_trace("trace-100", "TEST /upper").set_correlation_id("cid-9")
    status, reply = await post_event(server_url, event)
    assert status == 200
    assert reply.body == {"text": "HELLO", "trace_id": "trace-100", "cid": "cid-9"}


async def test_reserved_header_hygiene_and_my_cid_injection(server_url: str):
    event = EventEnvelope(to="unit.echo", body={})
    event.set_header("x-event-api", "callback").set_header("my_secret", "x")
    event.set_header("content-type", "application/json")
    event.tags["my_cid"] = "biz-123"
    _, reply = await post_event(server_url, event)
    delivered = reply.body["headers"]
    assert "x-event-api" not in delivered
    assert "my_secret" not in delivered
    assert delivered["my_correlation_id"] == "biz-123"
    assert delivered["content-type"] == "application/json"


async def test_annotations_ride_the_reply(server_url: str):
    _, reply = await post_event(server_url, EventEnvelope(to="unit.annotated", body={}))
    assert reply.annotations == {"checked": "yes"}


async def test_app_exception_is_portable_error_on_http_200(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="unit.app.error", body={}))
    assert status == 200  # handler-level errors ride HTTP 200, engine-style
    assert reply.get_status() == 400
    assert reply.body == "missing 'text'"
    assert reply.stack is None


async def test_unexpected_exception_maps_to_500_with_stack(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="unit.boom", body={}))
    assert status == 200
    assert reply.get_status() == 500
    assert reply.body == "kaboom"
    assert reply.stack is not None
    assert "RuntimeError" in reply.stack


async def test_unknown_route_404(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="no.where", body={}))
    assert status == 404
    assert reply.get_status() == 404
    assert reply.body == "Route no.where not found"


async def test_private_route_403(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="unit.secret", body={}))
    assert status == 403
    assert reply.body == "unit.secret is private"


async def test_missing_routing_path_400(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(body={"x": 1}))
    assert status == 400
    assert reply.body == "Missing routing path"


async def test_compact_request_rejected_400(server_url: str):
    compact = msgpack.packb({"0": "e1", "T": "unit.echo"}, use_bin_type=True)
    async with (
        aiohttp.ClientSession() as session,
        session.post(f"{server_url}/api/event", data=compact,
                     headers={"content-type": OCTET, "x-ttl": "5000"}) as response,
    ):
        assert response.status == 400
        reply = EventEnvelope.from_bytes(await response.read())
    assert reply.get_status() == 400
    assert "standard" in str(reply.body)


async def test_timeout_408_mirrors_engine_message(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="unit.slow", body={}),
                                     ttl="1000")
    assert status == 408
    assert reply.get_status() == 408
    assert reply.body == "Timeout for 1000 ms"


async def test_async_drop_n_forget_202_ack(server_url: str):
    status, reply = await post_event(server_url, EventEnvelope(to="unit.echo", body={}),
                                     extra={"x-async": "true"})
    assert status == 202
    assert reply.get_status() == 202
    assert reply.body["type"] == "async"
    assert reply.body["delivered"] is True
    assert "time" in reply.body


async def test_actuator_endpoints_are_wired(server_url: str):
    # shapes are pinned in test_actuator.py - this pins the host wiring only
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{server_url}/livenessprobe") as response:
            assert response.status == 200
            assert await response.text() == "OK"
        async with session.get(f"{server_url}/info") as response:
            assert response.status == 200
            assert (await response.json())["runtime"]["language"] == "python"


async def test_a_body_over_the_hosts_limit_is_a_transport_failure_413(server_url: str):
    # 16 MiB is what the host reads into memory; one byte more is refused before it is decoded -
    # in an envelope, as every transport failure of the Event API is
    async with (
        aiohttp.ClientSession() as session,
        session.post(f"{server_url}/api/event", data=b"\x00" * (16 * 1024 * 1024 + 1),
                     headers={"content-type": OCTET, "x-ttl": "5000"}) as response,
    ):
        assert response.status == 413
        assert response.headers["content-type"] == OCTET
        reply = EventEnvelope.from_bytes(await response.read())
    assert reply.get_status() == 413
    assert reply.body == "Request body exceeds 16777216 bytes"


# ---- a reply the wire codec refuses ----

UNRENDERABLE = "Reply cannot be rendered"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


def unencodable_registry(datasets: list[dict[str, Any]]) -> FunctionRegistry:
    """Functions whose reply holds a set - a type MsgPack does not hold - and the forwarder that
    collects the trace records."""
    registry = FunctionRegistry()

    async def reply(_headers: dict[str, str], _body: Body):
        return {"when": {1, 2}}

    async def manual(_headers: dict[str, str], event: EventEnvelope):
        registry.send_event(EventEnvelope(to=event.reply_to, body={"when": {1, 2}}))

    async def head(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "text/event-stream")
        # the head carries the first segment's body: one the codec refuses, before anything is sent
        out.write({"when": {1, 2}})

    async def segment(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "text/event-stream")
        out.write("one")
        out.write("two")
        out.write({"when": {1, 2}})
        out.write("four")
        out.close()

    async def forwarder(_headers: dict[str, str], body: Body):
        trace = body.get("trace") if isinstance(body, dict) else None
        if isinstance(trace, dict):
            datasets.append(trace)

    registry.register("unit.unencodable", reply)
    registry.register("unit.unencodable.manual", manual, interceptor=True)
    registry.register("unit.unencodable.head", head, interceptor=True)
    registry.register("unit.unencodable.segment", segment, interceptor=True)
    registry.register("distributed.trace.forwarder", forwarder, private=True)
    return registry


async def _records(datasets: list[dict[str, Any]], service: str) -> list[dict[str, Any]]:
    """The trace records of a service, once the edge's own record - the last one written - is in."""
    for _ in range(100):
        if any(d["service"] == "http.request" for d in datasets):
            return [d for d in datasets if d["service"] == service]
        await asyncio.sleep(0.02)
    raise AssertionError("the edge's record was not seen")


def traced(route: str) -> EventEnvelope:
    return EventEnvelope(to=route, body={}).set_trace(TRACE_ID, "TEST /unencodable")


@pytest.mark.parametrize("route", ["unit.unencodable", "unit.unencodable.manual", "unit.unencodable.head"])
async def test_a_reply_the_wire_codec_refuses_is_a_500_envelope_and_is_recorded(serve: Serve, route: str):
    """An RPC reply, an interceptor's single-shot answer and a stream's head: a reply that cannot
    travel is answered with one message, in an envelope as every transport failure is, and the
    edge's record carries the status sent - never 200 over the web framework's own page."""
    datasets: list[dict[str, Any]] = []
    async with serve(unencodable_registry(datasets)) as base:
        status, reply = await post_event(base, traced(route), extra={"accept": "text/event-stream"})
        assert status == 500
        assert reply.get_status() == 500
        assert reply.body == UNRENDERABLE
        edge = await _records(datasets, "http.request")
        assert [d["status"] for d in edge] == [500]
        assert edge[0]["success"] is False
        assert edge[0]["exception"] == UNRENDERABLE
        assert edge[0]["id"] == TRACE_ID


async def test_the_function_of_an_unencodable_reply_keeps_its_own_record(serve: Serve):
    datasets: list[dict[str, Any]] = []
    async with serve(unencodable_registry(datasets)) as base:
        status, _ = await post_event(base, traced("unit.unencodable"))
        assert status == 500
        await _records(datasets, "http.request")
        # the function answered: its round trip is the record of a success
        function = [d for d in datasets if d["service"] == "unit.unencodable"]
        assert [d["status"] for d in function] == [200]
        assert function[0]["success"] is True
        assert "round_trip" in function[0]


async def test_a_segment_the_wire_codec_refuses_fails_the_stream_in_band(serve: Serve):
    datasets: list[dict[str, Any]] = []
    async with serve(unencodable_registry(datasets)) as base:
        headers = {"content-type": OCTET, "x-ttl": "10000", "accept": "text/event-stream"}
        async with (
            aiohttp.ClientSession() as session,
            session.post(f"{base}/api/event", data=traced("unit.unencodable.segment").to_bytes(),
                         headers=headers) as response,
        ):
            assert response.status == 200
            frames = list(SseParser().feed(await response.read()))
        # the head with the first segment, the segment before the fault, then the failure -
        # nothing after it
        assert [name for name, _ in frames] == ["envelope", None, "envelope"]
        assert EventEnvelope.from_bytes(base64.b64decode(frames[0][1])).body == "one"
        assert frames[1][1] == "two"
        failure = EventEnvelope.from_bytes(base64.b64decode(frames[2][1]))
        assert failure.get_status() == 500
        assert failure.body == {"type": "error", "status": 500, "message": UNRENDERABLE}
        edge = await _records(datasets, "http.request")
        assert [d["status"] for d in edge] == [500]


# ---- settings and headers read by the one rule for a number ----

def test_the_port_is_a_whole_number_up_to_65535():
    def port(value: Any) -> int:
        config = AppConfig(argv=[], app_dir=None)
        if value is not None:
            config.set("rest.server.port", value)
        return server_port(config)
    assert port(None) == 8085
    assert port(9000) == 9000
    assert port("9000") == 9000
    assert port(" 9000 ") == 9000
    assert port(9000.0) == 9000
    assert port(0) == 0
    assert port(65535) == 65535
    for value in ("80_85", "8085.0", "+8085", "0x1F95", "\u0668\u0660\u0668\u0665", "http", "", 8085.5,
                  -1, 65536, True):
        with pytest.raises(AppException) as raised:
            port(value)
        assert raised.value.message == "rest.server.port must be a port number from 0 to 65535", repr(value)


async def test_a_time_to_live_longer_than_a_timer_of_the_twin_holds_waits_for_the_reply(server_url: str):
    """3,000,000,000 ms is more than the 2,147,483,647 a timer of the Node.js twin holds: there
    the wait is capped at that, here it is as long as asked - the reply arrives either way, and a
    caller's header is never refused for its length."""
    for ttl in ("2147483648", "3000000000", "9007199254740991"):
        status, reply = await post_event(server_url, EventEnvelope(to="unit.echo", body={"a": 1}), ttl=ttl)
        assert status == 200, ttl
        assert reply.body["body"] == {"a": 1}, ttl
    # and so does a remote call with a timeout of that length
    async with PostOffice(endpoint=f"{server_url}/api/event") as po:
        for timeout_ms in (3000000000, 5000000000):
            reply = await po.request("unit.echo", body={"a": 2}, timeout_ms=timeout_ms)
            assert reply.get_status() == 200, timeout_ms


def test_the_x_ttl_of_an_event_is_a_whole_number_of_milliseconds():
    def ttl(value: str | None) -> int:
        headers = {} if value is None else {"x-ttl": value}
        return _ttl(make_mocked_request("POST", "/api/event", headers=headers))
    assert ttl("5000") == 5000
    assert ttl(" 5000 ") == 5000
    assert ttl("500") == 1000
    for value in (None, "", "5_000", "+5000", "-5000", "5000.0", "5e3", "\u0665\u0660\u0660\u0660", "5000ms"):
        assert ttl(value) == 1000, repr(value)


async def test_the_access_line_leaves_the_query_string_out(caplog: pytest.LogCaptureFixture):
    """The host's access line is a line that writes a URL (RFC-0019): the request target is written
    without its query string, and the Referer header by the rule for a URL."""
    from aiohttp import web

    from mercury_composable.server import EventApiServer

    runner = web.AppRunner(EventApiServer(FunctionRegistry()).create_app(), access_log_class=AccessLogger)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        headers = {"Referer": "https://sample-user:sample-word@portal.example.com/page?session=sample-key",
                   "User-Agent": "probe/1.0"}
        with caplog.at_level(logging.INFO, logger="aiohttp.access"):
            async with aiohttp.ClientSession() as http, http.get(f"{base}/info?token=sample-token",
                                                                 headers=headers) as response:
                assert response.status == 200
                await response.read()
    finally:
        await runner.cleanup()
    lines = [record.getMessage() for record in caplog.records if record.name == "aiohttp.access"]
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("127.0.0.1 [")
    assert '] "GET /info HTTP/1.1" 200 ' in line
    assert line.endswith(' "https://***@portal.example.com/page" "probe/1.0"')
    for word in ("sample-token", "sample-word", "sample-key", "sample-user"):
        assert word not in line


def test_the_host_runs_with_its_own_access_line(monkeypatch: pytest.MonkeyPatch):
    import mercury_composable.server as server_module

    seen: dict[str, Any] = {}

    def run_app(_app: object, **options: Any) -> None:
        seen.update(options)

    monkeypatch.setattr(server_module.web, "run_app", run_app)
    Platform(FunctionRegistry()).run(port=0)
    assert seen["access_log_class"] is AccessLogger
