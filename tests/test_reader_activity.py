"""Reader units for spec 026: `activity_page` and its helpers (technical spec 2.3, 4.1).

Offline Telethon messages and a stub `iter_messages` (`tests/history_stub.py`); the contract
test runs the real `iter_messages` against a stub server. Synthetic names only.
"""

import copy
import datetime
from typing import Any
from unittest.mock import MagicMock

from history_stub import iter_messages_stub
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telethon.tl.custom import Message as CustomMessage

from tg_reader.access import Access, Readable, parse
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader, _reaction_total

T0 = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
OTHER = types.PeerChannel(77)  # a discussion group, for example
ANNA = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1, username="anna_test")


def _readable() -> Readable:
    return Access(parse("")).check(GROUP)


def _msg(mid: int, **fields: Any) -> CustomMessage:
    peer = fields.pop("peer", types.PeerChat(3))
    msg = CustomMessage(
        id=mid, peer_id=peer, date=T0 + datetime.timedelta(minutes=mid), message="x", **fields
    )
    msg._sender = ANNA
    return msg


def _reader(messages: list[Any]) -> tuple[TelethonReader, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages_stub(messages, calls))
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader, calls


async def _one(msg: CustomMessage) -> Any:
    reader, _ = _reader([msg])
    page = await reader.activity_page(_readable(), before=None, newest=None, limit=10)
    return page.items[0]


def _counts(*pairs: tuple[Any, int]) -> types.MessageReactions:
    return types.MessageReactions(
        results=[types.ReactionCount(reaction=r, count=n) for r, n in pairs]
    )


async def test_a_plain_message_gives_its_counting_facts() -> None:
    item = await _one(_msg(4))
    assert (item.id, item.date, item.service, item.forwarded) == (
        4,
        T0.replace(minute=4),
        False,
        False,
    )
    assert (item.sender_name, item.sender_username) == ("Anna Test", "anna_test")
    assert item.sender_source is not None and item.sender_source.chat_id == 7
    assert (item.reply_to, item.reactions, item.topic_id) == (None, 0, None)


async def test_a_service_event_is_marked() -> None:
    item = await _one(_msg(1, action=types.MessageActionChatJoinedByLink(inviter_id=7)))
    assert item.service is True


async def test_a_forward_is_marked() -> None:
    fwd = types.MessageFwdHeader(date=T0, from_name="Someone Test")
    assert (await _one(_msg(1, fwd_from=fwd))).forwarded is True


async def test_a_reply_in_this_chat_keeps_its_target() -> None:
    assert (await _one(_msg(2, reply_to=types.MessageReplyHeader(reply_to_msg_id=1)))).reply_to == 1


async def test_reply_to_another_chat_is_no_reply() -> None:
    header = types.MessageReplyHeader(reply_to_msg_id=1, reply_to_peer_id=OTHER)
    assert (await _one(_msg(2, reply_to=header))).reply_to is None


async def test_a_reply_header_naming_this_chat_is_a_reply() -> None:
    header = types.MessageReplyHeader(reply_to_msg_id=1, reply_to_peer_id=types.PeerChat(3))
    assert (await _one(_msg(2, reply_to=header))).reply_to == 1


async def test_forum_topic_header_gives_the_topic_and_no_plain_reply() -> None:
    plain = types.MessageReplyHeader(reply_to_msg_id=9, forum_topic=True)
    answer = types.MessageReplyHeader(reply_to_msg_id=5, reply_to_top_id=9, forum_topic=True)
    first, second = await _one(_msg(3, reply_to=plain)), await _one(_msg(2, reply_to=answer))
    assert (first.topic_id, first.reply_to) == (9, None)
    assert (second.topic_id, second.reply_to) == (9, 5)


async def test_a_channel_signature_names_the_sender() -> None:
    msg = _msg(5, post_author="Olga Partner")
    msg._sender = types.Channel(
        id=5, title="Trip Channel", photo=types.ChatPhotoEmpty(), date=T0, broadcast=True
    )
    item = await _one(msg)
    assert item.sender_name == "Olga Partner"


def test_reaction_sums() -> None:
    thumbs, heart = types.ReactionEmoji(emoticon="\U0001f44d"), types.ReactionEmoji(emoticon="x")
    custom = types.ReactionCustomEmoji(document_id=5)
    assert _reaction_total(_msg(1, reactions=_counts((thumbs, 3), (heart, 1), (custom, 2)))) == 6
    assert _reaction_total(_msg(1)) == 0


def test_star_reactions_are_not_counted() -> None:
    thumbs = types.ReactionEmoji(emoticon="\U0001f44d")
    msg = _msg(1, reactions=_counts((thumbs, 3), (types.ReactionPaid(), 50)))
    assert _reaction_total(msg) == 3


def test_tag_reactions_count_zero() -> None:
    thumbs = types.ReactionEmoji(emoticon="\U0001f44d")
    reactions = types.MessageReactions(
        results=[types.ReactionCount(reaction=thumbs, count=2)], reactions_as_tags=True
    )
    assert _reaction_total(_msg(1, reactions=reactions)) == 0


async def test_paging_by_offset_id_and_the_first_page_date() -> None:
    reader, calls = _reader([_msg(i) for i in range(5, 0, -1)])
    newest = T0 + datetime.timedelta(hours=1)
    first = await reader.activity_page(_readable(), before=None, newest=newest, limit=2)
    assert [i.id for i in first.items] == [5, 4]
    assert first.end is False
    second = await reader.activity_page(_readable(), before=4, newest=None, limit=2)
    assert [i.id for i in second.items] == [3, 2]
    assert calls == [
        {"limit": 2, "offset_id": 0, "offset_date": newest},
        {"limit": 2, "offset_id": 4, "offset_date": None},
    ]


async def test_messages_of_other_chats_are_dropped() -> None:
    reader, _ = _reader([_msg(3), _msg(2, peer=OTHER), _msg(1)])
    page = await reader.activity_page(_readable(), before=None, newest=None, limit=10)
    assert [i.id for i in page.items] == [3, 1]


async def test_end_is_true_only_when_no_older_message_exists() -> None:
    reader, _ = _reader([_msg(2), _msg(1)])
    full = await reader.activity_page(_readable(), before=None, newest=None, limit=2)
    short = await reader.activity_page(_readable(), before=None, newest=None, limit=3)
    empty = await reader.activity_page(_readable(), before=1, newest=None, limit=3)
    assert (full.end, short.end, empty.end) == (False, True, True)


class _StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        return types.messages.Messages(messages=[], topics=[], chats=[], users=[])


async def test_iter_messages_with_offset_date_sends_one_history_request_with_it() -> None:
    client = _StubClient()
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    newest = T0 + datetime.timedelta(hours=1)
    page = await reader.activity_page(_readable(), before=None, newest=newest, limit=5)
    assert page.items == () and page.end is True
    assert [type(r) for r in client.requests] == [functions.messages.GetHistoryRequest]
    assert client.requests[0].offset_date == newest
    assert client.requests[0].offset_id == 0
    assert client.requests[0].limit == 5
