"""Spec 063: one Telegram connection at a time for one sign-in, across processes."""

import asyncio
import contextlib
import errno
import os
import stat
import subprocess
import sys
import time
import tomllib
import types
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import anyio
import pytest
from conftest import unix_only
from fakes import FakeTelegram
from test_login import scripted

from tg_reader import access, call_log, connection_lock, errors, platforms, secrets_store, service
from tg_reader.commands import dialogs, login, logout, status
from tg_reader.errors import Offline, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter

CHILD = Path(__file__).with_name("lock_child.py")


@pytest.fixture
def child_env(tmp_path: Path) -> dict[str, str]:
    """Everything a child reads or writes is in the test's temporary folder."""
    home = tmp_path / "home"
    home.mkdir()
    return {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PYTHONPATH": str(CHILD.parent),
        "PYTHONIOENCODING": "utf-8",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "TG_READER_LISTS_FOLDER": str(tmp_path),
        "TG_TEST_CALL_LOG": str(tmp_path / "child-log"),
    }


class Child(subprocess.Popen[str]):
    name = ""  # what it writes in the events file


def start(env: dict[str, str], events: Path, *args: str) -> Child:
    name = uuid.uuid4().hex
    process = Child(
        [sys.executable, str(CHILD), str(events), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**env, "TG_TEST_CHILD": name},
    )
    process.name = name
    return process


def finish(process: Child) -> tuple[str, str]:
    out, err = process.communicate(timeout=60)
    assert process.returncode == 0, err
    return out, err


CONNECTIONS = ("open", "close")


def lines(events: Path) -> list[str]:
    return events.read_text(encoding="utf-8").splitlines() if events.exists() else []


def words(events: Path) -> list[str]:
    """What the connections did, in order."""
    return [word for word in (line.split()[0] for line in lines(events)) if word in CONNECTIONS]


def wait_for(events: Path, word: str, process: Child, *or_words: str) -> None:
    wanted = {f"{w} {process.name}" for w in (word, *or_words)}
    deadline = time.monotonic() + 60
    while not wanted & set(lines(events)):
        assert process.poll() is None, process.communicate()[1]
        assert time.monotonic() < deadline, f"the child did not write {word}"
        time.sleep(0.02)


def release(events: Path) -> None:
    events.with_name("release").touch()


def test_two_processes_are_never_connected_at_once(
    child_env: dict[str, str], tmp_path: Path
) -> None:
    events = tmp_path / "events"
    first = start(child_env, events, "-1")
    wait_for(events, "open", first)
    second = start(child_env, events, "0")
    wait_for(events, "busy", second, "open")  # it has tried the lock, or it has connected
    release(events)
    finish(second)
    finish(first)
    assert words(events) == ["open", "close", "open", "close"]


def test_a_process_with_queued_calls_lets_another_one_in(
    child_env: dict[str, str], tmp_path: Path
) -> None:
    events = tmp_path / "events"
    batch = start({**child_env, "TG_TEST_BATCH": "1"}, events, "0.2")
    wait_for(events, "open", batch)
    single = start(child_env, events, "0", "10")
    wait_for(events, "ready", single)
    out, _ = finish(single)
    release(events)
    finish(batch)
    assert out.strip() != errors.ANOTHER_CALL_RUNNING
    log = lines(events)
    ready, opened = log.index(f"ready {single.name}"), log.index(f"open {single.name}")
    assert log[ready:opened].count(f"open {batch.name}") <= 10  # of a batch that goes on


def test_a_call_that_cannot_wait_longer_answers_with_the_busy_text(
    child_env: dict[str, str], tmp_path: Path
) -> None:
    events = tmp_path / "events"
    holder = start(child_env, events, "-1")
    wait_for(events, "open", holder)
    out, _ = finish(start(child_env, events, "0", "0.3"))
    assert out.strip() == errors.ANOTHER_CALL_RUNNING
    release(events)
    finish(holder)
    assert words(events) == ["open", "close"]  # the second process never connected


def test_a_killed_process_leaves_no_lock(child_env: dict[str, str], tmp_path: Path) -> None:
    events = tmp_path / "events"
    holder = start(child_env, events, "60")
    wait_for(events, "open", holder)
    holder.kill()
    holder.communicate(timeout=30)
    out, _ = finish(start(child_env, events, "0", "10"))
    assert out.strip() != errors.ANOTHER_CALL_RUNNING
    assert words(events) == ["open", "open", "close"]
    assert connection_lock.default_path().exists()  # never deleted


def test_a_lock_that_cannot_be_made_warns_on_stderr_and_reads(
    child_env: dict[str, str], tmp_path: Path
) -> None:
    taken = tmp_path / "a-file"
    taken.touch()  # a file where the lock folder would be
    events = tmp_path / "events"
    env = {**child_env, connection_lock.TEST_FOLDER_ENV: str(taken)}
    _, err = finish(start(env, events, "0"))
    assert words(events) == ["open", "close"]
    warnings = [line for line in err.splitlines() if "connection lock" in line]
    assert len(warnings) == 1
    assert str(tmp_path) not in warnings[0]


# --- in one process: a second open file conflicts as another process does ---------------------


def is_locked() -> bool:
    fd = platforms.open_file(connection_lock.default_path(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if not platforms.try_lock(fd):
            return True
        platforms.unlock(fd)
        return False
    finally:
        os.close(fd)


@contextlib.contextmanager
def held_elsewhere() -> Iterator[None]:
    """The lock as another process holds it."""
    path = connection_lock.default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = platforms.open_file(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        assert platforms.try_lock(fd)
        yield
        platforms.unlock(fd)
    finally:
        os.close(fd)


def signed_in(session: str = "s") -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session=session))


def no_client(_: Credentials) -> FakeTelegram:
    pytest.fail("no client may be built")


async def no_sleep(_: float) -> None:
    return None


def one_call(factory: object) -> object:
    return service.call_context(factory, FloodWaiter(no_sleep))  # type: ignore[arg-type]


async def use(factory: object) -> None:
    async with one_call(factory):  # type: ignore[attr-defined]
        pass


class Watching(FakeTelegram):
    """Notes whether the lock was held at each connect and disconnect."""

    def __init__(self) -> None:
        super().__init__()
        self.locked: list[tuple[str, bool]] = []

    async def connect(self) -> None:
        self.locked.append(("connect", is_locked()))
        await super().connect()

    async def disconnect(self) -> None:
        self.locked.append(("disconnect", is_locked()))
        await super().disconnect()


BOTH_LOCKED = [("connect", True), ("disconnect", True)]


def test_a_tool_call_holds_the_lock_from_connect_to_disconnect() -> None:
    signed_in()
    fake = Watching()
    asyncio.run(use(lambda _: fake))
    assert fake.locked == BOTH_LOCKED
    assert not is_locked()


@pytest.mark.parametrize("error", [Offline("Offline"), RuntimeError("boom")])
def test_the_lock_is_released_when_disconnect_fails(error: Exception) -> None:
    signed_in()

    class Failing(FakeTelegram):
        async def disconnect(self) -> None:
            raise error

    if isinstance(error, TgError):
        asyncio.run(use(lambda _: Failing()))
    else:
        with pytest.raises(RuntimeError):
            asyncio.run(use(lambda _: Failing()))
    assert not is_locked()


def test_a_cancelled_call_keeps_the_lock_until_it_is_disconnected() -> None:
    signed_in()
    seen: list[bool] = []

    class Slow(FakeTelegram):
        async def disconnect(self) -> None:
            await asyncio.sleep(0.05)
            seen.append(is_locked())

    async def main() -> None:
        inside = asyncio.Event()

        async def call(scope: anyio.CancelScope) -> None:
            with scope:  # the way the MCP server cancels a tool call
                async with one_call(lambda _: Slow()):  # type: ignore[attr-defined]
                    inside.set()
                    await asyncio.sleep(60)

        scope = anyio.CancelScope()
        task = asyncio.create_task(call(scope))
        await inside.wait()
        scope.cancel()
        await task

    asyncio.run(main())
    assert seen == [True]
    assert not is_locked()


def test_a_cancelled_call_stops_waiting_and_leaves_nothing_locked() -> None:
    signed_in()

    async def main() -> None:
        with held_elsewhere():
            task = asyncio.create_task(use(no_client))
            await asyncio.sleep(0.15)
            assert not task.done()  # waiting, and no client was built
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(main())
    assert not is_locked()


def test_a_call_that_waited_reads_the_stored_sign_in_again() -> None:
    signed_in()

    async def main() -> None:
        with held_elsewhere():
            task = asyncio.create_task(use(no_client))
            await asyncio.sleep(0.15)
            secrets_store.delete()  # the other process signed out
        with pytest.raises(errors.NotSignedIn):
            await task

    asyncio.run(main())


async def tool(name: str, arguments: dict[str, object]) -> str:
    server = build_server(no_client)
    result = await server.call_tool(name, arguments)
    content = result.content if hasattr(result, "content") else result[0]
    return str(content[0].text)


def test_a_busy_tool_call_is_an_error_in_the_call_log(monkeypatch: pytest.MonkeyPatch) -> None:
    signed_in()
    monkeypatch.setattr(connection_lock, "WAIT_SECONDS", 0.1)
    with held_elsewhere():
        assert asyncio.run(tool("find_chats", {"text": "x"})) == errors.ANOTHER_CALL_RUNNING
    log = (call_log.default_folder() / call_log.LOG_NAME).read_text(encoding="utf-8")
    assert "| find_chats | - | 0 | error" in log


def test_checks_without_telegram_answer_at_once() -> None:
    signed_in()
    access.opened_path(access.default_path()).unlink()  # type: ignore[union-attr]
    started = time.monotonic()
    with held_elsewhere():
        assert "opened" in asyncio.run(tool("find_chats", {"text": "x"}))
        assert "Sign-in stored: yes" in asyncio.run(tool("status", {}))
    assert time.monotonic() - started < connection_lock.WAIT_SECONDS / 2


# --- the commands -----------------------------------------------------------------------------


def run_status(fake: FakeTelegram) -> int:
    return status.run(lambda _: fake, no_sleep)


def run_dialogs(fake: FakeTelegram) -> int:
    return dialogs.run(lambda _: fake, no_sleep, owner_mode=lambda: False)


def run_logout(fake: FakeTelegram) -> int:
    return logout.run(lambda _: fake, no_sleep)


def run_login(fake: FakeTelegram) -> int:
    return login.run(scripted([], []), lambda _: fake, no_sleep)


COMMANDS = [run_status, run_dialogs, run_logout, run_login]


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_connects_under_the_lock(command: object) -> None:
    signed_in()
    fake = Watching()
    assert command(fake) == 0  # type: ignore[operator]
    assert fake.locked == BOTH_LOCKED
    assert not is_locked()


@pytest.mark.parametrize("command", COMMANDS)
def test_a_busy_command_prints_the_text_and_does_not_connect(
    command: object, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signed_in()
    monkeypatch.setattr(connection_lock, "WAIT_SECONDS", 0.1)
    fake = Watching()
    with held_elsewhere():
        assert command(fake) == 1  # type: ignore[operator]
    assert capsys.readouterr().out.strip() == errors.ANOTHER_CALL_RUNNING
    assert fake.locked == []
    assert secrets_store.has_session()


@pytest.mark.parametrize("use_code", [True, False], ids=["code", "qr"])
def test_a_new_sign_in_takes_the_lock_only_from_the_save_to_the_disconnect(use_code: bool) -> None:
    fake = Watching()
    asked: list[bool] = []
    answers = ["12345", "hash-secret", "+10000001234", "55555"]
    terminal = scripted(answers if use_code else answers[:2], [])
    ask = terminal.ask

    def watching_ask(prompt: str) -> str:
        asked.append(is_locked())
        return ask(prompt)

    terminal.ask = watching_ask  # type: ignore[method-assign]
    assert login.run(terminal, lambda _: fake, use_code=use_code) == 0
    assert asked and not any(asked)
    assert fake.locked == [("connect", False), ("disconnect", True)]
    assert not is_locked()


def test_a_busy_lock_does_not_undo_a_new_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_lock, "WAIT_SECONDS", 0.1)
    fake = FakeTelegram()
    with held_elsewhere():
        assert login.run(scripted(["12345", "hash-secret"], []), lambda _: fake) == 0
    assert secrets_store.has_session()
    assert ("log_out", ()) not in fake.calls


# --- the file and its place -------------------------------------------------------------------


@unix_only
def test_the_file_is_private_and_empty() -> None:
    signed_in()
    asyncio.run(use(lambda _: FakeTelegram()))
    path = connection_lock.default_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert path.read_bytes() == b""


@pytest.mark.parametrize("system", ["macos", "windows", "linux"])
def test_the_place_depends_on_the_user_and_the_system_only(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platforms, "system", lambda: system)
    before = platforms.lock_folder()
    for name in ("TG_READER_LISTS_FOLDER", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert platforms.lock_folder() == before
    assert Path.home() in before.parents
    assert "AppData" not in before.relative_to(Path.home()).parts
    assert before != platforms.log_folder()


def test_a_system_that_cannot_lock_warns_and_reads(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    signed_in()

    def no_locks(_: int) -> bool:
        raise OSError(errno.ENOLCK, "no locks")

    monkeypatch.setattr(platforms, "try_lock", no_locks)
    fake = FakeTelegram()
    asyncio.run(use(lambda _: fake))
    assert ("disconnect", ()) in fake.calls
    assert [r.levelname for r in caplog.records if "connection lock" in r.message] == ["WARNING"]


@pytest.mark.parametrize(("code", "busy"), [(errno.EACCES, True), (errno.EINVAL, False)])
def test_windows_tells_busy_from_cannot_lock(
    code: int, busy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locking(*_: int) -> None:
        raise OSError(code, "synthetic")

    fake = types.SimpleNamespace(locking=locking, LK_NBLCK=2)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(sys, "platform", "win32")
    if busy:
        assert platforms.try_lock(0) is False
    else:
        with pytest.raises(OSError, match="synthetic"):
            platforms.try_lock(0)


# --- what changes while a command waits -------------------------------------------------------


def changed_during_the_wait(monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]) -> None:
    """The lock is held elsewhere until the first try that finds it held: then `change` runs and
    the lock is let go. No timing."""
    path = connection_lock.default_path()
    holder = platforms.open_file(path, os.O_RDWR | os.O_CREAT, 0o600)
    real = platforms.try_lock
    assert real(holder)
    done: list[bool] = []

    def try_lock(fd: int) -> bool:
        got = real(fd)
        if not got and not done:
            done.append(True)
            change()
            os.close(holder)
        return got

    monkeypatch.setattr(platforms, "try_lock", try_lock)


def secret_club() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(-4, ChatKind.GROUP, "Secret Club", None, False)]
    return fake


@pytest.mark.parametrize("command", [run_dialogs, run_status], ids=["dialogs", "status"])
def test_a_chat_excluded_during_the_wait_is_excluded(
    command: Callable[[FakeTelegram], int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    signed_in()
    changed_during_the_wait(monkeypatch, lambda: access.default_path().write_text("-4\n"))
    assert command(secret_club()) == 0
    out = capsys.readouterr().out
    assert "Secret Club" not in out
    expected = "0 chats" if command is run_dialogs else errors.excluded_chats_line(1, 1, 0)
    assert expected in out


@pytest.mark.parametrize("command", [run_dialogs, run_status], ids=["dialogs", "status"])
def test_a_list_that_went_missing_during_the_wait_refuses(
    command: Callable[[FakeTelegram], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_in()
    changed_during_the_wait(monkeypatch, access.default_path().unlink)
    fake = secret_club()
    assert command(fake) == 1
    assert fake.calls == []


@pytest.mark.parametrize("command", [run_dialogs, run_status], ids=["dialogs", "status"])
def test_a_sign_out_during_the_wait_connects_no_client(
    command: Callable[[FakeTelegram], int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    signed_in()
    changed_during_the_wait(monkeypatch, secrets_store.delete)
    fake = secret_club()
    command(fake)
    assert fake.calls == []
    out = capsys.readouterr().out
    assert (errors.NOT_SIGNED_IN if command is run_dialogs else errors.STATUS_SIGNED_IN_NO) in out


@pytest.mark.parametrize("remove_keys", [False, True], ids=["logout", "logout --all"])
def test_logout_never_signs_out_a_sign_in_stored_during_the_wait(
    remove_keys: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signed_in("OLD")
    changed_during_the_wait(monkeypatch, lambda: signed_in("NEW"))
    used: list[str | None] = []

    def factory(creds: Credentials) -> FakeTelegram:
        used.append(creds.session)
        return FakeTelegram()

    code = logout.run(factory, no_sleep, remove_keys=remove_keys)
    out = capsys.readouterr().out.strip()
    assert used == ["OLD"]
    stored = secrets_store.load()
    if remove_keys:  # as without a wait: everything is removed from this computer
        assert (code, out, stored) == (0, errors.SIGNED_OUT_ALL, None)
    else:
        assert (code, out) == (1, errors.SIGNED_OUT_NEWER_KEPT)
        assert stored is not None and stored.session == "NEW"


def test_a_test_process_never_gets_the_real_lock_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(connection_lock.TEST_FOLDER_ENV)
    with pytest.raises(AssertionError):
        connection_lock.default_path()


def test_anyio_is_a_declared_dependency() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text("utf-8"))
    assert any(line.startswith("anyio") for line in project["project"]["dependencies"])
