"""Spec 024, functional 2.7: the call log lines of the four tags and folders tools, through the
real server over a fake Telegram with a call log in a temporary folder.

@spec: 024-saved-tags-folders

Synthetic names only. The per-tool line tests live in the four acceptance files; this file holds
the two lines of the criterion, the refusals, the no-match line and the privacy scan.
"""

import datetime
from dataclasses import replace
from pathlib import Path

from call_log_world import ANNA, GROUP, line, read_log
from call_log_world import call as logged_call
from call_log_world import logged_server as plain_server
from call_log_world import scene as log_scene
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader.access import FolderRule
from tg_reader.errors import TagsNeedPremium
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo, SavedTag, UnreadState

SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
READ_LATER = SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2)
FIRE = SavedTag(key="e:🔥", emoji="🔥", title=None, count=1)
MSG_11 = MessageInfo(11, NOW - datetime.timedelta(hours=1), "Test User", None, "Trip plan")
MSG_10 = MessageInfo(10, NOW - datetime.timedelta(hours=2), "Test User", None, "Pasta recipe")
SAVED_NUMBER = str(SAVED.chat_id)


def logged_server(
    fake: FakeTelegram, tmp_path: Path, *, excluded: str | None = None
) -> tuple[MCPServer, Path]:
    """The logged server with the review gate on, so Anna and the group are open to Claude."""
    return plain_server(fake, tmp_path, excluded=excluded, opened="mode: review\n")


def world(*, folder: str = "Family", tag: SavedTag = READ_LATER, word: str = "") -> FakeTelegram:
    fake = log_scene()
    fake.dialogs.append(SAVED)
    last = UnreadState(1, 0, False, NOW, None)  # a folder lists only chats with a last message
    fake.dialogs = [replace(c, unread=last) if c in (ANNA, GROUP) else c for c in fake.dialogs]
    fake.saved_tags = [tag, FIRE]
    fake.messages[SAVED.chat_id] = [
        MessageInfo(11, MSG_11.date, "Test User", None, f"Trip plan {word}".strip()),
        MSG_10,
    ]
    fake.message_tags = {11: (tag.key, FIRE.key), 10: (tag.key,)}
    fake.folders = [FolderRule(folder, included_ids=frozenset({ANNA.chat_id, GROUP.chat_id}))]
    return fake


async def test_the_two_lines_of_functional_2_7(tmp_path: Path) -> None:
    server, folder = logged_server(world(), tmp_path)
    assert not (await logged_call(server, "saved_by_tag", tag="Read later"))[0]
    assert not (await logged_call(server, "folder_chats", folder="Family"))[0]
    lines = read_log(folder)
    assert lines == [
        line("saved_by_tag", SAVED_NUMBER, 2, "ok"),
        line("folder_chats", "-", 2, "ok"),
    ]
    text = (folder / "calls.log").read_text(encoding="utf-8")
    assert "Read later" not in text
    assert "Family" not in text


async def test_excluded_saved_messages_refuses_both_tag_tools_with_the_number(
    tmp_path: Path,
) -> None:
    server, folder = logged_server(world(), tmp_path, excluded=f"{SAVED.chat_id}\n")
    assert (await logged_call(server, "saved_tags"))[0]
    assert (await logged_call(server, "saved_by_tag", tag="Read later"))[0]
    assert read_log(folder) == [
        line("saved_tags", SAVED_NUMBER, 0, "refused"),
        line("saved_by_tag", SAVED_NUMBER, 0, "refused"),
    ]


async def test_premium_answer_is_refused_with_count_0(tmp_path: Path) -> None:
    fake = world()
    fake.errors["list_saved_tags"] = TagsNeedPremium("PremiumAccountRequired")
    fake.errors["search_tagged"] = TagsNeedPremium("PremiumAccountRequired")
    server, folder = logged_server(fake, tmp_path)
    assert (await logged_call(server, "saved_tags"))[0]
    assert (await logged_call(server, "saved_by_tag", tag="Read later"))[0]
    assert read_log(folder) == [
        line("saved_tags", SAVED_NUMBER, 0, "refused"),
        line("saved_by_tag", SAVED_NUMBER, 0, "refused"),
    ]


async def test_no_match_answer_is_ok_with_count_0(tmp_path: Path) -> None:
    fake = world()
    fake.message_tags = {}
    server, folder = logged_server(fake, tmp_path)
    assert not (await logged_call(server, "saved_by_tag", tag="Read later"))[0]
    assert read_log(folder) == [line("saved_by_tag", SAVED_NUMBER, 0, "ok")]


async def test_log_file_holds_no_tag_folder_or_word(tmp_path: Path) -> None:
    tag = SavedTag(key="e:🦘", emoji="🦘", title="Quokkatag", count=2)
    server, folder = logged_server(
        world(folder="Quokkafolder", tag=tag, word="quokkaword"), tmp_path
    )
    answers = [
        await logged_call(server, "saved_tags"),
        await logged_call(server, "saved_by_tag", tag="Quokkatag", words="quokkaword"),
        await logged_call(server, "chat_folders"),
        await logged_call(server, "folder_chats", folder="Quokkafolder"),
    ]
    assert not any(is_error for is_error, _ in answers)
    # The calls did show the planted names, so the scan below has something to find.
    assert "Quokkatag" in answers[0][1]
    assert "quokkaword" in answers[1][1]
    assert "Quokkafolder" in answers[2][1]
    text = (folder / "calls.log").read_text(encoding="utf-8").lower()
    for planted in ("quokkatag", "quokkafolder", "quokkaword", "🦘"):
        assert planted not in text
    assert len(read_log(folder)) == 4
