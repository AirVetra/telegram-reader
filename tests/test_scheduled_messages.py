"""Spec 062, `scheduled_messages`: AC-11 to AC-17.

@spec: 062-chat-facts
"""

from dataclasses import replace
from pathlib import Path

import pytest
from chat_facts_world import ANNA, FAMILY, GARDEN, NEWS, SAVED, answer, at, names, waiting, world
from fakes import FakeTelegram
from list_chats_world import HEADER

from tg_reader import errors
from tg_reader.telegram.models import ChatKind, Link

DAY = 86400


def scheduled(chat_id: int, *items: object) -> FakeTelegram:
    fake = world()
    fake.scheduled[chat_id] = tuple(items)  # type: ignore[assignment]
    return fake


def _head(line: str) -> str:
    return (
        f"Scheduled in: {line}. The numbers below belong to the schedule only; "
        "other tools cannot use them."
    )


async def test_the_reminders_of_saved_messages(tmp_path: Path) -> None:
    fake = scheduled(
        SAVED.chat_id,
        waiting(5, "Water the plants", at(8, 18), repeat=7 * DAY),
        waiting(3, "Call the garage", at(4)),
    )
    failed, text = await answer(fake, tmp_path, "scheduled_messages")
    assert not failed, text
    assert text == "\n".join(
        [
            HEADER,
            "",
            _head("Saved Messages (chat 1000), reminders"),
            "",
            "#3  planned 2027-01-04 09:00",
            "  Call the garage",
            "",
            "#5  planned 2027-01-08 18:00  repeats every week",
            "  Water the plants",
        ]
    )


async def test_a_group_shows_the_sender_and_reads_one_schedule(tmp_path: Path) -> None:
    fake = scheduled(GARDEN.chat_id, waiting(1, "Meet at six", at(4)))
    _, text = await answer(fake, tmp_path, "scheduled_messages", chat=GARDEN.chat_id)
    assert _head("Garden Club Test (chat -1001000000004)") in text
    assert "#1  planned 2027-01-04 09:00  Anna Test\n  Meet at six" in text
    assert names(fake).count("scheduled_messages") == 1


async def test_soonest_first_and_the_number_decides_a_tie(tmp_path: Path) -> None:
    fake = scheduled(
        SAVED.chat_id,
        waiting(9, "c", at(5)),
        waiting(8, "b", at(4)),
        waiting(2, "a", at(4)),
    )
    _, text = await answer(fake, tmp_path, "scheduled_messages")
    assert [ln.split(" ")[0] for ln in text.split("\n") if ln.startswith("#")] == [
        "#2",
        "#8",
        "#9",
    ]


async def test_online_and_video_in_processing(tmp_path: Path) -> None:
    fake = scheduled(
        ANNA.chat_id,
        waiting(1, "hi", at(30), when_online=True),
        waiting(2, "clip", at(4), processing=True),
    )
    _, text = await answer(fake, tmp_path, "scheduled_messages", chat=ANNA.chat_id)
    assert "#2  a video in processing, about 2027-01-04 09:00\n  clip" in text
    assert "#1  planned for when the person comes online\n  hi" in text


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (DAY, "every day"),
        (7 * DAY, "every week"),
        (14 * DAY, "every 2 weeks"),
        (30 * DAY, "every month"),
        (91 * DAY, "every 3 months"),
        (182 * DAY, "every 6 months"),
        (365 * DAY, "every year"),
        (3 * DAY, "every 3 days"),
        (300, "every 300 seconds"),
    ],
)
async def test_every_repeat_period(tmp_path: Path, seconds: int, words: str) -> None:
    fake = scheduled(SAVED.chat_id, waiting(1, "x", at(4), repeat=seconds))
    _, text = await answer(fake, tmp_path, "scheduled_messages")
    assert f"planned 2027-01-04 09:00  repeats {words}" in text


def _sixty() -> FakeTelegram:
    return scheduled(SAVED.chat_id, *(waiting(n, f"note {n}", at(4)) for n in range(1, 61)))


def _numbers(text: str) -> list[int]:
    return [int(ln[1:].split(" ")[0]) for ln in text.split("\n") if ln.startswith("#")]


async def test_next_part_has_no_gap_and_no_double(tmp_path: Path) -> None:
    _, first = await answer(_sixty(), tmp_path, "scheduled_messages")
    assert _numbers(first) == list(range(1, 51))
    assert first.endswith("10 more scheduled messages; ask again with after_message 50.")
    _, second = await answer(_sixty(), tmp_path, "scheduled_messages", after_message=50)
    assert _numbers(second) == list(range(51, 61))
    assert "more scheduled" not in second


async def test_a_number_that_is_gone(tmp_path: Path) -> None:
    said = await answer(_sixty(), tmp_path, "scheduled_messages", after_message=99)
    assert said == (
        True,
        "This number is not in the schedule any more. Ask again without after_message.",
    )


async def test_an_answer_cut_by_size_says_how_to_go_on(tmp_path: Path) -> None:
    fake = scheduled(SAVED.chat_id, *(waiting(n, "x" * 1900, at(4)) for n in range(1, 41)))
    _, text = await answer(fake, tmp_path, "scheduled_messages")
    shown = _numbers(text)
    assert len(text) <= 40_000 and 0 < len(shown) < 40
    assert text.endswith(
        f"{40 - len(shown)} more scheduled messages; ask again with after_message {shown[-1]}."
    )


async def test_no_link_and_no_read_around(tmp_path: Path) -> None:
    fake = scheduled(
        SAVED.chat_id,
        waiting(1, "y" * 3000, at(4), rich=True, rich_part=True, plain="y" * 3000),
    )
    _, text = await answer(fake, tmp_path, "scheduled_messages")
    assert "read_around" not in text and "no link" not in text and "t.me/" not in text
    assert errors.RICH_PART_NOT_SHOWN in text
    assert "belong to the schedule only" in text


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({}, "No reminders in Saved Messages."),
        ({"chat": GARDEN.chat_id}, "No scheduled messages in this chat."),
    ],
)
async def test_none(tmp_path: Path, args: dict[str, object], said: str) -> None:
    assert await answer(world(), tmp_path, "scheduled_messages", **args) == (False, said)


async def test_not_joined_sends_no_schedule_request(tmp_path: Path) -> None:
    fake = world()
    fake.public["far_test"] = replace(
        NEWS, chat_id=-1001000000077, username="far_test", joined=False, unread=None
    )
    said = await answer(fake, tmp_path, "scheduled_messages", chat="@far_test")
    assert said == (True, "Scheduled messages are only for chats the owner is a member of.")
    assert "scheduled_messages" not in names(fake)


async def test_admin_needed(tmp_path: Path) -> None:
    fake = world()
    fake.errors["scheduled_messages"] = errors.ScheduledNeedsAdmin("ScheduledNeedsAdmin")
    said = await answer(fake, tmp_path, "scheduled_messages", chat=GARDEN.chat_id)
    assert said == (True, "Telegram shows the scheduled messages of this chat to its admins only.")


@pytest.mark.parametrize("chat", [SAVED, FAMILY])
async def test_an_excluded_chat_sends_no_schedule_request(tmp_path: Path, chat: object) -> None:
    fake = world()
    number = chat.chat_id  # type: ignore[attr-defined]
    args = {} if chat is SAVED else {"chat": number}
    said = await answer(fake, tmp_path, "scheduled_messages", f"{number}\n", **args)
    assert said == (True, errors.CHAT_EXCLUDED)
    assert "scheduled_messages" not in names(fake)


async def test_an_empty_text_is_not_saved_messages(tmp_path: Path) -> None:
    fake = world()
    failed, text = await answer(fake, tmp_path, "scheduled_messages", chat="")
    assert failed and text.startswith("Chat not found")
    assert "scheduled_messages" not in names(fake)


async def test_saved_messages_not_in_the_list(tmp_path: Path) -> None:
    fake = world()
    fake.dialogs = [c for c in fake.dialogs if c.kind is not ChatKind.SAVED_MESSAGES]
    said = await answer(fake, tmp_path, "scheduled_messages")
    assert said == (True, "Saved Messages is not in the chat list.")


@pytest.mark.parametrize(
    "args", [{"limit": 0}, {"limit": 101}, {"after_message": 0}, {"date": "2027-01-04"}]
)
async def test_wrong_values_send_nothing(tmp_path: Path, args: dict[str, object]) -> None:
    fake = world()
    failed, _ = await answer(fake, tmp_path, "scheduled_messages", **args)
    assert failed and fake.calls == []


def _topic_message(number: int, topic: int) -> object:
    return waiting(number, f"topic text {number}", at(4), topic_id=topic, reply_top=topic)


async def test_excluded_topics_and_hidden_names_follow_read_messages(tmp_path: Path) -> None:
    forum = replace(GARDEN, forum=True)
    hidden = replace(ANNA, chat_id=7009, name="Secret Person Test")
    fake = scheduled(
        forum.chat_id,
        _topic_message(1, 5),
        _topic_message(2, 6),
        waiting(
            3,
            "see this",
            at(5),
            forward="forwarded from Secret Person Test",
            forward_source=hidden,
            links=(Link("https://t.me/c/1000000099/4", "the link", hidden=True),),
        ),
    )
    fake.dialogs = [forum if c.chat_id == forum.chat_id else c for c in fake.dialogs]
    fake.dialogs.append(hidden)
    fake.topics[forum.chat_id] = _topics()
    excluded = f"topic: {forum.chat_id} 6\n7009\n-1001000000099\n"
    _, text = await answer(fake, tmp_path, "scheduled_messages", excluded, chat=forum.chat_id)
    assert _numbers(text) == [1, 3]
    assert "Secret Person" not in text and "1000000099" not in text
    assert "more scheduled" not in text


def _topics() -> dict[int, object]:
    from fakes import FakeTopic

    return {n: FakeTopic(f"Topic {n}", last_date=at(1)) for n in (5, 6)}
