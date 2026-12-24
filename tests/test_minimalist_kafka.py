"""Minimalist Kafka (extensions/minimalist-kafka/minimalist_kafka.py).

The shared contract file tests/vectors/minimalist-kafka-vectors.json (byte-identical in mercury-nodejs)
pins the pure half: the adapter file's grammar with every refusal, the routing rules, the dataset of a
record, the record of a publish, the client templates and settings, and the outcome of one delivery.
scripts/generate-minimalist-kafka-vectors.py writes the file, and a test here says that the file is what
the script writes.

The tests after the vector runs drive the runtime against a scripted stand-in for the Kafka client, put in
through the module's three seams: the producer on its own thread with its delivery reports, the function
``simple.kafka.notification`` that answers when the broker has acknowledged, a binding's consumer with its
retries, its dead letter, its commit and its errors, the health function and the start that refuses by name.

``test_a_round_trip_on_a_live_broker`` runs against a real broker when ``KAFKA_TEST_SERVERS`` names one
(``127.0.0.1:9092`` for the Java repository's kafka-standalone helper); the extension's README says how.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import inspect
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import confluent_kafka
import pytest
import pytest_asyncio
from patching import set_attribute

from mercury_composable import (
    AppConfig,
    AppException,
    EventEnvelope,
    PostOffice,
    app_config,
    default_registry,
    get_trace,
    preload,
    trace_context,
)
from mercury_composable.config import load_yaml

_TESTS = Path(__file__).resolve().parent
_ROOT = _TESTS.parent
_EXTENSION = _ROOT / "extensions" / "minimalist-kafka" / "minimalist_kafka.py"
_GENERATOR = _ROOT / "scripts" / "generate-minimalist-kafka-vectors.py"
_VECTORS = _TESTS / "vectors" / "minimalist-kafka-vectors.json"
# the Node.js twin pins the same digest: change the file in both packs or in neither
_VECTORS_SHA256 = "ce6eb3747d2f68c355e7b1de5bf7a09ecb51d1be8250c2ebb01e4f072d0412a4"

_spec = importlib.util.spec_from_file_location("minimalist_kafka_under_test", _EXTENSION)
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path, so its attributes are
# unknowable statically - Any tells every analyzer to trust the runtime
kafka: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("minimalist_kafka_under_test", kafka)
_spec.loader.exec_module(kafka)

VECTORS: dict[str, Any] = json.loads(_VECTORS.read_text(encoding="utf-8"))
LOGGER = "minimalist_kafka_under_test"
TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"


def _named(case: dict[str, Any]) -> str:
    return str(case.get("name", case.get("failures")))


def _bytes(held: dict[str, str] | None) -> bytes | None:
    """Bytes as the vector file holds them: {text} when they are UTF-8, {base64} when not."""
    if held is None:
        return None
    return held["text"].encode("utf-8") if "text" in held else base64.b64decode(held["base64"])


def _body(held: dict[str, Any] | None) -> Any:
    """A case's body: {json} is the decoded value, {text} and {base64} are bytes, null is none."""
    if held is None:
        return None
    return held["json"] if "json" in held else _bytes(held)


def _held(value: bytes | None) -> dict[str, str] | None:
    if value is None:
        return None
    try:
        return {"text": value.decode("utf-8")}
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(value).decode("ascii")}


def _record(held: dict[str, Any]) -> Any:
    return kafka.Record(
        topic=held["topic"], partition=held["partition"], offset=held["offset"],
        timestamp=held["timestamp"], key=_bytes(held.get("key")),
        headers=tuple((name, _bytes(value)) for name, value in held.get("headers", [])),
        value=_bytes(held.get("value")))


def _binding(topic: str = "ask-person", group: str = "inbox", ttl_ms: int = 30000,
             flows: list[str] | None = None, json_serializer: bool = False,
             dlq_topic: str | None = None) -> Any:
    return kafka.Binding(index=0, topic=topic, group=group,
                         rules=kafka.RoutingRuleSet.compile(flows or ["default -> task://inbox.intake"]),
                         json_serializer=json_serializer, ttl_ms=ttl_ms, dlq_topic=dlq_topic)


def _policy(held: dict[str, int]) -> Any:
    return kafka.RetryPolicy(max_retries=held["max_retries"], backoff_ms=held["backoff_ms"],
                             dlq_timeout_ms=held["dlq_timeout_ms"])


# --- the shared vectors -------------------------------------------------------------------


def test_the_vector_file_is_the_one_the_node_twin_runs() -> None:
    digest = hashlib.sha256(_VECTORS.read_bytes()).hexdigest()
    assert digest == _VECTORS_SHA256, "update both packs' pins when the shared file changes"
    assert VECTORS["contract"] == "minimalist-kafka"
    assert VECTORS["version"] == 1


def test_the_vector_file_is_what_its_script_writes() -> None:
    """The expected values are computed by the extension: a change of behaviour that the file does
    not show is found here, and the script is run again and the file read."""
    done = subprocess.run([sys.executable, str(_GENERATOR), "--check"],
                          capture_output=True, text=True, check=False, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("case", VECTORS["load_cases"], ids=_named)
def test_adapter_file_contract(case: dict[str, Any]) -> None:
    expect = case["expect"]
    data = load_yaml(case["yaml"])
    if "bindings" not in expect:
        with pytest.raises(kafka.KafkaConfigError) as refused:
            kafka.load_bindings(data, case["routes"], case["producer_enabled"])
        if "error" in expect:
            assert str(refused.value) == expect["error"]
        else:
            assert str(refused.value).startswith(expect["error_starts"])
        return
    bindings = kafka.load_bindings(data, case["routes"], case["producer_enabled"])
    assert [{"topic": b.topic, "group": b.group, "json": b.json_serializer, "ttl_ms": b.ttl_ms,
             "dlq_topic": b.dlq_topic, "rules": len(b.rules.rules),
             "targets": [t.route for t in b.rules.targets()]} for b in bindings] == expect["bindings"]


@pytest.mark.parametrize("case", VECTORS["rule_cases"], ids=_named)
def test_routing_rule_contract(case: dict[str, Any]) -> None:
    rules = kafka.RoutingRuleSet.compile(case["flows"])
    for record in case["records"]:
        route = rules.select(record["headers"], _body(record["body"])).route
        assert route == record["route"], record


@pytest.mark.parametrize("case", VECTORS["dataset_cases"], ids=_named)
def test_dataset_contract(case: dict[str, Any]) -> None:
    dataset = kafka.to_dataset(_record(case["record"]), case["json"])
    expect = case["expect"]
    assert dataset["header"] == expect["header"]
    assert dataset["metadata"] == expect["metadata"]
    assert dataset["body"] == _body(expect["body"])
    # a decoded body is a map or a list, and anything else is bytes: never text
    assert isinstance(dataset["body"], (dict, list, bytes, type(None)))
    assert list(dataset) == ["header", "metadata", "body"]


@pytest.mark.parametrize("case", VECTORS["trace_cases"], ids=_named)
def test_traceparent_read_contract(case: dict[str, Any]) -> None:
    parsed = kafka.parse_traceparent(case["traceparent"])
    expect = case["expect"]
    assert parsed == (None if expect is None else (expect["trace_id"], expect["span_id"]))


@pytest.mark.parametrize("case", VECTORS["format_cases"], ids=_named)
def test_traceparent_write_contract(case: dict[str, Any]) -> None:
    assert kafka.format_traceparent(case["trace_id"], case["span_id"]) == case["expect"]


@pytest.mark.parametrize("case", VECTORS["publish_cases"], ids=_named)
def test_publish_contract(case: dict[str, Any]) -> None:
    trace = case["trace"]
    info = None if trace is None else kafka.TraceInfo(
        route=kafka.NOTIFICATION_ROUTE, trace_id=trace["trace_id"], trace_path="POST /api/x",
        span_id=trace["span_id"])
    expect = case["expect"]
    if "error" in expect:
        with pytest.raises(AppException) as refused:
            kafka.outbound_record(case["headers"], _body(case["body"]), info)
        assert (refused.value.status, refused.value.message) == (expect["status"], expect["error"])
        return
    record = kafka.outbound_record(case["headers"], _body(case["body"]), info)
    assert record.topic == expect["topic"]
    assert record.partition == expect["partition"]
    assert record.key is None
    assert record.value == _bytes(expect["value"])
    assert record.headers == {name: _bytes(raw) for name, raw in expect["headers"].items()}


@pytest.mark.parametrize("case", VECTORS["template_cases"], ids=_named)
def test_client_template_contract(case: dict[str, Any], tmp_path: Path) -> None:
    config = AppConfig(argv=[], app_dir=str(tmp_path))
    for key, value in case["settings"].items():
        config.set(key, value)
    ignored: list[str] = []
    expect = case["expect"]
    if "error" in expect:
        with pytest.raises(kafka.KafkaConfigError) as refused:
            kafka.parse_template(case["text"], case["yaml"], config.resolve_property, ignored.append)
        assert str(refused.value) == expect["error"]
        return
    settings = kafka.parse_template(case["text"], case["yaml"], config.resolve_property, ignored.append)
    assert settings == expect["config"]
    assert ignored == expect["ignored"]


@pytest.mark.parametrize("case", VECTORS["plan_cases"], ids=_named)
def test_consumer_settings_contract(case: dict[str, Any]) -> None:
    held = case["binding"]
    plan = kafka.consumer_plan(case["template"], _binding(held["topic"], held["group"], held["ttl_ms"]),
                               _policy(case["policy"]))
    expect = case["expect"]
    assert plan.config == expect["config"]
    assert plan.optimistic is expect["optimistic"]
    assert list(plan.conflicts) == expect["conflicts"]
    assert plan.short_interval_ms == expect["short_interval_ms"]
    assert case["template"].get("group.id") != "inbox"   # the template itself is left as it was


@pytest.mark.parametrize("case", VECTORS["producer_cases"], ids=_named)
def test_producer_settings_contract(case: dict[str, Any]) -> None:
    assert kafka.producer_config(case["template"]) == case["expect"]


@pytest.mark.parametrize("case", VECTORS["probe_cases"], ids=_named)
def test_probe_settings_contract(case: dict[str, Any]) -> None:
    assert kafka.probe_config(case["template"]) == case["expect"]


@pytest.mark.parametrize("case", VECTORS["protocol_cases"], ids=_named)
def test_consumer_protocol_refusal_contract(case: dict[str, Any]) -> None:
    assert kafka.consumer_protocol_rejected(case["code"], case["reason"]) is case["expect"]


@pytest.mark.parametrize("case", VECTORS["pause_cases"], ids=_named)
def test_failure_pause_contract(case: dict[str, Any]) -> None:
    assert kafka.failure_pause_ms(case["failures"]) == case["expect"]


@pytest.mark.parametrize("case", VECTORS["delivery_cases"], ids=_named)
async def test_delivery_contract(case: dict[str, Any]) -> None:
    record = _record(case["record"])
    binding = _binding(record.topic, "inbox", case["ttl_ms"], case["flows"], case["json"], case["dlq_topic"])
    attempts: list[dict[str, Any]] = []
    untouched: list[bool] = []
    pauses: list[int] = []
    written: list[dict[str, Any]] = []

    async def invoke(target: Any, dataset: dict[str, Any], _record: Any, ttl_ms: int) -> int:
        answer = case["answers"][min(len(attempts), len(case["answers"]) - 1)]
        attempts.append({"route": target.route, "ttl_ms": ttl_ms})
        # every attempt gets a dataset of its own: what one attempt changed, the next does not see
        untouched.append("changed-by-the-function" not in dataset["header"])
        dataset["header"]["changed-by-the-function"] = "yes"
        if answer == "error":
            raise RuntimeError("the call failed")
        return answer

    async def write(letter: Any, timeout_ms: int) -> None:
        written.append({"topic": letter.topic, "timeout_ms": timeout_ms, "key": _held(letter.key),
                        "value": _held(letter.value),
                        "headers": {name: _held(raw) for name, raw in letter.headers.items()}})
        if case["dead_letter"] == "failed":
            raise RuntimeError("the write failed")

    async def pause(ms: int) -> bool:
        pauses.append(ms)
        return case["stopping_at_pause"] != len(pauses)

    commit = await kafka.deliver(record, binding, _policy(case["policy"]), invoke,
                                 write if case["dead_letter"] else None, pause)
    expect = case["expect"]
    assert commit is expect["commit"]
    assert attempts == expect["attempts"]
    assert pauses == expect["pauses"]
    assert (written[0] if written else None) == expect["dead_letter"]
    assert all(untouched)


def test_the_client_codes_are_the_librarys() -> None:
    """The two codes the vector file writes as numbers are the client's own."""
    assert confluent_kafka.KafkaError._UNSUPPORTED_FEATURE == kafka.ERR_UNSUPPORTED_FEATURE
    assert confluent_kafka.KafkaError.UNSUPPORTED_VERSION == kafka.ERR_UNSUPPORTED_VERSION
    assert confluent_kafka.KafkaError._FATAL == kafka.ERR_FATAL


def test_a_regex_that_does_not_compile_names_its_rule() -> None:
    with pytest.raises(kafka.KafkaConfigError) as refused:
        kafka.RoutingRuleSet.compile(["input.header.type(regex: a(b) -> task://a", "default -> task://b"])
    text = str(refused.value)
    assert text.startswith("routing rule 'input.header.type(regex: a(b) -> task://a' regex is invalid: ")
    assert len(text) > len("routing rule 'input.header.type(regex: a(b) -> task://a' regex is invalid: ")


def test_a_wildcard_is_matched_in_one_pass() -> None:
    """A record's header is someone else's text: a matcher of many stars against a long value that
    almost matches takes the time of the value's length, where a backtracking match would not end."""
    rules = kafka.RoutingRuleSet.compile([f"input.header.type({'a*' * 40}b) -> task://x", "default -> task://y"])
    started = time.monotonic()
    assert rules.select({"type": "a" * 20000}, None).route == "y"
    assert rules.select({"type": "a" * 20000 + "b"}, None).route == "x"
    assert time.monotonic() - started < 1.0


# --- a scripted stand-in for the Kafka client ---------------------------------------------


def _error(code: int, reason: str, fatal: bool = False, retriable: bool = False) -> Any:
    return confluent_kafka.KafkaError(code, reason, fatal=fatal, retriable=retriable)


class FakeMessage:
    """A message of the client's consumer."""

    def __init__(self, topic: str, value: bytes | None, headers: list[tuple[str, bytes | None]] | None = None,
                 key: bytes | None = None, offset: int = 0, error: Any = None) -> None:
        self._topic, self._value, self._headers, self._key = topic, value, headers, key
        self._offset, self._error = offset, error

    def topic(self) -> str:
        return self._topic

    def partition(self) -> int:
        return 0

    def offset(self) -> int:
        return self._offset

    def timestamp(self) -> tuple[int, int]:
        return (1, 1766534400000)

    def key(self) -> bytes | None:
        return self._key

    def value(self) -> bytes | None:
        return self._value

    def headers(self) -> list[tuple[str, bytes | None]] | None:
        return self._headers

    def error(self) -> Any:
        return self._error


class FakeProducer:
    """The client's producer: ``produce`` queues, and ``poll`` on the publisher's thread reports."""

    def __init__(self, config: dict[str, str], on_error: Callable[[Any], None]) -> None:
        self.config, self.on_error = config, on_error
        self.produced: list[dict[str, Any]] = []
        self.failure: Any = None          # the error every delivery is reported with
        self.full = 0                     # how many times produce finds the queue full
        self.refuse: Any = None           # the exception produce raises
        self.hold = threading.Event()     # set: delivery reports are kept back
        self.flushed: list[float] = []
        self._reports: list[Callable[[], None]] = []
        self._lock = threading.Lock()

    def produce(self, topic: str, value: bytes | None = None, key: bytes | None = None,
                headers: list[tuple[str, bytes]] | None = None, on_delivery: Any = None,
                partition: int | None = None) -> None:
        if self.refuse is not None:
            raise self.refuse
        if self.full:
            self.full -= 1
            raise BufferError("Local: Queue full")
        self.produced.append({"topic": topic, "value": value, "key": key, "headers": dict(headers or []),
                              "partition": partition})
        failure = self.failure
        with self._lock:
            self._reports.append(lambda: on_delivery(failure, None))

    def poll(self, timeout: float) -> int:
        time.sleep(0.002)
        if self.hold.is_set():
            return 0
        with self._lock:
            reports, self._reports = self._reports, []
        for report in reports:
            report()
        return len(reports)

    def flush(self, timeout: float) -> int:
        self.flushed.append(timeout)
        self.hold.clear()
        self.poll(0)
        return 0


class FakeConsumer:
    """The client's asyncio consumer: ``poll`` hands out what the test scripted, then nothing."""

    def __init__(self, config: dict[str, str], on_error: Callable[[Any], None], script: list[Any]) -> None:
        self.config, self.on_error, self.script = dict(config), on_error, script
        self.subscribed: list[str] = []
        self.committed: list[Any] = []
        self.commit_failure: Any = None
        self.closed = False

    async def subscribe(self, topics: list[str]) -> None:
        self.subscribed = list(topics)

    async def poll(self, _timeout: float) -> Any:
        await asyncio.sleep(0.001)
        if self.closed:
            raise RuntimeError("Consumer closed")
        if not self.script:
            return None
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(self)
        return item

    async def commit(self, message: Any = None, asynchronous: bool = True) -> None:
        assert asynchronous is False
        if self.commit_failure is not None:
            raise self.commit_failure
        self.committed.append(message)

    async def close(self) -> None:
        self.closed = True


class FakeAdmin:
    def __init__(self, config: dict[str, str], failure: Any = None, topics: int = 3) -> None:
        self.config, self.failure, self.topics_count = config, failure, topics
        self.timeouts: list[float] = []
        self.polls = 0

    def list_topics(self, timeout: float = -1) -> Any:
        self.timeouts.append(timeout)
        if self.failure is not None:
            raise self.failure
        return type("Metadata", (), {"topics": {f"t{n}": None for n in range(self.topics_count)}})()

    def poll(self, _timeout: float) -> int:
        self.polls += 1
        return 0


class Client:
    """What the three seams built during a test."""

    def __init__(self) -> None:
        self.producers: list[FakeProducer] = []
        self.consumers: list[FakeConsumer] = []
        self.admins: list[FakeAdmin] = []
        self.scripts: list[list[Any]] = []       # one script for each consumer, in the order they are built
        self.admin_failure: Any = None
        self.build_failure: Any = None

    def producer(self, config: dict[str, str], on_error: Callable[[Any], None]) -> FakeProducer:
        self.producers.append(FakeProducer(config, on_error))
        return self.producers[-1]

    def consumer(self, config: dict[str, str], on_error: Callable[[Any], None]) -> FakeConsumer:
        if self.build_failure is not None:
            raise self.build_failure
        script = self.scripts.pop(0) if self.scripts else []
        self.consumers.append(FakeConsumer(config, on_error, script))
        return self.consumers[-1]

    def admin(self, config: dict[str, str]) -> FakeAdmin:
        if self.build_failure is not None:
            raise self.build_failure
        self.admins.append(FakeAdmin(config, self.admin_failure))
        return self.admins[-1]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Client:
    built = Client()
    set_attribute(monkeypatch, kafka, "_new_producer", built.producer)
    set_attribute(monkeypatch, kafka, "_new_consumer", built.consumer)
    set_attribute(monkeypatch, kafka, "_new_admin", built.admin)
    # a limiter of its own: what one test wrote does not hold a line of the next one back
    set_attribute(monkeypatch, kafka, "repeats", kafka.Repeats())
    # the pauses of a real client, shortened to a test's time
    set_attribute(monkeypatch, kafka, "INITIAL_FAILURE_BACKOFF_MS", 1)
    set_attribute(monkeypatch, kafka, "SHUTDOWN_GRACE_S", 2)
    return built


@pytest.fixture
def settings() -> Iterator[Callable[[dict[str, Any]], None]]:
    """Application settings for the length of a test, on the shared configuration."""
    keys: list[str] = []

    def apply(values: dict[str, Any]) -> None:
        for key, value in values.items():
            app_config().set(key, value)
            keys.append(key)

    yield apply
    for key in keys:
        app_config().set(key, None)


@pytest_asyncio.fixture
async def runtime(client: Client, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """A runtime of its own in place of the module's, shut down when the test ends."""
    fresh = kafka.Runtime()
    set_attribute(monkeypatch, kafka, "runtime", fresh)
    yield fresh
    await fresh.shutdown()
    # a route's workers are bound to the event loop of the test that first called it
    await default_registry.bus.close()


async def _until(condition: Callable[[], bool], seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not come true in time"
        await asyncio.sleep(0.005)


def _adapter(tmp_path: Path, text: str) -> str:
    path = tmp_path / "kafka-flow-adapter.yaml"
    path.write_text(text, encoding="utf-8")
    return f"file:{path}"


# the functions a binding of these tests names; each test reads what its own records left
SEEN: list[dict[str, Any]] = []
ANSWERS: dict[str, list[int]] = {}


@preload(route="kafka.test.intake", instances=5)
async def _intake(headers: dict[str, str], body: Any) -> Any:
    trace = get_trace()
    SEEN.append({"headers": headers, "body": body, "trace": trace})
    marker = body["header"].get("test", "")
    queue = ANSWERS.get(marker)
    status = queue.pop(0) if queue else 200
    if status >= 400:
        raise AppException(status, "the function refuses")
    return {"ok": True}


@preload(route="kafka.test.other", instances=5)
async def _other(headers: dict[str, str], body: Any) -> Any:
    SEEN.append({"headers": headers, "body": body, "trace": get_trace(), "other": True})
    return None


def _seen(marker: str) -> list[dict[str, Any]]:
    return [seen for seen in SEEN if seen["body"]["header"].get("test") == marker]


# --- the publisher ------------------------------------------------------------------------


async def test_the_publisher_hands_a_record_over_and_reports_its_delivery(client: Client) -> None:
    publisher = kafka.Publisher({"bootstrap.servers": "b:9092"})
    try:
        reported: list[str | None] = []
        record = kafka.OutboundRecord(topic="t", value=b"v", headers={"type": b"question"}, partition=2,
                                      key=b"k")
        await publisher.publish(record, reported.append)
        await _until(lambda: reported == [None])
        assert client.producers[0].produced == [
            {"topic": "t", "value": b"v", "key": b"k", "headers": {"type": b"question"}, "partition": 2}]
        # a record without a partition leaves the choice to the client's partitioner
        await publisher.publish(kafka.OutboundRecord(topic="t", value=None), None)
        assert client.producers[0].produced[1]["partition"] is None
    finally:
        await publisher.close()
    assert client.producers[0].config == {"bootstrap.servers": "b:9092"}


async def test_a_delivery_that_fails_is_logged_once_and_reported(
        client: Client, caplog: pytest.LogCaptureFixture) -> None:
    publisher = kafka.Publisher({})
    try:
        client.producers[0].failure = _error(confluent_kafka.KafkaError._MSG_TIMED_OUT,
                                             "Local: Message timed out")
        reported: list[str | None] = []
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await publisher.publish(kafka.OutboundRecord(topic="orders", value=b"v"), reported.append)
            await _until(lambda: bool(reported))
            # a caller that gave no callback: the line is still written
            await publisher.publish(kafka.OutboundRecord(topic="orders", value=b"v"), None)
            await _until(lambda: len([r for r in caplog.records if "delivery to orders failed" in r.message]) == 2)
        assert reported == ["Local: Message timed out"]
        with pytest.raises(kafka.DeliveryFailed, match="Message timed out"):
            await publisher.publish_confirmed(kafka.OutboundRecord(topic="orders", value=b"v"), 2000)
    finally:
        await publisher.close()


async def test_a_full_queue_is_asked_again_and_then_refused(
        client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    publisher = kafka.Publisher({})
    try:
        client.producers[0].full = 3
        await publisher.publish(kafka.OutboundRecord(topic="t", value=b"v"), None)
        assert len(client.producers[0].produced) == 1
        set_attribute(monkeypatch, kafka, "QUEUE_WAIT_S", 0.1)
        client.producers[0].full = 10_000
        with pytest.raises(AppException) as refused:
            await publisher.publish(kafka.OutboundRecord(topic="t", value=b"v"), None)
        assert refused.value.status == 503
        assert "queue is full" in refused.value.message
        client.producers[0].full = 0
        client.producers[0].refuse = confluent_kafka.KafkaException(
            _error(confluent_kafka.KafkaError.MSG_SIZE_TOO_LARGE, "Broker: Message size too large"))
        with pytest.raises(AppException) as refused:
            await publisher.publish(kafka.OutboundRecord(topic="t", value=b"v"), None)
        assert (refused.value.status, refused.value.message) == (
            500, "Kafka client refused the record - Broker: Message size too large")
    finally:
        client.producers[0].refuse = None
        await publisher.close()


async def test_a_confirmed_publish_waits_for_the_report_and_no_longer(client: Client) -> None:
    publisher = kafka.Publisher({})
    try:
        client.producers[0].hold.set()
        with pytest.raises(TimeoutError):
            await publisher.publish_confirmed(kafka.OutboundRecord(topic="t", value=b"v"), 50)
        client.producers[0].hold.clear()
        await publisher.publish_confirmed(kafka.OutboundRecord(topic="t", value=b"v"), 2000)
    finally:
        await publisher.close()


async def test_closing_the_publisher_delivers_what_is_queued(
        client: Client, caplog: pytest.LogCaptureFixture) -> None:
    publisher = kafka.Publisher({})
    client.producers[0].hold.set()
    reported: list[str | None] = []
    await publisher.publish(kafka.OutboundRecord(topic="t", value=b"v"), reported.append)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        await publisher.close()
        await publisher.close()   # a second close does nothing
    await _until(lambda: reported == [None])
    assert client.producers[0].flushed == [2]
    assert [r.message for r in caplog.records] == ["Kafka producer closed - buffered records delivered"]
    with pytest.raises(AppException) as refused:
        await publisher.publish(kafka.OutboundRecord(topic="t", value=b"v"), None)
    assert (refused.value.status, refused.value.message) == (503, "Kafka producer is closed")


async def test_an_error_of_the_producers_own_is_a_line(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    publisher = kafka.Publisher({})
    try:
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            client.producers[0].on_error(_error(confluent_kafka.KafkaError._ALL_BROKERS_DOWN,
                                                "1/1 brokers are down"))
        assert [r.message for r in caplog.records] == ["Kafka producer reports an error - 1/1 brokers are down"]
    finally:
        await publisher.close()


# --- simple.kafka.notification ------------------------------------------------------------


async def test_the_notification_answers_when_the_broker_has_acknowledged(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None]) -> None:
    await runtime.start()
    producer = client.producers[0]
    producer.hold.set()
    po = PostOffice(registry=default_registry)
    with trace_context(TRACE, "POST /api/ask", my_correlation_id="txn-9", span_id=SPAN):
        call = asyncio.ensure_future(po.request(
            kafka.NOTIFICATION_ROUTE, {"type": "question", "id": 7},
            headers={"topic": "ask-person", "type": "question"}, timeout_ms=5000))
        await _until(lambda: len(producer.produced) == 1)
        await asyncio.sleep(0.05)
        assert not call.done(), "answered before the broker acknowledged"
        producer.hold.clear()
        reply = await call
    assert reply.get_status() == 200
    assert reply.body is None
    sent = producer.produced[0]
    assert sent["topic"] == "ask-person"
    assert sent["value"] == b'{"type":"question","id":7}'
    assert sent["headers"]["type"] == b"question"
    assert sent["headers"]["cid"] == b"txn-9"
    # the traceparent is this function's own span on the caller's trace, never the caller's span
    trace_id, span_id = kafka.parse_traceparent(sent["headers"]["traceparent"].decode())
    assert trace_id == TRACE
    assert span_id != SPAN
    assert set(sent["headers"]) == {"type", "cid", "traceparent"}


async def test_the_notification_answers_a_failed_delivery_as_an_error(client: Client, runtime: Any) -> None:
    await runtime.start()
    client.producers[0].failure = _error(confluent_kafka.KafkaError.TOPIC_AUTHORIZATION_FAILED,
                                         "Broker: Topic authorization failed")
    reply = await PostOffice(registry=default_registry).request(
        kafka.NOTIFICATION_ROUTE, b"bytes", headers={"topic": "orders"}, timeout_ms=5000)
    assert reply.get_status() == 500
    assert reply.body == "Kafka delivery failed - Broker: Topic authorization failed"
    assert client.producers[0].produced[0]["value"] == b"bytes"


async def test_the_notification_refuses_what_the_caller_got_wrong(client: Client, runtime: Any) -> None:
    await runtime.start()
    po = PostOffice(registry=default_registry)
    reply = await po.request(kafka.NOTIFICATION_ROUTE, {"a": 1}, headers={"type": "question"})
    assert (reply.get_status(), reply.body) == (400, "Missing 'topic' header")
    reply = await po.request(kafka.NOTIFICATION_ROUTE, "text", headers={"topic": "t"})
    assert (reply.get_status(), reply.body) == (400, "body must be bytes, a map or a list")
    assert client.producers[0].produced == []


async def test_the_notification_says_that_the_producer_is_disabled(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None]) -> None:
    settings({"kafka.producer.enabled": "false"})
    await runtime.start()
    assert client.producers == []
    po = PostOffice(registry=default_registry)
    reply = await po.request(kafka.NOTIFICATION_ROUTE, {"a": 1}, headers={"topic": "t"})
    assert (reply.get_status(), reply.body) == (
        500, "Kafka producer is disabled (kafka.producer.enabled=false); cannot publish")
    # what the caller got wrong is said first
    reply = await po.request(kafka.NOTIFICATION_ROUTE, {"a": 1}, headers={})
    assert (reply.get_status(), reply.body) == (400, "Missing 'topic' header")


async def test_the_notification_before_the_start_says_so(client: Client, runtime: Any) -> None:
    reply = await PostOffice(registry=default_registry).request(
        kafka.NOTIFICATION_ROUTE, {"a": 1}, headers={"topic": "t"})
    assert (reply.get_status(), reply.body) == (503, "Kafka producer is not started")


async def test_a_notification_without_a_reply_address_is_published_and_not_answered(
        client: Client, runtime: Any) -> None:
    await runtime.start()
    event = EventEnvelope(to=kafka.NOTIFICATION_ROUTE, headers={"topic": "notify-person"}, body=[1, 2])
    assert default_registry.send_event(event)
    await _until(lambda: len(client.producers[0].produced) == 1)
    assert client.producers[0].produced[0]["value"] == b"[1,2]"
    assert client.producers[0].produced[0]["headers"] == {}


def test_the_functions_are_registered_as_the_engines_register_them() -> None:
    notification = default_registry.get(kafka.NOTIFICATION_ROUTE)
    health = default_registry.get(kafka.HEALTH_ROUTE)
    assert notification is not None
    assert health is not None
    assert (notification.instances, notification.interceptor, notification.private) == (5, True, False)
    assert (health.instances, health.private) == (5, True)


# --- a binding's consumer -----------------------------------------------------------------

# what the client reports once, as a consumer error, when the broker does not offer the consumer protocol:
# the code of a fatal error with its flag not set - read on a broker with the protocol switched off
_NO_CONSUMER_PROTOCOL = ("Fatal error: Broker: API version not supported: ConsumerGroupHeartbeat fatal error: "
                         "Broker: API version not supported")

ADAPTER = """
consumer:
  - topic: 'ask-person'
    group: 'inbox-dashboard'
    serializer: 'json'
    ttl: '2s'
    dlq-topic: 'ask-person-dlq'
    flows:
      - 'input.header.type(question) -> task://kafka.test.intake'
      - 'default -> task://kafka.test.other'
"""


def _question(marker: str, offset: int = 7, traceparent: bool = True) -> FakeMessage:
    headers: list[tuple[str, bytes | None]] = [("type", b"question"), ("test", marker.encode())]
    if traceparent:
        headers += [("traceparent", f"00-{TRACE}-{SPAN}-01".encode()), ("cid", b"c-1")]
    return FakeMessage("ask-person", b'{"type":"question","id":7}', headers, key=b"k-1", offset=offset)


async def test_a_record_reaches_its_function_and_is_committed_after_it(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    marker = uuid.uuid4().hex
    message = _question(marker)
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        await runtime.start()
        consumer = client.consumers[0]
        await _until(lambda: consumer.committed == [message])
    seen = _seen(marker)
    assert len(seen) == 1
    assert seen[0]["body"] == {
        "header": {"type": "question", "test": marker, "traceparent": f"00-{TRACE}-{SPAN}-01", "cid": "c-1"},
        "metadata": {"topic": "ask-person", "partition": 0, "offset": 7, "timestamp": 1766534400000,
                     "key": "k-1"},
        "body": {"type": "question", "id": 7}}
    # the call continues the publisher's trace as a child of its span, under the record's correlation id
    trace = seen[0]["trace"]
    assert trace.trace_id == TRACE
    assert trace.trace_path == "KAFKA /ask-person"
    assert trace.parent_span_id == SPAN
    assert seen[0]["headers"]["my_correlation_id"] == "c-1"
    assert consumer.subscribed == ["ask-person"]
    assert consumer.config["group.id"] == "inbox-dashboard"
    assert consumer.config["enable.auto.commit"] == "false"
    assert consumer.config["group.protocol"] == "consumer"
    assert consumer.config["max.poll.interval.ms"] == "300000"
    assert ("Kafka flow adapter binding: topic 'ask-person' -> second-level routing (1 rules + default) "
            "(consumer group 'inbox-dashboard', serializer 'json', task ttl 2s, dlq-topic 'ask-person-dlq')"
            ) in [r.message for r in caplog.records]


async def test_a_record_without_a_traceparent_starts_a_trace(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    marker = uuid.uuid4().hex
    first, second = _question(marker, 1, traceparent=False), _question(marker, 2, traceparent=False)
    client.scripts.append([first, second])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    await runtime.start()
    await _until(lambda: client.consumers[0].committed == [first, second])
    traces = [seen["trace"] for seen in _seen(marker)]
    assert all(len(trace.trace_id) == 32 and trace.parent_span_id is None for trace in traces)
    assert traces[0].trace_id != traces[1].trace_id
    cids = [seen["headers"]["my_correlation_id"] for seen in _seen(marker)]
    assert all(len(cid) == 32 for cid in cids)
    assert cids[0] != cids[1]


async def test_the_default_rule_takes_what_no_rule_matches(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    marker = uuid.uuid4().hex
    message = FakeMessage("ask-person", b"not json", [("type", b"answer"), ("test", marker.encode())])
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    await runtime.start()
    await _until(lambda: client.consumers[0].committed == [message])
    seen = _seen(marker)
    assert [s.get("other") for s in seen] == [True]
    assert seen[0]["body"]["body"] == b"not json"
    assert "key" not in seen[0]["body"]["metadata"]


async def test_a_failure_is_retried_and_then_dead_lettered_before_the_commit(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    marker = uuid.uuid4().hex
    ANSWERS[marker] = [500, 503, 422]
    message = _question(marker)
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER), "kafka.flow.max.retries": 2,
              "kafka.flow.retry.backoff.ms": 1, "kafka.dlq.timeout.ms": 1500})
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await runtime.start()
        await _until(lambda: client.consumers[0].committed == [message])
    assert len(_seen(marker)) == 3
    letters = client.producers[0].produced
    assert len(letters) == 1
    assert letters[0]["topic"] == "ask-person-dlq"
    assert letters[0]["key"] == b"k-1"
    assert letters[0]["value"] == b'{"type":"question","id":7}'
    assert letters[0]["headers"] == {
        "type": b"question", "test": marker.encode(), "traceparent": f"00-{TRACE}-{SPAN}-01".encode(),
        "cid": b"c-1", "dlq.origin.topic": b"ask-person",
        "dlq.error": b"task 'kafka.test.intake' returned status 422"}
    lines = [r.message for r in caplog.records]
    assert "task 'kafka.test.intake' failed for a 'ask-person' message (attempt 1/2); retrying - " \
           "task 'kafka.test.intake' returned status 500" in lines
    assert "'ask-person' offset 7 is on the dead-letter topic ask-person-dlq" in lines
    # a function's own refusal text is in no line of the adapter and in no header of the dead letter
    assert not any("the function refuses" in line for line in lines)


async def test_a_function_that_does_not_answer_in_time_is_a_failure(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    @preload(route="kafka.test.slow", instances=2)
    async def _slow(_headers: dict[str, str], _body: Any) -> Any:
        await asyncio.sleep(0.6)

    message = FakeMessage("slow-topic", b"x", [])
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, (
        "consumer:\n  - topic: 'slow-topic'\n    ttl: '100ms'\n    dlq-topic: 'slow-dlq'\n"
        "    flows: ['default -> task://kafka.test.slow']\n")), "kafka.flow.max.retries": 0})
    await runtime.start()
    await _until(lambda: client.consumers[0].committed == [message])
    assert client.producers[0].produced[0]["headers"]["dlq.error"] == b"task 'kafka.test.slow' returned status 408"
    assert client.consumers[0].config["max.poll.interval.ms"] == "300000"


async def test_a_failure_without_a_dead_letter_topic_is_dropped_loudly(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    marker = uuid.uuid4().hex
    ANSWERS[marker] = [500]
    message = _question(marker, offset=11)
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, (
        "consumer:\n  - topic: 'ask-person'\n    flows: ['default -> task://kafka.test.intake']\n")),
        "kafka.flow.max.retries": 0})
    with caplog.at_level(logging.ERROR, logger=LOGGER):
        await runtime.start()
        await _until(lambda: client.consumers[0].committed == [message])
    assert client.producers[0].produced == []
    assert [r.message for r in caplog.records] == [(
        "DATA LOSS: no dlq-topic configured; dropping 'ask-person' offset 11 after a failure (set dlq-topic "
        "to retain failed messages) - task 'kafka.test.intake' returned status 500")]


async def test_a_commit_that_fails_is_a_line_and_the_binding_goes_on(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    marker = uuid.uuid4().hex
    first, second = _question(marker, 1), _question(marker, 2)

    def fail_commits(consumer: FakeConsumer) -> FakeMessage:
        consumer.commit_failure = confluent_kafka.KafkaException(
            _error(confluent_kafka.KafkaError.REBALANCE_IN_PROGRESS, "Broker: Group rebalance in progress"))
        return first

    def mend_commits(consumer: FakeConsumer) -> FakeMessage:
        consumer.commit_failure = None
        return second

    client.scripts.append([fail_commits, mend_commits])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await runtime.start()
        await _until(lambda: client.consumers[0].committed == [second])
    assert len(_seen(marker)) == 2
    assert "Offset commit for ask-person failed; records will redeliver - Broker: Group rebalance in progress" \
        in [r.message for r in caplog.records]


async def test_auto_falls_back_to_the_classic_protocol_once(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    marker = uuid.uuid4().hex
    refused = _error(kafka.ERR_FATAL, _NO_CONSUMER_PROTOCOL)
    message = _question(marker)
    client.scripts.append([FakeMessage("ask-person", None, error=refused)])
    client.scripts.append([confluent_kafka.KafkaException(refused)])
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await runtime.start()
        await _until(lambda: len(client.consumers) == 3 and client.consumers[2].committed == [message])
    first, second, third = client.consumers
    assert (first.config["group.protocol"], first.closed) == ("consumer", True)
    assert (second.config["group.protocol"], second.subscribed) == ("classic", ["ask-person"])
    # the same refusal a second time is a fault like any other: a pause and a new consumer, still classic
    assert (second.closed, third.config["group.protocol"]) == (True, "classic")
    lines = [r.message for r in caplog.records]
    assert sum("group.protocol=auto resolved to classic for topic 'ask-person'" in line for line in lines) == 1
    assert sum("caught an error (failure #1)" in line for line in lines) == 1


async def test_a_protocol_the_template_names_is_not_changed(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    template = tmp_path / "consumer.properties"
    template.write_text("bootstrap.servers=b:9092\ngroup.protocol=consumer\nkey.deserializer=x.Y\n", encoding="utf-8")
    refused = _error(kafka.ERR_FATAL, _NO_CONSUMER_PROTOCOL)
    client.scripts.append([FakeMessage("ask-person", None, error=refused)])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER),
              "kafka.consumer.properties": f"file:{template}"})
    await runtime.start()
    await _until(lambda: len(client.consumers) == 2)
    assert [consumer.config["group.protocol"] for consumer in client.consumers] == ["consumer", "consumer"]
    assert client.consumers[0].config["bootstrap.servers"] == "b:9092"
    assert "key.deserializer" not in client.consumers[0].config


async def test_the_clients_errors_are_told_apart(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    marker = uuid.uuid4().hex
    message = _question(marker)

    def report_on_its_own(consumer: FakeConsumer) -> None:
        consumer.on_error(_error(confluent_kafka.KafkaError._ALL_BROKERS_DOWN, "1/1 brokers are down"))

    client.scripts.append([
        report_on_its_own,
        FakeMessage("ask-person", None, error=_error(confluent_kafka.KafkaError.REQUEST_TIMED_OUT,
                                                     "Broker: Request timed out", retriable=True)),
        FakeMessage("ask-person", None, error=_error(confluent_kafka.KafkaError.TOPIC_AUTHORIZATION_FAILED,
                                                     "Broker: Topic authorization failed")),
        RuntimeError("an error of another kind"),
        message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await runtime.start()
        await _until(lambda: client.consumers[0].committed == [message])
    assert len(client.consumers) == 1, "no error of these gives the binding a new consumer"
    lines = [(r.levelname, r.message) for r in caplog.records]
    assert ("WARNING", "Kafka client error on ask-person; the client retries - 1/1 brokers are down") in lines
    assert ("WARNING", "Kafka client error on ask-person; the client retries - Broker: Request timed out") in lines
    paused = "Kafka flow consumer for ask-person caught an error (failure #%d); pausing %d ms before it continues - "
    assert ("ERROR", paused % (1, 1) + "Broker: Topic authorization failed") in lines
    assert ("ERROR", paused % (2, 2) + "an error of another kind") in lines


async def test_a_fatal_error_gives_the_binding_a_new_consumer(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    marker = uuid.uuid4().hex
    message = _question(marker)
    client.scripts.append([confluent_kafka.KafkaException(
        _error(confluent_kafka.KafkaError._FATAL, "Fatal error: the client cannot go on", fatal=True))])
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER)})
    await runtime.start()
    await _until(lambda: len(client.consumers) == 2 and client.consumers[1].committed == [message])
    assert client.consumers[0].closed
    assert client.consumers[1].config == client.consumers[0].config


async def test_the_shutdown_closes_the_consumers_and_then_the_producer(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, (
        "consumer:\n  - topic: 'a'\n    flows: ['default -> task://kafka.test.other']\n"
        "  - topic: 'b'\n    group: 'g'\n    flows: ['default -> task://kafka.test.other']\n"))})
    await runtime.start()
    assert [consumer.subscribed for consumer in client.consumers] == [["a"], ["b"]]
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        await runtime.shutdown()
        await runtime.shutdown()   # a second shutdown finds nothing to close
    assert all(consumer.closed for consumer in client.consumers)
    assert [r.message for r in caplog.records] == [
        "Kafka flow consumer for a closed - left group kafka-flow-adapter.a",
        "Kafka flow consumer for b closed - left group g",
        "Kafka producer closed - buffered records delivered"]


async def test_a_record_in_work_at_the_shutdown_is_not_committed(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    marker = uuid.uuid4().hex
    ANSWERS[marker] = [500] * 50
    message = _question(marker)
    client.scripts.append([message])
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER), "kafka.flow.retry.backoff.ms": 60000})
    await runtime.start()
    await _until(lambda: len(_seen(marker)) == 1)
    await runtime.shutdown()
    assert client.consumers[0].committed == []
    assert client.consumers[0].closed
    assert client.producers[0].produced == []


# --- the start ------------------------------------------------------------------------------

_WHOLE_FROM_0 = " must be a whole number from 0 to 2147483647"
_STANDARD_HEADERS = " is not served by version 1 of this extension - the headers are 'cid' and 'traceparent'"


@pytest.mark.parametrize(("values", "refusal"), [
    ({"kafka.producer.enabled": "maybe"}, "kafka.producer.enabled must be true or false"),
    ({"kafka.consumer.enabled": "0"}, "kafka.consumer.enabled must be true or false"),
    ({"kafka.flow.max.retries": "-1"}, f"kafka.flow.max.retries{_WHOLE_FROM_0}"),
    ({"kafka.flow.retry.backoff.ms": "soon"}, f"kafka.flow.retry.backoff.ms{_WHOLE_FROM_0}"),
    ({"kafka.dlq.timeout.ms": 0}, "kafka.dlq.timeout.ms must be a whole number from 1 to 2147483647"),
    ({"kafka.trace.id.header": "x-trace-id"}, f"kafka.trace.id.header{_STANDARD_HEADERS}"),
    ({"kafka.correlation.id.header": "x-cid"}, f"kafka.correlation.id.header{_STANDARD_HEADERS}"),
    ({"kafka.traceparent.header": "x-tp"}, f"kafka.traceparent.header{_STANDARD_HEADERS}"),
    ({"yaml.kafka.flow.adapter": "file:/no/such/kafka-flow-adapter.yaml"},
     "Kafka flow adapter configuration not found - file:/no/such/kafka-flow-adapter.yaml"),
    ({"kafka.producer.properties": "file:/no/such/producer.properties"},
     "No Kafka client config found at any of: file:/no/such/producer.properties"),
])
async def test_a_setting_that_cannot_be_used_stops_the_start_by_its_name(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None],
        values: dict[str, Any], refusal: str) -> None:
    settings(values)
    with pytest.raises(kafka.KafkaConfigError) as refused:
        await runtime.start()
    assert str(refused.value) == refusal
    assert client.consumers == []


async def test_an_adapter_file_that_cannot_be_used_opens_no_client(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, (
        "consumer:\n  - topic: 'a'\n    flows: ['default -> task://kafka.test.other']\n"
        "  - topic: 'b'\n    flows: ['default -> task://kafka.test.not.registered']\n"))})
    with pytest.raises(kafka.KafkaConfigError) as refused:
        await runtime.start()
    assert str(refused.value) == "consumer[1] (topic 'b') references unknown task route 'kafka.test.not.registered'"
    assert (client.producers, client.consumers) == ([], [])


async def test_the_adapter_files_references_are_resolved(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    settings({"kafka.test.topic": "from-a-setting", "yaml.kafka.flow.adapter": _adapter(tmp_path, (
        "consumer:\n  - topic: '${kafka.test.topic}'\n    group: '${kafka.test.group:fallback-group}'\n"
        "    flows: ['default -> task://kafka.test.other']\n"))})
    await runtime.start()
    assert client.consumers[0].subscribed == ["from-a-setting"]
    assert client.consumers[0].config["group.id"] == "fallback-group"


async def test_the_switches(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    adapter = _adapter(tmp_path, "consumer:\n  - topic: 'a'\n    flows: ['default -> task://kafka.test.other']\n")
    settings({"yaml.kafka.flow.adapter": adapter, "kafka.consumer.enabled": "FALSE"})
    await runtime.start()
    assert (len(client.producers), client.consumers) == (1, [])
    await runtime.shutdown()
    # a consumer without a producer: a binding that needs no dead-letter topic starts
    settings({"kafka.consumer.enabled": "true", "kafka.producer.enabled": "false"})
    await runtime.start()
    assert (len(client.producers), len(client.consumers)) == (1, 1)
    await runtime.shutdown()
    # both off: nothing is read and nothing is opened
    settings({"kafka.consumer.enabled": "false", "yaml.kafka.flow.adapter": "file:/no/such/file.yaml"})
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await runtime.start()
    assert (len(client.producers), len(client.consumers)) == (1, 1)
    assert [r.message for r in caplog.records] == [
        "kafka.producer.enabled and kafka.consumer.enabled are both false - Minimalist Kafka is inert"]


async def test_a_dead_letter_topic_needs_the_producer(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    settings({"yaml.kafka.flow.adapter": _adapter(tmp_path, ADAPTER), "kafka.producer.enabled": "false"})
    with pytest.raises(kafka.KafkaConfigError, match="declares 'dlq-topic' but the Kafka producer is disabled"):
        await runtime.start()


async def test_a_start_that_fails_stops_the_application(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None],
        caplog: pytest.LogCaptureFixture) -> None:
    settings({"kafka.flow.max.retries": "many"})
    with caplog.at_level(logging.ERROR, logger=LOGGER), pytest.raises(SystemExit) as stopped:
        await kafka._boot()
    assert stopped.value.code == 1
    assert [r.message for r in caplog.records] == [
        "Minimalist Kafka cannot start - kafka.flow.max.retries must be a whole number from 0 to 2147483647"]


async def test_the_templates_this_module_carries(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_AUTO_OFFSET_RESET", "KAFKA_GROUP_PROTOCOL",
                 "KAFKA_ENABLE_IDEMPOTENCE", "KAFKA_LINGER_MS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker-1:9092,broker-2:9092")
    settings({"yaml.kafka.flow.adapter": _adapter(
        tmp_path, "consumer:\n  - topic: 'a'\n    flows: ['default -> task://kafka.test.other']\n")})
    await runtime.start()
    assert client.producers[0].config == {
        "bootstrap.servers": "broker-1:9092,broker-2:9092", "acks": "all", "enable.idempotence": "true",
        "linger.ms": "0", "partitioner": "murmur2_random"}
    assert client.consumers[0].config == {
        "bootstrap.servers": "broker-1:9092,broker-2:9092", "auto.offset.reset": "earliest",
        "group.protocol": "consumer", "group.id": "kafka-flow-adapter.a", "enable.auto.commit": "false",
        "max.poll.interval.ms": "300000"}


async def test_a_template_in_the_resources_folder_and_a_chain_of_locations(tmp_path: Path) -> None:
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "kafka-consumer.yml").write_text("bootstrap:\n  servers: 'yaml-broker:9092'\n", encoding="utf-8")
    config = AppConfig(argv=[], app_dir=str(tmp_path))
    assert kafka.load_template(config, kafka.CONSUMER_TEMPLATE, "kafka-consumer",
                               kafka.EMBEDDED_CONSUMER_TEMPLATE) == {"bootstrap.servers": "yaml-broker:9092"}
    # a properties file of the same name comes first
    (resources / "kafka-consumer.properties").write_text("bootstrap.servers=props-broker:9092\n", encoding="utf-8")
    assert kafka.load_template(config, kafka.CONSUMER_TEMPLATE, "kafka-consumer",
                               kafka.EMBEDDED_CONSUMER_TEMPLATE) == {"bootstrap.servers": "props-broker:9092"}
    # locations the application names are a chain: the first that leads to a file
    config.set(kafka.CONSUMER_TEMPLATE, "file:/no/such/a.properties, classpath:/kafka-consumer.yml")
    assert kafka.load_template(config, kafka.CONSUMER_TEMPLATE, "kafka-consumer",
                               kafka.EMBEDDED_CONSUMER_TEMPLATE) == {"bootstrap.servers": "yaml-broker:9092"}


def test_the_samples_are_what_the_extension_uses(tmp_path: Path) -> None:
    """The two sample templates are the templates the module carries, and the sample adapter file loads."""
    sample = _EXTENSION.parent / "sample"
    config = AppConfig(argv=[], app_dir=str(tmp_path))
    for name, embedded in (("kafka-consumer.properties", kafka.EMBEDDED_CONSUMER_TEMPLATE),
                           ("kafka-producer.properties", kafka.EMBEDDED_PRODUCER_TEMPLATE)):
        text = (sample / name).read_text(encoding="utf-8")
        assert kafka.parse_template(text, False, config.resolve_property) == kafka.parse_template(
            embedded, False, config.resolve_property)
        assert [line for line in text.splitlines() if line and not line.startswith("#")] == embedded.splitlines()
    bindings = kafka.load_bindings(load_yaml((sample / "kafka-flow-adapter.yaml").read_text(encoding="utf-8")),
                                   ["inbox.intake", "inbox.other"])
    assert [(b.topic, b.group, b.json_serializer, b.ttl_ms, b.dlq_topic) for b in bindings] == [
        ("ask-person", "inbox-dashboard", True, 30000, "ask-person-dlq")]


@pytest.mark.parametrize(("line", "said"), [
    ("request.timeout.millis=30000", 'No such configuration property: "request.timeout.millis"'),
    ("ssl.truststore.location=/etc/trust.jks", "Java TrustStores are not supported, use `ssl.ca.location`"),
])
async def test_a_template_key_the_client_does_not_know_stops_the_start(
        monkeypatch: pytest.MonkeyPatch, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture, line: str, said: str) -> None:
    """The client itself: a key that it has no setting for, and that the extension does not leave out, is
    the client's to refuse - by its name, or for a Java trust store with what to use in its place."""
    template = tmp_path / "consumer.properties"
    template.write_text(f"bootstrap.servers=127.0.0.1:{_closed_port()}\n{line}\n", encoding="utf-8")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", f"127.0.0.1:{_closed_port()}")
    set_attribute(monkeypatch, kafka, "SHUTDOWN_GRACE_S", 1)
    settings({"kafka.consumer.properties": f"file:{template}", "yaml.kafka.flow.adapter": _adapter(
        tmp_path, "consumer:\n  - topic: 'a'\n    flows: ['default -> task://kafka.test.other']\n")})
    set_attribute(monkeypatch, kafka, "runtime", kafka.Runtime())
    with caplog.at_level(logging.ERROR, logger=LOGGER), pytest.raises(SystemExit):
        await kafka._boot()
    lines = [r.message for r in caplog.records if r.message.startswith("Minimalist Kafka cannot start - ")]
    assert len(lines) == 1
    assert said in lines[0]
    assert "/etc/trust.jks" not in lines[0]
    assert kafka.runtime.publisher is None, "the producer that was started is closed again"


# --- the health function ------------------------------------------------------------------


async def _health(kind: str | None) -> EventEnvelope:
    headers = {} if kind is None else {"type": kind}
    return await PostOffice(registry=default_registry).request(kafka.HEALTH_ROUTE, headers=headers)


async def test_the_health_function_speaks_the_engines_contract(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    template = tmp_path / "consumer.properties"
    template.write_text("bootstrap.servers=b1:9092,b2:9092\ngroup.protocol=auto\nsecurity.protocol=SSL\n"
                        "enable.ssl.certificate.verification=false\nauto.offset.reset=earliest\n",
                        encoding="utf-8")
    settings({"kafka.consumer.properties": f"file:{template}", "kafka.health.startup.grace": "0s",
              "kafka.health.timeout": "2s"})
    reply = await _health("info")
    assert (reply.get_status(), reply.body) == (200, {"service": "kafka", "href": "b1:9092,b2:9092"})
    reply = await _health("health")
    assert (reply.get_status(), reply.body) == (
        200, {"status": "Kafka cluster is reachable", "topics": 3, "href": "b1:9092,b2:9092"})
    # the probe is told how the cluster is reached and nothing else, so it joins no group; a template that
    # switches the verification of the server's certificate off gets a probe that does not verify either
    assert client.admins[0].config == {"bootstrap.servers": "b1:9092,b2:9092", "security.protocol": "SSL",
                                       "enable.ssl.certificate.verification": "false"}
    assert client.admins[0].timeouts == [2.0]
    reply = await _health("status")
    assert (reply.get_status(), reply.body) == (400, "type must be info or health")
    reply = await _health(None)
    assert reply.get_status() == 400
    # one client for the probes that follow, polled after each so that it hands its lines over
    await _health("health")
    assert len(client.admins) == 1
    assert client.admins[0].polls == 2


async def test_a_cluster_that_does_not_answer_is_down(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None]) -> None:
    settings({"kafka.health.startup.grace": "0s"})
    client.admin_failure = confluent_kafka.KafkaException(
        _error(confluent_kafka.KafkaError._TRANSPORT, "Failed to get metadata: Local: Broker transport failure"))
    reply = await _health("health")
    assert reply.get_status() == 503
    assert reply.body == {"code": 503, "text": "Kafka cluster is not reachable - Failed to get metadata: "
                                               "Local: Broker transport failure"}
    # the next probe builds its client again, so settings that changed are read
    client.admin_failure = None
    reply = await _health("health")
    assert reply.get_status() == 200
    assert len(client.admins) == 2


async def test_a_configuration_no_client_can_be_built_from_is_down(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None]) -> None:
    settings({"kafka.health.startup.grace": "0s"})
    client.build_failure = confluent_kafka.KafkaException(
        _error(confluent_kafka.KafkaError._INVALID_ARG, "No such configuration property"))
    reply = await _health("health")
    assert reply.get_status() == 503
    assert reply.body == {"code": 503,
                          "text": "Kafka client configuration is unusable - No such configuration property"}


async def test_the_health_function_answers_at_once_while_the_application_starts(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None]) -> None:
    settings({"kafka.health.startup.grace": "30s"})
    reply = await _health("health")
    assert (reply.get_status(), reply.body) == (200, {"status": "Kafka client is starting up"})
    # the probe ran aside: the next call reports what the cluster says
    await _until(lambda: runtime.health._ready)
    reply = await _health("health")
    assert reply.body["status"] == "Kafka cluster is reachable"
    assert len(client.admins) == 1


async def test_the_probe_of_an_application_that_only_produces_reads_the_producers_template(
        client: Client, runtime: Any, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    producer = tmp_path / "producer.properties"
    producer.write_text("bootstrap.servers=produce-only:9092\nacks=all\nsasl.mechanism=PLAIN\n", encoding="utf-8")
    settings({"kafka.consumer.enabled": "false", "kafka.producer.properties": f"file:{producer}",
              "kafka.consumer.properties": "file:/no/such/consumer.properties",
              "kafka.health.startup.grace": "0s"})
    reply = await _health("health")
    assert reply.get_status() == 200
    assert client.admins[0].config == {"bootstrap.servers": "produce-only:9092", "sasl.mechanism": "PLAIN"}


# --- the client's own lines ---------------------------------------------------------------


def test_a_line_that_repeats_is_written_once_in_a_window(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    now = [1000.0]
    set_attribute(monkeypatch, kafka.time, "monotonic", lambda: now[0])
    limiter = kafka.Repeats()
    refused = "b:9092/bootstrap: Connect to ipv4#127.0.0.1:9092 failed: Connection refused (after %dms in state CONNECT)"
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        limiter.log(logging.ERROR, refused % 0)
        for attempt in range(1, 40):
            now[0] += 0.05
            limiter.log(logging.ERROR, refused % (attempt % 3))   # the same kind: only its numbers differ
        limiter.log(logging.WARNING, "1/1 brokers are down")       # another kind is written at once
        now[0] += kafka.REPEAT_WINDOW_S
        limiter.log(logging.ERROR, refused % 2)
        limiter.log(logging.ERROR, refused % 0)
    assert [(r.levelname, r.message) for r in caplog.records] == [
        ("ERROR", refused % 0),
        ("WARNING", "1/1 brokers are down"),
        ("ERROR", refused % 2 + " (39 more of this kind in the last 30 s)")]
    # the kinds it remembers are bounded
    for kind in range(kafka.REPEAT_KINDS * 2):
        assert limiter.admit(f"kind {'x' * kind}") == 0
    assert len(limiter._kinds) <= kafka.REPEAT_KINDS


def test_the_clients_lines_are_written_as_the_application_writes_a_line(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    client_log = kafka.ClientLog(kafka.Repeats())
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        # how the client calls its logger: a level, a format and its three values
        client_log.log(logging.ERROR, "%s [%s] %s", "FAIL", "rdkafka#producer-1", "broker down, 100% of them")
        client_log.log(logging.INFO, "a line with a 100% sign and no values")
        client_log.log(logging.WARNING, "%s and %s", "one value too few")
    assert [(r.levelname, r.message) for r in caplog.records] == [
        ("ERROR", "FAIL [rdkafka#producer-1] broker down, 100% of them"),
        ("INFO", "a line with a 100% sign and no values"),
        ("WARNING", "%s and %s")]


async def test_the_clients_are_built_with_the_log_and_an_error_callback_of_their_kind(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The asyncio consumer runs a callback in the event loop and awaits it: one that is no coroutine
    fails every poll. Found on a broker that was down, where a stand-in for the client cannot show it."""
    built: list[dict[str, Any]] = []

    def capture(conf: dict[str, Any], **_extra: Any) -> None:
        built.append(conf)

    set_attribute(monkeypatch, kafka, "AIOConsumer", capture)
    set_attribute(monkeypatch, kafka.confluent_kafka, "Producer", capture)
    set_attribute(monkeypatch, kafka, "AdminClient", capture)
    seen: list[str] = []
    kafka._new_consumer({"group.id": "g"}, seen.append)
    kafka._new_producer({"acks": "all"}, seen.append)
    kafka._new_admin({"bootstrap.servers": "b:9092"})
    consumer, producer, admin = built
    assert inspect.iscoroutinefunction(consumer["error_cb"])
    await consumer["error_cb"]("from the consumer")
    assert not inspect.iscoroutinefunction(producer["error_cb"])
    producer["error_cb"]("from the producer")
    assert seen == ["from the consumer", "from the producer"]
    assert all(isinstance(conf["logger"], kafka.ClientLog) for conf in built)
    assert (consumer["group.id"], producer["acks"], admin["bootstrap.servers"]) == ("g", "all", "b:9092")
    assert "error_cb" not in admin


# --- the real client, with no broker ------------------------------------------------------


def _closed_port() -> int:
    """A local port that refuses a connection."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def test_a_binding_without_a_broker_keeps_polling_and_writes_few_lines(
        monkeypatch: pytest.MonkeyPatch, settings: Callable[[dict[str, Any]], None], tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    """The client itself, pointed at a port that refuses: it reports every attempt, a consumer about
    twenty times a second, and the binding neither fails on those reports nor passes them all on."""
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", f"127.0.0.1:{_closed_port()}")
    limiter = kafka.Repeats()
    set_attribute(monkeypatch, kafka, "repeats", limiter)
    set_attribute(monkeypatch, kafka, "_CLIENT_LOG", kafka.ClientLog(limiter))
    set_attribute(monkeypatch, kafka, "SHUTDOWN_GRACE_S", 2)
    settings({"yaml.kafka.flow.adapter": _adapter(
        tmp_path, "consumer:\n  - topic: 'no-broker'\n    flows: ['default -> task://kafka.test.other']\n")})
    offline = kafka.Runtime()
    set_attribute(monkeypatch, kafka, "runtime", offline)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        try:
            await offline.start()
            await asyncio.sleep(2.5)
        finally:
            await offline.shutdown()
            await default_registry.bus.close()
    lines = [r.message for r in caplog.records]
    assert not any("awaited" in line for line in lines), lines
    # the client retries by itself: the binding does not pause, and it closes without an error
    assert not any("caught an error" in line or "closed with an error" in line for line in lines), lines
    assert "Kafka flow consumer for no-broker closed - left group kafka-flow-adapter.no-broker" in lines
    refused = [line for line in lines if "Connection refused" in line or "brokers are down" in line]
    held = sum(count for _written, count in limiter._kinds.values())
    assert 1 <= len(refused) <= 12, refused
    assert held > len(refused), "the client was expected to repeat itself"


async def test_a_publish_without_a_broker_is_not_confirmed_and_the_close_says_what_is_left(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    set_attribute(monkeypatch, kafka, "SHUTDOWN_GRACE_S", 1)
    publisher = kafka.Publisher(kafka.producer_config({"bootstrap.servers": f"127.0.0.1:{_closed_port()}"}))
    try:
        with pytest.raises(TimeoutError):
            await publisher.publish_confirmed(
                kafka.OutboundRecord(topic="no-broker", value=b"v", headers={"type": b"question"}), 300)
    finally:
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await publisher.close()
    assert "Kafka producer closed after 1 s grace - 1 message(s) undelivered" in [r.message for r in caplog.records]


async def test_the_health_function_without_a_broker_says_that_the_cluster_is_down(
        monkeypatch: pytest.MonkeyPatch, settings: Callable[[dict[str, Any]], None]) -> None:
    port = _closed_port()
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", f"127.0.0.1:{port}")
    settings({"kafka.health.startup.grace": "0s", "kafka.health.timeout": "1s"})
    set_attribute(monkeypatch, kafka, "runtime", kafka.Runtime())
    try:
        reply = await _health("health")
        assert reply.get_status() == 503
        assert reply.body["code"] == 503
        assert reply.body["text"].startswith("Kafka cluster is not reachable - ")
        reply = await _health("info")
        assert reply.body == {"service": "kafka", "href": f"127.0.0.1:{port}"}
    finally:
        await default_registry.bus.close()


# --- a live broker ------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("KAFKA_TEST_SERVERS"),
    reason="a live broker: set KAFKA_TEST_SERVERS, e.g. 127.0.0.1:9092 for the kafka-standalone helper",
)
async def test_a_round_trip_on_a_live_broker(
        monkeypatch: pytest.MonkeyPatch, settings: Callable[[dict[str, Any]], None], tmp_path: Path) -> None:
    """A record published through ``simple.kafka.notification`` comes back through a binding to its
    function with its headers, its correlation id and its trace; one that its function refuses is on the
    dead-letter topic, which a second binding reads; and the health function sees the cluster. The topics
    are this run's own."""
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", os.environ["KAFKA_TEST_SERVERS"])
    run = uuid.uuid4().hex[:12]
    topic, dlq = f"mk-test-{run}", f"mk-test-{run}-dlq"
    marker, refused = f"ok-{run}", f"refused-{run}"
    ANSWERS[refused] = [500] * 10
    settings({
        "yaml.kafka.flow.adapter": _adapter(tmp_path, (
            f"consumer:\n  - topic: '{topic}'\n    group: 'mk-test-{run}'\n    serializer: 'json'\n"
            f"    ttl: '5s'\n    dlq-topic: '{dlq}'\n"
            "    flows:\n      - 'input.body.kind(question) -> task://kafka.test.intake'\n"
            "      - 'default -> task://kafka.test.other'\n"
            f"  - topic: '{dlq}'\n    group: 'mk-test-{run}-dlq'\n"
            "    flows: ['default -> task://kafka.test.other']\n")),
        "kafka.flow.max.retries": 1, "kafka.flow.retry.backoff.ms": 50, "kafka.health.startup.grace": "0s"})
    live = kafka.Runtime()
    set_attribute(monkeypatch, kafka, "runtime", live)
    try:
        await live.start()
        po = PostOffice(registry=default_registry)
        with trace_context(TRACE, "POST /api/live", my_correlation_id=f"cid-{run}", span_id=SPAN):
            for test in (marker, refused):
                reply = await po.request(
                    kafka.NOTIFICATION_ROUTE, {"kind": "question", "run": run},
                    headers={"topic": topic, "type": "question", "test": test}, timeout_ms=20000)
                assert reply.get_status() == 200, reply.body
        await _until(lambda: len(_seen(marker)) == 1 and len(_seen(refused)) == 3, seconds=60)
        seen = _seen(marker)[0]
        assert seen["body"]["body"] == {"kind": "question", "run": run}
        assert seen["body"]["header"]["type"] == "question"
        assert seen["body"]["header"]["cid"] == f"cid-{run}"
        assert seen["body"]["metadata"]["topic"] == topic
        assert seen["headers"]["my_correlation_id"] == f"cid-{run}"
        assert seen["trace"].trace_id == TRACE
        assert seen["trace"].trace_path == f"KAFKA /{topic}"
        assert seen["trace"].parent_span_id not in (None, SPAN)
        # the refused record: two attempts at its function, then the copy on the dead-letter topic
        attempts = [s for s in _seen(refused) if not s.get("other")]
        letters = [s for s in _seen(refused) if s.get("other")]
        assert (len(attempts), len(letters)) == (2, 1)
        assert letters[0]["body"]["metadata"]["topic"] == dlq
        assert letters[0]["body"]["header"]["dlq.origin.topic"] == topic
        assert letters[0]["body"]["header"]["dlq.error"] == "task 'kafka.test.intake' returned status 500"
        assert letters[0]["body"]["body"] == b'{"kind":"question","run":"' + run.encode() + b'"}'
        reply = await po.request(kafka.HEALTH_ROUTE, headers={"type": "health"}, timeout_ms=20000)
        assert reply.get_status() == 200, reply.body
        assert reply.body["status"] == "Kafka cluster is reachable"
    finally:
        await live.shutdown()
        await default_registry.bus.close()
