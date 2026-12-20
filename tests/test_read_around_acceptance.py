"""Acceptance tests for spec 017, functional 2.1 (all criteria but the 2,500-character one, which
is slice 2) and 2.3, through the real MCP server over a fake Telegram (`serve`).

@spec: 017-messages-around-and-replies

The chat holds messages 1 to 100 sent one minute apart; nothing is excluded unless a criterion
says so. Synthetic names only; the lists live in `tmp_path`.
"""

import datetime
from pathlib import Path

import pytest
from default_access_world import CHAT_EXCLUDED, CREDS, call, lists, serve
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader import formatting, secrets_store
from tg_reader.telegram.models import (
    HIDDEN_FORWARD,
    HIDDEN_SENDER,
    ChatInfo,
    ChatKind,
    MessageInfo,
    UnreadState,
)

BASE = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.UTC)
TRIP = ChatInfo(-1, ChatKind.GROUP, "Test Trip Group", None, False)
CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
BORIS = ChatInfo(43, ChatKind.PERSON, "Boris Test", "boris_test", False)
TEST_CHANNEL = ChatInfo(
    -1009, ChatKind.CHANNEL, "Test Channel", "test_channel", False, joined=False
)
ASK = "Ask for between 0 and 25 messages before and after."
NO_NUMBER = "No message with this number in this chat."
START = "This is the start of the chat."
NEWEST = "This is the newest message in the chat."


def message(n: int, **extra: object) -> MessageInfo:
    fields: dict[str, object] = {
        "id": n,
        "date": BASE + datetime.timedelta(minutes=n),
        "sender_name": "Anna Test",
        "sender_username": "anna_test",
        "text": f"text {n}",
    }
    return MessageInfo(**{**fields, **extra})  # type: ignore[arg-type]


def hundred() -> list[MessageInfo]:
    return [message(n) for n in range(100, 0, -1)]


@pytest.fixture
def fake() -> FakeTelegram:
    secrets_store.save(CREDS)
    f = FakeTelegram()
    f.dialogs = [TRIP, CLIENT_X, BORIS]
    f.messages[TRIP.chat_id] = hundred()
    return f


@pytest.fixture
def server(fake: FakeTelegram, tmp_path: Path) -> MCPServer:
    return serve(fake, lists(tmp_path))


def ids(text: str) -> list[int]:
    return [int(line.split()[0][1:]) for line in text.split("\n") if line.startswith("#")]


async def window(server: MCPServer, **args: object) -> str:
    is_error, text = await call(server, "read_around", chat=TRIP.chat_id, **args)
    assert not is_error, text
    assert text.split("\n")[0] == formatting.HEADER
    return text


async def refusal(server: MCPServer, **args: object) -> str:
    args.setdefault("chat", TRIP.chat_id)
    is_error, text = await call(server, "read_around", **args)
    assert is_error
    assert formatting.HEADER not in text
    return text


async def test_around_50_defaults(server: MCPServer) -> None:
    text = await window(server, message=50)
    assert ids(text) == list(range(55, 44, -1))
    marked = [line for line in text.split("\n") if line.endswith(" (this message)")]
    assert len(marked) == 1 and marked[0].startswith("#50  ")


async def test_around_50_two_before_none_after(server: MCPServer) -> None:
    text = await window(server, message=50, messages_before=2, messages_after=0)
    assert ids(text) == [50, 49, 48]


async def test_around_3_ends_with_start_line(server: MCPServer) -> None:
    text = await window(server, message=3)
    assert ids(text) == list(range(8, 0, -1))
    assert text.split("\n")[-1] == START
    assert NEWEST not in text


async def test_around_98_has_newest_line(server: MCPServer) -> None:
    text = await window(server, message=98)
    assert ids(text) == list(range(100, 92, -1))
    assert text.split("\n")[1] == NEWEST  # right after the header
    assert START not in text


async def test_around_500_is_not_found(server: MCPServer) -> None:
    assert await refusal(server, message=500) == NO_NUMBER


async def test_around_50_none_and_none(server: MCPServer) -> None:
    text = await window(server, message=50, messages_before=0, messages_after=0)
    assert ids(text) == [50]


async def test_around_50_twenty_five_each(server: MCPServer) -> None:
    text = await window(server, message=50, messages_before=25, messages_after=25)
    assert ids(text) == list(range(75, 24, -1))


async def test_deleted_52_uses_no_place(fake: FakeTelegram, server: MCPServer) -> None:
    fake.messages[TRIP.chat_id] = [m for m in hundred() if m.id != 52]
    text = await window(server, message=50)
    assert ids(text) == [56, 55, 54, 53, 51, 50, 49, 48, 47, 46, 45]


async def test_thirty_before_is_refused(fake: FakeTelegram, server: MCPServer) -> None:
    assert await refusal(server, message=50, messages_before=30) == ASK
    assert fake.calls == []


async def test_excluded_client_project_x(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.messages[CLIENT_X.chat_id] = hundred()
    server = serve(fake, lists(tmp_path, excluded=f"{CLIENT_X.chat_id} Client Project X\n"))
    assert await refusal(server, chat=CLIENT_X.chat_id, message=5) == CHAT_EXCLUDED
    assert not [n for n, a in fake.calls if a and a[0] == CLIENT_X.chat_id]


async def test_excluded_names_are_hidden_in_the_window(fake: FakeTelegram, tmp_path: Path) -> None:
    hidden = ChatInfo(-1002, ChatKind.GROUP, "Client Project X Board", None, False)
    person = ChatInfo(44, ChatKind.PERSON, "Client X Person", "client_x_person", False)
    fake.dialogs += [hidden, person]
    chat = hundred()
    chat[100 - 52] = message(52, forward=f"forwarded from {hidden.name}", forward_source=hidden)
    chat[100 - 48] = message(
        48, sender_name=person.name, sender_username=person.username, sender_source=person
    )
    fake.messages[TRIP.chat_id] = chat
    path = lists(tmp_path, excluded=f"{hidden.chat_id}\n{person.chat_id}\n")
    text = await window(serve(fake, path), message=50)
    assert ids(text) == list(range(55, 44, -1))
    lines = text.split("\n")
    assert HIDDEN_FORWARD in lines
    assert next(ln for ln in lines if ln.startswith("#48  ")).endswith(f"  {HIDDEN_SENDER}")
    for name in ("Client Project X Board", "Client X Person", "client_x_person"):
        assert name not in text


async def test_test_channel_not_joined_is_read_without_joining(
    fake: FakeTelegram, server: MCPServer
) -> None:
    fake.public["test_channel"] = TEST_CHANNEL
    fake.messages[TEST_CHANNEL.chat_id] = [message(n) for n in range(20, 0, -1)]
    is_error, text = await call(server, "read_around", chat="@test_channel", message=10)
    assert not is_error, text
    assert ids(text) == list(range(15, 4, -1))
    assert fake.public["test_channel"].joined is False
    assert all(TEST_CHANNEL.chat_id != c.chat_id for c in fake.dialogs)
    assert not [n for n, _ in fake.calls if "join" in n]
    assert fake.write_requests == []


async def test_unread_chat_gets_no_mark_read_request(fake: FakeTelegram, tmp_path: Path) -> None:
    unread = ChatInfo(
        -1,
        ChatKind.GROUP,
        "Test Trip Group",
        None,
        False,
        unread=UnreadState(7, 0, False, BASE, None),
    )
    fake.dialogs = [unread, CLIENT_X, BORIS]
    await window(serve(fake, lists(tmp_path)), message=97)
    assert fake.write_requests == []
    names = {name for name, _ in fake.calls}
    assert not [n for n in names if any(w in n for w in ("mark", "read", "send", "history"))]
    assert {"messages_up_to", "messages_after"} <= names


async def test_reply_to_40_line_unchanged(fake: FakeTelegram, server: MCPServer) -> None:
    """Functional 2.3: a reply shows only "reply to 40", nothing of message 40."""
    chat = hundred()
    chat[100 - 60] = message(60, text="the answer", reply_to=40)
    fake.messages[TRIP.chat_id] = chat
    text = await window(server, message=60, messages_before=0, messages_after=0)
    lines = text.split("\n")
    start = lines.index(next(ln for ln in lines if ln.startswith("#60  ")))
    assert lines[start + 1 : start + 4] == ["reply to 40", "  the answer", "no link"]
    assert "text 40" not in text
    assert "#40" not in text


async def test_long_window_keeps_target_and_is_shortened(
    fake: FakeTelegram, server: MCPServer
) -> None:
    """Functional 2.1: every message holds 2,500 characters."""
    fake.messages[TRIP.chat_id] = [message(n, text="y" * 2500) for n in range(100, 0, -1)]
    text = await window(server, message=50, messages_before=25, messages_after=25)
    assert len(text) < 40_000
    assert 50 in ids(text)
    marked = [line for line in text.split("\n") if line.endswith(" (this message)")]
    assert len(marked) == 1 and marked[0].startswith("#50  ")
    texts = [line for line in text.split("\n") if line.startswith("  y")]
    assert len(texts) == len(ids(text))
    assert all(line.endswith("… [shortened]") for line in texts)
    assert text.split("\n")[-1] == "Shortened: some of the requested messages are left out."


# Functional 2.2, replies to a message (all criteria but the channel-comments one, slice 4).

NO_REPLIES = "No replies to this message."


def replies_chat(*replies: tuple[int, int]) -> list[MessageInfo]:
    """Messages 1 to 100, newest first, where each (n, to) makes message n a reply to `to`."""
    reply_of = dict(replies)
    return [
        message(n, reply_to=reply_of[n]) if n in reply_of else message(n) for n in range(100, 0, -1)
    ]


async def replies_answer(server: MCPServer, **args: object) -> tuple[bool, str]:
    args.setdefault("chat", TRIP.chat_id)
    return await call(server, "read_replies", **args)


async def test_replies_51_52_60_without_61(fake: FakeTelegram, server: MCPServer) -> None:
    fake.messages[TRIP.chat_id] = replies_chat((51, 50), (52, 50), (60, 50), (61, 60))
    is_error, text = await replies_answer(server, message=50)
    assert not is_error, text
    lines = text.split("\n")
    assert lines[:3] == [formatting.HEADER, "", "Replies to message 50"]
    assert lines[3].startswith("#50  ") and lines[3].endswith("  Anna Test (@anna_test)")
    assert ids(text) == [50, 60, 52, 51]


async def test_replies_none(fake: FakeTelegram, server: MCPServer) -> None:
    assert await replies_answer(server, message=50) == (False, NO_REPLIES)


async def test_thirty_replies_limit_20(fake: FakeTelegram, server: MCPServer) -> None:
    fake.messages[TRIP.chat_id] = replies_chat(*((n, 50) for n in range(51, 81)))
    is_error, text = await replies_answer(server, message=50, limit=20)
    assert not is_error
    assert ids(text) == [50, *range(80, 60, -1)]
    assert text.split("\n")[-1] == "More replies exist; ask for replies before message 61."


async def test_two_pages_repeat_no_reply(fake: FakeTelegram, server: MCPServer) -> None:
    """Row p: the second page starts below the paging number; no reply appears twice."""
    fake.messages[TRIP.chat_id] = replies_chat(*((n, 50) for n in range(51, 81)))
    first = (await replies_answer(server, message=50, limit=20))[1]
    is_error, second = await replies_answer(server, message=50, limit=20, before_message=61)
    assert not is_error
    assert ids(second) == [50, *range(60, 50, -1)]
    assert "More replies" not in second
    assert not set(ids(first)[1:]) & set(ids(second)[1:])


async def test_replies_to_500_not_found(fake: FakeTelegram, server: MCPServer) -> None:
    assert await replies_answer(server, message=500) == (True, NO_NUMBER)


async def test_replies_in_excluded_chat(fake: FakeTelegram, tmp_path: Path) -> None:
    fake.messages[CLIENT_X.chat_id] = replies_chat((6, 5))
    server = serve(fake, lists(tmp_path, excluded=f"{CLIENT_X.chat_id} Client Project X\n"))
    assert await replies_answer(server, chat=CLIENT_X.chat_id, message=5) == (True, CHAT_EXCLUDED)
    assert not [n for n, a in fake.calls if a and a[0] == CLIENT_X.chat_id]


async def test_reply_by_excluded_person_is_hidden(fake: FakeTelegram, tmp_path: Path) -> None:
    person = ChatInfo(44, ChatKind.PERSON, "Client X Person", "client_x_person", False)
    fake.dialogs.append(person)
    chat = replies_chat((51, 50))
    chat[100 - 52] = message(
        52,
        sender_name=person.name,
        sender_username=person.username,
        sender_source=person,
        reply_to=50,
    )
    fake.messages[TRIP.chat_id] = chat
    server = serve(fake, lists(tmp_path, excluded=f"{person.chat_id}\n"))
    is_error, text = await replies_answer(server, message=50)
    assert not is_error
    assert ids(text) == [50, 52, 51]
    assert next(ln for ln in text.split("\n") if ln.startswith("#52  ")).endswith(
        f"  {HIDDEN_SENDER}"
    )
    assert "Client X Person" not in text and "client_x_person" not in text


async def test_channel_post_comments_are_not_replies(fake: FakeTelegram, tmp_path: Path) -> None:
    """Row c (functional 2.2): the comments under post 10 live in the discussion group, another
    chat; a channel never asks for a thread, so no comment is shown."""
    news = ChatInfo(-1010, ChatKind.CHANNEL, "Test News Channel", None, False)
    talk = ChatInfo(-1011, ChatKind.SUPERGROUP, "Test News Talk", None, False)
    fake.dialogs += [news, talk]
    fake.messages[news.chat_id] = [message(n) for n in range(20, 0, -1)]
    fake.messages[talk.chat_id] = [
        message(n, text=f"comment text {n}", reply_to=10) for n in range(40, 30, -1)
    ]
    fake.discussions[news.chat_id] = talk.chat_id
    server = serve(fake, lists(tmp_path))
    assert await replies_answer(server, chat=news.chat_id, message=10) == (False, NO_REPLIES)
    assert [a[3] for n, a in fake.calls if n == "messages_after"] == [None]
