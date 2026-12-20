"""Reader units for spec 026: `poll_votes_page` (technical spec 2.3, functional 2.4).

A stub client records the requests it gets and answers with offline Telethon objects. The
wire test runs the real `iter_messages`. Synthetic names only.
"""

import copy
import datetime
from typing import Any

import pytest
from telethon import TelegramClient
from telethon.errors import BroadcastForbiddenError, PollVoteRequiredError
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, Readable, parse
from tg_reader.errors import TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, PollVotesPage
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 18, 9, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-3, ChatKind.GROUP, "Client Project X", None, False)
A, B = b"\x00", b"\x01"
ANNA = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1, username="anna_test")
BORIS = types.User(id=8, first_name="Boris", access_hash=2)
OWNER = types.User(id=9, first_name="Owner", last_name="Test", access_hash=3, is_self=True)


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
        if isinstance(request, functions.messages.GetPollVotesRequest):
            return self.answer
        return types.messages.Messages(messages=[], topics=[], chats=[], users=[])


def _readable() -> Readable:
    return Access(parse("")).check(GROUP)


def _reader(client: _StubClient) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers[GROUP.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader


def _list(votes: list[Any], users: list[Any], next_offset: Any = None) -> types.messages.VotesList:
    return types.messages.VotesList(
        count=len(votes), votes=votes, chats=[], users=users, next_offset=next_offset
    )


async def _page(answer: Any, **kwargs: Any) -> tuple[PollVotesPage, _StubClient]:
    client = _StubClient(answer)
    args: dict[str, Any] = {"message": 5, "option": A, "offset": None, "limit": 50} | kwargs
    return await _reader(client).poll_votes_page(_readable(), **args), client


async def test_one_request_with_exactly_the_pinned_keywords() -> None:
    page, client = await _page(_list([], []), offset="3")
    assert page == PollVotesPage((), None)
    (request,) = client.requests
    assert isinstance(request, functions.messages.GetPollVotesRequest)
    assert request.id == 5 and request.limit == 50
    assert request.option == A and request.offset == "3"
    assert isinstance(request.peer, types.InputPeerChat)


async def test_no_option_and_no_offset_are_passed_as_none() -> None:
    _, client = await _page(_list([], []), option=None)
    assert client.requests[0].option is None and client.requests[0].offset is None


async def test_the_three_vote_classes_give_name_username_and_source() -> None:
    votes = [
        types.MessagePeerVote(peer=types.PeerUser(7), option=A, date=T0),
        types.MessagePeerVoteInputOption(peer=types.PeerUser(8), date=T0),
        types.MessagePeerVoteMultiple(peer=types.PeerUser(9), options=[A, B], date=T0),
    ]
    page, _ = await _page(_list(votes, [ANNA, BORIS, OWNER]))
    assert [(v.source.chat_id, v.source.kind, v.name, v.username) for v in page.votes] == [
        (7, ChatKind.PERSON, "Anna Test", "anna_test"),
        (8, ChatKind.PERSON, "Boris", None),
        (9, ChatKind.SAVED_MESSAGES, "Owner Test", None),
    ]


async def test_a_voter_missing_from_users_is_unknown_with_a_number() -> None:
    votes = [types.MessagePeerVote(peer=types.PeerUser(42), option=A, date=T0)]
    page, _ = await _page(_list(votes, [ANNA]))
    (vote,) = page.votes
    assert (vote.source.chat_id, vote.name, vote.username) == (42, "(unknown)", None)


@pytest.mark.parametrize(("sent", "passed"), [("", None), (None, None), ("7", "7")])
async def test_empty_next_offset_is_not_passed_back(sent: str | None, passed: str | None) -> None:
    page, _ = await _page(_list([], [], next_offset=sent))
    assert page.next_offset == passed


@pytest.mark.parametrize(
    ("raised", "name"),
    [
        (BroadcastForbiddenError(request=None), "BroadcastForbidden"),
        (PollVoteRequiredError(request=None), "PollVoteRequired"),
    ],
)
async def test_telegram_refusals_become_named_errors(raised: BaseException, name: str) -> None:
    client = _StubClient(error=raised)
    with pytest.raises(TgError) as info:
        await _reader(client).poll_votes_page(
            _readable(), message=5, option=A, offset=None, limit=50
        )
    assert str(info.value) == name


async def test_the_only_request_kinds_sent_are_history_and_poll_votes() -> None:
    client = _StubClient(_list([], []))
    reader = _reader(client)
    await reader.poll_facts(_readable(), message=5)
    await reader.poll_votes_page(_readable(), message=5, option=A, offset=None, limit=50)
    assert [type(r) for r in client.requests] == [
        functions.messages.GetHistoryRequest,
        functions.messages.GetPollVotesRequest,
    ]
