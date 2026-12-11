"""The built-in agent tools (extensions/agent-tools/agent_tools.py).

The file tools against a workspace built in a temporary directory (a symbolic link that escapes
it, hidden entries, a binary, a file that is not UTF-8, a large file); the in-house HTML reader on
a fixture page; the web sandbox's allowlist and address rules without a network; the web tools
against a fixture site served in-process by aiohttp (pages that link each other, robots.txt,
redirects to allowed, private and foreign hosts, a slow page, a large body, charsets); the clock;
the boot that registers only the tools whose sandbox is configured and fails by name on a bad
one; the health route; the describe output; and the catalog files, which must equal the rows the
module publishes, byte for byte, since the Node.js twin carries the same files.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from aiohttp import web
from patching import set_attribute

from mercury_composable import AppException, FunctionRegistry, Platform, PostOffice, app_config

_TESTS = Path(__file__).resolve().parent
_MODULE = _TESTS.parent / "extensions" / "agent-tools" / "agent_tools.py"

_spec = importlib.util.spec_from_file_location("agent_tools_under_test", _MODULE)
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path, so its attributes are
# unknowable statically - Any tells every analyzer to trust the runtime
tools: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("agent_tools_under_test", tools)
_spec.loader.exec_module(tools)

ROUTES = (
    "file.read",
    "file.write",
    "file.list",
    "file.search",
    "file.extract",
    "web.fetch",
    "web.crawl",
    "graph.schema",
    "graph.query",
    "graph.write",
    "graph.ingest",
    "time.now",
)
STEP_ONE_ROUTES = tuple(r for r in ROUTES if not r.startswith("graph."))
WRITERS = {"file_write", "graph_write", "graph_ingest"}

# the loop's closed schema subset (ToolSchema in the engines' agent loop), as the rows may use it
SCHEMA_KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "pattern",
    "minItems",
    "maxItems",
    "title",
    "description",
    "default",
    "examples",
    "format",
}


# --- configuration -------------------------------------------------------------------------------


@pytest.fixture
def configure() -> Iterator[Callable[[dict[str, Any]], None]]:
    """Set configuration keys for one test and clear them after it (a cleared override reads as
    unset to the module's accessors)."""
    touched: list[str] = []

    def apply(settings: dict[str, Any]) -> None:
        for key, value in settings.items():
            app_config().set(key, value)
            touched.append(key)

    yield apply
    for key in touched:
        app_config().set(key, None)


def _status(call: Callable[[], Any]) -> tuple[int, str]:
    try:
        call()
    except AppException as exc:
        return exc.status, exc.message
    raise AssertionError("expected a refusal")


async def _astatus(coroutine: Any) -> tuple[int, str]:
    try:
        await coroutine
    except AppException as exc:
        return exc.status, exc.message
    raise AssertionError("expected a refusal")


def _probes(block: str) -> list[list[str]]:
    """The rows of a block of probes: the words of every line that is not a comment."""
    return [line.split() for line in block.splitlines() if line and not line.startswith("#")]


def _answers(block: str) -> list[tuple[str, str]]:
    """The rows of a block that says `probe => answer`: every line that is not a comment."""
    lines = [line for line in block.split("\n") if line and not line.startswith("#")]
    return [(probe, answer) for probe, _, answer in (line.partition(" => ") for line in lines)]


def _decoded(text: str) -> str:
    """A probe's text with every \\uXXXX in it as the character it names."""
    return re.sub(r"\\u([0-9a-f]{4})", lambda found: chr(int(found.group(1), 16)), text)


def _told(call: Callable[[], Any]) -> str:
    """What a call answers, as the probes write it: the answer as JSON, the status and the
    message of a refusal, or the message the boot stops with."""
    try:
        return json.dumps(call())
    except AppException as exc:
        return f"{exc.status} {exc.message}"
    except tools.ToolsError as stop:
        return str(stop)


# --- the workspace -------------------------------------------------------------------------------


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    for folder in ("notes", "src", "data", "empty", ".secrets"):
        (root / folder).mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.txt").write_text("outside the workspace\n", encoding="utf-8")
    (root / "notes" / "plan.md").write_text("# Plan\n\nWrite the tools.\n", encoding="utf-8")
    (root / "src" / "app.py").write_text(
        "def main():\n    print('hello')\n\n\ndef helper():\n    pass\n", encoding="utf-8"
    )
    (root / "src" / "util.py").write_text(
        "# TODO: tidy\nvalue = 1\n# todo: later\nTODO_COUNT = 2\n", encoding="utf-8"
    )
    (root / "data" / "blob.bin").write_bytes(b"\x00\x01\x02 not text")
    (root / "data" / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    (root / "data" / "latin.txt").write_bytes(b"caf\xe9\n")
    (root / "big.txt").write_text("x" * (300 * 1024), encoding="utf-8")
    (root / ".secrets" / "token.txt").write_text("hidden\n", encoding="utf-8")
    (root / ".env").write_text("KEY=value\n", encoding="utf-8")
    os.symlink(outside, root / "escape")
    os.symlink(outside / "secret.txt", root / "escape-file")
    return root


@pytest.fixture
def files(workspace: Path, configure: Callable[[dict[str, Any]], None]) -> Any:
    configure({tools.FILE_ROOT: str(workspace)})
    return tools.FileTools(tools.load_file_sandbox())


def test_read_a_text_file(files: Any) -> None:
    reply = files.read({}, {"path": "notes/plan.md"})
    assert reply == {
        "path": "notes/plan.md",
        "bytes": 25,
        "text": "# Plan\n\nWrite the tools.\n",
        "truncated": False,
    }
    # a '..' that stays inside resolves to the file; the reply names the workspace-relative path
    assert files.read({}, {"path": "src/../notes/plan.md"})["path"] == "notes/plan.md"


def test_read_cuts_at_max_bytes_and_the_workspace_limit(
    workspace: Path, configure: Callable[[dict[str, Any]], None]
) -> None:
    configure({tools.FILE_ROOT: str(workspace), tools.FILE_MAX_BYTES: "4096"})
    files = tools.FileTools(tools.load_file_sandbox())
    reply = files.read({}, {"path": "big.txt", "max_bytes": 1000})
    assert (len(reply["text"]), reply["bytes"], reply["truncated"]) == (1000, 300 * 1024, True)
    # the argument is capped by the workspace's limit, never raised past it
    assert len(files.read({}, {"path": "big.txt", "max_bytes": 1_000_000})["text"]) == 4096
    assert len(files.read({}, {"path": "big.txt"})["text"]) == 4096
    assert files.read({}, {"path": "notes/plan.md"})["truncated"] is False


@pytest.mark.parametrize(
    ("path", "status", "message"),
    [
        ("../outside/secret.txt", 400, "outside the workspace"),
        ("/etc/hosts", 400, "not absolute"),
        ("C:\\windows\\win.ini", 400, "not absolute"),
        ("escape/secret.txt", 400, "outside the workspace"),
        ("escape-file", 400, "outside the workspace"),
        (".secrets/token.txt", 400, "hidden"),
        (".env", 400, "hidden"),
        ("nope.txt", 404, "file not found: nope.txt"),
        ("notes", 400, "is a directory"),
        ("data/image.png", 400, "a PNG image"),
        ("data/blob.bin", 400, "(binary)"),
        ("data/latin.txt", 400, "not UTF-8 text"),
    ],
)
def test_read_refuses_by_rule(files: Any, path: str, status: int, message: str) -> None:
    got = _status(lambda: files.read({}, {"path": path}))
    assert got[0] == status, got
    assert message in got[1], got


def test_hidden_entries_are_available_when_the_workspace_exposes_them(
    workspace: Path, configure: Callable[[dict[str, Any]], None]
) -> None:
    configure({tools.FILE_ROOT: str(workspace), tools.FILE_HIDDEN: True})
    files = tools.FileTools(tools.load_file_sandbox())
    assert files.read({}, {"path": ".env"})["text"] == "KEY=value\n"
    listed = [entry["path"] for entry in files.list({}, {})["entries"]]
    assert ".env" in listed
    assert ".secrets" in listed


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("notes/plan.md", "must be a map"),
        ({}, "path is required"),
        ({"path": 3}, "path must be a string"),
        ({"path": "notes/plan.md", "max_bytes": "10"}, "max_bytes must be an integer"),
        ({"path": "notes/plan.md", "max_bytes": True}, "max_bytes must be an integer"),
        ({"path": "notes/plan.md", "max_bytes": 0}, "max_bytes must be at least 1"),
        ({"path": "notes/plan.md", "encoding": "latin-1"}, "file_read does not take encoding"),
    ],
)
def test_arguments_are_checked_against_the_row(files: Any, body: Any, message: str) -> None:
    status, text = _status(lambda: files.read({}, body))
    assert status == 400
    assert message in text, text


# The probes of the number rule and of the switch rule. The Node.js twin's test file carries the
# same two texts, line for line: a value is a number, or a switch, to both packs or to neither.
NUMBER_PROBES = r"""
# a value as JSON, what an argument that is a whole number makes of it - max_bytes of file_read, on a file of 20
# characters: how many it read, or the refusal - and what a setting makes of it - tools.file.max.bytes: the
# number it is, or why the boot stops
5 => 5 | 5
5.0 => 5 | 5
1 => 1 | 1
9007199254740991 => 20 | 9007199254740991
null => 20 | 262144
5.5 => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
0 => 400 max_bytes must be at least 1 | tools.file.max.bytes must be at least 1
-1 => 400 max_bytes must be at least 1 | tools.file.max.bytes must be at least 1
9007199254740992 => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
1e20 => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
1e400 => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
-1e400 => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
true => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
false => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
[5] => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
{} => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
# a text of digits is a number to a setting, with white space around it at most, and never to an argument
"5" => 400 max_bytes must be an integer | 5
" 5 " => 400 max_bytes must be an integer | 5
"\u00a05\u3000" => 400 max_bytes must be an integer | 5
"00000000000000000000005" => 400 max_bytes must be an integer | 5
"9007199254740991" => 400 max_bytes must be an integer | 9007199254740991
"9007199254740992" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"" => 400 max_bytes must be an integer | 262144
"5 0" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"\ufeff5" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"+5" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"-5" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"1_0" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"\u0665" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"\uff15" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"5.0" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"1e1" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"0x5" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"true" => 400 max_bytes must be an integer | tools.file.max.bytes must be an integer
"""

SWITCH_PROBES = r"""
# a value as JSON, what an argument that is a switch makes of it - regex of file_search: the switch it is, or
# the refusal - and what a setting makes of it - tools.file.hidden: the switch it is, or why the boot stops
true => true | true
false => false | false
null => false | false
"" => 400 regex must be true or false | false
"true" => 400 regex must be true or false | true
"TRUE" => 400 regex must be true or false | true
"False" => 400 regex must be true or false | false
" true " => 400 regex must be true or false | true
"yes" => 400 regex must be true or false | tools.file.hidden must be true or false
"no" => 400 regex must be true or false | tools.file.hidden must be true or false
"on" => 400 regex must be true or false | tools.file.hidden must be true or false
"off" => 400 regex must be true or false | tools.file.hidden must be true or false
"1" => 400 regex must be true or false | tools.file.hidden must be true or false
"0" => 400 regex must be true or false | tools.file.hidden must be true or false
"maybe" => 400 regex must be true or false | tools.file.hidden must be true or false
1 => 400 regex must be true or false | tools.file.hidden must be true or false
0 => 400 regex must be true or false | tools.file.hidden must be true or false
5 => 400 regex must be true or false | tools.file.hidden must be true or false
[] => 400 regex must be true or false | tools.file.hidden must be true or false
"""


def test_numbers_and_switches_are_read_by_one_rule_in_both_packs(
    tmp_path: Path, configure: Callable[[dict[str, Any]], None]
) -> None:
    (tmp_path / "twenty.txt").write_text("abcdefghijklmnopqrst", encoding="utf-8")
    (tmp_path / "lines.txt").write_text("abc\na.c\n", encoding="utf-8")
    files = tools.FileTools(tools.FileSandbox(root=tmp_path.resolve()))

    def setting(key: str, value: Any, field: str) -> str:
        configure({tools.FILE_ROOT: str(tmp_path), key: value})
        answer = _told(lambda: getattr(tools.load_file_sandbox(), field))
        configure({key: None})
        return answer

    def read(value: Any) -> int:
        return len(files.read({}, {"path": "twenty.txt", "max_bytes": value})["text"])

    def is_expression(value: Any) -> bool:
        # as an expression a.c is in both lines, as a literal in one
        found = files.search({}, {"pattern": "a.c", "regex": value, "glob": "lines.txt"})
        return len(found["matches"]) == 2

    wrong: list[tuple[str, str, str]] = []
    for written, expected in _answers(NUMBER_PROBES):
        value = json.loads(written)
        argument = _told(lambda value=value: read(value))
        got = f"{argument} | {setting(tools.FILE_MAX_BYTES, value, 'max_bytes')}"
        if got != expected:
            wrong.append((written, expected, got))
    for written, expected in _answers(SWITCH_PROBES):
        value = json.loads(written)
        argument = _told(lambda value=value: is_expression(value))
        got = f"{argument} | {setting(tools.FILE_HIDDEN, value, 'hidden')}"
        if got != expected:
            wrong.append((written, expected, got))
    assert wrong == [], "an argument is what its row says; a setting is a number or a switch"


def test_write_create_overwrite_and_append(files: Any, workspace: Path) -> None:
    created = files.write({}, {"path": "out/reports/summary.md", "content": "# Summary\n"})
    assert created == {"path": "out/reports/summary.md", "bytes": 10, "mode": "create"}
    assert (workspace / "out" / "reports" / "summary.md").read_text(
        encoding="utf-8"
    ) == "# Summary\n"
    status, message = _status(
        lambda: files.write({}, {"path": "out/reports/summary.md", "content": "again"})
    )
    assert status == 409
    assert "exists" in message
    assert (
        files.write({}, {"path": "out/reports/summary.md", "content": "new", "mode": "overwrite"})[
            "mode"
        ]
        == "overwrite"
    )
    assert (
        files.write({}, {"path": "out/reports/summary.md", "content": " more", "mode": "append"})[
            "bytes"
        ]
        == 5
    )
    assert (workspace / "out" / "reports" / "summary.md").read_text(encoding="utf-8") == "new more"
    # Unicode is written as UTF-8 and the byte count is the encoded size
    assert files.write({}, {"path": "out/café.txt", "content": "café"})["bytes"] == 5


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        ({"path": "../x.txt", "content": "a"}, 400, "outside the workspace"),
        ({"path": "/tmp/x.txt", "content": "a"}, 400, "not absolute"),
        ({"path": ".hidden/x.txt", "content": "a"}, 400, "hidden"),
        ({"path": "escape/x.txt", "content": "a"}, 400, "outside the workspace"),
        ({"path": "notes", "content": "a"}, 400, "is a directory"),
        ({"path": ".", "content": "a"}, 400, "is a directory"),
        ({"path": "x.txt", "content": 1}, 400, "content must be a string"),
        ({"path": "x.txt"}, 400, "content is required"),
        (
            {"path": "x.txt", "content": "a", "mode": "replace"},
            400,
            "mode must be one of create, overwrite, append",
        ),
    ],
)
def test_write_refuses_by_rule(files: Any, body: Any, status: int, message: str) -> None:
    got = _status(lambda: files.write({}, body))
    assert got[0] == status, got
    assert message in got[1], got


def test_write_respects_the_extension_list_and_the_size_limit(
    workspace: Path, configure: Callable[[dict[str, Any]], None]
) -> None:
    configure(
        {
            tools.FILE_ROOT: str(workspace),
            tools.FILE_WRITE_EXTENSIONS: ".md, txt",
            tools.FILE_MAX_BYTES: 1024,
        }
    )
    files = tools.FileTools(tools.load_file_sandbox())
    assert files.write({}, {"path": "out/a.txt", "content": "ok"})["bytes"] == 2
    assert files.write({}, {"path": "out/A.MD", "content": "ok"})["bytes"] == 2
    status, message = _status(lambda: files.write({}, {"path": "out/a.py", "content": "x"}))
    assert status == 400
    assert "does not end in .md, .txt" in message
    status, message = _status(lambda: files.write({}, {"path": "out/b.txt", "content": "x" * 1025}))
    assert status == 400
    assert "over the workspace's limit of 1024" in message


def test_write_refuses_a_path_that_runs_through_a_file(files: Any, workspace: Path) -> None:
    for path in ("notes/plan.md/x.txt", "notes/plan.md/deep/x.txt"):
        for mode in ("create", "overwrite", "append"):
            body = {"path": path, "content": "a", "mode": mode}
            assert _status(lambda body=body: files.write({}, body)) == (
                400,
                "notes/plan.md is not a directory",
            )
    assert (workspace / "notes" / "plan.md").read_text(encoding="utf-8") == (
        "# Plan\n\nWrite the tools.\n"
    )


def test_list_skips_a_link_whose_target_is_gone(files: Any, workspace: Path) -> None:
    os.symlink(workspace / "nowhere", workspace / "notes" / "gone")
    assert [e["path"] for e in files.list({}, {"path": "notes"})["entries"]] == ["notes/plan.md"]
    assert [e["path"] for e in files.list({}, {"glob": "notes/*"})["entries"]] == ["notes/plan.md"]
    assert files.search({}, {"pattern": "Plan", "path": "notes"})["files_searched"] == 1


def test_list_the_root_and_a_folder(files: Any) -> None:
    reply = files.list({}, {})
    assert reply["truncated"] is False
    assert [(e["path"], e["type"]) for e in reply["entries"]] == [
        ("big.txt", "file"),
        ("data", "directory"),
        ("empty", "directory"),
        ("notes", "directory"),
        ("src", "directory"),
    ], "hidden entries and links that escape the workspace are not listed"
    big = reply["entries"][0]
    assert big["bytes"] == 300 * 1024
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", big["modified"])
    folder = files.list({}, {"path": "src"})
    assert [e["path"] for e in folder["entries"]] == ["src/app.py", "src/util.py"]
    assert files.list({}, {"path": "empty"}) == {"entries": [], "truncated": False}


def test_list_with_a_glob_and_a_cap(files: Any) -> None:
    assert [e["path"] for e in files.list({}, {"glob": "**/*.py"})["entries"]] == [
        "src/app.py",
        "src/util.py",
    ]
    assert [e["path"] for e in files.list({}, {"path": "src", "glob": "*.py"})["entries"]] == [
        "src/app.py",
        "src/util.py",
    ]
    cut = files.list({}, {"glob": "**/*", "max_entries": 2})
    assert len(cut["entries"]) == 2
    assert cut["truncated"] is True
    assert _status(lambda: files.list({}, {"glob": "/abs/*"}))[0] == 400
    assert _status(lambda: files.list({}, {"path": "notes/plan.md"})) == (
        400,
        "notes/plan.md is not a directory",
    )
    assert _status(lambda: files.list({}, {"path": "nowhere"})) == (
        404,
        "directory not found: nowhere",
    )
    assert files.list({}, {"max_entries": 5000})["truncated"] is False, (
        "over the cap is capped, not refused"
    )


# The tree and the probes of the glob grammar. The Node.js twin's test file carries the same two
# texts, line for line: the walk is each pack's own, so a pattern returns the same entries in both.
GLOB_TREE = r"""
# the tree: a file, a folder, or a link and where it points (outside is a folder beside the workspace)
file README.md
file a.py
file Upper.PY
file src/app.py
file src/util.py
file src/README.md
file src/pkg/mod.py
file src/pkg/deep/leaf.py
file src/pkg/deep/leaf.txt
file docs/guide.md
file docs/api/index.md
file docs/api/v1/ref.md
folder empty
file .env
file .hidden/secret.md
file src/.cache/x.py
file odd/[x].txt
file odd/x.txt
file odd/y.txt
file odd/-.txt
file odd/!.txt
file odd/^.txt
file odd/].txt
file odd/a]b.txt
file odd/star*.txt
file odd/q?.txt
file odd/x.tx
file odd/x.txtt
file odd/noext
file odd/café.txt
file odd/😀.txt
link link-file.py src/app.py
link link-dir docs
link docs/link-pkg src/pkg
link link-out ../outside
link link-dangling nowhere
"""

GLOB_PROBES = r"""
# a path, a glob and the entries file.list returns for them, a folder with a slash at its end
. ** => README.md Upper.PY a.py docs/ docs/api/ docs/api/index.md docs/api/v1/ docs/api/v1/ref.md docs/guide.md docs/link-pkg/ empty/ link-dir/ link-file.py odd/ odd/!.txt odd/-.txt odd/[x].txt odd/].txt odd/^.txt odd/a]b.txt odd/café.txt odd/noext odd/q?.txt odd/star*.txt odd/x.tx odd/x.txt odd/x.txtt odd/y.txt odd/😀.txt src/ src/README.md src/app.py src/pkg/ src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py src/util.py
. **/* => README.md Upper.PY a.py docs/ docs/api/ docs/api/index.md docs/api/v1/ docs/api/v1/ref.md docs/guide.md docs/link-pkg/ empty/ link-dir/ link-file.py odd/ odd/!.txt odd/-.txt odd/[x].txt odd/].txt odd/^.txt odd/a]b.txt odd/café.txt odd/noext odd/q?.txt odd/star*.txt odd/x.tx odd/x.txt odd/x.txtt odd/y.txt odd/😀.txt src/ src/README.md src/app.py src/pkg/ src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py src/util.py
. src/**/** => src/ src/README.md src/app.py src/pkg/ src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py src/util.py
. src/** => src/ src/README.md src/app.py src/pkg/ src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py src/util.py
src ** => src/README.md src/app.py src/pkg/ src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py src/util.py
src/pkg ** => src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py
empty ** =>
. docs/api/** => docs/api/ docs/api/index.md docs/api/v1/ docs/api/v1/ref.md
. **/pkg/** => src/pkg/ src/pkg/deep/ src/pkg/deep/leaf.py src/pkg/deep/leaf.txt src/pkg/mod.py
# a slash at the end: folders only
. **/ => docs/ docs/api/ docs/api/v1/ docs/link-pkg/ empty/ link-dir/ odd/ src/ src/pkg/ src/pkg/deep/
. */ => docs/ empty/ link-dir/ odd/ src/
. src/**/ => src/ src/pkg/ src/pkg/deep/
. src/*.py/ =>
# within a folder, and across folders with **
. * => README.md Upper.PY a.py docs/ empty/ link-dir/ link-file.py odd/ src/
. *.py => a.py link-file.py
. **/*.py => a.py link-file.py src/app.py src/pkg/deep/leaf.py src/pkg/mod.py src/util.py
. src/**/*.py => src/app.py src/pkg/deep/leaf.py src/pkg/mod.py src/util.py
. **/**/*.md => README.md docs/api/index.md docs/api/v1/ref.md docs/guide.md src/README.md
. src/* => src/README.md src/app.py src/pkg/ src/util.py
. src/*/* => src/pkg/deep/ src/pkg/mod.py
. */*.md => docs/guide.md src/README.md
. **/deep => src/pkg/deep/
. **/leaf.* => src/pkg/deep/leaf.py src/pkg/deep/leaf.txt
. src => src/
. src/pkg/deep/leaf.py => src/pkg/deep/leaf.py
. nothing =>
# ** that is not a whole segment is a star; . and empty segments count for nothing
. **.py => a.py link-file.py
. src/**.py => src/app.py src/util.py
. src/*** => src/README.md src/app.py src/pkg/ src/util.py
. ./src/*.py => src/app.py src/util.py
. src/./*.py => src/app.py src/util.py
. src//*.py => src/app.py src/util.py
# names are matched with their case
. *.PY => Upper.PY
. upper.py =>
. [Uu]pper.* => Upper.PY
# classes: ! first negates, ^ is a member, a ] first is a member, a range written backwards holds nothing,
# a [ that never closes is itself, and no class matches the slash
. odd/[x].txt => odd/x.txt
. odd/[[]x].txt => odd/[x].txt
. odd/[xy].txt => odd/x.txt odd/y.txt
. odd/[!x].txt => odd/!.txt odd/-.txt odd/].txt odd/^.txt odd/y.txt odd/😀.txt
. odd/[^x].txt => odd/^.txt odd/x.txt
. odd/[x-y].txt => odd/x.txt odd/y.txt
. odd/[y-x].txt =>
. odd/[]].txt => odd/].txt
. odd/[!]].txt => odd/!.txt odd/-.txt odd/^.txt odd/x.txt odd/y.txt odd/😀.txt
. odd/[]x].txt => odd/].txt odd/x.txt
. odd/[-x].txt => odd/-.txt odd/x.txt
. odd/[x-].txt => odd/-.txt odd/x.txt
. odd/[.txt =>
. odd/[x.txt =>
. odd/[!].txt =>
. odd/a[]]b.txt => odd/a]b.txt
. odd/star[*].txt => odd/star*.txt
. odd/star*.txt => odd/star*.txt
. odd/q[?].txt => odd/q?.txt
. odd[!x]x.txt =>
. odd[+-a]x.txt =>
# ? is one character, whatever its size
. odd/?.txt => odd/!.txt odd/-.txt odd/].txt odd/^.txt odd/x.txt odd/y.txt odd/😀.txt
. odd/??.txt => odd/q?.txt
. odd/caf?.txt => odd/café.txt
. odd/x.tx? => odd/x.txt
. odd/*.t* => odd/!.txt odd/-.txt odd/[x].txt odd/].txt odd/^.txt odd/a]b.txt odd/café.txt odd/q?.txt odd/star*.txt odd/x.tx odd/x.txt odd/x.txtt odd/y.txt odd/😀.txt
# hidden entries are not exposed
. .* =>
. **/.cache/* =>
# a link is an entry: it is shown when it stays inside the workspace and something is there, and a
# pattern never goes through it; the path argument is resolved first, links followed
. link-* => link-dir/ link-file.py
. link-file.py => link-file.py
. link-dir => link-dir/
. link-dir/* =>
. link-dir/** => link-dir/
. docs/link-pkg/** => docs/link-pkg/
. **/mod.py => src/pkg/mod.py
. link-out =>
. link-out/* =>
. link-dangling =>
link-dir * => docs/api/ docs/guide.md docs/link-pkg/
# refused by rule
. .. => 400 glob is not a valid pattern (no .. in a pattern)
. ../* => 400 glob is not a valid pattern (no .. in a pattern)
. src/../*.md => 400 glob is not a valid pattern (no .. in a pattern)
. /abs/* => 400 glob is not a valid pattern (a pattern is relative to path)
. \abs => 400 glob is not a valid pattern (a pattern is relative to path)
. C:\x => 400 glob is not a valid pattern (a pattern is relative to path)
. C:x => 400 glob is not a valid pattern (a pattern is relative to path)
. . => 400 glob is not a valid pattern (it names no entry)
. ./ => 400 glob is not a valid pattern (it names no entry)
"""


@pytest.fixture
def glob_files(tmp_path: Path, configure: Callable[[dict[str, Any]], None]) -> Any:
    """The file tools over the tree GLOB_TREE describes."""
    root = tmp_path / "root"
    (tmp_path / "outside").mkdir()
    root.mkdir()
    for kind, name, *target in _probes(GLOB_TREE):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == "file":
            path.write_text(f"{name}\n", encoding="utf-8")
        elif kind == "folder":
            path.mkdir()
        else:
            os.symlink(root / target[0], path)
    configure({tools.FILE_ROOT: str(root)})
    return tools.FileTools(tools.load_file_sandbox())


def _listed(files: Any, path: str, glob: str) -> str:
    """What file.list answers for a path and a glob, as the probes write it: the entries, a
    folder with a slash at its end, or the status and the message of a refusal."""
    try:
        entries = files.list({}, {"path": path, "glob": glob, "max_entries": 2000})["entries"]
    except AppException as exc:
        return f"{exc.status} {exc.message}"
    return " ".join(e["path"] + ("/" if e["type"] == "directory" else "") for e in entries)


def test_a_glob_returns_the_same_entries_in_both_packs(glob_files: Any) -> None:
    wrong: list[tuple[str, str, str]] = []
    for line in GLOB_PROBES.split("\n"):
        if not line or line.startswith("#"):
            continue
        probe, _, expected = line.partition(" =>")
        path, glob = probe.split()
        got = _listed(glob_files, path, glob)
        if got != expected.strip():
            wrong.append((probe, expected.strip(), got))
    assert wrong == [], "a pattern that ends in ** names everything beneath"
    assert _listed(glob_files, ".", " ") == (
        "400 glob is not a valid pattern (a pattern is relative to path)"
    )


def test_a_search_walks_the_files_its_glob_names(glob_files: Any) -> None:
    everything = glob_files.search({}, {"pattern": "leaf", "glob": "**"})
    assert everything["files_searched"] == 28, "every file beneath, a link to a file among them"
    assert [m["path"] for m in everything["matches"]] == [
        "src/pkg/deep/leaf.py",
        "src/pkg/deep/leaf.txt",
    ]
    assert glob_files.search({}, {"pattern": "leaf"})["files_searched"] == 28
    beneath = glob_files.search({}, {"pattern": "leaf", "glob": "src/**"})
    assert beneath["files_searched"] == 6
    assert len(beneath["matches"]) == 2
    assert glob_files.search({}, {"pattern": "leaf", "glob": "*/"})["files_searched"] == 0, (
        "a pattern that ends in a slash names folders, and a search reads files"
    )


def test_the_walk_reads_only_the_folders_a_pattern_can_reach(
    glob_files: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []
    scandir = os.scandir

    def counting(path: str) -> Any:
        read.append(os.path.relpath(path, glob_files.root))
        return scandir(path)

    set_attribute(monkeypatch, tools.os, "scandir", counting)
    assert _listed(glob_files, ".", "src/pkg/*.py") == "src/pkg/mod.py"
    assert sorted(read) == [".", "src", "src/pkg"], (
        "a folder is entered only when its name matches the segment at its level"
    )
    read.clear()
    assert _listed(glob_files, ".", "src/**/*.py") == (
        "src/app.py src/pkg/deep/leaf.py src/pkg/mod.py src/util.py"
    )
    assert sorted(read) == [".", "src", "src/.cache", "src/pkg", "src/pkg/deep"], (
        "beneath the first ** every folder is entered"
    )


def test_search_literal_regex_case_and_context(files: Any) -> None:
    reply = files.search({}, {"pattern": "todo"})
    assert reply["files_searched"] == 5, "text files only - the binaries are skipped"
    assert reply["truncated"] is False
    assert [(m["path"], m["line"], m["text"]) for m in reply["matches"]] == [
        ("src/util.py", 1, "# TODO: tidy"),
        ("src/util.py", 3, "# todo: later"),
        ("src/util.py", 4, "TODO_COUNT = 2"),
    ]
    assert [
        m["line"] for m in files.search({}, {"pattern": "TODO", "case_sensitive": True})["matches"]
    ] == [1, 4]
    assert [
        m["line"] for m in files.search({}, {"pattern": r"def \w+\(", "regex": True})["matches"]
    ] == [1, 5]
    assert files.search({}, {"pattern": r"def \w+\("})["matches"] == [], (
        "without regex the pattern is literal"
    )
    scoped = files.search({}, {"pattern": "e", "path": "notes"})
    assert {m["path"] for m in scoped["matches"]} == {"notes/plan.md"}
    assert {
        m["path"] for m in files.search({}, {"pattern": "e", "glob": "**/*.md"})["matches"]
    } == {"notes/plan.md"}
    context = files.search({}, {"pattern": "value", "context": 1})["matches"][0]
    assert (context["before"], context["after"]) == (["# TODO: tidy"], ["# todo: later"])
    first = files.search({}, {"pattern": "value", "context": 3})["matches"][0]
    assert first["before"] == ["# TODO: tidy"], "context stops at the top of the file"


def test_search_caps_and_refusals(
    workspace: Path, configure: Callable[[dict[str, Any]], None]
) -> None:
    configure({tools.FILE_ROOT: str(workspace), tools.FILE_LINE_MAX_CHARS: 20})
    files = tools.FileTools(tools.load_file_sandbox())
    cut = files.search({}, {"pattern": "todo", "max_results": 2})
    assert len(cut["matches"]) == 2
    assert cut["truncated"] is True
    long_line = files.search({}, {"pattern": "xxxx"})["matches"][0]
    assert len(long_line["text"]) == 20, "a line is cut to tools.file.line.max.chars"
    status, message = _status(lambda: files.search({}, {"pattern": "(", "regex": True}))
    assert status == 400
    assert "not a valid regular expression" in message
    assert _status(lambda: files.search({}, {"pattern": ""})) == (400, "pattern must not be empty")
    assert files.search({}, {"pattern": "a", "context": 9})["matches"], (
        "over the cap is capped, not refused"
    )
    assert _status(lambda: files.search({}, {"pattern": "a", "path": "../"}))[0] == 400


def test_search_counts_lines_by_the_line_feed(files: Any, workspace: Path) -> None:
    first = "one\rtwo\x0bthree\x0cfour\x1cfive\x1dsix\x1eseven\x85eight\u2028nine\u2029ten"
    (workspace / "lines.txt").write_bytes(f"{first}\r\neleven\nneedle\n".encode())

    def found(pattern: str) -> list[tuple[int, str]]:
        reply = files.search({}, {"pattern": pattern, "glob": "lines.txt"})
        return [(m["line"], m["text"]) for m in reply["matches"]]

    assert found("needle") == [(3, "needle")], "a line ends at a line feed, and nowhere else"
    assert found("eleven") == [(2, "eleven")]
    assert found("four") == [(1, first)], "the carriage return before a line feed ends the line"


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The child processes started during a test, in the order they were started."""
    started: list[Any] = []
    popen = subprocess.Popen

    def recording(*args: Any, **kwargs: Any) -> Any:
        child = popen(*args, **kwargs)
        started.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", recording)
    return started


@pytest.mark.asyncio
async def test_a_search_by_regular_expression_ends_at_its_bound(
    workspace: Path, configure: Callable[[dict[str, Any]], None], children: list[Any]
) -> None:
    (workspace / "long.txt").write_text("a" * 40 + "b\n", encoding="utf-8")
    configure({tools.FILE_ROOT: str(workspace), "tools.file.search.timeout.ms": 400})
    files = tools.FileTools(tools.load_file_sandbox())
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    ticking = asyncio.create_task(tick())
    await asyncio.sleep(0.05)
    began, before = time.perf_counter(), ticks
    # the host runs a handler in a thread of its pool, and so does the test
    body = {"pattern": "(a+)+$", "regex": True, "glob": "long.txt"}
    outcome = await _astatus(asyncio.to_thread(files.search, {}, body))
    took = time.perf_counter() - began
    ticking.cancel()
    refusal = (
        "the search did not finish within 400 ms (tools.file.search.timeout.ms) - a simpler "
        "regular expression, or a narrower path or glob, finishes sooner"
    )
    assert outcome == (408, refusal)
    assert took < 3, "the search ends at its bound, whatever the expression"
    assert ticks - before >= 10, "the host went on while the expression ran"
    assert [child.returncode is not None for child in children] == [True], (
        "the child was ended and waited for: nothing is left running"
    )


def test_a_child_whose_host_does_not_end_it_ends_itself(
    workspace: Path,
    configure: Callable[[dict[str, Any]], None],
    children: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Never:
        """A timer that never fires: nothing in the host ends the child at the bound."""

        daemon = True

        def __init__(self, *_arguments: Any):
            self.started = False

        def start(self) -> None:
            self.started = True

        def cancel(self) -> None:
            self.started = False

    set_attribute(monkeypatch, tools.threading, "Timer", Never)
    (workspace / "long.txt").write_text("a" * 40 + "b\n", encoding="utf-8")
    configure({tools.FILE_ROOT: str(workspace), "tools.file.search.timeout.ms": 200})
    files = tools.FileTools(tools.load_file_sandbox())
    began = time.perf_counter()
    body = {"pattern": "(a+)+$", "regex": True, "glob": "long.txt"}
    assert _status(lambda: files.search({}, body)) == (
        500,
        "the search by regular expression ended before it answered",
    )
    took = time.perf_counter() - began
    assert 1 <= took < 4, "the child ended itself a second after the bound"
    assert [child.returncode for child in children] == [1]


def test_a_search_by_regular_expression_runs_outside_the_host_and_leaves_nothing_running(
    files: Any, children: list[Any]
) -> None:
    found = files.search({}, {"pattern": r"def \w+\(", "regex": True})
    assert [(m["path"], m["line"]) for m in found["matches"]] == [
        ("src/app.py", 1),
        ("src/app.py", 5),
    ]
    cased = files.search(
        {}, {"pattern": "TODO|later", "regex": True, "case_sensitive": True, "context": 1}
    )
    assert [(m["line"], m["before"], m["after"]) for m in cased["matches"]] == [
        (1, [], ["value = 1"]),
        (3, ["value = 1"], ["TODO_COUNT = 2"]),
        (4, ["# todo: later"], []),
    ]
    cut = files.search({}, {"pattern": "t.d.", "regex": True, "max_results": 2})
    assert (len(cut["matches"]), cut["truncated"]) == (2, True)
    for body in (
        {"pattern": "(", "regex": True},
        {"pattern": "(", "regex": True, "path": "empty"},
        {"pattern": "(" * 30000 + "a" + ")" * 30000, "regex": True},
    ):
        status, message = _status(lambda body=body: files.search({}, body))
        assert status == 400, "an expression that cannot be compiled is refused, files or none"
        assert message.startswith("pattern is not a valid regular expression (")
    assert files.search({}, {"pattern": "todo"})["files_searched"] == 5
    assert len(children) == 6, "a child for each search by regular expression, none for a literal"
    assert [child.returncode is not None for child in children] == [True] * 6, (
        "each child was ended and waited for"
    )


def test_a_literal_is_searched_in_the_host_in_a_time_bounded_by_the_line(
    files: Any, workspace: Path, children: list[Any]
) -> None:
    (workspace / "wide.txt").write_text("a" * 300_000 + "\nNeedle In The Hay\n", encoding="utf-8")
    # a line of one letter, a line that repeats its own start, and a line with a character of two units
    repeated = "aab" * 31 + "aac"
    said = (
        f"A Long Line of plain words, with one sign {chr(0x1F600)} in the middle of it, "
        "goes on past 64 units"
    )
    (workspace / "wider.txt").write_text(f"{'a' * 600_000}\n{repeated}\n{said}\n", encoding="utf-8")
    # literals that nearly match at every place of a line
    for pattern, glob in (
        ("a" * 40_000 + "b", "wide.txt"),
        ("a" * 150_000 + "b" + "a" * 150_000, "wider.txt"),
        ("ab" + "a" * 299_998, "wider.txt"),
    ):
        began = time.perf_counter()
        assert files.search({}, {"pattern": pattern, "glob": glob})["matches"] == []
        assert time.perf_counter() - began < 5, (
            "a literal of any length costs the length of the line"
        )
    found = files.search({}, {"pattern": "needle in the HAY", "glob": "wide.txt"})
    assert [(m["line"], m["text"]) for m in found["matches"]] == [(2, "Needle In The Hay")]
    cased = {"pattern": "needle in the HAY", "glob": "wide.txt", "case_sensitive": True}
    assert files.search({}, cased)["matches"] == []
    # literals of 64 units and of more: the same answers on either side of that length
    for pattern, lines in (
        (repeated[3:], [2]),
        (repeated[3:67], [2]),
        (repeated[3:68], [2]),
        (said[2:].upper(), [3]),
        (said[2:] + "!", []),
    ):
        long = files.search({}, {"pattern": pattern, "glob": "wider.txt"})
        assert [m["line"] for m in long["matches"]] == lines, pattern
    cased = {"pattern": said[2:].upper(), "glob": "wider.txt", "case_sensitive": True}
    assert files.search({}, cased)["matches"] == []
    assert children == [], "a literal needs no child"


def test_a_byte_order_mark_is_no_part_of_a_text(files: Any, workspace: Path) -> None:
    mark = b"\xef\xbb\xbf"
    (workspace / "bom.txt").write_bytes(mark + b"# title\nbody\n")
    (workspace / "bom.html").write_bytes(mark + b"<html><body><p>hello</p></body></html>")
    (workspace / "two.txt").write_bytes(mark + mark + b"x\n")
    assert files.read({}, {"path": "bom.txt"}) == {
        "path": "bom.txt",
        "bytes": 16,
        "text": "# title\nbody\n",
        "truncated": False,
    }
    assert files.read({}, {"path": "bom.txt", "max_bytes": 4})["text"] == "#"
    assert files.read({}, {"path": "bom.txt", "max_bytes": 2})["text"] == ""
    assert files.read({}, {"path": "two.txt"})["text"] == "\ufeffx\n", "the mark at the start, once"
    first = files.search({}, {"pattern": "^#", "regex": True, "glob": "bom.txt"})["matches"]
    assert [(m["line"], m["text"]) for m in first] == [(1, "# title")]
    assert (
        files.search({}, {"pattern": "title", "glob": "bom.txt"})["matches"][0]["text"] == "# title"
    )
    assert files.extract({}, {"path": "bom.txt"})["text"] == "--- page 1 ---\n# title\nbody"
    assert files.extract({}, {"path": "bom.html"})["text"] == "--- page 1 ---\nhello"
    for charset, data, text in (
        (None, mark + b"User-agent: *\n", "User-agent: *\n"),
        ("utf-8", mark + b"hi", "hi"),
        ("utf-16le", b"\xff\xfeh\x00i\x00", "hi"),
        ("iso-8859-1", mark + b"hi", "\u00ef\u00bb\u00bfhi"),
    ):
        body = tools.Fetched("http://h/x", 200, "text/plain", charset, data, False)
        assert tools.decode_body(body) == text, charset


def test_a_walk_looks_at_the_scan_limit_and_says_that_it_was_cut(
    glob_files: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []
    scandir = os.scandir

    def counting(path: str) -> Any:
        read.append(os.path.relpath(path, glob_files.root))
        return scandir(path)

    set_attribute(monkeypatch, tools.os, "scandir", counting)
    set_attribute(monkeypatch, tools, "SCAN_LIMIT", 5)
    cut = glob_files.list({}, {"glob": "**/nothing-is-named-so"})
    assert cut == {"entries": [], "truncated": True}, "the walk stopped, and the result says so"
    assert read == ["."], "five entries of the root were looked at, and no folder beneath it"
    listed = glob_files.list({}, {})
    assert listed["truncated"] is True
    assert len(listed["entries"]) <= 5
    searched = glob_files.search({}, {"pattern": "leaf", "glob": "**/leaf.*"})
    assert searched["truncated"] is True
    assert searched["files_searched"] <= 5
    # a folder of two entries: the walk is cut only when an entry is left
    set_attribute(monkeypatch, tools, "SCAN_LIMIT", 2)
    for body in ({"path": "src/pkg/deep"}, {"path": "src/pkg/deep", "glob": "*"}):
        whole = glob_files.list({}, body)
        assert ([e["path"] for e in whole["entries"]], whole["truncated"]) == (
            ["src/pkg/deep/leaf.py", "src/pkg/deep/leaf.txt"],
            False,
        ), body
    set_attribute(monkeypatch, tools, "SCAN_LIMIT", 1)
    for body in ({"path": "src/pkg/deep"}, {"path": "src/pkg/deep", "glob": "*"}):
        part = glob_files.list({}, body)
        assert (len(part["entries"]), part["truncated"]) == (1, True), body


# --- HTML to text --------------------------------------------------------------------------------

PAGE = """<!DOCTYPE html><html><head><title> Page   Title </title><meta charset="utf-8">
<style>body { color: red }</style><script>var x = "<p>not text</p>";</script></head>
<body><header><a href="/">Site</a></header><nav><ul><li><a href="/menu">Menu</a></li></ul></nav>
<main><h1>Heading &amp; more</h1><p>First paragraph with a <a href="/docs/a#section">link to A</a>,
<code>inline code</code> and caf&eacute;.</p><ul><li>one</li><li>two <ul><li>nested</li></ul></li></ul>
<pre>line 1
  line 2</pre><p>Line<br>break</p><table><tr><th>H1</th><th>H2</th></tr><tr><td>c1</td><td>c2</td></tr></table>
<a href="mailto:x@example.com">mail</a> <a href="#top">top</a> <a href="https://other.example/x">other</a>
<a href="/docs/a">again</a><img src="pic.png" alt="pic"></main><footer>Footer text</footer></body></html>"""


def test_html_to_text_drops_chrome_and_keeps_the_readable_text() -> None:
    title, text, links = tools.html_to_text(PAGE, "https://site.example/docs/index.html")
    assert title == "Page Title"
    blocks = text.split("\n\n")
    assert blocks[0] == "Heading & more"
    assert blocks[1] == "First paragraph with a link to A, inline code and café."
    assert blocks[2:5] == ["- one", "- two", "  - nested"]
    assert blocks[5] == "line 1\n  line 2"
    assert blocks[6] == "Line break"
    assert "H1 H2" in blocks[7]
    assert "c1 c2" in blocks[8]
    for dropped in ("Menu", "Site", "Footer text", "color: red", "not text"):
        assert dropped not in text
    assert links == ["https://site.example/docs/a", "https://other.example/x"], (
        "absolute, in order, without fragments or duplicates; mailto and #anchors left out"
    )


def test_html_to_markdown_keeps_headings_lists_links_and_code() -> None:
    _title, text, _links = tools.html_to_text(PAGE, "https://site.example/", markdown=True)
    blocks = text.split("\n\n")
    assert blocks[0] == "# Heading & more"
    assert (
        blocks[1]
        == "First paragraph with a [link to A](https://site.example/docs/a#section), `inline code` and café."
    )
    assert blocks[2:5] == ["- one", "- two", "  - nested"]
    assert blocks[5] == "```\nline 1\n  line 2\n```"
    assert "[other](https://other.example/x)" in text


def test_html_to_text_drops_chrome_marked_by_role_or_hidden() -> None:
    page = (
        '<body><div role="navigation"><h3>Navigation</h3><ul><li><a href="/i">index</a></li></ul></div>'
        '<div role="banner">Banner</div><span aria-hidden="true">hidden icon</span>'
        '<div class="body"><h1>Topic</h1><p>Real <img src="x.png" alt="x"> text.</p></div>'
        '<div role="contentinfo">Copyright</div><div role="main">Kept</div></body>'
    )
    _title, text, links = tools.html_to_text(page, "https://h/")
    assert text == "Topic\n\nReal text.\n\nKept"
    assert links == [], "a link inside dropped chrome is not collected"


def test_html_to_text_survives_broken_markup() -> None:
    title, text, links = tools.html_to_text(
        "<p>unclosed <b>bold <a href='x'>link</p><div>next</div></span>", "https://h/"
    )
    assert title == ""
    assert text == "unclosed bold link\n\nnext"
    assert links == ["https://h/x"]
    assert tools.html_to_text("", "")[1] == ""


def test_html_names_match_the_tables_own_keys_only() -> None:
    assert tools.html_to_text("<p>a &constructor; b &valueOf; c &lt; d</p>")[1] == (
        "a &constructor; b &valueOf; c < d"
    )
    page = "<p>before</p><constructor>inside</constructor><p>after</p>"
    assert tools.html_to_text(page)[1] == "before\n\ninside\n\nafter"
    assert tools.html_to_text(page, markdown=True)[1] == "before\n\ninside\n\nafter", (
        "an element that is no heading is not read as one"
    )


def test_a_link_scheme_is_read_in_any_case() -> None:
    page = (
        '<p><a href="JavaScript:run()">one</a> <a href="MAILTO:x@example.com">two</a> '
        '<a href="Tel:+1">three</a> <a href="/ok">four</a></p>'
    )
    _title, text, links = tools.html_to_text(page, "https://h/", markdown=True)
    assert links == ["https://h/ok"], "a script, a mail and a phone link are no links to follow"
    assert text == "one two three [four](https://h/ok)"


def test_an_address_that_cannot_be_read_stays_as_written() -> None:
    page = (
        '<p><a href="http://[bad">one</a> <a href="//[bad/x">two</a> '
        '<a href="http://h:port/x">three</a> <a href="/ok">four</a></p>'
    )
    _title, text, links = tools.html_to_text(page, "https://h/")
    assert text == "one two three four"
    assert links == ["http://[bad", "//[bad/x", "http://h:port/x", "https://h/ok"]


# The probes of a link. The Node.js twin's test file carries the same text, line for line.
LINK_PROBES = r"""
# a link as a page at http://h/dir/page?q=1 writes it - \uXXXX for a character that cannot stand in a line - and
# the address it names, a dash for a target that is no link to follow
# a reference is read at the page's address: from its scheme, its host, its folder or itself
/docs/a => http://h/docs/a
b => http://h/dir/b
./b => http://h/dir/b
../b => http://h/b
../../b => http://h/b
b/../c/./d/ => http://h/dir/c/d/
?x=2 => http://h/dir/page?x=2
b?x=2#top => http://h/dir/b?x=2#top
//other.example/x => http://other.example/x
//OTHER.example:80/x => http://other.example/x
https://h/x => https://h/x
HTTP://H:80/x/../y#frag => http://h/y#frag
http://h./x => http://h./x
http:x => http://h/dir/x
http:/x => http://h/x
https:x => https:x
# what a browser strips is gone before the scheme is read
\u0020/docs/a\u0020 => http://h/docs/a
\u0009/docs/a\u000a => http://h/docs/a
/do\u0009cs/\u000aa => http://h/docs/a
\u0020javascript:run() => -
\u0009JavaScript:run() => -
java\u000ascript:run() => -
\u0020mailto:x@example.com => -
\u0020Tel:+1 => -
\u0020#top => -
\u0020\u0009 => -
\u00a0/docs/a => http://h/dir/%C2%A0/docs/a
# a backslash is no slash: it is a character a URI does not carry as it is
\\other.example\x => http://h/dir/%5C%5Cother.example%5Cx
/a\b?c\d => http://h/a%5Cb?c%5Cd
# the form of the path and the query
/a b?c d => http://h/a%20b?c%20d
/café => http://h/caf%C3%A9
/%41%2f => http://h/A%2F
# no web address: the target stays as it is written
ftp://h/x => ftp://h/x
x:y => x:y
data:text/plain,hi => data:text/plain,hi
http://[bad => http://[bad
http://h:port/x => http://h:port/x
http://0177.0.0.1/ => http://0177.0.0.1/
//h:99999/x => //h:99999/x
"""


def test_a_link_is_read_as_a_browser_reads_it() -> None:
    wrong: list[tuple[str, str, str, list[str]]] = []
    for written, expected in _answers(LINK_PROBES):
        page = f'<p><a href="{_decoded(written)}">x</a></p>'
        _title, text, links = tools.html_to_text(page, "http://h/dir/page?q=1", markdown=True)
        got = "-" if text == "x" else text[4:-1]
        followed = [] if got == "-" else [got.split("#", 1)[0]]
        if (got, links) != (expected, followed):
            wrong.append((written, expected, got, links))
    assert wrong == [], "a link names one address in both packs, written in one form"


# --- the web sandbox without a network -----------------------------------------------------------


def test_host_rules_are_parsed_with_scheme_and_port() -> None:
    rules = tools.parse_host_rules(
        (
            "docs.example.com",
            "*.example.org",
            "http://127.0.0.1",
            "host:8443",
            "http://[::1]:8080",
            "HTTPS://Upper.Example.Com.",
        )
    )
    assert [(r.pattern, r.scheme, r.port) for r in rules] == [
        ("docs.example.com", "https", None),
        ("*.example.org", "https", None),
        ("127.0.0.1", "http", None),
        ("host", "https", 8443),
        ("::1", "http", 8080),
        ("upper.example.com", "https", None),
    ]
    assert [str(r) for r in rules[:4]] == [
        "docs.example.com",
        "*.example.org",
        "http://127.0.0.1",
        "https://host:8443",
    ]
    for bad, message in (
        ("https://x/path", "not a host pattern"),
        ("ftp://x", "scheme must be http or https"),
        ("host:abc", "port must be a number"),
        ("host:70000", "between 1 and 65535"),
        ("user@host", "not a host pattern"),
    ):
        with pytest.raises(tools.ToolsError) as failure:
            tools.parse_host_rules((bad,))
        assert message in str(failure.value)


def test_an_allowlist_entry_that_starts_with_a_class_is_a_pattern() -> None:
    rules = tools.parse_host_rules(
        (
            "[ab].example.com",
            "[ab].example.com:8443",
            "http://[!ab].example.org",
            "[::1]:8080",
            "[127.0.0.1]",
            "x[y.example.net",
        )
    )
    assert [(r.pattern, r.scheme, r.port) for r in rules] == [
        ("[ab].example.com", "https", None),
        ("[ab].example.com", "https", 8443),
        ("[!ab].example.org", "http", None),
        ("::1", "https", 8080),
        ("127.0.0.1", "https", None),
        ("x[y.example.net", "https", None),
    ]
    for bad in ("[::1]x", "[::1", "[ab.example.com"):
        with pytest.raises(tools.ToolsError) as failure:
            tools.parse_host_rules((bad,))
        assert f"{bad} is not a host pattern" in str(failure.value)
    sandbox = tools.WebSandbox(rules=rules)
    assert sandbox.check_url("https://a.example.com/").geturl() == "https://a.example.com/"
    assert sandbox.check_url("https://b.example.com:8443/").geturl() == (
        "https://b.example.com:8443/"
    )
    assert sandbox.check_url("http://c.example.org/x").geturl() == "http://c.example.org/x"
    for url, host in (
        ("https://c.example.com/", "c.example.com"),
        ("https://ab/", "ab"),
        ("http://a.example.org/", "a.example.org"),
        ("https://xy.example.net/", "xy.example.net"),
    ):
        assert _status(lambda url=url: sandbox.check_url(url)) == (
            400,
            f"{host} is not one of the sites this agent may reach ({tools.WEB_ALLOW})",
        )


# The probes of an allowlist entry. The Node.js twin's test file carries the same text.
ENTRY_PROBES = r"""
# an entry of tools.web.allow - \uXXXX for a character that cannot stand in a line - and the rule it is: its
# pattern, its scheme and its port, a dash for none; or why the boot stops
host:8443 => host https 8443
host:080 => host https 80
host:65535 => host https 65535
http://host:8 => host http 8
[::1]:8080 => ::1 https 8080
# an address is written in its one form, as a URL's host is
[0:0:0:0:0:0:0:1]:8080 => ::1 https 8080
[::FFFF:127.0.0.1] => ::ffff:7f00:1 https -
0:0:0:0:0:0:0:1 => ::1 https -
[127.0.0.1] => 127.0.0.1 https -
# a port is the digits 0 to 9, from 1 to 65535
host:+8 => tools.web.allow: host:+8 - the port must be a number
host:-8 => tools.web.allow: host:-8 - the port must be a number
host: 8 => tools.web.allow: host: 8 - the port must be a number
host:1_0 => tools.web.allow: host:1_0 - the port must be a number
host:8.0 => tools.web.allow: host:8.0 - the port must be a number
host:0x50 => tools.web.allow: host:0x50 - the port must be a number
host:\u0668\u0660 => tools.web.allow: host:\u0668\u0660 - the port must be a number
host:\uff18\uff10 => tools.web.allow: host:\uff18\uff10 - the port must be a number
host:\u00b2 => tools.web.allow: host:\u00b2 - the port must be a number
host: => tools.web.allow: host: - the port must be a number
[::1]:+8 => tools.web.allow: [::1]:+8 - the port must be a number
host:0 => tools.web.allow: host:0 - the port must be between 1 and 65535
host:65536 => tools.web.allow: host:65536 - the port must be between 1 and 65535
host:99999999999999999999999999 => tools.web.allow: host:99999999999999999999999999 - the port must be between 1 and 65535
"""


def test_an_allowlist_entry_names_its_port_in_the_digits_0_to_9() -> None:
    wrong: list[tuple[str, str, str]] = []
    for written, expected in _answers(ENTRY_PROBES):
        try:
            rule = tools.parse_host_rules((_decoded(written),))[0]
            got = f"{rule.pattern} {rule.scheme} {rule.port if rule.port is not None else '-'}"
        except tools.ToolsError as stop:
            got = str(stop)
        if got != _decoded(expected):
            wrong.append((written, expected, got))
    assert wrong == [], "a port is ASCII digits from 1 to 65535, an address is in its one form"


def test_an_exclamation_mark_negates_a_class_only_when_it_is_first() -> None:
    glob = tools.compile_glob("[b-a!x]")
    assert [glob.test(name) for name in ("x", "!", "y")] == [True, True, False], (
        "a range written backwards holds nothing, and the ! after it is a member"
    )
    sandbox = tools.WebSandbox(
        rules=tools.parse_host_rules(("[b-a!x].example.com", "[!b-a!x].example.org"))
    )
    assert sandbox.matches("x.example.com", "https", 443) == (True, True)
    assert sandbox.matches("y.example.com", "https", 443) == (False, False)
    assert sandbox.matches("y.example.org", "https", 443) == (True, True)
    assert sandbox.matches("x.example.org", "https", 443) == (False, False)


def test_a_pattern_of_many_stars_is_matched_in_bounded_time() -> None:
    pattern = "*a" * 11 + "*b"  # twelve stars, a literal between each
    name = "a" * 5000  # every literal but the last is there
    began = time.perf_counter()
    assert tools.compile_glob(pattern).test(name) is False
    assert tools.compile_glob(pattern).test(f"{name}b") is True
    folders = "/".join("a" * 400)  # and the same one level up: twelve ** over 400 folders
    assert tools.compile_glob("**/a/" * 12 + "b").test(folders) is False
    sandbox = tools.WebSandbox(rules=tools.parse_host_rules((pattern,)))
    assert sandbox.matches(name, "https", 443) == (False, False)
    assert time.perf_counter() - began < 2, (
        "the time is bounded by the pattern times the name, however many stars"
    )


@pytest.fixture
def sandbox() -> Any:
    rules = tools.parse_host_rules(
        ("docs.example.com", "*.example.org", "http://127.0.0.1", "host:8443")
    )
    return tools.WebSandbox(rules=rules)


@pytest.mark.parametrize(
    ("url", "expect"),
    [
        ("https://docs.example.com/a/b?x=1#frag", "https://docs.example.com/a/b?x=1"),
        ("https://DOCS.example.com", "https://docs.example.com/"),
        ("https://sub.example.org/", "https://sub.example.org/"),
        ("https://a.b.example.org/", "https://a.b.example.org/"),
        ("http://127.0.0.1:8080/x", "http://127.0.0.1:8080/x"),
        ("https://127.0.0.1/x", "https://127.0.0.1/x"),
        ("https://host:8443/", "https://host:8443/"),
    ],
)
def test_check_url_allows_listed_hosts(sandbox: Any, url: str, expect: str) -> None:
    assert sandbox.check_url(url).geturl() == expect


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (
            "http://docs.example.com/",
            "allowed over https only - list it as http://docs.example.com",
        ),
        ("https://evil.example/", "evil.example is not one of the sites this agent may reach"),
        ("https://example.org/", "example.org is not one of the sites"),
        ("https://docs.example.com.evil.example/", "not one of the sites"),
        ("https://user:pw@docs.example.com/", "must not carry credentials"),
        ("ftp://docs.example.com/", "must start with https://"),
        ("docs.example.com/page", "must start with https://"),
        ("https://host:9443/", "host is not allowed on port 9443"),
        ("https:///path", "url has no host"),
    ],
)
def test_check_url_refuses_by_rule(sandbox: Any, url: str, message: str) -> None:
    status, text = _status(lambda: sandbox.check_url(url))
    assert status == 400
    assert message in text, text


@pytest.mark.parametrize(
    ("address", "kind"),
    [
        ("127.0.0.1", "loopback"),
        ("10.0.0.1", "private"),
        ("172.16.5.5", "private"),
        ("192.168.1.1", "private"),
        ("169.254.169.254", "link-local"),
        ("224.0.0.1", "multicast"),
        ("0.0.0.0", "unspecified"),
        ("::1", "loopback"),
        ("::ffff:10.0.0.1", "reserved"),
        ("fe80::1", "link-local"),
        ("fc00::1", "private"),
        ("93.184.216.34", None),
        ("2606:2800:220:1:248:1893:25c8:1946", None),
    ],
)
def test_address_kinds(address: str, kind: str | None) -> None:
    import ipaddress

    assert tools.address_kind(ipaddress.ip_address(address)) == kind


# The probes of the address classification - an address and the kind its refusal names, `public`
# where it is not refused. The Node.js twin's test file carries the same text, line for line.
ADDRESS_PROBES = """
# IPv4: each block of the table at its first and its last address, and the address on either side
126.255.255.255 public
127.0.0.0 loopback
127.255.255.255 loopback
128.0.0.0 public
169.253.255.255 public
169.254.0.0 link-local
169.254.255.255 link-local
169.255.0.0 public
223.255.255.255 public
224.0.0.0 multicast
239.255.255.255 multicast
240.0.0.0 private
0.0.0.0 unspecified
0.0.0.1 private
192.0.0.8 private
192.0.0.9 private
192.0.0.10 private
192.0.0.11 private
0.255.255.255 private
1.0.0.0 public
9.255.255.255 public
10.0.0.0 private
10.255.255.255 private
11.0.0.0 public
100.63.255.255 public
100.64.0.0 private
100.127.255.255 private
100.128.0.0 public
172.15.255.255 public
172.16.0.0 private
172.31.255.255 private
172.32.0.0 public
191.255.255.255 public
192.0.0.0 private
192.0.0.255 private
192.0.1.0 public
192.0.1.255 public
192.0.2.0 private
192.0.2.255 private
192.0.3.0 public
192.167.255.255 public
192.168.0.0 private
192.168.255.255 private
192.169.0.0 public
198.17.255.255 public
198.18.0.0 private
198.19.255.255 private
198.20.0.0 public
198.51.99.255 public
198.51.100.0 private
198.51.100.255 private
198.51.101.0 public
203.0.112.255 public
203.0.113.0 private
203.0.113.255 private
203.0.114.0 public
255.255.255.255 private
# IPv6: the same, and addresses of special-purpose blocks the table does not name one by one - they are
# refused with everything outside the global unicast block, or with the block they lie in
:: unspecified
::1 loopback
::2 reserved
fe7f:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
fe80:: link-local
febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff link-local
fec0:: reserved
feff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
ff00:: multicast
ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff multicast
2001:1:: private
2001:1::1 private
2001:1::2 private
2001:1::3 private
2001:2:ffff:ffff:ffff:ffff:ffff:ffff private
2001:3:: private
2001:3:ffff:ffff:ffff:ffff:ffff:ffff private
2001:4:: private
2001:4:111:ffff:ffff:ffff:ffff:ffff private
2001:4:112:: private
2001:4:112:ffff:ffff:ffff:ffff:ffff private
2001:4:113:: private
2001:1f:ffff:ffff:ffff:ffff:ffff:ffff private
2001:20:: private
2001:2f:ffff:ffff:ffff:ffff:ffff:ffff private
2001:30:: private
2001:3f:ffff:ffff:ffff:ffff:ffff:ffff private
2001:40:: private
64:ff9b:0:ffff:ffff:ffff:ffff:ffff reserved
64:ff9b:1:: reserved
64:ff9b:1:ffff:ffff:ffff:ffff:ffff reserved
64:ff9b:2:: reserved
ff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
100:: reserved
100::ffff:ffff:ffff:ffff reserved
100:0:0:1:: reserved
2000:ffff:ffff:ffff:ffff:ffff:ffff:ffff public
2001:: private
2001:1ff:ffff:ffff:ffff:ffff:ffff:ffff private
2001:200:: public
2001:db7:ffff:ffff:ffff:ffff:ffff:ffff public
2001:db8:: private
2001:db8:ffff:ffff:ffff:ffff:ffff:ffff private
2001:db9:: public
2001:ffff:ffff:ffff:ffff:ffff:ffff:ffff public
2002:: private
2002:ffff:ffff:ffff:ffff:ffff:ffff:ffff private
2003:: public
3ffe:ffff:ffff:ffff:ffff:ffff:ffff:ffff public
3fff:: private
3fff:fff:ffff:ffff:ffff:ffff:ffff:ffff private
3fff:1000:: public
fbff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
fc00:: private
fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff private
fe00:: reserved
1ff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
200:: reserved
3ff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
400:: reserved
7ff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
800:: reserved
fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
1000:: reserved
1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
2000:: public
3fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff public
4000:: reserved
5fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
6000:: reserved
7fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
8000:: reserved
9fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
a000:: reserved
bfff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
c000:: reserved
dfff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
e000:: reserved
efff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
f000:: reserved
f7ff:ffff:ffff:ffff:ffff:ffff:ffff:ffff reserved
f800:: reserved
# an IPv4-mapped address is no global unicast address: it is refused whatever it carries, in any spelling
::ffff:127.0.0.1 reserved
::ffff:7f00:1 reserved
::FFFF:7F00:1 reserved
0:0:0:0:0:ffff:7f00:1 reserved
0000:0000:0000:0000:0000:ffff:7f00:0001 reserved
0:0:0:0:0:ffff:127.0.0.1 reserved
::ffff:10.0.0.1 reserved
::ffff:a00:1 reserved
::ffff:0a00:0001 reserved
::ffff:172.16.5.5 reserved
::ffff:ac10:505 reserved
::ffff:192.168.1.1 reserved
::ffff:c0a8:101 reserved
::ffff:100.64.0.1 reserved
::ffff:6440:1 reserved
::ffff:192.0.2.1 reserved
::ffff:c000:201 reserved
::ffff:169.254.169.254 reserved
::ffff:a9fe:a9fe reserved
::ffff:224.0.0.1 reserved
::ffff:e000:1 reserved
::ffff:0.0.0.0 reserved
::ffff:0:0 reserved
::ffff:192.0.0.9 reserved
::ffff:8.8.8.8 reserved
::ffff:808:808 reserved
0:0:0:0:0:ffff:808:808 reserved
::ffff:93.184.216.34 reserved
# and so are the blocks beside the mapped one
::fffe:7f00:1 reserved
::fffe:808:808 reserved
::1:0:7f00:1 reserved
::1:0:808:808 reserved
::ffff:0:7f00:1 reserved
::ffff:0:8.8.8.8 reserved
# the other blocks whose addresses carry an IPv4 address are refused whole, whatever they carry:
# IPv4-compatible, translated (64:ff9b::/96 and the local-use block beside it), 6to4, Teredo
::127.0.0.1 reserved
::7f00:1 reserved
::8.8.8.8 reserved
::808:808 reserved
64:ff9b::127.0.0.1 reserved
64:ff9b::7f00:1 reserved
64:ff9b::8.8.8.8 reserved
64:ff9b::808:808 reserved
0064:ff9b:0000:0000:0000:0000:0808:0808 reserved
64:ff9b:1::10.0.0.1 reserved
64:ff9b:1::808:808 reserved
2002:7f00:1:: private
2002:7f00:0001:0000:0000:0000:0000:0000 private
2002:808:808::1 private
2001:0:7f00:1::1 private
2001:0:808:808::1 private
# the same address in other spellings: written out, with leading zeros, in upper case, with a zone
0:0:0:0:0:0:0:0 unspecified
0000:0000:0000:0000:0000:0000:0000:0000 unspecified
::0.0.0.0 unspecified
0:0:0:0:0:0:0:1 loopback
0000:0000:0000:0000:0000:0000:0000:0001 loopback
::0001 loopback
0::1 loopback
::0.0.0.1 loopback
FE80::1 link-local
fe80:0000:0000:0000:0000:0000:0000:0001 link-local
fe80::1%eth0 link-local
fe80::5efe:10.0.0.1 link-local
FF02::1 multicast
ff02:0:0:0:0:0:0:1 multicast
FC00::1 private
fd00:0:0:0:0:0:0:1 private
fd12:3456:789a::1 private
FEC0::1 reserved
fec0:0000:0000:0000:0000:0000:0000:0001 reserved
2001:DB8::1 private
2001:0db8:0000:0000:0000:0000:0000:0001 private
2001:db8::192.0.2.1 private
2606:4700:4700::1111 public
2606:4700:4700:0:0:0:0:1111 public
2606:4700:4700:0000:0000:0000:0000:1111 public
2606:4700:4700::17.17.17.17 public
2A00:1450:4001:81B::200E public
2606:2800:220:1:248:1893:25c8:1946 public
"""

# The same for a URL: the kind the address check names for its host.
URL_PROBES = """
# a URL whose host is an address literal is classified by the address, however the literal is spelled
http://[::ffff:127.0.0.1]:8080/ reserved
http://[::ffff:7f00:1]:8080/ reserved
http://[::FFFF:7F00:1]/ reserved
http://[0:0:0:0:0:ffff:7f00:1]/ reserved
http://[0000:0000:0000:0000:0000:ffff:7f00:0001]/ reserved
http://[0:0:0:0:0:FFFF:127.0.0.1]/ reserved
http://[::ffff:10.0.0.1]/ reserved
http://[::ffff:a00:1]/ reserved
http://[::ffff:169.254.169.254]/ reserved
http://[::ffff:a9fe:a9fe]/ reserved
http://[::ffff:100.64.0.1]/ reserved
http://[::ffff:6440:1]/ reserved
http://[::ffff:8.8.8.8]/ reserved
http://[::ffff:808:808]/ reserved
http://[::1]/ loopback
http://[0:0:0:0:0:0:0:1]/ loopback
http://[::]/ unspecified
http://[::127.0.0.1]/ reserved
http://[::7f00:1]/ reserved
http://[64:ff9b::127.0.0.1]/ reserved
http://[64:ff9b::808:808]/ reserved
http://[2002:7f00:1::]/ private
http://[2001:db8::1]/ private
http://[fe80::1]/ link-local
http://[fc00::1]/ private
http://[fec0::1]/ reserved
http://[ff02::1]/ multicast
http://[2606:4700:4700::1111]/ public
http://127.0.0.1/ loopback
http://127.0.0.1./ loopback
http://10.0.0.1:8080/ private
http://100.64.0.1/ private
http://192.0.2.1/ private
http://198.18.0.1/ private
http://240.0.0.1/ private
http://0.0.0.0/ unspecified
http://0.1.2.3/ private
http://8.8.8.8/ public
"""


def _kind(address: str) -> str:
    """The kind the module names for an address, `public` when it names none."""
    import ipaddress

    return tools.address_kind(ipaddress.ip_address(address)) or "public"


async def _host_kind(sandbox: Any, url: str) -> str:
    """The kind the address check names for the host of a URL the allowlist lets through,
    `public` when the address is pinned."""
    parts = sandbox.check_url(url)
    try:
        await sandbox.pin((parts.hostname or "").lower().rstrip("."), parts.port or 80)
    except AppException as exc:
        named = re.search(r" resolves to a (\S+) address, which is refused ", exc.message)
        return named.group(1) if named else exc.message
    return "public"


def test_address_kinds_are_one_table_in_both_packs() -> None:
    wrong: list[tuple[str, str, str]] = []
    for address, kind in _probes(ADDRESS_PROBES):
        got = _kind(address)
        if got != kind:
            wrong.append((address, kind, got))
    assert wrong == [], "the first row of the table that holds an address decides its kind"


@pytest.mark.asyncio
async def test_a_literal_host_is_classified_by_the_address_it_names() -> None:
    sandbox = tools.WebSandbox(rules=tools.parse_host_rules(("http://*",)))
    wrong: list[tuple[str, str, str]] = []
    for url, kind in _probes(URL_PROBES):
        got = await _host_kind(sandbox, url)
        if got != kind:
            wrong.append((url, kind, got))
    assert wrong == [], "the spelling of a literal never changes the kind of its address"


# The probes of the tools' own reader of a URL. The Node.js twin's test file carries the same
# text, line for line.
URL_READ_PROBES = r"""
# a URL - \uXXXX for a character that cannot stand in a line - and the one form the tools read it in, or the
# refusal; every host is listed, over http too
# the scheme and the host in lower case, the scheme's own port left out, an empty path a slash
https://docs.example.com/a/b?x=1#frag => https://docs.example.com/a/b?x=1
https://DOCS.example.com => https://docs.example.com/
HtTpS://Docs.Example.Com:443/x => https://docs.example.com/x
http://docs.example.com:80/x => http://docs.example.com/x
https://docs.example.com:80/x => https://docs.example.com:80/x
https://docs.example.com:0443/x => https://docs.example.com/x
https://docs.example.com:/x => https://docs.example.com/x
https://docs.example.com:65535/x => https://docs.example.com:65535/x
https://docs.example.com?x=1 => https://docs.example.com/?x=1
https://docs.example.com#frag => https://docs.example.com/
https://docs.example.com/p? => https://docs.example.com/p
https://docs.example.com/p?x=1?y=2 => https://docs.example.com/p?x=1?y=2
http://a_b.example/ => http://a_b.example/
http://A.B./x => http://a.b./x
http://xn--bcher-kva.example/ => http://xn--bcher-kva.example/
# what a browser strips: the controls and the space at the ends, every tab and line break inside; and the white
# space both packs take, around the argument
\u0020https://docs.example.com/x\u0020 => https://docs.example.com/x
\u0009https://docs.example.com/x\u000a => https://docs.example.com/x
\u0000https://docs.example.com/x\u001f => https://docs.example.com/x
ht\u0009tps://docs.exa\u000ample.com/x\u000d => https://docs.example.com/x
\u00a0https://docs.example.com/x\u3000 => https://docs.example.com/x
\ufeffhttps://docs.example.com/x => 400 url must start with https:// (or http:// for a host listed with it)
https://docs.example.com/x\u0085 => https://docs.example.com/x%C2%85
# a backslash is no slash: it is a character a URI does not carry as it is
https:\\docs.example.com\x => 400 url must start with https:// (or http:// for a host listed with it)
https://docs.example.com\x/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
https://docs.example.com/a\b?c\d => https://docs.example.com/a%5Cb?c%5Cd
# no web address: another scheme, or no two slashes after it
ftp://docs.example.com/ => 400 url must start with https:// (or http:// for a host listed with it)
docs.example.com/page => 400 url must start with https:// (or http:// for a host listed with it)
//docs.example.com/x => 400 url must start with https:// (or http:// for a host listed with it)
https:/docs.example.com/x => 400 url must start with https:// (or http:// for a host listed with it)
https:docs.example.com => 400 url must start with https:// (or http:// for a host listed with it)
# credentials, a host, a port
https://user@docs.example.com/ => 400 url must not carry credentials
https://user:pw@docs.example.com/ => 400 url must not carry credentials
https://@docs.example.com/ => 400 url must not carry credentials
https://docs.example.com/@x?y=@ => https://docs.example.com/@x?y=@
https:///path => 400 url has no host
https:// => 400 url has no host
https://:443/ => 400 url has no host
https://./ => 400 url has no host
https://docs.example.com:0/x => 400 url has an invalid port
https://docs.example.com:65536/x => 400 url has an invalid port
https://docs.example.com:x/ => 400 url has an invalid port
https://docs.example.com:+8/ => 400 url has an invalid port
https://docs.example.com:8_0/ => 400 url has an invalid port
https://docs.example.com:\u0668/ => 400 url has an invalid port
https://docs.example.com:8:9/ => 400 url has an invalid port
http://[::1]:x/ => 400 url has an invalid port
# a name is letters, digits, hyphens, dots and underscores
http://b\u00fccher.example/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
http://ex%61mple.com/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
http://exa mple.com/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
http://a!b.example/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
http://\u212a.example/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
http://\uff11\uff12\uff17.\uff10.\uff10.\uff11/ => 400 url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)
# a host whose last label spells a number is an address, written in dotted decimal and no other way
http://1.2.3.4/ => http://1.2.3.4/
http://1.2.3.4./ => http://1.2.3.4/
http://0.0.0.0/ => http://0.0.0.0/
http://255.255.255.255:8080/ => http://255.255.255.255:8080/
http://0177.0.0.1/ => 400 0177.0.0.1 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://2130706433/ => 400 2130706433 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://0x7f.1/ => 400 0x7f.1 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://0X7F000001/ => 400 0X7F000001 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://127.1/ => 400 127.1 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://127.000.000.001/ => 400 127.000.000.001 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://1.2.3.256/ => 400 1.2.3.256 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://1.2.3.4.5/ => 400 1.2.3.4.5 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://foo.1/ => 400 foo.1 is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://0x/ => 400 0x is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)
http://1e3/ => http://1e3/
http://1.2.3.4x/ => http://1.2.3.4x/
# an IPv6 address stands in brackets, without a zone, and is written in its one short form
http://[::1]:8080/a => http://[::1]:8080/a
http://[0:0:0:0:0:0:0:1]/ => http://[::1]/
http://[::FFFF:127.0.0.1]/ => http://[::ffff:7f00:1]/
http://[2001:DB8:0:0:1:0:0:1]/ => http://[2001:db8::1:0:0:1]/
http://[1:0:0:2:0:0:0:3]:80/ => http://[1:0:0:2::3]/
http://[fe80::1%25eth0]/ => 400 url must start with https:// (or http:// for a host listed with it)
http://[fe80::1%eth0]/ => 400 url must start with https:// (or http:// for a host listed with it)
http://[127.0.0.1]/ => 400 url must start with https:// (or http:// for a host listed with it)
http://[::1]x/ => 400 url must start with https:// (or http:// for a host listed with it)
http://[bad/ => 400 url must start with https:// (or http:// for a host listed with it)
# the path and the query: what a URI does not carry as it is becomes its bytes percent-encoded, an escape keeps
# its digits in upper case or becomes the letter, digit, hyphen, dot, underscore or tilde it stands for, and the
# path loses its . and .. segments
https://docs.example.com/a b?c d => https://docs.example.com/a%20b?c%20d
https://docs.example.com/café?é => https://docs.example.com/caf%C3%A9?%C3%A9
https://docs.example.com/😀 => https://docs.example.com/%F0%9F%98%80
https://docs.example.com/<x>{y}|z^\u0060" => https://docs.example.com/%3Cx%3E%7By%7D%7Cz%5E%60%22
https://docs.example.com/a;b=c,d/(x)!$&'*+@:[] => https://docs.example.com/a;b=c,d/(x)!$&'*+@:[]
https://docs.example.com/%41%7e%2f%3a%c3%a9 => https://docs.example.com/A~%2F%3A%C3%A9
https://docs.example.com/a%zzb%?% => https://docs.example.com/a%25zzb%25?%25
https://docs.example.com/a/../b => https://docs.example.com/b
https://docs.example.com/a/./b/ => https://docs.example.com/a/b/
https://docs.example.com/a/%2e%2E/b => https://docs.example.com/b
https://docs.example.com/a/b/.. => https://docs.example.com/a/
https://docs.example.com/a/b/. => https://docs.example.com/a/b/
https://docs.example.com/../../x => https://docs.example.com/x
https://docs.example.com/a//b/.../c => https://docs.example.com/a//b/.../c
https://docs.example.com/p?a/../b => https://docs.example.com/p?a/../b
"""


def test_a_url_is_read_by_one_rule_in_both_packs() -> None:
    sandbox = tools.WebSandbox(rules=tools.parse_host_rules(("http://*",)))
    wrong: list[tuple[str, str, str]] = []
    for written, expected in _answers(URL_READ_PROBES):
        try:
            got = sandbox.check_url(_decoded(written)).geturl()
        except AppException as exc:
            got = f"{exc.status} {exc.message}"
        if got != expected:
            wrong.append((written, expected, got))
    assert wrong == [], "a URL has one form, and what is no URL is refused by the same words"


@pytest.mark.asyncio
async def test_pin_refuses_private_addresses_unless_allowed() -> None:
    closed = tools.WebSandbox(
        rules=tools.parse_host_rules(("http://127.0.0.1", "http://169.254.169.254", "localhost"))
    )
    status, message = await _astatus(closed.pin("127.0.0.1", 80))
    assert status == 400
    assert "loopback address" in message
    assert tools.WEB_ALLOW_PRIVATE in message
    status, message = await _astatus(closed.pin("169.254.169.254", 80))
    assert status == 400, "the cloud metadata service is refused by range"
    assert "link-local address" in message, "the cloud metadata service is refused by range"
    status, message = await _astatus(closed.pin("localhost", 80))
    assert status == 400
    assert "localhost resolves to a loopback address" in message
    open_ = tools.WebSandbox(rules=closed.rules, allow_private=True)
    assert await open_.pin("127.0.0.1", 80) == "127.0.0.1"
    assert await open_.pin("localhost", 80) in ("127.0.0.1", "::1")
    status, message = await _astatus(open_.pin("no-such-host.invalid", 443))
    assert status == 502
    assert "cannot be resolved" in message


# The probes of the robots.txt reader. The Node.js twin's test file carries the same text.
ROBOTS_PROBES = r"""
# robots.txt files - each line of one after a bar, \r for a carriage return and \t for a tab - and under
# each file the paths a crawl asks about, with the answer
# the longest pattern that matches decides, and an Allow wins a tie
| User-agent: *
| Disallow: /private/
| Allow: /private/public
| Disallow: /tie
| Allow: /tie
/docs/a allowed
/private/secret refused
/private/public/page allowed
/private allowed
/tie/x allowed
/robots.txt allowed
# the groups that name the tools' token, in any letter case and with a version, are one group, and no other counts
| User-agent: mercurycomposable
| Disallow: /only-us
|
| User-agent: *
| Disallow: /
|
| User-agent: MERCURYCOMPOSABLE/1.0
| Disallow: /also-us
/only-us/x refused
/also-us refused
/docs allowed
# a group named by a part of the token is another agent's; the groups for * are one group
| User-agent: mercury
| Disallow: /
| User-agent: e
| Disallow: /
| User-agent: *
| Disallow: /a
| User-agent: *
| Disallow: /b
/a refused
/b/x refused
/c allowed
# the tools' own group decides even when it says nothing
| User-agent: MercuryComposable
| Disallow:
| User-agent: *
| Disallow: /
/anything allowed
# a star is any run of characters, a $ at the end of a pattern is the end of the path, and any other $ is itself
| User-agent: *
| Disallow: /*.pdf$
| Disallow: /a*b
| Disallow: /img/*/raw
| Allow: /img/*/raw/ok$
| Disallow: /end$
| Disallow: /dollar$x
/x.pdf refused
/x.pdf?download allowed
/dir/x.pdf refused
/aXXb/more refused
/ab refused
/a allowed
/img/1/raw/x refused
/img/1/2/raw refused
/img/1/raw/ok allowed
/img/1/raw/ok/more refused
/end refused
/end/ allowed
/ended allowed
/dollar$x/y refused
# a pattern is matched against the path and the query, both in the form the tools give an address
| User-agent: *
| Disallow: /p?x=1
| Disallow: /*?print=
| Disallow: /caf%C3%A9
| Disallow: /a%2fb
| Disallow: /%7Euser
| Disallow: /sp ace
/p?x=1 refused
/p?x=12 refused
/p?y=1 allowed
/doc?print=1 refused
/doc allowed
/café refused
/caf%c3%a9/x refused
/a%2Fb refused
/a/b allowed
/~user/x refused
/%7euser refused
/sp%20ace refused
# a comment runs from a # to the end of its line; a line ends at a carriage return too; a field is read in any
# letter case, with spaces and tabs around it; a line without a colon, another record and a rule before any
# user-agent line count for nothing
| # a comment
| Disallow: /before-any-agent
| USER-AGENT : * # everyone
| \tdisallow\t:\t/tab # and a comment
| Crawl-delay: 10
| Sitemap: https://h/sitemap.xml
| Disallow /no-colon
| DISALLOW: /upper\rDisallow: /cr
| Allow: /upper/ok#fragment
/before-any-agent allowed
/tab/x refused
/no-colon allowed
/upper/x refused
/cr refused
/upper/ok allowed
# only an Allow or a Disallow line ends the run of user-agent lines that starts a group
| User-agent: other
| Crawl-delay: 5
| User-agent: *
| Disallow: /shared
| User-agent: third
| Disallow: /third
/shared refused
/third allowed
# a file without a group allows, and so does an empty one
| Disallow: /
/anything allowed
|
/anything allowed
# a pattern is matched from the start of the path, whatever it starts with
| User-agent: *
| Disallow: *.gif$
| Disallow: private
/x.gif refused
/private allowed
# a rule of many stars is matched item by item
| User-agent: *
| Disallow: /*a*a*a*a*b
/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa allowed
/aaaab refused
"""


def _robots_files(block: str) -> list[tuple[str, list[list[str]]]]:
    """The files of a block of robots probes, each with the paths asked about and the answers."""
    files: list[tuple[list[str], list[list[str]]]] = []
    for line in block.split("\n"):
        if not line or line.startswith("#"):
            continue
        if not line.startswith("|"):
            files[-1][1].append(line.split(" "))
            continue
        if not files or files[-1][1]:
            files.append(([], []))
        files[-1][0].append(line[2:].replace("\\r", "\r").replace("\\t", "\t"))
    return [("\n".join(lines) + "\n", asked) for lines, asked in files]


def test_robots_txt_is_read_by_rfc_9309_in_both_packs() -> None:
    wrong: list[tuple[str, str, str, str]] = []
    for text, asked in _robots_files(ROBOTS_PROBES):
        robots = tools.parse_robots(text)
        for path, answer in asked:
            got = "allowed" if robots.can_fetch(path) else "refused"
            if got != answer:
                wrong.append((text, path, answer, got))
    assert wrong == [], "the longest pattern that matches decides, in the tools' group or in *"


def test_a_robots_rule_of_many_stars_is_answered_in_bounded_time() -> None:
    began = time.perf_counter()
    for stars in (4, 5, 12):
        robots = tools.parse_robots(f"User-agent: *\nDisallow: /{'*a' * stars}*b\n")
        assert robots.can_fetch("/" + "a" * 200) is True
        assert robots.can_fetch("/" + "a" * 5000) is True
        assert robots.can_fetch("/" + "a" * 5000 + "b") is False
    many = tools.parse_robots("User-agent: *\n" + "Disallow: /*a*a*a*a*b\n" * 2000)
    assert many.can_fetch("/" + "a" * 200) is True
    assert time.perf_counter() - began < 5, (
        "the time is bounded by the rule's length times the path's, however many stars"
    )


def test_a_robots_txt_of_long_rules_is_answered_in_a_time_bounded_by_its_length() -> None:
    """A rule is matched part by part between its stars, so its time is its length plus the
    path's. Matched item by item, half a megabyte of such rules took half a minute a question."""
    rule = "Disallow: /*" + "a" * 1000 + "b"
    robots = tools.parse_robots("User-agent: *\n" + "\n".join([rule] * 490) + "\n")
    tiny = tools.parse_robots("User-agent: *\n" + "Disallow: *z\n" * 40_000)
    began = time.perf_counter()
    assert robots.can_fetch("/" + "a" * 2000) is True
    assert robots.can_fetch("/" + "a" * 2000 + "b") is False
    assert tiny.can_fetch("/" + "a" * 8000) is True
    assert time.perf_counter() - began < 2, (
        "the time is bounded by the file's length and the path's"
    )


def test_an_address_longer_than_the_bound_is_refused() -> None:
    """An address has a longest length, counted in its one form: a page may write a link of any
    length, and every link is asked of a robots.txt and of a server."""
    at_the_bound = "https://docs.example.com/" + "a" * (tools.MAX_URL_LENGTH - 25)
    assert len(tools.read_url(at_the_bound).href) == tools.MAX_URL_LENGTH
    longer = (at_the_bound + "a", at_the_bound + "?q", at_the_bound + "#f")
    for text in longer:
        with pytest.raises(AppException) as refused:
            tools.read_url(text)
        assert (refused.value.status, refused.value.message) == (
            400,
            "url is longer than 8192 characters",
        )
    # a link that long names no address the tools take: it stays as it is written
    link = "/" + "a" * tools.MAX_URL_LENGTH
    assert tools.resolve_url("https://docs.example.com/", link) == link


# --- the fixture site ----------------------------------------------------------------------------

SITE_PAGES = {
    "/": (
        "Home",
        (
            '<nav><a href="/menu">Menu</a></nav><h1>Welcome</h1><p>Start <a href="/docs/a">Section A</a> and '
            '<a href="/docs/b">Section B</a>, <a href="/other">elsewhere</a>, <a href="/private/secret">secret</a>, '
            '<a href="https://elsewhere.example/x">external</a>, <a href="#top">top</a>, '
            '<a href="/docs/a#again">A again</a>.</p>'
        ),
    ),
    "/docs/a": ("Section A", '<h1>A</h1><p>Text of A, see <a href="/docs/c">C</a>.</p>'),
    "/docs/b": ("Section B", '<h1>B</h1><p>Text of B, back to <a href="/docs/a">A</a>.</p>'),
    "/docs/c": ("Section C", "<h1>C</h1><p>Text of C.</p>"),
    "/other": ("Other", "<p>Outside the docs.</p>"),
    "/private/secret": ("Secret", "<p>Robots keep out.</p>"),
    "/detour": (
        "Detour",
        '<p>See <a href="/redirect-mapped">the copy</a> and <a href="/docs/c">C</a>.</p>',
    ),
    "/tangle": (
        "Tangle",
        (
            '<p><a href="http://[bad">one</a>, <a href="http://127.0.0.1:port/x">two</a>, '
            '<a href="/redirect-unreadable">three</a>, <a href="/docs/c">C</a>.</p>'
        ),
    ),
    "/wild": (
        "Wild",
        (
            '<p><a href="/wild/a.tmp">one</a>, <a href="/wild/b?print=1">two</a>, '
            '<a href="/wild/b?view=1">three</a>, <a href="/wild/c.tmp?x">four</a>.</p>'
        ),
    ),
    "/wild/a.tmp": ("Tmp", "<p>A file to leave alone.</p>"),
    "/wild/b": ("B", "<p>A page, printed or viewed.</p>"),
    "/wild/c.tmp": ("C", "<p>A file with a query.</p>"),
}
# the fixture site's robots.txt: what a test puts here is served until the test ends
SITE_ROBOTS = {"text": "User-agent: *\nDisallow: /private/\n"}
# one page under many spellings, as the fixture site links it from /same on its own port
SAME_PAGE = (
    '<p><a href="http://FIXTURE.test:PORT/docs/c">one</a> '
    '<a href="HTTP://fixture.test:PORT/docs/./c">two</a> <a href="/docs/%63">three</a> '
    '<a href="/docs/c#part">four</a> <a href="/docs/c?">five</a> <a href="/x/../docs/c">six</a> '
    '<a href="//fixture.TEST:PORT/docs/c">seven</a></p>'
)


def _page(title: str, body: str) -> str:
    return f"<!DOCTYPE html><html><head><title>{title}</title></head><body>{body}</body></html>"


@pytest_asyncio.fixture
async def site() -> AsyncIterator[str]:
    """A small site served in-process: pages that link each other, robots.txt, redirects to an
    allowed page, to a private address and to a foreign host, a slow page, a large body and two
    pages whose charset is not UTF-8."""
    app = web.Application()

    async def page(request: web.Request) -> web.Response:
        title, body = SITE_PAGES[request.path]
        return web.Response(text=_page(title, body), content_type="text/html")

    async def robots(_request: web.Request) -> web.Response:
        return web.Response(text=SITE_ROBOTS["text"], content_type="text/plain")

    async def same(request: web.Request) -> web.Response:
        body = SAME_PAGE.replace("PORT", str(request.url.port))
        return web.Response(text=_page("Same", body), content_type="text/html")

    async def echo(request: web.Request) -> web.Response:
        # the path and the query exactly as the request named them
        return web.Response(text=request.raw_path, content_type="text/plain")

    async def plain(_request: web.Request) -> web.Response:
        return web.Response(text="plain text body\n", content_type="text/plain")

    async def data(_request: web.Request) -> web.Response:
        return web.json_response({"a": 1})

    async def image(_request: web.Request) -> web.Response:
        return web.Response(body=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, content_type="image/png")

    async def big(_request: web.Request) -> web.Response:
        return web.Response(text="x" * 3_000_000, content_type="text/plain")

    async def slow(_request: web.Request) -> web.Response:
        await asyncio.sleep(2)
        return web.Response(text="late", content_type="text/plain")

    def redirect(location: str) -> Callable[[web.Request], Any]:
        async def handler(_request: web.Request) -> web.Response:
            raise web.HTTPFound(location)

        return handler

    async def to_mapped(request: web.Request) -> web.Response:
        raise web.HTTPFound(f"http://[::ffff:127.0.0.1]:{request.url.port}/docs/a")

    async def to_unreadable(_request: web.Request) -> web.Response:
        return web.Response(status=302, headers={"Location": "http://[bad/"})

    async def latin1(_request: web.Request) -> web.Response:
        return web.Response(
            body=_page("Caf\xe9", "<p>Caf\xe9</p>").encode("latin-1"),
            content_type="text/html",
            charset="iso-8859-1",
        )

    async def meta_charset(_request: web.Request) -> web.Response:
        html = '<html><head><meta charset="iso-8859-1"><title>Caf\xe9</title></head><body><p>Caf\xe9</p></body></html>'
        return web.Response(body=html.encode("latin-1"), headers={"Content-Type": "text/html"})

    async def missing(_request: web.Request) -> web.Response:
        return web.Response(
            text=_page("Not found", "<p>No such page.</p>"), content_type="text/html", status=404
        )

    for path in SITE_PAGES:
        app.router.add_get(path, page)
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/same", same)
    app.router.add_get("/echo/{rest:.*}", echo)
    app.router.add_get("/plain.txt", plain)
    app.router.add_get("/data.json", data)
    app.router.add_get("/image.png", image)
    app.router.add_get("/big", big)
    app.router.add_get("/slow", slow)
    app.router.add_get("/redirect", redirect("/docs/a"))
    app.router.add_get("/redirect-private", redirect("http://10.0.0.1/"))
    app.router.add_get("/redirect-other", redirect("https://not-allowed.example/"))
    app.router.add_get("/redirect-mapped", to_mapped)
    app.router.add_get("/redirect-unreadable", to_unreadable)
    app.router.add_get("/loop", redirect("/loop"))
    app.router.add_get("/latin1", latin1)
    app.router.add_get("/meta-charset", meta_charset)
    app.router.add_get("/missing", missing)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    tcp = web.TCPSite(runner, "127.0.0.1", 0)
    await tcp.start()
    try:
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


SITE_SETTINGS = {
    tools.WEB_ALLOW: "http://127.0.0.1",
    tools.WEB_ALLOW_PRIVATE: "true",
    tools.WEB_CRAWL_DELAY_MS: 0,
    tools.WEB_TIMEOUT_MS: 500,
    tools.WEB_MAX_BYTES: 65536,
}


@pytest_asyncio.fixture
async def web_tools(site: str, configure: Callable[[dict[str, Any]], None]) -> AsyncIterator[Any]:
    configure(SITE_SETTINGS)
    client = tools.WebTools(tools.load_web_sandbox())
    await client.open()
    try:
        yield client
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_fetch_a_page_as_text_markdown_and_raw(site: str, web_tools: Any) -> None:
    reply = await web_tools.web_fetch({}, {"url": f"{site}/"})
    assert (reply["url"], reply["status"], reply["content_type"], reply["title"]) == (
        f"{site}/",
        200,
        "text/html",
        "Home",
    )
    assert reply["text"].startswith("Welcome\n\nStart Section A and Section B")
    assert "Menu" not in reply["text"]
    assert reply["bytes"] > 100
    assert reply["truncated"] is False
    markdown = await web_tools.web_fetch({}, {"url": f"{site}/", "as": "markdown"})
    assert markdown["text"].startswith(
        f"# Welcome\n\nStart [Section A]({site}/docs/a) and [Section B]({site}/docs/b)"
    )
    raw = await web_tools.web_fetch({}, {"url": f"{site}/", "as": "raw"})
    assert raw["text"].startswith("<!DOCTYPE html>")
    assert raw["title"] == ""


@pytest.mark.asyncio
async def test_fetch_text_resources_and_refuse_binaries(site: str, web_tools: Any) -> None:
    plain = await web_tools.web_fetch({}, {"url": f"{site}/plain.txt"})
    assert (plain["content_type"], plain["text"], plain["title"]) == (
        "text/plain",
        "plain text body\n",
        "",
    )
    data = await web_tools.web_fetch({}, {"url": f"{site}/data.json", "as": "markdown"})
    assert json.loads(data["text"]) == {"a": 1}
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/image.png"}))
    assert status == 400
    assert message == "the response is image/png, not text"
    missing = await web_tools.web_fetch({}, {"url": f"{site}/missing"})
    assert (missing["status"], missing["title"]) == (404, "Not found"), (
        "a page's own status is a result, not an error"
    )


@pytest.mark.asyncio
async def test_fetch_cuts_the_body_and_the_text(
    site: str, web_tools: Any, configure: Callable[[dict[str, Any]], None]
) -> None:
    big = await web_tools.web_fetch({}, {"url": f"{site}/big"})
    assert (big["bytes"], big["truncated"]) == (65536, True)
    assert len(big["text"]) == tools.DEFAULT_PAGE_MAX_CHARS
    configure({tools.WEB_PAGE_MAX_CHARS: 100})
    small = tools.WebTools(tools.load_web_sandbox())
    try:
        cut = await small.web_fetch({}, {"url": f"{site}/", "as": "markdown"})
        assert len(cut["text"]) == 100
        assert cut["truncated"] is True
    finally:
        await small.close()


@pytest.mark.asyncio
async def test_fetch_decodes_the_charset_of_the_header_or_the_meta_tag(
    site: str, web_tools: Any
) -> None:
    header = await web_tools.web_fetch({}, {"url": f"{site}/latin1"})
    assert (header["title"], header["text"]) == ("Café", "Café")
    meta = await web_tools.web_fetch({}, {"url": f"{site}/meta-charset"})
    assert (meta["title"], meta["text"]) == ("Café", "Café")


@pytest.mark.asyncio
async def test_fetch_follows_allowed_redirects_and_refuses_the_others(
    site: str, web_tools: Any
) -> None:
    followed = await web_tools.web_fetch({}, {"url": f"{site}/redirect"})
    assert (followed["url"], followed["status"], followed["title"]) == (
        f"{site}/docs/a",
        200,
        "Section A",
    )
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/redirect-private"}))
    assert status == 400
    assert "10.0.0.1 is not one of the sites" in message
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/redirect-other"}))
    assert status == 400
    assert "not-allowed.example is not one of the sites" in message
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/loop"}))
    assert status == 400
    assert "too many redirects" in message


@pytest.mark.asyncio
async def test_fetch_times_out_and_refuses_outside_the_allowlist(site: str, web_tools: Any) -> None:
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/slow"}))
    assert status == 408
    assert "did not answer within 500 ms" in message
    status, message = await _astatus(web_tools.web_fetch({}, {"url": "https://docs.example.com/"}))
    assert status == 400
    assert "not one of the sites" in message
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/", "as": "pdf"}))
    assert status == 400
    assert "as must be one of text, markdown, raw" in message
    status, message = await _astatus(web_tools.web_fetch({}, {"url": f"{site}/", "mode": "text"}))
    assert status == 400
    assert "web_fetch does not take mode" in message


@pytest.mark.asyncio
async def test_the_private_range_gate_closes_the_fixture_without_the_flag(
    site: str, configure: Callable[[dict[str, Any]], None]
) -> None:
    configure({tools.WEB_ALLOW: "http://127.0.0.1", tools.WEB_ALLOW_PRIVATE: False})
    closed = tools.WebTools(tools.load_web_sandbox())
    try:
        status, message = await _astatus(closed.web_fetch({}, {"url": f"{site}/"}))
        assert status == 400
        assert "127.0.0.1 resolves to a loopback address" in message
    finally:
        await closed.close()
    configure({tools.WEB_ALLOW: "127.0.0.1", tools.WEB_ALLOW_PRIVATE: True})
    https_only = tools.WebTools(tools.load_web_sandbox())
    try:
        status, message = await _astatus(https_only.web_fetch({}, {"url": f"{site}/"}))
        assert status == 400
        assert "allowed over https only" in message
    finally:
        await https_only.close()


@contextlib.asynccontextmanager
async def _site_tools(passes: int) -> AsyncIterator[Any]:
    """The web tools over every http host, private addresses refused - except that the fixture
    site's own address passes the address check that many times, as a public site's would."""
    left = [passes]

    class SiteSandbox(tools.WebSandbox):
        async def pin(self, host: str, port: int) -> str:
            if host == "127.0.0.1" and left[0] > 0:
                left[0] -= 1
                return host
            return await super().pin(host, port)

    client = tools.WebTools(
        SiteSandbox(rules=tools.parse_host_rules(("http://*",)), timeout_ms=500, crawl_delay_ms=0)
    )
    try:
        yield client
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_mapped_literal_and_a_redirect_to_one_are_refused(site: str) -> None:
    mapped = f"http://[::ffff:127.0.0.1]:{site.rsplit(':', 1)[1]}/"
    async with _site_tools(0) as closed:
        status, message = await _astatus(closed.web_fetch({}, {"url": mapped}))
    assert status == 400
    assert "resolves to a reserved address, which is refused" in message
    async with _site_tools(1) as client:
        status, message = await _astatus(client.web_fetch({}, {"url": f"{site}/redirect-mapped"}))
    assert status == 400, "the start passes once; the address the redirect names is checked"
    assert "resolves to a reserved address, which is refused" in message


@pytest.mark.asyncio
async def test_every_page_of_a_crawl_goes_through_the_address_check(site: str) -> None:
    async with _site_tools(2) as client:
        reply = await client.web_crawl({}, {"url": f"{site}/"})
    assert [p["url"] for p in reply["pages"]] == [f"{site}/"], (
        "robots.txt and the start pass; every link is checked again when it is fetched"
    )
    assert reply["visited"] == 1
    async with _site_tools(9) as client:
        reply = await client.web_crawl({}, {"url": f"{site}/detour"})
    assert [p["url"] for p in reply["pages"]] == [f"{site}/detour", f"{site}/docs/c"], (
        "a link that redirects to an IPv4-mapped literal of a loopback address is passed over"
    )
    assert reply["visited"] == 2


@pytest.mark.asyncio
async def test_logs_carry_the_host_and_the_size_never_the_url(
    site: str, web_tools: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        await web_tools.web_fetch({}, {"url": f"{site}/docs/a?token=do-not-log-me"})
    assert "web.fetch 127.0.0.1 200" in caplog.text
    assert "do-not-log-me" not in caplog.text
    assert "/docs/a" not in caplog.text


@pytest.mark.asyncio
async def test_crawl_follows_links_breadth_first_inside_the_include(
    site: str, web_tools: Any
) -> None:
    reply = await web_tools.web_crawl({}, {"url": f"{site}/", "include": "/docs/"})
    assert [p["url"] for p in reply["pages"]] == [
        f"{site}/",
        f"{site}/docs/a",
        f"{site}/docs/b",
        f"{site}/docs/c",
    ]
    assert [p["title"] for p in reply["pages"]] == ["Home", "Section A", "Section B", "Section C"]
    assert reply["pages"][1]["text"] == "A\n\nText of A, see C."
    assert (reply["visited"], reply["truncated"]) == (4, False)
    relative = await web_tools.web_crawl({}, {"url": f"{site}/", "include": "ocs/"})
    assert [p["url"] for p in relative["pages"]] == [
        f"{site}/",
        f"{site}/docs/a",
        f"{site}/docs/b",
        f"{site}/docs/c",
    ], "a relative include matches anywhere in the path"
    shallow = await web_tools.web_crawl({}, {"url": f"{site}/", "include": "docs/", "max_depth": 1})
    assert [p["url"] for p in shallow["pages"]] == [f"{site}/", f"{site}/docs/a", f"{site}/docs/b"]
    assert shallow["truncated"] is False
    alone = await web_tools.web_crawl({}, {"url": f"{site}/docs/c", "max_depth": 0})
    assert len(alone["pages"]) == 1
    assert alone["truncated"] is False


@pytest.mark.asyncio
async def test_crawl_honours_robots_the_host_and_the_caps(
    site: str, web_tools: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = await web_tools.web_crawl({}, {"url": f"{site}/"})
    urls = [p["url"] for p in reply["pages"]]
    assert f"{site}/private/secret" not in urls, "robots.txt is honoured"
    assert f"{site}/other" in urls, "same host only"
    assert not any("elsewhere.example" in u for u in urls), "same host only"
    assert reply["visited"] == 5
    capped = await web_tools.web_crawl({}, {"url": f"{site}/", "max_pages": 2})
    assert len(capped["pages"]) == 2
    assert capped["truncated"] is True
    set_attribute(monkeypatch, tools, "CRAWL_RESULT_MAX_CHARS", 30)
    budget = await web_tools.web_crawl({}, {"url": f"{site}/"})
    assert budget["truncated"] is True
    assert sum(len(p["text"]) for p in budget["pages"]) <= 30


@pytest.mark.asyncio
async def test_crawl_caps_max_pages_by_the_configured_cap(
    site: str, configure: Callable[[dict[str, Any]], None]
) -> None:
    configure({**SITE_SETTINGS, tools.WEB_CRAWL_MAX_PAGES: 3})
    client = tools.WebTools(tools.load_web_sandbox())
    try:
        reply = await client.web_crawl({}, {"url": f"{site}/", "max_pages": 50})
        assert len(reply["pages"]) == 3
        assert reply["truncated"] is True
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_crawl_follows_links_on_a_site_named_by_a_literal_or_with_a_dot(
    site: str, configure: Callable[[dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    import ipaddress

    async def fixture_address(_host: str, _port: int) -> list[Any]:
        return [ipaddress.ip_address("127.0.0.1")]

    set_attribute(monkeypatch, tools, "_resolve", fixture_address)
    configure({**SITE_SETTINGS, tools.WEB_ALLOW: "http://*"})
    client = tools.WebTools(tools.load_web_sandbox())
    port = site.rsplit(":", 1)[1]
    try:
        for start in (f"http://[::ffff:127.0.0.1]:{port}/", f"http://fixture.test.:{port}/"):
            reply = await client.web_crawl({}, {"url": start, "include": "/docs/"})
            assert [urlsplit(p["url"]).path for p in reply["pages"]] == [
                "/",
                "/docs/a",
                "/docs/b",
                "/docs/c",
            ], start
            assert reply["visited"] == 4
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_address_that_cannot_be_read_fails_no_fetch_and_no_crawl(
    site: str, web_tools: Any
) -> None:
    unreadable = (400, "url must start with https:// (or http:// for a host listed with it)")
    page = await web_tools.web_fetch({}, {"url": f"{site}/tangle"})
    assert (page["status"], page["text"]) == (200, "one, two, three, C.")
    assert await _astatus(web_tools.web_fetch({}, {"url": "http://[bad/"})) == unreadable
    assert (
        await _astatus(web_tools.web_fetch({}, {"url": f"{site}/redirect-unreadable"}))
        == unreadable
    ), "a redirect is checked as the first address is"
    reply = await web_tools.web_crawl({}, {"url": f"{site}/tangle"})
    assert [p["url"] for p in reply["pages"]] == [f"{site}/tangle", f"{site}/docs/c"], (
        "a link that is no address is passed over, and so is a page that redirects to one"
    )
    assert reply["visited"] == 2


@pytest.mark.asyncio
async def test_a_crawl_asks_robots_txt_about_the_path_and_the_query(
    site: str, web_tools: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        SITE_ROBOTS,
        "text",
        "User-agent: *\nDisallow: /private/\nDisallow: /wild/*.tmp$\nDisallow: /*?print=\n\n"
        "User-agent: mercury\nDisallow: /wild/\n",
    )
    reply = await web_tools.web_crawl({}, {"url": f"{site}/wild"})
    assert [p["url"] for p in reply["pages"]] == [
        f"{site}/wild",
        f"{site}/wild/b?view=1",
        f"{site}/wild/c.tmp?x",
    ], "a star, a $ and a query are obeyed, and a group for another agent is not the tools'"
    assert reply["visited"] == 3


@pytest.mark.asyncio
async def test_a_crawl_knows_a_site_and_a_page_by_one_form(
    site: str, configure: Callable[[dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    import ipaddress

    async def fixture_address(_host: str, _port: int) -> list[Any]:
        return [ipaddress.ip_address("127.0.0.1")]

    set_attribute(monkeypatch, tools, "_resolve", fixture_address)
    configure({**SITE_SETTINGS, tools.WEB_ALLOW: "http://*"})
    client = tools.WebTools(tools.load_web_sandbox())
    port = site.rsplit(":", 1)[1]
    try:
        reply = await client.web_crawl({}, {"url": f"HTTP://Fixture.TEST:{port}/same"})
    finally:
        await client.close()
    assert [p["url"] for p in reply["pages"]] == [
        f"http://fixture.test:{port}/same",
        f"http://fixture.test:{port}/docs/c",
    ]
    assert reply["visited"] == 2, "a page is fetched once, however its links spell it"


@pytest.mark.asyncio
async def test_a_request_names_the_path_and_the_query_as_they_were_checked(
    site: str, web_tools: Any
) -> None:
    for written, asked in (
        ("/echo/a%3Ab%2fc?q=%27x%27&r=%3d", "/echo/a%3Ab%2Fc?q=%27x%27&r=%3D"),
        ("/echo/x/../y/%2e%2e/z a?b c#d", "/echo/z%20a?b%20c"),
        ("/echo/(a);b=c,d~e!$'*+@:[]", "/echo/(a);b=c,d~e!$'*+@:[]"),
        ("/echo/caf\u00e9/%7Euser?\u00e9", "/echo/caf%C3%A9/~user?%C3%A9"),
    ):
        reply = await web_tools.web_fetch({}, {"url": f"{site}{written}"})
        assert (reply["url"], reply["text"]) == (f"{site}{asked}", asked), written


# --- the clock -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_time_now_in_utc_and_a_zone() -> None:
    reply = await tools.time_now({}, None)
    assert set(reply) == {"utc", "local", "timezone", "offset", "weekday", "epoch_ms"}
    assert reply["utc"].endswith("Z")
    assert reply["timezone"] == "UTC"
    assert reply["offset"] == "+00:00"
    moment = datetime.fromtimestamp(reply["epoch_ms"] / 1000, tz=UTC)
    assert reply["weekday"] == moment.strftime("%A")
    assert reply["local"].startswith(reply["utc"][:19])
    assert reply["local"].endswith("+00:00")
    singapore = await tools.time_now({}, {"timezone": "Asia/Singapore"})
    assert singapore["offset"] == "+08:00"
    assert singapore["local"].endswith("+08:00")
    assert singapore["timezone"] == "Asia/Singapore"
    status, message = await _astatus(tools.time_now({}, {"timezone": "Mars/Olympus"}))
    assert status == 400
    assert "is not a time zone" in message
    status, message = await _astatus(tools.time_now({}, {"tz": "UTC"}))
    assert status == 400
    assert "time_now does not take tz" in message


# --- the boot: what registers, and the health route -------------------------------------------


@pytest.mark.asyncio
async def test_without_a_sandbox_only_the_clock_registers(caplog: pytest.LogCaptureFixture) -> None:
    registry = FunctionRegistry()
    app = tools.AgentTools(registry)
    with caplog.at_level(logging.INFO):
        await app.boot()
    assert app.registered == ["time.now"]
    assert app.files is None
    assert app.web is None
    assert "File tools not registered - tools.file.root is not set" in caplog.text
    assert "Web tools not registered - tools.web.allow is empty" in caplog.text
    service = registry.get("time.now")
    assert service is not None
    assert not service.private
    assert service.instances == 10
    await app.shutdown()


@pytest.mark.asyncio
async def test_the_clock_can_be_switched_off(configure: Callable[[dict[str, Any]], None]) -> None:
    configure({tools.TIME_ENABLED: "false"})
    app = tools.AgentTools(FunctionRegistry())
    await app.boot()
    assert app.registered == []


@pytest.mark.asyncio
async def test_a_bad_sandbox_stops_the_boot_by_name(
    tmp_path: Path, configure: Callable[[dict[str, Any]], None], caplog: pytest.LogCaptureFixture
) -> None:
    configure({tools.FILE_ROOT: str(tmp_path / "missing")})
    booting = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        await booting.boot()
    assert stop.value.code == 1
    assert "tools.file.root is not a directory" in caplog.text
    configure({tools.FILE_ROOT: None, tools.WEB_ALLOW: "https://x/path"})
    booting = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
        await booting.boot()
    assert "is not a host pattern" in caplog.text
    configure({tools.WEB_ALLOW: "docs.example.com", tools.WEB_TIMEOUT_MS: "soon"})
    booting = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
        await booting.boot()
    assert "tools.web.timeout.ms must be an integer" in caplog.text


@pytest.mark.asyncio
async def test_a_setting_that_is_no_number_and_no_switch_stops_the_boot_by_name(
    workspace: Path, configure: Callable[[dict[str, Any]], None], caplog: pytest.LogCaptureFixture
) -> None:
    root = {tools.FILE_ROOT: str(workspace)}
    sites = {tools.WEB_ALLOW: "docs.example.com"}
    graph = {tools.GRAPH_URI: "bolt://graph.example:7687"}
    for settings, message in (
        ({tools.TIME_ENABLED: "yes"}, "tools.time must be true or false"),
        ({**root, tools.FILE_HIDDEN: 1}, "tools.file.hidden must be true or false"),
        ({**root, tools.FILE_MAX_BYTES: "1_0"}, "tools.file.max.bytes must be an integer"),
        (
            {**root, "tools.file.search.timeout.ms": 99},
            "tools.file.search.timeout.ms must be at least 100",
        ),
        (
            {**root, "tools.file.search.timeout.ms": 2147483648},
            "tools.file.search.timeout.ms must be at most 2147483647",
        ),
        (
            {**sites, tools.WEB_ALLOW_PRIVATE: "on"},
            "tools.web.allow.private must be true or false",
        ),
        (
            {**sites, tools.WEB_TIMEOUT_MS: 2147483648},
            "tools.web.timeout.ms must be at most 2147483647",
        ),
        (
            {**sites, tools.WEB_CRAWL_DELAY_MS: "4294967296"},
            "tools.web.crawl.delay.ms must be at most 2147483647",
        ),
        ({**graph, tools.GRAPH_WRITE: "1"}, "tools.graph.write must be true or false"),
        (
            {**graph, tools.GRAPH_TIMEOUT_MS: 2147483648},
            "tools.graph.timeout.ms must be at most 2147483647",
        ),
    ):
        configure(settings)
        booting = tools.AgentTools(FunctionRegistry())
        with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
            await booting.boot()
        assert f"Built-in tools cannot start - {message}\n" in caplog.text, message
        configure(dict.fromkeys(settings))
    configure({**root, "tools.file.search.timeout.ms": " 250 "})
    assert tools.load_file_sandbox().search_timeout_ms == 250
    configure({"tools.file.search.timeout.ms": None})
    assert tools.load_file_sandbox().search_timeout_ms == 10000


@pytest.mark.asyncio
async def test_a_full_configuration_registers_every_tool_and_serves_them_through_the_bus(
    workspace: Path,
    site: str,
    configure: Callable[[dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure({**SITE_SETTINGS, tools.FILE_ROOT: str(workspace), tools.WEB_CRAWL_MAX_PAGES: 80})
    registry = FunctionRegistry()
    app = tools.AgentTools(registry)
    set_attribute(monkeypatch, tools, "agent_tools", app)
    with caplog.at_level(logging.WARNING):
        await app.boot()
    assert "tools.web.crawl.max.pages=80 is over the tool's cap 50" in caplog.text
    assert app.registered == list(STEP_ONE_ROUTES)
    for route in STEP_ONE_ROUTES:
        service = registry.get(route)
        assert service is not None, route
        assert not service.private, route
        assert service.instances == 10, route
    po = PostOffice(registry=registry)
    try:
        read = await po.request("file.read", body={"path": "notes/plan.md"}, timeout_ms=5000)
        assert read.get_status() == 200
        assert read.body["text"].startswith("# Plan")
        refused = await po.request("file.read", body={"path": "../x"}, timeout_ms=5000)
        assert refused.get_status() == 400
        assert "outside the workspace" in str(refused.body)
        fetched = await po.request("web.fetch", body={"url": f"{site}/docs/c"}, timeout_ms=5000)
        assert fetched.get_status() == 200
        assert fetched.body["title"] == "Section C"
        clock = await po.request("time.now", body={}, timeout_ms=5000)
        assert clock.get_status() == 200
        assert clock.body["timezone"] == "UTC"
        info = await tools.tools_health({"type": "info"}, None)
        assert info["service"] == "agent.tools"
        assert info["tools"] == list(STEP_ONE_ROUTES)
        assert info["graph"] is None
        assert info["workspace"] == str(workspace.resolve())
        assert info["allowed_sites"] == ["http://127.0.0.1"]
        assert await tools.tools_health({"type": "health"}, None) == "agent.tools is running fine"
    finally:
        await registry.bus.close()
        await app.shutdown()


@pytest.mark.asyncio
async def test_the_platform_hooks_boot_and_shut_the_tools_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fresh = Platform(FunctionRegistry())
    app = tools.AgentTools(fresh.registry)
    set_attribute(monkeypatch, tools, "platform", fresh)
    set_attribute(monkeypatch, tools, "agent_tools", app)
    tools._attach()
    runner = web.AppRunner(fresh.create_app())
    await runner.setup()
    try:
        assert app.registered == ["time.now"], "the boot ran inside the server's startup"
    finally:
        await runner.cleanup()


# --- describe and the catalog files -----------------------------------------------------------


def test_describe_prints_every_row_and_what_registers(
    capsys: pytest.CaptureFixture[str], workspace: Path, configure: Callable[[dict[str, Any]], None]
) -> None:
    assert tools.describe([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# 12 built-in tool(s)")
    assert "## graph.schema (graph_schema) - NOT registered (tools.graph.uri is not set)" in out
    assert "## file.extract (file_extract) - NOT registered (tools.file.root is not set)" in out
    assert "## file.read (file_read) - NOT registered (tools.file.root is not set)" in out
    assert "## web.fetch (web_fetch) - NOT registered (tools.web.allow is empty)" in out
    assert "## time.now (time_now) - registers" in out
    for row in tools.ROWS:
        assert tools.row_json(row) in out
    configure({tools.FILE_ROOT: str(workspace), tools.WEB_ALLOW: "docs.example.com, *.example.org"})
    assert tools.describe(["file_read", "web.crawl"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# 2 built-in tool(s)")
    assert f"## file.read (file_read) - registers (workspace {workspace.resolve()})" in out
    assert "## web.crawl (web_crawl) - registers (2 allowed site pattern(s))" in out
    assert "file_write" not in out
    assert tools.describe(["nope"]) == 1
    assert "Unknown tool(s): nope" in capsys.readouterr().err


def test_the_catalog_files_are_the_rows_byte_for_byte() -> None:
    folder: Path = tools.CATALOG_DIR
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        f"{row['name']}.json" for row in tools.ROWS
    )
    for row in tools.ROWS:
        assert (folder / f"{row['name']}.json").read_text(encoding="utf-8") == tools.row_json(
            row
        ), row["name"]
        assert json.loads(tools.row_json(row)) == row


@pytest.mark.parametrize("row", tools.ROWS, ids=lambda r: r["name"])
def test_the_rows_satisfy_the_loops_catalog_rules(row: dict[str, Any]) -> None:
    assert list(row) in (
        ["name", "description", "input_schema", "route"],
        ["name", "description", "input_schema", "route", "write"],
    )
    assert re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", row["name"])
    assert row["name"] == row["route"].replace(".", "_")
    assert row["description"].strip()
    assert len(row["description"]) < 700
    schema = row["input_schema"]
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) <= set(schema["properties"])
    _check_schema(schema)
    assert row.get("write", False) is (row["name"] in WRITERS), (
        "the writers carry the mark, nothing else"
    )


def _check_schema(schema: dict[str, Any]) -> None:
    """Every keyword in the loop's closed subset, every type a JSON type, objects and arrays checked
    through."""
    assert set(schema) <= SCHEMA_KEYWORDS, set(schema) - SCHEMA_KEYWORDS
    assert schema["type"] in ("string", "integer", "boolean", "object", "array")
    if schema["type"] == "object":
        for prop in schema.get("properties", {}).values():
            _check_schema(prop)
        assert set(schema.get("required", [])) <= set(schema.get("properties", {}))
    if schema["type"] == "array":
        _check_schema(schema["items"])


# --- the knowledge graph: the pure half ---------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "clause"),
    [
        ("MATCH (n) RETURN n", None),
        ("MATCH (n) WHERE n.name = 'please SET this' RETURN n", None),
        ("MATCH (n:`CREATE`) RETURN n.offset, n.settings // DELETE later", None),
        ("MATCH (n) RETURN n /* MERGE */", None),
        ("CREATE (n:X) RETURN n", "CREATE"),
        ("match (n) set n.x = 1", "SET"),
        ("MATCH (n) DETACH DELETE n", "DELETE"),
        ("MERGE (n:X {k: 1})", "MERGE"),
        ("MATCH (n) REMOVE n:X", "REMOVE"),
        ("DROP INDEX x", "DROP"),
        ("LOAD   CSV FROM 'file:///x.csv' AS row RETURN row", "LOAD CSV"),
    ],
)
def test_write_clauses_are_found_outside_literals_and_comments(
    query: str, clause: str | None
) -> None:
    assert tools.write_clause(query) == clause


def test_delete_clauses() -> None:
    assert tools.delete_clause("MATCH (n) DETACH DELETE n") == "DELETE"
    assert tools.delete_clause("DROP CONSTRAINT c") == "DROP"
    assert tools.delete_clause("MERGE (n:X) SET n.deleted = 'DELETE'") is None
    assert tools.delete_clause("CREATE INDEX i FOR (n:X) ON (n.key)") is None


@dataclass
class FakeNode:
    element_id: str
    labels: frozenset[str]
    props: dict[str, Any]

    def items(self) -> Any:
        return self.props.items()


@dataclass
class FakeRelationship:
    element_id: str
    type: str
    start_node: FakeNode
    end_node: FakeNode
    props: dict[str, Any]

    def items(self) -> Any:
        return self.props.items()


@dataclass
class FakePath:
    nodes: list[FakeNode]
    relationships: list[FakeRelationship]


def test_render_value_shapes_nodes_relationships_paths_and_driver_types() -> None:
    import neo4j.graph
    import neo4j.spatial
    import neo4j.time

    a = FakeNode("4:g:1", frozenset({"Party", "Clause"}), {"key": "clause:1", "n": 1})
    b = FakeNode("4:g:2", frozenset({"Party"}), {"key": "party:a"})
    r = FakeRelationship("5:g:9", "BINDS", a, b, {"since": 2026})
    assert tools.render_value(a) == {
        "id": "4:g:1",
        "labels": ["Clause", "Party"],
        "properties": {"key": "clause:1", "n": 1},
    }
    assert tools.render_value(r) == {
        "id": "5:g:9",
        "type": "BINDS",
        "start": "4:g:1",
        "end": "4:g:2",
        "properties": {"since": 2026},
    }
    rendered_path = tools.render_value(FakePath([a, b], [r]))
    assert [item.get("id") for item in rendered_path] == ["4:g:1", "5:g:9", "4:g:2"]
    # the driver's own node class renders the same way
    real = neo4j.graph.Node(neo4j.graph.Graph(), "4:real:7", 7, ["Clause"], {"key": "clause:7"})
    assert tools.render_value(real) == {
        "id": "4:real:7",
        "labels": ["Clause"],
        "properties": {"key": "clause:7"},
    }
    assert (
        tools.render_value(neo4j.time.DateTime(2026, 11, 17, 10, 0, 0))
        == "2026-11-17T10:00:00.000000000"
    )
    assert tools.render_value(neo4j.time.Date(2026, 11, 17)) == "2026-11-17"
    assert tools.render_value(neo4j.spatial.CartesianPoint((1.0, 2.0))) == {
        "srid": 7203,
        "coordinates": [1.0, 2.0],
    }
    assert tools.render_value(b"\x00\x01") == "AAE="
    assert tools.render_value({"k": [1, "a", None, True]}) == {"k": [1, "a", None, True]}
    assert tools.render_value(3.5) == 3.5


def test_graph_errors_map_to_statuses_by_type() -> None:
    import neo4j.exceptions as errors

    def hydrate(code: str, message: str) -> BaseException:
        return errors.Neo4jError._hydrate_neo4j(
            code=code, message=message
        )  # the driver's own factory

    syntax = tools.graph_error(
        hydrate("Neo.ClientError.Statement.SyntaxError", "Invalid input 'X'"), timeout_ms=10
    )
    assert (syntax.status, syntax.message) == (
        400,
        "Neo.ClientError.Statement.SyntaxError: Invalid input 'X'",
    )
    timed = tools.graph_error(
        hydrate("Neo.ClientError.Transaction.TransactionTimedOut", "took too long"), timeout_ms=10
    )
    assert timed.status == 408
    assert "within 10 ms" in timed.message
    auth = tools.graph_error(
        hydrate("Neo.ClientError.Security.Unauthorized", "the credential itself"), timeout_ms=10
    )
    assert auth.status == 503
    assert "the credential itself" not in auth.message
    transient = tools.graph_error(
        hydrate("Neo.TransientError.Transaction.DeadlockDetected", "deadlock"), timeout_ms=10
    )
    assert transient.status == 503
    unavailable = tools.graph_error(errors.ServiceUnavailable("gone"), timeout_ms=10)
    assert (unavailable.status, unavailable.message) == (
        503,
        "the graph database is not reachable (ServiceUnavailable)",
    )
    assert tools.graph_error(TimeoutError(), timeout_ms=10).status == 408
    assert tools.graph_error(RuntimeError("x"), timeout_ms=10).status == 502
    passthrough = AppException(400, "mine")
    assert tools.graph_error(passthrough, timeout_ms=10) is passthrough


def test_plan_ingest_groups_and_validates() -> None:
    plan = tools.plan_ingest(
        {
            "nodes": [
                {
                    "key": "clause:1",
                    "label": "Clause",
                    "properties": {"text": "a", "n": 1, "tags": ["x", "y"], "gone": None},
                },
                {"key": "party:a", "label": "Party"},
                {"key": "clause:2", "label": "Clause", "properties": {}},
            ],
            "relationships": [
                {
                    "from": "clause:1",
                    "to": "party:a",
                    "type": "BINDS",
                    "properties": {"since": 2026},
                }
            ],
            "source": "docs/a.md",
        },
        max_nodes=10,
    )
    assert list(plan.nodes) == ["Clause", "Party"]
    assert plan.nodes["Clause"] == [
        {"key": "clause:1", "properties": {"text": "a", "n": 1, "tags": ["x", "y"]}},
        {"key": "clause:2", "properties": {}},
    ]
    assert plan.relationships == {
        "BINDS": [{"from": "clause:1", "to": "party:a", "properties": {"since": 2026}}]
    }
    assert (plan.node_count, plan.relationship_count, plan.source) == (3, 1, "docs/a.md")
    assert plan.endpoint_keys == ["clause:1", "party:a"]
    statements = tools.ingest_statements(plan)
    assert [q for q, _ in statements] == [
        (
            "UNWIND $rows AS row MERGE (n:`_Ingested`:`Clause` {key: row.key}) "
            "SET n += row.properties, n.source = $source"
        ),
        (
            "UNWIND $rows AS row MERGE (n:`_Ingested`:`Party` {key: row.key}) "
            "SET n += row.properties, n.source = $source"
        ),
        (
            "UNWIND $rows AS row MATCH (a:`_Ingested` {key: row.from}) "
            "MATCH (b:`_Ingested` {key: row.to}) MERGE (a)-[r:`BINDS`]->(b) "
            "SET r += row.properties, r.source = $source"
        ),
    ]
    # a match on key without a label reads every node of the database: no statement has one
    every = [q for q, _ in statements] + [tools.ENDPOINTS_QUERY]
    assert not [q for q in every if "(n {" in q or "(a {" in q or "(b {" in q]
    assert tools.ENDPOINTS_QUERY == (
        "UNWIND $keys AS key OPTIONAL MATCH (n:`_Ingested` {key: key}) "
        "WITH key, n WHERE n IS NULL RETURN key"
    )
    assert statements[0][1] == {"rows": plan.nodes["Clause"], "source": "docs/a.md"}
    without_source = tools.ingest_statements(
        tools.plan_ingest({"nodes": [{"key": "k", "label": "L"}]}, max_nodes=10)
    )
    assert without_source[0][0].endswith("SET n += row.properties")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({}, "nothing to ingest"),
        ({"nodes": "x"}, "must be arrays"),
        ({"nodes": [{"key": "k", "label": "Bad Label"}]}, "nodes[0].label must be an identifier"),
        ({"nodes": [{"key": "k", "label": "9L"}]}, "nodes[0].label must be an identifier"),
        ({"nodes": [{"key": "", "label": "L"}]}, "nodes[0].key must be a non-empty string"),
        ({"nodes": [{"key": "k", "label": "L"}, {"key": "k", "label": "L"}]}, "appears twice"),
        (
            {"nodes": [{"key": "k", "label": "L", "properties": {"bad-name": 1}}]},
            "not an identifier",
        ),
        ({"nodes": [{"key": "k", "label": "L", "properties": {"key": "x"}}]}, "must not set key"),
        (
            {"nodes": [{"key": "k", "label": "L", "properties": {"nested": {"a": 1}}}]},
            "scalar or a list of scalars",
        ),
        (
            {"nodes": [{"key": "k", "label": "L", "properties": {"mixed": [1, {"a": 1}]}}]},
            "list of scalars",
        ),
        ({"nodes": [{"key": "k", "label": "L", "extra": 1}]}, "nodes[0] does not take extra"),
        (
            {"relationships": [{"from": "a", "to": "b", "type": "has space"}]},
            "relationships[0].type must be an identifier",
        ),
        (
            {"relationships": [{"from": "a", "to": "b"}]},
            "relationships[0].type must be an identifier",
        ),
        ({"nodes": [{"key": "k", "label": "L"}], "source": 3}, "source must be a string"),
        (
            {"nodes": [{"key": f"k{i}", "label": "L"} for i in range(3)]},
            "3 nodes is over the limit of 2",
        ),
        (
            {"relationships": [{"from": "a", "to": "b", "type": "T"} for _ in range(9)]},
            "9 relationships is over the limit of 8",
        ),
    ],
)
def test_plan_ingest_refuses_by_rule(args: dict[str, Any], message: str) -> None:
    status, text = _status(lambda: tools.plan_ingest(args, max_nodes=2))
    assert status == 400
    assert message in text, text


def test_a_property_named_proto_is_kept_like_any_other() -> None:
    args = json.loads(
        '{"nodes": [{"key": "k", "label": "L", "properties": {"__proto__": 1, "ok": 2}},'
        ' {"key": "m", "label": "L", "properties": {"__proto__": ["a"], "constructor": "c"}}],'
        ' "relationships": [{"from": "k", "to": "m", "type": "T", "properties": {"__proto__": true}}]}'
    )
    plan = tools.plan_ingest(args, max_nodes=5)
    assert [list(row["properties"].items()) for row in plan.nodes["L"]] == [
        [("__proto__", 1), ("ok", 2)],
        [("__proto__", ["a"]), ("constructor", "c")],
    ]
    assert list(plan.relationships["T"][0]["properties"].items()) == [("__proto__", True)]
    nested = json.loads(
        '{"nodes": [{"key": "k", "label": "L", "properties": {"__proto__": {"a": 1}}}]}'
    )
    assert _status(lambda: tools.plan_ingest(nested, max_nodes=5)) == (
        400,
        "nodes[0].properties.__proto__ must be a scalar or a list of scalars",
    )


# --- the knowledge graph: the tools over a fake backend ----------------------------------------


class FakeTransaction(tools.Transaction):
    def __init__(self, script: Callable[[str, dict[str, Any], int | None], Any]):
        self.script = script
        self.calls: list[tuple[str, dict[str, Any], int | None]] = []

    async def run(
        self, query: str, parameters: dict[str, Any] | None = None, *, limit: int | None = None
    ) -> Any:
        self.calls.append((query, parameters or {}, limit))
        return self.script(query, parameters or {}, limit)


class FakeBackend:
    """Runs the work of a transaction against a script: (query, parameters, limit) -> Rows, or raise."""

    def __init__(self, script: Callable[[str, dict[str, Any], int | None], Any]):
        self.script = script
        self.transactions: list[FakeTransaction] = []
        self.modes: list[bool] = []
        self.closed = False

    async def verify(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def execute(self, work: Any, *, write: bool) -> Any:
        tx = FakeTransaction(self.script)
        self.transactions.append(tx)
        self.modes.append(write)
        return await work(tx)

    @property
    def calls(self) -> list[tuple[str, dict[str, Any], int | None]]:
        return [call for tx in self.transactions for call in tx.calls]


def _rows(
    columns: list[str],
    values: list[list[Any]],
    *,
    truncated: bool = False,
    counters: dict[str, int] | None = None,
) -> Any:
    return tools.Rows(columns, values, truncated, counters)


def _graph(
    script: Callable[[str, dict[str, Any], int | None], Any], **settings: Any
) -> tuple[Any, FakeBackend]:
    sandbox = tools.GraphSandbox(uri="bolt://graph.example:7687", **settings)
    backend = FakeBackend(script)
    return tools.GraphTools(sandbox, backend=backend), backend


def _schema_script(*, memgraph: bool = False) -> Callable[[str, dict[str, Any], int | None], Any]:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.LABEL_COUNTS_QUERY:
            return _rows(["label", "count"], [["Clause", 12], ["Party", 3], ["_Ingested", 15]])
        if query == tools.RELATIONSHIP_COUNTS_QUERY:
            return _rows(
                ["type", "from", "to", "count"],
                [
                    ["BINDS", ["Clause", "_Ingested"], ["_Ingested", "Party"], 7],
                    ["BINDS", ["Rule"], ["Party"], 1],
                ],
            )
        if query == tools.NODE_PROPERTIES_QUERIES[0]:
            if memgraph:
                raise RuntimeError("There is no procedure named 'db.schema.nodeTypeProperties'.")
            return _rows(
                ["nodeLabels", "propertyName", "propertyTypes"],
                [
                    [["Clause", "_Ingested"], "text", ["String"]],
                    [["_Ingested", "Clause"], "key", ["String"]],
                    [["Party"], "key", ["String"]],
                    [["Orphan"], None, None],
                ],
            )
        if query == tools.NODE_PROPERTIES_QUERIES[1]:
            assert memgraph, "the fallback runs only when the first procedure is missing"
            return _rows(
                ["nodeLabels", "propertyName", "propertyTypes"], [[["Clause"], "key", ["String"]]]
            )
        if query == tools.RELATIONSHIP_PROPERTIES_QUERIES[0]:
            if memgraph:
                raise RuntimeError("There is no procedure named 'db.schema.relTypeProperties'.")
            return _rows(
                ["relType", "propertyName", "propertyTypes"],
                [[":`BINDS`", "source", ["String"]], [":`CITES`", None, None]],
            )
        if query == tools.RELATIONSHIP_PROPERTIES_QUERIES[1]:
            return _rows(
                ["relType", "propertyName", "propertyTypes"], [[":BINDS", "source", ["String"]]]
            )
        raise AssertionError(f"unexpected query {query}")

    return script


@pytest.mark.asyncio
async def test_graph_schema_merges_counts_and_properties() -> None:
    graph, backend = _graph(_schema_script())
    schema = await graph.schema({}, None)
    assert schema["labels"] == [
        {
            "label": "Clause",
            "count": 12,
            "properties": [
                {"name": "key", "types": ["String"]},
                {"name": "text", "types": ["String"]},
            ],
        },
        {"label": "Orphan", "count": 0, "properties": []},
        {"label": "Party", "count": 3, "properties": [{"name": "key", "types": ["String"]}]},
    ]
    assert schema["relationship_types"] == [
        {
            "type": "BINDS",
            "count": 8,
            "from": ["Clause", "Rule"],
            "to": ["Party"],
            "properties": [{"name": "source", "types": ["String"]}],
        },
        {"type": "CITES", "count": 0, "from": [], "to": [], "properties": []},
    ]
    assert "_Ingested" not in str(schema), "the ingest label is on every node and is left out"
    assert backend.modes == [False], "the schema is read in one read transaction"


@pytest.mark.asyncio
async def test_graph_schema_falls_back_to_memgraphs_procedures() -> None:
    graph, backend = _graph(_schema_script(memgraph=True))
    schema = await graph.schema({}, {})
    assert [label["label"] for label in schema["labels"]] == ["Clause", "Party"]
    assert schema["relationship_types"][0]["properties"] == [
        {"name": "source", "types": ["String"]}
    ]
    queries = [call[0] for call in backend.calls]
    assert tools.NODE_PROPERTIES_QUERIES[1] in queries
    assert tools.RELATIONSHIP_PROPERTIES_QUERIES[1] in queries


@pytest.mark.asyncio
async def test_graph_query_runs_read_only_with_the_row_cap() -> None:
    node = FakeNode("4:g:1", frozenset({"Clause"}), {"key": "clause:1"})

    def script(query: str, parameters: dict[str, Any], limit: int | None) -> Any:
        assert "MATCH" in query
        assert parameters == {"k": "clause:1"}
        assert limit == 50
        return _rows(["n", "c"], [[node, 2]], truncated=True)

    graph, backend = _graph(script, max_rows=50)
    reply = await graph.query(
        {}, {"query": "MATCH (n {key: $k}) RETURN n, 2 AS c", "parameters": {"k": "clause:1"}}
    )
    assert reply == {
        "columns": ["n", "c"],
        "rows": [[{"id": "4:g:1", "labels": ["Clause"], "properties": {"key": "clause:1"}}, 2]],
        "truncated": True,
    }
    assert backend.modes == [False]
    for body, message in (
        ({"query": "MATCH (n) SET n.x = 1 RETURN n"}, "query carries SET, a write clause"),
        ({"query": "   "}, "query must not be empty"),
        ({"query": "MATCH (n) RETURN n", "parameters": [1]}, "parameters must be a map"),
        ({"cypher": "MATCH (n) RETURN n"}, "graph_query does not take cypher"),
    ):
        status, text = await _astatus(graph.query({}, body))
        assert status == 400, text
        assert message in text, text
    assert len(backend.transactions) == 1, "a refused query never reaches the database"


@pytest.mark.asyncio
async def test_graph_query_maps_a_database_failure() -> None:
    import neo4j.exceptions as errors

    def script(_query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        raise errors.Neo4jError._hydrate_neo4j(
            code="Neo.ClientError.Statement.SyntaxError", message="Invalid input"
        )

    graph, _backend = _graph(script)
    status, text = await _astatus(graph.query({}, {"query": "MATCH (n RETURN n"}))
    assert status == 400
    assert text == "Neo.ClientError.Statement.SyntaxError: Invalid input"


@pytest.mark.asyncio
async def test_graph_write_returns_counters_and_guards_deletion(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        assert query.startswith("CREATE INDEX")
        return _rows([], [], counters={"indexes_added": 1})

    graph, backend = _graph(script, write=True)
    with caplog.at_level(logging.INFO):
        reply = await graph.write(
            {}, {"query": "CREATE INDEX clause_key FOR (n:Clause) ON (n.key)"}
        )
    assert reply["counters"] == {
        name: (1 if name == "indexes_added" else 0) for name in tools.COUNTER_NAMES
    }
    assert (reply["columns"], reply["rows"], reply["truncated"]) == ([], [], False)
    assert backend.modes == [True]
    assert "graph.write 200 indexes_added=1" in caplog.text
    status, text = await _astatus(graph.write({}, {"query": "MATCH (n:Clause) DETACH DELETE n"}))
    assert status == 400
    assert "query carries DELETE - deletion is not allowed" in text
    assert tools.GRAPH_DELETE in text
    status, text = await _astatus(graph.write({}, {"query": "DROP INDEX clause_key"}))
    assert status == 400
    assert "DROP" in text
    allowed, backend = _graph(
        lambda q, p, limit: _rows([], [], counters={"nodes_deleted": 3}), write=True, delete=True
    )
    reply = await allowed.write({}, {"query": "MATCH (n:Clause) DETACH DELETE n"})
    assert reply["counters"]["nodes_deleted"] == 3


@pytest.mark.asyncio
async def test_graph_ingest_merges_nodes_then_checks_endpoints_then_merges_relationships() -> None:
    def script(query: str, parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            return _rows(["name"], [[tools.INGEST_CONSTRAINT]])
        if query == tools.ENDPOINTS_QUERY:
            assert parameters == {"keys": ["clause:1", "party:a"]}
            return _rows(["key"], [])
        return _rows([], [], counters={"nodes_created": 1})

    graph, backend = _graph(script, write=True)
    body = {
        "nodes": [
            {"key": "clause:1", "label": "Clause", "properties": {"text": "pay within 30 days"}},
            {"key": "party:a", "label": "Party"},
        ],
        "relationships": [{"from": "clause:1", "to": "party:a", "type": "BINDS"}],
        "source": "contracts/a.md",
    }
    assert await graph.ingest({}, body) == {"nodes": 2, "relationships": 1}
    queries = [call[0] for call in backend.calls]
    assert queries[0] == tools.INGEST_CONSTRAINT_QUERY, (
        "the constraint is there: nothing to prepare"
    )
    assert [q.split(" ")[0] if q != tools.ENDPOINTS_QUERY else "CHECK" for q in queries[1:]] == [
        "UNWIND",
        "UNWIND",
        "CHECK",
        "UNWIND",
    ]
    assert "MERGE (n:`_Ingested`:`Clause`" in queries[1]
    assert "MERGE (n:`_Ingested`:`Party`" in queries[2]
    assert "MERGE (a)-[r:`BINDS`]->(b)" in queries[4]
    assert backend.calls[1][1] == {
        "rows": [{"key": "clause:1", "properties": {"text": "pay within 30 days"}}],
        "source": "contracts/a.md",
    }
    assert backend.modes == [False, True], "a read for the constraint, then one write transaction"
    # the same ingest again runs the same statements - idempotence is the MERGE's - and the
    # constraint is not asked for again in this process
    assert await graph.ingest({}, body) == {"nodes": 2, "relationships": 1}
    assert backend.modes == [False, True, True]
    assert [call[0] for call in backend.calls].count(tools.INGEST_CONSTRAINT_QUERY) == 1


def _neo4j_error(code: str, message: str = "refused") -> BaseException:
    import neo4j.exceptions as errors

    return errors.Neo4jError._hydrate_neo4j(code=code, message=message)  # the driver's own factory


INGEST_ONE_NODE = {"nodes": [{"key": "clause:1", "label": "Clause"}]}


@pytest.mark.asyncio
async def test_the_first_ingest_prepares_a_graph_written_before_the_label(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            return _rows(["name"], [])
        if query == tools.INGEST_LABEL_STATEMENT:
            return _rows([], [], counters={"labels_added": 42})
        return _rows([], [])

    graph, backend = _graph(script, write=True)
    with caplog.at_level(logging.INFO):
        assert await graph.ingest({}, INGEST_ONE_NODE) == {"nodes": 1, "relationships": 0}
    queries = [call[0] for call in backend.calls]
    # the nodes take the label before the constraint is made, and both before anything is merged:
    # a merge through the label would not find an unlabelled node and would write it a second time
    assert queries[:3] == [
        tools.INGEST_CONSTRAINT_QUERY,
        tools.INGEST_LABEL_STATEMENT,
        tools.INGEST_CONSTRAINT_STATEMENT,
    ]
    assert queries[3].startswith("UNWIND $rows AS row MERGE (n:`_Ingested`:`Clause`")
    assert backend.modes == [False, True, True, True], "a schema change has its own transaction"
    assert [len(tx.calls) for tx in backend.transactions] == [1, 1, 1, 1]
    assert (
        "graph.ingest prepared the graph - 42 node(s) took the label _Ingested, "
        "constraint mercury_ingested_key created" in caplog.text
    )
    assert await graph.ingest({}, INGEST_ONE_NODE) == {"nodes": 1, "relationships": 0}
    assert len(backend.transactions) == 5, "prepared once in this process"


@pytest.mark.asyncio
async def test_a_key_on_two_nodes_refuses_the_ingest_and_names_the_query_that_lists_them() -> None:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            return _rows(["name"], [])
        if query == tools.INGEST_CONSTRAINT_STATEMENT:
            raise _neo4j_error("Neo.DatabaseError.Schema.ConstraintCreationFailed")
        return _rows([], [])

    graph, backend = _graph(script, write=True)
    for _attempt in range(2):
        status, text = await _astatus(graph.ingest({}, INGEST_ONE_NODE))
        assert status == 409
        assert text.endswith(tools.INGEST_DUPLICATES_QUERY)
        assert "nothing was ingested" in text
    queries = [call[0] for call in backend.calls]
    assert not [q for q in queries if q.startswith("UNWIND")], "nothing was merged"
    assert queries.count(tools.INGEST_CONSTRAINT_STATEMENT) == 2, "the next ingest tries again"


@pytest.mark.asyncio
async def test_a_process_that_may_not_create_the_constraint_names_the_statement() -> None:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            return _rows(["name"], [])
        if query == tools.INGEST_CONSTRAINT_STATEMENT:
            raise _neo4j_error("Neo.ClientError.Security.Forbidden")
        return _rows([], [])

    graph, backend = _graph(script, write=True)
    status, text = await _astatus(graph.ingest({}, INGEST_ONE_NODE))
    assert status == 503
    assert text.endswith(tools.INGEST_CONSTRAINT_STATEMENT)
    assert not [call for call in backend.calls if call[0].startswith("UNWIND")]


@pytest.mark.asyncio
async def test_a_database_without_neo4js_constraint_commands_is_matched_by_the_label(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            raise _neo4j_error(
                "Memgraph.ClientError.MemgraphError.MemgraphError", "mismatched input 'YIELD'"
            )
        return _rows([], [])

    graph, backend = _graph(script, write=True)
    with caplog.at_level(logging.WARNING):
        assert await graph.ingest({}, INGEST_ONE_NODE) == {"nodes": 1, "relationships": 0}
    queries = [call[0] for call in backend.calls]
    assert queries[:2] == [tools.INGEST_CONSTRAINT_QUERY, tools.INGEST_LABEL_STATEMENT]
    assert tools.INGEST_CONSTRAINT_STATEMENT not in queries
    assert queries[2].startswith("UNWIND $rows AS row MERGE (n:`_Ingested`:`Clause`")
    assert "the index on its key is the installation's to create" in caplog.text


@pytest.mark.asyncio
async def test_a_failure_while_preparing_keeps_its_status_and_is_tried_again() -> None:
    outcomes: list[BaseException | None] = [
        _neo4j_error("Neo.TransientError.General.DatabaseUnavailable"),
        None,
    ]

    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            failure = outcomes.pop(0)
            if failure is not None:
                raise failure
            return _rows(["name"], [[tools.INGEST_CONSTRAINT]])
        if query == tools.INGEST_LABEL_STATEMENT:
            raise TimeoutError
        return _rows([], [])

    graph, backend = _graph(script, write=True, timeout_ms=1500)
    status, _text = await _astatus(graph.ingest({}, INGEST_ONE_NODE))
    assert status == 503, "an unreachable database is not another dialect"
    assert await graph.ingest({}, INGEST_ONE_NODE) == {"nodes": 1, "relationships": 0}

    def slow(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            return _rows(["name"], [])
        if query == tools.INGEST_LABEL_STATEMENT:
            raise TimeoutError
        return _rows([], [])

    graph, backend = _graph(slow, write=True, timeout_ms=1500)
    status, text = await _astatus(graph.ingest({}, INGEST_ONE_NODE))
    assert status == 408
    assert "did not finish within 1500 ms" in text
    assert text.endswith(tools.INGEST_LABEL_STATEMENT)
    assert not [call for call in backend.calls if call[0].startswith("UNWIND")]


@pytest.mark.asyncio
async def test_graph_ingest_refuses_a_missing_endpoint_before_any_relationship_is_written() -> None:
    def script(query: str, _parameters: dict[str, Any], _limit: int | None) -> Any:
        if query == tools.INGEST_CONSTRAINT_QUERY:
            return _rows(["name"], [[tools.INGEST_CONSTRAINT]])
        if query == tools.ENDPOINTS_QUERY:
            return _rows(["key"], [["ghost:1"]])
        return _rows([], [])

    graph, backend = _graph(script, write=True)
    status, text = await _astatus(
        graph.ingest(
            {},
            {
                "nodes": [{"key": "clause:1", "label": "Clause"}],
                "relationships": [{"from": "clause:1", "to": "ghost:1", "type": "BINDS"}],
            },
        )
    )
    assert status == 400
    assert text == "relationship endpoints not found in the graph or in this call: ghost:1"
    assert [q for q in (call[0] for call in backend.calls) if "MERGE (a)" in q] == [], (
        "no relationship statement ran"
    )
    status, text = await _astatus(graph.ingest({}, {"nodes": [{"key": "k", "label": "Bad Label"}]}))
    assert status == 400
    assert "identifier" in text
    assert len(backend.transactions) == 2, "a refused ingest never reaches the database"


def test_graph_sandbox_address_hides_the_credential() -> None:
    # put together at run time: a credential scanner reports a database URL written out with a password
    user_information = "user:sample-word"
    sandbox = tools.GraphSandbox(uri=f"neo4j+s://{user_information}@graph.example:7687/x?y=1")
    assert sandbox.address == "neo4j+s://graph.example:7687"


# --- file.extract --------------------------------------------------------------------------------


def _pdf(pages: list[str]) -> bytes:
    """A minimal PDF with one line of text per page, with a correct cross-reference table."""
    objects: list[bytes] = []
    page_ids = [4 + 2 * i for i in range(len(pages))]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for index, text in enumerate(pages):
        content = f"BT /F1 12 Tf 72 712 Td ({text}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {page_ids[index] + 1} 0 R >>".encode()
        )
        objects.append(
            b"<< /Length "
            + str(len(content)).encode()
            + b" >>\nstream\n"
            + content
            + b"\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def _docx(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    import docx

    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if table:
        grid = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, cell in enumerate(row):
                grid.cell(r, c).text = cell
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def documents(workspace: Path, files: Any) -> Any:
    (workspace / "docs").mkdir()
    (workspace / "docs" / "agreement.pdf").write_bytes(
        _pdf(
            [
                "Hello page one",
                "Second page here",
                "Third and last page of the agreement, with more words",
            ]
        )
    )
    (workspace / "docs" / "policy.docx").write_bytes(
        _docx(["Policy title", "Pay within thirty days."], [["Party", "Role"], ["A", "Supplier"]])
    )
    (workspace / "docs" / "page.html").write_text(
        "<html><head><title>T</title></head><body><h1>Heading</h1><p>Body text.</p></body></html>",
        encoding="utf-8",
    )
    (workspace / "docs" / "archive.zip").write_bytes(b"PK\x03\x04" + b"\x00" * 30)
    return files


def test_extract_a_pdf_with_page_markers_and_a_range(documents: Any) -> None:
    reply = documents.extract({}, {"path": "docs/agreement.pdf"})
    assert (reply["path"], reply["type"], reply["pages"], reply["truncated"]) == (
        "docs/agreement.pdf",
        "pdf",
        3,
        False,
    )
    assert (
        reply["text"]
        == "--- page 1 ---\nHello page one\n\n--- page 2 ---\nSecond page here\n\n--- page 3 ---\nThird and last page of the agreement, with more words"
    )
    assert (
        documents.extract({}, {"path": "docs/agreement.pdf", "pages": "2"})["text"]
        == "--- page 2 ---\nSecond page here"
    )
    ranged = documents.extract({}, {"path": "docs/agreement.pdf", "pages": "3, 1-2, 9"})
    assert [line for line in ranged["text"].splitlines() if line.startswith("---")] == [
        "--- page 3 ---",
        "--- page 1 ---",
        "--- page 2 ---",
    ]
    cut = documents.extract({}, {"path": "docs/agreement.pdf", "max_chars": 100})
    assert len(cut["text"]) == 100
    assert cut["truncated"] is True


def test_extract_word_html_and_text_documents(documents: Any) -> None:
    word = documents.extract({}, {"path": "docs/policy.docx"})
    assert (word["type"], word["pages"]) == ("docx", 1)
    assert (
        word["text"]
        == "--- page 1 ---\nPolicy title\n\nPay within thirty days.\n\nParty | Role\nA | Supplier"
    )
    html = documents.extract({}, {"path": "docs/page.html"})
    assert (html["type"], html["text"]) == ("html", "--- page 1 ---\nHeading\n\nBody text.")
    text = documents.extract({}, {"path": "notes/plan.md"})
    assert (text["type"], text["text"]) == ("text", "--- page 1 ---\n# Plan\n\nWrite the tools.")


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        ({"path": "data/image.png"}, 400, "not a PDF, Word, HTML or text document (a PNG image)"),
        ({"path": "docs/archive.zip"}, 400, "not a PDF, Word, HTML or text document"),
        (
            {"path": "docs/agreement.pdf", "pages": "x"},
            400,
            "pages must be page numbers and ranges",
        ),
        ({"path": "docs/agreement.pdf", "pages": "0"}, 400, "counted from 1"),
        ({"path": "docs/agreement.pdf", "pages": "3-1"}, 400, "counted from 1"),
        ({"path": "docs/agreement.pdf", "pages": 2}, 400, "pages must be a string"),
        ({"path": "docs/agreement.pdf", "max_chars": 10}, 400, "max_chars must be at least 100"),
        ({"path": "docs/missing.pdf"}, 404, "file not found"),
        ({"path": "docs"}, 400, "is a directory"),
        ({"path": "../outside/secret.txt"}, 400, "outside the workspace"),
    ],
)
def test_extract_refuses_by_rule(
    documents: Any, body: dict[str, Any], status: int, message: str
) -> None:
    got = _status(lambda: documents.extract({}, body))
    assert got[0] == status, got
    assert message in got[1], got


def test_page_range_and_document_kind() -> None:
    assert tools.page_range(None, 3) == [1, 2, 3]
    assert tools.page_range(" ", 2) == [1, 2]
    assert tools.page_range("2-9", 3) == [2, 3]
    assert tools.page_range("1,1,2", 3) == [1, 2]
    assert tools.page_range("1-3", 0) == []
    assert tools.document_kind(b"%PDF-1.7 ...", ".pdf") == "pdf"
    assert tools.document_kind(b"<!DOCTYPE html><html>", ".txt") == "html"
    assert tools.document_kind(b"plain words", ".htm") == "html"
    assert tools.document_kind(b"plain words", ".md") == "text"
    assert tools.document_kind(b"\x89PNG\r\n", ".png") is None
    assert tools.document_kind(_docx(["x"]), ".docx") == "docx"


def test_pages_are_numbers_in_the_digits_0_to_9() -> None:
    for spec in ("+2", "1_0", "1 - 3", "1- 2", "\u0663", "\uff11", "\u00b2", "1--2", "2.0", "0x2"):
        assert _status(lambda spec=spec: tools.page_range(spec, 12)) == (
            400,
            "pages must be page numbers and ranges such as 1-3,7",
        ), spec
    assert tools.page_range(" 2 ", 12) == [2]
    assert tools.page_range("00002, 1-3", 12) == [2, 1, 3]
    assert tools.page_range("\u00a02\u3000,\u20283", 12) == [2, 3], "white space both packs take"
    assert tools.page_range("9007199254740991", 12) == [], (
        "a page beyond the document selects nothing"
    )
    assert tools.page_range("2-9007199254740991", 3) == [2, 3]
    for spec in (
        "9007199254740992",
        "9007199254740993-9007199254740992",
        "2-9007199254740992",
        "9" * 5000,
        "2-" + "9" * 5000,
        "\u00852",
        "\ufeff2",
        "2\u001f",
    ):
        assert _status(lambda spec=spec: tools.page_range(spec, 12)) == (
            400,
            "pages must be page numbers and ranges such as 1-3,7",
        ), spec[:20]


# --- the boot with the graph and the documents --------------------------------------------------


class FakeBolt(FakeBackend):
    def __init__(self, sandbox: Any):
        super().__init__(lambda q, p, limit: _rows([], []))
        self.sandbox = sandbox


@pytest.mark.asyncio
async def test_the_graph_tools_register_by_the_uri_and_the_write_gate(
    configure: Callable[[dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    set_attribute(monkeypatch, tools, "Bolt", FakeBolt)
    configure(
        {
            tools.GRAPH_URI: "bolt://graph.example:7687",
            tools.GRAPH_USERNAME: "neo4j",
            tools.GRAPH_PASSWORD: "a-value-never-logged",
            tools.TIME_ENABLED: False,
        }
    )
    reads = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.INFO):
        await reads.boot()
    assert reads.registered == ["graph.schema", "graph.query"]
    assert "graph.write and graph.ingest not registered - tools.graph.write is false" in caplog.text
    assert "Graph tools registered - bolt://graph.example:7687" in caplog.text
    assert "a-value-never-logged" not in caplog.text
    assert reads.graph is not None
    assert reads.graph.sandbox.password == "a-value-never-logged"
    await reads.shutdown()
    assert reads.graph.backend.closed
    configure({tools.GRAPH_WRITE: "true", tools.GRAPH_DELETE: True})
    writes = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.INFO):
        await writes.boot()
    assert writes.registered == ["graph.schema", "graph.query", "graph.write", "graph.ingest"]
    assert "writes allowed, deletion allowed" in caplog.text
    set_attribute(monkeypatch, tools, "agent_tools", writes)
    info = await tools.tools_health({"type": "info"}, None)
    assert info["graph"] == "bolt://graph.example:7687"
    assert info["tools"] == writes.registered


@pytest.mark.asyncio
async def test_a_graph_that_does_not_answer_at_boot_is_logged_not_fatal(
    configure: Callable[[dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Unreachable(FakeBolt):
        async def verify(self) -> None:
            raise OSError("connection refused")

    set_attribute(monkeypatch, tools, "Bolt", Unreachable)
    configure({tools.GRAPH_URI: "bolt://graph.example:7687", tools.TIME_ENABLED: False})
    app = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.WARNING):
        await app.boot()
    assert app.registered == ["graph.schema", "graph.query"]
    assert "does not answer yet (OSError); calls fail until it does" in caplog.text


@pytest.mark.asyncio
async def test_a_bad_graph_configuration_stops_the_boot_by_name(
    configure: Callable[[dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure({tools.GRAPH_URI: "http://graph.example:7474"})
    booting = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
        await booting.boot()
    assert "tools.graph.uri must be a Bolt URI" in caplog.text
    # the refusal quotes the URI as a line writes a URL: no user id, no password, no query string
    caplog.clear()
    configure(
        {tools.GRAPH_URI: "http://sample-user:sample-word@graph.example:7474/db?key=sample-key"}
    )
    booting = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
        await booting.boot()
    assert "not http://***@graph.example:7474/db\n" in caplog.text
    assert "sample-word" not in caplog.text
    assert "sample-key" not in caplog.text
    configure({tools.GRAPH_URI: "bolt://graph.example:7687"})
    set_attribute(monkeypatch, tools, "neo4j", None)
    booting = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
        await booting.boot()
    assert (
        "the Bolt driver is not installed - pip install 'mercury-composable[graph]'" in caplog.text
    )


@pytest.mark.asyncio
async def test_file_extract_registers_only_with_the_documents_extra(
    workspace: Path,
    configure: Callable[[dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure({tools.FILE_ROOT: str(workspace), tools.TIME_ENABLED: False})
    with_documents = tools.AgentTools(FunctionRegistry())
    await with_documents.boot()
    assert "file.extract" in with_documents.registered
    set_attribute(monkeypatch, tools, "pypdf", None)
    without = tools.AgentTools(FunctionRegistry())
    with caplog.at_level(logging.INFO):
        await without.boot()
    assert "file.extract" not in without.registered
    assert (
        "file.extract not registered - pip install 'mercury-composable[documents]'" in caplog.text
    )
    assert tools.describe(["file_extract"]) == 0


def test_describe_states_for_the_graph_and_the_documents(
    capsys: pytest.CaptureFixture[str], configure: Callable[[dict[str, Any]], None]
) -> None:
    configure({tools.GRAPH_URI: "bolt://graph.example:7687"})
    assert tools.describe(["graph_query", "graph_write"]) == 0
    out = capsys.readouterr().out
    assert "## graph.query (graph_query) - registers (bolt://graph.example:7687)" in out
    assert "## graph.write (graph_write) - NOT registered (tools.graph.write is false)" in out
    configure({tools.GRAPH_WRITE: True})
    assert tools.describe(["graph_ingest"]) == 0
    assert (
        "## graph.ingest (graph_ingest) - registers (bolt://graph.example:7687)"
        in capsys.readouterr().out
    )


# --- the live graph (gated) ---------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("TOOLS_GRAPH_TEST_URI"),
    reason="a live graph database: set TOOLS_GRAPH_TEST_URI (and TOOLS_GRAPH_TEST_PASSWORD, TOOLS_GRAPH_TEST_USER), "
    "e.g. the one extensions/agent-tools/dev/graph-up.sh starts",
)
@pytest.mark.asyncio
async def test_live_graph_round_trip(configure: Callable[[dict[str, Any]], None]) -> None:
    configure(
        {
            tools.GRAPH_URI: os.environ["TOOLS_GRAPH_TEST_URI"],
            tools.GRAPH_USERNAME: os.environ.get("TOOLS_GRAPH_TEST_USER", "neo4j"),
            tools.GRAPH_PASSWORD: os.environ.get("TOOLS_GRAPH_TEST_PASSWORD", ""),
            tools.GRAPH_WRITE: True,
            tools.GRAPH_DELETE: True,
        }
    )
    graph = tools.GraphTools(tools.load_graph_sandbox())
    cleanup = "MATCH (n) WHERE n:T_Clause OR n:T_Party DETACH DELETE n"
    body = {
        "nodes": [
            {
                "key": "t_clause:1",
                "label": "T_Clause",
                "properties": {"text": "pay within 30 days", "days": 30},
            },
            {"key": "t_party:a", "label": "T_Party", "properties": {"name": "supplier a"}},
        ],
        "relationships": [
            {
                "from": "t_clause:1",
                "to": "t_party:a",
                "type": "T_BINDS",
                "properties": {"since": 2026},
            }
        ],
        "source": "contracts/a.md",
    }
    try:
        await graph.backend.verify()
        await graph.write({}, {"query": cleanup})
        assert await graph.ingest({}, body) == {"nodes": 2, "relationships": 1}
        assert await graph.ingest({}, body) == {"nodes": 2, "relationships": 1}, "idempotent"
        count = await graph.query({}, {"query": "MATCH (n:T_Clause) RETURN count(n) AS c"})
        assert count["rows"] == [[1]], "the second ingest created nothing"
        rows = await graph.query(
            {},
            {
                "query": "MATCH (a:T_Clause)-[r:T_BINDS]->(b) RETURN a, r, b, a.days + $x AS sum",
                "parameters": {"x": 1},
            },
        )
        node, relationship, party, total = rows["rows"][0]
        assert sorted(node["labels"]) == ["T_Clause", "_Ingested"]
        assert node["properties"]["key"] == "t_clause:1"
        assert node["properties"]["source"] == "contracts/a.md"
        assert relationship["type"] == "T_BINDS"
        assert relationship["start"] == node["id"]
        assert relationship["end"] == party["id"]
        assert relationship["properties"] == {"since": 2026, "source": "contracts/a.md"}
        assert total == 31
        path = await graph.query(
            {}, {"query": "MATCH p = (:T_Clause)-[:T_BINDS]->(:T_Party) RETURN p"}
        )
        assert [
            sorted(item["labels"]) if "labels" in item else item["type"]
            for item in path["rows"][0][0]
        ] == [
            ["T_Clause", "_Ingested"],
            "T_BINDS",
            ["T_Party", "_Ingested"],
        ]
        schema = await graph.schema({}, None)
        clause = next(label for label in schema["labels"] if label["label"] == "T_Clause")
        assert clause["count"] == 1
        assert {p["name"] for p in clause["properties"]} >= {
            "key",
            "text",
            "days",
            "source",
        }
        binds = next(kind for kind in schema["relationship_types"] if kind["type"] == "T_BINDS")
        assert (binds["count"], binds["from"], binds["to"]) == (1, ["T_Clause"], ["T_Party"])
        status, text = await _astatus(
            graph.query({}, {"query": "MATCH (n:T_Clause) SET n.x = 1 RETURN n"})
        )
        assert status == 400
        assert "write clause" in text
        status, text = await _astatus(graph.query({}, {"query": "MATCH (n:T_Clause RETURN n"}))
        assert status == 400
        assert text.startswith("Neo.ClientError.Statement.SyntaxError")
        status, text = await _astatus(
            graph.ingest(
                {}, {"relationships": [{"from": "t_clause:1", "to": "ghost:9", "type": "T_BINDS"}]}
            )
        )
        assert status == 400
        assert "ghost:9" in text
        guarded = tools.GraphTools(
            tools.GraphSandbox(
                uri=graph.sandbox.uri,
                username=graph.sandbox.username,
                password=graph.sandbox.password,
                write=True,
            )
        )
        try:
            status, text = await _astatus(guarded.write({}, {"query": cleanup}))
            assert status == 400
            assert "deletion is not allowed" in text
        finally:
            await guarded.close()
        # a key names one node: the constraint refuses it under another label
        status, text = await _astatus(
            graph.ingest({}, {"nodes": [{"key": "t_clause:1", "label": "T_Party"}]})
        )
        assert status == 400
        assert "ConstraintValidationFailed" in text
        # a node written before the label existed: a new process prepares the graph, and the
        # same key is merged into that node, not written a second time
        await graph.write({}, {"query": "CREATE (:T_Clause {key: 't_clause:old', text: 'old'})"})
        await graph.write({}, {"query": f"DROP CONSTRAINT `{tools.INGEST_CONSTRAINT}` IF EXISTS"})
        later = tools.GraphTools(graph.sandbox)
        try:
            old = {"key": "t_clause:old", "label": "T_Clause", "properties": {"days": 7}}
            assert await later.ingest({}, {"nodes": [old]}) == {"nodes": 1, "relationships": 0}
            found = await later.query(
                {}, {"query": "MATCH (n:_Ingested {key: 't_clause:old'}) RETURN n.text, n.days"}
            )
            assert found["rows"] == [["old", 7]], "one node, with the old and the new property"
        finally:
            await later.close()
        deleted = await graph.write({}, {"query": cleanup})
        assert deleted["counters"]["nodes_deleted"] == 3
        assert deleted["counters"]["relationships_deleted"] == 1
    finally:
        await graph.close()
