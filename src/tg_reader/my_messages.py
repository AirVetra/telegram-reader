"""What did I write and promise: `my_messages` (spec 059).

The owner's own messages of a period, chat by chat, in short lines. One search or history
request for each active chat, of the kinds `search_chat` sends; nothing is stored or marked
as read. The reader does not decide what a promise is.
"""

import datetime
import functools
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import errors
from tg_reader.digest import could_not_read_line, not_covered_line
from tg_reader.errors import (
    InvalidInput,
    LongWait,
    NotAnswering,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.formatting import MAX_ANSWER, Answer, chat_name, header, moment_text, short_line
from tg_reader.service import (
    MAX_NAMED_FORUMS,
    TELEGRAM_SERVICE_USER,
    ChatListCache,
    ClientFactory,
    Context,
    _end_of_words_page,
    _folder_members,
    _hidden_page,
    _pick_folder,
    call_context,
    label_topics,
    parse_period,
)
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo, MessagePage
from tg_reader.waits import FloodWaiter

DEFAULT_HOURS = 7 * 24
MAX_DAYS = 31
MAX_HOURS = MAX_DAYS * 24
MAX_CHATS = 30  # chats read in one call
BUDGET = 60.0  # seconds; Telegram's waits are not counted
PER_CHAT = 100  # messages of the owner shown for one chat
SCAN_LIMIT = 1000  # messages looked at in one chat
MAX_CHAT_NUMBERS = 100
_CLOSING_MARGIN = 30

BAD_HOURS = "Ask for between 1 and 744 hours."
PERIOD_TOO_LONG = "Ask for a period of at most 31 days."
BAD_CHAT_TYPE = "The type of chat must be people or groups."
CHATS_WITH_FILTER = "Use chats without chat_type and folder."
ASK_FOR_CHAT_NUMBERS = "Ask for between 1 and 100 chat numbers."
NO_CHATS_FOUND = "No chats found for these numbers."
NOTHING_WRITTEN = "You wrote no messages in this period."
NOTHING_LOOKED_AT = "No message from you in the chats looked at."
CONNECTION_LOST = "The connection to Telegram was lost, so the answer stops here."
OLDER_NOT_SHOWN = "Older messages of yours in this period are not shown"
OLDER_MAY_EXIST = "Older messages of yours in this period may exist"
ONLY_IN_PART = "This chat was searched only in part."

_KINDS = {
    "people": frozenset({ChatKind.PERSON}),
    "groups": frozenset({ChatKind.GROUP, ChatKind.SUPERGROUP}),
}


@dataclass(frozen=True)
class Query:
    start: datetime.datetime
    kinds: frozenset[ChatKind]
    folder: str | None
    chats: tuple[int, ...] | None


@dataclass(frozen=True)
class Entry:
    """One chat: the owner's messages, newest first. `more`: older ones of the period may
    exist, before `before`; `searched_to`: the chat was searched only back to that moment;
    `same_second`: more messages of that second exist than are shown; `hidden_topics`: a
    topic of this chat is excluded."""

    chat: ChatInfo
    messages: tuple[MessageInfo, ...]
    more: bool = False
    before: datetime.datetime | None = None
    searched_to: datetime.datetime | None = None
    same_second: datetime.datetime | None = None
    hidden_topics: bool = False


@dataclass(frozen=True)
class MyResult:
    """`silent`: chats looked at with no message of the owner. `left`: numbers of the chats
    not read. `gone`: chats Telegram refused. `searchable`: `search_chat` takes the owner as
    sender (it needs the Saved Messages chat). `empty`: the whole answer."""

    start: datetime.datetime
    owner: int = 0
    entries: tuple[Entry, ...] = ()
    silent: int = 0
    left: tuple[int, ...] = ()
    gone: int = 0
    wait_stop: str | None = None
    lost: bool = False
    searchable: bool = False
    empty: str | None = None


def validate_my_messages(
    since_hours: int | None,
    since: str | None,
    chat_type: str | None,
    folder: str | None,
    chats: Sequence[int] | None,
    now: datetime.datetime,
) -> Query:
    """Every input, before any connection."""
    if since_hours is not None and since is not None:
        raise InvalidInput(errors.BOTH_PERIOD_ARGUMENTS)
    if since_hours is not None and since_hours < 1:
        raise InvalidInput(BAD_HOURS)
    if since_hours is not None and since_hours > MAX_HOURS:
        raise InvalidInput(PERIOD_TOO_LONG)
    start = parse_period(since_hours, since, now)
    if start is None:
        start = now - datetime.timedelta(hours=DEFAULT_HOURS)
    elif since is not None:
        # By date: the `since` of a next part is up to 31 days and some minutes old.
        # One day more for a next part: midnight may have passed since the first one.
        days = MAX_DAYS if chats is None else MAX_DAYS + 1
        first = (now - datetime.timedelta(days=days)).astimezone().date()
        if start.astimezone().date() < first:
            raise InvalidInput(PERIOD_TOO_LONG)
    if chat_type is not None and chat_type not in _KINDS:
        raise InvalidInput(BAD_CHAT_TYPE)
    if chats is not None:
        if chat_type is not None or folder is not None:
            raise InvalidInput(CHATS_WITH_FILTER)
        if not 1 <= len(chats) <= MAX_CHAT_NUMBERS:
            raise InvalidInput(ASK_FOR_CHAT_NUMBERS)
    kinds = _KINDS["people"] | _KINDS["groups"] if chat_type is None else _KINDS[chat_type]
    return Query(start, kinds, folder, None if chats is None else tuple(dict.fromkeys(chats)))


def _last_date(chat: ChatInfo) -> datetime.datetime | None:
    return None if chat.unread is None else chat.unread.last_date


def _order(chat: ChatInfo) -> tuple[bool, bool, float, int]:
    """People first, then groups; the newest last message first."""
    last = _last_date(chat)
    newest = 0.0 if last is None else -last.timestamp()
    return chat.kind != ChatKind.PERSON, last is None, newest, chat.chat_id


async def _choose(ctx: Context, waiter: FloodWaiter, query: Query) -> list[ChatInfo] | None:
    """The chats to search, in order; `None` when `chats` names no chat of these."""
    rule = None if query.folder is None else _pick_folder(ctx, query.folder)
    pool = ctx.access.filter(ctx.chats)  # first, so an excluded chat is in no number
    if rule is not None:
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = _folder_members(rule, pool, defaults)
    fits = [
        chat
        for chat in pool
        if chat.kind in query.kinds and not chat.deleted and chat.chat_id != TELEGRAM_SERVICE_USER
    ]
    if query.chats is None:
        fits.sort(key=_order)
    else:
        by_number = {chat.chat_id: chat for chat in fits}
        fits = [by_number[n] for n in query.chats if n in by_number]
        if not fits:
            return None
    # Without a read state the date is not known, so the chat counts as active. A read state
    # without a date is a chat that holds no message.
    return [
        c
        for c in fits
        if c.unread is None or ((last := _last_date(c)) is not None and last >= query.start)
    ]


async def my_messages(
    since_hours: int | None,
    since: str | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    *,
    chat_type: str | None = None,
    folder: str | None = None,
    chats: Sequence[int] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> MyResult:
    """The owner's own messages of the period in people's chats and groups (spec 059)."""
    now = now or datetime.datetime.now(datetime.UTC)
    query = validate_my_messages(since_hours, since, chat_type, folder, chats, now)
    async with call_context(
        client_factory, waiter, exclusion_path, cache, read_folders=folder is not None
    ) as ctx:
        try:
            selected = await _choose(ctx, waiter, query)
            if selected is None:
                return MyResult(query.start, empty=NO_CHATS_FOUND)
            result = await _search(ctx, waiter, query, selected, clock)
            return await _with_topics(ctx, waiter, result)
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc


async def _search(
    ctx: Context,
    waiter: FloodWaiter,
    query: Query,
    chats: list[ChatInfo],
    clock: Callable[[], float],
) -> MyResult:
    """One search per chat, one after the other, until the chats, the cap or the time end."""
    owner = ctx.me.user_id
    began = clock()
    waited_at_start = waiter.waited

    def should_stop() -> bool:
        return clock() - began - (waiter.waited - waited_at_start) >= BUDGET

    entries: list[Entry] = []
    silent = gone = requests = read = 0
    left: list[ChatInfo] = []
    wait_stop: str | None = None
    lost = False
    for position, chat in enumerate(chats):
        readable = ctx.access.try_check(chat)
        if readable is None:  # excluded or closed: in no entry and in no number
            continue
        if requests >= MAX_CHATS or (requests and should_stop()):
            left = chats[position:]
            break
        requests += 1
        try:
            page = await waiter.call(
                functools.partial(
                    ctx.client.search_messages,
                    readable,
                    words=None,
                    limit=PER_CHAT,
                    sender=owner,
                    since=query.start,
                    before=None,
                    should_stop=should_stop,
                    scan_limit=SCAN_LIMIT,
                )
            )
        except LongWait as exc:
            if not read:
                raise  # before the first chat: the usual wait text
            wait_stop, left = exc.time_text, chats[position:]
            break
        except NotAnswering:  # this chat fails every time: it must not block the next ones
            gone += 1
            continue
        except Offline:
            if not read:
                raise
            lost, left = True, chats[position:]
            break
        except TgError as exc:
            if type(exc) is not TgError:
                raise
            gone += 1
            continue
        read += 1
        page = _end_of_words_page(_hidden_page(ctx, chat.chat_id, page))
        messages = tuple(m for m in page.messages if not m.service)
        if not messages and not page.more:
            silent += 1
            continue
        before = page.scanned_until or (page.messages[-1].date if page.more else None)
        entries.append(
            Entry(
                chat,
                messages,
                page.more,
                before,
                page.scanned_until,
                page.not_shown_at,
                bool(readable.skip_topics),
            )
        )
    searchable = any(
        c.kind == ChatKind.SAVED_MESSAGES and c.chat_id == owner
        for c in ctx.access.filter(ctx.chats)
    )
    return MyResult(
        query.start,
        owner,
        tuple(entries),
        silent,
        tuple(c.chat_id for c in left),
        gone,
        wait_stop,
        lost,
        searchable,
    )


async def _with_topics(ctx: Context, waiter: FloodWaiter, result: MyResult) -> MyResult:
    """Topic labels of forum groups; names for the first ones only, and none after a wait or
    a lost connection."""
    named = result.wait_stop is None and not result.lost
    forums = 0
    entries: list[Entry] = []
    for entry in result.entries:
        if entry.chat.forum and entry.messages:
            label = functools.partial(label_topics, ctx, waiter, entry.chat, entry.messages)
            try:
                messages = await label(named=named and forums < MAX_NAMED_FORUMS)
            except Offline:
                named = False
                messages = await label(named=False)
            forums += 1
            entry = replace(entry, messages=messages)
        entries.append(entry)
    return replace(result, entries=tuple(entries))


# --- The answer (functional 3.3, 3.4) ---------------------------------------------------------


def _older_lines(result: MyResult, entry: Entry) -> list[str]:
    lines: list[str] = []
    if entry.same_second is not None:
        lines.append(
            f"More messages of yours sent at {moment_text(entry.same_second)} are not shown."
        )
    if not entry.more or entry.before is None:
        return lines
    return [*lines, _way_on(result, entry, entry.before)]


def _way_on(result: MyResult, entry: Entry, before: datetime.datetime) -> str:
    """How to read the older messages. After a stop before the end of the search it is not
    known that there are any. In a chat with an excluded topic the moment of such a stop can
    be that of a hidden message, so it is not named; `read_messages` needs no moment."""
    stopped = entry.searched_to is not None
    hidden = stopped and entry.hidden_topics
    head = OLDER_MAY_EXIST if stopped else OLDER_NOT_SHOWN
    if result.searchable and not hidden:
        how = (
            f"search_chat with chat {entry.chat.chat_id}, sender {result.owner}, since "
            f"{result.start.isoformat()} and before {moment_text(before)} shows them."
        )
    elif entry.messages:
        how = (
            f"read_messages of chat {entry.chat.chat_id} with before_message "
            f"{entry.messages[-1].id} shows older messages."
        )
    else:
        how = (
            f"read_messages of chat {entry.chat.chat_id} shows its newest messages and how to "
            "go back."
        )
    if hidden:
        return f"{ONLY_IN_PART} {head}; {how}"
    if entry.searched_to is not None:
        return f"Searched only back to {moment_text(entry.searched_to)}. {head}; {how}"
    return f"{head}; {how}"


def _cut(entry: Entry, shown: int) -> Entry:
    """`entry` with its newest `shown` messages; a second the cut would split goes whole to
    the older part."""
    second = entry.messages[shown - 1].date.replace(microsecond=0)
    split = entry.messages[shown].date.replace(microsecond=0) == second
    page = _end_of_words_page(
        MessagePage(entry.messages[:shown], True, not_shown_at=second if split else None)
    )
    return Entry(
        entry.chat,
        page.messages,
        True,
        page.messages[-1].date,
        same_second=page.not_shown_at,
        hidden_topics=entry.hidden_topics,
    )


def _entry_text(result: MyResult, entry: Entry) -> str:
    head = (
        f"In: {chat_name(entry.chat)} (chat {entry.chat.chat_id}), {entry.chat.kind}, "
        f"your messages: {len(entry.messages)}"
    )
    lines = [short_line(message) for message in entry.messages]
    return "\n".join([head, *lines, *_older_lines(result, entry)])


def _closing(result: MyResult, numbers: Sequence[int]) -> list[str]:
    """The last lines; `numbers`: the chats not shown, for the next part."""
    lines: list[str] = []
    if result.wait_stop is not None:
        lines.append(
            f"Telegram asked the reader to wait {result.wait_stop}, so the answer stops here."
        )
    if result.lost:
        lines.append(CONNECTION_LOST)
    if numbers:
        listed = ", ".join(str(n) for n in numbers[:MAX_CHAT_NUMBERS])
        lines.append(not_covered_line(len(numbers)))
        lines.append(
            f"Ask again with since {result.start.isoformat()} and chats [{listed}] "
            "for the next part."
        )
        if len(numbers) > MAX_CHAT_NUMBERS:
            lines.append(
                f"{len(numbers) - MAX_CHAT_NUMBERS} more active chats after these; ask for a "
                "shorter period, one type of chat or one folder."
            )
    if result.gone:
        lines.append(could_not_read_line(result.gone))
    if result.silent:
        lines.append(f"Active chats with no message from you: {result.silent}.")
    return lines


def my_messages_answer(result: MyResult) -> Answer:
    """Header, one entry per chat, then the closing lines, within MAX_ANSWER; a chat is never
    split between parts and only the first one can be cut. `shown` counts message lines."""
    if result.empty is not None:
        return Answer(result.empty, 0)
    if not result.entries:  # no Telegram text, so no header
        first = NOTHING_LOOKED_AT if result.left or result.gone else NOTHING_WRITTEN
        return Answer("\n".join([first, *_closing(result, result.left)]), 0)
    everything = [*(e.chat.chat_id for e in result.entries), *result.left]
    widest = sorted(everything, key=lambda n: len(str(n)), reverse=True)
    reserve = _CLOSING_MARGIN + sum(len(line) + 1 for line in _closing(result, widest))
    since = result.start.astimezone().strftime("%Y-%m-%d %H:%M")
    parts = [f"{header()}\nYour messages since {since}."]
    size = len(parts[0])
    shown = shown_messages = 0
    for entry in result.entries:
        text = _entry_text(result, entry)
        if size + 2 + len(text) + reserve > MAX_ANSWER:
            if shown:
                break
            count = len(entry.messages)
            cut = entry
            while count > 1 and size + 2 + len(text) + reserve > MAX_ANSWER:
                count -= 1
                cut = _cut(entry, count)
                text = _entry_text(result, cut)
            entry = cut
        parts.append(text)
        size += 2 + len(text)
        shown += 1
        shown_messages += len(entry.messages)
    closing = _closing(result, everything[shown:])
    if closing:
        parts.append("\n".join(closing))
    return Answer("\n\n".join(parts), shown_messages)
