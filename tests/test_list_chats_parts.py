"""The next part of `list_chats` (spec 060, AC-3, AC-7, AC-8)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from fakes import FakeTelegram
from list_chats_world import NOW, call, chat, lists, numbers, scene

from tg_reader import chat_list, errors


def next_part(text: str) -> str | None:
    found = re.search(r'next_part "([^"]+)"', text)
    return None if found is None else found[1]


def moved_to_now(fake: FakeTelegram, *wanted: int) -> None:
    """A new message in each of the chats `wanted`, after the first part was made."""
    later = NOW + timedelta(minutes=1)
    fake.dialogs = [
        chat(c.chat_id, minutes=int((NOW - later).total_seconds() // 60))
        if c.chat_id in wanted
        else c
        for c in fake.dialogs
    ]


async def test_three_parts_show_each_chat_once(tmp_path: Path) -> None:
    fake = scene(*(chat(n, minutes=n) for n in range(45, 0, -1)))
    path = lists(tmp_path)
    seen: list[int] = []
    more: list[str] = []
    value = None
    for _ in range(3):
        text = await call(fake, path, next_part=value)
        seen += numbers(text)
        more += re.findall(r"^\d+ more chats?\.", text, re.MULTILINE)
        value = next_part(text)
    assert seen == list(range(1, 46))
    assert more == ["25 more chats.", "5 more chats."]
    assert value is None


async def test_same_second_chats_are_not_skipped(tmp_path: Path) -> None:
    fake = scene(chat(3, minutes=5), chat(1, minutes=5), chat(2, minutes=5), chat(4, minutes=None))
    path = lists(tmp_path)
    seen: list[int] = []
    value = None
    for _ in range(4):
        text = await call(fake, path, limit=1, next_part=value)
        seen += numbers(text)
        value = next_part(text)
    assert seen == [1, 2, 3, 4]


async def test_moved_chats_are_counted_not_shown(tmp_path: Path) -> None:
    fake = scene(*(chat(n, minutes=n) for n in (1, 2, 3, 4)))
    path = lists(tmp_path)
    first = await call(fake, path, limit=2)
    moved_to_now(fake, 1, 4)
    second = await call(fake, path, limit=2, next_part=next_part(first))
    assert numbers(second) == [3]
    assert "2 chats got new messages since " in second
    assert second.split("\n")[-1].startswith("Went on from next_part: only chats with a last ")


async def test_the_later_part_with_nothing_left_has_no_header(tmp_path: Path) -> None:
    fake = scene(chat(1, minutes=1), chat(2, minutes=2))
    path = lists(tmp_path)
    first = await call(fake, path, limit=1)
    moved_to_now(fake, 2)
    second = await call(fake, path, limit=1, next_part=next_part(first))
    lines = second.split("\n")
    assert lines[0] == "No more chats."
    assert lines[1].startswith("1 chat got new messages since ")
    assert lines[2].startswith("Went on from next_part: ")


async def test_made_up_position_is_only_a_position(tmp_path: Path) -> None:
    fake = scene(chat(1, minutes=1), chat(2, minutes=2), chat(3, minutes=None))
    text = await call(fake, lists(tmp_path, excluded="1\n"), next_part="0.0.0")
    assert numbers(text) == [3]
    assert text.endswith("Went on from next_part: only the chats after its point are listed.")


@pytest.mark.parametrize("value", ["abc", "", "1.2", "1.2.3.4", "1.2.3\n", "-1.2.3"])
async def test_a_wrong_value_is_refused_before_telegram(tmp_path: Path, value: str) -> None:
    fake = scene(chat(1))
    assert await call(fake, lists(tmp_path), next_part=value) == errors.BAD_NEXT_PART
    assert fake.calls == []


def test_position_text_round_trip() -> None:
    position = chat_list.ListPosition(1781032240, -2001, 1781075140)
    assert chat_list.parse_position(position.text()) == position


async def test_an_answer_too_long_ends_at_a_whole_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_list, "MAX_ANSWER", 600)
    fake = scene(*(chat(n, minutes=n) for n in range(1, 11)))
    path = lists(tmp_path)
    text = await call(fake, path)
    assert len(text) <= 600
    shown = numbers(text)
    assert 0 < len(shown) < 10
    assert f"{10 - len(shown)} more chats." in text
    rest = await call(fake, path, next_part=next_part(text))
    assert numbers(rest)[0] == shown[-1] + 1
