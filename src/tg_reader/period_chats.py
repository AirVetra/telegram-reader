"""Whom did I write with in a past period: `chats_in_period` (spec 076).

The chats that have a message in the period, one line each, with no message text. A chat whose
last message is older than the start is skipped; else one history search for it, of the kind
`search_chat` sends: usually one request, sometimes a second one by Telethon, and up to about ten
in a group with an excluded topic. Excluded and closed chats leave first, so nothing counts them.
The parts go by chat number, which does not change, so no chat is lost or shown twice.
"""

import datetime
import functools
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tg_reader.digest import could_not_read_line
from tg_reader.errors import (
    InvalidInput,
    LongWait,
    NotAnswering,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.formatting import MAX_ANSWER, Answer, chat_name, header
from tg_reader.names import display_name
from tg_reader.service import (
    TELEGRAM_SERVICE_USER,
    ChatListCache,
    ClientFactory,
    Context,
    call_context,
    parse_range,
)
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter

MAX_CHATS = 100  # chats asked about in one call; the time budget is the usual end
MAX_SHOWN = 150  # chat lines of one part
BUDGET = 35.0  # seconds, Telegram's waits not counted (spec 070)
LOOK = 100  # messages of one request
TOPIC_SCAN = 1000  # messages looked at in a group with an excluded topic
DEFAULT_DAYS = 7

BAD_CHAT_TYPE = "The type of chat must be people, groups or channels."
BAD_NEXT_PART = "next_part must be the value from the last line of an earlier answer."
OTHER_NEXT_PART = (
    "This next_part belongs to another period or type of chat. Ask again with the since, until, "
    "chat_type and next_part of the last answer, or without next_part."
)
NOTHING = "No chat with messages in this period."
NOTHING_YET = "No chat with messages in this period among the chats looked at in this part."
NOT_FOUND = "No message of this period was found in the chats that could be checked."
CONNECTION_LOST = "The connection to Telegram was lost, so the answer stops here."

_KINDS = {
    "people": frozenset({ChatKind.PERSON}),
    "groups": frozenset({ChatKind.GROUP, ChatKind.SUPERGROUP}),
    "channels": frozenset({ChatKind.CHANNEL}),
}
# "p", the type, the start and the end of the period, the last chat number
_PART = re.compile(r"p\.([a-z]+)\.(-?[0-9]{1,12})\.(-?[0-9]{1,12})\.(-?[0-9]{1,20})")


@dataclass(frozen=True)
class Query:
    start: datetime.datetime
    end: datetime.datetime
    chat_type: str
    after: int | None  # the last chat number of the earlier part


@dataclass(frozen=True)
class Look:
    """One chat that was handled. `newest`: a message of the period was found. `wrote`: `None`
    means not known. Without `newest`: no message, unless `unchecked` or `gone`."""

    chat: ChatInfo
    newest: datetime.datetime | None = None
    wrote: bool | None = None
    unchecked: bool = False
    gone: bool = False


@dataclass(frozen=True)
class PeriodChats:
    query: Query
    looks: tuple[Look, ...]  # in the order of the chat numbers
    left: int  # chats not handled
    wait_stop: str | None = None
    lost: bool = False


def validate(
    since: str,
    until: str | None,
    chat_type: str,
    next_part: str | None,
    now: datetime.datetime,
) -> Query:
    """Every input, before any connection."""
    start, end = parse_range(None, since, until, now, DEFAULT_DAYS)
    if chat_type not in _KINDS:
        raise InvalidInput(BAD_CHAT_TYPE)
    if next_part is None:
        return Query(start, end, chat_type, None)
    part = _PART.fullmatch(next_part)
    if part is None:
        raise InvalidInput(BAD_NEXT_PART)
    if end == now:  # `until` was not given, or not before now: the first part's end stays
        try:
            end = datetime.datetime.fromtimestamp(int(part[3]), datetime.UTC).astimezone()
        except (ValueError, OverflowError, OSError) as exc:
            raise InvalidInput(BAD_NEXT_PART) from exc
        if not start < end < now + datetime.timedelta(seconds=1):
            raise InvalidInput(OTHER_NEXT_PART)
    if (part[1], int(part[2]), int(part[3])) != _period(chat_type, start, end):
        raise InvalidInput(OTHER_NEXT_PART)
    return Query(start, end, chat_type, int(part[4]))


def _period(
    chat_type: str, start: datetime.datetime, end: datetime.datetime
) -> tuple[str, int, int]:
    """What a `next_part` value belongs to, to the second. The end is rounded up: a message
    has a whole second, so the rounded end holds the same messages."""
    return chat_type, int(start.timestamp()), math.ceil(end.timestamp())


def _candidates(ctx: Context, query: Query) -> list[ChatInfo]:
    """The chats that may have a message in the period, by chat number."""
    kinds = _KINDS[query.chat_type]
    found = []
    for chat in ctx.access.filter(ctx.chats):  # first, so an excluded chat is in no number
        if chat.kind not in kinds or chat.chat_id == TELEGRAM_SERVICE_USER:
            continue
        if query.after is not None and chat.chat_id <= query.after:
            continue
        state = chat.unread  # without a read state the date is not known
        if state is not None and (state.last_date is None or state.last_date < query.start):
            continue
        found.append(chat)
    return sorted(found, key=lambda chat: chat.chat_id)


async def _look(
    ctx: Context,
    waiter: FloodWaiter,
    query: Query,
    chats: list[ChatInfo],
    clock: Callable[[], float],
) -> PeriodChats:
    began = clock()
    waited_at_start = waiter.waited

    def should_stop() -> bool:
        return clock() - began - (waiter.waited - waited_at_start) >= BUDGET

    looks: list[Look] = []
    requests = shown = 0
    wait_stop: str | None = None
    lost = False
    for chat in chats:
        readable = ctx.access.try_check(chat)
        if readable is None:  # excluded or closed: in no line and in no number
            continue
        if shown >= MAX_SHOWN:
            break
        state = chat.unread
        # The chat list already says it: the owner's own message is the last one of the period.
        if (
            state is not None
            and state.last_date is not None
            and query.start <= state.last_date < query.end
            and state.last_out
            and not state.last_service
            and not readable.skip_topics
        ):
            looks.append(Look(chat, state.last_date, True))
            shown += 1
            continue
        if requests >= MAX_CHATS or (requests and should_stop()):
            break
        requests += 1
        cut = False

        def stop() -> bool:
            nonlocal cut
            cut = cut or should_stop()
            return cut

        try:
            page = await waiter.call(
                functools.partial(
                    ctx.client.search_messages,
                    readable,
                    words=None,
                    limit=LOOK,
                    since=query.start,
                    before=query.end,
                    # Elsewhere all 100 messages are already here: nothing to save.
                    should_stop=stop if readable.skip_topics else None,
                    scan_limit=TOPIC_SCAN if readable.skip_topics else LOOK,
                )
            )
        except LongWait as exc:
            if not looks:
                raise  # before the first chat: the usual wait text
            wait_stop = exc.time_text
            break
        except NotAnswering:  # this chat fails every time: it must not block the next ones
            looks.append(Look(chat, gone=True))
            continue
        except Offline:
            if not looks:
                raise
            lost = True
            break
        except TgError as exc:
            if type(exc) is not TgError:
                raise
            looks.append(Look(chat, gone=True))
            continue
        messages = [m for m in page.messages if not m.service]
        wrote = True if any(m.out for m in messages) else None if page.more else False
        if cut and looks and wrote is not True:
            break  # the time ended this chat: the next part asks again
        if messages:
            looks.append(Look(chat, messages[0].date, wrote))
            shown += 1
        else:
            looks.append(Look(chat, unchecked=page.more))
    left = sum(1 for c in chats if ctx.access.try_check(c) is not None) - len(looks)
    return PeriodChats(query, tuple(looks), left, wait_stop, lost)


async def chats_in_period(
    since: str,
    until: str | None,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    *,
    chat_type: str = "people",
    next_part: str | None = None,
    now: datetime.datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> PeriodChats:
    query = validate(since, until, chat_type, next_part, now or datetime.datetime.now(datetime.UTC))
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        try:
            return await _look(ctx, waiter, query, _candidates(ctx, query), clock)
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc


# --- The answer --------------------------------------------------------------------------------


def _moment(moment: datetime.datetime) -> str:
    return f"{moment.astimezone():%Y-%m-%d %H:%M}"


def _line(look: Look, newest: datetime.datetime) -> str:
    chat = look.chat
    parts = [str(chat.chat_id), str(chat.kind), chat_name(chat)]
    handle = display_name(chat.username) if chat.username else ""
    if handle:
        parts.append(f"@{handle}")
    wrote = "not checked" if look.wrote is None else "yes" if look.wrote else "no"
    parts += [f"last in period {_moment(newest)}", f"you wrote: {wrote}"]
    if chat.archived:
        parts.append("archived")
    return "  ".join(parts)


def _text(result: PeriodChats, count: int) -> tuple[str, int]:
    """The answer for the first `count` handled chats, and the number of chat lines."""
    query, looks = result.query, result.looks[:count]
    cut = count < len(result.looks)
    hits = sorted(
        ((look.newest, look) for look in looks if look.newest is not None),
        key=lambda pair: (-pair[0].timestamp(), pair[1].chat.chat_id),
    )
    left = result.left + len(result.looks) - count
    lines = []
    if hits:
        lines = [
            header(),
            f"Chats with messages from {_moment(query.start)} to before {_moment(query.end)} "
            f"({query.chat_type}).",
            *(_line(look, newest) for newest, look in hits),
        ]
    unchecked = sum(1 for look in looks if look.unchecked)
    gone = sum(1 for look in looks if look.gone)
    if not hits:
        if unchecked or gone:
            lines = [NOT_FOUND]
        else:
            lines = [NOTHING_YET if left or query.after is not None else NOTHING]
    if unchecked:
        noun = "chat" if unchecked == 1 else "chats"
        lines.append(f"Could not be fully checked: {unchecked} {noun}.")
    if gone:
        lines.append(could_not_read_line(gone))
    if result.wait_stop is not None and not cut:
        lines.append(
            f"Telegram asked the reader to wait {result.wait_stop}, so the answer stops here."
        )
    if result.lost and not cut:
        lines.append(CONNECTION_LOST)
    if left and looks:
        kind, start, end = _period(query.chat_type, query.start, query.end)
        lines.append(f"{left} more {'chat' if left == 1 else 'chats'} to look at.")
        lines.append(
            f'Ask again with chat_type "{query.chat_type}", since {query.start.isoformat()}, '
            f"until {query.end.isoformat()} and next_part "
            f'"p.{kind}.{start}.{end}.{looks[-1].chat.chat_id}" for the next part.'
        )
    return "\n".join(lines), len(hits)


def chats_in_period_answer(result: PeriodChats) -> Answer:
    """The whole answer within MAX_ANSWER. A cut drops the last chat numbers, never a part of a
    line, and the next part starts after the last one that stays."""
    count = len(result.looks)
    text, shown = _text(result, count)
    while len(text) > MAX_ANSWER and count > 1:
        count -= 1
        text, shown = _text(result, count)
    return Answer(text, shown)
