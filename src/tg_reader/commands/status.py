"""`tg-reader status`: is the owner signed in, are the app keys stored (tech spec 2.7).

Prints only yes/no lines and a session count. No secret, device name, IP address or place
is ever printed. No terminal check: Claude Code may run this command.
"""

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from tg_reader import (
    access,
    call_log,
    connection_lock,
    errors,
    known_chats,
    secrets_store,
    service,
)
from tg_reader.access import ExclusionList
from tg_reader.commands.stored_keys import remove_rejected_stored_keys
from tg_reader.errors import (
    ApiKeysRejected,
    FoldersUnreadable,
    KeychainSaveFailed,
    SignInInvalid,
    StoredSessionDamaged,
    TgError,
    UpgradeCheckFailed,
    message_for,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import Me
from tg_reader.telegram.reader import TelegramPort, connect_client
from tg_reader.waits import FloodWaiter, Sleep

EXIT_OK = 0
EXIT_FAILED = 1

type ClientFactory = Callable[[Credentials], TelegramPort]


async def _excluded_line(
    client: TelegramPort,
    me: Me,
    exclusions: ExclusionList,
    waiter: FloodWaiter,
    record: Path | None = None,
) -> tuple[str, str | None]:
    """The "Excluded chats" line, or the list-problem / folders text instead.

    With a `record` path (review mode, no list mistake) the dialog pass also runs for an empty
    exclusion list and `service.build_context` seeds the record (the same path as every MCP
    call); the second value is then the review-day line or the record problem text. No seed
    and no review line when a list or the folders fail.
    """
    if exclusions.problem is not None:
        return exclusions.problem.message, None
    if exclusions.is_empty and record is None:  # nothing to count: no dialog pass
        return errors.excluded_chats_line(0, 0, 0), None
    opened = None
    if record is not None:
        opened = access.load_opened(access.opened_path(record))  # its sibling in the folder
    try:
        ctx = await service.build_context(
            client, me, exclusions, waiter, opened=opened, record=record
        )
    except FoldersUnreadable:
        return errors.FOLDERS_UNREADABLE, None
    except UpgradeCheckFailed:  # spec 055: no count without the answer
        return errors.UPGRADE_CHECK_FAILED, None
    problem = service.problem_text(ctx)
    if problem is not None:  # a listed folder the owner does not have
        return problem, None
    line = errors.excluded_chats_line(*ctx.access.counts(ctx.chats))
    lost = ctx.access.lost_groups(ctx.chats)
    if lost:
        line = f"{line}\n{errors.lost_excluded_groups(lost)}"
    if record is None:
        return line, None
    result = ctx.record
    if isinstance(result, known_chats.Record):
        return line, errors.status_review_day(result.review_day.strftime("%Y-%m-%d"))
    if isinstance(result, known_chats.RecordProblem):
        return line, errors.record_problem(result.reason)
    gate = ctx.access.gate  # an opened-list folder the owner does not have
    return line, None if gate is None or gate.problem is None else gate.problem.message


@dataclass(frozen=True)
class _Inputs:
    """What the check reads before it connects."""

    creds: Credentials
    exclusions: ExclusionList
    record: Path | None


async def _check(
    inputs: _Inputs,
    reread: Callable[[], _Inputs | int],
    factory: ClientFactory,
    waiter: FloodWaiter,
) -> tuple[int, bool, str, str | None] | int:
    """The session count, whether the account has Premium, the excluded line and the
    review-day line; `SignInInvalid` if the sign-in has ended. After a wait for the lock the
    inputs are read again; an exit code if they now refuse (the text is printed)."""
    async with connection_lock.held() as waited:  # spec 063: connect to disconnect
        if waited:
            again = reread()
            if isinstance(again, int):
                return again
            inputs = again
        creds, exclusions, record = inputs.creds, inputs.exclusions, inputs.record
        client = factory(creds)
        try:
            with service.clearing_ended_session(creds.session):
                me = await service.sign_in_check(client, waiter)
                count = await waiter.call(lambda: client.count_sessions(creds.api_id))
                line, review = await _excluded_line(client, me, exclusions, waiter, record)
            return count, me.premium, line, review
        except ApiKeysRejected as exc:
            exc.keys = creds.without_session()  # the keys that were used
            raise
        finally:
            with contextlib.suppress(TgError):  # must not hide the real outcome
                await client.disconnect()


def _mode_lines(exclusion_path: Path | None) -> list[str]:
    """The "Access mode" line; a mistake in the opened list is shown as its own text."""
    if exclusion_path is None:
        exclusion_path = access.default_path()
    opened = access.load_opened(access.opened_path(exclusion_path))
    mistake = [] if opened.problem is None else [opened.problem.message]
    match opened.mode:
        case "broken":
            return mistake
        case "review":
            return [errors.STATUS_MODE_REVIEW, *mistake]
        case _:
            return [errors.STATUS_MODE_OPEN]


def _review_record_path(exclusion_path: Path | None) -> Path | None:
    """The record path when the opened list is in review mode with no mistake, else `None`."""
    if exclusion_path is None:
        exclusion_path = access.default_path()
    opened = access.load_opened(access.opened_path(exclusion_path))
    if opened.mode != "review" or opened.problem is not None:
        return None
    return access.record_path(exclusion_path)


def _print_status(*, signed_in: bool, keys: bool) -> None:
    print(errors.STATUS_SIGNED_IN_YES if signed_in else errors.STATUS_SIGNED_IN_NO)
    print(errors.STATUS_KEYS_YES if keys else errors.STATUS_KEYS_NO)


def _call_log_line(folder: Path | None) -> str:
    """The last line of status (technical spec 2.7). Never reads the log itself."""
    if folder is None:  # resolved here, through the module attribute, so a test patch reaches it
        folder = call_log.default_folder()
    if call_log.state(folder) == "ok":
        return errors.STATUS_CALL_LOG_OK
    return errors.STATUS_CALL_LOG_NOT_WRITABLE


def _inputs(exclusion_path: Path | None, call_log_folder: Path | None) -> _Inputs | int:
    """Read the sign-in and the lists; an exit code when the answer needs no network."""
    try:
        creds = secrets_store.load()
    except secrets_store.STORE_ERRORS as exc:
        print(message_for(exc))
        return EXIT_FAILED
    if creds is None or creds.session is None:  # no client, no network, no exclusion line
        _print_status(signed_in=False, keys=creds is not None)
        print(_call_log_line(call_log_folder))
        return EXIT_OK
    exclusions = service.load_exclusions(exclusion_path)
    missing = access.missing_text(exclusion_path)
    if missing is not None:  # a list file is missing: refuse before any network call
        print(missing)
        return EXIT_FAILED
    return _Inputs(creds, exclusions, _review_record_path(exclusion_path))


def run(
    client_factory: ClientFactory = connect_client,
    sleep: Sleep = asyncio.sleep,
    *,
    exclusion_path: Path | None = None,
    call_log_folder: Path | None = None,
) -> int:
    """Exit 0 whenever a status was printed, also with a broken list or unreadable folders
    (status is a check and gives its answer); 1 when it cannot answer, also when the
    exclusion list or the opened list file is missing (signed in only: without a sign-in
    nothing reaches Telegram)."""
    read = partial(_inputs, exclusion_path, call_log_folder)
    inputs = read()
    if isinstance(inputs, int):
        return inputs
    try:
        # Ctrl-C: KeyboardInterrupt propagates and cli.main exits 130 without text.
        answer = asyncio.run(_check(inputs, read, client_factory, FloodWaiter(sleep)))
    except ApiKeysRejected as exc:
        remove_rejected_stored_keys(exc.keys or inputs.creds)
        return EXIT_FAILED
    except SignInInvalid:  # `_check` already cleared the session
        try:
            newer = secrets_store.has_session()
        except secrets_store.STORE_ERRORS as exc:
            print(message_for(exc))
            return EXIT_FAILED
        if newer:  # a sign-in made while the check ran: "Signed in: no" would be wrong
            print(errors.STATUS_NEWER_SIGN_IN)
            print(errors.STATUS_KEYS_YES)
        else:
            print(errors.SIGN_IN_INVALID)
            _print_status(signed_in=False, keys=True)
        print(_call_log_line(call_log_folder))
        return EXIT_FAILED
    except StoredSessionDamaged:  # not signed in; status changes nothing, sign-in clears it
        print(errors.STORED_SIGN_IN_DAMAGED)
        _print_status(signed_in=False, keys=True)
        print(_call_log_line(call_log_folder))
        return EXIT_FAILED
    except KeychainSaveFailed as exc:
        if type(exc) is not KeychainSaveFailed:  # Windows: lost keys, a copy left, unchecked
            print(message_for(exc))
        else:
            print(errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT)
        return EXIT_FAILED
    except TgError as exc:  # offline, a long wait or another Telegram error
        print(message_for(exc))
        return EXIT_FAILED
    if isinstance(answer, int):
        return answer
    count, premium, excluded_line, review_line = answer
    _print_status(signed_in=True, keys=True)
    print(errors.status_sessions(count))
    print(errors.STATUS_PREMIUM_YES if premium else errors.STATUS_PREMIUM_NO)
    print(excluded_line)
    for line in _mode_lines(exclusion_path):
        print(line)
    if review_line is not None:
        print(review_line)
    print(_call_log_line(call_log_folder))
    return EXIT_OK
