"""The health checks of the LLM helper's two stores (issue #107): ``llm.transcript.health`` for the
transcript store and ``llm.audit.health`` for the transcript audit store.

The maintainer's rule: a health check for a data store uses the lightest means to test that the
database is available, and signs in with the credentials the store is given. So each check is one
round trip through the store's own client - ``PING``, ``SELECT 1`` - within a deadline of its own,
and the reply names a failure by its type, never by the driver's message.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from patching import set_attribute
from redis.exceptions import AuthenticationError
from redis.exceptions import ConnectionError as RedisConnectionError
from test_llm_helper import _fake_redis, helper
from test_transcript_audit import _FakePool

from mercury_composable import AppException, default_registry
from mercury_composable.config import load_yaml

_SHIPPED = Path(__file__).resolve().parent.parent / "extensions" / "llm-helper" / "resources"
_INFO = {"type": "info"}
_HEALTH = {"type": "health"}
_TIMEOUT_KEY = "llm.transcript.health.timeout.ms"
_PROBES: list[dict[str, asyncio.Task[None]]] = []  # the probes of a test, for its end


@pytest.fixture(autouse=True)
async def _no_probe_outlives_its_test() -> AsyncIterator[None]:
    """A probe that outlasts its deadline is left to end by itself; a test ends it."""
    yield
    for probes in _PROBES:
        for task in probes.values():
            task.cancel()
    _PROBES.clear()


def _configure(monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]) -> None:
    """The helper's settings for one test, and no probe or outcome left from another."""
    set_attribute(monkeypatch, helper, "_prop", lambda key, default=None: settings.get(key, default))
    probes: dict[str, asyncio.Task[None]] = {}
    _PROBES.append(probes)
    set_attribute(monkeypatch, helper, "_probes", probes)
    set_attribute(monkeypatch, helper, "_failing", {})


class _Redis:
    """A Redis client whose PING answers, fails or does not come back."""

    def __init__(self, error: Exception | None = None, hang_s: float = 0.0) -> None:
        self.error = error
        self.hang_s = hang_s
        self.pings = 0

    async def ping(self) -> bool:
        self.pings += 1
        if self.hang_s:
            await asyncio.sleep(self.hang_s)
        if self.error is not None:
            raise self.error
        return True


class PoolTimeout(Exception):
    """Stands for psycopg_pool.PoolTimeout, whose first line a log may carry."""


class OperationalError(Exception):
    """Stands for psycopg.OperationalError with the database's SQLSTATE."""

    sqlstate = "28P01"


class _DownPool:
    """A pool that has no connection to give."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.waited: list[float | None] = []

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[Any]:
        self.waited.append(timeout)
        raise self.error
        yield  # pragma: no cover - a generator by contract; nothing is ever given


def _lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [(record.levelname, record.getMessage()) for record in caplog.records
            if record.name == helper.log.name]  # fmt: skip


# --- the two functions ------------------------------------------------------------------------


def test_the_two_checks_are_private_functions_of_the_helper() -> None:
    for route, handler in (
        ("llm.transcript.health", helper.llm_transcript_health),
        ("llm.audit.health", helper.llm_audit_health),
    ):
        service = default_registry.get(route)
        assert service is not None, route
        assert service.private
        assert service.instances == 5
        assert service.handler is handler


async def test_a_store_that_is_not_in_use_says_so_and_is_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both functions are registered whatever the settings say: a route that /health lists and does
    not find is a 404 and DOWN, so a store that is not configured answers, and answers 200."""
    _configure(monkeypatch, {})
    assert await helper.llm_transcript_health(_INFO, None) == {
        "service": "llm.transcript.store", "href": "http://127.0.0.1", "store": "none",
    }  # fmt: skip
    assert await helper.llm_transcript_health(_HEALTH, None) == "transcript store not in use"
    assert await helper.llm_audit_health(_INFO, None) == {
        "service": "llm.transcript.audit", "href": "http://127.0.0.1", "audit": "none",
    }  # fmt: skip
    assert await helper.llm_audit_health(_HEALTH, None) == "transcript audit store not in use"


# --- the transcript store ---------------------------------------------------------------------


async def test_the_memory_store_is_up_without_a_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, {"llm.transcript.store": "memory"})
    set_attribute(monkeypatch, helper, "_store", helper.MemoryStore())
    assert (await helper.llm_transcript_health(_INFO, None))["store"] == "memory"
    assert await helper.llm_transcript_health(_HEALTH, None) == "transcript store memory is running fine"


async def test_the_redis_store_is_checked_with_one_ping_through_its_own_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch, {"llm.transcript.store": "redis"})
    client = _Redis()
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(client))
    assert await helper.llm_transcript_health(_HEALTH, None) == "transcript store redis is running fine"
    assert client.pings == 1
    # and against a Redis that speaks the protocol
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(_fake_redis()))
    assert await helper.llm_transcript_health(_HEALTH, None) == "transcript store redis is running fine"


async def test_a_store_that_does_not_answer_is_a_503_by_type_and_never_by_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/health is read without a sign-in, and a driver's message names the host, the port and the
    user: the reply carries the error's type."""
    _configure(monkeypatch, {"llm.transcript.store": "redis"})
    refused = RedisConnectionError("Error 61 connecting to cache.internal:6379. Connection refused.")
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(_Redis(error=refused)))
    with pytest.raises(AppException) as caught:
        await helper.llm_transcript_health(_HEALTH, None)
    assert caught.value.status == 503
    assert caught.value.message == "transcript store redis not answering - ConnectionError"


async def test_a_store_that_hangs_is_a_503_at_the_checks_own_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store's own timeout is seconds long, and a probe of a container manager gives up after one:
    the check has a deadline of its own, and its reply does not wait for the round trip to end."""
    _configure(monkeypatch, {"llm.transcript.store": "redis", _TIMEOUT_KEY: "50"})
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(_Redis(hang_s=30.0)))
    started = time.monotonic()
    with pytest.raises(AppException) as caught:
        await helper.llm_transcript_health(_HEALTH, None)
    assert time.monotonic() - started < 1.0
    assert caught.value.status == 503
    assert caught.value.message == "transcript store redis not answering - TimeoutError"


async def test_one_probe_is_in_flight_per_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Checks that arrive while a probe is on its way wait for that one: a store that is slow is
    not asked once more by every probe of the container manager."""
    _configure(monkeypatch, {"llm.transcript.store": "redis"})
    client = _Redis(hang_s=0.1)
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(client))
    replies = await asyncio.gather(*(helper.llm_transcript_health(_HEALTH, None) for _ in range(3)))
    assert replies == ["transcript store redis is running fine"] * 3
    assert client.pings == 1
    await helper.llm_transcript_health(_HEALTH, None)
    assert client.pings == 2, "a check after the probe ended asks the store again"


async def test_a_check_that_shares_a_probe_which_ran_out_of_time_is_a_503_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch, {"llm.transcript.store": "redis", _TIMEOUT_KEY: "50"})
    client = _Redis(hang_s=30.0)
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(client))
    outcomes = await asyncio.gather(
        *(helper.llm_transcript_health(_HEALTH, None) for _ in range(2)), return_exceptions=True
    )
    assert [type(outcome) for outcome in outcomes] == [AppException, AppException]
    assert {outcome.message for outcome in outcomes if isinstance(outcome, AppException)} == {
        "transcript store redis not answering - TimeoutError"
    }
    assert client.pings == 1


async def test_a_change_of_the_stores_state_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A container manager asks every few seconds: the log tells when a store stopped answering and
    when it answered again, never every probe."""
    _configure(monkeypatch, {"llm.transcript.store": "redis"})
    client = _Redis(error=RedisConnectionError("Error 61 connecting to cache.internal:6379."))
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(client))
    caplog.set_level(logging.INFO, logger=helper.log.name)
    for _ in range(3):
        with pytest.raises(AppException):
            await helper.llm_transcript_health(_HEALTH, None)
    assert _lines(caplog) == [(
        "WARNING",
        "transcript store redis not answering - ConnectionError: Error 61 connecting to cache.internal:6379.",
    )]  # fmt: skip
    client.error = None
    for _ in range(3):
        await helper.llm_transcript_health(_HEALTH, None)
    assert _lines(caplog)[1:] == [("INFO", "transcript store redis answering again")]


async def test_a_probe_that_ends_after_the_deadline_tells_the_log_why(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A Redis client retries a refused sign-in for seconds. The check answers at its deadline, and
    the probe is left to end: what it then raises is the cause, and the log has it once."""
    _configure(monkeypatch, {"llm.transcript.store": "redis", _TIMEOUT_KEY: "50"})
    refused = AuthenticationError("invalid username-password pair or user is disabled.")
    client = _Redis(error=refused, hang_s=0.15)
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(client))
    caplog.set_level(logging.INFO, logger=helper.log.name)
    with pytest.raises(AppException) as caught:
        await helper.llm_transcript_health(_HEALTH, None)
    assert caught.value.message == "transcript store redis not answering - TimeoutError"
    await asyncio.sleep(0.2)
    why = (
        "transcript store redis not answering - AuthenticationError: invalid username-password pair "
        "or user is disabled."
    )
    assert _lines(caplog) == [
        ("WARNING", "transcript store redis not answering - TimeoutError: no answer within 50 ms"),
        ("WARNING", why),
    ]
    for _ in range(2):  # the same two kinds again: the log has told them
        with pytest.raises(AppException):
            await helper.llm_transcript_health(_HEALTH, None)
        await asyncio.sleep(0.2)
    assert len(_lines(caplog)) == 2
    assert client.pings == 3


async def test_an_answer_that_comes_after_the_deadline_is_not_the_store_answering(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(monkeypatch, {"llm.transcript.store": "redis", _TIMEOUT_KEY: "50"})
    client = _Redis(hang_s=0.15)
    set_attribute(monkeypatch, helper, "_store", helper.RedisStore(client))
    caplog.set_level(logging.INFO, logger=helper.log.name)
    with pytest.raises(AppException):
        await helper.llm_transcript_health(_HEALTH, None)
    await asyncio.sleep(0.2)
    assert [level for level, _ in _lines(caplog)] == ["WARNING"]
    client.hang_s = 0.0
    assert await helper.llm_transcript_health(_HEALTH, None) == "transcript store redis is running fine"
    assert _lines(caplog)[1:] == [("INFO", "transcript store redis answering again")]


# --- the transcript audit store ---------------------------------------------------------------


async def test_the_audit_store_is_checked_with_select_1_through_its_own_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pool's connection is open and signed in as the store is configured, so the check costs one
    round trip and signs in nowhere; it waits for a connection no longer than its deadline."""
    _configure(monkeypatch, {"llm.transcript.audit": "postgres", _TIMEOUT_KEY: "250"})
    pool = _FakePool()
    set_attribute(monkeypatch, helper, "_audit", helper.PostgresAuditStore(pool, 5.0))
    assert await helper.llm_audit_health(_INFO, None) == {
        "service": "llm.transcript.audit", "href": "http://127.0.0.1", "audit": "postgres",
    }  # fmt: skip
    reply = await helper.llm_audit_health(_HEALTH, None)
    assert reply == "transcript audit store postgres is running fine"
    assert pool.log == [("SELECT 1", None)]
    assert pool.waited == 0.2, "four fifths of the deadline for a connection, the rest for the round trip"


async def test_an_audit_store_that_does_not_answer_is_a_503_by_type_and_sqlstate(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The reply names the type and the database's SQLSTATE. The first line of the driver's message,
    which names the host and the user, goes to the log: a probe sends no data, so it quotes none."""
    _configure(monkeypatch, {"llm.transcript.audit": "postgres"})
    refused = OperationalError(
        'connection failed: connection to server at "10.0.0.7", port 5432 failed: FATAL:  password '
        'authentication failed for user "mercury"\nMultiple connection attempts failed.'
    )
    set_attribute(monkeypatch, helper, "_audit", helper.PostgresAuditStore(_DownPool(refused), 5.0))
    caplog.set_level(logging.INFO, logger=helper.log.name)
    with pytest.raises(AppException) as caught:
        await helper.llm_audit_health(_HEALTH, None)
    assert caught.value.status == 503
    assert caught.value.message == (
        "transcript audit store postgres not answering - OperationalError sqlstate=28P01"
    )
    logged = (
        "transcript audit store postgres not answering - OperationalError sqlstate=28P01: connection "
        'failed: connection to server at "10.0.0.7", port 5432 failed: FATAL:  password authentication '
        'failed for user "mercury"'
    )
    assert _lines(caplog) == [("WARNING", logged)]

    waiting = _DownPool(PoolTimeout("couldn't get a connection after 1.00 sec"))
    set_attribute(monkeypatch, helper, "_audit", helper.PostgresAuditStore(waiting, 5.0))
    with pytest.raises(AppException) as caught:
        await helper.llm_audit_health(_HEALTH, None)
    assert caught.value.message == "transcript audit store postgres not answering - PoolTimeout"
    assert waiting.waited == [0.8], "of the default deadline, one second"


async def test_the_real_pool_without_a_database_is_reported_at_the_deadline_and_stays_open() -> None:
    """psycopg_pool's own pool on a port where nothing listens: the check gives up at its own deadline,
    not at the store's timeout, and leaves the pool open and connecting."""
    psycopg_pool = pytest.importorskip("psycopg_pool")
    pool = psycopg_pool.AsyncConnectionPool(
        kwargs={"host": "127.0.0.1", "port": 9, "dbname": "x", "user": "x", "sslmode": "disable",
                "connect_timeout": 1},
        min_size=1, max_size=2, open=False, timeout=5.0,
    )  # fmt: skip
    store = helper.PostgresAuditStore(pool, 5.0)
    await pool.open(wait=False)
    try:
        started = time.monotonic()
        with pytest.raises(psycopg_pool.PoolTimeout):
            await store.ping(0.2)
        assert time.monotonic() - started < 2.0
        assert not pool.closed
    finally:
        await pool.close()


async def test_the_memory_audit_store_is_up_without_a_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, {"llm.transcript.audit": "postgres"})
    set_attribute(monkeypatch, helper, "_audit", helper.MemoryAuditStore())
    reply = await helper.llm_audit_health(_HEALTH, None)
    assert reply == "transcript audit store memory is running fine"


# --- the settings -----------------------------------------------------------------------------


async def test_a_deadline_that_is_not_a_whole_number_stops_the_start_by_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(monkeypatch, {_TIMEOUT_KEY: "soon"})
    caplog.set_level(logging.ERROR)
    with pytest.raises(SystemExit):
        await helper.settings_boot()
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == [f"llm.helper cannot start - {_TIMEOUT_KEY} must be a whole number >= 1"]


def test_the_shipped_configuration_reports_the_stores_and_lets_the_model_check_decide() -> None:
    """Listed as optional, a store that does not answer is reported and /health stays UP. Mandatory is
    the installation's choice: /livenessprobe follows /health, so a mandatory store that is down has
    every copy restarted, plain llm.chat calls included."""
    shipped = load_yaml((_SHIPPED / "application.yml").read_text(encoding="utf-8"))
    assert shipped["mandatory.health.dependencies"] == "llm.health"
    assert shipped["optional.health.dependencies"] == "llm.transcript.health, llm.audit.health"
