import gc
import itertools
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
import warnings
from collections.abc import Iterator
from pathlib import Path

import keyring
import keyring.backend
import keyring.backends.macOS
import keyring.errors
import pytest
import tool_schema_cache

from tg_reader import access, call_log, connection_lock, platforms, secrets_store

# Spec 036: file modes, `resource` and the like exist on Unix only.
unix_only = pytest.mark.skipif(sys.platform == "win32", reason="Unix only")


def is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def tzset() -> None:
    """Apply `TZ`. Windows cannot: there a test goes on only if the wanted zone is UTC and the
    computer is on UTC (as CI runners are)."""
    if hasattr(time, "tzset"):
        time.tzset()
    elif os.environ.get("TZ", "UTC") != "UTC" or time.timezone != 0:
        pytest.skip("this test needs to set the time zone")


class MemoryKeyring(keyring.backend.KeyringBackend):
    """In-memory keyring for tests. Never touches the real Keychain."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.items:
            raise keyring.errors.PasswordDeleteError("not found")
        del self.items[(service, username)]


# The in-memory backend that is active outside any test function (collection, threads that
# outlive a test). Set in `pytest_configure`; a test checks it.
SESSION_BACKEND = MemoryKeyring()


def pytest_configure(config: pytest.Config) -> None:
    """Before any test module is imported: this process and its child processes are test
    processes (the real macOS Keychain is refused for every read and write), and the default
    backend is in memory, not the Keychain."""
    os.environ[secrets_store.TEST_MODE_ENV] = "1"
    secrets_store.forbid_real_keychain()
    keyring.set_keyring(SESSION_BACKEND)
    # The connection lock of the whole run, for what runs outside a test (spec 063). The
    # fixture `no_real_connection_lock` gives each test its own folder.
    os.environ[connection_lock.TEST_FOLDER_ENV] = tempfile.mkdtemp(prefix="tg-reader-test-lock-")
    # No test downloads anything (spec 046). Set for the whole run and never undone, so that a
    # download thread that outlives its test cannot reach the network either.
    urllib.request.OpenerDirector.open = _no_network  # type: ignore[method-assign]
    tool_schema_cache.install()


def pytest_unconfigure(config: pytest.Config) -> None:
    shutil.rmtree(os.environ.get(connection_lock.TEST_FOLDER_ENV, ""), ignore_errors=True)


def pytest_collection_finish(session: pytest.Session) -> None:
    """Keep what lives for the whole run out of the later memory cleanups. A full cleanup in the
    middle of a timing test then stops the process for a much shorter time."""
    gc.collect()
    gc.freeze()


def _no_network(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("a test asked the network")


@pytest.fixture(autouse=True)
def no_leftover_log_guard() -> Iterator[None]:
    """`safe_log.install` (spec 054) changes the whole process: undone after each test."""
    before = (logging.getLogRecordFactory(), sys.excepthook, threading.excepthook)
    hooks = (sys.unraisablehook, warnings.showwarning)
    raise_exceptions = logging.raiseExceptions
    yield
    logging.raiseExceptions = raise_exceptions
    logging.setLogRecordFactory(before[0])
    sys.excepthook, threading.excepthook = before[1], before[2]
    sys.unraisablehook, warnings.showwarning = hooks


@pytest.fixture(autouse=True)
def a_console_that_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    """Captured output is no console window on Windows; its tests replace this themselves."""
    monkeypatch.setattr(platforms, "console_draws_colour", lambda: True)


@pytest.fixture(autouse=True)
def no_store_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """The login texts are the same on every CI system; the Linux warning has its own tests."""
    monkeypatch.setattr(platforms, "warns_about_the_store", lambda: False)


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    monkeypatch.setattr(
        secrets_store, "ALLOWED_BACKENDS", (*secrets_store.ALLOWED_BACKENDS, MemoryKeyring)
    )
    # Guards: no test may run against the real macOS Keychain, and the test mode is on.
    assert not isinstance(keyring.get_keyring(), secrets_store.REAL_BACKENDS)
    assert secrets_store.in_test_process()
    try:
        yield backend
    finally:
        keyring.set_keyring(previous)


@pytest.fixture(autouse=True)
def no_real_exclusion_list(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No test reads a real excluded-chats.txt or the lists named by the environment: the
    default path is an empty file in the test's temporary folder, next to an empty
    `opened-chats.txt` (a missing file fails closed; an empty exclusion list
    excludes nothing, an empty opened list is mode A). A test that writes its own list to that
    same path replaces it."""
    monkeypatch.delenv("TG_READER_LISTS_FOLDER", raising=False)
    if request.module.__name__ == "test_access":  # it tests `default_path` itself
        return
    empty_list = tmp_path / "excluded-chats.txt"
    empty_list.touch()
    (tmp_path / "opened-chats.txt").touch()  # required too, empty = mode A
    monkeypatch.setattr(access, "default_path", lambda: empty_list)
    # opened_path/record_path derive from the exclusion path, so patching default_path puts them
    # in the same temporary folder too. The guard below fails loudly if that ever stops being true.
    for derived in (access.opened_path, access.record_path):
        path = derived(access.default_path())
        assert path is not None and path.parent == tmp_path


# Numbers for the folders below. `mktemp` with `numbered=True` reads the whole base folder to
# find the next number, which grows slow after some thousand tests.
_folder_numbers = itertools.count()


def _own_folder(factory: pytest.TempPathFactory, name: str) -> Path:
    return factory.mktemp(f"{name}-{next(_folder_numbers)}", numbered=False)


@pytest.fixture(autouse=True)
def no_real_speech_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """No test reads or writes the owner's speech model (spec 044): an empty temp folder."""
    folder = _own_folder(tmp_path_factory, "speech_model")
    monkeypatch.setattr(platforms, "model_folder", lambda: folder)


@pytest.fixture(autouse=True)
def no_real_call_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """No test writes to the real ~/Library/Logs/tg-reader: the default folder is a temp one.

    It sits next to the test's own `tmp_path`, not inside it, so tests that list `tmp_path` to
    prove no file was written (spec 003) are not disturbed by the call log.
    """
    folder = _own_folder(tmp_path_factory, "call-log") / "tg-reader"
    monkeypatch.setattr(call_log, "default_folder", lambda: folder)
    # The guard fails loudly if the patch ever stops reaching the module attribute.
    assert call_log.default_folder().parent.parent == tmp_path_factory.getbasetemp()


@pytest.fixture(autouse=True)
def no_real_connection_lock(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """No test and no child process of a test touches the real connection lock (spec 063).
    The gap between two calls of one process would add 0.1 s to thousands of tests, so only the
    tests of the lock itself have it."""
    if request.module.__name__ != "test_connection_lock":
        monkeypatch.setattr(connection_lock, "GAP_SECONDS", 0.0)
    folder = _own_folder(tmp_path_factory, "connection-lock")
    monkeypatch.setenv(connection_lock.TEST_FOLDER_ENV, str(folder))
    # The guard fails loudly if the variable ever stops reaching the path.
    assert connection_lock.default_path().parent == folder
