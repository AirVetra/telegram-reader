"""The owner as sender in `search_chat` (spec 012, functional 2.1 and 2.2).

One test per criterion. The simulated "now" is 24 November 2026, 12:00 (UTC in these tests).
The synthetic owner is `OWNER` (chat 104, Saved Messages, "@owner_test").
"""

from pathlib import Path

import pytest
from fakes import FakeTelegram
from test_read_messages import group, signed_in, utc_zone  # noqa: F401 - autouse fixtures
from test_search_chat import searches
from test_search_chat_filters import (
    ANNA,
    BORIS,
    CHANNEL,
    CLIENT_X,
    HIDDEN,
    NO_FROM_SENDER,
    OWNER,
    REFUSED_HIDDEN,
    REFUSED_NOT_PERSON,
    SUPERGROUP,
    ask,
    at,
    by,
    ids,
    listing,
    names,
    refusal,
)

from tg_reader.telegram.models import MessageInfo

NO_MATCH_TRIP = 'No messages in this chat contain "trip" with these limits.'
SAVED = 104
ANNA_CHAT = 101


@pytest.fixture
def ofake() -> FakeTelegram:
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


async def test_group_by_at_name_gives_only_the_owners_two_messages(ofake: FakeTelegram) -> None:
    assert ids(await ask(ofake, words="trip", sender="@owner_test")) == [3, 1]


async def test_group_by_saved_messages_number_gives_the_same_two(ofake: FakeTelegram) -> None:
    assert ids(await ask(ofake, words="trip", sender=SAVED)) == [3, 1]
    assert searches(ofake)[0][3] == SAVED


async def test_group_with_no_words_and_name_without_at_sign(ofake: FakeTelegram) -> None:
    assert ids(await ask(ofake, words=None, sender="owner_test")) == [3, 1]


async def test_one_to_one_chat_gives_only_the_owners_message(ofake: FakeTelegram) -> None:
    ofake.messages[ANNA_CHAT] = [
        by(ANNA, 2, at(24, 9), "trip ticket"),
        by(OWNER, 1, at(24, 8), "trip plan"),
    ]
    answer = await ask(ofake, chat=ANNA_CHAT, words="trip", sender="@owner_test")
    assert ids(answer) == [1]
    assert "trip plan" in answer
    assert "trip ticket" not in answer


async def test_saved_messages_gives_both_messages(ofake: FakeTelegram) -> None:
    ofake.messages[SAVED] = [by(OWNER, 2, at(24, 9)), by(OWNER, 1, at(24, 8))]
    assert ids(await ask(ofake, chat=SAVED, words="trip", sender="@owner_test")) == [2, 1]


async def test_a_message_the_owner_forwarded_into_a_group_is_found(ofake: FakeTelegram) -> None:
    ofake.messages[-1] = [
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
    assert ids(await ask(ofake, words="trip", sender="@owner_test")) == [2]


async def test_the_period_keeps_only_the_message_of_23_november(ofake: FakeTelegram) -> None:
    ofake.messages[-1] = [by(OWNER, 2, at(23, 10)), by(OWNER, 1, at(10, 10))]
    answer = await ask(ofake, words="trip", sender="@owner_test", since_hours=48)
    assert ids(answer) == [2]


async def test_an_owner_who_wrote_nothing_gives_the_no_match_text(ofake: FakeTelegram) -> None:
    ofake.messages[-1] = [by(ANNA, 1, at(24, 8))]
    assert await ask(ofake, words=None, sender="@owner_test") == NO_FROM_SENDER


async def test_the_owner_is_not_hidden_when_saved_messages_is_on_the_list(
    ofake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "104\n")
    assert ids(await ask(ofake, path, words="trip", sender="@owner_test")) == [3, 1]


async def test_excluded_saved_messages_is_refused_when_searched_itself(
    ofake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "104\n")
    assert await refusal(ofake, path, chat=SAVED, words="trip", sender="@owner_test") == CLIENT_X
    assert searches(ofake) == []


async def test_the_at_name_in_upper_case_is_accepted(ofake: FakeTelegram) -> None:
    assert ids(await ask(ofake, words="trip", sender="@OWNER_TEST")) == [3, 1]


async def test_a_channel_with_the_owner_as_sender_gives_the_no_match_text(
    ofake: FakeTelegram,
) -> None:
    ofake.messages[-1001] = [by(CHANNEL, 1, at(24, 8))]
    answer = await ask(ofake, chat=-1001, words="trip", sender="@owner_test")
    assert answer == NO_MATCH_TRIP
    assert searches(ofake) == []


async def test_the_owners_display_name_is_not_a_sender(ofake: FakeTelegram) -> None:
    assert await refusal(ofake, words="trip", sender="Owner Test") == (
        "Sender not found: Owner Test."
    )


async def test_an_excluded_chat_is_refused_before_the_sender(
    ofake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "-2\n")
    assert await refusal(ofake, path, chat=-2, words="trip", sender="@owner_test") == CLIENT_X
    assert searches(ofake) == []


async def test_a_channel_as_sender_is_still_refused(ofake: FakeTelegram) -> None:
    ofake.senders["test_channel"] = CHANNEL
    assert await refusal(ofake, words="trip", sender="@test_channel") == REFUSED_NOT_PERSON


async def test_an_unknown_sender_is_still_refused(ofake: FakeTelegram) -> None:
    assert await refusal(ofake, words="trip", sender="@nobody_test_404") == (
        "Sender not found: @nobody_test_404."
    )


async def test_a_hidden_person_is_still_refused(ofake: FakeTelegram, tmp_path: Path) -> None:
    path = listing(tmp_path, "103\n")
    assert await refusal(ofake, path, words="trip", sender="@hidden_test") == REFUSED_HIDDEN


async def test_an_owner_search_only_reads(ofake: FakeTelegram) -> None:
    await ask(ofake, words="trip", sender="@owner_test")
    assert set(names(ofake)) <= {
        "connect",
        "get_me",
        "list_dialogs",
        "search_messages",
        "disconnect",
        "export_peers",
    }
