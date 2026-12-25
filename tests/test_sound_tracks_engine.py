"""Spec 049: the real decoder and the real helper process on files with 1, 2 and 3 sound tracks.
All files are made here; each track is a tone of its own, so the test knows which one was read.
No speech model is needed: a question is answered before the model is loaded.
"""

import importlib
import importlib.util
import io
import struct
from pathlib import Path
from typing import Any

import pytest

from tg_reader import voice, voice_child

if not importlib.util.find_spec("av") or not importlib.util.find_spec("numpy"):
    pytest.skip("the speech packages are not installed", allow_module_level=True)

av: Any = importlib.import_module("av")
np: Any = importlib.import_module("numpy")

RATE = 48_000
PITCHES = (440, 1000, 2200)


def tracks_file(
    container: str,
    codec: str,
    count: int,
    seconds: float = 2.0,
    tags: tuple[dict[str, str], ...] = (),
) -> bytes:
    """`count` audio streams in one file; stream n is a tone of `PITCHES[n]`."""
    out = io.BytesIO()
    with av.open(out, mode="w", format=container) as file:
        streams = []
        for number in range(count):
            stream = file.add_stream(codec, rate=RATE)
            stream.layout = "mono"
            for key, value in (tags[number] if number < len(tags) else {}).items():
                stream.metadata[key] = value
            streams.append(stream)
        for number, stream in enumerate(streams):
            at = np.arange(int(seconds * RATE))
            tone = (9000 * np.sin(2 * np.pi * PITCHES[number % len(PITCHES)] * at / RATE)).astype(
                np.int16
            )
            wanted = stream.codec_context.codec.audio_formats[0].name
            size = stream.codec_context.frame_size or 1024
            resampler = av.AudioResampler(format=wanted, layout="mono", rate=RATE, frame_size=size)
            frame = av.AudioFrame.from_ndarray(tone.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = RATE
            for piece in [*resampler.resample(frame), *resampler.resample(None)]:
                for packet in stream.encode(piece):
                    file.mux(packet)
            for packet in stream.encode(None):
                file.mux(packet)
    return out.getvalue()


def pitch(samples: Any) -> float:
    spectrum = np.abs(np.fft.rfft(samples))
    return float(spectrum.argmax() * voice.RATE / len(samples))


def broken(data: bytes, which: int) -> bytes:
    """The m4a with the codec of the `which`-th track renamed to one that does not exist. FFmpeg
    reads the codec from `esds` too, so both names go."""
    for name in (b"mp4a", b"esds"):
        at = data.index(b"stsd")
        for _ in range(which + 1):
            at = data.index(name, at + 1)
        data = data[:at] + b"zzzz" + data[at + 4 :]
    return data


@pytest.fixture
def parts(tmp_path: Path) -> voice_child.SherpaParts:
    return voice_child.SherpaParts(tmp_path)


FORMATS = [("ipod", "aac"), ("mp4", "aac"), ("ipod", "alac"), ("ogg", "libopus")]


@pytest.mark.parametrize(("container", "codec"), FORMATS, ids=["m4a", "mp4", "alac", "ogg"])
@pytest.mark.parametrize("count", [2, 3])
def test_each_track_is_counted_and_read(
    parts: voice_child.SherpaParts, container: str, codec: str, count: int
) -> None:
    data = tracks_file(container, codec, count)
    found = parts.tracks(data)
    assert [index for index, _ in found] == list(range(count))
    for index, track in found:
        assert track.length is None or abs(track.length - 2.0) < 0.2
        samples = parts.decode(data, index)
        assert abs(pitch(samples) - PITCHES[index]) < 20
        assert abs(len(samples) / voice.RATE - 2.0) < 0.2 and not parts.gaps


@pytest.mark.parametrize("container", ["mp4", "ogg"])
def test_what_the_file_states_about_its_tracks(
    parts: voice_child.SherpaParts, container: str
) -> None:
    codec = "aac" if container == "mp4" else "libopus"
    data = tracks_file(
        container, codec, 2, tags=({"language": "eng", "title": "Agent side"}, {"language": "und"})
    )
    (_, first), (_, second) = parts.tracks(data)
    assert (first.language, first.title) == ("eng", "Agent side")
    assert first.length is not None and abs(first.length - 2.0) < 0.2
    assert (second.language, second.title) == (None, None)


def test_a_title_that_is_not_utf_8_does_not_stop_the_reading(
    parts: voice_child.SherpaParts,
) -> None:
    data = tracks_file("mp4", "aac", 2, tags=({"title": "Agent side"},))
    assert b"Agent side" in data
    data = data.replace(b"Agent side", b"Agent \xff\xfede")
    assert len(parts.tracks(data)) == 2
    assert abs(pitch(parts.decode(data, 1)) - PITCHES[1]) < 20


@pytest.mark.parametrize("which", [0, 1])
def test_only_tracks_that_can_be_decoded_count(parts: voice_child.SherpaParts, which: int) -> None:
    data = broken(tracks_file("ipod", "aac", 2), which)
    ((index, _),) = parts.tracks(data)
    assert index == 1 - which
    assert abs(pitch(parts.decode(data, index)) - PITCHES[index]) < 20


@pytest.mark.parametrize(("container", "codec"), [("ogg", "libopus"), ("mp3", "libmp3lame")])
def test_joined_files_are_one_track(
    parts: voice_child.SherpaParts, container: str, codec: str
) -> None:
    one = tracks_file(container, codec, 1)
    assert [index for index, _ in parts.tracks(one + one)] == [0]


def test_a_file_that_fails_the_check_is_not_opened_to_count(
    parts: voice_child.SherpaParts, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("opened")

    monkeypatch.setattr(av, "open", never)
    with pytest.raises(voice.Unreadable):
        parts.tracks(tracks_file_bytes_with_a_packed_header())


def tracks_file_bytes_with_a_packed_header() -> bytes:
    return b"\0\0\0\x18ftypM4A " + bytes(12) + b"\0\0\0\x10moov\0\0\0\x08cmov"


async def test_the_real_helper_lists_the_tracks_without_a_model(tmp_path: Path) -> None:
    data = tracks_file("ipod", "aac", 3, tags=({"language": "eng"},))
    session = voice_child.ChildSession(tmp_path)  # no model there: none is loaded
    try:
        asked = await session.read(data, 30, voice.ASK)
        missing = await session.read(data, 30, 4)
    finally:
        await session.close()
    assert isinstance(asked, voice.Tracks) and asked.count == 3
    assert asked.listed[0].language == "eng" and len(asked.listed) == 3
    assert isinstance(missing, voice.Tracks) and missing.count == 3


async def test_the_real_helper_refuses_a_file_with_too_many_streams(tmp_path: Path) -> None:
    data = tracks_file("ipod", "aac", voice_child.MAX_STREAMS + 1, seconds=0.1)
    session = voice_child.ChildSession(tmp_path)
    try:
        with pytest.raises(voice.Unreadable):
            await session.read(data, 30, voice.ASK)
    finally:
        await session.close()


@pytest.mark.parametrize("length", [2**62, 2**62 * 3 // 2])
async def test_an_implausible_length_is_not_stated(tmp_path: Path, length: int) -> None:
    """A fragmented mp4 whose `mdhd` (version 1) states a huge duration: both tracks stay."""
    data = long_mdhd(fragmented_file(), length)
    session = voice_child.ChildSession(tmp_path)
    try:
        asked = await session.read(data, 30, voice.ASK)
    finally:
        await session.close()
    assert isinstance(asked, voice.Tracks) and asked.count == 2
    assert [track.length for track in asked.listed] == [None, None]


def fragmented_file() -> bytes:
    out = io.BytesIO()
    options = {"movflags": "frag_keyframe+empty_moov+default_base_moof"}
    with av.open(out, mode="w", format="mp4", options=options) as file:
        streams = [file.add_stream("aac", rate=RATE) for _ in range(2)]
        for stream in streams:
            stream.layout = "mono"
        for stream in streams:
            frame = av.AudioFrame.from_ndarray(
                np.zeros((1, 1024), np.float32), format="fltp", layout="mono"
            )
            frame.sample_rate = RATE
            for packet in [*stream.encode(frame), *stream.encode(None)]:
                file.mux(packet)
    return out.getvalue()


def long_mdhd(data: bytes, duration: int) -> bytes:
    """Each `mdhd` rewritten as version 1 with this duration; the boxes around grow."""
    out = bytearray(data)
    at = out.find(b"mdhd")
    while at >= 0:
        start = at - 4
        language = bytes(out[start + 28 : start + 32])
        box = struct.pack(">I4sB19xIQ4s", 44, b"mdhd", 1, RATE, duration, language)
        out[start : start + 32] = box
        for name in (b"moov", b"trak", b"mdia"):
            outer = out.rfind(name, 0, start) - 4
            out[outer : outer + 4] = struct.pack(">I", struct.unpack_from(">I", out, outer)[0] + 12)
        at = out.find(b"mdhd", start + 44)
    return bytes(out)
