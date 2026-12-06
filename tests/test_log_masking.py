"""The elective log-masking extension (RFC-0019 in mercury-composable): the rules of a
``log-masking.yaml`` file applied to a line before the pack's handler writes it. The rules are held
by the vector file shared with the Java and Rust engines and the Node.js pack."""

from __future__ import annotations

import copy
import importlib.util
import json
import logging
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mercury_composable import add_log_filter, load_config
from mercury_composable.config import load_yaml
from mercury_composable.log import EngineJsonFormatter, EngineTextFormatter, remove_log_filter

_EXTENSION = Path(__file__).parent.parent / "extensions" / "log-masking"
_spec = importlib.util.spec_from_file_location("log_masking_under_test", _EXTENSION / "log_masking.py")
assert _spec is not None
assert _spec.loader is not None
# typed Any: the module is loaded dynamically from a file path
masking: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("log_masking_under_test", masking)
_spec.loader.exec_module(masking)

VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "vectors" / "log-masking-vectors.json").read_text(encoding="utf-8"))
SETS: dict[str, Any] = {entry["id"]: entry for entry in VECTORS["sets"]}
TEXTS = [(entry["id"], case) for entry in VECTORS["sets"] for case in entry["texts"]]
MESSAGES = [(entry["id"], case) for entry in VECTORS["sets"] for case in entry["messages"]]
SAMPLE_FILE = _EXTENSION / "sample" / "log-masking.yaml"


def _sample() -> Any:
    return masking.MaskingRules.of(SETS["sample"]["file"])


# ---- the rules, by the shared vectors ---------------------------------------------------------


def test_the_vector_file_is_the_shared_one():
    assert VECTORS["format"] == "mercury-log-masking-vectors"
    assert VECTORS["version"] == "1"
    assert (len(SETS), len(TEXTS), len(MESSAGES), len(VECTORS["refused"])) == (5, 27, 6, 15)


@pytest.mark.parametrize(("rules", "case"), TEXTS, ids=lambda value: value if isinstance(value, str) else value["id"])
def test_a_text_is_written_as_the_rules_leave_it(rules: str, case: dict[str, str]):
    assert masking.MaskingRules.of(SETS[rules]["file"]).mask(case["text"]) == case["written"]


@pytest.mark.parametrize(("rules", "case"), MESSAGES,
                         ids=lambda value: value if isinstance(value, str) else value["id"])
def test_a_structured_message_keeps_its_shape(rules: str, case: dict[str, Any]):
    message = copy.deepcopy(case["message"])
    assert masking.MaskingRules.of(SETS[rules]["file"]).mask_values(message) == case["written"]
    # the message that the application logged is never changed
    assert message == case["message"]


@pytest.mark.parametrize("case", VECTORS["refused"], ids=lambda case: case["id"])
def test_a_rule_file_that_cannot_be_used_is_refused_by_name(case: dict[str, Any]):
    with pytest.raises(masking.MaskingError) as refused:
        masking.MaskingRules.of(case["file"])
    assert case["names"] in str(refused.value)
    assert str(refused.value).startswith("log-masking: ")


def test_the_shipped_sample_holds_the_rules_of_the_vectors():
    assert load_yaml(SAMPLE_FILE.read_text(encoding="utf-8")) == SETS["sample"]["file"]
    rules = masking.MaskingRules.load(f"file:{SAMPLE_FILE}")
    assert (len(rules), rules.max_length) == (4, 8192)


def test_what_no_rule_changes_is_the_same_object():
    rules = _sample()
    text = "Reactive HTTP server running on port-8085"
    message = {"type": "info", "items": [1, "two"], "nested": {"ok": True}}
    assert rules.mask(text) is text
    assert rules.mask_values(message) is message


def test_a_value_that_is_no_text_is_left_as_it_is():
    rules = _sample()
    marker = object()
    written = rules.mask_values({"n": 7, "f": 0.5, "b": True, "none": None, "o": marker, "t": ("a@example.com",)})
    assert written == {"n": 7, "f": 0.5, "b": True, "none": None, "o": marker, "t": ["<e-mail>"]}


def test_a_message_nested_too_deep_is_not_written_unread():
    deep: Any = "someone@example.com"
    for _ in range(70):
        deep = {"next": deep}
    text = json.dumps(_sample().mask_values(deep))
    assert "someone@example.com" not in text
    assert "[log-masking: nested deeper than 64 levels]" in text


def test_a_whole_number_is_not_a_switch_and_a_switch_is_not_a_number():
    # in Python a boolean is an integer: neither key takes the other's kind
    for file in ({"masking": {"max.length": True, "rules": [{"name": "digits", "pattern": "\\d+"}]}},
                 {"masking": {"rules": [{"name": "digits", "pattern": "\\d+", "ignore.case": 1}]}}):
        with pytest.raises(masking.MaskingError):
            masking.MaskingRules.of(file)


# ---- the sample rules against texts made to provoke them --------------------------------------


@pytest.mark.parametrize("text", [
    "a" * 8192,
    "a@" * 4096,
    "a." * 4095 + "@a",
    "x@" + "a-" * 4095,
    "password=" * 910,
    "token: \"" + "a" * 8180,
    "Bearer " * 1170,
    "1234 " * 1638,
    "1234-" * 1638,
], ids=["letters", "at-signs", "dots-then-at", "no-top-level-domain", "names", "open-quote", "bearers",
        "digit-groups", "digit-groups-with-dashes"])
def test_a_sample_rule_reads_a_provoking_text_in_time(text: str):
    rules = _sample()
    started = time.perf_counter()
    rules.mask(text)
    assert time.perf_counter() - started < 2.0


# ---- the filter on a record --------------------------------------------------------------------


def _record(msg: Any, *args: Any, exc_info: Any = None) -> logging.LogRecord:
    return logging.LogRecord(name="unit.test", level=logging.INFO, pathname=__file__, lineno=7, msg=msg,
                             args=args, exc_info=exc_info)


def test_a_line_is_masked_after_its_arguments_are_formatted():
    record = _record("signing in %s with password=%s", "someone@example.com", "sample-word")
    assert masking.MaskingFilter(_sample()).filter(record) is True
    assert record.getMessage() == "signing in <e-mail> with password=***"
    line = EngineTextFormatter().format(record)
    assert line.endswith(" INFO  unit.test:7 - signing in <e-mail> with password=***")


def test_a_line_that_no_rule_changes_is_left_as_it_was():
    record = _record("Loaded %s %s, instances=%d", "PUBLIC", "hello.python", 10)
    args = record.args
    masking.MaskingFilter(_sample()).filter(record)
    assert record.msg == "Loaded %s %s, instances=%d"
    assert record.args is args


def test_a_trace_record_stays_structured_in_the_json_formats():
    dataset = {"trace": {"path": "GET /api/profile/100", "service": "hello.world", "status": 200},
               "annotations": {"user": "someone@example.com", "attempt": 2}}
    record = _record(dataset)
    masking.MaskingFilter(_sample()).filter(record)
    for formatter in (EngineJsonFormatter(), EngineJsonFormatter(compact=True)):
        entry = json.loads(formatter.format(record))
        assert entry["message"] == {"trace": dataset["trace"], "annotations": {"user": "<e-mail>", "attempt": 2}}
    assert json.loads(EngineTextFormatter().format(record).split(" - ", 1)[1])["annotations"]["user"] == "<e-mail>"
    # the application's own map is as it was
    assert dataset["annotations"]["user"] == "someone@example.com"


_CAUSE_TEXT = "lookup failed for someone@example.com"
_FAILURE_TEXT = "provider refused Bearer sample-token"


def _failure() -> BaseException:
    # the texts are passed in: a traceback prints the source line of each frame, and the filter
    # does not reach the frames - a literal on a raise line is written as the file holds it
    try:
        try:
            raise ValueError(_CAUSE_TEXT)
        except ValueError as cause:
            raise RuntimeError(_FAILURE_TEXT) from cause
    except RuntimeError as exc:
        return exc


def test_the_text_of_an_exception_and_of_its_cause_is_masked():
    failure = _failure()
    record = _record("call failed", exc_info=(type(failure), failure, failure.__traceback__))
    masking.MaskingFilter(_sample()).filter(record)
    for rendered in (EngineTextFormatter().format(record),
                     json.loads(EngineJsonFormatter(compact=True).format(record))["exception"]):
        assert "RuntimeError: provider refused Bearer ***" in rendered
        assert "ValueError: lookup failed for <e-mail>" in rendered
        assert "The above exception was the direct cause" in rendered
        # the frames are the exception's own
        assert "in _failure" in rendered
        assert "sample-token" not in rendered
        assert "someone@example.com" not in rendered
    # the application's exception is as it was
    assert str(failure) == _FAILURE_TEXT
    assert str(failure.__cause__) == _CAUSE_TEXT


def test_limit_a_frame_s_source_line_is_written_as_the_file_holds_it():
    try:
        raise RuntimeError("refused for someone@example.com")
    except RuntimeError as exc:
        record = _record("call failed", exc_info=(type(exc), exc, exc.__traceback__))
    masking.MaskingFilter(_sample()).filter(record)
    rendered = EngineTextFormatter().format(record)
    assert rendered.endswith("RuntimeError: refused for <e-mail>")
    assert 'raise RuntimeError("refused for someone@example.com")' in rendered


def test_a_filter_that_fails_writes_a_mark_and_never_raises():
    class Broken:
        max_length = 8192

        def mask(self, _text: str) -> str:
            raise RuntimeError("a rule failed")

    record = _record("signing in %s", "someone@example.com")
    assert masking.MaskingFilter(Broken()).filter(record) is True
    assert record.getMessage() == "[log-masking: this line could not be read]"
    # arguments that do not fit the message are the handler's to report, as before
    unfit = _record("%d items", "three")
    assert masking.MaskingFilter(_sample()).filter(unfit) is True
    assert unfit.msg == "%d items"


def test_an_exception_that_no_rule_changes_is_the_same_object():
    try:
        raise KeyError("route")
    except KeyError as exc:
        info = (type(exc), exc, exc.__traceback__)
    record = _record("call failed", exc_info=info)
    masking.MaskingFilter(_sample()).filter(record)
    assert record.exc_info is info


# ---- the pack's hook, and install() -------------------------------------------------------------


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def pack_handler() -> Iterator[logging.Handler]:
    """The handler that the pack installs on the root logger."""
    import mercury_composable.log as log_module

    log_module.get_logger("unit.test")
    handler = log_module.pack_handler()
    assert handler in logging.getLogger().handlers
    before = handler.filters[:]
    yield handler
    for added in [f for f in handler.filters if f not in before]:
        remove_log_filter(added)


def test_the_pack_adds_a_filter_to_its_handler(pack_handler: logging.Handler):
    seen: list[str] = []

    def spy(record: logging.LogRecord) -> bool:
        seen.append(record.getMessage())
        return True

    add_log_filter(spy)
    assert spy in pack_handler.filters
    logging.getLogger("unit.test").warning("a line for the filter")
    assert seen == ["a line for the filter"]
    remove_log_filter(spy)
    assert spy not in pack_handler.filters


def test_a_filter_stays_when_logging_is_set_up_again(pack_handler: logging.Handler,
                                                    monkeypatch: pytest.MonkeyPatch):
    import mercury_composable.log as log_module

    def spy(_record: logging.LogRecord) -> bool:
        return True

    root = logging.getLogger()
    saved = root.handlers[:]
    try:
        add_log_filter(spy)
        monkeypatch.setattr(log_module, "_configured", False)
        log_module.get_logger("unit.test")
        assert log_module.pack_handler() is not pack_handler
        assert spy in log_module.pack_handler().filters
    finally:
        remove_log_filter(spy)
        root.handlers[:] = saved
        setattr(log_module, "_handler", pack_handler)  # noqa: B010


def test_install_puts_the_rules_in_force_and_says_so(pack_handler: logging.Handler,
                                                     caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO):
        rules = masking.install(f"file:{SAMPLE_FILE}")
    assert len(rules) == 4
    assert f"Log masking is in force: 4 rule(s) of file:{SAMPLE_FILE}, max.length 8192" in caplog.text
    installed = [f for f in pack_handler.filters if isinstance(f, masking.MaskingFilter)]
    assert len(installed) == 1
    # a second call replaces the rules: one filter, not two
    masking.install(f"file:{SAMPLE_FILE}")
    assert len([f for f in pack_handler.filters if isinstance(f, masking.MaskingFilter)]) == 1
    # the trace record passes through the same handler, so the filter reads it
    collect = _Collect()
    collect.addFilter(next(f for f in pack_handler.filters if isinstance(f, masking.MaskingFilter)))
    logging.getLogger().addHandler(collect)
    try:
        logging.getLogger("unit.test").warning("token=%s", "sample-word")
    finally:
        logging.getLogger().removeHandler(collect)
    assert collect.lines == ["token=***"]


def test_install_reads_the_rule_file_of_the_resources_folder(tmp_path: Path, pack_handler: logging.Handler):
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources" / "log-masking.yaml").write_text(SAMPLE_FILE.read_text(encoding="utf-8"),
                                                              encoding="utf-8")
    try:
        load_config(None, app_dir=str(tmp_path))
        assert len(masking.install()) == 4
    finally:
        load_config()
    assert any(isinstance(f, masking.MaskingFilter) for f in pack_handler.filters)


@pytest.mark.parametrize(("content", "reason"), [
    (None, "the rule file was not found"),
    ("masking: [unclosed", "the rule file is not a YAML document"),
    ("masking:\n  rules:\n    - name: 'open group'\n      pattern: 'id-(\\d+'\n",
     "'masking.rules[0]' (open group) has a pattern that does not compile"),
    ("masking:\n  rules:\n    - name: 'digits'\n      pattern: '\\d+'\n      ignore.case: yes\n",
     "'masking.rules[0].ignore.case' (digits) must be true or false"),
], ids=["no-file", "not-yaml", "pattern-does-not-compile", "yaml-1-2-switch"])
def test_a_rule_file_that_cannot_be_used_stops_the_start(
        content: str | None, reason: str, tmp_path: Path, pack_handler: logging.Handler,
        caplog: pytest.LogCaptureFixture):
    """A filter that quietly filters nothing is worse than none."""
    file = tmp_path / "log-masking.yaml"
    if content is not None:
        file.write_text(content, encoding="utf-8")
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        masking.install(f"file:{file}")
    assert stop.value.code == 1
    assert f"Log masking cannot start - log-masking: file:{file}: {reason}" in caplog.text
    assert not any(isinstance(f, masking.MaskingFilter) for f in pack_handler.filters)


# ---- a module next to the application file ------------------------------------------------------

_APP = """\
import log_masking  # the copy next to this file

log_masking.install()
from mercury_composable import get_logger

get_logger("app").info("signing in someone@example.com with password=sample-word")
raise SystemExit(0)  # before any function registers - the line is the point
"""


def _application(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "app"
    (folder / "resources").mkdir(parents=True)
    (folder / "app.py").write_text(_APP, encoding="utf-8")
    (folder / "log_masking.py").write_text((_EXTENSION / "log_masking.py").read_text(encoding="utf-8"),
                                           encoding="utf-8")
    (folder / "resources" / "log-masking.yaml").write_text(SAMPLE_FILE.read_text(encoding="utf-8"),
                                                            encoding="utf-8")
    decoy = tmp_path / "cwd"
    decoy.mkdir()
    return folder / "app.py", decoy


@pytest.mark.parametrize("launch", [[], ["-m", "mercury_composable.cli"]], ids=["python", "mercury-serve"])
def test_an_application_adopts_the_copy_next_to_its_file(launch: list[str], tmp_path: Path):
    app, decoy = _application(tmp_path)
    result = subprocess.run([sys.executable, *launch, str(app)], cwd=str(decoy), capture_output=True,
                            text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    assert "Log masking is in force: 4 rule(s) of classpath:/log-masking.yaml, max.length 8192" in result.stdout
    assert " - signing in <e-mail> with password=***" in result.stdout
    assert "sample-word" not in result.stdout
