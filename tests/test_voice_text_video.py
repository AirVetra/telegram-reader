"""Spec 078: the words of a video. The facts of the reader, `voice_text` through the real server
with a scripted engine, the child's loop and the decoder of the sound of a video. No speech
model, no network; synthetic names only.

@spec: 078-video
"""

import dataclasses
import io
import json
from pathlib import Path
from typing import Any

import pytest
import video_files as files
from default_access_world import CREDS, lists
from mcp import Client
from telethon.tl import types
from test_audio_file_text import _file
from test_reader_attachments import _ROUND, _facts
from test_voice_text import ask, fetches, server_of
from voice_scene import ANNA, FakeEngine, Spoken, add_speech, engine_for_scene, scene

from tg_reader import attachments, errors, secrets_store, voice, voice_child, voice_search

MB = 1024 * 1024
VIDEO = types.DocumentAttributeVideo(duration=8, w=64, h=48)
SILENT = types.DocumentAttributeVideo(duration=8, w=64, h=48, nosound=True)
GIF = types.DocumentAttributeAnimated()


# --- the facts -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "attrs, mime",
    [
        ((VIDEO,), "video/mp4"),
        ((VIDEO,), "video/webm"),
        ((), "video/mp4"),
        ((), "video/quicktime"),
    ],
)
async def test_a_video_and_a_video_file_count(attrs: tuple[Any, ...], mime: str) -> None:
    got = await _facts(_file(*attrs, mime=mime, name="v.mp4", size=4096))
    assert (got.video, got.speech, got.speech_size) == (True, "video", 4096)
    assert got.duration == (8 if attrs else None)


async def test_a_round_video_stays_round_and_is_a_video() -> None:
    got = await _facts(_file(_ROUND, mime="video/mp4", name=None))
    assert (got.video, got.speech) == (True, "round")


@pytest.mark.parametrize("attrs", [(VIDEO, GIF), (GIF,)])
async def test_an_animation_is_not_a_video(attrs: tuple[Any, ...]) -> None:
    got = await _facts(_file(*attrs, mime="video/mp4", name="g.mp4"))
    assert (got.video, got.speech) == (False, None)


async def test_a_video_telegram_states_as_silent() -> None:
    got = await _facts(_file(SILENT, mime="video/mp4", name="v.mp4"))
    assert got.silent is True


async def test_an_audio_file_is_not_a_video() -> None:
    got = await _facts(_file(mime="audio/ogg", name=None))
    assert (got.video, got.speech) == (False, "audio")


# --- voice_text ----------------------------------------------------------------------------------


@pytest.fixture
def fake() -> Any:
    secrets_store.save(CREDS)
    return scene()


@pytest.fixture
def engine() -> FakeEngine:
    found = engine_for_scene()
    found.spoken[b"video-61"] = Spoken("We paint the fence on Friday", total=8)
    return found


def add(fake: Any, number: int, data: bytes, **kwargs: Any) -> None:
    kwargs.setdefault("speech", "video")
    add_speech(fake, number, data, **kwargs)


async def test_the_words_of_a_video(fake: Any, engine: FakeEngine, tmp_path: Path) -> None:
    add(fake, 61, b"video-61", duration=8)
    is_error, text = await ask(fake, engine, tmp_path, 61)
    assert not is_error and "    We paint the fence on Friday" in text.split("\n")
    assert errors.VOICE_TEXT_LABEL in text and engine.videos == [True]


async def test_voice_and_round_are_read_as_before(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    await ask(fake, engine, tmp_path, 57, 58)
    assert engine.videos == [False, False]


@pytest.mark.parametrize(
    "facts, said",
    [
        ({"size": attachments.MAX_FILE_BYTES + 1}, errors.VOICE_TOO_LARGE),
        ({"duration": 3601}, errors.VOICE_TOO_LONG),
        ({"protected": True}, errors.VOICE_PROTECTED),
        ({"timer": True}, errors.VOICE_TIMER),
        ({"silent": True}, errors.VIDEO_NO_SOUND),
    ],
)
async def test_one_line_and_no_download(
    fake: Any, engine: FakeEngine, tmp_path: Path, facts: dict[str, Any], said: str
) -> None:
    silent = facts.pop("silent", False)
    add(fake, 61, b"video-61", **facts)
    if silent:
        key = (ANNA.chat_id, 61)
        fake.facts[key] = dataclasses.replace(fake.facts[key], silent=True)
    _, text = await ask(fake, engine, tmp_path, 61)
    assert f"  {said}" in text.split("\n") and fetches(fake) == [] and engine.heard == []


async def test_a_video_larger_than_stated_is_not_read(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    add(fake, 61, bytes(attachments.MAX_FILE_BYTES + 1), size=10)
    _, text = await ask(fake, engine, tmp_path, 61)
    assert errors.VOICE_TOO_LARGE in text and engine.heard == []


async def test_search_in_voice_does_not_listen_to_videos(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    add(fake, 61, b"video-61")
    server = server_of(fake, engine, lists(tmp_path))
    async with Client(server) as client:
        await client.call_tool("search_in_voice", {"chat": ANNA.chat_id, "words": "fence"})
    assert b"video-61" not in engine.heard


def test_voice_search_has_the_same_kinds_as_before() -> None:
    assert '("voice", "round")' in Path(voice_search.__file__).read_text(encoding="utf-8")


# --- a video with two sound tracks (spec 049) ----------------------------------------------------


def two_tracks(engine: FakeEngine) -> None:
    engine.spoken[b"video-61"] = Spoken(
        tracks=[Spoken("from the microphone", total=3), Spoken("from the computer", total=3)]
    )


async def test_a_video_with_two_sound_tracks_asks_which(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    add(fake, 61, b"video-61", duration=8)
    two_tracks(engine)
    _, text = await ask(fake, engine, tmp_path, 61)
    assert "This recording has 2 sound tracks. Nothing was read." in text
    assert engine.looks == [voice.ASK] and engine.videos == [True]


@pytest.mark.parametrize(
    "track, words",
    [(2, ["from the computer"]), ("all", ["from the microphone", "from the computer"])],
)
async def test_the_tracks_of_a_video_can_be_read(
    fake: Any, engine: FakeEngine, tmp_path: Path, track: Any, words: list[str]
) -> None:
    add(fake, 61, b"video-61", duration=8)
    two_tracks(engine)
    server = server_of(fake, engine, lists(tmp_path))
    async with Client(server) as client:
        result = await client.call_tool(
            "voice_text", {"chat": ANNA.chat_id, "messages": [61], "track": track}
        )
    text = result.content[0].text  # type: ignore[union-attr]
    assert all(f"    {said}" in text.split("\n") for said in words), text
    assert engine.videos and all(engine.videos)


@pytest.mark.parametrize(
    "sounds, found",
    [(("aac", "aac"), [0, 1]), (("alac", "aac"), [1])],
    ids=["both", "one-codec-not-opened"],
)
def test_the_tracks_of_a_video(sounds: tuple[str, ...], found: list[int]) -> None:
    parts = voice_child.SherpaParts(Path("."))
    got = parts.tracks(files.video(1, sound=sounds), video=True)
    assert [index for index, _ in got] == found


# --- the child ---------------------------------------------------------------------------------


class Parts:
    gaps = False

    def __init__(self) -> None:
        self.seen: list[bool] = []
        self.listed: list[bool] = []

    def tracks(self, data: bytes, *, video: bool = False) -> list[tuple[int, voice.Track]]:
        self.listed.append(video)
        return [(0, voice.Track())]

    def decode(self, data: bytes, index: int = 0, *, video: bool = False) -> list[int]:
        self.seen.append(video)
        return [0] * voice.RATE

    def pauses(self, samples: list[int]) -> list[tuple[int, int]]:
        return []

    def recognize(self, piece: list[int]) -> str:
        return ""


@pytest.mark.parametrize(
    "header, video", [(b"3 video\n", True), (b"3 1 video\n", True), (b"3\n", False)]
)
def test_the_loop_passes_the_video_mark_on(header: bytes, video: bool) -> None:
    parts, out = Parts(), io.StringIO()
    voice_child.serve(io.BytesIO(header + b"abc"), out, parts)
    assert parts.seen == [video]
    assert parts.listed == ([video] if b" 1 " in header else [])
    assert json.loads(out.getvalue().splitlines()[0]) == {"total": 1.0}


def decode(data: bytes, *, video: bool = True) -> Any:
    return voice_child.SherpaParts(Path(".")).decode(data, video=video)


@pytest.mark.parametrize("sound", ["aac", "libmp3lame", "libopus"])
def test_the_sound_of_a_video_is_decoded(sound: str) -> None:
    assert len(decode(files.video(1, sound=sound))) > 0


@pytest.mark.parametrize(
    "data",
    [files.video(1), files.video(1, sound="alac")],
    ids=["no-sound", "codec"],
)
def test_a_video_with_no_sound_or_another_sound_codec_is_unreadable(data: bytes) -> None:
    with pytest.raises(voice.Unreadable):
        decode(data)


def test_a_video_that_is_not_an_mp4_is_unreadable() -> None:
    with pytest.raises(voice.Unreadable):
        decode(files.video(1, sound="libopus", codec="libvpx-vp9", container="webm"))


def test_an_audio_file_of_another_codec_is_still_decoded() -> None:
    assert len(decode(files.video(1, sound="alac"), video=False)) > 0
