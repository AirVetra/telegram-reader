"""Telethon contract of spec 062: the requests of the three tools and what the reader keeps of
their answers, against a real `TelegramClient` whose `__call__` records and answers. Nothing
connects.

@spec: 062-chat-facts
"""

import datetime
from typing import Any

import pytest
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.errors import (
    ChatFactsRefused,
    ChatNotFound,
    FloodWait,
    InvalidInput,
    ScheduledNeedsAdmin,
    SessionEnded,
    TgError,
)
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
NEWS = ChatInfo(-1000000000062, ChatKind.CHANNEL, "City News Test", None, False)
FAMILY = ChatInfo(-62, ChatKind.GROUP, "Family Test", None, False)
PEER = types.InputPeerChannel(62, 9)
CANARY = "zebracanary"


class Stub(TelegramClient):  # type: ignore[misc]
    def __init__(self, answer: Any) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.answer = answer
        self.requests: list[Any] = []

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _reader(client: Stub) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers[NEWS.chat_id] = PEER
    return reader


def _readable(chat: ChatInfo) -> Any:
    return Access(parse("")).check(chat)


def _channel(number: int = 62, **kw: Any) -> types.Channel:
    kw.setdefault("title", "City News Test")
    return types.Channel(id=number, photo=types.ChatPhotoEmpty(), date=T0, access_hash=9, **kw)


def _invite() -> types.ChatInviteExported:
    return types.ChatInviteExported(link=f"https://t.me/+{CANARY}", admin_id=5, date=T0)


def _channel_full(**kw: Any) -> types.ChannelFull:
    base: dict[str, Any] = {
        "id": 62,
        "about": "News",
        "read_inbox_max_id": 0,
        "read_outbox_max_id": 0,
        "unread_count": 0,
        "chat_photo": types.PhotoEmpty(0),
        "notify_settings": types.PeerNotifySettings(),
        "bot_info": [],
        "pts": 1,
    }
    return types.ChannelFull(**(base | kw))


def _answer(full: Any, *chats: Any, users: tuple[Any, ...] = ()) -> Any:
    return types.messages.ChatFull(full_chat=full, chats=list(chats), users=list(users))


async def test_full_channel_request_and_fields() -> None:
    full = _channel_full(
        participants_count=15234,
        online_count=7,
        linked_chat_id=63,
        slowmode_seconds=30,
        hidden_prehistory=True,
        has_scheduled=True,
        ttl_period=86400,
        send_paid_messages_stars=5,
    )
    own = _channel(noforwards=True, join_request=True, verified=True)
    talk = _channel(63, title="City Talk Test", megagroup=True, username="city_talk_test")
    client = Stub(_answer(full, own, talk))
    facts = await _reader(client).chat_facts(_readable(NEWS))

    [request] = client.requests
    assert type(request) is functions.channels.GetFullChannelRequest
    assert request.channel == types.InputChannel(62, 9)
    assert (facts.about, facts.members, facts.online) == ("News", 15234, 7)
    assert (facts.slow_mode, facts.delete_after, facts.paid_stars) == (30, 86400, 5)
    assert facts.hidden_history and facts.has_scheduled and facts.protected
    assert facts.join_request and facts.marks == ("verified",)
    assert facts.linked is not None
    assert facts.linked.chat_id == -1000000000063
    assert facts.linked.kind is ChatKind.SUPERGROUP
    assert (facts.linked.username, facts.linked.joined) == ("city_talk_test", False)


async def test_full_chat_uses_the_positive_number() -> None:
    full = types.ChatFull(id=62, about="", participants=None, notify_settings=None)  # type: ignore[arg-type]
    chat = types.Chat(
        id=62,
        title="Family Test",
        photo=types.ChatPhotoEmpty(),
        participants_count=4,
        date=T0,
        version=1,
    )
    client = Stub(_answer(full, chat))
    facts = await _reader(client).chat_facts(_readable(FAMILY))

    [request] = client.requests
    assert type(request) is functions.messages.GetFullChatRequest
    assert request.chat_id == 62
    assert (facts.members, facts.linked, facts.slow_mode) == (4, None, None)


async def test_people_and_invite_link_never_leave_the_reader() -> None:
    person = types.User(id=5, first_name=CANARY, username=CANARY)
    full = _channel_full(
        exported_invite=_invite(),
        requests_pending=3,
        recent_requesters=[5],
        admins_count=2,
    )
    facts = await _reader(Stub(_answer(full, _channel(), users=(person,)))).chat_facts(
        _readable(NEWS)
    )
    assert CANARY not in repr(facts)


async def test_a_min_entity_gives_no_flags() -> None:
    own = _channel(min=True, noforwards=True, verified=True)
    facts = await _reader(Stub(_answer(_channel_full(), own))).chat_facts(_readable(NEWS))
    assert not facts.protected and facts.marks == ()


@pytest.mark.parametrize(
    "full",
    [
        _channel_full(id=999),
        types.ChatFull(id=62, about="", participants=None, notify_settings=None),  # type: ignore[arg-type]
        types.PhotoEmpty(0),
    ],
)
async def test_unknown_full_type_is_refused(full: Any) -> None:
    with pytest.raises(TgError) as caught:
        await _reader(Stub(_answer(full))).chat_facts(_readable(NEWS))
    assert caught.value.error_name == "UnknownAnswerType"


@pytest.mark.parametrize(
    ("own", "kind"),
    [
        (_channel(), ChatKind.SUPERGROUP),
        (_channel(megagroup=True), ChatKind.CHANNEL),
    ],
)
async def test_linked_chat_without_entity(own: Any, kind: ChatKind) -> None:
    answer = _answer(_channel_full(linked_chat_id=63), own)
    facts = await _reader(Stub(answer)).chat_facts(_readable(NEWS))
    assert facts.linked is not None
    assert (facts.linked.name, facts.linked.kind, facts.linked.kind_known) == ("", kind, False)


async def test_a_channel_without_a_peer_is_not_found() -> None:
    client = Stub(None)
    with pytest.raises(ChatNotFound):
        await TelethonReader(client).chat_facts(_readable(NEWS))
    assert client.requests == []


@pytest.mark.parametrize(
    "error",
    [
        errors.ChannelInvalidError,
        errors.ChannelPrivateError,
        errors.ChannelPublicGroupNaError,
        errors.ChatIdInvalidError,
        errors.PeerIdInvalidError,
    ],
)
async def test_refusals_of_the_facts_requests(error: Any) -> None:
    with pytest.raises(ChatFactsRefused):
        await _reader(Stub(error(request=None))).chat_facts(_readable(NEWS))


async def test_another_error_of_the_facts_request_stays_general() -> None:
    with pytest.raises(TgError) as caught:
        await _reader(Stub(errors.MsgIdInvalidError(request=None))).chat_facts(_readable(NEWS))
    assert type(caught.value) is TgError and caught.value.error_name == "MsgIdInvalid"


# --- contacts.search --------------------------------------------------------------------------


def _found(my: list[Any], others: list[Any], chats: list[Any], users: list[Any]) -> Any:
    return types.contacts.Found(my_results=my, results=others, chats=chats, users=users)


async def test_contacts_search_sends_q_and_limit_only() -> None:
    client = Stub(_found([], [], [], []))
    assert await _reader(client).search_public_chats("city news") == ()
    [request] = client.requests
    assert type(request) is functions.contacts.SearchRequest
    assert (request.q, request.limit, request.broadcasts, request.bots) == (
        "city news",
        50,
        None,
        None,
    )


async def test_people_bots_private_and_double_results_are_dropped() -> None:
    news = _channel(63, username="city_news_test", participants_count=15234, verified=True)
    club = _channel(64, title="News Club Test", megagroup=True, username="news_club_test")
    private = _channel(65, title="Private Test")
    person = types.User(id=5, first_name="Anna", username="anna_test")
    answer = _found(
        [types.PeerChannel(63), types.PeerUser(5), types.PeerChat(7)],
        [types.PeerChannel(64), types.PeerChannel(63), types.PeerChannel(65)],
        [news, club, private],
        [person],
    )
    reader = _reader(Stub(answer))
    found = await reader.search_public_chats("news")
    assert [(f.chat.chat_id, f.chat.kind, f.chat.username, f.members) for f in found] == [
        (-1000000000063, ChatKind.CHANNEL, "city_news_test", 15234),
        (-1000000000064, ChatKind.SUPERGROUP, "news_club_test", None),
    ]
    assert found[0].chat.marks == ("verified",) and not found[0].chat.joined
    assert set(reader._peers) == {NEWS.chat_id}  # no peer of a result is kept


@pytest.mark.parametrize("error", [errors.QueryTooShortError, errors.SearchQueryEmptyError])
async def test_too_short_words(error: Any) -> None:
    with pytest.raises(InvalidInput) as caught:
        await _reader(Stub(error(request=None))).search_public_chats("a")
    assert caught.value.text == "Telegram needs a longer text to search."


# --- messages.getScheduledHistory -------------------------------------------------------------


def _scheduled(number: int, date: datetime.datetime = T0, **kw: Any) -> types.Message:
    return types.Message(
        id=number, peer_id=types.PeerChannel(62), date=date, message=f"text {number}", **kw
    )


def _history(*messages: Any) -> Any:
    return types.messages.Messages(messages=list(messages), topics=[], chats=[], users=[])


async def test_scheduled_history_sends_peer_and_hash_zero() -> None:
    empty = types.MessageEmpty(id=9, peer_id=types.PeerChannel(62))
    other = types.Message(id=8, peer_id=types.PeerChannel(99), date=T0, message="other chat")
    client = Stub(_history(_scheduled(1), empty, other))
    items = await _reader(client).scheduled_messages(_readable(NEWS))
    [request] = client.requests
    assert type(request) is functions.messages.GetScheduledHistoryRequest
    assert (request.peer, request.hash) == (PEER, 0)
    assert [(i.message.id, i.message.text, i.message.link) for i in items] == [(1, "text 1", None)]


async def test_online_repeat_and_processing_marks() -> None:
    online = datetime.datetime.fromtimestamp(0x7FFFFFFE, datetime.UTC)
    client = Stub(
        _history(
            _scheduled(1, online),
            _scheduled(2, schedule_repeat_period=604800),
            _scheduled(3, video_processing_pending=True),
        )
    )
    items = await _reader(client).scheduled_messages(_readable(NEWS))
    assert [(i.when_online, i.repeat, i.processing) for i in items] == [
        (True, None, False),
        (False, 604800, False),
        (False, None, True),
    ]


async def test_an_unmodified_answer_is_refused() -> None:
    client = Stub(types.messages.MessagesNotModified(count=1))
    with pytest.raises(TgError) as caught:
        await _reader(client).scheduled_messages(_readable(NEWS))
    assert caught.value.error_name == "UnknownAnswerType"


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (errors.ChatAdminRequiredError, ScheduledNeedsAdmin),
        (errors.PeerIdInvalidError, ChatNotFound),
    ],
)
async def test_errors_of_the_schedule_request(error: Any, raised: Any) -> None:
    with pytest.raises(raised):
        await _reader(Stub(error(request=None))).scheduled_messages(_readable(NEWS))


@pytest.mark.parametrize("call", ["facts", "search", "schedule"])
async def test_waits_and_an_ended_sign_in_of_the_new_requests(call: str) -> None:
    async def run(error: Any) -> None:
        reader = _reader(Stub(error))
        if call == "facts":
            await reader.chat_facts(_readable(NEWS))
        elif call == "search":
            await reader.search_public_chats("news")
        else:
            await reader.scheduled_messages(_readable(NEWS))

    with pytest.raises(FloodWait):
        await run(errors.FloodWaitError(request=None, capture=7))
    with pytest.raises(SessionEnded):
        await run(errors.AuthKeyUnregisteredError(request=None))
