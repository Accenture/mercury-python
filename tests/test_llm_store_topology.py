"""The transcript store on a regular Redis and on a Redis Cluster, and across a failover.

The maintainer's rule for the family: every Redis client supports a regular Redis with replicas
for failover and a Redis Cluster for sharding. The store takes the engines' three cluster keys
under its own prefix: ``cluster.detect: auto``, the default, asks the server which one it is at
the first command; any other value leaves the choice to ``cluster.mode``; ``cluster.nodes`` names
the seeds. Every operation is one command or one script on one key, so on a cluster each goes to
the node of its key.

A regular Redis with replicas fails over by promoting a replica. Where the old primary stays up
and a connection to it stays open, every write is refused with READONLY and nothing drops: the
store then closes its connections and sends the write once more.

These tests run without a server. The store was driven on a Redis Cluster and on a primary with a
replica, across four forms of failover, when the change was made; the helper's README says how
to point ``test_loop_contract_on_a_live_redis`` at either.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

import pytest
from patching import set_attribute
from redis.asyncio.connection import SSLConnection
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ReadOnlyError, ResponseError
from test_llm_helper import _record, helper
from test_llm_store_auth import _REDIS_AWS, _fixed_signer

from mercury_composable import AppException

_REDIS = {"llm.transcript.store": "redis"}
_READ_ONLY = "You can't write against a read only replica."
# what a server older than Redis 7 answers to a script that a read-only replica refuses
_WRAPPED = (
    "Error running script (call to f_acd64d991c5c6d2d9805354ca281c9ed2e60db6f): "
    f"@user_script:11: @user_script: 11: -READONLY {_READ_ONLY}"
)


def _settings(monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]) -> None:
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(
        monkeypatch, helper, "_prop", lambda key, default=None: settings.get(key, default)
    )


class _Asked:
    """A regular client in the place of the one the store built: it answers INFO cluster, or
    fails to, and counts what it was asked."""

    def __init__(self, answer: Any) -> None:
        self._answer = answer
        self.asked = 0
        self.pings = 0
        self.closed = False

    async def info(self, section: str) -> dict[str, Any]:
        assert section == "cluster"
        self.asked += 1
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer

    async def ping(self) -> bool:
        self.pings += 1
        return True

    async def aclose(self) -> None:
        self.closed = True


class _Cluster:
    """The cluster client's constructor, recorded."""

    made: ClassVar[list[_Cluster]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.pings = 0
        _Cluster.made.append(self)

    async def ping(self) -> bool:
        self.pings += 1
        return True


@pytest.fixture
def cluster_client(monkeypatch: pytest.MonkeyPatch) -> list[_Cluster]:
    import redis.asyncio.cluster as redis_cluster

    _Cluster.made = []
    monkeypatch.setattr(redis_cluster, "RedisCluster", _Cluster)
    return _Cluster.made


# --- which topology ----------------------------------------------------------------------------


async def test_the_first_command_asks_the_server_and_a_cluster_gets_the_cluster_client(
    monkeypatch: pytest.MonkeyPatch, cluster_client: list[_Cluster]
) -> None:
    settings = {
        **_REDIS,
        "llm.transcript.redis.host": "redis.internal",
        "llm.transcript.redis.port": "6380",
        "llm.transcript.redis.username": "llm-helper",
        "llm.transcript.redis.password": "test-only-password",
        "llm.transcript.redis.ssl": "true",
        "llm.transcript.redis.database": "2",
        "llm.transcript.redis.timeout.ms": "1500",
    }
    _settings(monkeypatch, settings)
    store = helper.get_store()
    assert cluster_client == [], "nothing is asked and nothing is built before the first command"
    regular = _Asked({"cluster_enabled": 1})
    store._client = regular
    await store.ping()
    await store.ping()
    assert regular.asked == 1, "asked once"
    assert regular.closed, "the regular client is closed when the server is a cluster"
    assert regular.pings == 0
    assert len(cluster_client) == 1
    made = cluster_client[0]
    assert store._client is made
    assert made.pings == 2
    # the same connection settings; a cluster is database 0, so the database key is not passed
    assert made.kwargs == {
        "host": "redis.internal",
        "port": 6380,
        "ssl": True,
        "socket_timeout": 1.5,
        "socket_connect_timeout": 1.5,
        "decode_responses": True,
        "username": "llm-helper",
        "password": "test-only-password",
    }


async def test_a_regular_redis_keeps_the_client_it_was_asked_through(
    monkeypatch: pytest.MonkeyPatch, cluster_client: list[_Cluster]
) -> None:
    _settings(monkeypatch, _REDIS)
    store = helper.get_store()
    regular = _Asked({"cluster_enabled": 0})
    store._client = regular
    await store.ping()
    await store.ping()
    assert (regular.asked, regular.pings, regular.closed) == (1, 2, False)
    assert store._client is regular
    assert cluster_client == []


@pytest.mark.parametrize(("mode", "expect_cluster"), [("false", False), ("true", True)])
async def test_a_server_that_does_not_say_leaves_the_choice_to_cluster_mode(
    monkeypatch: pytest.MonkeyPatch,
    cluster_client: list[_Cluster],
    caplog: pytest.LogCaptureFixture,
    mode: str,
    expect_cluster: bool,
) -> None:
    """INFO is not permitted to the store's user: the server answered and did not say."""
    _settings(monkeypatch, {**_REDIS, "llm.transcript.redis.cluster.mode": mode})
    store = helper.get_store()
    refused = "this user has no permissions to run the 'info' command"
    regular = _Asked(ResponseError(refused))
    store._client = regular
    caplog.set_level(logging.WARNING)
    await store.ping()
    assert (len(cluster_client) == 1) is expect_cluster
    assert regular.closed is expect_cluster
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    expected = (
        "transcript store did not say whether it is a Redis Cluster - ResponseError; "
        f"llm.transcript.redis.cluster.mode decides: {mode}"
    )
    assert warnings == [expected], "named by its type: a server's message may quote what was sent"
    assert refused not in caplog.text


async def test_a_server_that_cannot_be_reached_is_asked_again_by_the_next_command(
    monkeypatch: pytest.MonkeyPatch, cluster_client: list[_Cluster]
) -> None:
    _settings(monkeypatch, _REDIS)
    store = helper.get_store()
    down = _Asked(RedisConnectionError("Error 61 connecting to 127.0.0.1:6379"))
    store._client = down
    for _ in range(2):
        with pytest.raises(RedisConnectionError):
            await store.ping()
    assert down.asked == 2, "no answer is no choice: each command asks"
    assert down.pings == 0
    assert cluster_client == []
    back = _Asked({"cluster_enabled": 0})
    store._client = back
    await store.ping()
    assert (back.asked, back.pings) == (1, 1)


@pytest.mark.parametrize("detect", ["off", "false", "manual"])
async def test_any_other_value_of_cluster_detect_asks_nothing_and_cluster_mode_decides(
    monkeypatch: pytest.MonkeyPatch, cluster_client: list[_Cluster], detect: str
) -> None:
    """As in the engines: auto asks, anything else leaves it to the boolean."""
    _settings(monkeypatch, {**_REDIS, "llm.transcript.redis.cluster.detect": detect})
    store = helper.get_store()
    assert cluster_client == []
    regular = _Asked({"cluster_enabled": 1})
    store._client = regular
    await store.ping()
    assert (regular.asked, regular.pings) == (0, 1)

    _settings(
        monkeypatch,
        {
            **_REDIS,
            "llm.transcript.redis.cluster.detect": detect,
            "llm.transcript.redis.cluster.mode": "true",
        },
    )
    store = helper.get_store()
    assert len(cluster_client) == 1, "the cluster client is built at the start"
    assert store._client is cluster_client[0]
    assert (cluster_client[0].kwargs["host"], cluster_client[0].kwargs["port"]) == (
        "127.0.0.1",
        6379,
    )


def test_cluster_detect_is_auto_by_default_and_in_any_letter_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for settings in (_REDIS, {**_REDIS, "llm.transcript.redis.cluster.detect": " AUTO "}):
        _settings(monkeypatch, settings)
        assert helper.get_store()._topology is not None
    _settings(monkeypatch, {**_REDIS, "llm.transcript.redis.cluster.detect": "off"})
    assert helper.get_store()._topology is None


def test_the_seeds_of_a_cluster_are_its_startup_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real cluster client: it connects at its first command, so none is needed to build it."""
    _settings(
        monkeypatch,
        {
            **_REDIS,
            "llm.transcript.redis.cluster.detect": "off",
            "llm.transcript.redis.cluster.mode": "true",
            "llm.transcript.redis.port": "6400",
            "llm.transcript.redis.cluster.nodes": " shard-a.internal:6379 , shard-b.internal,",
            "llm.transcript.redis.username": "llm-helper",
            "llm.transcript.redis.password": "test-only-password",
            "llm.transcript.redis.timeout.ms": "1500",
        },
    )
    client = helper.get_store()._client
    assert type(client).__name__ == "RedisCluster"
    assert sorted(client.nodes_manager.startup_nodes) == [
        "shard-a.internal:6379",
        "shard-b.internal:6400",
    ], "the seeds and not the store's own host; a seed without a port takes the store's port"
    kwargs = client.connection_kwargs
    assert (kwargs["username"], kwargs["password"]) == ("llm-helper", "test-only-password")
    assert (kwargs["socket_timeout"], kwargs["socket_connect_timeout"]) == (1.5, 1.5)
    assert kwargs["decode_responses"] is True


@pytest.mark.parametrize("seeds", ["shard-a.internal:", ":6379", "a:b", "a:0", "a:65536", "a:-1"])
def test_seeds_that_are_not_host_and_port_stop_the_start_by_name(
    monkeypatch: pytest.MonkeyPatch, seeds: str
) -> None:
    _settings(monkeypatch, {**_REDIS, "llm.transcript.redis.cluster.nodes": seeds})
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert raised.value.status == 500
    assert raised.value.message == (
        "llm.transcript.redis.cluster.nodes must be host:port,host:port"
    )


def test_cluster_mode_is_a_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, {**_REDIS, "llm.transcript.redis.cluster.mode": "yes"})
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert raised.value.status == 500
    assert "llm.transcript.redis.cluster.mode" in raised.value.message


def test_a_token_signs_in_on_every_node_of_a_cluster_with_the_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The token source and the retry of a refused sign-in, on the cluster client: its nodes
    make their connections from the retrying class - the nodes it starts from, and through the
    shared settings the ones it finds."""
    made: list[tuple[Any, ...]] = []
    set_attribute(monkeypatch, helper, "elasticache_signer", _fixed_signer(made))
    _settings(
        monkeypatch,
        {
            **_REDIS_AWS,
            "llm.transcript.redis.cluster.detect": "off",
            "llm.transcript.redis.cluster.mode": "true",
        },
    )
    client = helper.get_store()._client
    assert type(client).__name__ == "RedisCluster"
    kwargs = client.connection_kwargs
    assert kwargs.get("password") is None
    assert kwargs["credential_provider"].get_credentials() == ("llm-helper", "test-token")
    retry = kwargs["connection_class"]
    assert issubclass(retry, SSLConnection)
    assert retry.__name__ == "SignInRetrySSLConnection"
    nodes = list(client.nodes_manager.startup_nodes.values())
    assert nodes, "the store's host and port are the one seed"
    assert all(node.connection_class is retry for node in nodes)


# --- a failover of a regular Redis ---------------------------------------------------------------


class _Pool:
    def __init__(self) -> None:
        self.disconnects = 0

    async def disconnect(self) -> None:
        self.disconnects += 1


class _Refusing:
    """A regular client whose writes are refused a number of times, as by a server that became
    a read-only replica, and then accepted."""

    def __init__(self, refusals: list[Exception], cluster: bool = False) -> None:
        self._refusals = refusals
        self.sent: list[str] = []
        if not cluster:
            self.connection_pool = _Pool()

    def _answer(self, command: str, value: Any) -> Any:
        self.sent.append(command)
        if self._refusals:
            raise self._refusals.pop(0)
        return value

    async def eval(self, *_args: Any) -> int:
        return self._answer("EVAL", 1)

    async def delete(self, _key: str) -> int:
        return self._answer("DEL", 1)

    async def expire(self, _key: str, _seconds: int) -> bool:
        return self._answer("EXPIRE", True)

    async def set(self, *_args: Any, **_kwargs: Any) -> bool:
        return self._answer("SET", True)

    async def hget(self, _key: str, _field: str) -> None:
        return self._answer("HGET", None)


@pytest.mark.parametrize(
    "refusal",
    [ReadOnlyError(_READ_ONLY), ResponseError(_WRAPPED)],
    ids=["READONLY", "wrapped in a script's error by a server older than Redis 7"],
)
async def test_a_write_that_a_read_only_replica_refuses_is_sent_once_more_on_a_new_connection(
    refusal: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    conversation = "a" * 32
    client = _Refusing([refusal])
    store = helper.RedisStore(client)
    caplog.set_level(logging.WARNING)
    assert await store.save(conversation, 0, _record(1), 60) is True
    assert client.sent == ["EVAL", "EVAL"], "refused, then sent once more"
    assert client.connection_pool.disconnects == 1, "the connections are closed in between"
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    expected = (
        "transcript store refused a write as a read-only replica - its primary has moved; "
        "connecting again"
    )
    assert warnings == [expected]


async def test_every_write_of_the_store_follows_the_primary() -> None:
    conversation = "b" * 32
    for send, command in (
        (lambda store: store.mark_audited(conversation, 1), "EVAL"),
        (lambda store: store.release(conversation, 0), "DEL"),
        (lambda store: store.release(conversation, 60), "EXPIRE"),
        (lambda store: store.sweep_lock(1000), "SET"),
    ):
        client = _Refusing([ReadOnlyError(_READ_ONLY)])
        await send(helper.RedisStore(client))
        assert client.sent == [command, command], command
        assert client.connection_pool.disconnects == 1, command


async def test_a_server_that_stays_read_only_is_refused_and_costs_one_reconnect_in_the_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The address has not moved yet: the new connection reaches the same server. The caller
    sees the refusal, and a connection just opened is kept."""
    conversation = "c" * 32
    now = [100.0]
    set_attribute(monkeypatch, helper.time, "monotonic", lambda: now[0])
    client = _Refusing([ReadOnlyError(_READ_ONLY) for _ in range(5)])
    store = helper.RedisStore(client)
    with pytest.raises(ReadOnlyError):
        await store.save(conversation, 0, _record(1), 60)
    assert client.sent == ["EVAL", "EVAL"]
    assert client.connection_pool.disconnects == 1
    now[0] += helper.READ_ONLY_HOLD_S / 2
    with pytest.raises(ReadOnlyError):
        await store.save(conversation, 0, _record(1), 60)
    assert client.sent == ["EVAL", "EVAL", "EVAL"], "not sent again inside the hold"
    assert client.connection_pool.disconnects == 1
    # past the hold the next refusal connects again, and the address now leads to the primary
    now[0] += helper.READ_ONLY_HOLD_S
    client._refusals[:] = [ReadOnlyError(_READ_ONLY)]
    assert await store.save(conversation, 0, _record(1), 60) is True
    assert client.connection_pool.disconnects == 2


async def test_another_answer_of_the_server_is_no_failover() -> None:
    conversation = "d" * 32
    wrong = ResponseError("WRONGTYPE Operation against a key holding the wrong kind of value")
    client = _Refusing([wrong])
    with pytest.raises(ResponseError):
        await helper.RedisStore(client).save(conversation, 0, _record(1), 60)
    assert client.sent == ["EVAL"]
    assert client.connection_pool.disconnects == 0


async def test_a_read_is_not_sent_again() -> None:
    """A replica serves a read; a read that fails is the caller's to see."""
    client = _Refusing([ReadOnlyError(_READ_ONLY)])
    with pytest.raises(ReadOnlyError):
        await helper.RedisStore(client).load("e" * 32)
    assert client.sent == ["HGET"]
    assert client.connection_pool.disconnects == 0


async def test_a_cluster_client_is_left_to_follow_its_own_failover() -> None:
    """The cluster client follows the failover of a shard by the cluster's redirects; it has no
    one connection pool for the store to close."""
    client = _Refusing([ReadOnlyError(_READ_ONLY)], cluster=True)
    with pytest.raises(ReadOnlyError):
        await helper.RedisStore(client).save("f" * 32, 0, _record(1), 60)
    assert client.sent == ["EVAL"]
