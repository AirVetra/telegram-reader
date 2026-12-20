"""Telethon contract for spec 018 (technical spec 4.1): forum topics.

`StubClient` is a real `TelegramClient` whose `__call__` records each request and answers it
from fixtures built offline; `get_input_entity` returns the input peer unchanged. Nothing
connects, nothing leaves the process. Messages go through the real `iter_messages`, so the
topic number is read from the real Telethon objects. Synthetic names only.
"""

import copy
import datetime
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from telethon import TelegramClient, errors, utils
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.errors import TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1000000000007, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1000000000008, ChatKind.SUPERGROUP, "Plain Group", None, False)
INPUT_PEERS = {
    FORUM.chat_id: types.InputPeerChannel(7, 1),
    PLAIN.chat_id: types.InputPeerChannel(8, 1),
}
PEERS = {FORUM.chat_id: types.PeerChannel(7), PLAIN.chat_id: types.PeerChannel(8)}


def _channel(cid: int, title: str, **kw: Any) -> types.Channel:
    return types.Channel(
        id=cid, title=title, photo=types.ChatPhotoEmpty(), date=T0, access_hash=1, **kw
    )


def _topic(number: int, title: str) -> types.ForumTopic:
    return types.ForumTopic(
        id=number,
        date=T0,
        peer=types.PeerChannel(7),
        title=title,
        icon_color=0,
        top_message=number,
        read_inbox_max_id=0,
        read_outbox_max_id=0,
        unread_count=0,
        unread_mentions_count=0,
        unread_reactions_count=0,
        unread_poll_votes_count=0,
        from_id=types.PeerUser(1),
        notify_settings=types.PeerNotifySettings(),
    )


class StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []
        self.history: list[Any] = []  # newest first
        self.topics: list[Any] = []
        self.resolved: Any = None
        self.dialogs: list[Any] = []
        self.error: BaseException | None = None
        self.topics_pages: list[Any] = []  # GetForumTopicsRequest answers, in order

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    def iter_dialogs(self, **kwargs: Any) -> Any:
        items = self.dialogs if kwargs["folder"] == 0 else []

        async def gen() -> AsyncIterator[Any]:
            for item in items:
                yield item

        return gen()

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        if isinstance(request, functions.messages.GetForumTopicsRequest):
            self.requests.append(copy.copy(request))
            return self.topics_pages.pop(0)
        self.requests.append(copy.copy(request))
        if self.error is not None:
            raise self.error
        match request:
            case functions.messages.GetHistoryRequest():
                return types.messages.ChannelMessages(
                    pts=1,
                    count=len(self.history),
                    messages=self.history,
                    topics=[],
                    chats=[],
                    users=[],
                )
            case functions.messages.GetForumTopicsByIDRequest():
                return types.messages.ForumTopics(
                    count=len(self.topics),
                    topics=self.topics,
                    messages=[],
                    chats=[],
                    users=[],
                    pts=1,
                )
            case functions.contacts.ResolveUsernameRequest():
                return self.resolved
        raise AssertionError(f"unexpected request {type(request).__name__}")


def _reader(client: StubClient) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers.update(INPUT_PEERS)  # type: ignore[attr-defined]
    return reader


async def _read_one(chat: ChatInfo, msg: Any) -> MessageInfo:
    client = StubClient()
    client.history = [msg]
    page = await _reader(client).read_messages(
        Access(parse("")).check(chat), limit=5, before=None, since=None
    )
    (info,) = page.messages
    return info


def _message(chat: ChatInfo, header: types.MessageReplyHeader | None) -> types.Message:
    return types.Message(id=40, peer_id=PEERS[chat.chat_id], date=T0, message="hi", reply_to=header)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        # A plain message in topic 2: Telegram points it at the topic's first message.
        (types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=2), 2),
        # A reply to message 30 inside topic 3.
        (types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=30, reply_to_top_id=3), 3),
        # General: no header at all.
        (None, None),
    ],
    ids=["plain-topic-message", "reply-in-topic", "no-header"],
)
async def test_topic_id_from_reply_header(
    header: types.MessageReplyHeader | None, expected: int | None
) -> None:
    info = await _read_one(FORUM, _message(FORUM, header))
    assert info.topic_id == expected


async def test_topic_id_is_none_for_a_reply_outside_a_forum() -> None:
    header = types.MessageReplyHeader(reply_to_msg_id=30, reply_to_top_id=25)
    info = await _read_one(PLAIN, _message(PLAIN, header))
    assert info.topic_id is None
    assert info.reply_to == 30  # the reply itself is unchanged


async def test_topic_id_of_the_topic_create_service_message_is_its_own_number() -> None:
    msg = types.MessageService(
        id=3,
        peer_id=PEERS[FORUM.chat_id],
        date=T0,
        action=types.MessageActionTopicCreate(title="Medical", icon_color=0),
    )
    info = await _read_one(FORUM, msg)
    assert info.topic_id == 3


@pytest.mark.parametrize(
    ("kw", "forum"),
    [
        ({"megagroup": True, "forum": True}, True),
        ({"megagroup": True}, False),
        ({"broadcast": True, "forum": True}, False),
    ],
    ids=["forum-group", "plain-group", "channel"],
)
async def test_forum_flag_from_list_dialogs(kw: dict[str, bool], forum: bool) -> None:
    entity = _channel(7, "Family Forum", **kw)
    dialog = SimpleNamespace(
        entity=entity,
        id=utils.get_peer_id(entity),
        name="Family Forum",
        unread_count=0,
        unread_mentions_count=0,
        date=None,
        message=None,
        dialog=SimpleNamespace(unread_mark=None, notify_settings=None),
    )
    client = StubClient()
    client.dialogs = [dialog]
    (chat,) = await TelethonReader(client).list_dialogs()
    assert chat.forum is forum


@pytest.mark.parametrize(
    ("kw", "forum"),
    [({"megagroup": True, "forum": True}, True), ({"megagroup": True}, False)],
    ids=["forum-group", "plain-group"],
)
async def test_forum_flag_from_resolve_public(kw: dict[str, bool], forum: bool) -> None:
    client = StubClient()
    client.resolved = types.contacts.ResolvedPeer(
        peer=types.PeerChannel(7),
        chats=[_channel(7, "Family Forum", username="family_forum_test", **kw)],
        users=[],
    )
    chat = await TelethonReader(client).resolve_public("family_forum_test")
    assert chat is not None
    assert chat.forum is forum


async def test_topic_titles_sends_one_request_and_drops_deleted_topics() -> None:
    client = StubClient()
    client.topics = [_topic(1, "General"), types.ForumTopicDeleted(id=4), _topic(2, "Trips")]
    titles = await _reader(client).topic_titles(FORUM.chat_id, (1, 2, 4, 9))
    assert titles == {1: "General", 2: "Trips"}
    (request,) = client.requests
    assert type(request) is functions.messages.GetForumTopicsByIDRequest
    assert request.peer == INPUT_PEERS[FORUM.chat_id]
    assert request.topics == [1, 2, 4, 9]


async def test_topic_titles_without_a_known_peer_is_chat_not_found() -> None:
    client = StubClient()
    with pytest.raises(TgError) as caught:
        await TelethonReader(client).topic_titles(FORUM.chat_id, (1,))
    assert str(caught.value) == "ChatNotFound"
    assert client.requests == []


async def test_topic_id_invalid_becomes_a_named_error() -> None:
    client = StubClient()
    client.error = errors.rpc_message_to_error(types.RpcError(400, "TOPIC_ID_INVALID"), None)
    with pytest.raises(TgError) as caught:
        await _reader(client).topic_titles(FORUM.chat_id, (5,))
    assert type(caught.value) is TgError
    assert str(caught.value) == "TopicIdInvalid"


def _topic_at(number: int, top: int, *, closed: bool = False) -> types.ForumTopic:
    topic = _topic(number, f"Topic {number}")
    topic.top_message = top
    topic.closed = closed
    return topic


def _top(msg_id: int, minutes: int) -> types.Message:
    when = T0 - datetime.timedelta(minutes=minutes)
    return types.Message(id=msg_id, peer_id=PEERS[FORUM.chat_id], date=when, message="x")


def _topics_answer(topics: list[Any], messages: list[Any], count: int) -> Any:
    return types.messages.ForumTopics(
        count=count, topics=topics, messages=messages, chats=[], users=[], pts=1
    )


async def test_forum_topics_first_request_fields_and_last_date_from_top_message() -> None:
    client = StubClient()
    client.topics_pages = [
        _topics_answer(
            [_topic_at(2, 52), _topic_at(3, 53, closed=True), types.ForumTopicDeleted(id=4)],
            [_top(53, 20), _top(52, 10)],
            3,
        )
    ]
    page = await _reader(client).forum_topics(FORUM.chat_id, cursor=None)
    (request,) = client.requests
    assert type(request) is functions.messages.GetForumTopicsRequest
    assert request.peer == INPUT_PEERS[FORUM.chat_id]
    assert (request.offset_date, request.offset_id, request.offset_topic) == (None, 0, 0)
    assert request.limit == 100
    assert request.q is None
    assert [(t.number, t.locked, t.last_date) for t in page.topics] == [
        (2, False, T0 - datetime.timedelta(minutes=10)),
        (3, True, T0 - datetime.timedelta(minutes=20)),
    ]
    assert page.total == 3
    assert page.next is None  # fewer than 100


async def test_forum_topics_cursor_from_last_topic_and_stop_rules() -> None:
    full = [_topic_at(n, 1000 + n) for n in range(1, 101)]
    tops = [_top(1000 + n, n) for n in range(1, 101)]
    client = StubClient()
    client.topics_pages = [_topics_answer(full, tops, 250)]
    reader = _reader(client)
    page = await reader.forum_topics(FORUM.chat_id, cursor=None)
    assert page.next is not None
    assert page.next.offset_topic == 100
    assert page.next.offset_id == 1100
    assert page.next.offset_date == T0 - datetime.timedelta(minutes=100)
    # The next request carries the cursor; a full page that would repeat it stops.
    client.topics_pages = [_topics_answer(full, tops, 250)]
    again = await reader.forum_topics(FORUM.chat_id, cursor=page.next)
    request = client.requests[-1]
    assert (request.offset_date, request.offset_id, request.offset_topic) == (
        page.next.offset_date,
        1100,
        100,
    )
    assert again.next is None
    # A full page that reaches `total` stops.
    client.topics_pages = [_topics_answer(full, tops, 100)]
    assert (await reader.forum_topics(FORUM.chat_id, cursor=None)).next is None


async def test_forum_topics_without_a_known_peer_is_chat_not_found() -> None:
    client = StubClient()
    with pytest.raises(TgError) as caught:
        await TelethonReader(client).forum_topics(FORUM.chat_id, cursor=None)
    assert str(caught.value) == "ChatNotFound"
    assert client.requests == []
