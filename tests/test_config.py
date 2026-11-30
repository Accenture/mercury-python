"""AppConfig tests: resources/ convention, -D overrides, ${ENV:default} substitution, and the
shared vectors of how a YAML file, a number, a duration and a switch are read."""

import hashlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from mercury_composable import AppConfig
from mercury_composable.config import (
    duration_ms,
    load_yaml,
    property_text,
    switch_value,
    whole_number,
)

VECTORS = Path(__file__).parent / "vectors" / "config-vectors.json"
# the Node twin pins the same digest: change the file in both packs or in neither
VECTORS_SHA256 = "2b6b7fb3d9f73f1cbce4ac169b954577183d8cd8f1a824e9e2b10723199f161e"
KINDS = {type(None): "null", bool: "boolean", int: "integer", float: "float", str: "text"}


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def test_resources_next_to_the_application_file(tmp_path: Path):
    app_dir = tmp_path / "app"
    write(str(app_dir / "resources" / "application.yml"),
          "application:\n  name: 'demo-app'\nrest:\n  server:\n    port: 8086\n")
    config = AppConfig(argv=[], app_dir=str(app_dir))
    assert config.source == str(app_dir / "resources" / "application.yml")
    assert config.resources_dir == str(app_dir / "resources")
    assert config.get("application.name") == "demo-app"
    assert config.get("rest.server.port") == 8086


def test_the_working_directory_is_never_searched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # a decoy in the working directory, nothing next to the application file
    write(str(tmp_path / "cwd" / "resources" / "application.yml"), "application:\n  name: 'decoy'\n")
    monkeypatch.chdir(tmp_path / "cwd")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    config = AppConfig(argv=[], app_dir=str(app_dir))
    assert config.source == "none"
    assert config.get("application.name") is None
    assert config.resources_dir == str(app_dir / "resources")  # where a companion file would sit


def test_a_direct_run_anchors_on_the_script_python_ran(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch):
    from mercury_composable import config as config_module
    write(str(tmp_path / "resources" / "application.yml"), "application:\n  name: 'from-script'\n")
    monkeypatch.setattr(config_module, "main_script_dir", lambda: str(tmp_path))
    config = AppConfig(argv=[])
    assert config.source == str(tmp_path / "resources" / "application.yml")
    assert config.get("application.name") == "from-script"


def test_an_interactive_session_has_no_script_and_loads_nothing(monkeypatch: pytest.MonkeyPatch):
    from mercury_composable import config as config_module
    monkeypatch.setattr(config_module, "main_script_dir", lambda: None)
    config = AppConfig(argv=[])
    assert config.source == "none"
    assert config.resources_dir is None


def test_an_explicit_file_keeps_its_companions_beside_it(tmp_path: Path):
    path = str(tmp_path / "conf" / "application.yml")
    write(path, "application:\n  name: 'explicit'\n")
    config = AppConfig(path=path, argv=[])
    assert config.source == path
    assert config.resources_dir == str(tmp_path / "conf")


APP_SCRIPT = """\
from mercury_composable import app_config
print(app_config().get("application.name"), app_config().source)
raise SystemExit(0)  # before any function registers - the configuration is the point
"""


def _app_in_a_decoy_cwd(tmp_path: Path) -> tuple[Path, Path, str]:
    """An application file with its own resources folder, and a working directory holding a decoy."""
    app = tmp_path / "app" / "app.py"
    write(str(app), APP_SCRIPT)
    write(str(tmp_path / "app" / "resources" / "application.yml"), "application:\n  name: 'from-app'\n")
    write(str(tmp_path / "cwd" / "resources" / "application.yml"), "application:\n  name: 'decoy'\n")
    return app, tmp_path / "cwd", str(tmp_path / "app" / "resources" / "application.yml")


def _run(args: list[str], cwd: Path) -> str:
    result = subprocess.run([sys.executable, *args], cwd=str(cwd), capture_output=True,
                            text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_python_app_py_resolves_next_to_the_script(tmp_path: Path):
    # `python app.py` from a decoy working directory finds the resources folder next to app.py
    app, cwd, expected = _app_in_a_decoy_cwd(tmp_path)
    assert _run([str(app)], cwd) == f"from-app {expected}"


def test_mercury_serve_resolves_next_to_the_application_file(tmp_path: Path):
    # the CLI, run from a decoy working directory, loads the resources folder next to the app
    app, cwd, expected = _app_in_a_decoy_cwd(tmp_path)
    assert _run(["-m", "mercury_composable.cli", str(app)], cwd) == f"from-app {expected}"
    # --config names another file
    other = str(tmp_path / "other.yml")
    write(other, "application:\n  name: 'other'\n")
    assert _run(["-m", "mercury_composable.cli", str(app), "--config", other], cwd) == f"other {other}"


def test_properties_format(tmp_path: Path):
    path = str(tmp_path / "application.properties")
    write(path, "# comment\nrest.server.port=8087\napplication.name=props-app\n")
    config = AppConfig(path=path, argv=[])
    assert config.get("rest.server.port") == "8087"
    assert config.get("application.name") == "props-app"


def test_d_argument_overrides_win(tmp_path: Path):
    path = str(tmp_path / "application.yml")
    write(path, "rest:\n  server:\n    port: 8086\n")
    config = AppConfig(path=path, argv=["-Drest.server.port=9999", "-Dnew.key=live"])
    assert config.get("rest.server.port") == "9999"  # -D wins over the file
    assert config.get("new.key") == "live"


def test_an_override_value_resolves_references_like_a_file_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """-Dkey='${ENV_VAR}' keeps a credential out of the process list: the reference is resolved
    in the application with the same ${ENV:default} rule as a file value - an environment
    variable, a default, another configuration key - and so is a set() value."""
    path = str(tmp_path / "application.yml")
    write(path, "peer:\n  port: 8085\n")
    monkeypatch.delenv("MERCURY_TEST_TOKEN", raising=False)
    config = AppConfig(path=path, argv=[
        "-Dpeer.url=http://127.0.0.1:${peer.port}/api",
        "-Dwith.default=${NOT_SET_ANYWHERE_EITHER:from-default}",
        "-Dtoken=${MERCURY_TEST_TOKEN}",
    ])
    assert config.get("peer.url") == "http://127.0.0.1:8085/api"
    assert config.get("with.default") == "from-default"
    assert config.get("token") is None, "an unresolved reference is no value, as in a file"
    monkeypatch.setenv("MERCURY_TEST_TOKEN", "env-only")
    assert config.get("token") == "env-only"
    config.set("peer.url", "${MERCURY_TEST_TOKEN}")
    assert config.get("peer.url") == "env-only"


def test_set_is_runtime_override(tmp_path: Path):
    path = str(tmp_path / "application.yml")
    write(path, "some:\n  key: 'original'\n")
    config = AppConfig(path=path, argv=[])
    assert config.get("some.key") == "original"
    config.set("some.key", "changed")
    assert config.get("some.key") == "changed"


def test_env_substitution_with_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = str(tmp_path / "application.yml")
    write(path, "peer:\n  url: 'http://127.0.0.1:${PEER_PORT:8085}/api/event'\n"
                "missing: '${NOT_SET_ANYWHERE}'\n")
    config = AppConfig(path=path, argv=[])
    assert config.get("peer.url") == "http://127.0.0.1:8085/api/event"
    monkeypatch.setenv("PEER_PORT", "9090")
    assert config.get("peer.url") == "http://127.0.0.1:9090/api/event"
    assert config.get("missing") is None  # unresolved whole-value ref -> None


def test_the_application_folder_is_known(tmp_path: Path):
    app_dir = tmp_path / "app"
    write(str(app_dir / "resources" / "application.yml"), "application:\n  name: 'demo-app'\n")
    assert AppConfig(argv=[], app_dir=str(app_dir)).app_dir == str(app_dir)
    # an explicit file keeps the application folder it was given - the static content folder
    # resolves under it, the companions beside the file
    other = tmp_path / "conf" / "other.yml"
    write(str(other), "application:\n  name: 'other'\n")
    config = AppConfig(str(other), argv=[], app_dir=str(app_dir))
    assert config.app_dir == str(app_dir)
    assert config.resources_dir == str(tmp_path / "conf")


# ---- the shared vectors: one file, read the same way by both packs ----

@pytest.fixture(scope="module")
def vectors() -> dict[str, Any]:
    with open(VECTORS, encoding="utf-8") as f:
        return json.load(f)


def loaded(tmp_path: Path, text: str, overrides: dict[str, str] | None = None) -> AppConfig:
    """The configuration of an application.yml with this text, under these -D overrides."""
    path = str(tmp_path / "application.yml")
    write(path, text)
    return AppConfig(path=path, argv=[f"-D{key}={value}" for key, value in (overrides or {}).items()])


def test_the_vector_file_is_the_one_the_node_twin_runs(vectors: dict[str, Any]):
    digest = hashlib.sha256(VECTORS.read_bytes()).hexdigest()
    assert digest == VECTORS_SHA256, "update both packs' pins when the shared file changes"
    assert vectors["version"] == 2


def test_vectors_scalar_cases(vectors: dict[str, Any], tmp_path: Path):
    """What a setting's reader receives for every scalar of the list: the kind of value from
    ``get``, the text from ``get_property`` - or a file that does not load. The expected values
    are those of YAML 1.2.2's core schema, from a reference written from the specification."""
    for case in vectors["scalar_cases"]:
        text = f"k: {case['yaml']}\n"
        if case["kind"] == "error":
            with pytest.raises(yaml.YAMLError):
                loaded(tmp_path, text)
            continue
        config = loaded(tmp_path, text)
        assert KINDS[type(config.get("k"))] == case["kind"], case["yaml"]
        assert config.get_property("k") == case["text"], case["yaml"]


def test_vectors_key_cases(vectors: dict[str, Any], tmp_path: Path):
    for case in vectors["key_cases"]:
        config = loaded(tmp_path, case["yaml"])
        for key, expected in case["expect"].items():
            assert config.get_property(key) == expected, (case["name"], key)
        assert config.exists("") is False, case["name"]


def test_vectors_reference_cases(vectors: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for case in vectors["reference_cases"]:
        with monkeypatch.context() as patch:
            for name in case.get("unset", []):
                patch.delenv(name, raising=False)
            for name, value in case.get("env", {}).items():
                patch.setenv(name, value)
            config = loaded(tmp_path, case["file"], case.get("overrides"))
            defaults = case.get("defaults", {})
            for key, expected in case["expect"].items():
                assert config.get_property(key, defaults.get(key)) == expected, (case["name"], key)
                if key in defaults:
                    # a key read with a default gives the same from get: the cases with one hold text
                    assert config.get(key, defaults[key]) == expected, (case["name"], key)
            for key, kind in case.get("kinds", {}).items():
                assert KINDS[type(config.get(key))] == kind, (case["name"], key)


def test_vectors_default_cases(vectors: dict[str, Any], tmp_path: Path):
    """A key written without a value is a key that is not there: the default, as in the engine."""
    for case in vectors["default_cases"]:
        config = loaded(tmp_path, case["file"], case.get("overrides"))
        for key, expected in case["expect"].items():
            assert config.get_property(key, case["defaults"][key]) == expected, (case["name"], key)
            assert config.get(key, case["defaults"][key]) == expected, (case["name"], key)


def test_the_spellings_of_yaml_1_1_are_text_and_a_leading_zero_is_no_octal(tmp_path: Path):
    """The file is read by YAML 1.2.2: what only YAML 1.1 takes for a boolean or a number is text,
    ``010`` is ten, ``0o10`` is eight, and ``<<`` is a key like any other."""
    config = loaded(tmp_path, "a: yes\nb: 16_000\nc: 1:30\nd: 0b101\ne: 2026-11-30\nf: 010\ng: 0o10\n"
                              "h: =\ni: On\nj: 0x1F\nk: 1e3\n<<:\n  x: 1\n")
    assert {key: config.get(key) for key in "abcdehi"} == {
        "a": "yes", "b": "16_000", "c": "1:30", "d": "0b101", "e": "2026-11-30", "h": "=", "i": "On"}
    assert [config.get(key) for key in "fgj"] == [10, 8, 31]
    assert config.get_property("k") == "1000.0"
    assert config.get("<<.x") == 1


def test_a_companion_file_is_read_by_the_same_reader():
    """``load_yaml`` reads any YAML text of the pack - a companion file of an extension too - and
    ``property_text`` gives the text a setting reads of a value that is not text."""
    data = load_yaml("a: 010\nb: 1.0\nc: yes\nd: ~\ne: [true, 2.50, 0o17]\nf:\n  g: 1e3\n")
    assert data == {"a": 10, "b": 1.0, "c": "yes", "d": None, "e": [True, 2.5, 15], "f": {"g": 1000.0}}
    assert [property_text(value) for value in (data["a"], data["b"], data["e"][0], data["e"][1], data["f"]["g"])] \
        == ["10", "1.0", "true", "2.5", "1000.0"]
    assert load_yaml("") is None
    with pytest.raises(yaml.YAMLError):
        load_yaml("a: !!binary aGVsbG8=\n")


def test_a_tag_outside_the_core_schema_does_not_load(tmp_path: Path):
    """The core schema's tags and no other: a scalar under one is valid when its content is one
    of the tag's forms, and under ``!`` it is text."""
    config = loaded(tmp_path, "a: !!float 1\nb: !!int '0x1F'\nc: !!str 010\nd: ! 010\ne: !!null ~\n")
    assert [config.get_property(key) for key in "abcde"] == ["1.0", "31", "010", "010", None]
    for text in ("a: !!binary aGVsbG8=\n", "a: !!timestamp 2026-11-30\n", "a: !!set {a, b}\n", "a: !!int 1_0\n",
                 "a: !!bool yes\n", "a: !custom x\n"):
        with pytest.raises(yaml.YAMLError):
            loaded(tmp_path, text)


def test_a_value_its_references_leave_empty_reads_as_its_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """``'${NAME:}'`` is the idiom for an optional setting: unset, the key reads as its default,
    as in the Java engine; an empty text written as one stays an empty text."""
    monkeypatch.delenv("MERCURY_TEST_EFFORT", raising=False)
    config = loaded(tmp_path, "llm.effort: '${MERCURY_TEST_EFFORT:}'\nliteral: ''\n")
    assert config.get("llm.effort") is None
    assert config.get("llm.effort", "medium") == "medium"
    assert config.get_property("llm.effort", "medium") == "medium"
    assert config.get_property("literal", "dflt") == ""
    # where a text is resolved, not a key read, nothing changes: an empty text stays one
    assert config.resolve_property("${MERCURY_TEST_EFFORT:}") == ""
    monkeypatch.setenv("MERCURY_TEST_EFFORT", "high")
    assert config.get("llm.effort", "medium") == "high"


def test_an_override_set_to_none_clears_the_key(tmp_path: Path):
    """``set(key, None)`` leaves the key without a value - its default - and never uncovers the
    value the file holds; a later ``set`` gives it one again."""
    config = loaded(tmp_path, "a: text\nuses: ${a:fallback}\n")
    assert config.get("a", "dflt") == "text"
    config.set("a", None)
    assert config.get("a", "dflt") == "dflt"
    assert config.get("a") is None
    assert config.get_property("a", "dflt") == "dflt"
    assert config.get("uses") == "fallback"
    assert config.exists("a") is True
    config.set("a", "again")
    assert config.get("a", "dflt") == "again"


def test_vectors_number_duration_and_switch_cases(vectors: dict[str, Any]):
    for case in vectors["whole_number_cases"]:
        assert whole_number(case["value"]) == case["number"], case
    for case in vectors["duration_cases"]:
        assert duration_ms(case["value"]) == case["ms"], case
    for case in vectors["switch_cases"]:
        assert switch_value(case["value"], case["default"]) is case["switch"], case


def test_a_reference_sees_a_d_argument_and_a_set_override(tmp_path: Path):
    """``${flag:false}`` with ``-Dflag=true`` is true, as in the Java engine, where a reference
    reads the system property before the file; ``set`` is the same override, made at run time."""
    text = "flag: false\nuses: ${flag:false}\nother: ${late:none}\n"
    assert loaded(tmp_path, text).get("uses") is False
    config = loaded(tmp_path, text, {"flag": "true"})
    assert config.get("uses") == "true"
    assert config.get("other") == "none"
    config.set("late", "set")
    assert config.get("other") == "set"
    config.set("flag", False)
    assert config.get("uses") is False


def test_a_reference_loop_is_logged_and_has_no_value(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    config = loaded(tmp_path, "a: ${b:1}\nb: ${a:2}\nc: ${c}\n")
    with caplog.at_level(logging.WARNING, logger="mercury.config"):
        assert config.get("a") == "2"
        assert config.get("c", "default") == "default"
    assert [record.getMessage() for record in caplog.records] == \
        ["Config loop for 'a' detected", "Config loop for 'c' detected"]


def test_resolve_property_is_the_text_a_value_reads_as(tmp_path: Path):
    config = loaded(tmp_path, "flag: true\nrate: 1.0\n")
    assert config.resolve_text("${flag}") is True
    assert config.resolve_property("${flag}") == "true"
    assert config.resolve_text("${rate}") == 1.0
    assert config.resolve_property("${rate}") == "1.0"
    assert config.resolve_property("is ${flag} at ${rate}") == "is true at 1.0"
    assert config.resolve_property("${NOT_SET_ANYWHERE}") is None
    assert config.resolve_property("plain") == "plain"
