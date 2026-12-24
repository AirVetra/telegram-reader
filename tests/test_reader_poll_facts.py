"""Reader units for spec 026: `poll_facts` (technical spec 2.3, functional 2.4).

Offline Telethon messages and a stub `iter_messages` (`tests/history_stub.py`). Synthetic
names only.
"""

import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from history_stub import iter_messages_stub
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import ChatInfo, ChatKind, PollFacts
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
CHANNEL = ChatInfo(-1000000000077, ChatKind.CHANNEL, "Trip Channel", None, False)
OTHER = types.PeerChannel(99)
A, B = b"\x00", b"\x01"


def _text(value: str) -> types.TextWithEntities:
    return types.TextWithEntities(text=value, entities=[])


def _poll_media(
    *, public: bool = True, chosen: tuple[bool, bool] = (False, False), minimal: bool = False
) -> types.MessageMediaPoll:
    poll = types.Poll(
        id=5,
        question=_text("Lunch?"),
        answers=[
            types.PollAnswer(text=_text("Pizza"), option=A),
            types.PollAnswer(text=_text("Soup"), option=B),
        ],
        hash=0,
        public_voters=public,
    )
    results = types.PollResults(
        min=minimal,
        results=[
            types.PollAnswerVoters(option=A, chosen=chosen[0], voters=3),
            types.PollAnswerVoters(option=B, chosen=chosen[1], voters=1),
        ],
        total_voters=4,
    )
    return types.MessageMediaPoll(poll=poll, results=results)


def _msg(mid: int, peer: Any = None, **fields: Any) -> CustomMessage:
    return CustomMessage(
        id=mid,
        peer_id=peer or types.PeerChat(3),
        date=T0 + datetime.timedelta(minutes=mid),
        message="",
        **fields,
    )


def _readable(chat: ChatInfo = GROUP) -> Readable:
    return Access(parse("")).check(chat)


async def _facts(
    messages: list[Any], *, message: int = 5, chat: ChatInfo = GROUP
) -> tuple[PollFacts | None, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages_stub(messages, calls))
    reader = TelethonReader(client)
    reader._peers[chat.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return await reader.poll_facts(_readable(chat), message=message), calls


async def test_a_public_poll_gives_its_facts_and_reads_one_message() -> None:
    facts, calls = await _facts([_msg(6), _msg(5, media=_poll_media(chosen=(True, False)))])
    assert facts is not None
    assert (facts.is_poll, facts.from_channel, facts.public) == (True, False, True)
    assert (facts.total, facts.question, facts.owner_voted) == (4, "Lunch?", True)
    assert [(o.key, o.text, o.votes) for o in facts.options] == [(A, "Pizza", 3), (B, "Soup", 1)]
    assert calls == [{"offset_id": 6, "limit": 1}]


async def test_a_message_that_is_not_a_poll() -> None:
    facts, _ = await _facts([_msg(5)])
    assert facts == PollFacts(is_poll=False)


async def test_a_missing_message_gives_none() -> None:
    facts, _ = await _facts([_msg(4)], message=5)
    assert facts is None


async def test_a_message_of_another_chat_is_not_taken() -> None:
    facts, _ = await _facts([_msg(5, peer=OTHER, media=_poll_media())])
    assert facts is None


async def test_a_poll_in_a_channel_is_from_a_channel() -> None:
    facts, _ = await _facts(
        [_msg(5, peer=types.PeerChannel(77), media=_poll_media())], chat=CHANNEL
    )
    assert facts is not None and facts.from_channel is True


async def test_a_poll_forwarded_from_a_channel_is_from_a_channel() -> None:
    fwd = types.MessageFwdHeader(date=T0, channel_post=12)
    facts, _ = await _facts([_msg(5, media=_poll_media(), fwd_from=fwd)])
    assert facts is not None and facts.from_channel is True


async def test_a_poll_forwarded_from_a_person_is_not_from_a_channel() -> None:
    fwd = types.MessageFwdHeader(date=T0, from_name="Anna Test")
    facts, _ = await _facts([_msg(5, media=_poll_media(), fwd_from=fwd)])
    assert facts is not None and facts.from_channel is False


async def test_an_anonymous_poll_is_not_public() -> None:
    facts, _ = await _facts([_msg(5, media=_poll_media(public=False))])
    assert facts is not None and facts.public is False


async def test_a_min_result_leaves_owner_voted_unknown() -> None:
    facts, _ = await _facts([_msg(5, media=_poll_media(minimal=True))])
    assert facts is not None and facts.owner_voted is None and facts.total == 4


async def test_owner_not_voted_is_false_and_an_empty_poll_has_no_votes() -> None:
    facts, _ = await _facts([_msg(5, media=_poll_media())])
    assert facts is not None and (facts.owner_voted, facts.total) == (False, 4)
    media = _poll_media()
    media.results = types.PollResults(total_voters=0)
    empty, _ = await _facts([_msg(5, media=media)])
    assert empty is not None
    assert (empty.total, empty.owner_voted, [o.votes for o in empty.options]) == (0, False, [0, 0])


async def test_a_poll_with_plain_string_texts_is_read_too() -> None:
    media = _poll_media()
    media.poll.question = "Lunch?"
    facts, _ = await _facts([_msg(5, media=media)])
    assert facts is not None and facts.question == "Lunch?"


@pytest.mark.parametrize("message", [-1, 0, 2**31 - 1, 2**31, 10**20])
async def test_a_number_no_message_can_have_is_not_asked(message: int) -> None:
    facts, calls = await _facts([_msg(5)], message=message)
    assert (facts, calls) == (None, [])
