"""`list_chats` (spec 060): the owner's chats without a name, newest last message first.

It reads the chat list and the notification defaults and nothing else. Excluded and closed chats
leave first, so no line and no number can show that they exist.
"""

import datetime
import re
from dataclasses import dataclass, field
from pathlib import Path

from tg_reader import errors
from tg_reader.errors import InvalidInput
from tg_reader.formatting import MAX_ANSWER, Answer, draft_block, header, overview_line
from tg_reader.service import (
    MAX_UNREAD_LIMIT,
    SEARCH_CHAT_TYPES,
    ChatListCache,
    ClientFactory,
    call_context,
    draft_message,
    is_muted,
    shown_draft,
)
from tg_reader.telegram.models import ChatInfo, MessageInfo, NotifyDefaults
from tg_reader.waits import FloodWaiter

MAX_LIST_LIMIT = MAX_UNREAD_LIMIT
_POSITION = re.compile(r"([0-9]{1,10})\.(-?[0-9]{1,20})\.([0-9]{1,10})")


@dataclass(frozen=True)
class ListPosition:
    """Where the next part starts: the last shown chat in the order, and the time of the newest
    message when the first part was made. Whole seconds; `last` 0 means "no last message".
    Nothing is stored: a made-up value is only another position."""

    last: int
    chat_id: int
    first: int

    def text(self) -> str:
        return f"{self.last}.{self.chat_id}.{self.first}"


def parse_position(text: str) -> ListPosition | None:
    found = _POSITION.fullmatch(text)
    return None if found is None else ListPosition(int(found[1]), int(found[2]), int(found[3]))


def _seconds(chat: ChatInfo) -> int:
    last = None if chat.unread is None else chat.unread.last_date
    return 0 if last is None else int(last.timestamp())


def _key(seconds: int, chat_id: int) -> tuple[bool, int, int]:
    """Newest first, no message last, equal times by chat number: the same order as
    `_unanswered_order`, in a form that a position can repeat exactly."""
    return (seconds == 0, -seconds, chat_id)


@dataclass(frozen=True)
class ListQuery:
    limit: int
    chat_type: str | None
    position: ListPosition | None


@dataclass(frozen=True)
class ListResult:
    chats: tuple[ChatInfo, ...]
    more: int  # chats that pass the filters and are not in `chats`
    defaults: NotifyDefaults
    topic_notes: frozenset[int]  # chats whose count may include an excluded topic
    filtered: bool  # any filter was given
    first: int  # seconds of the newest message when the first part was made
    position: ListPosition | None  # of a later part
    moved: int = 0  # later part: chats with a message after `first`
    drafted: frozenset[int] = frozenset()  # chats of `chats` with a draft that may be shown
    # Only with `draft_text`: chat number -> when it was typed and the draft as a message.
    drafts: dict[int, tuple[datetime.datetime | None, MessageInfo]] = field(
        default_factory=dict, repr=False
    )


def validate_list(limit: int, chat_type: str | None, next_part: str | None) -> ListQuery:
    """The inputs, checked before any connection; `limit` above 100 is read as 100."""
    if limit < 1:
        raise InvalidInput(errors.ASK_FOR_ONE_CHAT)
    if chat_type is not None and chat_type not in SEARCH_CHAT_TYPES:
        raise InvalidInput(errors.BAD_CHAT_TYPE)
    position = None if next_part is None else parse_position(next_part)
    if next_part is not None and position is None:
        raise InvalidInput(errors.BAD_NEXT_PART)
    return ListQuery(min(limit, MAX_LIST_LIMIT), chat_type, position)


async def list_chats(
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    *,
    chat_type: str | None = None,
    archived: bool | None = None,
    muted: bool | None = None,
    only_drafts: bool = False,
    draft_text: bool = False,
    next_part: str | None = None,
) -> ListResult:
    query = validate_list(limit, chat_type, next_part)
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        defaults = await waiter.call(ctx.client.notify_defaults)
        pool = ctx.access.filter(ctx.chats)
        with_draft = {c.chat_id: d for c in pool if (d := shown_draft(ctx.access, c))}
    kinds = None if query.chat_type is None else SEARCH_CHAT_TYPES[query.chat_type]
    found = sorted(
        (
            chat
            for chat in pool
            if (kinds is None or chat.kind in kinds)
            and (archived is None or chat.archived is archived)
            and (muted is None or is_muted(chat, defaults) is muted)
            and (not only_drafts or chat.chat_id in with_draft)
        ),
        key=lambda chat: _key(_seconds(chat), chat.chat_id),
    )
    position, moved = query.position, 0
    if position is None:
        first = max((_seconds(chat) for chat in pool), default=0)
    else:
        first = position.first
        moved = sum(1 for chat in found if _seconds(chat) > first)
        after = _key(position.last, position.chat_id)
        found = [chat for chat in found if _key(_seconds(chat), chat.chat_id) > after]
    shown = tuple(found[: query.limit])
    notes = frozenset(c.chat_id for c in shown if ctx.access.excluded_topics(c))
    filtered = only_drafts or any(value is not None for value in (chat_type, archived, muted))
    drafted = frozenset(c.chat_id for c in shown if c.chat_id in with_draft)
    drafts = {}
    if draft_text:
        by_number = {chat.chat_id: chat for chat in ctx.chats}
        for number in drafted:
            draft = with_draft[number]
            drafts[number] = (draft.date, draft_message(ctx.access, by_number, number, draft))
    return ListResult(
        shown,
        len(found) - len(shown),
        defaults,
        notes,
        filtered,
        first,
        position,
        moved,
        drafted,
        drafts,
    )


def _clock(seconds: int) -> str:
    moment = datetime.datetime.fromtimestamp(seconds, datetime.UTC)
    return f"{moment.astimezone():%Y-%m-%d %H:%M}"


def _later_lines(result: ListResult) -> list[str]:
    """The closing lines of a later part: the chats that moved up, and where it went on."""
    position = result.position
    if position is None:
        return []
    since = _clock(result.first) if result.first else None  # 0: no chat had a message
    moved = [errors.list_moved(result.moved, since)] if result.moved else []
    return [*moved, errors.list_went_on(_clock(position.last) if position.last else None)]


def _fit(entries: list[str], reserve: int) -> int:
    """How many whole entries fit in the answer; always the first one."""
    size = len(header())
    for shown, entry in enumerate(entries):
        if shown and size + 1 + len(entry) + reserve > MAX_ANSWER:
            return shown
        size += 1 + len(entry)
    return len(entries)


def _chat_entry(chat: ChatInfo, result: ListResult) -> str:
    """The line of one chat and, under it, the lines of its draft when they were asked for."""
    line = overview_line(
        chat,
        result.defaults,
        show_zero=True,
        topic_note=chat.chat_id in result.topic_notes,
        draft=chat.chat_id in result.drafted,
    )
    found = result.drafts.get(chat.chat_id)
    return line if found is None else f"{line}\n{draft_block(found[1], found[0])}"


def list_chats_answer(result: ListResult) -> Answer:
    """Header, one `folder_chats` line per chat and the closing lines, or the text for nothing
    to show without the header."""
    later = _later_lines(result)
    if not result.chats:
        if result.position is not None:
            empty = errors.NO_MORE_CHATS
        else:
            empty = errors.NO_CHATS_WITH_FILTERS if result.filtered else errors.NO_CHATS
        return Answer("\n".join([empty, *later]), 0)
    entries = [_chat_entry(chat, result) for chat in result.chats]
    longest = ListPosition(10**10 - 1, -(10**20 - 1), 10**10 - 1).text()
    closing = [errors.more_list_chats(result.more + len(entries), longest), *later]
    shown = _fit(entries, sum(1 + len(line) for line in closing))
    lines = [header(), *entries[:shown]]
    left = result.more + len(entries) - shown
    if left:
        last = result.chats[shown - 1]
        value = ListPosition(_seconds(last), last.chat_id, result.first).text()
        lines.append(errors.more_list_chats(left, value))
    return Answer("\n".join([*lines, *later]), shown)
