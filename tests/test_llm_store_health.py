"""The health checks of the LLM helper's two stores (issue #107): ``llm.transcript.health`` for the
transcript store and ``llm.audit.health`` for the transcript audit store.

The maintainer's rule: a health check for a data store uses the lightest means to test that the
database is available, and signs in with the credentials the store is given. So each check is one
round trip through the store's own client - ``PING``, ``SELECT 1`` - within a deadline of its own,
and the reply names a failure by its type, never by the driver's message.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from patching import set_attribute
from test_llm_helper import _fake_redis, helper
from test_transcript_audit import _FakePool

from mercury_composable import AppException, default_registry
from mercury_composable.config import load_yaml

_SHIPPED = Path(__file__).resolve().parent.parent / "extensions" / "llm-helper" / "resources"
_INFO = {"type": "info"}
_HEALTH = {"type": "health"}
_TIMEOUT_KEY = "llm.transcript.health.timeout.ms"
# the contract both packs repeat: the same file, byte for byte, in mercury-nodejs
_VECTORS = Path(__file__).resolve().parent / "vectors" / "llm-health-vectors.json"
_VECTORS_SHA256 = "b37c690d424178e15dcb69256fe5c16f055e9010d588b4e86ba881b4744ad206"
_SHARED: dict[str, Any] = json.loads(_VECTORS.read_text(encoding="utf-8"))
_PROBES: list[dict[str, asyncio.Task[None]]] = []  # the probes of a test, for its end


@pytest.fixture(autouse=True)
async def _no_probe_outlives_its_test() -> AsyncIterator[None]:
    """A probe that outlasts its deadline is left to end by itself; a test ends it."""
    yield
    for probes in _PROBES:
        for task in probes.values():
            task.cancel()
    _PROBES.clear()


def _configure(monkeypatch: pytest.MonkeyPatch, settings: dict[str, Any]) -> None:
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


def _failure(kind: str, message: str, sqlstate: str | None = None) -> Exception:
    """A driver's error by the name of its type - ``ConnectionError`` and ``AuthenticationError`` of
    redis-py, ``PoolTimeout`` of psycopg_pool, ``OperationalError`` of psycopg with the database's
    SQLSTATE - since a check reports the type's name and the tests need no driver to be installed."""
    attributes = {"sqlstate": sqlstate} if sqlstate else {}
    return type(kind, (Exception,), attributes)(message)


class _DownPool:
    """A pool that has no connection to give: asking for one fails, as the pool's own context
    manager does when its wait ends."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.waited: list[float | None] = []

    def connection(self, timeout: float | None = None) -> _DownPool:
        self.waited.append(timeout)
        return self

    async def __aenter__(self) -> Any:
        raise self.error

    async def __aexit__(self, *_raised: object) -> None:
        pass  # never entered, so there is nothing to leave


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
    refused = _failure("ConnectionError", "Error 61 connecting to cache.internal:6379. Connection refused.")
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
    client = _Redis(error=_failure("ConnectionError", "Error 61 connecting to cache.internal:6379."))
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
    refused = _failure("AuthenticationError", "invalid username-password pair or user is disabled.")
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
    refused = _failure(
        "OperationalError",
        'connection failed: connection to server at "10.0.0.7", port 5432 failed: FATAL:  password '
        'authentication failed for user "mercury"\nMultiple connection attempts failed.',
        sqlstate="28P01",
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

    waiting = _DownPool(_failure("PoolTimeout", "couldn't get a connection after 1.00 sec"))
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


# --- the shared contract: tests/vectors/llm-health-vectors.json -------------------------------


class _Scripted:
    """The store behind a case: each round trip does what the step's probe says. It stands for the
    Redis client (``ping``) and for the PostgreSQL pool (``connection``)."""

    def __init__(self) -> None:
        self.probe: dict[str, Any] = {}
        self.round_trips = 0
        self.waits: list[float | None] = []  # what each request for a connection was given to wait
        self.statements: list[str] = []

    async def _round_trip(self) -> None:
        probe = self.probe  # a probe in flight keeps its own script when the next step sets another
        self.round_trips += 1
        if probe.get("hangs"):
            await asyncio.Event().wait()
        if "after_ms" in probe:
            await asyncio.sleep(probe["after_ms"] / 1000)
        fails = probe.get("fails")
        if fails is not None:
            raise _failure(fails["type"], fails["message"], fails.get("sqlstate"))

    async def ping(self) -> bool:
        await self._round_trip()
        return True

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[Any]:
        self.waits.append(timeout)
        await self._round_trip()
        yield self

    async def execute(self, sql: str) -> None:
        self.statements.append(sql)


def test_the_health_vector_file_is_the_one_the_node_twin_runs() -> None:
    digest = hashlib.sha256(_VECTORS.read_bytes()).hexdigest()
    assert digest == _VECTORS_SHA256, "the shared vector file changed - update both packs"
    assert _SHARED["key"] == _TIMEOUT_KEY


@pytest.mark.parametrize("case", _SHARED["cases"], ids=lambda case: case["name"])
async def test_the_shared_health_contract(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(monkeypatch, case["config"])
    scripted = _Scripted()
    set_attribute(monkeypatch, helper, "_store",
                  helper.RedisStore(scripted) if case["config"].get("llm.transcript.store") == "redis"
                  else helper.MemoryStore())  # fmt: skip
    set_attribute(monkeypatch, helper, "_audit", helper.PostgresAuditStore(scripted, 5.0))
    check = {"llm.transcript.health": helper.llm_transcript_health,
             "llm.audit.health": helper.llm_audit_health}[case["route"]]  # fmt: skip
    caplog.set_level(logging.INFO, logger=helper.log.name)
    assert await check(_INFO, None) == case["info"]
    for number, step in enumerate(case["steps"], start=1):
        scripted.probe = step.get("probe", {})
        told = len(_lines(caplog))
        outcomes = await asyncio.gather(
            *(check(_HEALTH, None) for _ in range(step.get("together", 1))), return_exceptions=True
        )
        expect = step["expect"]
        for outcome in outcomes:
            if expect["status"] == 200:
                assert outcome == expect["message"], f"step {number}"
            else:
                assert isinstance(outcome, AppException), f"step {number}: {outcome!r}"
                assert (outcome.status, outcome.message) == (expect["status"], expect["message"])
        assert _lines(caplog)[told:] == [tuple(line) for line in step["log"]], f"step {number}"
        if "settle_ms" in step:
            told = len(_lines(caplog))
            await asyncio.sleep(step["settle_ms"] / 1000)
            assert _lines(caplog)[told:] == [tuple(line) for line in step["then_log"]], f"step {number}"
    if "round_trips" in case:
        assert scripted.round_trips == case["round_trips"]
    assert None not in scripted.waits, "the pool is asked to give up within the check's deadline"
    assert set(scripted.statements) <= {"SELECT 1"}


@pytest.mark.parametrize("entry", _SHARED["start"], ids=lambda entry: repr(entry["value"]))
async def test_the_shared_deadline_values_at_start(
    entry: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(monkeypatch, {_SHARED["key"]: entry["value"]})
    caplog.set_level(logging.ERROR)
    if entry["error"] is None:
        await helper.settings_boot()
        return
    with pytest.raises(SystemExit):
        await helper.settings_boot()
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == [f"llm.helper cannot start - {entry['error']}"]
