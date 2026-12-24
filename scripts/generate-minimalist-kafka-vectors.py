"""Write tests/vectors/minimalist-kafka-vectors.json, the contract file of the packs' Minimalist
Kafka extension, which mercury-nodejs holds byte for byte.

The cases below are the inputs, written by hand. The expected values are computed here by the
Python extension (extensions/minimalist-kafka/minimalist_kafka.py), so the file is read after
every change: a value that changes is a change of the contract in both packs. The routing rule
cases are also run against the Java engine's RoutingRuleSet when the contract changes
(mercury-composable, system/minimalist-kafka), which is the reference for them.

    .venv/bin/python scripts/generate-minimalist-kafka-vectors.py          write the file
    .venv/bin/python scripts/generate-minimalist-kafka-vectors.py --check  compare, exit 1 on a difference
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "extensions" / "minimalist-kafka" / "minimalist_kafka.py"
VECTORS = ROOT / "tests" / "vectors" / "minimalist-kafka-vectors.json"

sys.path.insert(0, str(ROOT / "src"))
from mercury_composable import AppConfig, AppException
from mercury_composable.config import load_yaml

_spec = importlib.util.spec_from_file_location("minimalist_kafka_for_vectors", MODULE)
assert _spec is not None and _spec.loader is not None
kafka: Any = importlib.util.module_from_spec(_spec)
sys.modules["minimalist_kafka_for_vectors"] = kafka
_spec.loader.exec_module(kafka)

DESCRIPTION = (
    "The shared vectors of the packs' Minimalist Kafka extension (RFC-0022 in mercury-composable, "
    "section 11 of draft-design-specs/ask-a-person-protocol.md): the pure half of the extension, "
    "run by mercury-python and mercury-nodejs against the same file. Bytes are written as "
    "{text} when they are UTF-8 and as {base64} when they are not; null is no value. "
    "load_cases: an adapter file (yaml), the routes the application has registered and whether "
    "the producer is enabled give the bindings, or the exact error that stops the start "
    "(error_starts where the text ends in the runtime's own words). rule_cases: a binding's "
    "'flows' and, for each record (headers, body), the route its function is found under; a body "
    "is {json} for a decoded map or list and bytes otherwise. dataset_cases: what a function "
    "receives for a record, with and without serializer 'json'. trace_cases: a traceparent read "
    "and written. publish_cases: the record simple.kafka.notification hands to the client for an "
    "event's headers, its body and its trace, or the status and the exact error. template_cases: "
    "a client template (properties or yaml) under application settings gives the client's "
    "settings and the keys left out as a Java client's own. plan_cases: a binding's consumer "
    "settings over a template. producer_cases and probe_cases: the producer's settings and the "
    "health probe's. protocol_cases: which client error resolves group.protocol=auto to classic. "
    "pause_cases: the pause after the nth failure in a row. delivery_cases: one record handed to "
    "its function - the answers of the attempts in order (a status, or 'error' for a call that "
    "fails outside the function), the dead-letter write and whether the application stops during "
    "a pause - give the attempts, the pauses, the dead letter and whether the offset is "
    "committed. A JSON body in these cases holds no fraction and no key that reads as a whole "
    "number, which the two runtimes write differently."
)

ROUTES = ["inbox.intake", "inbox.other", "orders.eu", "orders.us", "refund.processor"]


def wire(value: bytes | None) -> dict[str, str] | None:
    """Bytes as the file holds them."""
    if value is None:
        return None
    try:
        return {"text": value.decode("utf-8")}
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(value).decode("ascii")}


def unwire(held: dict[str, str] | None) -> bytes | None:
    if held is None:
        return None
    return held["text"].encode("utf-8") if "text" in held else base64.b64decode(held["base64"])


def record_of(held: dict[str, Any]) -> Any:
    return kafka.Record(
        topic=held["topic"], partition=held["partition"], offset=held["offset"],
        timestamp=held["timestamp"], key=unwire(held.get("key")),
        headers=tuple((name, unwire(value)) for name, value in held.get("headers", [])),
        value=unwire(held.get("value")))


def body_of(held: Any) -> Any:
    """A case's body: {json} is the decoded value, {text} and {base64} are bytes, null is none."""
    if held is None:
        return None
    return held["json"] if "json" in held else unwire(held)


def held_body(body: Any) -> Any:
    if body is None:
        return None
    return wire(body) if isinstance(body, bytes) else {"json": body}


def refusal(error: Exception) -> dict[str, Any]:
    if isinstance(error, AppException):
        return {"status": error.status, "error": error.message}
    return {"error": str(error)}


# --- the adapter file ------------------------------------------------------------------------

LOAD_CASES: list[dict[str, Any]] = [
    {"name": "one binding with its defaults",
     "yaml": "consumer:\n  - topic: 'ask-person'\n    flows:\n      - 'default -> task://inbox.intake'\n"},
    {"name": "every key that version 1 serves",
     "yaml": ("consumer:\n  - topic: 'ask-person'\n    group: 'inbox-dashboard'\n"
              "    serializer: 'json'\n    ttl: '5m'\n    dlq-topic: 'ask-person-dlq'\n    flows:\n"
              "      - 'input.header.type(question) -> task://inbox.intake'\n"
              "      - 'input.body.order.region(eu-*) -> task://orders.eu'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "two bindings, validated in their order",
     "yaml": ("consumer:\n  - topic: 'ask-person'\n    flows: ['default -> task://inbox.intake']\n"
              "  - topic: 'notify-person'\n    group: 'notices'\n    flows: ['default -> task://inbox.other']\n")},
    {"name": "the serializer in any letter case",
     "yaml": "consumer:\n  - topic: 't'\n    serializer: 'JSON'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl as a number is seconds",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: 45\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl in milliseconds",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: '250ms'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl in hours",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: '2h'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a topic that reads as a number is its text",
     "yaml": "consumer:\n  - topic: 2026\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "white space around a value is not part of it",
     "yaml": "consumer:\n  - topic: '  ask-person  '\n    group: ' g '\n    flows: ['  default   ->   task://inbox.intake  ']\n"},
    {"name": "a key the grammar does not know is ignored",
     "yaml": "consumer:\n  - topic: 't'\n    concurrency: 4\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "the switches version 1 does not serve may be written as off",
     "yaml": ("consumer:\n  - topic: 't'\n    auto-commit: false\n    schema:\n      enabled: 'False'\n"
              "    flows: ['default -> task://inbox.intake']\n")},
    {"name": "a dead-letter topic with the producer enabled",
     "yaml": "consumer:\n  - topic: 't'\n    dlq-topic: 't-dlq'\n    flows: ['default -> task://inbox.intake']\n"},
    # --- the file's shape
    {"name": "an empty file", "yaml": ""},
    {"name": "no consumer list", "yaml": "producer: {}\n"},
    {"name": "an empty consumer list", "yaml": "consumer: []\n"},
    {"name": "a consumer that is a map", "yaml": "consumer:\n  topic: 't'\n"},
    {"name": "an entry that is no map", "yaml": "consumer:\n  - 'ask-person'\n"},
    # --- the topic
    {"name": "a topic pattern is refused by name",
     "yaml": "consumer:\n  - topic-pattern: 'orders-.*'\n    group: 'g'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "no topic", "yaml": "consumer:\n  - flows: ['default -> task://inbox.intake']\n"},
    {"name": "a blank topic", "yaml": "consumer:\n  - topic: '  '\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a topic that is a list",
     "yaml": "consumer:\n  - topic: ['a', 'b']\n    flows: ['default -> task://inbox.intake']\n"},
    # --- the routing
    {"name": "a flow binding is refused by name", "yaml": "consumer:\n  - topic: 't'\n    flow: 'order-flow'\n"},
    {"name": "a flow binding is refused before its rules are read",
     "yaml": "consumer:\n  - topic: 't'\n    flow: 'order-flow'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "no rules", "yaml": "consumer:\n  - topic: 't'\n"},
    {"name": "rules that are no list",
     "yaml": "consumer:\n  - topic: 't'\n    flows: 'default -> task://inbox.intake'\n"},
    {"name": "an empty list of rules", "yaml": "consumer:\n  - topic: 't'\n    flows: []\n"},
    {"name": "a blank rule",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default -> task://inbox.intake', ' ']\n"},
    {"name": "a rule that is a map",
     "yaml": "consumer:\n  - topic: 't'\n    flows:\n      - default: 'task://inbox.intake'\n"},
    {"name": "a rule without an arrow",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default task://inbox.intake']\n"},
    {"name": "a flow target is refused by name",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default -> flow://order-flow']\n"},
    {"name": "a target of another scheme",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default -> http://inbox.intake']\n"},
    {"name": "a task target without a route",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default -> task://']\n"},
    {"name": "two defaults",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'default -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "no default",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['input.header.type(a) -> task://inbox.intake']\n"},
    {"name": "a selector of another kind",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.query.type(a) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a selector without a matcher",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.header.type -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a header selector without a name",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.header.(a) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a body selector without a key",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.body.(a) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a body selector with an empty step",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.body.order..type(a) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a body selector with a position that is no number",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.body.items[first].type(a) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a body selector with text after a position",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.body[0]type(a) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "an empty matcher",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.header.type( ) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "an empty regex",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.header.type(regex: ) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "a regex that does not compile", "error_starts": True,
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.header.type(regex: a(b) -> task://inbox.intake'\n"
              "      - 'default -> task://inbox.other'\n")},
    # --- the entry's other keys, in the order they are read
    {"name": "the Schema Registry is refused by name, nested",
     "yaml": ("consumer:\n  - topic: 't'\n    schema:\n      enabled: true\n"
              "    flows: ['default -> task://inbox.intake']\n")},
    {"name": "the Schema Registry is refused by name, as one key",
     "yaml": "consumer:\n  - topic: 't'\n    schema.enabled: 'TRUE'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a switch that is neither true nor false",
     "yaml": "consumer:\n  - topic: 't'\n    schema.enabled: 'yes'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a serializer other than json",
     "yaml": "consumer:\n  - topic: 't'\n    serializer: 'avro'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl of zero",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: '0s'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl that is no duration",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: 'soon'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl with a sign",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: '-5s'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl with its unit in upper case",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: '30S'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl that is a switch",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: true\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a ttl longer than a timer holds",
     "yaml": "consumer:\n  - topic: 't'\n    ttl: '25d'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "partition pinning is refused by name, also for partition 0",
     "yaml": "consumer:\n  - topic: 't'\n    partition: 0\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a dead-letter topic that is the source topic",
     "yaml": "consumer:\n  - topic: 't'\n    dlq-topic: 't'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "auto-commit is refused by name",
     "yaml": "consumer:\n  - topic: 't'\n    auto-commit: true\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a poll batch size is refused by name",
     "yaml": "consumer:\n  - topic: 't'\n    max-poll-records: 500\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a header name of the binding's own is refused by name, nested",
     "yaml": ("consumer:\n  - topic: 't'\n    trace:\n      id:\n        header: 'x-trace-id'\n"
              "    flows: ['default -> task://inbox.intake']\n")},
    {"name": "a header name of the binding's own is refused by name, as one key",
     "yaml": "consumer:\n  - topic: 't'\n    correlation.id.header: 'x-cid'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "a route that is not registered",
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default -> task://no.such.route']\n"},
    {"name": "a rule's route that is not registered",
     "yaml": ("consumer:\n  - topic: 't'\n    flows:\n      - 'input.header.type(a) -> task://no.such.route'\n"
              "      - 'default -> task://inbox.other'\n")},
    {"name": "an entry with two faults is refused for the one read first",
     "yaml": "consumer:\n  - topic: 't'\n    serializer: 'avro'\n    flows: ['default -> task://no.such.route']\n"},
    {"name": "the first entry that cannot be used stops the start",
     "yaml": ("consumer:\n  - topic: 'a'\n    flows: ['default -> task://inbox.intake']\n"
              "  - topic: 'b'\n    partition: 1\n    flows: ['default -> task://inbox.intake']\n"
              "  - topic: 'c'\n    flows: ['default -> task://no.such.route']\n")},
    # --- the producer switched off
    {"name": "a dead-letter topic with the producer disabled", "producer_enabled": False,
     "yaml": "consumer:\n  - topic: 't'\n    dlq-topic: 't-dlq'\n    flows: ['default -> task://inbox.intake']\n"},
    {"name": "the producer disabled is asked before any entry is read", "producer_enabled": False,
     "yaml": ("consumer:\n  - topic: 'a'\n    flows: ['default -> task://no.such.route']\n"
              "  - topic: 'b'\n    dlq-topic: 'b-dlq'\n    flows: ['default -> task://inbox.intake']\n")},
    {"name": "no dead-letter topic with the producer disabled", "producer_enabled": False,
     "yaml": "consumer:\n  - topic: 't'\n    flows: ['default -> task://inbox.intake']\n"},
]


def load_case(case: dict[str, Any]) -> dict[str, Any]:
    out = {"name": case["name"], "yaml": case["yaml"], "routes": case.get("routes", ROUTES),
           "producer_enabled": case.get("producer_enabled", True)}
    try:
        bindings = kafka.load_bindings(load_yaml(case["yaml"]), out["routes"], out["producer_enabled"])
    except kafka.KafkaConfigError as e:
        text = str(e)
        if case.get("error_starts"):
            marker = "regex is invalid: "
            out["expect"] = {"error_starts": text[:text.index(marker) + len(marker)]}
        else:
            out["expect"] = {"error": text}
        return out
    out["expect"] = {"bindings": [
        {"topic": b.topic, "group": b.group, "json": b.json_serializer, "ttl_ms": b.ttl_ms,
         "dlq_topic": b.dlq_topic, "rules": len(b.rules.rules),
         "targets": [t.route for t in b.rules.targets()]} for b in bindings]}
    return out


# --- the routing rules -----------------------------------------------------------------------

RULE_CASES: list[dict[str, Any]] = [
    {"name": "an exact header value, the first rule that matches, and the default",
     "flows": ["input.header.type(question) -> task://inbox.intake",
               "input.header.type(question) -> task://inbox.other",
               "input.header.type(order) -> task://orders.eu",
               "default -> task://refund.processor"],
     "records": [
         {"headers": {"type": "question"}},
         {"headers": {"type": "order"}},
         {"headers": {"type": "Question"}},
         {"headers": {"type": " question"}},
         {"headers": {"kind": "question"}},
         {"headers": {}},
     ]},
    {"name": "a header's name in any letter case, its value in the case that was written",
     "flows": ["input.header.Event-Type(Order) -> task://orders.eu", "default -> task://inbox.other"],
     "records": [
         {"headers": {"event-type": "Order"}},
         {"headers": {"EVENT-TYPE": "Order"}},
         {"headers": {"Event-Type": "order"}},
     ]},
    {"name": "a header's name with periods",
     "flows": ["input.header.x.event.kind(refund) -> task://refund.processor", "default -> task://inbox.other"],
     "records": [{"headers": {"x.event.kind": "refund"}}, {"headers": {"x": "refund"}}]},
    {"name": "a wildcard matches the whole value",
     "flows": ["input.header.type(order-*) -> task://orders.eu",
               "input.header.type(*-refund) -> task://refund.processor",
               "input.header.type(a*b*c) -> task://orders.us",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {"type": "order-"}},
         {"headers": {"type": "order-created"}},
         {"headers": {"type": "my-order-created"}},
         {"headers": {"type": "late-refund"}},
         {"headers": {"type": "late-refund-2"}},
         {"headers": {"type": "abc"}},
         {"headers": {"type": "a-b-b-c"}},
         {"headers": {"type": "ac"}},
         {"headers": {"type": "abcd"}},
     ]},
    {"name": "a wildcard's other characters are themselves",
     "flows": ["input.header.type(a.b*) -> task://orders.eu",
               "input.header.type(v[1]+*) -> task://orders.us",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {"type": "a.b1"}},
         {"headers": {"type": "aXb1"}},
         {"headers": {"type": "v[1]+x"}},
         {"headers": {"type": "v1x"}},
     ]},
    {"name": "a star alone matches every value, the empty one too, and no missing header",
     "flows": ["input.header.type(*) -> task://inbox.intake", "default -> task://inbox.other"],
     "records": [{"headers": {"type": ""}}, {"headers": {"type": "anything"}}, {"headers": {}}]},
    {"name": "two stars in a row are one",
     "flows": ["input.header.type(a**b) -> task://inbox.intake", "default -> task://inbox.other"],
     "records": [{"headers": {"type": "ab"}}, {"headers": {"type": "a--b"}}, {"headers": {"type": "ba"}}]},
    {"name": "a wildcard's star crosses a line break",
     "flows": ["input.body.note(urgent*) -> task://inbox.intake", "default -> task://inbox.other"],
     "records": [{"headers": {}, "body": {"json": {"note": "urgent\nsecond line"}}}]},
    {"name": "a wildcard's prefix and suffix do not share characters",
     "flows": ["input.header.type(ab*ba) -> task://inbox.intake", "default -> task://inbox.other"],
     "records": [{"headers": {"type": "aba"}}, {"headers": {"type": "abba"}}, {"headers": {"type": "ab-ba"}}]},
    {"name": "a regex matches the whole value",
     "flows": ["input.header.type(regex: ^shipment-(eu|us)$) -> task://orders.eu",
               "input.header.type(regex:a|b) -> task://orders.us",
               "input.header.type(regex: [a-z]+-[0-9]{3}) -> task://refund.processor",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {"type": "shipment-eu"}},
         {"headers": {"type": "shipment-us"}},
         {"headers": {"type": "shipment-asia"}},
         {"headers": {"type": "a"}},
         {"headers": {"type": "ab"}},
         {"headers": {"type": "item-123"}},
         {"headers": {"type": "item-1234"}},
         {"headers": {"type": "an item-123"}},
     ]},
    {"name": "a matcher may hold parentheses",
     "flows": ["input.header.type(a(b)) -> task://inbox.intake", "default -> task://inbox.other"],
     "records": [{"headers": {"type": "a(b)"}}, {"headers": {"type": "a(b"}}]},
    {"name": "white space around a rule's parts is not part of them",
     "flows": ["  input.header.type ( order )   ->   task://orders.eu  ", "default->task://inbox.other"],
     "records": [{"headers": {"type": "order"}}, {"headers": {"type": " order "}}]},
    {"name": "a key of a decoded map body",
     "flows": ["input.body.type(refund) -> task://refund.processor",
               "input.body.event.kind(refund) -> task://refund.processor",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {}, "body": {"json": {"type": "refund"}}},
         {"headers": {}, "body": {"json": {"event": {"kind": "refund"}}}},
         {"headers": {}, "body": {"json": {"event": {"kind": "order"}}}},
         {"headers": {}, "body": {"json": {"event": "refund"}}},
         {"headers": {}, "body": {"json": {}}},
     ]},
    {"name": "a position of a list, in a map and at the top",
     "flows": ["input.body.items[1].type(refund) -> task://refund.processor",
               "input.body[0].type(order) -> task://orders.eu",
               "input.body.grid[1][0](x) -> task://orders.us",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {}, "body": {"json": {"items": [{"type": "order"}, {"type": "refund"}]}}},
         {"headers": {}, "body": {"json": {"items": [{"type": "refund"}]}}},
         {"headers": {}, "body": {"json": [{"type": "order"}]}},
         {"headers": {}, "body": {"json": []}},
         {"headers": {}, "body": {"json": {"grid": [["a"], ["x", "y"]]}}},
         {"headers": {}, "body": {"json": {"items": {"1": {"type": "refund"}}}}},
     ]},
    {"name": "a value that is no text, and a body that was not decoded, match nothing",
     "flows": ["input.body.count(5) -> task://orders.eu",
               "input.body.ok(true) -> task://orders.us",
               "input.body.type(*) -> task://refund.processor",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {}, "body": {"json": {"count": 5}}},
         {"headers": {}, "body": {"json": {"count": "5"}}},
         {"headers": {}, "body": {"json": {"ok": True}}},
         {"headers": {}, "body": {"json": {"type": None}}},
         {"headers": {}, "body": {"json": {"type": {"name": "x"}}}},
         {"headers": {}, "body": {"text": "{\"type\":\"refund\"}"}},
         {"headers": {}, "body": None},
     ]},
    {"name": "a header rule reads the header, whatever the body holds",
     "flows": ["input.header.type(refund) -> task://refund.processor",
               "input.body.type(refund) -> task://orders.eu",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {"type": "refund"}, "body": {"json": {"type": "order"}}},
         {"headers": {"type": "order"}, "body": {"json": {"type": "refund"}}},
         {"headers": {"type": "order"}, "body": {"text": "refund"}},
     ]},
    {"name": "a key may hold a space and a closing bracket",
     "flows": ["input.body.order type(a) -> task://orders.eu",
               "input.body.x](b) -> task://orders.us",
               "default -> task://inbox.other"],
     "records": [
         {"headers": {}, "body": {"json": {"order type": "a"}}},
         {"headers": {}, "body": {"json": {"x]": "b"}}},
     ]},
]


def rule_case(case: dict[str, Any]) -> dict[str, Any]:
    rules = kafka.RoutingRuleSet.compile(case["flows"])
    records = []
    for record in case["records"]:
        held = {"headers": record["headers"], "body": record.get("body")}
        held["route"] = rules.select(record["headers"], body_of(record.get("body"))).route
        records.append(held)
    return {"name": case["name"], "flows": case["flows"], "records": records}


# --- a record's dataset ----------------------------------------------------------------------

def a_record(value: bytes | None, headers: list[tuple[str, bytes | None]] | None = None,
             key: bytes | None = None, topic: str = "ask-person", partition: int = 0,
             offset: int = 42) -> dict[str, Any]:
    held: dict[str, Any] = {"topic": topic, "partition": partition, "offset": offset,
                            "timestamp": 1766534400000}
    if key is not None:
        held["key"] = wire(key)
    held["headers"] = [[name, wire(raw)] for name, raw in (headers or [])]
    held["value"] = wire(value)
    return held


DATASET_CASES: list[dict[str, Any]] = [
    {"name": "a JSON object under serializer json is a map", "json": True,
     "record": a_record(b'{"type":"question","id":7,"tags":["a","b"],"none":null}',
                        [("type", b"question"), ("spec", b"ask-person/1")], key=b"k-1")},
    {"name": "the same record without the serializer is bytes", "json": False,
     "record": a_record(b'{"type":"question","id":7}', [("type", b"question")])},
    {"name": "a JSON array is a list", "json": True, "record": a_record(b'[{"a":1},{"a":2}]')},
    {"name": "white space around the JSON text is not part of it", "json": True,
     "record": a_record(b' \n\t{"a": "b"}\r\n ')},
    {"name": "a JSON number stays bytes", "json": True, "record": a_record(b"42")},
    {"name": "a JSON text stays bytes", "json": True, "record": a_record(b'"hello"')},
    {"name": "text that is no JSON stays bytes", "json": True, "record": a_record(b"{not json}")},
    {"name": "a JSON text cut short stays bytes", "json": True, "record": a_record(b'{"a":1')},
    {"name": "NaN is no JSON", "json": True, "record": a_record(b'{"a":NaN}')},
    {"name": "an object with text after it stays bytes", "json": True, "record": a_record(b'{"a":1} {"b":2}')},
    {"name": "an empty value is empty bytes", "json": True, "record": a_record(b"")},
    {"name": "no value is no body", "json": True, "record": a_record(None, key=b"k-2")},
    {"name": "a value that is no UTF-8 stays as it came", "json": True, "record": a_record(b"\xff\xfe{}")},
    {"name": "text beyond ASCII", "json": True,
     "record": a_record('{"name":"Zo\u00eb \u65e5\u672c \U0001f600"}'.encode(), [("who", "Zo\u00eb".encode())])},
    {"name": "a key of a JSON object written twice holds its last value", "json": True,
     "record": a_record(b'{"a":1,"a":2}')},
    {"name": "a header written twice holds its last value", "json": False,
     "record": a_record(b"x", [("type", b"first"), ("type", b"second")])},
    {"name": "a header without a value is empty text", "json": False,
     "record": a_record(b"x", [("flag", None), ("empty", b"")])},
    {"name": "a header that is no UTF-8 is read with the replacement character", "json": False,
     "record": a_record(b"x", [("raw", b"a\xffb")])},
    {"name": "an observer's tag for an engine is left out", "json": False,
     "record": a_record(b"x", [("x-mercury-tag-dt", b"tag"), ("X-Mercury-Tag-dt", b"kept"), ("type", b"t")])},
    {"name": "the record's own facts are the metadata", "json": False,
     "record": a_record(b"x", key="cl\u00e9".encode(), topic="notify-person", partition=3, offset=9007199254740991)},
]


def dataset_case(case: dict[str, Any]) -> dict[str, Any]:
    dataset = kafka.to_dataset(record_of(case["record"]), case["json"])
    return {**case, "expect": {"header": dataset["header"], "metadata": dataset["metadata"],
                               "body": held_body(dataset["body"])}}


# --- the trace context -----------------------------------------------------------------------

TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"

TRACE_CASES: list[dict[str, Any]] = [
    {"name": "a traceparent", "traceparent": f"00-{TRACE}-{SPAN}-01"},
    {"name": "white space around it", "traceparent": f"  00-{TRACE}-{SPAN}-01 "},
    {"name": "a flag that is not sampled", "traceparent": f"00-{TRACE}-{SPAN}-00"},
    {"name": "a field after the flags", "traceparent": f"00-{TRACE}-{SPAN}-01-extra"},
    {"name": "no header", "traceparent": None},
    {"name": "an empty header", "traceparent": ""},
    {"name": "three fields", "traceparent": f"00-{TRACE}-{SPAN}"},
    {"name": "a trace id in upper case", "traceparent": f"00-{TRACE.upper()}-{SPAN}-01"},
    {"name": "a trace id that is too short", "traceparent": f"00-{TRACE[:-1]}-{SPAN}-01"},
    {"name": "a span that is too long", "traceparent": f"00-{TRACE}-{SPAN}0-01"},
    {"name": "a span that is no hexadecimal", "traceparent": f"00-{TRACE}-{'g' * 16}-01"},
]

FORMAT_CASES: list[dict[str, Any]] = [
    {"name": "a trace id and a span in W3C form", "trace_id": TRACE, "span_id": SPAN},
    {"name": "a trace id with hyphens", "trace_id": "0af76519-16cd-43dd-8448-eb211c80319c", "span_id": SPAN},
    {"name": "a span of another length", "trace_id": TRACE, "span_id": "b7ad6b71"},
    {"name": "no span", "trace_id": TRACE, "span_id": None},
    {"name": "no trace id", "trace_id": None, "span_id": SPAN},
]


def trace_case(case: dict[str, Any]) -> dict[str, Any]:
    parsed = kafka.parse_traceparent(case["traceparent"])
    return {**case, "expect": None if parsed is None else {"trace_id": parsed[0], "span_id": parsed[1]}}


def format_case(case: dict[str, Any]) -> dict[str, Any]:
    return {**case, "expect": kafka.format_traceparent(case["trace_id"], case["span_id"])}


# --- a publish -------------------------------------------------------------------------------

PUBLISH_CASES: list[dict[str, Any]] = [
    {"name": "a map body is JSON, and the other headers travel",
     "headers": {"topic": "ask-person", "type": "question", "spec": "ask-person/1", "graph_id": "contract-review"},
     "body": {"json": {"type": "question", "question": "Approve?", "choices": ["yes", "no"], "seq": 3,
                       "ok": True, "none": None}}},
    {"name": "a list body is JSON", "headers": {"topic": "t"}, "body": {"json": [{"a": 1}, "b", 2]}},
    {"name": "bytes are the value as they are", "headers": {"topic": "t"}, "body": {"text": "plain text"}},
    {"name": "bytes that are no UTF-8", "headers": {"topic": "t"}, "body": {"base64": "//4AAQ=="}},
    {"name": "no body is a record without a value", "headers": {"topic": "t"}, "body": None},
    {"name": "JSON keeps the characters beyond ASCII and writes no space",
     "headers": {"topic": "t"},
     "body": {"json": {"name": "Zo\u00eb \u65e5\u672c \U0001f600", "quote": "a \"b\" \\ c", "line": "1\n2\t3"}}},
    {"name": "white space around the topic is not part of it", "headers": {"topic": "  ask-person "}, "body": None},
    {"name": "a partition", "headers": {"topic": "t", "partition": "3"}, "body": None},
    {"name": "partition 0", "headers": {"topic": "t", "partition": "0"}, "body": None},
    {"name": "the correlation id of the caller's own header",
     "headers": {"topic": "t", "cid": "order-1", "my_correlation_id": "txn-9"}, "body": None},
    {"name": "the correlation id of the caller's transaction",
     "headers": {"topic": "t", "my_correlation_id": "txn-9"}, "body": None},
    {"name": "no correlation id", "headers": {"topic": "t"}, "body": None},
    {"name": "a traceparent of this function's own span, never the caller's",
     "headers": {"topic": "t", "traceparent": "00-11111111111111111111111111111111-2222222222222222-01"},
     "trace": {"trace_id": TRACE, "span_id": SPAN}, "body": None},
    {"name": "no traceparent without a trace", "headers": {"topic": "t", "traceparent": "stale"}, "body": None},
    {"name": "no traceparent for a trace id that is not in W3C form",
     "headers": {"topic": "t"}, "trace": {"trace_id": "not-a-w3c-id", "span_id": SPAN}, "body": None},
    {"name": "the framework's own headers and an observer's tag stay behind",
     "headers": {"topic": "t", "version": "2", "my_route": "caller", "my_trace_id": "x", "my_trace_path": "GET /a",
                 "x-mercury-tag-dt": "tag", "X-Custom": "kept", "empty": ""},
     "body": None},
    # --- refusals
    {"name": "no topic", "headers": {"type": "question"}, "body": {"json": {}}},
    {"name": "a blank topic", "headers": {"topic": "  "}, "body": None},
    {"name": "a partition that is no whole number", "headers": {"topic": "t", "partition": "one"}, "body": None},
    {"name": "a partition with a sign", "headers": {"topic": "t", "partition": "-1"}, "body": None},
    {"name": "a partition beyond a client's range", "headers": {"topic": "t", "partition": "2147483648"}, "body": None},
    {"name": "a subject asks for the Schema Registry", "headers": {"topic": "t", "subject": "orders-value"}, "body": None},
    {"name": "a body that is text", "headers": {"topic": "t"}, "body": {"json": "text"}},
    {"name": "a body that is a number", "headers": {"topic": "t"}, "body": {"json": 5}},
    {"name": "a body that is a switch", "headers": {"topic": "t"}, "body": {"json": False}},
]


def publish_case(case: dict[str, Any]) -> dict[str, Any]:
    held = {"name": case["name"], "headers": case["headers"], "body": case["body"], "trace": case.get("trace")}
    trace = case.get("trace")
    info = None if trace is None else kafka.TraceInfo(
        route="simple.kafka.notification", trace_id=trace["trace_id"], trace_path="POST /api/x",
        span_id=trace["span_id"])
    try:
        record = kafka.outbound_record(case["headers"], body_of(case["body"]), info)
    except AppException as e:
        held["expect"] = refusal(e)
        return held
    held["expect"] = {"topic": record.topic, "partition": record.partition, "value": wire(record.value),
                      "headers": {name: wire(raw) for name, raw in record.headers.items()}}
    return held


# --- the client templates --------------------------------------------------------------------

TEMPLATE_CASES: list[dict[str, Any]] = [
    {"name": "key=value lines, comments and blank lines", "yaml": False,
     "text": ("# the consumer\n! another comment\n\nbootstrap.servers = 127.0.0.1:9092\n"
              "  auto.offset.reset=earliest  \nno separator here\nclient.id=a=b\n")},
    {"name": "lines that end as Windows writes them", "yaml": False,
     "text": "bootstrap.servers=broker:9092\r\nacks=all\r\n"},
    {"name": "a reference to a setting, with and without a default", "yaml": False,
     "settings": {"kafka.test.servers": "broker-1:9092,broker-2:9092"},
     "text": ("bootstrap.servers=${kafka.test.servers:127.0.0.1:9092}\n"
              "auto.offset.reset=${kafka.test.reset:earliest}\ngroup.protocol=${kafka.test.protocol:auto}\n")},
    {"name": "a value that resolves to nothing leaves its key out", "yaml": False,
     "text": ("bootstrap.servers=127.0.0.1:9092\nsecurity.protocol=${kafka.test.security}\n"
              "sasl.mechanism=${kafka.test.mechanism:}\nclient.id=\n")},
    {"name": "a reference inside a longer value", "yaml": False,
     "settings": {"kafka.test.host": "broker"},
     "text": "bootstrap.servers=${kafka.test.host:localhost}:${kafka.test.port:9092}\n"},
    {"name": "a Java client's own keys are left out, by name", "yaml": False,
     "text": ("bootstrap.servers=127.0.0.1:9092\n"
              "key.deserializer=org.apache.kafka.common.serialization.StringDeserializer\n"
              "value.deserializer=org.apache.kafka.common.serialization.ByteArrayDeserializer\n"
              "partitioner.class=org.example.Partitioner\n"
              "sasl.login.callback.handler.class=org.example.LoginHandler\nacks=all\n")},
    {"name": "a yaml template, nested and as one key", "yaml": True,
     "settings": {"kafka.test.servers": "broker:9092"},
     "text": ("bootstrap:\n  servers: '${kafka.test.servers:127.0.0.1:9092}'\n"
              "auto.offset.reset: 'earliest'\ngroup:\n  protocol: 'classic'\n")},
    {"name": "a yaml template's numbers and switches are their text", "yaml": True,
     "text": "bootstrap.servers: 'b:9092'\nlinger.ms: 5\nenable.idempotence: true\nfetch.min.bytes: ~\n"},
    {"name": "a yaml template's list is refused", "yaml": True,
     "text": "bootstrap.servers:\n  - 'a:9092'\n  - 'b:9092'\n"},
    {"name": "an empty properties template", "yaml": False, "text": ""},
    {"name": "an empty yaml template", "yaml": True, "text": ""},
]


def template_case(case: dict[str, Any]) -> dict[str, Any]:
    held = {"name": case["name"], "yaml": case["yaml"], "settings": case.get("settings", {}),
            "text": case["text"]}
    with tempfile.TemporaryDirectory() as folder:
        config = AppConfig(argv=[], app_dir=folder)
        for key, value in held["settings"].items():
            config.set(key, value)
        ignored: list[str] = []
        try:
            settings = kafka.parse_template(case["text"], case["yaml"], config.resolve_property, ignored.append)
        except kafka.KafkaConfigError as e:
            held["expect"] = {"error": str(e)}
            return held
    held["expect"] = {"config": settings, "ignored": ignored}
    return held


def a_binding(ttl_ms: int = 30000, topic: str = "ask-person", group: str = "inbox") -> dict[str, Any]:
    return {"topic": topic, "group": group, "ttl_ms": ttl_ms}


def binding_of(held: dict[str, Any], flows: list[str] | None = None, json_serializer: bool = False,
               dlq_topic: str | None = None) -> Any:
    return kafka.Binding(index=0, topic=held["topic"], group=held["group"],
                         rules=kafka.RoutingRuleSet.compile(flows or ["default -> task://inbox.intake"]),
                         json_serializer=json_serializer, ttl_ms=held["ttl_ms"], dlq_topic=dlq_topic)


DEFAULT_POLICY = {"max_retries": 3, "backoff_ms": 500, "dlq_timeout_ms": 10000}

PLAN_CASES: list[dict[str, Any]] = [
    {"name": "the group, a manual commit and the client's five minutes",
     "template": {"bootstrap.servers": "b:9092", "auto.offset.reset": "earliest"}, "binding": a_binding()},
    {"name": "auto starts with the consumer protocol",
     "template": {"bootstrap.servers": "b:9092", "group.protocol": "auto"}, "binding": a_binding()},
    {"name": "auto in any letter case", "template": {"group.protocol": " AUTO "}, "binding": a_binding()},
    {"name": "classic stays", "template": {"group.protocol": "classic"}, "binding": a_binding()},
    {"name": "consumer stays, and is no first try",
     "template": {"group.protocol": "consumer"}, "binding": a_binding()},
    {"name": "auto beside client-side tuning is classic",
     "template": {"group.protocol": "auto", "session.timeout.ms": "45000",
                  "partition.assignment.strategy": "cooperative-sticky"},
     "binding": a_binding()},
    {"name": "a template's auto-commit and group do not stand",
     "template": {"enable.auto.commit": "true", "group.id": "from-template"}, "binding": a_binding()},
    {"name": "a long deadline raises the poll interval",
     "template": {}, "binding": a_binding(ttl_ms=300000)},
    {"name": "more retries raise the poll interval",
     "template": {}, "binding": a_binding(ttl_ms=60000),
     "policy": {"max_retries": 9, "backoff_ms": 2000, "dlq_timeout_ms": 10000}},
    {"name": "no retries", "template": {}, "binding": a_binding(ttl_ms=400000),
     "policy": {"max_retries": 0, "backoff_ms": 500, "dlq_timeout_ms": 10000}},
    {"name": "the poll interval stops at the client's 24 hours",
     "template": {}, "binding": a_binding(ttl_ms=2147483647)},
    {"name": "a poll interval the template sets stays",
     "template": {"max.poll.interval.ms": "600000"}, "binding": a_binding()},
    {"name": "a poll interval the template sets below the binding's retries stays, with a warning",
     "template": {"max.poll.interval.ms": "60000"}, "binding": a_binding()},
    {"name": "a poll interval that is no number is left to the client",
     "template": {"max.poll.interval.ms": "five minutes"}, "binding": a_binding()},
]


def policy_of(held: dict[str, Any]) -> Any:
    return kafka.RetryPolicy(max_retries=held["max_retries"], backoff_ms=held["backoff_ms"],
                             dlq_timeout_ms=held["dlq_timeout_ms"])


def plan_case(case: dict[str, Any]) -> dict[str, Any]:
    held = {"name": case["name"], "template": case["template"], "binding": case["binding"],
            "policy": case.get("policy", DEFAULT_POLICY)}
    plan = kafka.consumer_plan(case["template"], binding_of(case["binding"]), policy_of(held["policy"]))
    held["expect"] = {"config": plan.config, "optimistic": plan.optimistic,
                      "conflicts": list(plan.conflicts), "short_interval_ms": plan.short_interval_ms}
    return held


PRODUCER_CASES: list[dict[str, Any]] = [
    {"name": "the partitioner that hashes a key as a Java client does",
     "template": {"bootstrap.servers": "b:9092", "acks": "all"}},
    {"name": "a partitioner the template sets stays",
     "template": {"bootstrap.servers": "b:9092", "partitioner": "consistent_random"}},
]

PROBE_CASES: list[dict[str, Any]] = [
    {"name": "how the cluster is reached, and nothing else",
     "template": {"bootstrap.servers": "b:9093", "client.id": "inbox", "security.protocol": "SASL_SSL",
                  "sasl.mechanism": "SCRAM-SHA-512", "sasl.username": "inbox", "ssl.ca.location": "/etc/ca.pem",
                  "group.protocol": "consumer", "auto.offset.reset": "earliest", "acks": "all",
                  "enable.idempotence": "true", "linger.ms": "0", "max.poll.interval.ms": "300000"}},
    {"name": "an empty template", "template": {}},
    # the switch's name begins with "enable.", as the names of settings that are no part of the probe do
    {"name": "a template that switches the verification of the server's certificate off",
     "template": {"bootstrap.servers": "b:9093", "security.protocol": "SSL",
                  "enable.ssl.certificate.verification": "false", "ssl.endpoint.identification.algorithm": "none",
                  "enable.auto.commit": "false", "enable.idempotence": "true", "group.protocol": "classic"}},
]

PROTOCOL_CASES: list[dict[str, Any]] = [
    {"name": "what the librdkafka client reports for a broker without the consumer protocol", "code": -150,
     "reason": ("Fatal error: Broker: API version not supported: ConsumerGroupHeartbeat fatal error: "
                "Broker: API version not supported")},
    {"name": "a fatal error of the heartbeat for another reason", "code": -150,
     "reason": ("Fatal error: Broker: Static consumer fenced by other consumer with same group.instance.id: "
                "ConsumerGroupHeartbeat fatal error")},
    {"name": "a fatal error of another request", "code": -150,
     "reason": "Fatal error: Broker: API version not supported: InitProducerId fatal error"},
    {"name": "the heartbeat refused as a feature", "code": -165,
     "reason": "Unsupported feature: ConsumerGroupHeartbeat not supported by the broker"},
    {"name": "the heartbeat refused as a version", "code": 35,
     "reason": "ConsumerGroupHeartbeat failed: Broker: Unsupported version"},
    {"name": "another request refused as a version", "code": 35, "reason": "ApiVersion failed: Unsupported version"},
    {"name": "the heartbeat refused for another reason", "code": 30,
     "reason": "ConsumerGroupHeartbeat failed: Broker: Group authorization failed"},
    {"name": "an error without a code", "code": None, "reason": "ConsumerGroupHeartbeat"},
]

PAUSE_CASES = [{"failures": n} for n in (1, 2, 3, 4, 5, 6, 7, 50)]


# --- one delivery ----------------------------------------------------------------------------

QUESTION = a_record(b'{"type":"question","id":7}', [("type", b"question"), ("cid", b"c-1")], key=b"k-1")

DELIVERY_CASES: list[dict[str, Any]] = [
    {"name": "the function answers: committed", "answers": [200]},
    {"name": "a status below 400 is success", "answers": [399]},
    {"name": "a failure, then success: one retry after its pause", "answers": [500, 200]},
    {"name": "a time-out is a failure like any other", "answers": [408, 200]},
    {"name": "a call that fails outside the function is retried too", "answers": ["error", 200]},
    {"name": "every attempt fails: the dead letter, then committed",
     "answers": [500], "dlq_topic": "ask-person-dlq", "dead_letter": "delivered"},
    {"name": "the dead letter names the last failure",
     "answers": [500, 400, "error", 503], "dlq_topic": "ask-person-dlq", "dead_letter": "delivered"},
    {"name": "the last failure was a call that failed outside the function",
     "answers": [500, 500, 500, "error"], "dlq_topic": "ask-person-dlq", "dead_letter": "delivered"},
    {"name": "no dead-letter topic: dropped and committed", "answers": [500]},
    {"name": "the dead-letter write fails: dropped and committed",
     "answers": [500], "dlq_topic": "ask-person-dlq", "dead_letter": "failed"},
    {"name": "no retries: the first failure is the last",
     "answers": [500], "dlq_topic": "ask-person-dlq", "dead_letter": "delivered",
     "policy": {"max_retries": 0, "backoff_ms": 500, "dlq_timeout_ms": 2000}},
    {"name": "the application stops during a pause: not committed",
     "answers": [500], "dlq_topic": "ask-person-dlq", "stopping_at_pause": 2},
    {"name": "the rule that matches names the function, on every attempt",
     "flows": ["input.header.type(question) -> task://inbox.intake", "default -> task://inbox.other"],
     "answers": [500, 500, 200]},
    {"name": "a rule on the decoded body",
     "flows": ["input.body.type(question) -> task://inbox.intake", "default -> task://inbox.other"],
     "json": True, "answers": [200]},
    {"name": "the same rule without the serializer falls to the default",
     "flows": ["input.body.type(question) -> task://inbox.intake", "default -> task://inbox.other"],
     "json": False, "answers": [200]},
    {"name": "a record without a key or a value is dead-lettered as it came",
     "record": a_record(None, [("type", b"tombstone"), ("flag", None)]),
     "answers": [422], "dlq_topic": "ask-person-dlq", "dead_letter": "delivered",
     "policy": {"max_retries": 1, "backoff_ms": 50, "dlq_timeout_ms": 10000}},
]


def delivery_case(case: dict[str, Any]) -> dict[str, Any]:
    held = {"name": case["name"], "flows": case.get("flows", ["default -> task://inbox.intake"]),
            "json": case.get("json", False), "ttl_ms": case.get("ttl_ms", 30000),
            "dlq_topic": case.get("dlq_topic"), "policy": case.get("policy", DEFAULT_POLICY),
            "record": case.get("record", QUESTION), "answers": case["answers"],
            "dead_letter": case.get("dead_letter"), "stopping_at_pause": case.get("stopping_at_pause")}
    binding = binding_of({"topic": held["record"]["topic"], "group": "inbox", "ttl_ms": held["ttl_ms"]},
                         held["flows"], held["json"], held["dlq_topic"])
    attempts: list[dict[str, Any]] = []
    pauses: list[int] = []
    written: list[dict[str, Any]] = []

    async def invoke(target: Any, _dataset: dict[str, Any], _record: Any, ttl_ms: int) -> int:
        answer = held["answers"][min(len(attempts), len(held["answers"]) - 1)]
        attempts.append({"route": target.route, "ttl_ms": ttl_ms})
        if answer == "error":
            raise RuntimeError("the call failed")
        return answer

    async def write(record: Any, timeout_ms: int) -> None:
        written.append({"topic": record.topic, "timeout_ms": timeout_ms, "key": wire(record.key),
                        "value": wire(record.value),
                        "headers": {name: wire(raw) for name, raw in record.headers.items()}})
        if held["dead_letter"] == "failed":
            raise RuntimeError("the write failed")

    async def pause(ms: int) -> bool:
        pauses.append(ms)
        return held["stopping_at_pause"] != len(pauses)

    commit = asyncio.run(kafka.deliver(record_of(held["record"]), binding, policy_of(held["policy"]), invoke,
                                       write if held["dead_letter"] else None, pause))
    held["expect"] = {"commit": commit, "attempts": attempts, "pauses": pauses,
                      "dead_letter": written[0] if written else None}
    return held


# --- the file --------------------------------------------------------------------------------

def build() -> str:
    document = {
        "contract": "minimalist-kafka",
        "version": 1,
        "description": DESCRIPTION,
        "load_cases": [load_case(case) for case in LOAD_CASES],
        "rule_cases": [rule_case(case) for case in RULE_CASES],
        "dataset_cases": [dataset_case(case) for case in DATASET_CASES],
        "trace_cases": [trace_case(case) for case in TRACE_CASES],
        "format_cases": [format_case(case) for case in FORMAT_CASES],
        "publish_cases": [publish_case(case) for case in PUBLISH_CASES],
        "template_cases": [template_case(case) for case in TEMPLATE_CASES],
        "plan_cases": [plan_case(case) for case in PLAN_CASES],
        "producer_cases": [{**case, "expect": kafka.producer_config(case["template"])}
                           for case in PRODUCER_CASES],
        "probe_cases": [{**case, "expect": kafka.probe_config(case["template"])} for case in PROBE_CASES],
        "protocol_cases": [{**case, "expect": kafka.consumer_protocol_rejected(case["code"], case["reason"])}
                           for case in PROTOCOL_CASES],
        "pause_cases": [{**case, "expect": kafka.failure_pause_ms(case["failures"])} for case in PAUSE_CASES],
        "delivery_cases": [delivery_case(case) for case in DELIVERY_CASES],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="compare with the file and write nothing")
    arguments = parser.parse_args()
    text = build()
    if arguments.check:
        held = VECTORS.read_text(encoding="utf-8") if VECTORS.is_file() else ""
        if held != text:
            print(f"{VECTORS.relative_to(ROOT)} is not what this script writes - run it without --check")
            return 1
        print(f"{VECTORS.relative_to(ROOT)} is what this script writes")
        return 0
    VECTORS.write_text(text, encoding="utf-8")
    print(f"wrote {VECTORS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
