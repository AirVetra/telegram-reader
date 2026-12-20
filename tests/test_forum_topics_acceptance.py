"""Acceptance tests for spec 018, functional 2.1 (seeing the topic of a message), through the
in-process MCP server built by `build_server` with a scripted FakeTelegram.

@spec: 018-forum-topics

Criterion -> test:
 2.1 "topic: Trips (2)" in a read: test_read_shows_trips_topic
 2.1 normal group shows no topic: test_normal_group_has_no_topic_line
 2.1 deleted topic "topic: (4)": test_deleted_topic_shows_number_only
 2.1 search all chats, under the chat name: test_search_all_shows_topic_under_chat_name
 2.1 first topic "topic: General (1)": test_general_topic_label
 2.2 three topics listed with times: test_list_topics_lists_three_topics_with_times
 2.2 normal group "This chat has no topics.": test_list_topics_of_normal_group
 2.3 topic 2 gives the 3 Trips messages: test_read_topic_by_number
 2.3 topic "Trips" gives the same: test_read_topic_by_name
 2.3 search with topic 1 gives the two General messages: test_search_with_general_topic
 2.3 topic 9 refused: test_read_unknown_topic_number
 2.3 two topics "Plans" refused: test_read_topic_name_not_unique
 2.3 normal group with a topic refused: test_read_normal_group_with_topic
 2.3 25 in Trips, limit 20, then the other 5: test_read_topic_in_two_parts
 2.4 topic 3 excluded refused: test_read_excluded_topic_by_number
 2.4 "Medical" by name refused: test_read_excluded_topic_by_name
 2.4 topics cannot be checked: test_read_unchecked_group
 2.4 topic 9 on the list is a mistake: test_unknown_topic_line_closes_every_chat
 2.4 whole group and topic excluded: test_whole_group_refusal_wins_over_topic
 2.2 list_topics leaves the excluded topic out: test_list_topics_leaves_excluded_topic_out
 2.4 read without a topic leaves "Medical" out: test_read_without_topic_leaves_medical_out
 2.4 search for a "Medical" word, no match: test_search_chat_medical_word_no_match
 2.4 search all chats for it, no match: test_search_all_chats_medical_word_no_match
 2.4 25 Trips and 10 Medical mixed, limit 20: test_mixed_read_returns_twenty_open_messages
 2.4 read_around on a "Medical" message refused: test_read_around_on_excluded_message_refused
 2.5 overview note with an excluded topic: test_overview_note_with_excluded_topic
 2.5 no note without one: test_overview_without_excluded_topic_has_no_note
"""

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeTelegram, FakeTopic
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.errors import TgError
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    UnreadState,
)

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
FORUM = ChatInfo(-1001000000018, ChatKind.SUPERGROUP, "Family Forum", None, False, forum=True)
PLAIN = ChatInfo(-1001000000019, ChatKind.SUPERGROUP, "Plain Group", None, False)


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def serve(fake: FakeTelegram, tmp_path: Path) -> MCPServer:
    path = tmp_path / "list.txt"
    path.write_text("", encoding="utf-8")
    return build_server(lambda _creds: fake, _no_sleep, path)


async def call(server: MCPServer, tool: str, **args: object) -> str:
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    assert not result.is_error, text_of(result)
    return text_of(result)


def msg(msg_id: int, topic_id: int | None, text: str = "packing list") -> MessageInfo:
    return MessageInfo(msg_id, WHEN, "Anna Test", None, text, topic_id=topic_id)


def scene() -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [FORUM, PLAIN]
    fake.topics[FORUM.chat_id] = {
        1: FakeTopic("General"),
        2: FakeTopic("Trips"),
        3: FakeTopic("Medical"),
        4: FakeTopic("Old Plans", deleted=True),
    }
    fake.messages[FORUM.chat_id] = [msg(10, 2), msg(9, None), msg(8, 4)]
    fake.messages[PLAIN.chat_id] = [msg(5, None, "hello")]
    return fake


def block_of(text: str, msg_id: int) -> list[str]:
    start = text.index(f"#{msg_id}  ")
    return text[start:].split("\n\n")[0].split("\n")


async def test_read_shows_trips_topic(tmp_path: Path) -> None:
    text = await call(serve(scene(), tmp_path), "read_messages", chat=FORUM.chat_id)
    assert block_of(text, 10)[1] == "topic: Trips (2)"


async def test_general_topic_label(tmp_path: Path) -> None:
    text = await call(serve(scene(), tmp_path), "read_messages", chat=FORUM.chat_id)
    assert block_of(text, 9)[1] == "topic: General (1)"


async def test_normal_group_has_no_topic_line(tmp_path: Path) -> None:
    text = await call(serve(scene(), tmp_path), "read_messages", chat=PLAIN.chat_id)
    assert "topic:" not in text
    assert block_of(text, 5) == ["#5  2026-12-18 12:00  Anna Test", "  hello", "no link"]


async def test_deleted_topic_shows_number_only(tmp_path: Path) -> None:
    text = await call(serve(scene(), tmp_path), "read_messages", chat=FORUM.chat_id)
    assert block_of(text, 8)[1] == "topic: (4)"


async def test_search_all_shows_topic_under_chat_name(tmp_path: Path) -> None:
    fake = scene()
    fake.global_pages[None] = GlobalPage((Hit(FORUM.chat_id, WHEN, msg(10, 2)),), None, True)
    text = await call(serve(fake, tmp_path), "search_all_chats", words="packing")
    lines = text.split("\n")
    at = lines.index(f"In: Family Forum (chat {FORUM.chat_id})")
    assert lines[at + 1].startswith("#10  ")
    assert lines[at + 2] == "topic: Trips (2)"


async def test_list_topics_lists_three_topics_with_times(tmp_path: Path) -> None:
    fake = scene()
    del fake.topics[FORUM.chat_id][4]
    for n, hours in ((1, 3), (2, 1), (3, 2)):
        topic = fake.topics[FORUM.chat_id][n]
        fake.topics[FORUM.chat_id][n] = FakeTopic(
            topic.name, last_date=WHEN - datetime.timedelta(hours=hours)
        )
    text = await call(serve(fake, tmp_path), "list_topics", chat=FORUM.chat_id)
    assert text.split("\n")[1:] == [
        "2  Trips  last 2026-12-18 11:00",
        "3  Medical  last 2026-12-18 10:00",
        "1  General  last 2026-12-18 09:00",
    ]


async def test_list_topics_of_normal_group(tmp_path: Path) -> None:
    result = await serve(scene(), tmp_path).call_tool("list_topics", {"chat": PLAIN.chat_id})
    assert isinstance(result, CallToolResult)
    assert result.is_error
    assert text_of(result) == "This chat has no topics."


# --- 2.3 reading and searching one topic -----------------------------------------------


def topic_scene() -> FakeTelegram:
    """3 messages in "Trips" and 5 in "General"; the word "museum" in two General messages and
    one Trips message."""
    fake = scene()
    fake.messages[FORUM.chat_id] = [
        msg(20, 2, "museum tickets"),
        msg(19, None, "museum on Sunday"),
        msg(18, None, "hello all"),
        msg(17, 2, "train times"),
        msg(16, None, "museum is closed"),
        msg(15, None, "dinner"),
        msg(14, 2, "hotel"),
        msg(13, None, "good night"),
    ]
    return fake


async def refusal(server: MCPServer, tool: str, **args: object) -> str:
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    assert result.is_error
    return text_of(result)


def ids(text: str) -> list[int]:
    return [int(line[1:].split()[0]) for line in text.split("\n") if line.startswith("#")]


async def test_read_topic_by_number(tmp_path: Path) -> None:
    text = await call(serve(topic_scene(), tmp_path), "read_messages", chat=FORUM.chat_id, topic=2)
    assert ids(text) == [20, 17, 14]


async def test_read_topic_by_name(tmp_path: Path) -> None:
    server = serve(topic_scene(), tmp_path)
    text = await call(server, "read_messages", chat=FORUM.chat_id, topic="Trips")
    assert ids(text) == [20, 17, 14]


async def test_search_with_general_topic(tmp_path: Path) -> None:
    server = serve(topic_scene(), tmp_path)
    text = await call(server, "search_chat", chat=FORUM.chat_id, words="museum", topic=1)
    assert ids(text) == [19, 16]


async def test_read_unknown_topic_number(tmp_path: Path) -> None:
    server = serve(topic_scene(), tmp_path)
    text = await refusal(server, "read_messages", chat=FORUM.chat_id, topic=9)
    assert text == "No topic with this number in this chat."


async def test_read_topic_name_not_unique(tmp_path: Path) -> None:
    fake = topic_scene()
    fake.topics[FORUM.chat_id][5] = FakeTopic("Plans")
    fake.topics[FORUM.chat_id][6] = FakeTopic("Plans")
    text = await refusal(serve(fake, tmp_path), "read_messages", chat=FORUM.chat_id, topic="Plans")
    assert text == "More than one topic has this name; use the topic number."


async def test_read_unknown_topic_name(tmp_path: Path) -> None:
    server = serve(topic_scene(), tmp_path)
    text = await refusal(server, "search_chat", chat=FORUM.chat_id, words="x", topic="Holidays")
    assert text == "No topic with this name in this chat."


async def test_read_normal_group_with_topic(tmp_path: Path) -> None:
    server = serve(topic_scene(), tmp_path)
    text = await refusal(server, "read_messages", chat=PLAIN.chat_id, topic=2)
    assert text == "This chat has no topics."


async def test_read_topic_in_two_parts(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FORUM.chat_id] = [
        msg(200 - i, 2 if i % 2 == 0 else None, f"note {i}") for i in range(50)
    ]
    server = serve(fake, tmp_path)
    first = await call(server, "read_messages", chat=FORUM.chat_id, topic=2, limit=20)
    shown = ids(first)
    assert len(shown) == 20
    assert first.endswith(f"More messages exist; ask for messages before {shown[-1]}.")
    rest = await call(
        server, "read_messages", chat=FORUM.chat_id, topic=2, limit=20, before_message=shown[-1]
    )
    assert ids(rest) == [160, 158, 156, 154, 152]
    assert "More messages exist" not in rest


# --- Functional 2.4 (slice 4, first task: the list and access) -----------------


def serve_with_list(fake: FakeTelegram, tmp_path: Path, text: str) -> MCPServer:
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return build_server(lambda _creds: fake, _no_sleep, path)


MEDICAL_LINE = f"topic: {FORUM.chat_id} 3 Medical\n"


async def test_read_excluded_topic_by_number(tmp_path: Path) -> None:
    server = serve_with_list(scene(), tmp_path, MEDICAL_LINE)
    for topic in (3, "3"):
        text = await refusal(server, "read_messages", chat=FORUM.chat_id, topic=topic)
        assert text == "This topic is excluded by the owner, so it cannot be read."


async def test_read_excluded_topic_by_name(tmp_path: Path) -> None:
    fake = scene()
    fake.topics[FORUM.chat_id][5] = FakeTopic("medical")  # an open topic with the same name
    server = serve_with_list(fake, tmp_path, MEDICAL_LINE)
    for tool in ("read_messages", "search_chat"):
        args: dict[str, object] = {"chat": FORUM.chat_id, "topic": "Medical"}
        if tool == "search_chat":
            args["words"] = "packing"
        text = await refusal(server, tool, **args)
        assert text == "This topic is excluded by the owner, so it cannot be read."


async def test_read_unchecked_group(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["topic_titles"] = TgError("ChannelPrivate")
    server = serve_with_list(fake, tmp_path, MEDICAL_LINE)
    text = await refusal(server, "read_messages", chat=FORUM.chat_id)
    assert text == (
        "This chat cannot be checked for excluded topics right now, so it cannot be read."
    )


async def test_unknown_topic_line_closes_every_chat(tmp_path: Path) -> None:
    server = serve_with_list(scene(), tmp_path, f"# list\ntopic: {FORUM.chat_id} 9\n")
    text = await refusal(server, "read_messages", chat=PLAIN.chat_id)
    assert text == (
        f"The exclusion list has a problem on line 2: chat {FORUM.chat_id} has no topic 9. "
        "Nothing can be read until it is fixed."
    )


async def test_whole_group_refusal_wins_over_topic(tmp_path: Path) -> None:
    server = serve_with_list(scene(), tmp_path, MEDICAL_LINE + f"{FORUM.chat_id}\n")
    for args in ({}, {"topic": 3}):
        text = await refusal(server, "read_messages", chat=FORUM.chat_id, **args)
        assert text == "This chat is excluded by the owner, so it cannot be read."


async def test_list_topics_leaves_excluded_topic_out(tmp_path: Path) -> None:
    server = serve_with_list(scene(), tmp_path, MEDICAL_LINE)
    text = await call(server, "list_topics", chat=FORUM.chat_id)
    assert "Trips" in text and "General" in text
    assert "Medical" not in text


# --- Functional 2.4 (the rest) and 2.5 (slice 4) ------------------------------------


def medical_scene() -> FakeTelegram:
    fake = scene()
    fake.messages[FORUM.chat_id] = [
        msg(12, 3, "CANARY pills"), msg(11, 2), msg(10, 3, "CANARY clinic"), msg(9, None)
    ]  # fmt: skip
    return fake


async def test_read_without_topic_leaves_medical_out(tmp_path: Path) -> None:
    server = serve_with_list(medical_scene(), tmp_path, MEDICAL_LINE)
    text = await call(server, "read_messages", chat=FORUM.chat_id)
    assert "#11  " in text and "#9  " in text
    assert "CANARY" not in text and "#12  " not in text and "#10  " not in text


async def test_search_chat_medical_word_no_match(tmp_path: Path) -> None:
    server = serve_with_list(medical_scene(), tmp_path, MEDICAL_LINE)
    text = await call(server, "search_chat", chat=FORUM.chat_id, words="CANARY")
    assert text == 'No messages in this chat contain "CANARY".'


async def test_search_all_chats_medical_word_no_match(tmp_path: Path) -> None:
    fake = medical_scene()
    medical = [m for m in fake.messages[FORUM.chat_id] if m.topic_id == 3]
    fake.global_pages[None] = GlobalPage(
        tuple(Hit(FORUM.chat_id, m.date, m) for m in medical), None, True
    )
    server = serve_with_list(fake, tmp_path, MEDICAL_LINE)
    text = await call(server, "search_all_chats", words="CANARY")
    assert text == 'No messages in your chats contain "CANARY".'


async def test_mixed_read_returns_twenty_open_messages(tmp_path: Path) -> None:
    fake = scene()
    mixed = [msg(100 - i, 3 if i % 7 in (1, 4) and i < 35 else 2) for i in range(35)]
    assert sum(m.topic_id == 3 for m in mixed) == 10
    fake.messages[FORUM.chat_id] = mixed
    server = serve_with_list(fake, tmp_path, MEDICAL_LINE)
    text = await call(server, "read_messages", chat=FORUM.chat_id, limit=20)
    shown = [m for m in mixed if f"#{m.id}  " in text]
    assert len(shown) == 20
    assert all(m.topic_id == 2 for m in shown)
    assert "Medical" not in text


async def test_read_around_on_excluded_message_refused(tmp_path: Path) -> None:
    server = serve_with_list(medical_scene(), tmp_path, MEDICAL_LINE)
    text = await refusal(server, "read_around", chat=FORUM.chat_id, message=10)
    assert text == "This topic is excluded by the owner, so it cannot be read."


def unread_scene() -> FakeTelegram:
    fake = scene()
    forum = replace(FORUM, unread=UnreadState(6, 0, False, WHEN, False, False))
    fake.dialogs = [forum, PLAIN]
    return fake


def forum_line(text: str) -> str:
    (line,) = [x for x in text.split("\n") if x.startswith(str(FORUM.chat_id))]
    return line


NOTE = "  (a topic is excluded; the count may include it)"


async def test_overview_note_with_excluded_topic(tmp_path: Path) -> None:
    server = serve_with_list(unread_scene(), tmp_path, MEDICAL_LINE)
    assert forum_line(await call(server, "unread_chats")).endswith(NOTE)


async def test_overview_without_excluded_topic_has_no_note(tmp_path: Path) -> None:
    plain = forum_line(await call(serve(unread_scene(), tmp_path), "unread_chats"))
    assert "topic" not in plain
    noted = forum_line(
        await call(serve_with_list(unread_scene(), tmp_path, MEDICAL_LINE), "unread_chats")
    )
    assert noted == plain + NOTE
