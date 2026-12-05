"""
Function registry and the @preload decorator.

Mirrors the engines' PreLoad vocabulary: a function is registered under a
route name - or a comma-separated list of route names, aliases of the same
function - with an instance count (its concurrency limit) and a private flag.
Handlers take ``(headers: dict[str, str], body)`` — the same two-part input as a
TypedLambdaFunction — and return the reply body (or an EventEnvelope for full
control of status and reply headers).

Both ``async def`` and plain ``def`` handlers are first-class, because Python
has two library ecosystems: plain ``def`` wraps the synchronous world
(``requests``, NumPy/pandas and most ML inference stacks, database drivers)
and runs in the default executor so a blocking call never stalls the event
loop — the Python analog of the Java engine's virtual threads; ``async def``
serves asyncio-native I/O and function composition. Detection is automatic
(``inspect.iscoroutinefunction``); sync handlers compose siblings via
``PostOffice.request_sync`` / ``send_sync`` (the sync bridge in client.py).
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .bus import EventBus, stamp_answer
from .envelope import Body, EventEnvelope

# the function contract: (headers, body) in, reply body (or EventEnvelope) out -
# mirrors the node package's exported Handler type
Handler = Callable[[dict[str, str], Body], Any]

# the engines' @EventInterceptor contract: (headers, raw envelope) in, replies
# sent manually via reply_to, return value discarded - the streaming producer
# and relay-function signature
InterceptorHandler = Callable[[dict[str, str], EventEnvelope], Any]

_ROUTE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def validate_route(route: str) -> str:
    route = (route or "").strip()
    if not _ROUTE_PATTERN.fullmatch(route) or "." not in route:
        raise ValueError(
            f"Invalid route name '{route}' - use lowercase letters, digits, "
            "period, hyphen or underscore with at least one period")
    return route


_ROUTE_SEPARATORS = re.compile(r"[,\s]+")


def split_routes(route: str) -> list[str]:
    """The engines' PreLoad ``route`` value: one route name, or a comma-separated
    list of names that are aliases of the same function.

    Mirrors the Java engine, which splits the annotation's value on commas and
    spaces and drops empty segments: every name is validated, a repeated name
    counts once (order kept), and a value with no name at all is refused the
    way the engine refuses it - ``missing service route(s)``.
    """
    names: list[str] = []
    for name in _ROUTE_SEPARATORS.split(route or ""):
        if name and name not in names:
            names.append(validate_route(name))
    if not names:
        raise ValueError("Unable to preload - missing service route(s)")
    return names


@dataclass
class ServiceDef:
    route: str
    handler: Handler | InterceptorHandler
    instances: int = 10
    private: bool = False
    is_async: bool = False
    # the engines' @EventInterceptor flavor: the handler receives the raw
    # EventEnvelope as its second argument (reply_to and correlation id travel
    # the engines' way), replies manually via reply_to, and its return value
    # is discarded. Streaming producers and relay functions are interceptors.
    interceptor: bool = False


class FunctionRegistry:
    def __init__(self) -> None:
        self._services: dict[str, ServiceDef] = {}
        # the registry's own dispatch pipeline (see bus.py) - shared by the
        # HTTP host and the local side of PostOffice
        self.bus = EventBus()
        self.bus.bind_registry(self)

    def register(self, route: str, handler: Handler | InterceptorHandler, *,
                 instances: int = 10, private: bool = False,
                 interceptor: bool = False) -> ServiceDef:
        route = validate_route(route)
        service = ServiceDef(
            route=route,
            handler=handler,
            instances=max(1, int(instances)),
            private=bool(private),
            is_async=inspect.iscoroutinefunction(handler),
            interceptor=bool(interceptor),
        )
        self._services[route] = service
        return service

    def get(self, route: str) -> ServiceDef | None:
        return self._services.get(route)

    def exists(self, route: str) -> bool:
        return route in self._services

    def routes(self) -> dict[str, ServiceDef]:
        return dict(self._services)

    def send_event(self, event: EventEnvelope) -> bool:
        """The reply_to mechanism: deliver one envelope to a LOCAL reply sink
        or registered function, drop-n-forget (simple routing, never across
        the wire - cross-wire replies ride the Event-over-HTTP SSE response).
        Returns False when the target no longer exists, so a late segment is
        a no-op drop, the engines' semantics."""
        route = event.to
        if not route:
            return False
        # the answer of a function that answers for itself carries its execution
        stamp_answer(event)
        if self.bus.offer_sink(route, event):
            return True
        service = self._services.get(route)
        if service is None:
            return False
        self.bus.publish_envelope(service, event)
        return True


# the default registry used by @preload and platform.run()
default_registry = FunctionRegistry()


def preload(route: str, instances: int = 10, private: bool = False,
            interceptor: bool = False):
    """Register a function handler under a route name (engine PreLoad analog).

    Usage::

        @preload(route="hello.python", instances=10)
        def handle_event(headers: dict[str, str], body):
            return {"text": body["text"].upper()}

    ``route`` is one route name or a comma-separated list of names - the
    engines' ``@PreLoad(route = "hello.declarative, hello.world")``: every name
    is registered as the same function with the same ``instances`` and
    visibility, so the second and later names are aliases of the first. A
    handler reads the name it was called as from ``get_trace().route`` (the
    engines' ``my_route``)::

        @preload(route="hello.declarative, hello.world", instances=10)
        async def echo(headers: dict[str, str], body):
            return {"body": body, "headers": headers}

    An ``interceptor=True`` handler receives the raw :class:`EventEnvelope`
    as its second argument and replies manually (the engines'
    ``@EventInterceptor``) - the streaming producer pattern::

        @preload(route="hello.tokens", instances=10, interceptor=True)
        async def stream_tokens(headers: dict[str, str], event: EventEnvelope):
            out = EventStreamWriter.from_request(event)
            out.first(200, "text/event-stream")
            out.write("hello")
            out.close()
    """
    routes = split_routes(route)

    def wrapper(fn: Handler | InterceptorHandler) -> Handler | InterceptorHandler:
        for name in routes:
            default_registry.register(name, fn, instances=instances, private=private,
                                      interceptor=interceptor)
        return fn
    return wrapper
