"""Four faults of searches and replies (second review, logic-1, -2, -4 and -5). Simulated
Telegram only; synthetic names.
"""

import logging
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fakes import FakeTelegram
from telethon.tl import types
from test_forum_topics import FORUM, list_file, msg, no_sleep, scene
from test_reader import _global, _global_client, _raw, _slice
from test_reader_content_contract import _message as content_message
from test_reader_pinned_contract import GROUP, PEER, _message
from test_reader_topic_search_contract import StubClient as TopicStub
from test_reader_topic_search_contract import _msg as topic_msg
from test_reader_topic_search_contract import _read

from tg_reader import service
from tg_reader.access import Access, parse
from tg_reader.errors import TgError
from tg_reader.secrets_store import Credentials, save
from tg_reader.telegram.models import (
    UNKNOWN_TOPIC,
    ChatKind,
    Content,
    GlobalPage,
    Paging,
    SavedTag,
)
from tg_reader.telegram.reader import TelethonReader
from tg_reader.waits import FloodWaiter


@pytest.fixture(autouse=True)
def signed_in() -> None:
    save(Credentials(api_id=1, api_hash="h" * 32, session="s"))


# --- logic-1: a plain message of a forum topic -----------------------------------------------


@pytest.mark.parametrize(
    ("topic", "root", "expected"),
    [(2, None, 2), (None, None, 10), (UNKNOWN_TOPIC, None, None), (2, 5, 5)],
)
def test_replies_thread_of_a_forum_message(
    topic: int | None, root: int | None, expected: int | None
) -> None:
    target = msg(10, topic, reply_top=root)
    assert service._replies_thread(ChatKind.SUPERGROUP, target) == expected


async def test_reader_maps_a_plain_topic_message_to_a_topic_and_no_reply() -> None:
    client = TopicStub()
    client.answers = [[topic_msg(10, 2)]]  # header: forum_topic, reply_to_msg_id=2 only
    (message,) = (await _read(client, 2)).messages
    assert (message.topic_id, message.reply_to, message.reply_top) == (2, None, None)
    assert service._replies_thread(ChatKind.SUPERGROUP, message) == 2


async def test_read_replies_of_a_plain_topic_message_finds_its_replies(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FORUM.chat_id] = [msg(11, 2, reply_to=10, reply_top=2), msg(10, 2)]
    result = await service.read_replies(
        FORUM.chat_id, 10, 10, None, lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path)
    )
    assert [m.id for m in result.replies] == [11]


class _RefusesThread(FakeTelegram):
    async def thread_replies(self, *args: Any, **kwargs: Any) -> Any:
        raise TgError("TopicIdInvalid")


async def test_a_refused_topic_thread_reads_the_history(tmp_path: Path) -> None:
    fake = _RefusesThread()
    base = scene()
    fake.dialogs, fake.topics = base.dialogs, base.topics
    fake.messages[FORUM.chat_id] = [msg(11, 2, reply_to=10, reply_top=2), msg(10, 2)]
    result = await service.read_replies(
        FORUM.chat_id, 10, 10, None, lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path)
    )
    assert [m.id for m in result.replies] == [11]


# --- logic-2: a short page does not end a search while the count says more exist -------------


def _short(messages: list[Any], count: int = 500) -> Any:
    return types.messages.ChannelMessages(
        pts=1, count=count, messages=messages, topics=[], chats=[], users=[]
    )


class _Answers:
    """Answers one prepared response per request."""

    _self_id = 1  # read by Telethon's `_finish_init`

    def __getattr__(self, name: str) -> Any:
        return MagicMock()

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.requests: list[Any] = []

    async def __call__(self, request: Any) -> Any:
        self.requests.append(request)
        return self.answers.pop(0)


def _group_reader(client: Any) -> tuple[TelethonReader, Any]:
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = PEER
    return reader, Access(parse("")).check(GROUP)


async def test_short_topic_page_goes_on() -> None:
    reader = TelethonReader(_Answers(_short([topic_msg(600 - i, 2) for i in range(99)])))
    reader._peers[FORUM.chat_id] = types.InputPeerChannel(7, 1)
    page = await reader.search_topic_page(
        Access(parse("")).check(FORUM),
        topic=2,
        words=None,
        sender=None,
        offset_id=0,
        max_date=None,
    )
    assert (page.next_offset_id, page.received, page.total) == (502, 99, 500)


async def test_short_content_page_goes_on() -> None:
    reader, readable = _group_reader(
        _Answers(_short([content_message(600 - i) for i in range(99)]))
    )
    page = await reader.content_page(
        readable,
        content=Content.LINKS,
        words=None,
        sender=None,
        offset_id=0,
        min_date=None,
        max_date=None,
    )
    assert (page.next_offset_id, page.received, page.total) == (502, 99, 500)


async def test_short_pinned_page_goes_on() -> None:
    reader, readable = _group_reader(_Answers(_short([_message(600 - i) for i in range(99)])))
    page = await reader.pinned_page(readable, offset_id=0)
    assert (page.next_offset_id, page.received, page.total) == (502, 99, 500)


async def test_short_mentions_page_goes_on() -> None:
    reader, readable = _group_reader(_Answers(_short([_message(600 - i) for i in range(99)])))
    page = await reader.mentions_page(
        readable, min_date=None, offset_id=0, limit=100, owner_id=1, owner_username=None
    )
    assert (page.next_offset_id, page.received, page.total) == (502, 99, 500)


async def test_a_plain_messages_answer_is_the_whole_result() -> None:
    whole = types.messages.Messages(
        messages=[_message(600 - i) for i in range(100)], topics=[], chats=[], users=[]
    )
    reader, readable = _group_reader(_Answers(whole))
    page = await reader.pinned_page(readable, offset_id=0)
    assert page.next_offset_id is None


async def test_short_tag_page_goes_on_and_stops_at_the_count() -> None:
    client = _Answers(
        _short([_message(600 - i) for i in range(99)], 101),
        _short([_message(100), _message(99)], 101),
    )
    reader, readable = _group_reader(client)
    tag = SavedTag(key="e:⭐", emoji="⭐", title=None, count=1)
    page = await reader.search_tagged(readable, tag, (tag,), words=None, limit=200, before=None)
    assert [r.offset_id for r in client.requests] == [0, 502]
    assert (len(page.messages), page.more) == (101, False)


def test_paging_stops_on_the_count_an_empty_page_or_a_number_that_does_not_fall() -> None:
    paging = Paging()
    assert paging.step(502, 99, 500) == 502
    assert paging.step(403, 99, 7) == 403  # the count of the first answer stays
    assert paging.step(403, 99, 500) is None  # the number did not fall
    assert Paging().step(None, 0, 500) is None
    assert Paging().step(502, 99, 99) is None
    assert Paging().step(502, 100, None) == 502
    assert Paging(offset=50).step(60, 10, 500) is None


async def test_pinned_search_stops_when_the_count_is_reached(tmp_path: Path) -> None:
    class Short(FakeTelegram):
        async def pinned_page(self, chat: Any, *, offset_id: int) -> Any:
            page = await super().pinned_page(chat, offset_id=offset_id)
            return type(page)(page.messages, 1, total=1, received=len(page.messages))

    fake = Short()
    base = scene()
    fake.dialogs, fake.topics = base.dialogs, base.topics
    fake.pinned[FORUM.chat_id] = [msg(10, 2)]
    async with service.call_context(
        lambda _c: fake, FloodWaiter(no_sleep), list_file(tmp_path), None
    ) as ctx:
        readable = ctx.access.check(FORUM)
        page = await service._pinned_messages(
            ctx, FloodWaiter(no_sleep), FORUM.chat_id, readable, 20, None, None, None
        )
    assert [m.id for m in page.messages] == [10]
    assert [name for name, _ in fake.calls].count("pinned_page") == 1


# --- logic-4: a search in all chats without `next_rate` --------------------------------------


async def test_global_page_cursor_falls_back_to_the_last_date() -> None:
    response = _slice([_raw(30, minutes_ago=3)])
    response.next_rate = None
    page, _ = await _global(_global_client(response))
    assert isinstance(page, GlobalPage) and page.next_cursor is not None
    assert page.next_cursor.rate == int(_raw(30, minutes_ago=3).date.timestamp())


# --- logic-5: a dropped message must not hide that older ones exist --------------------------


async def test_topic_read_says_more_exist_after_a_dropped_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = TopicStub()
    other = topic_msg(198, 2)
    other.reply_to = types.MessageReplyHeader(
        forum_topic=True, reply_to_msg_id=5, reply_to_peer_id=types.PeerChannel(99)
    )
    client.answers = [
        [topic_msg(200, 2), topic_msg(199, 2), other] + [topic_msg(n, 2) for n in (197, 196, 195)]
    ]
    with caplog.at_level(logging.DEBUG):
        page = await _read(client, 2)
    assert [m.id for m in page.messages] == [200, 199, 197, 196, 195]
    assert page.more is True


async def test_topic_read_of_exactly_the_limit_has_no_more() -> None:
    client = TopicStub()
    client.answers = [[topic_msg(200 - i, 2) for i in range(5)]]
    page = await _read(client, 2)
    assert (len(page.messages), page.more) == (5, False)
