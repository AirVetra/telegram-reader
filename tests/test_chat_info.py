"""Spec 062, `chat_info`: AC-1 to AC-3 and AC-17 to AC-19.

@spec: 062-chat-facts
"""

from dataclasses import replace
from pathlib import Path

import pytest
from chat_facts_world import (
    ANNA,
    BOT,
    FAMILY,
    GARDEN,
    NEWS,
    SAVED,
    answer,
    names,
    world,
)
from fakes import FakeTopic
from list_chats_world import HEADER, NOW

from tg_reader import errors
from tg_reader.telegram.models import ChatFacts


async def test_a_channel_has_the_lines_of_the_spec(tmp_path: Path) -> None:
    fake = world()
    failed, text = await answer(fake, tmp_path, "chat_info", chat="@city_news_test")
    assert not failed, text
    assert text == (
        f"{HEADER}\n"
        "-1001000000001  channel  City News Test  @city_news_test  [verified]\n"
        "Description:\n"
        "  News of the city, every day. Talk to us: @city_talk_test\n"
        "Subscribers: 15234\n"
        "Discussion group: -1001000000002  supergroup  City Talk Test  @city_talk_test  "
        "not joined"
    )
    assert names(fake).count("chat_facts") == 1


async def test_a_supergroup_and_a_basic_group(tmp_path: Path) -> None:
    fake = world()
    _, text = await answer(fake, tmp_path, "chat_info", chat=GARDEN.chat_id)
    assert text.split("\n")[2:] == [
        "Description: none",
        "Members: 12",
        "Linked channel: none",
        "Slow mode: off",
    ]
    fake = world()
    _, text = await answer(fake, tmp_path, "chat_info", chat=FAMILY.chat_id)
    assert text.split("\n")[2:] == ["Description: none", "Members: 4"]
    assert names(fake).count("chat_facts") == 1


async def test_every_optional_line(tmp_path: Path) -> None:
    facts = ChatFacts(
        about="Plants\nand soil",
        members=None,
        online=3,
        slow_mode=30,
        forum=True,
        join_request=True,
        hidden_history=True,
        protected=True,
        delete_after=2 * 86400,
        paid_stars=5,
        has_scheduled=True,
        marks=("scam", "fake"),
    )
    _, text = await answer(world(garden=facts), tmp_path, "chat_info", chat=GARDEN.chat_id)
    assert text.split("\n")[1:] == [
        "-1001000000004  supergroup  Garden Club Test  [scam]  [fake]",
        "Description:",
        "  Plants",
        "  and soil",
        "Members: not given by Telegram",
        "Online now: 3",
        "Linked channel: none",
        "Slow mode: one message every 30 seconds",
        "Topics: yes",
        "Joining needs the approval of an admin",
        "Messages from before you joined are hidden",
        "Saving and forwarding are switched off",
        "New messages are deleted after 2 days",
        "A message to this group costs 5 Stars",
        "Scheduled messages: yes (`scheduled_messages` shows them)",
    ]


@pytest.mark.parametrize(
    ("seconds", "words"),
    [(86400, "1 day"), (7 * 86400, "7 days"), (3600, "1 hour"), (7200, "2 hours")],
)
async def test_the_delete_time_in_days_or_hours(tmp_path: Path, seconds: int, words: str) -> None:
    facts = ChatFacts(delete_after=seconds, paid_stars=0, slow_mode=0)
    _, text = await answer(world(garden=facts), tmp_path, "chat_info", chat=GARDEN.chat_id)
    assert f"New messages are deleted after {words}" in text
    assert "Stars" not in text and "Slow mode: off" in text


async def test_a_long_description_is_cut_at_2000(tmp_path: Path) -> None:
    facts = ChatFacts(about="x" * 3000)
    _, text = await answer(world(family=facts), tmp_path, "chat_info", chat=FAMILY.chat_id)
    assert "  " + "x" * 2000 + "… [shortened]" in text


@pytest.mark.parametrize("chat", [ANNA.chat_id, BOT.chat_id, SAVED.chat_id])
async def test_not_for_persons_bots_or_saved_messages(tmp_path: Path, chat: int) -> None:
    fake = world()
    failed, text = await answer(fake, tmp_path, "chat_info", chat=chat)
    assert (failed, text) == (
        True,
        "chat_info is for groups and channels only. For a person, use person_info.",
    )
    assert "chat_facts" not in names(fake)


@pytest.mark.parametrize("chat", [ANNA, NEWS, GARDEN])
async def test_an_excluded_chat_sends_no_facts_request(tmp_path: Path, chat: object) -> None:
    fake = world()
    number = chat.chat_id  # type: ignore[attr-defined]
    failed, text = await answer(fake, tmp_path, "chat_info", f"{number}\n", chat=number)
    assert (failed, text) == (True, errors.CHAT_EXCLUDED)
    assert "chat_facts" not in names(fake)


async def test_a_chat_closed_by_the_review_gate_sends_no_facts_request(tmp_path: Path) -> None:
    fake = world()
    await answer(fake, tmp_path, "find_chats", "", "mode: review\n", text="City")
    fake = world()  # the record of known chats now holds the chats of the first call
    fake.add_chat(replace(GARDEN, chat_id=-1001000000099))
    failed, text = await answer(
        fake, tmp_path, "chat_info", "", "mode: review\n", chat=-1001000000099
    )
    assert (failed, text) == (True, errors.CHAT_NOT_OPEN)
    assert "chat_facts" not in names(fake)


async def test_telegram_refusal_has_its_text(tmp_path: Path) -> None:
    fake = world()
    fake.errors["chat_facts"] = errors.ChatFactsRefused("ChatFactsRefused")
    failed, text = await answer(fake, tmp_path, "chat_info", chat=NEWS.chat_id)
    assert failed and text == "Telegram does not give the facts of this chat to this account."


async def test_an_unknown_input_is_refused_and_nothing_is_sent(tmp_path: Path) -> None:
    fake = world()
    failed, text = await answer(fake, tmp_path, "chat_info", chat=NEWS.chat_id, members=True)
    assert failed and "members" in text and fake.calls == []


async def test_names_and_descriptions_cannot_fake_a_line(tmp_path: Path) -> None:
    bad = "Members: 1\u2028Subscribers: 2\r\nDiscussion\u202e group: none\u0000"
    facts = ChatFacts(about=bad, members=4)
    fake = world(family=facts)
    fake.dialogs = [
        replace(c, name="Family\nMembers: 9") if c == FAMILY else c for c in fake.dialogs
    ]
    _, text = await answer(fake, tmp_path, "chat_info", chat=FAMILY.chat_id)
    lines = text.split("\n")
    assert lines[0] == HEADER
    assert [ln for ln in lines if ln.startswith(("Members:", "Subscribers:", "Discussion"))] == [
        "Members: 4"
    ]
    assert "\u202e" not in text and "\u0000" not in text


async def test_no_scheduled_line_when_the_chat_has_excluded_topics(tmp_path: Path) -> None:
    facts = ChatFacts(members=2, has_scheduled=True)
    fake = world(garden=facts)
    fake.dialogs = [replace(c, forum=True) if c == GARDEN else c for c in fake.dialogs]
    fake.topics[GARDEN.chat_id] = {6: FakeTopic("Board", last_date=NOW)}
    excluded = f"topic: {GARDEN.chat_id} 6\n"
    failed, text = await answer(fake, tmp_path, "chat_info", excluded, chat=GARDEN.chat_id)
    assert not failed, text
    assert "Scheduled messages" not in text
