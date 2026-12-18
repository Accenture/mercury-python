"""The LLM helper (extensions/llm-helper/llm_helper.py) - token-free.

Two shared contract files, tests/vectors/llm-helper-vectors.json and llm-loop-vectors.json
(byte-identical in mercury-nodejs), drive every case below against a fake of the Anthropic
SDK: the exact SDK call, the reply map, the error contract, the streaming segments and the
loop's stored record are pinned without spending a token or needing a credential, and the
Node.js twin runs the same files, so the two helpers cannot drift apart. The tests after the
vector runs pin what a vector cannot: token batches are never held back, no prompt text
reaches a log, the trace annotations, the health route, the backend seam and the Redis store.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.util
import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import fakeredis
import httpx2
import pytest
from anthropic.lib.bedrock import AsyncAnthropicBedrock, AsyncAnthropicBedrockMantle
from anthropic.types import RedactedThinkingBlock, TextBlock, ThinkingBlock, ToolUseBlock
from patching import set_attribute

from mercury_composable import AppException, FunctionRegistry

_TESTS = Path(__file__).resolve().parent
_HELPER = _TESTS.parent / "extensions" / "llm-helper" / "llm_helper.py"
_VECTORS = _TESTS / "vectors" / "llm-helper-vectors.json"
# the Node.js twin pins the same digest: change the file in both packs or in neither
_VECTORS_SHA256 = "cda5392eb56599b3ad8f5a5942af3e12a87c5c29972ab4d963050ddc0fe330ca"

_spec = importlib.util.spec_from_file_location("llm_helper_under_test", _HELPER)
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path, so its attributes are
# unknowable statically - Any tells every analyzer to trust the runtime
helper: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("llm_helper_under_test", helper)
_spec.loader.exec_module(helper)

VECTORS: dict[str, Any] = json.loads(_VECTORS.read_text(encoding="utf-8"))
CHAT_CASES: list[dict[str, Any]] = [c for c in VECTORS["cases"] if c["route"] == "llm.chat"]
STREAM_CASES: list[dict[str, Any]] = [c for c in VECTORS["cases"] if c["route"] == "llm.stream"]

_LOOP_VECTORS = _TESTS / "vectors" / "llm-loop-vectors.json"
# the Node.js twin pins the same digest: change the file in both packs or in neither
_LOOP_VECTORS_SHA256 = "8b6644861643daf36ec7879b825dd6e0268a8bae53007c678043e31d9171f8aa"
LOOP_VECTORS: dict[str, Any] = json.loads(_LOOP_VECTORS.read_text(encoding="utf-8"))
LOOP_CASES: list[dict[str, Any]] = LOOP_VECTORS["cases"]
# the cases a Redis server can run as well: its clock is the wall clock, so none that moves time
LOOP_CASES_ON_REDIS = [c for c in LOOP_CASES if not any("advance_s" in s for s in c["steps"])]

_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
_STATUS_CLASSES: dict[int, type[anthropic.APIStatusError]] = {
    400: anthropic.BadRequestError,
    401: anthropic.AuthenticationError,
    403: anthropic.PermissionDeniedError,
    404: anthropic.NotFoundError,
    422: anthropic.UnprocessableEntityError,
    429: anthropic.RateLimitError,
}
_NO_CREDENTIAL = (
    '"Could not resolve authentication method. Expected one of api_key, auth_token, or '
    "credentials to be set. Or for one of the `X-Api-Key` or `Authorization` headers to be "
    'explicitly omitted"'
)


def _status_error(spec: dict[str, Any]) -> anthropic.APIStatusError:
    """A real SDK error object, built the way the SDK builds one from a response."""
    status = int(spec["status"])
    headers = {"request-id": spec["request_id"]} if spec.get("request_id") else {}
    body = {"type": "error", "error": {"type": spec["type"], "message": spec["message"]}}
    response = httpx2.Response(status, request=_REQUEST, headers=headers, json=body)
    error_class = _STATUS_CLASSES.get(status)
    if error_class is None:
        error_class = anthropic.InternalServerError if status >= 500 else anthropic.APIStatusError
    return error_class(spec["message"], response=response, body=body)


class _Ledger:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.options: list[dict[str, int]] = []
        self.cancelled = False


class _FakeBlock(SimpleNamespace):
    """A content block as the SDK returns it: attributes, and to_dict() for the fields set."""

    def to_dict(self, *, mode: str = "python") -> dict[str, Any]:
        assert mode == "json", "a stored block is JSON"
        return copy.deepcopy(vars(self))


class _FakeStream:
    """What ``client.messages.stream(...)`` returns: an async context manager."""

    def __init__(self, provider: dict[str, Any], ledger: _Ledger) -> None:
        self._provider = provider
        self._ledger = ledger
        self.response: Any = None

    async def __aenter__(self) -> Any:
        kind = self._provider["kind"]
        if kind == "hang":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self._ledger.cancelled = True
                raise
        if kind == "credential":
            raise TypeError(_NO_CREDENTIAL)
        if kind == "timeout":
            raise anthropic.APITimeoutError(request=_REQUEST)
        if kind == "connection":
            raise anthropic.APIConnectionError(message="Connection error.", request=_REQUEST)
        if kind == "status" and not self._provider.get("after"):
            raise _status_error(self._provider)
        request_id = self._provider.get("request_id")
        self.response = SimpleNamespace(headers={"request-id": request_id} if request_id else {})
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    @property
    def text_stream(self) -> Any:
        provider = self._provider

        async def batches() -> Any:
            deltas: list[str] = provider.get("deltas", [])
            after = int(provider.get("after", 0))
            for index, text in enumerate(deltas):
                if provider["kind"] == "status" and index == after:
                    raise _status_error(provider)
                yield text
            if provider["kind"] == "status" and after >= len(deltas):
                raise _status_error(provider)

        return batches()

    async def get_final_message(self) -> Any:
        provider = self._provider
        details: Any = provider.get("stop_details")
        if "content" in provider:  # a loop turn's blocks: thinking, text, tool_use
            content: list[Any] = [_FakeBlock(**copy.deepcopy(b)) for b in provider["content"]]
        else:
            text = provider.get("text", "".join(provider["deltas"]))
            content = [SimpleNamespace(type="text", text=text)]
        return SimpleNamespace(
            content=content,
            model=provider["model"],
            stop_reason=provider["stop_reason"],
            usage=SimpleNamespace(**provider["usage"]),
            stop_details=SimpleNamespace(**details) if details else None,
        )


class _Namespace:
    def __init__(self, name: str, client: _FakeClient) -> None:
        self._name = name
        self._client = client

    def stream(self, **kwargs: Any) -> _FakeStream:
        self._client.ledger.calls.append((self._name, kwargs))
        return self._client.make_stream()


class _FakeClient:
    """The SDK client as the helper uses it: with_options(), then a message's namespace."""

    def __init__(self, provider: dict[str, Any] | None) -> None:
        self.provider = provider or {}
        self.ledger = _Ledger()
        self.api_key = "test-credential"
        self.messages = _Namespace("messages", self)
        self.beta = SimpleNamespace(messages=_Namespace("beta.messages", self))

    def with_options(self, *, timeout: float, max_retries: int) -> _FakeClient:
        self.ledger.options.append(
            {"timeout_ms": round(timeout * 1000), "max_retries": max_retries}
        )
        return self

    def make_stream(self) -> _FakeStream:
        return _FakeStream(self.provider, self.ledger)


class _FakeWriter:
    def __init__(self) -> None:
        self.head: tuple[int, str] | None = None
        self.segments: list[Any] = []
        self.trailing: Any = None
        self.error: AppException | None = None

    def first(self, status: int, content_type: str, _ttl_seconds: int | None = None) -> None:
        self.head = (status, content_type)

    def write(self, segment: Any) -> None:
        self.segments.append(segment)

    def close(self, trailing_metadata: Any = None) -> None:
        self.trailing = trailing_metadata

    def fail(self, error: Exception) -> None:
        assert isinstance(error, AppException)
        self.error = error


def _install_backend(
    monkeypatch: pytest.MonkeyPatch, client: Any, config: dict[str, str] | None = None
) -> None:
    settings = dict(config or {})
    set_attribute(
        monkeypatch, helper, "_prop", lambda key, default=None: settings.get(key, default)
    )
    # the fake client under the shape of the backend the case names (the Claude API by default)
    backend = helper.backend_for(
        settings.get("llm.backend", helper.DEFAULT_BACKEND),
        client,
        settings.get("llm.aws.api", helper.AWS_API_MANTLE),
    )
    set_attribute(monkeypatch, helper, "_backend", backend)


def _install_writer(monkeypatch: pytest.MonkeyPatch) -> _FakeWriter:
    out = _FakeWriter()
    set_attribute(
        monkeypatch, helper, "EventStreamWriter", SimpleNamespace(from_request=lambda _e: out)
    )
    return out


def _event(body: Any) -> SimpleNamespace:
    return SimpleNamespace(body=body)


def _assert_sdk(client: _FakeClient, case: dict[str, Any]) -> None:
    wanted = case["expect"].get("sdk")
    if wanted is not None:
        assert client.ledger.calls == [(wanted["namespace"], wanted["params"])]
        assert client.ledger.options == [wanted["options"]]
    elif case.get("provider") is None:
        assert client.ledger.calls == [], "a rejected request must not reach the provider"


def _assert_error(error: AppException | None, wanted: dict[str, Any]) -> None:
    assert error is not None, "an error was expected"
    assert error.status == wanted["status"], error.message
    for fragment in wanted["message_contains"]:
        assert fragment in error.message, f"{fragment!r} not in {error.message!r}"


# --- the shared contract: llm.chat -------------------------------------------------------


def test_the_vector_file_is_the_one_the_node_twin_runs() -> None:
    digest = hashlib.sha256(_VECTORS.read_bytes()).hexdigest()
    assert digest == _VECTORS_SHA256, "the shared vector file changed - update both packs"
    assert VECTORS["contract"] == "llm-helper"
    assert VECTORS["version"] == 1
    assert len(CHAT_CASES) + len(STREAM_CASES) == len(VECTORS["cases"])


@pytest.mark.parametrize("case", CHAT_CASES, ids=[c["name"] for c in CHAT_CASES])
async def test_chat_contract(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient(case.get("provider"))
    _install_backend(monkeypatch, client, case.get("config"))
    result: Any = None
    error: AppException | None = None
    try:
        result = await helper.llm_chat({}, case["body"])
    except AppException as exc:
        error = exc
    _assert_sdk(client, case)
    if "error" in case["expect"]:
        _assert_error(error, case["expect"]["error"])
    else:
        assert error is None, error
        assert result == case["expect"]["result"]


# --- the shared contract: llm.stream -----------------------------------------------------


@pytest.mark.parametrize("case", STREAM_CASES, ids=[c["name"] for c in STREAM_CASES])
async def test_stream_contract(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient(case.get("provider"))
    _install_backend(monkeypatch, client, case.get("config"))
    out = _install_writer(monkeypatch)
    await helper.llm_stream(case.get("headers", {}), _event(case["body"]))
    expect = case["expect"]
    _assert_sdk(client, case)
    wanted_head = expect.get("head")
    assert out.head == (tuple(wanted_head) if wanted_head else None)
    assert out.segments == expect.get("frames", [])
    terminal = expect.get("terminal")
    if terminal is None:
        assert out.trailing is None
    else:
        assert out.trailing is not None
        for key, value in terminal.items():
            assert out.trailing[key] == value, key
        assert out.trailing["language"] == "python"
    if "error" in expect:
        _assert_error(out.error, expect["error"])
    else:
        assert out.error is None, out.error


# --- the shared contract: a loop turn of llm.chat (RFC-0011) -----------------------------


class _Clock:
    """The memory store's clock; a step's advance_s moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _fake_redis() -> Any:
    """A Redis of its own per test, with the Lua the store's compare-and-set runs."""
    return fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)


async def _stored(store: Any, clock: _Clock, conversation: str | None) -> dict[str, Any] | None:
    """The record a vector's store expectation describes, read from either store."""
    if store is None or conversation is None:
        return None
    if isinstance(store, helper.MemoryStore):
        entry = store._records.get(conversation)
        if entry is None or entry[0] <= clock.now:
            return None
        record = helper.Transcript.from_json(entry[2])
        ttl_s = round(entry[0] - clock.now)
    else:
        key = helper.TRANSCRIPT_PREFIX + conversation
        text = await store._client.hget(key, "record")
        if text is None:
            return None
        record = helper.Transcript.from_json(text)
        ttl_s = round(await store._client.pttl(key) / 1000)
    return {
        "turn": record.turn,
        "closed": record.closed,
        "pending": record.pending,
        "ttl_s": ttl_s,
        "messages": len(record.messages),
    }


async def _loop_step(
    route: str, body: Any, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, AppException | None]:
    if route == "llm.stream":
        out = _install_writer(monkeypatch)
        await helper.llm_stream({}, _event(body))
        return None, out.error
    try:
        return await helper.llm_chat({}, body), None
    except AppException as exc:
        return None, exc


async def _run_loop_case(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch, kind: str, redis_client: Any = None
) -> None:
    """Run a case's steps against the memory store, or a Redis store (a fake unless a client is
    given) where the case configures the memory one."""
    config: dict[str, str] = case["config"]
    clock = _Clock()
    store: Any = None
    if config.get("llm.transcript.store") == "memory" and kind == "memory":
        store = helper.MemoryStore(clock)
    elif config.get("llm.transcript.store") == "memory":
        store = helper.RedisStore(redis_client or _fake_redis())
    set_attribute(monkeypatch, helper, "_store", store)
    ids = iter(case["conversation_ids"])
    set_attribute(monkeypatch, helper, "_new_conversation_id", lambda: next(ids))
    first = case["conversation_ids"][0] if case["conversation_ids"] else None
    for index, step in enumerate(case["steps"]):
        clock.now += step.get("advance_s", 0)
        client = _FakeClient(step.get("provider"))
        _install_backend(monkeypatch, client, config)
        body = step["body"]
        result, error = await _loop_step(case["route"], body, monkeypatch)
        expect = step["expect"]
        _assert_sdk(client, {"expect": expect, "provider": step.get("provider")})
        if "error" in expect:
            _assert_error(error, expect["error"])
        else:
            assert error is None, error
            assert result == expect["result"], f"step {index}"
        named = body.get("conversation") if isinstance(body, dict) else None
        conversation = step.get("conversation") or named or first
        assert await _stored(store, clock, conversation) == expect["store"], f"step {index}"


def test_the_loop_vector_file_is_the_one_the_node_twin_runs() -> None:
    digest = hashlib.sha256(_LOOP_VECTORS.read_bytes()).hexdigest()
    assert digest == _LOOP_VECTORS_SHA256, "the shared loop vector file changed - update both packs"
    assert LOOP_VECTORS["contract"] == "llm-chat-loop"
    assert LOOP_VECTORS["version"] == 1
    assert len({c["name"] for c in LOOP_CASES}) == len(LOOP_CASES), "case names are unique"


@pytest.mark.parametrize("case", LOOP_CASES, ids=[c["name"] for c in LOOP_CASES])
async def test_loop_contract(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    await _run_loop_case(case, monkeypatch, "memory")


@pytest.mark.parametrize("case", LOOP_CASES_ON_REDIS, ids=[c["name"] for c in LOOP_CASES_ON_REDIS])
async def test_loop_contract_on_the_redis_store(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same turns with the Redis store under them: the store is invisible to the contract."""
    await _run_loop_case(case, monkeypatch, "redis")


# --- the shared contract: how a number is read ----------------------------------------------
#
# llm-helper-vectors.json carries one list of values under "numbers", and for each what it
# spells as a whole number, as a duration and as the pages of a PDF. Both packs must give the
# same answer for every value: the number, or the one refusal of the field.

NUMBERS: dict[str, Any] = VECTORS["numbers"]
NUMBER_PROBES: list[dict[str, Any]] = NUMBERS["probes"]
_NUMBER_IDS = [probe["name"] for probe in NUMBER_PROBES]
_ABSENT = "absent"  # what a null spells: a field left out
_MISSING: Any = object()  # the field left out of the request
_REPLY = {
    "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
    "deltas": ["ok"], "usage": {"input_tokens": 1, "output_tokens": 1},
}  # fmt: skip


def _refusal(kind: str, name: str, minimum: int) -> list[Any]:
    """The one refusal of a field: a 400 and the kind's shared text, naming the field."""
    return [400, NUMBERS["refusals"][kind].format(name=name, minimum=minimum)]


def _spelled(wanted: Any, minimum: int, refusal: list[Any]) -> Any:
    """What a field answers a probe with: the number the value spells, or the field's refusal
    for a value that spells none and for a number below the field's minimum."""
    return refusal if wanted is None or wanted < minimum else wanted


def _exactly(answer: Any) -> str:
    """An answer as JSON, which tells a whole number from a float and from a boolean."""
    return json.dumps(answer)


async def _max_tokens(monkeypatch: pytest.MonkeyPatch, value: Any) -> Any:
    """params.max_tokens as the SDK call carries it, or the refusal - then with no call."""
    client = _FakeClient(_REPLY)
    _install_backend(monkeypatch, client)
    params = {} if value is _MISSING else {"max_tokens": value}
    try:
        await helper.llm_chat({}, {"prompt": "x", "params": params})
    except AppException as exc:
        assert client.ledger.calls == [], "a refused request must not reach the provider"
        return [exc.status, exc.message]
    return client.ledger.calls[0][1]["max_tokens"]


async def _max_retries(monkeypatch: pytest.MonkeyPatch, value: str) -> Any:
    """The setting llm.max.retries as the SDK call's options carry it, or the refusal."""
    client = _FakeClient(_REPLY)
    _install_backend(monkeypatch, client, {"llm.max.retries": value})
    try:
        await helper.llm_chat({}, {"prompt": "x"})
    except AppException as exc:
        assert client.ledger.calls == [], "a refused request must not reach the provider"
        return [exc.status, exc.message]
    return client.ledger.options[0]["max_retries"]


async def _duration_turn(monkeypatch: pytest.MonkeyPatch, field: str, value: Any) -> Any:
    """A first loop turn that carries the duration: what the stored record then holds - the
    seconds it lives for ttl, its retention for retention - or the refusal, then with no call
    and no record."""
    store = helper.MemoryStore(lambda: 0)  # a clock at zero: the expiry is the seconds to live
    set_attribute(monkeypatch, helper, "_store", store)
    client = _FakeClient(_TURN)
    _install_backend(monkeypatch, client, _LOOP_CONFIG)
    body = {"prompt": "x", "tools": [_TOOL]} | ({} if value is _MISSING else {field: value})
    try:
        reply = await helper.llm_chat({}, body)
    except AppException as exc:
        assert client.ledger.calls == [], "a refused turn must not reach the provider"
        assert store._records == {}, "a refused turn stores nothing"
        return [exc.status, exc.message]
    expiry, _turn, record, _audited = store._records[reply["conversation"]]
    return expiry if field == "ttl" else helper.Transcript.from_json(record).retention


def _pages_read(monkeypatch: pytest.MonkeyPatch, value: Any) -> Any:
    """attachments[0].pages as the request check reads it: the ranges, None for the whole
    document, or the refusal."""
    set_attribute(monkeypatch, helper, "_prop", lambda _key, default=None: default)
    entry = {"path": "form.pdf"} if value is _MISSING else {"path": "form.pdf", "pages": value}
    try:
        request = helper.prepare({"prompt": "x", "attachments": [entry]}, streaming=False)
    except AppException as exc:
        return [exc.status, exc.message]
    pages = request.attachments[0].pages
    return None if pages is None else [list(pair) for pair in pages]


@pytest.mark.parametrize("probe", NUMBER_PROBES, ids=_NUMBER_IDS)
async def test_a_whole_number_is_read_as_the_node_twin_reads_it(
    probe: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """params.max_tokens (minimum 1) and, for a string, the setting llm.max.retries (minimum 0)."""
    value, wanted = probe["value"], probe["whole"]
    answer = await _max_tokens(monkeypatch, value)
    if wanted == _ABSENT:
        assert _exactly(answer) == _exactly(await _max_tokens(monkeypatch, _MISSING))
        return
    refused = _refusal("whole", "params.max_tokens", 1)
    assert _exactly(answer) == _exactly(_spelled(wanted, 1, refused))
    if isinstance(value, str):
        refused = _refusal("whole", "llm.max.retries", 0)
        setting = await _max_retries(monkeypatch, value)
        assert _exactly(setting) == _exactly(_spelled(wanted, 0, refused))


@pytest.mark.parametrize("probe", NUMBER_PROBES, ids=_NUMBER_IDS)
@pytest.mark.parametrize(("field", "minimum"), [("ttl", 1), ("retention", 0)])
async def test_a_duration_is_read_as_the_node_twin_reads_it(
    field: str, minimum: int, probe: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ttl (minimum 1) and the retention (minimum 0) of a first loop turn."""
    wanted = probe["duration"]
    answer = await _duration_turn(monkeypatch, field, probe["value"])
    if wanted == _ABSENT:
        assert _exactly(answer) == _exactly(await _duration_turn(monkeypatch, field, _MISSING))
        return
    refused = _refusal("duration", field, minimum)
    assert _exactly(answer) == _exactly(_spelled(wanted, minimum, refused))


@pytest.mark.parametrize("probe", NUMBER_PROBES, ids=_NUMBER_IDS)
def test_pages_are_read_as_the_node_twin_reads_them(
    probe: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """attachments[0].pages, whose shape the request check decides before any file is read."""
    wanted = probe["pages"]
    answer = _pages_read(monkeypatch, probe["value"])
    if wanted == _ABSENT:
        assert _exactly(answer) == _exactly(_pages_read(monkeypatch, _MISSING))
        return
    refused = _refusal("pages", "attachments[0].pages", 1)
    assert _exactly(answer) == _exactly(refused if wanted is None else wanted)


# --- the shared contract: how a switch of the configuration is read --------------------------
#
# "switches" in llm-helper-vectors.json is one list of values and what each reads as: true,
# false, the switch's default, or nothing - a value that is refused by name instead of being
# read as off.

SWITCHES: dict[str, Any] = VECTORS["switches"]
SWITCH_PROBES: list[dict[str, Any]] = SWITCHES["probes"]
_BOTH_STORES = {"llm.transcript.store": "redis", "llm.transcript.audit": "postgres"}


def _postgres_tls() -> bool:
    """Whether the audit store's pool is built to connect with TLS."""
    return helper.get_audit_store()._pool.kwargs["sslmode"] == "require"


def _redis_tls() -> bool:
    """Whether the transcript store's client is built to connect with TLS."""
    pool = helper.get_store()._client.connection_pool
    return pool.connection_class.__name__ == "SSLConnection"


@pytest.mark.parametrize("probe", SWITCH_PROBES, ids=[probe["name"] for probe in SWITCH_PROBES])
@pytest.mark.parametrize(
    ("key", "default", "tls"),
    [
        ("llm.transcript.audit.postgres.ssl", True, _postgres_tls),
        ("llm.transcript.redis.ssl", False, _redis_tls),
    ],
    ids=["postgres", "redis"],
)
def test_a_switch_is_read_as_the_node_twin_reads_it(
    key: str, default: bool, tls: Callable[[], bool], probe: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The TLS switch of each store, as the store it builds: TLS, none, or the refusal by name."""
    config: dict[str, Any] = dict(_BOTH_STORES)
    if probe["value"] is not None:
        config[key] = probe["value"]
    set_attribute(
        monkeypatch, helper, "_prop", lambda name, fallback=None: config.get(name, fallback)
    )
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(monkeypatch, helper, "_audit", None)
    try:
        answer: Any = tls()
    except AppException as exc:
        answer = [exc.status, exc.message]
    wanted = default if probe["on"] == "default" else probe["on"]
    refused = [500, SWITCHES["refusal"].format(name=key)]
    assert _exactly(answer) == _exactly(refused if wanted is None else wanted)


async def test_a_switch_that_is_wrong_is_refused_before_the_model_is_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The start refuses a switch that is wrong. A call that still meets one - a setting changed
    at run time - is a 500 by name on both routes, before any token is spent."""
    client = _FakeClient(_REPLY)
    audited = {**_LOOP_CONFIG, "llm.transcript.audit": "postgres"}
    _install_backend(monkeypatch, client, {**audited, "llm.transcript.audit.single": "yes"})
    with pytest.raises(AppException) as raised:
        await helper.llm_chat({}, {"prompt": "x"})
    assert raised.value.status == 500
    assert raised.value.message == "llm.transcript.audit.single must be true or false"
    out = _install_writer(monkeypatch)
    await helper.llm_stream({}, _event({"prompt": "x"}))
    assert out.error is not None
    assert out.error.message == "llm.transcript.audit.single must be true or false"
    _install_backend(monkeypatch, client, {"llm.log.batches": "on"})
    out = _install_writer(monkeypatch)
    await helper.llm_stream({}, _event({"prompt": "x"}))
    assert out.error is not None
    assert out.error.status == 500
    assert out.error.message == "llm.log.batches must be true or false"
    assert client.ledger.calls == [], "a wrong switch costs no model call"


# --- the shared contract: what stops the application when it starts ---------------------------
#
# "start" in llm-helper-vectors.json names, for each of the three start-up steps, settings that
# are wrong and settings that are not: a wrong one stops the application by name, in the step's
# own voice, where it used to be refused on the first request that needed it.

START: dict[str, Any] = VECTORS["start"]
START_CASES: list[dict[str, Any]] = START["cases"]


async def _no_database(_store: Any, *_args: Any) -> None:
    """The audit store's open and close without a database: a start that passes opens nothing."""


@pytest.mark.parametrize("case", START_CASES, ids=[case["name"] for case in START_CASES])
async def test_a_setting_that_is_wrong_stops_the_start_by_name(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A start-up step with the case's settings: it passes without a word, or it logs the
    refusal in its own voice and stops the application."""
    config: dict[str, str] = case["config"]
    set_attribute(
        monkeypatch, helper, "_prop", lambda key, fallback=None: config.get(key, fallback)
    )
    for built in ("_store", "_audit", "_sweep_task", "_attachments_root"):
        set_attribute(monkeypatch, helper, built, None)
    # a registry of the test's own: a start that passes registers the audit function in it
    set_attribute(monkeypatch, helper, "default_registry", FunctionRegistry())
    set_attribute(monkeypatch, helper.PostgresAuditStore, "open", _no_database)
    set_attribute(monkeypatch, helper.PostgresAuditStore, "close", _no_database)
    boot = getattr(helper, f"{case['boot']}_boot")
    refused = case["refused"]
    caplog.set_level(logging.ERROR)
    try:
        if refused is None:
            await boot()
        else:
            with pytest.raises(SystemExit):
                await boot()
    finally:
        await helper.audit_shutdown()
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    voiced = START["voices"][case["boot"]].format(message=refused)
    assert errors == ([] if refused is None else [voiced])


# --- the loop turn: what a vector cannot pin -----------------------------------------------


def test_a_stored_block_is_the_json_the_sdk_would_send_back() -> None:
    """The record keeps each block as the SDK sends a returned block back - the fields the API
    set and nothing else - so a thinking block's signature returns to the API unchanged."""
    blocks = [
        ThinkingBlock(type="thinking", thinking="", signature="sig-opaque"),
        RedactedThinkingBlock(type="redacted_thinking", data="opaque"),
        TextBlock(type="text", text="Checking the limit."),
        ToolUseBlock(type="tool_use", id="toolu_01", name="credit_limit", input={"id": "C-1"}),
    ]
    assert [helper._block(b) for b in blocks] == [
        {"type": "thinking", "thinking": "", "signature": "sig-opaque"},
        {"type": "redacted_thinking", "data": "opaque"},
        {"type": "text", "text": "Checking the limit."},
        {"type": "tool_use", "id": "toolu_01", "name": "credit_limit", "input": {"id": "C-1"}},
    ]


_TURN = {
    "kind": "message", "model": "claude-opus-5-5", "stop_reason": "tool_use",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig-1"},
        {"type": "tool_use", "id": "toolu_01", "name": "credit_limit", "input": {"id": "INPUT-MARKER-1"}},
    ],
    "usage": {"input_tokens": 40, "output_tokens": 9, "cache_creation_input_tokens": 30,
              "cache_read_input_tokens": 0},
    "request_id": "req_loop_trace",
}  # fmt: skip
_TOOL = {"name": "credit_limit", "description": "A customer's credit limit.",
         "input_schema": {"type": "object"}}  # fmt: skip
_LOOP_CONFIG = {"llm.transcript.store": "memory"}


async def test_a_loop_turn_logs_status_and_usage_and_never_content(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    set_attribute(monkeypatch, helper, "_store", helper.MemoryStore())
    _install_backend(monkeypatch, _FakeClient(_TURN), _LOOP_CONFIG)
    caplog.set_level(logging.DEBUG)
    reply = await helper.llm_chat(
        {}, {"prompt": "PROMPT-MARKER-2", "system": "SYSTEM-MARKER-3", "tools": [_TOOL]}
    )
    final = {**_TURN, "stop_reason": "end_turn",
             "content": [{"type": "text", "text": "REPLY-MARKER-4"}]}  # fmt: skip
    _install_backend(monkeypatch, _FakeClient(final), _LOOP_CONFIG)
    results = [{"id": "toolu_01", "output": "RESULT-MARKER-5"}]
    body = {"tools": [_TOOL], "conversation": reply["conversation"], "turn": 1, "results": results}
    await helper.llm_chat({}, body)
    assert "llm.chat model=claude-opus-5-5 status=tool_use turn=1" in caplog.text
    assert "llm.chat model=claude-opus-5-5 status=done turn=2" in caplog.text
    for marker in ("PROMPT", "SYSTEM", "INPUT", "REPLY", "RESULT"):
        assert f"{marker}-MARKER" not in caplog.text, marker
    assert reply["conversation"] not in caplog.text, "the reference to the transcript stays off"


async def test_a_loop_turn_annotates_its_status_turn_and_cache_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}
    set_attribute(
        monkeypatch, helper, "annotate_trace", lambda key, value: seen.__setitem__(key, value)
    )
    set_attribute(monkeypatch, helper, "_store", helper.MemoryStore())
    _install_backend(monkeypatch, _FakeClient(_TURN), _LOOP_CONFIG)
    await helper.llm_chat({}, {"prompt": "x", "tools": [_TOOL]})
    assert seen == {
        "llm_model": "claude-opus-5-5",
        "llm_stop_reason": "tool_use",
        "llm_input_tokens": "40",
        "llm_output_tokens": "9",
        "llm_request_id": "req_loop_trace",
        "llm_status": "tool_use",
        "llm_turn": "1",
        "llm_cache_creation_input_tokens": "30",
        "llm_cache_read_input_tokens": "0",
    }


class _BrokenStore:
    """A store whose server is gone, or whose compare-and-set another writer won."""

    name = "broken"

    def __init__(self, *, load: Exception | None = None, save: Exception | bool = True) -> None:
        self._load = load
        self._save = save

    async def load(self, _conversation: str) -> Any:
        if self._load is not None:
            raise self._load
        return None

    async def save(self, _conversation: str, _turn: int, _record: Any, _ttl_s: int) -> bool:
        if isinstance(self._save, Exception):
            raise self._save
        return self._save


async def test_a_store_that_cannot_be_reached_is_a_503_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_backend(monkeypatch, _FakeClient(_TURN), _LOOP_CONFIG)
    refused = ConnectionError("Connection refused")
    set_attribute(monkeypatch, helper, "_store", _BrokenStore(save=refused))
    with pytest.raises(AppException) as raised:
        await helper.llm_chat({}, {"prompt": "x", "tools": [_TOOL]})
    assert raised.value.status == 503
    assert raised.value.message == (
        "transcript store unreachable - ConnectionError: Connection refused"
    )
    set_attribute(monkeypatch, helper, "_store", _BrokenStore(load=TimeoutError("Timeout reading")))
    body = {"tools": [_TOOL], "conversation": "0" * 32, "turn": 1, "results": []}
    with pytest.raises(AppException) as raised:
        await helper.llm_chat({}, body)
    assert raised.value.status == 503
    assert "TimeoutError: Timeout reading" in raised.value.message


async def test_a_turn_that_loses_the_compare_and_set_is_a_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two copies of one turn: both pass the read check, the second write is refused, so the
    conversation never forks - the model was called, and the turn is reported as duplicated."""
    client = _FakeClient(_TURN)
    _install_backend(monkeypatch, client, _LOOP_CONFIG)
    set_attribute(monkeypatch, helper, "_store", _BrokenStore(save=False))
    set_attribute(monkeypatch, helper, "_new_conversation_id", lambda: "0" * 32)
    with pytest.raises(AppException) as raised:
        await helper.llm_chat({}, {"prompt": "x", "tools": [_TOOL]})
    assert raised.value.status == 409
    assert "moved on before turn 1 was saved - a duplicated turn" in raised.value.message
    assert len(client.ledger.calls) == 1


async def test_health_reports_the_transcript_store(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_backend(monkeypatch, _FakeClient(None), {"llm.transcript.store": "redis"})
    info = await helper.llm_health({"type": "info"}, None)
    assert info["transcript_store"] == "redis"


def test_the_memory_store_is_built_once(monkeypatch: pytest.MonkeyPatch) -> None:
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(
        monkeypatch, helper, "_prop", lambda key, default=None: _LOOP_CONFIG.get(key, default)
    )
    store = helper.get_store()
    assert isinstance(store, helper.MemoryStore)
    assert helper.get_store() is store


# --- the Redis transcript store ------------------------------------------------------------


def _record(turn: int, closed: bool = False) -> Any:
    return helper.Transcript(
        "claude-opus-5-5", [{"role": "user", "content": "x"}], turn, [], closed
    )


async def test_the_redis_store_keeps_one_hash_under_the_transcript_prefix() -> None:
    """A Redis ACL can confine the helper's user to ~transcript:*, beside the graph's suspend
    store under graph:*; the hash holds the turn count the compare-and-set reads."""
    client = _fake_redis()
    store = helper.RedisStore(client)
    assert await store.save("a" * 32, 0, _record(1), 1800) is True
    assert await client.keys("*") == ["transcript:" + "a" * 32]
    assert await client.hget("transcript:" + "a" * 32, "turn") == "1"
    assert 1799 <= await client.ttl("transcript:" + "a" * 32) <= 1800
    loaded = await store.load("a" * 32)
    assert loaded == _record(1)


async def test_the_redis_store_writes_only_over_the_turn_it_expects() -> None:
    store = helper.RedisStore(_fake_redis())
    conversation = "b" * 32
    assert await store.save(conversation, 0, _record(1), 60) is True
    assert await store.save(conversation, 0, _record(1), 60) is False, "a new record exists"
    assert await store.save(conversation, 2, _record(3), 60) is False, "the record holds turn 1"
    assert await store.save(conversation, 1, _record(2), 60) is True
    assert (await store.load(conversation)) == _record(2)
    assert await store.save("c" * 32, 1, _record(2), 60) is False, "no record to append to"


async def test_the_redis_store_deletes_a_record_saved_with_no_time_to_live() -> None:
    """Retention 0: the run's end removes the record instead of writing it."""
    client = _fake_redis()
    store = helper.RedisStore(client)
    conversation = "d" * 32
    assert await store.save(conversation, 0, _record(1), 60) is True
    assert await store.save(conversation, 1, _record(2, closed=True), 0) is True
    assert await client.exists("transcript:" + conversation) == 0
    assert await store.load(conversation) is None


def test_the_redis_store_is_built_from_its_connection_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = {
        "llm.transcript.store": "redis",
        "llm.transcript.redis.host": "redis.internal",
        "llm.transcript.redis.port": "6380",
        "llm.transcript.redis.username": "llm-helper",
        "llm.transcript.redis.password": "test-only-password",
        "llm.transcript.redis.ssl": "true",
        "llm.transcript.redis.database": "2",
        "llm.transcript.redis.timeout.ms": "1500",
    }
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(
        monkeypatch, helper, "_prop", lambda key, default=None: settings.get(key, default)
    )
    store = helper.get_store()
    assert isinstance(store, helper.RedisStore)
    pool = store._client.connection_pool
    kwargs = pool.connection_kwargs
    assert (kwargs["host"], kwargs["port"], kwargs["db"]) == ("redis.internal", 6380, 2)
    assert (kwargs["username"], kwargs["password"]) == ("llm-helper", "test-only-password")
    assert kwargs["socket_timeout"] == 1.5
    assert kwargs["decode_responses"] is True
    assert pool.connection_class.__name__ == "SSLConnection"


def test_the_redis_store_without_redis_is_a_503_that_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(
        monkeypatch,
        helper,
        "_prop",
        lambda key, default=None: "redis" if key == "llm.transcript.store" else default,
    )
    set_attribute(monkeypatch, helper.importlib.util, "find_spec", lambda _name: None)
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert raised.value.status == 503
    assert "mercury-composable[redis]" in raised.value.message


async def test_the_redis_store_without_redis_stops_the_start_by_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The store is built when the helper starts, so a client that is not installed is found
    then, as the audit store's driver is, and not on the first loop turn."""
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(
        monkeypatch,
        helper,
        "_prop",
        lambda key, default=None: "redis" if key == "llm.transcript.store" else default,
    )
    set_attribute(monkeypatch, helper.importlib.util, "find_spec", lambda _name: None)
    caplog.set_level(logging.ERROR)
    with pytest.raises(SystemExit):
        await helper.settings_boot()
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == [f"llm.helper cannot start - {helper.MISSING_REDIS_SDK}"]


@pytest.mark.skipif(
    not os.environ.get("LLM_TRANSCRIPT_REDIS_URL"),
    reason="a live Redis: set LLM_TRANSCRIPT_REDIS_URL, e.g. redis://127.0.0.1:6379/15",
)
@pytest.mark.parametrize("case", LOOP_CASES_ON_REDIS, ids=[c["name"] for c in LOOP_CASES_ON_REDIS])
async def test_loop_contract_on_a_live_redis(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same turns on a real server: the Lua the fake runs is the script Redis runs. Only the
    keys of the vectors' own conversations are touched. The server may be a regular Redis or a
    node of a Redis Cluster: it is asked which, as the store asks it."""
    import redis.asyncio as redis_async
    from redis.asyncio.cluster import RedisCluster

    url = os.environ["LLM_TRANSCRIPT_REDIS_URL"]
    client: Any = redis_async.from_url(url, decode_responses=True)
    if str((await client.info("cluster")).get("cluster_enabled", "0")) == "1":
        await client.aclose()
        client = RedisCluster.from_url(url, decode_responses=True)
    named = [s["body"].get("conversation") for s in case["steps"] if isinstance(s["body"], dict)]
    keys = {helper.TRANSCRIPT_PREFIX + c for c in [*case["conversation_ids"], *named] if c}
    try:
        for key in keys:  # one key a command: on a cluster two keys may live on two nodes
            await client.delete(key)
        await _run_loop_case(case, monkeypatch, "redis", client)
    finally:
        for key in keys:
            await client.delete(key)
        await client.aclose()


# --- progressive rendering: a token batch is never held back -----------------------------


async def test_each_token_batch_reaches_the_caller_before_the_next_is_produced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The point of the streaming route is to deliver batches continuously. The fake model
    produces batch k only after asserting that the caller already holds batches 0 to k-1 -
    a helper that gathered the batches and sent them once would fail this test."""
    out = _install_writer(monkeypatch)
    batches = ["Event-", "driven ", "architecture ", "decouples ", "producers."]

    class _Paced(_FakeStream):
        @property
        def text_stream(self) -> Any:
            async def paced() -> Any:
                for index, text in enumerate(batches):
                    assert out.segments == batches[:index], f"batch {index} was produced early"
                    assert (out.head is not None) == (index > 0), "the head rides the first batch"
                    await asyncio.sleep(0)  # a network read yields to the loop between batches
                    yield text

            return paced()

    class _PacedClient(_FakeClient):
        def make_stream(self) -> _FakeStream:
            return _Paced(self.provider, self.ledger)

    provider = {
        "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "deltas": batches, "usage": {"input_tokens": 9, "output_tokens": 11},
    }  # fmt: skip
    _install_backend(monkeypatch, _PacedClient(provider))
    await helper.llm_stream({}, _event({"prompt": "describe it"}))
    assert out.error is None
    assert out.segments == batches, "every batch is its own segment"
    assert out.head == (200, "text/event-stream")
    assert out.trailing is not None
    assert out.trailing["usage"] == {"input_tokens": 9, "output_tokens": 11}


async def test_the_chat_route_sends_nothing_to_a_stream_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """llm.chat is the single-shot route: one reply map, never segments."""
    out = _install_writer(monkeypatch)
    provider = {
        "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "deltas": ["a", "b"], "usage": {"input_tokens": 1, "output_tokens": 2},
    }  # fmt: skip
    _install_backend(monkeypatch, _FakeClient(provider))
    result = await helper.llm_chat({}, {"prompt": "x"})
    assert result["text"] == "ab"
    assert out.segments == []
    assert out.head is None


# --- what a vector cannot say -------------------------------------------------------------


async def test_the_deadline_cancels_the_provider_call(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient({"kind": "hang"})
    _install_backend(monkeypatch, client)
    with pytest.raises(AppException) as raised:
        await helper.llm_chat({}, {"prompt": "x", "params": {"timeout_ms": 30}})
    assert raised.value.status == 408
    assert client.ledger.cancelled, "the abandoned call must be cancelled, not left running"


async def test_neither_the_prompt_nor_the_reply_reaches_a_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret_prompt, secret_reply = "PROMPT-MARKER-4471", "REPLY-MARKER-9023"
    provider = {
        "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "deltas": [secret_reply], "usage": {"input_tokens": 7, "output_tokens": 5},
        "request_id": "req_log_001",
    }  # fmt: skip
    _install_backend(monkeypatch, _FakeClient(provider))
    _install_writer(monkeypatch)
    caplog.set_level(logging.DEBUG)
    await helper.llm_chat({}, {"prompt": secret_prompt, "system": "SYSTEM-MARKER-1188"})
    await helper.llm_stream({}, _event({"prompt": secret_prompt}))
    assert "llm.chat model=claude-opus-5-5" in caplog.text
    assert "llm.stream model=claude-opus-5-5" in caplog.text
    assert "request_id=req_log_001" in caplog.text
    for marker in (secret_prompt, secret_reply, "SYSTEM-MARKER-1188"):
        assert marker not in caplog.text


async def test_batch_timing_is_logged_when_asked_and_never_the_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    provider = {
        "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "deltas": ["alpha-MARKER-1", "beta-MARKER-2", "gamma"],
        "usage": {"input_tokens": 3, "output_tokens": 9},
    }  # fmt: skip
    _install_backend(monkeypatch, _FakeClient(provider), {"llm.log.batches": "true"})
    _install_writer(monkeypatch)
    caplog.set_level(logging.INFO)
    await helper.llm_stream({}, _event({"prompt": "x"}))
    lines = [r.getMessage() for r in caplog.records if "llm.stream batch=" in r.getMessage()]
    assert len(lines) == 3, lines
    assert lines[0].startswith("llm.stream batch=1 chars=14 t_ms=")
    assert lines[2].startswith("llm.stream batch=3 chars=5 t_ms=")
    assert "MARKER" not in caplog.text


async def test_batch_timing_is_off_by_default(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    provider = {
        "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "deltas": ["a", "b"], "usage": {"input_tokens": 1, "output_tokens": 2},
    }  # fmt: skip
    _install_backend(monkeypatch, _FakeClient(provider))
    _install_writer(monkeypatch)
    caplog.set_level(logging.DEBUG)
    await helper.llm_stream({}, _event({"prompt": "x"}))
    assert "llm.stream batch=" not in caplog.text


async def test_usage_rides_the_trace_annotations(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    set_attribute(
        monkeypatch, helper, "annotate_trace", lambda key, value: seen.__setitem__(key, value)
    )
    provider = {
        "kind": "message", "model": "claude-opus-5-5", "stop_reason": "end_turn",
        "deltas": ["ok"], "usage": {"input_tokens": 20, "output_tokens": 4},
        "request_id": "req_trace_001",
    }  # fmt: skip
    _install_backend(monkeypatch, _FakeClient(provider))
    await helper.llm_chat({}, {"prompt": "x"})
    assert seen == {
        "llm_model": "claude-opus-5-5",
        "llm_stop_reason": "end_turn",
        "llm_input_tokens": "20",
        "llm_output_tokens": "4",
        "llm_request_id": "req_trace_001",
    }


@pytest.mark.parametrize(
    ("model", "gets_fallbacks"),
    [
        ("claude-opus-5-5", True),
        ("claude-opus-5", True),
        ("claude-fable-5-1", True),
        ("claude-sonnet-5-5", True),
        ("claude-sonnet-5", False),
        ("claude-opus-4-8", False),
        ("claude-haiku-4-5", False),
    ],
)
def test_refusal_fallbacks_only_for_the_models_that_support_them(
    model: str, gets_fallbacks: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _FakeClient(None)
    _install_backend(monkeypatch, client)
    request = helper.prepare({"prompt": "x", "params": {"model": model}}, streaming=False)
    api, kwargs = helper._plan(request, helper.get_backend())
    assert (api is client.beta.messages) == gets_fallbacks
    assert ("fallbacks" in kwargs) == gets_fallbacks
    assert ("betas" in kwargs) == gets_fallbacks


def test_a_backend_can_spell_the_model_id_its_own_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """The seam for a second route to the models: its model ids may carry a prefix."""
    client = _FakeClient(None)
    set_attribute(monkeypatch, helper, "_prop", lambda key, default=None: default)
    backend = helper.Backend(
        "anthropic", client, True, provider_model=lambda model: f"anthropic.{model}"
    )
    request = helper.prepare({"prompt": "x"}, streaming=False)
    _api, kwargs = helper._plan(request, backend)
    assert kwargs["model"] == "anthropic.claude-opus-5-5"


def test_a_route_without_server_side_fallbacks_never_sends_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(None)
    set_attribute(monkeypatch, helper, "_prop", lambda key, default=None: default)
    backend = helper.Backend("anthropic", client, supports_fallbacks=False)
    request = helper.prepare({"prompt": "x"}, streaming=False)
    api, kwargs = helper._plan(request, backend)
    assert api is client.messages
    assert "fallbacks" not in kwargs


# --- the health route and the backend seam -----------------------------------------------


async def test_health_reports_the_backend_and_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_backend(monkeypatch, _FakeClient(None))
    info = await helper.llm_health({"type": "info"}, None)
    assert info["service"] == "llm.helper"
    assert info["backend"] == "anthropic"
    assert info["model"] == "claude-opus-5-5"


async def test_health_is_up_when_a_credential_is_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_backend(monkeypatch, _FakeClient(None))
    assert await helper.llm_health({"type": "health"}, None) == "llm.helper is running fine"


async def test_health_is_down_without_a_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient(None)
    client.api_key = None  # type: ignore[assignment]
    _install_backend(monkeypatch, client)
    with pytest.raises(AppException) as raised:
        await helper.llm_health({"type": "health"}, None)
    assert raised.value.status == 503
    assert "credential missing" in raised.value.message


def test_the_real_client_reports_a_credential_it_was_given() -> None:
    backend = helper.Backend("anthropic", anthropic.AsyncAnthropic(api_key="test-credential"), True)
    assert backend.credential_problem() is None


def test_an_unknown_backend_is_a_501_that_names_what_is_served(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_attribute(monkeypatch, helper, "_backend", None)
    set_attribute(
        monkeypatch, helper, "_prop",
        lambda key, default=None: "vertex" if key == "llm.backend" else default,
    )
    with pytest.raises(AppException) as raised:
        helper.get_backend()
    assert raised.value.status == 501
    assert "unknown LLM backend 'vertex'" in raised.value.message
    assert "this helper serves: anthropic, bedrock" in raised.value.message


def test_the_default_backend_is_the_anthropic_client(monkeypatch: pytest.MonkeyPatch) -> None:
    set_attribute(monkeypatch, helper, "_backend", None)
    set_attribute(monkeypatch, helper, "_prop", lambda key, default=None: default)
    backend = helper.get_backend()
    assert backend.name == "anthropic"
    assert backend.supports_fallbacks is True
    assert isinstance(backend.client, anthropic.AsyncAnthropic)
    assert helper.get_backend() is backend, "the client is built once"


# --- the Bedrock backend: the SDK's Mantle client, built without a credential or a token ----

_AWS_ENVIRONMENT = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_PROFILE",
    "AWS_BEARER_TOKEN_BEDROCK",
    "ANTHROPIC_AWS_API_KEY",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
)


def _bedrock_settings(monkeypatch: pytest.MonkeyPatch, **settings: str) -> None:
    """llm.backend: bedrock in a process with no AWS environment at all: the shared credential
    and config files pointed nowhere, the instance metadata lookup switched off, so every
    check below stays local and deterministic."""
    config = {"llm.backend": "bedrock", **settings}
    set_attribute(monkeypatch, helper, "_backend", None)
    set_attribute(monkeypatch, helper, "_prop", lambda key, default=None: config.get(key, default))
    for name in _AWS_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent/aws/credentials")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/aws/config")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


def test_the_bedrock_backend_is_the_sdk_mantle_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SDK's Bedrock client over the region from llm.aws.region, the model prefix for a bare
    id (an id already spelled for Bedrock is kept), no server-side fallbacks; built once."""
    _bedrock_settings(monkeypatch, **{"llm.aws.region": "us-east-1"})
    backend = helper.get_backend()
    assert backend.name == "bedrock"
    assert isinstance(backend.client, AsyncAnthropicBedrockMantle)
    assert backend.client.aws_region == "us-east-1"
    assert backend.supports_fallbacks is False
    assert backend.provider_model("claude-opus-5-5") == "anthropic.claude-opus-5-5"
    assert backend.provider_model("us.anthropic.claude-opus-5-5") == "us.anthropic.claude-opus-5-5"
    assert backend.api == "mantle"
    assert helper.get_backend() is backend


def test_the_bedrock_backend_takes_the_classic_runtime_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """llm.aws.api: runtime - the SDK's classic client, every model id sent as written (an
    inference profile id as the account lists it), no server-side fallbacks; found necessary in
    the live drive of 2026-10-14, where the account was enabled for the runtime and not for the
    Anthropic-shaped surface."""
    _bedrock_settings(monkeypatch, **{"llm.aws.region": "us-east-1", "llm.aws.api": "runtime"})
    backend = helper.get_backend()
    assert isinstance(backend.client, AsyncAnthropicBedrock)
    assert backend.client.aws_region == "us-east-1"
    assert backend.api == "runtime"
    assert backend.supports_fallbacks is False
    profile = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert backend.provider_model(profile) == profile
    assert backend.provider_model("claude-opus-5-5") == "claude-opus-5-5"


async def test_bedrock_health_names_the_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    _bedrock_settings(monkeypatch, **{"llm.aws.region": "us-east-1", "llm.aws.api": "runtime"})
    info = await helper.llm_health({"type": "info"}, None)
    assert info["backend"] == "bedrock"
    assert info["api"] == "runtime"
    assert info["region"] == "us-east-1"


def test_the_runtime_surface_without_a_region_is_a_503_that_names_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bedrock_settings(monkeypatch, **{"llm.aws.api": "runtime"})
    with pytest.raises(AppException) as raised:
        helper.get_backend()
    assert raised.value.status == 503
    assert "AWS region missing" in raised.value.message


def test_a_bad_aws_api_value_is_a_500_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _bedrock_settings(monkeypatch, **{"llm.aws.region": "us-east-1", "llm.aws.api": "console"})
    with pytest.raises(AppException) as raised:
        helper.get_backend()
    assert raised.value.status == 500
    assert "llm.aws.api must be one of: mantle, runtime" in raised.value.message


def test_the_bedrock_backend_reads_the_region_from_the_aws_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bedrock_settings(monkeypatch)
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    assert helper.get_backend().client.aws_region == "eu-west-1"


def test_the_bedrock_backend_without_a_region_is_a_503_that_names_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bedrock_settings(monkeypatch)
    with pytest.raises(AppException) as raised:
        helper.get_backend()
    assert raised.value.status == 503
    assert "AWS region missing" in raised.value.message
    assert "llm.aws.region" in raised.value.message


def test_the_bedrock_backend_without_boto3_is_a_503_that_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bedrock_settings(monkeypatch, **{"llm.aws.region": "us-east-1"})
    set_attribute(monkeypatch, helper.importlib.util, "find_spec", lambda _name: None)
    with pytest.raises(AppException) as raised:
        helper.get_backend()
    assert raised.value.status == 503
    assert "mercury-composable[bedrock]" in raised.value.message


async def test_bedrock_health_reports_the_region_and_resolves_the_aws_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The health route names the region a call is signed for, and its check resolves the AWS
    credential chain the way a call would: nothing in the chain is a 503 by name, the AWS
    environment is a credential, and so is a Bedrock API key."""
    _bedrock_settings(monkeypatch, **{"llm.aws.region": "us-east-1"})
    info = await helper.llm_health({"type": "info"}, None)
    assert info["backend"] == "bedrock"
    assert info["region"] == "us-east-1"
    with pytest.raises(AppException) as raised:
        await helper.llm_health({"type": "health"}, None)
    assert raised.value.status == 503
    assert "AWS credential missing" in raised.value.message
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIATESTONLY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-only-secret")
    assert await helper.llm_health({"type": "health"}, None) == "llm.helper is running fine"
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "test-only-token")
    set_attribute(monkeypatch, helper, "_backend", None)  # the key is read when the client is built
    assert await helper.llm_health({"type": "health"}, None) == "llm.helper is running fine"


def test_a_missing_aws_credential_at_call_time_is_a_503_by_name() -> None:
    """The SDK signs each Bedrock call with the AWS chain and raises a bare RuntimeError when
    the chain is empty (botocore its NoCredentialsError); both map to the portable 503."""
    from botocore.exceptions import NoCredentialsError

    # the message the SDK's Bedrock client raises, seen live in the drive of 2026-10-14
    failure = helper._failure(RuntimeError("Could not resolve AWS credentials from session"), 25)
    assert failure is not None
    assert failure.status == 503
    assert "AWS credential missing" in failure.message
    # the legacy client's wording, without "AWS"
    failure = helper._failure(RuntimeError("could not resolve credentials from session"), 25)
    assert failure is not None
    assert failure.status == 503
    failure = helper._failure(NoCredentialsError(), 25)
    assert failure is not None
    assert failure.status == 503
    assert helper._failure(RuntimeError("something else entirely"), 25) is None
