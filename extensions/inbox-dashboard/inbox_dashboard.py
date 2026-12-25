"""
The Inbox dashboard - a gateway of the ask-a-person protocol (ADR-0043 in mercury-composable,
``draft-design-specs/ask-a-person-protocol.md``, sections 10 and 12) and the backend of the Inbox
dashboard UI (RFC-0024). It keeps the record of every question, answer and notification that an
engine publishes, sends a signed-in person's answer to a question's resume link, and keeps the
comments on a question: the ones people write here, which it publishes, and the ones of every
other gateway.

- **Intake.** The Kafka flow adapter of ``extensions/minimalist-kafka`` binds the question topic
  and the notify topic to ``inbox.intake``, under this application's consumer group. The function
  checks a message by the protocol's rule for a consumer - accept it, ignore a type it does not
  know, refuse another version - writes it to the inbox and wakes the feed. Messages have no order
  and may repeat, so a message whose id is known changes nothing and an answer may arrive before
  its question.
- **Comments.** A comment is the protocol's fourth message type, which a gateway publishes to the
  notify topic. One that a person writes here is published to ``inbox.comment.topic`` first and
  kept then, under its message id; one that another gateway published arrives at the intake and
  is kept the same way, so a comment that comes back from the topic changes nothing. A comment
  that names whom it asks to follow up assigns its question: the latest such comment decides,
  by the comment's time, whichever arrives first.
- **States.** A question is ``open`` until a person submits an answer here (``pending``) or its
  answer message arrives (``answered``), whichever gateway collected the answer; it is ``expired``
  once ``expires_at`` has passed while it was open. A reply that the engine does not accept
  returns the question to ``open``.
- **The token.** A question's ``resume`` object - the request that answers it, with the token -
  stays in the row while the question is open or pending, because the dashboard needs it to
  answer. It leaves the row when the wait is over, and no call of the API returns it.
- **The API** is ``resources/rest.yaml`` under ``/api/inbox/``: the configuration a page needs to
  sign in, a page of messages with filters and a text search, one message with its answer, its
  comments and its notifications, the stream of changes as Server-Sent Events, the answer, a
  comment with an optional request to another person to follow up, and the transcripts of a case.
- **Who is at the page** is resolved by one function, ``inbox.identity``, on both paths: as the
  authentication function of the ``rest.yaml`` entries, and by every function of the API itself,
  since an engine that relays a call for the UI does not pass this file's ``rest.yaml``. A field
  installation replaces the function to integrate its own identity provider. The sample is
  ``inbox.auth``: ``none`` in development, ``oauth2`` for an access token validated against the
  issuer's published keys.
- **The store** is PostgreSQL (``inbox.store: postgres``, ``schema/postgres.sql``, the ``postgres``
  extra), in the database of the transcript audit tables, or memory for development and the tests.

Run:  mercury-serve extensions/inbox-dashboard/inbox_dashboard.py -Dinbox.store=postgres

The pure half - what the intake writes for a message, how a question's state moves, the request an
answer sends, the comment a person's text is published as, what the list is asked for and the page
it returns - is held by
``tests/vectors/inbox-dashboard-vectors.json``, the file that the Node.js twin holds too.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import re
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import aiohttp

try:
    import jwt
except ImportError:  # the oauth2 mode needs PyJWT - pip install 'mercury-composable[ask]'
    jwt = None

from mercury_composable import (
    AppConfig,
    AppException,
    AsyncHttpRequest,
    Body,
    EventEnvelope,
    EventStreamWriter,
    PostOffice,
    app_config,
    default_registry,
    get_logger,
    mask_url,
    platform,
    preload,
)
from mercury_composable.config import (
    MAX_TIMER_MS,
    MAX_WHOLE,
    duration_ms,
    switch_value,
    whole_number,
)
from mercury_composable.event_stream import keep_alive_ms

log = get_logger(__name__)

# --- the contract -----------------------------------------------------------------------------

SPEC = "ask-person/1"
QUESTION = "question"
ANSWER = "answer"
NOTIFICATION = "notification"
# the fourth type: a gateway's, kept with its question and not as a row of the inbox
COMMENT = "comment"
TYPES = (QUESTION, ANSWER, NOTIFICATION)
OPEN = "open"
PENDING = "pending"
ANSWERED = "answered"
EXPIRED = "expired"
STATES = (OPEN, PENDING, ANSWERED, EXPIRED)
# what this gateway states as answered_by.via, and the kind of everyone who answers through it
VIA = "inbox-dashboard"
HUMAN = "human"
# what a comment says of its writer when its ``by`` leaves a part out
UNKNOWN = "unknown"
# the version of schema/postgres.sql that the statements below are written for
SCHEMA_VERSION = 2

INTAKE_ROUTE = "inbox.intake"
HEALTH_ROUTE = "inbox.health"
IDENTITY_ROUTE = "inbox.identity"
CONFIG_ROUTE = "inbox.config"
MESSAGES_ROUTE = "inbox.messages"
MESSAGE_ROUTE = "inbox.message"
EVENTS_ROUTE = "inbox.events"
ANSWER_ROUTE = "inbox.answer"
COMMENT_ROUTE = "inbox.comment"
TRANSCRIPTS_ROUTE = "inbox.transcripts"
TRANSCRIPT_ROUTE = "inbox.transcript"
EVENTS_PATH = "/api/inbox/events"
# the pack's Kafka extension publishes a comment, and answers when the broker has taken the record
PUBLISH_ROUTE = "simple.kafka.notification"
PUBLISH_TIMEOUT_MS = 10_000

# what the identity function answers with, and the header a page names its user by in development
SESSION_WHO = "who"
SESSION_VIA = "via"
USER_HEADER = "x-inbox-user"
ANONYMOUS = "anonymous"
INSTANCES = 10
# a device's stream is quiet for as long as nothing changes: its idle allowance (the head's x-ttl)
# is a day, after which the device reconnects from its cursor
STREAM_IDLE_SECONDS = 86_400
READY_EVENT = "ready"
AUTH_MODES = ("none", "oauth2")
JWT_ALGORITHMS = ("RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512")
LIST_LIMIT = 100
LIST_LIMIT_MAX = 1000
TRANSCRIPTS_LIMIT = 50
TRANSCRIPTS_LIMIT_MAX = 200
# what one question shows of its comments and of the notifications that follow it
DETAIL_LIMIT = 1000
# a message's id, a question's id and a conversation: 32 hexadecimal characters
MESSAGE_ID = re.compile(r"^[0-9a-f]{32}$")
# a cursor of the change sequence is ASCII digits from start to end, no more of them than the
# largest number the record's BIGINT columns hold has, and no larger than it
RECORD_NUMBER = re.compile(r"^\d{1,19}$", re.ASCII)
RECORD_MAX = 2**63 - 1
# the largest turn the inbox holds: its turn column is a 32-bit INTEGER (schema/postgres.sql)
MAX_TURN = 2147483647
MAX_PORT = 65535
# the methods of a resume link that carry a body
RESUME_METHODS = ("POST", "PUT", "PATCH")
# the longest comment, name and search text, in characters
COMMENT_MAX = 10_000
NAME_MAX = 200
# every write of the inbox takes this advisory lock for its transaction, so the change sequence
# is in the order of the commits: "inbox" in ASCII, the same number in both packs
WRITE_LOCK = 0x696E626F78
_APPLICATION_JSON = "application/json"

# configuration keys: each holds a value, and none lies under another that holds one
STORE = "inbox.store"
POSTGRES_PREFIX = "inbox.postgres."
POLL = "inbox.poll"
SWEEP = "inbox.sweep"
PENDING_TIMEOUT = "inbox.pending.timeout"
AUTH = "inbox.auth"
OAUTH2_ISSUER = "inbox.oauth2.issuer"
OAUTH2_AUDIENCE = "inbox.oauth2.audience"
OAUTH2_JWKS_URL = "inbox.oauth2.jwks-url"
OAUTH2_CLIENT_ID = "inbox.oauth2.client-id"
OAUTH2_SCOPES = "inbox.oauth2.scopes"
REPLY_TIMEOUT = "inbox.reply.timeout"
COMMENT_TOPIC = "inbox.comment.topic"
DEFAULT_COMMENT_TOPIC = "notify-person"
TITLE = "inbox.title"
ADAPTER = "yaml.kafka.flow.adapter"
KEEP_ALIVE = "event.stream.keep.alive"

MISSING_POSTGRES = (
    "inbox.store is postgres but psycopg is not installed - "
    "pip install 'mercury-composable[postgres]'"
)
# what a caller is told when the store cannot be read or written: a 503 by type, never the
# store's own message
_INBOX_UNAVAILABLE = "the inbox is not available"
_NOT_PUBLISHED = "the comment could not be published"
_TRANSCRIPTS_UNAVAILABLE = "the transcript audit store is not available"
_KEEP_ALIVE_RULE = (
    f"{KEEP_ALIVE} must be a duration such as 30s, 2m or 500ms (seconds, ms, s, m, h, d), "
    "or 0 for none"
)
# the white space taken off the ends of a text: the 24 characters that Python's str.strip() and
# JavaScript's trim() both take for white space, so neither pack accepts what the other refuses
_SPACES = (
    "\t\n\x0b\x0c\r \xa0\u1680"
    + "".join(map(chr, range(0x2000, 0x200B)))
    + "\u2028\u2029\u202f\u205f\u3000"
)
# a time as both packs read one: a date, an upper-case T, a time to the minute or to the second -
# the second with a fraction of one to nine digits at most - and Z or an offset
ISO_TIME = re.compile(
    r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)(?::(\d\d)(?:\.(\d{1,9}))?)?(?:Z|([+-])(\d\d):(\d\d))",
    re.ASCII,
)


class InboxError(Exception):
    """A configuration the application cannot start with - the boot fails by name."""


class ReplyError(Exception):
    """A request that cannot be served: its status and message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _trimmed(text: str) -> str:
    """A text without the white space around it - the 24 characters of both packs' rule."""
    return text.strip(_SPACES)


def _said(value: Any) -> bool:
    """True for a text that says something: a string with more than white space in it."""
    return isinstance(value, str) and _trimmed(value) != ""


def parse_iso(text: str) -> datetime | None:
    """An ISO-8601 time with an offset or ``Z``, as a UTC datetime; None when it is not one. One
    reader in both packs: a date ``YYYY-MM-DD``, an upper-case ``T``, a time ``HH:MM`` or
    ``HH:MM:SS`` - the second with a fraction of one to nine digits at most - then ``Z`` or
    ``+HH:MM`` / ``-HH:MM``, and nothing before or after it; a date the calendar has, in the
    years 0001 to 9999 as written and in UTC. The instant is read to the millisecond: a longer
    fraction is cut, never rounded."""
    match = ISO_TIME.fullmatch(text)
    if match is None:
        return None
    year, month, day, hour, minute = (int(part) for part in match.group(1, 2, 3, 4, 5))
    second, fraction, sign = match.group(6, 7, 8)
    offset_hours, offset_minutes = (int(part or 0) for part in match.group(9, 10))
    if offset_hours > 23 or offset_minutes > 59:
        return None
    offset = timedelta(hours=offset_hours, minutes=offset_minutes)
    millisecond = int((fraction or "").ljust(3, "0")[:3])
    try:
        # datetime refuses a date the calendar does not have and a time the clock does not
        written = datetime(
            year, month, day, hour, minute, int(second or 0), millisecond * 1000, tzinfo=UTC
        )
        return written + offset if sign == "-" else written - offset
    # a ValueError is the date or the time; an OverflowError the instant, outside the years in UTC
    except (ValueError, OverflowError):
        return None


def utc_stamp(moment: datetime) -> str:
    """The text both packs write for an instant: UTC, to the millisecond, the year in four digits.
    Two such texts compare as their instants do, which is how the inbox orders and expires."""
    utc = (moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)).astimezone(UTC)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}.{utc.microsecond // 1000:03d}Z"
    )


def now_stamp() -> str:
    return utc_stamp(datetime.now(UTC))


def stamp_of(text: Any) -> str | None:
    """The stamp of a time that a message or a request wrote, or None when it is no time."""
    moment = parse_iso(text) if isinstance(text, str) else None
    return None if moment is None else utc_stamp(moment)


# --- configuration ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    store: str
    # the connection as the configuration names it - what both packs read the same, and the
    # shared vectors show - and as this pack's driver takes it
    connection: dict[str, Any]
    postgres: dict[str, Any]
    postgres_timeout_s: float
    poll_ms: int
    sweep_ms: int
    pending_timeout_ms: int
    auth: str
    oauth2_issuer: str
    oauth2_audience: str
    oauth2_jwks_url: str
    oauth2_client_id: str
    oauth2_scopes: str
    reply_timeout_ms: int
    # the notify topic that a comment written here is published to
    comment_topic: str
    title: str


def _text(config: AppConfig, key: str, default: str = "") -> str:
    value = config.get(key)
    return default if value is None else _trimmed(str(value))


def _timeout(config: AppConfig, key: str, default: str) -> int:
    """A setting that sets a timer: a duration of more than nothing and of no more than a timer
    holds in both packs."""
    value = config.get(key)
    ms = duration_ms(default if value is None else value)
    if ms is None or ms <= 0 or ms > MAX_TIMER_MS:
        raise InboxError(f"{key} must be a duration such as 10s or 2m (seconds, s, m, h, d) > 0")
    return ms


def _whole_ms(config: AppConfig, key: str, default: int) -> int:
    """A key named in milliseconds: a whole number > 0, and no more than a timer holds."""
    value = config.get(key)
    number = whole_number(default if value is None else value)
    if number is None or number <= 0 or number > MAX_TIMER_MS:
        raise InboxError(f"{key} must be a whole number of milliseconds > 0")
    return number


def _switch(config: AppConfig, key: str, default: bool) -> bool:
    """A switch, or an InboxError naming the key: a value that is neither true nor false stops
    the boot instead of leaving the switch off."""
    switch = switch_value(config.get(key), default)
    if switch is None:
        raise InboxError(f"{key} must be true or false")
    return switch


def _check_keep_alive(config: AppConfig) -> None:
    """The host's keep-alive interval sets a timer of this application too - a quiet stream looks
    for its device that often: one longer than a timer holds stops the boot. A value that is no
    duration is the host's to refuse."""
    value = config.get(KEEP_ALIVE)
    ms = duration_ms("30s" if value is None else value)
    if ms is not None and ms > MAX_TIMER_MS:
        raise InboxError(_KEEP_ALIVE_RULE)


def _holds_user_information(url: str) -> bool:
    """True when the authority of a URL holds a user id or a password: ``mask_url`` writes ``***``
    for that part and for nothing else - the pack's one rule for a URL."""
    _scheme, separator, rest = mask_url(url).partition("://")
    return bool(separator) and rest.startswith("***@")


def _check_oauth2(issuer: str, jwks_url: str, client_id: str) -> None:
    """What the oauth2 mode needs before the boot goes on: PyJWT, and the issuer or its JWKS URL,
    neither with a user id or a password in it - an InboxError naming the key and never the URL.
    A page that cannot sign a person in is warned of, not refused."""
    if jwt is None:
        raise InboxError(
            f"{AUTH} is oauth2 but PyJWT is not installed - pip install 'mercury-composable[ask]'"
        )
    if not issuer and not jwks_url:
        raise InboxError(f"{AUTH} is oauth2 - set {OAUTH2_ISSUER} or {OAUTH2_JWKS_URL}")
    for key, url in ((OAUTH2_ISSUER, issuer), (OAUTH2_JWKS_URL, jwks_url)):
        if url and not url.startswith(("http://", "https://")):
            raise InboxError(f"{key} must be an http or https URL")
        if url and _holds_user_information(url):
            raise InboxError(f"{key} must not contain a user id or a password")
    if not issuer or not client_id:
        log.warning(
            "%s is oauth2 without %s and %s - a page cannot sign a person in; a token obtained "
            "elsewhere still works",
            AUTH, OAUTH2_ISSUER, OAUTH2_CLIENT_ID,
        )  # fmt: skip


def _connection(config: AppConfig, timeout_ms: int) -> dict[str, Any]:
    """The connection of the inbox.postgres.* keys, by the names of the configuration - without
    the password, which no setting that is shown holds."""
    port_value = config.get(POSTGRES_PREFIX + "port")
    port = whole_number(5432 if port_value is None else port_value)
    if port is None or not 1 <= port <= MAX_PORT:
        raise InboxError(f"{POSTGRES_PREFIX}port must be a port number")
    return {
        "host": _text(config, POSTGRES_PREFIX + "host", "127.0.0.1"),
        "port": port,
        "database": _text(config, POSTGRES_PREFIX + "database", "mercury"),
        "username": _text(config, POSTGRES_PREFIX + "username") or None,
        "ssl": _switch(config, POSTGRES_PREFIX + "ssl", True),
        "timeout_ms": timeout_ms,
    }


def _postgres(connection: Mapping[str, Any], password: str | None) -> dict[str, Any]:
    """The connection as psycopg takes it."""
    timeout_ms = connection["timeout_ms"]
    postgres: dict[str, Any] = {
        "host": connection["host"],
        "port": connection["port"],
        "dbname": connection["database"],
        "user": connection["username"],
        "password": password,
        "sslmode": "require" if connection["ssl"] else "disable",
        "connect_timeout": max(1, round(timeout_ms / 1000)),
        # the server-side bound on a statement, as the transcript audit store sets it
        "options": f"-c statement_timeout={timeout_ms}",
    }
    return {key: value for key, value in postgres.items() if value is not None}


def load_settings(config: AppConfig) -> Settings:
    store = _text(config, STORE, "memory").lower()
    if store not in ("memory", "postgres"):
        raise InboxError(f"{STORE} must be memory or postgres")
    auth = _text(config, AUTH, "none").lower()
    if auth not in AUTH_MODES:
        raise InboxError(f"{AUTH} must be one of {', '.join(AUTH_MODES)}")
    issuer = _text(config, OAUTH2_ISSUER).rstrip("/")
    jwks_url = _text(config, OAUTH2_JWKS_URL)
    client_id = _text(config, OAUTH2_CLIENT_ID)
    if auth == "oauth2":
        _check_oauth2(issuer, jwks_url, client_id)
    timeout_ms = _whole_ms(config, POSTGRES_PREFIX + "timeout.ms", 5000)
    connection = _connection(config, timeout_ms)
    postgres = _postgres(connection, _text(config, POSTGRES_PREFIX + "password") or None)
    _check_keep_alive(config)
    return Settings(
        store=store,
        connection=connection,
        postgres=postgres,
        postgres_timeout_s=timeout_ms / 1000,
        poll_ms=_timeout(config, POLL, "1s"),
        sweep_ms=_timeout(config, SWEEP, "15s"),
        pending_timeout_ms=_timeout(config, PENDING_TIMEOUT, "5m"),
        auth=auth,
        oauth2_issuer=issuer,
        oauth2_audience=_text(config, OAUTH2_AUDIENCE),
        oauth2_jwks_url=jwks_url,
        oauth2_client_id=client_id,
        oauth2_scopes=_text(config, OAUTH2_SCOPES, "openid profile email"),
        reply_timeout_ms=_timeout(config, REPLY_TIMEOUT, "10s"),
        comment_topic=_text(config, COMMENT_TOPIC) or DEFAULT_COMMENT_TOPIC,
        title=_text(config, TITLE, "Inbox"),
    )


_settings: Settings | None = None


def configure(config: AppConfig | None = None) -> Settings:
    global _settings
    _settings = load_settings(config or app_config())
    return _settings


def current_settings() -> Settings:
    return _settings if _settings is not None else configure()


# --- the rows ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    """A row of the inbox: a message as it was received and, for a question, its state."""

    id: str
    seq: int
    type: str
    question_id: str | None
    graph_id: str
    correlation_id: str
    node: str | None
    turn: int | None
    topic: str
    summary: str | None
    message: dict[str, Any]
    sent_at: str
    received_at: str
    state: str | None
    screening: str | None
    expires_at: str | None
    updated_at: str
    assigned_to: str | None = None
    pending_by: str | None = None
    pending_at: str | None = None
    answered_by: dict[str, Any] | None = None
    answered_at: str | None = None

    def public(self) -> dict[str, Any]:
        """The row as the API, the replay and the stream carry it: never with the resume link."""
        return {
            "id": self.id, "seq": self.seq, "type": self.type, "question_id": self.question_id,
            "graph_id": self.graph_id, "correlation_id": self.correlation_id, "node": self.node,
            "turn": self.turn, "topic": self.topic, "summary": self.summary,
            "message": without_resume(self.message), "sent_at": self.sent_at,
            "received_at": self.received_at, "state": self.state, "screening": self.screening,
            "expires_at": self.expires_at, "assigned_to": self.assigned_to,
            "pending_by": self.pending_by, "pending_at": self.pending_at,
            "answered_by": self.answered_by, "answered_at": self.answered_at,
            "updated_at": self.updated_at,
        }  # fmt: skip


@dataclass(frozen=True)
class Comment:
    """A comment on a question, of this dashboard or of another gateway: who wrote it, of which
    kind and through which gateway, its time as that gateway wrote it, whoever it asks to follow
    up when it names one, and the id of the message it travelled as. A comment that schema
    version 1 wrote has no message id: it was never published."""

    id: int
    seq: int
    question_id: str
    author: str
    text: str
    refer_to: str | None
    created_at: str
    message_id: str | None = None
    kind: str | None = None
    via: str | None = None
    received_at: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "seq": self.seq, "question_id": self.question_id,
            "author": self.author, "text": self.text, "refer_to": self.refer_to,
            "created_at": self.created_at, "message_id": self.message_id, "kind": self.kind,
            "via": self.via, "received_at": self.received_at,
        }  # fmt: skip


@dataclass(frozen=True)
class Commented:
    """What writing a comment answers with: the comment as the inbox holds it, its question's
    row as it stands - None while the question has not arrived - and what the write changed, in
    order: nothing for a comment whose message id the inbox holds."""

    comment: Comment
    question: Row | None
    changes: list[Row | Comment]


@dataclass(frozen=True)
class Detail:
    """One message with what belongs to it: a question's answer, comments and notifications."""

    message: Row
    answer: Row | None
    comments: list[Comment]
    notifications: list[Row]

    def public(self) -> dict[str, Any]:
        return {
            "message": self.message.public(),
            "answer": None if self.answer is None else self.answer.public(),
            "comments": [comment.public() for comment in self.comments],
            "notifications": [row.public() for row in self.notifications],
        }


@dataclass(frozen=True)
class Query:
    """What ``GET /api/inbox/messages`` asks for: the replay since a cursor of the change
    sequence, or a page of messages, newest first, with its filters and its cursor."""

    since: int | None = None
    before_time: str | None = None
    before_id: str | None = None
    limit: int = LIST_LIMIT
    state: str | None = None
    type: str | None = None
    assigned_to: str | None = None
    q: str | None = None


# --- the pure half: a message, a question's state, a reply, a query ----------------------------

_COMMON = ("id", "time", "graph_id", "correlation_id")
_NEEDS = {
    QUESTION: ("description", "summary", "items", "screening", "expires_at", "resume"),
    ANSWER: ("question_id", "answers", "answered_by"),
    NOTIFICATION: ("summary",),
    COMMENT: ("question_id", "text", "by"),
}


def check_message(message: Any) -> tuple[str, str | None]:
    """What a consumer of the two topics does with a message (the protocol's section 9.1, the
    ``consume`` cases of the engines' vector file): ``accept`` a message of a type it knows,
    ``ignore`` one whose type it does not know, ``refuse`` - with the reason - another version
    and a message without a field that its type needs."""
    if not isinstance(message, Mapping):
        return "refuse", "the message is not a JSON object"
    spec = message.get("spec")
    if not _said(spec):
        return "refuse", "the message names no spec"
    if spec != SPEC:
        return "refuse", f"{spec} is not a version this consumer reads"
    kind = message.get("type")
    if not isinstance(kind, str) or kind not in _NEEDS:
        return "ignore", None
    article = "an" if kind == ANSWER else "a"
    for field in (*_COMMON, *_NEEDS[kind]):
        if message.get(field) is None:
            return "refuse", f"{article} {kind} needs {field}"
    return "accept", None


def without_resume(message: Mapping[str, Any]) -> dict[str, Any]:
    """A message without its resume link: what a row keeps once the wait is over, and what every
    call of the API shows."""
    return {key: value for key, value in message.items() if key != "resume"}


def _bad(reason: str) -> AppException:
    return AppException(400, reason)


def _turn(message: Mapping[str, Any]) -> int | None:
    given = message.get("turn")
    if given is None:
        return None
    turn = whole_number(given)
    if turn is None or turn > MAX_TURN:
        raise _bad("turn must be a whole number >= 0")
    return turn


def _check_resume(resume: Any) -> None:
    """A question's resume link as this gateway can send it: a method that carries a body, an
    http or https URL, and headers that are text."""
    if not isinstance(resume, Mapping):
        raise _bad("resume must be a map with a method, a url and headers")
    method = resume.get("method")
    if not isinstance(method, str) or method.upper() not in RESUME_METHODS:
        raise _bad("resume.method must be POST, PUT or PATCH")
    url = resume.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise _bad("resume.url must be an http or https URL")
    headers = resume.get("headers")
    if not isinstance(headers, Mapping) or not all(
        isinstance(name, str) and isinstance(value, str) for name, value in headers.items()
    ):
        raise _bad("resume.headers must be a map of text")


def _check_question(message: Mapping[str, Any]) -> None:
    for name in ("description", "summary", "screening"):
        if not _said(message.get(name)):
            raise _bad(f"{name} must be a text that is not blank")
    items = message.get("items")
    if not isinstance(items, list) or not items:
        raise _bad("items must be a list with at least one item")
    if not all(isinstance(item, Mapping) and _said(item.get("id")) for item in items):
        raise _bad("each item needs an id")
    if stamp_of(message.get("expires_at")) is None:
        raise _bad("expires_at must be an ISO-8601 time")
    _check_resume(message.get("resume"))


def _check_answer(message: Mapping[str, Any]) -> None:
    question_id = message.get("question_id")
    if not isinstance(question_id, str) or not MESSAGE_ID.fullmatch(question_id):
        raise _bad("question_id must be 32 hexadecimal characters")
    if not isinstance(message.get("answers"), list):
        raise _bad("answers must be a list")
    if not isinstance(message.get("answered_by"), Mapping):
        raise _bad("answered_by must be a map")


def _check_notification(message: Mapping[str, Any]) -> None:
    if not _said(message.get("summary")):
        raise _bad("summary must be a text that is not blank")
    question_id = message.get("question_id")
    if question_id is not None and not (
        isinstance(question_id, str) and MESSAGE_ID.fullmatch(question_id)
    ):
        raise _bad("question_id must be 32 hexadecimal characters")


def _identity(message: Mapping[str, Any]) -> tuple[str, str]:
    """What every message the inbox keeps is known by: its id, and its time as a stamp - or an
    AppException(400). Its graph and its case are texts that say something."""
    message_id = message.get("id")
    if not isinstance(message_id, str) or not MESSAGE_ID.fullmatch(message_id):
        raise _bad("id must be 32 hexadecimal characters")
    sent_at = stamp_of(message.get("time"))
    if sent_at is None:
        raise _bad("time must be an ISO-8601 time")
    for name in ("graph_id", "correlation_id"):
        if not _said(message.get(name)):
            raise _bad(f"{name} must be a text that is not blank")
    return message_id, sent_at


def _part(by: Mapping[str, Any], name: str) -> str:
    """A part of a comment's ``by`` - who, of which kind, through which gateway - without the
    white space around it, or ``unknown`` when the comment leaves it out."""
    value = by.get(name)
    return _trimmed(value) if isinstance(value, str) and _said(value) else UNKNOWN


def comment_fields(message: Mapping[str, Any], now: str) -> dict[str, Any]:
    """The comment an accepted comment message is written as - every field of a ``Comment`` but
    its number and its change sequence - or an AppException(400) naming what the inbox cannot
    keep. The text is kept as written; a name is kept without the white space around it."""
    message_id, sent_at = _identity(message)
    question_id = message.get("question_id")
    if not isinstance(question_id, str) or not MESSAGE_ID.fullmatch(question_id):
        raise _bad("question_id must be 32 hexadecimal characters")
    text = message.get("text")
    if not _said(text):
        raise _bad("text must be a text that is not blank")
    by = message.get("by")
    if not isinstance(by, Mapping):
        raise _bad("by must be a map")
    refer_to = message.get("refer_to")
    if refer_to is not None and not _said(refer_to):
        raise _bad("refer_to must be a text that is not blank")
    return {
        "question_id": question_id, "author": _part(by, "id"), "text": str(text),
        "refer_to": None if refer_to is None else _trimmed(str(refer_to)),
        "created_at": sent_at, "message_id": message_id, "kind": _part(by, "kind"),
        "via": _part(by, "via"), "received_at": now,
    }  # fmt: skip


def comment_message(
    question: Row, text: str, refer_to: str | None, who: str, message_id: str, now: str
) -> dict[str, Any]:
    """The comment a person's text is published as: the protocol's ``comment`` message for the
    question, by that person through this gateway, with whoever it asks to follow up when it
    names one."""
    message: dict[str, Any] = {
        "spec": SPEC, "type": COMMENT, "id": message_id, "time": now,
        "graph_id": question.graph_id, "correlation_id": question.correlation_id,
        "question_id": question.id, "text": text,
        "by": {"kind": HUMAN, "id": who, "via": VIA},
    }  # fmt: skip
    if refer_to is not None:
        message["refer_to"] = refer_to
    return message


def row_fields(message: Mapping[str, Any], topic: str, now: str) -> dict[str, Any]:
    """The row an accepted message is written as - every field of a ``Row`` but its change
    sequence - or an AppException(400) naming what the inbox cannot keep. A question starts
    ``open``; what its state is when it is written is the store's to settle."""
    message_id, sent_at = _identity(message)
    node = message.get("node")
    if node is not None and not isinstance(node, str):
        raise _bad("node must be text")
    turn = _turn(message)
    kind = str(message["type"])
    question_id: str | None
    if kind == QUESTION:
        _check_question(message)
        question_id = message_id
    elif kind == ANSWER:
        _check_answer(message)
        question_id = str(message["question_id"])
    else:
        _check_notification(message)
        question_id = message.get("question_id")
    asked = kind == QUESTION
    return {
        "id": message_id, "type": kind, "question_id": question_id,
        "graph_id": str(message["graph_id"]), "correlation_id": str(message["correlation_id"]),
        "node": node, "turn": turn, "topic": topic,
        "summary": None if kind == ANSWER else str(message["summary"]),
        "message": dict(message), "sent_at": sent_at, "received_at": now,
        "state": OPEN if asked else None,
        "screening": str(message["screening"]) if asked else None,
        "expires_at": stamp_of(message.get("expires_at")) if asked else None,
        "updated_at": now,
    }  # fmt: skip


def expired(expires_at: str | None, now: str) -> bool:
    """True when a question's expiry has passed: the engine accepts a reply up to the instant of
    the expiry and refuses one a millisecond later."""
    return expires_at is not None and expires_at < now


def settle_question(
    fields: Mapping[str, Any], answer: tuple[Any, str] | None, now: str,
    assigned_to: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A question's row as it is first written. Its answer may have arrived before it - then the
    question is answered at once, by who the answer names and at the answer's time - and it may
    arrive past its expiry. In both cases the wait is over and the resume link is not kept. A
    comment may have arrived before it too: the question is assigned to whoever the latest
    comment that asks for a follow-up names."""
    if answer is not None:
        answered_by, answered_at = answer
        return {
            **fields, "state": ANSWERED, "message": without_resume(fields["message"]),
            "answered_by": dict(answered_by) if isinstance(answered_by, Mapping) else None,
            "answered_at": answered_at, "assigned_to": assigned_to,
        }  # fmt: skip
    if expired(fields["expires_at"], now):
        return {**fields, "state": EXPIRED, "message": without_resume(fields["message"]),
                "assigned_to": assigned_to}  # fmt: skip
    return {**fields, "assigned_to": assigned_to}


def reply_request(
    message: Mapping[str, Any], answers: Sequence[Mapping[str, Any]], who: str
) -> tuple[str, str, dict[str, str], dict[str, Any]]:
    """The request that answers a question: the method, the URL and the headers of its resume
    link as given, the JSON content type in place of any the link names, and the answers with
    who answered through this gateway. A ReplyError(409) when the row no longer holds the link."""
    resume = message.get("resume")
    if not isinstance(resume, Mapping):
        raise ReplyError(409, "the question holds no resume link")
    # the reply's content type is its own: a link that names one, in any letter case, loses it
    headers = {str(name): str(value) for name, value in resume["headers"].items()
               if str(name).lower() != "content-type"}  # fmt: skip
    headers["content-type"] = _APPLICATION_JSON
    body = {
        "answers": [dict(answer) for answer in answers],
        "answered_by": {"kind": HUMAN, "id": who, "via": VIA},
    }
    return str(resume["method"]).upper(), str(resume["url"]), headers, body


def answers_of(body: Any) -> list[dict[str, Any]]:
    """The answers of ``POST .../answer``: a list with an entry for each item. Whether each entry
    fits its item is the engine's to say, in its own words - the reply carries them there."""
    answers = body.get("answers") if isinstance(body, Mapping) else None
    if (
        not isinstance(answers, list)
        or not answers
        or not all(isinstance(answer, Mapping) for answer in answers)
    ):
        raise _bad("answers must be a list with one entry for each item")
    return [dict(answer) for answer in answers]


def comment_of(body: Any) -> tuple[str, str | None]:
    """The text of ``POST .../comments`` and the person it asks to follow up, if it names one."""
    if not isinstance(body, Mapping):
        raise _bad("a comment is a JSON map with a text")
    text = body.get("text")
    if not isinstance(text, str) or not _trimmed(text):
        raise _bad("text is required")
    if len(text) > COMMENT_MAX:
        raise _bad(f"text must be at most {COMMENT_MAX} characters")
    refer_to = body.get("refer_to")
    if refer_to is None:
        return text, None
    if not isinstance(refer_to, str) or not _trimmed(refer_to):
        raise _bad("refer_to must name a person")
    if len(_trimmed(refer_to)) > NAME_MAX:
        raise _bad(f"refer_to must be at most {NAME_MAX} characters")
    return text, _trimmed(refer_to)


def _record_number(text: str) -> int | None:
    """A cursor of the change sequence as a request names it: one to nineteen ASCII digits, and
    no more than the record's BIGINT columns hold - or None."""
    if not RECORD_NUMBER.fullmatch(text):
        return None
    value = int(text)
    return value if value <= RECORD_MAX else None


def stream_cursor(last_event_id: str | None, since: str | None) -> int | None:
    """Where a device's stream starts: the cursor its ``Last-Event-ID`` carries, else its
    ``since`` - or an AppException(400). None for a device that names neither: its stream
    starts at the present, since the inbox is a record that keeps growing and the list is what
    reads it."""
    text = last_event_id or since
    if not text:
        return None
    value = _record_number(text)
    if value is None:
        raise _bad("Last-Event-ID must be a whole number")
    return value


def page_size(text: str | None, default: int, most: int) -> int | None:
    """The size of a page as a query names it: the default when it names none, else a whole
    number held between 1 and the most a page takes - or None when the text spells none."""
    if text is None or text == "":
        return default
    number = whole_number(text)
    return None if number is None else min(most, max(1, number))


def message_id_of(text: str | None) -> str:
    """The message a path names - or an AppException(400)."""
    if text is None or not MESSAGE_ID.fullmatch(text):
        raise _bad("a message id is 32 hexadecimal characters")
    return text


def _one_of(query: Mapping[str, str | None], name: str, values: Sequence[str]) -> str | None:
    value = query.get(name)
    if value is None or value == "":
        return None
    if value not in values:
        raise _bad(f"{name} must be one of {', '.join(values)}")
    return value


def _short(query: Mapping[str, str | None], name: str) -> str | None:
    value = _trimmed(query.get(name) or "")
    if len(value) > NAME_MAX:
        raise _bad(f"{name} must be at most {NAME_MAX} characters")
    return value or None


def _before(text: str) -> tuple[str, str | None]:
    """The cursor of an older page: the time of the last message shown and, to tell messages of
    one millisecond apart, its id after a comma."""
    time_text, comma, id_text = text.partition(",")
    stamp = stamp_of(time_text)
    if stamp is None or (comma and not MESSAGE_ID.fullmatch(id_text)):
        raise _bad("before must be an ISO-8601 time, or such a time, a comma and a message id")
    return stamp, id_text if comma else None


def messages_query(query: Mapping[str, str | None]) -> Query:
    """What ``GET /api/inbox/messages`` asks for, from its parameters as the request wrote them -
    or an AppException(400). ``since`` is the replay of every change after a cursor and takes no
    filter; without it the call is a page, newest first, of the messages that pass the filters,
    older than ``before`` when it is given."""
    limit = page_size(query.get("limit"), LIST_LIMIT, LIST_LIMIT_MAX)
    if limit is None:
        raise _bad("limit must be a whole number")
    state = _one_of(query, "state", STATES)
    kind = _one_of(query, "type", TYPES)
    assigned_to = _short(query, "assigned_to")
    search = _short(query, "q")
    if "since" in query:
        if "before" in query:
            raise _bad("give since or before, not both")
        if state or kind or assigned_to or search:
            raise _bad("since replays every change and takes no filter")
        cursor = _record_number(query.get("since") or "0")
        if cursor is None:
            raise _bad("since must be a whole number")
        return Query(since=cursor, limit=limit)
    before_time, before_id = _before(query["before"] or "") if query.get("before") else (None, None)
    return Query(
        before_time=before_time, before_id=before_id, limit=limit, state=state, type=kind,
        assigned_to=assigned_to, q=search,
    )  # fmt: skip


def matches(row: Row, search: str | None) -> bool:
    """The text search of the list: the text, in any letter case, in the summary, the
    description, the graph or the correlation id."""
    if not search:
        return True
    wanted = search.lower()
    description = row.message.get("description")
    texts = (row.summary, description if isinstance(description, str) else None,
             row.graph_id, row.correlation_id)  # fmt: skip
    return any(wanted in text.lower() for text in texts if text)


def page_rows(rows: Sequence[Row], query: Query) -> list[Row]:
    """The rows of a page: those that pass the filters and are older than the cursor, by the
    message's time and then its id, newest first, as many as the page takes."""
    def passes(row: Row) -> bool:
        if query.state is not None and row.state != query.state:
            return False
        if query.type is not None and row.type != query.type:
            return False
        if query.assigned_to is not None and row.assigned_to != query.assigned_to:
            return False
        if query.before_time is not None and row.sent_at >= query.before_time and not (
            query.before_id is not None
            and row.sent_at == query.before_time
            and row.id < query.before_id
        ):
            return False
        return matches(row, query.q)

    chosen = sorted((row for row in rows if passes(row)), key=lambda row: (row.sent_at, row.id))
    return chosen[::-1][: query.limit]


def page_of(rows: Sequence[Row], limit: int) -> dict[str, Any]:
    """A page as the API returns it: the messages, the cursor of the older page - the time and
    the id of the last message shown - and whether there may be more."""
    last = rows[-1] if rows else None
    return {
        "messages": [row.public() for row in rows],
        "next": None if last is None else f"{last.sent_at},{last.id}",
        "more": len(rows) >= limit,
    }


def changes_after(
    rows: Sequence[Row], comments: Sequence[Comment], since: int, limit: int
) -> list[Row | Comment]:
    """Rows and comments as one run of changes after a cursor, oldest change first, as many as a
    page takes. A store returns up to a page of each kind as of one instant, so the run holds
    every change up to its last one, and a reader that continues from there misses none."""
    changes = sorted([*rows, *comments], key=lambda change: change.seq)
    return [change for change in changes if change.seq > since][:limit]


def replay_of(
    rows: Sequence[Row], comments: Sequence[Comment], since: int, limit: int
) -> dict[str, Any]:
    """The replay's page: the rows and the comments whose sequence passed the cursor, oldest
    change first, as many as the page takes, and the cursor to continue from."""
    changes = changes_after(rows, comments, since, limit)
    return {
        "messages": [change.public() for change in changes if isinstance(change, Row)],
        "comments": [change.public() for change in changes if isinstance(change, Comment)],
        "next": max([since, *(change.seq for change in changes)]),
        "more": len(changes) >= limit,
    }


# --- the stores -------------------------------------------------------------------------------
#
# The contract below is what a field implements on another database; PostgreSQL is the reference
# and the memory store carries the same semantics for development and the tests. Every write
# moves the change sequence, and a change's sequence is greater than every sequence a reader has
# seen: the feed and a device's replay read by it.


class InboxStore(Protocol):
    name: str

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def intake(self, fields: Mapping[str, Any], now: str) -> list[Row]:
        """Write an accepted message and return the rows it changed: none for a message whose id
        the inbox holds; the row, and for an answer its question's row when that row changes. A
        question is written by ``settle_question``, assigned to whoever the latest comment that
        asks for a follow-up names. A question's answer is the earliest answer message that
        names it, by the message's time and then its id, whichever arrives first."""
        ...
    async def pending(self, question_id: str, who: str, now: str) -> Row | None:
        """Mark an open question that has not expired as pending, by the person who submitted;
        None when the question is not open any more."""
        ...
    async def reopen(self, question_id: str, now: str) -> Row | None:
        """Return a pending question to open; None when it is not pending."""
        ...
    async def sweep(self, now: str, pending_before: str) -> list[Row]:
        """Return to open every question that has been pending since before the instant, then
        mark every open question whose expiry has passed as expired, without its resume link."""
        ...
    async def comment(self, fields: Mapping[str, Any], now: str) -> Commented:
        """Write a comment - one written here or one read from the notify topic - under its
        message id: a comment whose message id the inbox holds changes nothing. Its question may
        not have arrived. A question that is there is assigned to whoever the latest comment
        that asks for a follow-up names - by the comment's time, then its message id - when
        that is not who it is assigned to."""
        ...
    async def get(self, message_id: str) -> Row | None: ...
    async def detail(self, message_id: str) -> Detail | None: ...
    async def page(self, query: Query) -> list[Row]: ...
    async def since(self, seq: int, limit: int) -> tuple[list[Row], list[Comment]]:
        """The rows and the comments whose sequence passed the cursor, each oldest change first,
        both as of one instant: a change of one kind is never told before an earlier change of
        the other."""
        ...
    async def latest(self) -> int:
        """The newest change sequence (0 when the inbox is empty): where the feed starts."""
        ...
    async def counts(self) -> dict[str, int]: ...
    async def conversations(self, before: str | None, limit: int, correlation_id: str | None,
                            graph_id: str | None) -> list[dict[str, Any]]:
        """The transcript audit store's conversation rows, newest first."""
        ...
    async def conversation(self, conversation: str) -> dict[str, Any] | None:
        """One conversation row with its turns in order, or None."""
        ...


def _who_answered(answer: Row) -> dict[str, Any] | None:
    answered_by = answer.message.get("answered_by")
    return dict(answered_by) if isinstance(answered_by, Mapping) else None


def _changed(row: Row, **fields: Any) -> Row:
    """A row with some of its fields changed."""
    return replace(row, **fields)  # NOSONAR - a Row: replace() answers with the type of the row it was given


def _answered(question: Row, answer: Row, seq: int, now: str) -> Row:
    """A question's row once its answer message is there."""
    return _changed(
        question, seq=seq, state=ANSWERED, message=without_resume(question.message),
        answered_by=_who_answered(answer), answered_at=answer.sent_at, updated_at=now,
    )  # fmt: skip


def _answer_stands(question: Row, answer: Row) -> bool:
    """True when a question's row already says what its answer says."""
    return (
        question.state == ANSWERED
        and question.answered_at == answer.sent_at
        and question.answered_by == _who_answered(answer)
    )


class MemoryInboxStore:
    """The store's semantics in one process: for development - the inbox is empty again after a
    restart - and for the tests. ``put_conversation`` stands for what the LLM helper would have
    written to the transcript audit store."""

    name = "memory"

    def __init__(self) -> None:
        self._rows: dict[str, Row] = {}
        self._comments: list[Comment] = []
        self._conversations: dict[str, dict[str, Any]] = {}
        self._turns: dict[str, list[dict[str, Any]]] = {}
        self._seq = 0

    async def open(self) -> None:  # NOSONAR - async by contract: the boot awaits it
        return None

    async def close(self) -> None:  # NOSONAR - async by contract: the shutdown awaits it
        return None

    def _bump(self) -> int:
        self._seq += 1
        return self._seq

    def _keep(self, row: Row) -> Row:
        self._rows[row.id] = row
        return row

    def _answer_of(self, question_id: str) -> Row | None:
        answers = [row for row in self._rows.values()
                   if row.type == ANSWER and row.question_id == question_id]  # fmt: skip
        return min(answers, key=lambda row: (row.sent_at, row.id), default=None)

    def _referred(self, question_id: str) -> str | None:
        """Whoever the latest comment that asks for a follow-up names: by the comment's time,
        then its message id, then the order it was written in."""
        asking = [comment for comment in self._comments
                  if comment.question_id == question_id and comment.refer_to is not None]  # fmt: skip
        latest = max(asking, default=None,
                     key=lambda comment: (comment.created_at, comment.message_id or "", comment.id))  # fmt: skip
        return None if latest is None else latest.refer_to

    def put_conversation(
        self, conversation: Mapping[str, Any], turns: Sequence[Mapping[str, Any]]
    ) -> None:
        key = str(conversation["conversation"])
        self._conversations[key] = dict(conversation)
        self._turns[key] = [dict(turn) for turn in turns]

    async def intake(  # NOSONAR - async by contract: inbox.intake awaits it
        self, fields: Mapping[str, Any], now: str
    ) -> list[Row]:
        if fields["id"] in self._rows:
            return []
        written = dict(fields)
        if fields["type"] == QUESTION:
            answer = self._answer_of(fields["id"])
            found = None if answer is None else (answer.message.get("answered_by"), answer.sent_at)
            written = settle_question(fields, found, now, self._referred(fields["id"]))
        row = self._keep(Row(seq=self._bump(), **written))
        changed = [row]
        question = self._rows.get(row.question_id or "") if row.type == ANSWER else None
        if question is not None and question.type == QUESTION:
            answer = self._answer_of(question.id) or row
            if not _answer_stands(question, answer):
                changed.append(self._keep(_answered(question, answer, self._bump(), now)))
        return changed

    async def pending(  # NOSONAR - async by contract: inbox.answer awaits it
        self, question_id: str, who: str, now: str
    ) -> Row | None:
        row = self._rows.get(question_id)
        if row is None or row.type != QUESTION or row.state != OPEN or expired(row.expires_at, now):
            return None
        return self._keep(_changed(row, seq=self._bump(), state=PENDING, pending_by=who,
                                  pending_at=now, updated_at=now))  # fmt: skip

    async def reopen(  # NOSONAR - async by contract: inbox.answer awaits it
        self, question_id: str, now: str
    ) -> Row | None:
        row = self._rows.get(question_id)
        if row is None or row.state != PENDING:
            return None
        return self._keep(_changed(row, seq=self._bump(), state=OPEN, pending_by=None,
                                  pending_at=None, updated_at=now))  # fmt: skip

    async def sweep(  # NOSONAR - async by contract: the sweep awaits it
        self, now: str, pending_before: str
    ) -> list[Row]:
        changed: list[Row] = []
        # two passes, as the reference store's two statements; no copy: a change replaces the
        # value under the key being visited, and adds or removes none
        for row in self._rows.values():
            stale = row.pending_at is not None and row.pending_at < pending_before
            if row.state == PENDING and stale:
                changed.append(self._keep(_changed(
                    row, seq=self._bump(), state=OPEN, pending_by=None, pending_at=None,
                    updated_at=now)))  # fmt: skip
        for row in self._rows.values():
            if row.type == QUESTION and row.state == OPEN and expired(row.expires_at, now):
                changed.append(self._keep(_changed(
                    row, seq=self._bump(), state=EXPIRED, message=without_resume(row.message),
                    updated_at=now)))  # fmt: skip
        return changed

    async def comment(  # NOSONAR - async by contract: the intake and inbox.comment await it
        self, fields: Mapping[str, Any], now: str
    ) -> Commented:
        question = self._rows.get(fields["question_id"])
        if question is not None and question.type != QUESTION:
            question = None
        held = next((comment for comment in self._comments
                     if comment.message_id == fields["message_id"]), None)  # fmt: skip
        if held is not None:
            return Commented(held, question, [])
        comment = Comment(id=len(self._comments) + 1, seq=self._bump(), **fields)
        self._comments.append(comment)
        changes: list[Row | Comment] = [comment]
        asked = self._referred(comment.question_id)
        if question is not None and asked is not None and asked != question.assigned_to:
            question = self._keep(
                _changed(question, seq=self._bump(), assigned_to=asked, updated_at=now)
            )
            changes.append(question)
        return Commented(comment, question, changes)

    async def get(  # NOSONAR - async by contract: the API awaits it
        self, message_id: str
    ) -> Row | None:
        return self._rows.get(message_id)

    async def detail(  # NOSONAR - async by contract: inbox.message awaits it
        self, message_id: str
    ) -> Detail | None:
        row = self._rows.get(message_id)
        if row is None:
            return None
        if row.type != QUESTION:
            return Detail(row, None, [], [])
        comments = sorted(
            (comment for comment in self._comments if comment.question_id == message_id),
            key=lambda comment: (comment.created_at, comment.id))  # fmt: skip
        notifications = sorted(
            (other for other in self._rows.values()
             if other.type == NOTIFICATION and other.question_id == message_id),
            key=lambda other: (other.sent_at, other.id))  # fmt: skip
        return Detail(row, self._answer_of(message_id), comments[:DETAIL_LIMIT],
                      notifications[:DETAIL_LIMIT])  # fmt: skip

    async def page(  # NOSONAR - async by contract: inbox.messages awaits it
        self, query: Query
    ) -> list[Row]:
        return page_rows(list(self._rows.values()), query)

    async def since(  # NOSONAR - async by contract: the feed awaits it
        self, seq: int, limit: int
    ) -> tuple[list[Row], list[Comment]]:
        rows = sorted((row for row in self._rows.values() if row.seq > seq), key=lambda r: r.seq)
        comments = [comment for comment in self._comments if comment.seq > seq]
        return rows[:limit], comments[:limit]

    async def latest(self) -> int:  # NOSONAR - async by contract: the boot awaits it
        return self._seq

    async def counts(self) -> dict[str, int]:  # NOSONAR - async by contract: inbox.health awaits it
        result: dict[str, int] = {}
        for row in self._rows.values():
            label = row.state or row.type
            result[label] = result.get(label, 0) + 1
        return result

    async def conversations(  # NOSONAR - async by contract: inbox.transcripts awaits it
        self, before: str | None, limit: int, correlation_id: str | None, graph_id: str | None
    ) -> list[dict[str, Any]]:
        rows = [
            {key: value for key, value in held.items() if key not in ("system", "tools")}
            for held in self._conversations.values()
            if (before is None or str(held["started_at"]) < before)
            and (correlation_id is None or held.get("correlation_id") == correlation_id)
            and (graph_id is None or held.get("graph_id") == graph_id)
        ]
        return sorted(rows, key=lambda held: str(held["started_at"]), reverse=True)[:limit]

    async def conversation(  # NOSONAR - async by contract: inbox.transcript awaits it
        self, conversation: str
    ) -> dict[str, Any] | None:
        held = self._conversations.get(conversation)
        if held is None:
            return None
        turns = [dict(turn) for turn in self._turns.get(conversation, [])]
        return {"conversation": dict(held), "turns": turns}


# the statements the reference store runs, with psycopg's placeholders. JSON travels as compact
# text cast to jsonb and a stamp as text cast to timestamptz, so the Node.js twin runs the same
# statements; a write is one transaction that begins with the lock, and the feed's read is one
# that begins with the snapshot.
COLUMNS = (
    "id, seq, type, question_id, graph_id, correlation_id, node, turn, topic, summary, message, "
    "sent_at, received_at, state, screening, expires_at, updated_at, assigned_to, pending_by, "
    "pending_at, answered_by, answered_at"
)
COMMENT_COLUMNS = (
    "id, seq, question_id, author, text, refer_to, created_at, message_id, kind, via, received_at"
)
# the newest version of the schema that was applied: the store opens on SCHEMA_VERSION or later
SQL_SCHEMA = "SELECT COALESCE(max(version), 0) FROM inbox_schema"
SQL_LOCK = "SELECT pg_advisory_xact_lock(%s)"
# one snapshot for the statements of a read: the rows and the comments after a cursor are read as
# of one instant
SQL_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
SQL_ANSWER_OF = (
    "SELECT message -> 'answered_by', sent_at FROM inbox "
    "WHERE type = 'answer' AND question_id = %s ORDER BY sent_at, id LIMIT 1"
)
SQL_INSERT = (
    "INSERT INTO inbox (id, seq, type, question_id, graph_id, correlation_id, node, turn, topic, "
    "summary, message, sent_at, received_at, state, screening, expires_at, updated_at, "
    "answered_by, answered_at, assigned_to) "
    "VALUES (%s, nextval('inbox_seq'), %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, "
    "%s::timestamptz, %s::timestamptz, %s, %s, %s::timestamptz, %s::timestamptz, %s::jsonb, "
    f"%s::timestamptz, %s) ON CONFLICT (id) DO NOTHING RETURNING {COLUMNS}"
)
SQL_MARK_ANSWERED = (
    "UPDATE inbox SET seq = nextval('inbox_seq'), state = 'answered', answered_by = %s::jsonb, "
    "answered_at = %s::timestamptz, message = message - 'resume', updated_at = %s::timestamptz "
    "WHERE id = %s AND type = 'question' AND (state <> 'answered' "
    "OR answered_at IS DISTINCT FROM %s::timestamptz OR answered_by IS DISTINCT FROM %s::jsonb) "
    f"RETURNING {COLUMNS}"
)
SQL_PENDING = (
    "UPDATE inbox SET seq = nextval('inbox_seq'), state = 'pending', pending_by = %s, "
    "pending_at = %s::timestamptz, updated_at = %s::timestamptz "
    "WHERE id = %s AND type = 'question' AND state = 'open' AND expires_at >= %s::timestamptz "
    f"RETURNING {COLUMNS}"
)
SQL_REOPEN = (
    "UPDATE inbox SET seq = nextval('inbox_seq'), state = 'open', pending_by = NULL, "
    "pending_at = NULL, updated_at = %s::timestamptz WHERE id = %s AND state = 'pending' "
    f"RETURNING {COLUMNS}"
)
SQL_SWEEP_PENDING = (
    "UPDATE inbox SET seq = nextval('inbox_seq'), state = 'open', pending_by = NULL, "
    "pending_at = NULL, updated_at = %s::timestamptz "
    f"WHERE state = 'pending' AND pending_at < %s::timestamptz RETURNING {COLUMNS}"
)
SQL_SWEEP_EXPIRED = (
    "UPDATE inbox SET seq = nextval('inbox_seq'), state = 'expired', "
    "message = message - 'resume', updated_at = %s::timestamptz "
    "WHERE type = 'question' AND state = 'open' AND expires_at < %s::timestamptz "
    f"RETURNING {COLUMNS}"
)
SQL_QUESTION = f"SELECT {COLUMNS} FROM inbox WHERE id = %s AND type = 'question'"
# a comment is kept once, under its message id: the write looks for it first, inside the lock
SQL_COMMENT_HELD = f"SELECT {COMMENT_COLUMNS} FROM inbox_comment WHERE message_id = %s"
SQL_COMMENT = (
    "INSERT INTO inbox_comment (seq, question_id, author, text, refer_to, created_at, message_id, "
    "kind, via, received_at) "
    "VALUES (nextval('inbox_seq'), %s, %s, %s, %s, %s::timestamptz, %s, %s, %s, %s::timestamptz) "
    f"RETURNING {COMMENT_COLUMNS}"
)
# whoever the latest comment that asks for a follow-up names: by the comment's time, then its
# message id - a comment of schema version 1 has none and comes first - then its number
SQL_REFERRED = (
    "SELECT refer_to FROM inbox_comment WHERE question_id = %s AND refer_to IS NOT NULL "
    "ORDER BY created_at DESC, message_id DESC NULLS LAST, id DESC LIMIT 1"
)
SQL_ASSIGN = (
    "UPDATE inbox SET seq = nextval('inbox_seq'), assigned_to = %s, updated_at = %s::timestamptz "
    f"WHERE id = %s AND type = 'question' RETURNING {COLUMNS}"
)
SQL_GET = f"SELECT {COLUMNS} FROM inbox WHERE id = %s"
SQL_ANSWER_ROW = (
    f"SELECT {COLUMNS} FROM inbox WHERE type = 'answer' AND question_id = %s "
    "ORDER BY sent_at, id LIMIT 1"
)
SQL_COMMENTS = (
    f"SELECT {COMMENT_COLUMNS} FROM inbox_comment WHERE question_id = %s "
    "ORDER BY created_at, id LIMIT %s"
)
SQL_NOTIFICATIONS = (
    f"SELECT {COLUMNS} FROM inbox WHERE type = 'notification' AND question_id = %s "
    "ORDER BY sent_at, id LIMIT %s"
)
SQL_PAGE = (
    f"SELECT {COLUMNS} FROM inbox "
    "WHERE (%s::text IS NULL OR state = %s::text) AND (%s::text IS NULL OR type = %s::text) "
    "AND (%s::text IS NULL OR assigned_to = %s::text) "
    "AND (%s::text IS NULL OR lower(coalesce(summary, '')) LIKE %s::text ESCAPE '\\' "
    "OR lower(coalesce(message ->> 'description', '')) LIKE %s::text ESCAPE '\\' "
    "OR lower(graph_id) LIKE %s::text ESCAPE '\\' "
    "OR lower(correlation_id) LIKE %s::text ESCAPE '\\') "
    "AND (%s::timestamptz IS NULL OR sent_at < %s::timestamptz "
    "OR (%s::text IS NOT NULL AND sent_at = %s::timestamptz AND id < %s::text)) "
    "ORDER BY sent_at DESC, id DESC LIMIT %s"
)
SQL_SINCE = f"SELECT {COLUMNS} FROM inbox WHERE seq > %s ORDER BY seq LIMIT %s"
SQL_COMMENTS_SINCE = (
    f"SELECT {COMMENT_COLUMNS} FROM inbox_comment WHERE seq > %s ORDER BY seq LIMIT %s"
)
SQL_LATEST = (
    "SELECT GREATEST((SELECT COALESCE(max(seq), 0) FROM inbox), "
    "(SELECT COALESCE(max(seq), 0) FROM inbox_comment))"
)
SQL_COUNTS = (
    "SELECT COALESCE(state, type) AS label, count(*) FROM inbox GROUP BY COALESCE(state, type)"
)
CONVERSATION_COLUMNS = (
    "conversation, correlation_id, graph_id, node, model, status, turns, started_at, updated_at, "
    "ended_at, expires_at, input_tokens, output_tokens, cache_creation_input_tokens, "
    "cache_read_input_tokens"
)
SQL_CONVERSATIONS = (
    f"SELECT {CONVERSATION_COLUMNS} FROM transcript "
    "WHERE (%s::timestamptz IS NULL OR started_at < %s::timestamptz) "
    "AND (%s::text IS NULL OR correlation_id = %s::text) "
    "AND (%s::text IS NULL OR graph_id = %s::text) ORDER BY started_at DESC LIMIT %s"
)
SQL_CONVERSATION = (
    f"SELECT {CONVERSATION_COLUMNS}, system, tools FROM transcript WHERE conversation = %s"
)
TURN_COLUMNS = (
    "turn, trace_id, trace_path, correlation_id, started_at, ended_at, stop_reason, status, "
    "request_id, input_tokens, output_tokens, cache_creation_input_tokens, "
    "cache_read_input_tokens, request, response, calls"
)
SQL_TURNS = f"SELECT {TURN_COLUMNS} FROM transcript_turn WHERE conversation = %s ORDER BY turn"
_COUNTERS = ("turns", "input_tokens", "output_tokens", "cache_creation_input_tokens",
             "cache_read_input_tokens")  # fmt: skip


def _compact(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _stamp(value: Any) -> str | None:
    """A stamp as a row carries it: UTC with milliseconds, from the driver's datetime or a text."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return utc_stamp(value)
    return stamp_of(str(value)) or str(value)


def _json(value: Any) -> Any:
    if isinstance(value, (str, bytes)):
        return json.loads(value)
    return value


def like_pattern(search: str) -> str:
    """The pattern of the text search: the text in lower case anywhere, with the characters that
    LIKE reads as its own escaped."""
    escaped = search.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def row_from_record(record: Sequence[Any]) -> Row:
    """A row from a record of COLUMNS, as psycopg returns it (jsonb as Python values, timestamptz
    as datetimes)."""
    (message_id, seq, kind, question_id, graph_id, correlation_id, node, turn, topic, summary,
     message, sent_at, received_at, state, screening, expires_at, updated_at, assigned_to,
     pending_by, pending_at, answered_by, answered_at) = record  # fmt: skip
    return Row(
        id=str(message_id), seq=int(seq), type=str(kind), question_id=question_id,
        graph_id=str(graph_id), correlation_id=str(correlation_id), node=node,
        turn=None if turn is None else int(turn), topic=str(topic), summary=summary,
        message=_json(message) or {}, sent_at=_stamp(sent_at) or "",
        received_at=_stamp(received_at) or "", state=state, screening=screening,
        expires_at=_stamp(expires_at), updated_at=_stamp(updated_at) or "",
        assigned_to=assigned_to, pending_by=pending_by, pending_at=_stamp(pending_at),
        answered_by=_json(answered_by), answered_at=_stamp(answered_at),
    )  # fmt: skip


def comment_from_record(record: Sequence[Any]) -> Comment:
    (comment_id, seq, question_id, author, text, refer_to, created_at, message_id, kind, via,
     received_at) = record  # fmt: skip
    return Comment(id=int(comment_id), seq=int(seq), question_id=str(question_id),
                   author=str(author), text=str(text), refer_to=refer_to,
                   created_at=_stamp(created_at) or "", message_id=message_id, kind=kind,
                   via=via, received_at=_stamp(received_at))  # fmt: skip


def conversation_from_record(record: Sequence[Any]) -> dict[str, Any]:
    """A conversation row of the transcript audit store (the snapshot columns when selected)."""
    names = [name.strip() for name in CONVERSATION_COLUMNS.split(",")]
    if len(record) > len(names):
        names += ["system", "tools"]
    result: dict[str, Any] = {}
    for name, value in zip(names, record, strict=False):
        if name in ("started_at", "updated_at", "ended_at", "expires_at"):
            result[name] = _stamp(value)
        elif name in _COUNTERS:
            result[name] = int(value or 0)
        elif name == "tools":
            result[name] = _json(value)
        else:
            result[name] = value if value is None else str(value)
    return result


def turn_from_record(record: Sequence[Any]) -> dict[str, Any]:
    """A turn row of the transcript audit store: the facts, and the request and the response as
    the model exchanged them."""
    names = [name.strip() for name in TURN_COLUMNS.split(",")]
    result: dict[str, Any] = {}
    for name, value in zip(names, record, strict=False):
        if name in ("started_at", "ended_at"):
            result[name] = _stamp(value)
        elif name == "turn" or name in _COUNTERS:
            result[name] = int(value or 0)
        elif name in ("request", "response", "calls"):
            result[name] = _json(value)
        else:
            result[name] = value if value is None else str(value)
    return result


def insert_parameters(fields: Mapping[str, Any]) -> tuple[Any, ...]:
    """The values of SQL_INSERT for a row's fields, in the statement's order."""
    return (
        fields["id"], fields["type"], fields["question_id"], fields["graph_id"],
        fields["correlation_id"], fields["node"], fields["turn"], fields["topic"],
        fields["summary"], _compact(fields["message"]), fields["sent_at"], fields["received_at"],
        fields["state"], fields["screening"], fields["expires_at"], fields["updated_at"],
        _compact(fields.get("answered_by")), fields.get("answered_at"), fields.get("assigned_to"),
    )  # fmt: skip


def comment_parameters(fields: Mapping[str, Any]) -> tuple[Any, ...]:
    """The values of SQL_COMMENT for a comment's fields, in the statement's order."""
    return (
        fields["question_id"], fields["author"], fields["text"], fields["refer_to"],
        fields["created_at"], fields["message_id"], fields["kind"], fields["via"],
        fields["received_at"],
    )  # fmt: skip


def page_parameters(query: Query) -> tuple[Any, ...]:
    """The values of SQL_PAGE for a query, in the statement's order."""
    pattern = None if query.q is None else like_pattern(query.q)
    return (
        query.state, query.state, query.type, query.type, query.assigned_to, query.assigned_to,
        pattern, pattern, pattern, pattern, pattern,
        query.before_time, query.before_time, query.before_id, query.before_time,
        query.before_id, query.limit,
    )  # fmt: skip


async def _records(connection: Any, sql: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    cursor = await connection.execute(sql, params)
    return list(await cursor.fetchall())


class PostgresInboxStore:
    """The reference store: psycopg 3 over an asynchronous connection pool (the ``postgres``
    extra). It writes the inbox and its comments (schema/postgres.sql) and reads the transcript
    audit tables beside them."""

    name = "postgres"

    def __init__(self, pool: Any, timeout_s: float = 5.0) -> None:
        self._pool = pool  # psycopg_pool.AsyncConnectionPool, or a recording fake in the tests
        self._timeout_s = timeout_s

    async def open(self) -> None:
        """Open the pool and check its first connection. The pool is opened without waiting:
        psycopg_pool closes a pool whose wait gives up, and a closed pool cannot be opened again.
        Opened this way it keeps connecting in the background, and the check of the first
        connection raises without closing it (the transcript audit store's rule). The schema
        that was applied is the version the statements are written for, or a later one: an
        earlier one stops the boot by name, since its first comment would fail on a column."""
        await self._pool.open(wait=False)
        async with self._pool.connection(timeout=self._timeout_s) as connection:
            await connection.execute("SELECT 1")
            found = await _records(connection, SQL_SCHEMA, ())
        version = int(found[0][0]) if found and found[0][0] is not None else 0
        if version < SCHEMA_VERSION:
            raise InboxError(
                f"the inbox's schema is version {version} and this dashboard needs version "
                f"{SCHEMA_VERSION} - apply schema/postgres.sql, which is safe to repeat"
            )

    async def close(self) -> None:
        await self._pool.close()

    async def _read(self, sql: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        async with self._pool.connection() as connection:
            return await _records(connection, sql, params)

    async def _rows(self, sql: str, params: tuple[Any, ...]) -> list[Row]:
        return [row_from_record(record) for record in await self._read(sql, params)]

    async def _write(self, sql: str, params: tuple[Any, ...]) -> list[Row]:
        """One statement as a write: the lock, then the statement, in one transaction."""
        async with self._pool.connection() as connection:
            await connection.execute(SQL_LOCK, (WRITE_LOCK,))
            return [row_from_record(record) for record in await _records(connection, sql, params)]

    async def intake(self, fields: Mapping[str, Any], now: str) -> list[Row]:
        async with self._pool.connection() as connection:
            await connection.execute(SQL_LOCK, (WRITE_LOCK,))
            written = dict(fields)
            if fields["type"] == QUESTION:
                found = await _records(connection, SQL_ANSWER_OF, (fields["id"],))
                answer = (_json(found[0][0]), _stamp(found[0][1]) or "") if found else None
                asked = await _records(connection, SQL_REFERRED, (fields["id"],))
                written = settle_question(fields, answer, now, asked[0][0] if asked else None)
            inserted = await _records(connection, SQL_INSERT, insert_parameters(written))
            if not inserted:
                return []
            row = row_from_record(inserted[0])
            changed = [row]
            if row.type == ANSWER:
                # the earliest answer of the question, which is this one unless another is there
                found = await _records(connection, SQL_ANSWER_OF, (row.question_id,))
                who, at = _compact(_json(found[0][0])), _stamp(found[0][1])
                marked = await _records(connection, SQL_MARK_ANSWERED,
                                        (who, at, now, row.question_id, at, who))
                changed.extend(row_from_record(record) for record in marked)
            return changed

    async def pending(self, question_id: str, who: str, now: str) -> Row | None:
        rows = await self._write(SQL_PENDING, (who, now, now, question_id, now))
        return rows[0] if rows else None

    async def reopen(self, question_id: str, now: str) -> Row | None:
        rows = await self._write(SQL_REOPEN, (now, question_id))
        return rows[0] if rows else None

    async def sweep(self, now: str, pending_before: str) -> list[Row]:
        async with self._pool.connection() as connection:
            await connection.execute(SQL_LOCK, (WRITE_LOCK,))
            reopened = await _records(connection, SQL_SWEEP_PENDING, (now, pending_before))
            lapsed = await _records(connection, SQL_SWEEP_EXPIRED, (now, now))
        return [row_from_record(record) for record in (*reopened, *lapsed)]

    async def comment(self, fields: Mapping[str, Any], now: str) -> Commented:
        async with self._pool.connection() as connection:
            await connection.execute(SQL_LOCK, (WRITE_LOCK,))
            found = await _records(connection, SQL_QUESTION, (fields["question_id"],))
            question = row_from_record(found[0]) if found else None
            held = await _records(connection, SQL_COMMENT_HELD, (fields["message_id"],))
            if held:
                return Commented(comment_from_record(held[0]), question, [])
            written = await _records(connection, SQL_COMMENT, comment_parameters(fields))
            comment = comment_from_record(written[0])
            changes: list[Row | Comment] = [comment]
            if question is not None:
                asked = await _records(connection, SQL_REFERRED, (question.id,))
                named = asked[0][0] if asked else None
                if named is not None and named != question.assigned_to:
                    marked = await _records(connection, SQL_ASSIGN, (named, now, question.id))
                    question = row_from_record(marked[0])
                    changes.append(question)
        return Commented(comment, question, changes)

    async def get(self, message_id: str) -> Row | None:
        rows = await self._rows(SQL_GET, (message_id,))
        return rows[0] if rows else None

    async def detail(self, message_id: str) -> Detail | None:
        async with self._pool.connection() as connection:
            found = await _records(connection, SQL_GET, (message_id,))
            if not found:
                return None
            row = row_from_record(found[0])
            if row.type != QUESTION:
                return Detail(row, None, [], [])
            answer = await _records(connection, SQL_ANSWER_ROW, (message_id,))
            comments = await _records(connection, SQL_COMMENTS, (message_id, DETAIL_LIMIT))
            notifications = await _records(connection, SQL_NOTIFICATIONS,
                                           (message_id, DETAIL_LIMIT))
        return Detail(
            row, row_from_record(answer[0]) if answer else None,
            [comment_from_record(record) for record in comments],
            [row_from_record(record) for record in notifications],
        )  # fmt: skip

    async def page(self, query: Query) -> list[Row]:
        return await self._rows(SQL_PAGE, page_parameters(query))

    async def since(self, seq: int, limit: int) -> tuple[list[Row], list[Comment]]:
        """The two statements run on one snapshot. Read each on its own, a comment that was
        written after a row could be told while the row is not: a reader that continues from the
        comment's sequence would never be told the row."""
        async with self._pool.connection() as connection:
            await connection.execute(SQL_SNAPSHOT)
            rows = await _records(connection, SQL_SINCE, (seq, limit))
            comments = await _records(connection, SQL_COMMENTS_SINCE, (seq, limit))
        return ([row_from_record(record) for record in rows],
                [comment_from_record(record) for record in comments])  # fmt: skip

    async def latest(self) -> int:
        records = await self._read(SQL_LATEST, ())
        return int(records[0][0]) if records and records[0][0] is not None else 0

    async def counts(self) -> dict[str, int]:
        return {str(label): int(count) for label, count in await self._read(SQL_COUNTS, ())}

    async def conversations(self, before: str | None, limit: int, correlation_id: str | None,
                            graph_id: str | None) -> list[dict[str, Any]]:
        records = await self._read(SQL_CONVERSATIONS, (
            before, before, correlation_id, correlation_id, graph_id, graph_id, limit))
        return [conversation_from_record(record) for record in records]

    async def conversation(self, conversation: str) -> dict[str, Any] | None:
        async with self._pool.connection() as connection:
            records = await _records(connection, SQL_CONVERSATION, (conversation,))
            if not records:
                return None
            turns = await _records(connection, SQL_TURNS, (conversation,))
        return {"conversation": conversation_from_record(records[0]),
                "turns": [turn_from_record(turn) for turn in turns]}  # fmt: skip


def postgres_store(settings: Settings) -> PostgresInboxStore:
    """The pool from the inbox.postgres.* keys; nothing connects until open()."""
    if any(importlib.util.find_spec(name) is None for name in ("psycopg", "psycopg_pool")):
        raise InboxError(MISSING_POSTGRES)
    from psycopg_pool import AsyncConnectionPool  # the [postgres] extra; checked above

    pool = AsyncConnectionPool(kwargs=dict(settings.postgres), min_size=1, max_size=4,
                               open=False, timeout=settings.postgres_timeout_s)  # fmt: skip
    return PostgresInboxStore(pool, settings.postgres_timeout_s)


def failure(exc: BaseException) -> str:
    """A failure as a log may carry it: the type and the database's SQLSTATE, never a message
    that could quote a row (the transcript audit store's rule)."""
    name = type(exc).__name__
    state = getattr(exc, "sqlstate", None)
    return f"{name} sqlstate={state}" if state else name


# --- the wake-ups, the feed and the sweep -----------------------------------------------------

Change = Row | Comment


class Wakeups:
    """Every connected device holds a queue; a change goes to all of them. ``close`` ends every
    stream (``None`` on the queue) when the application stops, so the host can close its
    connections."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[Change | None]] = set()
        self.closing = False

    def subscribe(self) -> asyncio.Queue[Change | None]:
        queue: asyncio.Queue[Change | None] = asyncio.Queue()
        self._queues.add(queue)
        if self.closing:
            queue.put_nowait(None)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Change | None]) -> None:
        self._queues.discard(queue)

    def publish(self, changes: Sequence[Change]) -> None:
        for queue in self._queues:
            for change in changes:
                queue.put_nowait(change)

    def close(self) -> None:
        """The application is stopping: every connected device's stream ends now, and a stream
        opened from here on ends at once; the devices reconnect to the next instance."""
        self.closing = True
        for queue in self._queues:
            queue.put_nowait(None)

    @property
    def connected(self) -> int:
        return len(self._queues)


class Feed:
    """The inbox's changes, read by their sequence and handed to the connected devices: a poll
    every ``inbox.poll`` - another instance may have written - and a wake-up from this instance's
    own writes, whichever comes first."""

    def __init__(self) -> None:
        self.cursor = 0
        self._kick: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    def kick(self) -> None:
        if self._kick is not None:
            self._kick.set()

    async def poll_once(self) -> list[Change]:
        """Read what changed since the cursor, tell every device, move the cursor; a store that
        cannot be read is logged by type and the next poll retries."""
        told: list[Change] = []
        while True:
            try:
                rows, comments = await store().since(self.cursor, LIST_LIMIT_MAX)
            except Exception as exc:  # noqa: BLE001
                # the store may be down; the next poll retries
                log.warning("The feed could not read the inbox - %s", failure(exc))
                return told
            changes = changes_after(rows, comments, self.cursor, LIST_LIMIT_MAX)
            if changes:
                self.cursor = changes[-1].seq
                _wakeups.publish(changes)
                told.extend(changes)
            if len(changes) < LIST_LIMIT_MAX:
                return told

    async def _run(self, poll_ms: int) -> None:
        kick = self._kick = asyncio.Event()
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(kick.wait(), poll_ms / 1000)
            kick.clear()
            await self.poll_once()

    def start(self, poll_ms: int) -> None:
        if self._task is None:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._run(poll_ms), name="inbox-feed")

    async def stop(self) -> None:
        task, self._task, self._kick = self._task, None, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()


_store: InboxStore | None = None
_wakeups = Wakeups()
_feed = Feed()
_http: aiohttp.ClientSession | None = None
_sweeper: asyncio.Task[None] | None = None
_streams: set[asyncio.Task[None]] = set()


def store() -> InboxStore:
    global _store
    current = _store
    if current is None:
        current = MemoryInboxStore()
        _store = current
    return current


def _session() -> aiohttp.ClientSession:
    global _http
    session = _http
    if session is None or session.closed:
        session = aiohttp.ClientSession()
        _http = session
    return session


async def sweep_once(settings: Settings) -> list[Row]:
    """One sweep: a question that has been pending for longer than ``inbox.pending.timeout`` is
    open again, and an open question past its expiry is expired. A store that cannot be written
    is logged by type and the next sweep retries."""
    moment = datetime.now(UTC)
    pending_before = utc_stamp(moment - timedelta(milliseconds=settings.pending_timeout_ms))
    try:
        changed = await store().sweep(utc_stamp(moment), pending_before)
    except Exception as exc:  # noqa: BLE001
        # the store may be down; the next sweep retries
        log.warning("The sweep could not write the inbox - %s", failure(exc))
        return []
    if changed:
        _feed.kick()
    return changed


async def _sweep_forever(settings: Settings) -> None:
    while True:
        await asyncio.sleep(settings.sweep_ms / 1000)
        await sweep_once(settings)


# --- the intake and the health ----------------------------------------------------------------


def _in_a_line(text: str) -> str:
    """A reason as a log line may carry it: a JSON string, so a line break in a text that a
    message supplied stays inside the quotes, and no more than a line holds."""
    return json.dumps(text[:200], ensure_ascii=False)


@preload(route=INTAKE_ROUTE, instances=INSTANCES, private=True)
async def intake(_headers: dict[str, str], body: Body) -> Any:
    """Take a record of the question topic or the notify topic from the Kafka flow adapter: the
    dataset an engine's flow receives, whose ``body`` is the message and whose ``metadata`` names
    the topic. An accepted message is written - a question, an answer or a notification as a
    row, a comment with its question - and the feed is woken; a type this version does not read
    is ignored; a message that is refused answers 400 with the reason, which the adapter's
    retries end in the binding's dead-letter topic."""
    dataset = body if isinstance(body, Mapping) else {}
    message = dataset.get("body")
    metadata = dataset.get("metadata")
    topic = metadata.get("topic") if isinstance(metadata, Mapping) else None
    verdict, reason = check_message(message)
    if verdict == "ignore":
        log.info("Intake ignored a message of a type that this version does not read")
        return {"accepted": False}
    if verdict == "refuse" or not isinstance(message, Mapping):
        log.warning("Intake refused a message - %s", _in_a_line(reason or ""))
        raise _bad(reason or "the message is not a JSON object")
    kind = str(message["type"])
    now = now_stamp()
    try:
        if kind == COMMENT:
            fields = comment_fields(message, now)
        else:
            fields = row_fields(message, topic if isinstance(topic, str) else "", now)
    except AppException as refused:
        log.warning("Intake refused a %s - %s", kind, _in_a_line(refused.message))
        raise
    changed: Sequence[Change]
    try:
        if kind == COMMENT:
            changed = (await store().comment(fields, now)).changes
        else:
            changed = await store().intake(fields, now)
    except Exception as exc:  # noqa: BLE001
        # the adapter retries, and its dead-letter topic keeps what the retries do not write
        log.warning("Intake could not write the inbox - %s", failure(exc))
        raise AppException(503, _INBOX_UNAVAILABLE) from None
    message_id = str(message["id"])
    if changed:
        _feed.kick()
        log.info("Intake took %s %s of graph %s", kind, message_id,
                 _in_a_line(str(message["graph_id"])))  # fmt: skip
    return {"accepted": True, "type": kind, "id": message_id, "changed": len(changed)}


@preload(route=HEALTH_ROUTE, instances=5, private=True)
async def inbox_health(headers: dict[str, str], _body: Body) -> Any:
    settings = current_settings()
    if headers.get("type") == "info":
        try:
            counts: dict[str, Any] = dict(await store().counts())
        except Exception as exc:  # noqa: BLE001
            # health reports a store it cannot read by type
            counts = {"error": failure(exc)}
        # a cursor past MAX_WHOLE is told in its digits, as text: the Node.js twin's host renders
        # this map and renders no number that large, so both packs tell the same
        cursor = _feed.cursor
        return {
            "service": INTAKE_ROUTE, "href": "http://127.0.0.1", "store": store().name,
            "rows": counts, "feed": cursor if cursor <= MAX_WHOLE else str(cursor),
            "connected": _wakeups.connected, "auth": settings.auth,
        }  # fmt: skip
    try:
        await store().latest()
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read takes the application out of service, by its type
        raise AppException(503, f"the inbox cannot be read - {failure(exc)}") from None
    return "inbox.intake is running fine"


# --- identity ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Identity:
    who: str
    via: str


def _bearer(request: AsyncHttpRequest) -> str | None:
    scheme, _, token = (request.header("authorization") or "").partition(" ")
    token = _trimmed(token)
    return token if scheme.lower() == "bearer" and token else None


class OAuth2Verifier:
    """An OAuth 2.0 access token validated against the issuer's published keys."""

    def __init__(self, issuer: str, audience: str, jwks_url: str) -> None:
        self.issuer = issuer
        self.audience = audience
        self.jwks_url = jwks_url
        self._keys: list[dict[str, Any]] = []

    @staticmethod
    async def _fetch_json(url: str) -> Any:
        async with _session().get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
            if response.status != 200:
                raise ReplyError(503, f"the issuer's keys are not reachable - {response.status}")
            return await response.json(content_type=None)

    async def _load_keys(self) -> list[dict[str, Any]]:
        url = self.jwks_url
        if not url:
            discovery = await self._fetch_json(f"{self.issuer}/.well-known/openid-configuration")
            url = str(discovery.get("jwks_uri", "")) if isinstance(discovery, dict) else ""
            if not url:
                raise ReplyError(503, "the issuer publishes no jwks_uri")
            self.jwks_url = url
        document = await self._fetch_json(url)
        keys = document.get("keys") if isinstance(document, dict) else None
        if not isinstance(keys, list):
            raise ReplyError(503, "the issuer's JWKS document carries no keys")
        self._keys = [key for key in keys if isinstance(key, dict)]
        return self._keys

    async def verify(self, token: str) -> dict[str, Any]:
        if jwt is None:  # pragma: no cover - the boot refuses oauth2 without PyJWT
            raise ReplyError(503, "PyJWT is not installed")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            reason = type(exc).__name__
            raise ReplyError(401, f"the access token was not accepted - {reason}") from exc
        kid = header.get("kid")
        alg = header.get("alg")
        keys = self._keys or await self._load_keys()
        chosen = next((key for key in keys if kid is None or key.get("kid") == kid), None)
        if chosen is None:
            keys = await self._load_keys()
            chosen = next((key for key in keys if kid is None or key.get("kid") == kid), None)
        if chosen is None:
            raise ReplyError(401, "the access token was not accepted - unknown key")
        algorithms = [alg] if alg in JWT_ALGORITHMS else list(JWT_ALGORITHMS)
        try:
            key = jwt.PyJWK(chosen, algorithm=None if chosen.get("alg") else algorithms[0]).key
            return jwt.decode(
                token, key=key, algorithms=algorithms, audience=self.audience or None,
                issuer=self.issuer or None,
                options={"require": ["exp"], "verify_aud": bool(self.audience)},
            )  # fmt: skip
        except jwt.PyJWTError as exc:
            reason = type(exc).__name__
            raise ReplyError(401, f"the access token was not accepted - {reason}") from exc


_verifier: OAuth2Verifier | None = None


def _oauth2(settings: Settings) -> OAuth2Verifier:
    global _verifier
    verifier = _verifier
    if (
        verifier is None
        or verifier.issuer != settings.oauth2_issuer
        or verifier.audience != settings.oauth2_audience
        or (settings.oauth2_jwks_url and verifier.jwks_url != settings.oauth2_jwks_url)
    ):
        verifier = OAuth2Verifier(
            settings.oauth2_issuer, settings.oauth2_audience, settings.oauth2_jwks_url
        )
        _verifier = verifier
    return verifier


def _named(request: AsyncHttpRequest) -> str:
    """The name a page gives its user by in development: the ``X-Inbox-User`` header, cut to the
    length of a name, and ``anonymous`` without one."""
    return _trimmed(request.header(USER_HEADER) or "")[:NAME_MAX] or ANONYMOUS


async def identify(request: AsyncHttpRequest, settings: Settings) -> Identity:
    """Who is at the page: nobody is asked in development - the name the page offers is taken as
    given - or a validated access token, which a page obtains by Authorization Code with PKCE."""
    if settings.auth == "none":
        return Identity(_named(request), "none")
    bearer = _bearer(request)
    if not bearer:
        raise ReplyError(401, "sign-in required - a bearer access token")
    claims = await _oauth2(settings).verify(bearer)
    who = claims.get("preferred_username") or claims.get("email") or claims.get("sub")
    if not who:
        raise ReplyError(401, "the access token names nobody")
    return Identity(str(who), "oauth2")


def _request(body: Any) -> AsyncHttpRequest:
    """The request a function was called with: the engines' request map, from this file's
    ``rest.yaml`` or from an engine that relays the call."""
    return AsyncHttpRequest(body if isinstance(body, Mapping) else None)


@preload(route=IDENTITY_ROUTE, instances=INSTANCES, private=True)
async def inbox_identity(_headers: dict[str, str], body: Body) -> Any:
    """The identity function: ``true`` with who is at the page in the ``who`` header, or the
    refusal the page sees. It is the authentication function of the ``rest.yaml`` entries and
    what every function of the API asks. A field installation registers its own function under
    this route to integrate its identity provider."""
    try:
        identity = await identify(_request(body), current_settings())
    except ReplyError as exc:
        raise AppException(exc.status, exc.message) from exc
    verdict = EventEnvelope().set_body(True)
    return verdict.set_header(SESSION_WHO, identity.who).set_header(SESSION_VIA, identity.via)


async def person(request: AsyncHttpRequest) -> Identity:
    """Who makes a call of the API, asked of the identity function with the request as it came.
    A function asks for itself and does not read the request's session map: an engine that relays
    a call does not pass this file's ``rest.yaml``, and a caller of the event endpoint writes
    that map itself."""
    post_office = PostOffice(registry=default_registry)
    verdict = await post_office.request(IDENTITY_ROUTE, request.to_map(), timeout_ms=10_000)
    if verdict.has_error():
        message = verdict.body if isinstance(verdict.body, str) else "Unauthorized"
        raise AppException(verdict.get_status(), message)
    who = verdict.headers.get(SESSION_WHO)
    if verdict.body is not True or not who:
        raise AppException(401, "Unauthorized")
    return Identity(_trimmed(who)[:NAME_MAX], verdict.headers.get(SESSION_VIA) or "")


# --- the API ----------------------------------------------------------------------------------


def _json_reply(body: Any, status: int = 200) -> EventEnvelope:
    """A JSON reply as a page reads it: serialized here, so a null stays a null - the engines'
    renderer would leave it out - under its content type."""
    reply = EventEnvelope().set_status(status).set_header("content-type", _APPLICATION_JSON)
    return reply.set_body(json.dumps(body))


def ui_config(settings: Settings) -> dict[str, Any]:
    """What a page needs before it signs in: the mode, the title and, under oauth2, the issuer,
    the public client id, the scopes and the audience - no secret, since a public client has
    none."""
    config: dict[str, Any] = {"auth": settings.auth, "title": settings.title}
    if settings.auth == "oauth2":
        config["oauth2"] = {
            "issuer": settings.oauth2_issuer, "client_id": settings.oauth2_client_id,
            "scopes": settings.oauth2_scopes, "audience": settings.oauth2_audience,
        }  # fmt: skip
    return config


@preload(route=CONFIG_ROUTE, instances=INSTANCES)
async def inbox_config(_headers: dict[str, str], _body: Body) -> Any:
    """``GET /api/inbox/config``: the sign-in mode and the title - open, it holds no secret."""
    return _json_reply(ui_config(current_settings()))


def _unavailable(what: str, exc: BaseException, message: str = _INBOX_UNAVAILABLE) -> AppException:
    log.warning("%s - %s", what, failure(exc))
    return AppException(503, message)


@preload(route=MESSAGES_ROUTE, instances=INSTANCES)
async def inbox_messages(_headers: dict[str, str], body: Body) -> Any:
    """``GET /api/inbox/messages``: a page of messages, newest first, with ``state``, ``type``,
    ``assigned_to``, ``q``, ``before`` and ``limit``; or, with ``since``, every row and comment
    that changed after that cursor of the change sequence, oldest change first - the replay a
    reconnecting device calls before it listens."""
    request = _request(body)
    await person(request)
    query = messages_query({
        name: request.query_parameter(name) for name in request.query_parameters_map
    })
    try:
        if query.since is not None:
            rows, comments = await store().since(query.since, query.limit)
            return _json_reply(replay_of(rows, comments, query.since, query.limit))
        return _json_reply(page_of(await store().page(query), query.limit))
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read is a 503 by type
        raise _unavailable("The inbox could not be read", exc) from None


@preload(route=MESSAGE_ROUTE, instances=INSTANCES)
async def inbox_message(_headers: dict[str, str], body: Body) -> Any:
    """``GET /api/inbox/messages/{id}``: one message and, for a question, its answer, its
    comments and the notifications that follow it."""
    request = _request(body)
    await person(request)
    message_id = message_id_of(request.path_parameter("id"))
    try:
        found = await store().detail(message_id)
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read is a 503 by type
        raise _unavailable("The inbox could not be read", exc) from None
    if found is None:
        raise AppException(404, f"message {message_id} is not in the inbox")
    return _json_reply(found.public())


def _frame(change: Change) -> tuple[str, str]:
    """A change as an event of the stream: its name and its data, serialized here, so a null
    stays a null."""
    return ("message" if isinstance(change, Row) else "comment"), json.dumps(change.public())


def look_seconds(ping_ms: int) -> float:
    """How often a quiet stream looks for its device: at the host's keep-alive interval, and
    every 30 seconds when the host sends none or the interval is longer than a timer holds."""
    return ping_ms / 1000 if 0 < ping_ms <= MAX_TIMER_MS else 30.0


async def _replay(out: EventStreamWriter, since: int) -> int:
    """Write every change after the cursor, a page at a time, and return the cursor reached."""
    while out.connected:
        rows, comments = await store().since(since, LIST_LIMIT_MAX)
        changes = changes_after(rows, comments, since, LIST_LIMIT_MAX)
        for change in changes:
            out.write_named(*_frame(change))
            since = change.seq
        if len(changes) < LIST_LIMIT_MAX:
            break
    return since


async def _follow(out: EventStreamWriter, since: int) -> None:
    """One device's stream: the changes since its cursor first, then every change the feed finds,
    until the device leaves or the application stops; the edge sends the keep-alive comments
    while nothing changes."""
    queue = _wakeups.subscribe()
    check_seconds = look_seconds(keep_alive_ms())
    try:
        since = await _replay(out, since)
        while out.connected:
            try:
                change = await asyncio.wait_for(queue.get(), check_seconds)
            except TimeoutError:
                continue
            if change is None:
                out.close()  # the application is stopping; the device reconnects
                break
            if change.seq > since and out.connected:
                out.write_named(*_frame(change))
                since = change.seq
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read ends the stream; the device reconnects
        log.warning("The stream could not read the inbox - %s", failure(exc))
        out.fail(AppException(503, _INBOX_UNAVAILABLE))
    finally:
        _wakeups.unsubscribe(queue)


@preload(route=EVENTS_ROUTE, instances=INSTANCES, interceptor=True)
async def inbox_events(_headers: dict[str, str], event: EventEnvelope) -> None:
    """``GET /api/inbox/events`` (a streaming entry): the stream a connected device holds, a
    ``message`` event for a changed row and a ``comment`` event for a comment, each with its
    ``seq``. The first event is ``ready`` with the cursor the stream starts from: the device's
    own (``Last-Event-ID`` or ``since``), else the newest change of the inbox - so a page that
    opens the stream and then reads the list misses no change, and holds a cursor to come back
    with before anything has changed. The head goes out at once, with a day's idle allowance;
    the changes after the cursor and every later one follow from a task of their own, so the
    function's workers are never held by the devices."""
    request = _request(event.body)
    await person(request)
    since = stream_cursor(request.header("last-event-id"), request.query_parameter("since"))
    if since is None:
        try:
            since = await store().latest()
        except Exception as exc:  # noqa: BLE001
            # a store that cannot be read is a 503 by type, before the stream opens
            raise _unavailable("The stream could not read the inbox", exc) from None
    out = EventStreamWriter.from_request(event)
    out.first(200, "text/event-stream", ttl_seconds=STREAM_IDLE_SECONDS)
    out.write_named(READY_EVENT, json.dumps({"seq": since}))
    task = asyncio.get_running_loop().create_task(_follow(out, since), name="inbox-stream")
    _streams.add(task)
    task.add_done_callback(_streams.discard)


async def _send(method: str, url: str, headers: Mapping[str, str], body: Mapping[str, Any],
                settings: Settings) -> tuple[int, Any]:
    """Send a reply to a resume link and return the status and the body of the answer; 502 when
    there is none. A redirect is not followed: the token goes to the URL the question names."""
    timeout = aiohttp.ClientTimeout(total=settings.reply_timeout_ms / 1000)
    try:
        async with _session().request(method, url, json=dict(body), headers=dict(headers),
                                      timeout=timeout, allow_redirects=False) as response:
            text = await response.text()
            try:
                parsed: Any = json.loads(text) if text else None
            except ValueError:
                parsed = {"text": text[:500]}
            return response.status, parsed
    except (TimeoutError, aiohttp.ClientError) as exc:
        reason = f"the resume link did not answer - {type(exc).__name__}"
        return 502, {"type": "error", "status": 502, "message": reason}


def _refuse_answer(row: Row, now: str) -> None:
    """Why a message cannot be answered now - or nothing, for an open question in time."""
    if row.type != QUESTION:
        raise AppException(409, f"message {row.id} is no question - nothing to answer")
    if row.state == ANSWERED:
        raise AppException(409, "the question is answered")
    if row.state == PENDING:
        raise AppException(409, "an answer to the question is pending")
    if row.state == EXPIRED or expired(row.expires_at, now):
        raise AppException(410, "the question has expired")


@preload(route=ANSWER_ROUTE, instances=INSTANCES)
async def inbox_answer(_headers: dict[str, str], body: Body) -> Any:
    """``POST /api/inbox/messages/{id}/answer`` with ``{answers}``: the answers go to the
    question's resume link with the signed-in person as ``answered_by``, and the question is
    ``pending`` until its answer message arrives. A reply that the engine does not accept
    returns the question to ``open``. The caller gets the row as it then stands and the engine's
    outcome - its status and its body, which carries the reason of a refusal."""
    settings = current_settings()
    request = _request(body)
    identity = await person(request)
    answers = answers_of(request.body)
    message_id = message_id_of(request.path_parameter("id"))
    now = now_stamp()
    try:
        row = await store().get(message_id)
        if row is None:
            raise AppException(404, f"message {message_id} is not in the inbox")
        _refuse_answer(row, now)
        try:
            method, url, headers, payload = reply_request(row.message, answers, identity.who)
        except ReplyError as exc:
            raise AppException(exc.status, exc.message) from exc
        claimed = await store().pending(message_id, identity.who, now)
    except AppException:
        raise
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read or written is a 503 by type
        raise _unavailable("The inbox could not be written", exc) from None
    if claimed is None:
        raise AppException(409, "the question is not open any more")
    _feed.kick()
    status, answer = await _send(method, url, headers, payload, settings)
    shown = claimed
    if not 200 <= status < 300:
        try:
            shown = await store().reopen(message_id, now_stamp()) or claimed
        except Exception as exc:  # noqa: BLE001
            # the sweep returns the question to open when this write could not
            log.warning("The inbox could not reopen a question - %s", failure(exc))
        _feed.kick()
    log.info("Question %s answer sent - the resume link answered %d, the question is %s",
             message_id, status, shown.state)  # fmt: skip
    return _json_reply({"message": shown.public(), "outcome": {"status": status, "body": answer}})


async def publish_comment(message: Mapping[str, Any], topic: str) -> None:
    """Hand a comment to the pack's Kafka extension for the notify topic, with the record headers
    of the protocol - the type, the version and the graph. The extension answers when the broker
    has taken the record; an AppException(503) when it has not, logged by the status or the type
    of the failure and never by the comment."""
    headers = {"topic": topic, "type": COMMENT, "spec": SPEC,
               "graph_id": str(message["graph_id"])}  # fmt: skip
    post_office = PostOffice(registry=default_registry)
    try:
        taken = await post_office.request(PUBLISH_ROUTE, dict(message), headers=headers,
                                          timeout_ms=PUBLISH_TIMEOUT_MS)  # fmt: skip
    except Exception as exc:  # noqa: BLE001
        # the publisher could not be asked: nothing was published as far as this call knows
        log.warning("A comment could not be published - %s", failure(exc))
        raise AppException(503, _NOT_PUBLISHED) from None
    if taken.has_error():
        log.warning("A comment could not be published - the publisher answered %d",
                    taken.get_status())  # fmt: skip
        raise AppException(503, _NOT_PUBLISHED)


# what publishes a comment that was written here: the function above once the Kafka extension is
# adopted, and nothing in an application that reads no topic - its comments stay in it
_publisher: Callable[[Mapping[str, Any], str], Awaitable[None]] | None = None


@preload(route=COMMENT_ROUTE, instances=INSTANCES)
async def inbox_comment(_headers: dict[str, str], body: Body) -> Any:
    """``POST /api/inbox/messages/{id}/comments`` with ``{text, refer_to}``: a comment on a
    question by the signed-in person. It is published to the notify topic as the protocol's
    comment message, so that every gateway shows it, and kept here under the message's id once
    the broker has taken it: the comment that comes back from the topic changes nothing. A
    ``refer_to`` asks that one to follow up: the question is assigned to them, and whoever may
    answer it may still answer it. A 503 says that the comment was not kept here; when the
    broker took it, it arrives from the topic."""
    settings = current_settings()
    request = _request(body)
    identity = await person(request)
    text, refer_to = comment_of(request.body)
    message_id = message_id_of(request.path_parameter("id"))
    try:
        question = await store().get(message_id)
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read is a 503 by type
        raise _unavailable("The inbox could not be read", exc) from None
    if question is None or question.type != QUESTION:
        raise AppException(404, f"question {message_id} is not in the inbox")
    now = now_stamp()
    message = comment_message(question, text, refer_to, identity.who, uuid.uuid4().hex, now)
    publisher = _publisher
    if publisher is not None:
        await publisher(message, settings.comment_topic)
    try:
        written = await store().comment(comment_fields(message, now), now)
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be written is a 503 by type; the intake keeps what was published
        raise _unavailable("The inbox could not be written", exc) from None
    _feed.kick()
    log.info("Question %s gained a comment", message_id)
    shown = written.question or question
    return _json_reply({"comment": written.comment.public(), "message": shown.public()}, 201)


@preload(route=TRANSCRIPTS_ROUTE, instances=INSTANCES)
async def inbox_transcripts(_headers: dict[str, str], body: Body) -> Any:
    """``GET /api/inbox/transcripts?before=<iso>&limit=<n>&correlation_id=&graph_id=``: the
    conversations of the transcript audit store, newest first, and the instant to continue
    from."""
    request = _request(body)
    await person(request)
    before = request.query_parameter("before") or None
    if before is not None:
        before = stamp_of(before)
        if before is None:
            raise _bad("before must be an ISO-8601 time")
    limit = page_size(request.query_parameter("limit"), TRANSCRIPTS_LIMIT, TRANSCRIPTS_LIMIT_MAX)
    if limit is None:
        raise _bad("limit must be a whole number")
    try:
        rows = await store().conversations(
            before, limit, request.query_parameter("correlation_id") or None,
            request.query_parameter("graph_id") or None,
        )  # fmt: skip
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read is a 503 by type
        raise _unavailable("The transcripts could not be read", exc,
                           _TRANSCRIPTS_UNAVAILABLE) from None  # fmt: skip
    oldest = rows[-1]["started_at"] if rows else None
    return _json_reply({"conversations": rows, "next": oldest, "more": len(rows) >= limit})


@preload(route=TRANSCRIPT_ROUTE, instances=INSTANCES)
async def inbox_transcript(_headers: dict[str, str], body: Body) -> Any:
    """``GET /api/inbox/transcripts/{conversation}``: one conversation of the transcript audit
    store with its turns, as the model exchanged them."""
    request = _request(body)
    await person(request)
    conversation = request.path_parameter("conversation") or ""
    if not MESSAGE_ID.fullmatch(conversation):
        raise _bad("a conversation is 32 hexadecimal characters")
    try:
        found = await store().conversation(conversation)
    except Exception as exc:  # noqa: BLE001
        # a store that cannot be read is a 503 by type
        raise _unavailable("The transcript could not be read", exc,
                           _TRANSCRIPTS_UNAVAILABLE) from None  # fmt: skip
    if found is None:
        raise AppException(404, f"conversation {conversation} is not in the audit store")
    return _json_reply(found)


# --- boot -------------------------------------------------------------------------------------


def adopt_kafka(config: AppConfig) -> bool:
    """Adopt the pack's Kafka extension when the configuration names an adapter file: import
    ``minimalist_kafka`` from next to this file, or from the extension's own folder beside this
    one. False - and nothing is imported - when no adapter file is named."""
    if not _text(config, ADAPTER):
        return False
    if importlib.util.find_spec("minimalist_kafka") is None:
        sibling = Path(__file__).resolve().parent.parent / "minimalist-kafka"
        if (sibling / "minimalist_kafka.py").is_file():
            sys.path.insert(0, str(sibling))
    importlib.import_module("minimalist_kafka")
    return True


async def boot() -> None:
    """Load the settings and open the store inside the serving loop, before the first request; a
    configuration the application cannot start with, or a database that does not answer, stops
    it by name. The feed starts at the inbox's newest sequence and follows from there."""
    global _store, _sweeper
    settings = configure()
    if settings.store == "postgres":
        _store = postgres_store(settings)
    else:
        _store = MemoryInboxStore()
        log.warning("The inbox is in memory - it is empty again after a restart and holds no "
                    "transcripts; set %s=postgres to keep it", STORE)  # fmt: skip
    try:
        await _store.open()
        _feed.cursor = await _store.latest()
    except InboxError:
        raise
    except Exception as exc:
        raise InboxError(f"the {settings.store} store could not open - {failure(exc)}") from exc
    _feed.start(settings.poll_ms)
    _sweeper = asyncio.get_running_loop().create_task(_sweep_forever(settings), name="inbox-sweep")
    if not _text(app_config(), ADAPTER):
        log.warning("%s names no adapter file - nothing reaches %s, and a comment that is written "
                    "here is not published", ADAPTER, INTAKE_ROUTE)  # fmt: skip
    comments = "kept here" if _publisher is None else f"published to {settings.comment_topic}"
    log.info("inbox-dashboard ready - store %s (feed from %d), stream %s, poll %d ms, sweep %d ms, "
             "auth %s, comments %s", _store.name, _feed.cursor, EVENTS_PATH, settings.poll_ms,
             settings.sweep_ms, settings.auth, comments)  # fmt: skip


async def close_streams() -> None:  # NOSONAR - async by contract: the platform awaits it
    """The application is stopping (``Platform.on_shutdown``): end every connected device's
    stream, so the host can close its connections; a device reconnects to the next instance from
    its last sequence and misses nothing."""
    _wakeups.close()


async def shutdown() -> None:
    global _http, _sweeper
    for task in _streams:
        task.cancel()
    sweeper, _sweeper = _sweeper, None
    if sweeper is not None:
        sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper
    await _feed.stop()
    if _store is not None:
        await _store.close()
    if _http is not None and not _http.closed:
        await _http.close()
    _http = None


def _attach() -> None:
    # the platform runs its start-up hooks in the order they were registered, and the Kafka
    # extension registers its own when it is imported: the store is open before a consumer starts
    global _publisher
    platform.on_startup(boot)
    platform.on_shutdown(close_streams)
    platform.on_cleanup(shutdown)
    if adopt_kafka(app_config()):
        _publisher = publish_comment


def _main(_argv: list[str]) -> int:
    # -Dkey=value arguments belong to the configuration, which reads them from sys.argv itself
    _attach()
    platform.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
else:
    # loaded by mercury-serve: the boot runs inside the serving loop, before the first request
    _attach()
