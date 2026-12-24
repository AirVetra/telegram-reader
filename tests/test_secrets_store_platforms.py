"""Spec 036, slice 3: which secret store is accepted, and safe refusal.

No real store is touched: the backends here are in memory or only write to `tmp_path`, the
instances of real classes are refused before any call, and `secretstorage` is a fake module.
"""

import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import keyring
import keyring.backend
import keyring.backends.chainer
import keyring.backends.fail
import keyring.backends.kwallet
import keyring.backends.libsecret
import keyring.backends.macOS
import keyring.backends.null
import keyring.backends.SecretService
import keyring.backends.Windows
import keyring.errors
import pytest
from conftest import MemoryKeyring

from tg_reader import cli, secrets_store
from tg_reader.errors import KeychainSaveFailed, NoSafeStore, StoreLocked, StoreUnreadable
from tg_reader.secrets_store import Credentials

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")


class FileKeyring(MemoryKeyring):
    """Stands in for a plain-text file store: every call leaves a file behind."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder

    def set_password(self, service: str, username: str, password: str) -> None:
        (self.folder / "secret.txt").write_text(password, encoding="utf-8")

    def get_password(self, service: str, username: str) -> str | None:
        (self.folder / "read.txt").touch()
        return None


@pytest.fixture(autouse=True)
def only_memory_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exact classes, so the file store (a subclass of the memory store) is not accepted."""
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (Accepted,))


class Accepted(MemoryKeyring):
    pass


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """An empty folder for the file store (`tmp_path` itself holds the test's list files)."""
    path = tmp_path / "store"
    path.mkdir()
    return path


def chain(*backends: keyring.backend.KeyringBackend) -> keyring.backends.chainer.ChainerBackend:
    class Chain(keyring.backends.chainer.ChainerBackend):
        pass

    Chain.backends = list(backends)  # type: ignore[misc, assignment]
    return Chain()


def test_the_accepted_stores_per_system() -> None:
    accepted = secrets_store.ACCEPTED_PER_SYSTEM
    assert accepted["macos"] == (keyring.backends.macOS.Keyring,)
    assert accepted["windows"] == (keyring.backends.Windows.WinVaultKeyring,)
    assert accepted["linux"] == (keyring.backends.SecretService.Keyring,)


def test_the_accepted_store_of_a_chain_is_used_and_no_other(folder: Path) -> None:
    accepted = Accepted()
    keyring.set_keyring(chain(FileKeyring(folder), accepted))
    secrets_store.save(CREDS)
    assert secrets_store.load() == CREDS
    assert secrets_store.has_session() is True
    secrets_store.delete()
    assert secrets_store.load() is None
    assert list(folder.iterdir()) == []


def refused(folder: Path) -> list[keyring.backend.KeyringBackend]:
    return [
        keyring.backends.fail.Keyring(),
        keyring.backends.null.Keyring(),
        FileKeyring(folder),
        keyring.backends.libsecret.Keyring(),
        keyring.backends.kwallet.DBusKeyring(),
        chain(FileKeyring(folder), keyring.backends.null.Keyring()),
    ]


@pytest.mark.parametrize(
    "index", range(6), ids=["fail", "null", "file", "libsecret", "kwallet", "chain"]
)
@pytest.mark.parametrize(
    "operation",
    [
        lambda: secrets_store.load(),
        lambda: secrets_store.has_session(),
        lambda: secrets_store.save(CREDS),
        lambda: secrets_store.clear_session(),
        lambda: secrets_store.delete(),
    ],
    ids=["load", "has_session", "save", "clear_session", "delete"],
)
def test_other_stores_are_refused_and_nothing_is_written(
    folder: Path, index: int, operation: Any
) -> None:
    keyring.set_keyring(refused(folder)[index])
    with pytest.raises(NoSafeStore):
        operation()
    assert list(folder.iterdir()) == []


class Broken(Accepted):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def get_password(self, service: str, username: str) -> str | None:
        raise self.error

    def set_password(self, service: str, username: str, password: str) -> None:
        raise self.error

    def delete_password(self, service: str, username: str) -> None:
        raise self.error


@pytest.mark.parametrize(
    ("raised", "on_read"),
    [
        (keyring.errors.KeyringLocked("secret detail"), StoreLocked),
        (keyring.errors.KeyringError("secret detail"), StoreUnreadable),
        (OSError("secret detail"), StoreUnreadable),  # Windows errors are not KeyringError
    ],
)
def test_a_failing_store_gives_the_error_of_the_action(
    monkeypatch: pytest.MonkeyPatch, raised: Exception, on_read: type[Exception]
) -> None:
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (Broken,))
    keyring.set_keyring(Broken(raised))
    with pytest.raises(on_read):
        secrets_store.load()
    with pytest.raises(on_read):
        secrets_store.has_session()
    with pytest.raises(KeychainSaveFailed):
        secrets_store.save(CREDS)
    with pytest.raises(KeychainSaveFailed):
        secrets_store.delete()


# --- a locked keyring on Linux ---------------------------------------------------------------


class FakeSecretStorage(ModuleType):
    """The parts of `secretstorage` the lock check uses; `locked=None`: no default collection."""

    def __init__(self, locked: bool | None) -> None:
        super().__init__("secretstorage")
        self.calls: list[str] = []
        fake = self

        class Bus:
            def close(self) -> None:
                fake.calls.append("close")

        class Collection:
            def __init__(self, bus: Bus, path: str = "default") -> None:
                fake.calls.append(f"open {path}")
                if locked is None:
                    raise KeyError("no such collection")

            def is_locked(self) -> bool:
                return bool(locked)

            def unlock(self) -> None:
                fake.calls.append("unlock")

        def create_collection(*args: object) -> None:
            fake.calls.append("create")

        self.dbus_init = Bus
        self.Collection = Collection
        self.create_collection = create_collection
        self.get_default_collection = create_collection


class Recorded(Accepted):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def get_password(self, service: str, username: str) -> str | None:
        self.reads += 1
        return super().get_password(service, username)


def secret_service(monkeypatch: pytest.MonkeyPatch, locked: bool | None) -> FakeSecretStorage:
    fake = FakeSecretStorage(locked)
    monkeypatch.setitem(sys.modules, "secretstorage", fake)
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", (Recorded,))
    monkeypatch.setattr(secrets_store, "SECRET_SERVICE_BACKENDS", (Recorded,))
    return fake


@pytest.mark.parametrize(("locked", "error"), [(True, StoreLocked), (None, NoSafeStore)])
def test_without_a_user_to_ask_nothing_is_unlocked_or_created(
    monkeypatch: pytest.MonkeyPatch, locked: bool | None, error: type[Exception]
) -> None:
    fake = secret_service(monkeypatch, locked)
    backend = Recorded()
    keyring.set_keyring(backend)
    with pytest.raises(error):
        secrets_store.load()
    assert backend.reads == 0
    assert not {"unlock", "create"} & set(fake.calls)
    assert fake.calls[-1] == "close"


def test_an_unlocked_keyring_is_read_and_the_preferred_collection_is_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = secret_service(monkeypatch, False)
    backend = Recorded()
    backend.preferred_collection = "/my/collection"  # type: ignore[attr-defined]
    keyring.set_keyring(backend)
    assert secrets_store.load() is None
    assert backend.reads == 1
    assert "open /my/collection" in fake.calls


def test_a_user_in_a_terminal_may_get_the_unlock_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = secret_service(monkeypatch, True)
    backend = Recorded()
    keyring.set_keyring(backend)
    monkeypatch.setattr(secrets_store, "_may_prompt", True)
    assert secrets_store.load() is None  # the library itself asks; the reader checks nothing
    assert fake.calls == []


@pytest.mark.parametrize(
    ("command", "owner", "may"),
    [
        ("login", True, True),
        ("logout", True, True),
        ("status", True, True),
        ("dialogs", True, True),
        ("status", False, False),  # not a terminal, or run by Claude Code
        ("serve", True, False),
    ],
)
def test_only_the_user_s_own_commands_may_open_the_prompt(
    monkeypatch: pytest.MonkeyPatch, command: str, owner: bool, may: bool
) -> None:
    monkeypatch.setattr(secrets_store, "_may_prompt", not may)
    monkeypatch.setattr(cli.Terminal, "is_owner_mode", lambda self: owner)
    monkeypatch.setitem(cli.HANDLERS, command, lambda: 0)
    assert cli.main([command]) == 0
    assert secrets_store._may_prompt is may
