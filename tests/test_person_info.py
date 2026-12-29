"""Spec 071, the card of one person: AC-1 to AC-3, AC-5, AC-9, AC-11, AC-14 and AC-15.

@spec: 071-person-card
"""

from dataclasses import replace
from pathlib import Path

import pytest
from list_chats_world import HEADER, chat
from person_world import (
    BOT,
    GONE,
    HIKING,
    IVAN,
    NEWS,
    SAVED,
    TALK,
    card,
    names,
    requested,
    world,
)

from tg_reader import errors, person_facts
from tg_reader.errors import (
    ChatNotFound,
    InvalidInput,
    LongWait,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.telegram.models import ChatKind, PersonFacts

SHARED_LINES = (
    "Shared groups: 2\n"
    "-1001000000002  supergroup  City Talk Test  @city_talk_test\n"
    "-3001  group  Hiking Club Test\n"
    "Telegram may not list every shared group."
)


async def refusal(fake: object, tmp_path: Path, who: str | int) -> str:
    with pytest.raises(InvalidInput) as raised:
        await card(fake, tmp_path, who)  # type: ignore[arg-type]
    return raised.value.text


@pytest.mark.parametrize("who", [IVAN.chat_id, "@ivan_test", "@IVAN_Test", str(IVAN.chat_id)])
async def test_a_person_with_a_chat(tmp_path: Path, who: str | int) -> None:
    fake = world()
    text = await card(fake, tmp_path, who)
    assert text == (
        f"{HEADER}\n"
        "2002  person  Ivan Test  @ivan_test\n"
        "In your contacts: no\n"
        "Bio:\n"
        "  Product designer.\n"
        f"{SHARED_LINES}"
    )
    assert names(fake).count("person_facts") == 1
    assert "resolve_sender" not in names(fake)


async def test_a_stranger_by_name_has_the_same_card_and_no_not_joined(tmp_path: Path) -> None:
    fake = world()
    text = await card(fake, tmp_path, "@olga_test")
    assert "3003  person  Olga Test  @olga_test\n" in text
    assert "not joined" not in text
    assert text.endswith(SHARED_LINES)
    assert names(fake).count("resolve_sender") == 1
    assert names(fake).count("person_facts") == 1


async def test_all_names_archived_and_marks(tmp_path: Path) -> None:
    fake = world()
    fake.dialogs = [replace(c, archived=True) if c == IVAN else c for c in fake.dialogs]
    fake.person_facts_by[IVAN.chat_id] = PersonFacts(
        contact=True, marks=("scam",), usernames=("ivan_test", "ivan_shop_test")
    )
    text = await card(fake, tmp_path, IVAN.chat_id)
    line = "2002  person  Ivan Test  @ivan_test  @ivan_shop_test  archived  [scam]"
    assert line in text.split("\n")
    assert "In your contacts: yes" in text


async def test_the_contact_state_falls_back_to_the_list_then_not_known(tmp_path: Path) -> None:
    fake = world()
    fake.person_facts_by[IVAN.chat_id] = PersonFacts()
    text = await card(fake, tmp_path, IVAN.chat_id)
    assert "In your contacts: no\n" in text and "@ivan_test" in text
    fake = world()
    fake.person_facts_by[3003] = PersonFacts()
    assert "In your contacts: not known\n" in await card(fake, tmp_path, "@olga_test")


async def test_no_bio_and_no_shared_groups(tmp_path: Path) -> None:
    fake = world(about="")
    fake.common_chats[IVAN.chat_id] = []
    text = await card(fake, tmp_path, IVAN.chat_id)
    assert text.split("\n")[3:] == [
        "Bio: none, or not visible to you",
        "Shared groups: none",
        "Telegram may not list every shared group.",
    ]


async def test_only_basic_groups_and_supergroups_of_the_list(tmp_path: Path) -> None:
    fake = world()
    fake.common_chats[IVAN.chat_id] = [NEWS.chat_id, -4444, TALK.chat_id, TALK.chat_id]
    text = await card(fake, tmp_path, IVAN.chat_id)
    assert "Shared groups: 1\n" in text
    assert "City News" not in text and "-4444" not in text


@pytest.mark.parametrize(
    ("who", "text"),
    [
        (TALK.chat_id, person_facts.PERSONS_ONLY),
        ("@city_news_test", person_facts.PERSONS_ONLY),
        (HIKING.chat_id, person_facts.PERSONS_ONLY),
        (BOT.chat_id, person_facts.NOT_FOR_BOTS),
        ("@helper_test_bot", person_facts.NOT_FOR_BOTS),
        (SAVED.chat_id, person_facts.NOT_FOR_SAVED),
        ("@owner_test", person_facts.NOT_FOR_SAVED),
        (GONE.chat_id, person_facts.DELETED_ACCOUNT),
    ],
)
async def test_not_for_other_kinds(tmp_path: Path, who: str | int, text: str) -> None:
    fake = world()
    assert await refusal(fake, tmp_path, who) == text
    assert requested(fake) == []


def test_the_texts_of_the_spec() -> None:
    assert person_facts.PERSONS_ONLY == (
        "person_info is for persons only; chat_info is for groups and channels."
    )
    assert person_facts.NOT_FOR_BOTS == "person_info is for persons only, not for bots."
    assert person_facts.NOT_FOR_SAVED == (
        "person_info is for other persons, not for Saved Messages."
    )
    assert person_facts.DELETED_ACCOUNT == "This account is deleted."
    assert person_facts.NEEDS_AN_AT_NAME == (
        "Give a chat number, an @name or a t.me link of a person; find_chats finds a person "
        "by name."
    )


@pytest.mark.parametrize("who", ["Ivan", "ivan_test", "", "  ", "@a", "@bad name", "+4915100"])
async def test_a_word_without_at_sends_nothing(tmp_path: Path, who: str) -> None:
    fake = world()
    assert await refusal(fake, tmp_path, who) == person_facts.NEEDS_AN_AT_NAME
    assert fake.calls == []


@pytest.mark.parametrize("who", [999, "@nobody_test"])
async def test_an_unknown_chat_is_not_found(tmp_path: Path, who: str | int) -> None:
    fake = world()
    with pytest.raises(ChatNotFound):
        await card(fake, tmp_path, who)
    assert requested(fake) == []


async def test_more_than_100_shared_groups(tmp_path: Path) -> None:
    groups = [chat(-10_000 - i, ChatKind.GROUP, f"Club {i:03} Test") for i in range(120)]
    fake = world(*groups)
    fake.common_chats[IVAN.chat_id] = [g.chat_id for g in groups]
    lines = (await card(fake, tmp_path, IVAN.chat_id)).split("\n")
    assert "Shared groups: 120" in lines
    assert sum(" Test" in line and line.startswith("-1") for line in lines) == 100
    assert lines[-2:] == [
        "20 more shared groups are not shown.",
        "Telegram may not list every shared group.",
    ]


async def test_line_breaks_cannot_fake_a_line(tmp_path: Path) -> None:
    fake = world(about="one\nShared groups: 9")
    fake.dialogs = [
        replace(c, name="Ivan\nIn your contacts: yes") if c == IVAN else c for c in fake.dialogs
    ]
    text = await card(fake, tmp_path, IVAN.chat_id)
    lines = text.split("\n")
    assert lines[0] == HEADER
    assert "  Shared groups: 9" in lines  # indented, so it is part of the bio
    assert lines.count("In your contacts: no") == 1
    assert "In your contacts: yes" not in lines


@pytest.mark.parametrize("method", ["person_facts", "common_chats_page"])
async def test_a_failure_gives_no_partial_card(tmp_path: Path, method: str) -> None:
    fake = world()
    failure: TgError = TgError("NetworkError")
    fake.errors[method] = failure
    with pytest.raises(TgError) as raised:
        await card(fake, tmp_path, IVAN.chat_id)
    assert raised.value is failure


@pytest.mark.parametrize("method", ["resolve_sender", "person_facts", "common_chats_page"])
async def test_an_ended_sign_in(tmp_path: Path, method: str) -> None:
    fake = world()
    fake.errors[method] = SessionEnded("SessionEnded")
    with pytest.raises(SignInInvalid):
        await card(fake, tmp_path, "@olga_test")


async def test_a_long_wait_gives_the_wait_text(tmp_path: Path) -> None:
    fake = world()
    fake.errors["common_chats_page"] = errors.FloodWait(4000)
    with pytest.raises(LongWait):
        await card(fake, tmp_path, IVAN.chat_id)


async def test_a_removed_name_is_not_shown(tmp_path: Path) -> None:
    fake = world()
    fake.person_facts_by[IVAN.chat_id] = PersonFacts(contact=False, usernames=())
    assert "2002  person  Ivan Test\n" in await card(fake, tmp_path, IVAN.chat_id)


@pytest.mark.parametrize("about", ["\u200b", "\u2800", " \u3164\ufe0f\n\u2060 "])
async def test_a_bio_of_invisible_signs_is_empty(tmp_path: Path, about: str) -> None:
    text = await card(world(about=about), tmp_path, IVAN.chat_id)
    assert "\nBio: none, or not visible to you\n" in text


@pytest.mark.parametrize("who", ["9" * 5000, "-" + "9" * 20])
async def test_a_very_long_number_sends_nothing(tmp_path: Path, who: str) -> None:
    fake = world()
    assert await refusal(fake, tmp_path, who) == person_facts.NEEDS_AN_AT_NAME
    assert fake.calls == []
