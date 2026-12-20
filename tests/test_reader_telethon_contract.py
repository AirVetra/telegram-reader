"""Telethon contract for spec 017 (technical spec 4.1): the real `iter_messages` runs against
a stub server, so the requests the reader sends are pinned, not assumed.

`StubClient` is a real `TelegramClient` whose `__call__` records each request and answers it
from a list of message numbers; `get_input_entity` returns the input peer unchanged. Nothing
connects, nothing leaves the process. The thread part (`GetRepliesRequest`, slice 4) answers
from the same list; `foreign` adds a message of another chat (a discussion group) to it.

The request classes the two methods may send are exactly `GetHistoryRequest` and
`GetRepliesRequest`. `messages.getReplies` is a read of functional spec 017, decision 1;
this test records that, so the read-only allowlist of `tests/test_read_only.py` gets no
entry for it.
"""

import copy
import datetime
from typing import Any

import pytest
from history_stub import history_page
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.UTC)
SUPERGROUP = ChatInfo(-1000000000005, ChatKind.SUPERGROUP, "Client Project X", None, False)
GROUP = ChatInfo(-3, ChatKind.GROUP, "New Client Y", None, False)
OTHER_CHAT = types.PeerChannel(99)  # a discussion group: another chat
PEERS = {
    SUPERGROUP.chat_id: (types.InputPeerChannel(5, 1), types.PeerChannel(5)),
    GROUP.chat_id: (types.InputPeerChat(3), types.PeerChat(3)),
}


class StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(
        self,
        chat: ChatInfo,
        numbers: list[int],
        *,
        empty: int | None,
        clamp: bool,
        foreign: int | None = None,
    ):
        super().__init__(StringSession(), 1, "0" * 32)
        self.chat = chat
        peer = PEERS[chat.chat_id][1]
        self.history: list[Any] = [
            types.MessageEmpty(id=n, peer_id=peer)
            if n == empty
            else types.Message(
                id=n,
                peer_id=OTHER_CHAT if n == foreign else peer,
                date=T0,
                message=f"text {n}",
            )
            for n in sorted(numbers, reverse=True)
        ]
        self.clamp = clamp
        self.requests: list[Any] = []

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        # A copy: Telethon moves the offset of the same request object for the next chunk.
        self.requests.append(copy.copy(request))
        page = history_page(
            self.history,
            offset_id=request.offset_id,
            add_offset=request.add_offset,
            limit=request.limit,
            clamp=self.clamp,
        )
        if self.chat.kind is ChatKind.SUPERGROUP:
            return types.messages.ChannelMessages(
                pts=1, count=len(self.history), messages=page, topics=[], chats=[], users=[]
            )
        return types.messages.Messages(messages=page, topics=[], chats=[], users=[])


def _setup(
    chat: ChatInfo,
    numbers: list[int],
    *,
    empty: int | None = None,
    clamp: bool = False,
    foreign: int | None = None,
) -> tuple[TelethonReader, StubClient, Readable]:
    client = StubClient(chat, numbers, empty=empty, clamp=clamp, foreign=foreign)
    reader = TelethonReader(client)
    reader._peers[chat.chat_id] = PEERS[chat.chat_id][0]  # type: ignore[attr-defined]
    return reader, client, Access(parse("")).check(chat)


CHATS = pytest.mark.parametrize("chat", [SUPERGROUP, GROUP], ids=["channel-answer", "plain-answer"])


@CHATS
async def test_up_to_sends_one_history_request_from_n_plus_one(chat: ChatInfo) -> None:
    reader, client, readable = _setup(chat, list(range(1, 101)))
    found = await reader.messages_up_to(readable, message=50, limit=7)
    assert [m.id for m in found] == [50, 49, 48, 47, 46, 45, 44]
    assert len(client.requests) == 1
    (request,) = client.requests
    assert type(request) is functions.messages.GetHistoryRequest
    assert (request.offset_id, request.add_offset, request.limit) == (51, 0, 7)


@CHATS
async def test_after_sends_history_request_from_n_plus_one_with_minus_k(chat: ChatInfo) -> None:
    reader, client, readable = _setup(chat, list(range(1, 101)))
    chunk = await reader.messages_after(readable, after=50, limit=6)
    assert [m.id for m in chunk.messages] == [51, 52, 53, 54, 55, 56]
    assert chunk.end is False
    request = client.requests[0]
    assert type(request) is functions.messages.GetHistoryRequest
    assert (request.offset_id, request.add_offset, request.limit) == (51, -6, 6)
    assert {type(r) for r in client.requests} == {functions.messages.GetHistoryRequest}


@CHATS
async def test_reverse_clamp_keeps_only_newer(chat: ChatInfo) -> None:
    # Near the newest message the server fills the page with older messages (96 to 98).
    reader, client, readable = _setup(chat, list(range(1, 101)), clamp=True)
    chunk = await reader.messages_after(readable, after=98, limit=5)
    assert [m.id for m in chunk.messages] == [99, 100]
    assert chunk.end is True
    assert {type(r) for r in client.requests} == {functions.messages.GetHistoryRequest}


@CHATS
async def test_message_empty_at_n_gives_no_target(chat: ChatInfo) -> None:
    reader, _, readable = _setup(chat, list(range(1, 101)), empty=50)
    found = await reader.messages_up_to(readable, message=50, limit=3)
    assert 50 not in [m.id for m in found]
    assert found[0].id == 49  # a channel answer may fetch one more chunk to fill the limit


async def test_thread_sends_one_replies_request_with_root() -> None:
    reader, client, readable = _setup(SUPERGROUP, list(range(1, 101)))
    chunk = await reader.messages_after(readable, after=50, limit=6, thread=40)
    assert [m.id for m in chunk.messages] == [51, 52, 53, 54, 55, 56]
    (request,) = client.requests
    assert type(request) is functions.messages.GetRepliesRequest
    assert (request.msg_id, request.offset_id, request.add_offset, request.limit) == (
        40,
        51,
        -6,
        6,
    )


async def test_thread_drops_another_chat() -> None:
    """Row d, thread path: a thread answer holding a message of the discussion group (another
    chat) loses it."""
    reader, _, readable = _setup(SUPERGROUP, list(range(1, 101)), foreign=53)
    chunk = await reader.messages_after(readable, after=50, limit=6, thread=40)
    assert 53 not in [m.id for m in chunk.messages]
    assert [m.id for m in chunk.messages] == [51, 52, 54, 55, 56]


@CHATS
async def test_only_history_and_replies_requests_are_sent(chat: ChatInfo) -> None:
    """`messages.getReplies` is a read (functional spec 017, decision 1): across every
    case, the two methods send exactly these two request classes and nothing else."""
    reader, client, readable = _setup(chat, list(range(1, 101)), empty=30, clamp=True)
    await reader.messages_up_to(readable, message=50, limit=7)
    await reader.messages_up_to(readable, message=30, limit=3)
    await reader.messages_after(readable, after=50, limit=6)
    await reader.messages_after(readable, after=98, limit=5)
    if chat.kind is ChatKind.SUPERGROUP:
        await reader.messages_after(readable, after=50, limit=6, thread=40)
        sent = {type(r) for r in client.requests}
        assert sent == {
            functions.messages.GetHistoryRequest,
            functions.messages.GetRepliesRequest,
        }
    else:
        assert {type(r) for r in client.requests} == {functions.messages.GetHistoryRequest}
