"""The LLM helper's stores signing in with the cloud's workload identity - no network, no AWS account.

A store's ``auth`` setting is ``password`` (the default, the password setting as before) or ``aws``:
an IAM authentication token from the AWS credential chain at each new connection, which Amazon
ElastiCache and Amazon RDS for PostgreSQL accept in place of a password. The tests pin the token's
form against botocore's own presigner with fixed credentials and a fixed clock, the renewal of a
cached token, how each store is built with it, and that every setting it needs is checked when the
helper starts, by name.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import botocore.auth
import pytest
from botocore.credentials import Credentials
from botocore.hooks import HierarchicalEmitter
from botocore.model import ServiceId
from botocore.signers import RequestSigner
from patching import set_attribute
from redis.asyncio.connection import Connection, SSLConnection
from redis.exceptions import AuthenticationError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError
from test_llm_helper import helper

from mercury_composable import AppException

_NOW = datetime.datetime(2026, 12, 1, 12, 0, 0)
_REGION = "us-east-1"
# placeholder words: a signature needs no real key, and a test never writes the shape of one
_CREDENTIALS = Credentials("test-access-key", "test-secret-key", "session-token")


class _Session:
    """A boto3 session with fixed credentials, or none."""

    def __init__(self, credentials: Credentials | None = _CREDENTIALS) -> None:
        self._credentials = credentials

    def get_credentials(self) -> Credentials | None:
        return self._credentials

    def client(self, name: str, region_name: str) -> Any:
        import boto3.session

        # a session of its own, with this session's credentials: never boto3's default session,
        # which a test may have replaced
        credentials = self._credentials or _CREDENTIALS
        return boto3.session.Session().client(
            name,
            region_name=region_name,
            aws_access_key_id=credentials.access_key,
            aws_secret_access_key=credentials.secret_key,
            aws_session_token=credentials.token,
        )


@pytest.fixture
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda *_args, **_kw: _NOW)


def _settings(monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]) -> None:
    set_attribute(monkeypatch, helper, "_store", None)
    set_attribute(monkeypatch, helper, "_audit", None)
    set_attribute(
        monkeypatch, helper, "_prop", lambda key, default=None: settings.get(key, default)
    )


# --- the tokens ------------------------------------------------------------------------------


def test_an_elasticache_token_is_the_presigned_connect_request_botocore_makes(
    fixed_clock: None,
) -> None:
    """AWS's documented form: GET http://<cache>/?Action=connect&User=<user>, presigned with SigV4
    for elasticache, 900 seconds, without the scheme. Checked against botocore's RequestSigner,
    the other way to make it, with the same credentials and clock."""
    token = helper.elasticache_signer("transcripts", "llm-helper", _REGION, _Session())()

    events = HierarchicalEmitter()  # held here: the signer keeps only a weak reference to it
    signer = RequestSigner(
        ServiceId("elasticache"), _REGION, "elasticache", "v4", _CREDENTIALS, events
    )
    presigned = signer.generate_presigned_url(
        {
            "method": "GET",
            "url": "http://transcripts/?Action=connect&User=llm-helper",
            "body": {},
            "headers": {},
            "context": {},
        },
        operation_name="connect",
        expires_in=900,
        region_name=_REGION,
    )
    assert token == str(presigned).removeprefix("http://")
    assert not token.startswith("http")
    query = parse_qs(urlsplit("http://" + token).query)
    assert query["Action"] == ["connect"]
    assert query["User"] == ["llm-helper"]
    assert query["X-Amz-Expires"] == ["900"]
    assert query["X-Amz-Credential"] == [
        f"{_CREDENTIALS.access_key}/20261201/{_REGION}/elasticache/aws4_request"
    ]
    assert query["X-Amz-Security-Token"] == ["session-token"]


def test_an_rds_token_is_boto3s_auth_token_for_the_user_on_the_host(fixed_clock: None) -> None:
    token = helper.rds_signer("db.internal", 5432, "llm_helper", _REGION, _Session())()
    assert token.startswith("db.internal:5432/?")
    query = parse_qs(urlsplit("http://" + token).query)
    assert query["Action"] == ["connect"]
    assert query["DBUser"] == ["llm_helper"]
    assert query["X-Amz-Expires"] == ["900"]
    assert query["X-Amz-Credential"] == [
        f"{_CREDENTIALS.access_key}/20261201/{_REGION}/rds-db/aws4_request"
    ]


_SIGNERS = pytest.mark.parametrize(
    "signer",
    [
        lambda session: helper.elasticache_signer("transcripts", "u", _REGION, session),
        lambda session: helper.rds_signer("db.internal", 5432, "u", _REGION, session),
    ],
    ids=["elasticache", "rds"],
)


@_SIGNERS
def test_a_token_without_aws_credentials_is_a_503_that_names_the_chain(signer: Any) -> None:
    with pytest.raises(AppException) as raised:
        signer(_Session(credentials=None))()
    assert raised.value.status == 503
    assert raised.value.message == helper.MISSING_AWS_CREDENTIAL


@_SIGNERS
def test_a_signer_made_before_the_chain_has_credentials_signs_once_it_has_them(
    signer: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The stores are built when the helper starts, and the chain may have nothing yet - an
    instance's metadata service that answers late. A boto3 client keeps the credentials it was
    made with, so a signer that held one from the start would refuse every later token. Over a
    real boto3 session: no key in the environment, then one."""
    import boto3

    for name in [name for name in os.environ if name.startswith("AWS_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")  # no call to an instance's metadata
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    sign = signer(boto3.Session())
    with pytest.raises(AppException) as raised:
        sign()
    assert raised.value.message == helper.MISSING_AWS_CREDENTIAL
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _CREDENTIALS.access_key)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _CREDENTIALS.secret_key)
    assert "X-Amz-Signature=" in sign()


def test_a_token_is_signed_once_and_renewed_a_minute_before_it_expires() -> None:
    signed: list[float] = []
    now = [1000.0]

    def sign() -> str:
        signed.append(now[0])
        return f"token-{len(signed)}"

    token = helper.StoreToken(sign, 900, clock=lambda: now[0])
    assert token.get() == "token-1"
    now[0] += 900 - 60 - 1  # 13 min 59 s later: still the same token
    assert token.get() == "token-1"
    now[0] += 1  # 14 minutes after signing: renewed
    assert token.get() == "token-2"
    assert signed == [1000.0, 1840.0]


async def test_a_token_is_signed_off_the_event_loop() -> None:
    import threading

    threads: list[str] = []

    def sign() -> str:
        threads.append(threading.current_thread().name)
        return "token"

    assert await helper.StoreToken(sign, 900).get_async() == "token"
    assert threads != [threading.main_thread().name]


# --- the seam: a store knows a user and a token, never the cloud --------------------------------


async def test_any_token_source_signs_in_both_stores_with_no_change_to_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source registered beside aws is offered by the auth setting and used by both stores: the
    stores see a user and a token, never which cloud made it."""
    seen: list[Any] = []

    def source(endpoint: Any) -> Any:
        seen.append(endpoint)
        return helper.StoreToken(lambda: f"{endpoint.kind}-token", 3600)

    monkeypatch.setitem(helper.TOKEN_SOURCES, "test", source)
    _settings(
        monkeypatch,
        {
            "llm.transcript.store": "redis",
            "llm.transcript.redis.host": "cache.internal",
            "llm.transcript.redis.username": "llm-helper",
            "llm.transcript.redis.ssl": "true",
            "llm.transcript.redis.auth": "test",
            "llm.transcript.audit": "postgres",
            "llm.transcript.audit.postgres.host": "db.internal",
            "llm.transcript.audit.postgres.username": "llm_helper",
            "llm.transcript.audit.postgres.auth": "test",
        },
    )
    provider = helper.get_store()._client.connection_pool.connection_kwargs["credential_provider"]
    assert await provider.get_credentials_async() == ("llm-helper", "redis-token")
    settings = await helper.get_audit_store()._pool._resolve_kwargs()
    assert (settings["user"], settings["password"]) == ("llm_helper", "postgres-token")
    assert [(e.kind, e.prefix, e.host, e.port, e.user) for e in seen] == [
        ("redis", "llm.transcript.redis.", "cache.internal", 6379, "llm-helper"),
        ("postgres", "llm.transcript.audit.postgres.", "db.internal", 5432, "llm_helper"),
    ]


def test_the_auth_setting_names_every_source_it_offers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(helper.TOKEN_SOURCES, "test", lambda _endpoint: None)
    _settings(monkeypatch, {**_REDIS_AWS, "llm.transcript.redis.auth": "azure"})
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert raised.value.message == ("llm.transcript.redis.auth must be one of: password, aws, test")


# --- the transcript store on Redis -------------------------------------------------------------

_REDIS_AWS = {
    "llm.transcript.store": "redis",
    "llm.transcript.redis.host": "transcripts.cache.internal",
    "llm.transcript.redis.username": "llm-helper",
    "llm.transcript.redis.ssl": "true",
    "llm.transcript.redis.auth": "aws",
    "llm.transcript.redis.aws.cache": "transcripts",
    "llm.aws.region": _REGION,
}


def _fixed_signer(made: list[tuple[Any, ...]]) -> Any:
    def signer(*args: Any) -> Any:
        made.append(args[:-1])  # the session is the last argument
        return lambda: "test-token"

    return signer


async def test_the_redis_store_signs_in_with_a_token_from_its_credential_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[tuple[Any, ...]] = []
    set_attribute(monkeypatch, helper, "elasticache_signer", _fixed_signer(made))
    _settings(monkeypatch, _REDIS_AWS)
    store = helper.get_store()
    kwargs = store._client.connection_pool.connection_kwargs
    assert "password" not in kwargs or kwargs["password"] is None
    provider = kwargs["credential_provider"]
    assert provider.get_credentials() == ("llm-helper", "test-token")
    assert await provider.get_credentials_async() == ("llm-helper", "test-token")
    assert made == [("transcripts", "llm-helper", _REGION)]
    connection_class = store._client.connection_pool.connection_class
    assert issubclass(connection_class, SSLConnection)  # TLS, with the sign-in retry below
    assert connection_class.__name__ == "SignInRetrySSLConnection"


def test_the_redis_store_signs_in_with_its_password_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = {
        "llm.transcript.store": "redis",
        "llm.transcript.redis.username": "llm-helper",
        "llm.transcript.redis.password": "test-only-password",
    }
    _settings(monkeypatch, settings)
    pool = helper.get_store()._client.connection_pool
    kwargs = pool.connection_kwargs
    assert (kwargs["username"], kwargs["password"]) == ("llm-helper", "test-only-password")
    assert kwargs.get("credential_provider") is None
    assert pool.connection_class.__name__ == "Connection"  # a password sign-in is not retried


# --- the one retry of a refused sign-in --------------------------------------------------------


class _Handshake:
    """A connection whose handshake answers from a script: each item is an exception to raise or
    None to sign in. It signs with the store's token as redis-py's handshake does."""

    def __init__(self, answers: list[BaseException | None], token: Any) -> None:
        self.answers = answers
        self.token = token
        self.attempts: list[str] = []
        self.disconnects = 0

    async def connect(self) -> None:
        self.attempts.append(self.token.get())
        answer = self.answers.pop(0)
        if answer is not None:
            raise answer

    async def disconnect(self) -> None:
        self.disconnects += 1


def _retrying(
    answers: list[BaseException | None], monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, list[float]]:
    """A connection with the helper's sign-in retry over a scripted handshake; the pauses taken."""
    signed: list[int] = []

    def sign() -> str:
        signed.append(1)
        return f"token-{len(signed)}"

    token = helper.StoreToken(sign, 900)
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    set_attribute(monkeypatch, helper.asyncio, "sleep", pause)
    base = type("Base", (_Handshake,), {})
    connection = helper._redis_sign_in_retry(base, token)(answers, token)
    return connection, pauses


@pytest.mark.parametrize(
    "refusal",
    [
        ResponseError("IAM Authentication service is not available."),
        AuthenticationError("invalid username-password pair or user is disabled."),
    ],
    ids=["iam-service-unavailable", "token-refused"],
)
async def test_a_refused_sign_in_is_tried_once_more_with_a_new_token(
    refusal: BaseException, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The first sign-in to ElastiCache after a quiet period was refused with "IAM Authentication
    service is not available.", and the next one was accepted: the helper waits, takes a new
    token and signs in again, and the caller never sees the refusal."""
    caplog.set_level(logging.WARNING)
    connection, pauses = _retrying([refusal, None], monkeypatch)
    await connection.connect()
    assert connection.attempts == ["token-1", "token-2"]  # the retry signed a new token
    assert connection.disconnects == 1
    assert pauses == [helper.SIGN_IN_RETRY_S]
    warnings = [record.getMessage() for record in caplog.records]
    assert warnings == [
        (
            f"transcript store refused the sign-in - {type(refusal).__name__}: {refusal}; signing in "
            f"again in {helper.SIGN_IN_RETRY_S}s with a new token"
        )
    ]
    assert all("token-" not in warning for warning in warnings)


async def test_a_second_refusal_is_the_stores_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    second = ResponseError("IAM Authentication service is not available.")
    connection, pauses = _retrying([ResponseError("first"), second], monkeypatch)
    with pytest.raises(ResponseError) as raised:
        await connection.connect()
    assert raised.value is second
    assert len(connection.attempts) == 2  # one retry, never more
    assert pauses == [helper.SIGN_IN_RETRY_S]


async def test_a_dropped_connection_or_a_timeout_is_left_to_redis_pys_own_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """redis-py retries a connection error and a timeout by its own policy; this retry adds only
    the answer that refuses a sign-in."""
    connection, pauses = _retrying([RedisTimeoutError("Timeout connecting to server")], monkeypatch)
    with pytest.raises(RedisTimeoutError):
        await connection.connect()
    assert len(connection.attempts) == 1
    assert pauses == []


_IAM_NOT_AVAILABLE = b"-ERR IAM Authentication service is not available.\r\n"


class _Server:
    """A server on the loopback interface that answers each sign-in from a script - an error
    line, or None to accept it - and every other command with OK: what redis-py's handshake
    meets, over a socket. It keeps the token of every sign-in."""

    def __init__(self, answers: list[bytes | None]) -> None:
        self.answers = answers
        self.tokens: list[str] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                words: list[str] = []
                for _ in range(int(line[1:])):
                    size = int((await reader.readline())[1:])
                    words.append((await reader.readexactly(size + 2))[:-2].decode())
                command = words[0].upper()
                answer: bytes | None = b"+OK\r\n"
                if command == "AUTH" or (command == "HELLO" and "AUTH" in words):
                    self.tokens.append(words[-1])
                    answer = self.answers.pop(0)
                if answer is None:  # signed in: HELLO answers with the protocol, AUTH with OK
                    answer = b"%1\r\n$5\r\nproto\r\n:3\r\n" if command == "HELLO" else b"+OK\r\n"
                writer.write(answer)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


@contextlib.asynccontextmanager
async def _redis_py_connection(
    answers: list[bytes | None], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Any, _Server, list[float]]]:
    """redis-py's own connection class with the helper's sign-in retry, to a scripted server; the
    server, and the pauses the retry took. The stand-in of the tests above has one method that
    opens a connection; redis-py has two, and which one a caller uses differs by version."""
    signed: list[int] = []

    def sign() -> str:
        signed.append(1)
        return f"token-{len(signed)}"

    token = helper.StoreToken(sign, 900)
    pauses: list[float] = []
    sleep = asyncio.sleep

    async def pause(seconds: float) -> None:
        pauses.append(seconds)
        await sleep(0)  # the socket's work goes on; no second is waited

    set_attribute(monkeypatch, helper.asyncio, "sleep", pause)
    server = _Server(answers)
    async with await asyncio.start_server(server.serve, "127.0.0.1", 0) as listener:
        connection = helper._redis_sign_in_retry(Connection, token)(
            host="127.0.0.1",
            port=listener.sockets[0].getsockname()[1],
            socket_timeout=5,
            socket_connect_timeout=5,
            credential_provider=helper._redis_token_credentials("llm-helper", token),
        )
        try:
            yield connection, server, pauses
        finally:
            await connection.disconnect()


async def test_a_connection_that_a_command_reopens_signs_in_with_the_retry_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A command that finds its connection closed opens it again - the second try of a command
    whose connection dropped. From redis-py 6 that is ``connect_check_health()`` and never
    ``connect()``, so a retry on ``connect()`` alone handed this refusal to the turn."""
    async with _redis_py_connection([None, _IAM_NOT_AVAILABLE, None], monkeypatch) as (
        connection,
        server,
        pauses,
    ):
        await connection.connect()  # the pool's way in: signed in at once
        await connection.disconnect()  # the connection dropped
        await connection.send_command("PING")  # a command finds it closed and opens it again
        assert await connection.read_response() in ("OK", b"OK")
    assert server.tokens == ["token-1", "token-1", "token-2"]  # the retry signed a new token
    assert pauses == [helper.SIGN_IN_RETRY_S]


async def test_one_refusal_is_one_retry_whichever_method_opens_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``connect()`` opens through ``connect_check_health()`` from redis-py 6, and both carry
    the retry: a refusal is still tried once more and never once for each of them."""
    async with _redis_py_connection([_IAM_NOT_AVAILABLE, _IAM_NOT_AVAILABLE], monkeypatch) as (
        connection,
        server,
        pauses,
    ):
        with pytest.raises(ResponseError, match="IAM Authentication service is not available"):
            await connection.connect()
    assert server.tokens == ["token-1", "token-2"]
    assert pauses == [helper.SIGN_IN_RETRY_S]


_REDIS_REFUSALS = [
    (
        {"llm.transcript.redis.auth": "azure"},
        500,
        "llm.transcript.redis.auth must be one of: password, aws",
    ),
    (
        {"llm.transcript.redis.username": ""},
        500,
        (
            "llm.transcript.redis.auth aws needs llm.transcript.redis.username - the user the token "
            "signs in"
        ),
    ),
    (
        {"llm.transcript.redis.password": "test-only-password"},
        500,
        "llm.transcript.redis.auth aws signs in with a token - remove llm.transcript.redis.password",
    ),
    (
        {"llm.transcript.redis.ssl": "false"},
        500,
        (
            "llm.transcript.redis.auth aws needs llm.transcript.redis.ssl true - the token must travel "
            "over TLS"
        ),
    ),
    (
        {"llm.transcript.redis.aws.cache": ""},
        500,
        (
            "llm.transcript.redis.auth aws needs llm.transcript.redis.aws.cache - the replication "
            "group the token names"
        ),
    ),
]


@pytest.mark.parametrize(
    ("change", "status", "message"),
    _REDIS_REFUSALS,
    ids=["unknown-auth", "no-user", "password-too", "no-tls", "no-cache"],
)
def test_the_redis_store_refuses_a_sign_in_setting_by_name(
    change: dict[str, str], status: int, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, {**_REDIS_AWS, **change})
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert (raised.value.status, raised.value.message) == (status, message)


def test_signing_in_with_aws_without_a_region_is_a_503_that_names_the_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    for name in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    settings = {key: value for key, value in _REDIS_AWS.items() if key != "llm.aws.region"}
    _settings(monkeypatch, settings)
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert (raised.value.status, raised.value.message) == (503, helper.MISSING_AWS_REGION)


def test_signing_in_with_aws_without_boto3_is_a_503_that_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = helper.importlib.util.find_spec
    set_attribute(
        monkeypatch,
        helper.importlib.util,
        "find_spec",
        lambda name: None if name == "boto3" else real(name),
    )
    _settings(monkeypatch, _REDIS_AWS)
    with pytest.raises(AppException) as raised:
        helper.get_store()
    assert raised.value.status == 503
    assert "mercury-composable[aws]" in raised.value.message


async def test_a_wrong_sign_in_setting_stops_the_start_by_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _settings(monkeypatch, {**_REDIS_AWS, "llm.transcript.redis.ssl": "false"})
    set_attribute(monkeypatch, helper, "_check_settings", lambda: None)
    caplog.set_level(logging.ERROR)
    with pytest.raises(SystemExit):
        await helper.settings_boot()
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == [
        (
            "llm.helper cannot start - llm.transcript.redis.auth aws needs llm.transcript.redis.ssl "
            "true - the token must travel over TLS"
        )
    ]


# --- the audit store on PostgreSQL ---------------------------------------------------------------

_POSTGRES_AWS = {
    "llm.transcript.audit": "postgres",
    "llm.transcript.audit.postgres.host": "audit.db.internal",
    "llm.transcript.audit.postgres.port": "5432",
    "llm.transcript.audit.postgres.database": "mercury",
    "llm.transcript.audit.postgres.username": "llm_helper",
    "llm.transcript.audit.postgres.auth": "aws",
    "llm.aws.region": _REGION,
}


async def test_the_audit_store_gives_every_new_connection_a_fresh_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[tuple[Any, ...]] = []
    set_attribute(monkeypatch, helper, "rds_signer", _fixed_signer(made))
    _settings(monkeypatch, _POSTGRES_AWS)
    pool = helper.get_audit_store()._pool
    assert callable(pool.kwargs)  # psycopg_pool calls it for each connection it opens
    settings = await pool._resolve_kwargs()
    assert settings["password"] == "test-token"
    assert (settings["host"], settings["port"], settings["user"]) == (
        "audit.db.internal",
        5432,
        "llm_helper",
    )
    assert settings["sslmode"] == "require"
    assert made == [("audit.db.internal", 5432, "llm_helper", _REGION)]


def test_a_store_signs_for_its_own_region_when_one_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """llm.aws.region is the region of the Bedrock calls. A token is signed for the region its
    store runs in, so a store in another region names it under its own prefix."""
    caches: list[tuple[Any, ...]] = []
    databases: list[tuple[Any, ...]] = []
    set_attribute(monkeypatch, helper, "elasticache_signer", _fixed_signer(caches))
    set_attribute(monkeypatch, helper, "rds_signer", _fixed_signer(databases))
    _settings(
        monkeypatch,
        {
            **_REDIS_AWS,
            **_POSTGRES_AWS,
            "llm.transcript.redis.aws.region": "eu-west-1",
            "llm.transcript.audit.postgres.aws.region": "eu-central-1",
        },
    )
    helper.get_store()
    helper.get_audit_store()
    assert caches == [("transcripts", "llm-helper", "eu-west-1")]
    assert databases == [("audit.db.internal", 5432, "llm_helper", "eu-central-1")]


def test_the_audit_store_signs_in_with_its_password_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = {
        key: value
        for key, value in _POSTGRES_AWS.items()
        if key != "llm.transcript.audit.postgres.auth"
    }
    _settings(monkeypatch, {**settings, "llm.transcript.audit.postgres.password": "test-only"})
    kwargs = helper.get_audit_store()._pool.kwargs
    assert isinstance(kwargs, dict)
    assert kwargs["password"] == "test-only"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"llm.transcript.audit.postgres.ssl": "false"},
            (
                "llm.transcript.audit.postgres.auth aws needs llm.transcript.audit.postgres.ssl true - "
                "the token must travel over TLS"
            ),
        ),
        (
            {"llm.transcript.audit.postgres.password": "test-only"},
            (
                "llm.transcript.audit.postgres.auth aws signs in with a token - remove "
                "llm.transcript.audit.postgres.password"
            ),
        ),
        (
            {"llm.transcript.audit.postgres.username": ""},
            (
                "llm.transcript.audit.postgres.auth aws needs llm.transcript.audit.postgres.username - "
                "the user the token signs in"
            ),
        ),
    ],
    ids=["no-tls", "password-too", "no-user"],
)
def test_the_audit_store_refuses_a_sign_in_setting_by_name(
    change: dict[str, str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, {**_POSTGRES_AWS, **change})
    with pytest.raises(AppException) as raised:
        helper.get_audit_store()
    assert (raised.value.status, raised.value.message) == (500, message)


def test_the_helper_logs_no_token(caplog: pytest.LogCaptureFixture, fixed_clock: None) -> None:
    """The helper's own log never carries a token. botocore logs the signature it computes at
    DEBUG (``botocore.auth``), as it does for every request it signs; that logger is the
    installation's to keep above DEBUG."""
    caplog.set_level(logging.DEBUG)
    token = helper.StoreToken(
        helper.elasticache_signer("transcripts", "llm-helper", _REGION, _Session()), 900
    ).get()
    signature = parse_qs(urlsplit("http://" + token).query)["X-Amz-Signature"][0]
    own = [record for record in caplog.records if not record.name.startswith("botocore")]
    assert all(signature not in record.getMessage() for record in own)


# --- the shared vectors: what both packs say -----------------------------------------------------

_VECTORS = Path(__file__).resolve().parent / "vectors" / "llm-store-auth-vectors.json"
# the contract both packs repeat: the same file, byte for byte, in mercury-nodejs
_VECTORS_SHA256 = "89b4a06b5eb7df92890ce35e9668d812e9282af8a2707756e8b209831fc9bdda"
_SHARED: dict[str, Any] = json.loads(_VECTORS.read_text(encoding="utf-8"))


def _vector_credentials(given: dict[str, str]) -> Credentials:
    return Credentials(given["access_key"], given["secret_key"], given.get("session_token"))


def _digest(token: str) -> str:
    """A token as the shared file holds it: its SHA-256. The file writes no token out, since a
    presigned request has the form of a credential, whatever signed it."""
    return hashlib.sha256(token.encode()).hexdigest()


def test_the_shared_vector_file_is_the_one_both_packs_ship() -> None:
    digest = hashlib.sha256(_VECTORS.read_bytes()).hexdigest()
    assert digest == _VECTORS_SHA256, "the shared vector file changed - update both packs"
    # the file's time and credentials are this module's, so a token is one fixed text
    assert _SHARED["now"] == _NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert _SHARED["credentials"] == {
        "access_key": _CREDENTIALS.access_key,
        "secret_key": _CREDENTIALS.secret_key,
        "session_token": _CREDENTIALS.token,
    }


class _ChainSession(_Session):
    """The file's credentials in place of the chain's, and everything else boto3's own: the
    region is what a boto3 session finds in the environment."""

    def __init__(self, found: Any) -> None:
        super().__init__(_vector_credentials(_SHARED["credentials"]))
        self.region_name = found.region_name


async def _sign_in_of(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """How the client of the store a case builds signs in: what the Node pack reports for the
    same settings."""
    import boto3
    import boto3.session

    for name in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    for name, value in case.get("environment", {}).items():
        monkeypatch.setenv(name, value)
    # the helper asks boto3 for a session: it gets the file's credentials and boto3's own region
    monkeypatch.setattr(boto3, "Session", lambda: _ChainSession(boto3.session.Session()))
    _settings(monkeypatch, case["config"])
    if case["store"] == "redis":
        store = helper.get_store()
        if isinstance(store, helper.MemoryStore):
            return {"sign_in": "none"}
        kwargs = store._client.connection_pool.connection_kwargs
        provider = kwargs.get("credential_provider")
        if provider is None:
            return {
                "sign_in": "password",
                "username": kwargs["username"],
                "password": kwargs["password"],
            }
        assert kwargs.get("password") is None
        user, token = await provider.get_credentials_async()
        return {"sign_in": "token", "username": user, "token_sha256": _digest(token)}
    pool = helper.get_audit_store()._pool
    if callable(pool.kwargs):
        settings = await pool._resolve_kwargs()
        return {
            "sign_in": "token",
            "username": settings["user"],
            "token_sha256": _digest(settings["password"]),
        }
    return {
        "sign_in": "password",
        "username": pool.kwargs["user"],
        "password": pool.kwargs["password"],
    }


@pytest.mark.parametrize("case", _SHARED["start"], ids=[case["name"] for case in _SHARED["start"]])
async def test_a_store_signs_in_as_the_shared_file_says(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fixed_clock: None
) -> None:
    refusal = case["expect"].get("error")
    if refusal is None:
        assert await _sign_in_of(case, monkeypatch, tmp_path) == case["expect"]
        return
    with pytest.raises(AppException) as raised:
        await _sign_in_of(case, monkeypatch, tmp_path)
    assert {"status": raised.value.status, "message": raised.value.message} == refusal


@pytest.mark.parametrize(
    "case", _SHARED["tokens"], ids=[case["name"] for case in _SHARED["tokens"]]
)
def test_a_signer_makes_the_token_the_shared_file_holds(
    case: dict[str, Any], fixed_clock: None
) -> None:
    session = _Session(_vector_credentials(case.get("credentials", _SHARED["credentials"])))
    if case["service"] == "elasticache":
        sign = helper.elasticache_signer(case["cache"], case["user"], case["region"], session)
    else:
        sign = helper.rds_signer(case["host"], case["port"], case["user"], case["region"], session)
    token = sign()
    assert _digest(token) == case["token_sha256"], token
