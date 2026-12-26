"""The lines of `list_chats` (spec 060, AC-2): the line form of `folder_chats`."""

import datetime
from dataclasses import replace
from pathlib import Path

from list_chats_world import NOW, call, chat, lists, numbers, scene

from tg_reader import formatting
from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatKind, DraftInfo


async def test_lines_equal_folder_chats_lines(tmp_path: Path) -> None:
    chats = (
        chat(1001, name="Anna Test", minutes=1),
        chat(-1002000000001, ChatKind.CHANNEL, "City News Test", minutes=2, count=12, mute=True),
        chat(-2001, ChatKind.GROUP, "Family Group Test", minutes=3, count=3, mentions=1),
        chat(1002, name="Boris Test", minutes=4, marked=True),
    )
    fake = scene(*chats)
    fake.folders = [FolderRule("All", included_ids=frozenset(c.chat_id for c in chats))]
    path = lists(tmp_path)
    listed = await call(fake, path)
    assert listed == await call(fake, path, "folder_chats", folder="All")
    assert "1001  person  Anna Test  unread 0  last " in listed


def drafted(number: int, text: str = "Hi Anna", **kw: object) -> object:
    values: dict[str, object] = {"links": (), "reply_to": None, "topic_id": None, "media": False}
    values.update(kw)
    draft = DraftInfo(text, NOW - datetime.timedelta(hours=1), **values)  # type: ignore[arg-type]
    return replace(chat(number, name="Anna Test", minutes=number), draft=draft)


async def test_draft_mark_without_text(tmp_path: Path) -> None:
    fake = scene(drafted(1), chat(2, minutes=2))  # type: ignore[arg-type]
    path = lists(tmp_path)
    text = await call(fake, path)
    assert text.split("\n")[1].endswith("  draft")
    assert "Hi Anna" not in text
    only = await call(fake, path, only_drafts=True)
    assert numbers(only) == [1] and "more" not in only


async def test_draft_text_lines(tmp_path: Path) -> None:
    fake = scene(drafted(1, "First\nSecond"))  # type: ignore[arg-type]
    lines = (await call(fake, lists(tmp_path), draft_text=True)).split("\n")
    assert lines[2].startswith("  Draft of ") and lines[2].endswith(", not sent:")
    assert lines[3:] == ["  First", "  Second"]


async def test_draft_text_cut_at_500(tmp_path: Path) -> None:
    fake = scene(drafted(1, "a" * 501), drafted(2, "b" * 500))  # type: ignore[arg-type]
    text = await call(fake, lists(tmp_path), draft_text=True)
    assert "  " + "a" * 500 + formatting.SHORTENED in text
    assert "a" * 501 not in text
    assert "  " + "b" * 500 + "\n" not in text and text.endswith("  " + "b" * 500)


async def test_reply_and_media_drafts(tmp_path: Path) -> None:
    fake = scene(  # type: ignore[arg-type]
        drafted(1, "Yes", reply_to=42), drafted(2, "", media=True)
    )
    text = await call(fake, lists(tmp_path), draft_text=True)
    assert "\n  reply to 42\n  Yes" in text
    assert text.endswith("\n  [media]")


async def test_a_long_answer_of_drafts_ends_with_a_whole_chat(tmp_path: Path) -> None:
    fake = scene(*(drafted(n, "x" * 600) for n in range(1, 101)))  # type: ignore[arg-type]
    path = lists(tmp_path)
    text = await call(fake, path, limit=100, draft_text=True)
    assert len(text) <= 40_000
    shown = numbers(text)
    assert 0 < len(shown) < 100 and f"{100 - len(shown)} more chats." in text
    value = text.rsplit('next_part "', 1)[1].split('"')[0]
    rest = await call(fake, path, limit=100, draft_text=True, next_part=value)
    assert numbers(rest)[0] == shown[-1] + 1
