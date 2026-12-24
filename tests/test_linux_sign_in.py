"""Spec 036, slice 11: the sign-in on Linux (C1 to C3, B1, B3), with a fake Secret Service.
The real GNOME Keyring is checked in CI by `scripts/store_check.py`."""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import keyring
import keyring.backends.SecretService
import pytest
from conftest import MemoryKeyring
from fakes import FakeTelegram
from test_login import factory_for, scripted

from tg_reader import errors, platforms, secrets_store
from tg_reader.commands import login, logout
from tg_reader.errors import KeychainSaveFailed, NoSafeStore

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "store_check.py"
REAL_WARNING_CHECK = platforms.warns_about_the_store  # conftest replaces it in every test
ANSWERS = ["12345", "hash-secret", "+10000000000", "11111"]


def test_linux_accepts_the_secret_service_only() -> None:
    accepted = secrets_store.ACCEPTED_PER_SYSTEM["linux"]
    assert accepted == (keyring.backends.SecretService.Keyring,)
    assert accepted == secrets_store.SECRET_SERVICE_BACKENDS
    assert accepted[0] in secrets_store.LOCKED_BACKENDS
    assert accepted[0] not in secrets_store.WINDOWS_BACKENDS


# --- the warning line (C2) -------------------------------------------------------------------


@pytest.mark.parametrize("use_code", [False, True], ids=["qr", "code"])
@pytest.mark.parametrize("system", ["macos", "windows", "linux"])
def test_login_warns_about_the_keyring_on_linux_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    system: str,
    use_code: bool,
) -> None:
    monkeypatch.setattr(platforms, "system", lambda: system)
    monkeypatch.setattr(platforms, "warns_about_the_store", REAL_WARNING_CHECK)
    login.run(scripted(list(ANSWERS), []), factory_for(FakeTelegram()), use_code=use_code)
    out = capsys.readouterr().out
    assert out.splitlines().count(errors.KEYRING_WARNING) == (1 if system == "linux" else 0)
    if system == "linux":
        first = errors.CODE_NOTICE if use_code else errors.QR_INSTRUCTION
        assert out.index(errors.KEYRING_WARNING) < out.index(first)


def test_the_warning_is_one_line_and_names_both_risks() -> None:
    assert "\n" not in errors.KEYRING_WARNING
    assert "programs" in errors.KEYRING_WARNING
    assert "password" in errors.KEYRING_WARNING
    assert "encrypted" in errors.KEYRING_WARNING


# --- the CI script ---------------------------------------------------------------------------


@pytest.mark.parametrize("ci", [None, "true"])
def test_the_store_check_runs_only_in_ci(ci: str | None) -> None:
    if ci == "true" and sys.platform in ("win32", "linux"):
        pytest.skip("there it runs for real, as a CI job of its own")
    env = {k: v for k, v in os.environ.items() if k != "CI"} | ({"CI": ci} if ci else {})
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, env=env, timeout=60
    )
    expected = "The store check runs in CI on Windows and Linux only.\n"
    assert (done.returncode, done.stdout) == (1, expected)


class FakeKeyring(MemoryKeyring):
    """The Secret Service as the check sees it: one item for a service and a user."""


class Item:
    def __init__(self, value: str, delete: Any) -> None:
        self.value = value
        self.delete = delete

    def get_secret(self) -> bytes:
        return self.value.encode()


def fake_secretstorage(backend: FakeKeyring) -> ModuleType:
    fake = ModuleType("secretstorage")

    class Bus:
        def close(self) -> None:
            pass

    class Collection:
        def __init__(self, bus: Bus) -> None:
            pass

        def is_locked(self) -> bool:
            return False

        def search_items(self, attributes: dict[str, str]) -> list[Item]:
            return [
                Item(value, lambda key=key: backend.items.pop(key))
                for key, value in list(backend.items.items())
                if key[0] == attributes["service"]
            ]

    fake.dbus_init = Bus  # type: ignore[attr-defined]
    fake.Collection = Collection  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Any:
    names = runpy.run_path(str(SCRIPT), run_name="store_check")["main"].__globals__
    monkeypatch.setattr(secrets_store, "SERVICE", names["SERVICE"])
    monkeypatch.setattr(secrets_store, "_COPY", names["COPY"])
    folder = tmp_path_factory.mktemp("lock")
    monkeypatch.setattr(platforms, "log_folder", lambda: folder)
    return names


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch, script: Any) -> FakeKeyring:
    backend = FakeKeyring()
    keyring.set_keyring(backend)
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (FakeKeyring,))
    monkeypatch.setattr(secrets_store, "SECRET_SERVICE_BACKENDS", (FakeKeyring,))
    monkeypatch.setattr(secrets_store, "LOCKED_BACKENDS", (FakeKeyring,))
    monkeypatch.setitem(sys.modules, "secretstorage", fake_secretstorage(backend))
    return backend


@pytest.mark.parametrize("left", [False, True], ids=["clean", "a_session_stays"])
def test_the_linux_store_check_searches_the_collection(
    service: FakeKeyring,
    script: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    left: bool,
) -> None:
    class Done:
        def __init__(self, argv: list[str], **kwargs: object) -> None:
            self.returncode = script["child"](argv[-1])

        def wait(self, timeout: float) -> int:
            return int(self.returncode)

    if left:  # a second item of the check that the reader does not remove
        value = json.dumps({"api_id": 1, "api_hash": "h" * 32, "session": "old"})
        service.items[(script["SERVICE"], "other")] = value
    monkeypatch.setattr(subprocess, "run", Done)
    monkeypatch.setattr(subprocess, "Popen", Done)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "argv", ["store_check.py"])
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(platforms, "try_lock", lambda fd: True)
    monkeypatch.setattr(platforms, "unlock", lambda fd: None)

    assert script["main"]() == int(left)
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == json.dumps({"passed": not left})
    assert ("FAIL" in out) is left
    assert service.items == {}  # cleaned up in both cases
    assert "0123456789abcdef" not in out


@pytest.mark.parametrize("error", ["NoSafeStore", "StoreLocked"])
def test_the_refusal_child_fails_when_the_store_answers(
    service: FakeKeyring, script: Any, error: str
) -> None:
    assert script["child"](f"refused:{error}") == 1


def test_the_refusal_child_passes_when_every_call_is_refused(
    script: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", ())
    assert script["child"]("refused:NoSafeStore") == 0
    assert script["child"]("refused:StoreLocked") == 1


def test_the_login_child_is_refused_before_any_question(
    script: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", ())
    assert script["child"]("cli:login") == 1
    assert capsys.readouterr().out == errors.NO_SAFE_STORE + "\n"


def test_the_workflow_runs_the_linux_checks_and_requires_the_ubuntu_job() -> None:
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "continue-on-error" not in workflow
    for part in (
        "dbus-run-session",
        "gnome-keyring-daemon --unlock",
        "scripts/store_check.py locked",
        "env -u DBUS_SESSION_BUS_ADDRESS",
        "scripts/store_check.py none",
    ):
        assert part in workflow


# --- the findings of the review of slice 11 -------------------------------------------------

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="live-session")
OWN = "reader"


class ManyItems(MemoryKeyring):
    """As the Secret Service: several items may match a service and a user; the library reads and
    deletes the first, and a write replaces only the item with the same attributes."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str]] = []  # (application, value)
        self.after_write: BaseException | None = None

    def get_password(self, service: str, username: str) -> str | None:
        return self.found[0][1] if self.found else None

    def set_password(self, service: str, username: str, password: str) -> None:
        self.found = [item for item in self.found if item[0] != OWN] + [(OWN, password)]
        if self.after_write is not None:
            error, self.after_write = self.after_write, None
            raise error

    def delete_password(self, service: str, username: str) -> None:
        if not self.found:
            raise keyring.errors.PasswordDeleteError("No such password!")
        del self.found[0]

    def sessions(self) -> list[str | None]:
        return [json.loads(value)["session"] for _, value in self.found]


@pytest.fixture
def items(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> ManyItems:
    folder = tmp_path_factory.mktemp("lock")
    monkeypatch.setattr(platforms, "log_folder", lambda: folder)
    for name in ("ALLOWED_BACKENDS", "SECRET_SERVICE_BACKENDS", "LOCKED_BACKENDS"):
        monkeypatch.setattr(secrets_store, name, (ManyItems,))
    monkeypatch.setattr(secrets_store, "_may_prompt", True)
    backend = ManyItems()
    keyring.set_keyring(backend)
    return backend


def two_items(items: ManyItems) -> None:
    secrets_store.save(CREDS)
    items.found.append(("another tool", items.found[0][1]))


@pytest.mark.parametrize("remove_keys", [False, True])
def test_logout_leaves_no_second_item_with_a_session(items: ManyItems, remove_keys: bool) -> None:
    two_items(items)
    assert logout.run(factory_for(FakeTelegram()), remove_keys=remove_keys) == 0
    assert items.sessions() == ([] if remove_keys else [None])
    assert secrets_store.has_session() is False


def test_a_delete_that_leaves_an_item_is_not_reported_as_done(
    items: ManyItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_store.save(CREDS)
    monkeypatch.setattr(items, "delete_password", lambda service, username: None)
    with pytest.raises(KeychainSaveFailed):
        secrets_store.delete()


def test_a_write_that_lands_without_its_reply_is_a_saved_sign_in(items: ManyItems) -> None:
    items.after_write = OSError("no reply")
    secrets_store.save(CREDS)
    assert secrets_store.load() == CREDS


def test_a_write_that_never_lands_is_a_failed_save(
    items: ManyItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: str) -> None:
        raise OSError("refused")

    monkeypatch.setattr(items, "set_password", fail)
    with pytest.raises(KeychainSaveFailed) as caught:
        secrets_store.save(CREDS)
    assert type(caught.value) is KeychainSaveFailed
    assert items.found == []


@pytest.mark.parametrize("stored_before", [False, True])
def test_control_c_as_the_write_returns_leaves_no_session(
    items: ManyItems, stored_before: bool
) -> None:
    if stored_before:
        secrets_store.save(CREDS.without_session())
    items.after_write = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        secrets_store.save(CREDS)
    assert items.sessions() == ([None] if stored_before else [])


def test_a_dismissed_prompt_to_create_the_keyring_says_there_is_no_safe_store(
    items: ManyItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dismissed(service: str, username: str) -> str | None:
        raise keyring.errors.InitError("Failed to create the collection: Prompt dismissed.")

    monkeypatch.setattr(items, "get_password", dismissed)
    with pytest.raises(NoSafeStore):
        secrets_store.load()


def test_the_locked_check_runs_on_a_ci_runner_only(
    script: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def locks(*args: object, **kwargs: object) -> bool:
        raise AssertionError("the keyring of this computer must not be locked")

    monkeypatch.setitem(script, "is_locked", locks)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "argv", ["store_check.py", "locked"])
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert script["main"]() == 1
    assert "CI runner only" in capsys.readouterr().out


@pytest.mark.parametrize("remove_keys", [False, True])
def test_more_items_than_the_limit_are_never_reported_as_removed(
    items: ManyItems, capsys: pytest.CaptureFixture[str], remove_keys: bool
) -> None:
    secrets_store.save(CREDS)
    for number in range(secrets_store.DELETE_LIMIT + 1):
        items.found.append((f"tool {number}", items.found[0][1]))
    assert logout.run(factory_for(FakeTelegram()), remove_keys=remove_keys) == 1
    assert "live-session" in items.sessions()
    assert capsys.readouterr().out == errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT + "\n"


def lost_reply(items: ManyItems, monkeypatch: pytest.MonkeyPatch) -> None:
    real = items.delete_password

    def delete(service: str, username: str) -> None:
        real(service, username)
        raise OSError("no reply")

    monkeypatch.setattr(items, "delete_password", delete)


@pytest.mark.parametrize("remove_keys", [False, True])
def test_a_delete_that_lands_without_its_reply_is_a_done_sign_out(
    items: ManyItems,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    remove_keys: bool,
) -> None:
    secrets_store.save(CREDS)
    lost_reply(items, monkeypatch)
    assert logout.run(factory_for(FakeTelegram()), remove_keys=remove_keys) == 0
    assert items.sessions() == ([] if remove_keys else [None])
    expected = errors.SIGNED_OUT_ALL if remove_keys else errors.SIGNED_OUT
    assert capsys.readouterr().out == expected + "\n"


def test_a_refused_delete_with_a_dismissed_prompt_is_a_plain_failed_save(
    items: ManyItems, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_store.save(CREDS)

    def locked(*args: str) -> None:
        monkeypatch.setattr(items, "get_password", refuse)
        raise keyring.errors.KeyringLocked("dismissed")

    def refuse(*args: str) -> None:
        raise keyring.errors.KeyringLocked("dismissed")

    monkeypatch.setattr(items, "delete_password", locked)
    with pytest.raises(KeychainSaveFailed) as caught:
        secrets_store.delete()
    assert type(caught.value) is KeychainSaveFailed
    assert items.sessions() == ["live-session"]


def test_an_unchecked_change_does_not_claim_that_it_happened() -> None:
    assert "may have been changed" in errors.SIGN_IN_UNCHECKED
    assert "was changed" not in errors.SIGN_IN_UNCHECKED
