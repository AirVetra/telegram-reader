"""Who waits, and what they wrote: `waiting_chats` with `per_chat` (spec 058).

Each chat of the overview shows its waiting messages: those at the end of the chat from one
side only. No new Telegram request type: the choice of chats is the overview's own, and the
messages come from `messages.getHistory` through `TelegramPort.read_messages`, one request for
each chat. Nothing is marked as read.
"""

import datetime
import functools
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from tg_reader import errors
from tg_reader.catchup import (
    ASK_FOR_CHAT_NUMBERS,
    ASK_PER_CHAT,
    CATCHUP_BUDGET,
    CATCHUP_TEXT,
    CHATS_WITHOUT_PER_CHAT,
    MAX_CATCHUP_READS,
    MAX_CHAT_NUMBERS,
    MAX_PER_CHAT,
    next_part_line,
    wait_stop_line,
)
from tg_reader.digest import _GONE_ERRORS, could_not_read_line, not_covered_line
from tg_reader.errors import (
    InvalidInput,
    LongWait,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.formatting import (
    MAX_ANSWER,
    Answer,
    _forward_line,
    clean_text,
    header,
    message_block,
    message_label,
    unanswered_line,
)
from tg_reader.names import SHORTENED
from tg_reader.service import (
    ChatListCache,
    ClientFactory,
    Context,
    UnansweredQuery,
    UnansweredResult,
    _hidden_page,
    _is_read,
    _whole_count,
    call_context,
)
from tg_reader.telegram.models import ChatInfo, MessageInfo, MessagePage, NotifyDefaults
from tg_reader.waiting import (
    WaitingLine,
    WaitingResult,
    choose_waiting,
    validate_waiting,
    waiting_them_line,
)
from tg_reader.waits import FloodWaiter

_log = logging.getLogger(__name__)

BEFORE_TEXT = 200  # characters of the one message before the waiting ones

YOU_WROTE_SINCE = "You have written since the chat list was read."
THEY_WROTE_SINCE = "They have written since the chat list was read."
LAST_DELETED = "The last message was deleted since the chat list was read."
YOU_REACTED = "You reacted to this message."
NOT_SHOWN_YET = "Not shown yet."
NOTHING_LEFT = "No messages."  # the chat was emptied after the chat list was read


def earlier_line(before: int) -> str:
    return (
        "Earlier waiting messages are not shown; read_messages of this chat with "
        f"before_message {before} shows them."
    )


def not_listed_line(count: int) -> str:
    """One line for every reason, so it never tells that a chat is excluded."""
    return f"Not listed: {count} of the given chats (no longer waiting, or not found)."


@dataclass(frozen=True)
class WaitingEntry:
    """One chat. `for_you`: the other person wrote last in the chat list. `messages`: the
    waiting ones, newest first; `earlier`: more of them exist; `before`: the message of the
    other side before them. Without messages, `line` says why."""

    chat: ChatInfo
    for_you: bool
    messages: tuple[MessageInfo, ...] = ()
    before: MessageInfo | None = None
    earlier: bool = False
    line: str | None = None


@dataclass(frozen=True)
class WordsPart:
    """The numbers of one part: chats beyond `limit`, and chats that could not be read."""

    more: int = 0
    gone: int = 0


@dataclass(frozen=True)
class WordsResult:
    """`left`: the chosen chats that were not read, in order, each with its part. `named`:
    asked with `chats`; `not_listed`: the given numbers that are in no part."""

    entries: tuple[WaitingEntry, ...]
    left: tuple[tuple[ChatInfo, bool], ...]
    you: WordsPart
    them: WordsPart
    per_chat: int
    defaults: NotifyDefaults
    now: datetime.datetime
    limited: bool = False
    named: bool = False
    not_listed: int = 0
    wait_stop: str | None = None
    lost: bool = False  # the connection was lost; `left` holds what was not read


def validate_words(per_chat: int | float, chats: Sequence[int] | None) -> int:
    """`per_chat` as an int, and the rules of `chats`. Before any connection."""
    count = _whole_count(per_chat, 0, MAX_PER_CHAT, ASK_PER_CHAT)
    if chats is not None:
        if count == 0:
            raise InvalidInput(CHATS_WITHOUT_PER_CHAT)
        if not 1 <= len(chats) <= MAX_CHAT_NUMBERS:
            raise InvalidInput(ASK_FOR_CHAT_NUMBERS)
    return count


async def waiting_words(
    per_chat: int | float,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    now: datetime.datetime | None = None,
    *,
    chats: Sequence[int] | None = None,
    since_hours: int | None = None,
    since: str | None = None,
    min_waiting_hours: int | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> WordsResult:
    """The chats of the overview, or those of `chats`, each with its waiting messages."""
    count = validate_words(per_chat, chats)
    now = now or datetime.datetime.now(datetime.UTC)
    if chats is None:
        query = validate_waiting(limit, since_hours, since, min_waiting_hours, now)
    else:  # the chats were chosen by the call before: no limit applies
        query = UnansweredQuery(MAX_CHAT_NUMBERS, None, None, False)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        try:
            defaults = await waiter.call(ctx.client.notify_defaults)
            # First of all, so an excluded chat is in no part and in no number of its own.
            pool = ctx.access.filter(ctx.chats)
            not_listed = 0
            if chats is not None:
                by_number = {chat.chat_id: chat for chat in pool}
                wanted = list(dict.fromkeys(chats))
                pool = [by_number[n] for n in wanted if n in by_number]
            for_you, for_them = choose_waiting(pool, query, now)
            if chats is not None:  # the given order, not the order of the overview
                for_you.sort(key=lambda chat: wanted.index(chat.chat_id))
                for_them.sort(key=lambda chat: wanted.index(chat.chat_id))
                not_listed = len(wanted) - len(for_you) - len(for_them)
            chosen = [(chat, True) for chat in for_you[: query.limit]]
            chosen += [(chat, False) for chat in for_them[: query.limit]]
            entries, left, gone, wait_stop, lost = await _read(ctx, waiter, chosen, count, clock)
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
    return WordsResult(
        entries,
        left,
        WordsPart(max(0, len(for_you) - query.limit), gone.count(True)),
        WordsPart(max(0, len(for_them) - query.limit), gone.count(False)),
        count,
        defaults,
        now,
        query.limited,
        chats is not None,
        not_listed,
        wait_stop,
        lost,
    )


async def _read(
    ctx: Context,
    waiter: FloodWaiter,
    chosen: list[tuple[ChatInfo, bool]],
    per_chat: int,
    clock: Callable[[], float],
) -> tuple[
    tuple[WaitingEntry, ...], tuple[tuple[ChatInfo, bool], ...], list[bool], str | None, bool
]:
    """The entries, the chats left for the next part, the part of each chat that could not be
    read, the time of a long wait and whether the connection was lost. The limits are those of
    `unread_chats` with `per_chat`."""
    entries: list[WaitingEntry] = []
    gone: list[bool] = []
    began, waited_at_start = clock(), waiter.waited
    for position, (chat, for_you) in enumerate(chosen):
        readable = ctx.access.try_check(chat)
        if readable is None:  # `chosen` is filtered already; without a token nothing is read
            continue
        worked = clock() - began - (waiter.waited - waited_at_start)
        # The first chat is always read, so every part goes further than the one before.
        if position >= MAX_CATCHUP_READS or (position and worked >= CATCHUP_BUDGET):
            return tuple(entries), tuple(chosen[position:]), gone, None, False
        try:
            page = await waiter.call(
                functools.partial(
                    ctx.client.read_messages, readable, limit=per_chat + 1, before=None, since=None
                )
            )
        except LongWait as exc:
            if not entries:
                raise  # nothing was read: the usual wait text
            return tuple(entries), tuple(chosen[position:]), gone, exc.time_text, False
        except Offline:
            if not entries:
                raise  # nothing was read: the usual connection text
            return tuple(entries), tuple(chosen[position:]), gone, None, True
        except TgError as exc:
            if type(exc) is not TgError:
                raise
            if exc.error_name not in _GONE_ERRORS:
                _log.warning("chat read failed: %s", exc.error_name)
            gone.append(for_you)
            continue
        # Hidden names and links first: no message goes on before this step.
        entries.append(_entry(chat, for_you, _hidden_page(ctx, chat.chat_id, page), per_chat))
    return tuple(entries), (), gone, None, False


def _entry(chat: ChatInfo, for_you: bool, page: MessagePage, per_chat: int) -> WaitingEntry:
    """Split a page of at most `per_chat` + 1 messages at the first one of the other side."""
    messages = page.messages
    if not messages:
        return WaitingEntry(chat, for_you, line=NOTHING_LEFT)
    run = next(
        (i for i, message in enumerate(messages) if message.out == for_you),
        len(messages),
    )
    if run == 0:
        last_id = chat.unread.last_id if chat.unread is not None else None
        if last_id is not None and messages[0].id < last_id:  # nobody wrote anything new
            return WaitingEntry(chat, for_you, line=LAST_DELETED)
        return WaitingEntry(chat, for_you, line=YOU_WROTE_SINCE if for_you else THEY_WROTE_SINCE)
    if run < len(messages):
        return WaitingEntry(chat, for_you, messages[:run], messages[run])
    earlier = run > per_chat or page.more
    return WaitingEntry(chat, for_you, messages[:per_chat], earlier=earlier)


# --- The answer (functional 3.2, 3.3) ---------------------------------------------------------


def _before_line(message: MessageInfo, for_you: bool) -> str:
    """The one message before the waiting ones, in one line. A forward says so, because its
    words are not the person's own."""
    words = " ".join(f"{message_label(message)} {clean_text(message.text)}".split())
    if len(words) > BEFORE_TEXT:
        words = words[:BEFORE_TEXT] + SHORTENED
    facts = f"#{message.id}, {message.date.astimezone():%Y-%m-%d %H:%M}"
    if message.forward:
        facts += f", {_forward_line(message.forward)}"
    return f"Before that, {'you' if for_you else 'they'} wrote ({facts}): {words}"


def _head(entry: WaitingEntry, result: WordsResult) -> str:
    """The chat's line, in the form of the overview. It is about the newest shown message, which
    can be another one than the last of the chat list (up to 60 seconds old)."""
    chat, state = entry.chat, entry.chat.unread
    read: bool | None = _is_read(chat)
    if entry.messages and state is not None:
        newest = entry.messages[0]
        if state.last_id != newest.id:
            # The list says which own messages are read, but nothing about a later one.
            newer = state.last_id is not None and newest.id > state.last_id
            state = replace(state, last_id=newest.id, last_call=None)
            read = None if newer else _is_read(replace(chat, unread=state))
        chat = replace(chat, unread=replace(state, last_date=newest.date))
    you = UnansweredResult((), 0, result.limited, result.defaults, result.now)
    if entry.for_you:
        return unanswered_line(chat, you)
    overview = WaitingResult(you, (), 0, result.limited, result.defaults, result.now)
    return waiting_them_line(WaitingLine(chat, read), overview)


def _entry_text(entry: WaitingEntry, result: WordsResult, keep: int | None = None) -> str:
    """One chat; `keep` cuts its messages at a whole one (the first chat of a full answer)."""
    lines = [_head(entry, result)]
    messages = entry.messages[:keep]
    for message in messages:
        lines.append(message_block(message, max_text=CATCHUP_TEXT))
        if entry.for_you and any(reaction.chosen for reaction in message.reactions):
            lines.append(YOU_REACTED)
    if entry.line is not None:
        lines.append(entry.line)
    elif entry.earlier or len(messages) < len(entry.messages):
        lines.append(earlier_line(messages[-1].id))
    elif entry.before is not None:
        lines.append(_before_line(entry.before, entry.for_you))
    return "\n".join(lines)


def _compose(result: WordsResult, texts: Sequence[str]) -> str:
    """The whole answer with the entries that have a text; the others go to the next part."""
    count = len(texts)
    left = [(entry.chat, entry.for_you) for entry in result.entries[count:]] + [*result.left]
    blocks: list[str] = []
    for for_you, title, part in (
        (True, errors.WAITING_FOR_YOU, result.you),
        (False, errors.WAITING_FOR_THEM, result.them),
    ):
        shown = zip(result.entries, texts, strict=False)
        body = [text for entry, text in shown if entry.for_you == for_you]
        if not body and any(side == for_you for _, side in left):
            body.append(errors.MORNING_NOT_CHECKED if result.lost else NOT_SHOWN_YET)
        if part.gone:
            body.append(could_not_read_line(part.gone))
        if not body:
            if result.named:  # a next part: "None." would be wrong for the whole overview
                continue
            body.append(errors.PART_EMPTY)
        if part.more:
            body.append(errors.more_unanswered(part.more))
        blocks += [f"{title}\n{body[0]}", *body[1:]]
    if blocks:
        blocks[0] = f"{header()}\n{blocks[0]}"
    closing: list[str] = []
    if result.wait_stop is not None:
        closing.append(wait_stop_line(result.wait_stop))
    if result.lost:
        closing.append(errors.LOST_STOP)
    if left:
        closing.append(not_covered_line(len(left)))
        closing.append(next_part_line(result.per_chat, [chat.chat_id for chat, _ in left], None))
    if result.not_listed:
        closing.append(not_listed_line(result.not_listed))
    if closing:
        blocks.append("\n".join(closing))
    return "\n\n".join(blocks)


def waiting_words_answer(result: WordsResult) -> Answer:
    """The two parts and the closing lines, within MAX_ANSWER: whole entries, and only the
    first one is cut when it alone is too long. `shown` counts the waiting messages."""
    part_facts = (result.you.gone, result.them.gone, result.not_listed)
    if not result.entries and not result.left and not any(part_facts):
        return Answer(errors.NO_WAITING_WITH_LIMITS if result.limited else errors.NO_WAITING, 0)
    texts = [_entry_text(entry, result) for entry in result.entries]
    keep = None
    text = _compose(result, texts)
    while len(text) > MAX_ANSWER and len(texts) > 1:
        texts.pop()
        text = _compose(result, texts)
    if len(text) > MAX_ANSWER and texts:
        for keep in range(len(result.entries[0].messages) - 1, 0, -1):
            text = _compose(result, [_entry_text(result.entries[0], result, keep)])
            if len(text) <= MAX_ANSWER:
                break
    shown = sum(len(entry.messages[:keep]) for entry in result.entries[: len(texts)])
    return Answer(text, shown)
