"""Spec 040: the reader's mapping of real Telethon rich messages. Nothing connects.

@spec: 040-rich-posts-and-hidden-links
@regression
"""

import datetime
from typing import Any

import pytest
from rich_world import p, raw, rich, t
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.errors import FloodWait
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader, _names_owner

OWNER = 777


def test_ac_21_a_name_link_inside_a_block_names_the_owner() -> None:
    block = types.PageBlockList([types.PageListItemText(types.TextMentionName(t("Anna"), OWNER))])
    assert _names_owner(raw(1, rich(block)), OWNER, "anna_test")


def test_ac_21_an_at_name_inside_a_block_names_the_owner() -> None:
    message = raw(1, rich(p(types.TextConcat([t("hi "), types.TextMention(t("@Anna_Test"))]))))
    assert _names_owner(message, OWNER, "anna_test")
    assert not _names_owner(message, OWNER, "other_test")


def test_a_rich_post_that_names_nobody() -> None:
    assert not _names_owner(raw(1, rich(p("@anna_test as plain words"))), OWNER, "anna_test")


T0 = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-1000000000037, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
PEER = types.InputPeerChannel(37, 1)


class Stub(TelegramClient):  # type: ignore[misc]
    def __init__(self, answer: list[Any] | Exception) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.answer = answer
        self.requests: list[Any] = []

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return types.messages.ChannelMessages(
            pts=1, count=len(self.answer), messages=self.answer, topics=[], chats=[], users=[]
        )


async def _full(answer: list[Any] | Exception) -> tuple[Stub, Any]:
    client = Stub(answer)
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = PEER
    readable = Access(parse("")).check(GROUP)
    return client, await reader.full_rich(readable, message=5)


async def test_the_one_request_for_the_rest_of_a_post() -> None:
    client, found = await _full([raw(5, rich(p("whole")))])
    [request] = client.requests
    assert type(request) is functions.messages.GetRichMessageRequest
    assert (request.peer, request.id) == (PEER, 5)
    assert found is not None and found.text == "whole" and not found.rich_part


@pytest.mark.parametrize(
    "answer",
    [
        [],
        [types.MessageEmpty(5, peer_id=types.PeerChannel(37))],
        [raw(6, rich(p("another number")))],
        [types.Message(id=5, peer_id=types.PeerChannel(38), date=T0, message="another chat")],
        errors.MessageIdInvalidError(None),
    ],
)
async def test_no_rest(answer: list[Any] | Exception) -> None:
    _, found = await _full(answer)
    assert found is None


async def test_a_telegram_wait_is_passed_on() -> None:
    with pytest.raises(FloodWait):
        await _full(errors.FloodWaitError(None, capture=5))
