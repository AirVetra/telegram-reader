"""Reader units for spec 038: `reaction_facts` (technical spec 2.3).

Offline Telethon messages and a stub `iter_messages` (`tests/history_stub.py`). Synthetic
names only.
"""

import copy
import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from history_stub import iter_messages_stub
from telethon import TelegramClient
from telethon.errors import BroadcastForbiddenError, MsgIdInvalidError
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telethon.tl.custom import Message as CustomMessage

from tg_reader.access import Access, Readable, parse
from tg_reader.errors import TgError
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    ReactionCountFacts,
    ReactionFacts,
    ReactionListPage,
)
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 24, 9, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
THUMB = types.ReactionEmoji(emoticon="\U0001f44d")


def _msg(mid: int, peer: Any = None, **fields: Any) -> CustomMessage:
    return CustomMessage(id=mid, peer_id=peer or types.PeerChat(3), date=T0, message="", **fields)


def _summary(*rows: types.ReactionCount, **flags: Any) -> types.MessageReactions:
    return types.MessageReactions(results=list(rows), **flags)


def _readable() -> Readable:
    return Access(parse("")).check(GROUP)


async def _facts(
    messages: list[Any], *, message: int = 5
) -> tuple[ReactionFacts | None, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=iter_messages_stub(messages, calls))
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return await reader.reaction_facts(_readable(), message=message), calls


async def test_counts_of_all_kinds_and_one_message_read() -> None:
    summary = _summary(
        types.ReactionCount(reaction=THUMB, count=2, chosen_order=0),
        types.ReactionCount(reaction=types.ReactionCustomEmoji(document_id=7), count=1),
        types.ReactionCount(reaction=types.ReactionPaid(), count=50),
        can_see_list=True,
    )
    facts, calls = await _facts([_msg(6), _msg(5, reactions=summary)])
    assert facts == ReactionFacts(
        (
            ReactionCountFacts("e:\U0001f44d", 2, True),
            ReactionCountFacts("c:7", 1),
            ReactionCountFacts("p", 50),
        ),
        can_see_list=True,
    )
    assert calls == [{"offset_id": 6, "limit": 1}]


async def test_a_min_summary_says_nothing_about_the_owner() -> None:
    summary = _summary(types.ReactionCount(reaction=THUMB, count=1, chosen_order=0), min=True)
    facts, _ = await _facts([_msg(5, reactions=summary)])
    assert facts is not None
    assert facts.counts == (ReactionCountFacts("e:\U0001f44d", 1),)
    assert facts.can_see_list is False


async def test_tags_and_no_reactions() -> None:
    tags, _ = await _facts(
        [_msg(5, reactions=_summary(types.ReactionCount(THUMB, 1), reactions_as_tags=True))]
    )
    assert tags is not None and tags.tags is True
    empty, _ = await _facts([_msg(5)])
    assert empty == ReactionFacts()


async def test_a_missing_message_or_another_chat_gives_none() -> None:
    assert (await _facts([_msg(4)]))[0] is None
    assert (await _facts([_msg(5, peer=types.PeerChannel(99))]))[0] is None


# --- reaction_list_page ----------------------------------------------------------------------

ANNA = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1, username="anna_test")
OWNER = types.User(id=9, first_name="Owner", last_name="Test", access_hash=3, is_self=True)
TEAM = types.Channel(id=44, title="Team Test", photo=types.ChatPhotoEmpty(), date=T0)


class _StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self, answer: Any = None, error: BaseException | None = None) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []
        self.answer = answer
        self.error = error

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        if self.error is not None:
            raise self.error
        return self.answer


def _list(
    rows: list[Any], users: list[Any] | None = None, chats: list[Any] | None = None, **kw: Any
) -> types.messages.MessageReactionsList:
    return types.messages.MessageReactionsList(
        count=len(rows), reactions=rows, chats=chats or [], users=users or [], **kw
    )


def _row(peer: Any, reaction: Any = THUMB, date: Any = T0) -> types.MessagePeerReaction:
    return types.MessagePeerReaction(peer_id=peer, date=date, reaction=reaction)


async def _page(
    answer: Any = None, error: BaseException | None = None, offset: str | None = None
) -> tuple[ReactionListPage, _StubClient]:
    client = _StubClient(answer, error)
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    page = await reader.reaction_list_page(_readable(), message=5, offset=offset, limit=50)
    return page, client


async def test_one_request_with_the_pinned_keywords() -> None:
    page, client = await _page(_list([], next_offset=""), offset="3")
    assert page == ReactionListPage((), None)
    (request,) = client.requests
    assert isinstance(request, functions.messages.GetMessageReactionsListRequest)
    assert (request.id, request.limit, request.offset, request.reaction) == (5, 50, "3", None)


async def test_people_channels_paid_and_missing_users() -> None:
    rows = [
        _row(types.PeerUser(7)),
        _row(types.PeerUser(9)),
        _row(types.PeerChannel(44), types.ReactionCustomEmoji(document_id=5)),
        _row(types.PeerUser(12), date=None),
        _row(types.PeerUser(7), types.ReactionPaid()),
    ]
    page, _ = await _page(_list(rows, [ANNA, OWNER], [TEAM], next_offset="n"))
    assert [(e.source.chat_id, e.source.kind, e.name, e.username, e.key) for e in page.entries] == [
        (7, ChatKind.PERSON, "Anna Test", "anna_test", "e:\U0001f44d"),
        (9, ChatKind.SAVED_MESSAGES, "Owner Test", None, "e:\U0001f44d"),
        (-1000000000044, page.entries[2].source.kind, "Team Test", None, "c:5"),
        (12, ChatKind.PERSON, "(unknown)", None, "e:\U0001f44d"),
    ]
    assert page.entries[0].date == T0 and page.entries[3].date is None
    assert page.next_offset == "n"


@pytest.mark.parametrize(
    ("error", "name"),
    [(BroadcastForbiddenError, "BroadcastForbidden"), (MsgIdInvalidError, "MsgIdInvalid")],
)
async def test_telegram_refusals_keep_their_name(error: type[Exception], name: str) -> None:
    with pytest.raises(TgError) as found:
        await _page(error=error(None))
    assert found.value.error_name == name


async def test_the_two_reads_send_only_history_and_the_list() -> None:
    """AC24: no request reads, sends or changes a reaction."""

    class _Wire(_StubClient):
        async def __call__(
            self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
        ) -> Any:
            self.requests.append(copy.copy(request))
            if isinstance(request, functions.messages.GetMessageReactionsListRequest):
                return _list([])
            return types.messages.Messages(messages=[], topics=[], chats=[], users=[])

    client = _Wire()
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    await reader.reaction_facts(_readable(), message=5)
    await reader.reaction_list_page(_readable(), message=5, offset=None, limit=100)
    assert [type(r).__name__ for r in client.requests] == [
        "GetHistoryRequest",
        "GetMessageReactionsListRequest",
    ]


@pytest.mark.parametrize("message", [-1, 0, 2**31 - 1, 2**31, 10**20])
async def test_a_number_no_message_can_have_is_not_asked(message: int) -> None:
    facts, calls = await _facts([_msg(5)], message=message)
    assert (facts, calls) == (None, [])
