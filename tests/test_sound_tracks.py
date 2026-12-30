"""Spec 049: an audio file with more than one sound track. The tool through the real server with
the fake Telegram and a scripted engine, and the loop of the helper with scripted parts. No
speech packages are needed (the real decoder is in `test_sound_tracks_engine.py`). Synthetic
names only.
"""

import asyncio
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from default_access_world import call, lists
from mcp.server.mcpserver.exceptions import ToolError
from test_voice_text import ANNA, fetches, server_of
from voice_scene import FakeEngine, Spoken, add_speech, engine_for_scene, scene

from tg_reader import errors, secrets_store, service, voice, voice_child
from tg_reader.formatting import header
from tg_reader.telegram.models import ChatInfo, ChatKind

README = Path(__file__).resolve().parent.parent / "README.md"
AUDIO, VOICE = b"audio-60", b"audio-57"


def two(**kwargs: Any) -> Spoken:
    return Spoken(
        tracks=[Spoken("Good morning from the agent", total=3), Spoken("Hello", total=4)], **kwargs
    )


@pytest.fixture
def fake() -> Any:
    from default_access_world import CREDS

    secrets_store.save(CREDS)
    fake = scene()
    add_speech(fake, 60, AUDIO, speech="audio", duration=65)
    return fake


@pytest.fixture
def engine() -> FakeEngine:
    engine = engine_for_scene()
    engine.spoken[AUDIO] = two(
        stated=(voice.Track(65.0, "eng", "Agent side"), voice.Track(None, None, None))
    )
    return engine


async def ask(
    fake: Any, engine: FakeEngine, tmp_path: Path, numbers: list[int], **kwargs: Any
) -> tuple[bool, str]:
    server = server_of(fake, engine, lists(tmp_path))
    return await call(server, "voice_text", chat=ANNA.chat_id, messages=numbers, **kwargs)


# --- point 1: the question ------------------------------------------------------------------


async def test_several_tracks_without_a_choice_give_the_question_and_no_text(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    is_error, text = await ask(fake, engine, tmp_path, [60])
    assert not is_error and text.startswith(header())
    assert "This recording has 2 sound tracks. Nothing was read." in text
    assert 'Track 1: length 1:05, language eng, title "Agent side"\n' in text
    assert "\n  Track 2\n" in text
    assert errors.VOICE_TEXT_LABEL not in text and "Good morning" not in text
    assert engine.looks == [voice.ASK]
    sent = fake.messages[ANNA.chat_id][0].date.astimezone().strftime("%d %b %Y at %H:%M")
    assert (
        f'The question: "Telegram Reader found 2 sound tracks in the recording sent on {sent}. '
        'Which one should it read as text: the first, the second, or all?"'
    ) in text
    assert "Ask the person one question in their language" in text
    assert "call voice_text for the same chat with only message 60 and track" in text


@pytest.mark.parametrize(
    ("count", "which"),
    [
        (3, "the first, the second, the third, or all?"),
        (5, "the first, the second, another one by its number up to 5, or all?"),
    ],
)
def test_the_question_for_more_tracks(count: int, which: str) -> None:
    question = errors.track_question(count, "25 Dec 2026 at 09:00")
    assert question.startswith(f"Telegram Reader found {count} sound tracks in the recording")
    assert question.endswith(which)


# --- point 2: the choice --------------------------------------------------------------------


@pytest.mark.parametrize("track", [2, "2", 2.0])
async def test_one_chosen_track(
    fake: Any, engine: FakeEngine, tmp_path: Path, track: object
) -> None:
    _, text = await ask(fake, engine, tmp_path, [60], track=track)
    assert "Sound track 2 of 2:\n" in text and "    Hello\n" in text
    assert "Good morning" not in text and engine.looks == [2]


async def test_all_tracks_each_under_its_number(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    _, text = await ask(fake, engine, tmp_path, [60], track="all")
    first = text.index("Sound track 1 of 2:")
    second = text.index("Sound track 2 of 2:")
    assert first < text.index("Good morning from the agent") < second < text.index("Hello")
    assert engine.looks == [voice.ASK, 1, 2] and fetches(fake) == [60]
    assert engine.closed == 1


async def test_a_track_not_read_in_time_says_so(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[AUDIO] = Spoken(
        tracks=[Spoken("first words", cost=90), Spoken("second words"), Spoken("third")]
    )
    _, text = await ask(fake, engine, tmp_path, [60], track="all")
    assert "first words" in text and "second words" not in text
    assert text.count(errors.TRACK_NOT_READ_TIME) == 2
    assert "Sound track 3 of 3:" in text and engine.looks == [voice.ASK, 1]


async def test_a_track_partly_read_says_where_it_stopped(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[AUDIO] = Spoken(
        tracks=[Spoken("x"), Spoken(cost=200, part="half of it", done=60, total=120)]
    )
    _, text = await ask(fake, engine, tmp_path, [60], track="all")
    assert "half of it" in text
    assert (
        "Read from 0:00 to 1:00 of 2:00, because the time ran out. To read on, call voice_text "
        'with only message 60, track 2 and start "0:58".'
    ) in text


async def test_a_failed_track_does_not_stop_the_others(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[AUDIO] = Spoken(tracks=[Spoken(fail=voice.TooMuchMemory()), Spoken("still")])
    _, text = await ask(fake, engine, tmp_path, [60], track="all")
    assert errors.VOICE_TOO_MUCH_MEMORY in text and "still" in text


async def test_the_answer_holds_all_tracks_of_a_long_recording(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[AUDIO] = Spoken(tracks=[Spoken("word " * 3_000) for _ in range(8)])
    _, text = await ask(fake, engine, tmp_path, [60], track="all")
    assert len(text) < 40_000 and "Sound track 8 of 8:" in text
    assert text.count(voice.SHORTENED) == 8


# --- point 3: one track, voice messages and round videos ------------------------------------


@pytest.mark.parametrize("track", [None, 1, "all"])
async def test_one_track_is_as_before(
    fake: Any, engine: FakeEngine, tmp_path: Path, track: object
) -> None:
    engine.spoken[AUDIO] = Spoken("only words", total=5)
    _, text = await ask(fake, engine, tmp_path, [60], track=track)
    assert "    only words\n" in text
    assert "Sound track" not in text and "sound tracks" not in text


async def test_voice_messages_and_round_videos_are_not_looked_at(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[VOICE] = two()  # even if the file had two
    _, text = await ask(fake, engine, tmp_path, [58, 57])
    assert "sound tracks" not in text and engine.looks == [None, None]


@pytest.mark.parametrize("track", [1, "all"])
async def test_a_voice_message_with_a_choice_is_read_as_before(
    fake: Any, engine: FakeEngine, tmp_path: Path, track: object
) -> None:
    _, text = await ask(fake, engine, tmp_path, [57], track=track)
    assert "See you at the station at six" in text and engine.looks == [None]


# --- point 4: a number that is not there ----------------------------------------------------


async def test_a_track_the_file_does_not_have(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    _, text = await ask(fake, engine, tmp_path, [60], track=3)
    assert "This file has no sound track 3. It has 2 sound tracks." in text
    assert errors.VOICE_TEXT_LABEL not in text


async def test_a_track_a_voice_message_does_not_have_fetches_nothing(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    _, text = await ask(fake, engine, tmp_path, [57], track=2)
    assert "This file has no sound track 2. It has 1 sound track." in text
    assert not fetches(fake) and not engine.looks


@pytest.mark.parametrize("track", [0, -1, 1.5, "both", "0", ""])
async def test_a_wrong_track_is_refused_before_any_request(
    fake: Any, engine: FakeEngine, tmp_path: Path, track: object
) -> None:
    is_error, text = await ask(fake, engine, tmp_path, [60], track=track)
    assert is_error and text == errors.VOICE_TRACK_WRONG and not fake.calls


# --- point 5: several messages --------------------------------------------------------------


async def test_several_messages_ask_for_one_and_read_the_others(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    _, text = await ask(fake, engine, tmp_path, [60, 57])
    assert "This recording has 2 sound tracks." in text
    assert "See you at the station at six" in text


async def test_a_track_with_two_messages_is_refused(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    is_error, text = await ask(fake, engine, tmp_path, [60, 57], track=1)
    assert is_error and text == errors.VOICE_TRACK_ONE_MESSAGE and not fake.calls
    is_error, _ = await ask(fake, engine, tmp_path, [60, 60], track=1)  # one message
    assert not is_error


# --- point 6: words from a stranger's file, and many tracks ---------------------------------


async def test_titles_and_languages_are_one_cleaned_line(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    title = "Left\nhttps://t.me/x\u202e   side " + "t" * 200
    engine.spoken[AUDIO] = two(stated=(voice.Track(None, "e\nn\x00g", title), voice.Track()))
    _, text = await ask(fake, engine, tmp_path, [60])
    line = next(one for one in text.split("\n") if one.startswith("  Track 1:"))
    assert "language e ng, " in line
    shown = line.split('title "', 1)[1][:-1]
    assert shown.startswith("Left https://t.me/x side t") and len(shown) == 60
    assert "\u202e" not in text and "\x00" not in text


async def test_at_most_eight_tracks_are_listed_and_read(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[AUDIO] = Spoken(tracks=[Spoken(f"words {n}") for n in range(1, 12)])
    _, asked = await ask(fake, engine, tmp_path, [60])
    assert "Track 8" in asked and "Track 9" not in asked
    assert '3 more tracks are not listed. "all" reads the first 8.' in asked
    _, everything = await ask(fake, engine, tmp_path, [60], track="all")
    assert "words 8" in everything and "words 9" not in everything
    assert "3 more sound tracks were not read. Ask for one by its number." in everything
    _, tenth = await ask(fake, engine, tmp_path, [60], track=10)
    assert "words 10" in tenth and "Sound track 10 of 11:" in tenth


# --- the loop of the helper -----------------------------------------------------------------


class Parts:
    gaps = False

    def __init__(self, count: int) -> None:
        self.count = count
        self.decoded: list[int] = []

    def tracks(self, data: bytes) -> list[tuple[int, voice.Track]]:
        # The stream 0 cannot be decoded, so the indexes start at 1.
        return [(n, voice.Track(2.0, "eng", f"side {n}")) for n in range(1, self.count + 1)]

    def decode(self, data: bytes, index: int = 0) -> list[int]:
        self.decoded.append(index)
        return [0] * voice.RATE

    def pauses(self, samples: list[int]) -> list[tuple[int, int]]:
        return []

    def recognize(self, piece: list[int]) -> str:
        raise AssertionError


def answers(parts: Parts, *headers: str) -> list[dict[str, Any]]:
    frames = b"".join(f"{header}\nx".encode() for header in headers)
    out = io.StringIO()
    voice_child.serve(io.BytesIO(frames), out, parts)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_the_loop_counts_before_it_reads() -> None:
    parts = Parts(2)
    (listed,) = answers(parts, f"1 {voice.ASK}")
    assert listed["count"] == 2 and listed["list"][1]["title"] == "side 2"
    assert not parts.decoded


def test_the_loop_reads_the_chosen_track() -> None:
    parts = Parts(3)
    total, end = answers(parts, "1 2")
    assert total == {"total": 1.0, "tracks": 3} and end == {"end": True}
    assert parts.decoded == [2]


def test_the_loop_answers_a_number_that_is_not_there() -> None:
    (listed,) = answers(Parts(1), "1 2")
    assert listed["count"] == 1


def test_the_loop_reads_the_only_track_and_the_first_without_a_look() -> None:
    parts = Parts(1)
    assert answers(parts, f"1 {voice.ASK}")[0] == {"total": 1.0}
    assert answers(parts, "1")[0] == {"total": 1.0}
    assert parts.decoded == [1, 0]


def test_the_loop_lists_at_most_eight() -> None:
    (listed,) = answers(Parts(20), f"1 {voice.ASK}")
    assert listed["count"] == 20 and len(listed["list"]) == voice.MAX_TRACKS


def test_the_loop_calls_a_file_with_no_track_unreadable() -> None:
    assert answers(Parts(0), f"1 {voice.ASK}") == [{"fail": "unreadable"}]


# --- documents ------------------------------------------------------------------------------


async def test_the_tool_description_and_the_readme(tmp_path: Path) -> None:
    server = server_of(scene(), engine_for_scene(), lists(tmp_path))
    tool = next(t for t in await server.list_tools() if t.name == "voice_text")
    assert "several sound tracks" in (tool.description or "")
    assert set(tool.input_schema["properties"]) == {"chat", "messages", "track", "start"}
    assert tool.input_schema["required"] == ["chat"]
    readme = README.read_text(encoding="utf-8")
    assert "only the first is read" not in readme and "`track`" in readme


# --- text that is not UTF-8, and a track that is not a number -------------------------------


async def stdio_calls(server: Any, monkeypatch: pytest.MonkeyPatch, *calls: Any) -> list[str]:
    """Run `server` over the real stdio transport and make the `(tool, arguments)` calls one
    after another; the text of each answer. It fails if the server ends."""
    to_server, from_client = os.pipe()
    from_server, to_client = os.pipe()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(os.fdopen(to_server, "rb")))
    stdout = io.TextIOWrapper(os.fdopen(to_client, "wb"), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", stdout)
    running = asyncio.create_task(server.run_stdio_async())
    out = os.fdopen(from_server, "rb")

    def send(**message: Any) -> None:
        os.write(from_client, (json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())

    async def answer() -> dict[str, Any]:
        line = asyncio.create_task(asyncio.to_thread(out.readline))
        done, _ = await asyncio.wait({line, running}, timeout=20, return_when="FIRST_COMPLETED")
        assert line in done, "the server ended or did not answer"
        return json.loads(line.result())["result"]

    texts = []
    try:
        client = {"name": "test", "version": "1"}
        params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
        send(id=0, method="initialize", params=params)
        await answer()
        send(method="notifications/initialized")
        for number, (tool, arguments) in enumerate(calls, 1):
            send(id=number, method="tools/call", params={"name": tool, "arguments": arguments})
            texts.append((await answer())["content"][0]["text"])
    finally:
        os.close(from_client)  # the end of the input ends the server
        await asyncio.wait({running}, timeout=5)
        running.cancel()
        stdout.close()
        out.close()
    return texts


async def test_a_title_that_is_not_utf_8_gives_an_answer_that_can_be_sent(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    pytest.importorskip("av")
    from test_sound_tracks_engine import tracks_file

    data = tracks_file("mp4", "aac", 2, tags=({"title": "Agent side"},))
    data = data.replace(b"Agent side", b"Agent \xe9\xe8de")
    add_speech(fake, 61, data, speech="audio", duration=2)

    class RealHelper(FakeEngine):
        def session(self) -> Any:
            return voice_child.ChildSession(tmp_path)

    _, text = await ask(fake, RealHelper(), tmp_path, [61])
    text.encode()  # the whole answer
    assert 'title "Agent \ufffd\ufffd' in text


async def test_the_server_answers_after_text_that_is_not_utf_8(
    fake: Any, engine: FakeEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lone surrogate from any source: here a chat name, past what Telethon would allow."""
    fake.dialogs = [ChatInfo(4200, ChatKind.PERSON, "Anna \udce9 Test", "anna_test", False)]
    server = server_of(fake, engine, lists(tmp_path))
    first, second = await stdio_calls(
        server, monkeypatch, ("find_chats", {"text": "anna"}), ("status", {})
    )
    assert "Anna \ufffd Test" in first
    assert "Server version" in second


async def test_an_error_text_with_a_lone_surrogate_is_sent_too(
    fake: Any, engine: FakeEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object, **__: object) -> None:
        raise ToolError("bad \udce9 value")

    monkeypatch.setattr(service, "find_chats", fail)
    server = server_of(fake, engine, lists(tmp_path))
    first, second = await stdio_calls(
        server, monkeypatch, ("find_chats", {"text": "anna"}), ("status", {})
    )
    assert "bad \ufffd value" in first and "Server version" in second


def test_the_parent_cleans_what_the_helper_says() -> None:
    track = voice_child._track({"length": None, "language": "e\udce9g", "title": "a\ud800b"})
    assert (track.language, track.title) == ("e\ufffdg", "a\ufffdb")


@pytest.mark.parametrize("track", [True, False])
async def test_a_bool_is_not_a_track(
    fake: Any, engine: FakeEngine, tmp_path: Path, track: bool
) -> None:
    # Changed on purpose: was the answer `errors.VOICE_TRACK_WRONG`; every
    # numeric input now refuses a bool before the tool runs, with one text.
    with pytest.raises(ToolError, match="Give a number here, not true or false."):
        await ask(fake, engine, tmp_path, [60], track=track)
    assert not fake.calls
