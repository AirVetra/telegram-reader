"""Whole-feature acceptance tests for spec 012, through the in-process MCP server.

@spec: 012-search-chat-owner-sender
@regression

The slice tests (tests/test_search_chat_owner_sender.py) prove the rules on the service function.
These tests prove each criterion of functional spec 2.1 and 2.2 at the outer boundary: the MCP
tool `search_chat` built by `build_server`, a scripted FakeTelegram, the in-memory keyring and a
fake clock. Expected texts are written out from the functional spec. The README criterion of 2.2
is checked by tests/test_readme_search_all_sender.py; the Change Log criterion is a read check.

Criterion -> test (all in this file):
 2.1 group, owner by @owner_test, newest first:
     test_the_owner_by_own_name_gives_the_two_messages_newest_first
 2.1 group, owner by the Saved Messages number:
     test_the_owner_by_saved_messages_number_gives_the_same_two
 2.1 group, no words, "owner_test" without "@":
     test_no_words_and_a_name_without_at_sign
 2.1 one-to-one chat with Anna:
     test_the_one_to_one_chat_gives_only_the_owners_message
 2.1 Saved Messages itself:
     test_saved_messages_gives_both_messages
 2.1 forwarded message:
     test_a_message_the_owner_forwarded_is_found
 2.1 period of 48 hours:
     test_a_period_of_48_hours_keeps_only_the_recent_message
 2.1 owner wrote nothing:
     test_an_owner_who_wrote_nothing_gets_the_no_match_text
 2.1 Saved Messages on the exclusion list, search in a group:
     test_the_owner_is_not_hidden_when_saved_messages_is_excluded
 2.1 Saved Messages on the exclusion list, search in Saved Messages:
     test_excluded_saved_messages_is_refused_when_searched_itself
 2.1 "@OWNER_TEST":
     test_the_at_name_in_upper_case_is_accepted
 2.1 channel run by the owner:
     test_a_channel_gives_the_no_match_text
 2.1 display name "Owner Test":
     test_the_display_name_is_not_a_sender
 2.1 excluded "Client Project X":
     test_an_excluded_chat_is_refused_before_the_sender
 2.2 channel, unknown name, hidden person:
     test_the_other_refusals_stay_the_same
 2.2 nothing marked as read:
     test_an_owner_search_marks_nothing_as_read
 2.2 setup guide: tests/test_readme_search_all_sender.py
     (test_the_readme_says_the_owner_can_be_the_sender_in_both_search_tools)
 2.2 Change Logs of specs 010 and 011: read check
 journey ("what did I write in the trip group since Monday?"):
     test_the_owner_in_the_trip_group_since_monday
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult
from test_read_messages import group, make, signed_in, text_of, utc_zone  # noqa: F401 - autouse
from test_search_chat import search, searches
from test_search_chat_filters import (
    ANNA,
    BORIS,
    CHANNEL,
    HIDDEN,
    NO_FROM_SENDER,
    OWNER,
    REFUSED_HIDDEN,
    REFUSED_NOT_PERSON,
    SUPERGROUP,
    at,
    by,
    ids,
    listing,
    names,
)

from tg_reader import formatting
from tg_reader.telegram.models import MessageInfo

NO_MATCH_TRIP = 'No messages in this chat contain "trip" with these limits.'
SAVED = 104
ANNA_CHAT = 101


@pytest.fixture
def tfake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [
        group(-1, "Test Group 1"),
        group(-2, "Client Project X"),
        SUPERGROUP,
        CHANNEL,
        ANNA,
        BORIS,
        HIDDEN,
        OWNER,
    ]
    f.messages[-1] = [
        by(OWNER, 3, at(24, 9)),
        by(ANNA, 2, at(24, 8)),
        by(OWNER, 1, at(24, 7)),
    ]
    return f


async def call(fake: FakeTelegram, path: Path | None = None, **args: object) -> CallToolResult:
    return await search(make(fake, path), **{"chat": -1, **args})


async def answer(fake: FakeTelegram, path: Path | None = None, **args: object) -> str:
    result = await call(fake, path, **args)
    assert not result.is_error, text_of(result)
    return text_of(result)


async def refused(fake: FakeTelegram, path: Path | None = None, **args: object) -> str:
    result = await call(fake, path, **args)
    assert result.is_error is True
    return text_of(result)


# --- 2.1 the owner as sender ----------------------------------------------------------------


async def test_the_owner_by_own_name_gives_the_two_messages_newest_first(
    tfake: FakeTelegram,
) -> None:
    text = await answer(tfake, words="trip", sender="@owner_test")
    assert text.split("\n") == [
        formatting.HEADER,
        "",
        "#3  2026-11-24 09:00  Saved Messages (@owner_test)",
        "  trip",
        "no link",
        "",
        "#1  2026-11-24 07:00  Saved Messages (@owner_test)",
        "  trip",
        "no link",
    ]
    assert "Anna Test" not in text


async def test_the_owner_by_saved_messages_number_gives_the_same_two(
    tfake: FakeTelegram,
) -> None:
    text = await answer(tfake, words="trip", sender=SAVED)
    assert ids(text) == [3, 1]
    assert "Anna Test" not in text


async def test_no_words_and_a_name_without_at_sign(tfake: FakeTelegram) -> None:
    text = await answer(tfake, words=None, sender="owner_test")
    assert ids(text) == [3, 1]
    assert "Anna Test" not in text


async def test_the_one_to_one_chat_gives_only_the_owners_message(tfake: FakeTelegram) -> None:
    tfake.messages[ANNA_CHAT] = [
        by(ANNA, 2, at(24, 9), "trip ticket"),
        by(OWNER, 1, at(24, 8), "trip plan"),
    ]
    text = await answer(tfake, chat=ANNA_CHAT, words="trip", sender="@owner_test")
    assert ids(text) == [1]
    assert "trip plan" in text
    assert "trip ticket" not in text


async def test_saved_messages_gives_both_messages(tfake: FakeTelegram) -> None:
    tfake.messages[SAVED] = [by(OWNER, 2, at(24, 9)), by(OWNER, 1, at(24, 8))]
    text = await answer(tfake, chat=SAVED, words="trip", sender="@owner_test")
    assert ids(text) == [2, 1]


async def test_a_message_the_owner_forwarded_is_found(tfake: FakeTelegram) -> None:
    tfake.messages[-1] = [
        MessageInfo(
            2,
            at(24, 9),
            OWNER.name,
            OWNER.username,
            "trip",
            sender_source=OWNER,
            forward="forwarded from Boris Test",
            forward_source=BORIS,
        ),
        by(BORIS, 1, at(24, 8)),
    ]
    assert ids(await answer(tfake, words="trip", sender="@owner_test")) == [2]


async def test_a_period_of_48_hours_keeps_only_the_recent_message(tfake: FakeTelegram) -> None:
    # The tool reads the real clock, so the dates are relative to now.
    now = datetime.datetime.now(datetime.UTC)
    tfake.messages[-1] = [
        by(OWNER, 2, now - datetime.timedelta(hours=10)),
        by(OWNER, 1, now - datetime.timedelta(days=14)),
    ]
    text = await answer(tfake, words="trip", sender="@owner_test", since_hours=48)
    assert ids(text) == [2]


async def test_an_owner_who_wrote_nothing_gets_the_no_match_text(tfake: FakeTelegram) -> None:
    tfake.messages[-1] = [by(ANNA, 1, at(24, 8))]
    text = await answer(tfake, words=None, sender="@owner_test")
    assert text == NO_FROM_SENDER == "No messages from this sender in this chat."


async def test_the_owner_is_not_hidden_when_saved_messages_is_excluded(
    tfake: FakeTelegram, tmp_path: Path
) -> None:
    text = await answer(tfake, listing(tmp_path, "104\n"), words="trip", sender="@owner_test")
    assert ids(text) == [3, 1]
    assert "Anna Test" not in text


async def test_excluded_saved_messages_is_refused_when_searched_itself(
    tfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "104\n")
    text = await refused(tfake, path, chat=SAVED, words="trip", sender="@owner_test")
    assert text == "This chat is excluded by the owner, so it cannot be read."
    assert searches(tfake) == []


async def test_the_at_name_in_upper_case_is_accepted(tfake: FakeTelegram) -> None:
    assert ids(await answer(tfake, words="trip", sender="@OWNER_TEST")) == [3, 1]


async def test_a_channel_gives_the_no_match_text(tfake: FakeTelegram) -> None:
    tfake.messages[-1001] = [by(CHANNEL, 1, at(24, 8))]
    text = await answer(tfake, chat=-1001, words="trip", sender="@owner_test")
    assert text == NO_MATCH_TRIP


async def test_the_display_name_is_not_a_sender(tfake: FakeTelegram) -> None:
    text = await refused(tfake, words="trip", sender="Owner Test")
    assert text == "Sender not found: Owner Test."


async def test_an_excluded_chat_is_refused_before_the_sender(
    tfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "-2\n")
    text = await refused(tfake, path, chat=-2, words="trip", sender="@owner_test")
    assert text == "This chat is excluded by the owner, so it cannot be read."
    assert searches(tfake) == []


# --- 2.2 what stays the same ----------------------------------------------------------------


async def test_the_other_refusals_stay_the_same(tfake: FakeTelegram, tmp_path: Path) -> None:
    tfake.senders["test_channel"] = CHANNEL
    path = listing(tmp_path, "103\n")
    assert await refused(tfake, path, words="trip", sender="@test_channel") == REFUSED_NOT_PERSON
    assert await refused(tfake, path, words="trip", sender="@nobody_test_404") == (
        "Sender not found: @nobody_test_404."
    )
    assert await refused(tfake, path, words="trip", sender="@hidden_test") == REFUSED_HIDDEN
    assert searches(tfake) == []


async def test_an_owner_search_marks_nothing_as_read(tfake: FakeTelegram) -> None:
    await answer(tfake, words="trip", sender="@owner_test")
    assert set(names(tfake)) <= {
        "connect",
        "get_me",
        "list_dialogs",
        "search_messages",
        "disconnect",
        "export_peers",
    }


# --- the whole feature ----------------------------------------------------------------------


async def test_the_owner_in_the_trip_group_since_monday(
    tfake: FakeTelegram, tmp_path: Path
) -> None:
    """Monday is 23 November 2026; the tool reads the real clock, so use a start date."""
    tfake.messages[-1] = [
        by(OWNER, 4, at(24, 9), "trip bags"),
        by(ANNA, 3, at(24, 8), "trip bags too"),
        by(OWNER, 2, at(23, 10), "trip map"),
        by(OWNER, 1, at(20, 10), "trip old"),
    ]
    path = listing(tmp_path, "104\n")
    text = await answer(tfake, path, words="trip", sender="@owner_test", since="2026-11-23")
    assert ids(text) == [4, 2]
    assert "trip old" not in text and "Anna Test" not in text
