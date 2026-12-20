"""Spec 024 privacy and read-only (technical spec 4.1, functional 2.6) across the four new tools
`saved_tags`, `saved_by_tag`, `chat_folders` and `folder_chats`, through the real server over a
fake Telegram: only the read kinds of technical spec 2.3 plus the tag list and the tag search are
recorded, nothing is written or marked read, an excluded folder's name and a closed chat appear in
no answer, no message text reaches `folder_chats`, and a gate removed by a test double lets the
hidden chats show (so the checks can fail).

@spec: 024-saved-tags-folders

Synthetic names and tags only; every list lives in the test's temporary folder.
"""

import datetime
from pathlib import Path

import pytest
from default_access_world import CREDS, call, lists, serve
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader import access, secrets_store
from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo, SavedTag, UnreadState

REVIEW = "mode: review\n"
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
ZEBRA = "zebra"


def at(hour: int) -> datetime.datetime:
    return datetime.datetime(2026, 12, 18, hour, 0, tzinfo=datetime.UTC)


ANNA = ChatInfo(
    42, ChatKind.PERSON, "Anna Test", "anna_test", False, contact=True,
    unread=UnreadState(2, 0, False, at(9), None),
)  # fmt: skip
FAMILY_GROUP = ChatInfo(
    -1003, ChatKind.GROUP, "Family Group", None, False,
    unread=UnreadState(1, 0, False, at(8), None),
)  # fmt: skip
BORIS = ChatInfo(
    43, ChatKind.PERSON, "Boris Test", "boris_test", False, contact=False,
    unread=UnreadState(3, 0, False, at(7), None),
)  # fmt: skip
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
# Appears after the review day, so the review gate closes it.
NEW_Y = ChatInfo(
    -1002, ChatKind.GROUP, "New Client Y", None, False,
    unread=UnreadState(5, 0, False, at(10), None),
)  # fmt: skip
# Boris is in Family too, but the excluded folder "Work" closes him in every folder.
FAMILY = FolderRule(
    "Family",
    included_ids=frozenset({ANNA.chat_id, FAMILY_GROUP.chat_id, BORIS.chat_id, NEW_Y.chat_id}),
)
WORK = FolderRule("Work", included_ids=frozenset({BORIS.chat_id}))
EXCLUDED = "folder: Work\n"
READ_LATER = SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2)
FIRE = SavedTag(key="e:🔥", emoji="🔥", title=None, count=1)
MSG_11 = MessageInfo(11, NOW - datetime.timedelta(hours=1), "Test User", None, "Trip plan")
MSG_10 = MessageInfo(10, NOW - datetime.timedelta(hours=2), "Test User", None, "Pasta recipe")
TAG_CALLS = {"list_saved_tags", "search_tagged"}
# The fake methods behind the read requests of technical spec 2.3, plus the two tag calls.
READ_KINDS = {
    "connect",
    "get_me",
    "list_dialogs",
    "list_folders",
    "notify_defaults",
    "read_messages",
    "disconnect",
    *TAG_CALLS,
}
WRITE_WORDS = ("read_history", "mark", "send", "edit", "delete", "forward", "join", "leave")


def scene() -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [ANNA, FAMILY_GROUP, BORIS, SAVED]
    fake.folders = [FAMILY, WORK]
    fake.saved_tags = [READ_LATER, FIRE]
    fake.messages[SAVED.chat_id] = [MSG_11, MSG_10]
    fake.message_tags = {11: ("e:⭐", "e:🔥"), 10: ("e:⭐",)}
    for chat in (ANNA, FAMILY_GROUP, BORIS, NEW_Y):
        fake.messages[chat.chat_id] = [MessageInfo(1, at(9), chat.name, None, f"{ZEBRA} stripes")]
    return fake


async def gated(fake: FakeTelegram, tmp_path: Path, *, excluded: str | None = None) -> MCPServer:
    """The server in review mode, seeded by a first read, then "New Client Y" appears (closed)."""
    server = serve(fake, lists(tmp_path, opened=REVIEW, excluded=excluded))
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds the record
    fake.add_chat(NEW_Y)
    return server


async def four_tools(server: MCPServer) -> list[tuple[bool, str]]:
    return [
        await call(server, "saved_tags"),
        await call(server, "saved_by_tag", tag="Read later"),
        await call(server, "chat_folders"),
        await call(server, "folder_chats", folder="Family"),
    ]


async def test_four_tools_only_read(tmp_path: Path) -> None:
    fake = scene()
    server = await gated(fake, tmp_path, excluded=EXCLUDED)
    unread_before = [chat.unread for chat in fake.dialogs]
    fake.calls.clear()
    answers = await four_tools(server)
    assert all(not is_error for is_error, _ in answers), answers
    kinds = {name for name, _ in fake.calls}
    assert kinds >= TAG_CALLS  # the tag paths ran
    assert kinds <= READ_KINDS, kinds - READ_KINDS
    assert fake.write_requests == []
    assert not any(word in name for name in kinds for word in WRITE_WORDS)
    assert [chat.unread for chat in fake.dialogs] == unread_before


async def test_reading_saved_messages_shows_no_tags_line(tmp_path: Path) -> None:
    """Row g: reading Saved Messages sends no tag request and shows no Tags line."""
    fake = scene()
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "read_messages", chat=SAVED.chat_id)
    assert not is_error
    assert "#11" in text and "#10" in text
    assert "Tags:" not in text
    assert not TAG_CALLS & {name for name, _ in fake.calls}


async def test_excluded_folder_work_in_no_answer(tmp_path: Path) -> None:
    """Row n across tools: the excluded folder's name is in no answer of the four tools."""
    fake = scene()
    server = await gated(fake, tmp_path, excluded=EXCLUDED)
    for is_error, text in await four_tools(server):
        assert not is_error, text
        assert "Work" not in text


async def test_last_message_word_not_in_folder_chats(tmp_path: Path) -> None:
    fake = scene()
    server = await gated(fake, tmp_path)
    is_error, text = await call(server, "folder_chats", folder="Family")
    assert not is_error
    assert "Anna Test" in text
    assert ZEBRA not in text.casefold()


async def test_closed_and_excluded_chats_absent(tmp_path: Path) -> None:
    """The closed "New Client Y" and "Boris Test" (closed by the excluded folder) are in no list
    and no count of the folder tools."""
    fake = scene()
    server = await gated(fake, tmp_path, excluded=EXCLUDED)
    _, folders = await call(server, "chat_folders")
    assert "Family (2 chats)" in folders.splitlines()
    _, chats = await call(server, "folder_chats", folder="Family")
    assert "Anna Test" in chats and "Family Group" in chats
    assert "New Client Y" not in chats and "Boris Test" not in chats
    assert "more" not in chats


async def test_gate_removed_canary_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Row y: with the access filter replaced by one that lets everything through, the chats
    that only the gate or the excluded folder hides show, so the checks above can fail."""
    fake = scene()
    server = await gated(fake, tmp_path, excluded=EXCLUDED)
    _, guarded = await call(server, "folder_chats", folder="Family")
    assert "New Client Y" not in guarded and "Boris Test" not in guarded
    monkeypatch.setattr(access.Access, "filter", lambda self, chats: list(chats))
    _, chats = await call(server, "folder_chats", folder="Family")
    assert "New Client Y" in chats and "Boris Test" in chats
    _, folders = await call(server, "chat_folders")
    assert "Family (4 chats)" in folders.splitlines()
