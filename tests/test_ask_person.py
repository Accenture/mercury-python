"""Ask a person - the main flow (extensions/ask-person/ask_person.py).

The shared vectors first (tests/vectors/ask-person-vectors.json): the ticket issued, verified, tampered,
expired and rotated; the message validated in its fixed order and the event built; the re-advice and the
resume requests the reply page and endpoint send; the outcomes the invoker gets back; the row a message
becomes in the question record, the state an answer leaves and the record's transitions on the reference
store; a payload's one spelling and the one rule for a number, a duration and a switch; a time read
by the one reader of both packs, the white space around a text, and whole numbers past the ones a
double holds written to the record with every digit. Then the
function on the bus with channels that take, refuse and miss the event - the record
written before they are told - and the reply page and endpoint against a fake engine served in-process:
the page's shell and the wait read without resuming, the decisions forwarded with who decided prefixed to
each note and the answer recorded, an expired ticket refused before the engine is called, the two auth
modes (none, a signed access token against a JWKS the fake serves) with the page's sign-in configuration
and a channel app's bearer, the PostgreSQL store's statements on a recording fake of the pool, the host
hook that mounts the routes before the catch-all, the boot that fails by name, the health route and the
inspect command.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import hmac
import importlib.util
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import jwt
import pytest
import pytest_asyncio
from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from patching import set_attribute

from mercury_composable import FunctionRegistry, Platform, PostOffice, app_config, default_registry
from mercury_composable.server import EventApiServer

_TESTS = Path(__file__).resolve().parent
_MODULE = _TESTS.parent / "extensions" / "ask-person" / "ask_person.py"
_REST_YAML = _MODULE.parent / "resources" / "rest.yaml"

_spec = importlib.util.spec_from_file_location("ask_person_under_test", _MODULE)
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path, so its attributes are
# unknowable statically - Any tells every analyzer to trust the runtime
ask: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("ask_person_under_test", ask)
_spec.loader.exec_module(ask)

VECTORS: dict[str, Any] = json.loads((_TESTS / "vectors" / "ask-person-vectors.json").read_text("utf-8"))

KEY = "test-key-current"
PREVIOUS = "test-key-previous"
REPLY_URL = "https://ask.example.test"
APP_TOKEN = "channel-app-bearer"
ISSUER = "https://issuer.example.test"
AUDIENCE = "ask-person"

CALLS = [
    {"id": "toolu_01A", "name": "issue_refund", "route": "demo.refund.issue", "wait": True,
     "input": {"order_id": "ORD-1002", "amount": 174.0, "reason": "Shipment lost in transit"}},
    {"id": "toolu_02B", "name": "ask_owner", "ask": True, "wait": True,
     "input": {"question": "Refund in full or offer a replacement?", "options": ["refund", "replacement"]}},
    {"id": "toolu_03C", "name": "order_lookup", "route": "demo.order.lookup", "wait": False,
     "input": {"order_id": "ORD-1002"}},
]


def approval_message(**overrides: Any) -> dict[str, Any]:
    message: dict[str, Any] = {
        "kind": "approval",
        "graph_id": "order-assistant",
        "description": "Customer-support assistant: a refund waits for a supervisor",
        "correlation_id": "order-1002-case",
        "turn": 2,
        "node": "assist",
        "summary": "issue_refund for ORD-1002, 174.00 USD",
        "calls": CALLS,
        "ttl": "2d",
    }
    message.update(overrides)
    return message


def _names(section: str) -> list[str]:
    return [case["name"] for case in VECTORS[section]]


def _case(section: str, name: str) -> dict[str, Any]:
    return next(case for case in VECTORS[section] if case["name"] == name)


def _at(value: Any, place: list[Any]) -> Any:
    """What stands at a place of a value: the keys and the indexes that lead to it."""
    for step in place:
        value = value[step]
    return value


def _placed(value: Any, numbers: list[dict[str, Any]]) -> Any:
    """A copy of an exact case's value with each whole number at the place the case names - every digit, which
    the vector file gives as text since a JSON number that large is not exact in every reader."""
    value = json.loads(json.dumps(value))
    for number in numbers:
        _at(value, number["place"][:-1])[number["place"][-1]] = int(number["digits"])
    return value


# --- the shared vectors ---------------------------------------------------------------------------


def test_the_vector_file_is_the_shared_contract() -> None:
    assert VECTORS["contract"] == "ask-person"
    assert VECTORS["version"] == 6
    for section in ("ticket_cases", "verify_cases", "message_cases", "readvice_cases", "reply_cases",
                    "outcome_cases", "record_cases", "answer_cases", "transition_cases", "number_cases",
                    "switch_cases", "time_cases", "text_cases", "exact_cases"):
        assert VECTORS[section], section


@pytest.mark.parametrize("name", _names("ticket_cases"))
def test_ticket_cases(name: str) -> None:
    case = _case("ticket_cases", name)
    assert ask.issue_ticket(case["payload"], case["key"].encode()) == case["ticket"]


@pytest.mark.parametrize("name", _names("verify_cases"))
def test_verify_cases(name: str) -> None:
    case = _case("verify_cases", name)
    keys = [key.encode() for key in case["keys"]]
    if "payload" in case:
        assert ask.verify_ticket(case["ticket"], keys, case["now"]) == case["payload"]
    else:
        with pytest.raises(ask.TicketError) as refused:
            ask.verify_ticket(case["ticket"], keys, case["now"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["message"])


@pytest.mark.parametrize("name", _names("message_cases"))
def test_message_cases(name: str) -> None:
    case = _case("message_cases", name)
    if "event" in case:
        message = ask.validate_message(case["message"])
        assert ask.build_event(message, case["key"].encode(), case["reply_url"]) == case["event"]
    else:
        with pytest.raises(ask.AppException) as refused:
            ask.validate_message(case["message"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("readvice_cases"))
def test_readvice_cases(name: str) -> None:
    case = _case("readvice_cases", name)
    if "request" in case:
        request = ask.readvice_request(case["payload"], case["graphs"], case.get("headers"))
        sent = {"url": request.url, "headers": request.headers, "body": request.body}
        assert sent == case["request"]
    else:
        with pytest.raises(ask.ReplyError) as refused:
            ask.readvice_request(case["payload"], case["graphs"], case.get("headers"))
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("reply_cases"))
def test_reply_cases(name: str) -> None:
    case = _case("reply_cases", name)
    if "request" in case:
        request = ask.build_resume(case["payload"], case["decisions"], case["who"], case["at"], case["graphs"],
                                   case.get("headers"))
        sent = {"url": request.url, "headers": request.headers, "body": request.body}
        assert sent == case["request"]
    else:
        with pytest.raises(ask.ReplyError) as refused:
            ask.build_resume(case["payload"], case["decisions"], case["who"], case["at"], case["graphs"],
                             case.get("headers"))
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("outcome_cases"))
def test_outcome_cases(name: str) -> None:
    case = _case("outcome_cases", name)
    engine = case["engine"]
    assert ask.map_outcome(engine["status"], engine["body"], engine["error"]) == (case["status"], case["body"])


@pytest.mark.parametrize("name", _names("record_cases"))
def test_record_cases(name: str) -> None:
    case = _case("record_cases", name)
    key = ask.wait_key(case["event"])
    assert (list(key) if key else None) == case["key"]
    assert ask.row_fields(case["event"], case["now"]) == case["row"]


@pytest.mark.parametrize("name", _names("answer_cases"))
def test_answer_cases(name: str) -> None:
    case = _case("answer_cases", name)
    assert ask.answer_state(case["status"], case["body"]) == case["state"]


async def test_transition_cases_replay_on_the_reference_store() -> None:
    for case in VECTORS["transition_cases"]:
        store = ask.MemoryQuestionStore()
        results: list[Any] = []
        for step in case["steps"]:
            if step["op"] == "record":
                row = await store.record(step["event"], step["now"])
                results.append({"id": row.id, "seq": row.seq, "state": row.state, "ticket": row.ticket})
            elif step["op"] == "answer":
                state = ask.answer_state(step["status"], step["body"])
                row = await store.answer(tuple(step["key"]), step["decisions"], step["who"], state,
                                         {"status": step["status"], "body": step["body"]}, step["now"])
                results.append(None if row is None else
                               {"id": row.id, "seq": row.seq, "state": row.state, "answered_by": row.answered_by})
            elif step["op"] == "expire":
                changed = await store.expire(step["now"])
                results.append({"expired": [{"id": r.id, "seq": r.seq} for r in changed]})
            elif step["op"] == "since":
                rows = await store.since(step["seq"], step["limit"])
                results.append({"ids": [r.id for r in rows], "seqs": [r.seq for r in rows]})
        assert results == case["results"], case["name"]
        final = [
            {"id": r.id, "seq": r.seq, "kind": r.kind, "state": r.state, "ticket": r.ticket, "turn": r.turn,
             "requested_at": r.requested_at, "expires_at": r.expires_at, "updated_at": r.updated_at,
             "answered_by": r.answered_by, "outcome": r.outcome}
            for r in sorted((await store.since(0, 100)), key=lambda r: r.id)
        ]
        assert final == case["final"], case["name"]
        assert (await store.counts()) == {
            label: sum(1 for r in final if (r["state"] or r["kind"]) == label)
            for label in {r["state"] or r["kind"] for r in final}
        }


@pytest.mark.parametrize("name", _names("number_cases"))
def test_number_cases(name: str) -> None:
    """A value read as a whole number and as a duration: the one rule of both packs and of every extension."""
    case = _case("number_cases", name)
    assert ask.whole_number(case["value"]) == case["whole"]
    assert ask.duration_ms(case["value"]) == case["duration_ms"]


@pytest.mark.parametrize("name", _names("switch_cases"))
def test_switch_cases(name: str) -> None:
    """A switch: true or false, the default for no value and an empty one, and None - refused - for any other."""
    case = _case("switch_cases", name)
    on, off = (True, False) if case["switch"] == "default" else (case["switch"], case["switch"])
    assert ask.switch_value(case["value"], True) is on
    assert ask.switch_value(case["value"], False) is off


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("name", _names("time_cases"))
def test_time_cases(name: str) -> None:
    """A time a caller supplies, by the one reader of both packs: the instant to the millisecond and the text
    written back for it - or no time at all, and a stamp the store gave as text is then kept as it came."""
    case = _case("time_cases", name)
    moment = ask.parse_iso(case["text"])
    if case["ms"] is None:
        assert moment is None
        assert ask._stamp(case["text"]) == case["text"]
    else:
        assert (moment - _EPOCH) // timedelta(milliseconds=1) == case["ms"]
        assert ask._stamp(case["text"]) == case["stamp"]


@pytest.mark.parametrize("name", _names("text_cases"))
def test_text_cases(name: str, configure: Callable[[dict[str, Any]], Any]) -> None:
    """The white space around a text - the 24 characters of the number rule and no other - and what it decides:
    a setting's text loses it, and a required text of nothing else is missing, in both packs alike."""
    case = _case("text_cases", name)
    assert configure({**BASE, ask.OAUTH2_AUDIENCE: case["text"]}).oauth2_audience == case["trimmed"]
    message = approval_message(summary=case["text"], requested_at="2026-11-19T09:12:04.118Z")
    if case["blank"]:
        with pytest.raises(ask.AppException) as refused:
            ask.validate_message(message)
        assert (refused.value.status, refused.value.message) == (400, "summary is required")
    else:
        assert ask.validate_message(message).summary == case["text"]


def test_the_white_space_of_a_number_and_of_a_text_is_the_same_24_characters() -> None:
    """The white space around a number and the white space a blank text is made of are one set: no character of
    the basic plane is the one and a character of a name, or the reverse."""
    message = approval_message(requested_at="2026-11-19T09:12:04.118Z")

    def blank(text: str) -> bool:
        try:
            ask.validate_message({**message, "summary": text})
        except ask.AppException:
            return True
        return False

    units = [chr(code) for code in range(0x10000)]
    around_a_number = [ch for ch in units if ask.whole_number(f"{ch}5{ch}") == 5]
    assert [ch for ch in units if blank(ch)] == around_a_number
    assert len(around_a_number) == 24


def test_the_duration_grammar() -> None:
    assert ask.duration_ms("500ms") == 500
    assert ask.duration_ms("30m") == 1_800_000
    assert ask.duration_ms("12h") == 43_200_000
    assert ask.duration_ms("2d") == 172_800_000
    assert ask.duration_ms(90) == 90_000
    assert ask.duration_ms("90") == 90_000
    assert ask.duration_ms(True) is None
    assert ask.duration_ms("soon") is None
    assert ask.duration_ms(-1) is None


def test_requested_at_defaults_to_now_and_the_expiry_follows_the_ttl() -> None:
    before = time.time()
    event = ask.build_event(ask.validate_message(approval_message(ttl="1h")), KEY.encode(), REPLY_URL)
    requested = ask.parse_iso(event["requested_at"]).timestamp()
    expires = ask.parse_iso(event["expires_at"]).timestamp()
    assert before - 1 <= requested <= time.time() + 1
    assert abs((expires - requested) - 3600) < 0.001
    payload = ask.verify_ticket(event["ticket"], [KEY.encode()], time.time())
    assert payload == {"g": "order-assistant", "c": "order-1002-case", "t": 2, "k": "approval", "e": int(expires)}
    assert event["link"] == f"{REPLY_URL}/ask/{event['ticket']}"


def test_a_wait_ends_before_the_year_10000_whenever_it_was_requested() -> None:
    """requested_at is now when the message names none: a ttl that carries now past the year 9999 is the 400 a
    requested_at of that year gets - where the expiry was an OverflowError no caller could read - and a message
    that was never validated is refused the same way when its event is built."""
    past_the_bound = approval_message(ttl="2913000d")
    with pytest.raises(ask.AppException) as refused:
        ask.validate_message(past_the_bound)
    assert (refused.value.status, refused.value.message) == (400, "ttl must end before the year 10000")
    message = ask.validate_message(approval_message(ttl="2800000d"))
    event = ask.build_event(message, KEY.encode(), REPLY_URL)
    assert ask.parse_iso(event["expires_at"]) - ask.parse_iso(event["requested_at"]) == timedelta(days=2_800_000)
    never_validated = dataclasses.replace(message, ttl_ms=ask.MAX_WHOLE)
    key = KEY.encode()
    with pytest.raises(ask.AppException) as unchecked:
        ask.build_event(never_validated, key, REPLY_URL)
    assert (unchecked.value.status, unchecked.value.message) == (400, "ttl must end before the year 10000")


def test_an_expiry_before_1970_is_its_whole_seconds_below() -> None:
    """The expiry a ticket carries is the floor of its seconds: a quarter of a second before 1970 is -1, as the
    Node.js twin counts it, where cutting the fraction off gave 0 and the two packs issued different tickets."""
    message = ask.validate_message(approval_message(requested_at="1969-12-31T23:59:58.250Z", ttl=1))
    event = ask.build_event(message, KEY.encode(), REPLY_URL)
    assert event["expires_at"] == "1969-12-31T23:59:59.250Z"
    assert ask.verify_ticket(event["ticket"], [KEY.encode()], -10)["e"] == -1


def test_a_whole_float_is_the_whole_number_in_the_event() -> None:
    """A turn and a ttl written as floats with a whole value - all the Node.js twin sees of them - leave the
    message as the whole numbers they are, so both packs send the same event."""
    event = ask.build_event(ask.validate_message(approval_message(turn=2.0, ttl=3600.0)), KEY.encode(), REPLY_URL)
    assert type(event["turn"]) is int
    assert type(event["ttl"]) is int
    assert json.dumps({"turn": event["turn"], "ttl": event["ttl"]}) == '{"turn": 2, "ttl": 3600}'
    assert ask.verify_ticket(event["ticket"], [KEY.encode()], 0)["t"] == 2


_BASE64URL = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def _verifies(ticket: str, now: int) -> bool:
    try:
        ask.verify_ticket(ticket, [KEY.encode()], now)
    except ask.TicketError:
        return False
    return True


def _respelled(part: str) -> list[str]:
    """The texts one character away from a ticket part at its end: a character more, a character fewer, and
    the last character replaced - among them every spelling a lenient decoder reads as the part itself."""
    more = [part + extra for extra in [*_BASE64URL, "=", "\n"]]
    other = [part[:-1] + last for last in _BASE64URL if last != part[-1]]
    return [*more, part[:-1], *other]


def test_a_ticket_has_one_spelling() -> None:
    """For a payload part of every length base64url without padding can have, the ticket as issued verifies
    and no other spelling of its payload or its signature does."""
    now = 1795089600
    lengths: set[int] = set()
    for size in range(1, 13):
        payload = {"g": "order-assistant", "c": "c" * size, "t": 2, "k": "approval", "e": now + 3600}
        ticket = ask.issue_ticket(payload, KEY.encode())
        version, encoded, signature = ticket.split(".")
        lengths.add(len(encoded) % 4)
        assert ask.verify_ticket(ticket, [KEY.encode()], now) == payload
        others = [f"{version}.{part}.{signature}" for part in _respelled(encoded)]
        others += [f"{version}.{encoded}.{part}" for part in _respelled(signature)]
        assert [other for other in others if _verifies(other, now)] == [], f"a correlation id of {size} characters"
    assert lengths == {0, 2, 3}


def _signed(payload: bytes) -> str:
    """A ticket whose payload part is these bytes, signed with the current key: what a key holder can make."""
    def part(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    return f"v1.{part(payload)}.{part(hmac.new(KEY.encode(), payload, hashlib.sha256).digest())}"


def test_a_signed_payload_has_one_spelling() -> None:
    """The payload under a valid signature is the canonical JSON of a wait's five fields: the issuer's own bytes
    verify, and the same wait spelled another way - or nested deeper than the decoder reads - is malformed."""
    now = 1795089600
    payload = {"g": "order-assistant", "c": "order-1002-case", "t": 2, "k": "approval", "e": now + 3600}
    canonical = ask.canonical_json(payload).encode("utf-8")
    keys = [KEY.encode()]
    assert ask.verify_ticket(_signed(canonical), keys, now) == payload
    others = [
        canonical.replace(b'"t":2', b'"t":2.0'),
        canonical.replace(b'"t":2', b'"t":-0'),
        canonical.replace(b'"t":2', b'"t":9007199254740992'),
        canonical.replace(b"order-1002", b"order-\\u0031002"),
        canonical.replace(b"order-1002", b"order-\\ud800"),
        canonical.replace(b"order-1002", b"order-\xff"),
        canonical.replace(b'"t":2', b'"t":2,"t":2'),
        canonical.replace(b",", b", "),
        json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        canonical + b"\n",
        canonical.replace(b'"t":2', b'"t":' + b"9" * 5000),
        b"[" * 100_000 + b"]" * 100_000,
    ]
    for other in others:
        ticket = _signed(other)
        with pytest.raises(ask.TicketError) as refused:
            ask.verify_ticket(ticket, keys, now)
        assert (refused.value.status, refused.value.message) == (400, "Ticket is malformed"), other[:80]


# --- configuration ----------------------------------------------------------------------------------


@pytest.fixture
def configure() -> Iterator[Callable[[dict[str, Any]], Any]]:
    """Set keys on the shared configuration, reload the settings, and clear them afterwards."""
    touched: list[str] = []

    def apply(values: dict[str, Any]) -> Any:
        for key, value in values.items():
            app_config().set(key, value)
            touched.append(key)
        return ask.configure()

    yield apply
    for key in touched:
        app_config().set(key, None)
    ask._settings = None


BASE: dict[str, Any] = {
    ask.TICKET_KEY: KEY,
    ask.PREVIOUS_KEY: PREVIOUS,
    ask.REPLY_URL: REPLY_URL,
    ask.CHANNELS: [],
    ask.CHANNEL_ENDPOINTS: [],
    ask.GRAPHS: [],
    ask.REPLY_AUTH: "none",
    ask.APP_TOKEN: "",
    ask.AUDIT: "memory",
}


def test_settings_read_lists_and_pairs_in_both_forms(configure: Callable[[dict[str, Any]], Any]) -> None:
    settings = configure({
        **BASE,
        ask.CHANNELS: ["agent.question.inbox", "chat.post"],
        ask.CHANNEL_ENDPOINTS: [{"route": "agent.question.inbox", "url": "http://127.0.0.1:8092/api/event"}],
        ask.GRAPHS: [{"id": "order-assistant", "entry": "http://127.0.0.1:8085/api/graph/order-assistant"}],
        ask.CHANNEL_TIMEOUT: "2s",
    })
    assert settings.channels == ("agent.question.inbox", "chat.post")
    assert settings.channel_endpoints == {"agent.question.inbox": "http://127.0.0.1:8092/api/event"}
    assert settings.graphs == {"order-assistant": "http://127.0.0.1:8085/api/graph/order-assistant"}
    assert settings.channel_timeout_ms == 2000
    assert settings.engine_timeout_ms == 60_000
    assert settings.keys == (KEY.encode(), PREVIOUS.encode())
    as_text = configure({
        ask.CHANNELS: "a.route, b.route",
        ask.CHANNEL_ENDPOINTS: "b.route=http://peer:8085/api/event",
        ask.GRAPHS: "g1=http://e/1, g2=http://e/2",
    })
    assert as_text.channels == ("a.route", "b.route")
    assert as_text.channel_endpoints == {"b.route": "http://peer:8085/api/event"}
    assert as_text.graphs == {"g1": "http://e/1", "g2": "http://e/2"}


@pytest.mark.parametrize(
    ("values", "names"),
    [
        ({ask.TICKET_KEY: ""}, "ask.ticket.key is not set"),
        ({ask.REPLY_URL: "ask.example.test"}, "ask.reply.url must be the public base"),
        ({ask.REPLY_AUTH: "basic"}, "ask.reply.auth must be one of none, oauth2"),
        ({ask.REPLY_AUTH: "proxy"}, "ask.reply.auth must be one of none, oauth2"),
        ({ask.REPLY_AUTH: "oauth2"}, "set ask.reply.auth.oauth2.issuer or ask.reply.auth.oauth2.jwks-url"),
        ({ask.AUDIT: "mongo"}, "ask.audit must be one of memory, postgres"),
        ({ask.AUDIT_INSTANCES: "0"}, "ask.audit.instances must be a whole number >= 1"),
        ({ask.AUDIT_SWEEP: "never"}, "ask.audit.sweep must be a duration"),
        ({ask.GRAPHS: [{"id": "g", "entry": "ftp://x"}]}, "the entry of g must be an http or https URL"),
        ({ask.GRAPHS: [{"id": "g"}]}, "ask.graphs entries need id and entry"),
        # a user id or a password in a URL stops the boot: an access token travels in a request header
        ({ask.REPLY_URL: "https://sample-user:sample-word@ask.example.test"},
         "ask.reply.url must not contain a user id or a password"),
        ({ask.REPLY_URL: "https://sample-user@ask.example.test"},
         "ask.reply.url must not contain a user id or a password"),
        ({ask.GRAPHS: [{"id": "g", "entry": "https://sample-user:sample-word@engine.example.test/api/graph/g"}]},
         "ask.graphs: the entry of g must not contain a user id or a password"),
        ({ask.GRAPHS: "g=https://sample-user:sample-word@engine.example.test/api/graph/g"},
         "ask.graphs: the entry of g must not contain a user id or a password"),
        # the headers of an entry: a map of header names to text values, each with a value
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": "authorization=x"}]},
         "ask.graphs: the headers of g must be a map of names to values"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": ["authorization"]}]},
         "ask.graphs: the headers of g must be a map of names to values"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"x bad": "v"}}]},
         "ask.graphs: the headers of g hold a name that is no header name"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"X-Correlation-Id": "v"}}]},
         "ask.graphs: the headers of g may not set x-correlation-id - the reply sets it"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"Content-Type": "text/plain"}}]},
         "ask.graphs: the headers of g may not set content-type - the reply sets it"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"authorization": "  "}}]},
         "ask.graphs: the header authorization of g has no value - set the variable it names"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g",
                        "headers": {"authorization": "Bearer ${ASK_TEST_VARIABLE_NOT_SET:}"}}]},
         "ask.graphs: the header authorization of g has no value - set the variable it names"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"authorization": 5}}]},
         "ask.graphs: the header authorization of g must be a text"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"authorization": "Bearer a\nb"}}]},
         "ask.graphs: the header authorization of g must be printable ASCII"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"authorization": "Bearer a\tb"}}]},
         "ask.graphs: the header authorization of g must be printable ASCII"),
        # the two HTTP libraries send a character past ASCII as different bytes, and one of them refuses some
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"authorization": "Bearer Zo\u00eb"}}]},
         "ask.graphs: the header authorization of g must be printable ASCII"),
        # a name is checked as it is written: the Kelvin sign is no letter of a header name, though its lower case is k
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"\u212a": "v"}}]},
         "ask.graphs: the headers of g hold a name that is no header name"),
        ({ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"Authorization": "a", "authorization": "b"}}]},
         "ask.graphs: the headers of g name authorization twice"),
        ({ask.CHANNEL_ENDPOINTS: "nonsense"}, "ask.channel.endpoints takes route=url pairs"),
        ({ask.CHANNEL_TIMEOUT: "0"}, "ask.channel.timeout must be a duration"),
        # a switch is true or false: any other value stops the boot instead of leaving the switch off
        ({ask.ENABLED: "maybe"}, "ask.enabled must be true or false"),
        ({ask.ENABLED: "yes"}, "ask.enabled must be true or false"),
        ({ask.ENABLED: 1}, "ask.enabled must be true or false"),
        ({ask.AUDIT_POSTGRES_PREFIX + "ssl": "off"}, "ask.audit.postgres.ssl must be true or false"),
        ({ask.AUDIT_POSTGRES_PREFIX + "ssl": " false"}, "ask.audit.postgres.ssl must be true or false"),
        # a number is ASCII digits: the digits of another script, a sign and a number past 2**53 - 1 are refused
        ({ask.AUDIT_INSTANCES: "\u0663"}, "ask.audit.instances must be a whole number >= 1"),
        ({ask.AUDIT_INSTANCES: "+3"}, "ask.audit.instances must be a whole number >= 1"),
        ({ask.AUDIT_INSTANCES: 9007199254740992}, "ask.audit.instances must be a whole number >= 1"),
        ({ask.AUDIT_POSTGRES_PREFIX + "timeout.ms": "\uff15\uff10\uff10"},
         "ask.audit.postgres.timeout.ms must be a whole number >= 1"),
        ({ask.AUDIT_POSTGRES_PREFIX + "port": "\u0665\u0664\u0663\u0662"},
         "ask.audit.postgres.port must be a port number"),
        ({ask.AUDIT_POSTGRES_PREFIX + "port": 5432.5}, "ask.audit.postgres.port must be a port number"),
        # a duration is such a number and, right after it, a unit
        ({ask.CHANNEL_TIMEOUT: "\u0663s"}, "ask.channel.timeout must be a duration"),
        ({ask.CHANNEL_TIMEOUT: "2 s"}, "ask.channel.timeout must be a duration"),
        ({ask.ENGINE_TIMEOUT: "1.5m"}, "ask.engine.timeout must be a duration"),
        ({ask.AUDIT_SWEEP: "9007199254741s"}, "ask.audit.sweep must be a duration"),
        ({ask.AUDIT_TIMEOUT: "9" * 5000}, "ask.audit.timeout must be a duration"),
        # a setting that sets a timer takes no more than a timer holds in both packs: 2147483647 ms
        ({ask.CHANNEL_TIMEOUT: "2147483648ms"}, "ask.channel.timeout must be a duration"),
        ({ask.ENGINE_TIMEOUT: "25d"}, "ask.engine.timeout must be a duration"),
        ({ask.AUDIT_SWEEP: "30d"}, "ask.audit.sweep must be a duration"),
        ({ask.AUDIT_TIMEOUT: 2147484}, "ask.audit.timeout must be a duration"),
        ({ask.AUDIT_POSTGRES_PREFIX + "timeout.ms": 2147483648},
         "ask.audit.postgres.timeout.ms must be a whole number >= 1"),
        ({ask.AUDIT_POSTGRES_PREFIX + "timeout.ms": "9007199254740991"},
         "ask.audit.postgres.timeout.ms must be a whole number >= 1"),
        # a port is 1 to 65535
        ({ask.AUDIT_POSTGRES_PREFIX + "port": 65536}, "ask.audit.postgres.port must be a port number"),
        ({ask.AUDIT_POSTGRES_PREFIX + "port": "70000"}, "ask.audit.postgres.port must be a port number"),
        ({ask.AUDIT_POSTGRES_PREFIX + "port": 0}, "ask.audit.postgres.port must be a port number"),
        # a setting's text is trimmed by the white space of the number rule: any other character is part of it
        ({ask.REPLY_AUTH: "\u0085none"}, "ask.reply.auth must be one of none, oauth2"),
        ({ask.REPLY_AUTH: "none\ufeff"}, "ask.reply.auth must be one of none, oauth2"),
        ({ask.AUDIT: "\u001fmemory"}, "ask.audit must be one of memory, postgres"),
        ({ask.REPLY_URL: "\ufeffhttps://ask.example.test"}, "ask.reply.url must be the public base"),
    ],
)
def test_the_boot_fails_by_name(
    configure: Callable[[dict[str, Any]], Any], values: dict[str, Any], names: str
) -> None:
    with pytest.raises(ask.AskError) as refused:
        configure({**BASE, **values})
    assert names in str(refused.value)


@pytest.mark.parametrize(
    "values",
    [
        {ask.REPLY_URL: "https://sample-user:sample-word@ask.example.test"},
        {ask.GRAPHS: [{"id": "g", "entry": "https://sample-user:sample-word@engine.example.test/api/graph/g"}]},
        {ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"authorization": "Bearer sample-token\nsecond"}}]},
        {ask.GRAPHS: [{"id": "g", "entry": "http://e/g", "headers": {"sample key": "sample-token"}}]},
    ],
)
def test_a_refusal_at_the_boot_repeats_no_url_and_no_header(
    configure: Callable[[dict[str, Any]], Any], values: dict[str, Any]
) -> None:
    """The text names the key and the fault, never the value (RFC-0019)."""
    with pytest.raises(ask.AskError) as refused:
        configure({**BASE, **values})
    for word in ("sample-user", "sample-word", "sample-token", "sample key", "example.test"):
        assert word not in str(refused.value)


def test_a_graph_s_entry_takes_headers_and_its_texts_resolve_references(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An access token for the engine travels in a request header, from an environment variable."""
    monkeypatch.setenv("ASK_TEST_ENGINE_TOKEN", "sample-token")
    monkeypatch.setenv("ASK_TEST_ENGINE_HOST", "engine.example.test")
    settings = configure({
        **BASE,
        ask.GRAPHS: [
            {"id": "order-assistant", "entry": "https://${ASK_TEST_ENGINE_HOST}/api/graph/order-assistant",
             "headers": {"Authorization": "Bearer ${ASK_TEST_ENGINE_TOKEN}", "x-tenant": " t1 "}},
            {"id": "plan-assistant", "entry": "http://127.0.0.1:8085/api/graph/plan-assistant", "headers": None},
            {"id": "third", "entry": "http://127.0.0.1:8085/api/graph/third"},
        ],
    })
    assert settings.graphs == {
        "order-assistant": "https://engine.example.test/api/graph/order-assistant",
        "plan-assistant": "http://127.0.0.1:8085/api/graph/plan-assistant",
        "third": "http://127.0.0.1:8085/api/graph/third",
    }
    assert settings.graph_headers == {"order-assistant": {"authorization": "Bearer sample-token", "x-tenant": "t1"}}
    # the text form names entries alone: it has no place for a header
    assert configure({ask.GRAPHS: "g1=http://e/1"}).graph_headers == {}


def test_a_request_to_an_entry_carries_its_headers_and_the_reply_s_correlation_id() -> None:
    graphs = {"g": "http://e/g", "other": "http://e/o"}
    headers = {"g": {"authorization": "Bearer sample-token"}}
    payload = {"g": "g", "c": "case-1", "t": 2, "k": "approval", "e": 1795252324}
    expected = {"authorization": "Bearer sample-token", "x-correlation-id": "case-1"}
    assert ask.readvice_request(payload, graphs, headers).headers == expected
    resume = ask.build_resume(payload, [{"id": "a", "approved": True}], "w", "2026-11-19T10:00:00.000Z", graphs, headers)
    assert resume.headers == expected
    # an entry without headers, and a caller that passes none
    assert ask.readvice_request({**payload, "g": "other"}, graphs, headers).headers == {"x-correlation-id": "case-1"}
    assert ask.readvice_request(payload, graphs).headers == {"x-correlation-id": "case-1"}
    # the entry's map is not changed by a request
    assert headers == {"g": {"authorization": "Bearer sample-token"}}


def test_a_disabled_extension_loads_without_a_key(configure: Callable[[dict[str, Any]], Any]) -> None:
    settings = configure({**BASE, ask.ENABLED: False, ask.TICKET_KEY: "", ask.PREVIOUS_KEY: ""})
    assert settings.enabled is False
    assert settings.keys == ()


def test_settings_read_a_number_a_duration_and_a_switch_by_the_one_rule(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """The text a ${NAME:default} reference resolves to and the value a YAML file holds are read alike: a switch in
    any letter case, a whole number or a duration with white space around it, a float with a whole value."""
    settings = configure({
        **BASE, ask.ENABLED: "TRUE", ask.CHANNEL_TIMEOUT: " 1500ms ", ask.ENGINE_TIMEOUT: 90.0, ask.AUDIT_SWEEP: "007s",
        ask.AUDIT_TIMEOUT: "2", ask.AUDIT_INSTANCES: " 3\n", ask.AUDIT_POSTGRES_PREFIX + "ssl": "False",
        ask.AUDIT_POSTGRES_PREFIX + "port": " 6543 ", ask.AUDIT_POSTGRES_PREFIX + "timeout.ms": 2500.0,
    })  # fmt: skip
    assert settings.enabled is True
    assert settings.channel_timeout_ms == 1500
    assert settings.engine_timeout_ms == 90_000
    assert settings.audit_sweep_ms == 7000
    assert settings.audit_timeout_ms == 2000
    assert settings.audit_instances == 3
    assert settings.audit_postgres["sslmode"] == "disable"
    assert settings.audit_postgres["port"] == 6543
    assert type(settings.audit_postgres["port"]) is int
    assert settings.audit_postgres["options"] == "-c statement_timeout=2500"
    off = configure({ask.ENABLED: "false", ask.AUDIT_POSTGRES_PREFIX + "ssl": ""})
    assert off.enabled is False
    assert off.audit_postgres["sslmode"] == "require", "an empty value is the default"


def test_a_setting_that_sets_a_timer_takes_the_longest_wait_a_timer_holds(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """2147483647 ms is the longest delay the Node.js twin's timers hold, so it is the most such a setting takes in
    both packs - in any unit - and a port is at most 65535."""
    settings = configure({
        **BASE, ask.CHANNEL_TIMEOUT: "2147483647ms", ask.ENGINE_TIMEOUT: "2147483s", ask.AUDIT_SWEEP: "24d",
        ask.AUDIT_TIMEOUT: 2147483, ask.AUDIT_POSTGRES_PREFIX + "timeout.ms": "2147483647",
        ask.AUDIT_POSTGRES_PREFIX + "port": 65535,
    })  # fmt: skip
    assert settings.channel_timeout_ms == 2_147_483_647
    assert settings.engine_timeout_ms == 2_147_483_000
    assert settings.audit_sweep_ms == 2_073_600_000
    assert settings.audit_timeout_ms == 2_147_483_000
    assert settings.audit_postgres["options"] == "-c statement_timeout=2147483647"
    assert settings.audit_postgres["port"] == 65535
    assert configure({ask.AUDIT_POSTGRES_PREFIX + "port": "1"}).audit_postgres["port"] == 1


def test_a_setting_s_text_is_trimmed_by_the_white_space_of_the_number_rule(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """A setting's text loses the 24 characters around it and no other, so both packs read one key, one list of
    names and one mode from the same file: a byte order mark, a next-line character or a separator - white space
    to one runtime's own trim only - is part of the value."""
    settings = configure({
        **BASE, ask.TICKET_KEY: "\u00a0key\u3000", ask.PREVIOUS_KEY: "\ufeffold\u0085", ask.REPLY_AUTH: "\u2028none\t",
        ask.CHANNELS: "a.route\u0085,\u2003b.route\u00a0, \ufeff ,\u001f", ask.OAUTH2_AUDIENCE: "\u001caudience\ufeff",
        ask.GRAPHS: "\u205fg1\u1680=\u2000http://e/1\u200a, g\u0085=http://e/2\ufeff",
        ask.CHANNEL_ENDPOINTS: [{"route": "\tb.route\u2029", "url": "\u202fhttp://peer/api/event\n"}],
    })  # fmt: skip
    assert settings.keys == (b"key", "\ufeffold\u0085".encode())
    assert settings.auth == "none"
    assert settings.channels == ("a.route\u0085", "b.route", "\ufeff", "\u001f")
    assert settings.oauth2_audience == "\u001caudience\ufeff"
    assert settings.graphs == {"g1": "http://e/1", "g\u0085": "http://e/2\ufeff"}
    assert settings.channel_endpoints == {"b.route": "http://peer/api/event"}


def test_a_graph_and_a_route_may_carry_the_name_of_a_member_every_object_has(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """The allowlist and the endpoints are tables of the names the configuration gives, whatever they are - the
    Node.js twin keeps them as an object's own keys, where a plain lookup would find constructor and lose
    __proto__."""
    settings = configure({
        **BASE,
        ask.GRAPHS: [{"id": "__proto__", "entry": "http://e/p"}, {"id": "constructor", "entry": "http://e/c"}],
        ask.CHANNEL_ENDPOINTS: "__proto__=http://peer/api/event, toString=http://other/api/event",
    })
    assert settings.graphs == {"__proto__": "http://e/p", "constructor": "http://e/c"}
    assert settings.channel_endpoints == {"__proto__": "http://peer/api/event", "toString": "http://other/api/event"}
    payload = {"g": "__proto__", "c": "order-1002-case", "t": 2, "k": "approval", "e": 1795252324}
    graphs = settings.graphs
    assert ask.readvice_request(payload, graphs).url == "http://e/p"
    other = {**payload, "g": "toString"}
    with pytest.raises(ask.ReplyError) as refused:
        ask.readvice_request(other, graphs)
    assert (refused.value.status, refused.value.message) == (404, "graph toString is not configured for replies")


async def test_a_channel_named_as_a_member_every_object_has_is_a_route_nobody_serves(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A channel has an endpoint only when the configuration gives it one: a route named constructor or
    __proto__ with none is looked for in this process and, as nobody serves it, reported as any missing route."""
    settings = configure({**BASE, ask.CHANNELS: ["constructor", "__proto__", "ask.test.nobody"]})
    registry = FunctionRegistry()
    set_attribute(monkeypatch, ask, "_post_office", PostOffice(registry=registry))
    event = ask.build_event(ask.validate_message(approval_message()), KEY.encode(), REPLY_URL)
    try:
        delivered = await ask.deliver(event, settings)
    finally:
        await registry.bus.close()
    assert delivered == [{"route": route, "ok": False, "status": 404} for route in settings.channels]


# --- the function on the bus -----------------------------------------------------------------------


ROWS_AT_DELIVERY: list[int] = []  # how many rows the record held when a channel was told


@pytest_asyncio.fixture
async def recorder() -> AsyncIterator[Any]:
    """The recorder on the default registry with a fresh memory store, as the boot registers it; the
    store is handed to the test and dropped afterwards."""
    store = ask.MemoryQuestionStore()
    ask._store = store
    if not default_registry.exists(ask.AUDIT_ROUTE):
        default_registry.register(ask.AUDIT_ROUTE, ask.question_audit, instances=2, private=True)
    try:
        yield store
    finally:
        ask._store = None
        # the bus binds its workers to the test's loop; a later test has another, so it is closed here as the
        # channel fixture closes it
        await default_registry.bus.close()


@pytest_asyncio.fixture
async def channel() -> AsyncIterator[list[dict[str, Any]]]:
    """A channel route on the default registry that records every event it takes (and how many rows
    the question record held at that moment), and one that refuses with a 500; the bus is closed
    afterwards, as the other extension tests do."""
    taken: list[dict[str, Any]] = []
    ROWS_AT_DELIVERY.clear()

    async def take(_headers: dict[str, str], body: Any) -> Any:
        taken.append(body)
        ROWS_AT_DELIVERY.append(len(await ask.question_store().since(0, 100)))
        return {"stored": True}

    async def refuse(_headers: dict[str, str], _body: Any) -> Any:
        raise ask.AppException(500, "the channel is down")

    default_registry.register("ask.test.channel", take, instances=1)
    default_registry.register("ask.test.refusing", refuse, instances=1)
    try:
        yield taken
    finally:
        await default_registry.bus.close()


async def test_person_ask_records_then_delivers_the_event_to_every_channel_best_effort(
    configure: Callable[[dict[str, Any]], Any], channel: list[dict[str, Any]], recorder: Any
) -> None:
    configure({**BASE, ask.CHANNELS: ["ask.test.channel", "ask.test.refusing", "ask.test.missing"]})
    office = PostOffice(registry=default_registry)
    reply = await office.request(ask.ROUTE, approval_message(), timeout_ms=5000)
    assert reply.get_status() == 200, reply.body
    body = reply.body
    assert body["delivered"] == [
        {"route": "ask.test.channel", "ok": True, "status": 200},
        {"route": "ask.test.refusing", "ok": False, "status": 500},
        {"route": "ask.test.missing", "ok": False, "status": 404},
    ]
    assert body["recorded"] is True
    assert body["link"] == f"{REPLY_URL}/ask/{body['ticket']}"
    assert len(channel) == 1
    event = channel[0]
    assert event["ticket"] == body["ticket"]
    assert event["link"] == body["link"]
    assert event["expires_at"] == body["expires_at"]
    assert event["calls"] == CALLS
    assert event["kind"] == "approval"
    assert event["graph_id"] == "order-assistant"
    assert event["turn"] == 2
    payload = ask.verify_ticket(body["ticket"], [KEY.encode()], time.time())
    assert payload["g"] == "order-assistant"
    assert payload["c"] == "order-1002-case"
    assert payload["t"] == 2
    # the record: the row was there before the channel was told, and holds the event as the channel got it
    assert ROWS_AT_DELIVERY == [1]
    rows = await recorder.since(0, 10)
    assert len(rows) == 1
    row = rows[0]
    assert (row.kind, row.state, row.turn) == ("approval", "open", 2)
    assert row.ticket == body["ticket"]
    assert row.link == body["link"]
    assert row.expires_at == body["expires_at"]
    assert row.message == event
    assert row.public()["calls"] == CALLS


async def test_a_write_the_recorder_does_not_take_is_logged_and_never_fails_the_caller(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = configure({**BASE, ask.AUDIT_TIMEOUT: "1s"})
    event = ask.build_event(ask.validate_message(approval_message()), KEY.encode(), REPLY_URL)
    # no recorder anywhere: the write is refused by the bus and logged by type
    set_attribute(monkeypatch, ask, "_post_office", PostOffice(registry=FunctionRegistry()))
    with caplog.at_level("WARNING"):
        assert await ask.record({"record": event}, settings) is False
    assert "question.audit did not record" in caplog.text
    # a recorder that reports a failure of its store
    registry = FunctionRegistry()

    async def failing(_headers: dict[str, str], _body: Any) -> Any:
        return {"recorded": False, "error": "OperationalError sqlstate=08006"}

    registry.register(ask.AUDIT_ROUTE, failing, instances=1, private=True)
    set_attribute(monkeypatch, ask, "_post_office", PostOffice(registry=registry))
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert await ask.record({"answer": {}}, settings) is False
    assert "OperationalError sqlstate=08006" in caplog.text
    await registry.bus.close()
    # the recorder itself: a store that fails is reported by type, never raised; an unknown event is a 400

    class Broken:
        name = "broken"

        async def record(self, _event: Any, _now: str) -> Any:
            raise RuntimeError("the row would be quoted here")

    set_attribute(monkeypatch, ask, "_store", Broken())
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert await ask.question_audit({}, {"record": event}) == {"recorded": False, "error": "RuntimeError"}
    assert "could not write - RuntimeError" in caplog.text
    assert "quoted" not in caplog.text
    with pytest.raises(ask.AppException) as refused:
        await ask.question_audit({}, {"nothing": True})
    assert refused.value.status == 400


async def test_an_advice_is_recorded_and_delivered_without_a_ticket(
    configure: Callable[[dict[str, Any]], Any], channel: list[dict[str, Any]], recorder: Any
) -> None:
    configure({**BASE, ask.CHANNELS: ["ask.test.channel"]})
    office = PostOffice(registry=default_registry)
    advice = {
        "kind": "advice", "graph_id": "order-assistant", "description": "Customer-support assistant",
        "correlation_id": "order-1002-case", "turn": 3, "node": "acknowledge",
        "summary": "Your decision was received", "details": "The assistant continues.",
    }
    reply = await office.request(ask.ROUTE, advice, timeout_ms=5000)
    assert reply.get_status() == 200, reply.body
    assert reply.body == {"delivered": [{"route": "ask.test.channel", "ok": True, "status": 200}], "recorded": True}
    assert "ticket" not in channel[0]
    assert "link" not in channel[0]
    assert channel[0]["details"] == advice["details"]
    rows = await recorder.since(0, 10)
    assert len(rows) == 1
    assert rows[0].kind == "advice"
    assert rows[0].state is None
    assert rows[0].ticket is None
    assert rows[0].details == advice["details"]
    assert rows[0].turn == 3


async def test_the_function_refuses_a_bad_message_a_mismatched_graph_and_a_disabled_extension(
    configure: Callable[[dict[str, Any]], Any], channel: list[dict[str, Any]]
) -> None:
    configure({**BASE, ask.CHANNELS: ["ask.test.channel"]})
    office = PostOffice(registry=default_registry)
    bad = await office.request(ask.ROUTE, approval_message(ttl="soon"), timeout_ms=5000)
    assert bad.get_status() == 400
    assert "ttl must be a duration" in str(bad.body)
    mismatch = await office.request(ask.ROUTE, approval_message(), headers={"x-graph-id": "other"},
                                    timeout_ms=5000)
    assert mismatch.get_status() == 400
    assert "does not match the x-graph-id header" in str(mismatch.body)
    matched = await office.request(ask.ROUTE, approval_message(), headers={"x-graph-id": "order-assistant"},
                                   timeout_ms=5000)
    assert matched.get_status() == 200
    configure({ask.ENABLED: False})
    off = await office.request(ask.ROUTE, approval_message(), timeout_ms=5000)
    assert off.get_status() == 503
    assert "ask.enabled is false" in str(off.body)
    assert len(channel) == 1


async def test_health_reports_the_setup(configure: Callable[[dict[str, Any]], Any], recorder: Any) -> None:
    configure({**BASE, ask.CHANNELS: ["a.route"], ask.GRAPHS: "g1=http://e/1"})
    info = await ask.ask_health({"type": "info"}, None)
    assert info == {
        "service": "person.ask", "href": "http://127.0.0.1", "enabled": True, "channels": ["a.route"],
        "graphs": ["g1"], "reply_url": REPLY_URL, "auth": "none", "audit": "memory", "rows": {},
    }
    assert await ask.ask_health({"type": "health"}, None) == "person.ask is running fine"


# --- the reply page and endpoint against a fake engine ---------------------------------------------


class FakeEngine:
    """A graph entry as the Playground serves it: a request without decisions re-advises, one with
    decisions answers, an expired case says nothing is waiting; and the issuer's JWKS document."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.authorizations: list[str | None] = []
        self.jwks: dict[str, Any] = {"keys": []}

    async def graph(self, request: web.Request) -> web.Response:
        body = await request.json()
        cid = request.headers.get("x-correlation-id")
        self.requests.append({"graph": request.match_info["graph_id"], "cid": cid, "body": body})
        self.authorizations.append(request.headers.get("authorization"))
        if cid == "slow-case":
            await asyncio.sleep(0.1)  # an engine that takes its time
        if cid == "expired-case":
            return web.json_response({"type": "nothing-waiting", "cid": cid}, status=410)
        if "decisions" in body:
            return web.json_response({"type": "answer", "turn": body["turn"] + 1, "run": "resume",
                                      "message": "Your refund has been issued."})
        return web.json_response({"type": "approval", "turn": body["turn"], "run": "resume", "calls": CALLS,
                                  "message": "A tool call waits for a supervisor's decision.", "cid": cid})

    async def keys(self, _request: web.Request) -> web.Response:
        return web.json_response(self.jwks)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/api/graph/{graph_id}", self.graph)
        app.router.add_get("/jwks", self.keys)
        return app


async def _serve(app: web.Application) -> tuple[web.AppRunner, str]:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{runner.addresses[0][1]}"


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[tuple[FakeEngine, str]]:
    fake = FakeEngine()
    runner, url = await _serve(fake.app())
    try:
        yield fake, url
    finally:
        await runner.cleanup()


@contextmanager
def rest_enabled() -> Iterator[None]:
    """The extension's rest.yaml on the shared configuration, as its application.yml turns it on."""
    config = app_config()
    config.set("rest.automation", True)
    config.set("yaml.rest.automation", f"file:{_REST_YAML}")
    try:
        yield
    finally:
        config.set("rest.automation", None)
        config.set("yaml.rest.automation", None)


@pytest_asyncio.fixture
async def host() -> AsyncIterator[str]:
    """The pack's host serving the extension's rest.yaml entries in front of this module's functions, as
    mercury-serve does with rest.automation: true."""
    with rest_enabled():
        runner, url = await _serve(EventApiServer(default_registry).create_app())
    try:
        yield url
    finally:
        await runner.cleanup()
        await ask.shutdown()
        # the functions and the recorder run on the default registry's bus, whose workers bind to this
        # test's loop
        await default_registry.bus.close()


def _ticket(graph_id: str = "order-assistant", cid: str = "order-1002-case", turn: int = 2,
            kind: str = "approval", expires_in: int = 3600, key: str = KEY) -> str:
    return ask.issue_ticket({"g": graph_id, "c": cid, "t": turn, "k": kind, "e": int(time.time()) + expires_in},
                            key.encode())


async def test_the_page_is_a_shell_and_the_wait_is_read_without_resuming(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant"})
    ticket = _ticket()
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{host}/ask/{ticket}") as response:
            page = await response.text()
            assert response.status == 200
            assert response.content_type == "text/html"
        assert fake.requests == [], "the page itself never calls the engine - its script reads the wait"
        assert f"const TICKET = {json.dumps(ticket)};" in page
        assert f'const WAIT = "/ask/{ticket}/wait";' in page
        assert 'const REPLY = "/ask/reply";' in page
        assert 'const CONFIG = "/ask/config";' in page
        assert "<title>Approval - order-assistant</title>" in page
        # the script carries the form the page renders and the sign-in it may run
        assert "waits for a decision" in page
        assert "a question" in page
        assert "runs on resume" in page
        assert "code_challenge_method: 'S256'" in page
        assert "authorization_endpoint" in page
        async with http.get(f"{host}/ask/config") as response:
            assert response.status == 200
            assert await response.json() == {"auth": "none"}
        async with http.get(f"{host}/ask/{ticket}/wait") as response:
            assert response.status == 200
            shown = await response.json()
    assert fake.requests == [{"graph": "order-assistant", "cid": "order-1002-case", "body": {"turn": 2}}]
    assert shown["payload"] == {"g": "order-assistant", "c": "order-1002-case", "t": 2, "k": "approval"}
    assert shown["advice"]["type"] == "approval"
    assert shown["advice"]["calls"] == CALLS


async def test_the_page_refuses_bad_tickets_and_reports_an_expired_wait(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant"})
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{host}/ask/{_ticket(expires_in=-5)}") as response:
            assert response.status == 410
            assert "Ticket expired" in await response.text()
        async with http.get(f"{host}/ask/{_ticket(key='another')}") as response:
            assert response.status == 403
            assert "signature is invalid" in await response.text()
        async with http.get(f"{host}/ask/v1.nonsense") as response:
            assert response.status == 400
            assert "malformed" in await response.text()
        async with http.get(f"{host}/ask/{_ticket(graph_id='other-graph')}") as response:
            assert response.status == 404
            assert "not configured" in await response.text()
        async with http.get(f"{host}/ask/{_ticket(expires_in=-5)}/wait") as response:
            assert response.status == 410
            assert await response.json() == {"type": "expired", "message": "Ticket expired"}
        async with http.get(f"{host}/ask/{_ticket(graph_id='other-graph')}/wait") as response:
            assert response.status == 404
            assert "not configured" in (await response.json())["message"]
        assert fake.requests == [], "no ticket above reached the engine"
        async with http.get(f"{host}/ask/{_ticket(cid='expired-case')}/wait") as response:
            assert response.status == 410
            assert (await response.json())["type"] == "nothing-waiting"
    assert len(fake.requests) == 1


async def test_a_graph_named_as_a_member_every_object_has_is_not_configured(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    """A graph id from a ticket matches the names the allowlist gives and no other: constructor, toString and
    __proto__ are members every object of the Node.js twin has, and none of them is a graph."""
    fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant"})
    decisions = [{"id": "toolu_01A", "approved": True}]
    async with aiohttp.ClientSession() as http:
        for graph_id in ("constructor", "toString", "hasOwnProperty", "__proto__"):
            ticket = _ticket(graph_id=graph_id)
            refusal = f"graph {graph_id} is not configured for replies"
            async with http.get(f"{host}/ask/{ticket}") as response:
                assert response.status == 404, graph_id
                assert refusal in await response.text(), graph_id
            async with http.get(f"{host}/ask/{ticket}/wait") as response:
                assert response.status == 404, graph_id
                assert (await response.json())["message"] == refusal, graph_id
            async with http.post(f"{host}/ask/reply", json={"ticket": ticket, "decisions": decisions}) as response:
                assert response.status == 404, graph_id
                assert (await response.json())["message"] == refusal, graph_id
    assert fake.requests == [], "no ticket above reached the engine"


async def test_a_reply_resumes_the_graph_with_who_decided_on_each_note(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant"})
    ticket = _ticket()
    decisions = [{"id": "toolu_01A", "approved": True, "note": "Carrier confirmed the loss"},
                 {"id": "toolu_02B", "answer": "refund"}]
    body = {"ticket": ticket, "decisions": decisions}
    async with aiohttp.ClientSession() as http, http.post(f"{host}/ask/reply", json=body) as response:
        outcome = await response.json()
        assert response.status == 200
    assert outcome == {"type": "answer", "turn": 3, "run": "resume", "message": "Your refund has been issued."}
    sent = fake.requests[0]
    assert sent["graph"] == "order-assistant"
    assert sent["cid"] == "order-1002-case"
    assert sent["body"]["turn"] == 2
    note = sent["body"]["decisions"][0]["note"]
    assert note.startswith("[anonymous at 20")
    assert note.endswith("Z] Carrier confirmed the loss")
    assert sent["body"]["decisions"][1] == {"id": "toolu_02B", "answer": "refund"}


async def test_a_reply_is_refused_before_the_engine_when_the_ticket_or_the_decisions_are_wrong(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant"})
    good = [{"id": "toolu_01A", "approved": True}]
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{host}/ask/reply", data=b"not json") as response:
            assert response.status == 400
            assert "JSON map" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json={"decisions": good}) as response:
            assert response.status == 400
            assert (await response.json())["message"] == "ticket is required"
        async with http.post(f"{host}/ask/reply", json={"ticket": _ticket(expires_in=-5), "decisions": good}) as response:
            assert response.status == 410
            assert await response.json() == {"type": "expired", "message": "Ticket expired"}
        async with http.post(f"{host}/ask/reply", json={"ticket": _ticket(), "decisions": []}) as response:
            assert response.status == 400
            assert "non-empty list" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json={"ticket": _ticket(graph_id="x"), "decisions": good}) as response:
            assert response.status == 404
            assert "not configured" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json={"ticket": _ticket(), "decisions": good, "decided_by": 5}) as response:
            assert response.status == 400
            assert "decided_by must be text" in (await response.json())["message"]
        assert fake.requests == []
        async with http.post(f"{host}/ask/reply", json={"ticket": _ticket(cid="expired-case"), "decisions": good}) as response:
            assert response.status == 410
            assert (await response.json())["type"] == "nothing-waiting"
    assert len(fake.requests) == 1


async def test_the_engine_s_outcome_is_passed_through_and_a_silent_engine_is_a_502(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure({**BASE, ask.GRAPHS: "order-assistant=http://127.0.0.1:9/api/graph/order-assistant",
               ask.ENGINE_TIMEOUT: "2s"})
    async with aiohttp.ClientSession() as http:
        body = {"ticket": _ticket(), "decisions": [{"id": "toolu_01A", "approved": True}]}
        async with http.post(f"{host}/ask/reply", json=body) as response:
            assert response.status == 502
            outcome = await response.json()
    assert outcome["type"] == "error"
    assert outcome["message"].startswith("the graph did not answer - ")


async def test_the_line_for_a_silent_engine_writes_its_entry_by_the_url_rule(
    configure: Callable[[dict[str, Any]], Any], host: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A URL in a line is written without a user id, a password or a query string (RFC-0019)."""
    entry = "http://127.0.0.1:9/api/graph/order-assistant?key=sample-key"
    configure({**BASE, ask.GRAPHS: f"order-assistant={entry}", ask.ENGINE_TIMEOUT: "2s"})
    async with aiohttp.ClientSession() as http:
        body = {"ticket": _ticket(), "decisions": [{"id": "toolu_01A", "approved": True}]}
        with caplog.at_level(logging.WARNING):
            async with http.post(f"{host}/ask/reply", json=body) as response:
                assert response.status == 502
    assert "The graph at http://127.0.0.1:9/api/graph/order-assistant did not answer - " in caplog.text
    assert "sample-key" not in caplog.text


async def test_a_reply_and_a_wait_send_the_entry_s_headers_to_the_engine(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The engine's entry is reached with the access token of its headers, and no line writes it."""
    fake, engine_url = engine
    monkeypatch.setenv("ASK_TEST_ENGINE_TOKEN", "sample-token")
    configure({**BASE, ask.GRAPHS: [{"id": "order-assistant", "entry": f"{engine_url}/api/graph/order-assistant",
                                     "headers": {"authorization": "Bearer ${ASK_TEST_ENGINE_TOKEN}"}}]})
    ticket = _ticket()
    body = {"ticket": ticket, "decisions": [{"id": "toolu_01A", "approved": True}]}
    with caplog.at_level(logging.DEBUG):
        async with aiohttp.ClientSession() as http:
            async with http.get(f"{host}/ask/{ticket}/wait") as response:
                assert response.status == 200
            async with http.post(f"{host}/ask/reply", json=body) as response:
                assert response.status == 200
            async with http.get(f"{host}/health") as response:
                health = await response.text()
    assert fake.authorizations == ["Bearer sample-token", "Bearer sample-token"]
    assert "sample-token" not in caplog.text
    assert "sample-token" not in health


async def test_a_reply_records_the_answer_with_who_decided_and_the_outcome(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str, recorder: Any
) -> None:
    _fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant",
               ask.APP_TOKEN: APP_TOKEN})
    # the wait as person.ask records it; the reply's ticket is another one for the same turn
    event = ask.build_event(ask.validate_message(approval_message()), KEY.encode(), REPLY_URL)
    recorded = await recorder.record(event, ask.iso_utc())
    assert recorded.state == "open"
    body = {"ticket": _ticket(), "decisions": [{"id": "toolu_01A", "approved": True, "note": "Carrier confirmed"}],
            "decided_by": "operator-9"}
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{host}/ask/reply", json=body,
                             headers={"authorization": f"Bearer {APP_TOKEN}"}) as response:
            assert response.status == 200
        rows = await recorder.since(0, 10)
        assert len(rows) == 1
        row = rows[0]
        assert row.id == recorded.id
        assert row.state == "answered"
        assert row.answered_by == "operator-9"
        assert row.answered_at is not None
        assert row.answered_at.endswith("Z")
        assert row.decisions is not None
        assert row.decisions[0]["note"].startswith("[operator-9 at ")
        assert row.decisions[0]["note"].endswith("] Carrier confirmed")
        assert row.outcome == {"status": 200, "body": {"type": "answer", "turn": 3, "run": "resume",
                                                       "message": "Your refund has been issued."}}
        # a wait decided elsewhere: the engine says nothing waits, the record keeps the first answer
        again = {"ticket": _ticket(cid="expired-case"), "decisions": [{"id": "toolu_01A", "approved": False}]}
        async with http.post(f"{host}/ask/reply", json=again) as response:
            assert response.status == 410
    assert len(await recorder.since(0, 10)) == 1, "a wait nobody recorded is not written"
    assert (await recorder.since(0, 10))[0].answered_by == "operator-9"


async def test_the_oauth2_mode_validates_an_access_token_and_the_page_learns_how_to_sign_in(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, engine_url = engine
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    fake.jwks = {"keys": [{**public_jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}
    pem = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant",
               ask.REPLY_AUTH: "oauth2", ask.OAUTH2_ISSUER: ISSUER, ask.OAUTH2_AUDIENCE: AUDIENCE,
               ask.OAUTH2_JWKS_URL: f"{engine_url}/jwks", ask.OAUTH2_CLIENT_ID: "ask-page",
               ask.APP_TOKEN: APP_TOKEN})
    set_attribute(monkeypatch, ask, "_verifier", None)
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "u-17", "preferred_username": "operator-17",
              "iat": now, "exp": now + 300}
    token = jwt.encode(claims, pem, algorithm="RS256", headers={"kid": "k1"})
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(claims, other_key.private_bytes(serialization.Encoding.PEM,
                                                         serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()),
                        algorithm="RS256", headers={"kid": "k1"})
    wrong_audience = jwt.encode({**claims, "aud": "someone-else"}, pem, algorithm="RS256", headers={"kid": "k1"})
    body = {"ticket": _ticket(), "decisions": [{"id": "toolu_01A", "approved": True}]}
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{host}/ask/config") as response:
            assert await response.json() == {
                "auth": "oauth2",
                "oauth2": {"issuer": ISSUER, "client_id": "ask-page", "scopes": "openid profile email",
                           "audience": AUDIENCE},
            }
        async with http.get(f"{host}/ask/{_ticket()}") as response:
            assert response.status == 200, "the shell is open: the script signs the person in"
        async with http.get(f"{host}/ask/{_ticket()}/wait") as response:
            assert response.status == 401
            assert "bearer access token" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json=body) as response:
            assert response.status == 401
            assert "bearer access token" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json=body, headers={"authorization": f"Bearer {forged}"}) as response:
            assert response.status == 401
            assert "InvalidSignatureError" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json=body,
                             headers={"authorization": f"Bearer {wrong_audience}"}) as response:
            assert response.status == 401
            assert "InvalidAudienceError" in (await response.json())["message"]
        async with http.post(f"{host}/ask/reply", json=body, headers={"authorization": f"Bearer {token}"}) as response:
            assert response.status == 200
        assert fake.requests[-1]["body"]["decisions"][0]["note"].startswith("[operator-17 at ")
        async with http.get(f"{host}/ask/{_ticket()}/wait", headers={"authorization": f"Bearer {token}"}) as response:
            assert response.status == 200
            assert (await response.json())["advice"]["type"] == "approval"
        # a channel app's bearer names the person it acts for, in this mode too
        async with http.post(f"{host}/ask/reply", json={**body, "decided_by": "operator-9"},
                             headers={"authorization": f"Bearer {APP_TOKEN}"}) as response:
            assert response.status == 200
        assert fake.requests[-1]["body"]["decisions"][0]["note"].startswith("[operator-9 at ")


async def test_a_bearer_is_trimmed_by_the_white_space_of_the_number_rule(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """The token after Bearer loses the 24 characters around it and no other, and is compared as its bytes: a
    next-line character, a separator or a byte order mark is part of the token in both packs - one runtime's own
    trim took it off and let the token pass, and a character past ASCII was an error no caller could read."""
    settings = configure({**BASE, ask.APP_TOKEN: APP_TOKEN})

    async def via(header: str) -> str:
        request = ask.AsyncHttpRequest().set_header("authorization", header)
        return (await ask.identify(request, settings, "operator-9", True)).via

    assert await via(f"Bearer {APP_TOKEN}") == "app"
    assert await via(f"Bearer \u00a0{APP_TOKEN}\u3000") == "app"
    assert await via(f"Bearer {APP_TOKEN}\u0085") == "none"
    assert await via(f"Bearer {APP_TOKEN}\u001f") == "none"
    assert await via(f"Bearer {APP_TOKEN}\ufeff") == "none"
    assert await via("Bearer caf\u00e9") == "none"
    assert await via("Bearer \u2003") == "none"


async def test_the_engine_has_its_time_at_the_longest_wait_a_timer_holds(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    """ask.engine.timeout at the most a timer holds: the request to the engine is given that long and no longer -
    a second more would carry the Node.js twin's timer past what it holds, which aborts the request at once, before
    a graph that takes a tenth of a second has answered."""
    _fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"order-assistant={engine_url}/api/graph/order-assistant",
               ask.ENGINE_TIMEOUT: "2147483647ms"})
    body = {"ticket": _ticket(cid="slow-case"), "decisions": [{"id": "toolu_01A", "approved": True}]}
    async with aiohttp.ClientSession() as http, http.post(f"{host}/ask/reply", json=body) as response:
        assert response.status == 200
        assert (await response.json())["type"] == "answer"


# --- the PostgreSQL store on a recording fake of the pool -----------------------------------------


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, pool: _FakePool) -> None:
        self._pool = pool

    async def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> _FakeCursor:
        self._pool.log.append((sql, params))
        rows = self._pool.queue.pop(0) if self._pool.queue else self._pool.rows
        return _FakeCursor(rows)


class _FakePool:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.log: list[tuple[str, tuple[Any, ...] | None]] = []
        self.rows = rows or []
        self.queue: list[list[tuple[Any, ...]]] = []  # answers for the next executes, when a test scripts them
        self.opened: tuple[bool, float | None] | None = None
        self.waited: list[float | None] = []  # the timeout each connection was asked for with
        self.closed = False

    async def open(self, wait: bool = False, timeout: float | None = None) -> None:
        self.opened = (wait, timeout)

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[_FakeConnection]:
        self.waited.append(timeout)
        yield _FakeConnection(self)


def _record(**overrides: Any) -> tuple[Any, ...]:
    now = datetime(2026, 11, 19, 9, 12, 5, 123000, tzinfo=UTC)
    values: dict[str, Any] = {
        "id": 7, "seq": 12, "ticket": "t-answer", "graph_id": "order-assistant", "correlation_id": "order-1002-case",
        "turn": 2, "kind": "approval", "description": "Customer-support assistant", "summary": "A refund waits",
        "details": None, "message": {"kind": "approval", "calls": CALLS}, "link": "https://ask.example.test/ask/t-answer",
        "state": "open", "requested_at": now, "expires_at": now + timedelta(days=2), "updated_at": now,
        "answered_at": None, "answered_by": None, "decisions": None, "outcome": None,
    }  # fmt: skip
    values.update(overrides)
    return tuple(values[name.strip()] for name in ask.COLUMNS.split(","))


async def test_the_postgres_store_runs_the_statements_and_maps_the_records() -> None:
    pool = _FakePool([_record()])
    store = ask.PostgresQuestionStore(pool, 2.5)
    await store.open()
    assert pool.opened == (False, None)  # without waiting: psycopg_pool closes for good a pool whose wait gives up
    assert pool.waited == [2.5]  # the first connection is checked apart, within the store's timeout
    assert pool.log == [("SELECT 1", None)]
    now = "2026-11-19T09:12:05.123Z"
    event = ask.build_event(ask.validate_message(approval_message(requested_at="2026-11-19T09:12:04.118Z")),
                            KEY.encode(), REPLY_URL)
    row = await store.record(event, now)
    sql, params = pool.log[-1]
    assert sql == ask.SQL_RECORD_WAIT
    assert params is not None
    assert params[1:5] == ("order-assistant", "order-1002-case", 2, "approval")
    assert params[0] == event["ticket"]
    assert json.loads(params[7]) == event, "the message travels as text for the jsonb column"
    assert params[9] == "2026-11-19T09:12:04.118Z"
    assert params[11] == now
    assert row.id == 7
    assert row.seq == 12
    assert row.requested_at == "2026-11-19T09:12:05.123Z"
    assert row.expires_at == "2026-11-21T09:12:05.123Z"
    assert row.message["calls"] == CALLS
    advice = ask.build_event(ask.validate_message({
        "kind": "advice", "graph_id": "order-assistant", "description": "Customer-support assistant",
        "correlation_id": "order-1002-case", "summary": "The queue is empty",
    }), KEY.encode(), REPLY_URL)
    await store.record(advice, now)
    sql, params = pool.log[-1]
    assert sql == ask.SQL_RECORD_ADVICE
    assert params is not None
    assert params[:2] == ("order-assistant", "order-1002-case")
    # the guard kept a newer row (no row returned): the standing row is read
    pool.queue = [[], [_record(seq=13)]]
    stale = await store.record(event, now)
    assert [entry[0] for entry in pool.log[-2:]] == [ask.SQL_RECORD_WAIT, ask.SQL_WAIT]
    assert stale.seq == 13
    answered = await store.answer(("order-assistant", "order-1002-case", 2), [{"id": "toolu_01A", "approved": True}],
                                  "operator-17", "answered", {"status": 200, "body": {"type": "answer"}}, now)
    sql, params = pool.log[-1]
    assert sql == ask.SQL_ANSWER
    assert params is not None
    assert answered is not None
    assert params[0] == "answered"
    assert params[3] == "operator-17"
    assert params[6:9] == ("order-assistant", "order-1002-case", 2)
    assert params[9] == "answered"
    assert json.loads(params[1]) == [{"id": "toolu_01A", "approved": True}]
    # the guard kept the first decision (no row returned): the row as stored comes back
    pool.queue = [[], [_record(state="answered", answered_by="operator-3")]]
    kept = await store.answer(("order-assistant", "order-1002-case", 2), [], "operator-9", "expired",
                              {"status": 410, "body": {"type": "nothing-waiting"}}, now)
    assert kept is not None
    assert kept.answered_by == "operator-3"
    await store.expire(now)
    assert pool.log[-1] == (ask.SQL_EXPIRE, (now, now))
    await store.since(3, 50)
    assert pool.log[-1] == (ask.SQL_SINCE, (3, 50))
    pool.queue = [[("open", 2), ("advice", 1)]]
    assert await store.counts() == {"open": 2, "advice": 1}
    await store.close()
    assert pool.closed
    mapped = ask.row_from_record(_record(kind="advice", state=None, ticket=None, link=None,
                                         decisions='[{"id":"x","approved":true}]'))
    assert mapped.state is None
    assert mapped.decisions == [{"id": "x", "approved": True}]
    assert mapped.outcome is None
    assert ask.failure(RuntimeError("quotes a row")) == "RuntimeError"


async def test_a_row_past_the_whole_numbers_a_double_holds_is_told_by_the_number_it_has(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The record's id and seq are BIGINT columns: a row is told by the numbers it has - in the row, in the
    recorder's answer and in its log line - where the Node.js twin's own numbers would round them."""
    largest, past = 2**63 - 1, 2**53 + 1
    row = ask.row_from_record(_record(id=largest, seq=past))
    assert (str(row.id), str(row.seq)) == ("9223372036854775807", "9007199254740993")
    set_attribute(monkeypatch, ask, "_store", ask.PostgresQuestionStore(_FakePool([_record(id=largest, seq=past)]), 2.5))
    event = ask.build_event(ask.validate_message(approval_message()), KEY.encode(), REPLY_URL)
    with caplog.at_level("INFO"):
        answer = await ask.question_audit({}, {"record": event})
    assert {name: str(value) for name, value in answer.items()} == {
        "recorded": "True", "id": "9223372036854775807", "seq": "9007199254740993", "state": "open"}
    assert "recorded approval 9223372036854775807 for order-assistant turn 2 (seq 9007199254740993)" in caplog.text


async def test_exact_cases_reach_the_record_with_every_digit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A whole number past 9007199254740991 in a waiting call's input, and in a decision: the record's message and
    decisions columns are given the text both packs write, every digit in it - the Node.js twin's own JSON refused
    such a number, and its question was not recorded."""
    for case in VECTORS["exact_cases"]:
        event = ask.build_event(ask.validate_message(_placed(case["message"], case["numbers"])),
                                case["key"].encode(), case["reply_url"])
        assert event["ticket"] == case["ticket"]
        pool = _FakePool([_record()])
        set_attribute(monkeypatch, ask, "_store", ask.PostgresQuestionStore(pool, 2.5))
        recorded = await ask.question_audit({}, {"record": event})
        assert recorded["recorded"] is True, case["name"]
        params = pool.log[-1][1]
        assert params is not None
        assert params[7] == case["record"], case["name"]
        answer = {"graph_id": event["graph_id"], "correlation_id": event["correlation_id"], "turn": event["turn"],
                  "decisions": _placed(case["decisions"], case["decision_numbers"]), "who": "operator-9", "status": 200,
                  "body": {"type": "answer"}}
        answered = await ask.question_audit({}, {"answer": answer})
        assert answered["recorded"] is True, case["name"]
        params = pool.log[-1][1]
        assert params is not None
        assert params[1] == case["decisions_record"], case["name"]


async def test_a_whole_number_past_a_double_crosses_the_bus_to_the_channels_and_the_record(
    configure: Callable[[dict[str, Any]], Any], channel: list[dict[str, Any]], recorder: Any
) -> None:
    """The same message through the function: the channel is handed every number as it was sent, and the row the
    recorder keeps is the event the channel got."""
    case = VECTORS["exact_cases"][0]
    configure({**BASE, ask.CHANNELS: ["ask.test.channel"]})
    office = PostOffice(registry=default_registry)
    reply = await office.request(ask.ROUTE, _placed(case["message"], case["numbers"]), timeout_ms=5000)
    assert reply.get_status() == 200, reply.body
    assert reply.body["recorded"] is True
    assert reply.body["delivered"] == [{"route": "ask.test.channel", "ok": True, "status": 200}]
    assert reply.body["ticket"] == case["ticket"]
    assert reply.body["expires_at"] == case["expires_at"]
    for number in case["numbers"]:
        assert str(_at(channel[0], number["place"])) == number["digits"], number["place"]
    rows = await recorder.since(0, 10)
    assert json.dumps(rows[0].message, separators=(",", ":"), ensure_ascii=False) == case["record"]


async def test_a_whole_number_past_a_double_in_a_decision_reaches_the_engine_and_the_record(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], recorder: Any
) -> None:
    """A decision that carries such a number: the resume the engine receives and the answer on the row hold every
    digit of it."""
    case = VECTORS["exact_cases"][0]
    fake, engine_url = engine
    configure({**BASE, ask.GRAPHS: f"ledger-assistant={engine_url}/api/graph/ledger-assistant"})
    event = ask.build_event(ask.validate_message(_placed(case["message"], case["numbers"])), KEY.encode(), REPLY_URL)
    await recorder.record(event, ask.iso_utc())
    decisions = _placed(case["decisions"], case["decision_numbers"])
    ticket = _ticket(graph_id=event["graph_id"], cid=event["correlation_id"], turn=event["turn"])
    request = ask.AsyncHttpRequest().set_method("POST").set_url("/ask/reply").set_body({"ticket": ticket, "decisions": decisions})
    try:
        reply = await ask.ask_reply({}, request.to_map())
    finally:
        await ask.shutdown()
    assert reply.get_status() == 200, reply.body
    for number in case["decision_numbers"]:
        assert str(_at(fake.requests[-1]["body"]["decisions"], number["place"])) == number["digits"]
    rows = await recorder.since(0, 10)
    assert rows[0].state == "answered"
    for number in case["decision_numbers"]:
        assert str(_at(rows[0].decisions, number["place"])) == number["digits"]


async def test_the_boot_registers_the_recorder_and_a_silent_database_does_not_stop_it(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pytest.importorskip("psycopg_pool")
    configure({**BASE, ask.AUDIT: "postgres", ask.AUDIT_POSTGRES_PREFIX + "host": "127.0.0.1",
               ask.AUDIT_POSTGRES_PREFIX + "port": "9", ask.AUDIT_POSTGRES_PREFIX + "ssl": "false",
               ask.AUDIT_POSTGRES_PREFIX + "timeout.ms": "300", ask.AUDIT_INSTANCES: "3"})
    fresh = Platform(FunctionRegistry())
    set_attribute(monkeypatch, ask, "platform", fresh)
    ask._attach()
    runner = web.AppRunner(fresh.create_app())
    with caplog.at_level("WARNING"):
        await runner.setup()
    try:
        assert default_registry.exists(ask.AUDIT_ROUTE)
        assert ask._store is not None
        assert ask._store.name == "postgres"
        assert "is not answering at start" in caplog.text
        assert not ask._store._pool.closed, "the pool stays open: the record is reached once the database answers"
        assert ask._sweeper is not None
        assert not ask._sweeper.done()
    finally:
        await runner.cleanup()
    assert ask._store is None, "the shutdown closed the store and stopped the sweeper"
    assert ask._sweeper is None, "the shutdown closed the store and stopped the sweeper"


async def test_a_database_that_does_not_answer_at_start_leaves_the_pool_open() -> None:
    """psycopg_pool's own pool, against a port where nothing listens: the first connection fails within the
    store's timeout and the pool stays open, still connecting in the background, so the record is reached once
    the database answers. Opened with wait=True, as before, the pool was closed for good - psycopg_pool closes a
    pool whose wait gives up, and a closed pool cannot be opened again - and every later write failed with
    PoolClosed. The twin of the transcript audit store's test in the LLM helper."""
    psycopg_pool = pytest.importorskip("psycopg_pool")
    pool = psycopg_pool.AsyncConnectionPool(
        kwargs={"host": "127.0.0.1", "port": 9, "dbname": "x", "user": "x", "sslmode": "disable",
                "connect_timeout": 1},
        min_size=1, max_size=2, open=False, timeout=0.3,
    )  # fmt: skip
    store = ask.PostgresQuestionStore(pool, 0.3)
    try:
        with pytest.raises(psycopg_pool.PoolTimeout):
            await store.open()
        assert not pool.closed
        # a later read still asks the database and gives up in time, where a closed pool refused it at once
        with pytest.raises(psycopg_pool.PoolTimeout):
            await store.counts()
    finally:
        await pool.close()


# --- the host hook, the boot and the inspect command -----------------------------------------------


async def test_the_rest_entries_serve_the_page_and_the_endpoints_and_the_host_keeps_its_own(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    """The reply page and endpoint are rest.yaml entries (RFC-0018) behind private functions of the process: the
    edge serves them in front of the host's own paths, and nothing is mounted on the host any more."""
    configure(BASE)
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{host}/nothing/here") as response:
            assert response.status == 404
            assert (await response.json())["status"] == 404, "an unclaimed path answers the engines' shape"
        async with http.get(f"{host}/health") as response:
            assert response.status == 200, "the actuator stays the host's"
        async with http.post(f"{host}/ask/reply", json={}) as response:
            refused = await response.json()
            assert response.status == 400
            assert refused["status"] == 400
            assert refused["type"] == "error"
            assert response.headers["content-type"] == "application/json", "the engines' error shape"
        async with http.get(f"{host}/ask/config") as response:
            assert response.status == 200, "the configuration is never read as a ticket"
        async with http.put(f"{host}/ask/config") as response:
            assert response.status == 405, "a known path under another method"
    with rest_enabled():
        rest = EventApiServer(default_registry).rest
    assert rest is not None
    expected = {
        ("GET", "/ask/config"): ("ask.config", None),
        ("POST", "/ask/reply"): ("ask.reply", "ask.reply.identity"),
        ("GET", "/ask/v1.payload.mac/wait"): ("ask.wait", "ask.identity"),
        ("GET", "/ask/v1.payload.mac"): ("ask.page", None),
    }
    for (method, path), (service, authentication) in expected.items():
        assigned = rest.table.find(method, path)
        assert assigned is not None, path
        assert assigned.info.service == service, path
        assert assigned.info.authentication == authentication, path
    wait = rest.table.find("GET", "/ask/v1.payload.mac/wait")
    assert wait is not None
    assert wait.path_params == {"ticket": "v1.payload.mac"}
    for route in ("ask.config", "ask.reply", "ask.wait", "ask.page", "ask.identity", "ask.reply.identity"):
        service = default_registry.get(route)
        assert service is not None, route
        assert service.private, route
    fresh = Platform(FunctionRegistry())
    app = fresh.create_app()
    paths = [route.resource.canonical for route in app.router.routes() if route.resource is not None]
    assert not any(path.startswith("/ask") for path in paths), "no route is mounted - the page is rest.yaml's"


async def test_the_platform_hooks_run_the_boot_and_fail_by_name(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure(BASE)
    fresh = Platform(FunctionRegistry())
    set_attribute(monkeypatch, ask, "platform", fresh)
    ask._attach()
    runner = web.AppRunner(fresh.create_app())
    with caplog.at_level("WARNING"):
        await runner.setup()
    try:
        assert "No channel configured" in caplog.text
        assert "No graph configured" in caplog.text
        assert "question record is in memory" in caplog.text
        assert default_registry.exists(ask.AUDIT_ROUTE)
        assert ask._store is not None
        assert ask._store.name == "memory"
    finally:
        await runner.cleanup()
    app_config().set(ask.TICKET_KEY, "")
    set_attribute(monkeypatch, ask, "_settings", None)
    failing = Platform(FunctionRegistry())
    set_attribute(monkeypatch, ask, "platform", failing)
    ask._attach()
    runner = web.AppRunner(failing.create_app())
    with pytest.raises(ask.AskError) as refused:
        await runner.setup()
    assert "ask.ticket.key is not set" in str(refused.value)
    await runner.cleanup()


def test_inspect_reads_a_ticket_or_says_why_not(
    configure: Callable[[dict[str, Any]], Any], capsys: pytest.CaptureFixture[str]
) -> None:
    configure(BASE)
    ticket = _ticket()
    assert ask.inspect([ticket]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["g"] == "order-assistant"
    assert shown["k"] == "approval"
    assert shown["expires_at"].endswith("Z")
    assert ask.inspect([_ticket(expires_in=-1)]) == 1
    assert capsys.readouterr().out.strip() == "410 Ticket expired"
    assert ask.inspect([]) == 1


# --- a live PostgreSQL --------------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("ASK_AUDIT_TEST_URL"),
    reason="a live PostgreSQL: set ASK_AUDIT_TEST_URL, e.g. postgres://mercury:${POSTGRES_PASSWORD}@127.0.0.1:5432/mercury?sslmode=disable",
)
async def test_the_record_lands_on_a_live_postgres() -> None:
    from psycopg_pool import AsyncConnectionPool

    pool = AsyncConnectionPool(os.environ["ASK_AUDIT_TEST_URL"], min_size=1, max_size=2, open=False)
    store = ask.PostgresQuestionStore(pool, 10.0)
    await store.open()
    try:
        async with pool.connection() as connection:
            await connection.execute((_MODULE.parent / "schema" / "postgres.sql").read_bytes())
        cid = f"live-{int(datetime.now(UTC).timestamp())}"
        key = KEY.encode()
        first = await store.record(ask.build_event(ask.validate_message(approval_message(
            correlation_id=cid, requested_at="2026-11-19T09:00:00.000Z")), key, REPLY_URL), ask.iso_utc())
        again = await store.record(ask.build_event(ask.validate_message(approval_message(
            correlation_id=cid, requested_at="2026-11-19T09:05:00.000Z")), key, REPLY_URL), ask.iso_utc())
        assert again.id == first.id, "the same turn upserts"
        assert again.seq > first.seq, "the same turn upserts"
        assert again.ticket != first.ticket, "the same turn upserts"
        stale = await store.record(ask.build_event(ask.validate_message(approval_message(
            correlation_id=cid, requested_at="2026-11-19T08:00:00.000Z")), key, REPLY_URL), ask.iso_utc())
        assert stale.seq == again.seq, "an older message never overwrites a newer row"
        assert stale.ticket == again.ticket, "an older message never overwrites a newer row"
        advice = await store.record(ask.build_event(ask.validate_message({
            "kind": "advice", "graph_id": "order-assistant", "description": "Customer-support assistant",
            "correlation_id": cid, "summary": "The queue is empty",
        }), key, REPLY_URL), ask.iso_utc())
        assert advice.id != first.id
        assert advice.kind == "advice"
        assert advice.state is None
        answered = await store.answer(("order-assistant", cid, 2), [{"id": "toolu_01A", "approved": True}],
                                      "operator-17", "answered", {"status": 200, "body": {"type": "answer"}}, ask.iso_utc())
        assert answered is not None
        assert answered.state == "answered"
        kept = await store.answer(("order-assistant", cid, 2), [{"id": "toolu_01A", "approved": False}],
                                  "operator-9", "expired", {"status": 410, "body": {"type": "nothing-waiting"}}, ask.iso_utc())
        assert kept is not None, "the first accepted decision stands"
        assert kept.answered_by == "operator-17", "the first accepted decision stands"
        assert await store.answer(("order-assistant", f"{cid}-none", 1), [], "x", "answered", {}, ask.iso_utc()) is None
        soon = ask.iso_utc(datetime.now(UTC) - timedelta(seconds=1))
        past = await store.record({**ask.build_event(ask.validate_message(approval_message(
            correlation_id=f"{cid}-b")), key, REPLY_URL), "expires_at": soon}, ask.iso_utc())
        expired = await store.expire(ask.iso_utc())
        assert any(r.id == past.id and r.state == "expired" for r in expired)
        rows = await store.since(first.seq, 100)
        assert {r.id for r in rows} >= {first.id, advice.id, past.id}
        assert (await store.counts()).get("answered", 0) >= 1
    finally:
        await store.close()
