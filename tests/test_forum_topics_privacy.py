"""Spec 018, privacy: a message of an excluded topic never appears in any answer (tech spec
2.4, 2.6, 4.1 "Privacy", 4.2 rows a, b, c, o).

@spec: 018-forum-topics
@regression

Synthetic scene only: "Family Forum" with "General" (1), "Trips" (2) and "Medical" (3); the
exclusion list closes "Medical". The word CANARY exists only in "Medical" messages. Two
fakes: the plain `FakeTelegram`, and one whose reads and searches in one chat go through the
real `TelethonReader` over a stub Telethon client, so the reader's own skip is what is tested.
No network, no real account, the in-memory keyring.
"""

import datetime
import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.access import Readable
from tg_reader.errors import TgError
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    MessagePage,
    UnreadState,
)
from tg_reader.telegram.reader import TelethonReader

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(
    -1001000000018,
    ChatKind.SUPERGROUP,
    "Family Forum",
    None,
    False,
    unread=UnreadState(6, 0, False, WHEN, False, False),
    forum=True,
)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)
ANNA = ChatInfo(1000000021, ChatKind.PERSON, "Anna Test", "anna_test", False)
CANARY = "CANARY"
EXCLUDED = "This topic is excluded by the owner, so it cannot be read."
MEDICAL_LINE = f"topic: {FORUM.chat_id} 3 Medical\n"


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def msg(msg_id: int, topic_id: int | None, text: str, **kw: Any) -> MessageInfo:
    when = WHEN - datetime.timedelta(minutes=100 - msg_id)
    return MessageInfo(
        msg_id, when, "Anna Test", None, text, topic_id=topic_id, sender_source=ANNA, **kw
    )


# Newest first. 29, 27 and 25 are "Medical"; 25 claims to answer the open message 30 (a reply
# never leaves its topic in Telegram: this checks the filter as defence in depth).
FORUM_MESSAGES = [
    msg(30, 2, "packing list"),
    msg(29, 3, f"{CANARY} pills"),
    msg(28, None, "packing list too"),
    msg(27, 3, f"{CANARY} clinic"),
    msg(26, 2, "trip reply", reply_to=30),
    msg(25, 3, f"{CANARY} reply", reply_to=30),
    msg(24, None, "good morning"),
]


def _to_telethon(m: MessageInfo) -> CustomMessage:
    header = (
        None
        if m.topic_id is None
        else types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=m.topic_id)
    )
    out = CustomMessage(
        id=m.id,
        peer_id=types.PeerChannel(1000000018),
        date=m.date,
        message=m.text,
        reply_to=header,
    )
    out._sender = types.User(id=ANNA.chat_id, first_name="Anna", last_name="Test", access_hash=1)
    out._chat = None
    out._forward = None
    return out


class ReaderBacked(FakeTelegram):
    """Reads and word searches in one chat go through the real `TelethonReader`."""

    def _reader(self, chat_id: int) -> TelethonReader:
        newest_first = [_to_telethon(m) for m in self.messages.get(chat_id, [])]

        def iter_messages(peer: object, **kwargs: Any) -> AsyncIterator[CustomMessage]:
            offset = int(kwargs.get("offset_id", 0))
            needles = str(kwargs.get("search", "")).casefold().split()
            items = [
                m
                for m in newest_first
                if (not offset or m.id < offset) and all(n in m.message.casefold() for n in needles)
            ][: int(kwargs["limit"])]

            async def gen() -> AsyncIterator[CustomMessage]:
                for item in items:
                    yield item

            return gen()

        client = MagicMock()
        client.iter_messages = MagicMock(side_effect=iter_messages)
        reader = TelethonReader(client)
        reader._peers[chat_id] = types.InputPeerChannel(1000000018, 1)  # type: ignore[attr-defined]
        return reader

    async def read_messages(
        self,
        chat: Readable,
        *,
        limit: int,
        before: int | None,
        since: datetime.datetime | None,
        topic: int | None = None,
    ) -> MessagePage:
        if topic is not None:
            return await super().read_messages(
                chat, limit=limit, before=before, since=since, topic=topic
            )
        self._record("read_messages", chat.chat.chat_id, limit, before, since)
        return await self._reader(chat.chat.chat_id).read_messages(
            chat, limit=limit, before=before, since=since
        )

    async def search_messages(self, chat: Readable, **kwargs: Any) -> MessagePage:
        if kwargs.get("sender") is not None:
            return await super().search_messages(chat, **kwargs)
        self._record("search_messages", chat.chat.chat_id, kwargs.get("words"))
        return await self._reader(chat.chat.chat_id).search_messages(chat, **kwargs)


def scene(kind: type[FakeTelegram] = FakeTelegram) -> FakeTelegram:
    fake = kind()
    fake.dialogs = [FORUM, PLAIN, ANNA]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General", last_date=WHEN),
        2: FakeTopic("Trips", last_date=WHEN),
        3: FakeTopic("Medical", last_date=WHEN),
    }
    fake.messages[FORUM.chat_id] = list(FORUM_MESSAGES)
    fake.messages[PLAIN.chat_id] = [msg(5, None, "hello")]
    medical = [m for m in FORUM_MESSAGES if m.topic_id == 3]
    fake.global_pages[None] = GlobalPage(
        tuple(Hit(FORUM.chat_id, m.date, m) for m in medical), None, True
    )
    fake.common_chats[ANNA.chat_id] = [FORUM.chat_id]
    return fake


def serve(fake: FakeTelegram, tmp_path: Path, text: str = MEDICAL_LINE) -> MCPServer:
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return build_server(lambda _creds: fake, _no_sleep, path)


async def answer(server: MCPServer, tool: str, **args: object) -> str:
    """The text of a result or a refusal: both are answers Claude sees."""
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    return text_of(result)


# What only a "Medical" message would bring into an answer. A no-match text repeats the
# searched word itself, so the bare word is not a sign of a leak.
LEAKS = (f"{CANARY} pills", f"{CANARY} clinic", f"{CANARY} reply", "#29 ", "#27 ", "#25 ")


def clean(text: str) -> bool:
    return not any(leak in text for leak in LEAKS) and "Medical" not in text


FAKES = pytest.mark.parametrize("kind", [FakeTelegram, ReaderBacked], ids=["fake", "reader"])


# --- Rows a, b, c ------------------------------------------------------------------


@FAKES
async def test_medical_canary_absent_in_read_messages(
    tmp_path: Path, kind: type[FakeTelegram]
) -> None:
    server = serve(scene(kind), tmp_path)
    for _ in range(2):  # fresh, then cached (second call within 60 s)
        text = await answer(server, "read_messages", chat=FORUM.chat_id)
        assert "#30  " in text and "#28  " in text and "#24  " in text
        assert clean(text), text


@FAKES
async def test_medical_canary_absent_in_search_chat(
    tmp_path: Path, kind: type[FakeTelegram]
) -> None:
    server = serve(scene(kind), tmp_path)
    for _ in range(2):
        text = await answer(server, "search_chat", chat=FORUM.chat_id, words=CANARY)
        assert text == f'No messages in this chat contain "{CANARY}".'


async def test_medical_canary_absent_in_search_all_chats(tmp_path: Path) -> None:
    server = serve(scene(), tmp_path)
    for _ in range(2):
        text = await answer(server, "search_all_chats", words=CANARY)
        assert text == f'No messages in your chats contain "{CANARY}".'


# --- Every tool, with and without a topic, cached and fresh -------------------------

CALLS: list[tuple[str, dict[str, object]]] = [
    ("read_messages", {"chat": FORUM.chat_id}),
    ("read_messages", {"chat": FORUM.chat_id, "topic": 2}),
    ("read_messages", {"chat": FORUM.chat_id, "topic": 3}),
    ("read_messages", {"chat": FORUM.chat_id, "topic": "Medical"}),
    ("read_messages", {"chat": FORUM.chat_id, "topic": "medical"}),
    ("search_chat", {"chat": FORUM.chat_id, "words": CANARY}),
    ("search_chat", {"chat": FORUM.chat_id, "words": CANARY, "topic": 1}),
    ("search_chat", {"chat": FORUM.chat_id, "words": CANARY, "topic": "Medical"}),
    ("search_chat", {"chat": FORUM.chat_id, "words": "reply"}),
    ("search_chat", {"chat": FORUM.chat_id, "sender": ANNA.chat_id}),
    ("search_all_chats", {"words": CANARY}),
    ("search_all_chats", {"sender": ANNA.chat_id}),
    ("read_around", {"chat": FORUM.chat_id, "message": 28}),
    ("read_around", {"chat": FORUM.chat_id, "message": 29}),
    ("read_replies", {"chat": FORUM.chat_id, "message": 30}),
    ("read_replies", {"chat": FORUM.chat_id, "message": 29}),
    ("list_topics", {"chat": FORUM.chat_id}),
    ("unread_chats", {}),
    ("find_chats", {"text": "Family"}),
    ("unanswered_chats", {}),
]


@FAKES
async def test_no_tool_shows_the_canary_or_the_name(
    tmp_path: Path, kind: type[FakeTelegram]
) -> None:
    fake = scene(kind)
    cached = serve(fake, tmp_path)
    for tool, args in CALLS:
        for server in (cached, cached, serve(fake, tmp_path)):  # fresh, cached, fresh
            text = await answer(server, tool, **args)
            assert clean(text), (tool, args, text)
    assert fake.write_requests == []


async def test_spec_014_sender_path_skips_the_excluded_topic(tmp_path: Path) -> None:
    text = await answer(serve(scene(), tmp_path), "search_all_chats", sender=ANNA.chat_id)
    assert "#30  " in text and "#28  " in text
    assert clean(text), text


async def test_name_refusal_does_not_echo_the_name(tmp_path: Path) -> None:
    server = serve(scene(), tmp_path)
    for name in ("Medical", " MEDICAL ", "medical"):
        assert await answer(server, "read_messages", chat=FORUM.chat_id, topic=name) == EXCLUDED


# --- Row o: logs ---------------------------------------------------------------------


async def test_logs_hold_no_topic_number(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    fake = scene()
    # The topic check passes, then every later names request fails: labels log the error.
    fake.sequences["topic_titles"] = [None] + [TgError("Timeout")] * 40
    caplog.set_level(logging.DEBUG)
    server = serve(fake, tmp_path)
    for tool, args in CALLS:
        await answer(server, tool, **args)
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("tg_reader")]
    assert any("topic names unavailable" in line for line in ours)  # the scene logs something
    for line in ours:
        assert not re.search(r"\b[123]\b", line), line
        assert not any(name in line for name in ("General", "Trips", "Medical")), line


async def test_overview_note_and_whole_line_kept(tmp_path: Path) -> None:
    text = await answer(serve(scene(), tmp_path), "unread_chats")
    (line,) = [x for x in text.split("\n") if x.startswith(str(FORUM.chat_id))]
    assert line.endswith("  (a topic is excluded; the count may include it)")


async def test_unchecked_group_left_out_of_lists(tmp_path: Path) -> None:
    fake = scene()
    fake.sequences["topic_titles"] = [TgError("ChannelPrivate")] * 10
    server = serve(fake, tmp_path)
    for tool, args in (("unread_chats", {}), ("find_chats", {"text": "Family"})):
        assert "Family Forum" not in await answer(server, tool, **args)


async def test_unchecked_group_left_out_of_unanswered(tmp_path: Path) -> None:
    # `unanswered_chats` lists people only, after `Access.filter`: a group never shows, and an
    # unchecked one is removed by the same filter as an excluded chat.
    fake = scene()
    fake.sequences["topic_titles"] = [TgError("ChannelPrivate")] * 10
    assert "Family Forum" not in await answer(serve(fake, tmp_path), "unanswered_chats")
