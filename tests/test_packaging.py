"""The package manifest names files that exist.

The build does not fail when a ``license-files`` pattern or an entry of the source
distribution's list matches no file: it publishes the distributions without that file. A
renamed license file then leaves the package with no license text, and nothing says so.
These tests fail in that case.
"""

import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _manifest() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_every_license_file_pattern_matches_a_file() -> None:
    patterns: list[str] = _manifest()["project"]["license-files"]
    assert patterns, "pyproject.toml names no license file"
    unmatched = [pattern for pattern in patterns if not any(ROOT.glob(pattern))]
    assert unmatched == [], f"license-files patterns that match no file: {unmatched}"


def test_every_entry_of_the_source_distribution_exists() -> None:
    entries: list[str] = _manifest()["tool"]["hatch"]["build"]["targets"]["sdist"]["only-include"]
    absent = [entry for entry in entries if not (ROOT / entry).exists()]
    assert absent == [], f"entries of the source distribution that do not exist: {absent}"
