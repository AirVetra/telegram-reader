"""Whole-feature acceptance tests for spec 008, through the in-process MCP server.

@spec: 008-unread-overview-people-first
@regression

These tests prove each acceptance criterion of the functional spec at the outer boundary: the MCP
tool `unread_chats` built by `build_server`, a scripted FakeTelegram, the in-memory keyring.
Expected texts are written out from the functional spec, not taken from the code. Helpers come
from the spec 006 acceptance file. The stdio fake has no bot and no Saved Messages chat, so the
scenes below are the tool-boundary proof for those kinds.

Criterion -> test (11 criteria; "real account" = only the owner's account can show it, the nearest
automated test is named):

 1 Channel 10:00, person 08:00 ......... test_1_a_person_is_above_a_newer_channel
 2 Person, bot, supergroup (spec 009) ... test_2_person_then_bot_then_supergroup_any_time
 3 Saved Messages marked, channel ...... test_3_saved_messages_is_above_the_channel
 4 Two groups, two channels ............ test_4_without_one_to_one_chats_the_order_is_by_time
 5 Person with no message .............. test_5_no_message_is_last_in_the_people_part
 6 25 channels, 3 persons, no number ... test_6_persons_fill_the_first_lines_and_the_numbers_hold
 7 Muted person, muted included ........ test_7_a_muted_person_is_above_the_channel
 8 Period of 24 hours .................. test_8_a_period_keeps_the_order
 9 Type "people" ....................... test_9_type_people_is_newest_first
   Order rule, ties (not a criterion) ... test_ties_are_ordered_by_chat_number_smallest_first
10 Real account, no type, no period .... real account; nearest:
   test_10_no_group_or_channel_line_comes_before_a_person_bot_or_saved_messages_line
11 Setup guide .......................... test_search_all_acceptance.py::
   test_the_setup_guide_describes_the_overview_of_unread_chats (checked there against the README;
   not repeated here)
"""

from fakes import unread_chat
from test_unread_chats_acceptance import (  # noqa: F401 - signed_in is autouse
    ago,
    answer,
    chat_lines,
    fake_with,
    many,
    person,
    signed_in,
)

from tg_reader.telegram.models import ChatKind


def names(text: str) -> list[str]:
    """The chat names of the chat lines, in order (the name is the third part of a line)."""
    return [line.split("  ")[2] for line in chat_lines(text)]


async def test_1_a_person_is_above_a_newer_channel() -> None:
    channel = unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, last=ago(hours=1))
    friend = person(2, "Test Friend", last=ago(hours=3))
    text = await answer(fake_with(channel, friend))
    assert names(text) == ["Test Friend", "Test News"]


async def test_2_person_then_bot_then_supergroup_any_time() -> None:
    fake = fake_with(
        unread_chat(-1002, ChatKind.SUPERGROUP, "Test Super", count=5, last=ago(minutes=5)),
        person(2, "Test Friend", last=ago(hours=3)),
        unread_chat(3, ChatKind.BOT, "Test Helper Bot", count=1, last=ago(hours=1)),
    )
    lines = chat_lines(await answer(fake))
    assert len(lines) == 3
    assert lines[0].split("  ")[1:3] == ["person", "Test Friend"]
    assert lines[1].split("  ")[1:3] == ["bot", "Test Helper Bot"]
    assert lines[2].split("  ")[1:3] == ["supergroup", "Test Super"]


async def test_3_saved_messages_is_above_the_channel() -> None:
    saved = unread_chat(
        99, ChatKind.SAVED_MESSAGES, "Owner Own Name", count=0, marked_unread=True, last=ago(days=2)
    )
    channel = unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, last=ago(hours=1))
    lines = chat_lines(await answer(fake_with(channel, saved)))
    assert lines[0].split("  ")[1:3] == ["saved messages", "Saved Messages"]
    assert lines[1].split("  ")[1:3] == ["channel", "Test News"]


async def test_4_without_one_to_one_chats_the_order_is_by_time() -> None:
    fake = fake_with(
        unread_chat(-1, ChatKind.GROUP, "Test Group Old", count=1, last=ago(hours=5)),
        unread_chat(-2, ChatKind.CHANNEL, "Test Channel New", count=1, last=ago(minutes=10)),
        unread_chat(-3, ChatKind.CHANNEL, "Test Channel Old", count=1, last=ago(hours=4)),
        unread_chat(-4, ChatKind.GROUP, "Test Group New", count=1, last=ago(hours=1)),
    )
    assert names(await answer(fake)) == [
        "Test Channel New",
        "Test Group New",
        "Test Channel Old",
        "Test Group Old",
    ]


async def test_5_no_message_is_last_in_the_people_part() -> None:
    fake = fake_with(
        unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, last=ago(minutes=5)),
        person(2, "Test Marked", count=0, marked_unread=True),
        person(3, "Test Writer", last=ago(days=1)),
    )
    lines = chat_lines(await answer(fake))
    assert [ln.split("  ")[2] for ln in lines] == ["Test Writer", "Test Marked", "Test News"]
    assert "last (none)" in lines[1]


async def test_6_persons_fill_the_first_lines_and_the_numbers_hold() -> None:
    channels = many(25, ChatKind.CHANNEL, first=100)
    persons = [
        unread_chat(i, ChatKind.PERSON, f"Test Person {i}", count=1, last=ago(days=2, hours=i))
        for i in (1, 2, 3)
    ]
    text = await answer(fake_with(*channels, *persons))
    lines = chat_lines(text)
    assert [ln.split("  ")[1] for ln in lines[:3]] == ["person", "person", "person"]
    assert len(lines) == 20
    assert text.splitlines()[-1].startswith("8 more chats have unread messages")


async def test_7_a_muted_person_is_above_the_channel() -> None:
    fake = fake_with(
        unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, mute=False, last=ago(hours=1)),
        person(2, "Test Muted Friend", mute=True, last=ago(hours=5)),
    )
    lines = chat_lines(await answer(fake, include_muted=True))
    assert [ln.split("  ")[2] for ln in lines] == ["Test Muted Friend", "Test News"]
    assert lines[0].endswith("  muted")


async def test_8_a_period_keeps_the_order() -> None:
    fake = fake_with(
        unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, last=ago(hours=1)),
        person(2, "Test Friend", last=ago(hours=2)),
    )
    assert names(await answer(fake, since_hours=24)) == ["Test Friend", "Test News"]


async def test_9_type_people_is_newest_first() -> None:
    fake = fake_with(
        person(1, "Test Older", last=ago(hours=5)),
        person(2, "Test Newer", last=ago(hours=1)),
    )
    assert names(await answer(fake, chat_type="people")) == ["Test Newer", "Test Older"]


async def test_10_no_group_or_channel_line_comes_before_a_person_bot_or_saved_messages_line() -> (
    None
):
    fake = fake_with(
        unread_chat(-1, ChatKind.CHANNEL, "Test Channel", count=1, last=ago(minutes=1)),
        unread_chat(-2, ChatKind.GROUP, "Test Group", count=1, last=ago(minutes=2)),
        unread_chat(-3, ChatKind.SUPERGROUP, "Test Super", count=1, last=ago(minutes=3)),
        unread_chat(4, ChatKind.BOT, "Test Helper Bot", count=1, last=ago(hours=9)),
        person(5, "Test Friend", last=ago(days=3)),
        unread_chat(
            6, ChatKind.SAVED_MESSAGES, "Owner Own Name", count=0, marked_unread=True, last=None
        ),
    )
    kinds = [ln.split("  ")[1] for ln in chat_lines(await answer(fake))]
    one_to_one = {"person", "bot", "saved messages"}
    assert len(kinds) == 6
    assert kinds[:3] != [] and set(kinds[:3]) <= one_to_one
    assert set(kinds[3:]) == {"group", "supergroup", "channel"}


async def test_ties_are_ordered_by_chat_number_smallest_first() -> None:
    same = ago(hours=2)
    fake = fake_with(
        person(30, "Test Third", last=same),
        person(10, "Test First", last=same),
        person(20, "Test Second", last=same),
        person(5, "Test None B", count=0, marked_unread=True),
        person(4, "Test None A", count=0, marked_unread=True),
    )
    assert names(await answer(fake)) == [
        "Test First",
        "Test Second",
        "Test Third",
        "Test None A",
        "Test None B",
    ]
