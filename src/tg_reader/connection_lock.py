"""One Telegram connection at a time for one stored sign-in, across processes (spec 063).

Every app and session starts its own `tg-reader serve`, and they all use the one stored sign-in.
Telegram can end a sign-in whose session sends parallel requests from two connections
(406 AUTH_KEY_DUPLICATED). So a lock of the operating system on one file per user is held from
just before `connect` to after `disconnect`. The system releases it when a process ends, also
when it is killed. The file has no content; only `tg-reader uninstall` deletes it.
"""

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

from tg_reader import platforms, secrets_store
from tg_reader.errors import AnotherCallRunning

LOCK_NAME = "connection.lock"
# Held by every `serve` while it runs, also while it is idle, so that `uninstall` sees it
# (spec 068). Next to the connection lock.
PRESENCE_NAME = "presence.lock"
WAIT_SECONDS = 45.0  # how long a call waits for another one
STEP_SECONDS = 0.05  # between two tries
GAP_SECONDS = 2 * STEP_SECONDS  # after a release, before this process tries again
# Read in a test process only (`secrets_store.in_test_process`): the folder of the lock file,
# so that a test and its child processes never touch the real one.
TEST_FOLDER_ENV = "TG_READER_TEST_LOCK_FOLDER"

_log = logging.getLogger(__name__)
# When this process last released the lock (`time.monotonic`), `None` before it held one.
_released_at: float | None = None


def default_path() -> Path:
    """The lock file: it depends on the user and the system only (`platforms.lock_folder`).
    A test process never gets the real one: without its own folder this raises."""
    if secrets_store.in_test_process():
        folder = os.environ.get(TEST_FOLDER_ENV)
        if not folder:  # not an error that `_open` turns into a warning
            raise AssertionError(f"a test process must set {TEST_FOLDER_ENV}")
        return Path(folder) / LOCK_NAME
    return platforms.lock_folder() / LOCK_NAME


def _warn(exc: Exception) -> None:
    # The class only: the text of an `OSError` holds a path.
    _log.warning(
        "Telegram Reader cannot use its connection lock (%s), so it does not wait for other "
        "Telegram Reader calls.",
        type(exc).__name__,
    )


def _warn_presence(exc: Exception) -> None:
    _log.warning(
        "Telegram Reader cannot use its presence lock (%s), so tg-reader uninstall cannot tell "
        "that a server is running.",
        type(exc).__name__,
    )


def _open() -> int | None:
    """The open lock file, or `None` (warned) if it cannot be made or opened."""
    try:
        path = default_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A folder that keeps a wider mode still locks, and the file holds nothing.
        with contextlib.suppress(OSError):
            path.parent.chmod(0o700)
        return platforms.open_file(path, os.O_RDWR | os.O_CREAT, 0o600)
    except (OSError, RuntimeError) as exc:  # RuntimeError: no home folder
        _warn(exc)
        return None


@contextlib.asynccontextmanager
async def held(*, required: bool = True) -> AsyncIterator[bool]:
    """Hold the lock for the body. Yields True if it had to wait for another holder, so the
    caller reads the stored sign-in and the lists again.

    Waits at most `WAIT_SECONDS`, then raises `AnotherCallRunning`; with `required=False` it
    goes on without the lock instead. If the system cannot lock at all, the body runs without
    the lock and one warning is written. Nothing is sent to Telegram while waiting.
    """
    global _released_at
    fd = _open()
    if fd is None:
        yield False
        return
    try:
        deadline = time.monotonic() + WAIT_SECONDS
        locked = waited = False
        # A process with queued calls would take the lock again at once, and others look only
        # every `STEP_SECONDS`: give them a gap first. This is not waiting for another holder.
        if _released_at is not None:
            pause = _released_at + GAP_SECONDS - time.monotonic()
            if pause > 0:
                await asyncio.sleep(pause)
        while True:
            try:
                locked = platforms.try_lock(fd)
            except OSError as exc:  # not "busy": this file cannot be locked
                _warn(exc)
                break
            if locked:
                break
            if time.monotonic() >= deadline:
                if required:
                    raise AnotherCallRunning("AnotherCallRunning")
                break
            waited = True
            await asyncio.sleep(STEP_SECONDS)
        try:
            yield waited
        finally:
            if locked:
                # Closing the file releases the lock too, so a failure here changes nothing.
                with contextlib.suppress(OSError):
                    platforms.unlock(fd)
                _released_at = time.monotonic()
    finally:
        os.close(fd)


def presence_path() -> Path:
    return default_path().with_name(PRESENCE_NAME)


@contextlib.contextmanager
def present() -> Iterator[None]:
    """Show that a reader runs, for the body. Never stops it: without the lock it goes on."""
    fd = None
    try:
        path = presence_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = platforms.open_file(path, os.O_RDWR | os.O_CREAT, 0o600)
        platforms.try_lock_shared(fd)
    except (OSError, RuntimeError) as exc:
        _warn_presence(exc)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)


def _taken(path: Path, take: Callable[[int], bool], give: Callable[[int], None]) -> bool:
    """True if another holds the lock of this file. Never makes the file."""
    try:
        fd = platforms.open_file(path, os.O_RDWR)
    except OSError:  # no file: nobody holds it
        return False
    try:
        if not take(fd):
            return True
        give(fd)
        return False
    except OSError:  # this file cannot be locked
        return False
    finally:
        os.close(fd)


def reader_running() -> bool:
    """A `serve` runs, or a process of the reader talks to Telegram now. Changes nothing."""
    return _taken(presence_path(), platforms.try_lock_alone, platforms.unlock_alone) or _taken(
        default_path(), platforms.try_lock, platforms.unlock
    )


@contextlib.contextmanager
def alone() -> Iterator[bool]:
    """Hold the presence lock whole for the body; False if a `serve` runs."""
    try:
        path = presence_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = platforms.open_file(path, os.O_RDWR | os.O_CREAT, 0o600)
    except (OSError, RuntimeError) as exc:
        _warn_presence(exc)
        yield True
        return
    try:
        try:
            locked = platforms.try_lock_alone(fd)
        except OSError as exc:
            _warn_presence(exc)
            yield True
            return
        try:
            yield locked
        finally:
            if locked:
                with contextlib.suppress(OSError):
                    platforms.unlock_alone(fd)
    finally:
        os.close(fd)
