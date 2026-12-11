"""The agent-question app (extensions/agent-question/agent_question.py).

The shared vectors first (tests/vectors/agent-question-vectors.json): the event the intake accepts or refuses, the
request the automated click sends, the pages the replay and the history read, the row id and the cursor a
request names - digits the record holds, or the 400 - what GET /questions asks for, a page size, rows past the
whole numbers a double holds told by the numbers they have, a number, a duration and a switch read by the one
rule of both packs, a time read by their one reader and the white space around a text. Then the app in-process as
the reader of
the question record the main flow keeps: the intake waking the feed, the replay and the history pages and the stream
over the host, the transcripts browsed, a decision forwarded to a fake reply endpoint under the app's bearer and the
row re-read as the recorder left it, the two auth modes with the UI's configuration, the PostgreSQL reader's statements
on a recording fake of the pool, the boot's refusals by name, and - gated on AGENT_QUESTION_TEST_URL - the schemas and
the rows on a live PostgreSQL.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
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

from mercury_composable import (
    FunctionRegistry,
    Platform,
    PostOffice,
    app_config,
    default_registry,
    iso_utc,
)
from mercury_composable.server import EventApiServer

_TESTS = Path(__file__).resolve().parent
_MODULE = _TESTS.parent / "extensions" / "agent-question" / "agent_question.py"
_REST_YAML = _MODULE.parent / "resources" / "rest.yaml"
_RECORD_SCHEMA = _TESTS.parent / "extensions" / "ask-person" / "schema" / "postgres.sql"
_TRANSCRIPT_SCHEMA = _TESTS.parent / "extensions" / "llm-helper" / "schema" / "postgres.sql"

_spec = importlib.util.spec_from_file_location("agent_question_under_test", _MODULE)
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path, so its attributes are
# unknowable statically - Any tells every analyzer to trust the runtime
aq: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("agent_question_under_test", aq)
_spec.loader.exec_module(aq)

VECTORS: dict[str, Any] = json.loads((_TESTS / "vectors" / "agent-question-vectors.json").read_text("utf-8"))

ISSUER = "https://issuer.example.test"
AUDIENCE = "agent-question"
CALLS = [
    {"id": "toolu_01A", "name": "issue_refund", "route": "demo.refund.issue", "wait": True,
     "input": {"order_id": "ORD-1002", "amount": 174.0, "reason": "Shipment lost in transit"}},
]
CONVERSATION_A = "a" * 32
CONVERSATION_B = "b" * 32
CONVERSATION_C = "c" * 32


def wait_event(ticket: str = "t-answer", base: str = "https://ask.example.test", **overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "kind": "approval", "graph_id": "order-assistant",
        "description": "Customer-support assistant: a refund waits for a supervisor",
        "correlation_id": "order-1002-case", "turn": 2, "node": "assist",
        "summary": "A refund waits for the supervisor's decision", "calls": CALLS, "ttl": "2d",
        "requested_at": iso_utc(), "expires_at": iso_utc(datetime.now(UTC) + timedelta(days=2)),
        "ticket": ticket, "link": f"{base}/ask/{ticket}",
    }  # fmt: skip
    event.update(overrides)
    return event


def advice_event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "kind": "advice", "graph_id": "order-assistant", "description": "Customer-support assistant",
        "correlation_id": "order-1002-case", "turn": 2, "node": "decide",
        "summary": "The supervisor's decision was received; the assistant continues",
        "details": "The assistant runs the decided call and answers the customer",
    }  # fmt: skip
    event.update(overrides)
    return event


def make_row(event: dict[str, Any], row_id: int, seq: int, **overrides: Any) -> Any:
    """A row as the main flow's recorder writes it, for the reader under test."""
    wait = event["kind"] in aq.WAIT_KINDS
    now = iso_utc()
    fields: dict[str, Any] = {
        "id": row_id, "seq": seq, "kind": event["kind"], "graph_id": event["graph_id"],
        "correlation_id": event["correlation_id"], "turn": event.get("turn"),
        "ticket": event.get("ticket") if wait else None, "link": event.get("link") if wait else None,
        "description": event["description"], "summary": event["summary"], "details": event.get("details"),
        "message": dict(event), "state": "open" if wait else None, "requested_at": event.get("requested_at") or now,
        "expires_at": event.get("expires_at") if wait else None, "updated_at": now,
    }  # fmt: skip
    fields.update(overrides)
    return aq.Row(**fields)


def put(event: dict[str, Any], row_id: int, seq: int, **overrides: Any) -> Any:
    return aq.reader().put(make_row(event, row_id, seq, **overrides))


def conversation(key: str, started_at: str, correlation_id: str = "order-1002-case", graph_id: str = "order-assistant",
                 status: str = "done") -> dict[str, Any]:
    return {
        "conversation": key, "correlation_id": correlation_id, "graph_id": graph_id, "node": "assist",
        "model": "claude-haiku-4-5", "status": status, "turns": 2, "started_at": started_at, "updated_at": started_at,
        "ended_at": started_at if status == "done" else None, "expires_at": "2027-11-19T09:00:00.000Z",
        "input_tokens": 120, "output_tokens": 40, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
        "system": "You are a careful assistant.", "tools": [{"name": "issue_refund"}],
    }  # fmt: skip


def turn(number: int, status: str = "done") -> dict[str, Any]:
    return {
        "turn": number, "trace_id": f"trace-{number}", "trace_path": "POST /api/graph/order-assistant",
        "correlation_id": "order-1002-case", "started_at": "2026-11-19T09:00:00.000Z", "ended_at": "2026-11-19T09:00:01.000Z",
        "stop_reason": "end_turn" if status == "done" else "tool_use", "status": status, "request_id": f"req-{number}",
        "input_tokens": 60, "output_tokens": 20, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
        "request": [{"role": "user", "content": "refund?"}], "response": [{"type": "text", "text": "Done."}],
        "calls": None if status == "done" else [{"id": "toolu_01A", "name": "issue_refund", "input": {}}],
    }  # fmt: skip


def _names(section: str) -> list[str]:
    return [case["name"] for case in VECTORS[section]]


def _case(section: str, name: str) -> dict[str, Any]:
    return next(case for case in VECTORS[section] if case["name"] == name)


# --- the shared vectors ---------------------------------------------------------------------------


def test_the_vector_file_is_the_shared_contract() -> None:
    assert VECTORS["contract"] == "agent-question"
    assert VECTORS["version"] == 6
    for section in ("intake_cases", "click_cases", "feed_cases", "row_id_cases", "cursor_cases", "number_cases",
                    "switch_cases", "list_cases", "page_size_cases", "exact_cases", "time_cases", "text_cases"):
        assert VECTORS[section], section


@pytest.mark.parametrize("name", _names("intake_cases"))
def test_intake_cases(name: str) -> None:
    case = _case("intake_cases", name)
    if "accepted" in case:
        event = aq.validate_event(case["event"])
        accepted = {"accepted": True, "kind": event["kind"], "graph_id": event["graph_id"], "turn": event.get("turn")}
        assert accepted == case["accepted"]
    else:
        with pytest.raises(aq.AppException) as refused:
            aq.validate_event(case["event"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("click_cases"))
def test_click_cases(name: str) -> None:
    case = _case("click_cases", name)
    if "url" in case:
        assert aq.reply_request(case["link"], case["ticket"], case["decisions"], case["who"]) == (case["url"], case["body"])
    else:
        with pytest.raises(aq.ReplyError) as refused:
            aq.reply_request(case["link"], case["ticket"], case["decisions"], case["who"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


def _feed_rows(specs: list[dict[str, Any]]) -> list[Any]:
    return [
        aq.Row(id=s["id"], seq=s["seq"], kind=s["kind"], graph_id="g", correlation_id=f"c-{s['id']}",
               turn=2 if s["kind"] != "advice" else None, ticket=f"t-{s['id']}" if s["kind"] != "advice" else None,
               link=None, description="d", summary="s", details=None, message={}, state=s["state"],
               requested_at="2026-11-20T00:00:00.000Z", expires_at=None, updated_at="2026-11-20T00:00:00.000Z")
        for s in specs
    ]


async def test_feed_cases_page_the_rows_in_both_directions() -> None:
    for case in VECTORS["feed_cases"]:
        rows = _feed_rows(case["rows"])
        reader = aq.MemoryReader()
        for row in rows:
            reader.put(row)
        for query in case["queries"]:
            if "before" in query:
                page = aq.page_before(rows, query["before"], query["limit"])
                read = await reader.before(query["before"], query["limit"])
            else:
                page = aq.page_since(rows, query["since"], query["limit"])
                read = await reader.since(query["since"], query["limit"])
            shown = {"ids": [r["id"] for r in page["rows"]], "seqs": [r["seq"] for r in page["rows"]],
                     "next": page["next"], "more": page["more"]}
            assert shown == {k: query[k] for k in ("ids", "seqs", "next", "more")}, (case["name"], query)
            assert [r.id for r in read] == query["ids"], (case["name"], query)
        assert await reader.latest() == max(s["seq"] for s in case["rows"])


@pytest.mark.parametrize("name", _names("row_id_cases"))
def test_row_id_cases(name: str) -> None:
    case = _case("row_id_cases", name)
    if "row" in case:
        assert str(aq.row_id_of(case["id"])) == case["row"]
    else:
        with pytest.raises(aq.AppException) as refused:
            aq.row_id_of(case["id"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("cursor_cases"))
def test_cursor_cases(name: str) -> None:
    case = _case("cursor_cases", name)
    if "cursor" in case:
        assert str(aq.stream_cursor(case["last_event_id"], case["since"])) == case["cursor"]
    else:
        with pytest.raises(aq.AppException) as refused:
            aq.stream_cursor(case["last_event_id"], case["since"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("number_cases"))
def test_number_cases(name: str) -> None:
    """A value read as a whole number and as a duration: the one rule of both packs and of every extension."""
    case = _case("number_cases", name)
    assert aq.whole_number(case["value"]) == case["whole"]
    assert aq.duration_ms(case["value"]) == case["duration_ms"]


@pytest.mark.parametrize("name", _names("switch_cases"))
def test_switch_cases(name: str) -> None:
    """A switch: true or false, the default for no value and an empty one, and None - refused - for any other."""
    case = _case("switch_cases", name)
    on, off = (True, False) if case["switch"] == "default" else (case["switch"], case["switch"])
    assert aq.switch_value(case["value"], True) is on
    assert aq.switch_value(case["value"], False) is off


@pytest.mark.parametrize("name", _names("list_cases"))
def test_list_cases(name: str) -> None:
    """What GET /questions asks for, from its parameters as the request wrote them."""
    case = _case("list_cases", name)
    if "paging" in case:
        paging, cursor, limit = aq.list_query(case["query"])
        asked = {"paging": paging, "cursor": None if cursor is None else str(cursor), "limit": limit}
        assert asked == {k: case[k] for k in ("paging", "cursor", "limit")}
    else:
        with pytest.raises(aq.AppException) as refused:
            aq.list_query(case["query"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("page_size_cases"))
def test_page_size_cases(name: str) -> None:
    case = _case("page_size_cases", name)
    assert aq.page_size(case["limit"], case["default"], case["most"]) == case["size"]


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class _RecordingReader:
    """A reader that keeps the instant the transcripts were asked for, and holds no conversation."""

    name = "recording"

    def __init__(self) -> None:
        self.asked: list[str | None] = []

    async def conversations(self, before: str | None, _limit: int, _correlation_id: str | None,
                            _graph_id: str | None) -> list[dict[str, Any]]:
        self.asked.append(before)
        return []


@pytest.mark.parametrize("name", _names("time_cases"))
async def test_time_cases(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A time a caller supplies, by the one reader of both packs: the instant to the millisecond and the text
    written back for it - which is what the transcripts' before hands the store - or no time at all, the 400."""
    case = _case("time_cases", name)
    moment = aq.parse_iso(case["text"])
    reader = _RecordingReader()
    set_attribute(monkeypatch, aq, "_reader", reader)
    request = aq.AsyncHttpRequest().set_query_parameter("before", case["text"]).to_map()
    if case["ms"] is None:
        assert moment is None
        assert aq._stamp(case["text"]) == case["text"], "a stamp the store gave as text is kept as it came"
    else:
        assert (moment - _EPOCH) // timedelta(milliseconds=1) == case["ms"]
        assert aq._stamp(case["text"]) == case["stamp"]
    if case["ms"] is None and case["text"]:
        with pytest.raises(aq.AppException) as refused:
            await aq.transcript_list({}, request)
        assert (refused.value.status, refused.value.message) == (400, "before must be an ISO-8601 time")
        assert reader.asked == []
    else:
        # the store is asked by the text written for the instant; an empty before is no cursor
        reply = await aq.transcript_list({}, request)
        assert reply.get_status() == 200
        assert reader.asked == [case["stamp"]]


@pytest.mark.parametrize("name", _names("text_cases"))
def test_text_cases(name: str, configure: Callable[[dict[str, Any]], Any]) -> None:
    """The white space around a text - the 24 characters of the number rule and no other - and what it decides:
    a setting's text loses it, and a required text of nothing else is missing, in both packs alike."""
    case = _case("text_cases", name)
    assert configure({**BASE, aq.PAGE_TITLE: case["text"]}).page_title == case["trimmed"]
    event = wait_event(summary=case["text"])
    if case["blank"]:
        with pytest.raises(aq.AppException) as refused:
            aq.validate_event(event)
        assert (refused.value.status, refused.value.message) == (400, "summary is required")
    else:
        assert aq.validate_event(event)["summary"] == case["text"]


def test_the_white_space_of_a_number_and_of_a_text_is_the_same_24_characters() -> None:
    """The white space around a number and the white space a blank text is made of are one set: no character of
    the basic plane is the one and a character of a name, or the reverse."""
    event = wait_event()

    def blank(text: str) -> bool:
        try:
            aq.validate_event({**event, "summary": text})
        except aq.AppException:
            return True
        return False

    units = [chr(code) for code in range(0x10000)]
    around_a_number = [ch for ch in units if aq.whole_number(f"{ch}5{ch}") == 5]
    assert [ch for ch in units if blank(ch)] == around_a_number
    assert len(around_a_number) == 24


def _exact_rows(case: dict[str, Any]) -> list[Any]:
    """The rows of an exact case as the database gives them - psycopg reads a BIGINT column as an int."""
    return [
        aq.row_from_record(_record(
            id=int(s["id"]), seq=int(s["seq"]), kind=s["kind"], state=s["state"], correlation_id=f"case-{s['id']}",
            ticket=None if s["kind"] == "advice" else f"t-{s['id']}", link=None))
        for s in case["rows"]
    ]  # fmt: skip


def _shown(page: dict[str, Any]) -> dict[str, Any]:
    """A page as a query of an exact case names it: every number as text."""
    return {"ids": [str(r["id"]) for r in page["rows"]], "seqs": [str(r["seq"]) for r in page["rows"]],
            "next": None if page["next"] is None else str(page["next"]), "more": page["more"]}


async def test_exact_cases_page_rows_by_the_numbers_they_have() -> None:
    for case in VECTORS["exact_cases"]:
        rows = _exact_rows(case)
        reader = aq.MemoryReader()
        for row in rows:
            reader.put(row)
        for query in case["queries"]:
            if "before" in query:
                before = None if query["before"] is None else int(query["before"])
                page = aq.page_before(rows, before, query["limit"])
                read = await reader.before(before, query["limit"])
            else:
                page = aq.page_since(rows, int(query["since"]), query["limit"])
                read = await reader.since(int(query["since"]), query["limit"])
            assert _shown(page) == {k: query[k] for k in ("ids", "seqs", "next", "more")}, (case["name"], query)
            assert [str(r.id) for r in read] == query["ids"], (case["name"], query)
        assert str(await reader.latest()) == case["latest"]


def test_a_whole_float_is_the_whole_number_the_intake_answers_with() -> None:
    """A turn written as a float with a whole value - all the Node.js twin sees of it - or in ASCII digits is the
    whole number in the event the intake hands on, so both packs answer the same."""
    assert type(aq.validate_event(wait_event(turn=2.0))["turn"]) is int
    assert type(aq.validate_event(wait_event(turn=" 2 "))["turn"]) is int
    assert json.dumps(aq.validate_event(advice_event(turn=3.0))["turn"]) == "3"
    assert "turn" not in aq.validate_event({k: v for k, v in advice_event().items() if k != "turn"})


# --- configuration and the fresh reader ------------------------------------------------------------


@pytest.fixture
def configure() -> Iterator[Callable[[dict[str, Any]], Any]]:
    """Set keys on the shared configuration, reload the settings and give the module a fresh memory reader, fresh
    wake-ups and a fresh feed; clear everything afterwards."""
    touched: list[str] = []
    aq._reader = aq.MemoryReader()
    aq._wakeups = aq.Wakeups()
    aq._feed = aq.Feed()

    def apply(values: dict[str, Any]) -> Any:
        for key, value in values.items():
            app_config().set(key, value)
            touched.append(key)
        return aq.configure()

    yield apply
    for key in touched:
        app_config().set(key, None)
    aq._settings = None
    aq._reader = None
    aq._wakeups = aq.Wakeups()
    aq._feed = aq.Feed()


BASE: dict[str, Any] = {aq.STORE: "memory", aq.AUTH: "none", aq.REPLY_TOKEN: "", "event.stream.keep.alive": "1s"}


@pytest.mark.parametrize(
    ("values", "names"),
    [
        ({aq.STORE: "redis"}, "question.store must be memory or postgres"),
        ({aq.AUTH: "basic"}, "question.auth must be one of none, oauth2"),
        ({aq.AUTH: "proxy"}, "question.auth must be one of none, oauth2"),
        ({aq.AUTH: "oauth2"}, "set question.auth.oauth2.issuer or question.auth.oauth2.jwks-url"),
        ({aq.POSTGRES_PREFIX + "port": "db"}, "question.store.postgres.port must be a port number"),
        ({aq.POLL: "0"}, "question.poll must be a duration"),
        # a switch is true or false: any other value stops the boot instead of being read as on
        ({aq.POSTGRES_PREFIX + "ssl": "off"}, "question.store.postgres.ssl must be true or false"),
        ({aq.POSTGRES_PREFIX + "ssl": "no"}, "question.store.postgres.ssl must be true or false"),
        ({aq.POSTGRES_PREFIX + "ssl": 0}, "question.store.postgres.ssl must be true or false"),
        # a number is ASCII digits: the digits of another script, a sign and a number past 2**53 - 1 are refused
        ({aq.POSTGRES_PREFIX + "port": "\u0665\u0664\u0663\u0662"},
         "question.store.postgres.port must be a port number"),
        ({aq.POSTGRES_PREFIX + "port": "+5432"}, "question.store.postgres.port must be a port number"),
        ({aq.POSTGRES_PREFIX + "timeout.ms": "\uff15\uff10\uff10"},
         "question.store.postgres.timeout.ms must be a whole number of milliseconds > 0"),
        ({aq.POSTGRES_PREFIX + "timeout.ms": 9007199254740992},
         "question.store.postgres.timeout.ms must be a whole number of milliseconds > 0"),
        # a duration is such a number and, right after it, a unit
        ({aq.POLL: "\u0663s"}, "question.poll must be a duration"),
        ({aq.POLL: "1 s"}, "question.poll must be a duration"),
        ({aq.REPLY_TIMEOUT: "1.5m"}, "question.reply.timeout must be a duration"),
        ({aq.REPLY_TIMEOUT: "9007199254741s"}, "question.reply.timeout must be a duration"),
        ({aq.POLL: "9" * 5000}, "question.poll must be a duration"),
        # a setting that sets a timer takes no more than a timer holds in both packs: 2147483647 ms
        ({aq.POLL: "2147483648ms"}, "question.poll must be a duration"),
        ({aq.POLL: "25d"}, "question.poll must be a duration"),
        ({aq.REPLY_TIMEOUT: 2147484}, "question.reply.timeout must be a duration"),
        ({aq.POSTGRES_PREFIX + "timeout.ms": 2147483648},
         "question.store.postgres.timeout.ms must be a whole number of milliseconds > 0"),
        # the host's keep-alive interval is how often a quiet stream looks for its device: the key's own message
        ({"event.stream.keep.alive": "30d"},
         "event.stream.keep.alive must be a duration such as 30s, 2m or 500ms (seconds, ms, s, m, h, d), or 0 for none"),
        ({"event.stream.keep.alive": "2147483648ms"},
         "event.stream.keep.alive must be a duration such as 30s, 2m or 500ms (seconds, ms, s, m, h, d), or 0 for none"),
        # a port is 1 to 65535
        ({aq.POSTGRES_PREFIX + "port": 65536}, "question.store.postgres.port must be a port number"),
        ({aq.POSTGRES_PREFIX + "port": "70000"}, "question.store.postgres.port must be a port number"),
        ({aq.POSTGRES_PREFIX + "port": 0}, "question.store.postgres.port must be a port number"),
        # a setting's text is trimmed by the white space of the number rule: any other character is part of it
        ({aq.STORE: "\u0085memory"}, "question.store must be memory or postgres"),
        ({aq.STORE: "memory\ufeff"}, "question.store must be memory or postgres"),
        ({aq.AUTH: "\u001fnone"}, "question.auth must be one of none, oauth2"),
    ],
)
def test_the_boot_fails_by_name(configure: Callable[[dict[str, Any]], Any], values: dict[str, Any], names: str) -> None:
    with pytest.raises(aq.QuestionError) as refused:
        configure({**BASE, **values})
    assert names in str(refused.value)


def test_the_postgres_settings_follow_the_audit_store(configure: Callable[[dict[str, Any]], Any]) -> None:
    settings = configure({
        **BASE, aq.STORE: "postgres", aq.POSTGRES_PREFIX + "host": "db.internal", aq.POSTGRES_PREFIX + "port": "6543",
        aq.POSTGRES_PREFIX + "database": "agents", aq.POSTGRES_PREFIX + "username": "reader",
        aq.POSTGRES_PREFIX + "password": "s3", aq.POSTGRES_PREFIX + "ssl": "false", aq.POSTGRES_PREFIX + "timeout.ms": 2500,
        aq.POLL: "250ms",
    })  # fmt: skip
    assert settings.postgres == {
        "host": "db.internal", "port": 6543, "dbname": "agents", "user": "reader", "password": "s3",
        "sslmode": "disable", "connect_timeout": 2, "options": "-c statement_timeout=2500",
    }  # fmt: skip
    assert settings.postgres_timeout_s == 2.5
    assert settings.poll_ms == 250
    assert settings.reply_timeout_ms == 10_000
    assert settings.oauth2_scopes == "openid profile email"


def test_settings_read_a_number_a_duration_and_a_switch_by_the_one_rule(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """The text a ${NAME:default} reference resolves to and the value a YAML file holds are read alike: a switch in
    any letter case, a whole number or a duration with white space around it, a float with a whole value."""
    settings = configure({
        **BASE, aq.POSTGRES_PREFIX + "ssl": "FALSE", aq.POSTGRES_PREFIX + "port": " 6543\n",
        aq.POSTGRES_PREFIX + "timeout.ms": 2500.0, aq.POLL: " 007s ", aq.REPLY_TIMEOUT: 3.0,
    })  # fmt: skip
    assert settings.postgres["sslmode"] == "disable"
    assert settings.postgres["port"] == 6543
    assert type(settings.postgres["port"]) is int
    assert settings.postgres["options"] == "-c statement_timeout=2500"
    assert settings.poll_ms == 7000
    assert settings.reply_timeout_ms == 3000
    on = configure({aq.POSTGRES_PREFIX + "ssl": "True"})
    assert on.postgres["sslmode"] == "require"
    default = configure({aq.POSTGRES_PREFIX + "ssl": ""})
    assert default.postgres["sslmode"] == "require", "an empty value is the default"


def test_a_setting_that_sets_a_timer_takes_the_longest_wait_a_timer_holds(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """2147483647 ms is the longest delay the Node.js twin's timers hold, so it is the most such a setting takes in
    both packs - in any unit - the host's keep-alive among them; and a port is at most 65535."""
    settings = configure({
        **BASE, aq.POLL: "2147483647ms", aq.REPLY_TIMEOUT: "24d", aq.POSTGRES_PREFIX + "timeout.ms": "2147483647",
        aq.POSTGRES_PREFIX + "port": 65535, "event.stream.keep.alive": "2147483s",
    })  # fmt: skip
    assert settings.poll_ms == 2_147_483_647
    assert settings.reply_timeout_ms == 2_073_600_000
    assert settings.postgres["options"] == "-c statement_timeout=2147483647"
    assert settings.postgres["port"] == 65535
    assert configure({aq.POSTGRES_PREFIX + "port": "1"}).postgres["port"] == 1
    # a keep-alive that is no duration is the host's to refuse, by the same message, when it starts
    assert configure({"event.stream.keep.alive": "soon"}).poll_ms == 2_147_483_647


def test_a_quiet_stream_looks_for_its_device_at_the_keep_alive_a_timer_holds() -> None:
    """At the host's keep-alive interval; every 30 seconds when the host sends none, and when the interval is
    longer than a timer holds - where the Node.js twin's timer would fire at once, over and over."""
    assert aq.look_seconds(1000) == 1.0
    assert aq.look_seconds(500) == 0.5
    assert aq.look_seconds(2_147_483_647) == 2147483.647
    assert aq.look_seconds(0) == 30.0
    assert aq.look_seconds(2_147_483_648) == 30.0
    assert aq.look_seconds(2_592_000_000) == 30.0


def test_a_setting_s_text_is_trimmed_by_the_white_space_of_the_number_rule(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """A setting's text loses the 24 characters around it and no other, so both packs read the same value from one
    file: a byte order mark, a next-line character or a separator - white space to one runtime's own trim only - is
    part of it."""
    settings = configure({
        **BASE, aq.STORE: "\u00a0memory\u3000", aq.AUTH: "\u2028none\t", aq.PAGE_TITLE: "\u2003Questions\u205f",
        aq.REPLY_TOKEN: "\ufefftoken\u0085", aq.OAUTH2_AUDIENCE: "\u001caudience\u001f",
    })  # fmt: skip
    assert settings.store == "memory"
    assert settings.auth == "none"
    assert settings.page_title == "Questions"
    assert settings.reply_token == "\ufefftoken\u0085"
    assert settings.oauth2_audience == "\u001caudience\u001f"


# --- the intake and the feed ----------------------------------------------------------------------


async def test_the_intake_accepts_the_event_and_wakes_the_feed(configure: Callable[[dict[str, Any]], Any]) -> None:
    configure(BASE)
    queue = aq._wakeups.subscribe()
    office = PostOffice(registry=default_registry)
    aq._feed.start(60_000)  # a poll an hour away: only the wake-up can make the feed look
    try:
        put(wait_event(), 1, 1)  # the recorder wrote the row before the channel was told
        reply = await office.request(aq.INTAKE_ROUTE, wait_event(), timeout_ms=5000)
        assert reply.get_status() == 200, reply.body
        assert reply.body == {"accepted": True, "kind": "approval", "graph_id": "order-assistant", "turn": 2}
        woken = await asyncio.wait_for(queue.get(), 2)
        assert woken.id == 1, "the intake's wake-up made the feed look at once"
        assert aq._feed.cursor == 1, "the intake's wake-up made the feed look at once"
        bad = await office.request(aq.INTAKE_ROUTE, {"kind": "notice"}, timeout_ms=5000)
        assert bad.get_status() == 400
        assert "kind must be one of" in str(bad.body)
        advice = await office.request(aq.INTAKE_ROUTE, advice_event(), timeout_ms=5000)
        assert advice.body == {"accepted": True, "kind": "advice", "graph_id": "order-assistant", "turn": 2}
        assert queue.empty(), "nothing new in the record: the feed has nothing to tell"
        put(advice_event(), 2, 2)
        assert [r.id for r in await aq._feed.poll_once()] == [2]
        assert (await asyncio.wait_for(queue.get(), 2)).kind == "advice"
    finally:
        await aq._feed.stop()
        aq._wakeups.unsubscribe(queue)
        await default_registry.bus.close()


# --- the person's side over the host -----------------------------------------------------------------


class FakeReply:
    """The main flow's reply endpoint as the app sees it: scripted by ticket, recording every click, and letting a
    test play the recorder behind it (on_post) before the outcome goes back."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.on_post: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.jwks: dict[str, Any] = {"keys": []}

    async def reply(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.posts.append({"body": body, "authorization": request.headers.get("authorization")})
        if self.on_post is not None:
            await self.on_post(body)
        ticket = body.get("ticket")
        if ticket == "t-expired":
            return web.json_response({"type": "nothing-waiting", "run": "fresh"}, status=410)
        if ticket == "t-refused":
            return web.json_response({"type": "approval", "turn": 2, "error": "not a call waiting for approval",
                                      "calls": CALLS})
        return web.json_response({"type": "answer", "turn": 3, "run": "resume", "message": "Your refund has been issued."})

    async def keys(self, _request: web.Request) -> web.Response:
        return web.json_response(self.jwks)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/ask/reply", self.reply)
        app.router.add_get("/jwks", self.keys)
        return app


async def _serve(app: web.Application) -> tuple[web.AppRunner, str]:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{runner.addresses[0][1]}"


@pytest_asyncio.fixture
async def reply_endpoint() -> AsyncIterator[tuple[FakeReply, str]]:
    fake = FakeReply()
    runner, url = await _serve(fake.app())
    try:
        yield fake, url
    finally:
        await runner.cleanup()


@contextmanager
def rest_enabled() -> Iterator[None]:
    """The app's rest.yaml on the shared configuration, as its application.yml turns it on."""
    config = app_config()
    config.set("rest.automation", True)
    config.set("yaml.rest.automation", f"file:{_REST_YAML}")
    try:
        yield
    finally:
        config.set("rest.automation", None)
        config.set("yaml.rest.automation", None)


def rest_app() -> web.Application:
    """The pack's host serving the app's rest.yaml entries in front of this module's functions, as mercury-serve
    does with rest.automation: true."""
    with rest_enabled():
        return EventApiServer(default_registry).create_app()


@pytest_asyncio.fixture
async def host() -> AsyncIterator[str]:
    runner, url = await _serve(rest_app())
    try:
        yield url
    finally:
        await runner.cleanup()
        await aq.shutdown()
        # the functions run on the default registry's bus, whose workers bind to this test's loop
        await default_registry.bus.close()


async def get_json(url: str, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    async with aiohttp.ClientSession() as http, http.get(url, headers=headers) as response:
        return response.status, await response.json(content_type=None)


def seven_rows() -> None:
    specs = [(1, 3, "approval", "answered"), (2, 2, "advice", None), (3, 5, "question", "open"), (4, 4, "approval", "expired"),
             (5, 7, "approval", "open"), (6, 6, "advice", None), (7, 1, "approval", "answered")]
    for row_id, seq, kind, state in specs:
        event = advice_event(correlation_id=f"case-{row_id}") if kind == "advice" else wait_event(
            ticket=f"t-{row_id}", correlation_id=f"case-{row_id}", kind=kind)
        put(event, row_id, seq, state=state)


async def test_the_replay_and_the_history_page_the_record(configure: Callable[[dict[str, Any]], Any], host: str) -> None:
    configure(BASE)
    seven_rows()
    status, page = await get_json(f"{host}/questions?since=0")
    assert status == 200
    assert [r["id"] for r in page["rows"]] == [7, 2, 1, 4, 3, 6, 5]
    assert page["next"] == 7
    assert page["more"] is False
    assert page["rows"][2]["calls"] == CALLS
    assert page["rows"][2]["ticket"] == "t-1"
    assert page["rows"][1]["state"] is None
    status, tail = await get_json(f"{host}/questions?since=5&limit=1")
    assert [r["id"] for r in tail["rows"]] == [6]
    assert tail["next"] == 6
    assert tail["more"] is True
    status, newest = await get_json(f"{host}/questions?before=&limit=3")
    assert status == 200
    assert [r["id"] for r in newest["rows"]] == [5, 6, 3]
    assert newest["next"] == 5
    assert newest["more"] is True
    assert newest["before"] is None
    status, older = await get_json(f"{host}/questions?before=5&limit=3")
    assert [r["id"] for r in older["rows"]] == [4, 1, 2]
    assert older["next"] == 2
    assert older["more"] is True
    status, oldest = await get_json(f"{host}/questions?before=2&limit=3")
    assert [r["id"] for r in oldest["rows"]] == [7]
    assert oldest["next"] == 1
    assert oldest["more"] is False
    assert (await get_json(f"{host}/questions?since=x"))[0] == 400
    assert (await get_json(f"{host}/questions?before=x"))[0] == 400


async def test_the_list_reads_its_numbers_by_the_rule(configure: Callable[[dict[str, Any]], Any], host: str) -> None:
    """since and before are numbers of the record, limit is a whole number: ASCII digits, or the 400 - the same
    request gets the same answer from both packs."""
    configure(BASE)
    seven_rows()
    refusal = "since, before and limit must be whole numbers"
    # another script's three, a sign, a fraction, a space, one past the largest number the record holds
    for query in ("since=%D9%A3", "before=%D9%A3", "since=%2B3", "since=3.0", "since=%203", "before=3%20",
                  f"since={2**63}", f"before={2**63}", "limit=%D9%A3", "limit=%2B3", "limit=3.0", "limit=1%200",
                  f"limit={2**53}", "before=&limit=x"):
        status, body = await get_json(f"{host}/questions?{query}")
        assert status == 400, query
        assert body["message"] == refusal, query
    status, page = await get_json(f"{host}/questions?since=003&limit=%202%20")
    assert status == 200
    assert [r["id"] for r in page["rows"]] == [4, 3], "leading zeros are digits; white space around a limit is ignored"
    assert page["since"] == 3
    status, page = await get_json(f"{host}/questions?before={2**63 - 1}&limit={2**53 - 1}")
    assert status == 200
    assert len(page["rows"]) == 7, "the largest cursor and the largest limit: every row, a page of the most it takes"
    reader = aq.reader()
    reader.put_conversation(conversation(CONVERSATION_A, "2026-11-19T09:00:00.000Z"), [turn(1)])
    reader.put_conversation(conversation(CONVERSATION_B, "2026-11-19T10:00:00.000Z"), [turn(1)])
    for query in ("limit=%D9%A1", "limit=%2B1", "limit=1.0", f"limit={2**53}"):
        status, body = await get_json(f"{host}/transcripts?{query}")
        assert status == 400, query
        assert body["message"] == "limit must be a whole number", query
    status, listed = await get_json(f"{host}/transcripts?limit=%2001%20")
    assert status == 200
    assert [c["conversation"] for c in listed["conversations"]] == [CONVERSATION_B]


async def test_a_row_past_the_whole_numbers_a_double_holds_is_sent_with_every_digit(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    """The record's id and seq are BIGINT columns: a page, a stream's event and a refusal tell a row by the
    numbers it has - the Node.js twin's own numbers would round them, lose a row whose id rounds to another's and
    put the page in another order."""
    configure(BASE)
    case = VECTORS["exact_cases"][0]
    for row in _exact_rows(case):
        aq.reader().put(row)
    async with aiohttp.ClientSession() as http:
        for query in case["queries"]:
            asked = f"before={query['before'] or ''}" if "before" in query else f"since={query['since']}"
            async with http.get(f"{host}/questions?{asked}&limit={query['limit']}") as response:
                assert response.status == 200, asked
                page = json.loads(await response.text())  # Python reads every digit of a JSON number
            assert _shown(page) == {k: query[k] for k in ("ids", "seqs", "next", "more")}, asked
        async with http.get(f"{host}/questions/events", headers={"last-event-id": "9223372036854775806"}) as response:
            first = (await asyncio.wait_for(response.content.readline(), 5)).decode()
            second = (await asyncio.wait_for(response.content.readline(), 5)).decode()
        assert first == "event: question\n"
        sent = json.loads(second[len("data: "):])
        assert (str(sent["id"]), str(sent["seq"])) == ("9007199254740994", "9223372036854775807")
        body = {"decisions": [{"id": "toolu_01A", "approved": True}]}
        async with http.post(f"{host}/questions/9007199254740992/decide", json=body) as response:
            assert response.status == 409
            assert (await response.json())["message"] == "row 9007199254740992 is an advice - nothing to decide"
        async with http.post(f"{host}/questions/9007199254740995/decide", json=body) as response:
            assert response.status == 404
            assert (await response.json())["message"] == "row 9007199254740995 is not in the record"


async def test_health_tells_a_cursor_past_the_whole_numbers_a_double_holds_in_its_digits(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    """The health reply is rendered by the host, and the Node.js twin's renders no number past 2**53 - 1: the
    feed's cursor is a number up to there and its digits, as text, beyond - the same reply from both packs."""
    configure(BASE)
    put(advice_event(), 1, 2**53 - 1)
    await aq._feed.poll_once()
    info = await aq.question_health({"type": "info"}, None)
    assert info["feed"] == 9007199254740991
    assert type(info["feed"]) is int
    for row in _exact_rows(VECTORS["exact_cases"][0]):
        aq.reader().put(row)
    await aq._feed.poll_once()
    info = await aq.question_health({"type": "info"}, None)
    assert info["feed"] == "9223372036854775807"
    assert info["rows"] == {"advice": 2, "open": 2, "answered": 1, "expired": 1}
    assert json.loads(json.dumps(info))["feed"] == "9223372036854775807", "the host's renderer takes the map"


async def test_the_stream_replays_then_follows_the_feed_with_keep_alives(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    put(wait_event(), 1, 1)
    async with aiohttp.ClientSession() as http, http.get(f"{host}/questions/events",
                                                          headers={"accept": "text/event-stream"}) as response:
        assert response.status == 200
        assert response.content_type == "text/event-stream"
        reader = response.content

        async def frame() -> list[str]:
            lines: list[str] = []
            while True:
                line = (await asyncio.wait_for(reader.readline(), 5)).decode().rstrip("\n")
                if not line:
                    if lines:
                        return lines
                    continue
                lines.append(line)

        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        replayed = await frame()
        assert replayed[0] == "event: question", "the engines' SSE dialect: an event name and the data, no id line"
        first_row = json.loads(replayed[1][len("data: "):])
        assert first_row["ticket"] == "t-answer", "the row's seq is the cursor"
        assert first_row["seq"] == 1, "the row's seq is the cursor"
        ping = await frame()
        assert ping == [": ping"], "a keep-alive while nothing changes"
        put(advice_event(), 2, 2)
        await aq._feed.poll_once()
        live = await frame()
        assert live[0] == "event: question"
        advice = json.loads(live[1][len("data: "):])
        assert advice["kind"] == "advice"
        assert advice["seq"] == 2
        assert "state" in advice, "a null stays on the wire - the UI reads it"
        assert advice["state"] is None, "a null stays on the wire - the UI reads it"
    async with aiohttp.ClientSession() as http, http.get(f"{host}/questions/events",
                                                          headers={"last-event-id": "1"}) as response:
        first = (await asyncio.wait_for(response.content.readline(), 5)).decode()
        second = (await asyncio.wait_for(response.content.readline(), 5)).decode()
        assert first == "event: question\n", "the reconnect resumes after the cursor the browser kept"
        assert json.loads(second[len("data: "):])["seq"] == 2, "the reconnect resumes after the cursor the browser kept"
    async with aiohttp.ClientSession() as http, http.get(f"{host}/questions/events",
                                                          headers={"last-event-id": "x"}) as response:
        assert response.status == 400
        assert "whole number" in (await response.json())["message"]


async def test_a_decision_names_its_row_in_ascii_digits_the_record_holds(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    put(advice_event(), 7, 1)
    put(advice_event(correlation_id="case-10"), 10, 2)
    body = {"decisions": [{"id": "toolu_01A", "approved": True}]}
    largest = 2**63 - 1
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{host}/questions/007/decide", json=body) as response:
            assert response.status == 409, "leading zeros are digits: row 7, which is an advice"
            assert (await response.json())["message"] == "row 7 is an advice - nothing to decide"
        # a sign, an underscore, a space, a newline, a fraction, a radix prefix, another script's seven, one past
        # the largest number the column holds
        for row_id in ("%2B7", "-7", "1_0", "%207", "7%0A", "7.0", "0x7", "%D9%A7", str(largest + 1)):
            async with http.post(f"{host}/questions/{row_id}/decide", json=body) as response:
                assert response.status == 400, row_id
                assert (await response.json())["message"] == "the row id must be a whole number", row_id
        async with http.post(f"{host}/questions/{largest}/decide", json=body) as response:
            assert response.status == 404
            assert (await response.json())["message"] == f"row {largest} is not in the record"


async def test_a_stream_starts_at_a_cursor_in_ascii_digits_the_record_holds(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    largest = 2**63 - 1
    async with aiohttp.ClientSession() as http:
        for cursor in ("%2B1", "-1", "1_0", "%201", "1.0", "1e3", "0x10", "%D9%A1", str(largest + 1)):
            async with http.get(f"{host}/questions/events?since={cursor}") as response:
                assert response.status == 400, cursor
                assert (await response.json())["message"] == "Last-Event-ID must be a whole number", cursor
        for cursor in ("+1", "-1", "1_0", "1.0", "1e3", "0x10", str(largest + 1)):
            async with http.get(f"{host}/questions/events", headers={"last-event-id": cursor}) as response:
                assert response.status == 400, cursor
                assert (await response.json())["message"] == "Last-Event-ID must be a whole number", cursor
        async with http.get(f"{host}/questions/events", headers={"last-event-id": str(largest)}) as response:
            assert response.status == 200, "the largest cursor the record holds opens a stream with nothing to replay"
            assert response.content_type == "text/event-stream"


async def test_the_ui_configuration_names_the_sign_in(configure: Callable[[dict[str, Any]], Any], host: str) -> None:
    configure(BASE)
    assert await get_json(f"{host}/questions/config") == (200, {"auth": "none", "title": "Agent questions"})
    configure({aq.AUTH: "oauth2", aq.OAUTH2_ISSUER: ISSUER, aq.OAUTH2_AUDIENCE: AUDIENCE, aq.OAUTH2_CLIENT_ID: "agent-question-ui",
               aq.PAGE_TITLE: "Decisions"})
    assert await get_json(f"{host}/questions/config") == (200, {
        "auth": "oauth2", "title": "Decisions",
        "oauth2": {"issuer": ISSUER, "client_id": "agent-question-ui", "scopes": "openid profile email", "audience": AUDIENCE},
    })


async def test_a_decision_is_forwarded_and_the_row_is_re_read_as_the_recorder_left_it(
    configure: Callable[[dict[str, Any]], Any], reply_endpoint: tuple[FakeReply, str], host: str
) -> None:
    fake, base = reply_endpoint
    configure({**BASE, aq.REPLY_TOKEN: "channel-app-bearer"})
    row = put(wait_event(ticket="t-answer", base=base), 1, 1)
    queue = aq._wakeups.subscribe()
    decisions = [{"id": "toolu_01A", "approved": True, "note": "Carrier confirmed the loss"}]

    async def recorder(body: dict[str, Any]) -> None:
        # the recorder behind the reply endpoint writes the answer before the outcome goes back
        put(wait_event(ticket=body["ticket"], base=base), 1, 2, state="answered", answered_by=body["decided_by"],
            answered_at=iso_utc(), decisions=body["decisions"], outcome={"status": 200, "body": {"type": "answer"}})

    fake.on_post = recorder
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{host}/questions/{row.id}/decide",
                             json={"decisions": decisions, "decided_by": "operator-17"}) as response:
            result = await response.json()
            assert response.status == 200, result
        assert result["row"]["state"] == "answered"
        assert result["row"]["answered_by"] == "operator-17"
        assert result["outcome"]["status"] == 200
        assert result["outcome"]["body"]["type"] == "answer"
        assert fake.posts[0]["body"] == {"ticket": "t-answer", "decisions": decisions, "decided_by": "operator-17"}
        assert fake.posts[0]["authorization"] == "Bearer channel-app-bearer"
        # the feed was told to look: the change reaches every device
        assert [r.id for r in await aq._feed.poll_once()] == [1]
        woken = queue.get_nowait()
        assert woken.id == row.id
        assert woken.state == "answered"
        async with http.post(f"{host}/questions/{row.id}/decide", json={"decisions": decisions}) as response:
            assert response.status == 409
            assert "operator-17" in (await response.json())["message"]
        # a recorder that did not write (or a wait decided elsewhere): the row is reported as it stands
        fake.on_post = None
        expired = put(wait_event(ticket="t-expired", base=base, correlation_id="case-2"), 2, 3)
        async with http.post(f"{host}/questions/{expired.id}/decide", json={"decisions": decisions}) as response:
            body = await response.json()
        assert body["row"]["state"] == "open"
        assert body["outcome"]["status"] == 410
        refused = put(wait_event(ticket="t-refused", base=base, correlation_id="case-3"), 3, 4)
        async with http.post(f"{host}/questions/{refused.id}/decide", json={"decisions": decisions}) as response:
            body = await response.json()
        assert body["row"]["state"] == "open"
        assert body["outcome"]["body"]["error"].startswith("not a call")
        silent = put(wait_event(ticket="t-silent", base="http://127.0.0.1:9", correlation_id="case-4"), 4, 5)
        configure({aq.REPLY_TIMEOUT: "2s"})
        async with http.post(f"{host}/questions/{silent.id}/decide", json={"decisions": decisions}) as response:
            body = await response.json()
        assert body["row"]["state"] == "open"
        assert body["outcome"]["status"] == 502
        # the refusals of the endpoint itself
        async with http.post(f"{host}/questions/{row.id}/decide", data=b"nope") as response:
            assert response.status == 400
        async with http.post(f"{host}/questions/{row.id}/decide", json={"decisions": []}) as response:
            assert response.status == 400
            assert "non-empty list" in (await response.json())["message"]
        async with http.post(f"{host}/questions/999/decide", json={"decisions": decisions}) as response:
            assert response.status == 404
        advice = put(advice_event(), 5, 6)
        async with http.post(f"{host}/questions/{advice.id}/decide", json={"decisions": decisions}) as response:
            assert response.status == 409
            assert "advice" in (await response.json())["message"]
        async with http.post(f"{host}/questions/{advice.id}/seen") as response:
            assert response.status == 404, "the seen endpoint is gone with the state"
    aq._wakeups.unsubscribe(queue)


async def test_a_whole_number_past_a_double_in_a_decision_and_in_a_row_is_sent_with_every_digit(
    configure: Callable[[dict[str, Any]], Any], reply_endpoint: tuple[FakeReply, str]
) -> None:
    """The click forwards the decisions and answers with the row: a whole number past 9007199254740991 goes to the
    reply endpoint and to the invoker with every digit - the Node.js twin's own JSON refused such a number."""
    fake, base = reply_endpoint
    configure({**BASE, aq.REPLY_TOKEN: "channel-app-bearer"})
    calls = [{"id": "toolu_01A", "name": "transfer_units", "route": "demo.units.transfer", "wait": True,
              "input": {"units": 2**60 + 1}}]
    row = put(wait_event(base=base, calls=calls), 1, 1)
    request = (aq.AsyncHttpRequest().set_method("POST").set_url(f"/questions/{row.id}/decide")
               .set_path_parameter("id", str(row.id)).set_body({"decisions": [{"id": "toolu_01A", "answer": 2**53 + 1}]}))
    try:
        answered = await aq.question_decide({}, request.to_map())
    finally:
        await aq.shutdown()
    assert answered.get_status() == 200
    assert fake.posts[-1]["body"]["decisions"] == [{"id": "toolu_01A", "answer": 9007199254740993}]
    assert '"units": 1152921504606846977' in answered.body


async def test_the_transcripts_are_browsed_from_the_audit_store(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    reader = aq.reader()
    reader.put_conversation(conversation(CONVERSATION_A, "2026-11-19T09:00:00.000Z"), [turn(1, "tool_use"), turn(2)])
    reader.put_conversation(conversation(CONVERSATION_B, "2026-11-19T10:00:00.000Z", correlation_id="release-42",
                                         graph_id="plan-assistant", status="open"), [turn(1, "tool_use")])
    reader.put_conversation(conversation(CONVERSATION_C, "2026-11-19T11:00:00.000Z"), [turn(1)])
    status, page = await get_json(f"{host}/transcripts")
    assert status == 200
    assert [c["conversation"] for c in page["conversations"]] == [CONVERSATION_C, CONVERSATION_B, CONVERSATION_A]
    assert page["next"] == "2026-11-19T09:00:00.000Z"
    assert page["more"] is False
    assert "system" not in page["conversations"][0], "the list is light"
    assert "tools" not in page["conversations"][0], "the list is light"
    status, older = await get_json(f"{host}/transcripts?before=2026-11-19T11:00:00Z&limit=1")
    assert [c["conversation"] for c in older["conversations"]] == [CONVERSATION_B]
    assert older["next"] == "2026-11-19T10:00:00.000Z"
    assert older["more"] is True
    status, by_case = await get_json(f"{host}/transcripts?correlation_id=order-1002-case")
    assert [c["conversation"] for c in by_case["conversations"]] == [CONVERSATION_C, CONVERSATION_A]
    status, by_graph = await get_json(f"{host}/transcripts?graph_id=plan-assistant")
    assert [c["conversation"] for c in by_graph["conversations"]] == [CONVERSATION_B]
    status, one = await get_json(f"{host}/transcripts/{CONVERSATION_A}")
    assert status == 200
    assert one["conversation"]["system"] == "You are a careful assistant."
    assert [t["turn"] for t in one["turns"]] == [1, 2]
    assert one["turns"][0]["calls"][0]["name"] == "issue_refund"
    assert (await get_json(f"{host}/transcripts/{'f' * 32}"))[0] == 404
    assert (await get_json(f"{host}/transcripts/not-a-conversation"))[0] == 400
    assert (await get_json(f"{host}/transcripts?before=yesterday"))[0] == 400
    # before is a time by the one reader of both packs: at an offset it is the same instant - the plus sign of an
    # offset is %2B in a URL, where a bare + is a space - and a time without an offset is none
    status, at_an_offset = await get_json(f"{host}/transcripts?before=2026-11-19T12:00:00%2B01:00&limit=1")
    assert status == 200
    assert [c["conversation"] for c in at_an_offset["conversations"]] == [CONVERSATION_B]
    for text in ("2026-11-19T12:00:00+01:00", "2026-11-19T11:00:00", "2026-11-19T11:00:00z", "2026-11-19%2011:00:00Z",
                 "2026-11-19T11Z", "20261119T110000Z"):
        status, refused = await get_json(f"{host}/transcripts?before={text}")
        assert status == 400, text
        assert refused["message"] == "before must be an ISO-8601 time", text
    assert (await get_json(f"{host}/transcripts?limit=x"))[0] == 400


async def test_the_oauth2_mode_guards_every_read_and_the_click(
    configure: Callable[[dict[str, Any]], Any], reply_endpoint: tuple[FakeReply, str], host: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, base = reply_endpoint
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    fake.jwks = {"keys": [{**public_jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}
    pem = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    configure({**BASE, aq.AUTH: "oauth2", aq.OAUTH2_ISSUER: ISSUER, aq.OAUTH2_AUDIENCE: AUDIENCE,
               aq.OAUTH2_JWKS_URL: f"{base}/jwks", aq.OAUTH2_CLIENT_ID: "agent-question-ui"})
    set_attribute(monkeypatch, aq, "_verifier", None)
    now = int(datetime.now(UTC).timestamp())
    token = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "u-17", "preferred_username": "operator-17",
                        "iat": now, "exp": now + 300}, pem, algorithm="RS256", headers={"kid": "k1"})
    row = put(wait_event(base=base), 1, 1)
    decisions = [{"id": "toolu_01A", "approved": False}]
    async with aiohttp.ClientSession() as http:
        for path in ("/questions?since=0", "/questions/events", "/transcripts", f"/transcripts/{CONVERSATION_A}"):
            async with http.get(f"{host}{path}") as response:
                assert response.status == 401, path
        async with http.get(f"{host}/questions/config") as response:
            assert response.status == 200
            assert (await response.json())["oauth2"]["client_id"] == "agent-question-ui"
        async with http.post(f"{host}/questions/{row.id}/decide", json={"decisions": decisions}) as response:
            assert response.status == 401
        bearer = {"authorization": f"Bearer {token}"}
        async with http.get(f"{host}/questions?since=0", headers=bearer) as response:
            assert response.status == 200
            assert [r["id"] for r in (await response.json())["rows"]] == [1]
        # the token loses the white space of the number rule around it and no other: a next-line character is part
        # of it in both packs, where this runtime's own trim took it off and let the token pass
        async with http.get(f"{host}/questions?since=0", headers={"authorization": f"Bearer {token}\u00a0"}) as response:
            assert response.status == 200
        async with http.get(f"{host}/questions?since=0", headers={"authorization": f"Bearer {token}\u0085"}) as response:
            assert response.status == 401
        async with http.get(f"{host}/transcripts", headers=bearer) as response:
            assert response.status == 200
        async with http.post(f"{host}/questions/{row.id}/decide", json={"decisions": decisions, "decided_by": "spoof"},
                             headers=bearer) as response:
            assert response.status == 200
        assert fake.posts[0]["body"]["decided_by"] == "operator-17", "the token's name, never the body's"


# --- the PostgreSQL reader on a recording fake of the pool ---------------------------------------------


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
        self.queue: list[list[tuple[Any, ...]]] = []
        self.opened: tuple[bool, float] | None = None
        self.closed = False

    async def open(self, wait: bool, timeout: float) -> None:
        self.opened = (wait, timeout)

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_FakeConnection]:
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
    return tuple(values[name.strip()] for name in aq.COLUMNS.split(","))


def _conversation_record(light: bool = True) -> tuple[Any, ...]:
    started = datetime(2026, 11, 19, 9, 0, 0, tzinfo=UTC)
    values = (CONVERSATION_A, "order-1002-case", "order-assistant", "assist", "claude-haiku-4-5", "done", 2, started,
              started, started, started + timedelta(days=365), 120, 40, 0, 0)
    return values if light else values + ("You are a careful assistant.", [{"name": "issue_refund"}])


def _turn_record() -> tuple[Any, ...]:
    started = datetime(2026, 11, 19, 9, 0, 0, tzinfo=UTC)
    return (1, "trace-1", "POST /api/graph/order-assistant", "order-1002-case", started, started + timedelta(seconds=1),
            "tool_use", "tool_use", "req-1", 60, 20, 0, 0, [{"role": "user", "content": "refund?"}],
            [{"type": "tool_use", "id": "toolu_01A", "name": "issue_refund", "input": {}}],
            '[{"id":"toolu_01A","name":"issue_refund","input":{}}]')


async def test_the_postgres_reader_runs_the_statements_and_maps_the_records() -> None:
    pool = _FakePool([_record()])
    reader = aq.PostgresReader(pool, 2.5)
    await reader.open()
    assert pool.opened == (True, 2.5)
    row = await reader.get(7)
    assert pool.log[-1] == (aq.SQL_GET, (7,))
    assert row is not None
    assert row.id == 7
    assert row.seq == 12
    assert row.requested_at == "2026-11-19T09:12:05.123Z"
    assert row.expires_at == "2026-11-21T09:12:05.123Z"
    assert row.public()["calls"] == CALLS
    await reader.since(3, 50)
    assert pool.log[-1] == (aq.SQL_SINCE, (3, 50))
    await reader.before(None, 20)
    assert pool.log[-1] == (aq.SQL_BEFORE, (None, None, 20))
    await reader.before(9, 20)
    assert pool.log[-1] == (aq.SQL_BEFORE, (9, 9, 20))
    pool.queue = [[(42,)]]
    assert await reader.latest() == 42
    assert pool.log[-1] == (aq.SQL_LATEST, ())
    pool.queue = [[]]
    assert await reader.latest() == 0
    pool.queue = [[("open", 3), ("advice", 1)]]
    assert await reader.counts() == {"open": 3, "advice": 1}
    pool.queue = [[_conversation_record()]]
    shown = await reader.conversations("2026-11-19T12:00:00.000Z", 20, "order-1002-case", None)
    assert pool.log[-1] == (aq.SQL_CONVERSATIONS, ("2026-11-19T12:00:00.000Z", "2026-11-19T12:00:00.000Z", "order-1002-case",
                                                  "order-1002-case", None, None, 20))
    assert shown[0]["conversation"] == CONVERSATION_A
    assert shown[0]["started_at"] == "2026-11-19T09:00:00.000Z"
    assert shown[0]["turns"] == 2
    assert shown[0]["input_tokens"] == 120
    assert "system" not in shown[0]
    pool.queue = [[_conversation_record(light=False)], [_turn_record()]]
    one = await reader.conversation(CONVERSATION_A)
    assert [entry[0] for entry in pool.log[-2:]] == [aq.SQL_CONVERSATION, aq.SQL_TURNS]
    assert one is not None
    assert one["conversation"]["system"] == "You are a careful assistant."
    assert one["conversation"]["tools"] == [{"name": "issue_refund"}]
    assert one["turns"][0]["turn"] == 1
    assert one["turns"][0]["status"] == "tool_use"
    assert one["turns"][0]["calls"] == [{"id": "toolu_01A", "name": "issue_refund", "input": {}}], "json text is parsed"
    assert one["turns"][0]["ended_at"] == "2026-11-19T09:00:01.000Z"
    pool.queue = [[]]
    assert await reader.conversation(CONVERSATION_B) is None
    await reader.close()
    assert pool.closed


def test_a_record_s_json_may_arrive_as_text_and_an_advice_has_no_state() -> None:
    record = _record(message='{"kind":"advice"}', decisions="[]", outcome='{"status":410}', kind="advice", ticket=None,
                     link=None, turn=None, expires_at=None, state=None)
    row = aq.row_from_record(record)
    assert row.message == {"kind": "advice"}
    assert row.decisions == []
    assert row.outcome == {"status": 410}
    assert row.turn is None
    assert row.expires_at is None
    assert row.state is None
    assert aq.failure(RuntimeError("quotes a row")) == "RuntimeError"


async def test_a_stopping_application_ends_its_streams(configure: Callable[[dict[str, Any]], Any], host: str) -> None:
    """A device's stream otherwise keeps the process alive past SIGTERM (found by the UI drive of 2026-11-20): the
    shutdown hook ends every stream, a stream opened while stopping ends at once, and the device reconnects."""
    configure(BASE)
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{host}/questions/events") as response:
            assert response.status == 200
            await asyncio.sleep(0.2)
            assert aq._wakeups.connected == 1
            await aq.close_streams()
            body = await asyncio.wait_for(response.read(), 5)  # the stream ended
            assert b"event: question" not in body
        async with http.get(f"{host}/questions/events") as response:
            assert response.status == 200
            await asyncio.wait_for(response.read(), 5)  # a stream opened while stopping ends at once
    await asyncio.sleep(0.1)
    assert aq._wakeups.connected == 0


# --- the React UI's bundle, served by the host ------------------------------------------------------------

PUBLIC = Path(__file__).resolve().parent.parent / "extensions" / "agent-question" / "resources" / "public"


async def test_the_host_serves_the_committed_ui_bundle_at_the_root(configure: Callable[[dict[str, Any]], Any]) -> None:
    """The React UI is built in the Node.js pack and its bundle committed here, in resources/public next to the
    application file; the host's static content service serves it at the root - the app generates no page."""
    configure({**BASE, "static.html.folder": f"file:{PUBLIC}"})
    runner, host = await _serve(rest_app())
    try:
        async with aiohttp.ClientSession() as http:
            async with http.get(f"{host}/") as response:
                index = await response.text()
                assert response.status == 200
                assert response.content_type == "text/html"
                assert '<div id="root">' in index
                assert 'href="/favicon.svg"' in index
            scripts = re.findall(r'src="(/assets/[^"]+\.js)"', index)
            styles = re.findall(r'href="(/assets/[^"]+\.css)"', index)
            assert len(scripts) == 1, "one script and one stylesheet, hashed"
            assert len(styles) == 1, "one script and one stylesheet, hashed"
            async with http.get(f"{host}{scripts[0]}") as response:
                assert response.status == 200
                assert response.content_type == "text/javascript"
            async with http.get(f"{host}{styles[0]}") as response:
                assert response.status == 200
                assert response.content_type == "text/css"
            async with http.get(f"{host}/favicon.svg") as response:
                assert response.status == 200
                assert response.content_type == "image/svg+xml"
            async with http.get(f"{host}/questions/app") as response:
                assert response.status == 404, "the generated page is retired"
            # the engines' actuator endpoints stay at their paths beside the bundle - Kubernetes probes and operations
            for path in ("/info", "/info/routes", "/health", "/env"):
                async with http.get(f"{host}{path}") as response:
                    assert response.status == 200, path
                    assert response.content_type == "application/json", path
                    await response.json()
            async with http.get(f"{host}/livenessprobe") as response:
                assert response.status == 200
                assert await response.text() == "OK"
    finally:
        await runner.cleanup()
        await aq.shutdown()


def test_the_ui_bundle_carries_the_license_notices_of_the_packages_compiled_into_it() -> None:
    """The bundle is built in the Node.js pack, whose build writes the notices beside the chunk, and the deploy
    brings the file here with the bundle. Without it the chunk is other parties' code with no notice."""
    notices = (PUBLIC / "assets" / "THIRD-PARTY-LICENSES.md").read_text(encoding="utf-8")
    entries = [line for line in notices.splitlines() if line.startswith("## ")]
    for package in ("react", "react-dom", "oidc-client-ts", "@mdi/js"):
        assert any(entry.startswith(f"## {package} - ") for entry in entries), (
            f"no notice for {package} among {len(entries)} entries - npm run release in the Node.js pack's UI"
        )


# --- the hooks and the boot ---------------------------------------------------------------------------


async def test_the_platform_hooks_mount_the_routes_and_run_the_boot(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    configure(BASE)
    fresh = Platform(FunctionRegistry())
    set_attribute(monkeypatch, aq, "platform", fresh)
    aq._attach()
    app = fresh.create_app()
    assert len(app.on_shutdown) == 1, "the streams end on shutdown, before the host waits for the requests in flight"
    paths = [route.resource.canonical for route in app.router.routes() if route.resource is not None]
    assert not any(path.startswith(("/questions", "/transcripts")) for path in paths), \
        "no route is mounted - the person's side is rest.yaml's (RFC-0018)"
    with rest_enabled():
        rest = EventApiServer(default_registry).rest
    assert rest is not None
    expected = {
        ("GET", "/questions/config"): "question.config", ("GET", "/questions"): "question.list",
        ("GET", "/questions/events"): "question.events", ("POST", "/questions/7/decide"): "question.decide",
        ("GET", "/transcripts"): "transcript.list", ("GET", f"/transcripts/{CONVERSATION_A}"): "transcript.show",
    }  # fmt: skip
    for (method, path), service in expected.items():
        assigned = rest.table.find(method, path)
        assert assigned is not None, path
        assert assigned.info.service == service, path
        assert (assigned.info.authentication == "question.identity") is (service != "question.config"), path
        registered = default_registry.get(service)
        assert registered is not None, service
        assert registered.private, service
    events = rest.table.find("GET", "/questions/events")
    assert events is not None
    assert events.info.stream
    assert events.info.headers is not None
    decide = rest.table.find("POST", "/questions/7/decide")
    assert decide is not None
    assert decide.path_params == {"id": "7"}
    assert rest.table.find("POST", "/questions/7/seen") is None, "the seen endpoint is gone with the state"
    runner = web.AppRunner(app)
    with caplog.at_level("WARNING"):
        await runner.setup()
    try:
        assert "The store is in memory" in caplog.text
        assert aq.reader().name == "memory"
        assert aq._feed.running
        assert aq._feed.cursor == 0
        info = await aq.question_health({"type": "info"}, None)
        assert info["service"] == "agent.question.inbox"
        assert info["store"] == "memory"
        assert info["auth"] == "none"
        assert info["feed"] == 0
        assert info["rows"] == {}
        assert await aq.question_health({}, None) == "agent.question.inbox is running fine"
    finally:
        await runner.cleanup()
    assert not aq._feed.running, "the cleanup stops the feed"


# --- a live PostgreSQL --------------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("AGENT_QUESTION_TEST_URL"),
    reason="a live PostgreSQL: set AGENT_QUESTION_TEST_URL, e.g. postgres://mercury:${POSTGRES_PASSWORD}@127.0.0.1:5432/mercury?sslmode=disable",
)
async def test_the_reader_finds_the_rows_on_a_live_postgres() -> None:
    from psycopg_pool import AsyncConnectionPool

    pool = AsyncConnectionPool(os.environ["AGENT_QUESTION_TEST_URL"], min_size=1, max_size=2, open=False)
    reader = aq.PostgresReader(pool, 10.0)
    await reader.open()
    try:
        async with pool.connection() as connection:
            await connection.execute(_RECORD_SCHEMA.read_bytes())
            await connection.execute(_TRANSCRIPT_SCHEMA.read_bytes())
            cid = f"live-{int(datetime.now(UTC).timestamp())}"
            event = wait_event(ticket=f"{cid}-1", correlation_id=cid)
            cursor = await connection.execute(
                "INSERT INTO question (seq, ticket, graph_id, correlation_id, turn, kind, description, summary, message, "
                "link, state, requested_at, expires_at, updated_at) VALUES (nextval('question_seq'), %s, %s, %s, %s, %s, %s, "
                "%s, %s::jsonb, %s, 'open', %s::timestamptz, %s::timestamptz, %s::timestamptz) RETURNING id, seq",
                (event["ticket"], event["graph_id"], cid, 2, "approval", event["description"], event["summary"],
                 json.dumps(event), event["link"], event["requested_at"], event["expires_at"], iso_utc()),
            )
            inserted = (await cursor.fetchall())[0]
            conv = f"{int(datetime.now(UTC).timestamp() * 1000):032x}"[-32:]
            await connection.execute(
                "INSERT INTO transcript (conversation, correlation_id, graph_id, node, model, status, turns, started_at, "
                "updated_at, ended_at, expires_at, system, tools) VALUES (%s, %s, %s, %s, %s, 'done', 1, %s::timestamptz, "
                "%s::timestamptz, %s::timestamptz, %s::timestamptz, %s, %s::jsonb) ON CONFLICT DO NOTHING",
                (conv, cid, "order-assistant", "assist", "claude-haiku-4-5", iso_utc(), iso_utc(), iso_utc(), iso_utc(),
                 "sys", "[]"),
            )
            await connection.execute(
                "INSERT INTO transcript_turn (conversation, turn, trace_id, trace_path, correlation_id, started_at, ended_at, "
                "stop_reason, status, request_id, input_tokens, output_tokens, cache_creation_input_tokens, "
                "cache_read_input_tokens, request, response, calls) VALUES (%s, 1, %s, %s, %s, %s::timestamptz, "
                "%s::timestamptz, 'end_turn', 'done', %s, 1, 1, 0, 0, %s::jsonb, %s::jsonb, NULL) ON CONFLICT DO NOTHING",
                (conv, "trace-live", "POST /api/graph/order-assistant", cid, iso_utc(), iso_utc(), "req-live",
                 '[{"role":"user","content":"hi"}]', '[{"type":"text","text":"hello"}]'),
            )
        row_id, seq = int(inserted[0]), int(inserted[1])
        found = await reader.get(row_id)
        assert found is not None
        assert found.ticket == f"{cid}-1"
        assert found.state == "open"
        assert any(r.id == row_id for r in await reader.since(seq - 1, 10))
        assert (await reader.before(None, 5))[0].seq >= seq
        assert await reader.latest() >= seq
        assert (await reader.counts()).get("open", 0) >= 1
        conversations = await reader.conversations(None, 10, cid, None)
        assert [c["conversation"] for c in conversations] == [conv]
        one = await reader.conversation(conv)
        assert one is not None
        assert one["conversation"]["system"] == "sys"
        assert one["turns"][0]["turn"] == 1
    finally:
        await reader.close()
