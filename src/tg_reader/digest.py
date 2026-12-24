"""The folder digest: `folder_digest` (spec 034, B8).

One call returns the latest messages of every chat of one Telegram folder for a period,
so Claude can write a summary; the summary itself is Claude's, not the server's.

No new Telegram request type: the folder member rule, the mute defaults and the per-chat
reads are the calls `folder_chats` and `read_messages` already make
(`messages.getHistory` through `TelegramPort.read_messages`). Chats are covered in
chat-number order — a fixed order, so `after_chat` of a cut answer can never lose a chat
when a new message moves a chat in the folder's activity order between two calls.
"""

import datetime
import functools
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tg_reader import errors, secrets_store
from tg_reader.errors import InvalidInput, LongWait, SessionEnded, SignInInvalid, TgError
from tg_reader.formatting import (
    MAX_ANSWER,
    MAX_MESSAGE_ID,
    Answer,
    chat_name,
    header,
    message_block,
)
from tg_reader.service import (
    MAX_HOURS,
    ChatListCache,
    ClientFactory,
    _folder_members,
    _hidden_page,
    _pick_folder,
    _whole_count,
    call_context,
    is_muted,
    label_topics,
    parse_period,
)
from tg_reader.telegram.models import ChatInfo, MessageInfo, NotifyDefaults
from tg_reader.waits import FloodWaiter

_log = logging.getLogger(__name__)

MAX_DIGEST_READS = 30  # chats read per call; silent chats cost no request (functional 2.3)
DIGEST_BUDGET = 60.0  # seconds; Telegram's waits are not counted (functional 2.3)
DEFAULT_PER_CHAT = 5
MAX_PER_CHAT = 10
DIGEST_DEFAULT_HOURS = 24  # the period when none is given (functional 2.1)
_CLOSING_MARGIN = 30

ASK_PER_CHAT = "Ask for between 1 and 10 messages per chat."
NO_MESSAGES = "No messages in the period."
NO_MORE_CHATS = "No more chats in this folder."
CONTINUE_NO_CHAT = "Ask again with a shorter period or fewer chats per call."
# Telegram's per-chat refusals (Telethon `*Error` names without "Error", reader.py `translate`):
# the chat is gone for this account or refuses it, so a retry can never cover it.
_GONE_ERRORS = frozenset(
    {"ChatNotFound", "ChannelPrivate", "ChannelInvalid", "ChatForbidden", "PeerIdInvalid"}
)


def not_in_folder(chat: int) -> str:
    return f"Chat not in this folder: {chat}."


def more_in_chat(before: int) -> str:
    return (
        "More messages in this chat in the period; read_messages of this chat with "
        f"before_message {before} shows the next, older part."
    )


def not_covered_line(count: int) -> str:
    return f"Not covered: {count} chat." if count == 1 else f"Not covered: {count} chats."


def continue_line(chat: int, start: datetime.datetime) -> str:
    return f"Ask again with after_chat {chat} and since {start.isoformat()} for the next part."


def wait_stop_line(time_text: str, chat: int, start: datetime.datetime) -> str:
    return (
        f"Telegram asked the reader to wait {time_text}, so the answer stops here. "
        f"Ask again after the wait with after_chat {chat} and since {start.isoformat()}."
    )


@dataclass(frozen=True)
class DigestQuery:
    """`start`: the given period, else 24 hours before now (functional 2.1)."""

    per_chat: int
    start: datetime.datetime


@dataclass(frozen=True)
class DigestEntry:
    """One covered chat: its shown messages (newest first) and whether the chat has more
    in the period. `messages` is empty for a chat known to be silent (no request was
    made for it). `scanned_to`: the spec 018 scan cap of a forum read that skips excluded
    topics — the number of the oldest message looked at, kept so the answer follows the
    `read_messages` rule instead of claiming "No messages in the period."."""

    chat: ChatInfo
    messages: tuple[MessageInfo, ...]
    more: bool
    scanned_to: int | None = None


@dataclass(frozen=True)
class DigestResult:
    """`entries`: the covered chats in chat-number order — a prefix of the member chats
    after `after_chat`, so the last shown chat number names where the next call starts.
    `not_covered`: member chats that got no entry (over the read cap, out of time or cut
    by the answer size). `gone`: member chats Telegram refused or lost between the pass
    and the read — a retry can never cover them, so they never produce an "Ask again".
    `no_more`: `after_chat` named the folder's last chat, so nothing is left.
    `wait_stop`: the wait time text when Telegram asked for a long wait after at least
    one chat was read."""

    entries: tuple[DigestEntry, ...]
    not_covered: int
    start: datetime.datetime
    wait_stop: str | None
    defaults: NotifyDefaults
    gone: int = 0
    no_more: bool = False


def validate_digest(
    per_chat: int | float,
    since_hours: int | None = None,
    since: str | None = None,
    now: datetime.datetime | None = None,
) -> DigestQuery:
    """Check the arguments before any connection (functional 2.1): the period first — both
    period inputs, the hours range, an unreadable `since` — then `per_chat` whole 1–10."""
    now = now or datetime.datetime.now(datetime.UTC)
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None and not 1 <= since_hours <= MAX_HOURS:
        raise InvalidInput(errors.BAD_HOURS)
    start = parse_period(since_hours, since, now)  # an unreadable `since` fails here
    count = _whole_count(per_chat, 1, MAX_PER_CHAT, ASK_PER_CHAT)
    if start is None:
        start = now - datetime.timedelta(hours=DIGEST_DEFAULT_HOURS)
    return DigestQuery(count, start)


async def folder_digest(
    folder: str,
    since_hours: int | None,
    since: str | None,
    per_chat: int | float,
    after_chat: int | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> DigestResult:
    """The latest messages of the chats of one folder for a period (spec 034, B8).

    The member rule is `folder_chats`' own (`_folder_members` on the access-filtered pass),
    but the chats are covered by chat number, smallest first — an order that does not move
    when messages arrive, so `after_chat` never loses a chat between two calls. A chat whose
    last message is older than the period start is known to be silent and costs no request.
    The loop stops at the first chat it cannot cover (read cap or time budget), so the
    covered chats always form a prefix of the member order; a chat Telegram no longer knows
    or that refuses the owner (`ChatNotFound`, `ChannelPrivate`, `ChannelInvalid`,
    `ChatForbidden`, `PeerIdInvalid`) is skipped and counted as gone — a retry can never
    cover it, so it never produces an "Ask again".
    """
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_digest(per_chat, since_hours, since, now)
    entries: list[DigestEntry] = []
    not_covered = 0
    gone = 0
    reads = 0
    wait_stop: str | None = None
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=True
    ) as ctx:
        try:
            rule = _pick_folder(ctx, folder)
            defaults = await waiter.call(ctx.client.notify_defaults)
            pool = ctx.access.filter(ctx.chats)
            members = sorted(_folder_members(rule, pool, defaults), key=lambda c: c.chat_id)
            if after_chat is not None and not any(c.chat_id == after_chat for c in members):
                raise InvalidInput(not_in_folder(after_chat))
            covered = [c for c in members if after_chat is None or c.chat_id > after_chat]
            if after_chat is not None and not covered:
                # `after_chat` named the folder's last chat: nothing is left to ask for.
                return DigestResult((), 0, query.start, None, defaults, no_more=True)
            began = clock()
            waited_at_start = waiter.waited
            stopped = False
            for chat in covered:
                if stopped:
                    not_covered += 1
                    continue
                state = chat.unread
                last = state.last_date if state is not None else None
                if last is not None and last < query.start:
                    entries.append(DigestEntry(chat, (), False))
                    continue
                if (
                    reads >= MAX_DIGEST_READS
                    or clock() - began - (waiter.waited - waited_at_start) >= DIGEST_BUDGET
                ):
                    stopped = True
                    not_covered += 1
                    continue
                readable = ctx.access.try_check(chat)
                if readable is None:  # closed between the pass and the read: cannot happen
                    not_covered += 1
                    continue
                try:
                    page = await waiter.call(
                        functools.partial(
                            ctx.client.read_messages,
                            readable,
                            limit=query.per_chat,
                            before=None,
                            since=query.start,
                        )
                    )
                except LongWait as exc:
                    if reads == 0:
                        raise  # before the first chat: the usual wait text, no digest
                    wait_stop = exc.time_text
                    stopped = True
                    not_covered += 1
                    continue
                except TgError as exc:
                    if type(exc) is not TgError:
                        raise
                    if exc.error_name in _GONE_ERRORS:
                        # The chat left Telegram or refuses the owner between the pass and
                        # the read: a retry can never cover it, so it gets its own count.
                        gone += 1
                        continue
                    raise
                reads += 1
                hidden = _hidden_page(ctx, chat.chat_id, page)
                labelled = await label_topics(ctx, waiter, chat, hidden.messages)
                entries.append(DigestEntry(chat, labelled, page.more, hidden.scanned_to))
        except SessionEnded as exc:
            secrets_store.clear_session()
            raise SignInInvalid("SignInInvalid") from exc
    return DigestResult(tuple(entries), not_covered, query.start, wait_stop, defaults, gone=gone)


# --- The answer (functional 2.4, tech spec 2.4) -----------------------------------------------


def _entry_head(entry: DigestEntry, defaults: NotifyDefaults) -> str:
    """The "In:" line of one chat, with ", muted" and ", archived" when they apply."""
    chat = entry.chat
    line = f"In: {chat_name(chat)} (chat {chat.chat_id})"
    if is_muted(chat, defaults):
        line += ", muted"
    if chat.archived:
        line += ", archived"
    return line


def _entry_text(entry: DigestEntry, defaults: NotifyDefaults, shown: int | None = None) -> str:
    """One chat's part: the group line, then a message block per message (or the silent
    line), then the "More messages in this chat" line when the chat has more. `shown`
    cuts the message list at a whole block (the answer cap); the "before" number of the
    "More messages" line is then the oldest block kept, else `scanned_to` of a forum
    read stopped at the scan cap — the `read_messages` rule."""
    head = _entry_head(entry, defaults)
    messages = entry.messages if shown is None else entry.messages[:shown]
    if not messages:
        if entry.scanned_to is not None:
            # Spec 018: the scan cap stopped a read that skips excluded topics; the
            # honest text is the `read_messages` one, which names no topic.
            return f"{head}\n{NO_MESSAGES}\n\n{errors.more_messages_exist(entry.scanned_to)}"
        return f"{head}\n{NO_MESSAGES}"
    parts = [head]
    for index, message in enumerate(messages):
        if index:
            parts.append("")
        parts.append(message_block(message))
    cut = shown is not None and shown < len(entry.messages)
    if entry.more or cut:
        if shown is not None and shown < len(entry.messages):
            before = messages[shown - 1].id
        elif entry.scanned_to is not None:
            before = entry.scanned_to
        else:
            before = entry.messages[-1].id
        parts.append(more_in_chat(before))
    return "\n".join(parts)


def _cut_entry(
    entry: DigestEntry, defaults: NotifyDefaults, size: int, reserve: int
) -> tuple[str, int]:
    """The first entry cut at a whole message block so the answer stays within
    MAX_ANSWER; at least one block is kept — the `read_messages` rule for a block that
    alone passes the cap. Returns the text and the number of blocks kept."""
    for kept in range(len(entry.messages) - 1, 0, -1):
        text = _entry_text(entry, defaults, shown=kept)
        if size + 2 + len(text) + reserve <= MAX_ANSWER:
            return text, kept
    return _entry_text(entry, defaults, shown=1), 1


def could_not_read_line(count: int) -> str:
    return (
        f"Could not be read: {count} chat." if count == 1 else f"Could not be read: {count} chats."
    )


def _closing(result: DigestResult, shown: int) -> list[str]:
    """The last lines of a cut answer: the wait line when Telegram stopped the reads,
    then "Not covered" with the number of chats no entry was shown for and how to ask
    again, then "Could not be read" for the chats Telegram refused — asking again can
    never cover those, so they never produce an "Ask again" line."""
    not_covered = len(result.entries) - shown + result.not_covered
    lines: list[str] = []
    if result.wait_stop is not None and shown:
        lines.append(
            wait_stop_line(result.wait_stop, result.entries[shown - 1].chat.chat_id, result.start)
        )
    if not_covered:
        lines.append(not_covered_line(not_covered))
        if shown:
            lines.append(continue_line(result.entries[shown - 1].chat.chat_id, result.start))
        else:
            lines.append(CONTINUE_NO_CHAT)
    if result.gone:
        lines.append(could_not_read_line(result.gone))
    return lines


def _closing_reserve(result: DigestResult) -> int:
    """Room for the closing lines in the worst case (every entry dropped, widest numbers)."""
    uncovered = len(result.entries) + result.not_covered
    lines: list[str] = []
    if result.wait_stop is not None:
        lines.append(wait_stop_line(result.wait_stop, MAX_MESSAGE_ID, result.start))
    if uncovered:
        lines.append(not_covered_line(uncovered))
        lines.append(continue_line(MAX_MESSAGE_ID, result.start))
    if result.gone:
        lines.append(could_not_read_line(result.gone))
    return sum(len(line) + 1 for line in lines) + _CLOSING_MARGIN


def folder_digest_answer(result: DigestResult) -> Answer:
    """Header, one part per covered chat in chat-number order, then the closing lines of a
    cut answer; "No chats in this folder." without a header when nothing was covered and
    "No more chats in this folder." when `after_chat` named the last chat.
    `shown` counts the message blocks shown (the call log, functional Terms)."""
    if result.no_more:
        return Answer(NO_MORE_CHATS, 0)
    if not result.entries and not result.not_covered and not result.gone:
        return Answer(errors.NO_FOLDER_CHATS, 0)
    parts = [header()]
    size = len(parts[0])
    reserve = _closing_reserve(result)
    shown = 0
    shown_messages = 0
    for entry in result.entries:
        text = _entry_text(entry, result.defaults)
        if size + 2 + len(text) + reserve > MAX_ANSWER:
            if shown == 0 and entry.messages:
                # The first entry is cut at a whole message block, not dropped whole.
                text, kept = _cut_entry(entry, result.defaults, size, reserve)
                parts.append("")
                parts.append(text)
                size += 2 + len(text)
                shown = 1
                shown_messages = kept
            break
        parts.append("")
        parts.append(text)
        size += 2 + len(text)
        shown += 1
        shown_messages += len(entry.messages)
    closing = _closing(result, shown)
    if closing:
        parts.append("")
        parts.extend(closing)
    return Answer("\n".join(parts), shown_messages)
