"""Spec 057: the voice text kept in memory. Synthetic only.

@spec: 057-search-in-voice
"""

import asyncio
import inspect
import sys
import time
from pathlib import Path

import pytest
from voice_scene import Clock

from tg_reader import voice_cache
from tg_reader.server import build_server
from tg_reader.voice_cache import (
    ENTRY_COST,
    MAX_CHARS,
    SWEEP_SECONDS,
    TTL_SECONDS,
    Transcript,
    VoiceTexts,
    sleep_clock,
)


def text_of(length: int) -> Transcript:
    return Transcript(((1.0, "x" * length),), 1.0, False, False)


def test_the_approved_limits() -> None:
    assert (MAX_CHARS, TTL_SECONDS) == (2_000_000, 3600)


def test_an_entry_dies_an_hour_after_its_last_use() -> None:
    clock = Clock()
    texts = VoiceTexts(clock)
    texts.use(1)
    texts.put((1, 1), text_of(5))
    clock.now = 3599
    assert texts.get((1, 1)) == text_of(5)
    clock.now += 3599  # the use a moment ago counts
    assert texts.get((1, 1)) is not None
    clock.now += 3600
    assert texts.get((1, 1)) is None and len(texts) == 0


def test_the_least_recently_used_goes_first_above_the_size_limit() -> None:
    texts = VoiceTexts(Clock(), max_chars=3 * (10 + ENTRY_COST))
    texts.use(1)
    for number in (1, 2, 3):
        texts.put((1, number), text_of(10))
    assert texts.get((1, 1)) is not None
    texts.put((1, 4), text_of(10))
    assert [texts.get((1, n)) is not None for n in (1, 2, 3, 4)] == [True, False, True, True]
    assert texts.chars <= 3 * (10 + ENTRY_COST)
    texts.put((1, 5), text_of(10_000))  # larger than all of it: not kept, the rest stays
    assert texts.get((1, 5)) is None and len(texts) == 3


def test_another_account_drops_everything() -> None:
    texts = VoiceTexts(Clock())
    texts.use(1)
    texts.put((1, 1), text_of(5))
    texts.use(1)
    assert len(texts) == 1
    texts.use(2)
    assert len(texts) == 0 and texts.chars == 0


def test_an_unknown_account_keeps_nothing() -> None:
    texts = VoiceTexts(Clock())
    texts.use(0)
    texts.put((1, 1), text_of(5))
    assert len(texts) == 0


async def test_an_idle_server_lets_old_text_go() -> None:
    texts = VoiceTexts(ttl=0.02)
    texts.use(1)
    texts.put((1, 1), text_of(5))
    await asyncio.sleep(0.1)
    assert len(texts) == 0


def test_the_module_writes_nothing() -> None:
    source = Path(__file__).parents[1] / "src" / "tg_reader" / "voice_cache.py"
    code = source.read_text(encoding="utf-8")
    assert not any(word in code for word in ("open(", "write", "import os", "pathlib", "logging"))


def test_time_that_the_computer_slept_counts() -> None:
    """The counting clock moved by one hour: the text is gone at the next use."""
    clock, wall = Clock(), Clock()
    texts = VoiceTexts(clock, wall=lambda: wall.now)
    texts.use(1)
    texts.put((1, 1), text_of(5))
    clock.now = 3600
    assert texts.get((1, 1)) is None and len(texts) == 0 and texts.chars == 0


@pytest.mark.parametrize(("counted", "by_hand"), [(10, 4000), (4000, -4000), (4000, 0)])
def test_the_system_time_can_only_end_a_text_earlier(counted: float, by_hand: float) -> None:
    """The wall clock also counts, in case the counting clock missed a sleep; set back by
    hand, it never keeps a text longer."""
    clock, wall = Clock(), Clock()
    texts = VoiceTexts(clock, wall=lambda: wall.now)
    texts.use(1)
    texts.put((1, 1), text_of(5))
    clock.now, wall.now = counted, by_hand
    assert texts.get((1, 1)) is None


def test_the_time_set_back_and_forth_between_two_entries() -> None:
    clock, wall = Clock(), Clock()
    texts = VoiceTexts(clock, wall=lambda: wall.now)
    texts.use(1)
    texts.put((1, 1), text_of(5))
    wall.now = -5000  # set back by hand
    texts.put((1, 2), text_of(5))
    wall.now = -1000  # and forward: only the second entry is an hour old by this clock
    texts.put((1, 3), text_of(5))
    assert len(texts) == 2 and texts.get((1, 2)) is None and texts.get((1, 1)) is not None


async def test_the_timer_wakes_at_least_every_minute() -> None:
    texts = VoiceTexts(Clock())
    texts.use(1)
    texts.put((1, 1), text_of(5))
    assert texts._timer is not None
    assert texts._timer.when() - asyncio.get_running_loop().time() <= SWEEP_SECONDS == 60
    texts.clear()


async def test_after_a_sleep_the_timer_lets_the_text_go_without_a_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice_cache, "SWEEP_SECONDS", 0.01)
    clock = Clock()
    texts = VoiceTexts(clock)
    texts.use(1)
    texts.put((1, 1), text_of(5))
    await asyncio.sleep(0.05)
    assert len(texts) == 1
    clock.now = 3600  # slept: the timer of the loop did not count this time
    await asyncio.sleep(0.05)
    assert len(texts) == 0


@pytest.mark.parametrize(
    ("system", "clock_name"),
    [("darwin", "CLOCK_MONOTONIC_RAW"), ("linux", "CLOCK_BOOTTIME"), ("win32", None)],
)
def test_the_clock_counts_sleep_on_each_system(
    monkeypatch: pytest.MonkeyPatch, system: str, clock_name: str | None
) -> None:
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(time, "monotonic", lambda: 7.0)
    monkeypatch.setattr(time, "CLOCK_MONOTONIC_RAW", 4, raising=False)
    monkeypatch.setattr(time, "CLOCK_BOOTTIME", 9, raising=False)
    monkeypatch.setattr(time, "clock_gettime", lambda which: float(which), raising=False)
    expected = 7.0 if clock_name is None else float(getattr(time, clock_name))
    assert sleep_clock() == expected


def test_the_server_keeps_text_by_the_clock_that_counts_sleep() -> None:
    assert inspect.signature(build_server).parameters["kept_clock"].default is sleep_clock
    assert inspect.signature(VoiceTexts).parameters["clock"].default is sleep_clock
    assert inspect.signature(VoiceTexts).parameters["wall"].default is time.time
