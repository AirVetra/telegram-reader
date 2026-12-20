"""Acceptance tests of spec 029, functional 2.1 and 2.2 (the messages around every search
result), through the real server over a fake Telegram.

@spec: 029-search-context-folders
@regression

Criterion -> test:
 2.1 no window inputs, answer as before: test_no_window_inputs_answer_as_before
 2.1 6 before refused: test_six_before_refused_without_header
 2.1 2.5 after in all chats refused: test_search_all_two_and_a_half_after_refused
 2.1 15 hits, limit 20, 1 before: test_window_limits_results_to_ten
 2.2 2 and 2, two groups: test_two_before_two_after_joins_53_and_50
 2.2 (touch across a deleted message): test_touching_windows_join_across_a_deleted_message
 2.2 1 and 0, three groups: test_one_before_zero_after_three_groups
 2.2 5 and 5, no message twice: test_five_and_five_no_message_twice
 2.2 all chats, "Anna Test" first: test_search_all_anna_group_first
 2.2 period from message 50: test_window_ignores_the_period
 2.2 sender "@anna_test", 1 after: test_window_ignores_the_sender
 2.2 hidden names: tests/test_search_windows_privacy.py
 2.2 "Forum Test", excluded "Secret": test_window_skips_excluded_topic
 2.2 51 deleted: test_deleted_neighbour_uses_no_place
 2.2 2,500-character messages, one whole group: test_long_messages_one_whole_group
 2.2 41 to 50 shortened: test_first_group_shortened_keeps_every_result
 2.2 nothing marked read: test_windows_mark_nothing_read

Synthetic names only; the lists live in the test's temporary folder.
"""

from pathlib import Path

import pytest
from search_windows_world import (
    ANNA,
    ASK_WINDOW,
    CAROL,
    FORUM,
    HEADER,
    SHORTENED,
    TRIP,
    at,
    call,
    found_numbers,
    groups,
    msg,
    numbers,
    ok,
    remove,
    scene,
    serve,
)
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting
from tg_reader.telegram.models import ChatInfo, ChatKind

TRIP_LINE = f"In: Trip Group Test (chat {TRIP.chat_id})"
SECRET_TOPIC = f"topic: {FORUM.chat_id} 3 Secret\n"


def moment(minutes: float) -> str:
    return formatting.moment_text(at(minutes))


def closing(minutes: float) -> str:
    return errors.more_results_before(moment(minutes))


async def test_no_window_inputs_answer_as_before(tmp_path: Path) -> None:
    fake = scene()
    text = await ok(serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract")
    by_id = {m.id: m for m in fake.messages[TRIP.chat_id]}
    blocks = [formatting.message_block(by_id[n]) for n in (53, 50, 20)]
    assert text == "\n\n".join([HEADER, *blocks])


async def test_six_before_refused_without_header(tmp_path: Path) -> None:
    fake = scene()
    error, text = await call(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=6,
    )  # fmt: skip
    assert (error, text) == (True, ASK_WINDOW)
    assert fake.calls == []  # refused before anything is asked from Telegram


async def test_search_all_two_and_a_half_after_refused(tmp_path: Path) -> None:
    fake = scene()
    answer = await call(
        serve(fake, tmp_path), "search_all_chats", words="contract", messages_after=2.5
    )
    assert answer == (True, ASK_WINDOW)
    assert fake.calls == []


async def test_window_limits_results_to_ten(tmp_path: Path) -> None:
    """Row j: with a window a limit of 20 reads as 10, and the closing line names the tenth."""
    fake = scene()
    fake.messages[TRIP.chat_id] = [
        msg(TRIP, n, n, f"contract {n}" if n <= 30 and n % 2 == 0 else f"talk {n}")
        for n in range(100, 0, -1)
    ]  # 15 hits: 2, 4, ..., 30
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=1, limit=20,
    )  # fmt: skip
    assert found_numbers(text) == [30, 28, 26, 24, 22, 20, 18, 16, 14, 12]
    assert text.endswith(closing(12))


async def test_two_before_two_after_joins_53_and_50(tmp_path: Path) -> None:
    """Row d: 53 and 50 touch through their windows, so they form one group 55 to 48."""
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=2, messages_after=2,
    )  # fmt: skip
    assert groups(text) == [list(range(55, 47, -1)), list(range(22, 17, -1))]
    assert found_numbers(text) == [53, 50, 20]
    assert text.count(TRIP_LINE) == 2
    assert text.startswith(f"{HEADER}\n\n{TRIP_LINE}\n#55  ")


async def test_one_before_zero_after_three_groups(tmp_path: Path) -> None:
    """Row e: windows {53, 52} and {50, 49} do not touch: message 51 lies between them."""
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=1, messages_after=0,
    )  # fmt: skip
    assert groups(text) == [[53, 52], [50, 49], [20, 19]]


async def test_touching_windows_join_across_a_deleted_message(tmp_path: Path) -> None:
    """Row d: with 51 deleted, {53, 52} and {50, 49} share no message but touch (no message
    between them), so they form one group."""
    fake = scene()
    remove(fake, TRIP, [51])
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=1, messages_after=0,
    )  # fmt: skip
    assert groups(text) == [[53, 52, 50, 49], [20, 19]]


async def test_five_and_five_no_message_twice(tmp_path: Path) -> None:
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=5, messages_after=5,
    )  # fmt: skip
    shown = numbers(text)
    assert len(shown) == len(set(shown))
    assert groups(text) == [list(range(58, 44, -1)), list(range(25, 14, -1))]


async def test_search_all_anna_group_first(tmp_path: Path) -> None:
    text = await ok(
        serve(scene(), tmp_path), "search_all_chats", words="contract",
        messages_before=2, messages_after=2,
    )  # fmt: skip
    anna_line = f"In: Anna Test (chat {ANNA.chat_id})"
    assert text.startswith(f"{HEADER}\n\n{anna_line}\n#7  ")
    assert groups(text) == [[7, 6, 5, 4, 3], list(range(55, 47, -1)), list(range(22, 17, -1))]
    assert found_numbers(text) == [5, 53, 50, 20]
    assert text.count(TRIP_LINE) == 2


async def test_window_ignores_the_period(tmp_path: Path) -> None:
    since = at(50).strftime("%Y-%m-%dT%H:%M:%S")
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        since=since, messages_before=2,
    )  # fmt: skip
    assert 49 in numbers(text) and 48 in numbers(text)
    assert found_numbers(text) == [53, 50]
    assert 20 not in numbers(text)


async def test_window_ignores_the_sender(tmp_path: Path) -> None:
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id, sender="@anna_test",
        messages_after=1,
    )  # fmt: skip
    assert found_numbers(text) == [53, 50]
    block = text[text.index("#51  ") :].split("\n")[0]
    assert block.endswith("Boris Test (@boris_test)")  # shown, and not marked "(found)"


async def test_window_skips_excluded_topic(tmp_path: Path) -> None:
    """Row c: message 49 of the excluded topic "Secret" is skipped and uses no place."""
    text = await ok(
        serve(scene(), tmp_path, excluded=SECRET_TOPIC), "search_chat", chat=FORUM.chat_id,
        words="harbour", messages_before=2,
    )  # fmt: skip
    assert groups(text) == [[50, 48, 47]]
    assert "Secret" not in text and "#49" not in text
    assert "topic: Plans (2)" in text


async def test_deleted_neighbour_uses_no_place(tmp_path: Path) -> None:
    fake = scene()
    remove(fake, TRIP, [51])
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=0, messages_after=2,
    )  # fmt: skip
    assert groups(text)[0] == [55, 54, 53, 52, 50]
    assert found_numbers(text)[:2] == [53, 50]
    assert "#51" not in text


def long_chat(hits: set[int], count: int) -> list:  # type: ignore[type-arg]
    return [
        msg(TRIP, n, n, ("contract " if n in hits else "plain ") + "x" * 2500)
        for n in range(count, 0, -1)
    ]


async def test_long_messages_one_whole_group(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[TRIP.chat_id] = long_chat(set(range(10, 200, 20)), 200)
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=5, messages_after=5,
    )  # fmt: skip
    assert len(text) < 40_000
    assert groups(text) == [list(range(195, 184, -1))]
    assert found_numbers(text) == [190]
    assert text.endswith("\n\n" + closing(190))
    assert SHORTENED not in text


async def test_first_group_shortened_keeps_every_result(tmp_path: Path) -> None:
    """Row m: the first group alone does not fit; every result stays, window messages go."""
    fake = scene()
    fake.messages[TRIP.chat_id] = long_chat({5, *range(41, 51)}, 100)
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=5, messages_after=5,
    )  # fmt: skip
    assert len(text) < 40_000
    assert found_numbers(text) == list(range(50, 40, -1))
    lines = text.split("\n")
    assert lines[-3:] == [SHORTENED, "", closing(41)]
    shown = numbers(text)
    assert len(shown) < 20  # window messages were left out
    assert 51 in shown and 40 in shown  # the nearest neighbours are kept first


async def test_windows_mark_nothing_read(tmp_path: Path) -> None:
    fake = scene()
    await ok(
        serve(fake, tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=2, messages_after=2,
    )  # fmt: skip
    assert fake.write_requests == []
    kinds = {name for name, _ in fake.calls}
    assert kinds <= {
        "connect", "get_me", "list_dialogs", "search_messages", "messages_up_to",
        "messages_after", "disconnect",
    }  # fmt: skip


async def test_search_chat_word_refusal_before_window_refusal(tmp_path: Path) -> None:
    """Row t: the existing checks of search in one chat come first."""
    answer = await call(serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id,
                        messages_before=6)  # fmt: skip
    assert answer == (True, errors.GIVE_A_WORD)


async def test_search_all_limit_refusal_before_window_refusal(tmp_path: Path) -> None:
    """Row l: "Ask for at least 1 result." wins over the window text."""
    answer = await call(
        serve(scene(), tmp_path), "search_all_chats", words="contract", limit=0,
        messages_before=6,
    )  # fmt: skip
    assert answer == (True, errors.ASK_FOR_ONE_RESULT)


async def test_search_all_period_refusal_before_window_refusal(tmp_path: Path) -> None:
    answer = await call(
        serve(scene(), tmp_path), "search_all_chats", words="contract", before="soon",
        messages_before=6,
    )  # fmt: skip
    assert answer == (True, errors.BAD_BEFORE)


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_whole_float_accepted_and_half_refused(tmp_path: Path, tool: str) -> None:
    args: dict[str, object] = {"words": "contract"}
    if tool == "search_chat":
        args["chat"] = TRIP.chat_id
    whole = await ok(serve(scene(), tmp_path / "a"), tool, messages_before=5.0, **args)
    assert 48 in numbers(whole)  # five before 53
    half = await call(serve(scene(), tmp_path / "b"), tool, messages_before=2.5, **args)
    assert half == (True, ASK_WINDOW)


async def test_topic_limited_search_window_shows_other_topics(tmp_path: Path) -> None:
    """Functional 2.2: in a forum the window holds the neighbours in the whole group."""
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=FORUM.chat_id, words="harbour",
        topic="Plans", messages_before=1, messages_after=1,
    )  # fmt: skip
    assert groups(text) == [[51, 50, 49]]
    assert "topic: Secret (3)" in text and "topic: General (1)" in text


async def test_window_messages_carry_their_links(tmp_path: Path) -> None:
    text = await ok(
        serve(scene(), tmp_path), "search_chat", chat=TRIP.chat_id, words="contract",
        messages_before=1, messages_after=1,
    )  # fmt: skip
    assert "no link" not in text
    assert f"https://t.me/c/{abs(TRIP.chat_id)}/54" in text


async def test_sender_without_words_in_all_chats_with_a_window(tmp_path: Path) -> None:
    """Slice 2: a person as sender with no words; the window joins Anna's ten messages."""
    text = await ok(
        serve(scene(), tmp_path), "search_all_chats", sender="@anna_test", messages_before=1
    )
    assert groups(text) == [list(range(10, 0, -1))]
    assert found_numbers(text) == list(range(10, 0, -1))
    assert text.endswith(closing(201))


async def test_window_near_the_start_has_no_boundary_line(tmp_path: Path) -> None:
    """A result near the start of a chat has a shorter window; no extra line says so."""
    fake = scene()
    fake.dialogs.append(ChatInfo(47, ChatKind.PERSON, "Dora Test", None, False))
    fake.messages[47] = [msg(ChatInfo(47, ChatKind.PERSON, "Dora Test", None, False), 1, 1,
                             "contract", CAROL)]  # fmt: skip
    text = await ok(
        serve(fake, tmp_path), "search_chat", chat=47, words="contract",
        messages_before=3, messages_after=3,
    )  # fmt: skip
    assert groups(text) == [[1]]
    assert text.startswith(f"{HEADER}\n\nIn: Dora Test (chat 47)\n#1  ")
    assert errors.START_OF_CHAT not in text and errors.NEWEST_IN_CHAT not in text
