"""The most viewed posts of a channel over a period (spec 061, technical spec 4).

Only the history requests that `read_period` already sends. The view counts come with each
message; `getMessagesViews` is never used.
"""

import datetime
import functools
from dataclasses import dataclass
from pathlib import Path

from tg_reader import errors
from tg_reader.errors import InvalidInput
from tg_reader.service import (
    DEFAULT_READ_DAYS,
    PAGE_SIZE,
    ChatListCache,
    ChatNote,
    ClientFactory,
    _reader_call,
    _whole_count,
    call_context,
    current,
    hide_excluded_names,
    parse_range,
    resolve_chat,
)
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

MAX_POSTS = 20
# 30 requests stay below the point (request 31) where `people_counts` begins to pause.
MAX_CHUNKS = 30


@dataclass(frozen=True)
class TopResult:
    """The chosen posts, most views first. `compared`: all posts with a view count. `more_from`:
    the time of the last message looked at, set when the limit stopped before the period's end."""

    chat: ChatInfo
    start: datetime.datetime
    end: datetime.datetime
    posts: tuple[MessageInfo, ...]
    compared: int
    any_message: bool  # False: the period holds no message at all
    more_from: datetime.datetime | None = None


def _counts(message: MessageInfo) -> bool:
    return not message.service and message.views is not None


def _as_posts(messages: list[MessageInfo]) -> list[MessageInfo]:
    """One message for each post: an album is its item with text, else its first item."""
    posts: dict[tuple[str, int], MessageInfo] = {}
    for message in messages:  # oldest first
        key = ("album", message.album) if message.album is not None else ("one", message.id)
        shown = posts.get(key)
        if shown is None or (not shown.text.strip() and message.text.strip()):
            posts[key] = message
    return list(posts.values())


async def most_viewed(
    chat: str | int,
    days: int | float | None,
    since: str | None,
    until: str | None,
    after_message: int | None,
    wanted: int | float,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
    now: datetime.datetime | None = None,
) -> TopResult:
    """The `wanted` posts with the most views of a channel that may be read. The inputs are
    checked before any connection. A wait that is too long gives the wait text and no part."""
    count = _whole_count(wanted, 1, MAX_POSTS, errors.ASK_POSTS)
    if after_message is not None:
        raise InvalidInput(errors.MOST_VIEWED_OR_AFTER)
    start, end = parse_range(
        days, since, until, now or datetime.datetime.now(datetime.UTC), DEFAULT_READ_DAYS
    )
    async with call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await resolve_chat(ctx, waiter, chat)
        if note is not None:
            note.chat = target.chat_id
        ctx = current(ctx)
        readable = ctx.access.check(target)
        if target.kind is not ChatKind.CHANNEL:
            raise InvalidInput(errors.ONLY_CHANNEL_POSTS)
        first = await _reader_call(
            chat, waiter, lambda: ctx.client.first_in_period(readable, start=start)
        )
        found: list[MessageInfo] = []
        more_from = None
        any_message = False
        if first is not None:
            cursor, last = first - 1, start
            for _ in range(MAX_CHUNKS):
                chunk = await _reader_call(
                    chat,
                    waiter,
                    functools.partial(
                        ctx.client.messages_after, readable, after=cursor, limit=PAGE_SIZE
                    ),
                )
                inside = [m for m in chunk.messages if m.date < end]
                any_message = any_message or any(readable.allows(m) for m in inside)
                found.extend(
                    m
                    for m in inside
                    if not m.service and m.views is not None and readable.allows(m)
                )
                if chunk.end or not chunk.messages or len(inside) < len(chunk.messages):
                    break
                cursor, last = chunk.messages[-1].id, chunk.messages[-1].date
            else:
                more_from = last
        posts = _as_posts(found)
        chosen = sorted(posts, key=lambda m: (m.views or 0, m.id), reverse=True)[:count]
        by_number = {c.chat_id: c for c in ctx.chats}
        shown = hide_excluded_names(ctx.access, by_number, target.chat_id, chosen)
    return TopResult(target, start, end, shown, len(posts), any_message, more_from)
