"""A search in parts keeps the period of its first part (specs 052 and 057): with
`since_hours`, the going-on line gives the fixed start to use as `since`. Synthetic names only."""

import datetime
import re
import time
from pathlib import Path

import file_search_world as files
import pytest
import voice_search_world as voices
from default_access_world import lists
from fakes import FakeTelegram
from voice_scene import ANNA, FakeEngine

from tg_reader import errors, file_search, voice_search
from tg_reader.access import Readable
from tg_reader.errors import NotAnswering, Offline
from tg_reader.service import parse_period
from tg_reader.waits import FloodWaiter

LATER = datetime.timedelta(minutes=1)
FIXED = re.compile(r'since "([^"]+)"')


async def _no_sleep(_: float) -> None:
    return None


def _start_in(text: str, started: datetime.datetime) -> str:
    """The start the answer gives, checked: seconds and an offset, one hour before `started`."""
    found = FIXED.search(text)
    assert found, text
    moment = datetime.datetime.fromisoformat(found[1])
    assert moment.utcoffset() is not None
    assert moment.microsecond == 0
    assert datetime.timedelta() <= started - datetime.timedelta(hours=1) - moment
    assert started - datetime.timedelta(hours=1) - moment < datetime.timedelta(seconds=1)
    assert text.rstrip().endswith(f'Use since "{found[1]}" instead of since_hours.')
    return found[1]


async def test_file_search_parts_keep_the_period_of_the_first_part(tmp_path: Path) -> None:
    fake = files.world()
    for number in range(2, 23):
        files.add(fake, number, "nothing", hours=0.1)
    files.add(fake, 1, "the deposit", hours=59.5 / 60)  # half a minute inside the hour
    first = await files.run(fake, tmp_path, since_hours=1, now=files.NOW)
    start = _start_in(file_search.search_in_files_answer(first).text, files.NOW)
    second = await files.run(
        fake, tmp_path, since=start, older_than=first.older_than, now=files.NOW + LATER
    )
    text = file_search.search_in_files_answer(second).text
    assert "#1  " in text
    assert 'since "' not in text  # no next part


async def test_voice_search_parts_keep_the_period_of_the_first_part(tmp_path: Path) -> None:
    fake, engine = voices.world()
    now = datetime.datetime(2026, 12, 25, 10, 0, 30, 500_000).astimezone()
    voices.say(fake, engine, 1, "the deposit")  # 09:01, half a minute inside the hour
    for number in range(2, 33):
        voices.say(fake, engine, number, "nothing")
    listed = lists(tmp_path)

    async def part(moment: datetime.datetime, **inputs: object) -> tuple[int | None, str]:
        result = await voice_search.search_in_voice(
            ANNA.chat_id,
            "deposit",
            lambda _creds: fake,
            FloodWaiter(_no_sleep, lambda *_: None),
            listed,
            engine=engine,
            clock=engine.clock,
            now=moment,
            **inputs,  # type: ignore[arg-type]
        )
        return result.older_than, voice_search.search_in_voice_answer(result).text

    older_than, text = await part(now, since_hours=1)
    start = _start_in(text, now)
    _, text = await part(now + LATER, since=start, older_than=older_than)
    assert "#1  " in text


async def test_the_going_on_line_is_the_old_one_without_since_hours(tmp_path: Path) -> None:
    fake = files.world()
    for number in range(1, 23):
        files.add(fake, number, "nothing")
    for inputs in ({}, {"since": (files.NOW - datetime.timedelta(days=1)).isoformat()}):
        text = await files.answer(fake, tmp_path, **inputs)
        assert text.endswith("To go on, ask again with older_than 3.")


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="the time zone cannot be set")
@pytest.mark.parametrize("hour", [0, 1])  # 02:30 summer time and 02:30 winter time
def test_the_fixed_start_is_exact_in_the_repeated_hour(
    monkeypatch: pytest.MonkeyPatch, hour: int
) -> None:
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        moment = datetime.datetime(2026, 10, 25, hour, 30, tzinfo=datetime.UTC)
        line = errors.use_since(moment)
        assert line == f'Use since "2026-10-25T02:30:00+0{2 - hour}:00" instead of since_hours.'
        assert parse_period(None, FIXED.search(line)[1]) == moment  # type: ignore[index]
    finally:
        monkeypatch.undo()
        time.tzset()


# --- a download that Telegram never delivers --------------------------------------------------

BROKEN = NotAnswering("NotAnswering")
SKIPPED = "(Telegram did not deliver it; it may work later)"


def _files(tmp_path: Path, *broken: int, error: Exception = BROKEN) -> FakeTelegram:
    fake = files.world()
    for number in (1, 2, 3):
        files.add(fake, number, "the deposit", fail=error if number in broken else None)
    return fake


def _voices(*broken: int, error: Exception = BROKEN) -> tuple[FakeTelegram, FakeEngine]:
    fake, engine = voices.world()
    for number in (1, 2, 3):
        voices.say(fake, engine, number, "the deposit")
    real = fake.fetch_file

    async def fetch(chat: Readable, *, message: int, max_bytes: int) -> bytes | None:
        data = await real(chat, message=message, max_bytes=max_bytes)
        if message in broken:
            raise error
        return data

    fake.fetch_file = fetch  # type: ignore[method-assign]
    return fake, engine


@pytest.mark.parametrize("tool", ["search_in_files", "search_in_voice"])
async def test_a_first_download_that_never_comes_is_named_and_passed(
    tool: str, tmp_path: Path
) -> None:
    text = await _search(tool, tmp_path, 3)
    assert "message 3 " in text and SKIPPED in text
    assert "#2  " in text and "#1  " in text
    assert "older_than" not in text


@pytest.mark.parametrize("tool", ["search_in_files", "search_in_voice"])
async def test_the_second_one_in_a_row_ends_the_call_and_the_next_call_gets_past_it(
    tool: str, tmp_path: Path
) -> None:
    text = await _search(tool, tmp_path, 3, 2)
    assert "message 3 " in text and SKIPPED in text
    assert "#1  " not in text
    assert errors.SEARCH_STOPPED_OFFLINE in text
    assert "ask again with older_than 3." in text
    text = await _search(tool, tmp_path, 3, 2, older_than=3)
    assert "message 2 " in text and "#1  " in text
    assert "older_than" not in text


@pytest.mark.parametrize("tool", ["search_in_files", "search_in_voice"])
async def test_a_later_download_that_never_comes_ends_the_call_as_before(
    tool: str, tmp_path: Path
) -> None:
    text = await _search(tool, tmp_path, 2)
    assert "#3  " in text and "#1  " not in text and SKIPPED not in text
    assert errors.SEARCH_STOPPED_OFFLINE in text
    assert "ask again with older_than 3." in text


@pytest.mark.parametrize("tool", ["search_in_files", "search_in_voice"])
async def test_a_lost_connection_on_the_first_download_is_still_an_error(
    tool: str, tmp_path: Path
) -> None:
    with pytest.raises(Offline):
        await _search(tool, tmp_path, 3, error=Offline("ConnectionError"))


async def _search(
    tool: str,
    tmp_path: Path,
    *broken: int,
    error: Exception = BROKEN,
    **inputs: object,
) -> str:
    if tool == "search_in_files":
        fake = _files(tmp_path, *broken, error=error)
        return await files.answer(fake, tmp_path, **inputs)
    fake, engine = _voices(*broken, error=error)
    result = await voice_search.search_in_voice(
        ANNA.chat_id,
        "deposit",
        lambda _creds: fake,
        FloodWaiter(_no_sleep, lambda *_: None),
        lists(tmp_path),
        engine=engine,
        clock=engine.clock,
        **inputs,  # type: ignore[arg-type]
    )
    return voice_search.search_in_voice_answer(result).text


@pytest.mark.parametrize("tool", ["search_in_files", "search_in_voice"])
async def test_a_passed_message_is_named_also_after_ten_other_skipped_ones(
    tool: str, tmp_path: Path
) -> None:
    """It may work later, so it must not hide in "and 1 more", nor count as looked at."""
    newer = range(4, 14)
    if tool == "search_in_files":
        fake = _files(tmp_path, 3)
        for number in newer:
            files.add(fake, number, "deposit", protected=True)
        text = await files.answer(fake, tmp_path)
    else:
        fake, engine = _voices(3)
        for number in newer:
            voices.say(fake, engine, number, "deposit", protected=True)
        result = await voice_search.search_in_voice(
            ANNA.chat_id,
            "deposit",
            lambda _creds: fake,
            FloodWaiter(_no_sleep, lambda *_: None),
            lists(tmp_path),
            engine=engine,
            clock=engine.clock,
        )
        text = voice_search.search_in_voice_answer(result).text
    line = next(line for line in text.splitlines() if line.startswith("Not searched: "))
    assert line.startswith("Not searched: message 3 ")
    assert SKIPPED in line.split(", message ")[0]
    assert line.endswith(", and 1 more.")
    assert "were looked at" not in text
