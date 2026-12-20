"""Whole-feature acceptance tests for spec 009, through the in-process MCP server.

@spec: 009-unread-overview-bots-after-people
@regression

These tests prove each acceptance criterion of the functional spec at the outer boundary: the MCP
tool `unread_chats` built by `build_server`, a scripted FakeTelegram, the in-memory keyring.
Expected texts are written out from the functional spec, not taken from the code. Helpers come
from the acceptance files of specs 006 and 008. The stdio fake has no bot and no Saved Messages
chat, so the scenes below are the tool-boundary proof for those kinds.

Criterion -> test (13 criteria; "real account" = only the owner's account can show it, the nearest
automated test is named):

 1 Bot 10:00, person 08:00 ............ test_1_a_person_is_above_a_newer_bot
 2 Person, bot, supergroup newest ..... test_2_person_then_bot_then_supergroup
 3 Saved Messages marked, newer bot ... test_3_saved_messages_is_above_a_newer_bot
 4 Two bots ........................... test_4_the_newer_bot_is_listed_first
 5 Bot, newer channel ................. test_5_a_bot_is_above_a_newer_channel
 6 Type "people" ...................... test_6_type_people_lists_the_person_then_the_bot
 7 25 bots, 3 persons, no number ...... test_7_persons_fill_the_first_lines_and_the_numbers_hold
 8 Muted person, muted included ....... test_8_a_muted_person_is_above_a_newer_bot
 9 Bot A no message, Bot B unread ..... test_9_a_bot_with_no_message_is_last_in_the_bot_part
10 Period of 24 hours ................. test_10_a_period_keeps_the_order
11 Types "groups" and "channels" ...... test_11_groups_and_channels_stay_newest_first
12 Real account, 100 chats, muted in .. real account; nearest:
   test_12_the_three_parts_hold_with_all_kinds_muted_and_100_chats
13 Setup guide ........................ test_search_all_acceptance.py::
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


def kinds(text: str) -> list[str]:
    """The types of the chat lines, in order (the type is the second part of a line)."""
    return [line.split("  ")[1] for line in chat_lines(text)]


async def test_1_a_person_is_above_a_newer_bot() -> None:
    fake = fake_with(
        unread_chat(1, ChatKind.BOT, "Test Bot", count=1, last=ago(hours=2)),
        person(2, "Test Friend", last=ago(hours=4)),
    )
    assert names(await answer(fake)) == ["Test Friend", "Test Bot"]


async def test_2_person_then_bot_then_supergroup() -> None:
    fake = fake_with(
        unread_chat(-1002, ChatKind.SUPERGROUP, "Test Super", count=5, last=ago(minutes=5)),
        unread_chat(3, ChatKind.BOT, "Test Helper Bot", count=1, last=ago(hours=1)),
        person(2, "Test Friend", last=ago(hours=3)),
    )
    lines = chat_lines(await answer(fake))
    assert len(lines) == 3
    assert lines[0].split("  ")[1:3] == ["person", "Test Friend"]
    assert lines[1].split("  ")[1:3] == ["bot", "Test Helper Bot"]
    assert lines[2].split("  ")[1:3] == ["supergroup", "Test Super"]


async def test_3_saved_messages_is_above_a_newer_bot() -> None:
    fake = fake_with(
        unread_chat(3, ChatKind.BOT, "Test Bot", count=2, last=ago(minutes=30)),
        unread_chat(
            99,
            ChatKind.SAVED_MESSAGES,
            "Owner Own Name",
            count=0,
            marked_unread=True,
            last=ago(days=2),
        ),
    )
    lines = chat_lines(await answer(fake))
    assert lines[0].split("  ")[1:3] == ["saved messages", "Saved Messages"]
    assert lines[1].split("  ")[1:3] == ["bot", "Test Bot"]


async def test_4_the_newer_bot_is_listed_first() -> None:
    fake = fake_with(
        unread_chat(1, ChatKind.BOT, "Test Bot Old", count=1, last=ago(hours=5)),
        unread_chat(2, ChatKind.BOT, "Test Bot New", count=1, last=ago(hours=1)),
    )
    assert names(await answer(fake)) == ["Test Bot New", "Test Bot Old"]


async def test_5_a_bot_is_above_a_newer_channel() -> None:
    fake = fake_with(
        unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, last=ago(minutes=10)),
        unread_chat(4, ChatKind.BOT, "Test Bot", count=1, last=ago(hours=6)),
    )
    lines = chat_lines(await answer(fake))
    assert [ln.split("  ")[1:3] for ln in lines] == [["bot", "Test Bot"], ["channel", "Test News"]]


async def test_6_type_people_lists_the_person_then_the_bot() -> None:
    fake = fake_with(
        unread_chat(1, ChatKind.BOT, "Test Bot", count=1, last=ago(hours=1)),
        person(2, "Test Friend", last=ago(hours=5)),
    )
    assert names(await answer(fake, chat_type="people")) == ["Test Friend", "Test Bot"]


async def test_7_persons_fill_the_first_lines_and_the_numbers_hold() -> None:
    bots = many(25, ChatKind.BOT, first=100)
    persons = [
        unread_chat(i, ChatKind.PERSON, f"Test Person {i}", count=1, last=ago(days=2, hours=i))
        for i in (1, 2, 3)
    ]
    text = await answer(fake_with(*bots, *persons))
    lines = chat_lines(text)
    assert [ln.split("  ")[1] for ln in lines[:3]] == ["person", "person", "person"]
    assert len(lines) == 20
    assert text.splitlines()[-1].startswith("8 more chats have unread messages")


async def test_8_a_muted_person_is_above_a_newer_bot() -> None:
    fake = fake_with(
        unread_chat(1, ChatKind.BOT, "Test Bot", count=1, mute=False, last=ago(hours=1)),
        person(2, "Test Muted Friend", mute=True, last=ago(hours=5)),
    )
    lines = chat_lines(await answer(fake, include_muted=True))
    assert [ln.split("  ")[2] for ln in lines] == ["Test Muted Friend", "Test Bot"]
    assert lines[0].endswith("  muted")


async def test_9_a_bot_with_no_message_is_last_in_the_bot_part() -> None:
    fake = fake_with(
        unread_chat(1, ChatKind.BOT, "Test Bot A", count=0, marked_unread=True),
        unread_chat(2, ChatKind.BOT, "Test Bot B", count=1, last=ago(days=3)),
    )
    lines = chat_lines(await answer(fake))
    assert [ln.split("  ")[2] for ln in lines] == ["Test Bot B", "Test Bot A"]
    assert "last (none)" in lines[1]


async def test_10_a_period_keeps_the_order() -> None:
    fake = fake_with(
        unread_chat(1, ChatKind.BOT, "Test Bot", count=1, last=ago(hours=1)),
        person(2, "Test Friend", last=ago(hours=2)),
    )
    assert names(await answer(fake, since_hours=24)) == ["Test Friend", "Test Bot"]


async def test_11_groups_and_channels_stay_newest_first() -> None:
    fake = fake_with(
        unread_chat(-1, ChatKind.GROUP, "Test Group", count=1, last=ago(hours=3)),
        unread_chat(-2, ChatKind.CHANNEL, "Test Channel Old", count=1, last=ago(hours=2)),
        unread_chat(-3, ChatKind.SUPERGROUP, "Test Super", count=1, last=ago(hours=1)),
        unread_chat(-4, ChatKind.CHANNEL, "Test Channel New", count=1, last=ago(minutes=5)),
    )
    assert names(await answer(fake, chat_type="groups")) == ["Test Super", "Test Group"]
    assert names(await answer(fake, chat_type="channels")) == [
        "Test Channel New",
        "Test Channel Old",
    ]


async def test_12_the_three_parts_hold_with_all_kinds_muted_and_100_chats() -> None:
    fake = fake_with(
        unread_chat(-1, ChatKind.CHANNEL, "Test Channel", count=1, last=ago(minutes=1)),
        unread_chat(-2, ChatKind.GROUP, "Test Group", count=1, mute=True, last=ago(minutes=2)),
        unread_chat(-3, ChatKind.SUPERGROUP, "Test Super", count=1, last=ago(minutes=3)),
        unread_chat(4, ChatKind.BOT, "Test Helper Bot", count=1, last=ago(hours=9)),
        unread_chat(7, ChatKind.BOT, "Test Other Bot", count=1, mute=True, last=ago(hours=8)),
        person(5, "Test Friend", last=ago(days=3)),
        unread_chat(
            6, ChatKind.SAVED_MESSAGES, "Owner Own Name", count=0, marked_unread=True, last=None
        ),
    )
    result = kinds(await answer(fake, include_muted=True, limit=100))
    assert len(result) == 7
    assert set(result[:2]) == {"person", "saved messages"}
    assert result[2:4] == ["bot", "bot"]
    assert set(result[4:]) == {"group", "supergroup", "channel"}
