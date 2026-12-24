"""Spec 041, the limits of one call and the next part (functional 2.4), and `chats`.

@spec: 041-what-i-missed
"""

import datetime
import re
from pathlib import Path

import pytest
from catchup_world import (
    HEADER,
    ago,
    ask,
    chat,
    in_lines,
    msg,
    person,
    reads,
    serve,
    shown_numbers,
    world,
)
from default_access_world import call, lists
from fakes import FakeTelegram

from tg_reader import catchup, errors
from tg_reader.errors import FloodWait, TgError
from tg_reader.formatting import MAX_ANSWER
from tg_reader.telegram.models import ChatKind
from tg_reader.waits import FloodWaiter

ASK = "Ask again with per_chat"


def many(count: int, text: str | None = None, per: int = 1) -> FakeTelegram:
    """`count` people with unread messages; a smaller number has a newer last message."""
    chats = [
        person(n, f"Person {n:03d} Test", count=per, hours=n / 100) for n in range(1, count + 1)
    ]
    texts = {n: [msg(m, text=text) for m in range(per, 0, -1)] for n in range(1, count + 1)}
    return world(*chats, texts=texts)


def chat_numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^In: .*?\(chat (-?\d+)\)", text, re.MULTILINE)]


def next_numbers(text: str) -> list[int]:
    found = re.search(r"chats \[([^\]]*)\] for the next part\.", text)
    assert found is not None, text[-600:]
    return [int(n) for n in found[1].split(", ")]


# --- AC-3: the chats input --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "refusal"),
    [
        ({"chats": [1]}, "Give chats only with per_chat above 0."),
        ({"chats": [1], "per_chat": 0}, "Give chats only with per_chat above 0."),
        ({"chats": [1], "chat": "Maria", "per_chat": 3}, "Give chat or chats, not both."),
        ({"chats": [], "per_chat": 3}, "Ask for between 1 and 100 chat numbers."),
        (
            {"chats": list(range(1, 102)), "per_chat": 3},
            "Ask for between 1 and 100 chat numbers.",
        ),
    ],
)
async def test_a_wrong_chats_input_is_refused_before_telegram(
    tmp_path: Path, args: dict[str, object], refusal: str
) -> None:
    fake = world(person(1, count=1))
    assert await ask(fake, tmp_path, **args) == (True, refusal)
    assert fake.calls == []


async def test_chats_gives_these_chats_in_this_order_and_ignores_the_overview_inputs(
    tmp_path: Path,
) -> None:
    muted = chat(-5, ChatKind.GROUP, "Quiet Test", count=1, mute=True, archived=True)
    fake = world(person(1, count=1), person(2, "Boris Test"), muted, texts={1: [msg(1)]})
    _, text = await ask(
        fake,
        tmp_path,
        chats=[-5, 2, 999, 1, 2],
        per_chat=1,
        limit=0,
        chat_type="robots",
        folder="No Such Folder",
    )
    assert chat_numbers(text) == [-5, 2, 1]
    assert "Boris Test (chat 2), person, unread 0, mentions 0\nNo unread messages." in text
    assert "left out" not in text


async def test_no_readable_number_has_no_header(tmp_path: Path) -> None:
    answer = await ask(world(person(1, count=1)), tmp_path, chats=[999], per_chat=1)
    assert answer == (False, "No chats found for these numbers.")


# --- AC-14, AC-15, AC-17: thirty chats a call ---------------------------------------------------


async def test_thirty_chats_are_read_and_the_rest_are_named(tmp_path: Path) -> None:
    fake = many(45)
    _, first = await ask(fake, tmp_path, per_chat=1, limit=100)
    assert chat_numbers(first) == list(range(1, 31))
    assert len(reads(fake)) == 30
    assert first.endswith(
        "\n\nNot covered: 15 chats.\nAsk again with per_chat 1 and chats "
        f"[{', '.join(str(n) for n in range(31, 46))}] for the next part."
    )
    _, second = await ask(fake, tmp_path, per_chat=1, chats=next_numbers(first))
    assert chat_numbers(second) == list(range(31, 46))
    assert "Not covered" not in second


async def test_new_messages_between_two_calls_do_not_change_the_next_part(
    tmp_path: Path,
) -> None:
    fake = many(45)
    now = 0.0
    server = serve(fake, lists(tmp_path), lambda: now)
    _, first = await call(server, "unread_chats", per_chat=1, limit=100)
    fake.dialogs = [
        person(c.chat_id, c.name, count=2, hours=0) if c.chat_id in (1, 45) else c
        for c in fake.dialogs
    ]
    now = 100.0  # the kept chat list is too old now: the second call sees the new messages
    _, second = await call(server, "unread_chats", per_chat=1, chats=next_numbers(first))
    assert "Person 045 Test (chat 45), person, unread 2" in second
    assert chat_numbers(second) == list(range(31, 46))


async def test_the_default_limit_leaves_the_others_for_the_next_part(tmp_path: Path) -> None:
    _, text = await ask(many(22), tmp_path, per_chat=1)
    assert chat_numbers(text) == list(range(1, 21))
    assert next_numbers(text) == [21, 22]


async def test_one_chat_left_is_written_in_the_singular(tmp_path: Path) -> None:
    _, text = await ask(many(2), tmp_path, per_chat=1, limit=1)
    assert "\nNot covered: 1 chat.\n" in text


async def test_more_than_a_hundred_left_are_counted(tmp_path: Path) -> None:
    fake = many(150)
    _, text = await ask(fake, tmp_path, per_chat=1, limit=100)
    assert len(in_lines(text)) == 30
    assert next_numbers(text) == list(range(31, 131))
    assert "Not covered: 120 chats." in text
    assert text.splitlines()[-1] == (
        "20 more chats have unread messages after these; ask for one type of chat or one folder."
    )


async def test_the_next_part_keeps_the_start_of_the_period(tmp_path: Path) -> None:
    before = ago(24)
    _, text = await ask(many(3), tmp_path, per_chat=2, limit=1, since_hours=24)
    found = re.search(rf"{ASK} 2, since (\S+) and chats \[2, 3\] for the next part\.", text)
    assert found is not None, text
    start = datetime.datetime.fromisoformat(found[1])
    assert abs(start - before) < datetime.timedelta(seconds=30)


# --- AC-16: 40,000 characters -------------------------------------------------------------------


async def test_a_long_answer_is_cut_between_chats(tmp_path: Path) -> None:
    fake = many(20, text="x" * 2000, per=10)
    _, text = await ask(fake, tmp_path, per_chat=10)
    assert len(text) <= MAX_ANSWER
    shown = chat_numbers(text)
    assert 0 < len(shown) < 20
    assert shown_numbers(text) == list(range(10, 0, -1)) * len(shown)  # whole entries only
    assert shown + next_numbers(text) == list(range(1, 21))


async def test_only_the_first_entry_is_cut_at_a_whole_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catchup, "MAX_ANSWER", 2500)
    fake = many(2, text="x" * 1500, per=5)
    _, text = await ask(fake, tmp_path, per_chat=5)
    assert len(text) <= 2500
    assert chat_numbers(text) == [1]
    numbers = shown_numbers(text)
    assert numbers == [5, 4, 3][: len(numbers)] and numbers
    assert f"before_message {numbers[-1]} shows" in text
    assert next_numbers(text) == [2]


# --- AC-18, AC-19: waits, refused chats, time -------------------------------------------------


async def test_a_long_wait_on_the_fourth_chat_ends_the_answer(tmp_path: Path) -> None:
    fake = many(5)
    fake.sequences["read_messages"] = [None, None, None, FloodWait(120)]
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert chat_numbers(text) == [1, 2, 3]
    assert re.search(
        r"\n\nTelegram asked the reader to wait [^\n]+, so the answer stops here\.\n"
        r"Not covered: 2 chats\.\nAsk again with per_chat 1 and chats \[4, 5\]",
        text,
    ), text


async def test_a_long_wait_on_the_first_chat_is_the_usual_error(tmp_path: Path) -> None:
    fake = many(3)
    fake.errors["read_messages"] = FloodWait(120)
    is_error, text = await ask(fake, tmp_path, per_chat=1)
    assert is_error
    assert "In: " not in text and "wait" in text


async def test_a_refused_chat_is_counted_and_the_others_are_shown(tmp_path: Path) -> None:
    fake = many(3)
    fake.sequences["read_messages"] = [None, TgError("ChannelPrivate")]
    _, text = await ask(fake, tmp_path, per_chat=1)
    assert chat_numbers(text) == [1, 3]
    assert text.endswith("\n\nCould not be read: 1 chat.")
    assert "Not covered" not in text


async def test_when_every_chat_is_refused_there_is_no_header(tmp_path: Path) -> None:
    fake = many(1)
    fake.errors["read_messages"] = TgError("ChannelPrivate")
    answer = await ask(fake, tmp_path, per_chat=1)
    assert answer == (False, "Could not be read: 1 chat.")
    assert HEADER not in answer[1]


async def test_another_telegram_error_fails_the_call(tmp_path: Path) -> None:
    fake = many(2)
    fake.errors["read_messages"] = TgError("SomethingElse")
    is_error, text = await ask(fake, tmp_path, per_chat=1)
    assert is_error and "In: " not in text


@pytest.mark.parametrize(("step", "covered"), [(25.0, 2), (60.0, 0)])
async def test_the_call_stops_after_sixty_seconds(
    tmp_path: Path, step: float, covered: int
) -> None:
    ticks = iter(range(100))

    async def no_sleep(_: float) -> None:
        return None

    fake = many(5)
    result = await catchup.unread_messages(
        1,
        None,
        None,
        None,
        lambda _c: fake,
        FloodWaiter(no_sleep),
        lists(tmp_path),
        clock=lambda: next(ticks) * step,
    )
    assert len(result.entries) == covered
    assert len(result.left) == 5 - covered


async def test_telegrams_waits_do_not_count_in_the_sixty_seconds(tmp_path: Path) -> None:
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    fake = many(5)
    fake.sequences["read_messages"] = [FloodWait(50), None, FloodWait(50)]
    result = await catchup.unread_messages(
        1,
        None,
        None,
        None,
        lambda _c: fake,
        FloodWaiter(sleep),
        lists(tmp_path),
        clock=lambda: now[0],
    )
    assert len(result.entries) == 5


async def test_session_end_is_the_usual_sign_in_error(tmp_path: Path) -> None:
    fake = many(1)
    fake.errors["read_messages"] = errors.SessionEnded("SessionEnded")
    is_error, text = await ask(fake, tmp_path, per_chat=1)
    assert is_error and "In: " not in text


# --- AC-29: message text is cut at 500 characters ---------------------------------------------


async def test_a_message_text_is_cut_at_500_characters(tmp_path: Path) -> None:
    _, text = await ask(many(1, text="x" * 501), tmp_path, per_chat=1)
    assert "x" * 500 + "… [shortened]" in text
    assert "x" * 501 not in text


async def test_a_message_text_of_500_characters_is_whole(tmp_path: Path) -> None:
    _, text = await ask(many(1, text="x" * 500), tmp_path, per_chat=1)
    assert "x" * 500 in text
    assert "[shortened]" not in text


async def test_read_messages_still_shows_2000_characters(tmp_path: Path) -> None:
    fake = many(1, text="x" * 2001)
    _, text = await call(serve(fake, lists(tmp_path)), "read_messages", chat="1", limit=1)
    assert "x" * 2000 + "… [shortened]" in text
