"""Addition to spec 053: a long wait in the middle of a part, and a group with
many topics. Synthetic names.

@spec: 053-mentions-all-groups
"""

import datetime
import re
from dataclasses import replace
from pathlib import Path

import pytest
from default_access_world import lists
from fakes import FakeTopic
from test_unanswered_mentions_acceptance import (
    ANNA,
    HEADER,
    NOW,
    WAIT_TEXT,
    WORK,
    World,
    ago,
    answer,
    mention,
    owner_message,
    serve,
)
from test_unanswered_mentions_parts import (
    ask,
    named,
    number,
    searched,
    shown,
    signed_in,  # noqa: F401 - autouse fixture
    world_of,
)

from tg_reader import errors
from tg_reader.errors import FloodWait, LongWait
from tg_reader.waiting import MentionsResult, unanswered_mentions_answer

WAIT_LINE = "Telegram asks to wait 10 minutes before the next request."


LINE = re.compile(
    r"Topics with mentions not checked in (.+) \(chat (-?\d+)\): (\d+)\. Ask with chat \2, "
    r'since "([^"]+)", limit 50(?:, min_waiting_hours (\d+))?, without continue_from and '
    r"since_hours, to check the whole group\."
)


def topics_line(text: str) -> tuple[int, dict[str, object]]:
    """The count of the topics line in `text`, and the inputs of the call that it names."""
    found = LINE.search(text)
    assert found is not None, text
    name, chat, count, since, waiting = found.groups()
    assert name == "Work Forum" and int(chat) == WORK.chat_id
    call: dict[str, object] = {"chat": int(chat), "since": since, "limit": 50}
    if waiting is not None:
        call["min_waiting_hours"] = int(waiting)
    return int(count), call


def forum(topics: int) -> World:
    """One forum with a mention in each of the topics 2..topics+1, newest topic 2."""
    world = World(WORK, ANNA)
    world.fake.topics[WORK.chat_id] = {i: FakeTopic(f"T{i}") for i in range(1, topics + 2)}
    for i in range(2, topics + 2):
        world.mention(WORK, mention(1000 + i, ago(minutes=i), ANNA, topic_id=i))
    return world


class Clock:
    """Every topic check takes `step` seconds."""

    def __init__(self, world: World, step: float = 1.0) -> None:
        self.now = 0.0
        real = world.fake.search_topic_page

        async def slow(*args: object, **kw: object) -> object:
            self.now += step
            return await real(*args, **kw)  # type: ignore[arg-type]

        world.fake.search_topic_page = slow  # type: ignore[method-assign]

    def __call__(self) -> float:
        return self.now


def calls(world: World, name: str) -> int:
    return sum(1 for called, _ in world.fake.calls if called == name)


# --- A long wait in the middle of a part ------------------------------------------------------


async def test_a_long_wait_keeps_the_checked_groups_and_the_parts_go_on() -> None:
    world = world_of([named(i) for i in range(5)])
    world.fake.sequences["mentions_page"] = [None, None, None, FloodWait(600)]
    first = await ask(world)
    assert (sorted(shown(first)), first.not_yet, first.wait) == ([100, 101, 102], 2, "10 minutes")
    second = await ask(world, continue_from=first.next_from)
    assert (sorted(shown(second)), second.not_yet, second.wait) == ([103, 104], 0, None)


async def test_the_wait_answer_says_how_to_go_on_with_not_checked_yet_last() -> None:
    world = world_of([named(i) for i in range(3)])
    world.fake.sequences["mentions_page"] = [None, FloodWait(600)]
    text = (await answer(world)).splitlines()
    assert text[0] == HEADER and "message 100" in text[1]
    assert text[-2] == WAIT_LINE
    assert text[-1].startswith("Not checked yet: 2 groups. To go on, ask again with")
    assert world.fake.calls[-1][0] in ("mentions_page", "disconnect")  # no request after it


async def test_a_wait_in_the_owner_check_drops_that_group_only() -> None:
    world = world_of([named(i) for i in range(3)])
    world.fake.sequences["search_messages"] = [None, FloodWait(600)]
    first = await ask(world)
    assert (shown(first), first.not_yet) == ([100], 2)
    second = await ask(world, continue_from=first.next_from)
    assert sorted(shown(second)) == [101, 102]


async def test_a_wait_after_checked_groups_with_no_hit_is_not_the_no_mentions_text() -> None:
    world = world_of([named(1), named(2)], mentions=False)
    world.fake.sequences["mentions_page"] = [None, FloodWait(600)]
    text = await answer(world)
    assert text.splitlines()[:2] == [errors.NO_MENTIONS_CHECKED, WAIT_LINE]
    assert "Not checked yet: 1 group." in text


async def test_a_wait_before_anything_was_checked_is_the_wait_text_only() -> None:
    world = world_of([named(1), named(2)])
    world.fake.sequences["mentions_page"] = [FloodWait(120)]
    assert await answer(world) == WAIT_TEXT
    one = forum(3)
    one.fake.sequences["search_topic_page"] = [FloodWait(120)]
    with pytest.raises(LongWait):
        await ask(one)


async def test_a_wait_between_topics_keeps_the_checked_topics() -> None:
    world = forum(5)
    world.fake.sequences["search_topic_page"] = [None, None, FloodWait(600)]
    text = (await answer(world)).splitlines()
    assert "topic 2  message 1002" in text[1] and "topic 3  message 1003" in text[2]
    assert topics_line(text[3])[0] == 3 and text[4:] == [WAIT_LINE]


async def test_no_topic_names_are_asked_after_a_wait() -> None:
    world = forum(3)
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    text = await answer(world)
    assert "topic 2  message 1002" in text and calls(world, "topic_titles") == 0


# --- A group with many topics -----------------------------------------------------------------


async def test_many_topics_stop_at_twice_the_time_and_are_counted() -> None:
    world = forum(99)
    clock = Clock(world)
    result = await ask(world, clock=clock)
    assert clock.now == 30.0 and calls(world, "search_topic_page") == 30
    assert shown(result) == list(range(1002, 1032)) and result.not_yet == 0
    text = unanswered(result)
    assert topics_line(text[-1])[0] == 69


def unanswered(result: MentionsResult) -> list[str]:
    return unanswered_mentions_answer(result).text.splitlines()


async def test_the_first_topic_is_checked_when_the_time_is_over() -> None:
    world = forum(3)
    ticks = iter(range(0, 10**6, 100))
    result = await ask(world, clock=lambda: float(next(ticks)))
    assert shown(result) == [1002] and calls(world, "search_topic_page") == 1


async def test_a_cut_group_is_passed_and_the_next_part_goes_on_after_it() -> None:
    world = forum(40)
    later = named(1, last=ago(days=1))
    world.fake.dialogs.append(later)
    world.mention(later, mention(7, ago(days=1), ANNA))
    clock = Clock(world)
    first = await ask(world, clock=clock)
    assert first.not_yet == 1
    second = await ask(world, continue_from=first.next_from, clock=clock)
    assert shown(second) == [7] and searched(world) == [WORK.chat_id, number(1)]


async def test_a_call_with_chat_checks_the_whole_group() -> None:
    world = forum(40)
    result = await ask(world, clock=Clock(world), chat=WORK.chat_id)
    assert len(shown(result)) == 40 and result.topics_left is None


async def test_no_no_mentions_text_when_topics_were_not_checked() -> None:
    world = forum(3)
    for i in range(2, 5):
        world.post(WORK, owner_message(2000 + i, ago(seconds=i), topic_id=i))
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    text = (await answer(world)).splitlines()
    assert text[0] == HEADER and topics_line(text[1])[0] == 2 and text[2:] == [WAIT_LINE]
    assert "No unanswered" not in "".join(text)


async def test_an_excluded_topic_is_not_counted_and_not_checked(tmp_path: Path) -> None:
    world = forum(4)
    path = lists(tmp_path, excluded=f"topic: {WORK.chat_id} 3\n")
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    result = await serve(world.script(), path).call_tool("unanswered_mentions", {})
    text = result.content[0].text  # type: ignore[union-attr]
    assert topics_line(text)[0] == 2 and "T3" not in text and "1003" not in text


# --- The call that the topics line names ------------------------------------------------------


async def test_the_named_call_from_a_first_part_finds_the_unchecked_mention() -> None:
    world = forum(1)
    # Just inside the default period. Counted from now, not from `NOW`: on a slow machine the
    # test runs many minutes after the file was loaded.
    now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    edge = now - datetime.timedelta(hours=168) + datetime.timedelta(minutes=5)
    world.fake.topics[WORK.chat_id][9] = FakeTopic("T9")
    world.mention(WORK, mention(9, edge, ANNA, topic_id=9))
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    first = await answer(world)
    assert "message 9 " not in first
    count, call = topics_line(first)
    assert count == 1 and "message 9  mention" in await answer(world, **call)


@pytest.mark.parametrize(
    ("inputs", "age"),
    [({}, 169), ({"since_hours": 5}, 6)],
    ids=["default period", "since_hours"],
)
async def test_the_named_call_from_a_later_part_counts_from_the_first_part(
    inputs: dict[str, object], age: int
) -> None:
    """The first part ran two hours ago: the mention is inside its period only."""
    first_now = NOW - datetime.timedelta(hours=2)
    world = forum(1)
    world.fake.topics[WORK.chat_id][9] = FakeTopic("T9")
    world.mention(WORK, mention(9, ago(hours=age), ANNA, topic_id=9))
    newer = named(1, last=NOW + datetime.timedelta(minutes=1))
    world.fake.dialogs.append(newer)
    world.mention(newer, mention(7, ago(hours=3), ANNA))
    ticks = iter(range(0, 10**6, 20))
    one = await ask(world, now=first_now, clock=lambda: float(next(ticks)), **inputs)
    assert shown(one) == [7] and one.not_yet == 1
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    two = await ask(world, continue_from=one.next_from, **inputs)
    count, call = topics_line("\n".join(unanswered(two)))
    assert count == 1 and 9 not in shown(two)
    start = datetime.datetime.fromisoformat(str(call["since"]))
    real = first_now - datetime.timedelta(hours=int(inputs.get("since_hours", 168)))  # type: ignore[call-overload]
    assert real - datetime.timedelta(minutes=1) < start <= real
    assert 9 in shown(await ask(world, **call))


async def test_the_named_limit_reaches_past_the_checked_topics() -> None:
    world = forum(40)
    count, call = topics_line("\n".join(unanswered(await ask(world, clock=Clock(world)))))
    assert count == 10 and 1041 in shown(await ask(world, **call))


async def test_the_named_call_keeps_a_given_waiting_limit() -> None:
    world = forum(3)
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    text = await answer(world, min_waiting_hours=1)
    assert topics_line(text)[1]["min_waiting_hours"] == 1


# --- A wait inside a group with later groups left ---------------------------------------------


async def test_a_wait_inside_a_group_ends_the_part_and_the_later_groups_go_on() -> None:
    world = forum(3)
    later = [named(i, last=ago(days=1, minutes=i)) for i in (1, 2)]
    for i, chat in enumerate(later):
        world.fake.dialogs.append(chat)
        world.mention(chat, mention(7 + i, ago(days=1), ANNA))
    world.fake.sequences["search_topic_page"] = [None, FloodWait(600)]
    first = await ask(world)
    assert searched(world) == [WORK.chat_id]
    assert (first.not_yet, first.wait, shown(first)) == (2, "10 minutes", [1002])
    assert unanswered(first)[-1].startswith("Not checked yet: 2 groups.")
    second = await ask(world, continue_from=first.next_from)
    assert sorted(shown(second)) == [7, 8]
    assert searched(world) == [WORK.chat_id, number(1), number(2)]


async def test_a_wait_after_free_groups_only_is_the_wait_text_only() -> None:
    world = world_of([named(2)])
    world.fake.dialogs.append(named(1, last=NOW, last_out=True))  # sorts first, no request
    world.fake.sequences["mentions_page"] = [FloodWait(120)]
    assert await answer(world) == WAIT_TEXT


# --- A wait at the topic names ----------------------------------------------------------------


async def test_a_wait_at_the_topic_names_keeps_the_lines_and_says_so() -> None:
    other = replace(WORK, chat_id=WORK.chat_id - 1, name="Second Forum")
    world = forum(1)
    world.fake.dialogs.append(other)
    world.fake.topics[other.chat_id] = {2: FakeTopic("Other")}
    world.mention(other, mention(5, ago(hours=1), ANNA, topic_id=2))
    world.fake.sequences["topic_titles"] = [FloodWait(600)]
    text = (await answer(world)).splitlines()
    assert "topic 2  message 1002" in "".join(text) and "topic 2  message 5 " in "".join(text)
    assert text[-1] == WAIT_LINE
    assert calls(world, "topic_titles") == 1
