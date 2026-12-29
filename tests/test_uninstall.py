"""Spec 068: `tg-reader uninstall`. Every run uses a made-up home folder, an in-memory key store
and the simulated Telegram. The `guard` fixture stops a test that would delete anything outside
the test's temporary folders."""

import asyncio
import contextlib
import datetime
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import keyring
import pytest
from fakes import FakeTelegram

from tg_reader import (
    access,
    call_log,
    cli,
    connection_lock,
    errors,
    known_chats,
    morning_offer,
    platforms,
    secrets_store,
    voice_model,
)
from tg_reader.commands import uninstall
from tg_reader.errors import Offline
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.reader import TelegramPort
from tg_reader.terminal import Terminal

# The real functions: `conftest.py` patches them in every test.
REAL_MODEL_FOLDER = platforms.model_folder
REAL_LOG_FOLDER = call_log.default_folder
REAL_DEFAULT_PATH = access.default_path

SYSTEMS = ["macos", "windows", "linux"]
# Synthetic secrets and names that no output may hold.
API_HASH = "0123456789abcdef" * 2
SESSION = "synthetic-session-string"
CHAT_NAME = "Aurora Test Circle"
PHONE = "+10000001234"
SECRETS = (API_HASH, SESSION, CHAT_NAME, PHONE)


class Outside(BaseException):
    """Not an `Exception`: no code under test can swallow it."""


@pytest.fixture(autouse=True)
def guard(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    base = os.path.realpath(tmp_path_factory.getbasetemp())

    def checked(real: Callable[..., None]) -> Callable[..., None]:
        def run(path: str, *args: object, **kwargs: object) -> None:
            where = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))), "x")
            if not where.startswith(base + os.sep):
                raise Outside(f"a test tried to delete outside its folders: {path}")
            real(path, *args, **kwargs)

        return run

    for name in ("unlink", "remove", "rmdir"):
        monkeypatch.setattr(os, name, checked(getattr(os, name)))


class World:
    def __init__(self, root: Path, system: str) -> None:
        self.system = system
        self.home = root / "home"
        self.local = self.home / "local"
        self.data = self.home / "data"
        self.lists = root / "lists"
        self.fake = FakeTelegram()

    @property
    def model(self) -> Path:
        return platforms.model_folder()

    @property
    def log(self) -> Path:
        return call_log.default_folder()

    @property
    def lock(self) -> Path:
        return platforms.lock_folder()

    def files(self) -> set[Path]:
        root = self.home.parent
        return {
            path.relative_to(root)
            for path in root.rglob("*")
            if path.is_symlink() or path.is_file()
        }

    def fill(self, *, sign_in: bool = True) -> None:
        if sign_in:
            secrets_store.save(Credentials(1, API_HASH, SESSION))
        model_files = voice_model.file_names()
        for folder, names in (
            (self.model, model_files),
            (self.model.parent, [voice_model.lock_path(self.model).name]),
            (self.log, [*call_log.FILE_NAMES, call_log.LOCK_NAME, secrets_store.LOCK_NAME]),
            (self.lock, [connection_lock.LOCK_NAME, connection_lock.PRESENCE_NAME]),
            (
                self.lists,
                [
                    access.FILE_NAME,
                    access.OPENED_FILE_NAME,
                    access.RECORD_FILE_NAME,
                    uninstall.OLD_LIST_NAME,
                    known_chats.TMP_PREFIX + "abc",
                ],
            ),
        ):
            folder.mkdir(parents=True, exist_ok=True)
            for name in names:
                (folder / name).write_text(f"-100 {CHAT_NAME} {PHONE}\n", encoding="utf-8")

    def run(self, *answers: str, dry_run: bool = False, tty: bool = True) -> tuple[int, list[str]]:
        asked: list[str] = []
        left = list(answers)

        def ask(prompt: str) -> str:
            asked.append(prompt)
            return left.pop(0)

        def factory(_: Credentials) -> TelegramPort:
            return self.fake

        terminal = Terminal(stdin_is_tty=lambda: tty, stdout_is_tty=lambda: tty, input_fn=ask)
        code = uninstall.run(factory, asyncio.sleep, dry_run=dry_run, terminal=terminal)
        return code, asked


def make_world(monkeypatch: pytest.MonkeyPatch, root: Path, system: str) -> World:
    root = root / "world"  # `conftest.py` puts its own lists in `tmp_path`
    world = World(root, system)
    world.home.mkdir(parents=True)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(platforms, "system", lambda: system)
    monkeypatch.setattr(platforms, "model_folder", REAL_MODEL_FOLDER)
    monkeypatch.setattr(call_log, "default_folder", REAL_LOG_FOLDER)
    monkeypatch.setattr(access, "default_path", REAL_DEFAULT_PATH)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.setenv("USERPROFILE", str(world.home))
    monkeypatch.setenv("LOCALAPPDATA", str(world.local))
    monkeypatch.setenv("APPDATA", str(world.home / "roaming"))
    monkeypatch.setenv("XDG_DATA_HOME", str(world.data))
    monkeypatch.setenv(access.LISTS_FOLDER_ENV, str(world.lists))
    assert Path.home() == world.home
    monkeypatch.setenv(connection_lock.TEST_FOLDER_ENV, str(platforms.lock_folder()))
    for place in (
        platforms.model_folder(),
        call_log.default_folder(),
        connection_lock.default_path(),
    ):
        assert place.is_relative_to(world.home)
    assert access.default_path() == world.lists / access.FILE_NAME
    return world


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return make_world(monkeypatch, tmp_path, "macos")


def no_secrets(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


@pytest.mark.parametrize("system", SYSTEMS)
def test_two_times_yes_removes_everything(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, system)
    world.fill()
    code, asked = world.run("yes", "yes")
    assert code == 0
    assert asked == [errors.UNINSTALL_ASK, errors.UNINSTALL_ASK_LISTS]
    assert world.files() == set()
    assert keyring.get_password(secrets_store.SERVICE, secrets_store.ACCOUNT) is None
    assert ("log_out", ()) in world.fake.calls
    assert not world.lists.exists()
    for folder in (world.model, world.model.parent, world.log, world.lock):
        assert not folder.exists()
    out = capsys.readouterr().out
    for part in ("Speech model", "Call log", "Service files", "Chat lists"):
        assert f"{part}: deleted." in out
    assert errors.UNINSTALL_AFTER in out
    no_secrets(out)


def test_without_the_second_yes_the_lists_stay(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = {path for path in world.files() if path.parts[0] == "lists"}
    assert world.run("yes", "")[0] == 0
    assert world.files() == before
    assert f"Your chat lists stay in {world.lists}" in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["", "y", "no", "yes please"])
def test_another_answer_changes_nothing(
    answer: str, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = world.files()
    code, asked = world.run(answer)
    assert (code, asked) == (1, [errors.UNINSTALL_ASK])
    assert world.files() == before
    assert world.fake.calls == []
    assert keyring.get_password(secrets_store.SERVICE, secrets_store.ACCOUNT)
    assert errors.UNINSTALL_STOPPED in capsys.readouterr().out


def test_no_terminal_changes_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.fill()
    before = world.files()
    assert world.run(tty=False) == (2, [])
    assert world.files() == before
    assert capsys.readouterr().out == errors.NOT_IN_TERMINAL + "\n"


def test_claude_code_changes_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.fill()
    before = world.files()
    monkeypatch.setenv("CLAUDECODE", "1")
    assert world.run() == (2, [])
    assert world.files() == before


@pytest.mark.parametrize("system", SYSTEMS)
def test_dry_run_changes_nothing_and_asks_nothing(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, system)
    world.fill()
    before = sorted(world.home.parent.rglob("*"))
    assert world.run(dry_run=True, tty=False) == (0, [])
    assert sorted(world.home.parent.rglob("*")) == before
    assert world.fake.calls == []
    out = capsys.readouterr().out
    assert errors.UNINSTALL_DRY_RUN in out
    assert "sign-in and app keys" in out
    no_secrets(out)


def test_dry_run_on_an_empty_computer_makes_no_file(world: World) -> None:
    before = sorted(world.home.parent.rglob("*"))
    assert world.run(dry_run=True)[0] == 0
    assert sorted(world.home.parent.rglob("*")) == before


def test_nothing_found_asks_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert world.run() == (0, [])
    assert errors.UNINSTALL_NOTHING in capsys.readouterr().out


HOLD = """
import sys, time
from tg_reader import connection_lock, platforms, voice_model
from pathlib import Path
kind, target = sys.argv[1], Path(sys.argv[2])
if kind == "serve":
    with connection_lock.present():
        print("held", flush=True); sys.stdin.read()
else:
    fd = platforms.open_file(target, 2)
    assert platforms.try_lock(fd)
    print("held", flush=True); sys.stdin.read()
"""


@pytest.mark.parametrize("kind", ["serve", "connection", "download"])
def test_a_running_reader_or_download_changes_nothing(
    kind: str, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = world.files()
    target = {
        "serve": world.lock,
        "connection": world.lock / connection_lock.LOCK_NAME,
        "download": voice_model.lock_path(world.model),
    }[kind]
    holder = subprocess.Popen(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-c", HOLD, kind, str(target)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "held\n"
        assert world.run() == (1, [])
    finally:
        holder.communicate(timeout=30)
    assert world.files() == before
    assert world.fake.calls == []
    assert errors.UNINSTALL_BUSY in capsys.readouterr().out
    assert world.run("yes", "yes")[0] == 0  # and it works once the other one is gone


def test_serve_holds_the_presence_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(
        cli.serve, "run", lambda: seen.append(connection_lock.reader_running()) or 0
    )
    assert cli.main(["serve"]) == 0
    assert seen == [True]
    assert not connection_lock.reader_running()


@pytest.mark.parametrize("method", ["connect", "get_me", "log_out"])
def test_a_failed_sign_out_keeps_everything(
    method: str, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = world.files()
    world.fake.errors[method] = Offline("ConnectionError")
    assert world.run("yes", "yes")[0] == 1
    assert world.files() == before
    raw = keyring.get_password(secrets_store.SERVICE, secrets_store.ACCOUNT)
    assert raw is not None and json.loads(raw)["session"] == SESSION
    out = capsys.readouterr().out
    assert errors.OFFLINE_SIGN_OUT in out
    assert errors.UNINSTALL_SIGN_OUT_FAILED in out
    no_secrets(out)
    assert world.run("yes", "yes")[0] == 0  # it can be run again
    assert world.files() == set()


def test_an_unconfirmed_sign_out_keeps_everything(world: World) -> None:
    world.fill()
    before = world.files()
    world.fake.logout_result = False
    assert world.run("yes", "yes")[0] == 1
    assert world.files() == before


def test_a_sign_in_that_telegram_already_ended_is_no_stop(world: World) -> None:
    world.fill()
    world.fake.me = None
    assert world.run("yes", "yes")[0] == 0
    assert world.files() == set()


def test_unknown_files_stay_and_are_only_counted(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    unknown = [
        world.model / "my notes.txt",
        world.log / "private-name.log",
        world.lists / "letter to a friend.txt",
        world.lists / "pyproject.toml",
    ]
    for path in unknown:
        path.write_text("keep", encoding="utf-8")
    (world.lists / "photos").mkdir()
    assert world.run("yes", "yes")[0] == 0
    assert world.files() == {path.relative_to(world.home.parent) for path in unknown}
    assert (world.lists / "photos").is_dir()
    out = capsys.readouterr().out
    assert f"3 other files stay in {world.lists}" in out
    assert f"1 other file stays in {world.model}" in out
    for path in unknown:
        assert path.name not in out


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need a right on Windows")
@pytest.mark.parametrize("which", ["model", "tg-reader", "log", "lists"])
def test_a_linked_folder_is_not_followed(
    which: str, world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    folder = {
        "model": world.model,
        "tg-reader": world.model.parent,
        "log": world.log,
        "lists": world.lists,
    }[which]
    moved = tmp_path / "moved"
    folder.rename(moved)
    folder.symlink_to(moved, target_is_directory=True)
    kept = sorted(path.relative_to(moved) for path in moved.rglob("*"))
    world.run("yes", "yes")
    assert folder.is_symlink()
    now = sorted(path.relative_to(moved) for path in moved.rglob("*"))
    if which == "tg-reader":  # the connection lock has its own, linked, place there
        assert set(kept) <= set(now)
    else:
        assert now == kept
    assert "A linked folder is not followed" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need a right on Windows")
def test_a_linked_file_stays_with_its_target(world: World, tmp_path: Path) -> None:
    world.fill()
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep", encoding="utf-8")
    link = world.lists / access.FILE_NAME
    link.unlink()
    link.symlink_to(target)
    assert world.run("yes", "yes")[0] == 0
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("home", ["", "/", "//", "/.", "relative/home"])
def test_a_dangerous_home_folder_deletes_nothing(
    home: str, world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = world.files()
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    assert world.run("yes", "yes") == (1, [])
    assert world.files() == before
    assert world.fake.calls == []
    assert capsys.readouterr().out == errors.UNINSTALL_NO_HOME + "\n"


def test_a_lists_folder_that_is_the_home_folder_keeps_the_rest(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.fill()
    monkeypatch.setenv(access.LISTS_FOLDER_ENV, str(world.home))
    (world.home / access.FILE_NAME).write_text("", encoding="utf-8")
    (world.home / "diary.txt").write_text("keep", encoding="utf-8")
    assert world.run("yes", "yes")[0] == 0
    assert (world.home / "diary.txt").is_file()
    assert not (world.home / access.FILE_NAME).exists()


def test_says_when_the_lists_variable_is_not_set(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(access.LISTS_FOLDER_ENV)
    monkeypatch.setattr(access, "default_path", lambda: None)
    assert world.run(dry_run=True)[0] == 0
    assert errors.UNINSTALL_LISTS_ENV_NOT_SET in capsys.readouterr().out


def test_a_file_that_cannot_be_deleted_is_said(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    real = Path.unlink

    def refuse(path: Path, missing_ok: bool = False) -> None:
        if path.name == call_log.LOG_NAME:
            raise PermissionError(str(path))
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    assert world.run("yes", "yes")[0] == 1
    out = capsys.readouterr().out
    assert "Call log: 1 file could not be deleted." in out
    assert "Speech model: deleted." in out


def test_cli_has_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(uninstall, "run", lambda *, dry_run=False: seen.append(dry_run) or 0)
    assert cli.main(["uninstall"]) == 0
    assert cli.main(["uninstall", "--dry-run"]) == 0
    assert seen == [False, True]


def test_no_server_tool_for_it() -> None:
    source = Path(cli.__file__).with_name("server.py").read_text(encoding="utf-8")
    assert "uninstall" not in source


def test_every_module_that_writes_a_file_is_known() -> None:
    """A new writer must be added to `uninstall` and then to this list."""
    writes = re.compile(
        r"O_CREAT|mkstemp|write_text\(|write_bytes\(|\bmkdir\(|open\([^)]*['\"][wax]"
    )
    root = Path(cli.__file__).parent
    found = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if writes.search(path.read_text(encoding="utf-8"))
    }
    assert found == {
        "call_log.py",
        "connection_lock.py",
        "known_chats.py",
        "morning_offer.py",  # spec 069
        "secrets_store.py",
        "voice_model.py",
    }


def test_every_file_name_of_the_writers_is_in_the_list(world: World) -> None:
    listed = {name for place in uninstall._places() for name in place.names}
    for module in (call_log, connection_lock, secrets_store, voice_model, access):
        for key, value in vars(module).items():
            if key.endswith("_NAME") and isinstance(value, str) and "." in value:
                assert value in listed, f"{module.__name__}.{key}"


@pytest.mark.parametrize("delete", [os.unlink, os.rmdir, Path.unlink, Path.rmdir])
def test_the_guard_of_these_tests_stops_a_delete_outside(delete: Callable[..., None]) -> None:
    # `delete` was looked up before the guard for `os`; look it up again.
    real = getattr(os, delete.__name__) if delete.__module__ != Path.__module__ else delete
    with pytest.raises(Outside):
        real(Path("/nonexistent-tg-reader-test/file"))


# --- bad files, bad locks and unusual places --------------------------------------------------

unix_links = pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need a right")
unix_modes = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="file modes, not as root",
)


def stored_item() -> str | None:
    return keyring.get_password(secrets_store.SERVICE, secrets_store.ACCOUNT)


@unix_modes
def test_a_read_only_download_lock_does_not_stop_the_command(world: World) -> None:
    world.fill()
    voice_model.lock_path(world.model).chmod(0o444)
    assert world.run("yes", "yes")[0] == 0
    assert world.files() == set()


@unix_links
def test_a_linked_download_lock_is_not_followed_and_a_second_run_finishes(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep", encoding="utf-8")
    lock = voice_model.lock_path(world.model)
    lock.unlink()
    lock.symlink_to(target)
    assert world.run("yes", "yes")[0] == 1  # a file of the reader stayed
    assert target.read_text(encoding="utf-8") == "keep"
    assert world.files() == {lock.relative_to(world.home.parent)}
    assert f"1 other file stays in {lock.parent}" in capsys.readouterr().out
    assert world.run()[0] == 0


class DownloadStarts(FakeTelegram):
    """A download that starts while the sign-out runs, after the last check."""

    def __init__(self, lock: Path) -> None:
        super().__init__()
        self.lock = lock
        self.fd: int | None = None

    async def log_out(self) -> bool:
        self.fd = platforms.open_file(self.lock, os.O_RDWR)
        assert platforms.try_lock(self.fd)
        return await super().log_out()


def test_a_download_that_starts_during_the_sign_out(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = world.files()
    fake = DownloadStarts(voice_model.lock_path(world.model))
    world.fake = fake
    try:
        assert world.run("yes", "yes")[0] == 1
    finally:
        assert fake.fd is not None
        os.close(fake.fd)
    assert world.files() == before
    assert stored_item() is None
    out = capsys.readouterr().out
    assert errors.UNINSTALL_BUSY in out
    assert errors.UNINSTALL_SIGNED_OUT_ONLY in out


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_damaged_item_is_removed_and_the_session_is_named(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, system)
    keyring.set_password(secrets_store.SERVICE, secrets_store.ACCOUNT, f"not json {SESSION}")
    assert world.run("yes")[0] == 0
    assert stored_item() is None
    assert world.fake.calls == []
    out = capsys.readouterr().out
    assert errors.UNINSTALL_DAMAGED in out
    assert "The app keys are kept" not in out
    no_secrets(out)


def test_app_keys_only(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    secrets_store.save(Credentials(1, API_HASH))
    assert world.run("yes")[0] == 0
    assert stored_item() is None
    assert world.fake.calls == []
    out = capsys.readouterr().out
    assert "app keys in the Keychain, no sign-in" in out
    assert errors.KEYS_REMOVED in out
    no_secrets(out)


def test_a_store_that_cannot_be_read_stops_before_any_delete(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    before = world.files()

    def broken(*_: str) -> str:
        raise RuntimeError(f"backend text {SESSION}")

    monkeypatch.setattr(keyring.get_keyring(), "get_password", broken)
    assert world.run("yes", "yes")[0] == 1
    assert world.files() == before
    out = capsys.readouterr().out
    assert errors.UNINSTALL_SIGN_OUT_FAILED in out
    no_secrets(out)


def test_ctrl_c_between_two_deletes_then_a_second_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.fill()
    real = Path.unlink
    done: list[Path] = []

    def stop_at_the_second(path: Path, missing_ok: bool = False) -> None:
        if done:
            raise KeyboardInterrupt
        done.append(path)
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stop_at_the_second)
    with pytest.raises(KeyboardInterrupt):
        world.run("yes", "yes")
    monkeypatch.setattr(Path, "unlink", real)
    assert world.files()
    assert world.run("yes", "yes")[0] == 0
    assert world.files() == set()


@pytest.mark.parametrize("answered", [[], ["yes"]], ids=["first", "lists"])
def test_end_of_input_at_a_question(answered: list[str], world: World) -> None:
    world.fill()
    before = {path for path in world.files() if path.parts[0] == "lists"}
    left = list(answered)

    def ask(_: str) -> str:
        if left:
            return left.pop(0)
        raise EOFError

    terminal = Terminal(stdin_is_tty=lambda: True, stdout_is_tty=lambda: True, input_fn=ask)
    everything = world.files()
    code = uninstall.run(lambda _: world.fake, terminal=terminal)
    if answered:  # the lists question: they stay
        assert code == 0
        assert world.files() == before
    else:
        assert code == 1
        assert world.files() == everything


def test_lists_in_a_source_checkout_stay_without_the_second_yes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.fill()
    (world.lists / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.delenv(access.LISTS_FOLDER_ENV)
    monkeypatch.setattr(access, "default_path", lambda: world.lists / access.FILE_NAME)
    before = {path for path in world.files() if path.parts[0] == "lists"}
    assert world.run("yes", "")[0] == 0
    assert world.files() == before


@unix_modes
@pytest.mark.parametrize("mode", [0o000, 0o444], ids=["no access", "no search"])
@pytest.mark.parametrize("which", ["model", "log", "lists"])
def test_a_folder_that_cannot_be_read_is_said_and_fails(
    which: str, mode: int, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fill()
    folder = {"model": world.model, "log": world.log, "lists": world.lists}[which]
    folder.chmod(mode)
    try:
        assert world.run(dry_run=True)[0] == 1
        out = capsys.readouterr().out
        assert f"cannot be read: {folder}" in out
        assert world.run("yes", "yes")[0] == 1
        assert f"cannot be read: {folder}" in capsys.readouterr().out
    finally:
        folder.chmod(0o700)


@unix_modes
def test_only_an_unreadable_folder_is_not_nothing_found(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.log.mkdir(parents=True)
    world.log.chmod(0o000)
    try:
        assert world.run()[0] == 1
    finally:
        world.log.chmod(0o700)
    assert errors.UNINSTALL_NOTHING not in capsys.readouterr().out


def windows_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    world = make_world(monkeypatch, tmp_path, "windows")
    monkeypatch.setattr(
        secrets_store,
        "WINDOWS_BACKENDS",
        (*secrets_store.WINDOWS_BACKENDS, type(keyring.get_keyring())),
    )
    return world


def test_windows_an_old_copy_alone_is_found_and_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    keyring.set_password(secrets_store._COPY, secrets_store.ACCOUNT, f"old {SESSION}")
    assert world.run("yes")[0] == 0
    assert keyring.get_password(secrets_store._COPY, secrets_store.ACCOUNT) is None
    out = capsys.readouterr().out
    assert errors.UNINSTALL_NOTHING not in out
    assert errors.UNINSTALL_OLD_COPY in out
    no_secrets(out)


@pytest.mark.parametrize("system", SYSTEMS)
def test_the_store_app_step_is_for_windows_only(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, system)
    world.fill()
    for run in ({"dry_run": True}, {}):
        world.run(*(() if run else ("yes", "yes")), **run)
        assert (errors.UNINSTALL_STORE_APP in capsys.readouterr().out) == (system == "windows")


def test_linux_looks_at_the_default_model_folder_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, "linux")
    world.fill()
    default = world.home / ".local" / "share" / "tg-reader" / "models"
    assert default != world.model
    default.mkdir(parents=True)
    for name in voice_model.file_names():
        (default / name).write_text("x", encoding="utf-8")
    voice_model.lock_path(default).write_text("", encoding="utf-8")
    assert world.run("yes", "yes")[0] == 0
    assert world.files() == set()
    assert not default.exists()
    assert errors.UNINSTALL_XDG_NOT_SET not in capsys.readouterr().out


@pytest.mark.parametrize("which", ["set", "default"])
def test_linux_holds_the_download_lock_of_both_places(
    which: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path, "linux")
    world.fill()
    default = world.home / ".local" / "share" / "tg-reader" / "models"
    default.mkdir(parents=True)
    folder = world.model if which == "set" else default
    lock = voice_model.lock_path(folder)
    lock.write_text("", encoding="utf-8")
    fd = platforms.open_file(lock, os.O_RDWR)
    assert platforms.try_lock(fd)
    before = world.files()
    try:
        assert world.run() == (1, [])
    finally:
        os.close(fd)
    assert world.files() == before


def test_linux_says_when_xdg_data_home_is_not_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, "linux")
    monkeypatch.delenv("XDG_DATA_HOME")
    assert world.run(dry_run=True)[0] == 0
    assert errors.UNINSTALL_XDG_NOT_SET in capsys.readouterr().out


def test_windows_a_read_only_file_is_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path, "windows")
    world.fill()
    voice_model.lock_path(world.model).chmod(0o444)
    real = Path.unlink

    def as_windows(path: Path, missing_ok: bool = False) -> None:
        if not path.lstat().st_mode & 0o200:
            raise PermissionError(str(path))
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", as_windows)
    assert world.run("yes", "yes")[0] == 0
    assert world.files() == set()


SERVE = "import sys; from tg_reader import cli; sys.exit(cli.main(['serve']))"


def start_server(home: Path, lock: Path, lists: Path) -> "subprocess.Popen[str]":
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "local"),
        "APPDATA": str(home / "roaming"),
        "XDG_DATA_HOME": str(home / "data"),
        connection_lock.TEST_FOLDER_ENV: str(lock),
        access.LISTS_FOLDER_ENV: str(lists),
        secrets_store.TEST_MODE_ENV: "1",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    return subprocess.Popen(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-c", SERVE],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def ask_hello(server: "subprocess.Popen[str]") -> str:
    hello = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    }
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": hello}
    assert server.stdin is not None and server.stdout is not None
    server.stdin.write(json.dumps(request) + "\n")
    server.stdin.flush()
    return server.stdout.readline()


def server_lists(tmp_path: Path) -> Path:
    lists = tmp_path / "server-lists"
    lists.mkdir()
    for name in (access.FILE_NAME, access.OPENED_FILE_NAME):
        (lists / name).touch()
    return lists


@pytest.mark.parametrize("held", [False, True], ids=["two servers", "while alone is held"])
def test_servers_answer_beside_the_presence_lock(
    held: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lock = tmp_path / "lock"
    lock.mkdir()
    monkeypatch.setenv(connection_lock.TEST_FOLDER_ENV, str(lock))
    lists = server_lists(tmp_path)
    with connection_lock.alone() if held else contextlib.nullcontext(True) as alone:
        assert alone
        servers = [start_server(tmp_path, lock, lists) for _ in range(1 if held else 2)]
        try:
            for server in servers:
                assert json.loads(ask_hello(server))["id"] == 1
            for server in servers:
                server.communicate(timeout=30)
                assert server.returncode == 0
        finally:
            for server in servers:
                server.kill()


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param("read-only folder", marks=unix_modes),
        "a file in place of the folder",
        pytest.param("linked lock file", marks=unix_links),
    ],
)
def test_serve_starts_when_the_presence_file_cannot_be_used(broken: str, tmp_path: Path) -> None:
    folder = tmp_path / "lock"
    lists = server_lists(tmp_path)
    target = tmp_path / "target"
    if broken == "read-only folder":
        folder.mkdir(mode=0o500)
    elif broken == "a file in place of the folder":
        folder.write_text("", encoding="utf-8")
    else:
        folder.mkdir()
        target.write_text("keep", encoding="utf-8")
        (folder / connection_lock.PRESENCE_NAME).symlink_to(target)
    server = start_server(tmp_path, folder, lists)
    try:
        first = ask_hello(server)
        out, err = server.communicate(timeout=30)
    finally:
        server.kill()
    assert json.loads(first)["id"] == 1
    for line in out.splitlines():
        json.loads(line)
    assert server.returncode == 0
    assert "presence lock" in err
    if broken == "linked lock file":
        assert target.read_text(encoding="utf-8") == "keep"


# --- the private copy of a packaged Claude app (Windows) --------------------------------------

FAMILIES = [
    "AnthropicPBC.Claude_fnn82j28hfe8t",
    "Claude_abcdefghij123",
    "anthropicpbc.claude_FNN82J28HFE8T",
]
FOREIGN = [
    "Other.App_fnn82j28hfe8t",
    "Claude_abc",
    "EvilClaude_fnn82j28hfe8t",
    "Evil.Claude_fnn82j28hfe8t",
    "Claude_fnn82j28hfe8tx",
    "AnthropicPBC.Claude_fnn82j28hfe8t.bak",
]


def cache_of(world: World, family: str) -> Path:
    return world.local / "Packages" / family / "LocalCache"


def fill_copy(world: World, family: str, lists: bool = False) -> Path:
    data = cache_of(world, family) / "Local" / "tg-reader"
    for folder, names in (
        (data / "models", voice_model.file_names()),
        (data, ["models.lock"]),
        (data / "Logs", [*call_log.FILE_NAMES, call_log.LOCK_NAME, secrets_store.LOCK_NAME]),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_text(f"{CHAT_NAME} {PHONE}", encoding="utf-8")
    if lists:
        for side in ("Local", "Roaming"):
            folder = cache_of(world, family) / side / "Telegram Reader" / "lists"
            folder.mkdir(parents=True)
            (folder / access.FILE_NAME).write_text(CHAT_NAME, encoding="utf-8")
    return data


@pytest.mark.parametrize("family", FAMILIES)
def test_the_private_copy_is_removed(
    family: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = fill_copy(world, family)
    assert world.run("yes")[0] == 0
    assert world.files() == set()
    assert not data.exists()
    assert (cache_of(world, family) / "Local").is_dir()  # never removed
    out = capsys.readouterr().out
    assert str(data / "models") in out and str(data / "Logs") in out
    no_secrets(out)


@pytest.mark.parametrize("system", ["macos", "linux"])
def test_only_windows_looks_in_the_private_copy(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = make_world(monkeypatch, tmp_path, system)
    fill_copy(world, FAMILIES[0])
    before = world.files()
    assert world.run() == (0, [])
    assert world.files() == before


def test_another_package_is_never_opened_or_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    world.fill()
    for family in FOREIGN:
        fill_copy(world, family)
    before = {path for path in world.files() if "Packages" in path.parts}
    seen: list[str] = []
    for name in ("listdir", "lstat", "stat", "open", "scandir"):
        real = getattr(os, name)

        def spy(path: object = ".", *args: object, _real=real, **kwargs: object) -> object:
            seen.append(str(path))
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, spy)
    assert world.run("yes", "yes")[0] == 0
    monkeypatch.undo()
    out = capsys.readouterr().out
    for family in FOREIGN:
        folder = str(world.local / "Packages" / family)
        assert not any(path == folder or path.startswith(folder + os.sep) for path in seen)
        assert folder not in out
    assert {path for path in world.files() if "Packages" in path.parts} == before


def test_unknown_files_in_the_private_copy_stay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = fill_copy(world, FAMILIES[0])
    unknown = data / "Logs" / "private-name.log"
    unknown.write_text("keep", encoding="utf-8")
    assert world.run("yes")[0] == 0
    assert world.files() == {unknown.relative_to(world.home.parent)}
    out = capsys.readouterr().out
    assert f"1 other file stays in {data / 'Logs'}" in out
    assert unknown.name not in out


@pytest.mark.parametrize("second", ["yes", ""], ids=["delete the lists", "keep the lists"])
@pytest.mark.parametrize(("side", "variable"), [("Local", "LOCALAPPDATA"), ("Roaming", "APPDATA")])
def test_lists_in_the_private_copy_follow_the_second_answer(
    side: str,
    variable: str,
    second: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    fill_copy(world, FAMILIES[0], lists=True)
    real = Path(os.environ[variable]) / "Telegram Reader" / "lists"
    monkeypatch.setenv(access.LISTS_FOLDER_ENV, str(real))
    private = cache_of(world, FAMILIES[0]) / side / "Telegram Reader" / "lists"
    code, asked = world.run("yes", second)
    assert code == 0 and len(asked) == 2
    assert (private / access.FILE_NAME).exists() == (second != "yes")
    assert private.is_dir()  # only `tg-reader` folders are removed below `Packages`
    assert (cache_of(world, FAMILIES[0]) / side).is_dir()
    assert str(private) in capsys.readouterr().out


def test_lists_folder_that_is_localappdata_never_removes_the_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    local = cache_of(world, FAMILIES[0]) / "Local"
    local.mkdir(parents=True)
    (local / access.FILE_NAME).write_text("", encoding="utf-8")
    monkeypatch.setenv(access.LISTS_FOLDER_ENV, str(world.local))
    assert world.run("yes", "yes")[0] == 0
    assert local.is_dir() and not (local / access.FILE_NAME).exists()


@unix_links
@pytest.mark.parametrize(
    "level", [1, 2, 3, 4, 5], ids=["family", "LocalCache", "Local", "tg-reader", "Logs"]
)
@pytest.mark.parametrize("kind", ["link", "junction"])
def test_a_link_below_packages_is_not_followed(
    level: int,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = fill_copy(world, FAMILIES[0])
    logs = data / "Logs"
    linked = [world.local / "Packages" / FAMILIES[0]]
    for part in logs.relative_to(linked[0]).parts:
        linked.append(linked[-1] / part)
    folder = linked[level - 1]
    if kind == "link":
        moved = tmp_path / "moved"
        folder.rename(moved)
        folder.symlink_to(moved, target_is_directory=True)
        kept = sorted(path.relative_to(moved) for path in moved.rglob("*"))
    else:  # a junction is no symbolic link: only `isjunction` says so
        moved = folder
        monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == folder)
        kept = sorted(path.relative_to(moved) for path in moved.rglob("*"))
    world.fill()
    assert world.run("yes", "yes")[0] == 1
    assert sorted(path.relative_to(moved) for path in moved.rglob("*")) == kept
    assert "A linked folder is not followed" in capsys.readouterr().out


def test_dry_run_changes_nothing_in_the_private_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = fill_copy(world, FAMILIES[0])
    before = sorted(world.home.parent.rglob("*"))
    assert world.run(dry_run=True) == (0, [])
    assert sorted(world.home.parent.rglob("*")) == before
    out = capsys.readouterr().out
    assert str(data / "models") in out
    assert errors.UNINSTALL_STORE_APP in out


def test_the_download_lock_of_the_private_copy_is_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = fill_copy(world, FAMILIES[0])
    fd = platforms.open_file(data / "models.lock", os.O_RDWR)
    assert platforms.try_lock(fd)
    before = world.files()
    try:
        assert world.run() == (1, [])
    finally:
        os.close(fd)
    assert world.files() == before


def test_one_file_seen_under_two_paths_is_counted_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = cache_of(world, FAMILIES[0]) / "Local" / "tg-reader"
    for real, private in (
        (world.log / call_log.LOG_NAME, data / "Logs" / call_log.LOG_NAME),
        (voice_model.lock_path(world.model), data / "models.lock"),
    ):
        real.parent.mkdir(parents=True, exist_ok=True)
        private.parent.mkdir(parents=True, exist_ok=True)
        real.write_text("x", encoding="utf-8")
        os.link(real, private)
    assert world.run("yes")[0] == 0
    assert "Call log: 1 file, 1 bytes" in capsys.readouterr().out
    assert world.files() == set()


@unix_modes
@pytest.mark.parametrize("which", ["Packages", "Logs"])
def test_a_private_folder_that_cannot_be_read_is_said(
    which: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    data = fill_copy(world, FAMILIES[0])
    folder = data / "Logs" if which == "Logs" else world.local / "Packages"
    folder.chmod(0o000)
    try:
        assert world.run(dry_run=True)[0] == 1
        assert f"cannot be read: {folder}" in capsys.readouterr().out
    finally:
        folder.chmod(0o700)


@pytest.mark.parametrize("main", [None, "another-session"], ids=["keys only", "newer sign-in"])
def test_windows_an_old_copy_with_a_session_names_devices(
    main: str | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    secrets_store.save(Credentials(1, API_HASH, main))
    keyring.set_password(
        secrets_store._COPY,
        secrets_store.ACCOUNT,
        json.dumps({"api_id": 1, "api_hash": API_HASH, "session": SESSION}),
    )
    assert world.run("yes")[0] == 0
    assert keyring.get_password(secrets_store._COPY, secrets_store.ACCOUNT) is None
    out = capsys.readouterr().out
    assert errors.UNINSTALL_OLD_COPY in out
    no_secrets(out)


@pytest.mark.parametrize("case", ["the app's own folder", "a path with .."])
def test_an_empty_folder_of_the_package_is_never_removed(
    case: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    world.fill()
    cache = cache_of(world, FAMILIES[0])
    if case == "a path with ..":
        theirs = cache / "Local"
        (world.local / "x").mkdir(parents=True)
        named = world.local / "x" / ".." / "Packages" / FAMILIES[0] / "LocalCache" / "Local"
    else:
        theirs = cache / "Roaming" / "Claude"
        named = Path(os.environ["APPDATA"]) / "Claude"
        named.mkdir(parents=True)
        (named / access.FILE_NAME).write_text("", encoding="utf-8")
    theirs.mkdir(parents=True)
    if case == "a path with ..":  # this run deletes a list file there, and it is then empty
        (theirs / access.FILE_NAME).write_text("", encoding="utf-8")
    monkeypatch.setenv(access.LISTS_FOLDER_ENV, str(named))
    assert world.run("yes", "yes")[0] == 0
    assert theirs.is_dir()


def test_a_lists_folder_with_no_list_file_stays(world: World) -> None:
    world.fill()
    for path in world.lists.iterdir():
        path.unlink()
    assert world.run("yes")[0] == 0
    assert world.lists.is_dir()


@unix_links
@pytest.mark.parametrize("kind", ["link", "junction"])
@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry run"])
def test_a_linked_family_folder_fails_the_command(
    dry_run: bool,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    fill_copy(world, FAMILIES[0])
    family = world.local / "Packages" / FAMILIES[0]
    if kind == "link":
        moved = tmp_path / "moved"
        family.rename(moved)
        family.symlink_to(moved, target_is_directory=True)
    else:
        monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == family)
    before = sorted(family.rglob("*"))
    # Nothing else of the reader is here: it must not say that nothing was found.
    assert world.run(dry_run=dry_run)[0] == 1
    out = capsys.readouterr().out
    assert "A linked folder is not followed" in out
    assert errors.UNINSTALL_NOTHING not in out
    assert sorted(family.rglob("*")) == before


def test_an_empty_real_lists_folder_stays_when_only_the_private_copy_had_a_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = windows_world(monkeypatch, tmp_path)
    fill_copy(world, FAMILIES[0], lists=True)
    real = world.local / "Telegram Reader" / "lists"
    real.mkdir(parents=True)
    monkeypatch.setenv(access.LISTS_FOLDER_ENV, str(real))
    private = cache_of(world, FAMILIES[0]) / "Local" / "Telegram Reader" / "lists"
    assert world.run("yes", "yes")[0] == 0
    assert not (private / access.FILE_NAME).exists()
    assert real.is_dir()  # this run deleted nothing in it


# --- the answer to the morning offer (spec 069, AC-8) -----------------------------------------


@pytest.mark.parametrize("system", SYSTEMS)
def test_ac8_the_morning_offer_file_is_listed_and_deleted(
    system: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(monkeypatch, tmp_path, system)
    assert morning_offer.store("no", datetime.date(2026, 12, 29))
    leftover = world.lock / (morning_offer.TMP_PREFIX + "abc")
    leftover.write_text("{}", encoding="utf-8")
    assert world.run("yes")[0] == 0
    out = capsys.readouterr().out
    assert "Service files: 2 files" in out
    assert not morning_offer.path().exists() and not leftover.exists()
    assert not world.lock.exists()


def test_ac8_a_private_copy_of_the_offer_file_is_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The service folder is outside `AppData`, so Windows redirects no file of it. Were it
    inside, its private copy would be found as the other folders' copies are."""
    world = make_world(monkeypatch, tmp_path, "windows")
    folder = world.local / "tg-reader" / "service"
    monkeypatch.setenv(connection_lock.TEST_FOLDER_ENV, str(folder))
    copy = cache_of(world, FAMILIES[0]) / "Local" / "tg-reader" / "service"
    for place in (folder, copy):
        place.mkdir(parents=True)
        (place / morning_offer.FILE_NAME).write_text("{}", encoding="utf-8")
    assert world.run("yes")[0] == 0
    assert not (folder / morning_offer.FILE_NAME).exists()
    assert not (copy / morning_offer.FILE_NAME).exists()
