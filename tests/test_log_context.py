"""Application log context tests - the engines' app-log-context twin:
default template rendering, the update_context developer API, feature
gating and the structured-formatter integration."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from mercury_composable import (
    AppConfig,
    AppException,
    FunctionRegistry,
    log_context,
    trace_context,
    update_context,
)
from mercury_composable.config import app_config
from mercury_composable.log import EngineJsonFormatter
from mercury_composable.log_context import (
    LogContextConfig,
    default_template,
    enabled,
    log_context_config,
    reset_for_test,
)
from mercury_composable.server import EventApiServer
from mercury_composable.trace import TraceInfo


@pytest.fixture(autouse=True)
def fresh_template() -> Iterator[None]:
    reset_for_test()
    yield
    app_config().set("app.log.context", "true")
    reset_for_test()


def info_under_test() -> TraceInfo:
    return TraceInfo(route="llm.chat", trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
                     trace_path="POST /api/agent/run", my_correlation_id="biz-7788",
                     span_id="82d8a6ccd03638fe", parent_span_id="00f067aa0ba902b7")


def test_default_template_renders_the_standard_trace_context():
    # the default ships as a packaged YAML resource, the engines' twin
    template = default_template()
    assert template is not None, "packaged default-log-context.yaml must load"
    context = LogContextConfig(template).render(info_under_test())
    assert context == {
        "cid": "biz-7788",
        "traceId": "4bf92f3577b34da6a3ce929d0e0e4736",
        "tracePath": "POST /api/agent/run",
        "spanId": "82d8a6ccd03638fe",
        "parentSpanId": "00f067aa0ba902b7",
        "service": "llm.chat",
        "timestamp": context["timestamp"],
    }
    # absent values are omitted, never rendered as "null" - and cid is the
    # BUSINESS correlation-id only
    bare = LogContextConfig(default_template()).render(
        TraceInfo(route="llm.chat", trace_id="t-1", cid="internal-routing-id"))
    assert "cid" not in bare
    assert "spanId" not in bare


def test_custom_template_tokens_constants_and_validation():
    config = LogContextConfig({"trace": "$traceId", "deployment": "blue"})
    context = config.render(info_under_test())
    assert context == {"trace": "4bf92f3577b34da6a3ce929d0e0e4736",
                       "deployment": "blue"}
    with pytest.raises(ValueError, match="Invalid log context token"):
        LogContextConfig({"x": "$bogus"})


def test_update_context_merges_and_guards_reserved_keys():
    config = LogContextConfig(default_template())
    with trace_context("trace-ctx-1", "TEST /ctx") as info:
        update_context("tenant", "acme")
        assert config.render(info)["tenant"] == "acme"
        update_context("tenant", None)
        assert "tenant" not in config.render(info)
        with pytest.raises(ValueError, match="reserved"):
            update_context("cid", "nope")
    # outside a hosted request: a silent no-op, the engines' semantics
    update_context("tenant", "ignored")


def test_structured_formatter_emits_the_context_block():
    record = logging.LogRecord(name="app", level=logging.INFO, pathname=__file__,
                               lineno=7, msg="charging the order", args=None,
                               exc_info=None)
    formatter = EngineJsonFormatter(compact=True)
    with trace_context("4bf92f3577b34da6a3ce929d0e0e4736", "POST /api/agent/run",
                       my_correlation_id="biz-7788"):
        entry = json.loads(formatter.format(record))
    assert entry["message"] == "charging the order"
    context = entry["context"]
    assert context["cid"] == "biz-7788"
    assert context["traceId"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert context["tracePath"] == "POST /api/agent/run"
    # outside a trace: no context block at all
    assert "context" not in json.loads(formatter.format(record))


def test_the_template_file_is_read_as_every_yaml_file_of_the_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """app-log-context.yaml goes through the pack's one reader, YAML 1.2.2: what only YAML 1.1
    takes for a boolean or a number is text, a constant that is not text is the text a setting
    reads, and an entry without a value is dropped, as the engines drop it."""
    (tmp_path / "application.yml").write_text("application.name: demo\n", encoding="utf-8")
    (tmp_path / "app-log-context.yaml").write_text(
        "context:\n  trace: $traceId\n  word: yes\n  flag: true\n  rate: 1.0\n  zero: 010\n  count: 16_000\n"
        "  none:\n  quoted: 'on'\n  empty: ''\n", encoding="utf-8")
    config = AppConfig(path=str(tmp_path / "application.yml"), argv=[])
    monkeypatch.setattr(log_context, "app_config", lambda: config)
    reset_for_test()
    assert log_context_config().render(info_under_test()) == {
        "trace": "4bf92f3577b34da6a3ce929d0e0e4736", "word": "yes", "flag": "true", "rate": "1.0", "zero": "10",
        "count": "16_000", "quoted": "on", "empty": ""}


def test_a_constant_given_in_code_is_the_text_a_setting_reads():
    context = LogContextConfig({"flag": True, "count": 3, "ratio": 0.5, "none": None}).render(info_under_test())
    assert context == {"flag": "true", "count": "3", "ratio": "0.5"}


# the values a switch is read from, and what it is set to: None for one that is refused
SWITCH_PROBES = [(True, True), ("true", True), ("TRUE", True), ("tRuE", True), (False, False), ("false", False),
                 ("False", False), ("yes", None), ("no", None), ("on", None), ("off", None), ("1", None), (1, None),
                 (0, None), (" true ", None), ("maybe", None)]


def test_the_switch_is_true_or_false_and_on_without_a_value():
    config = AppConfig(argv=[])
    assert enabled(config) is True
    config.set("app.log.context", "")
    assert enabled(config) is True
    for value, expected in SWITCH_PROBES:
        config.set("app.log.context", value)
        if expected is None:
            with pytest.raises(AppException) as refusal:
                enabled(config)
            assert (refusal.value.status, refusal.value.message) == (400, "app.log.context must be true or false")
        else:
            assert enabled(config) is expected, value


def test_a_switch_that_is_neither_stops_the_host_by_name():
    app_config().set("app.log.context", "off")
    registry = FunctionRegistry()
    with pytest.raises(AppException) as refusal:
        EventApiServer(registry)
    assert refusal.value.message == "app.log.context must be true or false"
    app_config().set("app.log.context", "FALSE")
    assert EventApiServer(FunctionRegistry()).registry.routes() == {}


def test_feature_flag_disables_the_context_block():
    app_config().set("app.log.context", "false")
    reset_for_test()
    assert log_context_config().enabled is False
    record = logging.LogRecord(name="app", level=logging.INFO, pathname=__file__,
                               lineno=7, msg="quiet", args=None, exc_info=None)
    with trace_context("trace-off-1", "TEST /off"):
        entry = json.loads(EngineJsonFormatter(compact=True).format(record))
    assert "context" not in entry
