"""Telethon contract for spec 031 (technical spec 2.2, 4.1): the per-group "messages that
mention me" search.

`StubClient` is a real `TelegramClient` whose `__call__` records each request and answers it
from fixtures built offline. Nothing connects, nothing leaves the process. Synthetic names only.

@spec: 031-group-mentions
"""

import copy
import datetime
from typing import Any

import pytest
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.errors import TgError
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-1000000000007, ChatKind.GROUP, "Family Group", None, False)
OWNER = 7001
INPUT_PEERS = {GROUP.chat_id: types.InputPeerChat(7)}


def _rpc(name: str) -> BaseException:
    return errors.rpc_message_to_error(types.RpcError(400, name), None)


class StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []
        self.answers: list[list[Any]] = []  # message lists, one per request, in order
        self.first_error: BaseException | None = None  # raised by the first request only

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        if len(self.requests) == 1 and self.first_error is not None:
            raise self.first_error
        messages = self.answers.pop(0) if self.answers else []
        return types.messages.ChannelMessages(
            pts=1, count=len(messages), messages=messages, topics=[], chats=[], users=[]
        )


def _reader(client: StubClient) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers.update(INPUT_PEERS)  # type: ignore[attr-defined]
    return reader


def _readable() -> Any:
    return Access(parse("")).check(GROUP)


def _msg(msg_id: int, text: str = "hi there", entities: list[Any] | None = None) -> types.Message:
    return types.Message(
        id=msg_id, peer_id=types.PeerChat(7), date=T0, message=text, entities=entities
    )


def _service(msg_id: int) -> types.MessageService:
    return types.MessageService(
        id=msg_id,
        peer_id=types.PeerChat(7),
        date=T0,
        action=types.MessageActionChatAddUser(users=[11]),
    )


async def _search(client: StubClient, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "min_date": T0 - datetime.timedelta(days=7),
        "offset_id": 0,
        "limit": 100,
        "owner_id": OWNER,
        "owner_username": "test_user",
    }
    args.update(kw)
    return await _reader(client).mentions_page(_readable(), **args)


# --- mentions_page -------------------------------------------------------------------------


async def test_mentions_page_sends_search_request_with_empty_query_and_mentions_filter() -> None:
    client = StubClient()
    client.answers = [[_msg(30)]]
    before = T0 - datetime.timedelta(days=7)
    page = await _search(client, min_date=before, offset_id=55, limit=50)
    (request,) = client.requests
    assert isinstance(request, functions.messages.SearchRequest)
    assert request.peer == INPUT_PEERS[GROUP.chat_id]
    assert request.q == ""
    assert isinstance(request.filter, types.InputMessagesFilterMyMentions)
    assert (request.min_date, request.max_date) == (before, None)
    assert (request.offset_id, request.add_offset, request.limit) == (55, 0, 50)
    assert (request.max_id, request.min_id, request.hash) == (0, 0, 0)
    assert request.from_id is None
    assert request.top_msg_id is None
    assert [m.id for m in page.messages] == [30]
    assert page.next_offset_id is None


async def test_mentions_page_skips_empty_messages() -> None:
    client = StubClient()
    client.answers = [[types.MessageEmpty(id=31, peer_id=types.PeerChat(7)), _msg(30)]]
    page = await _search(client)
    assert [m.id for m in page.messages] == [30]


async def test_mentions_page_full_page_gives_next_offset() -> None:
    client = StubClient()
    client.answers = [[_msg(500 - i) for i in range(100)]]
    page = await _search(client)
    assert len(page.messages) == 100
    assert page.next_offset_id == 401


async def test_mentions_page_full_page_with_an_empty_message_still_gives_next_offset() -> None:
    """Review finding 3: the response held 100 entries but one was a MessageEmpty, so the
    filtered list has 99; pagination must still see the full page and page on."""
    client = StubClient()
    messages = [_msg(500 - i) for i in range(99)]
    messages.append(types.MessageEmpty(id=401, peer_id=types.PeerChat(7)))
    client.answers = [messages]
    page = await _search(client)
    assert len(page.messages) == 99
    assert page.next_offset_id == 401


async def test_mentions_page_short_page_has_no_next_offset() -> None:
    client = StubClient()
    client.answers = [[_msg(30), _msg(29)]]
    page = await _search(client, limit=100)
    assert page.next_offset_id is None


async def test_mentions_page_unknown_chat_sends_nothing() -> None:
    client = StubClient()
    reader = _reader(client)
    other = Access(parse("")).check(ChatInfo(-2000, ChatKind.GROUP, "Other", None, False))
    with pytest.raises(TgError, match="ChatNotFound"):
        await reader.mentions_page(
            other, min_date=None, offset_id=0, limit=100, owner_id=OWNER, owner_username=None
        )
    assert client.requests == []


async def test_mentions_page_unauthorized_is_session_ended() -> None:
    client = StubClient()
    client.first_error = _rpc("AUTH_KEY_UNREGISTERED")
    with pytest.raises(TgError, match="SessionEnded"):
        await _search(client)


async def test_mentions_page_names_owner_by_name_link() -> None:
    client = StubClient()
    linked = _msg(30, entities=[types.MessageEntityMentionName(offset=0, length=2, user_id=OWNER)])
    other = _msg(29, entities=[types.MessageEntityMentionName(offset=0, length=2, user_id=9999)])
    client.answers = [[linked, other]]
    page = await _search(client)
    assert [m.names_owner for m in page.messages] == [True, False]


async def test_mentions_page_names_owner_by_at_name_case_ignored() -> None:
    client = StubClient()
    mine = _msg(
        30,
        "hey @TEST_user ok",
        [types.MessageEntityMention(offset=4, length=len("@TEST_user"))],
    )
    other = _msg(
        29,
        "hey @other_user ok",
        [types.MessageEntityMention(offset=4, length=len("@other_user"))],
    )
    client.answers = [[mine, other]]
    page = await _search(client)
    assert [m.names_owner for m in page.messages] == [True, False]


async def test_mentions_page_names_owner_needs_a_username() -> None:
    client = StubClient()
    msg = _msg(30, "@test_user hi", [types.MessageEntityMention(offset=0, length=10)])
    client.answers = [[msg]]
    page = await _search(client, owner_username=None)
    assert page.messages[0].names_owner is False


async def test_mentions_page_marks_a_service_message() -> None:
    client = StubClient()
    client.answers = [[_service(30), _msg(29)]]
    page = await _search(client)
    assert [m.service for m in page.messages] == [True, False]
    assert page.messages[0].names_owner is False
