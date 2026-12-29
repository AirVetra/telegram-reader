"""Spec 070: the searches in files and voice messages work about 35 seconds for each call, so
that the turn of spec 063 ends before another reader gives up after 45. Synthetic names only."""

import asyncio
import re
from pathlib import Path

from default_access_world import lists
from fakes import FakeTelegram
from file_search_world import BOOKS, add, downloads, run
from file_search_world import world as file_world
from test_connection_lock import child_env, finish, lines, start
from voice_scene import FakeEngine, Spoken
from voice_search_world import fetches, say, search, server_of, world

from tg_reader import attachment_extract, errors, text_match

__all__ = ["child_env"]  # the fixture of `test_connection_lock`

LIMIT = 30.0  # seconds a test waits for something that must happen; never reached when it works


def older_than(text: str) -> int | None:
    found = re.search(r"ask again with older_than (\d+)\.", text)
    return int(found.group(1)) if found else None


def numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^#(\d+)", text, re.MULTILINE)]


def say_many(count: int, cost: float, text: str = "hello") -> tuple[FakeTelegram, FakeEngine]:
    fake, engine = world()
    for number in range(1, count + 1):
        say(fake, engine, number, text, cost=cost)
    return fake, engine


class Reading:
    """A searcher of files that needs `cost` seconds of the clock for each one."""

    def __init__(self, cost: float) -> None:
        self.now, self.cost = 0.0, cost

    def clock(self) -> float:
        return self.now

    async def __call__(
        self, kind: str, data: bytes, words: tuple[str, ...], remaining: float
    ) -> attachment_extract.Searched:
        if self.cost > remaining:
            self.now += max(remaining, 0)
            raise TimeoutError
        self.now += self.cost
        text = data.decode("utf-8")
        return attachment_extract.Searched(text_match.find(text, words), len(text), None)


# --- where a call ends ------------------------------------------------------------------------


async def test_a_voice_search_ends_before_another_reader_gives_up(tmp_path: Path) -> None:
    fake, engine = say_many(20, cost=4)
    _, text = await search(fake, engine, tmp_path, "penguin")
    assert engine.clock.now <= 45
    assert older_than(text) == 13 and "Not searched:" not in text


async def test_a_file_search_ends_before_another_reader_gives_up(tmp_path: Path) -> None:
    fake = file_world()
    for number in range(1, 21):
        add(fake, number, "nothing here")
    reading = Reading(4)
    result = await run(fake, tmp_path, searcher=reading, clock=reading.clock)
    assert reading.now <= 45
    assert result.older_than == 13 and result.searched == 8 and result.not_searched == ()


async def test_a_long_first_voice_message_is_still_searched_and_nothing_follows(
    tmp_path: Path,
) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit", cost=4)
    say(fake, engine, 2, "the deposit", cost=50)
    _, text = await search(fake, engine, tmp_path)
    assert numbers(text) == [2] and "Not searched" not in text
    assert older_than(text) == 2 and fetches(fake) == [2]


async def test_a_voice_message_cut_by_the_call_is_not_too_slow_and_comes_next(
    tmp_path: Path,
) -> None:
    fake, engine = world()
    say(fake, engine, 1, script=Spoken("the deposit", cost=20, part="the", done=5, total=30))
    say(fake, engine, 2, "the deposit", cost=20)
    server = server_of(fake, engine, lists(tmp_path))
    _, first = await search(fake, engine, tmp_path, server=server)
    assert numbers(first) == [2] and older_than(first) == 2
    assert "too long" not in first and "too slow" not in first and "Not searched:" not in first
    _, second = await search(fake, engine, tmp_path, server=server, older_than=2)
    assert numbers(second) == [1] and older_than(second) is None


async def test_voice_calls_chained_by_older_than_search_every_message_once(
    tmp_path: Path,
) -> None:
    fake, engine = say_many(20, cost=4, text="the deposit")
    server = server_of(fake, engine, lists(tmp_path))
    calls, going, seen = 0, None, []
    while True:
        arguments = {} if going is None else {"older_than": going}
        _, text = await search(fake, engine, tmp_path, server=server, **arguments)
        calls += 1
        seen += numbers(text)
        going = older_than(text)
        if going is None or calls > 5:
            break
    assert calls == 3
    # The hit limit of a call (10) is above the 8 that fit, so each hit shows in one call.
    assert seen == list(range(20, 0, -1))


async def test_file_calls_chained_by_older_than_search_every_file_once(tmp_path: Path) -> None:
    fake = file_world()
    for number in range(1, 21):
        add(fake, number)
    calls, going, seen = 0, None, []
    while True:
        reading = Reading(4)
        result = await run(fake, tmp_path, searcher=reading, clock=reading.clock, older_than=going)
        calls += 1
        seen += [hit.message.id for hit in result.hits]
        going = result.older_than
        if going is None or calls > 5:
            break
    assert calls == 3 and seen == list(range(20, 0, -1))
    assert sorted(set(downloads(fake))) == list(range(1, 21))


# --- a second process -------------------------------------------------------------------------


async def test_a_second_process_gets_its_turn_during_a_long_search(
    child_env: dict[str, str], tmp_path: Path
) -> None:
    """Scaled by 5: a reading of 4 s takes 0.8 s, the wait of 45 s is 9 s, so a slow computer
    has more than 2 s to spare. The clock of the
    search counts only the readings, so the start of the other process costs nothing."""
    fake = file_world()
    for number in range(1, 21):
        add(fake, number, "nothing here")
    events = tmp_path / "events"
    waiting = asyncio.Event()

    class Slow(Reading):
        async def __call__(
            self, kind: str, data: bytes, words: tuple[str, ...], remaining: float
        ) -> attachment_extract.Searched:
            waiting.set()
            while not any(line.startswith("busy ") for line in lines(events)):  # noqa: ASYNC110
                await asyncio.sleep(0.02)
            await asyncio.sleep(max(min(self.cost, remaining), 0) / 5)
            return await super().__call__(kind, data, words, remaining)

    reading = Slow(4)
    async with asyncio.timeout(LIMIT):
        search_call = asyncio.create_task(
            run(fake, tmp_path, chat=BOOKS, searcher=reading, clock=reading.clock)
        )
        await waiting.wait()
        other = start(child_env, events, "0", "9")  # it now waits for the turn
        out = (await asyncio.to_thread(finish, other))[0]
        await search_call
    assert out.strip() != errors.ANOTHER_CALL_RUNNING
