"""Missed calls in the unanswered list (spec 025, functional 2.2), through the tool.

@spec: 025-readable-non-text

Times follow the real clock, as in the spec 019 acceptance tests. Synthetic names only.
"""

from pathlib import Path

from fakes import unread_chat
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture
from test_unanswered_chats_acceptance import (
    ago,
    answer,
    fake_with,
    lines_of,
    person,
    signed_in,  # noqa: F401 - autouse fixture
)

from tg_reader.telegram.models import CallInfo, CallResult, ChatKind

MISSED = CallInfo(video=False, outgoing=False, result=CallResult.MISSED, duration=None)


async def test_missed_call_line_in_full() -> None:
    when = ago(hours=6)
    text = await answer(fake_with(person(2001, "Anna Test", when, last_call=MISSED)))
    assert lines_of(text) == [
        f"2001  Anna Test  last {when:%Y-%m-%d %H:%M}  waiting 6 hours, missed call"
    ]


async def test_missed_video_call_words() -> None:
    call = CallInfo(video=True, outgoing=False, result=CallResult.MISSED, duration=None)
    text = await answer(fake_with(person(1, "Anna Test", ago(hours=6), last_call=call)))
    assert lines_of(text)[0].endswith(", missed video call")


async def test_declined_call_says_missed_call() -> None:
    call = CallInfo(video=False, outgoing=False, result=CallResult.DECLINED, duration=None)
    text = await answer(fake_with(person(1, "Anna Test", ago(hours=6), last_call=call)))
    assert lines_of(text)[0].endswith(", missed call")


async def test_answered_call_is_not_listed() -> None:
    call = CallInfo(video=False, outgoing=False, result=CallResult.ANSWERED, duration=30)
    fake = fake_with(person(1, "Anna Test", ago(hours=6), last_call=call))
    assert "Anna Test" not in await answer(fake)


async def test_outgoing_unanswered_call_is_not_listed() -> None:
    call = CallInfo(video=False, outgoing=True, result=CallResult.NOT_ANSWERED, duration=None)
    fake = fake_with(person(2, "Boris Test", ago(hours=6), last_out=True, last_call=call))
    assert "Boris Test" not in await answer(fake)


async def test_owner_text_after_missed_call_is_not_listed() -> None:
    # The last message is the owner's text: it carries no call.
    fake = fake_with(person(1, "Anna Test", ago(hours=6), last_out=True))
    assert "Anna Test" not in await answer(fake)


async def test_text_after_missed_call_has_no_call_words() -> None:
    text = await answer(fake_with(person(1, "Anna Test", ago(hours=6))))
    assert lines_of(text)[0].endswith("waiting 6 hours")
    assert "call" not in text


async def test_missed_call_muted_and_archived() -> None:
    fake = fake_with(
        person(1, "Anna Test", ago(hours=6), mute=True, archived=True, last_call=MISSED)
    )
    assert lines_of(await answer(fake))[0].endswith("missed call, muted, archived")


async def test_missed_call_6_hours_ago_does_not_meet_48_hours() -> None:
    fake = fake_with(person(1, "Anna Test", ago(hours=6), last_call=MISSED))
    assert await answer(fake, min_waiting_hours=48) == "No unanswered chats with these limits."


async def test_excluded_missed_call_is_not_shown_nor_counted(tmp_path: Path) -> None:
    fake = fake_with(
        person(1, "Clara Test", ago(hours=1), last_call=MISSED),
        person(2, "Anna Test", ago(hours=2), last_call=MISSED),
    )
    path = tmp_path / "excluded-chats.txt"
    path.write_text("1\n", encoding="utf-8")
    text = await answer(fake, path, limit=1)
    assert [ln.split("  ")[1] for ln in lines_of(text)] == ["Anna Test"]
    assert "more chat" not in text


async def test_pinned_message_by_the_other_person_is_listed_without_call_words() -> None:
    # "Anna pinned a message" is a service message, not a call: `last_call` stays None.
    chat = unread_chat(
        1, ChatKind.PERSON, "Anna Test", last=ago(hours=6), last_out=False, last_service=True
    )
    text = await answer(fake_with(chat))
    assert lines_of(text)[0].endswith("waiting 6 hours")
