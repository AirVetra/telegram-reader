"""Spec 036, slice 6: the sign-in on Windows (A1 to A5), with a fake Credential Manager that
copies an entry the way `WinVaultKeyring` does. The real one is checked in CI by
`scripts/store_check.py`."""

import contextlib
import json
import os
import runpy
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import keyring.backends.Windows
import keyring.errors
import pytest
from conftest import MemoryKeyring
from fakes import FakeTelegram
from test_login import factory_for, scripted

from tg_reader import errors, platforms, secrets_store
from tg_reader.commands import dialogs, login, logout, status
from tg_reader.errors import (
    KeychainSaveFailed,
    SignInCopyLeft,
    SignInLost,
    SignInUnchecked,
    StoredSessionDamaged,
    StoreUnreadable,
)
from tg_reader.secrets_store import Credentials

REAL_CONSOLE_CHECK = platforms.console_draws_colour  # conftest replaces it in every test
SERVICE = secrets_store.SERVICE
COPY = "default@" + SERVICE
ROOT = Path(__file__).resolve().parent.parent
CREDS = Credentials(api_id=1, api_hash="h" * 32, session="old-session")


class FakeVault(MemoryKeyring):
    """Targets as in the Credential Manager: `set_password` first copies an existing entry to
    `<user>@<service>`; `delete_password` removes both names of the user."""

    def __init__(self) -> None:
        super().__init__()
        self.targets: dict[str, tuple[str, str]] = {}
        self.persist: object = "enterprise"
        self.persisted: list[object] = []
        self.fail_write = False
        self.stuck_copy = False
        self.calls: list[str] = []

    def get_password(self, service: str, username: str) -> str | None:
        self.calls.append("read")
        entry = self.targets.get(service)
        if entry is None or entry[0] != username:
            entry = self.targets.get(f"{username}@{service}")
        return None if entry is None else entry[1]

    def set_password(self, service: str, username: str, password: str) -> None:
        self.calls.append("write")
        if self.fail_write:
            raise OSError("secret detail")
        existing = self.targets.get(service)
        if existing is not None:
            self.targets[f"{existing[0]}@{service}"] = existing
        self.targets[service] = (username, password)
        self.persisted.append(self.persist)

    def delete_password(self, service: str, username: str) -> None:
        self.calls.append("delete")
        deleted = False
        for target in (service, f"{username}@{service}"):
            if target in self.targets and self.targets[target][0] == username:
                deleted = True
                if self.stuck_copy and target.startswith("default@"):
                    raise OSError("CredDelete failed")  # what was before is already gone
                del self.targets[target]
        if not deleted:
            raise keyring.errors.PasswordDeleteError("not found")


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> FakeVault:
    folder = tmp_path_factory.mktemp("lock")
    monkeypatch.setattr(platforms, "log_folder", lambda: folder)
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (FakeVault,))
    monkeypatch.setattr(secrets_store, "WINDOWS_BACKENDS", (FakeVault,))
    monkeypatch.setattr(secrets_store, "LOCKED_BACKENDS", (FakeVault,))
    backend = FakeVault()
    keyring.set_keyring(backend)
    return backend


def sessions(vault: FakeVault) -> list[str | None]:
    return [json.loads(value)["session"] for _, value in vault.targets.values()]


def test_windows_accepts_the_credential_manager_only() -> None:
    accepted = secrets_store.ACCEPTED_PER_SYSTEM["windows"]
    assert accepted == (keyring.backends.Windows.WinVaultKeyring,)
    assert accepted == secrets_store.WINDOWS_BACKENDS
    assert accepted[0] in secrets_store.LOCKED_BACKENDS


def test_the_fake_leaves_a_copy_as_the_library_does(vault: FakeVault) -> None:
    vault.set_password(SERVICE, "default", "first")
    vault.set_password(SERVICE, "default", "second")
    assert set(vault.targets) == {SERVICE, COPY}


def test_every_write_stays_on_this_computer_and_leaves_no_copy(vault: FakeVault) -> None:
    secrets_store.save(CREDS)
    secrets_store.save(CREDS.with_session("new-session"))
    assert vault.persisted == ["local machine", "local machine"]
    assert set(vault.targets) == {SERVICE}
    assert sessions(vault) == ["new-session"]


def test_a_copy_left_by_another_writer_is_removed_by_the_next_change(vault: FakeVault) -> None:
    secrets_store.save(CREDS)
    vault.targets[COPY] = vault.targets[SERVICE]
    assert secrets_store.clear_session() == CREDS.without_session()
    assert set(vault.targets) == {SERVICE}
    assert sessions(vault) == [None]
    vault.targets[COPY] = vault.targets[SERVICE]
    secrets_store.delete()
    assert vault.targets == {}


def test_a_write_that_fails_after_the_delete_says_to_type_the_keys_again(
    vault: FakeVault,
) -> None:
    secrets_store.save(CREDS)
    vault.fail_write = True
    with pytest.raises(SignInLost) as caught:
        secrets_store.clear_session()
    assert vault.targets == {}  # the session is gone, which is the safe direction
    text = errors.message_for(caught.value)
    assert "type the API ID and API hash again" in text
    assert "secret detail" not in text


def test_a_first_write_that_fails_has_lost_nothing(vault: FakeVault) -> None:
    vault.fail_write = True
    with pytest.raises(KeychainSaveFailed) as caught:
        secrets_store.save(CREDS)
    assert type(caught.value) is KeychainSaveFailed


@pytest.mark.parametrize("change", ["save", "delete", "clear_session"])
def test_a_copy_that_cannot_be_removed_is_a_failed_save(vault: FakeVault, change: str) -> None:
    secrets_store.save(CREDS)
    vault.targets[COPY] = vault.targets[SERVICE]
    vault.stuck_copy = True
    actions: dict[str, Any] = {
        "save": lambda: secrets_store.save(CREDS),
        "delete": secrets_store.delete,
        "clear_session": secrets_store.clear_session,
    }
    before = dict(vault.targets)
    with pytest.raises(SignInCopyLeft) as caught:
        actions[change]()
    assert COPY in errors.message_for(caught.value)
    assert vault.targets == before  # the main entry, with the app keys, was not touched


@pytest.mark.parametrize("error", [SignInLost, SignInCopyLeft, SignInUnchecked])
def test_the_new_store_errors_reach_every_reader(error: type[KeychainSaveFailed]) -> None:
    assert issubclass(error, KeychainSaveFailed)  # so every `STORE_ERRORS` handler takes it
    raised = error(error.__name__)
    assert errors.mcp_message_for(raised) == errors.MCP_SIGN_IN_INVALID


def test_the_largest_value_fits_the_credential_manager() -> None:
    largest = json.dumps(
        {"api_id": 9_999_999_999, "api_hash": "f" * 32, "session": "1" + "A" * 368}
    )
    assert len(largest.encode("utf-16-le")) < 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE


# --- logout and login ------------------------------------------------------------------------


@pytest.mark.parametrize("remove_keys", [False, True])
def test_logout_leaves_no_copy_of_the_session(vault: FakeVault, remove_keys: bool) -> None:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    assert logout.run(factory_for(fake), remove_keys=remove_keys) == 0
    assert set(vault.targets) == (set() if remove_keys else {SERVICE})
    assert sessions(vault) == ([] if remove_keys else [None])


def test_logout_that_loses_the_keys_says_so(
    vault: FakeVault, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    vault.fail_write = True
    assert logout.run(factory_for(FakeTelegram())) == 1
    assert capsys.readouterr().out == errors.SIGN_IN_LOST_AFTER_SIGN_OUT + "\n"


def test_logout_with_a_copy_left_names_it(
    vault: FakeVault, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    vault.targets[COPY] = vault.targets[SERVICE]
    vault.stuck_copy = True
    assert logout.run(factory_for(FakeTelegram())) == 1
    assert capsys.readouterr().out == errors.SIGN_IN_COPY_LEFT + "\n"


def test_logout_of_a_damaged_session_that_loses_the_keys_says_so(
    vault: FakeVault, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    vault.fail_write = True

    def damaged(creds: Credentials) -> FakeTelegram:
        raise StoredSessionDamaged("StoredSessionDamaged")

    assert logout.run(damaged) == 1
    assert capsys.readouterr().out == f"{errors.SIGN_IN_LOST} {errors.END_IN_DEVICES}\n"


# --- findings of the review of slice 6 --------------------------------------------------------


@pytest.mark.parametrize("command", [status.run, dialogs.run], ids=["status", "dialogs"])
@pytest.mark.parametrize("error", [SignInLost, SignInCopyLeft, SignInUnchecked])
def test_status_and_dialogs_keep_the_windows_texts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: Any,
    error: type[KeychainSaveFailed],
) -> None:
    """A sign-in ended elsewhere is cleared during the check, and that clear fails."""
    secrets_store.save(CREDS)

    def fail(failed: str | None = None) -> None:
        raise error(error.__name__)

    monkeypatch.setattr(secrets_store, "clear_session", fail)
    fake = FakeTelegram()
    fake.me = None  # type: ignore[assignment]
    assert command(factory_for(fake)) == 1
    out = capsys.readouterr().out
    assert errors.message_for(error(error.__name__)) in out
    assert errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT not in out


class Unreadable(FakeVault):
    """Every read after the first write fails."""

    written = False

    def set_password(self, service: str, username: str, password: str) -> None:
        super().set_password(service, username, password)
        self.written = True

    def get_password(self, service: str, username: str) -> str | None:
        if self.written and service == SERVICE:
            raise OSError("secret detail")
        return super().get_password(service, username)


def test_a_write_that_cannot_be_read_back_does_not_say_that_nothing_was_kept(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (Unreadable,))
    monkeypatch.setattr(secrets_store, "WINDOWS_BACKENDS", (Unreadable,))
    monkeypatch.setattr(secrets_store, "LOCKED_BACKENDS", (Unreadable,))
    backend = Unreadable()
    keyring.set_keyring(backend)
    with pytest.raises(SignInUnchecked) as caught:
        secrets_store.save(CREDS)
    assert backend.targets  # it is stored
    assert "Nothing was kept" not in errors.message_for(caught.value)


@pytest.mark.parametrize("path", ["login", "logout"])
@pytest.mark.parametrize("failure", ["lost", "refused"])
def test_a_damaged_session_never_claims_a_sign_out_on_telegram(
    vault: FakeVault,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
    failure: str,
) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "windows")
    secrets_store.save(CREDS)
    if failure == "lost":
        vault.fail_write = True
    else:  # the delete itself is refused, so nothing is lost
        monkeypatch.setattr(vault, "delete_password", _refuse)

    def damaged(creds: Credentials) -> FakeTelegram:
        raise StoredSessionDamaged("StoredSessionDamaged")

    if path == "login":
        assert login.run(scripted([], []), damaged) == 1
    else:
        assert logout.run(damaged) == 1
    out = capsys.readouterr().out
    assert "Signed out" not in out
    if failure == "lost" or path == "login":
        assert "Settings → Devices, end it there." in out


def _refuse(service: str, username: str) -> None:
    raise OSError("refused")


class Between(FakeVault):
    """Another process writes between this process's first read and its read under the lock."""

    def __init__(self, first: str | None, then: tuple[str, str]) -> None:
        super().__init__()
        self.first, self.then = first, then
        self.reads = 0

    def get_password(self, service: str, username: str) -> str | None:
        self.reads += 1
        if self.reads == 1:
            self.targets[SERVICE] = self.then
            return self.first
        return super().get_password(service, username)


@pytest.mark.parametrize("first", [None, "not json"], ids=["missing", "damaged"])
@pytest.mark.parametrize("read", ["load", "has_session"])
def test_a_missing_or_damaged_item_is_read_again_under_the_lock(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch, first: str | None, read: str
) -> None:
    good = json.dumps({"api_id": 1, "api_hash": "h" * 32, "session": "s"})
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (Between,))
    monkeypatch.setattr(secrets_store, "WINDOWS_BACKENDS", (Between,))
    monkeypatch.setattr(secrets_store, "LOCKED_BACKENDS", (Between,))
    backend = Between(first, ("default", good))
    keyring.set_keyring(backend)
    got = getattr(secrets_store, read)()
    assert got if read == "has_session" else got.session == "s"
    assert backend.targets[SERVICE] == ("default", good)  # not deleted


def test_a_read_during_a_long_change_says_it_could_not_read(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets_store, "LOCK_WAIT_SECONDS", 0.2)
    with held_by_another_process(platforms.log_folder()), pytest.raises(StoreUnreadable):
        secrets_store.load()


def interrupt_after(vault: FakeVault, monkeypatch: pytest.MonkeyPatch, call: str) -> None:
    """Control-C arrives as the first delete of the main entry, or the first write, returns."""
    real = getattr(vault, call)
    interrupted: list[bool] = []

    def once(service: str, *args: str) -> None:
        real(service, *args)
        if service == SERVICE and not interrupted:
            interrupted.append(True)
            raise KeyboardInterrupt

    monkeypatch.setattr(vault, call, once)


def change_now(change: str) -> None:
    if change == "save":
        secrets_store.save(CREDS.with_session("new-session"))
    else:
        secrets_store.clear_session()


@pytest.mark.parametrize("change", ["save", "clear_session"])
@pytest.mark.parametrize("call", ["delete_password", "set_password"])
def test_control_c_during_a_change_keeps_the_keys_and_no_session(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch, change: str, call: str
) -> None:
    secrets_store.save(CREDS)
    interrupt_after(vault, monkeypatch, call)
    with pytest.raises(KeyboardInterrupt):
        change_now(change)
    assert set(vault.targets) == {SERVICE}
    assert sessions(vault) == [None]


def test_control_c_in_a_first_save_leaves_nothing(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    interrupt_after(vault, monkeypatch, "set_password")
    with pytest.raises(KeyboardInterrupt):
        secrets_store.save(CREDS)
    assert vault.targets == {}


@pytest.mark.parametrize("change", ["save", "delete", "clear_session"])
def test_a_read_that_fails_before_any_change_does_not_say_the_store_was_changed(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    secrets_store.save(CREDS)
    read = vault.get_password

    def no_copy_read(service: str, username: str) -> str | None:
        if service == COPY:
            raise OSError("secret detail")
        return read(service, username)

    monkeypatch.setattr(vault, "get_password", no_copy_read)
    before = dict(vault.targets)
    with pytest.raises(KeychainSaveFailed) as caught:
        secrets_store.delete() if change == "delete" else change_now(change)
    assert type(caught.value) is KeychainSaveFailed
    assert vault.targets == before


@pytest.mark.parametrize("broken", ["open_file", "try_lock"])
def test_without_a_usable_lock_file_a_read_of_nothing_still_answers(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def fail(*args: object) -> Any:
        raise OSError("no lock here")

    monkeypatch.setattr(platforms, broken, fail)
    assert secrets_store.load() is None
    assert secrets_store.has_session() is False


@pytest.mark.parametrize("remove_keys", [False, True])
def test_logout_of_a_damaged_session_with_a_refused_delete_says_it_is_still_there(
    vault: FakeVault,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    remove_keys: bool,
) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "windows")
    secrets_store.save(CREDS)
    monkeypatch.setattr(vault, "delete_password", _refuse)

    def damaged(creds: Credentials) -> FakeTelegram:
        raise StoredSessionDamaged("StoredSessionDamaged")

    assert logout.run(damaged, remove_keys=remove_keys) == 1
    assert capsys.readouterr().out == errors.KEYCHAIN_FAILED_DAMAGED + "\n"


def test_a_lock_that_fails_with_another_error_is_a_failed_save(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(fd: int) -> bool:
        raise OSError("no locks on this drive")

    monkeypatch.setattr(platforms, "try_lock", broken)
    with pytest.raises(KeychainSaveFailed):
        secrets_store.save(CREDS)
    assert vault.targets == {}


# --- the lock across processes ---------------------------------------------------------------


@contextlib.contextmanager
def held_by_another_process(folder: Path) -> Iterator[None]:
    code = (
        "import sys; from pathlib import Path; from tg_reader import platforms;"
        "import os; fd = platforms.open_file(Path(sys.argv[1]), os.O_RDWR | os.O_CREAT, 0o600);"
        "assert platforms.try_lock(fd); print('locked', flush=True); sys.stdin.read()"
    )
    holder = subprocess.Popen(  # noqa: S603 - our own interpreter and code
        [sys.executable, "-c", code, str(folder / secrets_store.LOCK_NAME)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ},
    )
    assert holder.stdout is not None and holder.stdin is not None
    try:
        assert holder.stdout.readline().strip() == b"locked"
        yield
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)


@pytest.mark.parametrize("change", ["save", "delete", "clear_session"])
def test_a_busy_lock_is_a_failed_save_and_nothing_is_touched(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    secrets_store.save(CREDS)
    monkeypatch.setattr(secrets_store, "LOCK_WAIT_SECONDS", 0.2)
    before, vault.calls = dict(vault.targets), []
    actions: dict[str, Any] = {
        "save": lambda: secrets_store.save(CREDS),
        "delete": secrets_store.delete,
        "clear_session": secrets_store.clear_session,
    }
    with held_by_another_process(platforms.log_folder()), pytest.raises(KeychainSaveFailed):
        actions[change]()
    assert vault.calls == []  # not even the read of `clear_session`
    assert vault.targets == before
    actions[change]()  # free again


def test_macos_takes_no_lock(
    monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring, tmp_path: Path
) -> None:
    folder = tmp_path / "never"
    monkeypatch.setattr(platforms, "log_folder", lambda: folder)
    secrets_store.save(CREDS)
    secrets_store.delete()
    assert not folder.exists()


# --- the console (A4) ------------------------------------------------------------------------


class Console:
    """The console calls of `kernel32`."""

    def __init__(self, mode: int | None, *, settable: bool = True) -> None:
        self.mode = mode
        self.settable = settable

    def GetStdHandle(self, number: int) -> int:  # noqa: N802
        assert number == -11  # standard output
        return 5

    def GetConsoleMode(self, handle: int, mode: Any) -> int:  # noqa: N802
        if self.mode is None:
            return 0  # not a console window
        mode._obj.value = self.mode
        return 1

    def SetConsoleMode(self, handle: int, mode: int) -> int:  # noqa: N802
        if not self.settable:
            return 0
        self.mode = mode
        return 1


@pytest.mark.parametrize(
    ("console", "works", "mode"),
    [
        (Console(0x0001), True, 0x0005),
        (Console(0x0005), True, 0x0005),
        (Console(None), False, None),
        (Console(0x0001, settable=False), False, 0x0001),
    ],
)
def test_colour_mode_of_the_console(console: Console, works: bool, mode: int | None) -> None:
    assert platforms.enable_colour(console) is works
    assert console.mode == mode


def test_other_systems_need_no_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "macos")
    assert REAL_CONSOLE_CHECK() is True


def test_a_window_that_cannot_draw_gets_the_text_and_no_question(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platforms, "console_draws_colour", lambda: False)
    fake, log = FakeTelegram(), []  # type: ignore[var-annotated]
    assert login.run(scripted([], log), factory_for(fake)) == 1
    out = capsys.readouterr().out
    assert out == errors.QR_NOT_DRAWN + "\n"
    assert "tg-reader login --code" in out
    assert "\x1b" not in out
    assert log == [] and fake.calls == []


def test_login_by_code_needs_no_colour(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platforms, "console_draws_colour", lambda: False)
    answers = ["12345", "hash-secret", "+10000000000", "11111"]
    assert login.run(scripted(answers, []), factory_for(FakeTelegram()), use_code=True) == 0
    assert errors.QR_NOT_DRAWN not in capsys.readouterr().out


# --- the CI script ----------------------------------------------------------------------------


@pytest.mark.parametrize("stuck", [False, True])
def test_the_store_check_reports_and_cleans_up(
    vault: FakeVault,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stuck: bool,
) -> None:
    """The script's own steps on the fake, its second processes replaced by calls here."""
    script = runpy.run_path(str(ROOT / "scripts" / "store_check.py"), run_name="store_check")
    names = script["main"].__globals__
    check_name = names["SERVICE"]
    monkeypatch.setattr(secrets_store, "SERVICE", check_name)
    monkeypatch.setattr(secrets_store, "_COPY", names["COPY"])
    vault.stuck_copy = stuck
    if stuck:  # a copy of the check's own item that the reader cannot remove
        vault.targets[names["COPY"]] = ("default", "old")

    def entry(target: str) -> dict[str, object] | None:
        persist = {"local machine": 2}.get(str(vault.persist), 3)
        return {"Persist": persist} if target in vault.targets else None

    class Done:
        def __init__(self, argv: list[str]) -> None:
            self.returncode = names["child"](argv[-1])

        def wait(self, timeout: float) -> int:
            return int(self.returncode)

    monkeypatch.setitem(names, "entry", entry)
    monkeypatch.setattr(subprocess, "run", Done)
    monkeypatch.setattr(subprocess, "Popen", Done)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["store_check.py"])
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(platforms, "try_lock", lambda fd: True)
    monkeypatch.setattr(platforms, "unlock", lambda fd: None)

    assert names["main"]() == int(stuck)
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == json.dumps({"passed": not stuck})
    assert ("FAIL" in out) is stuck
    if not stuck:
        assert vault.targets == {}
    assert "0123456789abcdef" not in out


class CountedReads(MemoryKeyring):
    reads = 0

    def get_password(self, service: str, username: str) -> str | None:
        self.reads += 1
        return super().get_password(service, username)


def test_macos_reads_a_damaged_item_once_before_it_deletes_it() -> None:
    """A second read could show a second Keychain question."""
    backend = CountedReads()
    backend.set_password(SERVICE, "default", "not json")
    keyring.set_keyring(backend)
    assert secrets_store.load() is None
    assert backend.reads == 1
    assert backend.items == {}
