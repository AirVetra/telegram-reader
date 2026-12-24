"""The unread number of a forum group, summed from its topics (spec 039).

Telegram's counter of a forum group as a whole can stay high when every topic is read. For
the forum groups of an `unread_chats` answer the reader asks for the topic list (the request
of `list_topics`) and adds up the counters of the topics. Both numbers are shown when they
differ, and a group is never left out because of them.
"""

import functools
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from tg_reader import secrets_store
from tg_reader.errors import LongWait, Offline, SessionEnded, SignInInvalid, TgError
from tg_reader.telegram.models import ChatInfo, TopicInfo, TopicsCursor
from tg_reader.waits import FloodWaiter

if TYPE_CHECKING:
    from tg_reader.service import Context

# One answer asks about at most 10 forum groups, at most 2 pages of 100 topics each: at most
# 20 extra requests. The groups listed first in the answer are checked first.
MAX_FORUM_GROUPS = 10
MAX_FORUM_PAGES = 2
# No new topic request starts later than this many seconds after the step began; the waits
# Telegram asks for do not count.
FORUM_BUDGET = 20.0
# The words of Telethon's `ValueError` when its own retries of a server error are used up.
_GAVE_UP = "Request was unsuccessful"

_log = logging.getLogger(__name__)


class _GaveUp(Exception):
    """Telethon gave up on a topic request after its retries."""


class _OutOfTime(Exception):
    """The time for topic requests is used."""


class Gap(StrEnum):
    """Why the topics of a group gave no number; the words shown in its line."""

    NOT_CHECKED = "topics not checked"
    TOO_MANY = "the group has more topics than are checked"
    UNAVAILABLE = "topic counts not available"


@dataclass(frozen=True, slots=True)
class ForumUnread:
    """`topics`: the sum of the unread counters of the topics, or `None` with the `gap`."""

    topics: int | None
    gap: Gap | None = None


def unread_text(count: int, forum: ForumUnread | None) -> str:
    """The "unread …" words of a chat whose chat counter is `count`."""
    whole = "Telegram's counter for the whole group"
    if forum is None:
        return f"unread {count}"
    if forum.topics is None:
        return f"unread {count} ({whole}; {forum.gap})"
    if forum.topics == count:
        return f"unread {count}"
    return f"unread in topics: {forum.topics} ({whole}: {count})"


async def forum_unread(
    ctx: "Context",
    waiter: FloodWaiter,
    chats: Iterable[ChatInfo],
    *,
    stopped: bool = False,
    clock: Callable[[], float] = time.monotonic,
) -> dict[int, ForumUnread]:
    """By chat number, for each forum group of `chats` with a chat counter above 0. `chats`
    must have passed the access filter. A long wait or a lost connection ends the requests
    for the groups that are left; it never fails the answer. With `stopped` (a long wait before
    this step) nothing is asked. After `FORUM_BUDGET` seconds no new request starts."""
    began = clock()
    waited_at_start = waiter.waited

    def out_of_time() -> bool:
        return clock() - began - (waiter.waited - waited_at_start) >= FORUM_BUDGET

    out = False
    result: dict[int, ForumUnread] = {}
    asked = 0
    for chat in chats:
        state = chat.unread
        if not chat.forum or state is None or state.count < 1:
            continue
        # `None`: excluded topics that cannot be checked now, so the group gets no request.
        readable = ctx.access.try_check(chat)
        if readable is None or asked >= MAX_FORUM_GROUPS:
            result[chat.chat_id] = ForumUnread(None, Gap.NOT_CHECKED)
            continue
        if stopped:
            result[chat.chat_id] = ForumUnread(None, Gap.UNAVAILABLE)
            continue
        if out:
            result[chat.chat_id] = ForumUnread(None, Gap.NOT_CHECKED)
            continue
        asked += 1
        try:
            result[chat.chat_id] = await _topic_sum(
                ctx, waiter, chat.chat_id, readable.skip_topics, out_of_time
            )
        except _OutOfTime:
            out = True
            result[chat.chat_id] = ForumUnread(None, Gap.NOT_CHECKED)
        except _GaveUp:
            # Asking about the next group would cost the same retries again.
            _log.warning("topic count request given up (ValueError)")
            stopped = True
            result[chat.chat_id] = ForumUnread(None, Gap.UNAVAILABLE)
        except SessionEnded as exc:
            secrets_store.clear_session()
            raise SignInInvalid("SignInInvalid") from exc
        except (LongWait, Offline):
            stopped = True
            result[chat.chat_id] = ForumUnread(None, Gap.UNAVAILABLE)
        except TgError:
            result[chat.chat_id] = ForumUnread(None, Gap.UNAVAILABLE)
    return result


async def _topic_sum(
    ctx: "Context",
    waiter: FloodWaiter,
    chat_id: int,
    skip: frozenset[int],
    out_of_time: Callable[[], bool],
) -> ForumUnread:
    found: dict[int, TopicInfo] = {}
    cursor: TopicsCursor | None = None
    total = 0
    for _ in range(MAX_FORUM_PAGES):
        if out_of_time():
            raise _OutOfTime
        try:
            page = await waiter.call(
                functools.partial(ctx.client.forum_topics, chat_id, cursor=cursor)
            )
        except ValueError as exc:
            if not str(exc).startswith(_GAVE_UP):
                raise
            raise _GaveUp from exc
        found.update((topic.number, topic) for topic in page.topics)
        total = page.total
        cursor = page.next
        if cursor is None:
            break
    # A sum over only some of the topics would be too low, so it is not given.
    if len(found) < total:
        return ForumUnread(None, Gap.TOO_MANY if cursor is not None else Gap.UNAVAILABLE)
    counts = [topic.unread for number, topic in found.items() if number not in skip]
    if not found or any(count is None for count in counts):
        return ForumUnread(None, Gap.UNAVAILABLE)
    return ForumUnread(sum(count for count in counts if count is not None))
