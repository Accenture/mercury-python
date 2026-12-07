"""Replacing an attribute for the length of a test, on a module whose attributes an IDE cannot see.

The tests of an extension load its module from a file path, so no analyzer knows the module's
attributes and the tests type it ``Any``. An IDE reads the literal name in
``monkeypatch.setattr(target, "name", value)`` as a reference that it must resolve, and reports
every such name on one of these modules as an unresolved reference. ``set_attribute`` makes the same
call with the name as an argument, which leaves nothing to resolve. Nothing else changes: pytest
still refuses a name that the target does not have, so an attribute that is renamed fails its tests,
and the attribute is put back when the test ends.

A target that is imported in the ordinary way keeps ``monkeypatch.setattr``: there the IDE can check
the name, which is what its inspection is for.
"""

from __future__ import annotations

import pytest


def set_attribute(
    monkeypatch: pytest.MonkeyPatch, target: object, name: str, value: object
) -> None:
    """``monkeypatch.setattr(target, name, value)``, for a target that a test loaded from a file."""
    monkeypatch.setattr(target, name, value)
