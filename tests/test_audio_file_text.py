"""Spec 047: the text of audio files. The facts and lines of the reader, and `voice_text` through
the real server with the fake Telegram and a scripted engine. Synthetic names only.
"""

from pathlib import Path
from typing import Any

import pytest
from default_access_world import CREDS, call, lists
from fakes import FakeTopic
from telethon.tl import types
from test_reader_attachments import _ROUND, _VOICE, _doc_media, _document, _facts, _msg
from test_voice_text import (
    ANNA,
    CLIENT_X,
    FORUM,
    ask,
    fetches,
    message_requests,
    server_of,
)
from voice_scene import FakeEngine, Spoken, add_speech, engine_for_scene, scene

from tg_reader import errors, secrets_store, voice
from tg_reader.formatting import header

MB = 1024 * 1024
README = Path(__file__).resolve().parent.parent / "README.md"
AUDIO = types.DocumentAttributeAudio(duration=205, title="Song", performer="Band")
VIDEO = types.DocumentAttributeVideo(duration=3, w=10, h=10)


def _file(*attrs: Any, mime: str, name: str | None = "call.wav", size: int = 2048) -> Any:
    document = _document(*attrs, name=name, size=size)
    document.mime_type = mime
    return _msg(media=_doc_media(document))


# --- what counts as an audio file ------------------------------------------------------------


@pytest.mark.parametrize("mime", ["audio/mpeg", "application/octet-stream"])
async def test_a_document_marked_as_audio_counts(mime: str) -> None:
    got = await _facts(_file(AUDIO, mime=mime, name="call.mp3"))
    assert (got.speech, got.duration, got.speech_size) == ("audio", 205, 2048)
    # As before: no name in the line of a marked audio file, and `attachment_text` still sees it.
    assert got.message.media_label == "[audio: 3:25, 2 KB]"
    assert got.has_file is True


@pytest.mark.parametrize("mime", ["audio/x-wav", "Audio/FLAC"])
async def test_a_document_with_an_audio_mime_type_counts(mime: str) -> None:
    got = await _facts(_file(mime=mime))
    assert (got.speech, got.duration, got.speech_size) == ("audio", None, 2048)
    assert got.message.media_label == "[audio: call.wav, 2 KB]"
    assert (got.has_file, got.file_name) == (True, "call.wav")


async def test_an_audio_file_with_no_name_has_no_name_in_its_line() -> None:
    got = await _facts(_file(mime="audio/ogg", name=None))
    assert got.message.media_label == "[audio: 2 KB]"


@pytest.mark.parametrize(
    ("attrs", "mime"),
    [
        ((), "text/plain"),
        ((), "video/mp4"),
        ((VIDEO,), "video/mp4"),
        ((VIDEO,), "audio/mp4"),  # a video file stays refused, whatever its type says
        ((VIDEO, AUDIO), "video/mp4"),
        ((types.DocumentAttributeAnimated(),), "audio/mpeg"),
    ],
)
async def test_other_files_do_not_count(attrs: tuple[Any, ...], mime: str) -> None:
    got = await _facts(_file(*attrs, mime=mime))
    assert (got.speech, got.duration, got.speech_size) == (None, None, None)


@pytest.mark.parametrize(("attr", "speech"), [(_VOICE, "voice"), (_ROUND, "round")])
async def test_voice_and_round_stay_what_they_were(attr: Any, speech: str) -> None:
    got = await _facts(_file(attr, mime="audio/ogg", name=None))
    assert got.speech == speech


# --- the tool --------------------------------------------------------------------------------


@pytest.fixture
def fake() -> Any:
    secrets_store.save(CREDS)
    return scene()


@pytest.fixture
def engine() -> FakeEngine:
    found = engine_for_scene()
    found.spoken[b"audio-60"] = Spoken("The lecture starts now", total=90)
    return found


async def test_the_words_of_an_audio_file(fake: Any, engine: FakeEngine, tmp_path: Path) -> None:
    add_speech(fake, 60, b"audio-60", speech="audio", duration=90)
    is_error, text = await ask(fake, engine, tmp_path, 60)
    assert not is_error and text.startswith(header())
    assert errors.VOICE_TEXT_LABEL in text and "The lecture starts now" in text
    # The same requests as for a voice message, with the same download cap.
    assert message_requests(fake) == ["attachment_facts", "fetch_file"]
    fetch = next(args for name, args in fake.calls if name == "fetch_file")
    assert fetch[2] == voice.MAX_AUDIO_BYTES == 20 * MB


@pytest.mark.parametrize(
    ("kwargs", "line"),
    [
        ({"protected": True}, errors.VOICE_PROTECTED),
        ({"timer": True}, errors.VOICE_TIMER),
        ({"duration": 301}, errors.VOICE_TOO_LONG),
        ({"size": 20 * MB + 1}, errors.VOICE_TOO_LARGE),
        ({"speech": None}, errors.NOT_SPEECH),
    ],
)
async def test_a_refused_audio_file_is_not_fetched(
    fake: Any, engine: FakeEngine, tmp_path: Path, kwargs: dict[str, Any], line: str
) -> None:
    add_speech(fake, 60, b"audio-60", **{"speech": "audio", **kwargs})
    _, text = await ask(fake, engine, tmp_path, 60)
    assert line in text and fetches(fake) == [] and engine.heard == []


async def test_an_audio_file_of_unknown_length_is_read_and_a_cut_is_said(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[b"audio-60"] = Spoken("A very long talk", total=305, cut=True)
    add_speech(fake, 60, b"audio-60", speech="audio", duration=None, size=None)
    _, text = await ask(fake, engine, tmp_path, 60)
    assert "A very long talk" in text and errors.VOICE_CUT in text


async def test_an_audio_file_of_an_excluded_chat_is_not_asked_for(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    fake.dialogs.append(CLIENT_X)
    add_speech(fake, 60, b"audio-60", chat=CLIENT_X, speech="audio")
    server = server_of(fake, engine, lists(tmp_path, excluded=f"{CLIENT_X.chat_id}\n"))
    is_error, text = await call(server, "voice_text", chat=CLIENT_X.chat_id, messages=[60])
    assert is_error and "excluded by the owner" in text
    assert message_requests(fake) == [] and engine.sessions == 0


async def test_an_audio_file_of_a_closed_chat_is_not_asked_for(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    server = server_of(fake, engine, lists(tmp_path, opened="mode: review\n"))
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds the record
    engine.clock.now += 1000  # past the chat-list cache
    fake.add_chat(CLIENT_X)
    add_speech(fake, 60, b"audio-60", chat=CLIENT_X, speech="audio")
    result = await call(server, "voice_text", chat=CLIENT_X.chat_id, messages=[60])
    assert result == (True, errors.CHAT_NOT_OPEN)
    assert message_requests(fake) == [] and engine.sessions == 0


async def test_an_audio_file_of_an_excluded_topic_is_not_fetched(
    engine: FakeEngine, tmp_path: Path
) -> None:
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs = [FORUM]
    fake.topics[FORUM.chat_id] = [FakeTopic(5, "Money")]
    add_speech(fake, 60, b"audio-60", chat=FORUM, speech="audio", topic=5)
    path = lists(tmp_path)
    path.write_text(f"[[topics]]\nchat = {FORUM.chat_id}\ntopic = 5\n", encoding="utf-8")
    server = server_of(fake, engine, path)
    is_error, _ = await call(server, "voice_text", chat=FORUM.chat_id, messages=[60])
    assert is_error and fetches(fake) == [] and engine.heard == []


# --- the texts -------------------------------------------------------------------------------


def test_the_refusal_names_all_three_kinds() -> None:
    assert errors.NOT_SPEECH == (
        "This message is not a voice message, a round video or an audio file."
    )


def test_the_question_is_true_for_an_audio_file() -> None:
    for text in (errors.VOICE_QUESTION, errors.VOICE_EXPLANATION, errors.VOICE_NO_MODEL):
        assert "voice message" not in text
        assert "recording" in text


async def test_the_tool_description_covers_audio_files(tmp_path: Path) -> None:
    server = server_of(scene(), engine_for_scene(), lists(tmp_path))
    tool = next(t for t in await server.list_tools() if t.name == "voice_text")
    description = tool.description or ""
    for words in ('"[audio: ...]"', "audio files", "Music gives no useful text", "Video files"):
        assert words in description


def test_the_readme_covers_audio_files() -> None:
    text = README.read_text(encoding="utf-8")
    section = text.split("\n### Voice text\n")[1].split("\n### ")[0]
    for words in ("audio file", "Music gives no useful text", "mp3", "flac"):
        assert words in section


async def test_a_recording_that_needs_too_much_memory_says_so_and_the_next_is_read(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[b"audio-61"] = Spoken(fail=voice.TooMuchMemory())
    add_speech(fake, 60, b"audio-60", speech="audio")
    add_speech(fake, 61, b"audio-61", speech="audio")
    is_error, text = await ask(fake, engine, tmp_path, 60, 61)
    assert not is_error and errors.VOICE_TOO_MUCH_MEMORY in text
    assert "The lecture starts now" in text


async def test_missing_sound_is_said_after_the_text(
    fake: Any, engine: FakeEngine, tmp_path: Path
) -> None:
    engine.spoken[b"audio-60"] = Spoken("Only a part of it", total=9, gaps=True)
    add_speech(fake, 60, b"audio-60", speech="audio")
    _, text = await ask(fake, engine, tmp_path, 60)
    assert text.index("Only a part of it") < text.index(errors.VOICE_GAPS)


def test_the_readme_quotes_the_current_refusal() -> None:
    text = README.read_text(encoding="utf-8")
    assert "This message is not a voice message or a round video." not in text
    assert errors.NOT_SPEECH in text
