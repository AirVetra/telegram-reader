"""Telethon contract of spec 037 part A: the one request `pinned_page` sends, against a real
`TelegramClient` whose `__call__` records and answers. Nothing connects.

@spec: 037-pins-and-topic-unread
@regression
"""

import datetime
from typing import Any

import pytest
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-1000000000037, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
PEER = types.InputPeerChannel(37, 1)


class Stub(TelegramClient):  # type: ignore[misc]
    def __init__(self, answer: list[Any]) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.answer = answer
        self.requests: list[Any] = []

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(request)
        return types.messages.ChannelMessages(
            pts=1, count=len(self.answer), messages=self.answer, topics=[], chats=[], users=[]
        )


def _message(number: int) -> types.Message:
    return types.Message(
        id=number, peer_id=types.PeerChannel(37), date=T0, message=f"text {number}"
    )


async def _page(answer: list[Any], offset_id: int = 0) -> tuple[Stub, Any]:
    client = Stub(answer)
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = PEER
    readable = Access(parse("")).check(GROUP)
    return client, await reader.pinned_page(readable, offset_id=offset_id)


async def test_one_pinned_search_with_every_field_pinned() -> None:
    client, page = await _page([_message(40), _message(3)], offset_id=50)
    [request] = client.requests
    assert type(request) is functions.messages.SearchRequest
    assert type(request.filter) is types.InputMessagesFilterPinned
    assert (request.peer, request.q, request.offset_id, request.limit) == (PEER, "", 50, 100)
    assert (request.min_date, request.max_date, request.add_offset) == (None, None, 0)
    assert (request.max_id, request.min_id, request.hash) == (0, 0, 0)
    assert (request.from_id, request.top_msg_id, request.saved_peer_id) == (None, None, None)
    assert [m.id for m in page.messages] == [40, 3]
    assert page.next_offset_id is None


async def test_full_page_continues_and_an_empty_message_is_skipped() -> None:
    answer: list[Any] = [_message(n) for n in range(200, 101, -1)]
    answer.append(types.MessageEmpty(id=101, peer_id=types.PeerChannel(37)))
    _, page = await _page(answer)
    assert len(page.messages) == 99
    assert page.next_offset_id == 101


# --- Part B: the counts of `forum_topics` -----------------------------------------


def _topic(number: int, **flags: Any) -> types.ForumTopic:
    return types.ForumTopic(
        id=number,
        date=T0,
        peer=types.PeerChannel(37),
        title=f"Topic {number}",
        icon_color=0,
        top_message=number,
        read_inbox_max_id=0,
        read_outbox_max_id=0,
        unread_count=5,
        unread_mentions_count=2,
        unread_reactions_count=0,
        unread_poll_votes_count=0,
        from_id=types.PeerChannel(37),
        notify_settings=types.PeerNotifySettings(),
        **flags,
    )


async def test_counts_hidden_and_short_from_one_unchanged_request() -> None:
    class Topics(Stub):
        async def __call__(self, request: Any, *args: Any, **kwargs: Any) -> Any:
            self.requests.append(request)
            return types.messages.ForumTopics(
                count=3,
                topics=[_topic(3), _topic(2, short=True), _topic(1, hidden=True)],
                messages=[],
                chats=[],
                users=[],
                pts=1,
            )

    client = Topics([])
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = PEER
    page = await reader.forum_topics(GROUP.chat_id, cursor=None)
    assert [(t.number, t.unread, t.mentions, t.hidden) for t in page.topics] == [
        (3, 5, 2, False),
        (2, None, None, False),
        (1, 5, 2, True),
    ]
    [request] = client.requests
    assert type(request) is functions.messages.GetForumTopicsRequest
    assert (
        request.offset_date,
        request.offset_id,
        request.offset_topic,
        request.limit,
        request.q,
    ) == (
        None,
        0,
        0,
        100,
        None,
    )


@pytest.mark.parametrize(("count", "goes_on"), [(999, False), (1000, True), (1001, True)])
async def test_the_total_and_the_cursor_after_ten_topic_pages(count: int, goes_on: bool) -> None:
    """A full tenth page still gives a cursor when nothing is left: only `total` says whether
    more than 1,000 topics exist."""

    class Paged(Stub):
        async def __call__(self, request: Any, *args: Any, **kwargs: Any) -> Any:
            self.requests.append(request)
            first = request.offset_topic + 1
            return types.messages.ForumTopics(
                count=count,
                topics=[_topic(n) for n in range(first, min(first + 100, count + 1))],
                messages=[],
                chats=[],
                users=[],
                pts=1,
            )

    reader = TelethonReader(Paged([]))
    reader._peers[GROUP.chat_id] = PEER
    cursor = None
    for _ in range(10):
        page = await reader.forum_topics(GROUP.chat_id, cursor=cursor)
        cursor = page.next
    assert page.total == count
    assert (cursor is not None) is goes_on
