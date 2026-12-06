"""
The essential built-in tools for agent loops - files inside one workspace, the web inside an
allowlist of sites, and a clock - as composable functions of a pack extension (RFC-0013; the
engines' ``draft-design-specs/agent-essential-tools.md``). A graph's agent loop (``llm.run``)
names a route of this application in its tool catalog, the engine reaches the route through
declarative Event-over-HTTP like any other function, and the model's arguments arrive as the
event body. The loop, the catalog and the graph see nothing special about a built-in tool: a route
names the capability (``file.read``, ``web.fetch``), never the implementation.

The sandbox is deployment configuration, never an argument of a call:

- ``tools.file.root`` names the one directory tree the four file tools may touch (``file.read``,
  ``file.write``, ``file.list``, ``file.search``). Every path is relative to it, resolved with
  symbolic links followed, and refused when the result is outside the root. A search by regular
  expression runs in a child interpreter, ended at ``tools.file.search.timeout.ms``.
- ``tools.web.allow`` names the host patterns the two web tools may reach (``web.fetch``,
  ``web.crawl``), over https unless a host is listed with ``http://``; an address in a loopback,
  private, link-local or multicast range is refused unless ``tools.web.allow.private=true``, and
  every redirect is checked again. A URL is read by the tools' own rules, the same in both packs.
- ``tools.graph.uri`` names the one graph database the four knowledge-graph tools reach over the
  Bolt protocol (``graph.schema``, ``graph.query`` in a read transaction; ``graph.write`` and
  ``graph.ingest`` only when ``tools.graph.write=true``, deletion only when ``tools.graph.delete=true``);
  the ``graph`` extra installs the driver.
- ``file.extract`` (PDF and Word documents to text) registers with the file tools when the
  ``documents`` extra is installed.
- ``time.now`` reads nothing and registers unless ``tools.time=false``.

A tool whose sandbox is not configured does not register, so an unconfigured tool is a 404 to the
loop's pre-flight check, not an open door. Every tool refuses an argument outside its sandbox with
a 400 that names the rule - the loop returns it to the model as that call's error, and the node
never fails because of a tool. Results are text, capped by the tool's own limits, and data a model
reads, never an instruction the loop obeys.

Run:  mercury-serve extensions/agent-tools/agent_tools.py -Dtools.file.root=/srv/workspace

Each tool ships the catalog row an author copies onto the graph (the name the model sees, the
description, the input schema, the route and the write mark); ``describe`` prints them and says
which tools register under the current configuration::

    python extensions/agent-tools/agent_tools.py describe [name ...]

The same rows are kept as files under ``catalog/`` next to this module, shared byte for byte
with the Node.js twin (mercury-nodejs ``extensions/agent-tools``).
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import contextlib
import io
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import zipfile
from collections import deque
from collections.abc import Awaitable, Callable, Generator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from yarl import URL

try:
    import neo4j
    from neo4j import exceptions as neo4j_errors
except (
    ImportError
):  # the graph tools register only with the driver - pip install 'mercury-composable[graph]'
    neo4j = None
    neo4j_errors = None

try:
    import docx
    import pypdf
except (
    ImportError
):  # file.extract registers only with the libraries - pip install 'mercury-composable[documents]'
    docx = None
    pypdf = None

from mercury_composable import (
    AppException,
    Body,
    FunctionRegistry,
    __version__,
    app_config,
    default_registry,
    get_logger,
    iso_utc,
    mask_url,
    platform,
    preload,
)

log = get_logger(__name__)

# --- the contract's defaults and limits -----------------------------------------------------

INSTANCES = 10
USER_AGENT = f"Mercury-Composable-AgentTools/{__version__} (+https://github.com/Accenture/mercury-composable)"
# the token robots.txt rules are matched against
ROBOTS_AGENT = "MercuryComposable"

# how a number is read, the same in both packs: the largest whole number both hold exactly
# (2**53 - 1) - above it the Node.js twin's numbers round, and the twins would read two different
# numbers from one value
MAX_WHOLE = 9007199254740991
# the longest wait both packs' timers hold, in milliseconds (2**31 - 1, about 24.8 days): the
# Node.js twin's timers keep a delay in 32 bits with a sign and fire at once on a longer one
MAX_TIMER_MS = 2147483647
# the white space ignored around a number, a switch and an entry of a list: the characters
# Python's str.strip() and JavaScript's trim() both take for white space, so neither pack
# accepts a character the other refuses
_BLANKS = "\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
# a run of the digits 0 to 9: \d is those only under re.ASCII - without the flag it would let
# in the digits of every script
_DIGITS = re.compile(r"\d+", re.ASCII)

# files: the workspace and its limits
FILE_ROOT = "tools.file.root"
FILE_MAX_BYTES = "tools.file.max.bytes"
FILE_HIDDEN = "tools.file.hidden"
FILE_WRITE_EXTENSIONS = "tools.file.write.extensions"
FILE_LINE_MAX_CHARS = "tools.file.line.max.chars"
FILE_SEARCH_TIMEOUT_MS = "tools.file.search.timeout.ms"
DEFAULT_FILE_MAX_BYTES = 256 * 1024
DEFAULT_LINE_MAX_CHARS = 500
DEFAULT_SEARCH_TIMEOUT_MS = 10000
LIST_DEFAULT, LIST_CAP = 200, 2000
SEARCH_DEFAULT, SEARCH_CAP = 100, 1000
CONTEXT_CAP = 3
# how many directory entries a list or a search looks at before it gives up - the tool's own bound
SCAN_LIMIT = 20000
WRITE_MODES = ("create", "overwrite", "append")

# the web: the allowlist and its limits
WEB_ALLOW = "tools.web.allow"
WEB_ALLOW_PRIVATE = "tools.web.allow.private"
WEB_MAX_BYTES = "tools.web.max.bytes"
WEB_TIMEOUT_MS = "tools.web.timeout.ms"
WEB_CRAWL_MAX_PAGES = "tools.web.crawl.max.pages"
WEB_CRAWL_DELAY_MS = "tools.web.crawl.delay.ms"
WEB_PAGE_MAX_CHARS = "tools.web.page.max.chars"
DEFAULT_WEB_MAX_BYTES = 1024 * 1024
DEFAULT_WEB_TIMEOUT_MS = 10000
MIN_WEB_TIMEOUT_MS = 100
CRAWL_PAGES_DEFAULT, CRAWL_PAGES_CAP = 10, 50
CRAWL_DEPTH_DEFAULT, CRAWL_DEPTH_CAP = 2, 5
DEFAULT_CRAWL_DELAY_MS = 500
DEFAULT_PAGE_MAX_CHARS = 20000
# a crawl's whole text budget, under the loop's default result limit (llm.run.result.limit, 65536)
CRAWL_RESULT_MAX_CHARS = 60000
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
FETCH_MODES = ("text", "markdown", "raw")

# documents: file.extract
FILE_EXTRACT_MAX_CHARS = "tools.file.extract.max.chars"
DEFAULT_EXTRACT_MAX_CHARS = 60000
DOCUMENTS_EXTRA = "pip install 'mercury-composable[documents]'"

# the knowledge graph: one database over Bolt
GRAPH_URI = "tools.graph.uri"
GRAPH_DATABASE = "tools.graph.database"
GRAPH_USERNAME = "tools.graph.username"
GRAPH_PASSWORD = "tools.graph.password"
GRAPH_WRITE = "tools.graph.write"
GRAPH_DELETE = "tools.graph.delete"
GRAPH_MAX_ROWS = "tools.graph.max.rows"
GRAPH_TIMEOUT_MS = "tools.graph.timeout.ms"
GRAPH_INGEST_MAX_NODES = "tools.graph.ingest.max.nodes"
GRAPH_EXTRA = "pip install 'mercury-composable[graph]'"
ROWS_DEFAULT, ROWS_CAP = 200, 2000
DEFAULT_GRAPH_TIMEOUT_MS = 10000
DEFAULT_INGEST_MAX_NODES = 500
# a call may carry this many relationships per allowed node - the tool's own bound
INGEST_RELATIONSHIPS_PER_NODE = 4
# every node graph.ingest writes carries this label beside its own, and one uniqueness constraint on
# its key gives the index that finds a node by key; a caller's label starts with a letter
# (IDENTIFIER), so it can never be this one
INGEST_LABEL = "_Ingested"
INGEST_CONSTRAINT = "mercury_ingested_key"
# labels, types and property names: \w is the ASCII letters, the digits and the underscore only
# under re.ASCII - without the flag it would let in the letters and digits of every script
IDENTIFIER = re.compile(r"[A-Za-z]\w{0,63}", re.ASCII)
PROPERTY_NAME = re.compile(r"[A-Za-z_]\w{0,63}", re.ASCII)
# the clauses a read-only query may not carry, and the ones the delete gate guards
WRITE_CLAUSES = re.compile(r"\b(CREATE|MERGE|SET|DELETE|REMOVE|DROP|LOAD\s+CSV)\b", re.IGNORECASE)
DELETE_CLAUSES = re.compile(r"\b(DELETE|DROP)\b", re.IGNORECASE)
# string literals, quoted identifiers and comments, blanked before a query is scanned for clauses -
# one expression, written as its three parts
_CYPHER_STRINGS = r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\""
_CYPHER_QUOTED_IDENTIFIERS = r"`[^`]*`"
_CYPHER_COMMENTS = r"//[^\n]*|/\*.*?\*/"
CYPHER_LITERALS = re.compile(
    f"{_CYPHER_STRINGS}|{_CYPHER_QUOTED_IDENTIFIERS}|{_CYPHER_COMMENTS}", re.DOTALL
)
KEY_MAX_CHARS = 512
COUNTER_NAMES = (
    "nodes_created",
    "nodes_deleted",
    "relationships_created",
    "relationships_deleted",
    "properties_set",
    "labels_added",
    "labels_removed",
    "indexes_added",
    "constraints_added",
)

# the clock
TIME_ENABLED = "tools.time"

# the routes named in three places - a row, the boot and describe - and what a log line carries
# after its counts when the result was cut at a limit
_FILE_EXTRACT_ROUTE = "file.extract"
_GRAPH_WRITE_ROUTE = "graph.write"
_GRAPH_INGEST_ROUTE = "graph.ingest"
_CUT_MARK = " (cut)"

# the row's keys, in the order the files carry them (the loop's catalog accepts name, description,
# input_schema, route, strict, write and ask)
ROW_KEYS = ("name", "description", "input_schema", "route", "write")


class ToolsError(Exception):
    """A configuration failure: the application must not start."""


# --- the catalog rows - what an author copies onto the graph ---------------------------------
#
# The description is what the model reads; the input schema is the closed subset the loop
# validates against (every row refuses an unknown argument). No row sets `strict`: the graph's
# author adds it when the model in use constrains optional properties by grammar.


def _row(
    name: str,
    route: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
    *,
    write: bool = False,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        "route": route,
    }
    if write:
        row["write"] = True
    return row


FILE_READ_ROW = _row(
    "file_read",
    "file.read",
    "Read a UTF-8 text file from the agent's workspace. path is relative to the workspace root "
    "(for example notes/plan.md); an absolute path or one that leaves the workspace is refused. "
    "Returns the text, the file's size in bytes and whether the text was cut at max_bytes. A binary "
    "file is an error naming its type.",
    {
        "path": {"type": "string", "description": "The file, relative to the workspace root."},
        "max_bytes": {
            "type": "integer",
            "minimum": 1,
            "description": "Read at most this many bytes (default and cap: the workspace's limit).",
        },
    },
    ["path"],
)

FILE_WRITE_ROW = _row(
    "file_write",
    "file.write",
    "Write a UTF-8 text file in the agent's workspace. path is relative to the workspace root; "
    "missing parent folders are created. mode is create (the default; it refuses a file that exists), "
    "overwrite (replace the file) or append (add to its end). Returns the path, the bytes written "
    "and the mode.",
    {
        "path": {"type": "string", "description": "The file, relative to the workspace root."},
        "content": {"type": "string", "description": "The text to write."},
        "mode": {
            "type": "string",
            "enum": list(WRITE_MODES),
            "default": "create",
            "description": "create refuses an existing file; overwrite replaces it; append extends it.",
        },
    },
    ["path", "content"],
    write=True,
)

FILE_LIST_ROW = _row(
    "file_list",
    "file.list",
    "List the files and folders of a workspace directory. path is a folder relative to the "
    "workspace root (default: the root); glob filters by pattern, recursively with ** (for example "
    "**/*.md). Each entry has its path, type (file or directory), size in bytes and modification "
    "time. Hidden entries are not listed. The list is cut at max_entries.",
    {
        "path": {
            "type": "string",
            "default": ".",
            "description": "The folder, relative to the workspace root.",
        },
        "glob": {
            "type": "string",
            "description": "A pattern such as *.md or **/*.py; without it, the folder's "
            "direct entries.",
        },
        "max_entries": {
            "type": "integer",
            "minimum": 1,
            "maximum": LIST_CAP,
            "default": LIST_DEFAULT,
            "description": "At most this many entries.",
        },
    },
    [],
)

FILE_SEARCH_ROW = _row(
    "file_search",
    "file.search",
    "Search the text files of the workspace for a literal (the default) or a regular expression "
    "(regex: true), case-insensitive unless case_sensitive is true. path narrows the search to a "
    "folder, glob to matching files (for example **/*.py); context adds up to 3 lines before and "
    "after each match. Returns the matching lines with their file and line number, how many files "
    "were searched and whether the result was cut at max_results. Binary files are skipped.",
    {
        "pattern": {
            "type": "string",
            "description": "The text to find, or a regular expression with regex: true.",
        },
        "regex": {
            "type": "boolean",
            "default": False,
            "description": "Treat pattern as a regular expression.",
        },
        "path": {
            "type": "string",
            "default": ".",
            "description": "The folder to search, relative to the root.",
        },
        "glob": {
            "type": "string",
            "default": "**/*",
            "description": "The files to search, as a pattern.",
        },
        "case_sensitive": {"type": "boolean", "default": False},
        "context": {
            "type": "integer",
            "minimum": 0,
            "maximum": CONTEXT_CAP,
            "default": 0,
            "description": "Lines of context before and after each match.",
        },
        "max_results": {
            "type": "integer",
            "minimum": 1,
            "maximum": SEARCH_CAP,
            "default": SEARCH_DEFAULT,
            "description": "At most this many matches.",
        },
    },
    ["pattern"],
)

WEB_FETCH_ROW = _row(
    "web_fetch",
    "web.fetch",
    "Fetch one web page or text resource from a site this agent may reach and return its readable "
    "text. HTML is reduced to its text with scripts, styles and navigation dropped; as: markdown "
    "keeps headings, lists and links as Markdown; as: raw returns the body as received when it is "
    "text. A URL outside the allowed sites is an error naming the rule. Returns the final URL, the "
    "HTTP status, the content type, the title, the text, the size in bytes and whether the text was "
    "cut.",
    {
        "url": {"type": "string", "description": "The https URL to fetch."},
        "as": {
            "type": "string",
            "enum": list(FETCH_MODES),
            "default": "text",
            "description": "text: readable text; markdown: text with headings, lists and links; raw: the body.",
        },
    },
    ["url"],
)

WEB_CRAWL_ROW = _row(
    "web_crawl",
    "web.crawl",
    "Read a documentation section or a small site: fetch the start page and follow its links on "
    "the same site, breadth-first, up to max_pages pages and max_depth links deep, honouring "
    "robots.txt. include keeps the crawl under a path prefix (for example /docs/guides/). Returns "
    "each page's URL, title and readable text, how many pages were fetched and whether the result "
    "was cut; when it was cut, ask again from a narrower start page or with include.",
    {
        "url": {"type": "string", "description": "The start page."},
        "max_pages": {
            "type": "integer",
            "minimum": 1,
            "maximum": CRAWL_PAGES_CAP,
            "default": CRAWL_PAGES_DEFAULT,
            "description": "At most this many pages.",
        },
        "max_depth": {
            "type": "integer",
            "minimum": 0,
            "maximum": CRAWL_DEPTH_CAP,
            "default": CRAWL_DEPTH_DEFAULT,
            "description": "How many links deep to follow from the start page.",
        },
        "include": {
            "type": "string",
            "description": "A path prefix the followed links must start with.",
        },
    },
    ["url"],
)

FILE_EXTRACT_ROW = _row(
    "file_extract",
    _FILE_EXTRACT_ROUTE,
    "Extract the text of a PDF or Word document in the agent's workspace (an HTML or plain text file works too), "
    "with a marker before each page (--- page N ---). path is relative to the workspace root; pages selects a "
    "range such as 1-3,7 (default: all pages); the text is cut at max_chars. Returns the path, the document type, "
    "the number of pages the document has and the text. Use file_read for a plain text file.",
    {
        "path": {"type": "string", "description": "The document, relative to the workspace root."},
        "pages": {
            "type": "string",
            "description": "The pages to extract, 1-based, such as 1-3,7; default: all.",
        },
        "max_chars": {
            "type": "integer",
            "minimum": 100,
            "description": "Return at most this many characters (default and cap: the workspace's limit).",
        },
    },
    ["path"],
)

GRAPH_SCHEMA_ROW = _row(
    "graph_schema",
    "graph.schema",
    "The schema of the agent's knowledge graph: every node label with its count and its property names and types, "
    "and every relationship type with its count and the labels it connects. Read it before writing a query or an "
    "ingest, so labels, types and property names match what the graph holds.",
    {},
    [],
)

GRAPH_QUERY_ROW = _row(
    "graph_query",
    "graph.query",
    "Run a read-only openCypher query against the agent's knowledge graph and return its rows. Pass values as "
    "parameters ($name in the query, the value under that name in parameters) instead of writing them into the "
    "query. A node comes back as {id, labels, properties}, a relationship as {id, type, start, end, properties}, a "
    "path as a list of them. Rows are capped: narrow the query with WHERE and LIMIT when the result was cut. A query "
    "that writes (CREATE, MERGE, SET, DELETE, REMOVE, DROP, LOAD CSV) is refused - use graph_write or graph_ingest. "
    "To find a node by its key, match it through the label every ingested node carries, which holds the index: "
    "MATCH (n:_Ingested {key: $key}).",
    {
        "query": {
            "type": "string",
            "description": "The openCypher query, read-only, with $parameters.",
        },
        "parameters": {"type": "object", "description": "The values the query's $parameters take."},
    },
    ["query"],
)

GRAPH_WRITE_ROW = _row(
    "graph_write",
    _GRAPH_WRITE_ROUTE,
    "Run an openCypher statement that changes the agent's knowledge graph - an index or a constraint, a corrected "
    "property, a relationship between existing nodes - and return the counters of what changed. Pass every value as "
    "a parameter. DELETE and DROP are refused unless the deployment allows deletion. To load extracted entities "
    "and relations, prefer graph_ingest, which merges them idempotently.",
    {
        "query": {"type": "string", "description": "The openCypher statement, with $parameters."},
        "parameters": {
            "type": "object",
            "description": "The values the statement's $parameters take.",
        },
    },
    ["query"],
    write=True,
)

GRAPH_INGEST_ROW = _row(
    "graph_ingest",
    _GRAPH_INGEST_ROUTE,
    "Load what you extracted from a document into the agent's knowledge graph, idempotently. Each node is merged "
    "on its key - unique across the graph, the label in lower case as its prefix (clause:12, party:supplier-a) - "
    "with its label and properties; each relationship is merged between two keys that exist (in this call or "
    "already in the graph) with its type and properties. Labels and types are identifiers (letters, digits and "
    "underscore, starting with a letter); property values are scalars or lists of scalars. Give source (the "
    "document's path or URL) so an answer can cite it. Running the same ingest twice changes nothing. A key names "
    "one node: the same key under another label is refused.",
    {
        "nodes": {
            "type": "array",
            "description": "The entities: a key, a label and properties each.",
            "items": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Unique across the graph, prefixed with the label.",
                    },
                    "label": {"type": "string", "description": "The node's label, an identifier."},
                    "properties": {
                        "type": "object",
                        "description": "Scalar or list-of-scalar values by name.",
                    },
                },
                "required": ["key", "label"],
                "additionalProperties": False,
            },
        },
        "relationships": {
            "type": "array",
            "description": "The relations: from a key to a key, with a type and properties.",
            "items": {
                "type": "object",
                "properties": {
                    "from": {"type": "string", "description": "The key of the start node."},
                    "to": {"type": "string", "description": "The key of the end node."},
                    "type": {
                        "type": "string",
                        "description": "The relationship type, an identifier.",
                    },
                    "properties": {
                        "type": "object",
                        "description": "Scalar or list-of-scalar values by name.",
                    },
                },
                "required": ["from", "to", "type"],
                "additionalProperties": False,
            },
        },
        "source": {
            "type": "string",
            "description": "The document the facts come from - its path or URL.",
        },
    },
    [],
    write=True,
)

TIME_NOW_ROW = _row(
    "time_now",
    "time.now",
    "The current date and time. timezone is an IANA name (for example Europe/Berlin; default UTC). "
    "Returns the UTC time, the local time in that zone, its offset, the weekday and the epoch in "
    "milliseconds. Use it before reasoning about today, deadlines or periods.",
    {
        "timezone": {"type": "string", "default": "UTC", "description": "An IANA time zone name."},
    },
    [],
)

ROWS: tuple[dict[str, Any], ...] = (
    FILE_READ_ROW,
    FILE_WRITE_ROW,
    FILE_LIST_ROW,
    FILE_SEARCH_ROW,
    FILE_EXTRACT_ROW,
    WEB_FETCH_ROW,
    WEB_CRAWL_ROW,
    GRAPH_SCHEMA_ROW,
    GRAPH_QUERY_ROW,
    GRAPH_WRITE_ROW,
    GRAPH_INGEST_ROW,
    TIME_NOW_ROW,
)
ROW_BY_ROUTE: dict[str, dict[str, Any]] = {row["route"]: row for row in ROWS}
CATALOG_DIR = Path(__file__).resolve().parent / "catalog"


def row_json(row: dict[str, Any]) -> str:
    """A row as its catalog file carries it: two-space indent, Unicode kept, one trailing newline."""
    return json.dumps(row, indent=2, ensure_ascii=False) + "\n"


# --- configuration helpers ---------------------------------------------------------------------


def _whole(digits: str) -> int | None:
    """The whole number a run of ASCII digits spells, or None above MAX_WHOLE - told by the
    count of its digits first, so a run of any length is judged without being converted."""
    significant = digits.lstrip("0")
    if len(significant) > len(str(MAX_WHOLE)):
        return None
    number = int(significant or "0")
    return number if number <= MAX_WHOLE else None


def _whole_number(value: Any) -> int | None:
    """The whole number a value is: a number with a whole value - an integer, or a float, which
    the Node.js twin cannot tell from one - or a text of ASCII digits with white space around
    them at most. None for anything else: a boolean, a fraction, a sign, an exponent, a digit of
    another script, a number beyond MAX_WHOLE."""
    if isinstance(value, str):
        text = value.strip(_BLANKS)
        return _whole(text) if _DIGITS.fullmatch(text) else None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or abs(value) > MAX_WHOLE:
        return None
    return value


def _setting(key: str, default: Any = None) -> Any:
    value = app_config().get(key, default)
    if value is None or (isinstance(value, str) and not value.strip(_BLANKS)):
        return default
    return value


def _int_setting(
    key: str, default: int, *, floor: int = 1, cap: int | None = None, most: int = MAX_WHOLE
) -> int:
    """A setting that is a whole number, inside its bounds: under the floor or over the most it
    stops the boot by name, over the tool's cap it is lowered to the cap with a warning."""
    value = _whole_number(_setting(key, default))
    if value is None:
        raise ToolsError(f"{key} must be an integer")
    if value < floor:
        raise ToolsError(f"{key} must be at least {floor}")
    if value > most:
        raise ToolsError(f"{key} must be at most {most}")
    if cap is not None and value > cap:
        log.warning(
            "%s=%d is over the tool's cap %d - a deployment lowers a limit, never raises it; using %d",
            key,
            value,
            cap,
            cap,
        )
        return cap
    return value


def _bool_setting(key: str, default: bool) -> bool:
    """A setting that is a switch: true or false, the boolean or the text in any letter case.
    Any other value stops the boot by name - it is never read as on or as off."""
    raw = _setting(key, default)
    if isinstance(raw, bool):
        return raw
    text = raw.strip(_BLANKS).lower() if isinstance(raw, str) else ""
    if text not in ("true", "false"):
        raise ToolsError(f"{key} must be true or false")
    return text == "true"


def _list_setting(key: str) -> tuple[str, ...]:
    raw = _setting(key)
    if raw is None:
        return ()
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    return tuple(str(item).strip(_BLANKS) for item in items if str(item).strip(_BLANKS))


# --- argument helpers - a tool's body is a map of the row's properties ------------------------


def _arguments(body: Body, row: dict[str, Any]) -> dict[str, Any]:
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise AppException(400, f"The arguments of {row['name']} must be a map")
    known = row["input_schema"]["properties"]
    unknown = sorted(str(key) for key in body if key not in known)
    if unknown:
        raise AppException(
            400,
            f"{row['name']} does not take {', '.join(unknown)} - "
            f"its arguments are {', '.join(known)}",
        )
    return body


def _string(args: dict[str, Any], name: str, *, default: str | None = None) -> str:
    value = args.get(name)
    if value is None:
        if default is None:
            raise AppException(400, f"{name} is required")
        return default
    if not isinstance(value, str):
        raise AppException(400, f"{name} must be a string")
    return value


def _integer(args: dict[str, Any], name: str, *, default: int, floor: int, cap: int) -> int:
    value = args.get(name)
    if value is None:
        return min(default, cap)
    # the row says integer: a number with a whole value, never a text of digits
    number = None if isinstance(value, str) else _whole_number(value)
    if number is None:
        raise AppException(400, f"{name} must be an integer")
    if number < floor:
        raise AppException(400, f"{name} must be at least {floor}")
    return min(number, cap)


def _flag(args: dict[str, Any], name: str, *, default: bool) -> bool:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise AppException(400, f"{name} must be true or false")
    return value


def _choice(args: dict[str, Any], name: str, choices: tuple[str, ...], *, default: str) -> str:
    value = _string(args, name, default=default)
    if value not in choices:
        raise AppException(400, f"{name} must be one of {', '.join(choices)}")
    return value


# --- files, inside one workspace ----------------------------------------------------------------


@dataclass(frozen=True)
class FileSandbox:
    """The workspace: one directory tree and the limits of the tools inside it."""

    root: Path
    max_bytes: int = DEFAULT_FILE_MAX_BYTES
    hidden: bool = False
    write_extensions: tuple[str, ...] = ()
    line_max_chars: int = DEFAULT_LINE_MAX_CHARS
    extract_max_chars: int = DEFAULT_EXTRACT_MAX_CHARS
    search_timeout_ms: int = DEFAULT_SEARCH_TIMEOUT_MS


def load_file_sandbox() -> FileSandbox | None:
    """The file tools' sandbox from the configuration - ``None`` when ``tools.file.root`` is not
    set, so the file tools do not register; a root that is not a directory stops the boot."""
    root_setting = _setting(FILE_ROOT)
    if root_setting is None:
        return None
    root = Path(str(root_setting)).expanduser()
    if not root.is_dir():
        raise ToolsError(f"{FILE_ROOT} is not a directory - {root}")
    extensions = tuple(
        ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        for ext in _list_setting(FILE_WRITE_EXTENSIONS)
    )
    return FileSandbox(
        root=root.resolve(),
        max_bytes=_int_setting(FILE_MAX_BYTES, DEFAULT_FILE_MAX_BYTES),
        hidden=_bool_setting(FILE_HIDDEN, False),
        write_extensions=extensions,
        line_max_chars=_int_setting(FILE_LINE_MAX_CHARS, DEFAULT_LINE_MAX_CHARS, floor=20),
        extract_max_chars=_int_setting(
            FILE_EXTRACT_MAX_CHARS, DEFAULT_EXTRACT_MAX_CHARS, floor=100
        ),
        search_timeout_ms=_int_setting(
            FILE_SEARCH_TIMEOUT_MS,
            DEFAULT_SEARCH_TIMEOUT_MS,
            floor=MIN_WEB_TIMEOUT_MS,
            most=MAX_TIMER_MS,
        ),
    )


_DRIVE = re.compile(r"^[A-Za-z]:")
_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"%PDF", "a PDF document"),
    (b"\x89PNG", "a PNG image"),
    (b"\xff\xd8\xff", "a JPEG image"),
    (b"GIF8", "a GIF image"),
    (b"PK\x03\x04", "a ZIP archive or an Office document"),
    (b"\x1f\x8b", "a gzip archive"),
    (b"\x7fELF", "an executable"),
)


def _is_absolute(text: str) -> bool:
    return (
        PurePosixPath(text).is_absolute()
        or PureWindowsPath(text).is_absolute()
        or text.startswith(("/", "\\"))
        or bool(_DRIVE.match(text))
    )


def _is_hidden(relative: str) -> bool:
    return any(part.startswith(".") and part not in (".", "..") for part in relative.split("/"))


def binary_kind(head: bytes) -> str | None:
    """What a file that is not text looks like, from its first bytes: a known format by its magic
    number, else ``binary`` when it carries a NUL byte; ``None`` for text."""
    for magic, kind in _MAGIC:
        if head.startswith(magic):
            return kind
    return "binary" if b"\x00" in head else None


def _without_mark(text: str) -> str:
    """A text without the byte-order mark at its start: the mark says how a file is encoded and
    is no part of what it says."""
    return text.removeprefix("\ufeff")


def decode_utf8(data: bytes, *, truncated: bool) -> str | None:
    """The bytes as UTF-8, without a byte-order mark at their start, or ``None`` when they are
    not UTF-8; a cut that split a multi-byte character is forgiven at the tail."""
    try:
        return _without_mark(data.decode("utf-8"))
    except UnicodeDecodeError:
        if not truncated:
            return None
    for trim in range(1, 4):
        try:
            return _without_mark(data[:-trim].decode("utf-8"))
        except UnicodeDecodeError:
            continue
    return None


def _modified(info: os.stat_result) -> str:
    moment = datetime.fromtimestamp(info.st_mtime, tz=UTC)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def _entry(shown: str, info: os.stat_result) -> dict[str, Any]:
    """One entry of a listing: its path, what it is, its size when it is a file and when it was
    last modified."""
    if stat.S_ISDIR(info.st_mode):
        kind = "directory"
    elif stat.S_ISREG(info.st_mode):
        kind = "file"
    else:
        kind = "other"
    return {
        "path": shown,
        "type": kind,
        "bytes": info.st_size if kind == "file" else 0,
        "modified": _modified(info),
    }


# One item of the pattern a name is matched against: ``*`` any run of characters, ``?`` any one
# character, any other character itself, or a class - whether it is negated, and its members as
# ranges.
_Item = str | tuple[bool, list[tuple[str, str]]]


def _match_run(
    pattern: Sequence[Any], subject: Sequence[Any], star: str, holds: Callable[[Any, Any], bool]
) -> bool:
    """Whether a pattern holds a subject from end to end: an item of the pattern holds one item
    of the subject, and the star any run of them. A mismatch goes back to the last star only,
    which then takes one item more, so the time is bounded by the two lengths multiplied -
    however many stars the pattern has."""
    at = taken = 0
    star_at = star_taken = -1
    while taken < len(subject):
        if at < len(pattern) and pattern[at] == star:
            star_at, star_taken = at + 1, taken
            at += 1
        elif at < len(pattern) and holds(pattern[at], subject[taken]):
            at += 1
            taken += 1
        elif star_at >= 0:
            star_taken += 1
            at, taken = star_at, star_taken
        else:
            return False
    while at < len(pattern) and pattern[at] == star:
        at += 1
    return at == len(pattern)


def _holds_char(item: _Item, char: str) -> bool:
    """Whether one item of a name's pattern holds a character: ``?`` any, a class by its
    ranges, a character itself."""
    if isinstance(item, str):
        return item in ("?", char)
    negated, members = item
    return any(low <= char <= high for low, high in members) != negated


def _match_name(items: Sequence[_Item], name: str) -> bool:
    """Whether the items of one segment hold one name - a file's, a folder's or a host's."""
    return _match_run(items, name, "*", _holds_char)


@dataclass(frozen=True)
class Glob:
    """A compiled glob: its segments - ``**`` for any run of folders, else the items a name is
    matched against; how many of them stand before the first ``**``; how deep the walk goes
    (``None`` for a recursive pattern); and whether the pattern names folders only."""

    segments: tuple[str | list[_Item], ...]
    lead: int
    depth: int | None
    folders_only: bool

    def test(self, relative: str) -> bool:
        return _match_run(self.segments, relative.split("/"), "**", _match_name)

    def enters(self, name: str, level: int) -> bool:
        """Whether the walk goes into a folder it found at a level, counted from 1: only where
        the pattern can still match something beneath it. Above the first ``**`` the folder's
        name must match the segment at its level, and a segment must be left for what it
        holds; beneath the first ``**`` every folder is entered."""
        if level > self.lead:
            return self.depth is None
        return level != self.depth and _match_name(self.segments[level - 1], name)


def _class_members(body: str) -> list[tuple[str, str]]:
    """The members of a glob's class as ranges, a single character as a range of one; a range
    written backwards holds nothing."""
    members: list[tuple[str, str]] = []
    index = 0
    while index < len(body):
        ranged = body.startswith("-", index + 1) and index + 2 < len(body)
        low, high = body[index], body[index + 2 if ranged else index]
        index += 3 if ranged else 1
        if low <= high:
            members.append((low, high))
    return members


def _glob_class(segment: str, at: int) -> tuple[_Item, int]:
    """The ``[...]`` of a glob that starts at an index of a segment, as an item, with the index
    of its ``]``; a ``[`` that never closes is itself, and ends where it stands. A ``!`` first
    negates the class and a ``]`` first is a member of it."""
    negated = segment.startswith("!", at + 1)
    start = at + 2 if negated else at + 1
    close = segment.find("]", start + 1)
    if close < 0:
        return "[", at
    return (negated, _class_members(segment[start:close])), close


def _glob_segment(segment: str) -> list[_Item]:
    """One segment of a glob - or a host pattern - as the items a name is matched against:
    ``*`` any run of characters, ``?`` one character, ``[...]`` a class, anything else itself."""
    items: list[_Item] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "[":
            item, index = _glob_class(segment, index)
            items.append(item)
        elif char != "*" or items[-1:] != ["*"]:
            # a run of stars is one
            items.append(char)
        index += 1
    return items


def _glob_segments(parts: list[str]) -> list[str | list[_Item]]:
    """The segments of a glob, compiled: ``**`` stays as it is, a run of them as one, and any
    other segment becomes its items."""
    segments: list[str | list[_Item]] = []
    for part in parts:
        if part != "**":
            segments.append(_glob_segment(part))
        elif segments[-1:] != ["**"]:
            segments.append(part)
    return segments


def compile_glob(pattern: str) -> Glob:
    """A glob pattern - ``*`` within a name, ``?`` one character, ``[...]`` a class, ``**`` any
    number of folders and, at the end of the pattern, everything beneath; a slash at the end for
    folders only - compiled to a matcher over slash-separated relative paths, with the depth the
    walk needs. The grammar is this function's, the same in the Node.js twin, so the entries
    never depend on a runtime's own glob, and the match is made item by item, never by an
    expression that could try a pattern of many stars in every way."""
    if pattern.startswith(("/", "\\")) or _DRIVE.match(pattern) or not pattern.strip():
        raise AppException(400, "glob is not a valid pattern (a pattern is relative to path)")
    parts = [part for part in pattern.split("/") if part and part != "."]
    if ".." in parts:
        raise AppException(400, "glob is not a valid pattern (no .. in a pattern)")
    if not parts:
        raise AppException(400, "glob is not a valid pattern (it names no entry)")
    segments = _glob_segments(parts)
    recursive = "**" in segments
    return Glob(
        tuple(segments),
        segments.index("**") if recursive else len(segments),
        None if recursive else len(segments),
        pattern.endswith("/"),
    )


def _is_folder(entry: os.DirEntry[str]) -> bool:
    """Whether a directory entry is a folder itself - a link to one is not, and neither is an
    entry that cannot be asked."""
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _scan_entry(
    entry: os.DirEntry[str],
    here: tuple[str, str, int],
    glob: Glob,
    found: list[Path],
    queue: deque[tuple[str, str, int]],
) -> None:
    """One entry of a walk, in the directory the walk is at: it joins ``found`` when the glob
    matches it, and the queue when it is a directory the glob reaches into."""
    _directory, relative_dir, level = here
    relative = f"{relative_dir}/{entry.name}" if relative_dir else entry.name
    if glob.test(relative):
        found.append(Path(entry.path))
    if _is_folder(entry) and glob.enters(entry.name, level):
        queue.append((entry.path, relative, level + 1))


def _entries_of(directory: str) -> Generator[os.DirEntry[str], None, None]:
    """The entries of a directory of a walk, one at a time; none for one that cannot be read."""
    try:
        with os.scandir(directory) as listing:
            yield from listing
    except OSError:
        return


def _glob_walk(base: Path, glob: Glob) -> tuple[list[Path], bool]:
    """Every entry under a directory that matches a compiled glob, and whether the walk was
    cut: it looks at SCAN_LIMIT entries at most, whether they match or not. A symbolic link is
    an entry, never descended into."""
    found: list[Path] = []
    looked = 0
    queue: deque[tuple[str, str, int]] = deque([(str(base), "", 1)])
    while queue:
        here = queue.popleft()
        with contextlib.closing(_entries_of(here[0])) as listing:
            for entry in listing:
                if looked >= SCAN_LIMIT:
                    return found, True
                looked += 1
                _scan_entry(entry, here, glob, found, queue)
    return found, False


def _listing(base: Path) -> tuple[list[Path], bool]:
    """The direct entries of a directory, SCAN_LIMIT of them at most, and whether one was left."""
    found: list[Path] = []
    with os.scandir(base) as listing:
        for entry in listing:
            if len(found) >= SCAN_LIMIT:
                return found, True
            found.append(Path(entry.path))
    return found, False


# What the child interpreter of a search by regular expression runs. It compiles the expression
# it is sent and says whether it could; then it answers each block of lines - how many matches
# are wanted at most and the lines, joined by line feeds - with the numbers of the lines that
# match. Should its host be gone, it ends itself a second after the bound, whatever it is doing.
_SEARCH_CHILD = r"""
import faulthandler, json, os, re, sys
receive, send = sys.stdin.buffer, sys.stdout.buffer
head = json.loads(receive.readline())
unseen = open(os.devnull, "w")
faulthandler.dump_traceback_later(head["bound"], exit=True, file=unseen)
try:
    matcher = re.compile(head["pattern"], head["flags"])
except (re.error, OverflowError, RecursionError) as failure:
    send.write(b"!" + json.dumps(str(failure)).encode() + b"\n")
    sys.exit()
send.write(b"\n")
send.flush()
for size in iter(receive.readline, b""):
    most, length = map(int, size.split())
    hits = []
    for number, line in enumerate(receive.read(length).decode().split("\n")):
        if matcher.search(line):
            hits.append(str(number))
            if len(hits) >= most:
                break
    send.write(" ".join(hits).encode() + b"\n")
    send.flush()
"""


class _LiteralSearch:
    """A search for a literal, made in the host: a line holds the literal when the literal is a
    part of it - of its lower-case form, for a search that ignores case. That takes a time
    bounded by the line's length, so a literal needs no child."""

    def __init__(self, pattern: str, *, case_sensitive: bool):
        self._needle = pattern if case_sensitive else pattern.lower()
        self._case_sensitive = case_sensitive

    def hits(self, lines: list[str], most: int) -> list[int]:
        """The numbers of the lines the literal is in, counted from 0, so many at most."""
        found: list[int] = []
        for number, line in enumerate(lines):
            if self._needle in (line if self._case_sensitive else line.lower()):
                found.append(number)
                if len(found) >= most:
                    break
        return found

    def close(self) -> None:
        """Nothing to end: the search ran in the host."""


class _ExpressionSearch:
    """A search by regular expression, made in a child interpreter: the host never compiles or
    runs the model's expression, so it stays responsive whatever the expression does. The child
    is ended at the bound, counted from the start of the search, and at the end of the search
    at the latest - nothing is left running after it."""

    def __init__(self, pattern: str, *, case_sensitive: bool, timeout_ms: int):
        self._timeout_ms = timeout_ms
        self._bound_passed = threading.Event()
        # the interpreter this process runs in, isolated from the environment and the site
        self._child = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _SEARCH_CHILD],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self._timer = threading.Timer(timeout_ms / 1000, self._end_at_the_bound)
        self._timer.daemon = True
        self._timer.start()
        head = {
            "pattern": pattern,
            "flags": 0 if case_sensitive else int(re.IGNORECASE),
            "bound": timeout_ms / 1000 + 1,
        }
        try:
            verdict = self._ask(json.dumps(head).encode() + b"\n")
        except BaseException:
            self.close()
            raise
        if verdict:
            self.close()
            reason = json.loads(verdict[1:])
            raise AppException(400, f"pattern is not a valid regular expression ({reason})")

    def _end_at_the_bound(self) -> None:
        self._bound_passed.set()
        self._child.kill()

    def _ask(self, request: bytes) -> bytes:
        """One request to the child and the line it answers with, without its line feed. A child
        that was ended at the bound answers nothing, which is the bound's refusal."""
        send, receive = self._child.stdin, self._child.stdout
        assert send is not None
        assert receive is not None
        try:
            send.write(request)
            send.flush()
            answer = receive.readline()
        except OSError:  # the pipe of a child that is gone
            answer = b""
        if answer.endswith(b"\n"):
            return answer[:-1]
        if self._bound_passed.is_set():
            raise AppException(
                408,
                f"the search did not finish within {self._timeout_ms} ms "
                f"({FILE_SEARCH_TIMEOUT_MS}) - a simpler regular expression, or a narrower "
                f"path or glob, finishes sooner",
            )
        raise AppException(500, "the search by regular expression ended before it answered")

    def hits(self, lines: list[str], most: int) -> list[int]:
        if not lines:
            return []
        block = "\n".join(lines).encode()
        answer = self._ask(f"{most} {len(block)}\n".encode() + block)
        return [int(number) for number in answer.split()]

    def close(self) -> None:
        """End the child at once, whether it has finished or not, and wait until it is gone."""
        self._timer.cancel()
        self._child.kill()
        for pipe in (self._child.stdin, self._child.stdout):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        self._child.wait()


def _line_search(
    pattern: str, *, regex: bool, case_sensitive: bool, timeout_ms: int
) -> _LiteralSearch | _ExpressionSearch:
    """What finds the lines a pattern is in: a literal in the host, a regular expression in a
    child that can be ended."""
    if regex:
        return _ExpressionSearch(pattern, case_sensitive=case_sensitive, timeout_ms=timeout_ms)
    return _LiteralSearch(pattern, case_sensitive=case_sensitive)


def _text_bytes(resolved: Path) -> bytes | None:
    """A file's bytes when it can be read and its first bytes are text; ``None`` for a file a
    search skips."""
    try:
        data = resolved.read_bytes()
    except OSError:
        return None
    if binary_kind(data[:8192]) is not None:
        return None
    return data


# the end of a line of text: a line feed, with the carriage return before it
_LINE_END = re.compile(r"\r?\n")


def _lines_of(data: bytes) -> list[str]:
    """The lines of a text file, without a byte-order mark at its start; the newline that ends
    the file starts no line."""
    lines = _LINE_END.split(_without_mark(data.decode("utf-8", errors="replace")))
    if lines[-1] == "":
        lines.pop()
    return lines


def _match_lines(
    lines: list[str],
    hits: list[int],
    shown: str,
    matches: list[dict[str, Any]],
    *,
    context: int,
    width: int,
    limit: int,
) -> bool:
    """The lines of one file that match - the ones the hits number, from 0 - added to the
    matches with the lines around them, each cut to the width; True when a match was left out
    because the result is full."""
    for index in hits:
        if len(matches) >= limit:
            return True
        matches.append(
            {
                "path": shown,
                "line": index + 1,
                "text": lines[index][:width],
                "before": [text[:width] for text in lines[max(0, index - context) : index]],
                "after": [text[:width] for text in lines[index + 1 : index + 1 + context]],
            }
        )
    return False


class FileTools:
    """The four file tools over one workspace. The handlers are synchronous - the host runs them
    in its thread pool - and every path goes through ``resolve`` first."""

    def __init__(self, sandbox: FileSandbox):
        self.sandbox = sandbox

    @property
    def root(self) -> Path:
        return self.sandbox.root

    def resolve(self, text: str, *, what: str = "path") -> tuple[Path, str]:
        """A path argument to the file it names inside the workspace, with symbolic links followed,
        and its workspace-relative form; outside the root, hidden when hidden entries are off, or
        absolute, it is refused by rule."""
        value = text.strip() or "."
        if _is_absolute(value):
            raise AppException(400, f"{what} must be relative to the workspace, not absolute")
        try:
            resolved = (self.root / value).resolve()
        except (OSError, RuntimeError) as exc:
            raise AppException(400, f"{what} cannot be resolved ({type(exc).__name__})") from exc
        if resolved != self.root and self.root not in resolved.parents:
            raise AppException(400, f"{what} is outside the workspace")
        relative = "." if resolved == self.root else resolved.relative_to(self.root).as_posix()
        if not self.sandbox.hidden and _is_hidden(relative):
            raise AppException(
                400,
                f"{what} names a hidden entry, which the workspace does not expose ({FILE_HIDDEN})",
            )
        return resolved, relative

    def _inside(self, entry: Path) -> Path | None:
        """The resolved target of a directory entry when it is there and stays inside the
        workspace, else None."""
        try:
            resolved = entry.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if resolved != self.root and self.root not in resolved.parents:
            return None
        return resolved

    def _exposed_entry(
        self, entry: Path, *, files_only: bool, folders_only: bool
    ) -> tuple[str, Path, os.stat_result] | None:
        """A walked entry as the workspace shows it - its relative path, its real path and what
        it is - or None for one that is hidden, escapes the workspace, is gone, or is not of the
        kind that counts."""
        try:
            relative = entry.relative_to(self.root).as_posix()
        except ValueError:
            return None
        if not self.sandbox.hidden and _is_hidden(relative):
            return None
        resolved = self._inside(entry)
        if resolved is None:
            return None
        try:
            info = resolved.stat()
        except OSError:
            return None
        if files_only and not stat.S_ISREG(info.st_mode):
            return None
        if folders_only and not stat.S_ISDIR(info.st_mode):
            return None
        return relative, resolved, info

    def _walk(
        self, base: Path, pattern: str | None, *, files_only: bool
    ) -> tuple[list[tuple[str, Path, os.stat_result]], bool]:
        """The entries under a directory, sorted by their workspace-relative path, each with its
        real path and what it is; hidden entries, entries that escape the workspace and entries
        that are gone are left out. The second value says the walk was cut at the scan bound:
        it had looked at SCAN_LIMIT entries and there were more."""
        folders_only = False
        if pattern:
            glob = compile_glob(pattern)
            folders_only = glob.folders_only
            candidates, bounded = _glob_walk(base, glob)
        else:
            candidates, bounded = _listing(base)
        found: list[tuple[str, Path, os.stat_result]] = []
        for entry in candidates:
            exposed = self._exposed_entry(entry, files_only=files_only, folders_only=folders_only)
            if exposed is not None:
                found.append(exposed)
        found.sort(key=lambda item: item[0])
        return found, bounded

    def _directory(self, path: str) -> Path:
        """A path argument to the directory it names inside the workspace: a 404 when nothing is
        there, a 400 when what is there is not a directory."""
        base, relative = self.resolve(path)
        if not base.is_dir():
            raise AppException(
                404 if not base.exists() else 400,
                f"{relative} is not a directory"
                if base.exists()
                else f"directory not found: {relative}",
            )
        return base

    def _file_above(self, target: Path) -> str | None:
        """The workspace-relative path of the file a path runs through where a folder must be,
        or None when every folder above the path is one or is yet to be made."""
        for parent in target.parents:
            if parent.is_dir():
                return None
            if parent.exists():
                return parent.relative_to(self.root).as_posix()
        return None

    def read(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, FILE_READ_ROW)
        path = _string(args, "path")
        max_bytes = _integer(
            args, "max_bytes", default=self.sandbox.max_bytes, floor=1, cap=self.sandbox.max_bytes
        )
        target, relative = self.resolve(path)
        if target.is_dir():
            raise AppException(400, f"{relative} is a directory - file_list lists it")
        if not target.is_file():
            raise AppException(404, f"file not found: {relative}")
        size = target.stat().st_size
        with target.open("rb") as handle:
            data = handle.read(max_bytes + 1)
        truncated = len(data) > max_bytes
        data = data[:max_bytes]
        kind = binary_kind(data[:8192])
        if kind is not None:
            raise AppException(400, f"{relative} is not a text file ({kind})")
        text = decode_utf8(data, truncated=truncated)
        if text is None:
            raise AppException(400, f"{relative} is not UTF-8 text")
        log.info("file.read 200 %d bytes%s", len(data), _CUT_MARK if truncated else "")
        return {"path": relative, "bytes": size, "text": text, "truncated": truncated}

    def write(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, FILE_WRITE_ROW)
        path = _string(args, "path")
        content = _string(args, "content")
        mode = _choice(args, "mode", WRITE_MODES, default="create")
        target, relative = self.resolve(path)
        if relative == "." or target.is_dir():
            raise AppException(400, f"{relative} is a directory - name a file")
        allowed = self.sandbox.write_extensions
        if allowed and target.suffix.lower() not in allowed:
            raise AppException(
                400, f"{relative} does not end in {', '.join(allowed)} ({FILE_WRITE_EXTENSIONS})"
            )
        data = content.encode("utf-8")
        if len(data) > self.sandbox.max_bytes:
            raise AppException(
                400,
                f"content is {len(data)} bytes, over the workspace's limit of "
                f"{self.sandbox.max_bytes} ({FILE_MAX_BYTES})",
            )
        if mode == "create" and target.exists():
            raise AppException(
                409, f"{relative} exists - mode overwrite replaces it, append extends it"
            )
        above = self._file_above(target)
        if above is not None:
            raise AppException(400, f"{above} is not a directory")
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = {"create": "xb", "overwrite": "wb", "append": "ab"}[mode]
        try:
            with target.open(flags) as handle:
                handle.write(data)
        except FileExistsError as exc:
            raise AppException(
                409, f"{relative} exists - mode overwrite replaces it, append extends it"
            ) from exc
        log.info("file.write 200 %d bytes (%s)", len(data), mode)
        return {"path": relative, "bytes": len(data), "mode": mode}

    def list(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, FILE_LIST_ROW)
        path = _string(args, "path", default=".")
        pattern = args.get("glob")
        if pattern is not None and not isinstance(pattern, str):
            raise AppException(400, "glob must be a string")
        max_entries = _integer(args, "max_entries", default=LIST_DEFAULT, floor=1, cap=LIST_CAP)
        base = self._directory(path)
        found, bounded = self._walk(base, pattern or None, files_only=False)
        entries: list[dict[str, Any]] = []
        for shown, _resolved, info in found[:max_entries]:
            entries.append(_entry(shown, info))
        truncated = bounded or len(found) > max_entries
        log.info("file.list 200 %d entries%s", len(entries), _CUT_MARK if truncated else "")
        return {"entries": entries, "truncated": truncated}

    def search(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, FILE_SEARCH_ROW)
        pattern = _string(args, "pattern")
        regex = _flag(args, "regex", default=False)
        path = _string(args, "path", default=".")
        file_glob = _string(args, "glob", default="**/*")
        case_sensitive = _flag(args, "case_sensitive", default=False)
        context = _integer(args, "context", default=0, floor=0, cap=CONTEXT_CAP)
        max_results = _integer(args, "max_results", default=SEARCH_DEFAULT, floor=1, cap=SEARCH_CAP)
        if not pattern:
            raise AppException(400, "pattern must not be empty")
        search = _line_search(
            pattern,
            regex=regex,
            case_sensitive=case_sensitive,
            timeout_ms=self.sandbox.search_timeout_ms,
        )
        with contextlib.closing(search):
            base = self._directory(path)
            found, bounded = self._walk(base, file_glob, files_only=True)
            width = self.sandbox.line_max_chars
            matches: list[dict[str, Any]] = []
            searched = 0
            truncated = bounded
            for shown, resolved, _info in found:
                if truncated and len(matches) >= max_results:
                    break
                data = _text_bytes(resolved)
                if data is None:
                    continue
                searched += 1
                lines = _lines_of(data)
                # one match more than the result has room for says that the result was cut
                hits = search.hits(lines, max_results - len(matches) + 1)
                if _match_lines(
                    lines, hits, shown, matches, context=context, width=width, limit=max_results
                ):
                    truncated = True
                if truncated and len(matches) >= max_results:
                    break
        log.info(
            "file.search 200 %d matches in %d files%s",
            len(matches),
            searched,
            _CUT_MARK if truncated else "",
        )
        return {"matches": matches, "files_searched": searched, "truncated": truncated}

    # -- file.extract: documents to text, behind the documents extra

    def extract(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, FILE_EXTRACT_ROW)
        path = _string(args, "path")
        pages_spec = args.get("pages")
        if pages_spec is not None and not isinstance(pages_spec, str):
            raise AppException(400, "pages must be a string such as 1-3,7")
        limit = _integer(
            args,
            "max_chars",
            default=self.sandbox.extract_max_chars,
            floor=100,
            cap=self.sandbox.extract_max_chars,
        )
        target, relative = self.resolve(path)
        if target.is_dir():
            raise AppException(400, f"{relative} is a directory - name a document")
        if not target.is_file():
            raise AppException(404, f"file not found: {relative}")
        data = target.read_bytes()
        kind = document_kind(data, target.suffix)
        if kind is None:
            raise AppException(
                400,
                f"{relative} is not a PDF, Word, HTML or text document "
                f"({binary_kind(data[:8192]) or 'unknown format'})",
            )
        if kind == "pdf":
            pages = _pdf_pages(data, relative)
        elif kind == "docx":
            pages = [_docx_text(data, relative)]
        elif kind == "html":
            pages = [html_to_text(_without_mark(data.decode("utf-8", errors="replace")))[1]]
        else:
            text = decode_utf8(data, truncated=False)
            if text is None:
                raise AppException(400, f"{relative} is not UTF-8 text")
            pages = [text]
        wanted = page_range(pages_spec, len(pages))
        parts = [f"--- page {number} ---\n{pages[number - 1].strip()}" for number in wanted]
        text = "\n\n".join(parts)
        truncated = len(text) > limit
        log.info(
            "file.extract 200 %s, %d of %d pages, %d chars%s",
            kind,
            len(wanted),
            len(pages),
            min(len(text), limit),
            _CUT_MARK if truncated else "",
        )
        return {
            "path": relative,
            "type": kind,
            "pages": len(pages),
            "text": text[:limit],
            "truncated": truncated,
        }


# --- documents to text ----------------------------------------------------------------------------


def documents_available() -> bool:
    """Whether the ``documents`` extra is installed - pypdf and python-docx."""
    return pypdf is not None and docx is not None


def document_kind(data: bytes, suffix: str) -> str | None:
    """``pdf``, ``docx``, ``html`` or ``text`` from the first bytes and the suffix; ``None`` for a
    format the tool does not read."""
    if data.startswith(b"%PDF"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                return "docx" if "word/document.xml" in archive.namelist() else None
        except zipfile.BadZipFile:
            return None
    if binary_kind(data[:8192]) is not None:
        return None
    head = data[:2048].lstrip().lower()
    if suffix.lower() in (".html", ".htm", ".xhtml") or head.startswith(
        (b"<!doctype html", b"<html")
    ):
        return "html"
    return "text"


# one part of a page selection: a page number, or two with a dash between; \d is the digits 0 to 9
# only under re.ASCII - without the flag it would let in the digits of every script
_PAGE_SPAN = re.compile(r"(\d+)(?:-(\d+))?", re.ASCII)


def _page_span(part: str) -> tuple[int, int]:
    """``7`` or ``1-3`` to the first and the last page number it names, counted from 1. A page
    number is a whole number as both packs read one, MAX_WHOLE at most."""
    match = _PAGE_SPAN.fullmatch(part)
    start = _whole(match.group(1)) if match else None
    end = start if match is None or match.group(2) is None else _whole(match.group(2))
    if start is None or end is None:
        raise AppException(400, "pages must be page numbers and ranges such as 1-3,7")
    if start < 1 or end < start:
        raise AppException(
            400, "pages must be page numbers and ranges such as 1-3,7, counted from 1"
        )
    return start, end


def page_range(spec: str | None, total: int) -> list[int]:
    """``1-3,7`` to the 1-based page numbers inside the document, in order and without repeats;
    an empty selection means every page."""
    if total <= 0:
        return []
    if spec is None or not spec.strip(_BLANKS):
        return list(range(1, total + 1))
    wanted: list[int] = []
    for token in spec.split(","):
        part = token.strip(_BLANKS)
        if not part:
            continue
        start, end = _page_span(part)
        for number in range(start, min(end, total) + 1):
            if number not in wanted:
                wanted.append(number)
    return wanted


def _pdf_pages(data: bytes, relative: str) -> list[str]:
    assert pypdf is not None
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                opened = reader.decrypt("")
            except Exception as exc:  # any failure to open means the document stays closed
                raise AppException(400, f"{relative} is an encrypted PDF") from exc
            if not opened:
                raise AppException(400, f"{relative} is an encrypted PDF")
        return [page.extract_text() or "" for page in reader.pages]
    except AppException:
        raise
    except Exception as exc:  # the library's own failure, named by type to the model
        raise AppException(
            400, f"{relative} could not be read as a PDF ({type(exc).__name__})"
        ) from exc


def _docx_text(data: bytes, relative: str) -> str:
    assert docx is not None
    try:
        document = docx.Document(io.BytesIO(data))
        blocks: list[str] = []
        for item in document.iter_inner_content():
            rows = getattr(item, "rows", None)
            if rows is None:
                text = str(getattr(item, "text", "")).strip()
                if text:
                    blocks.append(text)
                continue
            lines = [" | ".join(cell.text.strip() for cell in row.cells) for row in rows]
            blocks.append("\n".join(line for line in lines if line.strip(" |")))
        return "\n\n".join(blocks)
    except Exception as exc:  # the library's own failure, named by type to the model
        raise AppException(
            400, f"{relative} could not be read as a Word document ({type(exc).__name__})"
        ) from exc


# --- how a web address is read: the same in both packs -------------------------------------------
#
# A URL - the url argument, the Location of a redirect, a link of a page - is taken apart by the
# rules below and written back in one form, so both packs take the same text for the same address,
# compare it and ask for it in the same words, and neither depends on its runtime's own reader:
#
# - what a browser strips is stripped first: the controls and the space at the ends, and every tab
#   and line break inside;
# - the scheme is http or https, in any letter case, followed by two slashes;
# - no credentials; the host is a name in letters, digits, hyphens, dots and underscores, written
#   in lower case, or an IPv4 address in dotted decimal - four numbers from 0 to 255 without leading
#   zeros, and no other spelling of a number - or an IPv6 address in brackets, without a zone,
#   written in its one short form; the port is ASCII digits from 1 to 65535, left out when it is
#   the scheme's own;
# - in the path and the query a character a URI does not carry as it is becomes its UTF-8 bytes
#   percent-encoded, an escape keeps its two digits in upper case - or becomes the letter, digit,
#   hyphen, dot, underscore or tilde it stands for - and the path loses its . and .. segments;
# - an empty path is /, an empty query is none, and the fragment is no part of the address;
# - an address longer than 8192 characters in that form is refused.

_DEFAULT_PORTS = {"http": 80, "https": 443}
# what a URL is told when it is no http(s) address, or none the reader can take apart
_NOT_A_WEB_ADDRESS = "url must start with https:// (or http:// for a host listed with it)"
_INVALID_PORT = "url has an invalid port"
_INVALID_HOST = (
    "url has an invalid host (a name is written in letters, digits, hyphens, dots and underscores)"
)
_NOT_DOTTED_DECIMAL = (
    "is not an address in dotted decimal (four numbers from 0 to 255, without leading zeros)"
)
# the longest address the tools take, counted in its one form: about what a server's request line
# holds. A page may write a link of any length, and a robots.txt is asked about every one of them
MAX_URL_LENGTH = 8192
_TOO_LONG = f"url is longer than {MAX_URL_LENGTH} characters"
# what a browser strips from the ends of a URL - the controls and the space - and from all of it
_C0_OR_SPACE = "".join(chr(code) for code in range(0x21))
_TAB_OR_LINE_BREAK = str.maketrans("", "", "\t\n\r")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
_HOST_NAME = re.compile(r"[A-Za-z0-9._-]+")
# a host whose last label spells a number - digits, or 0x and hexadecimal digits - is an address;
# \d is the digits 0 to 9 only under re.ASCII
_NUMBER_LABEL = re.compile(r"(?:^|\.)(?:\d+|0x[0-9a-f]*)$", re.ASCII)
_DOTTED_DECIMAL = re.compile(r"(?:0|[1-9]\d{0,2})(?:\.(?:0|[1-9]\d{0,2})){3}", re.ASCII)
# what an address is rewritten at: an escape, and a character a URI does not carry as it is
_REWRITTEN = re.compile(r"%[0-9A-Fa-f]{2}|[^A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=]")
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _stripped(text: str) -> str:
    """A URL without what a browser strips before it reads one."""
    return text.strip(_C0_OR_SPACE).translate(_TAB_OR_LINE_BREAK)


def _rewritten(found: re.Match[str]) -> str:
    """An escape in its one form - the character itself when a URI never needs it escaped, else
    its two digits in upper case - and any other character as its UTF-8 bytes, percent-encoded;
    half of a surrogate pair is the replacement character."""
    text = found.group()
    if len(text) == 3:
        char = chr(int(text[1:], 16))
        return char if char in _UNRESERVED else text.upper()
    data = ("\ufffd" if "\ud800" <= text <= "\udfff" else text).encode()
    return "".join(f"%{byte:02X}" for byte in data)


def _escaped(text: str) -> str:
    """A path, a query or a fragment in its one form: what a URI carries as it is stays, and
    the rest is percent-encoded."""
    return _REWRITTEN.sub(_rewritten, text)


def _path(text: str) -> str:
    """A path in its one form, without its . and .. segments (RFC 3986, 5.2.4): a .. takes the
    segment before it and never the root, and a path that ends in one ends in a slash."""
    kept: list[str] = []
    segments = _escaped(text or "/").split("/")[1:]
    for index, segment in enumerate(segments):
        if segment == ".." and kept:
            kept.pop()
        if segment not in (".", ".."):
            kept.append(segment)
        elif index == len(segments) - 1:
            kept.append("")
    return "/" + "/".join(kept)


def _ipv6_text(address: ipaddress.IPv6Address) -> str:
    """An IPv6 address in its one short form: its groups in lower-case hexadecimal without
    leading zeros, and the first of its longest runs of two or more zero groups as a double
    colon. Written out here, never asked of the ipaddress module, whose own text of a mapped
    address differs from one Python version to the next."""
    groups = [f"{int.from_bytes(address.packed[at : at + 2], 'big'):x}" for at in range(0, 16, 2)]
    start, length, run = 0, 0, 0
    for index, group in enumerate(groups):
        run = run + 1 if group == "0" else 0
        if run > length:
            start, length = index - run + 1, run
    if length < 2:
        return ":".join(groups)
    return f"{':'.join(groups[:start])}::{':'.join(groups[start + length :])}"


def _url_port(text: str, default: int) -> int:
    """The port a URL names - ASCII digits, from 1 to 65535 - or the scheme's own for none."""
    if not text:
        return default
    port = _whole(text) if _DIGITS.fullmatch(text) else None
    if port is None or not 1 <= port <= 65535:
        raise AppException(400, _INVALID_PORT)
    return port


def _bracketed_address(inside: str) -> str:
    """What the brackets of a URL hold, as the short form of the IPv6 address it is; a zone, an
    IPv4 address and anything else is no address the tools read."""
    if "%" in inside:
        raise AppException(400, _NOT_A_WEB_ADDRESS)
    try:
        return _ipv6_text(ipaddress.IPv6Address(inside))
    except ValueError as exc:
        raise AppException(400, _NOT_A_WEB_ADDRESS) from exc


def _url_host(name: str) -> str:
    """The host a URL names outside brackets, in lower case: a name, or an IPv4 address in
    dotted decimal - which a host is as soon as its last label spells a number - without the
    dots at its end."""
    host = name.lower()
    bare = host.rstrip(".")
    if not bare:
        raise AppException(400, "url has no host")
    if not _HOST_NAME.fullmatch(name):
        raise AppException(400, _INVALID_HOST)
    if not _NUMBER_LABEL.search(bare):
        return host
    if not _DOTTED_DECIMAL.fullmatch(bare) or any(int(part) > 255 for part in bare.split(".")):
        raise AppException(400, f"{name} {_NOT_DOTTED_DECIMAL}")
    return bare


def _url_host_and_port(authority: str, default: int) -> tuple[str, int]:
    """The host and the port of a URL's authority: an address in brackets and what follows
    them, or a name up to its first colon."""
    if not authority.startswith("["):
        name, _, port = authority.partition(":")
        return _url_host(name), _url_port(port, default)
    inside, closed, rest = authority[1:].partition("]")
    if not closed or (rest and not rest.startswith(":")):
        raise AppException(400, _NOT_A_WEB_ADDRESS)
    return _bracketed_address(inside), _url_port(rest[1:], default)


def _split_reference(text: str) -> tuple[str, str | None, str]:
    """A URL or a reference as its part before the query, its query - None for none - and its
    fragment."""
    text, _, fragment = text.partition("#")
    head, mark, query = text.partition("?")
    return head, query if mark else None, fragment


@dataclass(frozen=True)
class WebAddress:
    """A web address taken apart, each part in its one form: the scheme, the host - an IPv6
    address without its brackets - the port it means, the path, the query and the fragment,
    empty for none."""

    scheme: str
    host: str
    port: int
    path: str
    query: str
    fragment: str = ""

    @property
    def authority(self) -> str:
        """The host, in brackets when it is an IPv6 address, and the port when it is not the
        scheme's own."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == _DEFAULT_PORTS[self.scheme] else f"{host}:{self.port}"

    @property
    def target(self) -> str:
        """The path and the query, as a request names them."""
        return f"{self.path}?{self.query}" if self.query else self.path

    @property
    def url(self) -> str:
        """The address in its one form, without its fragment."""
        return f"{self.scheme}://{self.authority}{self.target}"

    @property
    def href(self) -> str:
        """The address with its fragment, as a link names it."""
        return f"{self.url}#{self.fragment}" if self.fragment else self.url


def _held(address: WebAddress) -> WebAddress:
    """An address the tools take: one longer than MAX_URL_LENGTH in its one form is a 400, so
    what is asked of a robots.txt and of a server has a bound."""
    if len(address.href) > MAX_URL_LENGTH:
        raise AppException(400, _TOO_LONG)
    return address


def read_url(text: str) -> WebAddress:
    """A URL taken apart by the rules above; one they do not take is a 400 that names the
    rule."""
    head, query, fragment = _split_reference(_stripped(text))
    scheme = _SCHEME.match(head)
    name = scheme.group(1).lower() if scheme else ""
    if scheme is None or name not in _DEFAULT_PORTS or not head.startswith("//", scheme.end()):
        raise AppException(400, _NOT_A_WEB_ADDRESS)
    authority, slash, path = head[scheme.end() + 2 :].partition("/")
    if "@" in authority:
        raise AppException(400, "url must not carry credentials")
    host, port = _url_host_and_port(authority, _DEFAULT_PORTS[name])
    return _held(
        WebAddress(name, host, port, _path(slash + path), _escaped(query or ""), _escaped(fragment))
    )


def _resolved(base: WebAddress, text: str) -> WebAddress:
    """A reference as the address it names when it is read at a base address (RFC 3986, 5.2):
    an address of its own, one that starts at the base's scheme, at its host or at its path, or
    the base itself with another query or fragment. A reference that names the base's own
    scheme and no host is read as what follows the scheme, the loose reading of 5.2.2."""
    head, query, fragment = _split_reference(text)
    scheme = _SCHEME.match(head)
    if scheme and (scheme.group(1).lower() != base.scheme or head.startswith("//", scheme.end())):
        return read_url(text)
    if scheme:
        head = head[scheme.end() :]
    if head.startswith("//"):
        return read_url(f"{base.scheme}:{text}")
    if not head:
        path = base.path
        query = base.query if query is None else query
    elif head.startswith("/"):
        path = head
    else:
        path = base.path[: base.path.rfind("/") + 1] + head
    return _held(
        WebAddress(
            base.scheme,
            base.host,
            base.port,
            _path(path),
            _escaped(query or ""),
            _escaped(fragment),
        )
    )


def resolve_url(base: str, reference: str) -> str:
    """A reference found at an address - a link of a page, the Location of a redirect - as the
    address it names, in its one form and with its fragment. A reference that names no web
    address stays as it is written, without what a browser strips from it."""
    text = _stripped(reference)
    try:
        return _resolved(read_url(base), text).href
    except AppException:
        return text


# --- HTML to text, in-house ----------------------------------------------------------------------

_DROP_TAGS = frozenset(
    {"script", "style", "noscript", "template", "svg", "nav", "header", "footer"}
)
# an element marked as page chrome by its ARIA role is dropped like the tags above, and so is one
# hidden from assistive technology - a documentation site's sidebar is a div with role="navigation"
# as often as a nav
_DROP_ROLES = frozenset({"navigation", "banner", "contentinfo"})
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "section",
        "article",
        "main",
        "aside",
        "blockquote",
        "pre",
        "ul",
        "ol",
        "li",
        "table",
        "tr",
        "dl",
        "dt",
        "dd",
        "figure",
        "figcaption",
        "form",
        "fieldset",
        "hr",
        "address",
        "details",
        "summary",
    }
)
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_VOID_TAGS = frozenset(
    {
        "br",
        "hr",
        "img",
        "input",
        "meta",
        "link",
        "area",
        "base",
        "col",
        "embed",
        "source",
        "track",
        "wbr",
        "param",
    }
)
_SPACES = re.compile(r"[ \t\r\n\f\v]+")


def _is_chrome(attrs: list[tuple[str, str | None]]) -> bool:
    for name, value in attrs:
        if name == "role" and (value or "").strip().lower() in _DROP_ROLES:
            return True
        if name == "aria-hidden" and (value or "").strip().lower() == "true":
            return True
    return False


class HtmlText(HTMLParser):
    """A small reader of HTML for a model: ``script``, ``style``, ``nav``, ``header`` and
    ``footer`` dropped, the text of the rest kept, with headings, list items, paragraphs, code and
    links rendered as readable text or as Markdown. Enough for documentation and articles."""

    def __init__(self, base_url: str = "", *, markdown: bool = False):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.markdown = markdown
        self.title = ""
        self.links: list[str] = []
        self._blocks: list[str] = []
        self._current: list[str] = []
        self._drop = 0
        self._pre = 0
        self._in_title = False
        self._heading: int | None = None
        self._list_depth = 0
        self._item_prefix: str | None = None
        self._href: str | None = None
        self._link_text: list[str] = []
        self._code = 0

    # -- the blocks

    def _flush(self) -> None:
        text = "".join(self._current)
        self._current = []
        if self._pre:
            body = text.strip("\n")
            if body.strip():
                self._blocks.append(f"```\n{body}\n```" if self.markdown else body)
            return
        body = _SPACES.sub(" ", text).strip()
        if not body:
            return
        if self._heading is not None:
            self._blocks.append(f"{'#' * self._heading} {body}" if self.markdown else body)
        elif self._item_prefix is not None:
            self._blocks.append(f"{self._item_prefix}{body}")
        else:
            self._blocks.append(body)

    def _open_block(self) -> None:
        self._end_link()
        self._flush()

    def _end_link(self) -> None:
        """Close the open link, if any: its target is collected and, in Markdown, written after
        its text - also when broken markup never closed it."""
        if self._href is None:
            return
        self.links.append(self._href.split("#", 1)[0])
        label = _SPACES.sub(" ", "".join(self._link_text)).strip()
        if self.markdown and label:
            self._current.append(f"]({self._href})")
        self._href = None
        self._link_text = []

    def _start_link(self, attrs: list[tuple[str, str | None]]) -> None:
        """Open a link when the element has a target a reader can follow - not a fragment, a
        script, a mail or a phone link, told once what a browser strips from a target is gone;
        the link that was open is closed first."""
        target = _stripped(dict(attrs).get("href") or "")
        if target and not target.lower().startswith(("#", "javascript:", "mailto:", "tel:")):
            self._end_link()
            self._href = resolve_url(self.base_url, target) if self.base_url else target
            self._link_text = []

    # -- the parser's callbacks

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._drop:
            if tag not in _VOID_TAGS:
                self._drop += 1
            return
        if tag in _DROP_TAGS or (tag not in _VOID_TAGS and _is_chrome(attrs)):
            self._open_block()
            self._drop = 1
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in _HEADINGS:
            self._open_block()
            self._heading = _HEADINGS[tag]
            return
        if tag in ("ul", "ol"):
            self._open_block()
            self._list_depth += 1
            return
        if tag == "li":
            self._open_block()
            self._item_prefix = "  " * max(0, self._list_depth - 1) + "- "
            return
        if tag == "pre":
            self._open_block()
            self._pre += 1
            return
        self._start_content(tag, attrs)

    def _start_content(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """The rest of the start tags: a line break, a link, inline code and a table cell stay in
        the current block; any other block element opens a new one."""
        if tag == "br":
            self._current.append("\n" if self._pre else " ")
            return
        if tag == "a":
            self._start_link(attrs)
            return
        if tag == "code" and not self._pre:
            self._code += 1
            if self.markdown:
                self._current.append("`")
            return
        if tag in ("td", "th"):
            self._current.append(" ")
            return
        if tag in _BLOCK_TAGS:
            self._open_block()

    def handle_endtag(self, tag: str) -> None:
        if self._drop:
            if tag not in _VOID_TAGS:
                self._drop -= 1
            return
        if tag == "title":
            self._in_title = False
            return
        if tag in _HEADINGS:
            self._flush()
            self._heading = None
            return
        if tag in ("ul", "ol"):
            self._flush()
            self._list_depth = max(0, self._list_depth - 1)
            self._item_prefix = None
            return
        if tag == "li":
            self._flush()
            self._item_prefix = None
            return
        if tag == "pre":
            self._flush()
            self._pre = max(0, self._pre - 1)
            return
        if tag == "a":
            self._end_link()
            return
        if tag == "code" and not self._pre:
            self._code = max(0, self._code - 1)
            if self.markdown:
                self._current.append("`")
            return
        if tag in _BLOCK_TAGS:
            self._end_link()
            self._flush()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._drop:
            return
        if self._in_title:
            self.title += data
            return
        if self._href is not None:
            if self.markdown and not self._link_text and data.strip():
                self._current.append("[")
            self._link_text.append(data)
        self._current.append(data)

    def close(self) -> None:
        super().close()
        self._end_link()
        self._flush()

    @property
    def text(self) -> str:
        return "\n\n".join(self._blocks)


def html_to_text(
    html: str, base_url: str = "", *, markdown: bool = False
) -> tuple[str, str, list[str]]:
    """A page's title, its readable text (Markdown when asked) and the absolute links it carries,
    in document order and without fragments."""
    parser = HtmlText(base_url, markdown=markdown)
    parser.feed(html)
    parser.close()
    links: list[str] = []
    seen: set[str] = set()
    for link in parser.links:
        if link not in seen:
            seen.add(link)
            links.append(link)
    return _SPACES.sub(" ", parser.title).strip(), parser.text, links


# --- the web, inside an allowlist -------------------------------------------------------------


@dataclass(frozen=True)
class HostRule:
    """One entry of ``tools.web.allow``: a host pattern, the scheme it is reached over and,
    when listed, the port."""

    pattern: str
    scheme: str = "https"
    port: int | None = None

    def __str__(self) -> str:
        port = f":{self.port}" if self.port is not None else ""
        return (
            f"{self.scheme}://{self.pattern}{port}"
            if self.scheme == "http" or port
            else self.pattern
        )


def parse_host_rules(entries: tuple[str, ...]) -> tuple[HostRule, ...]:
    """``docs.example.com``, ``*.example.com``, ``http://127.0.0.1``, ``docs.example.com:8443``:
    a host pattern with an optional scheme and port; a path, a query or credentials are refused."""
    rules: list[HostRule] = []
    for entry in entries:
        text = entry.strip(_BLANKS)
        scheme = "https"
        if "://" in text:
            scheme, _, text = text.partition("://")
            scheme = scheme.lower()
            if scheme not in ("http", "https"):
                raise ToolsError(f"{WEB_ALLOW}: {entry} - the scheme must be http or https")
        if "/" in text or "?" in text or "@" in text or not text:
            raise _not_a_host_pattern(entry)
        host, port = _host_and_port(entry, text)
        rules.append(HostRule(pattern=host.lower().rstrip("."), scheme=scheme, port=port))
    return tuple(rules)


def _not_a_host_pattern(entry: str) -> ToolsError:
    return ToolsError(
        f"{WEB_ALLOW}: {entry} is not a host pattern (a host, a *.pattern, "
        f"optionally with http:// or a :port)"
    )


def _address_text(text: str) -> str | None:
    """An address as a URL's host names it - an IPv6 address in its one short form - or None
    for a text that is no address, or one with a zone, which no URL the tools read can name."""
    if "%" in text:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    return _ipv6_text(address) if isinstance(address, ipaddress.IPv6Address) else text


def _host_and_port(entry: str, text: str) -> tuple[str, int | None]:
    """The host of a pattern, and its port when it names one: ``[::1]:8080`` for an address in
    brackets, ``host:8443`` when there is one colon. Brackets that hold no address are a class
    of the pattern (``[ab].example.com``); brackets that never close, and an address in
    brackets with anything but a port after it, are no host pattern."""
    if text.startswith("["):
        inside, closed, rest = text[1:].partition("]")
        if not closed:
            raise _not_a_host_pattern(entry)
        address = _address_text(inside)
        if address is not None:
            if rest and not rest.startswith(":"):
                raise _not_a_host_pattern(entry)
            return address, (_port(entry, rest[1:]) if rest else None)
    if text.count(":") == 1:
        host, _, port_text = text.partition(":")
        return host, _port(entry, port_text)
    return _address_text(text) or text, None


def _port(entry: str, text: str) -> int:
    """The port an entry names: ASCII digits, from 1 to 65535."""
    if not _DIGITS.fullmatch(text):
        raise ToolsError(f"{WEB_ALLOW}: {entry} - the port must be a number")
    port = _whole(text)
    if port is None or not 1 <= port <= 65535:
        raise ToolsError(f"{WEB_ALLOW}: {entry} - the port must be between 1 and 65535")
    return port


@dataclass(frozen=True)
class WebSandbox:
    """The allowlist and the limits of the web tools."""

    rules: tuple[HostRule, ...]
    allow_private: bool = False
    max_bytes: int = DEFAULT_WEB_MAX_BYTES
    timeout_ms: int = DEFAULT_WEB_TIMEOUT_MS
    crawl_max_pages: int = CRAWL_PAGES_CAP
    crawl_delay_ms: int = DEFAULT_CRAWL_DELAY_MS
    page_max_chars: int = DEFAULT_PAGE_MAX_CHARS

    def matches(self, host: str, scheme: str, port: int) -> tuple[bool, bool]:
        """Whether a host is listed at all, and whether it is allowed over this scheme and port."""
        listed = False
        for rule in self.rules:
            # a host pattern is one segment of a glob, read and matched by the same functions
            if not _match_name(_glob_segment(rule.pattern), host):
                continue
            listed = True
            if (scheme == "https" or rule.scheme == "http") and (
                rule.port is None or rule.port == port
            ):
                return True, True
        return listed, False

    def check_url(self, url: str) -> SplitResult:
        """The URL a tool may fetch, by the allowlist alone (no network): an http(s) URL without
        credentials, whose host is listed for its scheme and port. Anything else is a 400 that
        names the rule. The URL comes back in its one form, the fragment dropped."""
        address = read_url(url.strip(_BLANKS))
        scheme, port = address.scheme, address.port
        host = address.host.rstrip(".")
        listed, allowed = self.matches(host, scheme, port)
        if not allowed:
            if listed and scheme == "http":
                raise AppException(
                    400,
                    f"{host} is allowed over https only - list it as http://{host} to allow http",
                )
            if listed:
                raise AppException(400, f"{host} is not allowed on port {port} ({WEB_ALLOW})")
            raise AppException(
                400, f"{host} is not one of the sites this agent may reach ({WEB_ALLOW})"
            )
        return SplitResult(scheme, address.authority, address.path, address.query, "")

    async def pin(self, host: str, port: int) -> str:
        """The address a host resolves to, checked against the private ranges, so the request is
        made to the address that was checked and a second resolution cannot point elsewhere."""
        try:
            literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(
                host
            )
        except ValueError:
            literal = None
        if literal is not None:
            addresses = [literal]
        else:
            addresses = await _resolve(host, port)
        if not self.allow_private:
            for address in addresses:
                kind = address_kind(address)
                if kind is not None:
                    raise AppException(
                        400,
                        f"{host} resolves to a {kind} address, which is refused "
                        f"({WEB_ALLOW_PRIVATE})",
                    )
        preferred = next((a for a in addresses if a.version == 4), addresses[0])
        return str(preferred)


async def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """The addresses a host name resolves to, each once and in the resolver's order; a name that
    resolves to none is a 502."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppException(502, f"{host} cannot be resolved") from exc
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        text = str(info[4][0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            continue
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise AppException(502, f"{host} cannot be resolved")
    return addresses


# The address blocks the web tools refuse by default, each with the kind a refusal names and, for
# the reader, what the block is. The first row that holds an address decides, and a row holds only
# addresses of its own family. An IPv4 address is public unless a row holds it: the rows are the
# special-purpose blocks that are not globally reachable, and the shared address space. An IPv6
# address is public only inside the global unicast block and outside the four blocks set aside
# within it; every other IPv6 address is refused by the last row, an IPv4-mapped one among them,
# so no block has to be listed to be refused. The rows are written out, never asked of the
# ipaddress module, whose own lists differ from one Python version to the next, and the Node.js
# twin carries the same text.
_ADDRESS_TABLE = """
127.0.0.0/8       loopback
169.254.0.0/16    link-local
224.0.0.0/4       multicast
0.0.0.0/32        unspecified
0.0.0.0/8         private       this network
10.0.0.0/8        private
100.64.0.0/10     private       the shared address space of carrier-grade NAT
172.16.0.0/12     private
192.0.0.0/24      private       IETF protocol assignments
192.0.2.0/24      private       documentation
192.168.0.0/16    private
198.18.0.0/15     private       benchmarking
198.51.100.0/24   private       documentation
203.0.113.0/24    private       documentation
240.0.0.0/4       private       reserved, the limited broadcast address among it
::1/128           loopback
fe80::/10         link-local
ff00::/8          multicast
::/128            unspecified
fc00::/7          private       unique local
2001::/23         private       IETF protocol assignments, Teredo among them
2001:db8::/32     private       documentation
2002::/16         private       6to4
3fff::/20         private       documentation
2000::/3          public        global unicast
::/0              reserved      every other IPv6 address, the IPv4-mapped ones among them
"""


def _address_ranges(
    table: str,
) -> tuple[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, str | None], ...]:
    """The rows of the table as a block and its kind - ``None`` for a public block."""
    rows = [line.split() for line in table.splitlines() if line]
    return tuple(
        (ipaddress.ip_network(row[0]), None if row[1] == "public" else row[1]) for row in rows
    )


_ADDRESS_RANGES = _address_ranges(_ADDRESS_TABLE)


def address_kind(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """Why an address is refused by default - loopback, private, link-local, multicast,
    reserved or unspecified - or ``None`` for a public address: the kind of the first row of
    the table that holds it. A block holds only addresses of its own family, so an IPv4-mapped
    IPv6 address is an IPv6 address outside the global unicast block, and is refused."""
    for network, kind in _ADDRESS_RANGES:
        if address in network:
            return kind
    return None


def load_web_sandbox() -> WebSandbox | None:
    """The web tools' sandbox from the configuration - ``None`` when ``tools.web.allow`` is empty,
    so the web tools do not register."""
    entries = _list_setting(WEB_ALLOW)
    if not entries:
        return None
    return WebSandbox(
        rules=parse_host_rules(entries),
        allow_private=_bool_setting(WEB_ALLOW_PRIVATE, False),
        max_bytes=_int_setting(WEB_MAX_BYTES, DEFAULT_WEB_MAX_BYTES, floor=1024),
        timeout_ms=_int_setting(
            WEB_TIMEOUT_MS, DEFAULT_WEB_TIMEOUT_MS, floor=MIN_WEB_TIMEOUT_MS, most=MAX_TIMER_MS
        ),
        crawl_max_pages=_int_setting(WEB_CRAWL_MAX_PAGES, CRAWL_PAGES_CAP, cap=CRAWL_PAGES_CAP),
        crawl_delay_ms=_int_setting(
            WEB_CRAWL_DELAY_MS, DEFAULT_CRAWL_DELAY_MS, floor=0, most=MAX_TIMER_MS
        ),
        page_max_chars=_int_setting(WEB_PAGE_MAX_CHARS, DEFAULT_PAGE_MAX_CHARS, floor=100),
    )


@dataclass
class Fetched:
    """One response: the final URL, the status, the media type and charset, the body as read
    (cut at the byte limit) and whether it was cut."""

    url: str
    status: int
    content_type: str
    charset: str | None
    data: bytes
    truncated: bool

    @property
    def is_html(self) -> bool:
        return self.content_type in ("text/html", "application/xhtml+xml")

    @property
    def is_text(self) -> bool:
        kind = self.content_type
        return (
            kind.startswith("text/")
            or kind
            in (
                "application/json",
                "application/xml",
                "application/javascript",
                "application/x-yaml",
                "application/yaml",
            )
            or kind.endswith(("+json", "+xml"))
        )


# the flag covers the charset's name too: a-z is read in either case
_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?\s*([a-z0-9_.:-]+)""", re.IGNORECASE)


# the encodings whose byte-order mark at the start of a body is no part of its text
_MARKED_ENCODINGS = ("utf-8", "utf-16-le", "utf-16-be")


def decode_body(fetched: Fetched) -> str:
    """The body as text: the charset of the content type, else the one a ``meta`` tag names, else
    UTF-8, without a byte-order mark at its start; undecodable bytes are replaced, never an
    error."""
    charset = fetched.charset
    if charset is None and fetched.is_html:
        match = _META_CHARSET.search(fetched.data[:4096])
        if match:
            charset = match.group(1).decode("ascii", errors="ignore")
    for name in (charset, "utf-8"):
        if not name:
            continue
        try:
            text = fetched.data.decode(name, errors="replace")
        except LookupError:
            continue
        return _without_mark(text) if codecs.lookup(name).name in _MARKED_ENCODINGS else text
    return _without_mark(fetched.data.decode("utf-8", errors="replace"))


def _host_header(parts: SplitResult) -> str:
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    default = 443 if parts.scheme == "https" else 80
    return host if parts.port in (None, default) else f"{host}:{parts.port}"


# --- robots.txt, read by RFC 9309 - the same reader in both packs --------------------------------

# a line of robots.txt ends at a carriage return, a line feed, or the two together
_ROBOTS_LINE_END = re.compile(r"\r\n?|\n")
# the product token a user-agent line names: the letters, hyphens and underscores it starts with
_PRODUCT_TOKEN = re.compile(r"[A-Za-z_-]*")


def _robots_groups(text: str) -> list[tuple[list[str], list[tuple[bool, str]]]]:
    """The groups of a robots.txt, each as the agents it names and its rules - whether a rule
    allows, and its path pattern. A group starts at a user-agent line, takes the user-agent
    lines that follow it, and then the Allow and Disallow lines up to the next user-agent line;
    a comment runs from a # to the end of its line, and any other line counts for nothing."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    for line in _ROBOTS_LINE_END.split(text):
        name, colon, rest = line.partition("#")[0].partition(":")
        field, value = name.strip(" \t").lower(), rest.strip(" \t")
        if not colon:
            continue
        if field == "user-agent":
            if not groups or groups[-1][1]:
                groups.append(([], []))
            token = _PRODUCT_TOKEN.match(value)
            groups[-1][0].append("*" if value == "*" or token is None else token.group().lower())
        elif field in ("allow", "disallow") and groups:
            groups[-1][1].append((field == "allow", value))
    return groups


def _in_order(parts: tuple[str, ...], subject: str) -> bool:
    """Whether a subject is the parts of a pattern in their order, with any run of characters
    where a star stood between two of them: the first part starts the subject, the last one
    ends it, and each part between them is looked for once, from where the part before it
    ended. So the time is bounded by the subject's length plus the pattern's, never by their
    product - a robots.txt is another site's text, and it is asked about every page."""
    first, last = parts[0], parts[-1]
    if len(parts) == 1:
        return subject == first
    at, end = len(first), len(subject) - len(last)
    if end < at or not subject.startswith(first) or not subject.endswith(last):
        return False
    for part in parts[1:-1]:
        at = subject.find(part, at, end)
        if at < 0:
            return False
        at += len(part)
    return True


@dataclass(frozen=True)
class Robots:
    """The rules of a robots.txt that the tools obey, each as whether it allows, how long its
    pattern is and the parts the pattern is matched as: what stands between its stars, with a
    star added at its end unless a $ ends it there."""

    rules: tuple[tuple[bool, int, tuple[str, ...]], ...] = ()

    def can_fetch(self, path: str) -> bool:
        """Whether a path - with its query, as an address names the two - may be fetched: the
        rule with the longest pattern that matches decides, an Allow before a Disallow of the
        same length; a path no rule matches is allowed, and so is /robots.txt itself."""
        subject = _escaped(path)
        best = (0, True)
        if subject == "/robots.txt":
            return True
        for allow, length, parts in self.rules:
            if (length, allow) > best and _in_order(parts, subject):
                best = (length, allow)
        return best[1]


def parse_robots(text: str) -> Robots:
    """The rules of a robots.txt for the tools, by RFC 9309: the rules of every group that names
    the tools' product token, in any letter case - or, when no group names it, of every group
    for ``*``. A rule without a pattern says nothing. A pattern is compared in the form the
    tools give a path, and matched part by part between its stars, so a rule takes a time
    bounded by its length plus the path's, however many stars it has."""
    groups = _robots_groups(text)
    token = ROBOTS_AGENT.lower()
    agent = token if any(token in agents for agents, _rules in groups) else "*"
    rules: list[tuple[bool, int, tuple[str, ...]]] = []
    for agents, group_rules in groups:
        if agent not in agents:
            continue
        for allow, written in group_rules:
            pattern = _escaped(written)
            if pattern:
                matched = pattern[:-1] if pattern.endswith("$") else f"{pattern}*"
                rules.append((allow, len(pattern), tuple(matched.split("*"))))
    return Robots(tuple(rules))


def _under(path: str, include: str) -> bool:
    """Whether a link's path is inside the crawl's include: a prefix when the include starts with a
    slash, else anywhere in the path - a model names a section as `guides/` as often as `/guides/`."""
    return path.startswith(include) if include.startswith("/") else include in path


@dataclass
class _Crawl:
    """A crawl in progress: the site it stays on and the include it keeps to, how deep it follows
    links, the links waiting and the ones seen, the pages read, what is left of the text budget,
    how many pages were fetched and whether the result was cut."""

    site: tuple[str, str, int]
    include: str | None
    max_depth: int
    queue: deque[tuple[str, int]]
    seen: set[str]
    pages: list[dict[str, Any]]
    budget: int
    visited: int = 0
    truncated: bool = False


def _site(address: WebAddress) -> tuple[str, str, int]:
    """The site an address is on, as a crawl compares it: its scheme, its host and the port it
    means - the scheme's own when it names none."""
    return address.scheme, address.host, address.port


def _follow_links(links: list[str], depth: int, crawl: _Crawl) -> None:
    """The links of a page that a crawl goes on to, one link deeper: the ones on its own site and
    inside its include, each once, in its one form and without its fragment. A link that is no
    web address the tools read is passed over."""
    for link in links:
        try:
            address = read_url(link)
        except AppException:
            continue
        if _site(address) != crawl.site:
            continue
        if crawl.include and not _under(address.path, crawl.include):
            continue
        if address.url not in crawl.seen:
            crawl.seen.add(address.url)
            crawl.queue.append((address.url, depth + 1))


class WebTools:
    """The two web tools over one allowlist, sharing one HTTP client without a cookie jar."""

    def __init__(self, sandbox: WebSandbox):
        self.sandbox = sandbox
        self._session: aiohttp.ClientSession | None = None

    async def open(self) -> None:  # NOSONAR - async by contract: boot and fetch await it
        if self._session is None:
            seconds = self.sandbox.timeout_ms / 1000
            self._session = aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=seconds),
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html, application/xhtml+xml, text/*;q=0.9, application/json;q=0.8, */*;q=0.1",
                },
            )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _body(self, response: aiohttp.ClientResponse) -> tuple[bytearray, bool]:
        """A response's body as read, up to the byte limit, and whether it was cut there."""
        data = bytearray()
        truncated = False
        async for chunk in response.content.iter_chunked(65536):
            room = self.sandbox.max_bytes - len(data)
            if len(chunk) >= room:
                data.extend(chunk[:room])
                truncated = len(chunk) > room or not response.content.at_eof()
                break
            data.extend(chunk)
        return data, truncated

    async def _request(self, session: aiohttp.ClientSession, current: str) -> Fetched | str:
        """One request of a fetch, through the allowlist and the address check: the response, or
        the URL a redirect names - which the next request checks like the first. The request
        names the path and the query as they were checked, never rewritten by the client."""
        parts = self.sandbox.check_url(current)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        address = await self.sandbox.pin(host, port)
        pinned_host = f"[{address}]" if ":" in address else address
        target = f"{parts.path}?{parts.query}" if parts.query else parts.path
        pinned = URL(f"{parts.scheme}://{pinned_host}:{port}{target}", encoded=True)
        extra: dict[str, Any] = {"server_hostname": host} if parts.scheme == "https" else {}
        try:
            async with session.get(
                pinned, headers={"Host": _host_header(parts)}, allow_redirects=False, **extra
            ) as response:
                location = response.headers.get("Location")
                if response.status in REDIRECT_STATUSES and location:
                    return resolve_url(urlunsplit(parts), location)
                data, truncated = await self._body(response)
                content_type = (response.content_type or "").lower()
                return Fetched(
                    url=urlunsplit(parts),
                    status=response.status,
                    content_type=content_type,
                    charset=response.charset,
                    data=bytes(data),
                    truncated=truncated,
                )
        except TimeoutError as exc:
            raise AppException(
                408, f"{host} did not answer within {self.sandbox.timeout_ms} ms"
            ) from exc
        except aiohttp.ClientError as exc:
            raise AppException(502, f"{host} could not be fetched ({type(exc).__name__})") from exc

    async def fetch(self, url: str) -> Fetched:
        """One URL through the allowlist and the address check, every redirect checked again, the
        body read up to the byte limit; a timeout is a 408, a transport failure a 502."""
        if self._session is None:
            await self.open()
        session = self._session
        assert session is not None
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            outcome = await self._request(session, current)
            if isinstance(outcome, Fetched):
                return outcome
            current = outcome
        raise AppException(400, f"too many redirects (more than {MAX_REDIRECTS})")

    async def web_fetch(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, WEB_FETCH_ROW)
        url = _string(args, "url")
        mode = _choice(args, "as", FETCH_MODES, default="text")
        fetched = await self.fetch(url)
        host = urlsplit(fetched.url).hostname or ""
        if not (fetched.is_html or fetched.is_text):
            log.info("web.fetch %s %d %d bytes - not text", host, fetched.status, len(fetched.data))
            raise AppException(
                400, f"the response is {fetched.content_type or 'of an unknown type'}, not text"
            )
        page = decode_body(fetched)
        if fetched.is_html and mode != "raw":
            title, text, _links = html_to_text(page, fetched.url, markdown=mode == "markdown")
        else:
            title, text = "", page
        limit = self.sandbox.page_max_chars
        cut = len(text) > limit
        log.info(
            "web.fetch %s %d %d bytes%s",
            host,
            fetched.status,
            len(fetched.data),
            _CUT_MARK if fetched.truncated or cut else "",
        )
        return {
            "url": fetched.url,
            "status": fetched.status,
            "content_type": fetched.content_type,
            "title": title,
            "text": text[:limit],
            "bytes": len(fetched.data),
            "truncated": fetched.truncated or cut,
        }

    async def _robots(self, start: WebAddress) -> Robots | None:
        """The site's robots.txt, read through the same checks; a site without one, or with one
        that cannot be read, allows all."""
        robots_url = f"{start.scheme}://{start.authority}/robots.txt"
        try:
            fetched = await self.fetch(robots_url)
        except AppException as exc:
            log.info("web.crawl robots.txt of %s not read (%d)", start.host, exc.status)
            return None
        if fetched.status != 200 or not (fetched.is_text or fetched.is_html):
            return None
        return parse_robots(decode_body(fetched))

    async def _visit_page(self, crawl: _Crawl, current: str, depth: int) -> bool:
        """One page of a crawl, fetched after the crawl's delay: its text joins the pages, inside
        the page's limit and what is left of the crawl's budget, and its links join the queue
        while the depth allows; a page that cannot be fetched or read is passed over. True when
        the budget is spent."""
        if crawl.visited and self.sandbox.crawl_delay_ms:
            await asyncio.sleep(self.sandbox.crawl_delay_ms / 1000)
        try:
            fetched = await self.fetch(current)
        except AppException as exc:
            log.info("web.crawl %s skipped a page (%d)", crawl.site[1], exc.status)
            return False
        crawl.visited += 1
        if fetched.status != 200 or not (fetched.is_html or fetched.is_text):
            return False
        page = decode_body(fetched)
        if fetched.is_html:
            title, text, links = html_to_text(page, fetched.url)
        else:
            title, text, links = "", page, []
        if len(text) > self.sandbox.page_max_chars:
            text, crawl.truncated = text[: self.sandbox.page_max_chars], True
        if len(text) > crawl.budget:
            text, crawl.truncated = text[: crawl.budget], True
        crawl.budget -= len(text)
        crawl.pages.append(
            {"url": fetched.url, "title": title, "text": text, "bytes": len(fetched.data)}
        )
        if crawl.budget <= 0:
            crawl.truncated = True
            return True
        if depth >= crawl.max_depth:
            return False
        _follow_links(links, depth, crawl)
        return False

    async def web_crawl(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, WEB_CRAWL_ROW)
        url = _string(args, "url")
        max_pages = _integer(
            args,
            "max_pages",
            default=CRAWL_PAGES_DEFAULT,
            floor=1,
            cap=self.sandbox.crawl_max_pages,
        )
        max_depth = _integer(
            args, "max_depth", default=CRAWL_DEPTH_DEFAULT, floor=0, cap=CRAWL_DEPTH_CAP
        )
        include = args.get("include")
        if include is not None and not isinstance(include, str):
            raise AppException(400, "include must be a string")
        start = read_url(urlunsplit(self.sandbox.check_url(url)))
        site = _site(start)
        robots = await self._robots(start)
        crawl = _Crawl(
            site=site,
            # compared with a link's path, so in the form a path is given
            include=None if include is None else _escaped(include),
            max_depth=max_depth,
            queue=deque([(start.url, 0)]),
            seen={start.url},
            pages=[],
            budget=CRAWL_RESULT_MAX_CHARS,
        )
        while crawl.queue and len(crawl.pages) < max_pages:
            current, depth = crawl.queue.popleft()
            if robots is not None and not robots.can_fetch(read_url(current).target):
                continue
            if await self._visit_page(crawl, current, depth):
                break
        if crawl.queue and len(crawl.pages) >= max_pages:
            crawl.truncated = True
        log.info(
            "web.crawl %s 200 %d pages, %d fetched%s",
            site[1],
            len(crawl.pages),
            crawl.visited,
            _CUT_MARK if crawl.truncated else "",
        )
        return {"pages": crawl.pages, "visited": crawl.visited, "truncated": crawl.truncated}


# --- the knowledge graph, inside one database -------------------------------------------------------


@dataclass(frozen=True)
class GraphSandbox:
    """One graph database over Bolt and the limits of the tools inside it; the credential is held
    for the driver and never logged."""

    uri: str
    database: str | None = None
    username: str | None = None
    password: str | None = None
    write: bool = False
    delete: bool = False
    max_rows: int = ROWS_DEFAULT
    timeout_ms: int = DEFAULT_GRAPH_TIMEOUT_MS
    ingest_max_nodes: int = DEFAULT_INGEST_MAX_NODES

    @property
    def address(self) -> str:
        """The URI without its credential - what a log or a health report may show."""
        parts = urlsplit(self.uri)
        return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], "", "", ""))


def load_graph_sandbox() -> GraphSandbox | None:
    """The graph tools' sandbox from the configuration - ``None`` when ``tools.graph.uri`` is not
    set, so the graph tools do not register; a URI without the driver stops the boot by name."""
    uri = _setting(GRAPH_URI)
    if uri is None:
        return None
    if neo4j is None:
        raise ToolsError(f"{GRAPH_URI} is set but the Bolt driver is not installed - {GRAPH_EXTRA}")
    scheme = urlsplit(str(uri)).scheme.lower()
    if not scheme.startswith(("bolt", "neo4j")):
        raise ToolsError(
            f"{GRAPH_URI} must be a Bolt URI (bolt://, bolt+s://, neo4j://, neo4j+s://), "
            f"not {mask_url(str(uri))}"
        )
    username = _setting(GRAPH_USERNAME)
    password = _setting(GRAPH_PASSWORD)
    database = _setting(GRAPH_DATABASE)
    return GraphSandbox(
        uri=str(uri),
        database=None if database is None else str(database),
        username=None if username is None else str(username),
        password=None if password is None else str(password),
        write=_bool_setting(GRAPH_WRITE, False),
        delete=_bool_setting(GRAPH_DELETE, False),
        max_rows=_int_setting(GRAPH_MAX_ROWS, ROWS_DEFAULT, cap=ROWS_CAP),
        timeout_ms=_int_setting(
            GRAPH_TIMEOUT_MS, DEFAULT_GRAPH_TIMEOUT_MS, floor=MIN_WEB_TIMEOUT_MS, most=MAX_TIMER_MS
        ),
        ingest_max_nodes=_int_setting(GRAPH_INGEST_MAX_NODES, DEFAULT_INGEST_MAX_NODES),
    )


@dataclass
class Rows:
    """What one statement returned: the column names, the rows as raw driver values (cut at a
    limit), whether they were cut, and the summary counters."""

    columns: list[str]
    values: list[list[Any]]
    truncated: bool = False
    counters: dict[str, int] | None = None


class Transaction:
    """The statements of one transaction, run by a backend: the real one wraps the driver's managed
    transaction; the tests' fake scripts the rows. ``run`` returns the rows and the counters."""

    async def run(
        self, query: str, parameters: dict[str, Any] | None = None, *, limit: int | None = None
    ) -> Rows:
        raise NotImplementedError


Work = Callable[[Transaction], Awaitable[Any]]


class BoltTransaction(Transaction):
    def __init__(self, tx: Any):
        self._tx = tx

    async def run(
        self, query: str, parameters: dict[str, Any] | None = None, *, limit: int | None = None
    ) -> Rows:
        result = await self._tx.run(query, parameters or {})
        columns = list(result.keys())
        values: list[list[Any]] = []
        truncated = False
        async for record in result:
            if limit is not None and len(values) >= limit:
                truncated = True
                break
            values.append(list(record.values()))
        summary = await result.consume()
        counters = summary.counters
        return Rows(
            columns,
            values,
            truncated,
            {name: int(getattr(counters, name, 0) or 0) for name in COUNTER_NAMES},
        )


class Bolt:
    """The real backend: the official driver, one connection pool for the process, every statement
    inside a managed transaction with the configured timeout set server-side."""

    def __init__(self, sandbox: GraphSandbox):
        assert neo4j is not None
        self.sandbox = sandbox
        auth = (sandbox.username or "", sandbox.password or "") if sandbox.username else None
        self._driver = neo4j.AsyncGraphDatabase.driver(
            sandbox.uri, auth=auth, connection_timeout=sandbox.timeout_ms / 1000
        )

    async def verify(self) -> None:
        await self._driver.verify_connectivity()

    async def close(self) -> None:
        await self._driver.close()

    def _session(self, *, write: bool) -> Any:
        assert neo4j is not None
        mode = neo4j.WRITE_ACCESS if write else neo4j.READ_ACCESS
        if self.sandbox.database:
            return self._driver.session(database=self.sandbox.database, default_access_mode=mode)
        return self._driver.session(default_access_mode=mode)

    async def execute(self, work: Work, *, write: bool) -> Any:
        assert neo4j is not None

        async def function(tx: Any) -> Any:
            return await work(BoltTransaction(tx))

        managed = neo4j.unit_of_work(timeout=self.sandbox.timeout_ms / 1000)(function)
        async with self._session(write=write) as session:
            if write:
                return await session.execute_write(managed)
            return await session.execute_read(managed)


def _database_error(exc: Any, *, timeout_ms: int) -> AppException:
    """What the database itself answered - the driver's ``Neo4jError`` - as the tool's status, by
    its code and its class."""
    assert neo4j_errors is not None
    code = str(exc.code or "")
    message = str(exc.message or exc)
    if "TimedOut" in code or "Timeout" in code:
        return AppException(
            408, f"the graph database did not answer within {timeout_ms} ms ({code})"
        )
    if isinstance(exc, neo4j_errors.AuthError):
        return AppException(503, "the graph database refused this process's credential")
    if isinstance(exc, (neo4j_errors.TransientError, neo4j_errors.DatabaseUnavailable)):
        return AppException(503, f"the graph database is not available ({code})")
    if isinstance(exc, neo4j_errors.ClientError):
        return AppException(400, f"{code}: {message}")
    return AppException(502, f"the graph database failed ({code})")


def graph_error(exc: BaseException, *, timeout_ms: int) -> AppException:
    """The driver's failure as the tool's status: a client error (syntax, type, constraint, a write
    in a read transaction) is a 400 carrying the database's code and message for the model; a
    transaction that timed out a 408; an unreachable database or a refused credential a 503; the
    rest a 502 by type. Never the parameters."""
    if isinstance(exc, AppException):
        return exc
    if isinstance(exc, asyncio.TimeoutError):
        return AppException(408, f"the graph database did not answer within {timeout_ms} ms")
    name = type(exc).__name__
    if neo4j_errors is not None:
        if isinstance(exc, neo4j_errors.Neo4jError):
            return _database_error(exc, timeout_ms=timeout_ms)
        if isinstance(
            exc,
            (
                neo4j_errors.ServiceUnavailable,
                neo4j_errors.SessionExpired,
                neo4j_errors.ConnectionAcquisitionTimeoutError,
            ),
        ):
            return AppException(503, f"the graph database is not reachable ({name})")
    return AppException(502, f"the graph database failed ({name})")


def _other_dialect(exc: BaseException) -> bool:
    """A database that speaks Bolt and refuses a Neo4j command as unknown: its error code is not
    one of Neo4j's, or it is Neo4j's syntax error (an older server)."""
    code = str(getattr(exc, "code", "") or "")
    if neo4j_errors is None or not isinstance(exc, neo4j_errors.ClientError):
        return False
    return not code.startswith("Neo.") or "SyntaxError" in code


def _render_path(path: Any) -> list[Any]:
    """A path as the list of its nodes and relationships, in the order it walks them."""
    rendered: list[Any] = []
    nodes = list(path.nodes)
    relationships = list(path.relationships)
    for index, node in enumerate(nodes):
        rendered.append(render_value(node))
        if index < len(relationships):
            rendered.append(render_value(relationships[index]))
    return rendered


def render_value(value: Any) -> Any:
    """A driver value as JSON for the model: a node ``{id, labels, properties}``, a relationship
    ``{id, type, start, end, properties}``, a path as the list of its nodes and relationships in
    order, temporal and spatial values as text and ``{srid, coordinates}``, bytes as base64."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, dict):
        return {str(key): render_value(item) for key, item in value.items()}
    if hasattr(value, "nodes") and hasattr(value, "relationships") and not hasattr(value, "labels"):
        return _render_path(value)
    if hasattr(value, "type") and hasattr(value, "start_node") and hasattr(value, "element_id"):
        return {
            "id": str(value.element_id),
            "type": str(value.type),
            "start": str(value.start_node.element_id),
            "end": str(value.end_node.element_id),
            "properties": {str(key): render_value(item) for key, item in value.items()},
        }
    if hasattr(value, "labels") and hasattr(value, "element_id"):
        return {
            "id": str(value.element_id),
            "labels": sorted(str(label) for label in value.labels),
            "properties": {str(key): render_value(item) for key, item in value.items()},
        }
    if hasattr(value, "srid") and isinstance(value, tuple):
        return {"srid": getattr(value, "srid"), "coordinates": [float(c) for c in value]}  # noqa: B009
    if hasattr(value, "iso_format"):
        return value.iso_format()
    if isinstance(value, (list, tuple, set, frozenset)):
        return [render_value(item) for item in value]
    return str(value)


def strip_cypher_literals(query: str) -> str:
    """The query with its string literals, quoted identifiers and comments blanked, so a clause
    scan never fires on a word inside a string."""
    return CYPHER_LITERALS.sub(" ", query)


def write_clause(query: str) -> str | None:
    """The first write clause a query carries, upper-cased, or ``None`` for a read."""
    match = WRITE_CLAUSES.search(strip_cypher_literals(query))
    return re.sub(r"\s+", " ", match.group(1).upper()) if match else None


def delete_clause(query: str) -> str | None:
    match = DELETE_CLAUSES.search(strip_cypher_literals(query))
    return match.group(1).upper() if match else None


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float, str))


def _check_property(name: Any, item: Any, where: str) -> None:
    """One property to ingest: a name that is an identifier and not one the tool writes, a value
    that is a scalar or a list of scalars."""
    if not isinstance(name, str) or not PROPERTY_NAME.fullmatch(name):
        raise AppException(
            400, f"{where}.properties has a name that is not an identifier: {name!r}"
        )
    if name in ("key", "source"):
        raise AppException(400, f"{where}.properties must not set {name} - the tool writes it")
    if isinstance(item, list):
        if not all(_scalar(element) and element is not None for element in item):
            raise AppException(400, f"{where}.properties.{name} must be a list of scalars")
    elif not _scalar(item):
        raise AppException(400, f"{where}.properties.{name} must be a scalar or a list of scalars")


def _properties(value: Any, where: str) -> dict[str, Any]:
    """The properties of a node or a relationship to ingest: names that are identifiers, values
    that are scalars or lists of scalars; ``key`` and ``source`` are the tool's."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise AppException(400, f"{where}.properties must be a map")
    checked: dict[str, Any] = {}
    for name, item in value.items():
        _check_property(name, item, where)
        if item is not None:
            checked[name] = item
    return checked


def _key(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AppException(400, f"{where} must be a non-empty string")
    if len(value) > KEY_MAX_CHARS:
        raise AppException(400, f"{where} is longer than {KEY_MAX_CHARS} characters")
    return value


def _identifier(value: Any, where: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise AppException(
            400,
            f"{where} must be an identifier - letters, digits and underscore, starting with a letter",
        )
    return value


@dataclass(frozen=True)
class Ingest:
    """A validated ingest: the nodes grouped by label and the relationships by type, each as the
    rows a parameterized ``MERGE`` takes."""

    nodes: dict[str, list[dict[str, Any]]]
    relationships: dict[str, list[dict[str, Any]]]
    source: str | None
    node_count: int
    relationship_count: int

    @property
    def endpoint_keys(self) -> list[str]:
        keys: list[str] = []
        for rows in self.relationships.values():
            for row in rows:
                for key in (row["from"], row["to"]):
                    if key not in keys:
                        keys.append(key)
        return keys


def _plan_node(node: Any, where: str, seen_keys: set[str]) -> tuple[str, dict[str, Any]]:
    """One node of an ingest as its label and the row its ``MERGE`` takes; its key joins the keys
    seen, since a key names one node in a call."""
    if not isinstance(node, dict):
        raise AppException(400, f"{where} must be a map")
    unknown = sorted(str(k) for k in node if k not in ("key", "label", "properties"))
    if unknown:
        raise AppException(
            400,
            f"{where} does not take {', '.join(unknown)} - a node has key, label and properties",
        )
    key = _key(node.get("key"), f"{where}.key")
    label = _identifier(node.get("label"), f"{where}.label")
    if key in seen_keys:
        raise AppException(400, f"{where}.key {key!r} appears twice in this call")
    seen_keys.add(key)
    return label, {"key": key, "properties": _properties(node.get("properties"), where)}


def _plan_relationship(relationship: Any, where: str) -> tuple[str, dict[str, Any]]:
    """One relationship of an ingest as its type and the row its ``MERGE`` takes."""
    if not isinstance(relationship, dict):
        raise AppException(400, f"{where} must be a map")
    unknown = sorted(str(k) for k in relationship if k not in ("from", "to", "type", "properties"))
    if unknown:
        raise AppException(
            400,
            f"{where} does not take {', '.join(unknown)} - a relationship has from, to, type and "
            f"properties",
        )
    row = {
        "from": _key(relationship.get("from"), f"{where}.from"),
        "to": _key(relationship.get("to"), f"{where}.to"),
        "properties": _properties(relationship.get("properties"), where),
    }
    return _identifier(relationship.get("type"), f"{where}.type"), row


def plan_ingest(args: dict[str, Any], *, max_nodes: int) -> Ingest:
    """Validate an ingest and group it: labels and types must be identifiers, keys non-empty
    strings, properties scalars or lists of scalars, the counts inside the caps."""
    nodes = args.get("nodes") or []
    relationships = args.get("relationships") or []
    source = args.get("source")
    if not isinstance(nodes, list) or not isinstance(relationships, list):
        raise AppException(400, "nodes and relationships must be arrays")
    if source is not None and not isinstance(source, str):
        raise AppException(400, "source must be a string")
    if not nodes and not relationships:
        raise AppException(400, "nothing to ingest - give nodes, relationships or both")
    if len(nodes) > max_nodes:
        raise AppException(
            400,
            f"{len(nodes)} nodes is over the limit of {max_nodes} per call ({GRAPH_INGEST_MAX_NODES}) - "
            f"ingest in batches",
        )
    if len(relationships) > max_nodes * INGEST_RELATIONSHIPS_PER_NODE:
        raise AppException(
            400,
            f"{len(relationships)} relationships is over the limit of "
            f"{max_nodes * INGEST_RELATIONSHIPS_PER_NODE} per call - ingest in batches",
        )
    by_label: dict[str, list[dict[str, Any]]] = {}
    seen_keys: set[str] = set()
    for index, node in enumerate(nodes):
        label, row = _plan_node(node, f"nodes[{index}]", seen_keys)
        by_label.setdefault(label, []).append(row)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for index, relationship in enumerate(relationships):
        kind, row = _plan_relationship(relationship, f"relationships[{index}]")
        by_type.setdefault(kind, []).append(row)
    return Ingest(by_label, by_type, source, len(nodes), len(relationships))


def ingest_statements(plan: Ingest) -> list[tuple[str, dict[str, Any]]]:
    """The parameterized statements of an ingest, nodes first, then the relationships - one
    ``UNWIND ... MERGE`` per label and per type, every value a parameter, ``source`` stamped. Every
    node is matched through the ingest label, so the database finds it by the index on its key: a
    match on ``key`` without a label reads every node of the database."""
    stamp = ", n.source = $source" if plan.source is not None else ""
    statements: list[tuple[str, dict[str, Any]]] = []
    for label, rows in plan.nodes.items():
        statements.append(
            (
                (
                    f"UNWIND $rows AS row MERGE (n:`{INGEST_LABEL}`:`{label}` {{key: row.key}}) "
                    f"SET n += row.properties{stamp}"
                ),
                {"rows": rows, "source": plan.source},
            )
        )
    stamp = ", r.source = $source" if plan.source is not None else ""
    for kind, rows in plan.relationships.items():
        statements.append(
            (
                (
                    f"UNWIND $rows AS row MATCH (a:`{INGEST_LABEL}` {{key: row.from}}) "
                    f"MATCH (b:`{INGEST_LABEL}` {{key: row.to}}) "
                    f"MERGE (a)-[r:`{kind}`]->(b) SET r += row.properties{stamp}"
                ),
                {"rows": rows, "source": plan.source},
            )
        )
    return statements


ENDPOINTS_QUERY = (
    f"UNWIND $keys AS key OPTIONAL MATCH (n:`{INGEST_LABEL}` {{key: key}}) "
    "WITH key, n WHERE n IS NULL RETURN key"
)

# what prepares a graph for the ingest, once: is the constraint there; if not, the nodes written
# before the label existed take it, then the constraint is made. Neo4j's commands; a database that
# does not take them is matched by the label and left to its own index.
INGEST_CONSTRAINT_QUERY = (
    f"SHOW CONSTRAINTS YIELD name WHERE name = '{INGEST_CONSTRAINT}' RETURN name"
)
INGEST_LABEL_STATEMENT = (
    f"MATCH (n) WHERE n.key IS NOT NULL AND NOT n:`{INGEST_LABEL}` SET n:`{INGEST_LABEL}`"
)
INGEST_CONSTRAINT_STATEMENT = (
    f"CREATE CONSTRAINT `{INGEST_CONSTRAINT}` IF NOT EXISTS "
    f"FOR (n:`{INGEST_LABEL}`) REQUIRE n.key IS UNIQUE"
)
INGEST_DUPLICATES_QUERY = (
    f"MATCH (n:`{INGEST_LABEL}`) WITH n.key AS key, count(*) AS nodes WHERE nodes > 1 "
    "RETURN key, nodes"
)

# the schema procedures: Neo4j's, then Memgraph's under the same column names
NODE_PROPERTIES_QUERIES = (
    (
        "CALL db.schema.nodeTypeProperties() YIELD nodeLabels, propertyName, propertyTypes "
        "RETURN nodeLabels, propertyName, propertyTypes"
    ),
    (
        "CALL schema.node_type_properties() YIELD nodeLabels, propertyName, propertyTypes "
        "RETURN nodeLabels, propertyName, propertyTypes"
    ),
)
RELATIONSHIP_PROPERTIES_QUERIES = (
    (
        "CALL db.schema.relTypeProperties() YIELD relType, propertyName, propertyTypes "
        "RETURN relType, propertyName, propertyTypes"
    ),
    (
        "CALL schema.rel_type_properties() YIELD relType, propertyName, propertyTypes "
        "RETURN relType, propertyName, propertyTypes"
    ),
)
LABEL_COUNTS_QUERY = "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS count"
RELATIONSHIP_COUNTS_QUERY = "MATCH (a)-[r]->(b) RETURN type(r) AS type, labels(a) AS from, labels(b) AS to, count(*) AS count"


def _relationship_type_name(value: Any) -> str:
    """``:`KNOWS``` as Neo4j's procedure spells a type, or ``:KNOWS``, to ``KNOWS``."""
    return str(value).lstrip(":").strip("`")


async def _first_available(tx: Transaction, queries: tuple[str, ...]) -> Rows:
    """The rows of the first procedure the database knows; a procedure the database lacks is tried
    as the next one, any other failure is raised."""
    failure: BaseException | None = None
    for query in queries:
        try:
            return await tx.run(query)
        except Exception as exc:  # the driver's error tells a missing procedure from a failure
            text = str(exc).lower()
            code = str(getattr(exc, "code", "") or "")
            missing = "ProcedureNotFound" in code or (
                "procedure" in text
                and any(
                    hint in text
                    for hint in (
                        "no procedure",
                        "not found",
                        "no such",
                        "unknown",
                        "exist",
                        "not registered",
                    )
                )
            )
            if missing:
                failure = exc
                continue
            raise
    assert failure is not None
    raise failure


def _count_labels(rows: list[list[Any]]) -> dict[str, dict[str, Any]]:
    """The node labels by name, each with its count; the ingest label is the tool's own and is
    left out."""
    labels: dict[str, dict[str, Any]] = {}
    for label, count in rows:
        if label == INGEST_LABEL:
            continue
        labels[str(label)] = {"label": str(label), "count": int(count), "properties": []}
    return labels


def _add_node_properties(labels: dict[str, dict[str, Any]], rows: list[list[Any]]) -> None:
    """Add the nodes' property names and types to their labels; a label the counts did not carry
    joins with a count of 0."""
    for node_labels, name, types in rows:
        for label in node_labels or []:
            if label == INGEST_LABEL:
                continue
            entry = labels.setdefault(
                str(label), {"label": str(label), "count": 0, "properties": []}
            )
            if name is not None:
                entry["properties"].append(
                    {"name": str(name), "types": [str(t) for t in (types or [])]}
                )


def _add_end_labels(known: list[str], labels: Any) -> None:
    """Add the labels at one end of a relationship type to the ones known, each once and without
    the ingest label."""
    for label in labels or []:
        if label != INGEST_LABEL and str(label) not in known:
            known.append(str(label))


def _count_relationships(rows: list[list[Any]]) -> dict[str, dict[str, Any]]:
    """The relationship types by name, each with its count and the labels it connects."""
    kinds: dict[str, dict[str, Any]] = {}
    for kind, from_labels, to_labels, count in rows:
        entry = kinds.setdefault(
            str(kind),
            {"type": str(kind), "count": 0, "from": [], "to": [], "properties": []},
        )
        entry["count"] += int(count)
        _add_end_labels(entry["from"], from_labels)
        _add_end_labels(entry["to"], to_labels)
    return kinds


def _add_relationship_properties(kinds: dict[str, dict[str, Any]], rows: list[list[Any]]) -> None:
    """Add the relationships' property names and types to their types; a type the counts did not
    carry joins with a count of 0."""
    for kind, name, types in rows:
        entry = kinds.setdefault(
            _relationship_type_name(kind),
            {
                "type": _relationship_type_name(kind),
                "count": 0,
                "from": [],
                "to": [],
                "properties": [],
            },
        )
        if name is not None:
            entry["properties"].append(
                {"name": str(name), "types": [str(t) for t in (types or [])]}
            )


async def _read_schema(tx: Transaction) -> dict[str, Any]:
    """The schema inside one read transaction, in four statements - the labels with their counts,
    the nodes' properties, the relationship types with their counts and ends, the relationships'
    properties - each read into the result before the next is run, then sorted by name."""
    labels = _count_labels((await tx.run(LABEL_COUNTS_QUERY)).values)
    node_properties = await _first_available(tx, NODE_PROPERTIES_QUERIES)
    _add_node_properties(labels, node_properties.values)
    kinds = _count_relationships((await tx.run(RELATIONSHIP_COUNTS_QUERY)).values)
    relationship_properties = await _first_available(tx, RELATIONSHIP_PROPERTIES_QUERIES)
    _add_relationship_properties(kinds, relationship_properties.values)
    for entry in labels.values():
        entry["properties"].sort(key=lambda item: item["name"])
    for entry in kinds.values():
        entry["properties"].sort(key=lambda item: item["name"])
        entry["from"].sort()
        entry["to"].sort()
    return {
        "labels": [labels[name] for name in sorted(labels)],
        "relationship_types": [kinds[name] for name in sorted(kinds)],
    }


class GraphTools:
    """The four knowledge-graph tools over one database: the schema, a read-only query, a write
    and the structured ingest; the backend is the driver, or a fake in the tests."""

    def __init__(self, sandbox: GraphSandbox, backend: Any | None = None):
        self.sandbox = sandbox
        self.backend: Any = backend if backend is not None else Bolt(sandbox)
        self._ingest_prepared = False
        self._ingest_lock = asyncio.Lock()

    async def close(self) -> None:
        close = getattr(self.backend, "close", None)
        if close is not None:
            await close()

    async def _prepare_ingest(self) -> None:
        """Before the first ingest of this process: the graph has the constraint, or gets it. A
        failure leaves the graph unprepared, so the next ingest tries again."""
        if self._ingest_prepared:
            return
        async with self._ingest_lock:
            if self._ingest_prepared:
                return
            await self._ensure_ingest_constraint()
            self._ingest_prepared = True

    async def _ensure_ingest_constraint(self) -> None:
        async def present(tx: Transaction) -> bool:
            return bool((await tx.run(INGEST_CONSTRAINT_QUERY, limit=1)).values)

        async def label(tx: Transaction) -> int:
            rows = await tx.run(INGEST_LABEL_STATEMENT)
            return int((rows.counters or {}).get("labels_added", 0))

        async def constrain(tx: Transaction) -> None:
            await tx.run(INGEST_CONSTRAINT_STATEMENT)

        try:
            constraint: bool | None = await self.backend.execute(present, write=False)
        except Exception as exc:
            if not _other_dialect(exc):
                raise self._failed(exc) from exc
            constraint = None
        if constraint:
            return
        # the nodes of a graph written before the label existed: without it a merge would not find
        # them and would write each a second time
        try:
            labelled = await self._run(label, write=True)
        except AppException as exc:
            if exc.status != 408:
                raise
            raise AppException(
                408,
                f"labelling the nodes written before the label {INGEST_LABEL} existed did not "
                f"finish within {self.sandbox.timeout_ms} ms and nothing was ingested - an "
                f"administrator runs it once, in batches on a large graph: {INGEST_LABEL_STATEMENT}",
            ) from exc
        if constraint is None:
            log.warning(
                "graph.ingest - this database does not take Neo4j's constraint commands: nodes are "
                "matched by the label %s, and the index on its key is the installation's to create",
                INGEST_LABEL,
            )
            return
        try:
            await self.backend.execute(constrain, write=True)
        except Exception as exc:
            code = str(getattr(exc, "code", "") or "")
            if "ConstraintCreationFailed" in code:
                raise AppException(
                    409,
                    f"the graph holds a key on more than one node, so the uniqueness constraint "
                    f"on (:{INGEST_LABEL} {{key}}) cannot be created and nothing was ingested - "
                    f"list them with: {INGEST_DUPLICATES_QUERY}",
                ) from exc
            if ".Security." in code:
                raise AppException(
                    503,
                    f"this process may not create the constraint the ingest needs - an "
                    f"administrator runs it once: {INGEST_CONSTRAINT_STATEMENT}",
                ) from exc
            raise self._failed(exc) from exc
        log.info(
            "graph.ingest prepared the graph - %d node(s) took the label %s, constraint %s created",
            labelled,
            INGEST_LABEL,
            INGEST_CONSTRAINT,
        )

    def _failed(self, exc: BaseException) -> AppException:
        error = graph_error(exc, timeout_ms=self.sandbox.timeout_ms)
        if error.status >= 500 or error.status == 408:
            log.warning("graph tool failed - %s (%d)", type(exc).__name__, error.status)
        return error

    async def _run(self, work: Work, *, write: bool) -> Any:
        try:
            return await self.backend.execute(work, write=write)
        except Exception as exc:  # every failure becomes the tool's status, by type
            raise self._failed(exc) from exc

    @staticmethod
    def _parameters(args: dict[str, Any]) -> dict[str, Any]:
        parameters = args.get("parameters")
        if parameters is None:
            return {}
        if not isinstance(parameters, dict):
            raise AppException(400, "parameters must be a map of names to values")
        return {str(key): value for key, value in parameters.items()}

    async def schema(self, _headers: dict[str, str], body: Body) -> Any:
        _arguments(body, GRAPH_SCHEMA_ROW)
        result = await self._run(_read_schema, write=False)
        log.info(
            "graph.schema 200 %d labels, %d relationship types",
            len(result["labels"]),
            len(result["relationship_types"]),
        )
        return result

    async def query(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, GRAPH_QUERY_ROW)
        query = _string(args, "query").strip()
        if not query:
            raise AppException(400, "query must not be empty")
        parameters = self._parameters(args)
        clause = write_clause(query)
        if clause is not None:
            raise AppException(
                400,
                f"query carries {clause}, a write clause - graph_query is read-only; "
                f"graph_write or graph_ingest writes",
            )
        limit = self.sandbox.max_rows

        async def work(tx: Transaction) -> Rows:
            return await tx.run(query, parameters, limit=limit)

        rows: Rows = await self._run(work, write=False)
        log.info("graph.query 200 %d rows%s", len(rows.values), _CUT_MARK if rows.truncated else "")
        return {
            "columns": rows.columns,
            "rows": [[render_value(v) for v in row] for row in rows.values],
            "truncated": rows.truncated,
        }

    async def write(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, GRAPH_WRITE_ROW)
        query = _string(args, "query").strip()
        if not query:
            raise AppException(400, "query must not be empty")
        parameters = self._parameters(args)
        if not self.sandbox.delete:
            clause = delete_clause(query)
            if clause is not None:
                raise AppException(
                    400,
                    f"query carries {clause} - deletion is not allowed on this graph ({GRAPH_DELETE})",
                )
        limit = self.sandbox.max_rows

        async def work(tx: Transaction) -> Rows:
            return await tx.run(query, parameters, limit=limit)

        rows: Rows = await self._run(work, write=True)
        counters = {name: int((rows.counters or {}).get(name, 0)) for name in COUNTER_NAMES}
        log.info(
            "graph.write 200 %s",
            ", ".join(f"{k}={v}" for k, v in counters.items() if v) or "no change",
        )
        return {
            "counters": counters,
            "columns": rows.columns,
            "rows": [[render_value(v) for v in row] for row in rows.values],
            "truncated": rows.truncated,
        }

    async def ingest(self, _headers: dict[str, str], body: Body) -> Any:
        args = _arguments(body, GRAPH_INGEST_ROW)
        plan = plan_ingest(args, max_nodes=self.sandbox.ingest_max_nodes)
        statements = ingest_statements(plan)
        node_statements = len(plan.nodes)
        endpoints = plan.endpoint_keys
        await self._prepare_ingest()

        async def work(tx: Transaction) -> dict[str, int]:
            for query, parameters in statements[:node_statements]:
                await tx.run(query, parameters)
            if endpoints:
                missing = await tx.run(ENDPOINTS_QUERY, {"keys": endpoints}, limit=20)
                if missing.values:
                    names = ", ".join(str(row[0]) for row in missing.values)
                    raise AppException(
                        400,
                        f"relationship endpoints not found in the graph or in this call: {names}",
                    )
            for query, parameters in statements[node_statements:]:
                await tx.run(query, parameters)
            return {"nodes": plan.node_count, "relationships": plan.relationship_count}

        result = await self._run(work, write=True)
        log.info(
            "graph.ingest 200 %d nodes, %d relationships", result["nodes"], result["relationships"]
        )
        return result


# --- the clock ----------------------------------------------------------------------------------


async def time_now(  # NOSONAR - async by contract: the platform awaits a registered coroutine
    _headers: dict[str, str], body: Body
) -> Any:
    args = _arguments(body, TIME_NOW_ROW)
    name = _string(args, "timezone", default="UTC").strip() or "UTC"
    if name.upper() == "UTC":
        zone: Any = UTC
        name = "UTC"
    else:
        try:
            zone = ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise AppException(
                400, f"{name} is not a time zone - an IANA name such as Europe/Berlin"
            ) from exc
    now = datetime.now(UTC)
    local = now.astimezone(zone)
    offset = local.strftime("%z")
    return {
        "utc": iso_utc(now),
        "local": local.replace(microsecond=0).isoformat(),
        "timezone": name,
        "offset": f"{offset[:3]}:{offset[3:]}" if offset else "+00:00",
        "weekday": local.strftime("%A"),
        "epoch_ms": int(now.timestamp() * 1000),
    }


# --- the application: register what is configured, before the first request ------------------


class AgentTools:
    """The built-in tools of this process: the sandboxes read from the configuration at boot and
    the routes registered for the tools whose sandbox is set."""

    def __init__(self, registry: FunctionRegistry | None = None):
        self.registry = registry or default_registry
        self.files: FileTools | None = None
        self.web: WebTools | None = None
        self.graph: GraphTools | None = None
        self.registered: list[str] = []

    def _register(self, route: str, handler: Any) -> None:
        self.registry.register(route, handler, instances=INSTANCES)
        self.registered.append(route)

    def _register_file_tools(self) -> None:
        """The file tools, when the workspace is configured - ``file.extract`` among them only
        with the documents extra."""
        file_sandbox = load_file_sandbox()
        if file_sandbox is None:
            log.info("File tools not registered - %s is not set", FILE_ROOT)
            return
        self.files = FileTools(file_sandbox)
        for route, handler in (
            ("file.read", self.files.read),
            ("file.write", self.files.write),
            ("file.list", self.files.list),
            ("file.search", self.files.search),
        ):
            self._register(route, handler)
        if documents_available():
            self._register(_FILE_EXTRACT_ROUTE, self.files.extract)
        else:
            log.info("file.extract not registered - %s", DOCUMENTS_EXTRA)
        log.info("File tools registered - workspace %s", file_sandbox.root)

    async def _register_web_tools(self) -> None:
        """The web tools, when the allowlist is configured, over one HTTP client opened here."""
        web_sandbox = load_web_sandbox()
        if web_sandbox is None:
            log.info("Web tools not registered - %s is empty", WEB_ALLOW)
            return
        self.web = WebTools(web_sandbox)
        await self.web.open()
        self._register("web.fetch", self.web.web_fetch)
        self._register("web.crawl", self.web.web_crawl)
        log.info(
            "Web tools registered - %d allowed site pattern(s)%s",
            len(web_sandbox.rules),
            ", private addresses allowed" if web_sandbox.allow_private else "",
        )

    async def _register_graph_tools(self) -> None:
        """The graph tools, when the database is configured - the two that write only when writes
        are allowed; a database that does not answer yet is no reason to stop the boot."""
        graph_sandbox = load_graph_sandbox()
        if graph_sandbox is None:
            log.info("Graph tools not registered - %s is not set", GRAPH_URI)
            return
        self.graph = GraphTools(graph_sandbox)
        self._register("graph.schema", self.graph.schema)
        self._register("graph.query", self.graph.query)
        if graph_sandbox.write:
            self._register(_GRAPH_WRITE_ROUTE, self.graph.write)
            self._register(_GRAPH_INGEST_ROUTE, self.graph.ingest)
        else:
            log.info("graph.write and graph.ingest not registered - %s is false", GRAPH_WRITE)
        try:
            await self.graph.backend.verify()
            log.info(
                "Graph tools registered - %s%s%s",
                graph_sandbox.address,
                ", writes allowed" if graph_sandbox.write else "",
                ", deletion allowed" if graph_sandbox.delete else "",
            )
        # logged, not fatal
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Graph tools registered - %s does not answer yet (%s); calls fail until it does",
                graph_sandbox.address,
                type(exc).__name__,
            )

    async def boot(self) -> None:
        """Read the sandboxes and register the tools - inside the serving loop, before the first
        request; a configuration failure stops the application by name."""
        try:
            self._register_file_tools()
            await self._register_web_tools()
            await self._register_graph_tools()
            if _bool_setting(TIME_ENABLED, True):
                self._register("time.now", time_now)
            else:
                log.info("time.now not registered - %s is false", TIME_ENABLED)
            log.info("Built-in tools ready - %s", ", ".join(self.registered) or "none registered")
        except ToolsError as exc:
            log.error("Built-in tools cannot start - %s", exc)
            await self.shutdown()
            raise SystemExit(1) from exc

    async def shutdown(self) -> None:
        if self.web is not None:
            await self.web.close()
        if self.graph is not None:
            await self.graph.close()


agent_tools = AgentTools()


@preload(route="tools.health", instances=5, private=True)
async def tools_health(headers: dict[str, str], _body: Body) -> Any:
    """Health check speaking the engines' interface contract (type=info / type=health): which
    tools are registered and the sandboxes they run in."""
    if headers.get("type") == "info":
        files = agent_tools.files
        web = agent_tools.web
        return {
            "service": "agent.tools",
            "href": "http://127.0.0.1",
            "tools": list(agent_tools.registered),
            "workspace": str(files.root) if files is not None else None,
            "allowed_sites": [str(rule) for rule in web.sandbox.rules] if web is not None else [],
            "graph": agent_tools.graph.sandbox.address if agent_tools.graph is not None else None,
        }
    return "agent.tools is running fine"


# --- describe: the rows and what registers under this configuration ------------------------------


def _file_tools_state() -> str:
    try:
        files = load_file_sandbox()
        return (
            f"registers (workspace {files.root})"
            if files
            else f"NOT registered ({FILE_ROOT} is not set)"
        )
    except ToolsError as exc:
        return f"NOT registered ({exc})"


def _web_tools_state() -> str:
    try:
        web = load_web_sandbox()
        return (
            f"registers ({len(web.rules)} allowed site pattern(s))"
            if web
            else f"NOT registered ({WEB_ALLOW} is empty)"
        )
    except ToolsError as exc:
        return f"NOT registered ({exc})"


def _clock_state() -> str:
    try:
        return (
            "registers"
            if _bool_setting(TIME_ENABLED, True)
            else f"NOT registered ({TIME_ENABLED} is false)"
        )
    except ToolsError as exc:
        return f"NOT registered ({exc})"


def _graph_tools_states() -> tuple[str, str]:
    """The state of the graph tools that read and of the ones that write."""
    try:
        graph = load_graph_sandbox()
        if graph is None:
            read_state = write_state = f"NOT registered ({GRAPH_URI} is not set)"
        else:
            read_state = f"registers ({graph.address})"
            write_state = read_state if graph.write else f"NOT registered ({GRAPH_WRITE} is false)"
    except ToolsError as exc:
        read_state = write_state = f"NOT registered ({exc})"
    return read_state, write_state


def _states() -> dict[str, str]:
    """For each route, whether it registers under the current configuration, and why not."""
    states: dict[str, str] = {}
    file_state = _file_tools_state()
    web_state = _web_tools_state()
    time_state = _clock_state()
    read_state, write_state = _graph_tools_states()
    extract_state = file_state
    if file_state.startswith("registers") and not documents_available():
        extract_state = f"NOT registered ({DOCUMENTS_EXTRA})"
    for route in ROW_BY_ROUTE:
        group = route.split(".", 1)[0]
        if route == _FILE_EXTRACT_ROUTE:
            states[route] = extract_state
        elif route in (_GRAPH_WRITE_ROUTE, _GRAPH_INGEST_ROUTE):
            states[route] = write_state
        elif group == "graph":
            states[route] = read_state
        else:
            states[route] = {"file": file_state, "web": web_state, "time": time_state}[group]
    return states


def describe(names: list[str]) -> int:
    """Print every catalog row (or the ones named, by name or route) as the JSON a catalog node
    takes, each with whether it registers under the current configuration."""
    wanted = [row for row in ROWS if not names or row["name"] in names or row["route"] in names]
    known = {row["name"] for row in ROWS} | set(ROW_BY_ROUTE)
    missing = sorted(set(names) - known)
    if missing:
        print(
            f"Unknown tool(s): {', '.join(missing)} - the tools are {', '.join(r['name'] for r in ROWS)}",
            file=sys.stderr,
        )
        return 1
    states = _states()
    print(
        f"# {len(wanted)} built-in tool(s) - the catalog rows a graph copies, and what registers here"
    )
    for row in wanted:
        print(f"\n## {row['route']} ({row['name']}) - {states[row['route']]}")
        print(row_json(row), end="")
    return 0


def _attach() -> None:
    platform.on_startup(agent_tools.boot)
    platform.on_cleanup(agent_tools.shutdown)


def _main(argv: list[str]) -> int:
    # -Dkey=value arguments belong to the configuration, which reads them from sys.argv itself
    words = [a for a in argv if not a.startswith("-D")]
    if words and words[0] == "describe":
        return describe(words[1:])
    _attach()
    platform.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
else:
    # loaded by mercury-serve: the tools register inside the serving loop, before the first request
    _attach()
