"""Formatter tests: engine pattern and exception rendering."""

import logging
import sys

import pytest

from mercury_composable.log import EngineJsonFormatter, EngineTextFormatter


def _record_with_exception() -> logging.LogRecord:
    try:
        raise RuntimeError("boom-x")
    except RuntimeError:
        return logging.LogRecord(
            name="unit.test", level=logging.ERROR, pathname=__file__,
            lineno=42, msg="Async event %s failed", args=("demo.route",),
            exc_info=sys.exc_info())


def test_text_formatter_engine_pattern_and_traceback():
    line = EngineTextFormatter().format(_record_with_exception())
    first = line.splitlines()[0]
    # %d{yyyy-MM-dd HH:mm:ss.SSS} %-5level %logger:%line - %msg
    assert " ERROR unit.test:42 - Async event demo.route failed" in first
    assert "Traceback" in line
    assert "RuntimeError: boom-x" in line


def test_json_formatter_carries_exception():
    import json

    entry = json.loads(EngineJsonFormatter().format(_record_with_exception()))
    assert entry["level"] == "ERROR"
    # the emitting logger and line, under the Java engine's JSON label
    assert entry["source"] == "unit.test:42"
    assert "logger" not in entry
    assert entry["message"] == "Async event demo.route failed"
    assert "RuntimeError: boom-x" in entry["exception"]


def test_json_is_pretty_and_compact_is_jsonl():
    import json

    record = _record_with_exception()
    pretty = EngineJsonFormatter().format(record)
    compact = EngineJsonFormatter(compact=True).format(record)
    # engine presentations: json = pretty-printed, compact = single line (JSONL)
    assert "\n" in pretty
    assert "\n" not in compact
    assert json.loads(pretty) == json.loads(compact)  # same information, two renderings
    assert json.loads(compact)["source"] == "unit.test:42"  # both presentations label it source


def test_the_trace_record_is_written_whatever_the_level(monkeypatch: pytest.MonkeyPatch):
    """A traced function's record is written when the function ends, whatever the log level says
    (RFC-0019): the distributed.tracing logger has the level INFO of its own. The record still
    passes through the logger, so a filter on the pack's handler reads it."""
    import mercury_composable.log as log_module

    root = logging.getLogger()
    telemetry = logging.getLogger(log_module.TRACE_RECORD_LOGGER)
    saved = (root.handlers[:], root.level, telemetry.level, log_module.pack_handler())
    seen: list[tuple[str, object]] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append((record.name, record.msg))

    try:
        monkeypatch.setenv("LOG_LEVEL", "ERROR")
        monkeypatch.setattr(log_module, "_configured", False)
        bus_log = log_module.get_logger("mercury.bus")
        root.addHandler(Collect())
        bus_log.info("a line below the level")
        bus_log.warning("another line below the level")
        log_module.get_logger("distributed.tracing").info({"trace": {"id": "t-1"}})
        assert log_module.TRACE_RECORD_LOGGER == "distributed.tracing"
        assert seen == [("distributed.tracing", {"trace": {"id": "t-1"}})]
        bus_log.error("a line at the level")
        assert [name for name, _ in seen] == ["distributed.tracing", "mercury.bus"]
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
        telemetry.setLevel(saved[2])
        # the handler that setting logging up again replaced is the pack's handler again
        setattr(log_module, "_handler", saved[3])  # noqa: B010
