"""The one item of the system's secret store that holds the sign-in (tech spec 2.3, spec 036).

Service `Telegram Reader`, account `default`, value = JSON with the API ID, the
API hash and the Telethon session string (null = "keys only"). Nothing here prints or logs a value.

Two guards keep tests away from a real Keychain item:

- A test process never reaches the macOS Keychain, for a read or a write. A process is a test
  process when pytest is loaded, when `TG_READER_TEST_MODE=1` is set (the test `conftest.py`
  sets it, so child processes inherit it), or when a test helper called
  `forbid_real_keychain()` (every helper in `tests/` that stores a sign-in does so on import,
  so a script that imports one outside pytest is covered too).
- The macOS Keychain refuses values that cannot be a real sign-in: an API hash that is not 32
  hexadecimal characters or is one repeated character, or a session string without the shape
  of a Telethon string session. The test values (API ID 1, a hash of 32 "h", session "s")
  are refused this way.

The same two guards cover the real stores of every system (`REAL_BACKENDS`). There is no other
way to keep the sign-in: no file and no environment variable (spec 036 B5).
"""

import base64
import binascii
import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace

import keyring
import keyring.backend
import keyring.backends.chainer
import keyring.backends.kwallet
import keyring.backends.libsecret
import keyring.backends.macOS
import keyring.backends.SecretService
import keyring.backends.Windows
import keyring.errors

from tg_reader import platforms
from tg_reader.errors import (
    KeychainSaveFailed,
    NoSafeStore,
    SignInCopyLeft,
    SignInLost,
    SignInUnchecked,
    StoreLocked,
    StoreUnreadable,
    TgError,
)

SERVICE = "Telegram Reader"
ACCOUNT = "default"

# Only these backends may hold the sign-in. On Linux that is the Secret Service alone: `libsecret`
# could leave a second item that a delete does not remove (spec 036, tech spec 2.2).
ACCEPTED_PER_SYSTEM: dict[platforms.System, tuple[type[keyring.backend.KeyringBackend], ...]] = {
    "macos": (keyring.backends.macOS.Keyring,),
    "windows": (keyring.backends.Windows.WinVaultKeyring,),
    "linux": (keyring.backends.SecretService.Keyring,),
}
# The accepted backends of the running system. Tests add their in-memory backend here.
ALLOWED_BACKENDS = ACCEPTED_PER_SYSTEM[platforms.system()]
# Every real store of any system: refused in a test process, and given real values only.
REAL_BACKENDS: tuple[type[keyring.backend.KeyringBackend], ...] = (
    keyring.backends.macOS.Keyring,
    keyring.backends.Windows.WinVaultKeyring,
    keyring.backends.SecretService.Keyring,
    keyring.backends.libsecret.Keyring,
    keyring.backends.kwallet.DBusKeyring,
)
# The backends whose lock is checked before a call, so that no unlock prompt opens unasked.
SECRET_SERVICE_BACKENDS: tuple[type[keyring.backend.KeyringBackend], ...] = (
    keyring.backends.SecretService.Keyring,
)


# Spec 036: the Credential Manager needs "this computer only" and no leftover copy.
WINDOWS_BACKENDS: tuple[type[keyring.backend.KeyringBackend], ...] = (
    keyring.backends.Windows.WinVaultKeyring,
)
# Stores whose changes run one process at a time. macOS is left as it was.
LOCKED_BACKENDS: tuple[type[keyring.backend.KeyringBackend], ...] = (
    *WINDOWS_BACKENDS,
    *SECRET_SERVICE_BACKENDS,
)
DELETE_LIMIT = 5  # items of the reader in one Secret Service collection
LOCK_NAME = "sign-in.lock"
LOCK_WAIT_SECONDS = 5.0
# `WinVaultKeyring` copies an entry it is about to overwrite to this name.
_COPY = f"{ACCOUNT}@{SERVICE}"

TEST_MODE_ENV = "TG_READER_TEST_MODE"

_API_HASH = re.compile(r"[0-9a-fA-F]{32}")

_forbidden = False  # set once by `forbid_real_keychain`; nothing sets it back
_may_prompt = False  # true only in a command the user runs in a terminal


class UnsafeKeyringBackend(NoSafeStore):
    """The active keyring backend may not be used: it is not an allowed backend, or it is a
    real secret store inside a test process."""


class NotARealSignIn(TgError):
    """The values cannot be a real sign-in, so a real secret store refuses to hold them."""


# Everything a read, a save or a delete can raise about the store itself.
STORE_ERRORS = (NoSafeStore, StoreLocked, StoreUnreadable, KeychainSaveFailed)


def allow_unlock_prompt(allowed: bool) -> None:
    """Say whether a user is there to answer the unlock prompt of a locked keyring."""
    global _may_prompt
    _may_prompt = allowed


def forbid_real_keychain() -> None:
    """Mark this process as a test process: from now on every read and write of the real
    macOS Keychain raises `UnsafeKeyringBackend`. There is no way to undo it."""
    global _forbidden
    _forbidden = True


def in_test_process() -> bool:
    """True in pytest, with `TG_READER_TEST_MODE=1`, or after `forbid_real_keychain()`."""
    return (
        _forbidden
        or os.environ.get(TEST_MODE_ENV) == "1"
        or "pytest" in sys.modules
        or "PYTEST_CURRENT_TEST" in os.environ
    )


# Telethon's string session: version "1", then URL-safe base64 of the data centre number, an
# IPv4 or IPv6 address, the port and the 256-byte auth key (263 or 275 bytes). The reader checks
# a session with Telethon itself (`reader.connect_client`); a test keeps the two checks in step.
_SESSION_VERSION = "1"
_SESSION_SIZES = frozenset({1 + 4 + 2 + 256, 1 + 16 + 2 + 256})


def session_shaped(session: str) -> bool:
    """True if the text has the shape of a Telethon string session ("" is not one)."""
    if not session.startswith(_SESSION_VERSION):
        return False
    try:
        data = base64.urlsafe_b64decode(session[1:].encode("ascii"))
    except (ValueError, binascii.Error):
        return False
    return len(data) in _SESSION_SIZES


def looks_real(creds: "Credentials") -> bool:
    """True if the values can be a real sign-in. Real API hashes are 32 hexadecimal
    characters; a stored session must have the shape of a Telethon string session."""
    return (
        creds.api_id > 0
        and _API_HASH.fullmatch(creds.api_hash) is not None
        and len(set(creds.api_hash.lower())) > 1
        and (creds.session is None or session_shaped(creds.session))
    )


@dataclass(frozen=True)
class Credentials:
    api_id: int
    api_hash: str
    session: str | None = None

    def __repr__(self) -> str:
        return "Credentials(<hidden>)"

    __str__ = __repr__

    def with_session(self, session: str) -> "Credentials":
        return replace(self, session=session)

    def without_session(self) -> "Credentials":
        return replace(self, session=None)


def _is_real(backend: keyring.backend.KeyringBackend) -> bool:
    return isinstance(backend, REAL_BACKENDS)


def _require_unlocked(backend: keyring.backend.KeyringBackend) -> None:
    """Ask the Secret Service whether the collection the backend would use is locked, without
    unlocking or creating one: the library would open a prompt that nobody sees from `serve`."""
    try:
        import secretstorage  # Linux only

        with contextlib.closing(secretstorage.dbus_init()) as bus:
            path = getattr(backend, "preferred_collection", None)
            where = () if path is None else (path,)
            locked = secretstorage.Collection(bus, *where).is_locked()
    except Exception:  # no service, or no default collection
        raise NoSafeStore("NoSafeStore") from None
    if locked:
        raise StoreLocked("StoreLocked")


def _check_backend() -> keyring.backend.KeyringBackend:
    """The backend to call, if one may be used now; else `NoSafeStore` or `StoreLocked`.

    From a chain the first accepted backend is taken: the chain itself would also call the
    others.
    """
    try:
        backend = keyring.get_keyring()
        if isinstance(backend, keyring.backends.chainer.ChainerBackend):
            backend = next(
                (b for b in backend.backends if isinstance(b, ALLOWED_BACKENDS)), backend
            )
    except Exception:  # a broken keyring configuration
        raise NoSafeStore("NoSafeStore") from None
    if not isinstance(backend, ALLOWED_BACKENDS):
        raise UnsafeKeyringBackend(type(backend).__name__)
    if _is_real(backend) and in_test_process():
        raise UnsafeKeyringBackend("RealKeychainInTestProcess")
    if isinstance(backend, SECRET_SERVICE_BACKENDS) and not _may_prompt:
        _require_unlocked(backend)
    if isinstance(backend, WINDOWS_BACKENDS):
        backend.persist = "local machine"  # type: ignore[attr-defined]  # not roaming
    return backend


class _NoLockFile(Exception):
    """For a read only: the lock cannot be used at all, so no change is running under it."""


def _try_lock(fd: int, unusable: type[Exception]) -> bool:
    try:
        return platforms.try_lock(fd)
    except OSError:  # a drive without locks: not only "busy" can come back
        raise unusable(unusable.__name__) from None


@contextlib.contextmanager
def _locked(
    backend: keyring.backend.KeyringBackend,
    failure: type[TgError] = KeychainSaveFailed,
    unusable: type[Exception] | None = None,
) -> Iterator[None]:
    """Keep other processes of the reader away while the store is changed. A lock that stays
    busy raises `failure` (for a change: a failed save). One that cannot be opened or taken
    raises `unusable`, or `failure` when none is given."""
    unusable = unusable or failure
    if not isinstance(backend, LOCKED_BACKENDS):
        yield
        return
    try:
        folder = platforms.log_folder()
        folder.mkdir(parents=True, exist_ok=True)
        fd = platforms.open_file(folder / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise unusable(unusable.__name__) from None
    try:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while not _try_lock(fd, unusable):
            if time.monotonic() >= deadline:
                raise failure(failure.__name__)
            time.sleep(0.05)
        try:
            yield
        finally:
            platforms.unlock(fd)
    finally:
        os.close(fd)


def _read(backend: keyring.backend.KeyringBackend | None = None) -> str | None:
    backend = backend or _check_backend()
    try:
        return backend.get_password(SERVICE, ACCOUNT)
    except keyring.errors.KeyringLocked:
        raise StoreLocked("StoreLocked") from None
    except keyring.errors.InitError:  # Linux: no default keyring, and none was created
        if isinstance(backend, SECRET_SERVICE_BACKENDS):
            raise NoSafeStore("NoSafeStore") from None
        raise StoreUnreadable("StoreUnreadable") from None
    except Exception:  # Windows errors are not `KeyringError`; no backend text is shown
        raise StoreUnreadable("StoreUnreadable") from None


def _parse(raw: str) -> Credentials | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    api_id = data.get("api_id")
    api_hash = data.get("api_hash")
    session = data.get("session")
    if (
        not isinstance(api_id, int)
        or isinstance(api_id, bool)
        or not isinstance(api_hash, str)
        or not (session is None or isinstance(session, str))
    ):
        return None
    return Credentials(api_id=api_id, api_hash=api_hash, session=session or None)


def _read_settled(backend: keyring.backend.KeyringBackend) -> str | None:
    """The stored text. A change on Windows deletes before it writes, so a missing or damaged
    item is read again under the lock, when no other process is in the middle of a change."""
    raw = _read(backend)
    if isinstance(backend, LOCKED_BACKENDS) and (raw is None or _parse(raw) is None):
        # Without a usable lock the first read stands.
        with contextlib.suppress(_NoLockFile), _locked(backend, StoreUnreadable, _NoLockFile):
            raw = _read(backend)
    return raw


def load() -> Credentials | None:
    """Return the stored sign-in, or None. A damaged item is deleted and counts as nothing."""
    backend = _check_backend()
    raw = _read_settled(backend)
    if raw is None:
        return None
    creds = _parse(raw)
    if creds is not None:
        return creds
    if not isinstance(backend, LOCKED_BACKENDS):  # macOS: no second Keychain question
        _remove(backend)
        return None
    with _locked(backend):
        raw = _read(backend)  # it may have been replaced a moment ago
        creds = None if raw is None else _parse(raw)
        if raw is not None and creds is None:
            _remove(backend)
    return creds


def has_session() -> bool | None:
    """Read-only check of the stored sign-in: True if a session is stored, False if nothing or
    keys-only is stored, None if the stored item is damaged. Never deletes or changes anything."""
    raw = _read_settled(_check_backend())
    if raw is None:
        return False
    creds = _parse(raw)
    if creds is None:
        return None
    return creds.session is not None


def _delete_item(backend: keyring.backend.KeyringBackend, service: str) -> bool:
    """Delete one item. False if nothing was stored; `KeychainSaveFailed` if the store refuses."""
    try:
        backend.delete_password(service, ACCOUNT)
    except keyring.errors.PasswordDeleteError:
        return False
    except Exception:
        failed = True  # the backend's own error text never leaves this function
    else:
        failed = False
    if failed:
        raise KeychainSaveFailed("KeychainSaveFailed") from None
    return True


def _remove_copy(
    backend: keyring.backend.KeyringBackend, unread: type[TgError] = KeychainSaveFailed
) -> bool:
    """Windows: remove the copy of an older value and see that it is gone; True if there was
    one. It goes before the main item is touched: the library's delete of the main item would
    remove that first and then fail on the copy, which keeps the old session readable."""
    removed = False  # `unread`: raised when the read back fails; before a change, a failed save
    with contextlib.suppress(KeychainSaveFailed):  # the read back below decides
        removed = _delete_item(backend, _COPY)
    if _read_back(backend, _COPY, unread) is not None:
        raise SignInCopyLeft("SignInCopyLeft")
    return removed


def _read_back(
    backend: keyring.backend.KeyringBackend,
    service: str,
    unread: type[TgError] = SignInUnchecked,
) -> str | None:
    try:
        return backend.get_password(service, ACCOUNT)
    except Exception:
        failed = True  # the backend's own error text never leaves this function
    if failed:
        raise unread(unread.__name__) from None
    return None


def _check_change(backend: keyring.backend.KeyringBackend, value: str | None) -> None:
    """Windows: after a change there is no copy, and the item holds `value` (None: nothing)."""
    _remove_copy(backend, SignInUnchecked)
    if _read_back(backend, SERVICE) != value:
        raise SignInUnchecked("SignInUnchecked")


def _value(creds: Credentials) -> str:
    return json.dumps(
        {"api_id": creds.api_id, "api_hash": creds.api_hash, "session": creds.session}
    )


def _delete_all(backend: keyring.backend.KeyringBackend) -> None:
    """Linux: delete every item that matches; the library removes the first one only.

    Raises KeychainSaveFailed if an item can remain."""
    for _ in range(DELETE_LIMIT):
        try:
            if not _delete_item(backend, SERVICE):
                return
        except KeychainSaveFailed:
            # A delete can land while its reply is lost.
            if _read_back(backend, SERVICE, KeychainSaveFailed) is None:
                return
            raise
    if _read_back(backend, SERVICE) is not None:  # more items than the limit
        raise KeychainSaveFailed("KeychainSaveFailed")


def _after_interrupt(
    backend: keyring.backend.KeyringBackend, creds: Credentials, had_item: bool
) -> None:
    """Windows and Linux, Control-C during a change: leave no session and no copy, and keep the
    app keys if something was stored before. Nothing here may hide the interrupt."""
    windows = isinstance(backend, WINDOWS_BACKENDS)
    with contextlib.suppress(Exception):
        if windows:
            _delete_item(backend, SERVICE)
        else:
            _delete_all(backend)
    if had_item:  # without this the keys would be gone without a word
        with contextlib.suppress(Exception):
            backend.set_password(SERVICE, ACCOUNT, _value(creds.without_session()))
    if windows:
        with contextlib.suppress(Exception):
            _remove_copy(backend)


def _write(backend: keyring.backend.KeyringBackend, creds: Credentials) -> None:
    """One change of the item; the caller holds the lock."""
    if _is_real(backend) and not looks_real(creds):
        raise NotARealSignIn("NotARealSignIn")
    value = _value(creds)
    windows = isinstance(backend, WINDOWS_BACKENDS)
    locked = isinstance(backend, LOCKED_BACKENDS)  # Windows and Linux; macOS is left as it was
    had_item = removed = False
    if windows:
        had_item = _remove_copy(backend)
    if locked:
        had_item = _read_back(backend, SERVICE, KeychainSaveFailed) is not None or had_item
    try:
        if windows:  # delete first: an overwrite would leave the old value, with its session
            _delete_item(backend, SERVICE)
            removed = had_item
        elif isinstance(backend, SECRET_SERVICE_BACKENDS) and creds.session is None:
            _delete_all(backend)  # sign-out: no second item may keep a session
            removed = had_item
        try:
            backend.set_password(SERVICE, ACCOUNT, value)
        except Exception:  # the backend's own error text never leaves this function
            # The write can land while its reply is lost.
            failed = not (locked and _read_back(backend, SERVICE) == value)
        else:
            failed = False
        if windows and not failed:
            _check_change(backend, value)
    except KeyboardInterrupt:
        if locked:
            _after_interrupt(backend, creds, had_item)
        raise
    if failed:
        if removed:  # the app keys went with the delete
            raise SignInLost("SignInLost") from None
        raise KeychainSaveFailed("KeychainSaveFailed") from None


def _remove(backend: keyring.backend.KeyringBackend) -> None:
    """Delete the item; the caller holds the lock."""
    if isinstance(backend, WINDOWS_BACKENDS):
        _remove_copy(backend)
        _delete_item(backend, SERVICE)
        _check_change(backend, None)
    elif isinstance(backend, SECRET_SERVICE_BACKENDS):
        _delete_all(backend)
        if _read_back(backend, SERVICE) is not None:
            raise SignInUnchecked("SignInUnchecked")
    else:
        _delete_item(backend, SERVICE)


def save(creds: Credentials) -> None:
    """Write the item. Raises KeychainSaveFailed if the store refuses, and `NotARealSignIn`
    (before any write) if a real store is asked to hold values that cannot be a real sign-in.

    On Windows, `SignInLost` when the old item is gone and the new one was not written, and
    `SignInCopyLeft` when an old copy stays; both are kinds of KeychainSaveFailed."""
    backend = _check_backend()
    with _locked(backend):
        _write(backend, creds)


def clear_session(failed: str | None = None) -> Credentials | None:
    """Set the session to null with one write; return the kept keys, or None if nothing is stored.

    `failed` is the session Telegram refused or that cannot be read. A different session in the
    store was saved after that one was loaded (a new sign-in): it stays, nothing is written, and
    the stored sign-in is returned with it. Without `failed` the stored session is cleared.

    Raises KeychainSaveFailed if the store refuses the write.
    """
    backend = _check_backend()
    with _locked(backend):  # the read too: another process must not write in between
        raw = _read(backend)
        if raw is None:
            return None
        creds = _parse(raw)
        if creds is None:
            _remove(backend)
            return None
        if failed is not None and creds.session not in (None, failed):
            return creds
        kept = creds.without_session()
        _write(backend, kept)
        return kept


def delete(rejected: Credentials | None = None) -> Credentials | None:
    """Remove the item. No error if nothing is stored.

    `rejected` holds app keys Telegram rejected. An item with another API ID or API hash was
    saved after those were loaded (a new sign-in): it stays and is returned. Without `rejected`
    the item is removed whatever it holds. Returns None unless an item was kept.
    """
    backend = _check_backend()
    with _locked(backend):  # the read too: another process must not write in between
        if rejected is not None:
            raw = _read(backend)
            creds = None if raw is None else _parse(raw)
            if creds is not None and (creds.api_id, creds.api_hash) != (
                rejected.api_id,
                rejected.api_hash,
            ):
                return creds
        _remove(backend)
    return None
