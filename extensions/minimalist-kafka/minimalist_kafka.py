"""
Minimalist Kafka - the pack's opt-in Kafka extension: an application on this pack subscribes to
topics and publishes to them as an engine application does (RFC-0022 in mercury-composable, the
protocol's section 11; the Java engine's ``system/minimalist-kafka`` and the Rust engine's
``mercury-minimalist-kafka`` are the references, and the Node.js twin is mercury-nodejs
``extensions/minimalist-kafka``).

Three building blocks, each a function of this application:

- **Inbound - the Kafka flow adapter.** ``yaml.kafka.flow.adapter`` names a
  ``kafka-flow-adapter.yaml`` in the engines' grammar. A pack runs no flows, so a binding names its
  function through the routing rules::

      consumer:
        - topic: 'ask-person'
          group: 'inbox-dashboard'
          serializer: 'json'
          dlq-topic: 'ask-person-dlq'
          flows:
            - 'input.header.type(question) -> task://inbox.intake'
            - 'default -> task://inbox.other'

  The function receives the dataset an engine's flow receives - ``body``, ``header`` and
  ``metadata`` - as its body. The offset is committed after the function returns, so delivery is
  at least once; a failure is retried and then written to the binding's ``dlq-topic``.
- **Outbound - ``simple.kafka.notification``.** An event with a ``topic`` header is published to
  that topic: the other headers travel as Kafka headers, the body is bytes as they are or a map or
  a list as JSON. A caller that gives a reply address is answered when the broker has acknowledged
  the record.
- **Health - ``kafka.health``.** One Metadata request, for ``mandatory.health.dependencies``.

Adopt it:  pip install 'mercury-composable[kafka]'
           copy this file next to the application file, and ``import minimalist_kafka`` there

The client is ``confluent-kafka``, the librdkafka family that the Rust engine uses too, so the
client templates (``kafka-consumer.properties``, ``kafka-producer.properties``), the security
settings and the consumer protocol of KIP-848 read alike in three of the four runtimes.

Declared out of version 1, each refused by name when the application starts: a ``flow`` binding
and a ``flow://`` target (flows run in the engines), the Schema Registry and field-level
encryption, a ``topic-pattern``, partition pinning, auto-commit, and the header-name overrides.

What the shared vector file holds (``tests/vectors/minimalist-kafka-vectors.json``, the same bytes
in the Node.js twin): the adapter file's grammar with every refusal, the routing rules, the dataset
of a record, the record of a publish, the client configuration and the outcome of a delivery.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

try:
    import confluent_kafka
    from confluent_kafka.admin import AdminClient
    from confluent_kafka.aio import AIOConsumer
except ImportError as missing_client:  # the client is this extension's one dependency
    raise SystemExit(
        "Minimalist Kafka needs the Kafka client - pip install 'mercury-composable[kafka]'"
    ) from missing_client

from mercury_composable import (
    AppConfig,
    AppException,
    Body,
    EventEnvelope,
    PostOffice,
    TraceInfo,
    app_config,
    default_registry,
    get_logger,
    get_trace,
    platform,
    preload,
    trace_context,
)
from mercury_composable.config import (
    MAX_TIMER_MS,
    duration_ms,
    load_yaml,
    property_text,
    switch_value,
    whole_number,
)
from mercury_composable.rest_automation import parse_traceparent, resolve_location
from mercury_composable.rest_routing import substitute_values

log = get_logger(__name__)

# --- the contract's names, defaults and limits ----------------------------------------------

NOTIFICATION_ROUTE = "simple.kafka.notification"
HEALTH_ROUTE = "kafka.health"
ADAPTER_ROUTE = "kafka.flow.adapter"
NOTIFICATION_INSTANCES = 5
HEALTH_INSTANCES = 5

# application settings
YAML_ADAPTER = "yaml.kafka.flow.adapter"
PRODUCER_ENABLED = "kafka.producer.enabled"
CONSUMER_ENABLED = "kafka.consumer.enabled"
PRODUCER_TEMPLATE = "kafka.producer.properties"
CONSUMER_TEMPLATE = "kafka.consumer.properties"
DLQ_TIMEOUT = "kafka.dlq.timeout.ms"
MAX_RETRIES = "kafka.flow.max.retries"
RETRY_BACKOFF = "kafka.flow.retry.backoff.ms"
HEALTH_TIMEOUT = "kafka.health.timeout"
HEALTH_GRACE = "kafka.health.startup.grace"
DEFAULT_DLQ_TIMEOUT_MS = 10000
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_MS = 500
DEFAULT_HEALTH_TIMEOUT = "5s"
DEFAULT_HEALTH_GRACE = "30s"
# the engines read these three; version 1 of the packs' extension keeps the standard names
SETTINGS_NOT_SERVED = (
    "kafka.correlation.id.header", "kafka.trace.id.header", "kafka.traceparent.header")

# the adapter file
CONSUMER = "consumer"
TOPIC = "topic"
FLOWS = "flows"
GROUP = "group"
SERIALIZER = "serializer"
TTL = "ttl"
DLQ_TOPIC = "dlq-topic"
FLOW = "flow"
TOPIC_PATTERN = "topic-pattern"
PARTITION = "partition"
AUTO_COMMIT = "auto-commit"
MAX_POLL_RECORDS = "max-poll-records"
SCHEMA_ENABLED = "schema.enabled"
# the engines' three keys for a header's name of a binding's own: version 1 keeps the standard names
HEADER_OVERRIDES = ("correlation.id.header", "trace.id.header", "traceparent.header")
DEFAULT_GROUP_PREFIX = "kafka-flow-adapter"
DEFAULT_TASK_TTL_MS = 30000
SERIALIZER_JSON = "json"
NOT_SERVED = "is not served by version 1 of this extension"

# routing rules
HEADER_SELECTOR = "input.header."
BODY_PREFIX = "input.body"
DEFAULT_RULE = "default"
ARROW = "->"
REGEX_PREFIX = "regex:"
FLOW_PROTOCOL = "flow://"
TASK_PROTOCOL = "task://"
ROUTING_RULE = "routing rule '"

# record headers
TOPIC_HEADER = "topic"
PARTITION_HEADER = "partition"
SUBJECT_HEADER = "subject"
VERSION_HEADER = "version"
CID_HEADER = "cid"
TRACEPARENT = "traceparent"
OBSERVER_TAG_PREFIX = "x-mercury-tag-"
MY_ROUTE = "my_route"
MY_TRACE_ID = "my_trace_id"
MY_TRACE_PATH = "my_trace_path"
MY_CORRELATION_ID = "my_correlation_id"
DLQ_ERROR_HEADER = "dlq.error"
DLQ_ORIGIN_TOPIC_HEADER = "dlq.origin.topic"
MAX_PARTITION = 2147483647
# a trace id and a span in W3C form, as the pack's client writes a traceparent for them
_TRACE_ID = re.compile(r"[0-9a-f]{32}")
_SPAN_ID = re.compile(r"[0-9a-f]{16}")
# a position of a list in a body selector: ASCII digits, and few enough to be a whole number
# that both packs hold exactly
_INDEX = re.compile(r"[0-9]{1,15}", re.ASCII)
# what Java's String.trim() removes: every character up to the space
_TRIMMED = "".join(map(chr, range(0x21)))

# the client templates
GROUP_PROTOCOL = "group.protocol"
BOOTSTRAP_SERVERS = "bootstrap.servers"
MAX_POLL_INTERVAL_MS = "max.poll.interval.ms"
# the one security setting whose name begins with none of the security prefixes
CERTIFICATE_VERIFICATION = "enable.ssl.certificate.verification"
KAFKA_DEFAULT_MAX_POLL_INTERVAL_MS = 300000
# the property's upper bound in this client (24 h): an absurd envelope stops here
CLIENT_MAX_POLL_INTERVAL_MS = 86400000
POLL_INTERVAL_HEADROOM_MS = 10000
# client-side tuning that cannot be combined with group.protocol=consumer
CONSUMER_PROTOCOL_CONFLICTS = (
    "session.timeout.ms", "heartbeat.interval.ms", "partition.assignment.strategy")
# keys of a Java client's template that this client has no setting for: dropped with a line each,
# so a template written for an engine is read here with a glance at the log
JVM_ONLY_KEYS = (
    "key.serializer", "value.serializer", "key.deserializer", "value.deserializer",
    "partitioner.class", "sasl.jaas.config", "sasl.login.callback.handler.class",
    "sasl.client.callback.handler.class",
)
DEFAULT_PARTITIONER = "murmur2_random"
# the client's codes for a request the broker does not know, and the code it reports a fatal
# error under, whatever the error was (librdkafka's numbers)
ERR_UNSUPPORTED_FEATURE = -165
ERR_UNSUPPORTED_VERSION = 35
ERR_FATAL = -150
EMBEDDED_CONSUMER_TEMPLATE = """\
bootstrap.servers=${KAFKA_BOOTSTRAP_SERVERS:127.0.0.1:9092}
auto.offset.reset=${KAFKA_AUTO_OFFSET_RESET:earliest}
group.protocol=${KAFKA_GROUP_PROTOCOL:auto}
"""
EMBEDDED_PRODUCER_TEMPLATE = """\
bootstrap.servers=${KAFKA_BOOTSTRAP_SERVERS:127.0.0.1:9092}
acks=all
enable.idempotence=${KAFKA_ENABLE_IDEMPOTENCE:true}
linger.ms=${KAFKA_LINGER_MS:0}
"""

# the runtime
POLL_TIMEOUT_S = 0.5
INITIAL_FAILURE_BACKOFF_MS = 1000
MAX_FAILURE_BACKOFF_MS = 30000
SHUTDOWN_GRACE_S = 10
QUEUE_WAIT_S = 10
QUEUE_RETRY_S = 0.05
# a client that cannot reach its broker says so many times a second: one line of a kind is
# written in this many seconds, and the next one says how many it stands for
REPEAT_WINDOW_S = 30
REPEAT_KINDS = 256
_DIGITS = re.compile(r"[0-9]+")

# health
SERVICE_NAME = "kafka"
PLACEHOLDER = "Kafka client is starting up"
REACHABLE = "Kafka cluster is reachable"


class KafkaConfigError(Exception):
    """A setting, the adapter file or a client template that cannot be used: the application
    does not start, and the text names what is wrong."""


# --- the pure half: the routing rules (shared vectors) ---------------------------------------


@dataclass(frozen=True)
class Target:
    """Where a record goes: a function of this application, by its route."""

    route: str

    @property
    def label(self) -> str:
        return f"task '{self.route}'"


def _wildcard_match(parts: Sequence[str], value: str) -> bool:
    """A wildcard matcher over the whole value: ``parts`` are the literal runs between the
    stars, and each star stands for any run of characters. Matched in one pass from the left, so
    the time is bounded by the value's length - a record's header is someone else's text."""
    first, last = parts[0], parts[-1]
    end = len(value) - len(last)
    if not value.startswith(first) or end < len(first) or not value.endswith(last):
        return False
    at = len(first)
    for middle in parts[1:-1]:
        found = value.find(middle, at, end)
        if found < 0:
            return False
        at = found + len(middle)
    return True


def _body_steps(relative: str) -> list[str | int] | None:
    """The steps of a body selector's path after ``input.body`` - ``.name`` for a key of a map
    (a name holds no period and no opening bracket) and ``[n]`` for a position of a list, in any
    nesting; None when the text is not in that form."""
    steps: list[str | int] = []
    at = 0
    while at < len(relative):
        if relative[at] == ".":
            stop = at + 1
            while stop < len(relative) and relative[stop] not in ".[":
                stop += 1
            if stop == at + 1:
                return None
            steps.append(relative[at + 1:stop])
            at = stop
        elif relative[at] == "[":
            close = relative.find("]", at)
            if close < 0 or not _INDEX.fullmatch(relative, at + 1, close):
                return None
            steps.append(int(relative[at + 1:close]))
            at = close + 1
        else:
            return None
    return steps


@dataclass(frozen=True)
class Rule:
    """One compiled rule. ``header`` is the header's name for a header selector, and ``steps``
    the path for a body selector; ``exact`` is the value of an exact matcher, ``parts`` the
    literal runs of a wildcard and ``pattern`` the compiled expression of a ``regex:`` matcher."""

    target: Target
    header: str | None = None
    steps: tuple[str | int, ...] = ()
    exact: str | None = None
    parts: tuple[str, ...] = ()
    pattern: re.Pattern[str] | None = None

    def matches(self, value: str) -> bool:
        if self.exact is not None:
            return value == self.exact
        if self.pattern is not None:
            return self.pattern.fullmatch(value) is not None
        return _wildcard_match(self.parts, value)


def _parse_target(target: str, raw: str) -> Target:
    """A rule's ``task://<route>`` target. ``flow://`` is the engines' other target: flows run
    in the engines, so it is refused here by name."""
    if target.startswith(TASK_PROTOCOL) and len(target) > len(TASK_PROTOCOL):
        return Target(target[len(TASK_PROTOCOL):])
    if target.startswith(FLOW_PROTOCOL):
        raise KafkaConfigError(
            f"{ROUTING_RULE}{raw}' names a flow, which is not available in a language pack - "
            "flows run in the engines; name a function with 'task://<route>'")
    raise KafkaConfigError(f"{ROUTING_RULE}{raw}' target must be 'task://<route>'")


def _new_rule(header: str | None, steps: tuple[str | int, ...], matcher: str, target: Target,
              raw: str) -> Rule:
    """The matcher's mode: an explicit ``regex:`` prefix, else a wildcard when the value holds
    a star, else the exact value."""
    if matcher.startswith(REGEX_PREFIX):
        expression = matcher[len(REGEX_PREFIX):].strip(_TRIMMED)
        if not expression:
            raise KafkaConfigError(f"{ROUTING_RULE}{raw}' has an empty regex expression")
        try:
            # the classes for a digit, a word character and a space are those of ASCII, as the
            # Java engine reads them; in every other respect the dialect is this runtime's
            pattern = re.compile(expression, re.ASCII)
        except (re.error, RecursionError, OverflowError) as e:
            raise KafkaConfigError(f"{ROUTING_RULE}{raw}' regex is invalid: {e}") from e
        return Rule(target, header, steps, pattern=pattern)
    if "*" in matcher:
        return Rule(target, header, steps, parts=tuple(matcher.split("*")))
    return Rule(target, header, steps, exact=matcher)


def _parse_rule(lhs: str, target: Target, raw: str) -> Rule:
    """The ``<selector>(<matcher>)`` side of one rule."""
    opening = lhs.find("(")
    if opening < 1 or not lhs.endswith(")"):
        raise KafkaConfigError(
            f"{ROUTING_RULE}{raw}' must use the syntax '<selector>(<matcher>) -> <target>'")
    selector = lhs[:opening].strip(_TRIMMED)
    matcher = lhs[opening + 1:-1].strip(_TRIMMED)
    header: str | None = None
    steps: tuple[str | int, ...] = ()
    if selector.startswith(HEADER_SELECTOR):
        header = selector[len(HEADER_SELECTOR):]
        if not header:
            raise KafkaConfigError(f"{ROUTING_RULE}{raw}' is missing a header name")
    elif selector.startswith((f"{BODY_PREFIX}.", f"{BODY_PREFIX}[")):
        relative = selector[len(BODY_PREFIX):]
        if len(relative) < 2:
            raise KafkaConfigError(f"{ROUTING_RULE}{raw}' is missing a body key")
        parsed = _body_steps(relative)
        if parsed is None:
            raise KafkaConfigError(
                f"{ROUTING_RULE}{raw}' body key must use the dot-bracket form, "
                "such as 'input.body.order.type' or 'input.body[0].type'")
        steps = tuple(parsed)
    else:
        raise KafkaConfigError(
            f"{ROUTING_RULE}{raw}' selector must be 'input.header.<name>', "
            "'input.body.<key>' or 'input.body[<index>]...'")
    if not matcher:
        raise KafkaConfigError(f"{ROUTING_RULE}{raw}' is missing a matcher value")
    return _new_rule(header, steps, matcher, target, raw)


def _header_value(headers: Mapping[str, str], name: str) -> str | None:
    """A header by its name in any letter case: Kafka keeps the case the producer wrote."""
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return None


def _body_value(body: Any, steps: Sequence[str | int]) -> Any:
    """The value at a path of a decoded body; None when the path leads nowhere."""
    current = body
    for step in steps:
        if isinstance(step, int):
            if not isinstance(current, list) or step >= len(current):
                return None
            current = current[step]
        else:
            if not isinstance(current, dict) or step not in current:
                return None
            current = current[step]
    return current


@dataclass(frozen=True)
class RoutingRuleSet:
    """The compiled rules of one binding: the first rule that matches decides, in the order they
    were written, and ``default`` decides when none does."""

    rules: tuple[Rule, ...]
    default: Target

    @classmethod
    def compile(cls, rule_strings: Sequence[str]) -> RoutingRuleSet:
        """Compile a binding's ``flows`` list; a rule that cannot be read, a missing or a second
        ``default``, or an invalid expression stops the start."""
        if not rule_strings:
            raise KafkaConfigError("'flows' must be a non-empty list of routing rules")
        rules: list[Rule] = []
        default: Target | None = None
        for raw in rule_strings:
            rule = raw.strip(_TRIMMED)
            arrow = rule.find(ARROW)
            if arrow < 0:
                raise KafkaConfigError(
                    f"{ROUTING_RULE}{raw}' must use the syntax "
                    "'<selector>(<matcher>) -> <target>' or 'default -> <target>'")
            target = _parse_target(rule[arrow + len(ARROW):].strip(_TRIMMED), raw)
            lhs = rule[:arrow].strip(_TRIMMED)
            if lhs == DEFAULT_RULE:
                if default is not None:
                    raise KafkaConfigError("only one 'default' routing rule is allowed")
                default = target
            else:
                rules.append(_parse_rule(lhs, target, raw))
        if default is None:
            raise KafkaConfigError("'flows' must contain a 'default -> <target>' routing rule")
        return cls(tuple(rules), default)

    def select(self, headers: Mapping[str, str], body: Any) -> Target:
        """The target for one record. A header or a key that is not there, a body that is no map
        and no list, and a value that is no text are no match, never an error."""
        for rule in self.rules:
            value = (_header_value(headers, rule.header) if rule.header is not None
                     else _body_value(body, rule.steps))
            if isinstance(value, str) and rule.matches(value):
                return rule.target
        return self.default

    def targets(self) -> list[Target]:
        """Every target of the rules, the default last - what the start checks."""
        return [rule.target for rule in self.rules] + [self.default]


# --- the pure half: the adapter file (shared vectors) ------------------------------------------


@dataclass(frozen=True)
class Binding:
    """One validated entry of the adapter file's ``consumer`` list."""

    index: int
    topic: str
    group: str
    rules: RoutingRuleSet
    json_serializer: bool = False
    ttl_ms: int = DEFAULT_TASK_TTL_MS
    dlq_topic: str | None = None

    @property
    def label(self) -> str:
        return f"topic '{self.topic}'"


def _is_set(value: Any) -> bool:
    """Whether a key of an entry holds a value: anything but nothing and blank text."""
    return value is not None and not (isinstance(value, str) and not value.strip(_TRIMMED))


def _text(entry: Mapping[str, Any], key: str, where: str) -> str | None:
    """A value of an entry as text without the white space around it, None for no value. A map
    or a list where a text belongs is refused by the key's name."""
    value = entry.get(key)
    if isinstance(value, (dict, list)):
        raise KafkaConfigError(f"{where} '{key}' must be a text value")
    return property_text(value).strip(_TRIMMED) if _is_set(value) else None


def _nested(entry: Mapping[str, Any], key: str) -> Any:
    """A dotted key of the engines' grammar: the nested maps a YAML author writes
    (``schema: {enabled: true}``) first, then the key as one name."""
    current: Any = entry
    for part in key.split("."):
        current = current.get(part) if isinstance(current, Mapping) else None
    return entry.get(key) if current is None else current


def _refuse_switch(entry: Mapping[str, Any], key: str, where: str, what: str) -> None:
    """A switch of the engines' grammar that version 1 does not serve: ``false`` is what the
    pack does anyway, ``true`` is refused by name, and any other value is no switch."""
    value = _nested(entry, key)
    switch = switch_value(value.strip(_TRIMMED) if isinstance(value, str) else value, False)
    if switch is None:
        raise KafkaConfigError(f"{where} '{key}' must be true or false")
    if switch:
        raise KafkaConfigError(f"{where} '{key}' {NOT_SERVED} - {what}")


def _refuse_value(entry: Mapping[str, Any], key: str, where: str, what: str) -> None:
    """A key of the engines' grammar that version 1 does not serve: refused by name when it
    holds a value."""
    if _is_set(_nested(entry, key)):
        raise KafkaConfigError(f"{where} '{key}' {NOT_SERVED} - {what}")


def _routing(where: str, entry: Mapping[str, Any]) -> RoutingRuleSet:
    """A binding's rules. A ``flow`` binding is the engines' direct routing into a flow, which a
    pack does not run: it is refused by name, as REST automation refuses one."""
    flow = _text(entry, FLOW, where)
    if flow is not None:
        raise KafkaConfigError(
            f"{where} flow binding is not available in a language pack - flows run in the "
            f"engines (flow '{flow}'); name a function with 'flows' and 'task://<route>'")
    flows = entry.get(FLOWS)
    if flows is None:
        raise KafkaConfigError(f"{where} is missing 'flows'")
    if not isinstance(flows, list) or not flows or any(
            isinstance(item, (dict, list)) for item in flows):
        raise KafkaConfigError(f"{where} 'flows' must be a non-empty list of routing rules")
    rule_strings: list[str] = []
    for item in flows:
        if not _is_set(item):
            raise KafkaConfigError(f"{where} 'flows' contains an empty routing rule")
        rule_strings.append(property_text(item).strip(_TRIMMED))
    try:
        return RoutingRuleSet.compile(rule_strings)
    except KafkaConfigError as e:
        raise KafkaConfigError(f"{where} {e}") from e


def _ttl_ms(entry: Mapping[str, Any]) -> int:
    """The deadline of a function call: a duration such as ``30s`` or ``5m``, 30 seconds
    without one - read by the pack's one rule for a duration."""
    value = entry.get(TTL)
    if not _is_set(value):
        return DEFAULT_TASK_TTL_MS
    if isinstance(value, (dict, list)):
        raise KafkaConfigError("consumer 'ttl' must be a text value")
    ms = duration_ms(value)
    shown = property_text(value).strip(_TRIMMED)
    if ms is None or ms <= 0:
        raise KafkaConfigError(
            f"consumer 'ttl' must be a positive duration (e.g. '30s'), got '{shown}'")
    if ms > MAX_TIMER_MS:
        raise KafkaConfigError(f"consumer 'ttl' must be 24 days at most, got '{shown}'")
    return ms


def _binding(index: int, item: Any, routes: Collection[str]) -> Binding:
    """Validate one entry. The checks run in the engines' order - the entry's own shape first,
    what it refers to last - so an entry with two faults is refused for the same one in both
    packs."""
    if not isinstance(item, dict):
        raise KafkaConfigError(f"consumer[{index}] must be a map with 'topic' and 'flows'")
    entry: dict[str, Any] = item
    if _is_set(entry.get(TOPIC_PATTERN)):
        raise KafkaConfigError(
            f"consumer[{index}] '{TOPIC_PATTERN}' {NOT_SERVED} - name a literal 'topic'")
    topic = _text(entry, TOPIC, f"consumer[{index}]")
    if topic is None:
        raise KafkaConfigError(f"consumer[{index}] is missing a 'topic'")
    where = f"consumer[{index}] (topic '{topic}')"
    rules = _routing(where, entry)
    _refuse_switch(entry, SCHEMA_ENABLED, where, "a value is bytes, or JSON by serializer 'json'")
    serializer = _text(entry, SERIALIZER, where)
    if serializer is not None and serializer.lower() != SERIALIZER_JSON:
        raise KafkaConfigError(
            f"{where} unsupported 'serializer' '{serializer}' - only 'json' is supported")
    ttl_ms = _ttl_ms(entry)
    _refuse_value(entry, PARTITION, where, "a binding reads the partitions its group assigns")
    group = _text(entry, GROUP, where) or f"{DEFAULT_GROUP_PREFIX}.{topic}"
    dlq_topic = _text(entry, DLQ_TOPIC, where)
    if dlq_topic is not None and dlq_topic == topic:
        raise KafkaConfigError(f"{where} '{DLQ_TOPIC}' must not equal the source 'topic'")
    _refuse_switch(entry, AUTO_COMMIT, where, "an offset is committed after the function returns")
    _refuse_value(entry, MAX_POLL_RECORDS, where, "a binding takes one record at a time")
    for override in HEADER_OVERRIDES:
        _refuse_value(entry, override, where,
                      f"the headers are '{CID_HEADER}' and '{TRACEPARENT}'")
    for target in rules.targets():
        if target.route not in routes:
            raise KafkaConfigError(f"{where} references unknown task route '{target.route}'")
    return Binding(index=index, topic=topic, group=group, rules=rules,
                   json_serializer=serializer is not None, ttl_ms=ttl_ms, dlq_topic=dlq_topic)


def load_bindings(data: Any, routes: Collection[str], producer_enabled: bool = True) -> list[Binding]:
    """The bindings of a loaded adapter file. The whole file is validated before a consumer is
    opened, so an entry that cannot be used stops the start and none is skipped. ``routes`` are
    the routes this application has registered; a rule's target must be one of them. A key of
    an entry that the grammar does not know is ignored, as the engines ignore it."""
    entries = data.get(CONSUMER) if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise KafkaConfigError("kafka-flow-adapter config must contain a non-empty 'consumer' list")
    if not producer_enabled:
        # asked first, as the engines ask it: a dead letter is published through the producer
        for index, item in enumerate(entries):
            if isinstance(item, dict) and _is_set(item.get(DLQ_TOPIC)):
                raise KafkaConfigError(
                    f"consumer[{index}] declares '{DLQ_TOPIC}' but the Kafka producer is "
                    f"disabled ({PRODUCER_ENABLED}=false) - dead letters are published through "
                    f"that producer; enable it or remove '{DLQ_TOPIC}'")
    return [_binding(index, item, routes) for index, item in enumerate(entries)]


# --- the pure half: a record in, a record out (shared vectors) ------------------------------


@dataclass(frozen=True)
class Record:
    """One Kafka record as this extension reads it, apart from the client that delivered it."""

    topic: str
    partition: int
    offset: int
    timestamp: int
    key: bytes | None = None
    headers: tuple[tuple[str, bytes | None], ...] = ()
    value: bytes | None = None


def _refuse_constant(name: str) -> Any:
    """``NaN`` and ``Infinity`` are no JSON: the Node.js twin's reader refuses them too."""
    raise ValueError(f"{name} is not JSON")


def best_effort_json(value: bytes | None) -> Any:
    """What ``serializer: 'json'`` makes of a record's value: a JSON object is a map and a JSON
    array a list; anything else - a scalar, text that is no JSON, no value - stays as it is and
    passes to the function, which fails into the retry path when it cannot use it."""
    if value is None:
        return None
    text = value.decode("utf-8", "replace").strip(_TRIMMED)
    opens_as = dict if text.startswith("{") and text.endswith("}") else (
        list if text.startswith("[") and text.endswith("]") else None)
    if opens_as is None:
        return value
    try:
        decoded = json.loads(text, parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        return value
    return decoded if isinstance(decoded, opens_as) else value


def to_dataset(record: Record, json_serializer: bool = False) -> dict[str, Any]:
    """The dataset a function receives, the one an engine's flow receives: ``header`` (the
    record's headers as text), ``metadata`` (the record's own topic, partition, offset,
    timestamp and, when it has one, key) and ``body`` (the value as bytes, or decoded by
    ``serializer: 'json'``). A header that carries an observer's tag for an engine is left out."""
    header: dict[str, str] = {}
    for name, raw in record.headers:
        if not name.startswith(OBSERVER_TAG_PREFIX):
            header[name] = "" if raw is None else raw.decode("utf-8", "replace")
    metadata: dict[str, Any] = {"topic": record.topic, "partition": record.partition,
                                "offset": record.offset, "timestamp": record.timestamp}
    if record.key is not None:
        metadata["key"] = record.key.decode("utf-8", "replace")
    body = best_effort_json(record.value) if json_serializer else record.value
    return {"header": header, "metadata": metadata, "body": body}


def format_traceparent(trace_id: str | None, span_id: str | None) -> str | None:
    """The ``traceparent`` of a span; None when the trace id or the span is not in W3C form."""
    if (trace_id is not None and span_id is not None
            and _TRACE_ID.fullmatch(trace_id) and _SPAN_ID.fullmatch(span_id)):
        return f"00-{trace_id}-{span_id}-01"
    return None


@dataclass(frozen=True)
class OutboundRecord:
    """What ``simple.kafka.notification`` hands to the client. ``value`` None is a tombstone."""

    topic: str
    value: bytes | None
    headers: dict[str, bytes] = field(default_factory=dict)
    partition: int | None = None
    key: bytes | None = None


def _propagates(key: str) -> bool:
    """Whether an event header travels as a Kafka header as it is. Not the routing headers, not
    the caller's ``traceparent`` (this hop stamps its own), not the correlation id (stamped from
    the resolved value), not a read-only header of the framework, not a stale observer tag."""
    return (key not in (TOPIC_HEADER, PARTITION_HEADER, SUBJECT_HEADER, VERSION_HEADER,
                        TRACEPARENT, CID_HEADER, MY_ROUTE, MY_TRACE_ID, MY_TRACE_PATH,
                        MY_CORRELATION_ID)
            and not key.startswith(OBSERVER_TAG_PREFIX))


def body_bytes(body: Any) -> bytes | None:
    """An event's body as a record's value: bytes as they are, a map or a list as JSON - the
    other side of ``serializer: 'json'`` - and no body as no value. Any other body is refused."""
    if body is None:
        return None
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    if isinstance(body, (dict, list)):
        try:
            text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError) as e:
            raise AppException(400, f"body cannot be written as JSON - {e}") from e
        return text.encode("utf-8")
    raise AppException(400, "body must be bytes, a map or a list")


def outbound_record(headers: Mapping[str, str], body: Any,
                    trace: TraceInfo | None = None) -> OutboundRecord:
    """The record of one publish: the ``topic`` header names the topic, an optional
    ``partition`` header the partition, every other header travels as a Kafka header, the
    correlation id is stamped under ``cid`` (the caller's own value first, else the business
    correlation id of its transaction) and a fresh ``traceparent`` is stamped from this
    function's own span, so the consuming side continues the trace."""
    topic = (headers.get(TOPIC_HEADER) or "").strip(_TRIMMED)
    if not topic:
        raise AppException(400, f"Missing '{TOPIC_HEADER}' header")
    partition: int | None = None
    if headers.get(PARTITION_HEADER) is not None:
        partition = whole_number(headers[PARTITION_HEADER])
        if partition is None or partition > MAX_PARTITION:
            raise AppException(400, f"'{PARTITION_HEADER}' header must be a whole number")
    if (headers.get(SUBJECT_HEADER) or "").strip(_TRIMMED):
        raise AppException(
            400, f"'{SUBJECT_HEADER}' header set but the Schema Registry {NOT_SERVED}")
    out: dict[str, bytes] = {
        key: value.encode("utf-8") for key, value in headers.items() if _propagates(key)}
    cid = headers.get(CID_HEADER, headers.get(MY_CORRELATION_ID))
    if cid is not None:
        out[CID_HEADER] = cid.encode("utf-8")
    traceparent = (format_traceparent(trace.trace_id, trace.span_id)
                   if trace is not None else None)
    if traceparent is not None:
        out[TRACEPARENT] = traceparent.encode("utf-8")
    return OutboundRecord(topic=topic, value=body_bytes(body), headers=out, partition=partition)


def dead_letter(record: Record, dlq_topic: str, cause: str) -> OutboundRecord:
    """The copy of a record for the dead-letter topic: its key, its value and its headers as
    they came, with the topic it came from and why it failed."""
    headers = {name: b"" if raw is None else raw for name, raw in record.headers}
    headers[DLQ_ORIGIN_TOPIC_HEADER] = record.topic.encode("utf-8")
    headers[DLQ_ERROR_HEADER] = cause.encode("utf-8")
    return OutboundRecord(topic=dlq_topic, value=record.value, headers=headers, key=record.key)


# --- the pure half: the client configuration (shared vectors) ------------------------------


@dataclass(frozen=True)
class RetryPolicy:
    """How a failed call is retried and how long a dead-letter write may take."""

    max_retries: int = DEFAULT_MAX_RETRIES
    backoff_ms: int = DEFAULT_RETRY_BACKOFF_MS
    dlq_timeout_ms: int = DEFAULT_DLQ_TIMEOUT_MS


def parse_template(text: str, yaml_form: bool, resolve: Callable[[str], str | None],
                   note: Callable[[str], None] | None = None) -> dict[str, str]:
    """A client template as the client's settings: ``key=value`` lines (``#`` and ``!`` open a
    comment line), or a YAML map whose nested keys are joined by periods. Every value goes
    through the configuration's ``${ENV_VAR:default}`` substitution; a value that resolves to
    nothing leaves its key out. A key that only a Java client has is left out, and ``note`` is
    told its name."""
    pairs: dict[str, Any] = {}
    if yaml_form:
        _flatten_template("", load_yaml(text), pairs)
    else:
        for raw in re.split(r"\r\n|\r|\n", text):
            line = raw.strip(_TRIMMED)
            if line and not line.startswith(("#", "!")) and "=" in line:
                key, _, value = line.partition("=")
                pairs[key.strip(_TRIMMED)] = value.strip(_TRIMMED)
    config: dict[str, str] = {}
    for key, value in pairs.items():
        if key in JVM_ONLY_KEYS:
            if note is not None:
                note(key)
            continue
        resolved = resolve(value) if isinstance(value, str) else property_text(value)
        if key and resolved is not None and resolved != "":
            config[key] = resolved
    return config


def _flatten_template(prefix: str, node: Any, out: dict[str, Any]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            _flatten_template(f"{prefix}.{key}" if prefix else str(key), value, out)
    elif isinstance(node, list):
        raise KafkaConfigError(f"Kafka client template key '{prefix}' must be a text value")
    elif prefix and node is not None:
        out[prefix] = node


def resolve_group_protocol(config: dict[str, str],
                           conflicting: Callable[[list[str]], None] | None = None) -> bool:
    """Resolve a template's ``group.protocol=auto`` in place; ``classic`` and ``consumer`` stay
    as written. This client has no probe for the cluster's features, so ``auto`` starts with the
    ``consumer`` protocol of KIP-848 and the binding falls back to ``classic`` once, at its
    first join, when the broker refuses it - the Rust engine's resolution. True when the
    configuration now holds that first try. A template that also sets client-side tuning the
    consumer protocol does not allow resolves to ``classic``, and ``conflicting`` is told the
    keys."""
    if config.get(GROUP_PROTOCOL, "").strip(_TRIMMED).lower() != "auto":
        return False
    conflicts = [key for key in CONSUMER_PROTOCOL_CONFLICTS if key in config]
    if conflicts:
        config[GROUP_PROTOCOL] = "classic"
        if conflicting is not None:
            conflicting(conflicts)
        return False
    config[GROUP_PROTOCOL] = "consumer"
    return True


def poll_interval_envelope_ms(binding: Binding, policy: RetryPolicy) -> int:
    """The longest a binding may take between two polls: every attempt at its deadline, the
    pauses between them, and a margin - up to the 24 hours the client allows."""
    envelope = ((policy.max_retries + 1) * binding.ttl_ms
                + policy.max_retries * policy.backoff_ms + POLL_INTERVAL_HEADROOM_MS)
    return min(envelope, CLIENT_MAX_POLL_INTERVAL_MS)


@dataclass(frozen=True)
class ConsumerPlan:
    """A binding's consumer settings and what the start says about them. ``optimistic``: the
    template's ``auto`` chose the ``consumer`` protocol as a first try. ``conflicts``: the
    template's keys that made ``auto`` resolve to ``classic``. ``short_interval_ms``: the
    binding's longest processing when the template's own ``max.poll.interval.ms`` is below it."""

    config: dict[str, str]
    optimistic: bool = False
    conflicts: tuple[str, ...] = ()
    short_interval_ms: int | None = None


def consumer_plan(template: Mapping[str, str], binding: Binding, policy: RetryPolicy) -> ConsumerPlan:
    """A binding's consumer settings over the template: its group, a manual commit, the group
    protocol resolved, and ``max.poll.interval.ms`` raised to cover the binding's longest
    processing, never lowered below the client's own five minutes. A value the template sets
    itself is the operator's and stays, with a warning when the processing can take longer."""
    config = dict(template)
    config["group.id"] = binding.group
    config["enable.auto.commit"] = "false"
    conflicts: list[str] = []
    optimistic = resolve_group_protocol(config, conflicts.extend)
    envelope = poll_interval_envelope_ms(binding, policy)
    short: int | None = None
    if MAX_POLL_INTERVAL_MS in config:
        explicit = whole_number(config[MAX_POLL_INTERVAL_MS])
        short = envelope if explicit is not None and envelope > explicit else None
    else:
        config[MAX_POLL_INTERVAL_MS] = str(max(KAFKA_DEFAULT_MAX_POLL_INTERVAL_MS, envelope))
    return ConsumerPlan(config, optimistic, tuple(conflicts), short)


def producer_config(template: Mapping[str, str]) -> dict[str, str]:
    """The producer's settings over the template: the partitioner defaults to the one that
    spreads a record without a key at random and hashes a key as the Java client does."""
    config = dict(template)
    config.setdefault("partitioner", DEFAULT_PARTITIONER)
    return config


def probe_config(template: Mapping[str, str]) -> dict[str, str]:
    """The settings of the health probe: how the cluster is reached and nothing else, so the
    probe joins no group and is the same whichever template it is taken from. The switch for the
    verification of the server's certificate is one of them, though its name begins like no
    other security setting: without it the probe of a template that switches the verification
    off would verify, and report a cluster as down that the consumers reach."""
    return {key: value for key, value in template.items()
            if key in (BOOTSTRAP_SERVERS, "client.id", CERTIFICATE_VERIFICATION)
            or key.startswith(("security.", "sasl.", "ssl."))}


def consumer_protocol_rejected(code: int | None, reason: str) -> bool:
    """Whether a client error says that the broker does not offer the consumer protocol of
    KIP-848 - the group heartbeat refused as a feature or as a version that is not supported -
    and not a fault that the classic protocol would meet too. This client reports the refusal
    as a fatal error, whose code says fatal and whose text says the rest; a client that reports
    the broker's own code is read by that code."""
    if "ConsumerGroupHeartbeat" not in reason:
        return False
    if code in (ERR_UNSUPPORTED_FEATURE, ERR_UNSUPPORTED_VERSION):
        return True
    return code == ERR_FATAL and "not supported" in reason


def failure_pause_ms(failures: int) -> int:
    """How long a binding pauses after its nth failure in a row: one second, doubling, thirty
    seconds at most - a broker that is down is not polled in a tight loop."""
    return min(MAX_FAILURE_BACKOFF_MS, INITIAL_FAILURE_BACKOFF_MS << min(max(failures, 1) - 1, 5))


# --- the pure half: one delivery (shared vectors) --------------------------------------------

Invoke = Callable[[Target, dict[str, Any], Record, int], Awaitable[int]]
DeadLetterWrite = Callable[[OutboundRecord, int], Awaitable[None]]


async def deliver(record: Record, binding: Binding, policy: RetryPolicy, invoke: Invoke,
                  write_dead_letter: DeadLetterWrite | None,
                  pause: Callable[[int], Awaitable[bool]]) -> bool:
    """Hand one record to its function, with the retries, and to the dead-letter topic when
    they are used up. True when the offset may be committed: the function succeeded, the record
    is on the dead-letter topic, or it was dropped with an ERROR because there is no dead-letter
    topic or the write to it failed - to hold the partition for it would run the same failure
    again without an end. False only when the application is stopping, so the record comes again.

    ``invoke`` calls the function and returns the status of its answer: below 400 is success, and
    a time-out is the 408 the call returns. ``pause`` waits between two attempts and says False
    when the application is stopping."""
    dataset = to_dataset(record, binding.json_serializer)
    target = binding.rules.select(dataset["header"], dataset["body"])
    attempt = 0
    while True:
        try:
            if attempt:
                # a function may have changed what it was given: every attempt gets its own
                dataset = to_dataset(record, binding.json_serializer)
            status = await invoke(target, dataset, record, binding.ttl_ms)
            if status < 400:
                return True
            cause = f"{target.label} returned status {status}"
        except asyncio.CancelledError:
            raise
        # a call that fails outside the function joins the same retries
        except Exception as e:  # noqa: BLE001
            log.warning("%s could not be called - %s", target.label, type(e).__name__)
            cause = f"{target.label} failed before it answered"
        if attempt >= policy.max_retries:
            log.warning("%s failed for a '%s' message after %d attempt(s) - %s",
                        target.label, record.topic, attempt + 1, cause)
            return await _to_dead_letter(record, binding, policy, cause, write_dead_letter)
        attempt += 1
        log.warning("%s failed for a '%s' message (attempt %d/%d); retrying - %s",
                    target.label, record.topic, attempt, policy.max_retries, cause)
        if not await pause(policy.backoff_ms):
            return False


async def _to_dead_letter(record: Record, binding: Binding, policy: RetryPolicy, cause: str,
                          write_dead_letter: DeadLetterWrite | None) -> bool:
    if binding.dlq_topic is None:
        log.error("DATA LOSS: no dlq-topic configured; dropping '%s' offset %d after a failure "
                  "(set dlq-topic to retain failed messages) - %s",
                  record.topic, record.offset, cause)
        return True
    if write_dead_letter is None:
        log.error("DATA LOSS: no dead-letter publisher; dropping '%s' offset %d after a failure "
                  "- %s", record.topic, record.offset, cause)
        return True
    try:
        await write_dead_letter(dead_letter(record, binding.dlq_topic, cause),
                                policy.dlq_timeout_ms)
        log.warning("'%s' offset %d is on the dead-letter topic %s",
                    record.topic, record.offset, binding.dlq_topic)
    except asyncio.CancelledError:
        raise
    # the last line of defence failed: the record is dropped, loudly, and the partition lives
    except Exception as e:  # noqa: BLE001
        log.error("DATA LOSS: dead-letter write to %s failed; dropping '%s' offset %d to avoid "
                  "a redelivery storm (ensure the DLQ topic exists) - %s; the failure was: %s",
                  binding.dlq_topic, record.topic, record.offset, _reason(e), cause)
    return True


def _reason(error: BaseException) -> str:
    """Why a client call failed, as text: the client's own reason, else the exception's."""
    first: Any = error.args[0] if error.args else None
    text = first.str() if callable(getattr(first, "str", None)) else str(error)
    return str(text) or type(error).__name__


# --- the settings ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    """What the application's configuration says, read once when the application starts."""

    producer_enabled: bool = True
    consumer_enabled: bool = True
    adapter: str | None = None
    policy: RetryPolicy = field(default_factory=RetryPolicy)


def _switch(config: AppConfig, key: str) -> bool:
    switch = switch_value(config.get(key), True)
    if switch is None:
        raise KafkaConfigError(f"{key} must be true or false")
    return switch


def _whole(config: AppConfig, key: str, default: int, minimum: int) -> int:
    value = config.get(key)
    number = default if value is None else whole_number(value)
    if number is None or number < minimum or number > MAX_TIMER_MS:
        raise KafkaConfigError(f"{key} must be a whole number from {minimum} to {MAX_TIMER_MS}")
    return number


def _duration(config: AppConfig, key: str, default: str) -> int:
    value = config.get(key)
    ms = duration_ms(default if value is None else value)
    if ms is None or ms > MAX_TIMER_MS:
        raise KafkaConfigError(f"{key} must be a duration such as 5s or 2m")
    return ms


def load_settings(config: AppConfig) -> Settings:
    """The extension's settings; a value that cannot be read stops the start by its key's name."""
    for key in SETTINGS_NOT_SERVED:
        if config.get_property(key):
            raise KafkaConfigError(f"{key} {NOT_SERVED} - the headers are '{CID_HEADER}' and "
                                   f"'{TRACEPARENT}'")
    adapter = (config.get_property(YAML_ADAPTER) or "").strip() or None
    policy = RetryPolicy(
        max_retries=_whole(config, MAX_RETRIES, DEFAULT_MAX_RETRIES, 0),
        backoff_ms=_whole(config, RETRY_BACKOFF, DEFAULT_RETRY_BACKOFF_MS, 0),
        dlq_timeout_ms=_whole(config, DLQ_TIMEOUT, DEFAULT_DLQ_TIMEOUT_MS, 1))
    return Settings(producer_enabled=_switch(config, PRODUCER_ENABLED),
                    consumer_enabled=_switch(config, CONSUMER_ENABLED),
                    adapter=adapter, policy=policy)


def _note_jvm_only(key: str) -> None:
    log.info("Ignoring JVM-only Kafka template key '%s' (librdkafka client)", key)


def load_template(config: AppConfig, key: str, name: str, embedded: str) -> dict[str, str]:
    """A client template. A location the application names (one, or several separated by commas
    as a chain to fall back along) must lead to a file; without one, the file of that name in
    the application's ``resources`` folder is read, and the template this module carries when
    there is none."""
    configured = (config.get_property(key) or "").strip()
    locations = ([part.strip() for part in configured.split(",") if part.strip()] if configured
                 else [f"classpath:/{name}.properties", f"classpath:/{name}.yml",
                       f"classpath:/{name}.yaml"])
    for location in locations:
        path = resolve_location(config, location)
        if path is not None and os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            return parse_template(text, path.endswith((".yml", ".yaml")),
                                  config.resolve_property, _note_jvm_only)
    if configured:
        raise KafkaConfigError(f"No Kafka client config found at any of: {configured}")
    return parse_template(embedded, False, config.resolve_property, _note_jvm_only)


def load_adapter(config: AppConfig, location: str) -> Any:
    """The adapter file ``yaml.kafka.flow.adapter`` names, with ``${ENV_VAR:default}`` resolved
    in every value."""
    if "," in location:
        log.warning("%s names several locations - this pack reads the first", YAML_ADAPTER)
        location = location.split(",", 1)[0]
    path = resolve_location(config, location)
    if path is None or not os.path.isfile(path):
        raise KafkaConfigError(f"Kafka flow adapter configuration not found - {location}")
    with open(path, encoding="utf-8") as f:
        data = load_yaml(f.read())
    return substitute_values(data, config.resolve_property)


# --- the clients: the seams a test replaces ------------------------------------------------


class Repeats:
    """What keeps a client's lines to a number an operator can read. A client that cannot reach
    its broker reports every attempt, a consumer about twenty times a second: a line is written
    when its kind is new or was last written a window ago, and the lines of that kind in between
    are counted. The kind of a line is its text without its numbers, which change from one
    attempt to the next."""

    def __init__(self) -> None:
        self._kinds: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()

    def admit(self, text: str) -> int | None:
        """None for a line that is not written; else how many lines of its kind were held back
        since the last one that was."""
        kind = _DIGITS.sub("#", text)
        now = time.monotonic()
        with self._lock:
            written, held = self._kinds.get(kind, (None, 0))
            if written is not None and now - written < REPEAT_WINDOW_S:
                self._kinds[kind] = (written, held + 1)
                return None
            if len(self._kinds) >= REPEAT_KINDS:
                self._kinds.clear()
            self._kinds[kind] = (now, 0)
            return held

    def log(self, level: int, text: str) -> None:
        """Write a line about the client, unless it repeats one inside the window."""
        held = self.admit(text)
        if held is None:
            return
        if held:
            text = f"{text} ({held} more of this kind in the last {REPEAT_WINDOW_S} s)"
        log.log(level, "%s", text)


class ClientLog:
    """The client's own lines in the application's log, where the elective filter reaches them
    and the format is the application's - the client calls ``log`` as it calls a logger."""

    def __init__(self, repeats: Repeats) -> None:
        self._repeats = repeats

    def log(self, level: int, message: str, *arguments: Any) -> None:
        try:
            text = message % arguments if arguments else message
        except (TypeError, ValueError):
            text = message
        self._repeats.log(level, text)


repeats = Repeats()
_CLIENT_LOG = ClientLog(repeats)


def _new_producer(config: dict[str, str], on_error: Callable[[Any], None]) -> Any:
    return confluent_kafka.Producer({**config, "error_cb": on_error, "logger": _CLIENT_LOG})


def _new_consumer(config: dict[str, str], on_error: Callable[[Any], None]) -> Any:
    async def report(error: Any) -> None:
        # the asyncio consumer runs its callbacks in the event loop and awaits them
        on_error(error)

    # two threads: one for the call in flight, one for a call made from its callback
    return AIOConsumer({**config, "error_cb": report, "logger": _CLIENT_LOG}, max_workers=2)


def _new_admin(config: dict[str, str]) -> Any:
    # the client takes its logger in its settings; its type stub names the settings' values only
    settings: dict[str, Any] = {**config, "logger": _CLIENT_LOG}
    return AdminClient(settings)


def _ask_metadata(client: Any, timeout_s: float) -> Any:
    """One Metadata request. The client hands its own lines over when it is polled, so it is
    polled whatever the request came to."""
    try:
        return client.list_topics(timeout=timeout_s)
    finally:
        client.poll(0)


def record_of(message: Any) -> Record:
    """A client's message as a :class:`Record`."""
    headers = tuple((str(name), None if raw is None else bytes(raw))
                    for name, raw in (message.headers() or ()))
    key = message.key()
    value = message.value()
    return Record(topic=message.topic(), partition=message.partition(), offset=message.offset(),
                  timestamp=message.timestamp()[1],
                  key=None if key is None else (key.encode("utf-8") if isinstance(key, str)
                                                else bytes(key)),
                  headers=headers,
                  value=None if value is None else (value.encode("utf-8")
                                                    if isinstance(value, str) else bytes(value)))


# --- the publisher: one producer for the application ----------------------------------------

Delivered = Callable[[str | None], None]


class DeliveryFailed(Exception):
    """The broker did not acknowledge a record; the text is the client's reason."""


class Publisher:
    """The application's one producer. The client's asyncio producer does not send headers, so
    this is its ordinary producer: a record is handed over without a wait, and a thread of its
    own serves the client's delivery reports, which are passed to the event loop."""

    def __init__(self, config: dict[str, str]):
        self._producer = _new_producer(config, self._client_error)
        self._loop = asyncio.get_running_loop()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="kafka-producer", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stopped.is_set():
            self._producer.poll(0.1)

    @staticmethod
    def _client_error(error: Any) -> None:
        """An error the client reports on its own - a broker that is down, a login that fails.
        The client keeps trying; a record that cannot be delivered fails by its own report."""
        repeats.log(logging.WARNING,
                    f"Kafka producer reports an error - {error.str() or 'client error'}")

    def _report(self, topic: str, delivered: Delivered | None) -> Callable[[Any, Any], None]:
        def on_delivery(error: Any, _message: Any) -> None:
            failure = None if error is None else (error.str() or "delivery failed")
            # the loop is gone only when the application has stopped: nobody is left to tell
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._delivered, topic, failure, delivered)
        return on_delivery

    @staticmethod
    def _delivered(topic: str, failure: str | None, delivered: Delivered | None) -> None:
        if failure is not None:
            # once for each record, whoever the caller is
            log.warning("Kafka delivery to %s failed - %s", topic, failure)
        if delivered is not None:
            delivered(failure)

    async def publish(self, record: OutboundRecord, delivered: Delivered | None = None) -> None:
        """Hand a record to the client; ``delivered`` is called in the event loop when the
        delivery is known, with None or with the reason it failed. A full queue is asked again
        for room for ten seconds at most; a record the client refuses fails the call."""
        if self._stopped.is_set():
            raise AppException(503, "Kafka producer is closed")
        arguments: dict[str, Any] = {"value": record.value, "key": record.key,
                                     "headers": list(record.headers.items()),
                                     "on_delivery": self._report(record.topic, delivered)}
        if record.partition is not None:
            arguments["partition"] = record.partition
        deadline = time.monotonic() + QUEUE_WAIT_S
        while True:
            try:
                self._producer.produce(record.topic, **arguments)
                return
            except BufferError as e:
                if time.monotonic() >= deadline:
                    raise AppException(
                        503, f"Kafka producer queue is full for {QUEUE_WAIT_S} s") from e
                await asyncio.sleep(QUEUE_RETRY_S)
            except confluent_kafka.KafkaException as e:
                raise AppException(500, f"Kafka client refused the record - {_reason(e)}") from e

    async def publish_confirmed(self, record: OutboundRecord, timeout_ms: int) -> None:
        """Publish and wait for the broker's acknowledgement, the dead-letter write."""
        done: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()

        def settle(failure: str | None) -> None:
            if not done.done():
                done.set_result(failure)

        await self.publish(record, settle)
        failure = await asyncio.wait_for(done, timeout_ms / 1000)
        if failure is not None:
            raise DeliveryFailed(failure)

    async def close(self) -> None:
        """Wait for the records in the client's queue for the grace at most, then stop."""
        if self._stopped.is_set():
            return
        left = await asyncio.to_thread(self._producer.flush, SHUTDOWN_GRACE_S)
        self._stopped.set()
        await asyncio.to_thread(self._thread.join, 1.0)
        if left:
            log.warning("Kafka producer closed after %d s grace - %d message(s) undelivered",
                        SHUTDOWN_GRACE_S, left)
        else:
            log.info("Kafka producer closed - buffered records delivered")


# --- a binding's consumer ----------------------------------------------------------------


async def invoke_function(target: Target, dataset: dict[str, Any], record: Record,
                          ttl_ms: int) -> int:
    """Call a binding's function with the dataset as its body and return the status of its
    answer. The call continues the trace of the record's ``traceparent`` as a child of the
    publisher's span - a record without one starts a trace - and carries the business
    correlation id of the record's ``cid`` header, a new one when it has none."""
    header: dict[str, str] = dataset["header"]
    trace = parse_traceparent(header.get(TRACEPARENT))
    trace_id = trace[0] if trace else uuid.uuid4().hex
    cid = header.get(CID_HEADER) or uuid.uuid4().hex
    with trace_context(trace_id, f"KAFKA /{record.topic}", my_correlation_id=cid,
                       span_id=trace[1] if trace else None):
        reply = await PostOffice(registry=default_registry).request(
            target.route, dataset, timeout_ms=ttl_ms, from_route=ADAPTER_ROUTE)
    return reply.get_status()


class BindingConsumer:
    """One binding at work: a consumer of its own, and a task that polls a record, hands it to
    its function and commits its offset, one record at a time."""

    def __init__(self, binding: Binding, template: Mapping[str, str], policy: RetryPolicy,
                 publisher: Publisher | None):
        self.binding = binding
        self._policy = policy
        self._publisher = publisher
        plan = consumer_plan(template, binding, policy)
        self._config = plan.config
        self._optimistic = plan.optimistic
        if plan.conflicts:
            log.warning("%s=auto resolved to classic for %s - %s cannot be used with the "
                        "consumer rebalance protocol; remove the setting(s) to let auto try it",
                        GROUP_PROTOCOL, binding.label, ", ".join(plan.conflicts))
        if plan.short_interval_ms is not None:
            log.warning("%s=%s for %s is below the %d ms its retries can take - the group may "
                        "take the partitions away while a record is in work",
                        MAX_POLL_INTERVAL_MS, plan.config[MAX_POLL_INTERVAL_MS], binding.label,
                        plan.short_interval_ms)
        self._errors: list[Any] = []
        self._consumer: Any = None
        self._task: asyncio.Task[None] | None = None
        self._running = False

    async def start(self) -> None:
        await self._build()
        self._running = True
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"kafka-flow-{self.binding.topic}")

    async def _build(self) -> None:
        # an error the client reports on its own arrives in the event loop and waits for the poll
        self._consumer = _new_consumer(self._config, self._errors.append)
        await self._consumer.subscribe([self.binding.topic])

    async def _run(self) -> None:
        failures = 0
        while self._running:
            try:
                failures = await self._poll_once(failures)
            except asyncio.CancelledError:
                raise
            # stay alive: a binding that has died is silent until the application restarts
            except Exception as e:  # noqa: BLE001
                failures = await self._failed(failures, _reason(e), _error_of(e), True)

    async def _poll_once(self, failures: int) -> int:
        message = await self._consumer.poll(POLL_TIMEOUT_S)
        reported = bool(self._errors)
        while self._errors and self._running:
            error = self._errors.pop(0)
            failures = await self._failed(failures, error.str() or "client error", error, False)
        if message is None:
            # a poll that brought nothing and no error ends a run of failures
            return failures if reported else 0
        error = message.error()
        if error is not None:
            return await self._failed(failures, error.str() or "consumer error", error, True)
        record = record_of(message)
        if await deliver(record, self.binding, self._policy, invoke_function,
                         self._publisher.publish_confirmed if self._publisher else None,
                         self._pause):
            await self._commit(message)
        return 0

    async def _commit(self, message: Any) -> None:
        try:
            await self._consumer.commit(message=message, asynchronous=False)
        except asyncio.CancelledError:
            raise
        # routine after a rebalance: the record comes again to whoever owns the partition now
        except Exception as e:  # noqa: BLE001
            log.warning("Offset commit for %s failed; records will redeliver - %s",
                        self.binding.topic, _reason(e))

    async def _pause(self, ms: int) -> bool:
        """Wait between two attempts; False when the application is stopping."""
        waited = 0
        while waited < ms and self._running:
            step = min(100, ms - waited)
            await asyncio.sleep(step / 1000)
            waited += step
        return self._running

    async def _failed(self, failures: int, reason: str, error: Any, polled: bool) -> int:
        """A client error. The one that says the broker has no consumer protocol resolves
        ``auto`` to ``classic``, once. A fatal one pauses the binding - one second, doubling up
        to thirty - and gives it a new consumer. Of the others, one that the poll returned
        pauses the binding too, unless the client retries it by itself; one that the client
        reports on its own is a line, since the client keeps trying."""
        code = error.code() if error is not None else None
        # a fatal error arrives under its own code, and its flag is not always set
        fatal = error is not None and (bool(error.fatal()) or code == ERR_FATAL)
        if self._optimistic and consumer_protocol_rejected(code, reason):
            self._optimistic = False
            self._config[GROUP_PROTOCOL] = "classic"
            log.warning("%s=auto resolved to classic for %s - the broker does not support the "
                        "consumer rebalance protocol (%s); rejoining with the classic protocol",
                        GROUP_PROTOCOL, self.binding.label, reason)
            await self._rebuild()
            return 0
        if not fatal and (not polled or (error is not None and error.retriable())):
            repeats.log(logging.WARNING, f"Kafka client error on {self.binding.topic}; "
                                         f"the client retries - {reason}")
            return failures
        failures += 1
        pause = failure_pause_ms(failures)
        log.error("Kafka flow consumer for %s caught an error (failure #%d); pausing %d ms "
                  "before it continues - %s", self.binding.topic, failures, pause, reason)
        await self._pause(pause)
        if fatal and self._running:
            await self._rebuild()
        return failures

    async def _rebuild(self) -> None:
        self._errors.clear()
        with contextlib.suppress(Exception):
            await self._consumer.close()
        try:
            await self._build()
        # the next poll fails on the closed consumer and comes back here after its pause
        except Exception as e:  # noqa: BLE001
            log.error("Unable to rebuild the consumer for %s - %s", self.binding.label, _reason(e))

    async def stop(self) -> None:
        """Stop polling - the record in work gets the grace to finish - and close the consumer,
        which leaves its group at once, so its partitions move to the members that stay."""
        self._running = False
        task = self._task
        if task is not None:
            try:
                await asyncio.wait_for(task, SHUTDOWN_GRACE_S)
            except TimeoutError:
                log.warning("Kafka flow consumer for %s did not stop within %d s - forcing",
                            self.binding.topic, SHUTDOWN_GRACE_S)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("Kafka flow consumer for %s stopped with an error - %s",
                            self.binding.topic, _reason(e))
        if self._consumer is not None:
            try:
                await self._consumer.close()
                log.info("Kafka flow consumer for %s closed - left group %s",
                         self.binding.topic, self.binding.group)
            except Exception as e:  # noqa: BLE001
                log.warning("Kafka flow consumer for %s closed with an error - %s",
                            self.binding.topic, _reason(e))


def _error_of(error: BaseException) -> Any:
    """The client's error object inside an exception of the client, else None."""
    first = error.args[0] if error.args else None
    return first if hasattr(first, "fatal") and hasattr(first, "retriable") else None


# --- the health probe ----------------------------------------------------------------------


class HealthCheck:
    """``kafka.health``: one Metadata request. It joins no group, commits nothing and needs no
    grant: a broker answers it with the topics the principal may see, which may be none."""

    def __init__(self) -> None:
        self._born = time.monotonic()
        self._lock = asyncio.Lock()
        self._client: Any = None
        self._href: str | None = None
        self._ready = False
        self._warming = False

    def _template(self) -> dict[str, str]:
        """The probe's settings, read when a client is built and again after a failure, so a
        credential that lands after the start is picked up. The consumer's template, or the
        producer's on an application that only produces."""
        config = app_config()
        settings = load_settings(config)
        if settings.consumer_enabled or not settings.producer_enabled:
            template = load_template(config, CONSUMER_TEMPLATE, "kafka-consumer",
                                     EMBEDDED_CONSUMER_TEMPLATE)
        else:
            template = load_template(config, PRODUCER_TEMPLATE, "kafka-producer",
                                     EMBEDDED_PRODUCER_TEMPLATE)
        return probe_config(template)

    def href(self) -> str:
        if self._href is None:
            try:
                self._href = self._template().get(BOOTSTRAP_SERVERS, SERVICE_NAME)
            except (KafkaConfigError, OSError):
                return SERVICE_NAME
        return self._href

    async def check(self, kind: str | None) -> Any:
        if kind == "info":
            return {"service": SERVICE_NAME, "href": self.href()}
        if kind != "health":
            raise AppException(400, "type must be info or health")
        config = app_config()
        grace_s = _duration(config, HEALTH_GRACE, DEFAULT_HEALTH_GRACE) / 1000
        if not self._ready and time.monotonic() - self._born < grace_s:
            # the client and the application start first: probe aside, answer in the meantime
            if not self._warming:
                self._warming = True
                task = asyncio.get_running_loop().create_task(self._warm_up(), name="kafka-health")
                _BACKGROUND.add(task)
                task.add_done_callback(_BACKGROUND.discard)
            return {"status": PLACEHOLDER}
        return await self.probe()

    async def _warm_up(self) -> None:
        try:
            await self.probe()
            if self._ready:
                log.info("%s health check is ready", SERVICE_NAME)
        finally:
            self._warming = False

    async def probe(self) -> Any:
        """Ask the cluster for its metadata. A cluster that answers is up; a configuration no
        client can be built from, and a cluster that does not answer, are a 503 that says which."""
        async with self._lock:
            timeout_s = _duration(app_config(), HEALTH_TIMEOUT, DEFAULT_HEALTH_TIMEOUT) / 1000
            if self._client is None:
                try:
                    template = self._template()
                    self._href = template.get(BOOTSTRAP_SERVERS, SERVICE_NAME)
                    self._client = _new_admin(template)
                except Exception as e:  # noqa: BLE001
                    return _down(f"Kafka client configuration is unusable - {_reason(e)}")
            try:
                metadata = await asyncio.to_thread(_ask_metadata, self._client, timeout_s)
            except Exception as e:  # noqa: BLE001
                self._client = None
                return _down(f"Kafka cluster is not reachable - {_reason(e)}")
            self._ready = True
            return {"status": REACHABLE, "topics": len(metadata.topics), "href": self.href()}


def _down(text: str) -> EventEnvelope:
    """A dependency that is down: the status the health aggregation reads, and the reason with
    its code for the reader."""
    return EventEnvelope().set_status(503).set_body({"text": text, "code": 503})


# --- the runtime ---------------------------------------------------------------------------


class Runtime:
    """What this extension runs in an application: the publisher and the bindings' consumers."""

    def __init__(self) -> None:
        self.settings = Settings()
        self.publisher: Publisher | None = None
        self.consumers: list[BindingConsumer] = []
        self.health = HealthCheck()
        self.started = False

    async def start(self, config: AppConfig | None = None) -> None:
        """Start the clients: the producer, then one consumer for each binding of the adapter
        file. Everything is validated before a client is opened."""
        config = config or app_config()
        self.settings = settings = load_settings(config)
        self.started = True
        if not settings.producer_enabled and not settings.consumer_enabled:
            log.warning("%s and %s are both false - Minimalist Kafka is inert",
                        PRODUCER_ENABLED, CONSUMER_ENABLED)
            return
        bindings: list[Binding] = []
        template: dict[str, str] = {}
        if settings.adapter is not None and settings.consumer_enabled:
            bindings = load_bindings(load_adapter(config, settings.adapter),
                                     default_registry.routes(), settings.producer_enabled)
            template = load_template(config, CONSUMER_TEMPLATE, "kafka-consumer",
                                     EMBEDDED_CONSUMER_TEMPLATE)
        elif settings.adapter is not None:
            log.info("%s is false - no Kafka flow adapter consumer starts", CONSUMER_ENABLED)
        if settings.producer_enabled:
            self.publisher = Publisher(producer_config(load_template(
                config, PRODUCER_TEMPLATE, "kafka-producer", EMBEDDED_PRODUCER_TEMPLATE)))
        for binding in bindings:
            consumer = BindingConsumer(binding, template, settings.policy, self.publisher)
            await consumer.start()
            self.consumers.append(consumer)
            log.info("Kafka flow adapter binding: %s -> second-level routing (%d rules + "
                     "default) (consumer group '%s'%s, task ttl %ds%s)", binding.label,
                     len(binding.rules.rules), binding.group,
                     ", serializer 'json'" if binding.json_serializer else "",
                     binding.ttl_ms // 1000,
                     f", dlq-topic '{binding.dlq_topic}'" if binding.dlq_topic else "")

    async def shutdown(self) -> None:
        """Close every consumer, then the producer; safe when nothing was started."""
        consumers, self.consumers = self.consumers, []
        for consumer in consumers:
            await consumer.stop()
        publisher, self.publisher = self.publisher, None
        if publisher is not None:
            await publisher.close()

    def require_publisher(self) -> Publisher:
        """The publisher, or the reason there is none - by the setting that says so, never a
        route that is not found."""
        if self.publisher is not None:
            return self.publisher
        if not self.settings.producer_enabled:
            raise AppException(500, f"Kafka producer is disabled ({PRODUCER_ENABLED}=false); "
                                    "cannot publish")
        raise AppException(503, "Kafka producer is not started")


runtime = Runtime()
# the tasks that answer a caller or warm the probe up: held here so that none is collected
_BACKGROUND: set[asyncio.Task[Any]] = set()


async def _boot() -> None:
    """Start inside the serving loop, before the first request; a start that fails stops the
    application, by the name of what is wrong."""
    try:
        await runtime.start()
    except Exception as exc:
        log.error("Minimalist Kafka cannot start - %s", _reason(exc))
        await runtime.shutdown()
        raise SystemExit(1) from exc


# --- the functions -------------------------------------------------------------------------


async def _answer(done: asyncio.Future[str | None], request: EventEnvelope) -> None:
    """Answer a caller when the delivery of its record is known: with an empty body, or with
    the failure as an error. It runs in the execution's context, so the answer carries the
    execution's span, its annotations and the time until the delivery was known."""
    failure = await done
    reply = EventEnvelope(to=request.reply_to)
    if failure is not None:
        reply.set_status(500).set_body(f"Kafka delivery failed - {failure}")
    if request.cid:
        reply.set_correlation_id(request.cid)
    if not default_registry.send_event(reply):
        log.debug("The caller of %s is gone - its answer is dropped", NOTIFICATION_ROUTE)


@preload(route=NOTIFICATION_ROUTE, instances=NOTIFICATION_INSTANCES, interceptor=True)
async def simple_kafka_notification(headers: dict[str, str], event: EventEnvelope) -> None:
    """Publish an event to the topic its ``topic`` header names. The function hands the record
    to the client and its worker takes the next event; a caller that gave a reply address is
    answered when the broker has acknowledged the record, and one that gave none is not
    answered - a delivery that fails is in the log either way."""
    record = outbound_record(headers, event.body, get_trace())
    # checked last: what the caller got wrong comes before what the installation switched off
    publisher = runtime.require_publisher()
    if not event.reply_to:
        await publisher.publish(record)
        return
    loop = asyncio.get_running_loop()
    done: asyncio.Future[str | None] = loop.create_future()

    def settle(failure: str | None) -> None:
        if not done.done():
            done.set_result(failure)

    await publisher.publish(record, settle)
    task = loop.create_task(_answer(done, event), name="kafka-answer")
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


@preload(route=HEALTH_ROUTE, instances=HEALTH_INSTANCES, private=True)
async def kafka_health(headers: dict[str, str], _body: Body) -> Any:
    """Health check speaking the engines' interface contract (``type=info`` / ``type=health``):
    the cluster's address, and whether it answers a Metadata request."""
    return await runtime.health.check(headers.get("type"))


def _attach() -> None:
    # the clients start inside the serving loop and stop when the application starts to stop
    platform.on_startup(_boot)
    platform.on_shutdown(runtime.shutdown)


if __name__ == "__main__":
    _attach()
    platform.run()
else:
    # imported by an application file, or loaded by mercury-serve
    _attach()
