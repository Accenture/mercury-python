"""The Inbox dashboard (extensions/inbox-dashboard/inbox_dashboard.py).

The shared vectors first (tests/vectors/inbox-dashboard-vectors.json, the file the Node.js twin holds too): the row
the intake writes for a message or the 400 that refuses it, a question's states over an order of messages, the
request an answer sends, the comment a person's text is published as, the bodies of the answer and the comment
calls, what GET /api/inbox/messages asks for and
the page it returns, the replay, a cursor, a page size, a time, the white space around a text, a message id, the
search pattern, an expiry and the settings. What a consumer does with a message is the engines' rule, held by the
``consume`` cases of their own file (tests/vectors/ask-person-protocol-vectors.json). Then the application in
process: the intake behind the Kafka flow adapter's dataset, the API over the host - the list, one message, the
stream, the answer sent to a stand-in for an engine, a comment published and kept, the transcripts - the resume
link kept out of every
answer and of the log, who is at the page on both paths, the PostgreSQL store's statements on a recording fake of
the pool, the boot, and - gated on INBOX_TEST_URL - the schema and the states on a live PostgreSQL.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import subprocess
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
    AppConfig,
    AppException,
    AsyncHttpRequest,
    EventEnvelope,
    PostOffice,
    app_config,
    default_registry,
)
from mercury_composable.config import load_yaml
from mercury_composable.server import EventApiServer

_TESTS = Path(__file__).resolve().parent
_FOLDER = _TESTS.parent / "extensions" / "inbox-dashboard"
_MODULE = _FOLDER / "inbox_dashboard.py"
_REST_YAML = _FOLDER / "resources" / "rest.yaml"
_APPLICATION_YML = _FOLDER / "resources" / "application.yml"
_ADAPTER_YAML = _FOLDER / "resources" / "kafka-flow-adapter.yaml"
_SCHEMA = _FOLDER / "schema" / "postgres.sql"
_TRANSCRIPT_SCHEMA = _TESTS.parent / "extensions" / "llm-helper" / "schema" / "postgres.sql"
_VECTORS = _TESTS / "vectors" / "inbox-dashboard-vectors.json"
_PROTOCOL_VECTORS = _TESTS / "vectors" / "ask-person-protocol-vectors.json"
_GENERATOR = _TESTS.parent / "scripts" / "generate-inbox-dashboard-vectors.py"
# the file both packs hold, and the engines' file as the Java repository holds it
_VECTORS_SHA256 = "210421eed93e0dd6105c33293e162aacdee3e36c0cc9349bbf19677072f1e940"
_PROTOCOL_SHA256 = "a82e68dd9408d0a1b50a9ba7d3c02133f479d58091501f94a7bc0a7088331087"

_spec = importlib.util.spec_from_file_location("inbox_dashboard_under_test", _MODULE)
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path, so its attributes are
# unknowable statically - Any tells every analyzer to trust the runtime
ib: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("inbox_dashboard_under_test", ib)
_spec.loader.exec_module(ib)

VECTORS: dict[str, Any] = json.loads(_VECTORS.read_text("utf-8"))
PROTOCOL: dict[str, Any] = json.loads(_PROTOCOL_VECTORS.read_text("utf-8"))
LOGGER = "inbox_dashboard_under_test"

ISSUER = "https://issuer.example.test"
AUDIENCE = "inbox"
TOKEN = "v1.token-placeholder"
CONVERSATION_A = "a" * 32
CONVERSATION_B = "b" * 32


def _names(section: str) -> list[str]:
    return [case["name"] for case in VECTORS[section]]


def _case(section: str, name: str) -> dict[str, Any]:
    return next(case for case in VECTORS[section] if case["name"] == name)


def _message(name: str) -> dict[str, Any]:
    return dict(_case("intake_cases", name)["message"])


def _refused(error: AppException) -> tuple[int, str]:
    return error.status, error.message


def question(base: str, message_id: str = "1" * 32, **fields: Any) -> dict[str, Any]:
    """A question as an engine publishes it now, whose resume link is the stand-in engine's."""
    now = datetime.now(UTC)
    message = _message("a question")
    message.update({
        "id": message_id, "time": ib.utc_stamp(now),
        "expires_at": ib.utc_stamp(now + timedelta(days=2)),
        "resume": {"method": "POST", "url": f"{base}/api/graph/contract-review",
                   "headers": {"X-Correlation-Id": "contract101", "X-Resume-Token": TOKEN}},
    })  # fmt: skip
    message.update(fields)
    return message


def answer(question_id: str = "1" * 32, message_id: str = "2" * 32, **fields: Any) -> dict[str, Any]:
    message = _message("an answer")
    message.update({"id": message_id, "question_id": question_id, "time": ib.now_stamp()})
    message.update(fields)
    return message


def notification(question_id: str | None = "1" * 32, message_id: str = "3" * 32) -> dict[str, Any]:
    message = _message("a notification that follows a question")
    message.update({"id": message_id, "question_id": question_id, "time": ib.now_stamp()})
    return message


def comment(question_id: str = "1" * 32, message_id: str = "7" * 32, **fields: Any) -> dict[str, Any]:
    """A comment as a gateway publishes one: the agent's hand-over of the shared file, on a question of a test."""
    return {**_message("a comment of another gateway"), "id": message_id, "question_id": question_id, **fields}


async def note(question_id: str, who: str, text: str, refer_to: str | None = None, at: str | None = None,
               message_id: str = "7" * 32) -> Any:  # fmt: skip
    """Keep a comment as this dashboard keeps one that a person wrote in it."""
    now = at or ib.now_stamp()
    written = comment(question_id, message_id, text=text, time=now, refer_to=refer_to,
                      by={"kind": "human", "id": who, "via": "inbox-dashboard"})  # fmt: skip
    if refer_to is None:
        del written["refer_to"]
    return await ib.store().comment(ib.comment_fields(written, now), now)


def dataset(message: Any, topic: str = "ask-person") -> dict[str, Any]:
    """What the Kafka flow adapter hands a function for a record with serializer 'json'."""
    return {"header": {"type": "question"}, "body": message,
            "metadata": {"topic": topic, "partition": 0, "offset": 7, "timestamp": 1}}  # fmt: skip


async def take(message: Any, topic: str = "ask-person") -> Any:
    return await ib.intake({}, dataset(message, topic))


# --- the shared vectors -------------------------------------------------------------------------------


def test_the_vector_file_is_the_one_the_node_twin_runs() -> None:
    held = hashlib.sha256(_VECTORS.read_bytes()).hexdigest()
    assert held == _VECTORS_SHA256, "update both packs' pins when the shared file changes"
    assert VECTORS["contract"] == "inbox-dashboard"
    assert VECTORS["version"] == 2


def test_the_vector_file_is_what_its_script_writes() -> None:
    """The expected values are computed by the extension: a change of behaviour that the file does not show is
    found here, and the script is run again and the file read."""
    done = subprocess.run([sys.executable, str(_GENERATOR), "--check"], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_protocol_file_is_the_engines() -> None:
    """Byte for byte the file of the Java repository (extensions/ask-person, the contract of ADR-0043)."""
    assert hashlib.sha256(_PROTOCOL_VECTORS.read_bytes()).hexdigest() == _PROTOCOL_SHA256
    assert PROTOCOL["spec"] == ib.SPEC


@pytest.mark.parametrize("name", [case["name"] for case in PROTOCOL["consume"]["cases"]])
def test_a_consumer_accepts_ignores_or_refuses_by_the_engines_cases(name: str) -> None:
    case = next(case for case in PROTOCOL["consume"]["cases"] if case["name"] == name)
    assert ib.check_message(case["message"]) == (case["expect"], case.get("reason"))


@pytest.mark.parametrize("name", _names("intake_cases"))
def test_intake_cases(name: str) -> None:
    case = _case("intake_cases", name)
    verdict, reason = ib.check_message(case["message"])
    if case.get("ignored"):
        assert verdict == "ignore"
    elif "comment" in case:
        assert verdict == "accept"
        assert ib.comment_fields(case["message"], case["now"]) == case["comment"]
    elif "row" in case:
        assert verdict == "accept"
        fields = ib.row_fields(case["message"], case["topic"], case["now"])
        assert fields.pop("message") == case["message"], "the message is kept as it came"
        assert fields == case["row"]
    elif verdict == "refuse":
        assert reason == case["error"]
        assert case["status"] == 400
    else:
        with pytest.raises(AppException) as refused:
            if case["message"]["type"] == ib.COMMENT:
                ib.comment_fields(case["message"], case["now"])
            else:
                ib.row_fields(case["message"], case["topic"], case["now"])
        assert _refused(refused.value) == (case["status"], case["error"])


def _told(result: Any) -> Any:
    if result is None:
        return None
    if isinstance(result, ib.Commented):
        result = result.changes
    changes = result if isinstance(result, list) else [result]
    return [["comment", change.id, None] if isinstance(change, ib.Comment) else ["message", change.id, change.state]
            for change in changes]  # fmt: skip


async def _step(store: Any, step: dict[str, Any]) -> Any:
    if "intake" in step:
        return await store.intake(ib.row_fields(step["intake"], step["topic"], step["now"]), step["now"])
    if "pending" in step:
        return await store.pending(step["pending"], step["who"], step["now"])
    if "reopen" in step:
        return await store.reopen(step["reopen"], step["now"])
    if "sweep" in step:
        return await store.sweep(step["sweep"], step["pending_before"])
    return await store.comment(ib.comment_fields(step["comment"], step["now"]), step["now"])


def _standing(row: Any, with_seq: bool = True) -> dict[str, Any]:
    held = {
        "id": row.id, "seq": row.seq, "type": row.type, "state": row.state, "resume": "resume" in row.message,
        "answered_by": row.answered_by, "answered_at": row.answered_at, "assigned_to": row.assigned_to,
        "pending_by": row.pending_by, "pending_at": row.pending_at, "updated_at": row.updated_at,
    }  # fmt: skip
    return held if with_seq else {key: value for key, value in held.items() if key != "seq"}


async def _detail(store: Any, message_id: str) -> dict[str, Any]:
    found = await store.detail(message_id)
    return {
        "answer": None if found.answer is None else found.answer.id,
        "comments": [comment.id for comment in found.comments],
        "notifications": [row.id for row in found.notifications],
        "resume_shown": "resume" in found.public()["message"]["message"],
    }


@pytest.mark.parametrize("name", _names("state_cases"))
async def test_state_cases(name: str) -> None:
    """A question's states over an order of messages, on the memory store: what each step returns, the rows as
    they stand, the comments and what one message shows."""
    case = _case("state_cases", name)
    store = ib.MemoryInboxStore()
    for step in case["steps"]:
        assert _told(await _step(store, step)) == step["changes"], step
    rows, comments = await store.since(0, 1000)
    assert [_standing(row) for row in sorted(rows, key=lambda row: row.id)] == case["rows"]
    assert [comment.public() for comment in comments] == case["comments"]
    assert await store.latest() == max([0, *(row.seq for row in rows), *(c.seq for c in comments)])
    for message_id, shown in case.get("detail", {}).items():
        assert await _detail(store, message_id) == shown


@pytest.mark.parametrize("name", _names("reply_cases"))
def test_reply_cases(name: str) -> None:
    case = _case("reply_cases", name)
    if "request" in case:
        method, url, headers, body = ib.reply_request(case["message"], case["answers"], case["who"])
        sent = {"method": method, "url": url, "headers": headers, "body": body}
        assert sent == case["request"]
    else:
        with pytest.raises(ib.ReplyError) as refused:
            ib.reply_request(case["message"], case["answers"], case["who"])
        assert (refused.value.status, refused.value.message) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("comment_message_cases"))
def test_comment_message_cases(name: str) -> None:
    """The comment that a person's text is published as, and what the inbox keeps it as."""
    case = _case("comment_message_cases", name)
    asked = ib.Row(seq=1, **ib.row_fields(case["question"], "ask-person", case["now"]))
    message = ib.comment_message(asked, case["text"], case["refer_to"], case["who"], case["id"], case["now"])
    assert message == case["message"]
    assert ib.check_message(message) == ("accept", None), "a consumer of the protocol accepts it"
    assert ib.comment_fields(message, case["now"]) == case["kept"]


@pytest.mark.parametrize("name", _names("answers_cases"))
def test_answers_cases(name: str) -> None:
    case = _case("answers_cases", name)
    if "answers" in case:
        assert ib.answers_of(case["body"]) == case["answers"]
    else:
        with pytest.raises(AppException) as refused:
            ib.answers_of(case["body"])
        assert _refused(refused.value) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("comment_cases"))
def test_comment_cases(name: str) -> None:
    case = _case("comment_cases", name)
    if "text" in case:
        assert ib.comment_of(case["body"]) == (case["text"], case["refer_to"])
    else:
        with pytest.raises(AppException) as refused:
            ib.comment_of(case["body"])
        assert _refused(refused.value) == (case["status"], case["error"])


def _asked(query: Any) -> dict[str, Any]:
    return {
        "since": None if query.since is None else str(query.since), "before_time": query.before_time,
        "before_id": query.before_id, "limit": query.limit, "state": query.state, "type": query.type,
        "assigned_to": query.assigned_to, "q": query.q,
    }  # fmt: skip


@pytest.mark.parametrize("name", _names("query_cases"))
def test_query_cases(name: str) -> None:
    """What GET /api/inbox/messages asks for, from its parameters as the request wrote them."""
    case = _case("query_cases", name)
    if "asked" in case:
        assert _asked(ib.messages_query(case["query"])) == case["asked"]
    else:
        with pytest.raises(AppException) as refused:
            ib.messages_query(case["query"])
        assert _refused(refused.value) == (case["status"], case["error"])


def _page_row(held: dict[str, Any]) -> Any:
    message = {"description": held["description"]} if "description" in held else {}
    return ib.Row(
        id=held["id"], seq=int(held["id"], 16), type=held["type"],
        question_id=held["id"] if held["type"] == "question" else None, graph_id=held["graph_id"],
        correlation_id=held["correlation_id"], node=None, turn=None, topic="ask-person", summary=held.get("summary"),
        message=message, sent_at=held["sent_at"], received_at=held["sent_at"], state=held["state"], screening=None,
        expires_at=None, updated_at=held["sent_at"], assigned_to=held.get("assigned_to"),
    )  # fmt: skip


async def test_page_cases_filter_order_and_page_the_messages() -> None:
    """The page by the pure function and by the memory store, which answer alike."""
    for case in VECTORS["page_cases"]:
        rows = [_page_row(held) for held in case["rows"]]
        store = ib.MemoryInboxStore()
        for row in rows:
            store._rows[row.id] = row
        for query in case["queries"]:
            asked = ib.messages_query(query["query"])
            page = ib.page_of(ib.page_rows(rows, asked), asked.limit)
            shown = {"ids": [row["id"] for row in page["messages"]], "next": page["next"], "more": page["more"]}
            assert shown == {key: query[key] for key in ("ids", "next", "more")}, query["query"]
            assert [row.id for row in await store.page(asked)] == query["ids"], query["query"]


def test_replay_cases() -> None:
    for case in VECTORS["replay_cases"]:
        rows = [_page_row({"id": f"{seq:032x}", "sent_at": "2026-12-22T07:00:00.000Z", "type": "question",
                           "state": "open", "graph_id": "g", "correlation_id": "c"}) for seq in case["rows"]]
        comments = [ib.Comment(id=seq, seq=seq, question_id="1" * 32, author="a", text="t", refer_to=None,
                               created_at="2026-12-22T07:00:00.000Z") for seq in case["comments"]]
        for query in case["queries"]:
            since, limit = query["since"], query["limit"]
            after = sorted((row for row in rows if row.seq > since), key=lambda row: row.seq)[:limit]
            said = sorted((c for c in comments if c.seq > since), key=lambda c: c.seq)[:limit]
            page = ib.replay_of(after, said, since, limit)
            shown = {"messages": [row["seq"] for row in page["messages"]],
                     "comments": [comment["seq"] for comment in page["comments"]],
                     "next": page["next"], "more": page["more"]}  # fmt: skip
            assert shown == {key: query[key] for key in ("messages", "comments", "next", "more")}, (case["name"], query)


@pytest.mark.parametrize("name", _names("cursor_cases"))
def test_cursor_cases(name: str) -> None:
    case = _case("cursor_cases", name)
    if "cursor" in case:
        cursor = ib.stream_cursor(case["last_event_id"], case["since"])
        assert (None if cursor is None else str(cursor)) == case["cursor"]
    else:
        with pytest.raises(AppException) as refused:
            ib.stream_cursor(case["last_event_id"], case["since"])
        assert _refused(refused.value) == (case["status"], case["error"])


@pytest.mark.parametrize("name", _names("page_size_cases"))
def test_page_size_cases(name: str) -> None:
    case = _case("page_size_cases", name)
    assert ib.page_size(case["limit"], case["default"], case["most"]) == case["size"]


@pytest.mark.parametrize("name", _names("time_cases"))
def test_time_cases(name: str) -> None:
    """A time by the one reader of both packs: the text written back for its instant, or no time at all."""
    case = _case("time_cases", name)
    assert ib.stamp_of(case["text"]) == case["stamp"]
    if case["stamp"] is not None:
        assert ib.stamp_of(case["stamp"]) == case["stamp"], "a stamp reads as itself"


@pytest.mark.parametrize("name", _names("text_cases"))
def test_text_cases(name: str) -> None:
    """The white space around a text - the 24 characters of both packs' rule and no other."""
    case = _case("text_cases", name)
    assert ib._trimmed(case["text"]) == case["trimmed"]
    assert ib._said(case["text"]) is case["said"]


@pytest.mark.parametrize("name", _names("id_cases"))
def test_id_cases(name: str) -> None:
    case = _case("id_cases", name)
    if "message" in case:
        assert ib.message_id_of(case["id"]) == case["message"]
    else:
        with pytest.raises(AppException) as refused:
            ib.message_id_of(case["id"])
        assert _refused(refused.value) == (case["status"], case["error"])


def test_like_and_expired_cases() -> None:
    for case in VECTORS["like_cases"]:
        assert ib.like_pattern(case["search"]) == case["pattern"], case["name"]
    for case in VECTORS["expired_cases"]:
        assert ib.expired(case["expires_at"], case["now"]) is case["expired"], case["name"]


@pytest.mark.parametrize("name", _names("settings_cases"))
def test_settings_cases(name: str, tmp_path: Path) -> None:
    """Configuration values give the settings, or the exact error that stops the start."""
    case = _case("settings_cases", name)
    config = AppConfig(argv=[], app_dir=str(tmp_path))
    for key, value in {"inbox.store": "memory", "inbox.auth": "none", **case["values"]}.items():
        config.set(key, value)
    if "error" in case:
        with pytest.raises(ib.InboxError) as refused:
            ib.load_settings(config)
        assert str(refused.value) == case["error"]
    else:
        settings = ib.load_settings(config)
        assert {key: getattr(settings, key) for key in case["settings"]} == case["settings"]


def test_the_driver_takes_the_connection_of_the_settings(tmp_path: Path) -> None:
    """The shared cases show the connection by the configuration's names; this pack's driver takes it in its own,
    with the password that no shown setting holds."""
    config = AppConfig(argv=[], app_dir=str(tmp_path))
    word = "sample-word"
    for key, value in {"inbox.postgres.host": "db.internal", "inbox.postgres.port": "6543",
                       "inbox.postgres.database": "agents", "inbox.postgres.username": "inbox",
                       "inbox.postgres.password": word, "inbox.postgres.ssl": "false",
                       "inbox.postgres.timeout.ms": 2500}.items():  # fmt: skip
        config.set(key, value)
    settings = ib.load_settings(config)
    assert settings.postgres == {
        "host": "db.internal", "port": 6543, "dbname": "agents", "user": "inbox", "password": word,
        "sslmode": "disable", "connect_timeout": 2, "options": "-c statement_timeout=2500",
    }  # fmt: skip
    assert settings.postgres_timeout_s == pytest.approx(2.5)
    assert word not in json.dumps(settings.connection)
    config.set("inbox.postgres.username", None)
    config.set("inbox.postgres.password", None)
    config.set("inbox.postgres.ssl", None)
    bare = ib.load_settings(config)
    assert "user" not in bare.postgres
    assert "password" not in bare.postgres
    assert (bare.postgres["sslmode"], bare.connection["username"], bare.connection["ssl"]) == ("require", None, True)


# --- the files that ship with the application --------------------------------------------------------


def test_the_shipped_configuration_is_read_from_its_file() -> None:
    """The keys as resources/application.yml sets them, read from the file: each holds a value, none lies under
    another that holds one, and the settings load."""
    config = AppConfig(path=str(_APPLICATION_YML), argv=[])
    settings = ib.load_settings(config)
    assert (settings.store, settings.auth, settings.title) == ("memory", "none", "Inbox")
    assert (settings.poll_ms, settings.sweep_ms, settings.pending_timeout_ms) == (1000, 15_000, 300_000)
    assert settings.comment_topic == "notify-person", "the notify topic that the adapter file binds"
    assert settings.postgres["sslmode"] == "require"
    assert settings.connection == {"host": "127.0.0.1", "port": 5432, "database": "mercury", "username": "mercury",
                                   "ssl": True, "timeout_ms": 5000}  # fmt: skip
    assert config.get(ib.ADAPTER) == "classpath:/kafka-flow-adapter.yaml"
    keys = [line.split(":")[0] for line in _APPLICATION_YML.read_text("utf-8").splitlines()
            if line and not line.startswith(("#", " "))]  # fmt: skip
    for key in keys:
        assert not any(other.startswith(key + ".") for other in keys), f"{key} holds a value and has keys under it"


def test_every_entry_of_the_api_is_a_function_behind_the_identity_function() -> None:
    entries = load_yaml(_REST_YAML.read_text("utf-8"))["rest"]
    routes = {entry["service"]: entry for entry in entries}
    assert set(routes) == {
        ib.CONFIG_ROUTE, ib.MESSAGES_ROUTE, ib.MESSAGE_ROUTE, ib.EVENTS_ROUTE, ib.ANSWER_ROUTE, ib.COMMENT_ROUTE,
        ib.TRANSCRIPTS_ROUTE, ib.TRANSCRIPT_ROUTE,
    }  # fmt: skip
    for route, entry in routes.items():
        service = default_registry.get(route)
        assert service is not None, route
        assert service.private is False, "an engine relays a call of the UI to the function"
        assert entry["url"].startswith("/api/inbox/"), route
        assert entry.get("authentication") == (None if route == ib.CONFIG_ROUTE else ib.IDENTITY_ROUTE), route
    for route in (ib.INTAKE_ROUTE, ib.IDENTITY_ROUTE, ib.HEALTH_ROUTE):
        service = default_registry.get(route)
        assert service is not None, route
        assert service.private is True, f"{route} is reached from this process alone"
    assert routes[ib.EVENTS_ROUTE]["stream"] is True
    assert routes[ib.EVENTS_ROUTE]["url"] == ib.EVENTS_PATH


def test_the_adapter_file_binds_both_topics_to_the_intake() -> None:
    bindings = load_yaml(_ADAPTER_YAML.read_text("utf-8"))["consumer"]
    assert [binding["topic"] for binding in bindings] == ["ask-person", "notify-person"]
    for binding in bindings:
        assert binding["group"] == "inbox-dashboard"
        assert binding["serializer"] == "json"
        assert binding["flows"] == [f"default -> task://{ib.INTAKE_ROUTE}"]
        assert binding["dlq-topic"] == "inbox-dashboard-dlq"


def test_the_schema_names_what_the_statements_use() -> None:
    schema = _SCHEMA.read_text("utf-8")
    for column in (*ib.COLUMNS.split(", "), *ib.COMMENT_COLUMNS.split(", ")):
        assert f"  {column} " in schema, column
    assert f"pg_advisory_xact_lock({ib.WRITE_LOCK})" in schema
    assert "CREATE SEQUENCE IF NOT EXISTS inbox_seq;" in schema
    assert f"INSERT INTO inbox_schema (version) VALUES ({ib.SCHEMA_VERSION}) ON CONFLICT DO NOTHING;" in schema
    assert f"VALUES ({ib.SCHEMA_VERSION + 1})" not in schema, "the statements are written for the newest version"
    for column in ("message_id", "kind", "via", "received_at"):
        assert f"ALTER TABLE inbox_comment ADD COLUMN IF NOT EXISTS {column} " in schema, "version 1 is brought up"
    assert "CREATE UNIQUE INDEX IF NOT EXISTS inbox_comment_message ON inbox_comment (message_id);" in schema
    # the dashboard reads the version when it starts, so the writer's role may
    assert "GRANT SELECT ON inbox_schema TO inbox_writer;" in schema
    # a comment may name a question that the inbox does not hold: the purge reaches it
    purge = (_SCHEMA.parent / "purge.sql").read_text("utf-8")
    assert "NOT EXISTS (SELECT 1 FROM inbox q WHERE q.id = c.question_id AND q.type = 'question')" in purge
    assert purge.count("DELETE FROM ") == 3


# --- configuration and a fresh store ------------------------------------------------------------------


@pytest.fixture
def configure() -> Iterator[Callable[[dict[str, Any]], Any]]:
    """Set keys on the shared configuration, reload the settings and give the module a fresh memory store, fresh
    wake-ups and a fresh feed; clear everything afterwards."""
    touched: list[str] = []
    ib._store = ib.MemoryInboxStore()
    ib._wakeups = ib.Wakeups()
    ib._feed = ib.Feed()
    ib._verifier = None
    ib._publisher = None

    def apply(values: dict[str, Any]) -> Any:
        for key, value in values.items():
            app_config().set(key, value)
            touched.append(key)
        return ib.configure()

    yield apply
    for key in touched:
        app_config().set(key, None)
    ib._settings = None
    ib._store = None
    ib._wakeups = ib.Wakeups()
    ib._feed = ib.Feed()
    ib._verifier = None
    ib._publisher = None


BASE: dict[str, Any] = {ib.STORE: "memory", ib.AUTH: "none", "event.stream.keep.alive": "1s", ib.REPLY_TIMEOUT: "2s"}


def test_a_url_setting_with_a_user_id_is_refused_by_its_key(configure: Callable[[dict[str, Any]], Any]) -> None:
    """The text names the key and never the URL (the pack's rule for a URL setting)."""
    with pytest.raises(ib.InboxError) as refused:
        configure({**BASE, ib.AUTH: "oauth2", ib.OAUTH2_ISSUER: "https://sample-user:sample-word@issuer.example.test"})
    assert str(refused.value) == "inbox.oauth2.issuer must not contain a user id or a password"
    with pytest.raises(ib.InboxError) as refused:
        configure({**BASE, ib.AUTH: "oauth2", ib.OAUTH2_ISSUER: ISSUER,
                   ib.OAUTH2_JWKS_URL: "https://sample-user@issuer.example.test/jwks"})  # fmt: skip
    assert str(refused.value) == "inbox.oauth2.jwks-url must not contain a user id or a password"


def test_a_quiet_stream_looks_for_its_device_at_the_keep_alive_a_timer_holds() -> None:
    assert ib.look_seconds(1000) == 1.0
    assert ib.look_seconds(2_147_483_647) == 2147483.647
    assert ib.look_seconds(0) == 30.0
    assert ib.look_seconds(2_147_483_648) == 30.0


# --- the intake ---------------------------------------------------------------------------------------


async def test_the_intake_writes_a_message_and_wakes_the_feed(configure: Callable[[dict[str, Any]], Any]) -> None:
    configure(BASE)
    queue = ib._wakeups.subscribe()
    ib._feed.start(60_000)
    office = PostOffice(registry=default_registry)
    try:
        asked = question("http://127.0.0.1:9")
        reply = await office.request(ib.INTAKE_ROUTE, dataset(asked), timeout_ms=5000)
        assert reply.get_status() == 200, reply.body
        assert reply.body == {"accepted": True, "type": "question", "id": "1" * 32, "changed": 1}
        woken = await asyncio.wait_for(queue.get(), 2)
        assert (woken.id, woken.state, woken.topic) == ("1" * 32, "open", "ask-person")
        again = await office.request(ib.INTAKE_ROUTE, dataset(asked), timeout_ms=5000)
        assert again.body == {"accepted": True, "type": "question", "id": "1" * 32, "changed": 0}
        assert queue.empty(), "a redelivery changes nothing, and tells no device"
        ignored = await office.request(ib.INTAKE_ROUTE, dataset({**asked, "type": "reminder"}), timeout_ms=5000)
        assert (ignored.get_status(), ignored.body) == (200, {"accepted": False})
        refused = await office.request(ib.INTAKE_ROUTE, dataset({**asked, "spec": "ask-person/2"}), timeout_ms=5000)
        assert (refused.get_status(), refused.body) == (400, "ask-person/2 is not a version this consumer reads")
        for body in (None, "text", {"body": b"not json"}, {"metadata": {"topic": "ask-person"}}):
            no_message = await office.request(ib.INTAKE_ROUTE, body, timeout_ms=5000)
            assert (no_message.get_status(), no_message.body) == (400, "the message is not a JSON object")
        told = await office.request(ib.INTAKE_ROUTE, dataset(answer(), "notify-person"), timeout_ms=5000)
        assert told.body == {"accepted": True, "type": "answer", "id": "2" * 32, "changed": 2}
        changes = [await asyncio.wait_for(queue.get(), 2) for _ in range(2)]
        assert [(change.type, change.state) for change in changes] == [("answer", None), ("question", "answered")]
        assert "resume" not in changes[1].message, "the token leaves the row with the wait"
        # a comment of another gateway: kept with its question, which it assigns, and told to every device
        handed = await office.request(ib.INTAKE_ROUTE, dataset(comment(), "notify-person"), timeout_ms=5000)
        assert handed.body == {"accepted": True, "type": "comment", "id": "7" * 32, "changed": 2}
        kept, assigned = [await asyncio.wait_for(queue.get(), 2) for _ in range(2)]
        assert (kept.author, kept.kind, kept.via, kept.refer_to) == ("autopilot", "ai", "simple-inbox", "human")
        assert (assigned.id, assigned.state, assigned.assigned_to) == ("1" * 32, "answered", "human")
        twice = await office.request(ib.INTAKE_ROUTE, dataset(comment(), "notify-person"), timeout_ms=5000)
        assert twice.body == {"accepted": True, "type": "comment", "id": "7" * 32, "changed": 0}
        assert queue.empty(), "a comment that the inbox holds changes nothing"
        blank = await office.request(ib.INTAKE_ROUTE, dataset(comment(text=" "), "notify-person"), timeout_ms=5000)
        assert (blank.get_status(), blank.body) == (400, "text must be a text that is not blank")
    finally:
        await ib._feed.stop()
        ib._wakeups.unsubscribe(queue)
        await default_registry.bus.close()


async def test_the_intake_answers_503_when_the_store_cannot_be_written(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    configure(BASE)

    async def down(_fields: Any, _now: str) -> Any:
        raise ConnectionError("the row of " + TOKEN)

    set_attribute(monkeypatch, ib.store(), "intake", down)
    asked = question("http://127.0.0.1:9")
    with caplog.at_level(logging.INFO, logger=LOGGER), pytest.raises(AppException) as refused:
        await take(asked)
    assert _refused(refused.value) == (503, "the inbox is not available")
    assert "Intake could not write the inbox - ConnectionError" in caplog.text
    assert TOKEN not in caplog.text, "a failure is logged by its type, never by its message"


# --- the API over the host ----------------------------------------------------------------------------


class FakeEngine:
    """An engine's graph endpoint as the dashboard sees it: it records every reply, answers as the test scripts
    it, and lets a test play the engine's own publication (on_reply) before the answer goes back."""

    def __init__(self) -> None:
        self.replies: list[dict[str, Any]] = []
        self.moved: list[str] = []
        self.status = 200
        self.body: Any = {"type": "done", "result": "sent back to the supplier"}
        self.on_reply: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.jwks: dict[str, Any] = {"keys": []}

    async def reply(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.replies.append({"method": request.method, "path": request.path, "body": body,
                             "headers": {name.lower(): value for name, value in request.headers.items()}})  # fmt: skip
        if self.on_reply is not None:
            await self.on_reply(body)
        return web.json_response(self.body, status=self.status)

    async def redirect(self, _request: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect("/moved")

    async def after_redirect(self, request: web.Request) -> web.Response:
        self.moved.append(request.headers.get("x-resume-token", ""))
        return web.json_response({"type": "done"})

    async def keys(self, _request: web.Request) -> web.Response:
        return web.json_response(self.jwks)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/api/graph/{graph}", self.reply)
        app.router.add_route("*", "/redirect", self.redirect)
        app.router.add_route("*", "/moved", self.after_redirect)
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
    """The application's rest.yaml on the shared configuration, as its application.yml turns it on."""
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
    """The pack's host serving the rest.yaml entries in front of the module's functions, as mercury-serve does."""
    with rest_enabled():
        app = EventApiServer(default_registry).create_app()
    runner, url = await _serve(app)
    try:
        yield url
    finally:
        await runner.cleanup()
        await ib.shutdown()
        # the functions run on the default registry's bus, whose workers bind to this test's loop
        await default_registry.bus.close()


async def get_json(url: str, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    async with aiohttp.ClientSession() as http, http.get(url, headers=headers) as response:
        return response.status, await response.json(content_type=None)


async def post_json(url: str, body: Any, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    async with aiohttp.ClientSession() as http, http.post(url, json=body, headers=headers) as response:
        return response.status, await response.json(content_type=None)


async def seven_messages(base: str) -> None:
    """Three questions, an answer, two notifications and a comment, in the order they arrive."""
    start = datetime(2026, 12, 22, 7, 0, tzinfo=UTC)
    stamp = [ib.utc_stamp(start + timedelta(minutes=minute)) for minute in range(7)]
    await take(question(base, "1" * 32, time=stamp[0]))
    await take(question(base, "4" * 32, time=stamp[1], correlation_id="contract102", graph_id="order-assistant",
                        summary="A refund waits", description="Customer support: a REFUND of 174.00"))  # fmt: skip
    await take(question(base, "5" * 32, time=stamp[1], correlation_id="contract103", screening="ai"))
    await take(answer("1" * 32, "2" * 32, time=stamp[2]), "notify-person")
    await take({**notification("1" * 32, "3" * 32), "time": stamp[3]}, "notify-person")
    await take({**notification(None, "6" * 32), "time": stamp[4]}, "notify-person")
    await note("4" * 32, "jane.doe", "Sam, can you take this?", "sam.lee", stamp[5])


async def test_the_list_filters_searches_and_pages_the_inbox(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    await seven_messages("http://127.0.0.1:9")
    status, page = await get_json(f"{host}/api/inbox/messages")
    assert status == 200
    assert [row["id"][0] for row in page["messages"]] == ["6", "3", "2", "5", "4", "1"], "newest first, then by id"
    assert page["more"] is False
    assert page["next"] == f"2026-12-22T07:00:00.000Z,{'1' * 32}"
    status, first = await get_json(f"{host}/api/inbox/messages?limit=4")
    assert [row["id"][0] for row in first["messages"]] == ["6", "3", "2", "5"]
    assert first["more"] is True
    async with aiohttp.ClientSession() as http, http.get(f"{host}/api/inbox/messages",
                                                          params={"limit": "4", "before": first["next"]}) as response:
        older = await response.json()
    assert [row["id"][0] for row in older["messages"]] == ["4", "1"], "two messages of one millisecond are told apart"
    assert [row["id"][0] for row in (await get_json(f"{host}/api/inbox/messages?state=open"))[1]["messages"]] == ["5", "4"]
    assert [row["id"][0] for row in (await get_json(f"{host}/api/inbox/messages?type=notification"))[1]["messages"]] == ["6", "3"]
    assert [row["id"][0] for row in (await get_json(f"{host}/api/inbox/messages?assigned_to=sam.lee"))[1]["messages"]] == ["4"]
    assert [row["id"][0] for row in (await get_json(f"{host}/api/inbox/messages?q=refund"))[1]["messages"]] == ["4"]
    assert [row["id"][0] for row in (await get_json(f"{host}/api/inbox/messages?q=CONTRACT103"))[1]["messages"]] == ["5"]
    status, refused = await get_json(f"{host}/api/inbox/messages?state=closed")
    assert (status, refused["message"]) == (400, "state must be one of open, pending, answered, expired")
    status, refused = await get_json(f"{host}/api/inbox/messages?since=1&before=")
    assert (status, refused["message"]) == (400, "give since or before, not both")


async def test_the_replay_tells_every_change_after_a_cursor(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    await seven_messages("http://127.0.0.1:9")
    status, replay = await get_json(f"{host}/api/inbox/messages?since=0")
    assert status == 200
    assert [row["seq"] for row in replay["messages"]] == [3, 4, 5, 6, 7, 9], "a row is told once, as it stands"
    assert [comment["seq"] for comment in replay["comments"]] == [8]
    assert replay["next"] == 9
    assert replay["more"] is False
    assert replay["messages"][2]["state"] == "answered", "the question's row, changed by its answer"
    assert replay["messages"][5]["assigned_to"] == "sam.lee", "the question's row, changed by the comment"
    status, tail = await get_json(f"{host}/api/inbox/messages?since=6&limit=2")
    assert ([row["seq"] for row in tail["messages"]], [c["seq"] for c in tail["comments"]]) == ([7], [8])
    assert (tail["next"], tail["more"]) == (8, True)


async def test_one_message_shows_its_answer_its_comments_and_its_notifications(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    await seven_messages("http://127.0.0.1:9")
    await note("1" * 32, "sam.lee", "Noted.", message_id="8" * 32)
    status, shown = await get_json(f"{host}/api/inbox/messages/{'1' * 32}")
    assert status == 200
    assert shown["message"]["state"] == "answered"
    assert shown["message"]["answered_by"] == {"kind": "human", "id": "jane.doe", "via": "inbox-dashboard"}
    assert shown["answer"]["id"] == "2" * 32
    assert shown["answer"]["message"]["answers"] == [{"id": "a1", "value": "2", "note": "Agreed with legal"}]
    assert [comment["text"] for comment in shown["comments"]] == ["Noted."]
    assert [row["id"] for row in shown["notifications"]] == ["3" * 32]
    assert shown["message"]["message"]["items"][0]["kind"] == "choice", "what a page renders the question from"
    status, plain = await get_json(f"{host}/api/inbox/messages/{'6' * 32}")
    assert (plain["answer"], plain["comments"], plain["notifications"]) == (None, [], [])
    assert plain["message"]["state"] is None, "a null stays on the wire"
    status, missing = await get_json(f"{host}/api/inbox/messages/{'9' * 32}")
    assert (status, missing["message"]) == (404, f"message {'9' * 32} is not in the inbox")
    status, refused = await get_json(f"{host}/api/inbox/messages/7")
    assert (status, refused["message"]) == (400, "a message id is 32 hexadecimal characters")


def _holds_the_link(value: Any) -> bool:
    text = json.dumps(value)
    return TOKEN in text or '"resume"' in text or "X-Resume-Token" in text


async def test_no_call_of_the_api_returns_the_resume_link(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    configure(BASE)
    fake, base = engine
    await take(question(base))
    assert "resume" in (await ib.store().get("1" * 32)).message, "the row holds the link while the question waits"
    for path in ("/api/inbox/messages", "/api/inbox/messages?since=0", f"/api/inbox/messages/{'1' * 32}"):
        status, body = await get_json(f"{host}{path}")
        assert status == 200
        assert not _holds_the_link(body), path
    status, commented = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments", {"text": "ok"})
    assert status == 201
    assert not _holds_the_link(commented)
    status, answered = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer",
                                       {"answers": [{"id": "a1", "value": "2"}]})  # fmt: skip
    assert status == 200
    assert not _holds_the_link(answered)
    assert fake.replies[0]["headers"]["x-resume-token"] == TOKEN, "the engine is the one place the token goes"


# --- the answer ---------------------------------------------------------------------------------------


async def test_an_answer_goes_to_the_resume_link_and_is_pending_until_its_message_arrives(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    configure(BASE)
    fake, base = engine
    await take(question(base))
    answers = [{"id": "a1", "value": "2", "note": "Agreed with legal"}]
    status, sent = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer", {"answers": answers},
                                   {"x-inbox-user": "jane.doe"})  # fmt: skip
    assert status == 200
    assert sent["outcome"] == {"status": 200, "body": {"type": "done", "result": "sent back to the supplier"}}
    assert (sent["message"]["state"], sent["message"]["pending_by"]) == ("pending", "jane.doe")
    reply = fake.replies[0]
    assert (reply["method"], reply["path"]) == ("POST", "/api/graph/contract-review")
    assert reply["headers"]["x-correlation-id"] == "contract101"
    assert reply["headers"]["content-type"] == "application/json"
    assert reply["body"] == {"answers": answers,
                             "answered_by": {"kind": "human", "id": "jane.doe", "via": "inbox-dashboard"}}  # fmt: skip
    status, again = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer", {"answers": answers})
    assert (status, again["message"]) == (409, "an answer to the question is pending")
    assert len(fake.replies) == 1, "a second submit sends nothing"
    # the engine's answer message, whichever gateway collected the answer, is what marks the question answered
    await take(answer(answered_by={"kind": "human", "id": "jane.doe", "via": "inbox-dashboard"}), "notify-person")
    status, shown = await get_json(f"{host}/api/inbox/messages/{'1' * 32}")
    assert (shown["message"]["state"], shown["message"]["answered_by"]["id"]) == ("answered", "jane.doe")
    status, late = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer", {"answers": answers})
    assert (status, late["message"]) == (409, "the question is answered")


async def test_a_reply_that_the_engine_refuses_returns_the_question_to_open_with_the_reason(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    configure(BASE)
    fake, base = engine
    await take(question(base))
    fake.status = 400
    fake.body = {"type": "error", "status": 400, "message": "item 'a1' takes the value of one of its options"}
    status, sent = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer",
                                   {"answers": [{"id": "a1", "value": "Keep the template"}]})  # fmt: skip
    assert status == 200
    assert sent["outcome"] == {"status": 400, "body": fake.body}
    assert (sent["message"]["state"], sent["message"]["pending_by"]) == ("open", None)
    fake.status, fake.body = 409, {"type": "error", "status": 409, "message": "already-answered"}
    status, sent = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer",
                                   {"answers": [{"id": "a1", "value": "2"}]})  # fmt: skip
    assert (sent["outcome"]["status"], sent["message"]["state"]) == (409, "open")
    assert "resume" in (await ib.store().get("1" * 32)).message, "the question can be answered again"
    rows, _comments = await ib.store().since(0, 100)
    assert [row.state for row in rows] == ["open"]
    assert rows[0].seq == 5, "open, pending, open, pending, open: every change moves the sequence"


async def test_an_engine_that_does_not_answer_and_a_redirect_leave_the_question_open(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    configure(BASE)
    fake, base = engine
    await take(question("http://127.0.0.1:9", "1" * 32))
    status, sent = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer",
                                   {"answers": [{"id": "a1", "value": "2"}]})  # fmt: skip
    assert status == 200
    assert sent["outcome"]["status"] == 502
    assert sent["outcome"]["body"]["message"].startswith("the resume link did not answer - ")
    assert sent["message"]["state"] == "open"
    redirected = question(base, "4" * 32)
    redirected["resume"]["url"] = f"{base}/redirect"
    await take(redirected)
    status, sent = await post_json(f"{host}/api/inbox/messages/{'4' * 32}/answer",
                                   {"answers": [{"id": "a1", "value": "2"}]})  # fmt: skip
    assert (sent["outcome"]["status"], sent["message"]["state"]) == (307, "open")
    assert fake.moved == [], "the token goes to the URL the question names and nowhere else"


async def test_what_cannot_be_answered_is_refused_before_anything_is_sent(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    configure(BASE)
    fake, base = engine
    past = ib.utc_stamp(datetime.now(UTC) - timedelta(seconds=5))
    await take(question(base, "1" * 32, expires_at=past))
    await take(question(base, "4" * 32))
    await take(notification(None), "notify-person")
    body = {"answers": [{"id": "a1", "value": "2"}]}
    for path, expected in (
        (f"/api/inbox/messages/{'1' * 32}/answer", (410, "the question has expired")),
        (f"/api/inbox/messages/{'3' * 32}/answer", (409, f"message {'3' * 32} is no question - nothing to answer")),
        (f"/api/inbox/messages/{'9' * 32}/answer", (404, f"message {'9' * 32} is not in the inbox")),
        ("/api/inbox/messages/nine/answer", (400, "a message id is 32 hexadecimal characters")),
    ):
        status, refused = await post_json(f"{host}{path}", body)
        answered = (status, refused["message"])
        assert answered == expected, path
    for bad in ({}, {"answers": []}, {"answers": "2"}, [body]):
        status, refused = await post_json(f"{host}/api/inbox/messages/{'4' * 32}/answer", bad)
        assert (status, refused["message"]) == (400, "answers must be a list with one entry for each item"), bad
    assert fake.replies == []
    # an open question that passed its expiry since the last sweep is refused by its time, not by its state
    assert (await ib.store().get("1" * 32)).state == "expired", "it arrived past its expiry"
    row = await ib.store().get("4" * 32)
    ib.store()._rows[row.id] = ib.replace(row, expires_at=past)
    status, refused = await post_json(f"{host}/api/inbox/messages/{'4' * 32}/answer", body)
    assert (status, refused["message"]) == (410, "the question has expired")
    assert fake.replies == []


async def test_the_sweep_expires_what_has_passed_and_reopens_what_is_stale(
    configure: Callable[[dict[str, Any]], Any]
) -> None:
    settings = configure({**BASE, ib.PENDING_TIMEOUT: "1s"})
    soon = ib.utc_stamp(datetime.now(UTC) + timedelta(milliseconds=150))
    await take(question("http://127.0.0.1:9", "1" * 32, expires_at=soon))
    await take(question("http://127.0.0.1:9", "4" * 32))
    long_ago = ib.utc_stamp(datetime.now(UTC) - timedelta(seconds=5))
    assert (await ib.store().pending("4" * 32, "jane.doe", long_ago)).state == "pending"
    await asyncio.sleep(0.3)
    changed = await ib.sweep_once(settings)
    assert sorted((row.id[0], row.state) for row in changed) == [("1", "expired"), ("4", "open")]
    assert "resume" not in (await ib.store().get("1" * 32)).message
    assert await ib.sweep_once(settings) == []


# --- comments -----------------------------------------------------------------------------------------


async def test_a_comment_is_kept_with_its_question_and_may_ask_a_person_to_follow_up(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    await take(question("http://127.0.0.1:9"))
    await take(notification(None), "notify-person")
    jane = {"x-inbox-user": "jane.doe"}
    status, written = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments",
                                      {"text": "Legal reviews it on Monday."}, jane)  # fmt: skip
    assert status == 201
    assert (written["comment"]["author"], written["comment"]["refer_to"]) == ("jane.doe", None)
    assert (written["comment"]["kind"], written["comment"]["via"]) == ("human", "inbox-dashboard")
    assert ib.MESSAGE_ID.fullmatch(written["comment"]["message_id"]), "the id of the message it is published as"
    assert written["comment"]["received_at"] == written["comment"]["created_at"]
    assert written["message"]["assigned_to"] is None
    status, written = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments",
                                      {"text": "Sam, can you take this?", "refer_to": " sam.lee "}, jane)  # fmt: skip
    assert (written["comment"]["refer_to"], written["message"]["assigned_to"]) == ("sam.lee", "sam.lee")
    assert written["message"]["state"] == "open", "whoever may answer it may still answer it"
    status, shown = await get_json(f"{host}/api/inbox/messages/{'1' * 32}")
    assert [comment["text"] for comment in shown["comments"]] == ["Legal reviews it on Monday.",
                                                                   "Sam, can you take this?"]  # fmt: skip
    status, mine = await get_json(f"{host}/api/inbox/messages?assigned_to=sam.lee&state=open")
    assert [row["id"] for row in mine["messages"]] == ["1" * 32]
    for path, body, expected in (
        (f"/api/inbox/messages/{'3' * 32}/comments", {"text": "ok"}, (404, f"question {'3' * 32} is not in the inbox")),
        (f"/api/inbox/messages/{'9' * 32}/comments", {"text": "ok"}, (404, f"question {'9' * 32} is not in the inbox")),
        (f"/api/inbox/messages/{'1' * 32}/comments", {"text": " "}, (400, "text is required")),
        (f"/api/inbox/messages/{'1' * 32}/comments", {"text": "ok", "refer_to": ""}, (400, "refer_to must name a person")),
        (f"/api/inbox/messages/{'1' * 32}/comments", {"text": "c" * 10_001},
         (400, "text must be at most 10000 characters")),
    ):
        status, refused = await post_json(f"{host}{path}", body)
        answered = (status, refused["message"])
        assert answered == expected, (path, body)


async def test_a_comment_is_published_to_the_notify_topic_before_it_is_kept(
    configure: Callable[[dict[str, Any]], Any], host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The comment that every gateway reads is the one the dashboard keeps: published first, kept under the
    message's id, and unchanged when it comes back from the topic. One that the broker does not take is not kept."""
    configure({**BASE, ib.COMMENT_TOPIC: " contracts.notify "})
    await take(question("http://127.0.0.1:9"))
    sent: list[tuple[dict[str, Any], str]] = []

    async def publisher(message: dict[str, Any], topic: str) -> None:
        _rows, comments = await ib.store().since(0, 100)
        assert comments == [], "published before it is kept"
        sent.append((dict(message), topic))

    set_attribute(monkeypatch, ib, "_publisher", publisher)
    jane = {"x-inbox-user": "jane.doe"}
    url = f"{host}/api/inbox/messages/{'1' * 32}/comments"
    status, written = await post_json(url, {"text": "Sam, can you take this?", "refer_to": "sam.lee"}, jane)
    assert status == 201
    [(message, topic)] = sent
    assert topic == "contracts.notify"
    assert message == {
        "spec": "ask-person/1", "type": "comment", "id": written["comment"]["message_id"],
        "time": written["comment"]["created_at"], "graph_id": "contract-review", "correlation_id": "contract101",
        "question_id": "1" * 32, "text": "Sam, can you take this?",
        "by": {"kind": "human", "id": "jane.doe", "via": "inbox-dashboard"}, "refer_to": "sam.lee",
    }  # fmt: skip
    assert ib.check_message(message) == ("accept", None)
    # the comment comes back from the topic, as every message of the topic does
    echo = await take(message, "contracts.notify")
    assert echo == {"accepted": True, "type": "comment", "id": message["id"], "changed": 0}

    async def refused(_message: dict[str, Any], _topic: str) -> None:
        raise AppException(503, "the comment could not be published")

    set_attribute(monkeypatch, ib, "_publisher", refused)
    status, lost = await post_json(url, {"text": "not taken"}, jane)
    assert (status, lost["message"]) == (503, "the comment could not be published")
    status, shown = await get_json(f"{host}/api/inbox/messages/{'1' * 32}")
    assert [held["text"] for held in shown["comments"]] == ["Sam, can you take this?"], "nothing more is kept"
    # a question that is not there is told before anything is published
    sent.clear()
    set_attribute(monkeypatch, ib, "_publisher", publisher)
    status, _missing = await post_json(f"{host}/api/inbox/messages/{'9' * 32}/comments", {"text": "ok"}, jane)
    assert (status, sent) == (404, [])


@contextmanager
def publisher_route(handler: Callable[..., Any]) -> Iterator[None]:
    """A stand-in for the pack's Kafka extension under its route, for the length of a test."""
    original = default_registry.get(ib.PUBLISH_ROUTE)
    default_registry.register(ib.PUBLISH_ROUTE, handler, instances=1, private=True)
    try:
        yield
    finally:
        if original is None:
            default_registry._services.pop(ib.PUBLISH_ROUTE, None)
        else:
            default_registry.register(ib.PUBLISH_ROUTE, original.handler, instances=original.instances,
                                      private=original.private, interceptor=original.interceptor)  # fmt: skip


async def test_a_comment_goes_to_the_kafka_extension_with_the_record_headers_of_the_protocol(
    configure: Callable[[dict[str, Any]], Any], caplog: pytest.LogCaptureFixture
) -> None:
    configure(BASE)
    message = comment(text="a private note")
    seen: list[tuple[dict[str, str], Any]] = []

    async def taken(headers: dict[str, str], body: Any) -> Any:
        seen.append((dict(headers), body))
        return None

    async def not_taken(_headers: dict[str, str], _body: Any) -> Any:
        raise AppException(500, "Kafka delivery failed - a private note")

    try:
        with publisher_route(taken):
            await ib.publish_comment(message, "notify-person")
        [(headers, body)] = seen
        assert body == message
        named = {name: headers[name] for name in ("topic", "type", "spec", "graph_id")}
        assert named == {"topic": "notify-person", "type": "comment", "spec": "ask-person/1",
                         "graph_id": "contract-review"}  # fmt: skip
        with (publisher_route(not_taken), caplog.at_level(logging.INFO, logger=LOGGER),
              pytest.raises(AppException) as refused):  # fmt: skip
            await ib.publish_comment(message, "notify-person")
        assert _refused(refused.value) == (503, "the comment could not be published")
        assert "A comment could not be published - the publisher answered 500" in caplog.text
        assert "a private note" not in caplog.text, "the failure is logged by its status, never by the comment"
    finally:
        await default_registry.bus.close()


# --- the stream ---------------------------------------------------------------------------------------


async def test_the_stream_starts_at_the_present_and_follows_the_feed(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    await take(question("http://127.0.0.1:9"))
    async with aiohttp.ClientSession() as http, http.get(f"{host}{ib.EVENTS_PATH}",
                                                          headers={"accept": "text/event-stream"}) as response:
        assert response.status == 200
        assert response.content_type == "text/event-stream"
        assert response.headers["x-accel-buffering"] == "no"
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

        assert await frame() == ["event: ready", 'data: {"seq": 1}'], "the cursor a device comes back with"
        assert await frame() == [": ping"], "what the inbox held is not replayed: the list reads it"
        await note("1" * 32, "jane.doe", "Sam?", "sam.lee")
        await take(notification(), "notify-person")
        await ib._feed.poll_once()
        names: list[str] = []
        seqs: list[int] = []
        for _ in range(3):
            live = await frame()
            names.append(live[0])
            seqs.append(json.loads(live[1][len("data: "):])["seq"])
        assert names == ["event: comment", "event: message", "event: message"]
        assert seqs == [2, 3, 4], "the comment, the question it assigned, the notification"
    async with aiohttp.ClientSession() as http, http.get(f"{host}{ib.EVENTS_PATH}",
                                                          headers={"last-event-id": "3"}) as response:
        lines = [(await asyncio.wait_for(response.content.readline(), 5)).decode() for _ in range(5)]
        assert lines[:3] == ["event: ready\n", 'data: {"seq": 3}\n', "\n"]
        assert lines[3] == "event: message\n", "the reconnect resumes after the cursor the device kept"
        assert json.loads(lines[4][len("data: "):])["seq"] == 4
    async with aiohttp.ClientSession() as http, http.get(f"{host}{ib.EVENTS_PATH}?since=0") as response:
        lines = [(await asyncio.wait_for(response.content.readline(), 5)).decode() for _ in range(8)]
        assert lines[:2] == ["event: ready\n", 'data: {"seq": 0}\n'], "a device may ask for the whole record"
        assert (lines[3], json.loads(lines[4][len("data: "):])["seq"]) == ("event: comment\n", 2)
        row = json.loads(lines[7][len("data: "):])
        assert (lines[6], row["seq"], row["id"], row["assigned_to"]) == ("event: message\n", 3, "1" * 32, "sam.lee")
        assert not _holds_the_link(row)
    async with aiohttp.ClientSession() as http, http.get(f"{host}{ib.EVENTS_PATH}?since=x") as response:
        assert response.status == 400
        assert "whole number" in (await response.json())["message"]


async def test_the_feed_and_a_replay_continue_past_a_full_page(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page of one kind may be full while the other is not: the run stops at the page's size, so a reader that
    continues from its last change misses none."""
    configure(BASE)
    set_attribute(monkeypatch, ib, "LIST_LIMIT_MAX", 2)
    await take(question("http://127.0.0.1:9"))
    for number in range(4):
        await note("1" * 32, "jane.doe", f"comment {number}", message_id=f"{number + 1000:032x}")
    await take(notification(), "notify-person")
    queue = ib._wakeups.subscribe()
    told = await ib._feed.poll_once()
    assert [change.seq for change in told] == [1, 2, 3, 4, 5, 6]
    assert ib._feed.cursor == 6
    assert [queue.get_nowait().seq for _ in range(6)] == [1, 2, 3, 4, 5, 6]


# --- who is at the page -------------------------------------------------------------------------------


def _request_map(path: str, headers: dict[str, str] | None = None, **session: str) -> dict[str, Any]:
    """A request as an engine's relay hands it to a function: REST automation's map, which did not pass this
    application's rest.yaml."""
    request = AsyncHttpRequest().set_method("GET").set_url(path)
    for name, value in (headers or {}).items():
        request.set_header(name, value)
    for name, value in session.items():
        request.set_session_info(name, value)
    return request.to_map()


async def test_the_oauth2_mode_guards_every_call_on_both_paths(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str
) -> None:
    fake, base = engine
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    fake.jwks = {"keys": [{**public_jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}
    pem = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())  # fmt: skip
    configure({**BASE, ib.AUTH: "oauth2", ib.OAUTH2_ISSUER: ISSUER, ib.OAUTH2_AUDIENCE: AUDIENCE,
               ib.OAUTH2_JWKS_URL: f"{base}/jwks", ib.OAUTH2_CLIENT_ID: "inbox-ui"})  # fmt: skip
    now = int(datetime.now(UTC).timestamp())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "u-17", "preferred_username": "operator-17", "iat": now}
    token = jwt.encode({**claims, "exp": now + 300}, pem, algorithm="RS256", headers={"kid": "k1"})
    expired = jwt.encode({**claims, "exp": now - 300}, pem, algorithm="RS256", headers={"kid": "k1"})
    await take(question(base))
    answers = {"answers": [{"id": "a1", "value": "2"}]}
    async with aiohttp.ClientSession() as http:
        for path in ("/api/inbox/messages", f"/api/inbox/messages/{'1' * 32}", ib.EVENTS_PATH,
                     "/api/inbox/transcripts", f"/api/inbox/transcripts/{CONVERSATION_A}"):  # fmt: skip
            async with http.get(f"{host}{path}") as response:
                assert response.status == 401, path
            async with http.get(f"{host}{path}", headers={"authorization": f"Bearer {expired}"}) as response:
                assert response.status == 401, path
        for path, body in ((f"/api/inbox/messages/{'1' * 32}/answer", answers),
                           (f"/api/inbox/messages/{'1' * 32}/comments", {"text": "ok"})):  # fmt: skip
            async with http.post(f"{host}{path}", json=body, headers={"x-inbox-user": "spoof"}) as response:
                assert response.status == 401, path
        async with http.get(f"{host}/api/inbox/config") as response:
            assert response.status == 200
            assert await response.json() == {"auth": "oauth2", "title": "Inbox", "oauth2": {
                "issuer": ISSUER, "client_id": "inbox-ui", "scopes": "openid profile email", "audience": AUDIENCE}}
        bearer = {"authorization": f"Bearer {token}", "x-inbox-user": "spoof"}
        async with http.get(f"{host}/api/inbox/messages", headers=bearer) as response:
            assert response.status == 200
        async with http.post(f"{host}/api/inbox/messages/{'1' * 32}/comments", json={"text": "ok"},
                             headers=bearer) as response:  # fmt: skip
            assert (await response.json())["comment"]["author"] == "operator-17", "the token's name, never a header's"
        async with http.post(f"{host}/api/inbox/messages/{'1' * 32}/answer", json=answers, headers=bearer) as response:
            assert response.status == 200
        assert fake.replies[0]["body"]["answered_by"] == {"kind": "human", "id": "operator-17", "via": "inbox-dashboard"}
    # the relayed path: the function is called with the request as an engine built it, and decides for itself
    office = PostOffice(registry=default_registry)
    for route, path in ((ib.MESSAGES_ROUTE, "/api/inbox/messages"), (ib.TRANSCRIPTS_ROUTE, "/api/inbox/transcripts")):
        nobody = await office.request(route, _request_map(path), timeout_ms=5000)
        assert nobody.get_status() == 401, route
        forged = await office.request(route, _request_map(path, who="admin", via="oauth2"), timeout_ms=5000)
        assert forged.get_status() == 401, "a session map that the caller wrote names nobody"
        signed = await office.request(route, _request_map(path, {"authorization": f"Bearer {token}"}), timeout_ms=5000)
        assert signed.get_status() == 200, route


async def test_in_development_a_page_names_its_user_in_a_header(
    configure: Callable[[dict[str, Any]], Any], host: str
) -> None:
    configure(BASE)
    await take(question("http://127.0.0.1:9"))
    status, config = await get_json(f"{host}/api/inbox/config")
    assert (status, config) == (200, {"auth": "none", "title": "Inbox"})
    status, written = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments", {"text": "one"})
    assert (status, written["comment"]["author"]) == (201, "anonymous")
    status, written = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments", {"text": "two"},
                                      {"x-inbox-user": "  jane.doe "})  # fmt: skip
    assert (status, written["comment"]["author"]) == (201, "jane.doe")
    status, written = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments", {"text": "three"},
                                      {"x-inbox-user": "n" * 300})  # fmt: skip
    assert (status, written["comment"]["author"]) == (201, "n" * 200), "a name is cut to the length of a name"


async def test_a_field_replaces_the_identity_function(configure: Callable[[dict[str, Any]], Any], host: str) -> None:
    """Whatever is registered under inbox.identity decides, at the edge and in every function."""
    configure(BASE)
    await take(question("http://127.0.0.1:9"))
    original = default_registry.get(ib.IDENTITY_ROUTE)
    assert original is not None

    async def single_sign_on(_headers: dict[str, str], body: Any) -> Any:
        ticket = AsyncHttpRequest(body).header("x-sso-ticket")
        if ticket != "valid":
            raise AppException(403, "no session with the identity provider")
        return EventEnvelope().set_body(True).set_header("who", "employee-204")

    default_registry.register(ib.IDENTITY_ROUTE, single_sign_on, private=True)
    try:
        status, refused = await get_json(f"{host}/api/inbox/messages")
        assert (status, refused["message"]) == (403, "no session with the identity provider")
        status, written = await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments", {"text": "ok"},
                                          {"x-sso-ticket": "valid", "x-inbox-user": "spoof"})  # fmt: skip
        assert (status, written["comment"]["author"]) == (201, "employee-204")
        office = PostOffice(registry=default_registry)
        relayed = await office.request(ib.MESSAGES_ROUTE, _request_map("/api/inbox/messages"), timeout_ms=5000)
        assert relayed.get_status() == 403
    finally:
        default_registry.register(ib.IDENTITY_ROUTE, original.handler, instances=original.instances, private=True)


# --- the transcripts and the health -------------------------------------------------------------------


def _conversation(key: str, started_at: str, correlation_id: str = "contract101") -> dict[str, Any]:
    return {
        "conversation": key, "correlation_id": correlation_id, "graph_id": "contract-review", "node": "review",
        "model": "claude-haiku-4-5", "status": "done", "turns": 1, "started_at": started_at, "updated_at": started_at,
        "ended_at": started_at, "expires_at": "2027-12-22T09:00:00.000Z", "input_tokens": 120, "output_tokens": 40,
        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "system": "You review contracts.",
        "tools": [{"name": "ask_owner"}],
    }  # fmt: skip


async def test_the_transcripts_of_a_case_are_browsed(configure: Callable[[dict[str, Any]], Any], host: str) -> None:
    configure(BASE)
    store = ib.store()
    turn = {"turn": 1, "status": "done", "request": [{"role": "user", "content": "review"}], "response": []}
    store.put_conversation(_conversation(CONVERSATION_A, "2026-12-22T09:00:00.000Z"), [turn])
    store.put_conversation(_conversation(CONVERSATION_B, "2026-12-22T10:00:00.000Z", "contract102"), [turn])
    status, listed = await get_json(f"{host}/api/inbox/transcripts")
    assert status == 200
    assert [c["conversation"] for c in listed["conversations"]] == [CONVERSATION_B, CONVERSATION_A]
    assert "system" not in listed["conversations"][0], "the list carries no prompt"
    assert (listed["next"], listed["more"]) == ("2026-12-22T09:00:00.000Z", False)
    status, case = await get_json(f"{host}/api/inbox/transcripts?correlation_id=contract101")
    assert [c["conversation"] for c in case["conversations"]] == [CONVERSATION_A]
    status, older = await get_json(f"{host}/api/inbox/transcripts?before=2026-12-22T11:00:00%2B01:00&limit=1")
    assert [c["conversation"] for c in older["conversations"]] == [CONVERSATION_A]
    status, shown = await get_json(f"{host}/api/inbox/transcripts/{CONVERSATION_A}")
    assert (shown["conversation"]["system"], shown["turns"]) == ("You review contracts.", [turn])
    for path, expected in (
        (f"/api/inbox/transcripts/{'c' * 32}", (404, f"conversation {'c' * 32} is not in the audit store")),
        ("/api/inbox/transcripts/first", (400, "a conversation is 32 hexadecimal characters")),
        ("/api/inbox/transcripts?before=yesterday", (400, "before must be an ISO-8601 time")),
        ("/api/inbox/transcripts?limit=many", (400, "limit must be a whole number")),
    ):
        status, refused = await get_json(f"{host}{path}")
        answered = (status, refused["message"])
        assert answered == expected, path


async def test_a_store_that_cannot_be_read_is_a_503_by_type(
    configure: Callable[[dict[str, Any]], Any], host: str, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure(BASE)
    await take(question("http://127.0.0.1:9"))

    async def down(*_arguments: Any) -> Any:
        raise ConnectionError("row " + TOKEN)

    for name in ("page", "since", "detail", "get", "comment", "conversations", "conversation"):
        set_attribute(monkeypatch, ib.store(), name, down)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        for path in ("/api/inbox/messages", "/api/inbox/messages?since=0", f"/api/inbox/messages/{'1' * 32}"):
            status, refused = await get_json(f"{host}{path}")
            assert (status, refused["message"]) == (503, "the inbox is not available"), path
        for path in ("/api/inbox/transcripts", f"/api/inbox/transcripts/{CONVERSATION_A}"):
            status, refused = await get_json(f"{host}{path}")
            assert (status, refused["message"]) == (503, "the transcript audit store is not available"), path
        for path, body in ((f"/api/inbox/messages/{'1' * 32}/answer", {"answers": [{"id": "a1", "value": "2"}]}),
                           (f"/api/inbox/messages/{'1' * 32}/comments", {"text": "ok"})):  # fmt: skip
            status, refused = await post_json(f"{host}{path}", body)
            assert (status, refused["message"]) == (503, "the inbox is not available"), path
    assert "ConnectionError" in caplog.text
    assert TOKEN not in caplog.text


async def test_the_health_function_reports_the_inbox(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(BASE)
    await seven_messages("http://127.0.0.1:9")
    assert await ib.inbox_health({}, None) == "inbox.intake is running fine"
    info = await ib.inbox_health({"type": "info"}, None)
    assert info == {
        "service": "inbox.intake", "href": "http://127.0.0.1", "store": "memory",
        "rows": {"answered": 1, "open": 2, "answer": 1, "notification": 2}, "feed": 0, "connected": 0, "auth": "none",
    }  # fmt: skip
    set_attribute(monkeypatch, ib._feed, "cursor", 2**63 - 1)
    assert (await ib.inbox_health({"type": "info"}, None))["feed"] == "9223372036854775807"


async def test_the_health_function_fails_when_the_store_cannot_be_read(
    configure: Callable[[dict[str, Any]], Any], host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(BASE)

    async def down(*_arguments: Any) -> Any:
        raise ConnectionError("row " + TOKEN)

    for name in ("latest", "counts"):
        set_attribute(monkeypatch, ib.store(), name, down)
    with pytest.raises(AppException) as refused:
        await ib.inbox_health({"type": "health"}, None)
    assert _refused(refused.value) == (503, "the inbox cannot be read - ConnectionError")
    info = await ib.inbox_health({"type": "info"}, None)
    assert info["rows"] == {"error": "ConnectionError"}


async def test_the_log_holds_no_token_no_link_and_no_name(
    configure: Callable[[dict[str, Any]], Any], engine: tuple[FakeEngine, str], host: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure(BASE)
    _fake, base = engine
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await take(question(base, graph_id="contract\nreview"))
        forged = {**question(base), "spec": "ask-person/2\nINFO forged line"}
        with pytest.raises(AppException):
            await take(forged)
        untimed = {**question(base, "4" * 32), "time": "soon"}
        with pytest.raises(AppException):
            await take(untimed)
        await take({**question(base), "type": "reminder"})
        await take(comment(text="the agent's private note", graph_id="contract\nreview"), "notify-person")
        with pytest.raises(AppException):
            await take(comment(message_id="8" * 32, refer_to=" "), "notify-person")
        await post_json(f"{host}/api/inbox/messages/{'1' * 32}/comments", {"text": "a private note"},
                        {"x-inbox-user": "jane.doe"})  # fmt: skip
        await post_json(f"{host}/api/inbox/messages/{'1' * 32}/answer", {"answers": [{"id": "a1", "value": "2"}]},
                        {"x-inbox-user": "jane.doe"})  # fmt: skip
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert lines == [
        f"Intake took question {'1' * 32} of graph \"contract\\nreview\"",
        'Intake refused a message - "ask-person/2\\nINFO forged line is not a version this consumer reads"',
        'Intake refused a question - "time must be an ISO-8601 time"',
        "Intake ignored a message of a type that this version does not read",
        f"Intake took comment {'7' * 32} of graph \"contract\\nreview\"",
        'Intake refused a comment - "refer_to must be a text that is not blank"',
        f"Question {'1' * 32} gained a comment",
        f"Question {'1' * 32} answer sent - the resume link answered 200, the question is pending",
    ]
    text = "\n".join(lines)
    for hidden in (TOKEN, base, "jane.doe", "a private note", "the agent's private note", "autopilot", "Clause 14"):
        assert hidden not in text, hidden
    assert all("\n" not in line for line in lines), "a text that a message supplied stays in its line"


# --- the PostgreSQL store on a recording fake of the pool ---------------------------------------------


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, pool: _FakePool) -> None:
        self._pool = pool

    async def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> _FakeCursor:
        self._pool.log.append((sql, params or ()))
        if sql in (ib.SQL_LOCK, ib.SQL_SNAPSHOT, "SELECT 1"):
            return _FakeCursor([])
        return _FakeCursor(self._pool.queue.pop(0) if self._pool.queue else [])


class _FakePool:
    """A pool that records every statement of every connection, and answers the statements that read or return
    rows from a queue, in order."""

    def __init__(self) -> None:
        self.log: list[tuple[str, tuple[Any, ...]]] = []
        self.queue: list[list[tuple[Any, ...]]] = []
        self.connections = 0
        self.opened: bool | None = None
        self.closed = False

    async def open(self, wait: bool) -> None:
        self.opened = wait

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[_FakeConnection]:
        self.connections += 1
        yield _FakeConnection(self)

    def statements(self) -> list[str]:
        return [sql for sql, _params in self.log]


_SENT = datetime(2026, 12, 22, 7, 30, 20, 1000, tzinfo=UTC)


def _record(**overrides: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": "1" * 32, "seq": 12, "type": "question", "question_id": "1" * 32, "graph_id": "contract-review",
        "correlation_id": "contract101", "node": "ask", "turn": 2, "topic": "ask-person",
        "summary": "Clause 14 differs from the template",
        "message": {"type": "question", "resume": {"method": "POST", "url": "http://e/api/graph/g", "headers": {}}},
        "sent_at": _SENT, "received_at": _SENT + timedelta(seconds=1), "state": "open", "screening": "both",
        "expires_at": _SENT + timedelta(days=2), "updated_at": _SENT + timedelta(seconds=1), "assigned_to": None,
        "pending_by": None, "pending_at": None, "answered_by": None, "answered_at": None,
    }  # fmt: skip
    values.update(overrides)
    return tuple(values[name] for name in ib.COLUMNS.split(", "))


def _comment_record(seq: int = 13) -> tuple[Any, ...]:
    return (5, seq, "1" * 32, "jane.doe", "Sam?", "sam.lee", _SENT + timedelta(minutes=1), "7" * 32, "human",
            "inbox-dashboard", _SENT + timedelta(minutes=2))  # fmt: skip


async def test_the_postgres_store_opens_without_waiting_and_checks_a_connection_and_the_schema() -> None:
    pool = _FakePool()
    store = ib.PostgresInboxStore(pool, 2.5)
    pool.queue = [[(ib.SCHEMA_VERSION,)]]
    await store.open()
    assert pool.opened is False, "a pool whose wait gives up closes itself for good"
    assert pool.statements() == ["SELECT 1", ib.SQL_SCHEMA]
    await store.close()
    assert pool.closed is True
    assert store.name == "postgres"
    # a later version of the schema is one the statements run on; an earlier one stops the boot by name
    pool.queue = [[(ib.SCHEMA_VERSION + 1,)]]
    await store.open()
    for applied in ([(1,)], [(0,)], []):
        pool.queue = [applied]
        with pytest.raises(ib.InboxError) as refused:
            await store.open()
        version = applied[0][0] if applied else 0
        assert str(refused.value) == (
            f"the inbox's schema is version {version} and this dashboard needs version 2 - "
            "apply schema/postgres.sql, which is safe to repeat")  # fmt: skip


async def test_every_write_is_one_transaction_that_begins_with_the_lock() -> None:
    pool = _FakePool()
    store = ib.PostgresInboxStore(pool)
    now = "2026-12-22T07:31:00.000Z"
    fields = ib.row_fields(_message("a question"), "ask-person", now)
    # a question: its answer and the comment that asks for a follow-up are looked for, then it is written
    pool.queue = [[], [], [_record()]]
    changed = await store.intake(fields, now)
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_ANSWER_OF, ib.SQL_REFERRED, ib.SQL_INSERT]
    assert pool.log[0][1] == (ib.WRITE_LOCK,)
    assert pool.log[3][1] == ib.insert_parameters({**fields, "assigned_to": None})
    assert pool.log[3][1][9] == json.dumps(fields["message"], separators=(",", ":"), ensure_ascii=False)
    assert len(pool.log[3][1]) == ib.SQL_INSERT.count("%s"), "a value for every placeholder"
    assert (changed[0].id, changed[0].seq, changed[0].state) == ("1" * 32, 12, "open")
    assert changed[0].sent_at == "2026-12-22T07:30:20.001Z", "a stamp from the driver's datetime"
    assert pool.connections == 1, "one connection, so one transaction"
    # a question whose answer is there already is written answered, without its link
    pool.log.clear()
    by = {"kind": "human", "id": "jane.doe", "via": "inbox-dashboard"}
    pool.queue = [[(by, _SENT + timedelta(minutes=30))], [("sam.lee",)], [_record(state="answered")]]
    await store.intake(fields, now)
    written = pool.log[3][1]
    assert written[12] == "answered"
    assert "resume" not in json.loads(written[9])
    assert (json.loads(written[16]), written[17]) == (by, "2026-12-22T08:00:20.001Z")
    assert written[18] == "sam.lee", "whoever the comment that came before it asks to follow up"
    # a redelivery: the insert returns nothing, and nothing else runs
    pool.log.clear()
    pool.queue = [[], [], []]
    assert await store.intake(fields, now) == []
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_ANSWER_OF, ib.SQL_REFERRED, ib.SQL_INSERT]
    # an answer: written, then its question is marked by the earliest answer that names it
    pool.log.clear()
    answered = ib.row_fields(_message("an answer"), "notify-person", now)
    answer_row = _record(id="2" * 32, type="answer", state=None, summary=None, screening=None, expires_at=None,
                         question_id=answered["question_id"], message=_message("an answer"), seq=13)  # fmt: skip
    pool.queue = [[answer_row], [(by, _SENT + timedelta(minutes=30))], [_record(state="answered", seq=14)]]
    changed = await store.intake(answered, now)
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_INSERT, ib.SQL_ANSWER_OF, ib.SQL_MARK_ANSWERED]
    who = json.dumps(by, separators=(",", ":"))
    assert pool.log[3][1] == (who, "2026-12-22T08:00:20.001Z", now, answered["question_id"],
                              "2026-12-22T08:00:20.001Z", who)  # fmt: skip
    assert [(row.type, row.seq) for row in changed] == [("answer", 13), ("question", 14)]
    # pending, reopen, the sweep and a comment
    for call, statements, parameters in (
        (lambda: store.pending("1" * 32, "jane.doe", now), [ib.SQL_LOCK, ib.SQL_PENDING],
         ("jane.doe", now, now, "1" * 32, now)),
        (lambda: store.reopen("1" * 32, now), [ib.SQL_LOCK, ib.SQL_REOPEN], (now, "1" * 32)),
    ):
        pool.log.clear()
        pool.queue = [[_record()]]
        assert (await call()).id == "1" * 32
        assert pool.statements() == statements
        assert pool.log[1][1] == parameters
        pool.queue = [[]]
        assert await call() is None, "the guard of the statement kept the row"
    pool.log.clear()
    pool.queue = [[_record(seq=20)], [_record(seq=21, state="expired")]]
    swept = await store.sweep(now, "2026-12-22T07:26:00.000Z")
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_SWEEP_PENDING, ib.SQL_SWEEP_EXPIRED]
    assert (pool.log[1][1], pool.log[2][1]) == ((now, "2026-12-22T07:26:00.000Z"), (now, now))
    assert [row.seq for row in swept] == [20, 21]
    # a comment: its question and the comment itself are looked for, it is written, and the question is assigned
    # to whoever the latest comment that asks for a follow-up names
    said = ib.comment_fields(comment(text="Sam?", refer_to="sam.lee"), now)
    pool.log.clear()
    pool.queue = [[_record()], [], [_comment_record()], [("sam.lee",)], [_record(assigned_to="sam.lee", seq=14)]]
    taken = await store.comment(said, now)
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_QUESTION, ib.SQL_COMMENT_HELD, ib.SQL_COMMENT, ib.SQL_REFERRED,
                                 ib.SQL_ASSIGN]  # fmt: skip
    assert pool.log[2][1] == ("7" * 32,)
    assert pool.log[3][1] == ("1" * 32, "autopilot", "Sam?", "sam.lee", "2026-12-22T07:41:00.000Z", "7" * 32, "ai",
                              "simple-inbox", now)  # fmt: skip
    assert len(pool.log[3][1]) == ib.SQL_COMMENT.count("%s"), "a value for every placeholder"
    assert pool.log[5][1] == ("sam.lee", now, "1" * 32)
    assert (taken.comment.public()["created_at"], taken.question.assigned_to) == ("2026-12-22T07:31:20.001Z", "sam.lee")
    assert (taken.comment.message_id, taken.comment.kind, taken.comment.via) == ("7" * 32, "human", "inbox-dashboard")
    assert taken.comment.received_at == "2026-12-22T07:32:20.001Z"
    assert [type(change).__name__ for change in taken.changes] == ["Comment", "Row"]
    # the latest such comment names whom the question is assigned to already: the row stays
    pool.log.clear()
    pool.queue = [[_record(assigned_to="sam.lee")], [], [_comment_record()], [("sam.lee",)]]
    taken = await store.comment(said, now)
    assert pool.statements()[-1] == ib.SQL_REFERRED
    assert [type(change).__name__ for change in taken.changes] == ["Comment"]
    # no comment asks for a follow-up: the row stays
    pool.log.clear()
    pool.queue = [[_record()], [], [_comment_record()], []]
    taken = await store.comment(said, now)
    assert (pool.statements()[-1], taken.question.assigned_to) == (ib.SQL_REFERRED, None)
    # a comment that the inbox holds: nothing is written
    pool.log.clear()
    pool.queue = [[_record()], [_comment_record()]]
    taken = await store.comment(said, now)
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_QUESTION, ib.SQL_COMMENT_HELD]
    assert (taken.comment.id, taken.question.id, taken.changes) == (5, "1" * 32, [])
    # a comment whose question has not arrived is kept, and nobody is looked for
    pool.log.clear()
    pool.queue = [[], [], [_comment_record()]]
    taken = await store.comment(said, now)
    assert pool.statements() == [ib.SQL_LOCK, ib.SQL_QUESTION, ib.SQL_COMMENT_HELD, ib.SQL_COMMENT]
    assert (taken.question, len(taken.changes)) == (None, 1)


async def test_the_postgres_store_reads_without_the_lock_and_the_changes_on_one_snapshot() -> None:
    pool = _FakePool()
    store = ib.PostgresInboxStore(pool)
    pool.queue = [[_record()]]
    assert (await store.get("1" * 32)).public()["message"] == {"type": "question"}
    by = {"kind": "human", "id": "jane.doe", "via": "inbox-dashboard"}
    pool.queue = [
        [_record(state="answered", answered_by=json.dumps(by))],
        [_record(id="2" * 32, type="answer", state=None)], [_comment_record()], [_record(id="3" * 32, type="notification")],
    ]  # fmt: skip
    detail = await store.detail("1" * 32)
    assert (detail.answer.id, [c.id for c in detail.comments], [n.id for n in detail.notifications]) == (
        "2" * 32, [5], ["3" * 32])  # fmt: skip
    assert detail.message.answered_by == by, "a jsonb value that came as text is read"
    pool.queue = [[_record(type="notification")]]
    assert (await store.detail("1" * 32)).answer is None
    pool.queue = [[]]
    assert await store.detail("9" * 32) is None
    query = ib.messages_query({"state": "open", "type": "question", "assigned_to": "sam.lee", "q": "50%_",
                               "before": f"2026-12-22T07:30:20.001Z,{'1' * 32}", "limit": "25"})  # fmt: skip
    pool.log.clear()
    pool.queue = [[_record()]]
    assert [row.id for row in await store.page(query)] == ["1" * 32]
    stamp = "2026-12-22T07:30:20.001Z"
    assert pool.log == [(ib.SQL_PAGE, (
        "open", "open", "question", "question", "sam.lee", "sam.lee", "%50\\%\\_%", "%50\\%\\_%", "%50\\%\\_%",
        "%50\\%\\_%", "%50\\%\\_%", stamp, stamp, "1" * 32, stamp, "1" * 32, 25))]  # fmt: skip
    assert ib.page_parameters(ib.Query()) == (None,) * 16 + (100,)
    # the rows and the comments after a cursor are read as of one instant: one transaction that begins with the
    # snapshot
    pool.log.clear()
    pool.connections = 0
    pool.queue = [[_record(seq=3)], [_comment_record(4)]]
    rows, comments = await store.since(2, 50)
    assert pool.log == [(ib.SQL_SNAPSHOT, ()), (ib.SQL_SINCE, (2, 50)), (ib.SQL_COMMENTS_SINCE, (2, 50))]
    assert pool.connections == 1, "one connection, so one transaction"
    assert ([row.seq for row in rows], [comment.seq for comment in comments]) == ([3], [4])
    pool.queue = [[(41,)]]
    assert await store.latest() == 41
    pool.queue = [[("open", 2), ("answer", 1)]]
    assert await store.counts() == {"open": 2, "answer": 1}
    assert ib.SQL_LOCK not in pool.statements()


async def test_the_postgres_store_reads_the_transcripts() -> None:
    pool = _FakePool()
    store = ib.PostgresInboxStore(pool)
    started = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    light = (CONVERSATION_A, "contract101", "contract-review", "review", "claude-haiku-4-5", "done", 2, started,
             started, started, started + timedelta(days=365), 120, 40, 0, 0)  # fmt: skip
    pool.queue = [[light]]
    listed = await store.conversations("2026-12-23T00:00:00.000Z", 10, "contract101", None)
    assert pool.log[0] == (ib.SQL_CONVERSATIONS, ("2026-12-23T00:00:00.000Z", "2026-12-23T00:00:00.000Z",
                                                  "contract101", "contract101", None, None, 10))  # fmt: skip
    assert (listed[0]["started_at"], listed[0]["turns"]) == ("2026-12-22T09:00:00.000Z", 2)
    turn = (1, "trace-1", "POST /api/graph/contract-review", "contract101", started, started, "end_turn", "done",
            "req-1", 60, 20, 0, 0, [{"role": "user", "content": "review"}], [{"type": "text", "text": "ok"}], None)  # fmt: skip
    pool.queue = [[light + ("You review contracts.", [{"name": "ask_owner"}])], [turn]]
    shown = await store.conversation(CONVERSATION_A)
    assert (shown["conversation"]["system"], shown["conversation"]["tools"]) == ("You review contracts.",
                                                                                 [{"name": "ask_owner"}])  # fmt: skip
    assert (shown["turns"][0]["turn"], shown["turns"][0]["calls"]) == (1, None)
    pool.queue = [[]]
    assert await store.conversation(CONVERSATION_B) is None


def test_a_failure_is_logged_by_its_type_and_the_database_state() -> None:
    class Refused(Exception):
        sqlstate = "42P01"

    assert ib.failure(Refused("relation inbox does not exist")) == "Refused sqlstate=42P01"
    assert ib.failure(ConnectionError("host unreachable")) == "ConnectionError"


# --- the boot -----------------------------------------------------------------------------------------


async def test_the_boot_opens_the_store_and_starts_the_feed_and_the_sweep(
    configure: Callable[[dict[str, Any]], Any], caplog: pytest.LogCaptureFixture
) -> None:
    configure(BASE)
    try:
        with caplog.at_level(logging.INFO, logger=LOGGER):
            await ib.boot()
        assert ib.store().name == "memory"
        assert ib._feed.running
        assert ib._sweeper is not None
        assert "The inbox is in memory" in caplog.text
        assert "yaml.kafka.flow.adapter names no adapter file - nothing reaches inbox.intake" in caplog.text
        assert "and a comment that is written here is not published" in caplog.text
        assert "inbox-dashboard ready - store memory (feed from 0), stream /api/inbox/events" in caplog.text
        assert "auth none, comments kept here" in caplog.text
    finally:
        await ib.close_streams()
        await ib.shutdown()
    assert not ib._feed.running
    assert ib._sweeper is None


async def test_the_boot_fails_by_name_when_the_store_cannot_open(
    configure: Callable[[dict[str, Any]], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Down:
        name = "postgres"

        async def open(self) -> None:
            raise ConnectionError("no route to " + TOKEN)

        async def close(self) -> None:
            return None

    configure({**BASE, ib.STORE: "postgres"})
    set_attribute(monkeypatch, ib, "postgres_store", lambda _settings: Down())
    try:
        with pytest.raises(ib.InboxError) as refused:
            await ib.boot()
        assert str(refused.value) == "the postgres store could not open - ConnectionError"
    finally:
        await ib.shutdown()


def test_the_kafka_extension_is_adopted_when_an_adapter_file_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without the key nothing is imported; with it the extension is imported from next to the application file,
    or from its own folder beside this one."""
    config = AppConfig(argv=[], app_dir=str(tmp_path))
    imported: list[str] = []
    set_attribute(monkeypatch, ib.importlib, "import_module", imported.append)
    assert ib.adopt_kafka(config) is False
    assert imported == []
    config.set(ib.ADAPTER, "classpath:/kafka-flow-adapter.yaml")
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert ib.adopt_kafka(config) is True
    assert imported == ["minimalist_kafka"]
    sibling = str(_FOLDER.parent / "minimalist-kafka")
    assert sys.path[0] == sibling or importlib.util.find_spec("minimalist_kafka") is not None


def test_the_store_opens_before_the_kafka_extension_starts_its_consumers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform runs its start-up hooks in the order they were registered, and the Kafka extension registers
    its own when it is imported. A consumer that started first could hand a record to the intake before the store
    of the configuration was open."""
    hooks: list[Any] = []

    class Recorder:
        on_startup = staticmethod(hooks.append)
        on_shutdown = staticmethod(lambda _hook: None)
        on_cleanup = staticmethod(lambda _hook: None)

    async def kafka_boot() -> None:
        """Stands for the hook that the extension's import registers."""

    def adopt(_config: Any) -> bool:
        hooks.append(kafka_boot)
        return True

    set_attribute(monkeypatch, ib, "platform", Recorder)
    set_attribute(monkeypatch, ib, "adopt_kafka", adopt)
    ib._attach()
    assert hooks == [ib.boot, kafka_boot]


# --- a live PostgreSQL --------------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("INBOX_TEST_URL"),
    reason="a live PostgreSQL: set INBOX_TEST_URL, e.g. postgres://mercury:${POSTGRES_PASSWORD}@127.0.0.1:5432/mercury?sslmode=disable",
)
async def test_the_states_and_the_pages_hold_on_a_live_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reference store against the same cases as the memory store: every state case, step by step, and the
    page case - the statements, the lock, the snapshot and the schema as a database runs them."""
    from psycopg_pool import AsyncConnectionPool

    pool = AsyncConnectionPool(os.environ["INBOX_TEST_URL"], min_size=1, max_size=8, open=False)
    store = ib.PostgresInboxStore(pool, 10.0)
    # the schema first: the store does not open on a database that holds an earlier version, or none
    await pool.open()
    async with pool.connection() as connection:
        await connection.execute(_SCHEMA.read_bytes())
        await connection.execute(_TRANSCRIPT_SCHEMA.read_bytes())
    await store.open()

    async def empty() -> None:
        async with pool.connection() as connection:
            await connection.execute("TRUNCATE inbox, inbox_comment RESTART IDENTITY")
            await connection.execute("ALTER SEQUENCE inbox_seq RESTART")

    try:
        async with pool.connection() as connection:
            # applied again, the schema changes nothing
            await connection.execute(_SCHEMA.read_bytes())
            cursor = await connection.execute("SELECT version FROM inbox_schema ORDER BY version")
            assert [version for (version,) in await cursor.fetchall()] == [1, 2]
        for case in VECTORS["state_cases"]:
            await empty()
            for step in case["steps"]:
                assert _told(await _step(store, step)) == step["changes"], (case["name"], step)
            rows, comments = await store.since(0, 1000)
            assert [_standing(row) for row in sorted(rows, key=lambda row: row.id)] == case["rows"], case["name"]
            assert [comment.public() for comment in comments] == case["comments"], case["name"]
            assert await store.latest() == max([0, *(row.seq for row in rows), *(c.seq for c in comments)])
            for message_id, shown in case.get("detail", {}).items():
                assert await _detail(store, message_id) == shown, case["name"]
        for case in VECTORS["page_cases"]:
            await empty()
            async with pool.connection() as connection:
                for held in case["rows"]:
                    row = _page_row(held)
                    fields = {name: getattr(row, name) for name in (
                        "id", "type", "question_id", "graph_id", "correlation_id", "node", "turn", "topic", "summary",
                        "message", "sent_at", "received_at", "state", "screening", "expires_at", "updated_at",
                        "assigned_to")}  # fmt: skip
                    await connection.execute(ib.SQL_INSERT, ib.insert_parameters(fields))
            for query in case["queries"]:
                asked = ib.messages_query(query["query"])
                page = ib.page_of(await store.page(asked), asked.limit)
                shown = {"ids": [row["id"] for row in page["messages"]], "next": page["next"], "more": page["more"]}
                assert shown == {key: query[key] for key in ("ids", "next", "more")}, query["query"]
            assert await store.counts() == {"open": 2, "answer": 1, "notification": 1, "answered": 1, "expired": 1,
                                            "pending": 1}  # fmt: skip
        # several instances write at once: an answer and its question that arrive together leave the question
        # answered, whichever commits first - without the lock neither transaction sees the other's row
        await empty()
        now = "2026-12-22T07:31:00.000Z"
        writes = []
        for pair in range(1, 25):
            asked = {**_message("a question"), "id": f"{pair:032x}"}
            told = {**_message("an answer"), "id": f"{pair + 1000:032x}", "question_id": asked["id"]}
            writes.append(store.intake(ib.row_fields(told, "notify-person", now), now))
            writes.append(store.intake(ib.row_fields(asked, "ask-person", now), now))
        await asyncio.gather(*writes)
        rows, _comments = await store.since(0, 1000)
        questions = [row for row in rows if row.type == "question"]
        assert len(questions) == 24
        left = [row.id for row in questions if row.state != "answered" or "resume" in row.message]
        assert left == [], "every question is answered and holds no link"
        assert sorted(row.seq for row in rows) == [row.seq for row in rows], "the oldest change first"
        assert await store.conversations(None, 1, "no-such-case", None) == []
        # a comment that two instances write at once - the one that published it and the one that read it back
        # from the topic - is kept once; and a comment and its question that arrive together leave the question
        # assigned, whichever commits first
        await empty()
        writes = []
        for pair in range(1, 25):
            asked = {**_message("a question"), "id": f"{pair:032x}"}
            said = ib.comment_fields(comment(asked["id"], f"{pair + 2000:032x}"), now)
            writes.append(store.comment(said, now))
            writes.append(store.intake(ib.row_fields(asked, "ask-person", now), now))
            writes.append(store.comment(said, now))
        await asyncio.gather(*writes)
        rows, comments = await store.since(0, 1000)
        assert len(comments) == 24, "each comment once"
        assert sorted(held.message_id for held in comments) == [f"{pair + 2000:032x}" for pair in range(1, 25)]
        assert [row.id for row in rows if row.assigned_to != "human"] == [], "every question is assigned"
        # the rows and the comments after a cursor are read on one snapshot. Between the two statements another
        # instance writes a notification and then a comment: read each on its own, the comment would be told
        # without the row before it, and a reader that continues from the comment's sequence would never be told
        # the row
        await empty()
        first, second = f"{1:032x}", f"{2:032x}"
        await store.intake(ib.row_fields({**_message("a question"), "id": first}, "ask-person", now), now)
        cursor = await store.latest()
        records = ib._records

        async def interleaved(connection: Any, sql: str, params: tuple[Any, ...]) -> Any:
            if sql == ib.SQL_COMMENTS_SINCE:
                set_attribute(monkeypatch, ib, "_records", records)
                told = {**_message("a notification that follows a question"), "id": second, "question_id": first}
                await store.intake(ib.row_fields(told, "notify-person", now), now)
                noted = comment(first, text="Noted.", refer_to=None)
                await store.comment(ib.comment_fields(noted, now), now)
            return await records(connection, sql, params)

        set_attribute(monkeypatch, ib, "_records", interleaved)
        seen_rows, seen_comments = await store.since(cursor, 1000)
        seen = ([row.seq for row in seen_rows], [comment.seq for comment in seen_comments])
        assert seen == ([], []), "neither change is on the snapshot that the read began with"
        later_rows, later_comments = await store.since(cursor, 1000)
        later = ([row.seq for row in later_rows], [comment.seq for comment in later_comments])
        assert later == ([2], [3]), "the next read tells both, in order"
    finally:
        await empty()
        await store.close()
