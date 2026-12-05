"""The answer of a function that answers for itself carries what its execution wrote.

An interceptor receives the raw envelope and answers through its reply address; its return value
is discarded. The caller writes the record of a request-response call from that answer, so the
answer carries the execution's span, its annotations and the time it took, as the reply of a
function that returns its answer does. The engines' HTTP client does the same for its own answer.

The functions of these tests work for a little over ``WORK_MS`` before they answer.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
import pytest_asyncio

from mercury_composable import (
    AppException,
    Body,
    EventEnvelope,
    FunctionRegistry,
    PostOffice,
    annotate_trace,
    trace_context,
)

Serve = Callable[[FunctionRegistry], AbstractAsyncContextManager[str]]

WORK_MS = 300
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4749"
CALLER_SPAN = "ab" * 8
SPAN = re.compile(r"[0-9a-f]{16}")
NOTE = {"destination": "unit-test"}


def build(registry: FunctionRegistry, side: list[EventEnvelope]) -> None:
    async def work() -> None:
        annotate_trace("destination", "unit-test")
        await asyncio.sleep((WORK_MS + 10) / 1000)

    async def manual(_headers: dict[str, str], event: EventEnvelope) -> None:
        await work()
        reply = EventEnvelope(to=event.reply_to, body={"hello": "world"})
        if event.cid:
            reply.set_correlation_id(event.cid)
        registry.send_event(reply)

    async def returning(_headers: dict[str, str], _body: Body) -> dict[str, str]:
        await work()
        return {"hello": "world"}

    async def failing(_headers: dict[str, str], _event: EventEnvelope) -> None:
        await work()
        raise AppException(409, "taken")

    async def relaying(_headers: dict[str, str], event: EventEnvelope) -> None:
        # the answer of another function, passed on: it says how long that function took
        reply = EventEnvelope(to=event.reply_to, body="relayed").set_from("unit.remote")
        reply.exec_time = 12.5
        registry.send_event(reply)

    async def busy(_headers: dict[str, str], event: EventEnvelope) -> None:
        # an envelope to another route is no answer, and a stream segment is the writer's
        annotate_trace("destination", "unit-test")
        registry.send_event(EventEnvelope(to="unit.side", body="aside"))
        registry.send_event(EventEnvelope(to="unit.side", body="segment")
                            .set_header("x-event-stream", "data"))
        registry.send_event(EventEnvelope(to=event.reply_to, body="done"))

    async def silent(_headers: dict[str, str], _event: EventEnvelope) -> None:
        await asyncio.sleep(0)

    def labelled(to: str | None, note: bool) -> EventEnvelope:
        # an envelope that carries annotations of its own; the execution annotates, or does not
        if note:
            annotate_trace("destination", "unit-test")
        reply = EventEnvelope(to=to, body="labelled")
        reply.annotations = {"destination": "from-the-envelope", "mine": "x"}
        return reply

    async def returning_noted(_headers: dict[str, str], _body: Body) -> EventEnvelope:
        return labelled(None, True)

    async def returning_bare(_headers: dict[str, str], _body: Body) -> EventEnvelope:
        return labelled(None, False)

    async def sending_noted(_headers: dict[str, str], event: EventEnvelope) -> None:
        registry.send_event(labelled(event.reply_to, True))

    async def sending_bare(_headers: dict[str, str], event: EventEnvelope) -> None:
        registry.send_event(labelled(event.reply_to, False))

    async def aside(_headers: dict[str, str], event: EventEnvelope) -> None:
        side.append(event)

    async def callback(_headers: dict[str, str], _body: Body) -> None:
        return None

    registry.register("unit.manual", manual, interceptor=True)
    registry.register("unit.returning", returning)
    registry.register("unit.failing", failing, interceptor=True)
    registry.register("unit.relaying", relaying, interceptor=True)
    registry.register("unit.busy", busy, interceptor=True)
    registry.register("unit.silent", silent, interceptor=True)
    registry.register("unit.side", aside, interceptor=True)
    registry.register("unit.returning.noted", returning_noted)
    registry.register("unit.returning.bare", returning_bare)
    registry.register("unit.sending.noted", sending_noted, interceptor=True)
    registry.register("unit.sending.bare", sending_bare, interceptor=True)
    registry.register("unit.callback", callback)


class Host:
    def __init__(self) -> None:
        self.registry = FunctionRegistry()
        self.side: list[EventEnvelope] = []
        build(self.registry, self.side)


@pytest_asyncio.fixture
async def host() -> AsyncIterator[Host]:
    h = Host()
    yield h
    await h.registry.bus.close()


def datasets(caplog: pytest.LogCaptureFixture, service: str) -> list[dict[str, Any]]:
    """The distributed.tracing datasets of one service that a test captured."""
    return [r.msg for r in caplog.records
            if r.name == "distributed.tracing" and isinstance(r.msg, dict)
            and r.msg.get("trace", {}).get("service") == service]


def one(caplog: pytest.LogCaptureFixture, service: str) -> dict[str, Any]:
    found = datasets(caplog, service)
    assert len(found) == 1, f"{service}: {found}"
    return found[0]


async def request(host: Host, route: str, caplog: pytest.LogCaptureFixture) -> EventEnvelope:
    """One traced request-response call through the local bus."""
    with caplog.at_level("INFO", logger="distributed.tracing"), \
            trace_context(TRACE_ID, "TEST /answer", span_id=CALLER_SPAN):
        return await PostOffice(registry=host.registry).request(route, {}, timeout_ms=5000)


async def test_the_record_of_a_function_that_returns_its_answer_is_the_reference(
        host: Host, caplog: pytest.LogCaptureFixture) -> None:
    reply = await request(host, "unit.returning", caplog)
    dataset = one(caplog, "unit.returning")
    trace = dataset["trace"]
    assert WORK_MS <= trace["exec_time"] <= trace["round_trip"]
    assert trace["span_id"] == reply.span_id
    assert trace["parent_span_id"] == CALLER_SPAN
    # the annotations of a caller's record are under the key every other record uses
    assert dataset["annotations"] == NOTE
    assert "notes" not in dataset


async def test_a_request_response_call_to_an_interceptor_records_its_execution(
        host: Host, caplog: pytest.LogCaptureFixture) -> None:
    reply = await request(host, "unit.manual", caplog)
    assert reply.body == {"hello": "world"}
    # the answer that the caller reads says who answered, under which span, and how long it took
    assert reply.sender == "unit.manual"
    assert reply.span_id is not None
    assert SPAN.fullmatch(reply.span_id)
    assert reply.exec_time is not None
    assert reply.exec_time >= WORK_MS
    assert reply.annotations == NOTE
    dataset = one(caplog, "unit.manual")
    trace = dataset["trace"]
    assert WORK_MS <= trace["exec_time"] <= trace["round_trip"]
    assert trace["span_id"] == reply.span_id
    assert trace["parent_span_id"] == CALLER_SPAN
    assert trace["success"] is True
    assert dataset["annotations"] == NOTE


async def test_the_error_of_an_interceptor_records_its_execution_too(
        host: Host, caplog: pytest.LogCaptureFixture) -> None:
    reply = await request(host, "unit.failing", caplog)
    assert reply.get_status() == 409
    assert reply.exec_time is not None
    assert reply.exec_time >= WORK_MS
    dataset = one(caplog, "unit.failing")
    trace = dataset["trace"]
    assert trace["status"] == 409
    assert trace["success"] is False
    assert trace["exec_time"] >= WORK_MS
    assert SPAN.fullmatch(trace["span_id"])
    assert dataset["annotations"] == NOTE


async def test_a_relayed_answer_keeps_the_time_and_the_sender_of_its_writer(
        host: Host, caplog: pytest.LogCaptureFixture) -> None:
    reply = await request(host, "unit.relaying", caplog)
    assert reply.body == "relayed"
    assert reply.exec_time == 12.5
    assert reply.sender == "unit.remote"
    # the span is the relaying function's: its record is the caller's record of this call
    trace = one(caplog, "unit.relaying")["trace"]
    assert trace["span_id"] == reply.span_id
    assert SPAN.fullmatch(trace["span_id"])
    assert trace["exec_time"] == 12.5


async def test_only_the_answer_takes_the_execution(
        host: Host, caplog: pytest.LogCaptureFixture) -> None:
    reply = await request(host, "unit.busy", caplog)
    assert reply.body == "done"
    assert reply.annotations == NOTE
    await asyncio.sleep(0.05)
    assert [e.body for e in host.side] == ["aside", "segment"]
    for event in host.side:
        assert event.exec_time is None
        assert event.span_id is None
        assert event.annotations == {}


@pytest.mark.parametrize("route", ["unit.returning.noted", "unit.sending.noted"])
async def test_an_answer_holds_the_annotations_of_its_execution_and_no_others(
        host: Host, caplog: pytest.LogCaptureFixture, route: str) -> None:
    # the Java engine's rule: a returned envelope transports its body, its headers and its
    # status, and the answer's annotations are those the execution wrote with annotate_trace
    reply = await request(host, route, caplog)
    assert reply.body == "labelled"
    assert reply.annotations == NOTE
    assert one(caplog, route)["annotations"] == NOTE


@pytest.mark.parametrize("route", ["unit.returning.bare", "unit.sending.bare"])
async def test_an_execution_that_annotates_nothing_answers_with_no_annotations(
        host: Host, caplog: pytest.LogCaptureFixture, route: str) -> None:
    reply = await request(host, route, caplog)
    assert reply.body == "labelled"
    assert reply.annotations == {}
    assert "annotations" not in one(caplog, route)


@pytest.mark.parametrize("route", ["unit.returning.noted", "unit.sending.noted"])
async def test_an_execution_without_a_trace_answers_with_its_annotations_too(
        host: Host, caplog: pytest.LogCaptureFixture, route: str) -> None:
    # the Java engine's worker attaches them whether or not the request carries a trace: a
    # function there always has a trace context, and without a trace its id is empty
    with caplog.at_level("INFO", logger="distributed.tracing"):
        reply = await PostOffice(registry=host.registry).request(route, {}, timeout_ms=5000)
    assert reply.trace_id is None
    assert reply.annotations == NOTE
    assert datasets(caplog, route) == []


async def test_a_function_answered_through_a_reply_route_runs_under_the_trace(
        host: Host, caplog: pytest.LogCaptureFixture) -> None:
    event = EventEnvelope(to="unit.manual", body={}).set_reply_to("unit.callback")
    event.set_trace(TRACE_ID, "TEST /callback").set_span_id(CALLER_SPAN)
    with caplog.at_level("INFO", logger="distributed.tracing"):
        assert host.registry.send_event(event)
        await asyncio.sleep(WORK_MS / 1000 + 0.2)
    # the interceptor's own record was right already: its worker awaits the handler
    manual = one(caplog, "unit.manual")["trace"]
    assert manual["exec_time"] >= WORK_MS
    assert manual["parent_span_id"] == CALLER_SPAN
    # the function that receives the answer is the child of the interceptor's span
    received = one(caplog, "unit.callback")["trace"]
    assert received["id"] == TRACE_ID
    assert received["path"] == "TEST /callback"
    assert received["parent_span_id"] == manual["span_id"]
    assert received["from"] == "unit.manual"


async def test_a_wire_rpc_to_an_interceptor_leaves_the_function_record(
        serve: Serve, host: Host, caplog: pytest.LogCaptureFixture) -> None:
    # what a call to a function that returns its answer leaves (test_event_stream): the edge, the
    # ingress and the function's round-trip record, with the span the answer carries
    async with serve(host.registry) as base, PostOffice() as po:
        with caplog.at_level("INFO", logger="distributed.tracing"), \
                trace_context(TRACE_ID, "TEST /wire", span_id=CALLER_SPAN):
            reply = await po.request("unit.manual", {}, endpoint=f"{base}/api/event",
                                     timeout_ms=5000)
            await asyncio.sleep(0.05)  # the edge's record follows the response
    assert reply.body == {"hello": "world"}
    assert reply.exec_time is not None
    assert reply.exec_time >= WORK_MS
    assert reply.annotations == NOTE
    ingress = one(caplog, "event.api.service")["trace"]
    edge = one(caplog, "http.request")["trace"]
    dataset = one(caplog, "unit.manual")
    function = dataset["trace"]
    assert function["parent_span_id"] == ingress["span_id"]
    assert function["span_id"] == reply.span_id
    assert WORK_MS <= function["exec_time"] <= function["round_trip"]
    assert edge["exec_time"] >= function["round_trip"]
    assert dataset["annotations"] == NOTE


async def test_a_wire_rpc_to_an_interceptor_that_does_not_answer_records_the_timeout(
        serve: Serve, host: Host, caplog: pytest.LogCaptureFixture) -> None:
    async with serve(host.registry) as base, PostOffice() as po:
        with caplog.at_level("INFO", logger="distributed.tracing"), \
                trace_context(TRACE_ID, "TEST /wire", span_id=CALLER_SPAN):
            reply = await po.request("unit.silent", {}, endpoint=f"{base}/api/event",
                                     timeout_ms=1000)  # the floor of the host's x-ttl
            await asyncio.sleep(0.05)
    assert reply.get_status() == 408
    function = one(caplog, "unit.silent")["trace"]
    assert function["status"] == 408
    assert function["success"] is False
    assert function["parent_span_id"] == one(caplog, "event.api.service")["trace"]["span_id"]
    assert one(caplog, "http.request")["trace"]["status"] == 408


async def test_a_wire_call_that_is_no_rpc_keeps_the_one_record_of_the_execution(
        serve: Serve, host: Host, caplog: pytest.LogCaptureFixture) -> None:
    # a streaming-capable call carries no rpc tag, so the execution writes its own record and
    # the host adds none
    async with serve(host.registry) as base, PostOffice() as po:
        with caplog.at_level("INFO", logger="distributed.tracing"), \
                trace_context(TRACE_ID, "TEST /wire", span_id=CALLER_SPAN):
            events = [e async for e in po.stream("unit.manual", {}, endpoint=f"{base}/api/event",
                                                 timeout_ms=5000)]
            await asyncio.sleep(0.05)
    assert [e.body for e in events] == [{"hello": "world"}]
    function = one(caplog, "unit.manual")["trace"]
    assert function["exec_time"] >= WORK_MS
    assert "round_trip" not in function
