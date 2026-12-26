"""A temporary answer of Telegram never removes the stored sign-in; a dead one can be replaced.

A real `TelegramClient` talks to a stub sender: no socket is opened. All data is synthetic.
"""

# ruff: noqa: ASYNC240 - small synthetic files in a temporary folder

import asyncio
import datetime
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult, TextContent
from telethon import TelegramClient, errors, functions, types
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

from tg_reader import access, platforms, secrets_store
from tg_reader import errors as reader_errors
from tg_reader.commands import login, logout, status
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.reader import TelethonReader
from tg_reader.terminal import Terminal

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def flood(seconds: int = 30) -> errors.FloodWaitError:
    return errors.FloodWaitError(request=None, capture=seconds)


class Telegram:
    """What the stub sender answers. `script[request name]` holds errors, raised in order;
    with `always`, the first error stays."""

    def __init__(self, **script: list[BaseException]) -> None:
        self.script = script
        self.always: dict[str, BaseException] = {}
        self.requests: list[str] = []
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def answer(self, request: Any) -> Any:
        while hasattr(request, "query"):  # InvokeWithLayer, InvokeWithoutUpdates, InitConnection
            request = request.query
        name = type(request).__name__
        self.requests.append(name)
        if name in self.always:
            raise self.always[name]
        if self.script.get(name):
            raise self.script[name].pop(0)
        match request:
            case functions.users.GetUsersRequest():
                return [types.User(id=42, is_self=True, access_hash=1, first_name="Test")]
            case functions.updates.GetStateRequest():
                return types.updates.State(pts=1, qts=0, date=NOW, seq=1, unread_count=0)
            case functions.updates.GetDifferenceRequest():
                return types.updates.DifferenceEmpty(date=NOW, seq=1)
            case functions.auth.LogOutRequest():
                return types.auth.LoggedOut()
            case _:
                return object()

    def client(self) -> TelegramClient:
        session = StringSession()
        session.set_dc(2, "127.0.0.1", 443)
        session.auth_key = AuthKey(bytes(range(256)))
        client = TelegramClient(session, 1, "0" * 32, flood_sleep_threshold=0)
        sender = client._sender
        connected = False

        async def connect(connection: Any) -> bool:
            nonlocal connected
            fresh, connected = not connected, True
            return fresh

        async def disconnect() -> None:
            nonlocal connected
            connected = False

        def send(request: Any, ordered: bool = False) -> asyncio.Future[Any]:
            future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            try:
                future.set_result(self.answer(request))
            except Exception as exc:  # the stub's scripted error
                future.set_exception(exc)
            return future

        sender.connect = connect
        sender.disconnect = disconnect
        sender.send = send
        return client

    def factory(self, _creds: Credentials) -> TelethonReader:
        return TelethonReader(self.client())


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Telethon remembers a wait by the wall clock; each look at it moves a minute on."""
    now = [1_000_000.0]

    def time() -> float:
        now[0] += 60
        return now[0]

    monkeypatch.setattr("telethon.client.users.time.time", time)


@pytest.fixture(autouse=True)
def lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    excluded = tmp_path / "excluded-chats.txt"
    excluded.write_text("", encoding="utf-8")
    (tmp_path / "opened-chats.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(access, "default_path", lambda: excluded)
    return excluded


@pytest.fixture
def signed_in() -> None:
    secrets_store.save(CREDS)


def stored_session() -> str | None:
    creds = secrets_store.load()
    return None if creds is None else creds.session


async def find(telegram: Telegram) -> str:
    server = build_server(telegram.factory, telegram.sleep, None)
    result = await server.call_tool("find_chats", {"text": "x"})
    assert isinstance(result, CallToolResult)
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


# --- a temporary answer keeps the sign-in ----------------------------------------


@pytest.mark.parametrize("request_name", ["GetUsersRequest", "GetStateRequest"])
async def test_short_wait_at_connect_is_waited_out(signed_in: None, request_name: str) -> None:
    telegram = Telegram(**{request_name: [flood()]})
    telegram.script.setdefault("GetDialogsRequest", [errors.ChatAdminRequiredError(request=None)])
    await find(telegram)
    assert telegram.slept == [30]
    assert stored_session() == "s"


async def test_reader_check_alone_keeps_a_flood_wait() -> None:
    """The reader's own check, on a client that did not ask at connect: the wait comes out."""
    telegram = Telegram()
    telegram.always["GetUsersRequest"] = flood()
    telegram.always["GetStateRequest"] = flood()
    with pytest.raises(reader_errors.FloodWait):
        await TelethonReader(telegram.client()).get_me()


@pytest.mark.parametrize(
    "error",
    [
        errors.RpcCallFailError(request=None),
        errors.TimedOutError(request=None, message="TIMEOUT"),
        errors.SessionPasswordNeededError(request=None),
        errors.ActiveUserRequiredError(request=None),
        errors.AuthKeyPermEmptyError(request=None),
        errors.ChatAdminRequiredError(request=None),
        TimeoutError(),
    ],
    ids=lambda e: type(e).__name__,
)
async def test_other_answer_keeps_the_sign_in(
    signed_in: None, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    async def no_pause(_: float) -> None:
        return None

    monkeypatch.setattr("telethon.client.users.asyncio.sleep", no_pause)
    telegram = Telegram()
    telegram.always["GetUsersRequest"] = error
    text = await find(telegram)
    assert stored_session() == "s"
    assert "no longer valid" not in text


@pytest.mark.parametrize(
    "error",
    [
        errors.AuthKeyUnregisteredError,
        errors.AuthKeyInvalidError,
        errors.SessionRevokedError,
        errors.SessionExpiredError,
        errors.UserDeactivatedError,
        errors.UserDeactivatedBanError,
        errors.AuthKeyDuplicatedError,
    ],
)
async def test_ended_sign_in_is_removed(signed_in: None, error: type[errors.RPCError]) -> None:
    telegram = Telegram()
    telegram.always["GetUsersRequest"] = error(request=None)
    text = await find(telegram)
    assert text == reader_errors.MCP_SIGN_IN_INVALID
    assert stored_session() is None


def test_logout_with_a_wait_ends_the_session_on_telegram(
    signed_in: None, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = Telegram(GetStateRequest=[flood()])
    assert logout.run(telegram.factory, telegram.sleep) == 0
    assert telegram.requests.count("LogOutRequest") == 1
    assert capsys.readouterr().out.strip().endswith(reader_errors.SIGNED_OUT)


# --- a dead sign-in can be replaced ----------------------------------------------


def duplicated() -> Telegram:
    telegram = Telegram()
    telegram.always["GetConfigRequest"] = errors.AuthKeyDuplicatedError(request=None)
    return telegram


def forgotten() -> Telegram:
    telegram = Telegram()
    telegram.always["GetConfigRequest"] = errors.AuthKeyNotFound()
    return telegram


@pytest.mark.parametrize("remove_keys", [False, True])
def test_logout_after_a_duplicated_key(
    signed_in: None, remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = duplicated()
    logout.run(telegram.factory, telegram.sleep, remove_keys=remove_keys)
    assert stored_session() is None
    assert capsys.readouterr().out.strip() == reader_errors.SIGN_IN_INVALID


@pytest.mark.parametrize("remove_keys", [False, True])
def test_logout_after_a_forgotten_key(
    signed_in: None, remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = forgotten()
    assert logout.run(telegram.factory, telegram.sleep, remove_keys=remove_keys) == 1
    assert (secrets_store.load() is None) is remove_keys
    assert stored_session() is None
    expected = (
        reader_errors.SIGN_OUT_NOT_RECOGNISED_ALL
        if remove_keys
        else reader_errors.SIGN_OUT_NOT_RECOGNISED
    )
    assert capsys.readouterr().out.strip() == expected


class Tty(Terminal):
    def require_tty(self) -> None:
        return None


@pytest.mark.parametrize(
    ("dead", "text"),
    [
        (duplicated, reader_errors.SIGN_IN_INVALID),
        (forgotten, reader_errors.SIGN_IN_NOT_RECOGNISED_REMOVED),
    ],
    ids=["duplicated", "forgotten"],
)
def test_login_replaces_a_dead_sign_in(
    signed_in: None, dead: Any, text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = dead()
    new = FakeTelegram()
    new.qr_results = []
    code = login.run(
        Tty(),
        client_factory=telegram.factory,
        sleep=telegram.sleep,
        qr_client_factory=lambda _creds: new,
    )
    assert code == 0
    assert text in capsys.readouterr().out
    assert stored_session() == new.session


@pytest.mark.parametrize("where", ["tool", "status"])
async def test_forgotten_key_is_kept_outside_login_and_logout(
    signed_in: None, where: str, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = forgotten()
    if where == "tool":
        assert await find(telegram) == reader_errors.MCP_SIGN_IN_NOT_RECOGNISED
    else:
        code = await asyncio.to_thread(status.run, telegram.factory, telegram.sleep)
        assert code == 1
        assert capsys.readouterr().out.strip() == reader_errors.SIGN_IN_NOT_RECOGNISED
    assert stored_session() == "s"


async def test_duplicated_key_in_a_tool_call_is_removed(signed_in: None) -> None:
    assert await find(duplicated()) == reader_errors.MCP_SIGN_IN_INVALID
    assert stored_session() is None


# --- after the review: other 401 answers, the second look, a refused store ----------------


def refusing(error: BaseException | None = None) -> Telegram:
    """Every request for the own user is answered with a 401 that does not mean "ended"."""
    telegram = Telegram()
    telegram.always["GetUsersRequest"] = error or errors.UnauthorizedError(
        request=None, message="SOMETHING_NEW"
    )
    return telegram


REFUSALS = [
    errors.UnauthorizedError(request=None, message="SOMETHING_NEW"),
    errors.ActiveUserRequiredError(request=None),
    errors.SessionPasswordNeededError(request=None),
]


def sign_in_again(telegram: Telegram, new: FakeTelegram) -> int:
    return login.run(
        Tty(),
        client_factory=telegram.factory,
        sleep=telegram.sleep,
        qr_client_factory=lambda _creds: new,
    )


@pytest.mark.parametrize("error", REFUSALS, ids=lambda e: type(e).__name__)
def test_login_replaces_a_sign_in_that_stays_refused(signed_in: None, error: Exception) -> None:
    new = FakeTelegram()
    telegram = refusing(error)
    assert sign_in_again(telegram, new) == 0
    assert stored_session() == new.session
    assert len(telegram.slept) == 1


@pytest.mark.parametrize("remove_keys", [False, True])
@pytest.mark.parametrize("error", REFUSALS, ids=lambda e: type(e).__name__)
def test_logout_removes_a_sign_in_that_is_refused(
    signed_in: None, error: Exception, remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = refusing(error)
    assert logout.run(telegram.factory, telegram.sleep, remove_keys=remove_keys) == 1
    assert stored_session() is None
    assert (secrets_store.load() is None) is remove_keys
    assert "does not recognise" in capsys.readouterr().out


async def test_tool_keeps_a_refused_sign_in(signed_in: None) -> None:
    assert await find(refusing()) == reader_errors.telegram_error("Unauthorized")
    assert stored_session() == "s"


def not_recognised_once(then: BaseException | None = None) -> Telegram:
    answers: list[BaseException] = [errors.AuthKeyNotFound()]
    if then is not None:
        answers.append(then)
    return Telegram(GetConfigRequest=answers)


@pytest.mark.parametrize(
    "telegram",
    [
        lambda: not_recognised_once(),
        lambda: Telegram(
            GetUsersRequest=[errors.UnauthorizedError(request=None, message="SOMETHING_NEW")] * 3
        ),
    ],
    ids=["key", "401"],
)
def test_login_keeps_a_sign_in_that_works_the_second_time(
    signed_in: None, telegram: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    once = telegram()
    new = FakeTelegram()
    assert sign_in_again(once, new) == 0
    assert stored_session() == "s"
    assert len(once.slept) == 1
    assert capsys.readouterr().out.strip() == reader_errors.already_signed_in("Test")


@pytest.mark.parametrize(
    "then",
    [ConnectionError(), errors.ChatAdminRequiredError(request=None)],
    ids=["offline", "other"],
)
def test_login_keeps_the_sign_in_when_the_second_try_fails(
    signed_in: None, then: Exception
) -> None:
    telegram = not_recognised_once(then)
    new = FakeTelegram()
    assert sign_in_again(telegram, new) == 1
    assert stored_session() == "s"
    assert new.calls == []


def test_login_in_a_window_without_qr_removes_nothing(
    signed_in: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platforms, "console_draws_colour", lambda: False)
    assert sign_in_again(forgotten(), FakeTelegram()) == 1
    assert stored_session() == "s"
    assert capsys.readouterr().out.strip() == reader_errors.QR_NOT_DRAWN


def refuse_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(failed: str | None = None) -> Credentials | None:
        raise reader_errors.KeychainSaveFailed("KeychainSaveFailed")

    monkeypatch.setattr(secrets_store, "clear_session", refuse)


def test_login_says_the_old_sign_in_is_still_stored(
    signed_in: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    refuse_the_store(monkeypatch)
    assert sign_in_again(forgotten(), FakeTelegram()) == 1
    out = capsys.readouterr().out.strip()
    assert out == reader_errors.KEYCHAIN_FAILED_NOT_RECOGNISED


@pytest.mark.parametrize("system", ["macos", "linux", "windows"])
def test_logout_says_the_old_sign_in_is_still_stored(
    signed_in: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    system: str,
) -> None:
    refuse_the_store(monkeypatch)
    monkeypatch.setattr(platforms, "system", lambda: system)
    telegram = forgotten()
    assert logout.run(telegram.factory, telegram.sleep) == 1
    out = capsys.readouterr().out.strip()
    assert out == reader_errors.KEYCHAIN_FAILED_NOT_RECOGNISED


def test_flood_wait_at_connect_connects_again(signed_in: None) -> None:
    """A second connect on an open connection does nothing, so the first one is closed."""
    telegram = Telegram(GetConfigRequest=[flood()])
    assert logout.run(telegram.factory, telegram.sleep) == 0
    assert telegram.requests.count("GetConfigRequest") == 2


# --- the status tool tells an unreadable list from a missing one ------------------


async def status_text() -> list[str]:
    server = build_server(lambda _creds: FakeTelegram(), Telegram().sleep, None)
    result = await server.call_tool("status", {})
    assert isinstance(result, CallToolResult)
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text.splitlines()


@pytest.mark.parametrize("encoding", ["utf-16", "cp1251"])
async def test_status_unreadable_exclusion_list(
    signed_in: None, lists: Path, encoding: str
) -> None:
    lists.write_bytes("-100 Выдуманный чат\n".encode(encoding))
    lines = await status_text()
    assert lines[1] == "Exclusion list: found, but it cannot be read"
    assert not any(line.startswith("Create the exclusion list") for line in lines)
    assert reader_errors.exclusion_problem(1, reader_errors.EXCLUSION_NOT_UTF8) in lines


async def test_status_wrong_line_in_exclusion_list(signed_in: None, lists: Path) -> None:
    lists.write_text("-1 one\nnot a number\n", encoding="utf-8")
    lines = await status_text()
    problem = access.load(lists).problem
    assert problem is not None
    assert lines[1] == "Exclusion list: found (2 lines)"
    assert problem.message in lines


async def test_status_unreadable_opened_list(signed_in: None, lists: Path) -> None:
    opened = lists.parent / "opened-chats.txt"
    opened.write_bytes("-100\n".encode("utf-16"))
    lines = await status_text()
    assert lines[2] == "Opened list: found, but it cannot be read"
    assert not any(line.startswith("Create the opened list") for line in lines)
    assert reader_errors.opened_problem(1, reader_errors.EXCLUSION_NOT_UTF8) in lines


async def test_status_list_that_cannot_be_opened(signed_in: None, lists: Path) -> None:
    lists.unlink()
    lists.mkdir()  # reading a folder is an OSError on every system
    lines = await status_text()
    assert lines[1] == "Exclusion list: found, but it cannot be read"
    assert not any(line.startswith("Create the exclusion list") for line in lines)
