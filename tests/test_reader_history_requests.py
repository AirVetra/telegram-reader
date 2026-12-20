"""Spec 026, first task: the kinds of request that reading messages sends, pinned on the code
as it was before spec 026 (technical spec 4.1). Never edited afterwards; functional 2.10
compares the people tools against it.

A real `TelegramClient` whose `__call__` records each request and answers it from a list of
raw messages (text, a poll, reactions). Nothing connects. The reader converts the answer the
way it does for a real account.
"""

import copy
import datetime
from typing import Any

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

WHEN = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
PEER = types.PeerChat(3)
ANNA = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1)

# The request classes reading messages sends, by name: this list is the pin.
REQUEST_KINDS = ["GetHistoryRequest"]


def raw_history() -> list[types.Message]:
    """Newest first: a message with reactions, a poll, plain text."""
    poll = types.Poll(
        id=11,
        hash=0,
        question=types.TextWithEntities(text="Where to meet?", entities=[]),
        answers=[
            types.PollAnswer(text=types.TextWithEntities(text="Office", entities=[]), option=b"1"),
            types.PollAnswer(text=types.TextWithEntities(text="Cafe", entities=[]), option=b"2"),
        ],
    )
    reactions = types.MessageReactions(
        results=[
            types.ReactionCount(reaction=types.ReactionEmoji(emoticon="\U0001f44d"), count=3),
            types.ReactionCount(reaction=types.ReactionPaid(), count=2),
        ]
    )
    common: dict[str, Any] = {"peer_id": PEER, "from_id": types.PeerUser(7)}
    return [
        types.Message(
            id=3,
            date=WHEN + datetime.timedelta(minutes=2),
            message="Liked text",
            **common,
            reactions=reactions,
        ),
        types.Message(
            id=2,
            date=WHEN + datetime.timedelta(minutes=1),
            message="",
            media=types.MessageMediaPoll(poll=poll, results=types.PollResults()),
            **common,
        ),
        types.Message(id=1, date=WHEN, message="Plain text", **common),
    ]


class StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        page = [m for m in raw_history() if not request.offset_id or m.id < request.offset_id]
        return types.messages.Messages(
            messages=page[: request.limit], topics=[], chats=[], users=[ANNA]
        )


def setup() -> tuple[TelethonReader, StubClient, Readable]:
    client = StubClient()
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader, client, Access(parse("")).check(GROUP)


async def test_reading_messages_sends_only_the_pinned_request_kinds() -> None:
    reader, client, readable = setup()
    page = await reader.read_messages(readable, limit=20, before=None, since=None)
    assert [m.id for m in page.messages] == [3, 2, 1]
    assert page.more is False
    assert sorted({type(r).__name__ for r in client.requests}) == sorted(REQUEST_KINDS)
    assert {type(r) for r in client.requests} == {functions.messages.GetHistoryRequest}


async def test_reading_before_a_message_sends_the_same_kind_with_its_offset() -> None:
    reader, client, readable = setup()
    page = await reader.read_messages(readable, limit=1, before=3, since=None)
    assert [m.id for m in page.messages] == [2]
    assert page.more is True
    kinds = [type(r).__name__ for r in client.requests]
    assert set(kinds) == set(REQUEST_KINDS)
    assert client.requests[0].offset_id == 3
