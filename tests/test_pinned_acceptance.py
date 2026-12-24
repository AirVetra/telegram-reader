"""Acceptance tests of spec 037 part A: `read_messages` with `pinned_only`.

@spec: 037-pins-and-topic-unread
@regression
"""

from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeTelegram
from pinned_world import (
    BOARD,
    BOOKS,
    GARDEN,
    GENERAL,
    MARIA,
    PLANTS,
    TOOLS,
    call,
    message,
    numbers,
    pin,
    pinned_calls,
    scene,
    serve,
)
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import formatting, secrets_store
from tg_reader.errors import Offline
from tg_reader.secrets_store import Credentials

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
CHAT = BOOKS.chat_id


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def test_ac_a1_only_the_pinned_messages(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3), message(40))
    fake.messages[CHAT] = [message(n) for n in range(50, 0, -1)]
    text = await call(serve(fake, tmp_path), "read_messages", chat=CHAT, pinned_only=True)
    assert numbers(text) == [40, 3]
    assert not any(name == "read_messages" for name, _ in fake.calls)


async def test_ac_a2_a_person(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, MARIA, message(5, "the address"))
    fake.messages[MARIA.chat_id] = [message(6, "not pinned"), *fake.messages[MARIA.chat_id]]
    text = await call(serve(fake, tmp_path), "read_messages", chat=MARIA.chat_id, pinned_only=True)
    assert numbers(text) == [5]
    assert "the address" in text


async def test_ac_a3_without_the_input_nothing_changes(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3))
    server = serve(fake, tmp_path)
    plain = await call(server, "read_messages", chat=CHAT)
    calls, fake.calls = fake.calls, []
    said_no = await call(server, "read_messages", chat=CHAT, pinned_only=False)
    assert said_no == plain
    assert pinned_calls(fake) == []
    assert any(name == "read_messages" for name, _ in calls)


async def test_ac_a4_the_period_is_the_date_of_the_message(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3, hours=30), message(40, hours=2))
    server = serve(fake, tmp_path)
    text = await call(server, "read_messages", chat=CHAT, pinned_only=True, since_hours=24)
    assert numbers(text) == [40]


async def test_ac_a5_the_full_text_of_a_pinned_message(tmp_path: Path) -> None:
    long = "x" * 3500
    fake = scene()
    pin(fake, BOOKS, message(3, long))
    server = serve(fake, tmp_path)
    pinned = await call(server, "read_messages", chat=CHAT, pinned_only=True)
    assert long in pinned
    plain = await call(server, "read_messages", chat=CHAT)
    assert "x" * formatting.MAX_TEXT in plain
    assert "x" * (formatting.MAX_TEXT + 1) not in plain


async def test_ac_a6_twenty_then_the_rest(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, *(message(n) for n in range(1, 26)))
    server = serve(fake, tmp_path)
    first = await call(server, "read_messages", chat=CHAT, pinned_only=True)
    assert numbers(first) == list(range(25, 5, -1))
    assert first.split("\n")[-1] == "More messages exist; ask for messages before 6."
    second = await call(server, "read_messages", chat=CHAT, pinned_only=True, before_message=6)
    assert numbers(second) == [5, 4, 3, 2, 1]
    assert "More messages exist" not in second


async def test_ac_a7_the_answer_cap_cuts_at_a_whole_message(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, *(message(n, "y" * 3000) for n in range(1, 31)))
    server = serve(fake, tmp_path)
    text = await call(server, "read_messages", chat=CHAT, pinned_only=True, limit=30)
    assert len(text) <= formatting.MAX_ANSWER
    shown = numbers(text)
    assert 1 < len(shown) < 30
    assert text.count("y" * 3000) == len(shown)
    assert text.split("\n")[-1] == f"More messages exist; ask for messages before {shown[-1]}."


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, "No pinned messages in this chat."),
        ({"since_hours": 1}, "No pinned messages in this period."),
        ({"before_message": 2}, "No older pinned messages."),
        ({"since_hours": 1, "before_message": 2}, "No pinned messages in this period."),
    ],
)
async def test_ac_a8_empty_texts(tmp_path: Path, extra: dict[str, object], expected: str) -> None:
    fake = scene()
    if extra:  # the plain case has no pin at all
        pin(fake, BOOKS, message(3, hours=30))
    text = await call(serve(fake, tmp_path), "read_messages", chat=CHAT, pinned_only=True, **extra)
    assert text == expected


async def test_ac_a9_the_untrusted_header(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3))
    text = await call(serve(fake, tmp_path), "read_messages", chat=CHAT, pinned_only=True)
    assert text.startswith(formatting.HEADER)


async def test_a_failed_second_page_gives_no_partial_answer(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, *(message(n) for n in range(1, 151)))
    fake.sequences["pinned_page"] = [None, Offline("Offline")]
    server = serve(fake, tmp_path)
    text = await call(server, "read_messages", chat=CHAT, pinned_only=True, limit=100)
    assert numbers(text) == []
    assert len(pinned_calls(fake)) == 2


async def test_hidden_name_in_a_pinned_forward(tmp_path: Path) -> None:
    fake = scene()
    hidden = replace(message(3), forward="forwarded from Maria Test", forward_source=MARIA)
    pin(fake, BOOKS, hidden)
    server = serve(fake, tmp_path, f"{MARIA.chat_id}\n")
    text = await call(server, "read_messages", chat=CHAT, pinned_only=True)
    assert "forwarded from a hidden sender" in text
    assert "Maria Test" not in text


# --- Forum groups (slice 2) ----------------------------------------------------

FORUM = GARDEN.chat_id
NOTE = "Pinned messages without topic information are left out, because this group has an excluded topic."  # noqa: E501
BOARD_EXCLUDED = f"topic: {FORUM} {BOARD}\n"


def forum_pins() -> FakeTelegram:
    fake = scene()
    pin(
        fake,
        GARDEN,
        message(10, "general rule"),
        message(20, "water on Monday", topic=PLANTS),
        message(30, "spade list", topic=TOOLS),
        message(40, "canary of the board", topic=BOARD),
    )
    return fake


async def ask(fake: FakeTelegram, tmp_path: Path, exclusions: str = "", **args: object) -> str:
    server = serve(fake, tmp_path, exclusions)
    return await call(server, "read_messages", chat=FORUM, pinned_only=True, **args)


async def test_ac_a8_no_pins_in_a_topic(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, GARDEN, message(20, topic=PLANTS))
    assert await ask(fake, tmp_path, topic="Tools") == "No pinned messages in this topic."


async def test_ac_a10_all_topics_with_their_topic_line(tmp_path: Path) -> None:
    text = await ask(forum_pins(), tmp_path)
    assert numbers(text) == [40, 30, 20, 10]
    for label in ("topic: Plants (2)", "topic: Tools (3)", "topic: General (1)"):
        assert label in text
    assert NOTE not in text


@pytest.mark.parametrize(
    ("topic", "shown"), [("Plants", [20]), (PLANTS, [20]), (GENERAL, [10]), ("General", [10])]
)
async def test_ac_a11_one_topic(tmp_path: Path, topic: object, shown: list[int]) -> None:
    assert numbers(await ask(forum_pins(), tmp_path, topic=topic)) == shown


async def test_ac_a12_an_excluded_topic_never_shows(tmp_path: Path) -> None:
    text = await ask(forum_pins(), tmp_path, BOARD_EXCLUDED)
    assert numbers(text) == [30, 20]
    assert "canary" not in text
    assert "Board" not in text
    assert "(4)" not in text
    refused = await ask(forum_pins(), tmp_path, BOARD_EXCLUDED, topic="Board")
    assert refused == "This topic is excluded by the owner, so it cannot be read."


async def test_ac_a12_a_pin_without_topic_information_is_not_general(tmp_path: Path) -> None:
    """Telegram could leave the topic off a pin of the excluded topic; it must not pass as
    General. So in a group with an excluded topic such a pin is left out, and the answer says
    so."""
    fake = scene()
    pin(fake, GARDEN, message(20, topic=PLANTS), message(40, "canary without a header"))
    text = await ask(fake, tmp_path, BOARD_EXCLUDED)
    assert numbers(text) == [20]
    assert "canary" not in text
    assert text.split("\n")[2] == NOTE  # header, empty line, note
    general = await ask(fake, tmp_path, BOARD_EXCLUDED, topic=GENERAL)
    assert general == f"No pinned messages in this topic.\n\n{NOTE}"


async def test_the_note_does_not_depend_on_the_pins(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, GARDEN, message(20, topic=PLANTS))
    assert (await ask(fake, tmp_path, BOARD_EXCLUDED)).split("\n")[2] == NOTE


async def test_ac_a13_a_group_without_topics(tmp_path: Path) -> None:
    fake = scene()
    pin(fake, BOOKS, message(3))
    text = await call(
        serve(fake, tmp_path), "read_messages", chat=CHAT, pinned_only=True, topic=PLANTS
    )
    assert text == "This chat has no topics."
    assert pinned_calls(fake) == []


async def test_ac_a14_five_hundred_pins_then_continue(tmp_path: Path) -> None:
    fake = scene()
    old = message(1, "the old tools pin", topic=TOOLS)
    pin(fake, GARDEN, old, *(message(n, topic=PLANTS) for n in range(2, 603)))
    first = await ask(fake, tmp_path, topic=TOOLS)
    assert first == (
        "No pinned messages in this topic.\n\nMore messages exist; ask for messages before 103."
    )
    assert len(pinned_calls(fake)) == 5
    second = await ask(fake, tmp_path, topic=TOOLS, before_message=103)
    assert numbers(second) == [1]


@pytest.mark.parametrize(
    ("extra", "exclusions", "empty"),
    [
        ({"topic": TOOLS}, "", "No pinned messages in this topic."),
        ({}, BOARD_EXCLUDED, f"No pinned messages in this chat.\n\n{NOTE}"),
    ],
    ids=["topic", "chat"],
)
async def test_a_capped_empty_part_does_not_say_there_are_no_older_pins(
    tmp_path: Path, extra: dict[str, object], exclusions: str, empty: str
) -> None:
    fake = scene()
    pin(fake, GARDEN, *(message(n, topic=BOARD) for n in range(1, 603)))
    text = await ask(fake, tmp_path, exclusions, before_message=602, **extra)
    assert text == f"{empty}\n\nMore messages exist; ask for messages before 102."


async def test_the_cap_line_on_a_part_filled_answer(tmp_path: Path) -> None:
    fake = scene()
    recent = message(700, "a tools pin", topic=TOOLS)
    pin(fake, GARDEN, recent, *(message(n, topic=PLANTS) for n in range(1, 601)))
    text = await ask(fake, tmp_path, topic=TOOLS)
    assert numbers(text) == [700]
    assert text.split("\n")[-1] == "More messages exist; ask for messages before 102."
