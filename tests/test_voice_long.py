"""Spec 044, 2.3 and 2.8: recordings up to 60 minutes, read in parts of at most 10 minutes.
The fake Telegram and a scripted engine; synthetic names only.
"""

import io
import json
from pathlib import Path

import pytest
from default_access_world import CREDS, call, lists
from test_voice_text import server_of
from voice_scene import ANNA, FakeEngine, Spoken, add_speech, engine_for_scene, scene

from tg_reader import errors, secrets_store, voice, voice_child


@pytest.fixture
def fake():  # type: ignore[no-untyped-def]
    secrets_store.save(CREDS)
    return scene()


@pytest.fixture
def engine() -> FakeEngine:
    return engine_for_scene()


def said(fake, engine, number: int, duration: float, script: Spoken) -> None:  # type: ignore[no-untyped-def]
    audio = f"audio-{number}".encode()
    add_speech(fake, number, audio, duration=duration)
    engine.spoken[audio] = script


async def ask(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path, *numbers: int, **kwargs: object
) -> tuple[bool, str]:
    server = server_of(fake, engine, lists(tmp_path))
    return await call(server, "voice_text", chat=ANNA.chat_id, messages=list(numbers), **kwargs)


def lines_of(text: str) -> list[str]:
    return text.splitlines()


async def test_a_message_of_5_41_comes_back_whole(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 341, Spoken("all of it", total=341))
    is_error, text = await ask(fake, engine, tmp_path, 60)
    assert not is_error and "    all of it" in lines_of(text)
    assert "Read from" not in text and engine.starts == [0]


async def test_over_60_minutes_is_refused_before_the_download(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    add_speech(fake, 60, b"audio-60", duration=3601)
    _, text = await ask(fake, engine, tmp_path, 60)
    assert "  This message is too long to turn into text. The limit is 60 minutes." in text
    assert engine.heard == []


async def test_the_first_part_ends_with_how_to_go_on(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 2530, Spoken("first part", total=599, cut=True, resume=599))
    _, text = await ask(fake, engine, tmp_path, 60)
    assert lines_of(text)[-3:-1] == [
        "    first part",
        "  Read from 0:00 to 9:59 of 42:10. To read on, call voice_text with only message 60 "
        'and start "9:59".',
    ]


async def test_a_later_part_that_reaches_the_end_says_so(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 700, Spoken("last part", total=100))
    _, text = await ask(fake, engine, tmp_path, 60, start="10:00")
    assert engine.starts == [600]
    assert "  Read from 10:00 to 11:40, the end of the recording." in lines_of(text)


async def test_a_false_short_length_is_not_shown_as_the_full_one(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path
) -> None:
    said(fake, engine, 60, 42, Spoken("first part", total=600, cut=True, resume=598))
    _, text = await ask(fake, engine, tmp_path, 60)
    assert (
        "  Read from 0:00 to 10:00; the recording goes on after that. To read on, call "
        'voice_text with only message 60 and start "9:58".'
    ) in lines_of(text)


async def test_nothing_is_read_past_60_minutes(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 42, Spoken("end of the hour", total=600, cut=True, resume=600))
    _, text = await ask(fake, engine, tmp_path, 60, start="50:00")
    assert (
        "  Read from 50:00 to 60:00; the recording goes on after that. Only the first "
        "60 minutes of a message are read."
    ) in lines_of(text)
    assert 'start "' not in text


async def test_a_start_after_the_end(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 341, Spoken("", total=0))
    _, text = await ask(fake, engine, tmp_path, 60, start="10:00")
    assert "  There is no sound at or after 10:00 in this recording." in lines_of(text)
    assert errors.NO_WORDS not in text


async def test_a_slow_computer_gets_further_with_each_call(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    slow = Spoken("", cost=voice.VOICE_BUDGET * 2, part="a part", done=250, total=600)
    said(fake, engine, 60, 600, slow)
    _, first = await ask(fake, engine, tmp_path, 60)
    assert (
        "  Read from 0:00 to 4:10 of 10:00, because the time ran out. To read on, call "
        'voice_text with only message 60 and start "4:08".'
    ) in lines_of(first)
    _, second = await ask(fake, engine, tmp_path, 60, start="4:08")
    assert engine.starts == [0, 248]
    assert 'start "8:16"' in second


async def test_text_over_the_limit_is_not_lost(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """One message alone holds 30,000 characters; each of several holds 10,000, and what does
    not fit is left for a call that starts there."""
    pieces = tuple((30.0 * n, f"p{n:02d} " + "w" * 996) for n in range(1, 21))
    said(fake, engine, 60, 600, Spoken("", total=600, pieces=pieces))
    _, alone = await ask(fake, engine, tmp_path, 60)
    assert "p20 " in alone and "Read from" not in alone and "[shortened]" not in alone
    _, together = await ask(fake, engine, tmp_path, 60, 57)
    assert "p09 " in together and "p10 " not in together
    assert (
        "  Read from 0:00 to 4:30 of 10:00, because the text of one answer is full. To read "
        'on, call voice_text with only message 60 and start "4:28".'
    ) in lines_of(together)


async def test_a_track_keeps_its_number_in_the_line(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    add_speech(fake, 60, b"audio-60", speech="audio", duration=1200)
    part = Spoken("second side", total=600, cut=True, resume=598)
    engine.spoken[b"audio-60"] = Spoken(tracks=[Spoken("first side", total=5), part])
    _, text = await ask(fake, engine, tmp_path, 60, track=2)
    assert 'only message 60, track 2 and start "9:58".' in text


@pytest.mark.parametrize("start", ["10", "60:00", "1:60", "-1:00", "1:00:00", "soon", 600, ""])
async def test_a_wrong_start_asks_telegram_nothing(fake, engine, tmp_path: Path, start) -> None:  # type: ignore[no-untyped-def]
    result = await ask(fake, engine, tmp_path, 57, start=start)
    assert result == (True, errors.VOICE_START_WRONG)
    assert fake.calls == []


async def test_a_start_is_for_one_message(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    result = await ask(fake, engine, tmp_path, 57, 58, start="1:00")
    assert result == (True, errors.VOICE_START_ONE_MESSAGE)
    assert fake.calls == []


# --- the child's loop ---------------------------------------------------------------------------


class Parts:
    """Samples are positions, so a test sees which sound a piece holds."""

    gaps = False

    def __init__(self, seconds: float, speech: list[tuple[float, float]]) -> None:
        self.sound = range(int(seconds * voice.RATE))
        self.speech = [(int(a * voice.RATE), int(b * voice.RATE)) for a, b in speech]
        self.read: list[range] = []

    def decode(self, data: bytes, index: int = 0, *, video: bool = False, start: int = 0):  # type: ignore[no-untyped-def]
        cap = voice.window(start)[1] * voice.RATE
        return self.sound[start * voice.RATE :][: cap + 1]

    def pauses(self, samples):  # type: ignore[no-untyped-def]
        return [(a, b) for a, b in self.speech if a < len(samples)]

    def recognize(self, piece: range) -> str:
        self.read.append(piece)
        return "piece"


def run_loop(parts: Parts, start: int = 0) -> list[dict[str, object]]:
    header = f"3 from={start}\n" if start else "3\n"
    out = io.StringIO()
    voice_child.serve(io.BytesIO(header.encode() + b"one"), out, parts)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_a_part_ends_in_a_pause_and_the_next_one_starts_there() -> None:
    parts = Parts(900, [(0, 590), (596, 900)])
    lines = run_loop(parts)
    assert lines[0] == {"total": 600.0, "cut": True}
    assert lines[-1] == {"end": True, "read": 593.0, "resume": 593.0}
    assert parts.read[-1].stop == 593 * voice.RATE


def test_without_a_pause_the_next_part_repeats_a_little() -> None:
    lines = run_loop(Parts(900, [(0, 900)]))
    assert lines[-1] == {"end": True, "read": 600.0, "resume": 598.0}


def test_parts_cover_the_whole_sound_without_a_gap() -> None:
    seconds, start, covered = 1500, 0, 0
    speech = [(n * 7.0, n * 7.0 + 6.5) for n in range(215)]
    while True:
        parts = Parts(seconds, speech)
        end = run_loop(parts, start)[-1]
        assert parts.read[0].start <= covered  # nothing is skipped
        covered = parts.read[-1].stop
        if "resume" not in end:
            break
        assert int(start + end["resume"]) > start  # type: ignore[operator]
        start = int(start + end["resume"])  # type: ignore[operator]
    assert covered == seconds * voice.RATE


def test_a_message_just_over_ten_minutes_is_read_whole() -> None:
    lines = run_loop(Parts(604, [(0, 604)]))
    assert lines[0] == {"total": 604.0} and lines[-1] == {"end": True}


def test_a_start_after_the_sound_gives_nothing() -> None:
    assert run_loop(Parts(300, [(0, 300)]), 600) == [{"total": 0.0}, {"end": True}]


# --- more cases for long recordings --------------------------------------------------------------------


def test_the_last_part_before_60_minutes_is_read_to_its_end() -> None:
    """A pause just before 60:00 must not end the part: what follows it would be offered as a
    part of a few seconds, which the same pause would cut to nothing."""
    speech = [(0, 590.3), (590.7, 900)]
    parts = Parts(3700, speech)
    assert run_loop(parts, 3000)[-1] == {"end": True, "read": 600.0, "resume": 600.0}
    assert parts.read[-1].stop == 3600 * voice.RATE
    short = Parts(3700, [(0, 0.3), (0.7, 100)])
    assert run_loop(short, 3590)[-1] == {"end": True, "read": 10.0, "resume": 10.0}


@pytest.mark.parametrize(
    ("start", "total", "line"),
    [
        (
            None,
            480,
            "  The sound that could be read ends at 8:00; the file states 42:10.",
        ),
        (
            "10:00",
            480,
            "  Read from 10:00 to 18:00. The sound that could be read ends there; "
            "the file states 42:10.",
        ),
    ],
)
async def test_sound_that_stops_early_is_not_called_complete(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path, start, total, line
) -> None:
    said(fake, engine, 60, 2530, Spoken("what is there", total=total))
    _, text = await ask(fake, engine, tmp_path, 60, start=start)
    assert line in lines_of(text) and "end of the recording" not in text


async def test_a_start_after_an_early_end_names_the_stated_length(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path
) -> None:
    said(fake, engine, 60, 2530, Spoken("", total=0))
    _, text = await ask(fake, engine, tmp_path, 60, start="20:00")
    line = "  No sound could be read at or after 20:00; the file states 42:10."
    assert line in lines_of(text) and "There is no sound" not in text


async def test_a_length_a_few_seconds_long_is_no_early_end(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 345, Spoken("all of it", total=341))
    _, text = await ask(fake, engine, tmp_path, 60)
    assert "the file states" not in text


async def test_a_length_known_to_be_false_is_not_shown(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    slow = Spoken(cost=voice.VOICE_BUDGET * 2, part="a part", done=180, total=600, cut=True)
    said(fake, engine, 60, 300, slow)
    _, text = await ask(fake, engine, tmp_path, 60)
    assert "5:00" not in text.split("because the time ran out")[0].split("Read from")[1]
    assert "Read from 0:00 to 3:00, because the time ran out; the recording goes on" in text


async def test_not_read_repeats_the_start(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    said(fake, engine, 60, 1200, Spoken("x", cost=voice.VOICE_BUDGET * 2, total=600))
    _, text = await ask(fake, engine, tmp_path, 60, start="10:00")
    assert (
        '  Not read, because the time ran out. Ask again for this message with start "10:00".'
    ) in lines_of(text)


async def test_a_track_not_read_repeats_the_start_and_the_track(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path
) -> None:
    add_speech(fake, 60, b"audio-60", speech="audio", duration=1200)
    late = Spoken("x", cost=voice.VOICE_BUDGET * 2, total=600)
    engine.spoken[b"audio-60"] = Spoken(tracks=[late, late])
    _, chosen = await ask(fake, engine, tmp_path, 60, track=2, start="10:00")
    assert 'Ask again for this message with track 2 and start "10:00".' in chosen
    _, every = await ask(fake, engine, tmp_path, 60, track="all", start="10:00")
    assert every.count('Ask for this track alone with start "10:00".') == 2
