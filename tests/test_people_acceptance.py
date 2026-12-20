"""Spec 026 acceptance gaps, closed at the server boundary with the real reader code.

Two criteria needed the real `TelethonReader`, because the fake Telegram hands the server
ready-made counts and has no Telegram requests:

- functional 2.1: reactions received are the ordinary reactions only (Star reactions are not
  counted);
- functional 2.10: all three new actions send only the request kinds that reading messages
  sent before the spec, plus the list of poll voters, and nothing that marks a chat as read.

The server runs over `_Hybrid`: a fake for the chat list, with the five reading methods of
this spec handed to a real `TelethonReader` on a stub client. The stub records each request
and answers from offline Telethon objects. Nothing connects. Synthetic names only.

@spec: 026-people-analytics
@regression
"""

import copy
import datetime
from pathlib import Path
from typing import Any

from call_log_world import call
from history_stub import history_page
from people_world import FRIENDS, FRIENDS_NUMBER, logged_server, world
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types
from test_reader_history_requests import REQUEST_KINDS

from tg_reader.telegram.reader import TelethonReader

PEER = types.PeerChannel(1000000001)
ANNA = types.User(id=7, first_name="Anna", last_name="Test", access_hash=1, username="anna_test")
OWNER = types.User(id=9, first_name="Owner", last_name="Test", access_hash=2, is_self=True)
PIZZA = b"\x00"
EMOJI = types.ReactionEmoji(emoticon="\U0001f44d")


def _stamp(minutes: int) -> datetime.datetime:
    """A few hours ago, so every message is inside the default periods of the service."""
    base = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    return base - datetime.timedelta(hours=5, minutes=-minutes)


def _reactions(*pairs: tuple[Any, int]) -> types.MessageReactions:
    return types.MessageReactions(
        results=[types.ReactionCount(reaction=r, count=n) for r, n in pairs]
    )


def _poll_message() -> types.Message:
    text = types.TextWithEntities
    poll = types.Poll(
        id=5,
        hash=0,
        question=text(text="Lunch?", entities=[]),
        answers=[types.PollAnswer(text=text(text="Pizza", entities=[]), option=PIZZA)],
        public_voters=True,
    )
    results = types.PollResults(
        results=[types.PollAnswerVoters(option=PIZZA, chosen=True, voters=2)], total_voters=2
    )
    return types.Message(
        id=12,
        date=_stamp(12),
        message="",
        peer_id=PEER,
        from_id=types.PeerUser(7),
        media=types.MessageMediaPoll(poll=poll, results=results),
    )


def _text(msg_id: int, reactions: types.MessageReactions | None = None) -> types.Message:
    return types.Message(
        id=msg_id,
        date=_stamp(msg_id),
        message=f"text {msg_id}",
        peer_id=PEER,
        from_id=types.PeerUser(7),
        reactions=reactions,
    )


class _StubClient(TelegramClient):  # type: ignore[misc]
    def __init__(self, newest_first: list[types.Message]) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.history = newest_first
        self.requests: list[Any] = []

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        if isinstance(request, functions.messages.GetPollVotesRequest):
            votes = [
                types.MessagePeerVote(peer=types.PeerUser(7), option=PIZZA, date=_stamp(0)),
                types.MessagePeerVote(peer=types.PeerUser(9), option=PIZZA, date=_stamp(0)),
            ]
            return types.messages.VotesList(
                count=2, votes=votes, chats=[], users=[ANNA, OWNER], next_offset=None
            )
        if not isinstance(request, functions.messages.GetHistoryRequest):
            return True  # any other request is only recorded
        page = history_page(
            self.history,
            offset_id=request.offset_id,
            add_offset=request.add_offset,
            limit=request.limit,
            clamp=False,
        )
        return types.messages.ChannelMessages(
            pts=1, count=len(self.history), messages=page, topics=[], chats=[], users=[ANNA]
        )


def _hybrid(client: _StubClient, tmp_path: Path) -> Any:
    """The server's fake for chats and lists; the reading methods of spec 026 are real."""
    fake = world()
    reader = TelethonReader(client)
    reader._peers[FRIENDS.chat_id] = types.InputPeerChannel(1000000001, 1)  # type: ignore[attr-defined]
    for name in (
        "activity_page",
        "first_in_period",
        "messages_after",
        "poll_facts",
        "poll_votes_page",
    ):
        setattr(fake, name, getattr(reader, name))
    return logged_server(fake, tmp_path)[0]


async def test_star_reactions_are_not_counted_in_the_answer(tmp_path: Path) -> None:
    """Functional 2.1: two messages carry 3 and 4 ordinary reactions (one of them the
    owner's), one more carries 1 Star reaction only: Anna's reactions received are 7."""
    history = [
        _text(3, _reactions((types.ReactionPaid(), 1))),
        _text(2, _reactions((EMOJI, 4))),
        _text(1, _reactions((EMOJI, 3))),
    ]
    server = _hybrid(_StubClient(history), tmp_path)
    failed, text = await call(server, "people_counts", chat=int(FRIENDS_NUMBER))
    assert not failed
    assert "Anna Test (@anna_test): 3 | 0 | 0 | 7 | 0" in text.splitlines()


async def test_the_three_actions_send_only_history_and_poll_voter_requests(
    tmp_path: Path,
) -> None:
    """Functional 2.10: against the kinds saved before the spec, the only new kind is the
    list of poll voters, and nothing marks a chat as read."""
    client = _StubClient([_poll_message(), _text(2), _text(1)])
    server = _hybrid(client, tmp_path)
    for tool, args in (
        ("people_counts", {}),
        ("read_period", {}),
        ("poll_voters", {"message": 12}),
    ):
        failed, text = await call(server, tool, chat=int(FRIENDS_NUMBER), **args)
        assert not failed, (tool, text)
    sent = {type(r).__name__ for r in client.requests}
    assert "GetPollVotesRequest" in sent  # the poll voters call really reached the stub
    assert sent - set(REQUEST_KINDS) == {"GetPollVotesRequest"}
    assert not [name for name in sent if "Read" in name or "Mark" in name]
