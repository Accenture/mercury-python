"""
Minimalist configuration management, consistent with the Mercury engines.

Same conventions as the Java/Rust AppConfigReader so a polyglot installation
uses one configuration style everywhere:

- Configuration lives in the ``resources`` folder NEXT TO THE APPLICATION
  FILE, mirroring the engines' classpath resources: ``resources/application.yml``
  (or ``.yaml`` / ``.properties``) beside the file ``mercury-serve`` is given,
  or beside the script Python ran (``python app.py``); or an explicit path via
  ``AppConfig(path=...)`` / ``mercury-serve --config``. The working directory
  is never searched, so the configuration an application starts with does not
  depend on where it is launched from.
- Dotted keys over nested YAML (``rest.server.port``).
- ``-Dkey=value`` command-line arguments are runtime parameter overrides,
  checked first on every read — the same syntax as the Java engine's JVM
  system properties and the Rust port's ``-D`` arguments (and the mechanism
  behind the Event Script ``f:setConfig`` plugin). :meth:`AppConfig.set` does
  the same programmatically.
- ``${ENV_VAR:default}`` substitution inside values — the environment variable
  wins, then a configuration key of that name (a ``-D`` override of it before
  the file's value, as a key is read), then the default. An unresolved
  reference without a default resolves to ``None`` when it is the whole value
  (empty string when embedded), and a value its references leave empty is no
  value - the key reads as its default - matching the engines.
- A YAML file is read by one rule (:func:`load_yaml`: the core schema of
  YAML 1.2.2; the Rust engine reads YAML 1.2 too, the Java engine's reader also
  takes the older spellings of YAML 1.1), and a number, a duration and a
  switch by one rule (:func:`whole_number`, :func:`duration_ms`,
  :func:`switch_value`) - the Node.js twin reads the same file and the same
  values the same way.

Well-known keys shared with the engines:

- ``application.name`` — application identity used in logs.
- ``rest.server.port`` — the Event API port (default 8085).
- ``log.format`` — ``text`` (default), ``json`` (pretty-printed) or
  ``compact`` (single-line JSONL), the engines' three presentations.
- ``log.level`` — default INFO; the ``LOG_LEVEL`` environment variable wins,
  mirroring the engines' log4j2 setting.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sys
import threading
from collections.abc import Hashable
from typing import Any

import yaml

_REF = re.compile(r"\$\{([^}]+)}")
# what a key reads as when neither an override nor the file carries it
_MISSING: Any = object()
# by its name, never through the pack's log module: that one reads its settings here
_log = logging.getLogger("mercury.config")

DEFAULT_CANDIDATES = [
    "resources/application.yml",
    "resources/application.yaml",
    "resources/application.properties",
]

RESOURCES_FOLDER = "resources"

# --- how a YAML file is read: the same in both packs ----------------------------------------
# Every YAML file of a pack - the configuration file, rest.yaml, a companion file - is read by
# YAML 1.2.2: a plain scalar is resolved by the core schema (section 10.3.2 of the specification),
# its rows tried in the order they stand in below, and what none of them matches is text. The
# Node.js twin reads by the same rule, and the Rust engine reads YAML 1.2 as well. PyYAML is the parser here and reads YAML 1.1, as
# the Java engine's reader does, so none of its own rows is kept: yes, no, on and off are text, as
# are a number with an underscore (16_000), in base 2 (0b101) or in base 60 (1:30), a date and the
# lone =; 010 is ten and 0o10 is eight; and << is a key like any other, never the merge key. A
# scalar under an explicit tag is valid when the core schema has the tag and the content is one of
# the tag's rows (section 3.3.3); a document with any other tag does not load.
_TAG = "tag:yaml.org,2002:"
_NULL_TAG, _BOOL_TAG, _INT_TAG, _FLOAT_TAG = f"{_TAG}null", f"{_TAG}bool", f"{_TAG}int", f"{_TAG}float"
_NULL = re.compile(r"(?:~|null|Null|NULL)?\Z")
_BOOL = re.compile(r"(?:true|True|TRUE|false|False|FALSE)\Z")
# \d is the digits 0 to 9 and no other, by flag: Python's own takes the digits of every script
_INT_BASE_10 = re.compile(r"[-+]?\d+\Z", re.ASCII)
_INT_BASE_8 = re.compile(r"0o[0-7]+\Z")
_INT_BASE_16 = re.compile(r"0x[0-9a-fA-F]+\Z")
_EXPONENT = r"(?:[eE][-+]?\d+)?"
_FLOAT_NUMBER = re.compile(rf"[-+]?(?:\.\d+|\d+(?:\.\d*)?){_EXPONENT}\Z", re.ASCII)
_FLOAT_INFINITY = re.compile(r"[-+]?(?:\.inf|\.Inf|\.INF)\Z")
_FLOAT_NAN = re.compile(r"(?:\.nan|\.NaN|\.NAN)\Z")
# the rows in the specification's order, each with the characters a scalar it matches may start
# with (the empty text for no character at all): PyYAML looks a plain scalar up by its first one
_ROWS = (
    (_NULL_TAG, _NULL, ["~", "n", "N", ""]),
    (_BOOL_TAG, _BOOL, list("tTfF")),
    (_INT_TAG, _INT_BASE_10, list("-+0123456789")),
    (_INT_TAG, _INT_BASE_8, ["0"]),
    (_INT_TAG, _INT_BASE_16, ["0"]),
    (_FLOAT_TAG, _FLOAT_NUMBER, list("-+.0123456789")),
    (_FLOAT_TAG, _FLOAT_INFINITY, list("-+.")),
    (_FLOAT_TAG, _FLOAT_NAN, ["."]),
)

# --- how a number, a duration and a switch are read: the same in both packs -----------------
# the largest whole number both packs hold exactly (2**53 - 1): above it the Node.js twin's
# numbers round, and the twins would read two different numbers from one value
MAX_WHOLE = 9007199254740991
# the longest delay a timer of the Node.js twin holds, in milliseconds (2**31 - 1, about 24.8
# days): a setting that sets a timer is refused above it, in both packs
MAX_TIMER_MS = 2147483647
# the white space ignored around a number: the characters Python's str.strip() and JavaScript's
# trim() both take for white space, so neither pack accepts a character the other refuses
_SPACE = r"[\t-\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"
# the digits 0 to 9 and no other, by flag: Python's own \d takes the digits of every script
_WHOLE = re.compile(rf"{_SPACE}*(\d+){_SPACE}*", re.ASCII)
_DURATION = re.compile(rf"{_SPACE}*(\d+)(ms|s|m|h|d)?{_SPACE}*", re.ASCII)
_UNIT_MS = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}


def main_script_dir() -> str | None:
    """The folder of the script Python ran (``python app.py``) - where a direct run
    finds its ``resources`` folder; None in an interactive session, which has no script."""
    main = sys.modules.get("__main__")
    file = getattr(main, "__file__", None)
    return os.path.dirname(os.path.abspath(file)) if file else None


def property_text(value: Any) -> str:
    """A value as the text a setting reads - what :meth:`AppConfig.get_property` returns, and what
    a ``${...}`` reference inside a longer text is replaced by. A boolean is ``true`` or ``false``,
    as the Java engine and the Node.js twin write one; anything else is Python's own text, which
    for a float is the text the twin writes too (``16000.0``, never ``16000``)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _integer(text: str) -> int | None:
    """The integer a scalar spells in one of the core schema's three forms, else None."""
    if _INT_BASE_10.match(text):
        return int(text)
    if _INT_BASE_8.match(text):
        return int(text, 8)
    return int(text, 16) if _INT_BASE_16.match(text) else None


def _float(text: str) -> float | None:
    """The float a scalar spells in one of the core schema's three forms, else None."""
    if _FLOAT_NUMBER.match(text):
        return float(text)
    if _FLOAT_INFINITY.match(text):
        return -math.inf if text.startswith("-") else math.inf
    return math.nan if _FLOAT_NAN.match(text) else None


class _Loader(yaml.SafeLoader):
    """PyYAML's safe loader with the scalars of YAML 1.2.2's core schema, and a mapping's keys as
    text."""

    def compose_scalar_node(self, anchor: Any) -> yaml.ScalarNode:
        """A scalar under the non-specific tag ``!`` is text, whatever its content looks like
        (section 10.3.2); PyYAML would resolve it as it resolves a plain scalar."""
        event = self.peek_event()
        if isinstance(event, yaml.ScalarEvent) and event.tag == "!":
            event.implicit = (False, True)
        return super().compose_scalar_node(anchor)

    @staticmethod
    def _refusal(node: yaml.ScalarNode, forms: str) -> yaml.YAMLError:
        """What a scalar under an explicit tag of the core schema is refused with when its content
        is none of the tag's forms; a plain scalar comes here by one of them."""
        return yaml.constructor.ConstructorError(
            None, None, f"expected {forms}, but found {node.value!r}", node.start_mark)

    def construct_null(self, node: yaml.ScalarNode) -> None:
        if not _NULL.match(self.construct_scalar(node)):
            raise self._refusal(node, "nothing, ~ or null")

    def construct_bool(self, node: yaml.ScalarNode) -> bool:
        text = self.construct_scalar(node)
        if not _BOOL.match(text):
            raise self._refusal(node, "true or false")
        return text.lower() == "true"

    def construct_int(self, node: yaml.ScalarNode) -> int:
        value = _integer(self.construct_scalar(node))
        if value is None:
            raise self._refusal(node, "an integer")
        return value

    def construct_float(self, node: yaml.ScalarNode) -> float:
        value = _float(self.construct_scalar(node))
        if value is None:
            raise self._refusal(node, "a float")
        return value

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        """A mapping under its keys as text: one YAML read as a boolean, a number or null
        (``True:``, ``8080:``, ``~:``) is the text of that value. As values, ``True`` and ``1``
        would be one key of a Python mapping; as text they are the two keys that were written.
        The key ``<<`` is a key like any other: the core schema has no merge key."""
        if not isinstance(node, yaml.MappingNode):
            # a node PyYAML refuses: its own refusal
            return super().construct_mapping(node, deep=deep)
        mapping: dict[Hashable, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                # a list or a mapping as a key, refused as PyYAML refuses it
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    "found unhashable key", key_node.start_mark)
            name = "null" if key is None else property_text(key)
            mapping[name] = self.construct_object(value_node, deep=deep)
        return mapping


# tables of its own, so the library's own loaders stay as they are (PyYAML keeps both on the
# class): the rows above and no other resolver, the core schema's tags and no other constructor
_Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern, firsts in _ROWS if first in firsts]
    for first in dict.fromkeys(first for _tag, _pattern, firsts in _ROWS for first in firsts)
}
_Loader.yaml_constructors = {
    _NULL_TAG: _Loader.construct_null,
    _BOOL_TAG: _Loader.construct_bool,
    _INT_TAG: _Loader.construct_int,
    _FLOAT_TAG: _Loader.construct_float,
    f"{_TAG}str": yaml.SafeLoader.construct_yaml_str,
    f"{_TAG}seq": yaml.SafeLoader.construct_yaml_seq,
    f"{_TAG}map": yaml.SafeLoader.construct_yaml_map,
    None: yaml.SafeLoader.construct_undefined,
}


def load_yaml(text: str) -> Any:
    """A YAML text as both packs read it - the configuration file, ``rest.yaml``, a companion
    file - as plain Python values, a mapping under its keys as text; None for an empty document.
    A tab is read as two spaces, as the Java engine reads a file, so one indented with tabs loads
    here too."""
    return yaml.load(text.replace("\t", "  "), Loader=_Loader)


def _number_text(value: Any) -> str | None:
    """What a number is read from: a string as written, or the digits of a number with a whole
    value - an integer, or a float, which the Node.js twin cannot tell from one. None for
    anything else: a boolean, a fraction, a number beyond MAX_WHOLE."""
    if isinstance(value, str):
        return value
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or abs(value) > MAX_WHOLE:
        return None
    return str(value)


def _digits(digits: str) -> int | None:
    """The whole number a run of ASCII digits spells, or None above MAX_WHOLE - told by the
    count of its digits first, so a run of any length is judged without being converted."""
    significant = digits.lstrip("0")
    if len(significant) > len(str(MAX_WHOLE)):
        return None
    number = int(significant or "0")
    return number if number <= MAX_WHOLE else None


def whole_number(value: Any) -> int | None:
    """The whole number a value spells - a number with a whole value, or ASCII digits with white
    space around them at most - up to MAX_WHOLE; None when it spells none: a sign, an underscore,
    a point or an exponent in text, a digit of another script, a boolean."""
    text = _number_text(value)
    match = _WHOLE.fullmatch(text) if text is not None else None
    return _digits(match.group(1)) if match else None


def duration_ms(value: Any) -> int | None:
    """Milliseconds from a whole number of seconds, or from such a number and, right after it,
    one of ``ms``, ``s``, ``m``, ``h``, ``d`` - up to MAX_WHOLE milliseconds; None when the value
    is neither."""
    text = _number_text(value)
    match = _DURATION.fullmatch(text) if text is not None else None
    count = _digits(match.group(1)) if match else None
    if match is None or count is None:
        return None
    ms = count * _UNIT_MS[match.group(2) or "s"]
    return ms if ms <= MAX_WHOLE else None


def switch_value(value: Any, default: bool) -> bool | None:
    """What a switch is set to: the boolean, or the text ``true`` or ``false`` in any letter
    case; no value and an empty one are the default. None for any other value - it is never read
    as off."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    lowered = value.lower() if isinstance(value, str) else ""
    return lowered == "true" if lowered in ("true", "false") else None


def _flatten(prefix: str, node: Any, out: dict[str, Any]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            _flatten(key, v, out)
    else:
        out[prefix] = node


def _parse_properties(text: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        result[key.strip()] = value.strip()
    return result


def parse_d_args(argv: list[str]) -> dict[str, Any]:
    """Extract -Dkey=value runtime overrides (Java/Rust engine syntax)."""
    overrides: dict[str, Any] = {}
    for arg in argv:
        if arg.startswith("-D") and "=" in arg:
            key, _, value = arg[2:].partition("=")
            if key.strip():
                overrides[key.strip()] = value
    return overrides


class AppConfig:
    """Flat, dot-addressed application configuration."""

    def __init__(self, path: str | None = None, argv: list[str] | None = None,
                 app_dir: str | None = None):
        """``path`` names the configuration file explicitly; otherwise the file is one of
        DEFAULT_CANDIDATES under ``app_dir`` - the application file's folder, defaulting to the
        folder of the script Python ran. The working directory is never searched."""
        self._store: dict[str, Any] = {}
        self._overrides: dict[str, Any] = parse_d_args(sys.argv[1:] if argv is None else argv)
        self._source = "none"
        self._resources_dir: str | None = None
        self._app_dir: str | None = app_dir if app_dir is not None else main_script_dir()
        if path:
            if not os.path.isfile(path):
                raise FileNotFoundError(f"Configuration file not found - {path}")
            self._load(path)
            self._source = path
            self._resources_dir = os.path.dirname(os.path.abspath(path))
            return
        folder = app_dir if app_dir is not None else main_script_dir()
        if folder is None:
            return
        self._resources_dir = os.path.join(folder, RESOURCES_FOLDER)
        for candidate in DEFAULT_CANDIDATES:
            probe = os.path.join(folder, candidate)
            if os.path.isfile(probe):
                self._load(probe)
                self._source = probe
                break

    def _load(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        if path.endswith((".yml", ".yaml")):
            data = load_yaml(text)
            flat: dict[str, Any] = {}
            # a document that is not a mapping - an empty file, a list, a lone scalar - has no keys
            _flatten("", data if isinstance(data, dict) else {}, flat)
            self._store = flat
        else:
            self._store = _parse_properties(text)

    @property
    def source(self) -> str:
        """The configuration file loaded (an explicit path as given, else the absolute path of
        the file found next to the application file), or ``none``."""
        return self._source

    @property
    def resources_dir(self) -> str | None:
        """The ``resources`` folder companion files (``app-log-context.yaml``) share with the
        configuration file - beside an explicit file, else next to the application file;
        None when there is neither."""
        return self._resources_dir

    @property
    def app_dir(self) -> str | None:
        """The application file's folder - the ``app_dir`` given (the CLI passes the application
        file's), else the folder of the script Python ran; None in an interactive session. The
        ``resources`` folder and the static content folder are resolved under it."""
        return self._app_dir

    def set(self, key: str, value: Any) -> None:
        """Runtime override, checked first on every read (f:setConfig analog)."""
        if not key or not str(key).strip():
            raise ValueError("Config key must not be empty")
        self._overrides[str(key)] = value

    def _stored(self, key: str) -> Any:
        """A key's value as it was given - an override first, then the file's; ``_MISSING``
        when neither carries the key, and when the one that does carries no value: a key written
        without one (``key:``, a YAML null) reads as a key that is not there, as in the Java
        engine, and an override set to None clears the key rather than uncovering the file's."""
        value = self._overrides[key] if key in self._overrides else self._store.get(key)
        return _MISSING if value is None else value

    def get(self, key: str, default: Any = None) -> Any:
        value = self._stored(key)
        if value is _MISSING:
            return default
        if not isinstance(value, str):
            return value
        # an override's value resolves references the way a file value does, so a credential
        # may be given as -Dkey='${ENV_VAR}' and never appear in the process list
        resolved = self._substitute(value, default, (key,))
        # a value its references leave empty is no value, as in the Java engine - '${NAME:}' is
        # the idiom for an optional setting; an empty text written as one (key: '') stays one
        return default if resolved == "" and _REF.search(value) else resolved

    def get_property(self, key: str, default: str | None = None) -> str | None:
        value = self.get(key, default)
        return None if value is None else property_text(value)

    def resolve_text(self, value: str) -> Any:
        """Resolve ``${ENV:default}`` substitution in a text value - the same
        rules as configuration values (used by companion config files such as
        app-log-context.yaml)."""
        return self._substitute(value)

    def resolve_property(self, value: str) -> str | None:
        """A text value with its references resolved, as text - what :meth:`get_property`
        returns for a key that holds it; None when the whole value is a reference that resolves
        to nothing (used for ``rest.yaml``, whose values are text)."""
        resolved = self._substitute(value)
        return None if resolved is None else property_text(resolved)

    def exists(self, key: str) -> bool:
        return key in self._overrides or key in self._store

    def _substitute(self, value: str, default: Any = None, seen: tuple[str, ...] = ()) -> Any:
        """``value`` with its references resolved; ``seen`` names the keys being resolved on the
        way here, which is how a reference that leads back to one of them is told."""
        match = _REF.fullmatch(value.strip())
        if match:
            resolved = self._resolve_ref(match.group(1), seen)
            return resolved if resolved is not None else default

        def repl(m: re.Match[str]) -> str:
            replacement = self._resolve_ref(m.group(1), seen)
            return "" if replacement is None else property_text(replacement)

        return _REF.sub(repl, value)

    def _resolve_ref(self, ref: str, seen: tuple[str, ...]) -> Any:
        """What ``${name:default}`` stands for, in the engine's order: the environment variable,
        then the key of that name as a key is read - an override before the file's value - then
        the default. A reference that leads back to a key being resolved is a loop: it is logged,
        as the engine logs it, and has no value, so its default stands."""
        name, sep, fallback = ref.partition(":")
        name = name.strip()
        if name in os.environ:
            return os.environ[name]
        default = fallback if sep else None
        base = self._stored(name) if name else _MISSING
        if base is _MISSING:
            return default
        if name in seen:
            _log.warning("Config loop for '%s' detected", name)
            return default
        if isinstance(base, str) and _REF.search(base):
            resolved = self._substitute(base, None, (*seen, name))
            # a key its own references leave without a value, or empty, is read as a key is:
            # it has none, so the default of the reference to it stands
            return default if resolved is None or resolved == "" else resolved
        return base


_lock = threading.Lock()
_instance: AppConfig | None = None


def app_config() -> AppConfig:
    """The shared AppConfig singleton (created on first use - a direct ``python app.py`` run
    resolves its ``resources`` folder next to the script)."""
    global _instance
    with _lock:
        instance = _instance
        if instance is None:
            instance = AppConfig()
            _instance = instance
        return instance


def load_config(path: str | None = None, app_dir: str | None = None) -> AppConfig:
    """Replace the shared AppConfig (used by the CLI before startup, with the application
    file's folder as ``app_dir``)."""
    global _instance
    with _lock:
        instance = AppConfig(path, app_dir=app_dir)
        _instance = instance
        return instance
