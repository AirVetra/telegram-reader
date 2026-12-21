"""The one Keychain item that holds the sign-in (tech spec 2.3).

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
"""

import base64
import binascii
import contextlib
import json
import os
import re
import sys
from dataclasses import dataclass, replace

import keyring
import keyring.backend
import keyring.backends.macOS
import keyring.errors

from tg_reader.errors import KeychainSaveFailed, TgError

SERVICE = "Telegram Reader"
ACCOUNT = "default"

# Only these backends may hold the sign-in. Tests add their in-memory backend here.
ALLOWED_BACKENDS: tuple[type[keyring.backend.KeyringBackend], ...] = (
    keyring.backends.macOS.Keyring,
)


TEST_MODE_ENV = "TG_READER_TEST_MODE"

_API_HASH = re.compile(r"[0-9a-fA-F]{32}")

_forbidden = False  # set once by `forbid_real_keychain`; nothing sets it back


class UnsafeKeyringBackend(TgError):
    """The active keyring backend may not be used: it is not an allowed backend, or it is the
    real macOS Keychain inside a test process."""


class NotARealSignIn(TgError):
    """The values cannot be a real sign-in, so the real macOS Keychain refuses to store them."""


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
    return isinstance(backend, keyring.backends.macOS.Keyring)


def _check_backend() -> keyring.backend.KeyringBackend:
    """The active backend, if it may be used now; else `UnsafeKeyringBackend`."""
    backend = keyring.get_keyring()
    if not isinstance(backend, ALLOWED_BACKENDS):
        raise UnsafeKeyringBackend(type(backend).__name__)
    if _is_real(backend) and in_test_process():
        raise UnsafeKeyringBackend("RealKeychainInTestProcess")
    return backend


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


def load() -> Credentials | None:
    """Return the stored sign-in, or None. A damaged item is deleted and counts as nothing."""
    _check_backend()
    raw = keyring.get_password(SERVICE, ACCOUNT)
    if raw is None:
        return None
    creds = _parse(raw)
    if creds is None:
        delete()
    return creds


def has_session() -> bool | None:
    """Read-only check of the stored sign-in: True if a session is stored, False if nothing or
    keys-only is stored, None if the stored item is damaged. Never deletes or changes anything."""
    _check_backend()
    raw = keyring.get_password(SERVICE, ACCOUNT)
    if raw is None:
        return False
    creds = _parse(raw)
    if creds is None:
        return None
    return creds.session is not None


def save(creds: Credentials) -> None:
    """Write the item. Raises KeychainSaveFailed if the Keychain refuses, and `NotARealSignIn`
    (before any write) if the real macOS Keychain is asked to store values that cannot be a real
    sign-in."""
    backend = _check_backend()
    if _is_real(backend) and not looks_real(creds):
        raise NotARealSignIn("NotARealSignIn")
    value = json.dumps(
        {"api_id": creds.api_id, "api_hash": creds.api_hash, "session": creds.session}
    )
    try:
        keyring.set_password(SERVICE, ACCOUNT, value)
    except keyring.errors.KeyringError as exc:
        raise KeychainSaveFailed("KeychainSaveFailed") from exc


def clear_session() -> Credentials | None:
    """Set the session to null with one write; return the kept keys, or None if nothing is stored.

    Raises KeychainSaveFailed if the Keychain refuses the write.
    """
    creds = load()
    if creds is None:
        return None
    kept = creds.without_session()
    save(kept)
    return kept


def delete() -> None:
    """Remove the item. No error if nothing is stored."""
    _check_backend()
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, ACCOUNT)
