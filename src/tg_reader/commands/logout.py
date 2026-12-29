"""`tg-reader logout` and `logout --all` (tech spec 2.5).

Order: the session is ended on Telegram first, and the Keychain is changed only after
that, so an offline or failed sign-out never leaves a live session without its stored
copy. Plain logout keeps the app keys (it only empties the session); `--all` deletes
the whole item.
"""

import asyncio
import contextlib
import enum
from collections.abc import Callable

from tg_reader import connection_lock, errors, platforms, secrets_store
from tg_reader.errors import (
    AnotherCallRunning,
    KeychainSaveFailed,
    Offline,
    SessionEnded,
    SignInCopyLeft,
    SignInLost,
    SignInNotRecognised,
    SignInRefused,
    SignInUnchecked,
    StoredSessionDamaged,
    TgError,
    message_for,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.reader import TelegramPort, connect_client
from tg_reader.waits import FloodWaiter, Sleep

EXIT_OK = 0
EXIT_FAILED = 1

type ClientFactory = Callable[[Credentials], TelegramPort]

LOG_OUT_NOT_CONFIRMED = "LogOutNotConfirmed"


class Result(enum.Enum):
    SIGNED_OUT = enum.auto()
    SIGNED_OUT_ALL = enum.auto()
    SIGN_IN_INVALID = enum.auto()  # the session was already ended in Telegram
    SESSION_DAMAGED = enum.auto()  # the stored session cannot be read: removed locally only
    SESSION_DAMAGED_ALL = enum.auto()
    NOT_RECOGNISED = enum.auto()  # Telegram does not know the key: removed locally only
    NOT_RECOGNISED_ALL = enum.auto()
    KEYCHAIN_FAILED_NOT_RECOGNISED = enum.auto()  # the old sign-in is still stored
    LOG_OUT_NOT_CONFIRMED = enum.auto()
    OFFLINE = enum.auto()
    NOT_SIGNED_IN = enum.auto()
    NOT_SIGNED_IN_KEYS_KEPT = enum.auto()
    KEYS_REMOVED = enum.auto()
    KEYCHAIN_FAILED_AFTER_SIGN_OUT = enum.auto()
    SIGN_IN_LOST_AFTER_SIGN_OUT = enum.auto()
    SIGN_IN_LOST_DAMAGED = enum.auto()
    KEYCHAIN_FAILED_DAMAGED = enum.auto()  # the damaged item could not be removed
    NEWER_KEPT = enum.auto()  # the old session ended; a newer sign-in stays stored
    DAMAGED_NEWER_KEPT = enum.auto()
    SIGN_IN_CHANGED = enum.auto()  # `--all`: it changed during the wait, nothing is removed


_TEXTS: dict[Result, str] = {
    Result.SIGNED_OUT: errors.SIGNED_OUT,
    Result.SIGNED_OUT_ALL: errors.SIGNED_OUT_ALL,
    Result.SIGN_IN_INVALID: errors.SIGN_IN_INVALID,
    Result.SESSION_DAMAGED: errors.SIGN_OUT_SESSION_DAMAGED,
    Result.SESSION_DAMAGED_ALL: errors.SIGN_OUT_SESSION_DAMAGED_ALL,
    Result.NOT_RECOGNISED: errors.SIGN_OUT_NOT_RECOGNISED,
    Result.NOT_RECOGNISED_ALL: errors.SIGN_OUT_NOT_RECOGNISED_ALL,
    Result.KEYCHAIN_FAILED_NOT_RECOGNISED: errors.KEYCHAIN_FAILED_NOT_RECOGNISED,
    Result.LOG_OUT_NOT_CONFIRMED: message_for(TgError(LOG_OUT_NOT_CONFIRMED)),
    Result.OFFLINE: errors.OFFLINE_SIGN_OUT,
    Result.NOT_SIGNED_IN: errors.NOT_SIGNED_IN_SIGN_OUT,
    Result.NOT_SIGNED_IN_KEYS_KEPT: errors.NOT_SIGNED_IN_SIGN_OUT_KEYS_KEPT,
    Result.KEYS_REMOVED: errors.KEYS_REMOVED,
    Result.KEYCHAIN_FAILED_AFTER_SIGN_OUT: errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT,
    Result.SIGN_IN_LOST_AFTER_SIGN_OUT: errors.SIGN_IN_LOST_AFTER_SIGN_OUT,
    Result.SIGN_IN_LOST_DAMAGED: f"{errors.SIGN_IN_LOST} {errors.END_IN_DEVICES}",
    Result.KEYCHAIN_FAILED_DAMAGED: errors.KEYCHAIN_FAILED_DAMAGED,
    Result.NEWER_KEPT: errors.SIGNED_OUT_NEWER_KEPT,
    Result.DAMAGED_NEWER_KEPT: errors.SIGN_OUT_DAMAGED_NEWER_KEPT,
    Result.SIGN_IN_CHANGED: errors.SIGN_OUT_CHANGED,
}
_EXIT_OK_RESULTS = frozenset(
    {
        Result.SIGNED_OUT,
        Result.SIGNED_OUT_ALL,
        Result.NOT_SIGNED_IN,
        Result.NOT_SIGNED_IN_KEYS_KEPT,
        Result.KEYS_REMOVED,
    }
)
# Results after which the session no longer exists, so the Keychain is changed.
_SESSION_GONE = {Result.SIGNED_OUT, Result.SIGN_IN_INVALID}


async def _end_session(creds: Credentials, factory: ClientFactory, waiter: FloodWaiter) -> Result:
    """Talk to Telegram only. Returns SIGNED_OUT, SIGN_IN_INVALID or LOG_OUT_NOT_CONFIRMED."""
    client = factory(creds)
    try:
        await waiter.call(client.connect)
        if await waiter.call(client.get_me) is None:
            return Result.SIGN_IN_INVALID
        if await waiter.call(client.log_out):
            return Result.SIGNED_OUT
        return Result.LOG_OUT_NOT_CONFIRMED
    except SessionEnded:
        return Result.SIGN_IN_INVALID
    finally:
        with contextlib.suppress(TgError):  # must not hide the real outcome
            await client.disconnect()


def _update_keychain(remove_keys: bool, ended: str | None) -> bool:
    """`ended`: the session that was signed out or cannot be read. A newer one stays, unless
    the app keys are to be removed too; `True` then."""
    if remove_keys:
        secrets_store.delete()
        return False
    kept = secrets_store.clear_session(ended)
    return kept is not None and kept.session is not None


def _remove_locally(remove_keys: bool, session: str, done: Result) -> Result | TgError:
    """Remove a session that cannot be used to sign out; `done` if nothing else happens."""
    try:
        newer = _update_keychain(remove_keys, session)
    except SignInLost:
        return Result.SIGN_IN_LOST_DAMAGED
    except (SignInCopyLeft, SignInUnchecked) as exc:
        return exc
    except secrets_store.STORE_ERRORS as exc:
        if done in (Result.NOT_RECOGNISED, Result.NOT_RECOGNISED_ALL):
            return Result.KEYCHAIN_FAILED_NOT_RECOGNISED
        if platforms.system() != "macos":  # the item is still there
            return Result.KEYCHAIN_FAILED_DAMAGED
        if isinstance(exc, KeychainSaveFailed):  # macOS keeps its text (spec 036 F2)
            return exc
        return KeychainSaveFailed(type(exc).__name__)
    return Result.DAMAGED_NEWER_KEPT if newer else done


def _without_network(creds: Credentials | None, remove_keys: bool) -> Result | TgError | None:
    """The outcome when there is no session to end on Telegram, else `None`."""
    if creds is None:
        return Result.NOT_SIGNED_IN
    if creds.session is None:  # keys only: no network
        if not remove_keys:
            return Result.NOT_SIGNED_IN_KEYS_KEPT
        try:
            secrets_store.delete()
        except secrets_store.STORE_ERRORS as exc:
            return exc
        return Result.KEYS_REMOVED
    return None


def _execute(*, remove_keys: bool, client_factory: ClientFactory, sleep: Sleep) -> Result | TgError:
    creds = secrets_store.load()
    done = _without_network(creds, remove_keys)
    if done is not None:
        return done
    assert creds is not None  # noqa: S101 - `_without_network` answers for no sign-in
    try:
        return asyncio.run(_sign_out(creds, remove_keys, client_factory, sleep))
    except AnotherCallRunning as exc:
        return exc


async def _sign_out(
    creds: Credentials, remove_keys: bool, client_factory: ClientFactory, sleep: Sleep
) -> Result | TgError:
    """End the session and change the store, both under the connection lock (spec 063)."""
    async with connection_lock.held() as waited:
        if waited:  # another process may have signed out meanwhile
            stored = secrets_store.load()
            done = _without_network(stored, remove_keys)
            if done is not None:
                return done
            # `--all` would remove a newer sign-in that stays active on Telegram (spec 069).
            if remove_keys and stored != creds:
                return Result.SIGN_IN_CHANGED
        # Always the sign-in loaded at the start: a newer one, stored meanwhile, is never signed
        # out on Telegram. Without `--all` it also stays stored (`NEWER_KEPT`).
        return await _end_and_remove(creds, remove_keys, client_factory, sleep)


async def _end_and_remove(
    creds: Credentials, remove_keys: bool, client_factory: ClientFactory, sleep: Sleep
) -> Result | TgError:
    assert creds.session is not None  # noqa: S101 - `_without_network` answers for keys only
    try:
        # Ctrl-C is not described by the spec for this command: KeyboardInterrupt
        # propagates and cli.main exits 130 without a traceback; nothing is removed.
        ended = await _end_session(creds, client_factory, FloodWaiter(sleep))
    except Offline:
        return Result.OFFLINE
    except StoredSessionDamaged:
        # Nothing can be ended on Telegram with it, so it is removed from this Mac only.
        done = Result.SESSION_DAMAGED_ALL if remove_keys else Result.SESSION_DAMAGED
        return _remove_locally(remove_keys, creds.session, done)
    except (SignInNotRecognised, SignInRefused):
        done = Result.NOT_RECOGNISED_ALL if remove_keys else Result.NOT_RECOGNISED
        return _remove_locally(remove_keys, creds.session, done)
    except TgError as exc:  # a long wait or another Telegram error ends here
        return exc
    if ended not in _SESSION_GONE:
        return ended
    try:
        newer = _update_keychain(remove_keys, creds.session)
    except (SignInCopyLeft, SignInUnchecked) as exc:
        return exc
    except SignInLost:
        return Result.SIGN_IN_LOST_AFTER_SIGN_OUT
    except secrets_store.STORE_ERRORS:
        return Result.KEYCHAIN_FAILED_AFTER_SIGN_OUT
    if newer:
        return Result.NEWER_KEPT
    if ended is Result.SIGNED_OUT and remove_keys:
        return Result.SIGNED_OUT_ALL
    return ended


def run(
    client_factory: ClientFactory = connect_client,
    sleep: Sleep = asyncio.sleep,
    *,
    remove_keys: bool = False,
) -> int:
    # No terminal check here (tech spec 2.7): sign-out may run from anywhere.
    try:
        outcome = _execute(remove_keys=remove_keys, client_factory=client_factory, sleep=sleep)
    except secrets_store.STORE_ERRORS as exc:  # the store could not be read
        outcome = exc
    if isinstance(outcome, TgError):
        print(message_for(outcome))
        return EXIT_FAILED
    print(_TEXTS[outcome])
    return EXIT_OK if outcome in _EXIT_OK_RESULTS else EXIT_FAILED
