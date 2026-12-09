"""
Minimalist logging, presentation-consistent with the Mercury engines.

Polyglot installations aggregate logs from every runtime in one place, so the
line format matches the Java reference engine's log4j2 pattern::

    %d{yyyy-MM-dd HH:mm:ss.SSS} %-5level %logger:%line - %msg

Example::

    2026-08-22 10:15:30.123 INFO  my_app:42 - Function hello.python loaded

- The level comes from the ``LOG_LEVEL`` environment variable when set
  (mirroring the engines), else the ``log.level`` configuration key,
  else INFO.
- ``log.format`` carries the engines' three presentations: ``text``
  (default), ``json`` (pretty-printed) and ``compact`` (the same object on a
  single line - JSONL - for log aggregators). A JSON line carries ``time``,
  ``level``, ``source`` (the emitting logger and line, ``name:line``, under
  the label the Java engine's JSON layout uses) and ``message``; inside a
  traced request, the JSON presentations add the application log ``context``
  block (the engines' app-log-context feature - see
  :mod:`mercury_composable.log_context`).
- A traced function's record is written whatever the level says: the
  ``distributed.tracing`` logger has the level INFO of its own. The record
  passes through the logger and its handler, as every line does.
- :func:`mask_url` is the rule for a URL in a line or a trace annotation: no
  user id, no password, no query string, no fragment.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable
from typing import Protocol, TypeAlias, overload

from .config import app_config

# the logger of the distributed-trace records - the name the engines use
TRACE_RECORD_LOGGER = "distributed.tracing"


# what a filter answers. Python 3.11 reads the answer as true or false; from Python 3.12 on a
# filter may also answer with a record, which is then written in the place of the one it was given
if sys.version_info >= (3, 12):
    _FilterAnswer: TypeAlias = bool | logging.LogRecord
else:
    _FilterAnswer: TypeAlias = bool


class _SupportsFilter(Protocol):
    def filter(self, record: logging.LogRecord, /) -> _FilterAnswer: ...


# a filter of the pack's handler: the kinds that the standard library of the running Python takes
LogFilter: TypeAlias = (logging.Filter | Callable[[logging.LogRecord], _FilterAnswer]
                        | _SupportsFilter)

_configured = False
_handler: logging.Handler | None = None
_filters: list[LogFilter] = []
_SCHEME_END = "://"
_MASKED = "***"


def _user_information(text: str) -> tuple[int, int]:
    """Where the user information of a URL lies: the start of its authority and the last ``@``
    inside it, or ``(-1, -1)`` when the text has none. The authority is what follows the first
    ``://``, up to the first ``/``, ``?`` or ``#``, or the end of the text."""
    scheme = text.find(_SCHEME_END)
    if scheme == -1:
        return -1, -1
    authority = scheme + len(_SCHEME_END)
    end = len(text)
    for mark in "/?#":
        found = text.find(mark, authority, end)
        if found != -1:
            end = found
    at = text.rfind("@", authority, end)
    return (-1, -1) if at == -1 else (authority, at)


def holds_user_information(url: str) -> bool:
    """True when the authority of a URL holds a user id or a password."""
    return _user_information(url)[1] != -1


@overload
def mask_url(url: str) -> str: ...
@overload
def mask_url(url: None) -> None: ...


def mask_url(url: str | None) -> str | None:
    """Prepare a URL for a log line or a trace annotation: a user id and a password are written
    as ``***``, and the query string and the fragment are left out.

    The rule works on the text and not through a URL parser, so a ``redis://``, ``mongodb://`` or
    ``jdbc:`` URL is read as an ``https://`` one is. When the text holds ``://``, its authority is
    what follows the first ``://``, up to the first ``/``, ``?`` or ``#``, or the end of the text;
    when the authority holds an ``@``, the part of the authority before its last ``@`` becomes
    ``***``. Then the text is cut at its first ``?`` or ``#``. No text is returned as it is.

    A best effort, with declared limits: a path is written as it is, and a password that holds an
    unencoded ``/``, ``?`` or ``#`` ends the authority early, for this rule as for the client that
    is given the URL. The request itself is never changed: the rule is for what is written.
    The same rule and the same vector file in the Java and Rust engines and the Node.js pack.
    """
    if not url:
        return url
    cuts = [at for at in (url.find("?"), url.find("#")) if at != -1]
    text = url[:min(cuts)] if cuts else url
    authority, at = _user_information(text)
    return text if at == -1 else text[:authority] + _MASKED + text[at:]


def _message_of(record: logging.LogRecord) -> str | dict:
    """A structured (dict) message stays structural in the JSON presentations
    and renders as compact JSON in text mode - used by the distributed-trace
    dataset records, which stdout log-ingest agents parse."""
    if isinstance(record.msg, dict) and not record.args:
        return record.msg
    return record.getMessage()


class EngineTextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created))
        ms = int(record.msecs)
        level = f"{record.levelname:<5}"
        message = _message_of(record)
        if isinstance(message, dict):
            message = json.dumps(message, ensure_ascii=False)
        line = f"{ts}.{ms:03d} {level} {record.name}:{record.lineno} - {message}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class EngineJsonFormatter(logging.Formatter):
    """Engine JSON presentations: json = pretty-printed, compact = one line (JSONL)."""

    def __init__(self, *, compact: bool = False):
        super().__init__()
        self._indent = None if compact else 2

    def format(self, record: logging.LogRecord) -> str:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created))
        entry = {
            "time": f"{ts}.{int(record.msecs):03d}",
            "level": record.levelname,
            "source": f"{record.name}:{record.lineno}",
            "message": _message_of(record),
        }
        # late imports to avoid a cycle (this module bootstraps logging)
        from .log_context import log_context_config
        from .trace import get_trace

        # the application log context (the engines' app-log-context feature):
        # a "context" block on every structured line inside a traced request,
        # correlating app logs with the distributed-trace telemetry stream
        info = get_trace()
        if info and info.trace_id:
            context_config = log_context_config()
            if context_config.enabled:
                entry["context"] = context_config.render(info)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, indent=self._indent)


def _setup() -> None:
    global _configured, _handler
    if _configured:
        return
    config = app_config()
    level_name = os.environ.get("LOG_LEVEL") or str(config.get("log.level", "INFO"))
    log_format = str(config.get("log.format", "text")).lower()
    handler = logging.StreamHandler(sys.stdout)
    if log_format in ("json", "compact"):
        handler.setFormatter(EngineJsonFormatter(compact=log_format == "compact"))
    else:
        handler.setFormatter(EngineTextFormatter())
    # the filters that an application added stay when logging is set up again
    for added in _filters:
        handler.addFilter(added)
    _handler = handler
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level_name.upper(), logging.INFO))
    # a logger's own level decides before the root's: the trace record is written whatever
    # the configured level says, and it still passes through this handler and its filters
    logging.getLogger(TRACE_RECORD_LOGGER).setLevel(logging.INFO)
    _configured = True


def get_logger(name: str | None = None) -> logging.Logger:
    """A logger writing engine-consistent log lines."""
    _setup()
    return logging.getLogger(name or "mercury")


def pack_handler() -> logging.Handler:
    """The handler that the pack installs on the root logger. Every line of the application
    passes through it, the trace records included."""
    _setup()
    assert _handler is not None
    return _handler


def add_log_filter(log_filter: LogFilter) -> None:
    """Add a filter to the pack's handler - the hook for an application that reads, changes or
    drops a line before it is written, such as the ``log-masking`` extension. The filter is a
    ``logging.Filter`` or a callable that takes the record, as the standard library defines
    one; it runs for every line, so it is the application's to keep light. It sees a record
    before the formatter does: the ``context`` block of the JSON formats is added after it.
    A filter changes the record it is given and answers true. A record that a filter returns
    in its place is written from Python 3.12 on; Python 3.11 reads such an answer as true and
    writes the record it had."""
    handler = pack_handler()
    if log_filter not in _filters:
        _filters.append(log_filter)
    handler.addFilter(log_filter)


def remove_log_filter(log_filter: LogFilter) -> None:
    """Take a filter off the pack's handler."""
    if log_filter in _filters:
        _filters.remove(log_filter)
    if _handler is not None:
        _handler.removeFilter(log_filter)
