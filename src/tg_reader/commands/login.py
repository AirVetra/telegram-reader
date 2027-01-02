"""`tg-reader login`: first sign-in by QR code (default) or by phone and code (`--code`).

Tech spec 2.4, steps 1-6 and 2a.

Prompts run in a daemon worker thread while the asyncio loop keeps running, so
Telethon's connection stays alive while the owner types. App keys, code and
password stay in memory; only the final Keychain write stores anything.
"""

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from tg_reader import connection_lock, errors, platforms, secrets_store
from tg_reader.commands.stored_keys import remove_rejected_stored_keys
from tg_reader.errors import (
    ApiKeysRejected,
    CodeExpired,
    CodeWrong,
    NotInTerminal,
    PasswordWrong,
    QrExpired,
    QrTimeout,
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
from tg_reader.masking import mask_phone
from tg_reader.qr_display import render, size_of
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import Me
from tg_reader.telegram.reader import TelegramPort, connect_client
from tg_reader.terminal import Terminal
from tg_reader.waits import FloodWaiter, Sleep

type Clock = Callable[[], float]

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NOT_IN_TERMINAL = 2
EXIT_INTERRUPTED = 130

LOG_OUT_TIMEOUT = 5.0  # seconds; the cleanup log_out must never hang the cancel

type ClientFactory = Callable[[Credentials], TelegramPort]


QR_TOTAL_SECONDS = 120.0  # how long the QR sign-in waits in total (functional spec 2.1.1)
MAX_ATTEMPTS = 3  # code attempts, and password attempts (spec 2.2)
RECHECK_AFTER = 3.0  # seconds before the second look at a sign-in that may still work

# Answers that do not say the sign-in ended: it is removed only when they repeat.
_UNCLEAR = (SignInNotRecognised, SignInRefused)


class _Cancelled(Exception):
    """Ctrl-C reached a prompt in the worker thread."""


class _Stopped(Exception):
    """The flow ended on purpose; its message was already printed. `run` exits 1."""


@dataclass
class _State:
    """`kept` is True when a Keychain item exists that Ctrl-C must not call "not stored"."""

    kept: bool = False
    waiter: FloodWaiter = field(default_factory=FloodWaiter)  # one wait budget per run
    clock: Clock = time.monotonic
    use_code: bool = False
    sleep: Sleep = asyncio.sleep
    qr_factory: ClientFactory = connect_client


async def _in_worker[T](fn: Callable[[str], T], prompt: str) -> T:
    """Run a blocking prompt in a daemon thread; the event loop stays free."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def work() -> None:
        exc: BaseException | None = None
        result: T | None = None
        try:
            result = fn(prompt)
        except KeyboardInterrupt:  # Ctrl-C in the prompt; SIGINT itself goes to the main thread
            exc = _Cancelled()
        except BaseException as err:  # noqa: BLE001 - handed to the awaiting coroutine
            exc = err
        # The loop is closed if the command was cancelled while this prompt was open.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_set, future, result, exc)

    threading.Thread(target=work, daemon=True).start()
    return await future


def _set[T](future: asyncio.Future[T], result: T | None, exc: BaseException | None) -> None:
    if future.done():  # the command was cancelled while the prompt was open
        return
    if exc is not None:
        future.set_exception(exc)
    else:
        future.set_result(result)  # type: ignore[arg-type]


async def _check_stored(creds: Credentials, factory: ClientFactory, waiter: FloodWaiter) -> bool:
    """Ask Telegram whether a stored session still works. True if it does (already signed in).

    Offline raises `Offline` from connect/get_me; the item is kept and `run` stops.
    Rejected stored keys raise `ApiKeysRejected`; `_flow` handles that.
    """
    async with connection_lock.held():  # the stored sign-in (spec 063)
        client = factory(creds)
        try:
            await waiter.call(client.connect)
            me = await waiter.call(client.get_me)
        except SessionEnded:
            return False
        finally:
            with contextlib.suppress(TgError):  # must not hide the real outcome
                await client.disconnect()
    if me is not None:
        print(errors.already_signed_in(me.full_name))
        return True
    return False


async def _flow(term: Terminal, factory: ClientFactory, state: _State) -> None:
    stored = secrets_store.load()
    if stored is None:
        await _sign_in(term, factory, state, None)
        return
    state.kept = True  # an item exists, with or without a session
    keys = stored
    if stored.session is not None:
        damaged = unknown = False
        try:
            if await _check_stored(stored, factory, state.waiter):
                return
        except ApiKeysRejected:
            if not _newer_keys_after_rejection(stored):
                raise _Stopped from None
            await _flow(term, factory, state)
            return
        except StoredSessionDamaged:  # not signed in: the stored session cannot be read
            damaged = True
        except _UNCLEAR as first:  # one such answer may pass: look again before removing
            await state.sleep(RECHECK_AFTER)
            try:
                if await _check_stored(stored, factory, state.waiter):
                    return
            except _UNCLEAR as again:
                if (type(again), again.error_name) != (type(first), first.error_name):
                    raise
                unknown = True
        _require_qr(state)  # before anything is removed
        # The session cannot be used any more: keep the keys, drop only the session.
        try:
            kept = secrets_store.clear_session(stored.session)
        except secrets_store.STORE_ERRORS as exc:
            print(_clear_failed(exc, damaged, unknown))
            raise _Stopped from None
        if kept is not None and kept.session is not None:
            # A newer sign-in was stored meanwhile: check that one, make no new one.
            await _flow(term, factory, state)
            return
        if unknown:
            print(errors.SIGN_IN_NOT_RECOGNISED_REMOVED)
        else:
            print(errors.STORED_SIGN_IN_DAMAGED if damaged else errors.SIGN_IN_INVALID)
        keys = kept or stored.without_session()
    await _sign_in(term, factory, state, keys)


def _newer_keys_after_rejection(rejected: Credentials) -> bool:
    """Telegram rejected the stored `rejected` keys. True if other keys were stored meanwhile:
    the caller goes on with those. Else the item is deleted, the text printed and False."""
    try:
        stored = secrets_store.load()
    except secrets_store.STORE_ERRORS as exc:
        print(message_for(exc))
        return False
    if stored is not None and (stored.api_id, stored.api_hash) != (
        rejected.api_id,
        rejected.api_hash,
    ):
        return True
    remove_rejected_stored_keys(rejected)
    return False


def _require_qr(state: _State) -> None:
    """Stop before a QR sign-in in a window that cannot draw the code."""
    if not state.use_code and not platforms.console_draws_colour():
        print(errors.QR_NOT_DRAWN)
        raise _Stopped


def _clear_failed(exc: TgError, damaged: bool, unknown: bool) -> str:
    """The text when the old session could not be removed from the store. Only a session that
    ended on Telegram may be called signed out."""
    if unknown:  # not known to have ended on Telegram: never "signed out"
        if isinstance(exc, SignInLost | SignInCopyLeft | SignInUnchecked):
            return message_for(exc)
        return errors.KEYCHAIN_FAILED_NOT_RECOGNISED
    own = isinstance(exc, SignInCopyLeft | SignInUnchecked) or (
        isinstance(exc, SignInLost) and damaged
    )
    if own:
        return f"{message_for(exc)} {errors.END_IN_DEVICES}" if damaged else message_for(exc)
    if isinstance(exc, SignInLost):
        return errors.SIGN_IN_LOST_AFTER_SIGN_OUT
    if damaged and platforms.system() != "macos":  # macOS keeps its text (spec 036 F2)
        return errors.KEYCHAIN_FAILED_DAMAGED
    return errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT


async def _sign_in(
    term: Terminal, factory: ClientFactory, state: _State, keys: Credentials | None
) -> None:
    """Sign in with `keys` from the Keychain (no prompts), or ask for them when None."""
    _require_qr(state)  # before any question, and no code is asked from Telegram
    if platforms.warns_about_the_store():  # before anything that would be stored is asked
        print(errors.KEYRING_WARNING)
    if keys is None:
        while True:
            raw_id = (await _in_worker(term.ask, errors.PROMPT_API_ID)).strip()
            try:
                api_id = int(raw_id) if raw_id.isdecimal() else 0
            except ValueError:  # more digits than Python turns into a number
                api_id = 0
            if api_id > 0:
                break
        api_hash = (await _in_worker(term.ask_hidden, errors.PROMPT_API_HASH)).strip()
    else:
        api_id, api_hash = keys.api_id, keys.api_hash
        print(errors.USING_STORED_KEYS)
    try:
        await _sign_in_with(term, factory, state, api_id, api_hash)
    except ApiKeysRejected:
        if keys is None:
            raise  # typed keys: `run` prints the old text, nothing was stored
        if not _newer_keys_after_rejection(keys):
            raise _Stopped from None
        await _flow(term, factory, state)


async def _sign_in_with(
    term: Terminal, factory: ClientFactory, state: _State, api_id: int, api_hash: str
) -> None:
    if not state.use_code:
        await _qr_sign_in(term, state, api_id, api_hash)
        return
    while True:
        phone = (await _in_worker(term.ask, errors.PROMPT_PHONE)).strip()
        if phone.startswith("+"):
            break
        print(errors.PHONE_NEEDS_PLUS)

    waiter = state.waiter
    client = factory(Credentials(api_id=api_id, api_hash=api_hash, session=""))
    may_have_session = False  # a session may exist on Telegram's side but is not stored
    stored_lock = contextlib.AsyncExitStack()
    try:
        await client.connect()
        may_have_session = True
        code_hash = await waiter.call(partial(client.send_code, phone))
        print(errors.CODE_NOTICE)
        me = await _ask_code(term, client, waiter, phone, code_hash)
        if me is None:  # a two-step password is needed
            me = await _ask_password(term, client, waiter)
        # From the save on, this connection uses the stored sign-in, so it takes the lock
        # (spec 063). Not required: a busy lock must not undo a sign-in that worked.
        await stored_lock.enter_async_context(connection_lock.held(required=False))
        secrets_store.save(
            Credentials(api_id=api_id, api_hash=api_hash, session=client.export_session())
        )
        state.kept = True
        may_have_session = False
        print(errors.signed_in(me.full_name, mask_phone(me.phone)))
    except (asyncio.CancelledError, _Cancelled, _Stopped, TgError):
        # Tech spec 2.4 step 7: any failure ends an unstored session on Telegram's side.
        if may_have_session:
            await _best_effort_log_out(client)
        raise
    finally:
        # Ignored on purpose: a failed disconnect must not hide the real result or message.
        with contextlib.suppress(Exception):
            await client.disconnect()
        await stored_lock.aclose()


async def _qr_sign_in(term: Terminal, state: _State, api_id: int, api_hash: str) -> None:
    """QR sign-in (tech spec 2.4 step 2a): no phone, no code."""
    waiter = state.waiter
    client = state.qr_factory(Credentials(api_id=api_id, api_hash=api_hash, session=""))
    may_have_session = False
    stored_lock = contextlib.AsyncExitStack()
    try:
        await client.connect()
        may_have_session = True
        me = await _scan_qr(term, client, state)
        if me is None:  # a two-step password is needed
            me = await _ask_password(term, client, waiter)
        # From the save on, this connection uses the stored sign-in, so it takes the lock
        # (spec 063). Not required: a busy lock must not undo a sign-in that worked.
        await stored_lock.enter_async_context(connection_lock.held(required=False))
        secrets_store.save(
            Credentials(api_id=api_id, api_hash=api_hash, session=client.export_session())
        )
        state.kept = True
        may_have_session = False
        print(errors.signed_in(me.full_name, mask_phone(me.phone)))
    except (asyncio.CancelledError, _Cancelled, _Stopped, TgError):
        if may_have_session:
            await _best_effort_log_out(client)
        raise
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()
        await stored_lock.aclose()


async def _scan_qr(term: Terminal, client: TelegramPort, state: _State) -> Me | None:
    """Show the QR code and wait for the scan, renewing it, for 120 s in total.

    `None` means the scan worked and a two-step password is needed. The `tg://login` URL
    is never printed, only the drawn code. A renewed code replaces the old one in place.
    """
    deadline = state.clock() + QR_TOTAL_SECONDS
    drawn_lines = 0
    while state.clock() < deadline:
        token = await state.waiter.call(client.qr_start)
        drawn_lines = _show_qr(term, token.url, drawn_lines)
        wait = min(token.expires_in_seconds, deadline - state.clock())
        try:
            return await state.waiter.call(partial(client.qr_wait, wait))
        except QrExpired:
            continue
    raise QrTimeout("QrTimeout")


def _show_qr(term: Terminal, url: str, drawn_lines: int) -> int:
    """Print the code in place of the expired one, which took `drawn_lines` lines (0: none),
    and return the lines of the new one.

    A window that is too small gets one line with the needed size and no picture, which would
    wrap or lose its top. The cursor takes one more line below the code.
    """
    if drawn_lines and term.moves_cursor():
        print(f"\x1b[{drawn_lines}A\x1b[J", end="")  # erase the expired code
    art = render(url, colour=term.colour())
    columns, lines = size_of(art)
    window = term.size()
    if window is not None and (window[0] < columns or window[1] < lines + 1):
        print(errors.qr_window_too_small(columns, lines + 1))
        raise _Stopped
    if not drawn_lines:
        print(errors.QR_INSTRUCTION)
        if not term.colour():
            print(errors.QR_WITHOUT_COLOUR)
    elif not term.moves_cursor():
        print()
    print(art, flush=True)
    return lines


async def _ask_code(
    term: Terminal, client: TelegramPort, waiter: FloodWaiter, phone: str, code_hash: str
) -> Me | None:
    """Code loop: 3 attempts; an expired code may be replaced, which resets the count."""
    attempts_left = MAX_ATTEMPTS
    while True:
        code = (await _in_worker(term.ask, errors.PROMPT_CODE)).strip()
        try:
            return await waiter.call(partial(client.sign_in_code, phone, code, code_hash))
        except CodeWrong:
            attempts_left -= 1
            if attempts_left == 0:
                print(errors.CODE_TOO_MANY)
                raise _Stopped from None
            print(errors.code_wrong(attempts_left))
        except CodeExpired:
            if not await _in_worker(term.confirm, errors.CODE_EXPIRED_ASK + " "):
                print(errors.SIGN_IN_STOPPED)
                raise _Stopped from None
            code_hash = await waiter.call(partial(client.send_code, phone))
            print(errors.CODE_NOTICE)
            attempts_left = MAX_ATTEMPTS


async def _ask_password(term: Terminal, client: TelegramPort, waiter: FloodWaiter) -> Me:
    """Password loop: 3 attempts."""
    attempts_left = MAX_ATTEMPTS
    while True:
        password = await _in_worker(term.ask_hidden, errors.PROMPT_PASSWORD)
        try:
            return await waiter.call(partial(client.sign_in_password, password))
        except PasswordWrong:
            attempts_left -= 1
            if attempts_left == 0:
                print(errors.TOO_MANY_WRONG_PASSWORDS)
                raise _Stopped from None
            print(errors.password_wrong(attempts_left))


async def _best_effort_log_out(client: TelegramPort) -> None:
    """End an unstored session; any failure or timeout is ignored.

    Ignored on purpose (tech spec 2.4 step 7, best effort): an error here must not
    hide the sign-in message the owner needs to see.
    """
    with contextlib.suppress(Exception):
        await asyncio.wait_for(client.log_out(), LOG_OUT_TIMEOUT)


def run(
    terminal: Terminal | None = None,
    client_factory: ClientFactory = connect_client,
    sleep: Sleep = asyncio.sleep,
    *,
    use_code: bool = False,
    clock: Clock = time.monotonic,
    qr_client_factory: ClientFactory | None = None,
) -> int:
    term = terminal or Terminal()
    try:
        term.require_tty()
    except NotInTerminal as exc:
        print(message_for(exc))
        return EXIT_NOT_IN_TERMINAL
    # Only the QR sign-in client receives updates (QRLogin.wait needs the login-token update).
    # A custom factory (tests) serves both ways.
    if qr_client_factory is None:
        qr_client_factory = (
            partial(connect_client, receive_updates=True)
            if client_factory is connect_client
            else client_factory
        )
    state = _State(
        waiter=FloodWaiter(sleep),
        clock=clock,
        use_code=use_code,
        sleep=sleep,
        qr_factory=qr_client_factory,
    )
    try:
        asyncio.run(_flow(term, client_factory, state))
    except (KeyboardInterrupt, _Cancelled):
        # SIGINT cancels the task (asyncio.run then raises KeyboardInterrupt); a Ctrl-C
        # inside a prompt arrives as _Cancelled. With a Keychain item present the text
        # "Nothing was stored" would be untrue, so let main() just exit 130.
        if state.kept:
            raise KeyboardInterrupt from None
        print(errors.SIGN_IN_CANCELLED)
        return EXIT_INTERRUPTED
    except _Stopped:
        return EXIT_FAILED  # the message was printed where the flow stopped
    except TgError as exc:  # texts come from the table; a long wait ends here
        print(message_for(exc))
        return EXIT_FAILED
    return EXIT_OK
