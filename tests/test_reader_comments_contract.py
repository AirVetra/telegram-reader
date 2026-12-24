"""Spec 043: the real Telethon reader over a stub client. Nothing connects.

@spec: 043-channel-comments
@regression
"""

import datetime
from typing import Any

import pytest
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, Readable, parse
from tg_reader.errors import CommentsRefused, FloodWait, NoCommentSection
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
NEWS = ChatInfo(-1000000000500, ChatKind.CHANNEL, "News Test", "news_test", False)
SUPER = ChatInfo(-1000000000900, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
TALK = -1000000000700
PEER = types.InputPeerChannel(500, 1)
TALK_PEER = types.PeerChannel(700)


def raw(number: int, *, peer: Any = TALK_PEER, **extra: Any) -> types.Message:
    return types.Message(id=number, peer_id=peer, date=T0, message=f"text {number}", **extra)


class Stub(TelegramClient):  # type: ignore[misc]
    """`count` and `offset`: what the answer says of the whole thread; `count` None: an answer
    with no count (`messages.Messages`)."""

    def __init__(
        self,
        answer: list[Any] | Exception,
        count: int | None = -1,
        offset: int | None = None,
    ) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.answer = answer
        self.requests: list[Any] = []
        self.count = count
        self.offset = offset
        self.chats: list[Any] = []

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.count is None:
            return types.messages.Messages(messages=self.answer, topics=[], chats=[], users=[])
        return types.messages.ChannelMessages(
            pts=1,
            count=len(self.answer) if self.count < 0 else self.count,
            offset_id_offset=self.offset,
            messages=self.answer,
            topics=[],
            chats=self.chats,
            users=[],
        )


def setup(
    answer: list[Any] | Exception, count: int | None = -1, offset: int | None = None
) -> tuple[TelethonReader, Stub, Readable]:
    client = Stub(answer, count, offset)
    reader = TelethonReader(client)
    reader._peers[NEWS.chat_id] = PEER
    return reader, client, Access(parse("")).check(NEWS)


async def page(
    answer: list[Any] | Exception,
    *,
    before: int | None = None,
    limit: int = 20,
    count: int | None = -1,
    offset: int | None = None,
) -> tuple[Stub, Any]:
    reader, client, readable = setup(answer, count, offset)
    found = await reader.comments_page(readable, post=5, group=TALK, before=before, limit=limit)
    return client, found


async def test_one_request_asks_one_more_than_the_limit() -> None:
    client, found = await page([raw(12), raw(11)], before=40, limit=20)
    [request] = client.requests
    assert type(request) is functions.messages.GetRepliesRequest
    assert (request.peer, request.msg_id, request.offset_id, request.limit) == (PEER, 5, 40, 21)
    assert (request.add_offset, request.max_id, request.min_id, request.hash) == (0, 0, 0, 0)
    assert request.offset_date is None
    assert [m.id for m in found.messages] == [12, 11]
    assert found.more is False


async def test_more_and_the_cap_of_100() -> None:
    _, found = await page([raw(n) for n in range(30, 9, -1)], limit=20)
    assert [m.id for m in found.messages] == list(range(30, 10, -1))
    assert (found.more, found.next_before) == (True, 11)
    answer = [raw(n) for n in range(300, 200, -1)]
    client, found = await page(answer, limit=100, count=101)
    assert client.requests[0].limit == 100
    assert len(found.messages) == 100 and found.more is True
    _, found = await page(answer, limit=100, count=100)  # a full page: the count may be low
    assert (found.more, found.next_before) == (True, 201)
    _, found = await page(answer, limit=100, count=None)  # no count: a full page may go on
    assert (found.more, found.next_before) == (True, 201)
    _, found = await page(answer[1:], limit=100, count=None)
    assert (found.more, found.next_before) == (False, None)


async def test_a_short_page_with_a_higher_count_has_more() -> None:
    """Telegram may give fewer messages than asked (limit + 1): the count says more exist."""
    _, found = await page([raw(n) for n in range(45, 25, -1)], limit=20, count=45)
    assert len(found.messages) == 20
    assert (found.more, found.next_before) == (True, 26)
    _, found = await page([raw(n) for n in range(5, 0, -1)], before=6, count=45, offset=40)
    assert (found.more, found.next_before) == (False, None)


async def test_a_page_of_nothing_to_show_keeps_the_paging_number() -> None:
    answer = [
        raw(12, peer=types.PeerChannel(99)),
        types.MessageEmpty(id=11, peer_id=TALK_PEER),
    ]
    _, found = await page(answer, count=30)
    assert found.messages == ()
    assert (found.more, found.next_before) == (True, 11)


async def test_no_endless_paging() -> None:
    """An empty page ends the paging, whatever the count says, and so does a page that would
    give the same paging number again."""
    _, found = await page([], before=11, count=30)
    assert (found.more, found.next_before) == (False, None)
    _, found = await page([raw(11)], before=11, count=30)
    assert (found.more, found.next_before) == (False, None)


async def test_a_full_page_offers_the_101st_comment_although_the_count_says_100() -> None:
    comments = [raw(n) for n in range(101, 0, -1)]
    _, first = await page(comments[:100], limit=100, count=100)
    assert (first.more, first.next_before) == (True, 2)
    _, second = await page(comments[100:], before=2, limit=100, count=100, offset=100)
    assert [m.id for m in second.messages] == [1]
    assert second.more is False


async def test_the_paging_number_is_the_oldest_kept_comment() -> None:
    answer = [raw(45), raw(44), raw(3, peer=types.PeerChannel(99)), raw(42)]
    _, found = await page(answer, count=45)
    assert [m.id for m in found.messages] == [45, 44, 42]
    assert (found.more, found.next_before) == (True, 42)


def channel(*, left: bool, min: bool = False) -> types.Channel:
    return types.Channel(
        id=700,
        title="News Test Chat",
        photo=types.ChatPhotoEmpty(),
        date=T0,
        left=left,
        megagroup=True,
        min=min,
    )


@pytest.mark.parametrize(
    ("chats", "member"),
    [
        ([channel(left=True)], False),
        ([channel(left=False)], True),
        ([], None),
        ([channel(left=True, min=True)], None),  # a min entity does not tell `left`
        ([channel(left=False, min=True)], None),
    ],
    ids=["left", "joined", "no entity", "min left", "min joined"],
)
async def test_the_answer_says_if_the_owner_is_a_member(
    chats: list[Any], member: bool | None
) -> None:
    reader, client, readable = setup([raw(12)])
    client.chats = chats
    found = await reader.comments_page(readable, post=5, group=TALK, before=None, limit=20)
    assert found.member is member


async def test_ac_20_another_chat_and_empty_are_dropped() -> None:
    answer = [
        raw(12),
        raw(11, peer=types.PeerChannel(99)),
        types.MessageEmpty(id=10, peer_id=TALK_PEER),
        raw(9),
    ]
    _, found = await page(answer)
    assert [m.id for m in found.messages] == [12, 9]


async def test_the_mapping_of_a_nested_reply() -> None:
    header = types.MessageReplyHeader(reply_to_msg_id=10, reply_to_top_id=1000)
    _, found = await page([raw(12, reply_to=header)])
    [message] = found.messages
    assert (message.reply_to, message.reply_top) == (10, 1000)


async def test_a_reply_to_another_chat_shows_no_number() -> None:
    header = types.MessageReplyHeader(
        reply_to_msg_id=77, reply_to_top_id=1000, reply_to_peer_id=types.PeerChannel(99)
    )
    _, found = await page([raw(12, reply_to=header)])
    [message] = found.messages
    assert message.reply_to is None


@pytest.mark.parametrize(
    ("refusal", "want"),
    [
        (errors.MsgIdInvalidError(None), NoCommentSection),
        (errors.ChannelPrivateError(None), CommentsRefused),
        (errors.ChannelInvalidError(None), CommentsRefused),
        (errors.FloodWaitError(None, capture=30), FloodWait),
    ],
)
async def test_refusals(refusal: Exception, want: type[Exception]) -> None:
    with pytest.raises(want):
        await page(refusal)


def replies_of(*, comments: bool, count: int = 12) -> types.MessageReplies:
    return types.MessageReplies(
        replies=count, replies_pts=0, comments=comments, channel_id=700 if comments else None
    )


async def mapped(message: types.Message, chat: ChatInfo) -> Any:
    client = Stub([message])
    reader = TelethonReader(client)
    reader._peers[chat.chat_id] = PEER
    readable = Access(parse("")).check(chat)
    found = await reader.messages_up_to(readable, message=message.id, limit=1)
    return found[0]


async def test_ac_1_a_channel_post_carries_its_comment_count() -> None:
    message = raw(5, peer=types.PeerChannel(500), post=True, replies=replies_of(comments=True))
    got = await mapped(message, NEWS)
    assert (got.comments, got.comments_group, got.comments_shown) == (12, TALK, False)


@pytest.mark.parametrize(
    "extra",
    [
        {"post": True},
        {"post": True, "replies": replies_of(comments=False)},
        {"replies": replies_of(comments=True)},
    ],
    ids=["no replies", "comments off", "not a channel post"],
)
async def test_ac_2_and_ac_4_no_comment_count(extra: dict[str, Any]) -> None:
    got = await mapped(raw(5, peer=types.PeerChannel(500), **extra), NEWS)
    assert (got.comments, got.comments_group) == (None, None)
