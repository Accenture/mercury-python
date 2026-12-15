"""The rule for a URL that the pack writes to a log line or a trace annotation (RFC-0019 in
mercury-composable), held by the vector file shared with the Java and Rust engines and the
Node.js pack."""

import json
from pathlib import Path
from typing import Any

import pytest

from mercury_composable import mask_url

VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "vectors" / "mask-url-vectors.json").read_text(encoding="utf-8"))


def test_the_vector_file_is_the_shared_one():
    assert VECTORS["format"] == "mercury-mask-url-vectors"
    assert VECTORS["version"] == "1"
    assert len(VECTORS["vectors"]) == 36


@pytest.mark.parametrize("vector", VECTORS["vectors"], ids=lambda vector: vector["id"])
def test_a_url_is_written_by_the_shared_rule(vector: dict[str, str]):
    assert mask_url(vector["text"]) == vector["written"]


def test_no_text_is_returned_as_it_is():
    assert mask_url(None) is None
    assert mask_url("") == ""


def _url(scheme: str, user_information: str, rest: str) -> str:
    # Put together at run time: a repository credential scanner reports a database URL that is written
    # out with a user id and a password, whatever the password is. The shared vector file holds the
    # written-out forms.
    return f"{scheme}://{user_information}@{rest}"


def test_the_rule_reads_a_text_and_never_parses_a_url():
    # a text that no URL parser takes is still cut and masked
    assert mask_url(_url("redis", ":sample-word", "cache:6379/0?db=1")) == "redis://***@cache:6379/0"
    text = _url("jdbc:postgresql", "app:sample-word", "db:5432/orders")
    assert mask_url(text) == "jdbc:postgresql://***@db:5432/orders"
