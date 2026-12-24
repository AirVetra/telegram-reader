"""What did I miss: `unread_chats` with `per_chat` (spec 041).

Each listed chat shows its newest messages after the read mark. No new Telegram request
type: the chat choice and the matching are the overview's own, and the messages come from
`messages.getHistory` through `TelegramPort.read_messages`. Nothing is marked as read.
"""

import datetime
import functools
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tg_reader import errors, secrets_store
from tg_reader.digest import _GONE_ERRORS, could_not_read_line, not_covered_line
from tg_reader.errors import InvalidInput, LongWait, SessionEnded, SignInInvalid, TgError
from tg_reader.formatting import (
    MAX_ANSWER,
    Answer,
    chat_name,
    header,
    message_block,
    unread_chats_answer,
)
from tg_reader.forum_unread import ForumUnread, forum_unread, unread_text
from tg_reader.service import (
    ChatListCache,
    ClientFactory,
    Context,
    UnreadQuery,
    UnreadResult,
    _folder_members,
    _hidden_page,
    _is_unread,
    _named_unread,
    _overview_order,
    _pick_folder,
    _whole_count,
    call_context,
    is_muted,
    validate_unread,
)
from tg_reader.telegram.models import ChatInfo, MessageInfo, NotifyDefaults
from tg_reader.waits import FloodWaiter

MAX_PER_CHAT = 10
CATCHUP_TEXT = 500  # characters of one message; read_messages shows 2,000
MAX_CATCHUP_READS = 30  # message requests in one call (functional 2.4)
CATCHUP_BUDGET = 60.0  # seconds; Telegram's waits are not counted
MAX_CHAT_NUMBERS = 100  # numbers `chats` takes and the "Ask again" line holds
_CLOSING_MARGIN = 30

CHATS_WITHOUT_PER_CHAT = "Give chats only with per_chat above 0."
CHAT_AND_CHATS = "Give chat or chats, not both."
ASK_FOR_CHAT_NUMBERS = "Ask for between 1 and 100 chat numbers."
NO_CHATS_FOUND = "No chats found for these numbers."
ASK_PER_CHAT = "Ask for between 0 and 10 messages per chat."
FORUM_LINE = (
    "This is a forum group, so its messages are not shown here; "
    "list_topics with unread_only shows the unread topics."
)
MARKED_UNREAD_LINE = "Marked unread by hand; no unread messages."
NO_UNREAD = "No unread messages."
NOTHING_TO_SHOW = "No unread messages to show."
NOTHING_IN_PERIOD = "No unread messages to show in this period."


def older_unread_line(before: int, mark: int) -> str:
    return (
        "Older unread messages are not shown; read_messages of this chat with "
        f"before_message {before} shows the next, older part. Unread messages are those after "
        f"{mark}."
    )


def wait_stop_line(time_text: str) -> str:
    return f"Telegram asked the reader to wait {time_text}, so the answer stops here."


def next_part_line(per_chat: int, numbers: Sequence[int], start: datetime.datetime | None) -> str:
    since = "" if start is None else f", since {start.isoformat()}"
    return (
        f"Ask again with per_chat {per_chat}{since} and chats "
        f"[{', '.join(str(n) for n in numbers)}] for the next part."
    )


def more_after_line(count: int) -> str:
    return (
        f"{count} more chats have unread messages after these; "
        "ask for one type of chat or one folder."
    )


@dataclass(frozen=True)
class CatchupEntry:
    """One chat: its messages after the read mark (newest first) and whether older unread ones
    are not shown; without messages, `line` says why."""

    chat: ChatInfo
    messages: tuple[MessageInfo, ...] = ()
    more: bool = False
    line: str | None = None
    topic_note: bool = False  # a forum with an excluded topic: the count may include it


@dataclass(frozen=True)
class CatchupResult:
    """`empty`: the whole answer when there is no chat to list (no untrusted header).
    `more_matches`: chats `chat` matched beyond the listed ones. `muted_left_out`: muted
    chats without a mention that were left out. `left`: numbers of the chats no entry was
    made for, in order. `gone`: chats Telegram refused or lost. `wait_stop`: the wait time
    text when a long wait ended the reads. `start`: the start of the period, if given."""

    entries: tuple[CatchupEntry, ...]
    defaults: NotifyDefaults = NotifyDefaults(False, False, False)  # noqa: RUF009 - frozen value
    more_matches: int = 0
    muted_left_out: int = 0
    empty: str | None = None
    left: tuple[int, ...] = ()
    gone: int = 0
    wait_stop: str | None = None
    per_chat: int = 1
    start: datetime.datetime | None = None
    forums: Mapping[int, ForumUnread] = field(default_factory=dict)  # spec 039


def validate_catchup(
    per_chat: int | float, chats: Sequence[int] | None, chat: str | int | None
) -> int:
    """`per_chat` as an int; `chats` and its rules. Before any connection."""
    count = _whole_count(per_chat, 0, MAX_PER_CHAT, ASK_PER_CHAT)
    if chats is None:
        return count
    if count == 0:
        raise InvalidInput(CHATS_WITHOUT_PER_CHAT)
    if chat is not None:
        raise InvalidInput(CHAT_AND_CHATS)
    if not 1 <= len(chats) <= MAX_CHAT_NUMBERS:
        raise InvalidInput(ASK_FOR_CHAT_NUMBERS)
    return count


async def unread_messages(
    per_chat: int | float,
    chat: str | int | None,
    since_hours: int | None,
    since: str | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    *,
    chats: Sequence[int] | None = None,
    limit: int = 20,
    chat_type: str | None = None,
    include_muted: bool = False,
    folder: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CatchupResult:
    """The overview's chats, or the chats `chat` or `chats` name, each with its unread
    messages (spec 041). Every argument is checked before any connection."""
    count = validate_catchup(per_chat, chats, chat)
    named_chats = chat is not None or chats is not None
    if named_chats:
        # `limit`, `chat_type`, `folder` and `include_muted` do not apply, and the period
        # limits messages only.
        limit, chat_type, include_muted, folder = 1, None, False, None
    query = validate_unread(limit, chat_type, since_hours, since, now, include_muted=include_muted)
    more_matches = muted = 0
    over_limit: tuple[ChatInfo, ...] = ()
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=folder is not None
    ) as ctx:
        try:
            if chat is not None:
                named = await _named_unread(ctx, waiter, chat)
                selected, defaults, more_matches = named.chats, named.defaults, named.more
                nothing = errors.no_chat_matches(str(chat))
            elif chats is not None:
                defaults = await waiter.call(ctx.client.notify_defaults)
                by_number = {c.chat_id: c for c in ctx.access.filter(ctx.chats)}
                selected = tuple(by_number[n] for n in dict.fromkeys(chats) if n in by_number)
                nothing = NO_CHATS_FOUND
            else:
                found, defaults, muted = await _unread_chats(ctx, waiter, query, folder)
                selected, over_limit = found[: query.limit], found[query.limit :]
                limited = any(value is not None for value in (chat_type, query.start, folder))
                nothing = unread_chats_answer(UnreadResult((), 0, limited, defaults, muted)).text
            if not selected:
                return CatchupResult((), empty=nothing)
            entries, left, gone, wait_stop = await _read_chats(
                ctx, waiter, selected, count, query.start, clock
            )
            # Spec 039. After a long wait nothing more is asked.
            listed = tuple(entry.chat for entry in entries)
            forums = await forum_unread(
                ctx, waiter, listed, stopped=wait_stop is not None, clock=clock
            )
        except SessionEnded as exc:
            secrets_store.clear_session()
            raise SignInInvalid("SignInInvalid") from exc
    return CatchupResult(
        entries,
        defaults,
        more_matches,
        muted,
        left=tuple(c.chat_id for c in (*left, *over_limit)),
        gone=gone,
        wait_stop=wait_stop,
        per_chat=count,
        start=query.start,
        forums=forums,
    )


async def _unread_chats(
    ctx: Context, waiter: FloodWaiter, query: UnreadQuery, folder: str | None
) -> tuple[tuple[ChatInfo, ...], NotifyDefaults, int]:
    """The overview's chats in this answer's order, the mute defaults and the number of muted
    chats left out. A muted chat with a mention stays (functional 2.2)."""
    rule = None if folder is None else _pick_folder(ctx, folder)
    defaults = await waiter.call(ctx.client.notify_defaults)
    pool = ctx.access.filter(ctx.chats)  # first, so an excluded chat is in no number
    members = (
        None
        if rule is None
        else frozenset(c.chat_id for c in _folder_members(rule, pool, defaults))
    )
    fits = [c for c in pool if _is_unread(c, query) and (members is None or c.chat_id in members)]
    kept = [
        c
        for c in fits
        if query.include_muted or not is_muted(c, defaults) or (c.unread and c.unread.mentions)
    ]

    def order(chat: ChatInfo) -> tuple[int, bool, bool, float, int]:
        part, undated, newest, number = _overview_order(chat)
        return part, not (chat.unread and chat.unread.mentions), undated, newest, number

    return tuple(sorted(kept, key=order)), defaults, len(fits) - len(kept)


async def _read_chats(
    ctx: Context,
    waiter: FloodWaiter,
    chats: tuple[ChatInfo, ...],
    per_chat: int,
    start: datetime.datetime | None,
    clock: Callable[[], float],
) -> tuple[tuple[CatchupEntry, ...], tuple[ChatInfo, ...], int, str | None]:
    """The entries, the chats left for the next part, the number of refused chats and the
    wait time of a long wait. The loop stops at the first chat it cannot read, so the
    entries are always a prefix of `chats`."""
    entries: list[CatchupEntry] = []
    gone = requests = 0
    any_read = False
    began = clock()
    waited_at_start = waiter.waited
    for position, chat in enumerate(chats):
        readable = ctx.access.try_check(chat)
        if readable is None:  # excluded or closed: in no entry and in no number
            continue
        note = bool(readable.skip_topics)
        state = chat.unread
        line = None
        if chat.forum or note:  # one read mark does not describe a forum group
            line = FORUM_LINE
        elif state is None or state.count == 0:
            line = MARKED_UNREAD_LINE if state is not None and state.marked_unread else NO_UNREAD
        elif start is not None and state.last_date is not None and state.last_date < start:
            line = NOTHING_IN_PERIOD
        if line is not None:
            entries.append(CatchupEntry(chat, line=line, topic_note=note))
            continue
        if (
            requests >= MAX_CATCHUP_READS
            or clock() - began - (waiter.waited - waited_at_start) >= CATCHUP_BUDGET
        ):
            return tuple(entries), chats[position:], gone, None
        mark = (state.inbox_read_max if state is not None else None) or 0
        requests += 1
        try:
            page = await waiter.call(
                functools.partial(
                    ctx.client.read_messages,
                    readable,
                    limit=per_chat,
                    before=None,
                    since=start,
                    after=mark,
                )
            )
        except LongWait as exc:
            if not any_read:
                raise  # before the first chat: the usual wait text
            return tuple(entries), chats[position:], gone, exc.time_text
        except TgError as exc:
            if type(exc) is not TgError or exc.error_name not in _GONE_ERRORS:
                raise
            gone += 1  # a retry can never cover it
            continue
        any_read = True
        messages = _hidden_page(ctx, chat.chat_id, page).messages
        if not messages:
            line = NOTHING_TO_SHOW if start is None else NOTHING_IN_PERIOD
        entries.append(CatchupEntry(chat, messages, page.more, line))
    return tuple(entries), (), gone, None


# --- The answer (functional 2.3, 2.4) ---------------------------------------------------------


def _head(entry: CatchupEntry, defaults: NotifyDefaults, forum: ForumUnread | None) -> str:
    chat = entry.chat
    state = chat.unread
    count = 0 if state is None else state.count
    mentions = 0 if state is None else state.mentions
    line = (
        f"In: {chat_name(chat)} (chat {chat.chat_id}), {chat.kind}, "
        f"{unread_text(count, forum)}, mentions {mentions}"
    )
    if is_muted(chat, defaults):
        line += ", muted"
    if chat.archived:
        line += ", archived"
    if entry.topic_note:
        line += f"  {errors.TOPIC_COUNT_NOTE}"
    return line


def _entry_text(
    entry: CatchupEntry,
    defaults: NotifyDefaults,
    forum: ForumUnread | None,
    shown: int | None = None,
) -> str:
    """One chat's part; `shown` cuts the messages at a whole block (the answer cap)."""
    head = _head(entry, defaults, forum)
    if entry.line is not None:
        return f"{head}\n{entry.line}"
    messages = entry.messages[:shown]
    blocks = "\n\n".join(message_block(message, max_text=CATCHUP_TEXT) for message in messages)
    text = f"{head}\n{blocks}"
    if entry.more or len(messages) < len(entry.messages):
        state = entry.chat.unread
        mark = (state.inbox_read_max if state is not None else None) or 0
        text += f"\n{older_unread_line(messages[-1].id, mark)}"
    return text


def _closing(result: CatchupResult, numbers: Sequence[int], *, wait: bool) -> list[str]:
    """The last lines; `numbers`: the chats not shown, for the next part."""
    lines: list[str] = []
    if wait and result.wait_stop is not None:
        lines.append(wait_stop_line(result.wait_stop))
    if numbers:
        lines.append(not_covered_line(len(numbers)))
        lines.append(next_part_line(result.per_chat, numbers[:MAX_CHAT_NUMBERS], result.start))
        if len(numbers) > MAX_CHAT_NUMBERS:
            lines.append(more_after_line(len(numbers) - MAX_CHAT_NUMBERS))
    if result.gone:
        lines.append(could_not_read_line(result.gone))
    if result.more_matches:
        lines.append(errors.more_chats_match(result.more_matches))
    if result.muted_left_out:
        lines.append(errors.muted_left_out(result.muted_left_out))
    return lines


def unread_messages_answer(result: CatchupResult) -> Answer:
    """Header, one part per chat, then the closing lines, within MAX_ANSWER; a chat is never
    split between parts and only the first one can be cut. `shown` counts message blocks."""
    if result.empty is not None:
        return Answer(result.empty, 0)
    everything = [*(e.chat.chat_id for e in result.entries), *result.left]
    widest = sorted(everything, key=lambda n: len(str(n)), reverse=True)
    reserve = _CLOSING_MARGIN + sum(len(x) + 1 for x in _closing(result, widest, wait=True))
    parts = [header()]
    size = len(parts[0])
    shown = shown_messages = 0
    for entry in result.entries:
        text = _entry_text(entry, result.defaults, result.forums.get(entry.chat.chat_id))
        messages = len(entry.messages)
        if size + 2 + len(text) + reserve > MAX_ANSWER:
            if shown:
                break
            while messages > 1 and size + 2 + len(text) + reserve > MAX_ANSWER:
                messages -= 1
                text = _entry_text(
                    entry, result.defaults, result.forums.get(entry.chat.chat_id), shown=messages
                )
        parts.append(text)
        size += 2 + len(text)
        shown += 1
        shown_messages += messages
    closing = _closing(result, everything[shown:], wait=shown > 0)
    if not shown:  # no Telegram text, so no header
        return Answer("\n".join(closing), 0)
    if closing:
        parts.append("\n".join(closing))
    return Answer("\n\n".join(parts), shown_messages)
