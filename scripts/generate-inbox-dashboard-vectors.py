"""Write tests/vectors/inbox-dashboard-vectors.json, the contract file of the packs' Inbox
dashboard, which mercury-nodejs holds byte for byte.

The cases below are the inputs, written by hand. The expected values are computed here by the
Python extension (extensions/inbox-dashboard/inbox_dashboard.py), so the file is read after every
change: a value that changes is a change of the contract in both packs. What a consumer does with
a message - accept, ignore, refuse - is the engines' rule, and its cases are the ``consume``
section of tests/vectors/ask-person-protocol-vectors.json, the engines' file.

    .venv/bin/python scripts/generate-inbox-dashboard-vectors.py          write the file
    .venv/bin/python scripts/generate-inbox-dashboard-vectors.py --check  compare, exit 1 on a difference
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "extensions" / "inbox-dashboard" / "inbox_dashboard.py"
VECTORS = ROOT / "tests" / "vectors" / "inbox-dashboard-vectors.json"

sys.path.insert(0, str(ROOT / "src"))
from mercury_composable import AppConfig, AppException

_spec = importlib.util.spec_from_file_location("inbox_dashboard_for_vectors", MODULE)
assert _spec is not None and _spec.loader is not None
inbox: Any = importlib.util.module_from_spec(_spec)
sys.modules["inbox_dashboard_for_vectors"] = inbox
_spec.loader.exec_module(inbox)

DESCRIPTION = (
    "The shared vectors of the packs' Inbox dashboard (RFC-0022 in mercury-composable, section 12 "
    "of draft-design-specs/ask-a-person-protocol.md): the pure half of extensions/inbox-dashboard, "
    "run by mercury-python and mercury-nodejs against the same file. intake_cases: a message as "
    "it was read from a topic, the topic and the instant give the row the inbox writes (every "
    "field but the change sequence and the message itself, which is kept as it came) - for a "
    "comment, the comment it keeps, every field but its number and its change sequence - or "
    "ignored for a type this version does not read, or the status and the exact error that "
    "refuses it. state_cases: steps on an empty memory store - intake, pending, reopen, sweep, "
    "comment (a comment message, one written here or one of another gateway) - each with the "
    "changes it returns ([kind, id, state] in order, null when the step returns nothing, and "
    "none for a comment the inbox holds), then the rows as they stand, the comments, and for "
    "the questions named in detail what one message shows. reply_cases: the request that "
    "answers a question, from its message, the answers and who answers - or the status and the "
    "error. comment_message_cases: a question as it was read, a person's text, whom it asks to "
    "follow up, who writes, a message id and the instant give the comment that is published, "
    "and what the inbox keeps it as. answers_cases and "
    "comment_cases: the body of the answer call and of the comment call. query_cases: the "
    "parameters of GET /api/inbox/messages as a request wrote them give what is asked for, or "
    "the 400. page_cases: rows and queries give the ids of a page in order, the cursor of the "
    "older page and whether there may be more. replay_cases: rows and comments by their change "
    "sequence, a cursor and a page size give the replay. cursor_cases: where a device's stream "
    "starts, as text - null for a device that names no cursor, whose stream starts at the "
    "present. page_size_cases, time_cases, text_cases and id_cases: a page size, a time, "
    "the white space around a text and a message id, read by the one rule of both packs. "
    "like_cases: the pattern of the text search in the reference store. expired_cases: whether "
    "an expiry has passed at an instant. settings_cases: configuration values give the settings "
    "named - the store's connection by the names of the configuration, without its password - "
    "or the exact error that stops the start. A length is counted in Unicode code points."
)

QID = "7f3a9c2e5b1d4f60a8c3e7d2b9f41a06"
# comment messages: the first is the one of the engines' file
CID = "3d9c1b7e2a5f48c06e1d4b8a9f0c7e25"
CID2 = "8e1f4a7b0c3d4e69b2a5c8d1e4f70a36"
CID3 = "8e1f4a7b0c3d4e69b2a5c8d1e4f70a37"
CID4 = "b7a6c5d4e3f2401f9e8d7c6b5a493827"
AID = "c41d07b2a9e84f13b6d5a0e7f2c98b14"
NID = "5a2b8c7d1e0f4936a7b8c9d0e1f2a3b4"
QID2 = "0123456789abcdef0123456789abcdef"
AID2 = "fedcba9876543210fedcba9876543210"
NOW = "2026-12-22T07:31:00.000Z"
SPEC = "ask-person/1"
JANE = "jane.doe"
SAM = "sam.lee"
AT_SEVEN = "2026-12-22T07:00:00.000Z"
AT_HALF_PAST = "2026-12-22T07:30:00.000Z"
EXPIRY = "2026-12-24T07:30:20.000Z"
K_STORE = "inbox.store"
K_AUTH = "inbox.auth"
K_PORT = "inbox.postgres.port"
K_SSL = "inbox.postgres.ssl"
K_TIMEOUT = "inbox.postgres.timeout.ms"
K_POLL = "inbox.poll"
K_SWEEP = "inbox.sweep"
K_PENDING = "inbox.pending.timeout"

RESUME: dict[str, Any] = {
    "method": "POST",
    "url": "https://graphs.example.com/api/graph/contract-review",
    "headers": {"X-Correlation-Id": "contract101", "X-Resume-Token": "v1.token-placeholder"},
}
QUESTION: dict[str, Any] = {
    "spec": SPEC, "type": "question", "id": QID, "time": "2026-12-22T07:30:20.001Z",
    "graph_id": "contract-review", "correlation_id": "contract101", "node": "ask", "turn": 2,
    "description": "Contract review: a clause needs the owner's decision",
    "summary": "Clause 14 differs from the template",
    "details": "The supplier's draft limits liability to the contract value.",
    "items": [
        {"id": "a1", "kind": "choice", "prompt": "Which wording applies?",
         "options": [{"value": "1", "label": "Keep the template"},
                     {"value": "2", "label": "Accept the supplier's wording"}]},
    ],
    "screening": "both", "expires_at": "2026-12-24T07:30:20Z",
    "conversation": "0f8e7d6c5b4a39281706f5e4d3c2b1a0", "resume": RESUME,
}
ANSWER: dict[str, Any] = {
    "spec": SPEC, "type": "answer", "id": AID, "time": "2026-12-22T08:02:11.482Z",
    "graph_id": "contract-review", "correlation_id": "contract101", "node": "answer", "turn": 2,
    "question_id": QID, "answers": [{"id": "a1", "value": "2", "note": "Agreed with legal"}],
    "answered_by": {"kind": "human", "id": JANE, "via": "inbox-dashboard"},
}
NOTIFICATION: dict[str, Any] = {
    "spec": SPEC, "type": "notification", "id": NID, "time": "2026-12-22T08:02:40.120Z",
    "graph_id": "contract-review", "correlation_id": "contract101", "node": "report",
    "summary": "The contract was sent back to the supplier with the accepted wording",
    "details": "Clause 14 follows the supplier's draft.", "question_id": QID,
}


COMMENT: dict[str, Any] = {
    "spec": SPEC, "type": "comment", "id": CID, "time": "2026-12-22T07:41:00.000Z",
    "graph_id": "contract-review", "correlation_id": "contract101", "question_id": QID,
    "text": "@human the knowledge base holds no earlier decision on a liability limit",
    "by": {"kind": "ai", "id": "autopilot", "via": "simple-inbox"}, "refer_to": "human",
}


def changed(message: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """A message with fields set, and with the fields given as ... left out."""
    held = {**message, **fields}
    return {key: value for key, value in held.items() if value is not ...}


def resume(**fields: Any) -> dict[str, Any]:
    return changed(RESUME, **fields)


INTAKE_CASES: list[dict[str, Any]] = [
    {"name": "a question", "message": QUESTION, "topic": "ask-person"},
    {"name": "an answer", "message": ANSWER, "topic": "notify-person"},
    {"name": "a notification that follows a question", "message": NOTIFICATION,
     "topic": "notify-person"},
    {"name": "a notification that follows none",
     "message": changed(NOTIFICATION, question_id=...), "topic": "notify-person"},
    {"name": "a question with what it must carry and no more",
     "message": changed(QUESTION, node=..., turn=..., details=..., conversation=...),
     "topic": "ask-person"},
    {"name": "a turn written as text is the number", "message": changed(QUESTION, turn="2"),
     "topic": "ask-person"},
    {"name": "a turn written with a whole fraction is the number",
     "message": changed(QUESTION, turn=2.0), "topic": "ask-person"},
    {"name": "a time with an offset is kept as its instant",
     "message": changed(QUESTION, time="2026-12-22T08:30:20.001+01:00",
                        expires_at="2026-12-24T09:30+02:00"), "topic": "ask-person"},
    {"name": "a field that this version does not know stays in the message",
     "message": changed(NOTIFICATION, priority="high"), "topic": "notify-person"},
    {"name": "a screening that this version does not know is kept",
     "message": changed(QUESTION, screening="panel"), "topic": "ask-person"},
    {"name": "an item of a kind that this version does not know is kept",
     "message": changed(QUESTION, items=[{"id": "a1", "kind": "ranking", "prompt": "Rank them"}]),
     "topic": "ask-person"},
    {"name": "a resume method in lower case", "message": changed(QUESTION, resume=resume(method="post")),
     "topic": "ask-person"},
    {"name": "a topic of the installation's own", "message": QUESTION, "topic": "contracts.questions"},
    # a comment
    {"name": "a comment of another gateway", "message": COMMENT, "topic": "notify-person"},
    {"name": "a comment that asks nobody to follow up",
     "message": changed(COMMENT, refer_to=...), "topic": "notify-person"},
    {"name": "a comment whose refer_to is null asks nobody",
     "message": changed(COMMENT, refer_to=None), "topic": "notify-person"},
    {"name": "a comment's text is kept as written, a name without the white space around it",
     "message": changed(COMMENT, text="  two lines\nof text ", refer_to=" sam.lee\t",
                        by={"kind": " human ", "id": "\u3000jane.doe ", "via": "inbox-dashboard\n"}),
     "topic": "notify-person"},
    {"name": "a comment whose writer leaves a part out is by unknown",
     "message": changed(COMMENT, by={"id": "autopilot"}), "topic": "notify-person"},
    {"name": "a comment whose writer names nothing is by unknown",
     "message": changed(COMMENT, by={"kind": 7, "id": " ", "via": None}), "topic": "notify-person"},
    {"name": "a comment with a time at an offset is kept as its instant",
     "message": changed(COMMENT, time="2026-12-22T08:41+01:00"), "topic": "notify-person"},
    {"name": "a comment has no node and no turn: neither is read",
     "message": changed(COMMENT, node=3, turn=-1), "topic": "notify-person"},
    {"name": "a comment on a topic of the installation's own", "message": COMMENT,
     "topic": "contracts.notify"},
    # ignored
    {"name": "a type that this version does not know is ignored",
     "message": changed(NOTIFICATION, type="reminder"), "topic": "notify-person"},
    {"name": "a type that is no text is ignored", "message": changed(NOTIFICATION, type=7),
     "topic": "notify-person"},
    {"name": "no type is ignored", "message": changed(NOTIFICATION, type=...),
     "topic": "notify-person"},
    # refused by the protocol's rule for a consumer
    {"name": "a list is no message", "message": [QUESTION], "topic": "ask-person"},
    {"name": "a text is no message", "message": "not json", "topic": "ask-person"},
    {"name": "nothing is no message", "message": None, "topic": "ask-person"},
    {"name": "no spec", "message": changed(QUESTION, spec=...), "topic": "ask-person"},
    {"name": "a blank spec", "message": changed(QUESTION, spec=" \t"), "topic": "ask-person"},
    {"name": "another major version", "message": changed(QUESTION, spec="ask-person/2"),
     "topic": "ask-person"},
    {"name": "another format", "message": changed(NOTIFICATION, spec="cloudevents/1.0"),
     "topic": "notify-person"},
    {"name": "a question without its resume link", "message": changed(QUESTION, resume=...),
     "topic": "ask-person"},
    {"name": "a question whose expiry is null", "message": changed(QUESTION, expires_at=None),
     "topic": "ask-person"},
    {"name": "an answer that names no question", "message": changed(ANSWER, question_id=...),
     "topic": "notify-person"},
    {"name": "an answer that names nobody", "message": changed(ANSWER, answered_by=...),
     "topic": "notify-person"},
    {"name": "a notification without a summary", "message": changed(NOTIFICATION, summary=...),
     "topic": "notify-person"},
    {"name": "a comment that names no question", "message": changed(COMMENT, question_id=...),
     "topic": "notify-person"},
    {"name": "a comment without a text", "message": changed(COMMENT, text=...),
     "topic": "notify-person"},
    {"name": "a comment that names nobody", "message": changed(COMMENT, by=...),
     "topic": "notify-person"},
    {"name": "a message without an id", "message": changed(NOTIFICATION, id=...),
     "topic": "notify-person"},
    {"name": "a message without a time", "message": changed(ANSWER, time=...),
     "topic": "notify-person"},
    # refused by what the inbox can keep
    {"name": "an id in upper case", "message": changed(QUESTION, id=QID.upper()),
     "topic": "ask-person"},
    {"name": "an id of 31 characters", "message": changed(QUESTION, id=QID[:31]),
     "topic": "ask-person"},
    {"name": "an id that is a number", "message": changed(NOTIFICATION, id=7),
     "topic": "notify-person"},
    {"name": "an id with a line break after it", "message": changed(NOTIFICATION, id=NID + "\n"),
     "topic": "notify-person"},
    {"name": "a time without a zone", "message": changed(QUESTION, time="2026-12-22T07:30:20"),
     "topic": "ask-person"},
    {"name": "a time that is a date", "message": changed(ANSWER, time="2026-12-22"),
     "topic": "notify-person"},
    {"name": "a time that is a number", "message": changed(ANSWER, time=1798000000),
     "topic": "notify-person"},
    {"name": "a blank graph", "message": changed(QUESTION, graph_id="  "), "topic": "ask-person"},
    {"name": "a correlation id that is a number", "message": changed(ANSWER, correlation_id=101),
     "topic": "notify-person"},
    {"name": "a node that is a number", "message": changed(NOTIFICATION, node=3),
     "topic": "notify-person"},
    {"name": "a negative turn", "message": changed(QUESTION, turn=-1), "topic": "ask-person"},
    {"name": "a turn with a fraction", "message": changed(QUESTION, turn=2.5), "topic": "ask-person"},
    {"name": "a turn past what the inbox holds", "message": changed(QUESTION, turn=2147483648),
     "topic": "ask-person"},
    {"name": "the largest turn the inbox holds", "message": changed(QUESTION, turn=2147483647),
     "topic": "ask-person"},
    {"name": "a blank description", "message": changed(QUESTION, description=""),
     "topic": "ask-person"},
    {"name": "a summary that is a number", "message": changed(QUESTION, summary=14),
     "topic": "ask-person"},
    {"name": "a screening that is a list", "message": changed(QUESTION, screening=["human"]),
     "topic": "ask-person"},
    {"name": "no item", "message": changed(QUESTION, items=[]), "topic": "ask-person"},
    {"name": "items that are a map", "message": changed(QUESTION, items={"a1": "choice"}),
     "topic": "ask-person"},
    {"name": "an item without an id",
     "message": changed(QUESTION, items=[{"kind": "text", "prompt": "Why?"}]), "topic": "ask-person"},
    {"name": "an item that is a text", "message": changed(QUESTION, items=["a1"]),
     "topic": "ask-person"},
    {"name": "an expiry that is no time", "message": changed(QUESTION, expires_at="in two days"),
     "topic": "ask-person"},
    {"name": "a resume link that is a text",
     "message": changed(QUESTION, resume="https://graphs.example.com/api/graph/contract-review"),
     "topic": "ask-person"},
    {"name": "a resume method that carries no body",
     "message": changed(QUESTION, resume=resume(method="GET")), "topic": "ask-person"},
    {"name": "no resume method", "message": changed(QUESTION, resume=resume(method=...)),
     "topic": "ask-person"},
    {"name": "a resume URL of another scheme",
     "message": changed(QUESTION, resume=resume(url="ftp://graphs.example.com/reply")),
     "topic": "ask-person"},
    {"name": "a resume URL without a host",
     "message": changed(QUESTION, resume=resume(url="/api/graph/contract-review")),
     "topic": "ask-person"},
    {"name": "resume headers that are a list",
     "message": changed(QUESTION, resume=resume(headers=["X-Resume-Token"])), "topic": "ask-person"},
    {"name": "a resume header that is a number",
     "message": changed(QUESTION, resume=resume(headers={"X-Attempt": 2})), "topic": "ask-person"},
    {"name": "an answer's question that is no id", "message": changed(ANSWER, question_id="the first"),
     "topic": "notify-person"},
    {"name": "answers that are a map", "message": changed(ANSWER, answers={"a1": "2"}),
     "topic": "notify-person"},
    {"name": "an answered_by that is a text", "message": changed(ANSWER, answered_by=JANE),
     "topic": "notify-person"},
    {"name": "a blank summary of a notification", "message": changed(NOTIFICATION, summary="\u3000"),
     "topic": "notify-person"},
    {"name": "a notification's question that is no id",
     "message": changed(NOTIFICATION, question_id=QID + "0"), "topic": "notify-person"},
    {"name": "a comment's question that is no id", "message": changed(COMMENT, question_id="the first"),
     "topic": "notify-person"},
    {"name": "a comment with an id in upper case", "message": changed(COMMENT, id=CID.upper()),
     "topic": "notify-person"},
    {"name": "a comment's time without a zone", "message": changed(COMMENT, time="2026-12-22T07:41"),
     "topic": "notify-person"},
    {"name": "a comment with a blank case", "message": changed(COMMENT, correlation_id=" "),
     "topic": "notify-person"},
    {"name": "a blank text of a comment", "message": changed(COMMENT, text=" \n\t"),
     "topic": "notify-person"},
    {"name": "a comment's text that is a number", "message": changed(COMMENT, text=7),
     "topic": "notify-person"},
    {"name": "a comment's writer that is a text", "message": changed(COMMENT, by="autopilot"),
     "topic": "notify-person"},
    {"name": "a blank refer_to of a comment", "message": changed(COMMENT, refer_to="  "),
     "topic": "notify-person"},
    {"name": "a comment's refer_to that is a list", "message": changed(COMMENT, refer_to=["human"]),
     "topic": "notify-person"},
]

SECOND = changed(QUESTION, id=QID2, time="2026-12-22T07:40:00.000Z", correlation_id="contract102",
                 summary="Clause 9 names no notice period", expires_at="2026-12-22T09:00:00Z")
LATE_ANSWER = changed(ANSWER, id=AID2, time="2026-12-22T08:05:00.000Z",
                      answered_by={"kind": "ai", "id": "autopilot", "via": "simple-inbox"})
T1, T2, T3 = "2026-12-22T07:31:00.000Z", "2026-12-22T08:03:00.000Z", "2026-12-22T08:10:00.000Z"
AFTER = "2026-12-25T00:00:00.000Z"


def written(message_id: str, who: str, text: str, at: str, refer_to: str | None = None,
            question_id: str = QID) -> dict[str, Any]:
    """A comment as this dashboard publishes one that a person wrote in it."""
    held: dict[str, Any] = {
        "spec": SPEC, "type": "comment", "id": message_id, "time": at,
        "graph_id": "contract-review", "correlation_id": "contract101",
        "question_id": question_id, "text": text,
        "by": {"kind": "human", "id": who, "via": "inbox-dashboard"},
    }
    if refer_to is not None:
        held["refer_to"] = refer_to
    return held


# two comments that ask for a follow-up: the agent's at 07:41, a person's nine minutes later
LATER = written(CID2, JANE, "Sam, can you take this?", "2026-12-22T07:50:00.000Z", SAM)
# two comments of one instant: the one with the greater message id is the later one
TWIN_A = written(CID2, JANE, "Sam, can you take this?", "2026-12-22T07:50:00.000Z", SAM)
TWIN_B = written(CID3, SAM, "No - back to the agent.", "2026-12-22T07:50:00.000Z", "ai")

STATE_CASES: list[dict[str, Any]] = [
    {"name": "a question, then its answer", "detail": [QID], "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": ANSWER, "topic": "notify-person", "now": T2},
    ]},
    {"name": "an answer that arrives before its question", "detail": [QID], "steps": [
        {"intake": ANSWER, "topic": "notify-person", "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": T2},
    ]},
    {"name": "a question delivered twice changes nothing the second time", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": T2},
    ]},
    {"name": "an answer delivered twice changes nothing the second time", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": ANSWER, "topic": "notify-person", "now": T2},
        {"intake": ANSWER, "topic": "notify-person", "now": T3},
    ]},
    {"name": "a question that arrives past its expiry is expired", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": AFTER},
    ]},
    {"name": "a question at the instant of its expiry is open", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": EXPIRY},
        {"sweep": EXPIRY, "pending_before": "2026-12-24T07:25:20.000Z"},
        {"sweep": "2026-12-24T07:30:20.001Z", "pending_before": "2026-12-24T07:25:20.001Z"},
    ]},
    {"name": "an answer submitted here is pending until its answer message arrives", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"pending": QID, "who": JANE, "now": T2},
        {"pending": QID, "who": SAM, "now": T2},
        {"intake": ANSWER, "topic": "notify-person", "now": T3},
    ]},
    {"name": "a reply that the engine refuses returns the question to open", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"pending": QID, "who": JANE, "now": T2},
        {"reopen": QID, "now": T2},
        {"reopen": QID, "now": T3},
        {"pending": QID, "who": SAM, "now": T3},
    ]},
    {"name": "nothing is pending on a question past its expiry, on an answer or on no message",
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": changed(ANSWER, question_id=QID2), "topic": "notify-person", "now": T1},
        {"pending": QID, "who": JANE, "now": AFTER},
        {"pending": AID, "who": JANE, "now": T2},
        {"pending": NID, "who": JANE, "now": T2},
    ]},
    {"name": "the sweep returns a stale pending question to open and expires what has passed",
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": SECOND, "topic": "ask-person", "now": T1},
        {"pending": QID, "who": JANE, "now": T2},
        {"pending": QID2, "who": SAM, "now": T2},
        {"sweep": T3, "pending_before": T1},
        {"sweep": T3, "pending_before": T3},
        {"sweep": "2026-12-22T09:00:00.001Z", "pending_before": T3},
        {"sweep": AFTER, "pending_before": T3},
    ]},
    {"name": "a pending question that is not stale stays pending past its expiry", "steps": [
        {"intake": SECOND, "topic": "ask-person", "now": T1},
        {"pending": QID2, "who": SAM, "now": "2026-12-22T08:59:59.000Z"},
        {"sweep": "2026-12-22T09:01:00.000Z", "pending_before": "2026-12-22T08:56:00.000Z"},
        {"sweep": "2026-12-22T09:05:00.000Z", "pending_before": "2026-12-22T09:00:00.000Z"},
    ]},
    {"name": "an answer message marks an expired question answered", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"sweep": AFTER, "pending_before": AFTER},
        {"intake": ANSWER, "topic": "notify-person", "now": AFTER},
    ]},
    {"name": "of two answers the earlier one stands when it arrives last", "detail": [QID],
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": LATE_ANSWER, "topic": "notify-person", "now": T2},
        {"intake": ANSWER, "topic": "notify-person", "now": T3},
    ]},
    {"name": "of two answers the earlier one stands when it arrives first", "detail": [QID],
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": ANSWER, "topic": "notify-person", "now": T2},
        {"intake": LATE_ANSWER, "topic": "notify-person", "now": T3},
    ]},
    {"name": "of two answers that arrive before the question the earlier one answers it",
     "detail": [QID], "steps": [
        {"intake": LATE_ANSWER, "topic": "notify-person", "now": T1},
        {"intake": ANSWER, "topic": "notify-person", "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": T2},
    ]},
    {"name": "a comment, and a comment that asks a person to follow up", "detail": [QID], "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": written(CID2, JANE, "Legal reviews it on Monday.", T2), "now": T2},
        {"comment": written(CID4, JANE, "Sam, can you take this?", T3, SAM), "now": T3},
        {"intake": NOTIFICATION, "topic": "notify-person", "now": T3},
    ]},
    {"name": "a comment on a message that is no question is kept and assigns nothing",
     "detail": [AID], "steps": [
        {"intake": ANSWER, "topic": "notify-person", "now": T1},
        {"comment": written(CID2, JANE, "Why?", T2, SAM, question_id=AID), "now": T2},
    ]},
    {"name": "a comment on an answered question keeps its state", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"intake": ANSWER, "topic": "notify-person", "now": T2},
        {"comment": written(CID2, SAM, "Noted for the next review.", T3, JANE), "now": T3},
    ]},
    {"name": "a comment of another gateway, delivered twice, is kept once", "detail": [QID],
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": COMMENT, "now": T2},
        {"comment": COMMENT, "now": T3},
    ]},
    {"name": "the comment that comes back from the topic changes nothing", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": written(CID2, JANE, "Sam, can you take this?", T2, SAM), "now": T2},
        {"comment": written(CID2, JANE, "Sam, can you take this?", T2, SAM), "now": T3},
    ]},
    {"name": "a comment that arrives before its question assigns it when it arrives",
     "detail": [QID], "steps": [
        {"comment": COMMENT, "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": T2},
    ]},
    {"name": "a question that arrives answered is assigned by the comment that came before it",
     "steps": [
        {"comment": COMMENT, "now": T1},
        {"intake": ANSWER, "topic": "notify-person", "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": T2},
    ]},
    {"name": "a question that arrives past its expiry is assigned by the comment that came before it",
     "steps": [
        {"comment": COMMENT, "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": AFTER},
    ]},
    {"name": "of two comments that ask for a follow-up the later one decides when it arrives last",
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": COMMENT, "now": T2},
        {"comment": LATER, "now": T3},
    ]},
    {"name": "of two comments that ask for a follow-up the later one decides when it arrives first",
     "detail": [QID], "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": LATER, "now": T2},
        {"comment": COMMENT, "now": T3},
    ]},
    {"name": "of two comments that come before the question the later one assigns it", "steps": [
        {"comment": LATER, "now": T1},
        {"comment": COMMENT, "now": T1},
        {"intake": QUESTION, "topic": "ask-person", "now": T2},
    ]},
    {"name": "of two comments of one instant the greater message id decides", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": TWIN_A, "now": T2},
        {"comment": TWIN_B, "now": T3},
    ]},
    {"name": "of two comments of one instant the greater message id decides, in the other order",
     "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": TWIN_B, "now": T2},
        {"comment": TWIN_A, "now": T3},
    ]},
    {"name": "a comment that asks nobody leaves the question with whom it is assigned to", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": COMMENT, "now": T2},
        {"comment": written(CID4, JANE, "Legal reviews it on Monday.", T3), "now": T3},
    ]},
    {"name": "a comment that names whom the question is assigned to changes no row", "steps": [
        {"intake": QUESTION, "topic": "ask-person", "now": T1},
        {"comment": COMMENT, "now": T2},
        {"comment": written(CID4, JANE, "Still with you.", T3, "human"), "now": T3},
    ]},
]

COMMENT_MESSAGE_CASES: list[dict[str, Any]] = [
    {"name": "a comment", "question": QUESTION, "text": "Legal reviews it on Monday.",
     "refer_to": None, "who": JANE, "id": CID2, "now": T2},
    {"name": "a comment that asks a person to follow up", "question": QUESTION,
     "text": "Sam, can you take this?", "refer_to": SAM, "who": JANE, "id": CID4, "now": T3},
    {"name": "a comment that hands the question to the agent", "question": SECOND,
     "text": "@ai please look for an earlier decision", "refer_to": "ai", "who": SAM, "id": CID3,
     "now": T2},
    {"name": "the text is published as written", "question": QUESTION,
     "text": "  two lines\nof text ", "refer_to": None, "who": JANE, "id": CID2, "now": T2},
]

REPLY_CASES: list[dict[str, Any]] = [
    {"name": "a choice", "message": QUESTION, "answers": ANSWER["answers"], "who": JANE},
    {"name": "a link of another installation: its method and its headers as given",
     "message": changed(QUESTION, resume={
         "method": "put", "url": "http://127.0.0.1:8085/api/graph/order-assistant",
         "headers": {"X-Case": "order-1002", "X-Resume-Token": "v1.token-placeholder"}}),
     "answers": [{"id": "ok", "value": True}], "who": SAM},
    {"name": "the content type is the reply's own",
     "message": changed(QUESTION, resume=resume(headers={"Content-Type": "text/plain"})),
     "answers": [{"id": "a1", "value": "1"}], "who": JANE},
    {"name": "several answers, in the order they were given", "message": QUESTION,
     "answers": [{"id": "b", "value": "why"}, {"id": "a", "value": False, "note": "no"}],
     "who": JANE},
    {"name": "a question whose wait is over holds no link",
     "message": changed(QUESTION, resume=...), "answers": ANSWER["answers"], "who": JANE},
]

ANSWERS_CASES: list[dict[str, Any]] = [
    {"name": "one answer", "body": {"answers": [{"id": "a1", "value": "2"}]}},
    {"name": "answers with a note and a field of the page's own",
     "body": {"answers": [{"id": "a1", "value": True, "note": "ok"}], "draft": False}},
    {"name": "an answer that fits no item is the engine's to refuse",
     "body": {"answers": [{"id": "a9", "value": 4}]}},
    {"name": "no answers", "body": {}},
    {"name": "an empty list", "body": {"answers": []}},
    {"name": "answers that are a map", "body": {"answers": {"a1": "2"}}},
    {"name": "an answer that is a text", "body": {"answers": ["2"]}},
    {"name": "a body that is a list", "body": [{"id": "a1", "value": "2"}]},
    {"name": "no body", "body": None},
]

COMMENT_CASES: list[dict[str, Any]] = [
    {"name": "a comment", "body": {"text": "Legal reviews it on Monday."}},
    {"name": "a comment that asks a person to follow up",
     "body": {"text": "Sam, can you take this?", "refer_to": SAM}},
    {"name": "the text is kept as written, the name is trimmed",
     "body": {"text": "  two lines\nof text ", "refer_to": " sam.lee\t"}},
    {"name": "a null refer_to names nobody", "body": {"text": "ok", "refer_to": None}},
    {"name": "the longest comment", "body": {"text": "c" * 10_000}},
    {"name": "the longest name", "body": {"text": "ok", "refer_to": "n" * 200}},
    {"name": "a comment one character too long", "body": {"text": "c" * 10_001}},
    {"name": "a name one character too long", "body": {"text": "ok", "refer_to": "n" * 201}},
    {"name": "no text", "body": {"refer_to": SAM}},
    {"name": "a blank text", "body": {"text": " \n\t"}},
    {"name": "a text that is a number", "body": {"text": 7}},
    {"name": "a blank refer_to", "body": {"text": "ok", "refer_to": "  "}},
    {"name": "a refer_to that is a list", "body": {"text": "ok", "refer_to": [SAM]}},
    {"name": "a body that is a text", "body": "ok"},
    {"name": "no body", "body": None},
]

QUERY_CASES: list[dict[str, Any]] = [
    {"name": "nothing named: the newest page", "query": {}},
    {"name": "the questions that wait", "query": {"state": "open", "type": "question"}},
    {"name": "assigned to a person", "query": {"assigned_to": " sam.lee "}},
    {"name": "a text search", "query": {"q": "  Clause 14 "}},
    {"name": "every filter and a page size",
     "query": {"state": "answered", "type": "question", "assigned_to": SAM, "q": "clause",
               "limit": "25"}},
    {"name": "an empty filter is no filter",
     "query": {"state": "", "type": "", "assigned_to": "", "q": "", "before": ""}},
    {"name": "a parameter this version does not know is ignored", "query": {"sort": "oldest"}},
    {"name": "older than a time", "query": {"before": "2026-12-22T07:30:20.001Z"}},
    {"name": "older than a time and an id", "query": {"before": f"2026-12-22T07:30:20.001Z,{QID}"}},
    {"name": "a cursor with an offset is its instant",
     "query": {"before": f"2026-12-22T08:30:20.001+01:00,{QID}"}},
    {"name": "the largest page", "query": {"limit": "1000"}},
    {"name": "a page past the largest is the largest", "query": {"limit": "5000"}},
    {"name": "a page of nothing is a page of one", "query": {"limit": "0"}},
    {"name": "the replay from the beginning", "query": {"since": ""}},
    {"name": "the replay from a cursor", "query": {"since": "42", "limit": "500"}},
    {"name": "the replay from the largest cursor", "query": {"since": "9223372036854775807"}},
    {"name": "since and before", "query": {"since": "4", "before": ""}},
    {"name": "since with a filter", "query": {"since": "4", "state": "open"}},
    {"name": "since with a search", "query": {"since": "4", "q": "clause"}},
    {"name": "a since that is no number", "query": {"since": "4.0"}},
    {"name": "a since past the largest cursor", "query": {"since": "9223372036854775808"}},
    {"name": "a since with a sign", "query": {"since": "+4"}},
    {"name": "a state the inbox does not have", "query": {"state": "closed"}},
    {"name": "a state in upper case", "query": {"state": "OPEN"}},
    {"name": "a type the inbox does not have", "query": {"type": "comment"}},
    {"name": "a limit that is no number", "query": {"limit": "ten"}},
    {"name": "a limit with a fraction", "query": {"limit": "2.5"}},
    {"name": "a before that is no time", "query": {"before": "yesterday"}},
    {"name": "a before whose id is no id", "query": {"before": "2026-12-22T07:30:20.001Z,7"}},
    {"name": "a before with a comma and no id", "query": {"before": "2026-12-22T07:30:20.001Z,"}},
    {"name": "a name too long", "query": {"assigned_to": "n" * 201}},
    {"name": "a search too long", "query": {"q": "q" * 201}},
    {"name": "the longest search", "query": {"q": "q" * 200}},
]


def spec(row_id: int, sent_at: str, kind: str = "question", state: str | None = "open",
         **fields: Any) -> dict[str, Any]:
    """A row of a page case: its id is the number as 32 hexadecimal characters."""
    return {"id": f"{row_id:032x}", "sent_at": sent_at, "type": kind, "state": state, **fields}


PAGE_ROWS: list[dict[str, Any]] = [
    spec(1, AT_SEVEN, summary="Clause 14 differs from the template",
         graph_id="contract-review", correlation_id="contract101", assigned_to=SAM),
    spec(2, AT_SEVEN, summary="Clause 9 names no notice period",
         graph_id="contract-review", correlation_id="contract102"),
    spec(3, "2026-12-22T07:10:00.000Z", "answer", None, graph_id="contract-review",
         correlation_id="contract101"),
    spec(4, "2026-12-22T07:20:00.000Z", "notification", None, summary="The contract was sent back",
         graph_id="contract-review", correlation_id="contract101"),
    spec(5, AT_HALF_PAST, state="answered", summary="A refund waits",
         description="Customer support: a REFUND of 174.00", graph_id="order-assistant",
         correlation_id="order-1002"),
    spec(6, AT_HALF_PAST, state="expired", summary="50% off_season discount?",
         graph_id="order-assistant", correlation_id="order-1003", assigned_to=SAM),
    spec(7, "2026-12-22T07:40:00.000Z", state="pending", summary="Ship to a new address",
         graph_id="order-assistant", correlation_id="Order-1004"),
]
PAGE_QUERIES: list[dict[str, str]] = [
    {},
    {"limit": "3"},
    {"limit": "3", "before": f"2026-12-22T07:30:00.000Z,{5:032x}"},
    {"limit": "3", "before": AT_HALF_PAST},
    {"limit": "7"},
    {"before": f"2026-12-22T07:00:00.000Z,{2:032x}"},
    {"before": f"2026-12-22T07:00:00.000Z,{1:032x}"},
    {"state": "open"},
    {"type": "question", "limit": "2"},
    {"type": "notification"},
    {"assigned_to": SAM},
    {"assigned_to": SAM, "state": "open"},
    {"q": "clause"},
    {"q": "CONTRACT101"},
    {"q": "refund"},
    {"q": "order-assistant", "state": "pending"},
    {"q": "order-1004"},
    {"q": "50%"},
    {"q": "off_season"},
    {"q": "o_f"},
    {"q": "nothing like it"},
]

REPLAY_CASES: list[dict[str, Any]] = [
    {"name": "rows and comments in one run", "rows": [3, 1, 6], "comments": [2, 5, 4],
     "queries": [{"since": 0, "limit": 10}, {"since": 0, "limit": 4}, {"since": 4, "limit": 4},
                 {"since": 6, "limit": 4}, {"since": 2, "limit": 1}]},
    {"name": "a store returns a page of each kind", "rows": [1, 10], "comments": [3, 4],
     "queries": [{"since": 0, "limit": 2}, {"since": 3, "limit": 2}]},
    {"name": "nothing", "rows": [], "comments": [], "queries": [{"since": 7, "limit": 10}]},
]

ID_CASES: list[tuple[str, Any]] = [
    ("an id", QID), ("zeros", "0" * 32), ("the letters a to f", "abcdefabcdefabcdefabcdefabcdefab"),
    ("upper case", QID.upper()), ("31 characters", QID[:31]), ("33 characters", QID + "0"),
    ("a letter past f", "g" + QID[1:]), ("a line break after it", QID + "\n"),
    ("a space before it", " " + QID[1:]), ("digits of another script", "\u0661" * 32),
    ("empty", ""), ("nothing", None),
]

LIKE_CASES: list[tuple[str, str]] = [
    ("a word", "clause"), ("upper case", "Clause 14"), ("a percent sign", "50%"),
    ("an underscore", "off_season"), ("a backslash", "a\\b"), ("all three", "%_\\"),
]

EXPIRED_CASES: list[tuple[str, Any, str]] = [
    ("before the expiry", EXPIRY, "2026-12-24T07:30:19.999Z"),
    ("at the instant of the expiry", EXPIRY, EXPIRY),
    ("a millisecond past the expiry", EXPIRY, "2026-12-24T07:30:20.001Z"),
    ("a year past the expiry", EXPIRY, "2027-12-24T07:30:20.000Z"),
    ("no expiry", None, EXPIRY),
]

BASE_SETTINGS: dict[str, Any] = {K_STORE: "memory", K_AUTH: "none"}
SETTINGS_CASES: list[dict[str, Any]] = [
    {"name": "the defaults", "values": {}},
    {"name": "a deployment's store",
     "values": {K_STORE: "postgres", "inbox.postgres.host": "db.internal",
                K_PORT: "6543", "inbox.postgres.database": "agents",
                "inbox.postgres.username": "inbox", K_SSL: "false",
                K_TIMEOUT: 2500, K_POLL: "250ms", K_SWEEP: "1m",
                K_PENDING: "90s", "inbox.reply.timeout": 3, "inbox.title": " Questions "}},
    {"name": "a number, a duration and a switch by the one rule",
     "values": {K_SSL: "FALSE", K_PORT: " 6543\n",
                K_TIMEOUT: 2500.0, K_POLL: " 007s "}},
    {"name": "the longest wait a timer holds",
     "values": {K_POLL: "2147483647ms", K_SWEEP: "24d", K_PENDING: "2147483s"}},
    {"name": "a store this version does not have", "values": {K_STORE: "redis"}},
    {"name": "a sign-in mode this version does not have", "values": {K_AUTH: "basic"}},
    {"name": "oauth2 without an issuer", "values": {K_AUTH: "oauth2"}},
    {"name": "an issuer that is no URL",
     "values": {K_AUTH: "oauth2", "inbox.oauth2.issuer": "issuer.example.test"}},
    {"name": "oauth2 with an issuer and a client",
     "values": {K_AUTH: "oauth2", "inbox.oauth2.issuer": "https://issuer.example.test/",
                "inbox.oauth2.client-id": "inbox-ui", "inbox.oauth2.audience": "inbox"}},
    {"name": "a port that is a word", "values": {K_PORT: "db"}},
    {"name": "a port past the highest", "values": {K_PORT: 65536}},
    {"name": "a port with a sign", "values": {K_PORT: "+5432"}},
    {"name": "a switch that is neither", "values": {K_SSL: "off"}},
    {"name": "a timeout past what a timer holds", "values": {K_TIMEOUT: 2147483648}},
    {"name": "a poll of nothing", "values": {K_POLL: "0"}},
    {"name": "a poll with a space before its unit", "values": {K_POLL: "1 s"}},
    {"name": "a sweep past what a timer holds", "values": {K_SWEEP: "25d"}},
    {"name": "a pending timeout with a fraction", "values": {K_PENDING: "1.5m"}},
    {"name": "a reply timeout that is a word", "values": {"inbox.reply.timeout": "soon"}},
    {"name": "a keep-alive past what a timer holds", "values": {"event.stream.keep.alive": "30d"}},
    {"name": "a store name with a character that is no white space here",
     "values": {K_STORE: "\u0085memory"}},
    {"name": "a comment topic of the installation's own",
     "values": {"inbox.comment.topic": " contracts.notify\t"}},
    {"name": "a blank comment topic is the protocol's notify topic",
     "values": {"inbox.comment.topic": "  "}},
]
SETTINGS_SHOWN = ("store", "connection", "poll_ms", "sweep_ms",
                  "pending_timeout_ms", "auth", "oauth2_issuer", "oauth2_audience",
                  "oauth2_jwks_url", "oauth2_client_id", "oauth2_scopes", "reply_timeout_ms",
                  "comment_topic", "title")

# The inputs of the readers that every extension of both packs holds a copy of: a time, the
# white space around a text, a cursor and a page size. Carried over from the agent-question
# vectors, whose application this one replaces.
TIME_INPUTS: list[tuple[str, str]] = [
    ('a time in UTC to the second', '2026-11-20T10:00:00Z'),
    ('a time in UTC to the millisecond', '2026-11-20T10:00:00.123Z'),
    ('a time in UTC to the minute', '2026-11-20T10:00Z'),
    ('a fraction of one digit', '2026-11-20T10:00:00.1Z'),
    ('a fraction of two digits', '2026-11-20T10:00:00.12Z'),
    ('a fraction of six digits is cut after the third', '2026-11-20T10:00:00.123456Z'),
    ('a fraction of nine digits is cut after the third', '2026-11-20T10:00:00.123456789Z'),
    ('a fraction that would round up is cut', '2026-11-20T10:00:00.9996Z'),
    ('a fraction of nine nines', '2026-11-20T23:59:59.999999999Z'),
    ('a fraction of zeros', '2026-11-20T10:00:00.000Z'),
    ('an offset ahead of UTC', '2026-11-20T10:00:00+01:00'),
    ('an offset behind UTC', '2026-11-20T10:00:00-08:00'),
    ('an offset of half an hour', '2026-11-20T10:00:00+05:30'),
    ('an offset of three quarters of an hour', '2026-11-20T10:00:00.5+05:45'),
    ('the largest offset ahead of UTC', '2026-11-20T10:00:00+23:59'),
    ('the largest offset behind UTC', '2026-11-20T10:00:00-23:59'),
    ('an offset of plus nothing', '2026-11-20T10:00:00+00:00'),
    ('an offset of minus nothing', '2026-11-20T10:00:00-00:00'),
    ('to the minute at an offset', '2026-11-20T10:00+01:00'),
    ('an offset that crosses midnight into the year before', '2026-01-01T00:30:00+01:00'),
    ('an offset that crosses midnight into the year after', '2026-12-31T23:30:00-01:00'),
    ('an offset that crosses the 29th of February', '2024-03-01T00:00:00+00:01'),
    ('midnight', '2026-11-20T00:00:00Z'),
    ('the last second of a day', '2026-11-20T23:59:59Z'),
    ('the 29th of February of a leap year', '2024-02-29T12:00:00Z'),
    ('the 29th of February of the year 2000', '2000-02-29T12:00:00Z'),
    ('the 29th of February of the year 0004', '0004-02-29T12:00:00Z'),
    ('the 31st of January', '2026-01-31T12:00:00Z'),
    ('the 30th of April', '2026-04-30T12:00:00Z'),
    ('the 31st of December', '2026-12-31T12:00:00Z'),
    ('the first instant of 1970', '1970-01-01T00:00:00Z'),
    ('an instant before 1970', '1969-12-31T23:59:59.250Z'),
    ('a year before 1000', '0999-12-31T23:59:59Z'),
    ('a year of two significant digits', '0033-04-03T15:00:00+02:00'),
    ('the first instant both packs write', '0001-01-01T00:00:00Z'),
    ('the last instant both packs write', '9999-12-31T23:59:59.999Z'),
    ('the last instant, with a longer fraction', '9999-12-31T23:59:59.999999999Z'),
    ('the first instant, written at an offset', '0001-01-01T00:01:00+00:01'),
    ('the last instant, written at an offset', '9999-12-31T23:58:59.999-00:01'),
    ('the first instant, written a day later at the largest offset', '0001-01-01T23:59:00+23:59'),
    ('the last instant, written a day earlier at the largest offset', '9999-12-31T00:00:59.999-23:59'),
    ('no offset', '2026-11-20T10:00:00'),
    ('no offset, to the minute', '2026-11-20T10:00'),
    ('no offset, with a fraction', '2026-11-20T10:00:00.123'),
    ('a date alone', '2026-11-20'),
    ('a time alone', '10:00:00Z'),
    ('a lower-case t', '2026-11-20t10:00:00Z'),
    ('a lower-case z', '2026-11-20T10:00:00z'),
    ('a space for the T', '2026-11-20 10:00:00Z'),
    ('an underscore for the T', '2026-11-20_10:00:00Z'),
    ('a space before', ' 2026-11-20T10:00:00Z'),
    ('a space after', '2026-11-20T10:00:00Z '),
    ('a newline after', '2026-11-20T10:00:00Z\n'),
    ('a carriage return and a newline after', '2026-11-20T10:00:00Z\r\n'),
    ('a tab before', '\t2026-11-20T10:00:00Z'),
    ('a no-break space after', '2026-11-20T10:00:00Z\xa0'),
    ('a byte order mark before', '\ufeff2026-11-20T10:00:00Z'),
    ('a next-line character after', '2026-11-20T10:00:00Z\x85'),
    ('a NUL after', '2026-11-20T10:00:00Z\x00'),
    ('a space before the offset', '2026-11-20T10:00:00 +01:00'),
    ('a space before the Z', '2026-11-20T10:00:00 Z'),
    ('the basic format', '20261120T100000Z'),
    ('the basic format of the time alone', '2026-11-20T100000Z'),
    ('a week date', '2026-W47-5'),
    ('a week date with a time', '2026-W47-5T10:00:00Z'),
    ('an ordinal date', '2026-324T10:00:00Z'),
    ('the hour alone', '2026-11-20T10Z'),
    ('a comma for the point', '2026-11-20T10:00:00,5Z'),
    ('a fraction of the minute', '2026-11-20T10:00.5Z'),
    ('a point without digits', '2026-11-20T10:00:00.Z'),
    ('a fraction of ten digits', '2026-11-20T10:00:00.1234567891Z'),
    ('an offset in hours alone', '2026-11-20T10:00:00+01'),
    ('an offset without its colon', '2026-11-20T10:00:00+0100'),
    ('an offset with seconds', '2026-11-20T10:00:00+01:00:00'),
    ('an offset of one digit an hour', '2026-11-20T10:00:00+1:00'),
    ('an offset without a sign', '2026-11-20T10:00:0001:00'),
    ("a zone's name after the offset", '2026-11-20T10:00:00+01:00[Europe/Paris]'),
    ('a Z and an offset', '2026-11-20T10:00:00Z+01:00'),
    ('two Zs', '2026-11-20T10:00:00ZZ'),
    ('UTC for the Z', '2026-11-20T10:00:00UTC'),
    ('GMT after a space', '2026-11-20T10:00:00 GMT'),
    ('a date of the HTTP kind', 'Fri, 20 Nov 2026 10:00:00 GMT'),
    ('a date with slashes', '2026/11/20T10:00:00Z'),
    ('a date with points', '2026.11.20T10:00:00Z'),
    ('the day before the month', '20-11-2026T10:00:00Z'),
    ('a time with points', '2026-11-20T10.00.00Z'),
    ('the seconds from 1970 in digits', '1795168800'),
    ('the milliseconds from 1970 in digits', '1795168800000'),
    ('a word', 'yesterday'),
    ('the word now', 'now'),
    ('empty text', ''),
    ('a T alone', 'T'),
    ('two times', '2026-11-20T10:00:00Z2026-11-20T10:00:00Z'),
    ('a time and a word', '2026-11-20T10:00:00Z tomorrow'),
    ('the 30th of February', '2026-02-30T00:00:00Z'),
    ('the 29th of February of a common year', '2026-02-29T00:00:00Z'),
    ('the 29th of February of the year 1900', '1900-02-29T00:00:00Z'),
    ('the 29th of February of the year 2100', '2100-02-29T00:00:00Z'),
    ('the 31st of April', '2026-04-31T00:00:00Z'),
    ('the 31st of November', '2026-11-31T00:00:00Z'),
    ('a month of nothing', '2026-00-20T10:00:00Z'),
    ('a thirteenth month', '2026-13-20T10:00:00Z'),
    ('a day of nothing', '2026-11-00T10:00:00Z'),
    ('a 32nd day', '2026-11-32T10:00:00Z'),
    ('hour 24, minute nothing', '2026-11-20T24:00:00Z'),
    ('hour 24', '2026-11-20T24:30:00Z'),
    ('hour 25', '2026-11-20T25:00:00Z'),
    ('minute 60', '2026-11-20T10:60:00Z'),
    ('second 60, a leap second', '2026-12-31T23:59:60Z'),
    ('second 61', '2026-11-20T10:00:61Z'),
    ('an offset of 24 hours', '2026-11-20T10:00:00+24:00'),
    ('an offset with 60 minutes', '2026-11-20T10:00:00+01:60'),
    ('an offset of 99 hours', '2026-11-20T10:00:00-99:59'),
    ('the year nothing', '0000-01-01T00:00:00Z'),
    ('the last day of the year nothing', '0000-12-31T23:59:59Z'),
    ('the year nothing, at an offset that puts the instant in the year 0001', '0000-12-31T23:30:00-01:00'),
    ('a year of five digits', '10000-01-01T00:00:00Z'),
    ('a year of six digits with a sign', '+002026-11-20T10:00:00Z'),
    ('a year before nothing', '-0001-11-20T10:00:00Z'),
    ('a year of two digits', '26-11-20T10:00:00Z'),
    ('a year of three digits', '999-12-31T23:59:59Z'),
    ('a month of one digit', '2026-1-20T10:00:00Z'),
    ('a day of one digit', '2026-11-2T10:00:00Z'),
    ('an hour of one digit', '2026-11-20T9:00:00Z'),
    ('a minute of one digit', '2026-11-20T10:0:00Z'),
    ('a second of one digit', '2026-11-20T10:00:0Z'),
    ('an instant an offset puts before the year 0001', '0001-01-01T00:00:00+00:01'),
    ('an instant an offset puts a day before the year 0001', '0001-01-01T23:58:59.999+23:59'),
    ('an instant an offset puts past the year 9999', '9999-12-31T23:59:59-00:01'),
    ('an instant an offset puts a day past the year 9999', '9999-12-31T00:01:00-23:59'),
    ('Arabic-Indic digits in the year', '\u0662\u0660\u0662\u0666-11-20T10:00:00Z'),
    ('an Arabic-Indic digit in the second', '2026-11-20T10:00:0\u0660Z'),
    ('fullwidth digits in the day', '2026-11-\uff12\uff10T10:00:00Z'),
    ('a fullwidth digit in the fraction', '2026-11-20T10:00:00.\uff11Z'),
    ('a fullwidth digit in the offset', '2026-11-20T10:00:00+0\uff11:00'),
    ('a fullwidth colon', '2026-11-20T10\uff1a00:00Z'),
    ('a fullwidth T', '2026-11-20\uff3410:00:00Z'),
    ('a fullwidth Z', '2026-11-20T10:00:00\uff3a'),
    ('a minus sign of the mathematical kind in the offset', '2026-11-20T10:00:00\u221201:00'),
    ('an en dash in the date', '2026\u201311\u201320T10:00:00Z'),
    ('a superscript digit', '2026-11-20T10:00:0\xb2Z'),
    ('a lone surrogate after', '2026-11-20T10:00:00Z\ud800'),
]
TEXT_INPUTS: list[tuple[str, str]] = [
    ('empty text', ''),
    ('a name', 'order-assistant'),
    ('a name with a space inside', 'order assistant'),
    ('U+0009 alone, white space in both runtimes', '\t'),
    ('U+0009 around a name, white space in both runtimes', '\tname\t'),
    ('U+000A alone, white space in both runtimes', '\n'),
    ('U+000A around a name, white space in both runtimes', '\nname\n'),
    ('U+000B alone, white space in both runtimes', '\x0b'),
    ('U+000B around a name, white space in both runtimes', '\x0bname\x0b'),
    ('U+000C alone, white space in both runtimes', '\x0c'),
    ('U+000C around a name, white space in both runtimes', '\x0cname\x0c'),
    ('U+000D alone, white space in both runtimes', '\r'),
    ('U+000D around a name, white space in both runtimes', '\rname\r'),
    ('U+0020 alone, white space in both runtimes', ' '),
    ('U+0020 around a name, white space in both runtimes', ' name '),
    ('U+00A0 alone, white space in both runtimes', '\xa0'),
    ('U+00A0 around a name, white space in both runtimes', '\xa0name\xa0'),
    ('U+1680 alone, white space in both runtimes', '\u1680'),
    ('U+1680 around a name, white space in both runtimes', '\u1680name\u1680'),
    ('U+2000 alone, white space in both runtimes', '\u2000'),
    ('U+2000 around a name, white space in both runtimes', '\u2000name\u2000'),
    ('U+2001 alone, white space in both runtimes', '\u2001'),
    ('U+2001 around a name, white space in both runtimes', '\u2001name\u2001'),
    ('U+2002 alone, white space in both runtimes', '\u2002'),
    ('U+2002 around a name, white space in both runtimes', '\u2002name\u2002'),
    ('U+2003 alone, white space in both runtimes', '\u2003'),
    ('U+2003 around a name, white space in both runtimes', '\u2003name\u2003'),
    ('U+2004 alone, white space in both runtimes', '\u2004'),
    ('U+2004 around a name, white space in both runtimes', '\u2004name\u2004'),
    ('U+2005 alone, white space in both runtimes', '\u2005'),
    ('U+2005 around a name, white space in both runtimes', '\u2005name\u2005'),
    ('U+2006 alone, white space in both runtimes', '\u2006'),
    ('U+2006 around a name, white space in both runtimes', '\u2006name\u2006'),
    ('U+2007 alone, white space in both runtimes', '\u2007'),
    ('U+2007 around a name, white space in both runtimes', '\u2007name\u2007'),
    ('U+2008 alone, white space in both runtimes', '\u2008'),
    ('U+2008 around a name, white space in both runtimes', '\u2008name\u2008'),
    ('U+2009 alone, white space in both runtimes', '\u2009'),
    ('U+2009 around a name, white space in both runtimes', '\u2009name\u2009'),
    ('U+200A alone, white space in both runtimes', '\u200a'),
    ('U+200A around a name, white space in both runtimes', '\u200aname\u200a'),
    ('U+2028 alone, white space in both runtimes', '\u2028'),
    ('U+2028 around a name, white space in both runtimes', '\u2028name\u2028'),
    ('U+2029 alone, white space in both runtimes', '\u2029'),
    ('U+2029 around a name, white space in both runtimes', '\u2029name\u2029'),
    ('U+202F alone, white space in both runtimes', '\u202f'),
    ('U+202F around a name, white space in both runtimes', '\u202fname\u202f'),
    ('U+205F alone, white space in both runtimes', '\u205f'),
    ('U+205F around a name, white space in both runtimes', '\u205fname\u205f'),
    ('U+3000 alone, white space in both runtimes', '\u3000'),
    ('U+3000 around a name, white space in both runtimes', '\u3000name\u3000'),
    ('U+001C alone, a character of a name', '\x1c'),
    ('U+001C around a name, a character of a name', '\x1cname\x1c'),
    ('U+001D alone, a character of a name', '\x1d'),
    ('U+001D around a name, a character of a name', '\x1dname\x1d'),
    ('U+001E alone, a character of a name', '\x1e'),
    ('U+001E around a name, a character of a name', '\x1ename\x1e'),
    ('U+001F alone, a character of a name', '\x1f'),
    ('U+001F around a name, a character of a name', '\x1fname\x1f'),
    ('U+0085 alone, a character of a name', '\x85'),
    ('U+0085 around a name, a character of a name', '\x85name\x85'),
    ('U+FEFF alone, a character of a name', '\ufeff'),
    ('U+FEFF around a name, a character of a name', '\ufeffname\ufeff'),
    ('U+180E alone, a character of a name', '\u180e'),
    ('U+180E around a name, a character of a name', '\u180ename\u180e'),
    ('U+200B alone, a character of a name', '\u200b'),
    ('U+200B around a name, a character of a name', '\u200bname\u200b'),
    ('U+200C alone, a character of a name', '\u200c'),
    ('U+200C around a name, a character of a name', '\u200cname\u200c'),
    ('U+200D alone, a character of a name', '\u200d'),
    ('U+200D around a name, a character of a name', '\u200dname\u200d'),
    ('U+2060 alone, a character of a name', '\u2060'),
    ('U+2060 around a name, a character of a name', '\u2060name\u2060'),
    ('U+0000 alone, a character of a name', '\x00'),
    ('U+0000 around a name, a character of a name', '\x00name\x00'),
    ('U+007F alone, a character of a name', '\x7f'),
    ('U+007F around a name, a character of a name', '\x7fname\x7f'),
    ('every white-space character and nothing else', '\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000'),
    ('every white-space character around a name', '\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000name\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000'),
    ('white space before a name only', ' \t name'),
    ('white space after a name only', 'name\r\n'),
    ('white space inside a name is kept', ' order\xa0assistant\u3000'),
    ('a byte order mark inside white space', ' \ufeff '),
    ('white space inside two byte order marks', '\ufeff \ufeff'),
    ('a next-line character after white space', 'name \x85'),
    ('a unit separator before white space', '\x1f name'),
    ('fifty spaces', '                                                  '),
    ('a name between fifty spaces', '                                                  name                                                  '),
    ('a lone surrogate between spaces', ' \ud800 '),
]
CURSOR_INPUTS: list[tuple[str, Any, Any]] = [
    ('digits', '7', None),
    ('zero', '0', None),
    ('leading zeros are digits', '007', None),
    ('nineteen digits, as many as the largest number has', '0000000000000000007', None),
    ('a number past the whole numbers a double holds exactly', '9007199254740993', None),
    ('the largest number a BIGINT column holds', '9223372036854775807', None),
    ('one more than the largest number', '9223372036854775808', None),
    ('nineteen nines', '9999999999999999999', None),
    ('twenty digits', '00000000000000000007', None),
    ('four hundred digits', '9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999', None),
    ('a space before and after', ' 7 ', None),
    ('a space after', '7 ', None),
    ('a space before', ' 7', None),
    ('a space alone', ' ', None),
    ('a newline after', '7\n', None),
    ('a tab before', '\t7', None),
    ('a space between digits', '1 0', None),
    ('a minus sign', '-3', None),
    ('a plus sign', '+7', None),
    ('minus zero', '-0', None),
    ('an underscore between digits', '1_0', None),
    ('a thousands separator', '1,000', None),
    ('a fraction', '1.0', None),
    ('a decimal point alone', '1.', None),
    ('an exponent', '1e3', None),
    ('a hexadecimal prefix', '0x10', None),
    ('a binary prefix', '0b11', None),
    ('an octal prefix', '0o17', None),
    ('a letter', 'x', None),
    ('digits then a letter', '7x', None),
    ('the word NaN', 'NaN', None),
    ('the word Infinity', 'Infinity', None),
    ('an Arabic-Indic digit (U+0663)', '\u0663', None),
    ('a Devanagari digit (U+096D)', '\u096d', None),
    ('a fullwidth digit (U+FF17)', '\uff17', None),
    ('a mathematical double-struck digit (U+1D7DF)', '\U0001d7df', None),
    ('a superscript two (U+00B2)', '\xb2', None),
    ('an ASCII digit then an Arabic-Indic one', '1\u0663', None),
    ('no Last-Event-ID and no since: the present', None, None),
    ('an empty Last-Event-ID is none', '', None),
    ('since when there is no Last-Event-ID', None, '5'),
    ('since when the Last-Event-ID is empty', '', '5'),
    ('an empty since is none', None, ''),
    ('the Last-Event-ID wins over since', '7', '5'),
    ('a Last-Event-ID of zero wins over since', '0', '5'),
    ('a Last-Event-ID that is not a cursor is refused though since is one', 'x', '5'),
    ('a since that is not a cursor', None, 'x'),
    ('a since with a minus sign', None, '-3'),
    ('a since with a fraction', None, '1.0'),
    ('a since past the largest number', None, '9223372036854775808'),
    ('a since of the largest number', None, '9223372036854775807'),
]
PAGE_SIZE_INPUTS: list[tuple[str, Any, int, int]] = [
    ('no limit is the default', None, 50, 200),
    ('an empty limit is the default', '', 50, 200),
    ('a limit', '7', 50, 200),
    ('a limit of zero is one', '0', 50, 200),
    ('a limit past the most', '500', 50, 200),
    ('the most', '200', 50, 200),
    ('one past the most', '201', 50, 200),
    ('the largest whole number', '9007199254740991', 50, 200),
    ('one past the largest whole number', '9007199254740992', 50, 200),
    ('four hundred nines', '9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999', 50, 200),
    ('white space around it', '\xa07\n', 50, 200),
    ('leading zeros', '007', 50, 200),
    ('Arabic-Indic digits', '\u0667', 50, 200),
    ('fullwidth digits', '\uff17', 50, 200),
    ('a plus sign', '+7', 50, 200),
    ('a minus sign', '-7', 50, 200),
    ('a fraction', '7.0', 50, 200),
    ('an exponent', '7e0', 50, 200),
    ('an underscore', '7_0', 50, 200),
    ('a space inside', '7 0', 50, 200),
    ('a word', 'seven', 50, 200),
    ('a blank', ' ', 50, 200),
    ('a byte order mark before', '\ufeff7', 50, 200),
]


def refusal(error: AppException) -> dict[str, Any]:
    return {"status": error.status, "error": error.message}


def intake_case(case: dict[str, Any]) -> dict[str, Any]:
    held = dict(case)
    held["now"] = NOW
    verdict, reason = inbox.check_message(case["message"])
    if verdict == "ignore":
        return {**held, "ignored": True}
    if verdict == "refuse":
        return {**held, "status": 400, "error": reason}
    try:
        if case["message"]["type"] == inbox.COMMENT:
            return {**held, "comment": inbox.comment_fields(case["message"], NOW)}
        fields = inbox.row_fields(case["message"], case["topic"], NOW)
    except AppException as error:
        return {**held, **refusal(error)}
    assert fields["message"] == case["message"], case["name"]
    return {**held, "row": {key: value for key, value in fields.items() if key != "message"}}


def _told(changes: Any) -> Any:
    """What a step returned, as the file tells it."""
    if changes is None:
        return None
    if isinstance(changes, inbox.Commented):
        changes = changes.changes
    told = changes if isinstance(changes, list) else [changes]
    return [["comment", change.id, None] if isinstance(change, inbox.Comment)
            else ["message", change.id, change.state] for change in told]


def _standing(row: Any) -> dict[str, Any]:
    return {
        "id": row.id, "seq": row.seq, "type": row.type, "state": row.state,
        "resume": "resume" in row.message, "answered_by": row.answered_by,
        "answered_at": row.answered_at, "assigned_to": row.assigned_to,
        "pending_by": row.pending_by, "pending_at": row.pending_at, "updated_at": row.updated_at,
    }


async def state_case(case: dict[str, Any]) -> dict[str, Any]:
    store = inbox.MemoryInboxStore()
    steps: list[dict[str, Any]] = []
    for step in case["steps"]:
        if "intake" in step:
            fields = inbox.row_fields(step["intake"], step["topic"], step["now"])
            result = await store.intake(fields, step["now"])
        elif "pending" in step:
            result = await store.pending(step["pending"], step["who"], step["now"])
        elif "reopen" in step:
            result = await store.reopen(step["reopen"], step["now"])
        elif "sweep" in step:
            result = await store.sweep(step["sweep"], step["pending_before"])
        else:
            fields = inbox.comment_fields(step["comment"], step["now"])
            result = await store.comment(fields, step["now"])
        steps.append({**step, "changes": _told(result)})
    rows, comments = await store.since(0, 1000)
    held: dict[str, Any] = {
        "name": case["name"], "steps": steps,
        "rows": [_standing(row) for row in sorted(rows, key=lambda row: row.id)],
        "comments": [comment.public() for comment in comments],
    }
    if "detail" in case:
        held["detail"] = {}
        for message_id in case["detail"]:
            found = await store.detail(message_id)
            held["detail"][message_id] = {
                "answer": None if found.answer is None else found.answer.id,
                "comments": [comment.id for comment in found.comments],
                "notifications": [row.id for row in found.notifications],
                "resume_shown": "resume" in found.public()["message"]["message"],
            }
    return held


def reply_case(case: dict[str, Any]) -> dict[str, Any]:
    try:
        method, url, headers, body = inbox.reply_request(case["message"], case["answers"], case["who"])
    except inbox.ReplyError as error:
        return {**case, "status": error.status, "error": error.message}
    return {**case, "request": {"method": method, "url": url, "headers": headers, "body": body}}


def comment_message_case(case: dict[str, Any]) -> dict[str, Any]:
    question = inbox.Row(seq=1, **inbox.row_fields(case["question"], "ask-person", T1))
    message = inbox.comment_message(question, case["text"], case["refer_to"], case["who"],
                                    case["id"], case["now"])
    return {**case, "message": message, "kept": inbox.comment_fields(message, case["now"])}


def answers_case(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return {**case, "answers": inbox.answers_of(case["body"])}
    except AppException as error:
        return {**case, **refusal(error)}


def comment_case(case: dict[str, Any]) -> dict[str, Any]:
    try:
        text, refer_to = inbox.comment_of(case["body"])
    except AppException as error:
        return {**case, **refusal(error)}
    return {**case, "text": text, "refer_to": refer_to}


def _asked(query: Any) -> dict[str, Any]:
    return {
        "since": None if query.since is None else str(query.since), "before_time": query.before_time,
        "before_id": query.before_id, "limit": query.limit, "state": query.state,
        "type": query.type, "assigned_to": query.assigned_to, "q": query.q,
    }


def query_case(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return {**case, "asked": _asked(inbox.messages_query(case["query"]))}
    except AppException as error:
        return {**case, **refusal(error)}


def page_row(held: dict[str, Any]) -> Any:
    message = {"description": held["description"]} if "description" in held else {}
    return inbox.Row(
        id=held["id"], seq=int(held["id"], 16), type=held["type"],
        question_id=held["id"] if held["type"] == "question" else None,
        graph_id=held["graph_id"], correlation_id=held["correlation_id"], node=None, turn=None,
        topic="ask-person", summary=held.get("summary"), message=message, sent_at=held["sent_at"],
        received_at=held["sent_at"], state=held["state"], screening=None, expires_at=None,
        updated_at=held["sent_at"], assigned_to=held.get("assigned_to"))


def page_case() -> dict[str, Any]:
    rows = [page_row(held) for held in PAGE_ROWS]
    queries: list[dict[str, Any]] = []
    for query in PAGE_QUERIES:
        asked = inbox.messages_query(query)
        page = inbox.page_of(inbox.page_rows(rows, asked), asked.limit)
        queries.append({"query": query, "ids": [row["id"] for row in page["messages"]],
                        "next": page["next"], "more": page["more"]})
    return {"name": "seven messages", "rows": PAGE_ROWS, "queries": queries}


def replay_case(case: dict[str, Any]) -> dict[str, Any]:
    rows = [page_row(spec(seq, AT_SEVEN, graph_id="g", correlation_id="c"))
            for seq in case["rows"]]
    comments = [inbox.Comment(id=seq, seq=seq, question_id=QID, author="a", text="t",
                              refer_to=None, created_at=NOW) for seq in case["comments"]]
    queries: list[dict[str, Any]] = []
    for query in case["queries"]:
        after = sorted((row for row in rows if row.seq > query["since"]), key=lambda row: row.seq)
        said = sorted((c for c in comments if c.seq > query["since"]), key=lambda c: c.seq)
        page = inbox.replay_of(after[:query["limit"]], said[:query["limit"]], query["since"],
                               query["limit"])
        queries.append({**query, "messages": [row["seq"] for row in page["messages"]],
                        "comments": [comment["seq"] for comment in page["comments"]],
                        "next": page["next"], "more": page["more"]})
    return {**case, "queries": queries}


def cursor_case(name: str, last_event_id: Any, since: Any) -> dict[str, Any]:
    held = {"name": name, "last_event_id": last_event_id, "since": since}
    try:
        cursor = inbox.stream_cursor(last_event_id, since)
        return {**held, "cursor": None if cursor is None else str(cursor)}
    except AppException as error:
        return {**held, **refusal(error)}


def id_case(name: str, text: Any) -> dict[str, Any]:
    try:
        return {"name": name, "id": text, "message": inbox.message_id_of(text)}
    except AppException as error:
        return {"name": name, "id": text, **refusal(error)}


def settings_case(case: dict[str, Any]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        config = AppConfig(argv=[], app_dir=folder)
        for key, value in {**BASE_SETTINGS, **case["values"]}.items():
            config.set(key, value)
        try:
            settings = inbox.load_settings(config)
        except inbox.InboxError as error:
            return {**case, "error": str(error)}
    return {**case, "settings": {name: getattr(settings, name) for name in SETTINGS_SHOWN}}


def build() -> str:
    document = {
        "contract": "inbox-dashboard",
        "version": 2,
        "description": DESCRIPTION,
        "intake_cases": [intake_case(case) for case in INTAKE_CASES],
        "state_cases": [asyncio.run(state_case(case)) for case in STATE_CASES],
        "reply_cases": [reply_case(case) for case in REPLY_CASES],
        "comment_message_cases": [comment_message_case(case) for case in COMMENT_MESSAGE_CASES],
        "answers_cases": [answers_case(case) for case in ANSWERS_CASES],
        "comment_cases": [comment_case(case) for case in COMMENT_CASES],
        "query_cases": [query_case(case) for case in QUERY_CASES],
        "page_cases": [page_case()],
        "replay_cases": [replay_case(case) for case in REPLAY_CASES],
        "cursor_cases": [cursor_case(*case) for case in CURSOR_INPUTS],
        "page_size_cases": [
            {"name": name, "limit": limit, "default": default, "most": most,
             "size": inbox.page_size(limit, default, most)}
            for name, limit, default, most in PAGE_SIZE_INPUTS
        ],
        "time_cases": [{"name": name, "text": text, "stamp": inbox.stamp_of(text)}
                       for name, text in TIME_INPUTS],
        "text_cases": [{"name": name, "text": text, "trimmed": inbox._trimmed(text),
                        "said": inbox._said(text)} for name, text in TEXT_INPUTS],
        "id_cases": [id_case(name, text) for name, text in ID_CASES],
        "like_cases": [{"name": name, "search": search, "pattern": inbox.like_pattern(search)}
                       for name, search in LIKE_CASES],
        "expired_cases": [{"name": name, "expires_at": expires_at, "now": now,
                           "expired": inbox.expired(expires_at, now)}
                          for name, expires_at, now in EXPIRED_CASES],
        "settings_cases": [settings_case(case) for case in SETTINGS_CASES],
    }
    # ASCII alone: a text case holds a lone surrogate, which no encoding writes
    return json.dumps(document, indent=2, ensure_ascii=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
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
    raise SystemExit(main())
