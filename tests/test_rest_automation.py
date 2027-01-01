"""REST automation pins: the shared vector file over the pure half, and the edge over real HTTP -
the engines' behaviour, the Rust port's test list as the checklist (RFC-0018)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from yarl import URL

from mercury_composable import (
    AppException,
    AsyncHttpRequest,
    Body,
    EventEnvelope,
    EventStreamWriter,
    FunctionRegistry,
    app_config,
    get_trace,
    load_config,
)
from mercury_composable.event_stream import keep_alive_ms
from mercury_composable.rest_automation import RestAutomation
from mercury_composable.rest_routing import (
    CorsInfo,
    HeaderTransform,
    RoutingTable,
    accept_fallback_type,
    error_body,
    map_response,
    negotiate_stream_type,
    parse_body,
    parse_cookies,
    parse_query,
    parse_timeout,
    parse_upload,
    render_payload,
    stream_text,
)
from mercury_composable.server import EventApiServer

Serve = Callable[[FunctionRegistry], AbstractAsyncContextManager[str]]
VECTORS = Path(__file__).parent / "vectors" / "rest-automation-vectors.json"
# the Node twin pins the same digest: change the file in both packs or in neither
VECTORS_SHA256 = "d7fdef7f56529bdc1faffdefda87bb1cfc70c91600faa8049940e2c594ca3d24"
MY_CID = "my_correlation_id"


@pytest.fixture(scope="module")
def vectors() -> dict[str, Any]:
    with open(VECTORS, encoding="utf-8") as f:
        return json.load(f)


# ---- the shared vectors over the pure half ----


def _route_view(route: Any) -> dict[str, Any]:
    return {"service": route.service, "methods": route.methods, "url": route.url,
            "timeout_ms": route.timeout_ms, "cors": route.cors.id if route.cors else None,
            "headers": route.headers.id if route.headers else None,
            "authentication": route.authentication, "tracing": route.tracing,
            "stream": route.stream, "upload": route.upload, "trace_id_header": route.trace_id_header,
            "correlation_id_header": route.correlation_id_header,
            "traceparent_header": route.traceparent_header}


def test_the_vector_file_is_the_one_the_node_twin_runs(vectors: dict[str, Any]):
    digest = hashlib.sha256(VECTORS.read_bytes()).hexdigest()
    assert digest == VECTORS_SHA256, "update both packs' pins when the shared file changes"
    assert vectors["version"] == 5


def test_vectors_load_cases(vectors: dict[str, Any]):
    for case in vectors["load_cases"]:
        if "error" in case:
            with pytest.raises(AppException) as raised:
                RoutingTable.from_yaml_text(case["yaml"])
            assert raised.value.status == 400, case["name"]
            assert raised.value.message == case["error"], case["name"]
            continue
        table = RoutingTable.from_yaml_text(case["yaml"])
        assert [_route_view(r) for r in table.routes] == case["routes"], case["name"]
        static = table.static_content
        expect_filter = case["static"]["filter"]
        assert static.no_cache_pages == case["static"]["no_cache_pages"], case["name"]
        if expect_filter is None:
            assert static.filter is None, case["name"]
        else:
            assert static.filter is not None
            found_filter = {"path": static.filter.path_list, "exclusion": static.filter.exclusion_list,
                            "service": static.filter.service}
            assert found_filter == expect_filter, case["name"]


def test_vectors_timeout_cases(vectors: dict[str, Any]):
    for case in vectors["timeout_cases"]:
        assert parse_timeout(case["value"]) == case["ms"], case


def test_vectors_match_cases(vectors: dict[str, Any]):
    tables = {name: RoutingTable.from_yaml_text(text) for name, text in vectors["tables"].items()}
    for case in vectors["match_cases"]:
        table = tables[case["table"]]
        found = table.find(case["method"], case["path"])
        if "status" in case:
            assert found is None, case["name"]
            expected = 405 if case["status"] == 405 else 404
            actual = 405 if table.path_matches_any_method(case["path"]) else 404
            assert actual == expected, case["name"]
        else:
            assert found is not None, case["name"]
            assert found.info.service == case["service"], case["name"]
            assert found.path_params == case["params"], case["name"]


def test_vectors_header_transform_cases(vectors: dict[str, Any]):
    for case in vectors["header_transform_cases"]:
        spec = case["transform"]
        transform = HeaderTransform(add=[tuple(pair) for pair in spec.get("add", [])],
                                    drop=list(spec.get("drop", [])), keep=list(spec.get("keep", [])))
        result = transform.apply(case["headers"])
        assert {k.lower(): v for k, v in result.items()} == \
            {k.lower(): v for k, v in case["expect"].items()}, case["name"]


def test_vectors_body_cases(vectors: dict[str, Any]):
    for case in vectors["body_cases"]:
        parsed = parse_body(case["content_type"], case["body"].encode("utf-8"))
        assert parsed.kind == case["kind"], case["name"]
        value = parsed.value.decode("utf-8") if parsed.kind == "bytes" else parsed.value
        assert value == case["value"], case["name"]


def test_vectors_query_and_cookie_cases(vectors: dict[str, Any]):
    for case in vectors["query_cases"]:
        assert parse_query(case["query"]) == case["expect"], case
    for case in vectors["cookie_cases"]:
        assert parse_cookies(case["header"]) == case["expect"], case


def test_vectors_negotiation_cases(vectors: dict[str, Any]):
    for case in vectors["negotiation_cases"]:
        assert accept_fallback_type(case["accept"]) == case["type"], case
    for case in vectors["stream_negotiation_cases"]:
        assert negotiate_stream_type(case["accept"]) == case["type"], case


def _build(spec: dict[str, Any]) -> AsyncHttpRequest:
    request = AsyncHttpRequest()
    if "method" in spec:
        request.set_method(spec["method"])
    if "url" in spec:
        request.set_url(spec["url"])
    if "host" in spec:
        request.set_target_host(spec["host"])
    if "ip" in spec:
        request.set_remote_ip(spec["ip"])
    if "https" in spec:
        request.set_secure(spec["https"])
    if "timeout" in spec:
        request.set_timeout_seconds(spec["timeout"])
    for name, value in spec.get("headers", {}).items():
        request.set_header(name, value)
    for name, value in spec.get("path", {}).items():
        request.set_path_parameter(name, value)
    for name, value in spec.get("query", {}).items():
        request.set_query_parameter(name, value)
    if "body" in spec:
        request.set_body(spec["body"])
    if "query_string" in spec:
        request.set_query_string(spec["query_string"])
    for name, value in spec.get("cookies", {}).items():
        request.set_cookie(name, value)
    for name, value in spec.get("session", {}).items():
        request.set_session_info(name, value)
    for uploaded in spec.get("files", []):
        request.add_file(uploaded["name"], uploaded["content_type"],
                         base64.b64decode(uploaded["content_base64"]), uploaded["tag"])
    return request


def _with_base64(data: dict[str, Any]) -> dict[str, Any]:
    """A map's file bytes as the vector file carries them (JSON holds no bytes)."""
    if "contents" in data:
        data = dict(data)
        data["contents_base64"] = [base64.b64encode(c).decode("ascii") for c in data.pop("contents")]
    return data


def _from_base64(data: dict[str, Any]) -> dict[str, Any]:
    if "contents_base64" in data:
        data = dict(data)
        data["contents"] = [base64.b64decode(c) for c in data.pop("contents_base64")]
    return data


def _read(request: AsyncHttpRequest, key: str) -> Any:
    name, _, argument = key.partition(".")
    attribute = getattr(request, name)
    return attribute(argument) if argument else attribute


def test_vectors_request_model_cases(vectors: dict[str, Any]):
    for case in vectors["request_model_cases"]:
        assert _with_base64(_build(case["build"]).to_map()) == case["map"], case["name"]
    for case in vectors["request_read_cases"]:
        request = AsyncHttpRequest(case["map"])
        for key, expected in case["expect"].items():
            assert _read(request, key) == expected, (case["name"], key)


def test_vectors_upload_read_cases(vectors: dict[str, Any]):
    for case in vectors["upload_read_cases"]:
        request = AsyncHttpRequest(_from_base64(case["map"]))
        expect = case["expect"]
        assert request.is_file == expect["is_file"], case["name"]
        assert request.content_length == expect["content_length"], case["name"]
        assert request.upload_tags == expect["upload_tags"], case["name"]
        files = [{"name": f.name, "content_type": f.content_type, "size": f.size, "tag": f.tag,
                  "content_base64": base64.b64encode(f.content).decode("ascii")} for f in request.files()]
        assert files == expect["files"], case["name"]


UPLOAD_BOUND = 16 * 1024 * 1024


def _upload_body(case: dict[str, Any]) -> bytes:
    """A case's body: text, or base64 where the bytes are no UTF-8."""
    return base64.b64decode(case["body_base64"]) if "body_base64" in case else case["body"].encode("utf-8")


def test_vectors_upload_cases(vectors: dict[str, Any]):
    for case in vectors["upload_cases"]:
        bound = case.get("bound", UPLOAD_BOUND)
        if "error" in case:
            body = _upload_body(case)
            with pytest.raises(AppException) as raised:
                parse_upload(body, case["content_type"], bound)
            assert raised.value.status == case["status"], case["name"]
            assert raised.value.message == case["error"], case["name"]
            continue
        files, fields = parse_upload(_upload_body(case), case["content_type"], bound)
        found = [{"name": f.name, "content_type": f.content_type, "size": f.size, "tag": f.tag,
                  "content_base64": base64.b64encode(f.content).decode("ascii")} for f in files]
        assert found == case["files"], case["name"]
        assert fields == case["fields"], case["name"]


def test_vectors_response_cases(vectors: dict[str, Any]):
    for case in vectors["response_cases"]:
        spec = case["transform"]
        transform = None if spec is None else HeaderTransform(
            add=[tuple(pair) for pair in spec.get("add", [])],
            drop=list(spec.get("drop", [])), keep=list(spec.get("keep", [])))
        cors_spec = case["cors"]
        cors = None if cors_spec is None else CorsInfo(
            "c", headers=[tuple(pair) for pair in cors_spec.get("headers", [])])
        mapped = map_response(status=case["status"], reply_headers=case["reply_headers"],
                              body=case["body"], accept=case["accept"], is_head=case["head"],
                              transform=transform, cors=cors, cid=case["cid"],
                              cid_header=case["cid_header"])
        assert mapped.status == case["expect"]["status"], case["name"]
        assert sorted((n.lower(), v) for n, v in mapped.headers) == \
            sorted((n.lower(), v) for n, v in case["expect"]["headers"]), case["name"]
        assert mapped.body.decode("utf-8") == case["expect"]["body"], case["name"]


def test_vectors_render_cases(vectors: dict[str, Any]):
    for case in vectors["render_cases"]:
        assert render_payload(case["body"], case["type"]).decode("utf-8") == case["text"], case
    for case in vectors["stream_text_cases"]:
        assert stream_text(case["body"]) == case["text"], case
    for case in vectors["error_body_cases"]:
        assert error_body(case["status"], case["message"]) == case["expect"]


def test_bytes_body_rides_raw():
    mapped = map_response(status=200, reply_headers={"content-type": "image/png"}, body=b"\x89PNG",
                          accept="*/*", is_head=False, transform=None, cors=None, cid="c",
                          cid_header="x-correlation-id")
    assert mapped.body == b"\x89PNG"
    assert ("content-type", "image/png") in mapped.headers


# ---- the edge over HTTP ----

REST_YAML = """\
rest:
  - service: "http.echo"
    methods: ['GET', 'POST']
    url: "/api/echo/{user}"
    timeout: 5s
    cors: cors_1
    headers: header_1
  - service: "ghost.service"
    methods: ['GET']
    url: "/api/ghost"
  - service: "plain.text"
    methods: ['GET']
    url: "/index.html"
  - service: "header.probe"
    methods: ['GET', 'HEAD']
    url: "/api/headers"
    headers: header_1
  - service: "request.view"
    methods: ['GET']
    url: "/api/request/view"
  - service: "plain.text"
    methods: ['GET']
    url: "/api/files/*"
  - service: "plain.text"
    methods: ['GET']
    url: "/api/v*/ping"
  - service: "plain.text"
    methods: ['GET']
    url: "/api/mid/*/end"
  - service: "trace.probe"
    methods: ['GET']
    url: "/api/traced"
    tracing: true
  - service: "trace.probe"
    methods: ['GET']
    url: "/api/renamed/traceparent/probe"
    tracing: true
    traceparent.header: "X-Endpoint-Trace"
  - service: "trace.header.echo"
    methods: ['GET']
    url: "/api/echo/headers"
    timeout: 5s
  - service: "plain.text"
    methods: ['GET']
    url: "/api/text"
  - service: "body.probe"
    methods: ['POST']
    url: "/api/probe"
  - service: "slow.text"
    methods: ['GET']
    url: "/api/slow"
    timeout: 1s
  - service: "http.echo"
    methods: ['GET']
    url: "/api/secure"
    authentication: "api.key.check"
  - service: "failing.service"
    methods: ['GET']
    url: "/api/fail"
  - service: "json.error.service"
    methods: ['GET']
    url: "/api/fail/json"
  - service: "envelope.probe"
    methods: ['GET']
    url: "/api/envelope/{user}"
  - service: "token.stream"
    methods: ['POST']
    url: "/api/stream"
    stream: true
    headers: header_1
  - service: "stream.fail"
    methods: ['POST']
    url: "/api/stream/fail"
    stream: true
  - service: "lines.stream"
    methods: ['POST']
    url: "/api/stream/lines"
    stream: true
  - service: "hold.stream"
    methods: ['GET']
    url: "/api/stream/hold"
    stream: true
  - service: "token.stream"
    methods: ['POST']
    url: "/api/stream/single"
  - service: "info.actuator.service"
    methods: ['GET']
    url: "/ops/info"
    authentication: "api.key.check"
  - service: "upload.probe"
    methods: ['POST']
    url: "/api/upload"
    upload: true
cors:
  - id: cors_1
    options:
      - "Access-Control-Allow-Origin: *"
      - "Access-Control-Allow-Methods: GET, POST, OPTIONS"
    headers:
      - "Access-Control-Allow-Origin: ${api.origin:*}"
headers:
  - id: header_1
    response:
      add: ["x-served-by: mercury"]
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@contextmanager
def configured(tmp_path: Path, rest_yaml: str | None, settings: dict[str, Any] | None = None,
               public: dict[str, str] | None = None) -> Iterator[Path]:
    """An application folder whose resources hold the rest.yaml (and a web bundle), loaded as the
    shared configuration with the settings given; a fresh default configuration afterwards."""
    folder = tmp_path / "app"
    (folder / "resources").mkdir(parents=True, exist_ok=True)
    if rest_yaml is not None:
        write(folder / "resources" / "rest.yaml", rest_yaml)
    for name, text in (public or {}).items():
        write(folder / "resources" / "public" / name, text)
    load_config(app_dir=str(folder))
    config = app_config()
    config.set("rest.automation", True)
    for key, value in (settings or {}).items():
        config.set(key, value)
    try:
        yield folder
    finally:
        load_config()


class Probe:
    """What the probe functions observed."""

    def __init__(self) -> None:
        self.trace: tuple[str | None, str | None, str | None] | None = None
        self.datasets: list[dict[str, Any]] = []
        self.registry: FunctionRegistry | None = None
        self.disconnected = 0
        self.watchers: list[asyncio.Task[None]] = []


def build_registry(probe: Probe) -> FunctionRegistry:
    registry = FunctionRegistry()

    async def echo(headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        return {"user": request.path_parameter("user"), "q": request.query_parameter("q"),
                "my_cid": headers.get(MY_CID), "echo_body": request.body, "method": request.method,
                "session": request.session, "headers": request.headers}

    async def plain(_headers: dict[str, str], _body: Body):
        return "plain response"

    async def slow(_headers: dict[str, str], _body: Body):
        await asyncio.sleep(2.5)
        return "late"

    async def body_probe(_headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        value = request.body
        kind = ("missing" if not (isinstance(body, dict) and "body" in body)
                else "null" if value is None
                else "text" if isinstance(value, str) else "bytes" if isinstance(value, bytes)
                else "map" if isinstance(value, dict) else "list" if isinstance(value, list)
                else "other")
        content = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
        return {"kind": kind, "content": content, "query": request.query_parameters_map}

    async def request_view(_headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        return {"q": request.query_parameters_map.get("q"), "single": request.query_parameter("single"),
                "cookie_first": request.cookie("first"), "cookie_second": request.cookie("second"),
                "cookie_header": request.header("cookie"), "query": request.query_string,
                "https": request.is_secure, "ip": request.remote_ip, "timeout": request.timeout_seconds}

    async def api_key_check(_headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        allowed = request.header("x-api-key") == "open-sesame"
        return EventEnvelope().set_header("user", "demo").set_body(allowed)

    async def header_probe(_headers: dict[str, str], _body: Body):
        return (EventEnvelope().set_status(302).set_header("Location", "/somewhere/else")
                .set_header("Content-Type", "application/vnd.demo+json")
                .set_header("Set-Cookie", "first=1; Path=/|second=2; HttpOnly")
                .set_header("X-Custom", "custom-value").set_header("x-stream-id", "stream.100.in")
                .set_header("x-ttl", "10").set_body({"moved": True}))

    async def trace_probe(headers: dict[str, str], _body: Body):
        info = get_trace()
        probe.trace = (info.trace_id if info else None, info.trace_path if info else None,
                       headers.get(MY_CID))
        return "traced"

    async def trace_header_echo(_headers: dict[str, str], body: Body):
        return {"headers": AsyncHttpRequest(body).headers}

    async def failing(_headers: dict[str, str], _body: Body):
        raise AppException(404, "nothing here")

    async def json_error(_headers: dict[str, str], _body: Body):
        return EventEnvelope().set_status(409).set_body('{"custom":true}')

    async def envelope_probe(_headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        return (EventEnvelope().set_status(202).set_header("x-typed-reply", "envelope")
                .set_body({"user": request.path_parameter("user"), "accepted": True}))

    async def token_stream(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "text/event-stream")
        out.write("hello")
        out.write_named("tokens", {"n": 2})
        out.close({"usage": 1})

    async def lines_stream(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "application/json")
        out.write("hello")
        out.write({"n": 2})
        out.close()

    async def stream_fail(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "text/event-stream")
        out.write("partial")
        out.fail(AppException(503, "upstream down"))

    async def hold_stream(_headers: dict[str, str], event: EventEnvelope):
        # a long-lived producer: the head alone, then it watches whether anyone still listens
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "text/event-stream", ttl_seconds=600)
        out.write(None)
        assert out.connected

        async def watch() -> None:
            while out.connected:
                await asyncio.sleep(0.05)
            probe.disconnected += 1

        probe.watchers.append(asyncio.get_running_loop().create_task(watch()))

    async def upload_probe(_headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        return {"files": [{"name": f.name, "type": f.content_type, "size": f.size, "tag": f.tag,
                           "sha256": hashlib.sha256(f.content).hexdigest()} for f in request.files()],
                "query": request.query_parameters_map, "body_present": isinstance(body, dict) and "body" in body,
                "size": request.content_length, "is_file": request.is_file}

    async def forwarder(_headers: dict[str, str], body: Body):
        if isinstance(body, dict):
            probe.datasets.append(body)

    registry.register("http.echo", echo)
    registry.register("plain.text", plain)
    registry.register("slow.text", slow)
    registry.register("body.probe", body_probe)
    registry.register("request.view", request_view)
    registry.register("api.key.check", api_key_check)
    registry.register("header.probe", header_probe)
    registry.register("trace.probe", trace_probe)
    registry.register("trace.header.echo", trace_header_echo)
    registry.register("failing.service", failing)
    registry.register("json.error.service", json_error)
    registry.register("envelope.probe", envelope_probe)
    registry.register("token.stream", token_stream, interceptor=True)
    registry.register("lines.stream", lines_stream, interceptor=True)
    registry.register("stream.fail", stream_fail, interceptor=True)
    registry.register("hold.stream", hold_stream, interceptor=True)
    probe.registry = registry
    registry.register("upload.probe", upload_probe)
    registry.register("distributed.trace.forwarder", forwarder, private=True)
    return registry


@pytest.fixture
def probe() -> Probe:
    return Probe()


@pytest_asyncio.fixture
async def rest_url(tmp_path: Path, probe: Probe, serve: Serve) -> AsyncIterator[str]:
    with configured(tmp_path, REST_YAML, {"http.traceparent.header": "X-Trace-Context"}):
        async with serve(build_registry(probe)) as base:
            yield base


async def http(url: str, method: str = "GET", headers: dict[str, str] | None = None,
               data: bytes | str | None = None) -> tuple[int, list[tuple[str, str]], bytes]:
    """One exchange; the headers as lowercased (name, value) lines so repeats stay visible."""
    async with (
        aiohttp.ClientSession(skip_auto_headers=["Accept", "Accept-Encoding", "User-Agent",
                                             "Content-Type"]) as session,
        session.request(method, url, headers=headers, data=data, allow_redirects=False) as response,
    ):
        return (response.status, [(k.lower(), v) for k, v in response.headers.items()],
                await response.read())


def header(lines: list[tuple[str, str]], name: str) -> str | None:
    return next((v for k, v in lines if k == name), None)


def headers_named(lines: list[tuple[str, str]], name: str) -> list[str]:
    return [v for k, v in lines if k == name]


async def test_function_response_headers_survive_the_rest_boundary(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/headers")
    assert status == 302
    assert header(lines, "location") == "/somewhere/else"
    assert header(lines, "content-type") == "application/vnd.demo+json"
    assert header(lines, "x-custom") == "custom-value"
    assert headers_named(lines, "set-cookie") == ["first=1; Path=/", "second=2; HttpOnly"]
    assert header(lines, "x-served-by") == "mercury"
    assert header(lines, "x-stream-id") is None
    assert header(lines, "x-ttl") is None
    assert json.loads(body) == {"moved": True}


async def test_head_response_carries_headers_but_no_body(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/headers", "HEAD")
    assert status == 302
    assert header(lines, "location") == "/somewhere/else"
    assert header(lines, "content-type") != "application/vnd.demo+json"
    assert body == b""


async def test_get_with_path_query_and_generated_cid(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/echo/eric?q=hello%20world", headers={"Accept": "application/json"})
    assert status == 200
    assert header(lines, "content-type") == "application/json"
    assert header(lines, "x-served-by") == "mercury"
    assert header(lines, "access-control-allow-origin") == "*"
    data = json.loads(body)
    assert data["user"] == "eric"
    assert data["q"] == "hello world"
    assert data["method"] == "GET"
    assert data["my_cid"]
    assert data["my_cid"] == header(lines, "x-correlation-id")


async def test_response_echoes_inbound_correlation_id(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/echo/eric", headers={"X-Correlation-Id": "cid-echo-0101"})
    assert status == 200
    assert header(lines, "x-correlation-id") == "cid-echo-0101"
    assert json.loads(body)["my_cid"] == "cid-echo-0101"


async def test_post_json_body(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/echo/poster", "POST",
                                 {"Content-Type": "application/json", "X-Correlation-Id": "order-777"},
                                 '{"item":"book","qty":2}')
    assert status == 200
    data = json.loads(body)
    assert data["echo_body"] == {"item": "book", "qty": 2}
    assert data["my_cid"] == "order-777"


async def test_body_dispatch_mirrors_the_content_type_rules(rest_url: str):
    async def probe_body(headers: dict[str, str], data: str) -> dict[str, Any]:
        status, _, body = await http(f"{rest_url}/api/probe", "POST", headers, data)
        assert status == 200, body
        return json.loads(body)

    assert (await probe_body({"Content-Type": "application/json"}, '{"item":"book"}'))["kind"] == "map"
    mislabelled = await probe_body({"Content-Type": "application/json"}, "import graph from tutorial-1")
    assert mislabelled["kind"] == "text"
    assert mislabelled["content"] == "import graph from tutorial-1"
    empty = await probe_body({"Content-Type": "application/json"}, "")
    assert empty["kind"] == "map"
    assert empty["content"] == {}
    unsniffed = await probe_body({"Content-Type": "text/plain"}, '{"item":"book"}')
    assert unsniffed["kind"] == "text"
    form = await probe_body({"Content-Type": "application/x-www-form-urlencoded"}, "a=1&b=hello+world")
    assert form["kind"] == "null"
    assert form["query"] == {"a": "1", "b": "hello world"}
    raw = await probe_body({}, '{"item":"book"}')
    assert raw["kind"] == "bytes"
    assert raw["content"] == '{"item":"book"}'


async def test_unknown_path_is_the_engines_404(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/nowhere")
    assert status == 404
    assert header(lines, "content-type") == "application/json"
    assert json.loads(body) == {"status": 404, "message": "Resource not found", "type": "error"}


async def test_entry_without_a_registered_service_is_skipped_at_start(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/ghost")
    assert status == 404
    assert json.loads(body)["message"] == "Resource not found"
    status, _, _ = await http(f"{rest_url}/api/echo/alice")
    assert status == 200


async def test_root_falls_back_to_the_index_html_entry(rest_url: str):
    status, _, body = await http(f"{rest_url}/index.html", headers={"Accept": "text/plain"})
    assert status == 200
    assert body == b"plain response"
    status, _, root = await http(f"{rest_url}/", headers={"Accept": "text/plain"})
    assert status == 200
    assert root == body


async def test_envelope_sets_status_and_headers(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/envelope/carol", headers={"Accept": "application/json"})
    assert status == 202
    assert header(lines, "x-typed-reply") == "envelope"
    assert json.loads(body) == {"user": "carol", "accepted": True}


async def test_function_failure_is_the_standard_error_body(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/fail")
    assert status == 404
    assert header(lines, "content-type") == "application/json"
    assert json.loads(body) == {"status": 404, "message": "nothing here", "type": "error"}
    status, _, body = await http(f"{rest_url}/api/fail/json")
    assert status == 409
    assert body == b'{"custom":true}'


async def test_query_string_is_raw_and_its_values_are_decoded_once(tmp_path: Path, serve: Serve):
    received: list[AsyncHttpRequest] = []

    async def keep(_headers: dict[str, str], body: Body):
        received.append(AsyncHttpRequest(body))
        return "ok"

    registry = FunctionRegistry()
    registry.register("query.keep", keep)
    cases = [
        ("next=https%3A%2F%2Fshop.example%2Fs%3Fq%3Dred%2520shoes%2526hats",
         {"next": "https://shop.example/s?q=red%20shoes%26hats"}),
        ("q=50%2541", {"q": "50%41"}),
        ("q=5%25ab", {"q": "5%ab"}),
        ("q=100%25", {"q": "100%"}),
        ("q=a%2Bb&q=c+d%20e&x=1%262%3D3", {"q": ["a+b", "c d e"], "x": "1&2=3"}),
    ]
    with configured(tmp_path, "rest:\n  - service: query.keep\n    methods: ['GET']\n    url: /api/query\n"):
        async with serve(registry) as base, aiohttp.ClientSession() as session:
            for sent, expected in cases:
                async with session.get(URL(f"{base}/api/query?{sent}", encoded=True)) as response:
                    assert response.status == 200
                assert received[-1].query_parameters_map == expected, sent
                assert received[-1].query_string == sent


async def test_cors_preflight_and_405_without_cors(rest_url: str):
    status, lines, _ = await http(f"{rest_url}/api/echo/any", "OPTIONS")
    assert status == 204
    assert header(lines, "access-control-allow-origin") == "*"
    assert "POST" in (header(lines, "access-control-allow-methods") or "")
    status, _, body = await http(f"{rest_url}/api/text", "OPTIONS")
    assert status == 405
    assert json.loads(body)["message"] == "Method not allowed"


CORS_ERRORS_YAML = """\
rest:
  - service: "cors.slow"
    methods: ['GET']
    url: "/api/slow"
    timeout: 1s
    cors: cors_1
  - service: "cors.slow"
    methods: ['GET']
    url: "/api/refused"
    timeout: 1s
    cors: cors_1
    authentication: "cors.refuse"
  - service: "cors.unrenderable"
    methods: ['GET']
    url: "/api/unrenderable"
    timeout: 1s
    cors: cors_1
  - service: "cors.slow"
    methods: ['POST']
    url: "/api/upload"
    timeout: 1s
    cors: cors_1
    upload: true
  - service: "info.actuator.service"
    methods: ['GET']
    url: "/info"
    timeout: 1s
    cors: cors_1
    authentication: "cors.refuse"
  - service: "info.actuator.service"
    methods: ['POST']
    url: "/info"
    timeout: 1s
    cors: cors_1
    upload: true
  - service: "event.api.service"
    methods: ['POST']
    url: "/api/event"
    timeout: 1s
    cors: cors_1
  - service: "cors.slow"
    methods: ['GET']
    url: "/api/private"
    authentication: "cors.refuse"
cors:
  - id: cors_1
    headers:
      - "Access-Control-Allow-Origin: https://app.example"
"""


async def test_cors_headers_ride_the_errors_of_the_edge(tmp_path: Path, serve: Serve):
    async def slow(_headers: dict[str, str], _body: Body):
        await asyncio.sleep(2.5)

    async def refuse(_headers: dict[str, str], _body: Body):
        return False

    async def unrenderable(_headers: dict[str, str], _body: Body):
        return {"value": object()}

    registry = FunctionRegistry()
    registry.register("cors.slow", slow)
    registry.register("cors.refuse", refuse)
    registry.register("cors.unrenderable", unrenderable)
    with configured(tmp_path, CORS_ERRORS_YAML):
        async with serve(registry) as base:
            malformed = {"Content-Type": "multipart/form-data; boundary=b"}
            # an envelope for the slow function: the built-in Event API outlasts its entry's timeout
            octets = {"Content-Type": "application/octet-stream"}
            slow_event = EventEnvelope(to="cors.slow").to_bytes()
            for method, path, headers, data, expected in (
                ("GET", "/api/slow", None, None, 408),
                ("GET", "/api/refused", None, None, 401),
                ("GET", "/api/unrenderable", None, None, 500),
                ("POST", "/api/upload", malformed, "x", 400),
                ("GET", "/info", None, None, 401),
                ("POST", "/info", malformed, "x", 400),
                ("POST", "/api/event", octets, slow_event, 408),
            ):
                status, lines, _ = await http(f"{base}{path}", method, headers, data)
                assert status == expected, path
                assert header(lines, "access-control-allow-origin") == "https://app.example", path
            # no CORS block, no CORS headers
            status, lines, _ = await http(f"{base}/api/private")
            assert status == 401
            assert header(lines, "access-control-allow-origin") is None


async def test_known_path_wrong_method_is_405(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/text", "PUT")
    assert status == 405
    assert json.loads(body)["message"] == "Method not allowed"


async def test_slow_function_times_out_as_408(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/slow")
    assert status == 408
    assert json.loads(body) == {"status": 408, "message": "Timeout for 1000 ms", "type": "error"}


async def test_authentication_gate_and_session(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/secure")
    assert status == 401
    assert json.loads(body)["message"] == "Unauthorized"
    status, _, body = await http(f"{rest_url}/api/secure", headers={"X-Api-Key": "open-sesame"})
    assert status == 200
    assert json.loads(body)["session"] == {"user": "demo"}
    # a built-in service behind the entry's authentication
    status, _, _ = await http(f"{rest_url}/ops/info")
    assert status == 401
    status, _, body = await http(f"{rest_url}/ops/info", headers={"X-Api-Key": "open-sesame"})
    assert status == 200
    assert "app" in json.loads(body)


async def _wait_for(predicate: Callable[[], bool]) -> None:
    for _ in range(100):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("telemetry not seen")


async def test_edge_starts_trace_and_adopts_the_traceparent_parent(rest_url: str, probe: Probe):
    upstream_trace, upstream_span = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
    status, _, _ = await http(f"{rest_url}/api/traced?flag=on", headers={"traceparent": f"00-{upstream_trace}-{upstream_span}-01",
                               "X-Correlation-Id": "biz-9"})
    assert status == 200
    # the trace path is the method and the path: the query string is left out (RFC-0019)
    assert probe.trace == (upstream_trace, "GET /api/traced", "biz-9")

    def seen() -> bool:
        services = {d["trace"]["service"] for d in probe.datasets}
        return {"http.request", "trace.probe"} <= services
    await _wait_for(seen)
    edge = next(d["trace"] for d in probe.datasets if d["trace"]["service"] == "http.request")
    function = next(d["trace"] for d in probe.datasets if d["trace"]["service"] == "trace.probe")
    assert edge["id"] == upstream_trace
    assert edge["parent_span_id"] == upstream_span
    assert edge["path"] == "GET /api/traced"
    assert edge["status"] == 200
    assert edge["success"]
    assert "from" not in edge
    assert function["parent_span_id"] == edge["span_id"]
    assert function["from"] == "http.request"
    assert function["path"] == "GET /api/traced"
    assert "round_trip" in function


async def test_the_trace_path_leaves_a_fragment_out(rest_url: str, probe: Probe):
    """A browser sends no fragment; where a client does, the trace path ends before it."""
    host, _, port = rest_url.removeprefix("http://").partition(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(b"GET /api/traced?flag=on#top HTTP/1.1\r\nHost: localhost\r\n"
                 b"traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01\r\n"
                 b"Connection: close\r\n\r\n")
    await writer.drain()
    answer = await reader.read()
    writer.close()
    assert answer.startswith(b"HTTP/1.1 200 ")
    assert probe.trace is not None
    assert probe.trace[1] == "GET /api/traced"


async def test_content_negotiation(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/text", headers={"Accept": "text/plain"})
    assert status == 200
    assert header(lines, "content-type") == "text/plain"
    assert body == b"plain response"
    _, lines, body = await http(f"{rest_url}/api/text", headers={"Accept": "*/*"})
    assert header(lines, "content-type") == "application/json"
    assert body == b"plain response"
    _, lines, body = await http(f"{rest_url}/api/echo/html?q=1", headers={"Accept": "text/html"})
    assert header(lines, "content-type") == "text/html"
    assert body.startswith(b"<html><body><pre>\n")
    assert body.endswith(b"\n</pre></body></html>")
    _, lines, body = await http(f"{rest_url}/api/text")
    assert header(lines, "content-type") is None
    assert body == b"plain response"


async def test_request_model_matches_the_engines_keys(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/request/view?q=a&q=b&single=1", headers={"Accept": "application/json", "Cookie": "first=alpha; second=beta",
                                  "X-Forwarded-Proto": "https"})
    assert status == 200
    data = json.loads(body)
    assert data["q"] == ["a", "b"]
    assert data["single"] == "1"
    assert data["cookie_first"] == "alpha"
    assert data["cookie_second"] == "beta"
    assert "cookie_header" not in data  # a null entry is omitted from the JSON
    assert data["query"] == "q=a&q=b&single=1"
    assert data["https"] is True
    assert data["ip"] == "127.0.0.1"
    assert data["timeout"] == 30


async def test_wildcard_grammar(rest_url: str):
    accept = {"Accept": "*/*"}
    assert (await http(f"{rest_url}/api/files/a/b", headers=accept))[0] == 200
    assert (await http(f"{rest_url}/api/files", headers=accept))[0] == 404
    assert (await http(f"{rest_url}/api/v2/ping", headers=accept))[0] == 200
    assert (await http(f"{rest_url}/api/mid/x/end", headers=accept))[0] == 200
    assert (await http(f"{rest_url}/api/mid/end", headers=accept))[0] == 404


async def test_traceparent_header_names(rest_url: str, probe: Probe):
    # the custom global name (http.traceparent.header) delivers the context when the standard is absent
    custom = "1af92f3577b34da6a3ce929d0e0e4701"
    await http(f"{rest_url}/api/traced", headers={"X-Trace-Context": f"00-{custom}-00f067aa0ba902b7-01"})
    assert probe.trace is not None
    assert probe.trace[0] == custom
    # the standard traceparent wins over the custom name
    standard = "3af92f3577b34da6a3ce929d0e0e4703"
    await http(f"{rest_url}/api/traced", headers={"X-Trace-Context": "00-2af92f3577b34da6a3ce929d0e0e4702-00f067aa0ba902b7-01",
                                          "traceparent": f"00-{standard}-00f067aa0ba902b8-01"})
    assert probe.trace is not None
    assert probe.trace[0] == standard
    # the per-endpoint override beats the global name
    endpoint = "5af92f3577b34da6a3ce929d0e0e4705"
    await http(f"{rest_url}/api/renamed/traceparent/probe", headers={"X-Endpoint-Trace": f"00-{endpoint}-00f067aa0ba902b7-01",
                "X-Trace-Context": "00-6af92f3577b34da6a3ce929d0e0e4706-00f067aa0ba902b8-01"})
    assert probe.trace is not None
    assert probe.trace[0] == endpoint
    # no header at all: a fresh trace id, 32 hex
    await http(f"{rest_url}/api/traced")
    assert probe.trace is not None
    assert probe.trace[0] is not None
    assert len(probe.trace[0]) == 32


async def test_endpoint_timeout_rides_the_dataset_as_x_ttl(rest_url: str):
    _, _, body = await http(f"{rest_url}/api/echo/headers", headers={"Accept": "application/json"})
    assert json.loads(body)["headers"]["x-ttl"] == "5000"
    _, _, body = await http(f"{rest_url}/api/echo/headers", headers={"Accept": "application/json", "x-ttl": "1500"})
    assert json.loads(body)["headers"]["x-ttl"] == "1500"


async def test_stream_renders_server_sent_events(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/stream", "POST", {"Accept": "text/event-stream"})
    assert status == 200
    assert header(lines, "content-type") == "text/event-stream"
    assert header(lines, "cache-control") == "no-cache"
    assert header(lines, "x-served-by") == "mercury"
    assert header(lines, "x-correlation-id")
    text = body.decode("utf-8")
    assert "data: hello\n\n" in text
    assert "event: tokens\ndata: {\"n\":2}\n\n" in text
    assert text.endswith("event: done\ndata: {\"usage\":1}\n\n")


async def test_stream_renders_chunked_text_without_sse(rest_url: str):
    # the head's content type wins over Accept: an SSE head stays SSE under */*
    status, lines, _ = await http(f"{rest_url}/api/stream", "POST", {"Accept": "*/*"})
    assert status == 200
    assert header(lines, "content-type") == "text/event-stream"
    # a JSON head renders chunked: text verbatim, a structure as one JSON line, no done frame
    status, lines, body = await http(f"{rest_url}/api/stream/lines", "POST", {"Accept": "*/*"})
    assert status == 200
    assert header(lines, "content-type") == "application/json"
    assert body == b'hello{"n":2}\n'


async def test_stream_failure_in_band(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/stream/fail", "POST", {"Accept": "text/event-stream"})
    assert status == 200
    text = body.decode("utf-8")
    assert "data: partial\n\n" in text
    assert text.endswith('event: error\ndata: {"status":503,"message":"upstream down","type":"error"}\n\n')


async def test_a_client_that_leaves_a_stream_is_noticed_at_the_next_keep_alive(rest_url: str, probe: Probe):
    """A device's feed is quiet for as long as nothing changes, so the idle allowance never tells the edge that the
    client is gone: the keep-alive comment does - a ping that cannot be written ends the stream and closes the
    sink, and the producer's ``connected`` turns false, so a long-lived producer stops."""
    app_config().set("event.stream.keep.alive", "200ms")
    async with aiohttp.ClientSession() as session:
        response = await session.get(f"{rest_url}/api/stream/hold")
        assert response.status == 200
        assert response.headers["content-type"] == "text/event-stream"
        assert probe.registry is not None
        assert len(probe.registry.bus._sinks) == 1
        response.close()  # the client leaves without reading
    await asyncio.sleep(1.0)
    assert probe.disconnected == 1, "the producer learnt that nobody listens"
    assert probe.registry.bus._sinks == {}, "the edge closed the sink"
    for watcher in probe.watchers:
        assert watcher.done()


async def test_streaming_function_without_the_stream_flag_answers_single_shot(rest_url: str):
    status, lines, body = await http(f"{rest_url}/api/stream/single", "POST", {"Accept": "text/plain"})
    assert status == 200
    # the first event completes the exchange (the engines' rule): the head's content type and
    # the first segment's text, nothing more
    assert header(lines, "content-type") == "text/event-stream"
    assert body == b"hello"


async def test_default_entries_serve_the_host_paths(rest_url: str):
    event = EventEnvelope(to="plain.text")
    async with (
        aiohttp.ClientSession() as session,
        session.post(f"{rest_url}/api/event", data=event.to_bytes(),
                     headers={"content-type": "application/octet-stream", "x-ttl": "5000"}) as response,
    ):
        assert response.status == 200
        reply = EventEnvelope.from_bytes(await response.read())
    assert reply.body == "plain response"
    status, _, body = await http(f"{rest_url}/info")
    assert status == 200
    assert "app" in json.loads(body)
    status, _, _ = await http(f"{rest_url}/livenessprobe")
    assert status == 200


NAMES_YAML = """\
rest:
  - service: "names.view"
    methods: ['GET', 'POST']
    url: "/names/{__proto__}/{constructor}"
    authentication: "names.auth"
    upload: true
"""
# what the function behind the entry sees of the requests of the test below, the same in both packs
NAMES_SEEN: dict[str, Any] = {
    "path": {"__proto__": "one", "constructor": "two"},
    "query": {"__proto__": "q1", "constructor": ["q2", "q3"], "toString": "q4"},
    "cookies": {"__proto__": "k1", "constructor": "k2"},
    "session": {"__proto__": "s1", "constructor": "s2"},
    "header": "h1",
    "absent": {"query": True, "cookie": True, "session": True, "path": True},
}


async def test_a_name_every_object_of_the_twin_carries_is_a_name_like_any_other(tmp_path: Path, serve: Serve):
    """``__proto__``, ``constructor`` and ``toString`` - names every object of the Node.js twin
    carries - as a query parameter, a form field, an upload's field, a cookie, a header, a path
    parameter and a session key reach the function as plain values, and one the request does not
    hold reads as any name it does not hold: the same request reads the same in both packs."""
    registry = FunctionRegistry()

    async def auth(_headers: dict[str, str], _body: Body):
        return EventEnvelope().set_header("__proto__", "s1").set_header("constructor", "s2").set_body(True)

    async def view(_headers: dict[str, str], body: Body):
        request = AsyncHttpRequest(body)
        return {"path": request.path_parameters, "query": request.query_parameters_map,
                "cookies": request.cookies, "session": request.session, "header": request.header("__proto__"),
                "absent": {"query": request.query_parameter("valueOf") is None,
                           "cookie": request.cookie("toString") is None,
                           "session": request.session_info("toString") is None,
                           "path": request.path_parameter("toString") is None}}

    registry.register("names.auth", auth)
    registry.register("names.view", view)
    sent = {"Cookie": "__proto__=k1; constructor=k2", "__proto__": "h1"}
    with configured(tmp_path, NAMES_YAML):
        async with serve(registry) as base:
            url = f"{base}/names/one/two"
            status, _, body = await http(f"{url}?__proto__=q1&constructor=q2&constructor=q3&toString=q4", headers=sent)
            assert status == 200
            assert json.loads(body) == NAMES_SEEN
            # a form's fields, and an upload's, join the query parameters under the same names
            status, _, body = await http(url, "POST", {**sent, "Content-Type": "application/x-www-form-urlencoded"},
                                         "__proto__=q1&constructor=q2&constructor=q3&toString=q4")
            assert status == 200
            assert json.loads(body) == {**NAMES_SEEN, "query": {**NAMES_SEEN["query"], "constructor": "q3"}}
            headers, multipart = multipart_body(text_field("__proto__", "q1"), text_field("toString", "q4"))
            status, _, body = await http(url, "POST", {**sent, **headers}, multipart)
            assert status == 200
            assert json.loads(body) == {**NAMES_SEEN, "query": {"__proto__": "q1", "toString": "q4"}}


DEFAULT_OVERRIDE_YAML = """\
rest:
  - service: "event.api.service"
    methods: ['POST']
    url: "/api/event"
    timeout: 60s
    cors: cors_1
    tracing: true
cors:
  - id: cors_1
    options:
      - "Access-Control-Allow-Origin: *"
    headers:
      - "Access-Control-Allow-Origin: *"
"""


async def test_user_entry_overrides_a_default_and_adds_cors(tmp_path: Path, probe: Probe, serve: Serve):
    with configured(tmp_path, DEFAULT_OVERRIDE_YAML):
        async with serve(build_registry(probe)) as base:
            event = EventEnvelope(to="plain.text")
            async with (
                aiohttp.ClientSession() as session,
                session.post(f"{base}/api/event", data=event.to_bytes(),
                             headers={"content-type": "application/octet-stream"}) as response,
            ):
                assert response.status == 200
                assert response.headers.get("Access-Control-Allow-Origin") == "*"
            status, lines, _ = await http(f"{base}/api/event", "OPTIONS")
            assert status == 204
            assert header(lines, "access-control-allow-origin") == "*"
            # the other defaults are still merged
            status, _, _ = await http(f"{base}/health")
            assert status == 200


async def test_rest_automation_off_leaves_the_host_unchanged(tmp_path: Path, probe: Probe, serve: Serve):
    with configured(tmp_path, REST_YAML, {"rest.automation": False}):
        registry = build_registry(probe)
        assert EventApiServer(registry).rest is None
        async with serve(registry) as base:
            status, _, body = await http(f"{base}/api/echo/eric")
            assert status == 404
            assert json.loads(body)["message"] == "Resource not found"


async def test_missing_rest_yaml_serves_the_defaults_only(tmp_path: Path, probe: Probe, serve: Serve):
    with configured(tmp_path, None):
        registry = build_registry(probe)
        server = EventApiServer(registry)
        assert server.rest is not None
        assert sorted(r.url for r in server.rest.table.routes) == \
            sorted(["/api/event", "/info", "/info/routes", "/env", "/health", "/livenessprobe"])
        async with serve(registry) as base:
            status, _, _ = await http(f"{base}/info")
            assert status == 200


def test_invalid_rest_yaml_fails_the_start(tmp_path: Path, probe: Probe):
    with configured(tmp_path, "rest:\n  - service: http.flow.adapter\n    flow: demo\n    methods: ['GET']\n    url: /x\n"):
        registry = build_registry(probe)
        with pytest.raises(AppException) as raised:
            EventApiServer(registry)
        assert "flow binding is not available in a language pack" in raised.value.message


def test_file_location_forms(tmp_path: Path, probe: Probe):
    elsewhere = tmp_path / "elsewhere" / "routes.yaml"
    write(elsewhere, "rest:\n  - service: plain.text\n    methods: ['GET']\n    url: /elsewhere\n")
    with configured(tmp_path, None, {"yaml.rest.automation": f"file:{elsewhere}"}):
        server = EventApiServer(build_registry(probe))
        assert server.rest is not None
        assert server.rest.table.has_url("/elsewhere")


EXTENSION_YAML = """\
rest:
  - service: "plain.text"
    methods: ['GET']
    url: "/ext/claimed"
"""


async def test_entries_win_over_extension_routes_and_files(tmp_path: Path, probe: Probe):
    public = {"index.html": "<h1>bundle</h1>", "about.html": "<h1>about</h1>",
              "style.css": "body {}", "ext/claimed": "a file at an entry's path"}
    with configured(tmp_path, EXTENSION_YAML, public=public):
        registry = build_registry(probe)

        async def claimed(_request: web.Request) -> web.Response:
            return web.Response(text="extension")

        async def free(_request: web.Request) -> web.Response:
            return web.Response(text="extension free")

        def mount(app: web.Application) -> None:
            app.router.add_get("/ext/claimed", claimed)
            app.router.add_get("/ext/free", free)

        runner = web.AppRunner(EventApiServer(registry).create_app([mount]))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            _, _, body = await http(f"{base}/ext/claimed", headers={"Accept": "text/plain"})
            assert body == b"plain response"
            _, _, body = await http(f"{base}/ext/free")
            assert body == b"extension free"
            status, _, body = await http(f"{base}/about.html")
            assert status == 200
            assert body == b"<h1>about</h1>"
        finally:
            await runner.cleanup()


STATIC_YAML = """\
rest:
  - service: "plain.text"
    methods: ['GET']
    url: "/api/text"
static-content:
  no-cache-pages: ["/", "/index.html"]
  filter:
    path: ["/", "/private/*", "*.html"]
    exclusion: ["*.css"]
    service: "http.request.filter"
"""


async def test_static_content_filter_and_no_cache_pages(tmp_path: Path, probe: Probe, serve: Serve):
    public = {"index.html": "<h1>bundle</h1>", "about.html": "<h1>about</h1>",
              "style.css": "body {}", "private/page.html": "<h1>private</h1>"}
    with configured(tmp_path, STATIC_YAML, public=public):
        registry = build_registry(probe)
        seen: list[dict[str, Any]] = []

        async def http_filter(_headers: dict[str, str], body: Body):
            request = AsyncHttpRequest(body)
            seen.append(request.to_map())
            if request.url.startswith("/private/"):
                return EventEnvelope().set_status(302).set_header("Location", "/login")
            return EventEnvelope().set_header("x-filter", "demo")

        registry.register("http.request.filter", http_filter)
        async with serve(registry) as base:
            status, lines, body = await http(f"{base}/about.html")
            assert status == 200
            assert body == b"<h1>about</h1>"
            assert header(lines, "x-filter") == "demo"
            assert header(lines, "etag") is not None
            assert header(lines, "pragma") is None
            assert seen[-1]["method"] == "GET"
            assert seen[-1]["url"] == "/about.html"
            assert seen[-1]["body"] is None
            assert "headers" in seen[-1]
            status, lines, _ = await http(f"{base}/style.css")
            assert status == 200
            assert header(lines, "x-filter") is None
            status, lines, body = await http(f"{base}/private/page.html")
            assert status == 302
            assert header(lines, "location") == "/login"
            assert body == b""
            status, lines, body = await http(f"{base}/")
            assert status == 200
            assert body == b"<h1>bundle</h1>"
            assert header(lines, "cache-control") == "no-cache, no-store"
            assert header(lines, "pragma") == "no-cache"
            assert header(lines, "expires") == "Thu, 01 Jan 1970 00:00:00 GMT"
            status, _, body = await http(f"{base}/api/text", headers={"Accept": "text/plain"})
            assert status == 200
            assert body == b"plain response"
            status, _, body = await http(f"{base}/missing.html")
            assert status == 404
            assert json.loads(body)["message"] == "Resource not found"


async def test_static_content_filter_query_values_are_decoded_once(
    tmp_path: Path, probe: Probe, serve: Serve
):
    """The filter is given each query name and value decoded once, as a function behind an
    entry is."""
    seen: list[AsyncHttpRequest] = []

    async def http_filter(_headers: dict[str, str], body: Body):
        seen.append(AsyncHttpRequest(body))
        return EventEnvelope().set_header("x-filter", "demo")

    cases = [
        ("next=https%3A%2F%2Fshop.example%2Fs%3Fq%3Dred%2520shoes%2526hats",
         {"next": "https://shop.example/s?q=red%20shoes%26hats"}),
        ("q=50%2541", {"q": "50%41"}),
        ("a%2520b=1&q=a%2Bb&q=c+d%20e", {"a%20b": "1", "q": ["a+b", "c d e"]}),
    ]
    with configured(tmp_path, STATIC_YAML, public={"about.html": "<h1>about</h1>"}):
        registry = build_registry(probe)
        registry.register("http.request.filter", http_filter)
        async with serve(registry) as base, aiohttp.ClientSession() as session:
            for sent, expected in cases:
                async with session.get(URL(f"{base}/about.html?{sent}", encoded=True)) as response:
                    assert response.status == 200
                    assert response.headers["x-filter"] == "demo"
                assert seen[-1].query_parameters_map == expected, sent


def test_cors_lines_resolve_configuration_references(
    tmp_path: Path, probe: Probe, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("REST_TEST_ORIGIN", "https://app.example")
    yaml_text = REST_YAML.replace("${api.origin:*}", "${REST_TEST_ORIGIN:*}")
    with configured(tmp_path, yaml_text):
        server = EventApiServer(build_registry(probe))
        assert server.rest is not None
        entry = server.rest.table.find("GET", "/api/echo/x")
        assert entry is not None
        assert entry.info.cors is not None
        assert entry.info.cors.headers == [("Access-Control-Allow-Origin", "https://app.example")]


FLAGS_YAML = """\
rest:
  - service: "plain.text"
    methods: ['POST']
    url: "/api/flags/environment"
    tracing: ${REST_TEST_TRACING:true}
    stream: ${REST_TEST_STREAM:false}
    upload: ${REST_TEST_UPLOAD}
  - service: "plain.text"
    methods: ['POST']
    url: "/api/flags/configuration"
    tracing: ${rest.test.flag}
    stream: ${REST_TEST_UNSET:false}
    upload: ${REST_TEST_UNSET:}
"""


def _flags(table: RoutingTable, path: str) -> dict[str, bool]:
    entry = table.find("POST", path)
    assert entry is not None, path
    return {"tracing": entry.info.tracing, "stream": entry.info.stream, "upload": entry.info.upload}


def test_flags_resolve_configuration_references(
    tmp_path: Path, probe: Probe, monkeypatch: pytest.MonkeyPatch
):
    """A reference resolves to text - its default, an environment variable - or to the value of a
    configuration key; a flag reads each of them as the Java engine does."""
    monkeypatch.delenv("REST_TEST_TRACING", raising=False)
    monkeypatch.delenv("REST_TEST_UNSET", raising=False)
    monkeypatch.setenv("REST_TEST_STREAM", "TRUE")
    monkeypatch.setenv("REST_TEST_UPLOAD", "true")
    write(tmp_path / "app" / "resources" / "application.yml", "rest.test.flag: true\n")
    with configured(tmp_path, FLAGS_YAML):
        server = EventApiServer(build_registry(probe))
        assert server.rest is not None
        # the default after the colon, an environment variable over its default, one without a default
        assert _flags(server.rest.table, "/api/flags/environment") == \
            {"tracing": True, "stream": True, "upload": True}
        # a configuration key that holds a boolean, a default of false, an empty default
        assert _flags(server.rest.table, "/api/flags/configuration") == \
            {"tracing": True, "stream": False, "upload": False}


def test_a_flag_reference_that_is_neither_true_nor_false_fails_the_start(
    tmp_path: Path, probe: Probe, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("REST_TEST_TRACING", "on")
    monkeypatch.setenv("REST_TEST_UPLOAD", "true")
    write(tmp_path / "app" / "resources" / "application.yml", "rest.test.flag: true\n")
    with configured(tmp_path, FLAGS_YAML):
        registry = build_registry(probe)
        with pytest.raises(AppException) as raised:
            EventApiServer(registry)
        assert raised.value.status == 400
        assert raised.value.message == "rest[0] 'tracing' must be true or false"


# ---- upload: the bounded form of the engines' streaming upload ----

PDF_BYTES = b"%PDF-1.4 a small document"
PNG_BYTES = b"\x89PNG\r\n\x1a\n a small image"


def _form() -> aiohttp.FormData:
    data = aiohttp.FormData()
    data.add_field("doc", PDF_BYTES, filename="report.pdf", content_type="application/pdf")
    data.add_field("image", PNG_BYTES, filename="page.png", content_type="image/png")
    data.add_field("note", "hello world")
    return data


async def post_form(url: str, data: aiohttp.FormData) -> tuple[int, bytes]:
    async with aiohttp.ClientSession() as session, session.post(url, data=data) as response:
        return response.status, await response.read()


async def test_multipart_upload_delivers_the_files_and_the_fields(rest_url: str):
    status, body = await post_form(f"{rest_url}/api/upload", _form())
    assert status == 200, body
    data = json.loads(body)
    assert data["files"] == [
        {"name": "report.pdf", "type": "application/pdf", "size": len(PDF_BYTES), "tag": "doc",
         "sha256": hashlib.sha256(PDF_BYTES).hexdigest()},
        {"name": "page.png", "type": "image/png", "size": len(PNG_BYTES), "tag": "image",
         "sha256": hashlib.sha256(PNG_BYTES).hexdigest()},
    ]
    assert data["query"] == {"note": "hello world"}
    assert data["size"] == len(PDF_BYTES) + len(PNG_BYTES)
    assert data["is_file"] is True
    assert data["body_present"] is False


async def test_a_json_post_to_an_upload_entry_dispatches_as_usual(rest_url: str):
    status, _, body = await http(f"{rest_url}/api/upload", "POST", {"Content-Type": "application/json"},
                                 '{"a": 1}')
    assert status == 200
    data = json.loads(body)
    assert data["files"] == []
    assert data["is_file"] is False
    assert data["body_present"] is True


async def test_multipart_to_an_entry_without_upload_is_bytes(rest_url: str):
    status, body = await post_form(f"{rest_url}/api/probe", _form())
    assert status == 200
    data = json.loads(body)
    assert data["kind"] == "bytes"
    assert "report.pdf" in data["content"]


async def test_an_upload_over_the_bound_is_413(tmp_path: Path, probe: Probe, serve: Serve):
    with configured(tmp_path, REST_YAML, {"rest.upload.max.bytes": 40}):
        async with serve(build_registry(probe)) as base:
            status, body = await post_form(f"{base}/api/upload", _form())
            assert status == 413
            assert json.loads(body) == {"status": 413, "message": "Upload exceeds 40 bytes", "type": "error"}


BOUNDARY = "mercury-test-boundary"
Part = tuple[list[str], bytes]


def multipart_body(*parts: Part) -> tuple[dict[str, str], bytes]:
    """A multipart/form-data request written out part by part - each part its header lines and its
    content - so both packs post the same bytes."""
    body = b"".join(f"--{BOUNDARY}\r\n".encode() + "\r\n".join(lines).encode() + b"\r\n\r\n" + content + b"\r\n"
                    for lines, content in parts)
    headers = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}", "Accept": "application/json"}
    return headers, body + f"--{BOUNDARY}--\r\n".encode()


def text_field(name: str, text: str) -> Part:
    return [f'Content-Disposition: form-data; name="{name}"'], text.encode("utf-8")


def file_part(name: str, filename: str, content: bytes) -> Part:
    return ([f'Content-Disposition: form-data; name="{name}"; filename="{filename}"',
             "Content-Type: application/octet-stream"], content)


async def test_the_upload_bound_counts_a_text_field_in_bytes(tmp_path: Path, probe: Probe, serve: Serve):
    """The bound is a number of bytes: a field counts as the bytes that arrived, not as the length
    of its text - 600 two-byte characters are 1,200 bytes."""
    too_large = {"status": 413, "message": "Upload exceeds 1000 bytes", "type": "error"}
    over = {
        "600 two-byte characters": [text_field("note", "é" * 600)],
        "334 three-byte characters": [text_field("note", "€" * 334)],
        "260 four-byte characters": [text_field("note", "😀" * 260)],
        "a 600-byte file and 300 two-byte characters": [file_part("doc", "a.bin", b"\x01" * 600),
                                                        text_field("note", "é" * 300)],
    }
    within = {
        "500 two-byte characters": [text_field("note", "é" * 500)],
        "a 400-byte file and 300 two-byte characters": [file_part("doc", "a.bin", b"\x01" * 400),
                                                        text_field("note", "é" * 300)],
    }
    with configured(tmp_path, REST_YAML, {"rest.upload.max.bytes": 1000}):
        async with serve(build_registry(probe)) as base:
            for name, parts in over.items():
                headers, data = multipart_body(*parts)
                status, _, body = await http(f"{base}/api/upload", "POST", headers, data)
                assert status == 413, name
                assert json.loads(body) == too_large, name
            for name, parts in within.items():
                headers, data = multipart_body(*parts)
                status, _, body = await http(f"{base}/api/upload", "POST", headers, data)
                assert status == 200, name
                assert json.loads(body)["query"] == {"note": parts[-1][1].decode("utf-8")}, name


NESTED_PART = "Upload takes text fields and files, not a nested multipart part"
INNER = (b'--inner\r\nContent-Disposition: attachment; filename="a.txt"\r\nContent-Type: text/plain\r\n\r\nAAA\r\n'
         b'--inner\r\nContent-Disposition: attachment; filename="b.txt"\r\nContent-Type: text/plain\r\n\r\nBBB\r\n'
         b"--inner--")


async def test_an_upload_refuses_a_nested_multipart_part(rest_url: str):
    """An upload's parts are text fields and files: a part that is multipart itself is refused by
    name - wherever it stands in the body, with or without a filename."""
    nested: Part = (['Content-Disposition: form-data; name="files"',
                     "Content-Type: multipart/mixed; boundary=inner"], INNER)
    named: Part = (['Content-Disposition: form-data; name="files"; filename="bundle"',
                    "Content-Type: Multipart/Mixed; boundary=inner"], INNER)
    bare: Part = (['Content-Disposition: form-data; name="files"', "Content-Type: multipart/related"], b"x")
    note = text_field("note", "hello")
    refused = {
        "ahead of a field": [nested, note],
        "ahead of a file": [nested, file_part("doc", "a.bin", b"\x01\x02")],
        "after a field": [note, nested],
        "alone": [nested],
        "with a filename, ahead of a field": [named, note],
        "with a filename, after a field": [note, named],
        "without a boundary of its own": [bare, note],
    }
    for name, parts in refused.items():
        headers, data = multipart_body(*parts)
        status, lines, body = await http(f"{rest_url}/api/upload", "POST", headers, data)
        assert status == 400, name
        assert header(lines, "content-type") == "application/json", name
        assert json.loads(body) == {"status": 400, "message": NESTED_PART, "type": "error"}, name
    # the same form without the nested part is delivered
    headers, data = multipart_body(note, file_part("doc", "a.bin", b"\x01\x02"))
    status, _, body = await http(f"{rest_url}/api/upload", "POST", headers, data)
    assert status == 200
    assert json.loads(body)["query"] == {"note": "hello"}
    assert [f["name"] for f in json.loads(body)["files"]] == ["a.bin"]


async def test_an_upload_whose_parts_do_not_follow_the_declared_boundary_is_400(rest_url: str):
    # the content type declares the boundary a,b and the parts are delimited by a: no reading of
    # the header may deliver them
    body = b'--a\r\nContent-Disposition: form-data; name="note"\r\n\r\nhello\r\n--a--\r\n'
    headers = {"Content-Type": "multipart/form-data; boundary=a,b", "Accept": "application/json"}
    status, _, reply = await http(f"{rest_url}/api/upload", "POST", headers, body)
    assert status == 400
    assert json.loads(reply)["message"].startswith("Invalid multipart body - ")


# ---- the host's limit on a body it reads into memory ----

BODY_LIMIT = 16 * 1024 * 1024
BODY_TOO_LARGE = b'{\n  "status": 413,\n  "message": "Request body exceeds 16777216 bytes",\n  "type": "error"\n}'


async def test_a_body_over_the_hosts_limit_is_the_engines_413(rest_url: str):
    """A body over 16 MiB is refused in the engines' error body - behind an entry, and behind the
    default entry of the Event API - never with the web framework's own page."""
    octets = {"Content-Type": "application/octet-stream", "Accept": "application/json"}
    for path in ("/api/upload", "/api/event"):
        status, lines, body = await http(f"{rest_url}{path}", "POST", octets, b"\x00" * (BODY_LIMIT + 1))
        assert status == 413, path
        assert header(lines, "content-type") == "application/json", path
        assert body == BODY_TOO_LARGE, path
    # a body of exactly the limit is read and delivered
    status, _, body = await http(f"{rest_url}/api/upload", "POST", octets, b"\x00" * BODY_LIMIT)
    assert status == 200
    assert json.loads(body)["body_present"] is True


# ---- a reply that cannot be rendered ----

UNRENDERABLE_YAML = """\
rest:
  - service: "unrenderable.reply"
    methods: ['GET']
    url: "/api/unrenderable"
    tracing: true
  - service: "unrenderable.events"
    methods: ['GET']
    url: "/api/unrenderable/events"
    stream: true
    tracing: true
  - service: "unrenderable.lines"
    methods: ['GET']
    url: "/api/unrenderable/lines"
    stream: true
    tracing: true
"""
UNRENDERABLE = b'{\n  "status": 500,\n  "message": "Reply cannot be rendered",\n  "type": "error"\n}'
UNRENDERABLE_FRAME = 'event: error\ndata: {"status":500,"message":"Reply cannot be rendered","type":"error"}\n\n'


def unrenderable_registry(probe: Probe) -> FunctionRegistry:
    """Functions whose reply the serializer refuses: a set is not JSON."""
    registry = build_registry(probe)

    async def reply(_headers: dict[str, str], _body: Body):
        return {"when": {1, 2, 3}}

    async def events(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "text/event-stream")
        out.write("one")
        out.write({"when": {1, 2, 3}})
        out.write("three")
        out.close()

    async def lines(_headers: dict[str, str], event: EventEnvelope):
        out = EventStreamWriter.from_request(event, registry=registry)
        out.first(200, "application/json")
        out.write("one")
        out.write({"when": {1, 2, 3}})
        out.write("three")
        out.close()

    registry.register("unrenderable.reply", reply)
    registry.register("unrenderable.events", events, interceptor=True)
    registry.register("unrenderable.lines", lines, interceptor=True)
    return registry


async def _edge_record(probe: Probe, path: str) -> dict[str, Any]:
    """The edge's ``http.request`` record of the request for ``path``."""
    def found() -> list[dict[str, Any]]:
        return [d["trace"] for d in probe.datasets
                if d["trace"]["service"] == "http.request" and d["trace"]["path"] == f"GET {path}"]
    await _wait_for(lambda: bool(found()))
    return found()[0]


async def test_a_reply_that_cannot_be_rendered_is_the_engines_500_and_is_traced(
    tmp_path: Path, probe: Probe, serve: Serve
):
    with configured(tmp_path, UNRENDERABLE_YAML):
        async with serve(unrenderable_registry(probe)) as base:
            status, lines, body = await http(f"{base}/api/unrenderable", headers={"Accept": "application/json"})
            assert status == 500
            assert header(lines, "content-type") == "application/json"
            assert body == UNRENDERABLE
            edge = await _edge_record(probe, "/api/unrenderable")
            assert edge["status"] == 500
            assert edge["success"] is False
            assert edge["exception"] == "Reply cannot be rendered"


async def test_a_segment_that_cannot_be_rendered_fails_the_stream_in_band_and_is_traced(
    tmp_path: Path, probe: Probe, serve: Serve
):
    with configured(tmp_path, UNRENDERABLE_YAML):
        async with serve(unrenderable_registry(probe)) as base:
            # Server-Sent Events: the segments before it, then the error frame - nothing after it
            status, lines, body = await http(f"{base}/api/unrenderable/events",
                                             headers={"Accept": "text/event-stream"})
            assert status == 200
            assert header(lines, "content-type") == "text/event-stream"
            assert body.decode("utf-8") == "data: one\n\n" + UNRENDERABLE_FRAME
            edge = await _edge_record(probe, "/api/unrenderable/events")
            assert edge["status"] == 500
            assert edge["exception"] == "Reply cannot be rendered"
            # a chunked stream has no error frame: it ends, and the record tells
            status, lines, body = await http(f"{base}/api/unrenderable/lines", headers={"Accept": "*/*"})
            assert status == 200
            assert header(lines, "content-type") == "application/json"
            assert body == b"one"
            edge = await _edge_record(probe, "/api/unrenderable/lines")
            assert edge["status"] == 500
            assert edge["exception"] == "Reply cannot be rendered"


# ---- the loose ends: one rule for a setting, an upload, a refusal ----

async def test_the_edge_reads_every_upload_case_as_the_reader_does(
    tmp_path: Path, probe: Probe, serve: Serve, vectors: dict[str, Any]
):
    """Every upload case of the shared vectors through the edge over HTTP: the files and the
    fields a function receives, or the engines' error body with the reader's status and message."""
    by_bound: dict[int, list[dict[str, Any]]] = {}
    for case in vectors["upload_cases"]:
        by_bound.setdefault(case.get("bound", UPLOAD_BOUND), []).append(case)
    for bound, cases in by_bound.items():
        with configured(tmp_path, REST_YAML, {"rest.upload.max.bytes": bound}):
            async with serve(build_registry(probe)) as base:
                for case in cases:
                    headers = {"Content-Type": case["content_type"], "Accept": "application/json"}
                    status, _, body = await http(f"{base}/api/upload", "POST", headers, _upload_body(case))
                    reply = json.loads(body)
                    if "error" in case:
                        assert status == case["status"], case["name"]
                        assert reply == {"status": case["status"], "message": case["error"],
                                         "type": "error"}, case["name"]
                        continue
                    assert status == 200, case["name"]
                    assert reply["files"] == [
                        {"name": f["name"], "type": f["content_type"], "size": f["size"], "tag": f["tag"],
                         "sha256": hashlib.sha256(base64.b64decode(f["content_base64"])).hexdigest()}
                        for f in case["files"]], case["name"]
                    assert reply["query"] == case["fields"], case["name"]


async def test_an_upload_that_outgrows_its_bound_by_more_than_its_framing_is_refused_unread(
    tmp_path: Path, probe: Probe, serve: Serve
):
    """The body is read within the bound and the megabyte its delimiters and headers may take:
    one that outgrows that is the 413 of the bound, whatever its parts would have been."""
    headers = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}", "Accept": "application/json"}
    with configured(tmp_path, REST_YAML, {"rest.upload.max.bytes": 40}):
        async with serve(build_registry(probe)) as base:
            status, _, body = await http(f"{base}/api/upload", "POST", headers, b"x" * (40 + 1024 * 1024 + 1))
            assert status == 413
            assert json.loads(body) == {"status": 413, "message": "Upload exceeds 40 bytes", "type": "error"}
            # a body that small is read, and refused for what it is
            status, _, body = await http(f"{base}/api/upload", "POST", headers, b"x" * (40 + 1024 * 1024))
            assert status == 400
            assert json.loads(body)["message"] == \
                "Invalid multipart body - no part is delimited by the boundary the content type declares"


OVERRIDE_YAML = """\
rest:
  - service: "plain.text"
    methods: ['POST']
    url: "/api/override"
    tracing: ${rest.test.flag:false}
    timeout: ${rest.test.timeout:10s}
"""


def test_a_reference_in_rest_yaml_sees_an_override(tmp_path: Path, probe: Probe):
    """``tracing: ${flag:false}`` with ``-Dflag=true`` is on, as in the Java engine: a reference
    reads the key as a key is read - an override before the file's value."""
    write(tmp_path / "app" / "resources" / "application.yml", "rest.test.flag: false\n")
    with configured(tmp_path, OVERRIDE_YAML):
        server = EventApiServer(build_registry(probe))
        assert server.rest is not None
        entry = server.rest.table.find("POST", "/api/override")
        assert entry is not None
        assert entry.info.tracing is False
        assert entry.info.timeout_ms == 10000
    with configured(tmp_path, OVERRIDE_YAML, {"rest.test.flag": "true", "rest.test.timeout": "45s"}):
        server = EventApiServer(build_registry(probe))
        assert server.rest is not None
        entry = server.rest.table.find("POST", "/api/override")
        assert entry is not None
        assert entry.info.tracing is True
        assert entry.info.timeout_ms == 45000


KEEP_ALIVE_RULE = ("event.stream.keep.alive must be a duration such as 30s, 2m or 500ms"
                   " (seconds, ms, s, m, h, d), or 0 for none")
UPLOAD_BOUND_RULE = "rest.upload.max.bytes must be a whole number >= 0"
TIMEOUT_RULE = "rest[0] 'timeout' must be a duration such as 30s, 2m or 1500ms (seconds, ms, s, m, h, d)"
WRONG_SETTINGS: list[tuple[str, Any, str]] = [
    ("rest.automation", "maybe", "rest.automation must be true or false"),
    ("rest.automation", "yes", "rest.automation must be true or false"),
    ("rest.automation", 1, "rest.automation must be true or false"),
    ("rest.automation", " true ", "rest.automation must be true or false"),
    ("rest.upload.max.bytes", "12abc", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", "1_000", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", "0x10", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", "1e3", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", "40.9", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", 40.9, UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", -5, UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", "-5", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", "", UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", True, UPLOAD_BOUND_RULE),
    ("rest.upload.max.bytes", 9007199254740992, UPLOAD_BOUND_RULE),
    ("event.stream.keep.alive", "1.5s", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "0.5s", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "1_0s", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "1e3ms", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "-1s", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "soon", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "", KEEP_ALIVE_RULE),
    # longer than a timer of the Node.js twin holds: 2147483647 ms
    ("event.stream.keep.alive", "2147483648ms", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", "25d", KEEP_ALIVE_RULE),
    ("event.stream.keep.alive", 2147484, KEEP_ALIVE_RULE),
    ("app.log.context", "off", "app.log.context must be true or false"),
    ("app.log.context", "yes", "app.log.context must be true or false"),
    ("app.log.context", 0, "app.log.context must be true or false"),
    ("rest.test.timeout", "1_0s", TIMEOUT_RULE),
    ("rest.test.timeout", "\u0663s", TIMEOUT_RULE),
    ("rest.test.timeout", "1e3", TIMEOUT_RULE),
]


@pytest.mark.parametrize(("key", "value", "message"), WRONG_SETTINGS)
def test_a_setting_that_is_wrong_stops_the_start_by_name(
    tmp_path: Path, probe: Probe, key: str, value: Any, message: str
):
    """A switch that is neither true nor false, a bound that is no whole number, a keep-alive and
    an entry's timeout that are no duration: none of them is read as off or as a default."""
    with configured(tmp_path, OVERRIDE_YAML, {key: value}):
        registry = build_registry(probe)
        with pytest.raises(AppException) as raised:
            EventApiServer(registry)
        assert raised.value.status == 400
        assert raised.value.message == message


@pytest.mark.parametrize("word", ["yes", "Yes", "on", "ON", "no", "off"])
def test_a_switch_written_yes_or_on_in_the_file_is_refused(tmp_path: Path, probe: Probe, word: str):
    """``yes``, ``no``, ``on`` and ``off`` are text in the packs - the Java engine's reader takes
    them for booleans, a spelling no guide documents - so a switch written that way in the file is
    refused by name: never read as on, and never as off."""
    folder = tmp_path / "app"
    write(folder / "resources" / "application.yml", f"rest.automation: {word}\n")
    write(folder / "resources" / "rest.yaml", OVERRIDE_YAML)
    load_config(app_dir=str(folder))
    try:
        assert app_config().get("rest.automation") == word
        registry = build_registry(probe)
        with pytest.raises(AppException) as raised:
            EventApiServer(registry)
        assert raised.value.message == "rest.automation must be true or false"
    finally:
        load_config()


RIGHT_SETTINGS: list[tuple[dict[str, Any], int, int]] = [
    ({}, 16 * 1024 * 1024, 30000),
    ({"rest.upload.max.bytes": "40", "event.stream.keep.alive": "500ms"}, 40, 500),
    ({"rest.upload.max.bytes": 16000.0, "event.stream.keep.alive": 2}, 16000, 2000),
    ({"rest.upload.max.bytes": " 0 ", "event.stream.keep.alive": "0"}, 0, 0),
    ({"rest.upload.max.bytes": 9007199254740991, "event.stream.keep.alive": "1h"}, 9007199254740991, 3600000),
    ({"rest.automation": "TRUE", "event.stream.keep.alive": " 2m "}, 16 * 1024 * 1024, 120000),
    ({"event.stream.keep.alive": "2147483647ms", "app.log.context": "FALSE"}, 16 * 1024 * 1024, 2147483647),
    ({"event.stream.keep.alive": "24d", "app.log.context": True}, 16 * 1024 * 1024, 2073600000),
]


@pytest.mark.parametrize(("settings", "bound", "keep_alive"), RIGHT_SETTINGS)
def test_a_number_and_a_duration_are_read_by_one_rule(
    tmp_path: Path, probe: Probe, settings: dict[str, Any], bound: int, keep_alive: int
):
    with configured(tmp_path, OVERRIDE_YAML, settings):
        server = EventApiServer(build_registry(probe))
        assert server.rest is not None
        assert server.rest.upload_max_bytes == bound
        assert keep_alive_ms() == keep_alive


def test_the_switch_is_off_for_false_no_value_and_an_empty_one(tmp_path: Path, probe: Probe):
    for value in (False, "false", "FALSE", "", None):
        with configured(tmp_path, OVERRIDE_YAML, {"rest.automation": value}):
            assert EventApiServer(build_registry(probe)).rest is None, repr(value)


def test_a_heads_x_ttl_is_a_whole_number_of_seconds():
    """The idle allowance a stream's head asks for: digits and nothing else, in both packs."""
    def idle(ttl: str) -> int:
        head = EventEnvelope().set_header("x-ttl", ttl)
        return RestAutomation._stream_head(head, 30000)[3]
    assert idle("5") == 5000
    assert idle(" 5 ") == 5000
    for ttl in ("0", "1_0", "+5", "-5", "5.0", "5e0", "\u0665", "five", ""):
        assert idle(ttl) == 30000, ttl


FILTER_FAILS_YAML = """\
rest:
  - service: "plain.text"
    methods: ['GET']
    url: "/api/text"
static-content:
  filter:
    path: ["*.html"]
    service: "http.request.filter"
"""


async def test_a_filter_reply_that_cannot_be_rendered_is_the_engines_500(
    tmp_path: Path, probe: Probe, serve: Serve
):
    """A filter's own reply is the response when its status is not 200; one that cannot be
    rendered is answered as any other such reply - never with the web framework's own page."""
    with configured(tmp_path, FILTER_FAILS_YAML, public={"about.html": "<h1>about</h1>"}):
        registry = build_registry(probe)

        async def http_filter(_headers: dict[str, str], _body: Body):
            return EventEnvelope().set_status(401).set_header("x-filter", "demo").set_body({"when": {1, 2}})

        registry.register("http.request.filter", http_filter)
        async with serve(registry) as base:
            status, lines, body = await http(f"{base}/about.html", headers={"Accept": "application/json"})
            assert status == 500
            assert header(lines, "content-type") == "application/json"
            assert body == UNRENDERABLE
            assert header(lines, "x-filter") is None


TRACED_UPLOAD_YAML = """\
rest:
  - service: "upload.probe"
    methods: ['POST']
    url: "/api/traced/upload"
    upload: true
    tracing: true
"""


async def _edge_records(probe: Probe, path: str, count: int) -> list[dict[str, Any]]:
    """The edge's ``http.request`` records of the requests for ``path``, once ``count`` are seen."""
    def found() -> list[dict[str, Any]]:
        return [d["trace"] for d in probe.datasets
                if d["trace"]["service"] == "http.request" and d["trace"]["path"] == path]
    await _wait_for(lambda: len(found()) >= count)
    return found()


async def test_a_refusal_while_the_request_is_read_is_traced(tmp_path: Path, probe: Probe, serve: Serve):
    """The engines record a traced request once its trace is resolved: a refusal raised while the
    body is read - a 400, a 413 - leaves the edge's record, under the caller's span."""
    trace_id, caller_span = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
    path = "POST /api/traced/upload"
    with configured(tmp_path, TRACED_UPLOAD_YAML, {"rest.upload.max.bytes": 40}):
        async with serve(build_registry(probe)) as base:
            headers, data = multipart_body((["Content-Type: text/plain"], b"x"))
            headers["traceparent"] = f"00-{trace_id}-{caller_span}-01"
            status, _, body = await http(f"{base}/api/traced/upload", "POST", headers, data)
            assert status == 400
            refusal = "Invalid multipart body - a part is not 'Content-Disposition: form-data' with a name"
            assert json.loads(body)["message"] == refusal
            records = await _edge_records(probe, path, 1)
            assert records[0]["status"] == 400
            assert records[0]["success"] is False
            assert records[0]["exception"] == refusal
            assert records[0]["id"] == trace_id
            assert records[0]["parent_span_id"] == caller_span
            headers, data = multipart_body(file_part("doc", "a.bin", b"\x01" * 41))
            status, _, body = await http(f"{base}/api/traced/upload", "POST", headers, data)
            assert status == 413
            records = await _edge_records(probe, path, 2)
            assert records[1]["status"] == 413
            assert records[1]["exception"] == "Upload exceeds 40 bytes"
            # an upload the edge takes is recorded as before, once
            headers, data = multipart_body(file_part("doc", "a.bin", b"\x01" * 40))
            status, _, _ = await http(f"{base}/api/traced/upload", "POST", headers, data)
            assert status == 200
            records = await _edge_records(probe, path, 3)
            assert [r["status"] for r in records] == [400, 413, 200]
