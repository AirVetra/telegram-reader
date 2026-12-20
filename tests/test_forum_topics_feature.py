"""Spec 018 (forum topics), slice 6: acceptance tests for the criteria and amendments that
had no test at the tool boundary yet.

@spec: 018-forum-topics
@regression

Every test calls a tool of the in-process MCP server built by `build_server`. Synthetic scene
only: "Family Forum" with "General" (1), "Trips" (2) and "Medical" (3), "Plain Group", "Anna
Test". No network, no real account, the in-memory keyring, a temporary exclusion list.

Criterion -> test:
 2.7 no mark-read request when reading one topic, listing topics or searching in a forum with
     unread messages (through the real `TelethonReader`, every Telegram request recorded):
     test_no_mark_read_request_in_a_forum_with_unread_messages
 amendment (ii) `read_replies` on a message of an excluded topic is refused:
     test_read_replies_on_excluded_message_refused
 amendment (iii) a public forum named by a topic line but not in the chat list is closed:
     test_public_forum_outside_chat_list_is_unchecked
 amendment (iv) a group whose topic check fails is left out of search results:
     test_unchecked_group_left_out_of_search_all_chats
 amendment (vi) search in one chat with an excluded topic stops at 3,000 messages and ends
     with the spec 010 line (through the real `TelethonReader`):
     test_search_chat_skipping_topic_ends_with_spec_010_line_at_the_cap
"""

import copy
import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.errors import TgError
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, GlobalPage, Hit, MessageInfo
from tg_reader.telegram.reader import TelethonReader

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1001000000018, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)
ANNA = ChatInfo(1000000021, ChatKind.PERSON, "Anna Test", "anna_test", False)
MEDICAL_LINE = f"topic: {FORUM.chat_id} 3 Medical\n"
EXCLUDED = "This topic is excluded by the owner, so it cannot be read."
UNCHECKED = "This chat cannot be checked for excluded topics right now, so it cannot be read."


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def serve(port: Any, tmp_path: Path, text: str = "") -> MCPServer:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "opened-chats.txt").touch()  # empty: no review gate (mode A)
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return build_server(lambda _creds: port, _no_sleep, path)


async def answer(server: MCPServer, tool: str, **args: object) -> tuple[bool, str]:
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    return bool(result.is_error), text_of(result)


async def ok(server: MCPServer, tool: str, **args: object) -> str:
    is_error, text = await answer(server, tool, **args)
    assert not is_error, (tool, args, text)
    return text


def msg(msg_id: int, topic_id: int | None, text: str = "packing list", **kw: Any) -> MessageInfo:
    return MessageInfo(
        msg_id, WHEN, "Anna Test", None, text, topic_id=topic_id, sender_source=ANNA, **kw
    )


def fake_scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [FORUM, PLAIN, ANNA]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General", last_date=WHEN),
        2: FakeTopic("Trips", last_date=WHEN),
        3: FakeTopic("Medical", last_date=WHEN),
    }
    fake.messages[FORUM.chat_id] = [msg(12, 3, "CANARY pills", reply_to=11), msg(11, 3), msg(10, 2)]
    fake.messages[PLAIN.chat_id] = [msg(5, None, "packing for the weekend")]
    return fake


# --- Functional 2.7: no mark-read request, through the real reader ----------------------

CHANNEL_ID = 1000000018  # FORUM.chat_id as Telegram's channel number
ANNA_USER = types.User(id=ANNA.chat_id, access_hash=1, first_name="Anna", last_name="Test")
FORUM_CHANNEL = types.Channel(
    id=CHANNEL_ID,
    title="Family Forum",
    photo=types.ChatPhotoEmpty(),
    date=WHEN,
    access_hash=1,
    megagroup=True,
    forum=True,
)
TOPIC_NAMES = {1: "General", 2: "Trips", 3: "Medical"}

# Requests that only read. Anything else, a mark-read request above all, fails the test.
READ_ONLY_REQUESTS = {
    "GetForumTopicsByIDRequest",
    "GetForumTopicsRequest",
    "GetRepliesRequest",
    "GetHistoryRequest",
    "SearchRequest",
    "SearchGlobalRequest",
}


def _tl_message(msg_id: int, topic: int | None, text: str) -> types.Message:
    header = (
        None if topic is None else types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=topic)
    )
    return types.Message(
        id=msg_id,
        peer_id=types.PeerChannel(CHANNEL_ID),
        date=WHEN - datetime.timedelta(minutes=100 - msg_id),
        message=text,
        reply_to=header,
        from_id=types.PeerUser(ANNA.chat_id),
    )


def _tl_topic(number: int) -> types.ForumTopic:
    return types.ForumTopic(
        id=number,
        date=WHEN,
        peer=types.PeerChannel(CHANNEL_ID),
        title=TOPIC_NAMES[number],
        icon_color=0,
        top_message=number,
        read_inbox_max_id=0,
        read_outbox_max_id=0,
        unread_count=2,
        unread_mentions_count=0,
        unread_reactions_count=0,
        unread_poll_votes_count=0,
        from_id=types.PeerUser(ANNA.chat_id),
        notify_settings=types.PeerNotifySettings(),
    )


class RecordingClient(TelegramClient):  # type: ignore[misc]
    """A real `TelegramClient` that never connects: `__call__` records every request and
    answers the read requests from the scene. Any other request is recorded and answered with
    `True`, so a mark-read request shows in `requests` instead of breaking the tool."""

    def __init__(self) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.requests: list[Any] = []
        # Newest first; the forum has 6 unread messages.
        self.history = [
            _tl_message(30, 2, "packing list"),
            _tl_message(29, 3, "clinic notes"),
            _tl_message(28, None, "packing list too"),
            _tl_message(27, 2, "train times"),
            _tl_message(26, 3, "pills"),
            _tl_message(25, None, "good morning"),
        ]

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def is_user_authorized(self) -> bool:
        return True

    async def get_me(self, input_peer: bool = False) -> Any:
        return types.User(id=1, access_hash=1, first_name="Owner", phone="10000001234")

    async def get_input_entity(self, peer: Any) -> Any:
        return peer

    def iter_dialogs(self, **kwargs: Any) -> Any:
        dialog = SimpleNamespace(
            entity=FORUM_CHANNEL,
            id=FORUM.chat_id,
            name="Family Forum",
            unread_count=6,
            unread_mentions_count=0,
            date=WHEN,
            message=self.history[0],
            dialog=SimpleNamespace(unread_mark=None, notify_settings=None),
        )
        items = [dialog] if kwargs["folder"] == 0 else []

        async def gen() -> Any:
            for item in items:
                yield item

        return gen()

    def _messages(self, request: Any) -> list[types.Message]:
        found = list(self.history)
        offset = int(getattr(request, "offset_id", 0) or 0)
        if offset:
            found = [m for m in found if m.id < offset]
        if isinstance(request, functions.messages.GetRepliesRequest):
            found = [
                m for m in found if (m.reply_to and m.reply_to.reply_to_msg_id) == request.msg_id
            ]
        if isinstance(request, functions.messages.SearchRequest):
            words = (request.q or "").casefold().split()
            found = [m for m in found if all(w in m.message.casefold() for w in words)]
            if request.top_msg_id is not None:
                found = [
                    m
                    for m in found
                    if (m.reply_to and m.reply_to.reply_to_msg_id) == request.top_msg_id
                ]
        return found[: int(request.limit)]

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(copy.copy(request))
        match request:
            case functions.messages.GetForumTopicsByIDRequest():
                topics = [_tl_topic(n) for n in request.topics if n in TOPIC_NAMES]
                return types.messages.ForumTopics(
                    count=len(topics), topics=topics, messages=[], chats=[], users=[], pts=1
                )
            case functions.messages.GetForumTopicsRequest():
                topics = [_tl_topic(n) for n in TOPIC_NAMES]
                return types.messages.ForumTopics(
                    count=3,
                    topics=topics,
                    messages=[_tl_message(n, n, "first") for n in TOPIC_NAMES],
                    chats=[],
                    users=[],
                    pts=1,
                )
            case (
                functions.messages.GetHistoryRequest()
                | functions.messages.GetRepliesRequest()
                | functions.messages.SearchRequest()
            ):
                found = self._messages(request)
                return types.messages.ChannelMessages(
                    pts=1,
                    count=len(found),
                    messages=found,
                    topics=[],
                    chats=[FORUM_CHANNEL],
                    users=[ANNA_USER],
                )
            case functions.messages.SearchGlobalRequest():
                found = [m for m in self.history if request.q.casefold() in m.message.casefold()]
                return types.messages.Messages(
                    messages=found, topics=[], chats=[FORUM_CHANNEL], users=[ANNA_USER]
                )
        return True


@pytest.mark.parametrize("excluded", ["", MEDICAL_LINE], ids=["no-excluded-topic", "medical"])
async def test_no_mark_read_request_in_a_forum_with_unread_messages(
    tmp_path: Path, excluded: str
) -> None:
    """Functional 2.7: given a forum group with unread messages, when Claude reads one topic,
    lists topics or searches, then no request that marks anything as read is sent.

    @spec: 018-forum-topics
    @regression
    """
    client = RecordingClient()
    server = serve(TelethonReader(client), tmp_path, excluded)

    topic = await ok(server, "read_messages", chat=FORUM.chat_id, topic=2)
    assert "#30  " in topic and "#27  " in topic and "topic: Trips (2)" in topic
    topics = await ok(server, "list_topics", chat=FORUM.chat_id)
    assert "2  Trips  last " in topics
    in_topic = await ok(server, "search_chat", chat=FORUM.chat_id, words="packing", topic=2)
    assert "#30  " in in_topic and "#28  " not in in_topic
    whole = await ok(server, "search_chat", chat=FORUM.chat_id, words="packing")
    assert "#30  " in whole and "#28  " in whole
    everywhere = await ok(server, "search_all_chats", words="packing")
    assert "In: Family Forum" in everywhere

    sent = [type(r).__name__ for r in client.requests]
    assert {"GetRepliesRequest", "GetForumTopicsRequest", "SearchRequest"} <= set(sent)
    marking = [name for name in sent if name.startswith("Read") or "Mark" in name]
    assert marking == [], f"mark-read requests sent: {marking}"
    assert set(sent) <= READ_ONLY_REQUESTS, set(sent) - READ_ONLY_REQUESTS


# --- Amendment (ii): replies to a message of an excluded topic --------------------------


async def test_read_replies_on_excluded_message_refused(tmp_path: Path) -> None:
    """Amendment (ii): `read_replies` on a message of an excluded topic answers "This topic is
    excluded by the owner, so it cannot be read." and shows nothing of it.

    @spec: 018-forum-topics
    @regression
    """
    server = serve(fake_scene(), tmp_path, MEDICAL_LINE)
    assert await answer(server, "read_replies", chat=FORUM.chat_id, message=11) == (
        True,
        EXCLUDED,
    )
    _, open_reply = await answer(server, "read_replies", chat=FORUM.chat_id, message=10)
    assert "CANARY" not in open_reply and "Medical" not in open_reply


# --- Amendment (iii): a public forum outside the chat list ------------------------------


async def test_public_forum_outside_chat_list_is_unchecked(tmp_path: Path) -> None:
    """Amendment (iii): a group named by a topic line that is not in the owner's chat list (a
    public forum read by @name, not joined) is closed with the "cannot be checked" text.

    @spec: 018-forum-topics
    @regression
    """
    fake = fake_scene()
    fake.dialogs = [PLAIN, ANNA]
    fake.public["family_forum_test"] = FORUM
    opened = await answer(
        serve(fake, tmp_path / "a", ""), "read_messages", chat="@family_forum_test"
    )
    assert opened[0] is False and "#10  " in opened[1], opened  # readable without the line
    server = serve(fake, tmp_path, MEDICAL_LINE)
    for tool, args in (
        ("read_messages", {}),
        ("read_messages", {"topic": 2}),
        ("search_chat", {"words": "packing"}),
    ):
        assert await answer(server, tool, chat="@family_forum_test", **args) == (True, UNCHECKED)


# --- Amendment (iv): an unchecked group is left out of search results -------------------


async def test_unchecked_group_left_out_of_search_all_chats(tmp_path: Path) -> None:
    """Amendment (iv): when a group's topic check fails, its results are left out of search in
    all chats; other chats still show.

    @spec: 018-forum-topics
    @regression
    """
    fake = fake_scene()
    fake.sequences["topic_titles"] = [TgError("ChannelPrivate")] * 10
    trips = msg(10, 2)
    plain = fake.messages[PLAIN.chat_id][0]
    fake.global_pages[None] = GlobalPage(
        (Hit(FORUM.chat_id, WHEN, trips), Hit(PLAIN.chat_id, WHEN, plain)), None, True
    )
    text = await ok(serve(fake, tmp_path, MEDICAL_LINE), "search_all_chats", words="packing")
    assert f"In: Plain Group (chat {PLAIN.chat_id})" in text
    assert "Family Forum" not in text and "#10  " not in text


# --- Amendment (vi): search in one chat stops at 3,000 messages -------------------------


async def test_search_chat_skipping_topic_ends_with_spec_010_line_at_the_cap(
    tmp_path: Path,
) -> None:
    """Amendment (vi): searching a forum with an excluded topic looks at no more than 3,000
    messages and then ends with "More results may exist; ask for results before <moment>."
    naming the oldest message looked at. Goes through the real `TelethonReader`.

    @spec: 018-forum-topics
    @regression
    """
    from test_forum_topics_privacy import ReaderBacked

    def dated(msg_id: int, topic: int, seconds: int) -> MessageInfo:
        when = WHEN - datetime.timedelta(seconds=seconds)
        return MessageInfo(msg_id, when, "Anna Test", None, "packing", topic_id=topic)

    fake = ReaderBacked()
    fake.dialogs = [FORUM]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General"),
        2: FakeTopic("Trips"),
        3: FakeTopic("Medical"),
    }
    # Two "Trips" hits, then 3,005 "Medical" hits; the 3,000th looked at is 2,999 s old.
    fake.messages[FORUM.chat_id] = [dated(5000, 2, 0), dated(4999, 2, 1)]
    fake.messages[FORUM.chat_id] += [dated(4998 - i, 3, 2 + i) for i in range(3005)]
    text = await ok(
        serve(fake, tmp_path, MEDICAL_LINE), "search_chat", chat=FORUM.chat_id, words="packing"
    )
    assert "#5000  " in text and "#4999  " in text and "#4998  " not in text
    assert text.split("\n")[-1] == (
        "More results may exist; ask for results before 2026-12-18 11:10:01."
    )
