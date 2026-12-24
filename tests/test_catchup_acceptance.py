"""Spec 041, acceptance criteria that cross several rules, at the tool boundary.

@spec: 041-what-i-missed
"""

from pathlib import Path

from catchup_world import ask, chat, in_lines, msg, person, shown_numbers, world

from tg_reader.telegram.models import ChatKind


async def test_ac28_chat_with_a_period_ignores_the_other_inputs(tmp_path: Path) -> None:
    club = chat(-5, ChatKind.GROUP, "Maria Club Test", count=1, mute=True)
    maria = person(1, "Maria", count=1, hours=30)
    fake = world(club, maria, texts={-5: [msg(7)], 1: [msg(3, hours=30)]})
    is_error, text = await ask(
        fake,
        tmp_path,
        chat="Maria",
        per_chat=3,
        since_hours=24,
        limit=1,
        chat_type="channels",
        folder="No Such Folder",
        include_muted=False,
    )
    assert not is_error
    assert [line.split(" (")[0] for line in in_lines(text)] == ["In: Maria", "In: Maria Club Test"]
    assert "No unread messages to show in this period." in text
    assert shown_numbers(text) == [7]
    assert "list_folders" not in [name for name, _ in fake.calls]
