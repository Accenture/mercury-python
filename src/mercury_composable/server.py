"""
The Event API host: POST /api/event, exactly as the engines speak it.

Behavior mirrors the Java engine's EventApiService:

- Request body = event envelope bytes; ``x-ttl`` header (ms, floor 1000) bounds
  the handler execution; ``x-async: true`` means drop-n-forget (HTTP 202 with an
  ack envelope ``{type: async, delivered: true, time}``).
- Reply body is always envelope bytes with ``content-type:
  application/octet-stream``. Transport-level failures produced by this host
  (400 undecodable / missing route, 403 private, 404 unknown route, 408
  timeout, 413 a body over the 16 MiB the host reads into memory) set the HTTP
  status as well; a handler's own result — including an AppException or an
  unexpected exception — rides HTTP 200 with the status inside the envelope,
  exactly like an engine function's reply.
- Reserved header hygiene: ``x-event-api`` (the engines' relay recursion
  guard) and transported ``my_*`` keys are removed from the handler's header
  view; the ``my_cid`` tag is injected as the read-only ``my_correlation_id``
  header, per the wire-format contract.
- The host also serves the engines' actuator endpoints (``/info``,
  ``/info/routes``, ``/env``, ``/health``, ``/livenessprobe``) for
  operations and Kubernetes probes - see :mod:`mercury_composable.actuator`.
- With ``rest.automation=true`` the host also serves the entries of ``rest.yaml``
  - the engines' REST automation, one server and one port - in front of its own
  paths, an extension's routes and the static folder (see
  :mod:`mercury_composable.rest_automation`).
- A traced call leaves the records a Java or Rust callee leaves for the same
  call, so a span lineage stays continuous into this host: ``http.request``
  (``POST /api/event``, the edge's round trip, parented onto the caller's span
  - the envelope's span, else the ``traceparent`` header's), ``event.api.service``
  (the ingress, parented onto the edge) and, for an RPC, the function's
  round-trip record with the responder's span (the caller side's record in
  the engines); a drop-n-forget or streaming function emits its own record,
  parented onto the service. An untraced call records nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from . import log_context, otel
from .actuator import Actuator, app_origin
from .bus import DeliveryTimeout, EventBus, round_trip_record
from .config import AppConfig, app_config, whole_number
from .envelope import EventEnvelope, iso_utc
from .event_stream import (
    DATA,
    STREAM_CALLER_REQUIRED,
    TEXT_EVENT_STREAM,
    data_frame,
    envelope_frame,
    exception_envelope,
    keep_alive_ms,
    stream_signal,
)
from .exceptions import AppException
from .log import get_logger, mask_url
from .registry import FunctionRegistry, ServiceDef, default_registry
from .rest_automation import (
    MAX_BODY_BYTES,
    SERIALIZER_ERRORS,
    RestAutomation,
    body_too_large,
    unrendered,
)
from .static_content import StaticContent, resolve_folder
from .trace import MY_CID_TAG, MY_CORRELATION_ID, RPC_TAG

OCTET_STREAM = "application/octet-stream"
X_TTL = "x-ttl"
X_ASYNC = "x-async"
X_EVENT_API = "x-event-api"
# the engines' reserved route name for the Event-over-HTTP ingress
EVENT_API_SERVICE = "event.api.service"
SERVER_PORT = "rest.server.port"
DEFAULT_PORT = 8085
# the edge's own service name and path in its round-trip record (the engines' REST edge)
HTTP_REQUEST = "http.request"
EDGE_PATH = "POST /api/event"
TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
# an extension's route mounter: it receives the host's application and adds its own routes
RouteMounter = Callable[[web.Application], None]

log = get_logger("mercury.server")


def _transport_error(status: int, message: str) -> web.Response:
    reply = EventEnvelope().set_status(status).set_body(message)
    return web.Response(status=status, body=reply.to_bytes(), content_type=OCTET_STREAM)


def _relay(route: str | None, reply: EventEnvelope) -> tuple[web.Response, int, str | None]:
    """A single-shot reply as the HTTP 200 that carries its envelope, with the status and the
    error for the edge's record. A reply the wire codec refuses - a type MsgPack does not hold - is
    answered as any other reply that cannot be rendered: a 500, here an envelope as every
    transport failure of this endpoint is."""
    try:
        body = reply.to_bytes()
    except SERIALIZER_ERRORS as e:
        failure = unrendered(route, e)
        return _transport_error(failure.status, failure.message), failure.status, failure.message
    return web.Response(status=200, body=body, content_type=OCTET_STREAM), 200, None


def _ttl(request: web.Request) -> int:
    """The ``x-ttl`` header in milliseconds, floor 1000 - the bound on the handler's execution;
    a value that is no whole number counts as none."""
    return max(1000, whole_number(request.headers.get(X_TTL)) or 0)


def server_port(config: AppConfig) -> int:
    """The port ``rest.server.port`` names (8085 without one): a whole number up to 65535, 0 for
    one the system picks. The Java engine starts no server for a value it cannot read, without a
    word; here such a value stops the start, by name."""
    value = config.get(SERVER_PORT)
    port = whole_number(DEFAULT_PORT if value is None else value)
    if port is None or port > 65535:
        raise AppException(400, f"{SERVER_PORT} must be a port number from 0 to 65535")
    return port


def _caller_span(request: web.Request, event: EventEnvelope) -> str | None:
    """The remote caller's span: the one on the envelope (the engines' PostOffice stamps
    the calling function's span), else the W3C traceparent header's."""
    if event.span_id:
        return event.span_id
    match = TRACEPARENT.match((request.headers.get("traceparent") or "").strip().lower())
    return match.group(2) if match else None


class _Edge:
    """The trace records of one traced call through the /api/event edge - what a Java or
    Rust callee leaves for the same call: ``http.request`` (the edge's round trip, the
    backend's SERVER span, parented onto the caller's span) and ``event.api.service`` (the
    ingress, parented onto the edge); the relayed event carries the service's span, so the
    function parents onto it. An RPC adds the function's round-trip record - the caller
    side's record in the engines (InboxBase) - with the responder's span from the reply."""

    def __init__(self, bus: EventBus, event: EventEnvelope, caller_span: str | None) -> None:
        self.bus = bus
        self.trace_id = event.trace_id or ""
        self.trace_path = event.trace_path
        self.route = event.to or ""
        self.caller_span = caller_span
        self.edge_span = secrets.token_hex(8)
        self.service_span = secrets.token_hex(8)
        self.start = iso_utc()
        self.started = time.perf_counter()

    def _elapsed(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 3)

    def record_service(self) -> None:
        """The ingress record, when the event is handed on - the engines' EventApiService
        execution, parented onto the edge."""
        self.bus.emit({
            "origin": app_origin(), "id": self.trace_id, "path": EDGE_PATH, "service": EVENT_API_SERVICE,
            "start": self.start, "from": HTTP_REQUEST, "exec_time": self._elapsed(), "status": 200,
            "success": True, "span_id": self.service_span, "parent_span_id": self.edge_span,
        })

    def record_function(self, sender: str | None, reply: EventEnvelope, dispatched: str,
                        started: float) -> None:
        """The RPC's round-trip record, parented onto the service - the engines' InboxBase
        record for the relayed call."""
        self.bus.emit(round_trip_record(service=self.route, sender=sender, trace_id=self.trace_id,
                                        trace_path=self.trace_path, reply=reply,
                                        parent_span_id=self.service_span, start=dispatched,
                                        round_trip_ms=(time.perf_counter() - started) * 1000),
                      reply.annotations)

    def record_edge(self, status: int, error: str | None = None) -> None:
        """The edge's round-trip record when the response is complete - the engines' REST
        edge: the whole call under the caller's span, the HTTP status sent."""
        trace: dict[str, Any] = {
            "origin": app_origin(), "id": self.trace_id, "path": EDGE_PATH, "service": HTTP_REQUEST,
            "start": self.start, "exec_time": self._elapsed(), "status": status, "success": status < 400,
            "span_id": self.edge_span,
        }
        if self.caller_span:
            trace["parent_span_id"] = self.caller_span
        if status >= 400 and error:
            trace["exception"] = error
        self.bus.emit(trace)


def _handler_headers(event: EventEnvelope) -> dict[str, str]:
    headers = {k: v for k, v in event.headers.items()
               if k.lower() != X_EVENT_API and not k.lower().startswith("my_")}
    my_cid = event.tags.get(MY_CID_TAG)
    if my_cid:
        headers[MY_CORRELATION_ID] = my_cid
    return headers


def _handler_event(service: ServiceDef, event: EventEnvelope, headers: dict[str, str],
                   sink_route: str) -> EventEnvelope:
    """The envelope an interceptor receives: the body with the filtered headers, the sink as
    its reply address, and the caller's tags, correlation id, trace and span carried over."""
    handler_event = EventEnvelope(to=event.to, body=event.body, headers=headers)
    handler_event.set_reply_to(sink_route)
    if event.tags:
        # engine-managed tags (e.g. the business correlation-id) ride the
        # delivered envelope verbatim, the engines' way
        handler_event.tags = dict(event.tags)
    if event.cid:
        handler_event.set_correlation_id(event.cid)
    if event.trace_id:
        handler_event.set_trace(event.trace_id, event.trace_path or service.route)
    if event.span_id:
        # the service's span (the caller's when the call is untraced at the
        # edge) - the handler's span parents onto it
        handler_event.set_span_id(event.span_id)
    if event.sender:
        handler_event.set_from(event.sender)
    return handler_event


class _Segment(NamedTuple):
    """The wire consequence of one sink envelope in envelope mode (the Node twin's
    ``classifySegment``): the frame to write, the status that ends the stream (``None``
    while it continues) and whether the envelope is a warned drop."""

    frame: bytes | None = None
    status: int | None = None
    warn: bool = False


def _classify_segment(event: EventEnvelope) -> _Segment:
    """A data frame (raw or escape-hatch), a terminal envelope frame that ends the response
    cleanly (no cosmetic frames on this wire), the in-band terminal for the bus's
    uncaught-interceptor-exception contract, or a warned drop."""
    marker = stream_signal(event)
    if marker == DATA:
        return _Segment(frame=data_frame(event, first_frame=False))
    if marker is not None:
        # eof or exception: the terminal envelope frame ends the response
        return _Segment(frame=envelope_frame(event),
                        status=event.get_status() if event.has_error() else 200)
    if event.has_error():
        # the bus's error contract for an uncaught interceptor exception
        # mid-stream - fail in-band with the exact status
        message = str(event.body) if event.body is not None else "Stream failed"
        return _Segment(frame=envelope_frame(exception_envelope(event.get_status(), message)),
                        status=event.get_status())
    return _Segment(warn=True)


class EventApiServer:
    """Thin ingress: protocol guards + header hygiene, then the registry's bus."""

    def __init__(self, registry: FunctionRegistry | None = None):
        self.registry = registry or default_registry
        self.actuator = Actuator(self.registry)
        # the static content folder is resolved from the configuration at construction, as the
        # Actuator's settings are
        self.static = StaticContent(resolve_folder(app_config()))
        # REST automation (rest.automation=true): the routing table of rest.yaml, loaded at
        # construction so a misconfigured entry fails the start, never a request
        self.rest: RestAutomation | None = RestAutomation.load(app_config(), self)
        # read here for the same reason: a keep-alive that is no duration stops the start, and so
        # does a log context switch that is neither true nor false
        keep_alive_ms()
        log_context.enabled(app_config())

    async def handle_event(self, request: web.Request) -> web.StreamResponse:
        try:
            raw = await request.read()
        except web.HTTPRequestEntityTooLarge:
            # a transport failure as the others are - an envelope - not aiohttp's own page
            refusal = body_too_large()
            return _transport_error(refusal.status, refusal.message)
        ttl = _ttl(request)
        is_async = request.headers.get(X_ASYNC, "") == "true"
        try:
            event = EventEnvelope.from_bytes(raw)
        # CompactFormatError is a ValueError - one catch covers the codec errors
        except ValueError as e:
            return _transport_error(400, str(e))
        if not event.to:
            return _transport_error(400, "Missing routing path")
        bus = self.registry.bus
        edge = _Edge(bus, event, _caller_span(request, event)) if event.trace_id else None
        service = self.registry.get(event.to)
        if service is None:
            return self._refuse(edge, 404, f"Route {event.to} not found")
        if service.private:
            return self._refuse(edge, 403, f"{event.to} is private")
        if not event.sender:
            # the engines' EventApiService parity: its PostOffice fills the
            # sender with its own route when the wire envelope carries none
            event.set_from(EVENT_API_SERVICE)
        if edge:
            # the relayed event carries the service's span, so the function
            # parents onto it - the engines' relay
            event.set_span_id(edge.service_span)
            edge.record_service()
        headers = _handler_headers(event)
        if is_async:
            ack = bus.publish(service, headers, event.body, trace_id=event.trace_id,
                              trace_path=event.trace_path, cid=event.cid, envelope=event)
            if edge:
                edge.record_edge(202)
            return web.Response(status=202, body=ack.to_bytes(), content_type=OCTET_STREAM)
        if service.interceptor:
            # interceptor dispatch (the reply_to mechanism): the handler
            # receives the raw envelope with a per-request reply sink as its
            # reply address and answers manually - single-shot or streaming
            return await self._dispatch_interceptor(request, service, event, headers, ttl, edge)
        return await self._deliver(service, event, headers, ttl, edge)

    async def _deliver(self, service: ServiceDef, event: EventEnvelope,
                       headers: dict[str, str], ttl: int, edge: _Edge | None) -> web.Response:
        """The RPC: the function's reply relayed on HTTP 200, or the 408 when the ttl
        expires - the function's round trip and the edge recorded when the call was traced."""
        dispatched, started = iso_utc(), time.perf_counter()
        try:
            reply = await self.registry.bus.deliver(service, headers, event.body, ttl,
                                                    trace_id=event.trace_id,
                                                    trace_path=event.trace_path,
                                                    cid=event.cid, envelope=event)
        except DeliveryTimeout:
            log.warning("Event %s timeout for %d ms (trace_id=%s)", event.to, ttl, event.trace_id)
            if edge:
                timeout = EventEnvelope().set_status(408).set_body(f"Timeout for {ttl} ms")
                edge.record_function(event.sender, timeout, dispatched, started)
                edge.record_edge(408, f"Timeout for {ttl} ms")
            return _transport_error(408, f"Timeout for {ttl} ms")
        log.info("Handled %s status=%d exec_time=%sms trace_id=%s",
                 event.to, reply.get_status(), reply.exec_time, event.trace_id)
        response, status, error = _relay(event.to, reply)
        if edge:
            # the function answered - its own record stands whatever becomes of the reply
            edge.record_function(event.sender, reply, dispatched, started)
            edge.record_edge(status, error)
        return response

    @staticmethod
    def _refuse(edge: _Edge | None, status: int, message: str) -> web.Response:
        """A transport refusal, recorded at the edge when the call was traced."""
        if edge:
            edge.record_service()
            edge.record_edge(status, message)
        return _transport_error(status, message)

    async def _dispatch_interceptor(self, request: web.Request, service: ServiceDef,
                                    event: EventEnvelope, headers: dict[str, str],
                                    ttl: int, edge: _Edge | None = None) -> web.StreamResponse:
        """Dispatch to an interceptor and classify its first reply exactly like
        the engines: unmarked = the classic single-shot response, byte
        identical; marked = the envelope-mode SSE dialect for a caller that
        accepts text/event-stream, or the pinned 406 refusal for one that
        does not."""
        bus = self.registry.bus
        sink_route, queue = bus.open_sink()
        capable = TEXT_EVENT_STREAM in (request.headers.get("accept") or "")
        # the execution of a request-response call writes no record of its own (the rpc tag),
        # so the host writes the function's round trip, as it does for a function that returns
        # its answer; any other call leaves the record its execution writes
        rpc = edge if event.tags.get(RPC_TAG) else None
        dispatched, started = iso_utc(), time.perf_counter()
        try:
            bus.publish_envelope(service, _handler_event(service, event, headers, sink_route))
            try:
                first = await asyncio.wait_for(queue.get(), ttl / 1000)
            except TimeoutError:
                return self._interceptor_timeout(event, ttl, rpc, edge, dispatched, started)
            marker = stream_signal(first)
            if marker is None:
                return self._single_shot(event, first, rpc, edge, dispatched, started)
            if not capable:
                # a streaming reply cannot ride a single-shot response
                if edge:
                    edge.record_edge(406, STREAM_CALLER_REQUIRED)
                return _transport_error(406, STREAM_CALLER_REQUIRED)
            try:
                head = envelope_frame(first)
            except SERIALIZER_ERRORS as e:
                # a head the wire codec refuses, before anything is sent: the single-shot answer
                failure = unrendered(event.to, e)
                if edge:
                    edge.record_edge(failure.status, failure.message)
                return _transport_error(failure.status, failure.message)
            response, status = await self._stream_response(request, queue, first, head, marker, ttl)
            if edge:
                # the engines' edge: a stream failing in-band after its head reports
                # the failure's own status
                edge.record_edge(status)
            return response
        finally:
            bus.close_sink(sink_route)

    @staticmethod
    def _interceptor_timeout(event: EventEnvelope, ttl: int, rpc: _Edge | None,
                             edge: _Edge | None, dispatched: str,
                             started: float) -> web.Response:
        """An interceptor that sent no first reply in time: the 408, recorded for the function
        of a request-response call and at the edge."""
        log.warning("Event %s timeout for %d ms (trace_id=%s)",
                    event.to, ttl, event.trace_id)
        if rpc:
            timeout = EventEnvelope().set_status(408).set_body(f"Timeout for {ttl} ms")
            rpc.record_function(event.sender, timeout, dispatched, started)
        if edge:
            edge.record_edge(408, f"Timeout for {ttl} ms")
        return _transport_error(408, f"Timeout for {ttl} ms")

    @staticmethod
    def _single_shot(event: EventEnvelope, first: EventEnvelope, rpc: _Edge | None,
                     edge: _Edge | None, dispatched: str, started: float) -> web.Response:
        """The classic single-shot reply of an interceptor: a manual answer, or the bus's error
        contract for an uncaught interceptor exception."""
        log.info("Handled %s status=%d exec_time=%sms trace_id=%s",
                 event.to, first.get_status(), first.exec_time, event.trace_id)
        response, status, error = _relay(event.to, first)
        if rpc:
            # the function answered - its own record stands whatever becomes of the reply
            rpc.record_function(event.sender, first, dispatched, started)
        if edge:
            edge.record_edge(status, error)
        return response

    async def _stream_response(self, request: web.Request,
                               queue: asyncio.Queue[EventEnvelope],
                               first: EventEnvelope, head: bytes, first_marker: str,
                               ttl: int) -> tuple[web.StreamResponse, int]:
        """Render the envelope-mode SSE dialect: envelope frames for the head
        (``head``, the first envelope's frame), the terminals and non-text
        segments; raw frames for plain text. The x-ttl allowance (overridable
        by the producer's head control, a whole number of seconds) is the
        per-segment idle; expiry fails the stream in-band with the standard
        408 error body. Keep-alive comments ride while the producer is quiet
        (event.stream.keep.alive, the engines' key)."""
        idle_ms = ttl
        for key, value in first.headers.items():
            if key.lower() == X_TTL:
                seconds = whole_number(value)
                if seconds:
                    idle_ms = seconds * 1000
        response = web.StreamResponse(status=first.get_status())
        response.headers["content-type"] = TEXT_EVENT_STREAM
        response.headers.setdefault("cache-control", "no-cache")
        await response.prepare(request)
        status = first.get_status()
        try:
            await response.write(head)
            if first_marker == DATA:
                status = await self._stream_segments(response, queue, idle_ms)
        except ConnectionError:
            # a disconnected client ends the stream; late segments are no-op drops
            log.debug("Client disconnected from event stream")
        with contextlib.suppress(ConnectionError):
            await response.write_eof()
        return response, status

    async def _stream_segments(self, response: web.StreamResponse,
                               queue: asyncio.Queue[EventEnvelope], idle_ms: int) -> int:
        """Render the segments until the terminal; the status returned is the stream's
        outcome - 200, or an in-band failure's own status - for the edge's record."""
        ping_ms = keep_alive_ms()
        while True:
            event = await self._next_segment(response, queue, idle_ms, ping_ms)
            if event is None:
                # idle expiry - fail in-band (the engines' housekeeper parity)
                seconds = idle_ms // 1000
                frame = envelope_frame(exception_envelope(408, f"Timeout for {seconds} seconds"))
                await response.write(frame)
                return 408
            try:
                segment = _classify_segment(event)
            except SERIALIZER_ERRORS as e:
                # a segment the wire codec refuses fails the stream in band, as an exception does
                failure = unrendered(event.sender, e)
                frame = envelope_frame(exception_envelope(failure.status, failure.message))
                await response.write(frame)
                return failure.status
            if segment.warn:
                log.warning("Dropping event - invalid %s signal", "x-event-stream")
            data, status = segment.frame, segment.status
            if data:
                await response.write(data)
            if status is not None:
                return status

    @staticmethod
    async def _next_segment(response: web.StreamResponse,
                            queue: asyncio.Queue[EventEnvelope],
                            idle_ms: int, ping_ms: int) -> EventEnvelope | None:
        """Wait for the next segment within the idle allowance, emitting SSE
        keep-alive comments while the producer is quiet (best-effort; pings
        never extend the idle allowance)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + idle_ms / 1000
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            wait = min(remaining, ping_ms / 1000) if ping_ms > 0 else remaining
            try:
                return await asyncio.wait_for(queue.get(), wait)
            except TimeoutError:
                if loop.time() >= deadline:
                    return None
                if wait < remaining:
                    # a keep-alive interval has passed
                    with contextlib.suppress(ConnectionError):
                        await response.write(b": ping\n\n")
                # else the allowance's own timer fired a moment before the clock reached the
                # deadline: nothing is written, and the loop waits out what is left

    def create_app(self, routes: Iterable[RouteMounter] = (), *,
                   rest_startup: bool = True) -> web.Application:
        """The Event API application: ``POST /api/event``, the actuator paths, then the routes
        of the extensions given (``Platform.add_routes``), then the static content folder for a
        GET or HEAD and, last, the catch-all that answers the engines' error shape - so the host's
        paths always win, an extension's path wins over a file and a file wins over the catch-all.
        A folder's ``index.html`` replaces the engines' landing page at ``/``. With REST
        automation on, the entries of ``rest.yaml`` come first - the host's paths among them as
        the engines' default entries - and its startup hook validates the table; ``Platform``
        passes ``rest_startup=False`` to append that hook after the extensions' own boot work."""
        app = web.Application(client_max_size=MAX_BODY_BYTES)
        app.router.add_post("/api/event", self.handle_event)
        # the engines' landing page (or the static folder's index.html) + actuator endpoints
        # (see actuator.py)
        root = app.router.add_get("/", self.handle_other)
        for path in ("/info", "/info/routes", "/env", "/health", "/livenessprobe"):
            app.router.add_get(path, self.actuator.handle)
        # an extension's own routes - a reply page, a stream a browser holds - registered
        # after the host's and before the catch-all
        for mount in routes:
            mount(app)
        # any other path: a static file for a GET or HEAD that names one, else the engines'
        # error shape, not aiohttp's default text page (exact routes above win - they are
        # registered first)
        catch_all = app.router.add_route("*", "/{unknown:.*}", self.handle_other)
        if self.rest is not None:
            # the rest.yaml entries win over an extension's routes and over a file; a path nothing
            # claims falls through to the static folder under the static-content rules
            self.rest.attach(app, root, catch_all)
            if rest_startup:
                app.on_startup.append(_lifecycle(self.rest.startup))
        return app

    async def handle_other(self, request: web.Request) -> web.StreamResponse:
        """A path no route claimed, and ``/``: the static folder's file (``index.html`` for a
        folder) when a GET or HEAD names one, else the actuator - the landing page at ``/``, the
        engines' error shape elsewhere."""
        return self.static.serve(request) or await self.actuator.handle(request)


class Platform:
    """Runs the Event API host for the default (or a given) registry."""

    def __init__(self, registry: FunctionRegistry | None = None):
        self.registry = registry or default_registry
        self._startup: list[Callable[[], Awaitable[None]]] = []
        self._shutdown: list[Callable[[], Awaitable[None]]] = []
        self._cleanup: list[Callable[[], Awaitable[None]]] = []
        self._routes: list[RouteMounter] = []

    def on_startup(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Run an async callback inside the server's event loop before the first request is
        served - the place for an extension's asynchronous boot work, such as connecting to a
        peer and registering the routes it serves. A callback that raises stops the application
        before it listens, so a boot failure is a failure to start, never a run-time surprise."""
        self._startup.append(callback)

    def on_shutdown(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Run an async callback the moment the application starts to stop (SIGTERM, SIGINT), while
        the host still holds its connections and before it waits for the requests in flight - the
        place to end a long-lived response, such as a stream a browser holds, which otherwise keeps
        the process alive past a container manager's grace period. The cleanup callbacks run after
        the last request."""
        self._shutdown.append(callback)

    def on_cleanup(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Run an async callback when the application shuts down, after the last request."""
        self._cleanup.append(callback)

    def add_routes(self, mount: RouteMounter) -> None:
        """Mount an extension's own aiohttp routes on the host, in the same process and port as
        ``/api/event``, under the same logging and shutdown - the escape hatch for what a
        ``rest.yaml`` entry cannot express (a WebSocket, a protocol of its own). A page, a JSON
        endpoint or a Server-Sent Events stream is a ``rest.yaml`` entry and a function, as the
        extensions here are written. ``mount`` receives the aiohttp application before the host
        listens and adds its routes; the host's paths (``/api/event``, the actuator) stay the
        host's, a ``rest.yaml`` entry wins over a mounted route, and a mounted route wins over the
        catch-all that answers the engines' error shape."""
        self._routes.append(mount)

    def create_app(self) -> web.Application:
        """The Event API application with this platform's startup, shutdown and cleanup callbacks
        attached, and the opt-in OpenTelemetry forwarder activated on its extension route;
        ``run`` serves it, and a test may serve it with aiohttp's own runner."""
        config = app_config()
        # the opt-in OpenTelemetry forwarder registers on the extension route
        # before the route list is announced; its HTTP client closes with the app
        exporter = otel.activate(config, self.registry)
        server = EventApiServer(self.registry)
        app = server.create_app(self._routes, rest_startup=False)
        for callback in self._startup:
            app.on_startup.append(_lifecycle(callback))
        if server.rest is not None:
            # after the extensions' boot work, which may register the routes the entries name
            app.on_startup.append(_lifecycle(server.rest.startup))
        for callback in self._shutdown:
            app.on_shutdown.append(_lifecycle(callback))
        for callback in self._cleanup:
            app.on_cleanup.append(_lifecycle(callback))
        if exporter is not None:
            closing = exporter
            async def _close_exporter(_app: web.Application) -> None:
                await closing.close()
            app.on_cleanup.append(_close_exporter)
        return app

    def run(self, port: int | None = None, host: str = "127.0.0.1") -> None:
        config = app_config()
        app_name = config.get_property("application.name", "application")
        actual_port = port if port is not None else server_port(config)
        app = self.create_app()
        for route, service in sorted(self.registry.routes().items()):
            visibility = "PRIVATE" if service.private else "PUBLIC"
            log.info("Loaded %s %s, instances=%d", visibility, route, service.instances)
        log.info("Configuration: %s", config.source)
        log.info("%s - Event API service started on port %d", app_name, actual_port)
        web.run_app(app, host=host, port=actual_port, print=None, handle_signals=True,
                    access_log_class=AccessLogger)


def _lifecycle(callback: Callable[[], Awaitable[None]]) -> Callable[[web.Application], Awaitable[None]]:
    async def run(_app: web.Application) -> None:
        await callback()
    return run


class AccessLogger(AbstractAccessLogger):
    """The host's access line: the HTTP library's default line, with its URLs written by the rule
    for a URL in a line (:func:`mercury_composable.mask_url`) - the request target without its
    query string, and the ``Referer`` header without a user id, a password or a query string.
    The line stays on the ``aiohttp.access`` logger, at INFO."""

    @property
    def enabled(self) -> bool:
        return self.logger.isEnabledFor(logging.INFO)

    # the third parameter keeps the name that aiohttp's AbstractAccessLogger gives it
    def log(self, request: web.BaseRequest, response: web.StreamResponse, time: float) -> None:
        if not self.enabled:
            return
        started = datetime.now().astimezone() - timedelta(seconds=time)
        version = request.version
        self.logger.info(
            '%s %s "%s %s HTTP/%d.%d" %d %d "%s" "%s"', request.remote or "-",
            started.strftime("[%d/%b/%Y:%H:%M:%S %z]"), request.method, mask_url(request.path_qs),
            version.major, version.minor, response.status, response.body_length,
            mask_url(request.headers.get("Referer", "-")), request.headers.get("User-Agent", "-"))


platform = Platform()
