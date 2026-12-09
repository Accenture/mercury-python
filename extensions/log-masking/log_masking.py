"""
Log masking - an elective filter for the pack's logger.

It applies the rules of a ``log-masking.yaml`` file to a line before the pack's handler writes
it: to a line's message, to each text value of a structured message such as a trace record, and
to the text of an attached exception and of its causes. The Python twin of the Java engine's
``extensions/log-masking`` and of the Rust engine's ``mercury-log-masking`` crate, with the same
rule file (RFC-0019 in mercury-composable).

Adopt it in an application: copy this file next to the application file and a rule file into
its ``resources`` folder, and call :func:`install` before the application's functions load::

    import log_masking

    log_masking.install()

Nothing is filtered until an application does so. The module is a best effort that an
installation chooses, extends or replaces: it masks what its rules match and nothing else, and
the rules are the installation's - ``sample/log-masking.yaml`` is a sample to start from.

What it does not reach: the ``context`` block of the JSON formats, which the formatter adds
after the filter; the frames of a stack trace; a line that a library prints without the logger;
the trace export of the OpenTelemetry forwarder and the transcript audit store, which do not
pass through the logger.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from typing import Any, cast

import yaml

from mercury_composable import add_log_filter, app_config, get_logger
from mercury_composable.config import load_yaml
from mercury_composable.log import remove_log_filter

log = get_logger(__name__)

# where the rule file is read from when the application names no other place: the resources
# folder next to the application file
DEFAULT_LOCATION = "classpath:/log-masking.yaml"
# the bound on the text a pattern runs against when the rule file gives none
DEFAULT_MAX_LENGTH = 8192

_DEFAULT_REPLACEMENT = "***"
_PREFIX = "log-masking: "
_CLASSPATH = "classpath:"
_FILEPATH = "file:"
_MASKING = "masking"
_MAX_LENGTH = "max.length"
_RULES = "rules"
_NAME = "name"
_PATTERN = "pattern"
_REPLACEMENT = "replacement"
_IGNORE_CASE = "ignore.case"
_SECTION_KEYS = (_MAX_LENGTH, _RULES)
_RULE_KEYS = (_NAME, _PATTERN, _REPLACEMENT, _IGNORE_CASE)
_MAX_DEPTH = 64
_DEPTH_MARK = f"[log-masking: nested deeper than {_MAX_DEPTH} levels]"
_UNREAD_MARK = "[log-masking: this line could not be read]"
# the largest bound: what the other runtimes hold in a signed 32-bit integer
_MAX_BOUND = 2147483647
# how far a chain of causes is followed
_MAX_CAUSES = 16


class MaskingError(ValueError):
    """A rule file that cannot be used. Its text names the key at fault."""


class _Rule:
    """One rule: what its pattern matches - or its first group only - becomes the replacement."""

    __slots__ = ("grouped", "name", "pattern", "replacement")

    def __init__(self, name: str, pattern: re.Pattern[str], replacement: str) -> None:
        self.name = name
        self.pattern = pattern
        self.replacement = replacement
        self.grouped = pattern.groups > 0

    def apply(self, text: str) -> str:
        written: list[str] = []
        last = 0
        for match in self.pattern.finditer(text):
            start, end = match.span(1) if self.grouped else match.span()
            # the group took no part in this match, or the span holds no characters
            if start < last or start == end:
                continue
            written.append(text[last:start])
            written.append(self.replacement)
            last = end
        if not written:
            return text
        written.append(text[last:])
        return "".join(written)

    def __repr__(self) -> str:
        ignore_case = bool(self.pattern.flags & re.IGNORECASE)
        return f"{self.name}|{self.pattern.pattern}|{_IGNORE_CASE}={ignore_case}|{self.replacement}"


class MaskingRules:
    """The rules of a ``log-masking.yaml`` file, and what they do to a text and to a structured
    message.

    A rule replaces what its pattern matches or, when the pattern has a capture group, its first
    group only, so that a rule can keep a name and mask its value. A match in which that group
    took no part, and a span of no characters, are left as they are. The replacement is a literal
    text. The rules are applied in the file's order, each to the result of the one before.

    A text of more than ``max.length`` characters is cut at that length before the rules read
    it, and a mark follows what is written: what the rules did not read is not written as if they
    had.
    """

    def __init__(self, rules: list[_Rule], max_length: int) -> None:
        self._rules = tuple(rules)
        self.max_length = max_length
        self._cut_mark = f" [log-masking: cut at {max_length} characters]"

    @classmethod
    def load(cls, location: str | None = None) -> MaskingRules:
        """Read a rule file: ``classpath:`` is the ``resources`` folder next to the application
        file, ``file:`` a path. Raises :class:`MaskingError` when the file is not there, is not a
        YAML document, or holds a rule that cannot be used."""
        place = (location or "").strip() or DEFAULT_LOCATION
        origin = f"{_PREFIX}{place}: "
        text = _read(place, origin)
        try:
            document = load_yaml(text)
        except yaml.MarkedYAMLError as exc:
            line = exc.problem_mark.line + 1 if exc.problem_mark is not None else 0
            raise MaskingError(f"{origin}the rule file is not a YAML document - {exc.problem} "
                               f"(line {line})") from None
        except yaml.YAMLError as exc:
            raise MaskingError(f"{origin}the rule file cannot be read - {exc}") from None
        return _parse(document, origin)

    @classmethod
    def of(cls, file: Mapping[str, Any]) -> MaskingRules:
        """The rules from the content of a rule file: a map that holds the ``masking`` section."""
        return _parse(file, _PREFIX)

    def mask(self, text: str) -> str:
        """Apply the rules to a text - a line's message, a text value of a structured message or
        the text of an exception. The same object comes back when no rule changed it."""
        if not text:
            return text
        cut = len(text) > self.max_length
        current = text[:self.max_length] if cut else text
        for rule in self._rules:
            current = rule.apply(current)
        return current + self._cut_mark if cut else current

    def mask_values(self, message: Any) -> Any:
        """Apply the rules to the text values of a structured message, at any depth. The keys,
        and the values that are no text, map or list, are left as they are. The same object
        comes back when no rule changed a value, and a copy otherwise: the message that the
        application logged is never changed."""
        return self._value(message, 0)

    def _value(self, value: Any, depth: int) -> Any:
        if isinstance(value, str):
            return self.mask(value)
        if isinstance(value, Mapping):
            return _DEPTH_MARK if depth >= _MAX_DEPTH else self._map(value, depth)
        if isinstance(value, (list, tuple)):
            return _DEPTH_MARK if depth >= _MAX_DEPTH else self._list(value, depth)
        return value

    def _map(self, value: Mapping[Any, Any], depth: int) -> Any:
        changed: dict[Any, Any] = {}
        for key, before in value.items():
            after = self._value(before, depth + 1)
            if after is not before:
                changed[key] = after
        if not changed:
            return value
        copy = dict(value)
        copy.update(changed)
        return copy

    def _list(self, value: list[Any] | tuple[Any, ...], depth: int) -> Any:
        written = [self._value(before, depth + 1) for before in value]
        if all(after is before for after, before in zip(written, value, strict=True)):
            return value
        return written

    def __len__(self) -> int:
        return len(self._rules)

    def __repr__(self) -> str:
        """The rules as they were read, on one line: two sets of rules are the same when this is."""
        return f"{_MAX_LENGTH}={self.max_length}; {_RULES}={list(self._rules)}"


def _path_of(place: str) -> str | None:
    """The file a location names, or None when the application file is unknown."""
    if place.startswith(_CLASSPATH):
        resources = app_config().resources_dir
        if resources is None:
            return None
        return os.path.join(resources, place[len(_CLASSPATH):].lstrip("/"))
    value = place.removeprefix(_FILEPATH)
    if os.path.isabs(value):
        return value
    app_dir = app_config().app_dir
    return None if app_dir is None else os.path.join(app_dir, value)


def _read(place: str, origin: str) -> str:
    path = _path_of(place)
    if path is None or not os.path.isfile(path):
        raise MaskingError(f"{origin}the rule file was not found")
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except UnicodeDecodeError:
        raise MaskingError(f"{origin}the rule file cannot be read - it is not UTF-8 text") from None
    except OSError as exc:
        raise MaskingError(f"{origin}the rule file cannot be read - "
                           f"{exc.strerror or type(exc).__name__}") from None


def _parse(document: Any, origin: str) -> MaskingRules:
    section = document.get(_MASKING) if isinstance(document, Mapping) else None
    if not isinstance(section, Mapping):
        raise MaskingError(f"{origin}'{_MASKING}' is missing: the section that holds the rules")
    _refuse_other_keys(section, _SECTION_KEYS, f"{origin}'{_MASKING}")
    max_length = _max_length_of(section.get(_MAX_LENGTH), origin)
    entries = section.get(_RULES)
    if not isinstance(entries, list) or not entries:
        raise MaskingError(f"{origin}'{_MASKING}.{_RULES}' must hold at least one rule")
    rules = [_rule_of(entry, f"'{_MASKING}.{_RULES}[{at}]", origin)
             for at, entry in enumerate(entries)]
    return MaskingRules(rules, max_length)


def _refuse_other_keys(holder: Mapping[Any, Any], known: tuple[str, ...], quoted_parent: str) -> None:
    """A key that is not one of the file's is refused: a rule option with a slip in its name
    would do nothing."""
    for key in holder:
        if str(key) not in known:
            raise MaskingError(f"{quoted_parent}.{key}' is not a key of this file - the keys "
                               f"here are {', '.join(known)}")


def _max_length_of(value: Any, origin: str) -> int:
    if value is None:
        return DEFAULT_MAX_LENGTH
    # a boolean is an integer in Python, and it is no number here
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value == value // 1 and 1 <= value <= _MAX_BOUND):
        return int(value)
    raise MaskingError(f"{origin}'{_MASKING}.{_MAX_LENGTH}' must be a whole number of 1 or more")


def _rule_of(entry: Any, key: str, origin: str) -> _Rule:
    # key is the quoted key without its closing quote, so that a key of the rule can follow it
    if not isinstance(entry, Mapping):
        raise MaskingError(f"{origin}{key}' is not a rule - a rule has a name and a pattern")
    _refuse_other_keys(entry, _RULE_KEYS, origin + key)
    name = entry.get(_NAME)
    if not isinstance(name, str) or not name.strip():
        raise MaskingError(f"{origin}{key}' has no name")
    named = f" ({name})"
    pattern = entry.get(_PATTERN)
    if not isinstance(pattern, str) or not pattern:
        raise MaskingError(f"{origin}{key}'{named} has no pattern")
    replacement = entry.get(_REPLACEMENT)
    if replacement is not None and not isinstance(replacement, str):
        raise MaskingError(f"{origin}{key}.{_REPLACEMENT}'{named} must be a text")
    ignore_case = entry.get(_IGNORE_CASE)
    if ignore_case is not None and not isinstance(ignore_case, bool):
        raise MaskingError(f"{origin}{key}.{_IGNORE_CASE}'{named} must be true or false")
    try:
        compiled = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        where = "" if exc.pos is None else f" near index {exc.pos}"
        raise MaskingError(f"{origin}{key}'{named} has a pattern that does not compile - "
                           f"{exc.msg}{where}") from None
    except (RecursionError, OverflowError) as exc:
        raise MaskingError(f"{origin}{key}'{named} has a pattern that does not compile - "
                           f"{type(exc).__name__}") from None
    return _Rule(name, compiled, _DEFAULT_REPLACEMENT if replacement is None else replacement)


# ---- the filter -------------------------------------------------------------------------------

_STAND_INS: dict[tuple[str, str], type[Exception]] = {}


def _stand_in_class(kind: type[BaseException]) -> type[Exception]:
    """A class that prints under the name of an exception's own class."""
    key = (kind.__module__, kind.__qualname__)
    found = _STAND_INS.get(key)
    if found is None:
        found = cast("type[Exception]", type(
            kind.__name__, (Exception,),
            {"__module__": kind.__module__, "__qualname__": kind.__qualname__}))
        _STAND_INS[key] = found
    return found


class MaskingFilter(logging.Filter):
    """The rules as a filter of the pack's handler. A record's message is masked after its
    arguments are formatted; a structured message keeps its shape; an exception whose text a
    rule changes is written through a stand-in that prints under the exception's own class name,
    with the masked text and the same frames. The application's own map and exception are never
    changed, and a record that no rule changes is left as it was."""

    def __init__(self, rules: MaskingRules) -> None:
        super().__init__()
        self.rules = rules

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._mask(record)
        # a line that is logged must not fail the code that logs it, and what the rules could
        # not read is not written
        except Exception:  # noqa: BLE001
            record.msg = _UNREAD_MARK
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True

    def _mask(self, record: logging.LogRecord) -> None:
        if isinstance(record.msg, dict) and not record.args:
            # a structured message, as the pack's formatters read one
            record.msg = self.rules.mask_values(record.msg)
        else:
            try:
                text = record.getMessage()
            # arguments that do not fit the message: the handler reports that, as it always did
            except Exception:  # noqa: BLE001
                return
            masked = self.rules.mask(text)
            if masked is not text:
                record.msg = masked
                record.args = None
        info = record.exc_info
        if isinstance(info, tuple) and info[1] is not None:
            stand_in = self._exception(info[1], 0)
            if stand_in is not info[1]:
                record.exc_info = (type(stand_in), stand_in, stand_in.__traceback__)
        if record.exc_text:
            # a traceback that another handler has formatted and kept on the record
            record.exc_text = self.rules.mask(record.exc_text)

    def _exception(self, exc: BaseException, depth: int) -> BaseException:
        """The exception as the rules leave it: the same object when no rule changed its text,
        its notes or its causes. An exception group is written as a group of the built-in class."""
        follow = depth < _MAX_CAUSES
        cause, context = exc.__cause__, exc.__context__
        masked_cause, masked_context = self._links(exc, depth, follow)
        masked_notes, notes_changed = self._notes(exc)
        rest_is_same = not notes_changed and masked_cause is cause and masked_context is context
        if isinstance(exc, BaseExceptionGroup):
            stand_in = self._group_stand_in(exc, depth, follow, rest_is_same)
        else:
            stand_in = self._plain_stand_in(exc, rest_is_same)
        if stand_in is None:
            return exc
        stand_in.__traceback__ = exc.__traceback__
        stand_in.__cause__ = masked_cause
        stand_in.__context__ = masked_context
        stand_in.__suppress_context__ = exc.__suppress_context__
        if masked_notes is not None:
            stand_in.__notes__ = masked_notes
        return stand_in

    def _links(self, exc: BaseException, depth: int,
               follow: bool) -> tuple[BaseException | None, BaseException | None]:
        """The cause and the context of an exception as the rules leave them; below the bound of
        causes they are left as they are."""
        cause, context = exc.__cause__, exc.__context__
        masked_cause = self._exception(cause, depth + 1) if cause is not None and follow else cause
        if context is cause:
            return masked_cause, masked_cause
        masked_context = (self._exception(context, depth + 1)
                          if context is not None and follow else context)
        return masked_cause, masked_context

    def _notes(self, exc: BaseException) -> tuple[list[Any] | None, bool]:
        """The notes of an exception as the rules leave them, and whether a rule changed one."""
        notes: Any = getattr(exc, "__notes__", None)
        if not isinstance(notes, list):
            return None, False
        masked = [self.rules.mask(note) if isinstance(note, str) else note for note in notes]
        return masked, any(after is not before for after, before in zip(masked, notes, strict=True))

    def _group_stand_in(self, exc: BaseExceptionGroup[BaseException], depth: int, follow: bool,
                        rest_is_same: bool) -> BaseException | None:
        """The group that is written in the place of an exception group, or None when no rule
        changed its text or a member and the rest of it is the same."""
        text = exc.message
        masked = self.rules.mask(text)
        members = [self._exception(member, depth + 1) if follow else member
                   for member in exc.exceptions]
        members_changed = any(
            after is not before for after, before in zip(members, exc.exceptions, strict=True))
        if masked is text and not members_changed and rest_is_same:
            return None
        return BaseExceptionGroup(masked, members)

    def _plain_stand_in(self, exc: BaseException, rest_is_same: bool) -> BaseException | None:
        """The stand-in of an exception that is no group, or None when no rule changed its text
        and the rest of it is the same."""
        text = str(exc)
        masked = self.rules.mask(text)
        if masked is text and rest_is_same:
            return None
        return _stand_in_class(type(exc))(masked)


# ---- adopting it ------------------------------------------------------------------------------

_installed: MaskingFilter | None = None


def install(location: str = DEFAULT_LOCATION) -> MaskingRules:
    """Put the rules of a rule file in force: add the filter to the pack's handler, through which
    every line of the application passes, the trace records included. Call it before the
    application's functions load. A second call replaces the rules.

    A rule file that is not there, or that holds a rule which cannot be used, stops the start:
    the reason is logged by the rule's name and the process ends. A filter that quietly filters
    nothing is worse than none."""
    global _installed
    try:
        rules = MaskingRules.load(location)
    except MaskingError as exc:
        log.error("Log masking cannot start - %s", exc)
        raise SystemExit(1) from exc
    uninstall()
    installed = MaskingFilter(rules)
    _installed = installed
    add_log_filter(installed)
    log.info("Log masking is in force: %d rule(s) of %s, max.length %d", len(rules), location,
             rules.max_length)
    return rules


def uninstall() -> None:
    """Take the filter off the pack's handler."""
    global _installed
    if _installed is not None:
        remove_log_filter(_installed)
        _installed = None
