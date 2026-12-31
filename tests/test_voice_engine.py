"""Spec 044, slice 5: what needs the speech packages. Skipped as a whole without it. The sound files
are made here (a tone), so no model and no recording is needed.

The last test runs the real child process with a real model. It is off unless
`TG_VOICE_TEST_MODEL` names a folder with the model files (and `silero_vad.onnx`); it needs no
file of a certain size. On macOS it makes speech with `say`.
"""

import importlib.util
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from conftest import unix_only

from tg_reader import voice, voice_child

if any(importlib.util.find_spec(name) is None for name in ("av", "numpy", "sherpa_onnx")):
    pytest.skip("the speech packages are not installed", allow_module_level=True)

av: Any = importlib.import_module("av")
np: Any = importlib.import_module("numpy")


def encode(samples: Any, rate: int, container: str, codec: str) -> bytes:
    """One channel of float samples as an audio file in memory."""
    out = io.BytesIO()
    with av.open(out, mode="w", format=container) as file:
        stream = file.add_stream(codec, rate=rate)
        stream.layout = "mono"
        size = stream.codec_context.frame_size or 960
        for at in range(0, len(samples), size):
            chunk = (samples[at : at + size] * 32767).astype(np.int16)
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = rate
            frame.pts = at
            for packet in stream.encode(frame):
                file.mux(packet)
        for packet in stream.encode(None):
            file.mux(packet)
    return out.getvalue()


def tone(seconds: float, rate: int = 48_000) -> Any:
    return (0.3 * np.sin(2 * np.pi * 440 * np.arange(int(seconds * rate)) / rate)).astype(
        np.float32
    )


@pytest.fixture
def parts(tmp_path: Path) -> voice_child.SherpaParts:
    return voice_child.SherpaParts(tmp_path)


@pytest.mark.parametrize(
    ("container", "codec"), [("ogg", "libopus"), ("mp4", "aac")], ids=["voice", "round-video"]
)
def test_the_sound_of_telegram_formats_is_decoded_to_one_channel(
    parts: voice_child.SherpaParts, container: str, codec: str
) -> None:
    samples = parts.decode(encode(tone(2.0), 48_000, container, codec))
    assert samples.ndim == 1 and samples.dtype == np.float32
    assert abs(len(samples) / voice.RATE - 2.0) < 0.2
    assert 0.1 < float(np.abs(samples).max()) <= 1.0


def test_sound_longer_than_allowed_is_not_decoded_past_the_cap(
    parts: voice_child.SherpaParts,
) -> None:
    data = encode(tone(voice.DECODE_SECONDS + 20, 16_000), 16_000, "ogg", "libopus")
    # One sample more than the cap: the sign that sound was dropped.
    assert len(parts.decode(data)) == voice.DECODE_SECONDS * voice.RATE + 1


@pytest.mark.parametrize(
    "data",
    [b"", b"OggS" + bytes(200), b"#EXTM3U\n#EXT-X-MEDIA\nhttp://example.invalid/a.ts\n"],
    ids=["empty", "damaged", "playlist"],
)
def test_what_is_not_sound_is_unreadable(parts: voice_child.SherpaParts, data: bytes) -> None:
    with pytest.raises(voice.Unreadable):
        parts.decode(data)


@pytest.mark.parametrize("rate", [5, 100, 4000])
def test_a_very_low_sample_rate_is_unreadable(parts: voice_child.SherpaParts, rate: int) -> None:
    """A tiny file that would grow to gigabytes when resampled to 16,000 Hz."""
    data = encode(np.zeros(4608, np.float32), rate, "ogg", "flac")
    assert len(data) < 4096
    with pytest.raises(voice.Unreadable):
        parts.decode(data)


def test_a_video_without_sound_is_unreadable(parts: voice_child.SherpaParts) -> None:
    out = io.BytesIO()
    with av.open(out, mode="w", format="mp4") as file:
        stream = file.add_stream("mpeg4", rate=5)
        stream.width, stream.height, stream.pix_fmt = 16, 16, "yuv420p"
        frame = av.VideoFrame.from_ndarray(np.zeros((16, 16, 3), np.uint8), format="rgb24")
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            file.mux(packet)
    with pytest.raises(voice.Unreadable):
        parts.decode(out.getvalue())


@pytest.mark.parametrize(
    ("container", "codec"),
    [("ogg", "libopus"), ("mp4", "aac"), ("mp3", "libmp3lame")],
    ids=["voice", "m4a", "mp3"],
)
def test_a_later_part_is_the_same_sound_as_in_the_whole(
    parts: voice_child.SherpaParts, container: str, codec: str
) -> None:
    """A tone that rises, so that each second sounds different."""
    rate, seconds = 16_000, 40
    at = np.arange(seconds * rate) / rate
    data = encode(
        (0.3 * np.sin(2 * np.pi * (200 * at + 10 * at**2))).astype(np.float32),
        rate,
        container,
        codec,
    )
    whole = parts.decode(data)
    later = parts.decode(data, start=25)
    assert np.array_equal(later, whole[25 * voice.RATE :])
    assert not parts.gaps


def test_a_part_after_the_end_is_empty(parts: voice_child.SherpaParts) -> None:
    data = encode(tone(2.0), 48_000, "ogg", "libopus")
    assert len(parts.decode(data, start=600)) == 0


MODEL = os.environ.get("TG_VOICE_TEST_MODEL")


def spoken(tmp_path: Path, text: str, speaker: str | None = None) -> bytes:
    aiff = tmp_path / "said.aiff"
    voice_of = ["-v", speaker] if speaker else []
    subprocess.run(["say", *voice_of, "-o", str(aiff), text], check=True)  # noqa: S603, S607
    resampler = av.AudioResampler(format="s16", layout="mono", rate=48_000)
    with av.open(str(aiff)) as file:
        chunks = [
            out.to_ndarray()[0] for f in file.decode(audio=0) for out in resampler.resample(f)
        ]
    return encode(np.concatenate(chunks).astype(np.float32) / 32768, 48_000, "ogg", "libopus")


real_engine = [
    pytest.mark.skipif(not MODEL, reason="set TG_VOICE_TEST_MODEL to run the real engine"),
    pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("say"), reason="needs `say`"),
]


def needs_model(test: Any) -> Any:
    for mark in real_engine:
        test = mark(test)
    return test


def new_files_holding(started: float, folders: list[Path], needles: list[bytes]) -> list[Path]:
    """Files directly in `folders`, written since `started`, that hold one of the needles. Only
    the top level: the system's temporary folders are too large to walk."""
    found = []
    for folder in folders:
        for path in folder.iterdir():
            try:
                if path.is_file() and path.stat().st_mtime >= started:
                    data = path.read_bytes()
                    if any(needle in data for needle in needles):
                        found.append(path)
            except OSError:
                continue
    return found


def listing(folder: Path) -> dict[str, tuple[int, float]]:
    return {p.name: (p.stat().st_size, p.stat().st_mtime) for p in folder.iterdir()}


@needs_model
async def test_the_real_child_reads_a_spoken_sentence_and_writes_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = spoken(tmp_path, "The train to the station leaves at six in the evening.")
    silence = encode(np.zeros(48_000 * 5, np.float32), 48_000, "ogg", "libopus")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    before = listing(Path(str(MODEL)))
    started = time.time() - 1
    session = voice_child.ChildSession(Path(str(MODEL)))
    try:
        heard = await session.read(audio, voice.VOICE_BUDGET)
        nothing = await session.read(silence, voice.VOICE_BUDGET)
    finally:
        await session.close()
    assert heard.complete
    assert "train" in heard.text.lower() and "station" in heard.text.lower()
    assert nothing.complete and nothing.text == ""
    assert list(cwd.iterdir()) == [] and listing(Path(str(MODEL))) == before
    needles = [audio[100:400], heard.text.encode()]
    roots = [Path(tempfile.gettempdir()), Path("/tmp"), Path(str(MODEL))]  # noqa: S108
    assert new_files_holding(started, roots, needles) == []


@needs_model
@pytest.mark.parametrize(
    ("speaker", "word", "expected"),
    [
        ("Milena", "Да", ("да",)),
        ("Milena", "Нет", ("нет",)),
        ("Milena", "Ок", ("ок", "okay", "ok")),
        ("Milena", "Привет", ("привет",)),
        ("Samantha", "No", ("no",)),
        ("Samantha", "Yes", ("yes",)),
    ],
)
async def test_one_short_word_is_heard(
    tmp_path: Path, speaker: str, word: str, expected: tuple[str, ...]
) -> None:
    session = voice_child.ChildSession(Path(str(MODEL)))
    try:
        heard = await session.read(spoken(tmp_path, word, speaker), voice.VOICE_BUDGET)
    finally:
        await session.close()
    assert heard.text.lower().strip(" .!?") in expected


@needs_model
@pytest.mark.parametrize("level", [0.0, 0.003, 0.03], ids=["silence", "quiet", "louder"])
async def test_silence_and_noise_give_no_text(level: float) -> None:
    noise = (np.random.default_rng(1).standard_normal(48_000 * 5) * level).astype(np.float32)
    session = voice_child.ChildSession(Path(str(MODEL)))
    try:
        heard = await session.read(encode(noise, 48_000, "ogg", "libopus"), voice.VOICE_BUDGET)
    finally:
        await session.close()
    assert heard.text == ""


def swelling_noise(seconds: float, seed: int, rms: float = 0.03) -> bytes:
    """A voice message with a soft noise like a breath: low-pass noise that swells and fades."""
    count = int(seconds * 48_000)
    white = np.random.default_rng(seed).standard_normal(count + 47)
    low = np.convolve(white, np.ones(48) / 48, mode="valid")
    low *= np.sin(np.pi * np.arange(count) / count) ** 2
    samples = (low / np.sqrt((low**2).mean()) * rms).astype(np.float32)
    return encode(samples, 48_000, "ogg", "libopus")


async def said(audio: bytes) -> str:
    session = voice_child.ChildSession(Path(str(MODEL)))
    try:
        return (await session.read(audio, voice.VOICE_BUDGET)).text
    finally:
        await session.close()


@needs_model
@pytest.mark.parametrize("seed", [0, 1, 2])
async def test_a_swelling_noise_of_two_seconds_gives_no_text(seed: int) -> None:
    assert await said(swelling_noise(2.0, seed)) == ""


@needs_model
@pytest.mark.xfail(strict=True, reason="known limit: a short noise can give an invented word")
async def test_a_swelling_noise_of_half_a_second_gives_no_text() -> None:
    assert await said(swelling_noise(0.5, 0)) == ""


@needs_model
@pytest.mark.parametrize(
    ("speaker", "word", "decibels", "expected"),
    [("Milena", "Нет", -30, "нет"), ("Samantha", "Done", -20, "done")],
)
async def test_one_quiet_word_is_heard(
    tmp_path: Path, speaker: str, word: str, decibels: int, expected: str
) -> None:
    """A detector threshold above 0.5 loses these."""
    loud = voice_child.SherpaParts(tmp_path).decode(spoken(tmp_path, word, speaker))
    quiet = (loud * 10 ** (decibels / 20)).astype(np.float32)
    heard = await said(encode(quiet, voice.RATE, "ogg", "libopus"))
    assert heard.lower().strip(" .!?") == expected


# --- spec 047: audio files -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("container", "codec", "rate"),
    [
        ("mp3", "libmp3lame", 44_100),
        ("ipod", "aac", 44_100),
        ("ipod", "alac", 44_100),
        ("adts", "aac", 44_100),
        ("ogg", "libopus", 48_000),
        ("wav", "pcm_s16le", 8_000),
        ("wav", "pcm_s16le", 44_100),
        ("flac", "flac", 96_000),
    ],
)
def test_the_formats_of_audio_files_are_decoded(
    parts: voice_child.SherpaParts, container: str, codec: str, rate: int
) -> None:
    samples = parts.decode(audio_file(tone(2.0, rate), rate, container, codec))
    assert samples.ndim == 1 and not parts.gaps
    assert abs(len(samples) / voice.RATE - 2.0) < 0.2
    assert float(np.abs(samples).max()) > 0.1


def audio_file(samples: Any, rate: int, container: str, codec: str) -> bytes:
    """Like `encode`, for codecs that want their own sample format."""
    out = io.BytesIO()
    with av.open(out, mode="w", format=container) as file:
        stream = file.add_stream(codec, rate=rate)
        stream.layout = "mono"
        wanted = stream.codec_context.codec.audio_formats[0].name
        size = stream.codec_context.frame_size or 1024
        resampler = av.AudioResampler(format=wanted, layout="mono", rate=rate, frame_size=size)
        frame = av.AudioFrame.from_ndarray(
            (samples * 32767).astype(np.int16).reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = rate
        for piece in [*resampler.resample(frame), *resampler.resample(None)]:
            for packet in stream.encode(piece):
                file.mux(packet)
        for packet in stream.encode(None):
            file.mux(packet)
    return out.getvalue()


def test_an_amr_recording_is_decoded(parts: voice_child.SherpaParts) -> None:
    # 100 frames of 20 ms, mode 12.2 kbit/s: the bytes of a phone recorder.
    samples = parts.decode(b"#!AMR\n" + (b"\x3c" + bytes(31)) * 100)
    assert abs(len(samples) / voice.RATE - 2.0) < 0.2


def wav(
    rate: int = 16_000, channels: int = 1, data: bytes = bytes(32_000), size: int = -1
) -> bytes:
    """A WAV file with a header that can lie about the length of its data."""
    fmt = struct.pack(
        "<HHIIHH", 1, channels, rate, rate * channels * 2 % 2**32, channels * 2 % 2**16, 16
    )
    length = len(data) if size < 0 else size
    body = b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", length) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.mark.parametrize("size", [0xFFFF_FFF0, 2])
def test_a_wrong_declared_length_does_not_get_past_the_bytes(
    parts: voice_child.SherpaParts, size: int
) -> None:
    samples = parts.decode(wav(size=size))
    assert len(samples) <= voice.RATE


def test_a_long_file_with_a_short_declared_length_is_still_capped(
    parts: voice_child.SherpaParts,
) -> None:
    seconds = voice.DECODE_SECONDS + 30
    data = wav(8_000, data=bytes(2 * 8_000 * seconds), size=16_000)
    assert len(parts.decode(data)) <= voice.DECODE_SECONDS * voice.RATE + 1


@pytest.mark.parametrize(
    "data",
    [
        wav(rate=2_000_000_000),
        wav(rate=1_000_000),
        wav(rate=100),
        wav(channels=65),
        wav(channels=65_535),
        wav()[:30],
        b"fLaC" + bytes(200),
        b"#!AMR\n",
        b"\xff\xf1" + bytes(200),
    ],
    ids=[
        "rate-2GHz",
        "rate-1MHz",
        "rate-100Hz",
        "65-channels",
        "65535-channels",
        "cut-header",
        "damaged-flac",
        "empty-amr",
        "damaged-aac",
    ],
)
def test_damaged_and_lying_audio_files_are_unreadable(
    parts: voice_child.SherpaParts, data: bytes
) -> None:
    with pytest.raises(voice.Unreadable):
        parts.decode(data)


def png(side: int) -> bytes:
    """A blank picture of `side` x `side` pixels; small as a file, large once decoded."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    packer = zlib.compressobj(9)
    row = bytes(1 + side * 4)
    packed = b"".join(packer.compress(row) for _ in range(side)) + packer.flush()
    head = struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", packed) + chunk(b"IEND", b"")
    )


def flac_with_covers(covers: int, side: int) -> bytes:
    flac = audio_file(tone(2.0, 48_000), 48_000, "flac", "flac")
    picture = png(side)
    block = (
        struct.pack(">II", 3, 9)
        + b"image/png"
        + struct.pack(">IIIIII", 0, 0, 0, 0, 0, len(picture))
        + picture
    )
    # After the stream description (4 bytes of block header, 34 of data).
    last = flac[4] & 0x80
    blocks = [bytes([6]) + len(block).to_bytes(3, "big") + block for _ in range(covers)]
    blocks[-1] = bytes([6 | last]) + blocks[-1][1:]
    return flac[:4] + bytes([flac[4] & 0x7F]) + flac[5:42] + b"".join(blocks) + flac[42:]


def video_and_sound(side: int) -> bytes:
    """An MP4 with a picture track of `side` x `side` pixels before its sound."""
    out = io.BytesIO()
    with av.open(out, mode="w", format="mp4") as file:
        video = file.add_stream("libx264", rate=1)
        video.width, video.height, video.pix_fmt = side, side, "yuv420p"
        sound = file.add_stream("aac", rate=48_000)
        sound.layout = "mono"
        frame = av.VideoFrame(side, side, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in [*video.encode(frame), *video.encode(None)]:
            file.mux(packet)
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=48_000, frame_size=1024)
        samples = av.AudioFrame.from_ndarray(
            (tone(2.0) * 32767).astype(np.int16).reshape(1, -1), format="s16", layout="mono"
        )
        samples.sample_rate = 48_000
        for piece in [*resampler.resample(samples), *resampler.resample(None)]:
            for packet in sound.encode(piece):
                file.mux(packet)
        for packet in sound.encode(None):
            file.mux(packet)
    return out.getvalue()


PEAK = """
import resource, sys
from pathlib import Path
from tg_reader import voice, voice_child
data = Path(sys.argv[1]).read_bytes()
samples = voice_child.SherpaParts(Path(".")).decode(data)
if sys.platform == "linux":  # ru_maxrss there starts with the memory of the parent
    with open("/proc/self/status") as status:
        peak = next(int(x.split()[1]) for x in status if x.startswith("VmHWM"))
else:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(len(samples) // voice.RATE, peak // (1024 if sys.platform == "darwin" else 1))
"""


@unix_only
@pytest.mark.parametrize(
    "make",
    [lambda: flac_with_covers(6, 12_000), lambda: video_and_sound(8192)],
    ids=["cover-pictures", "video-inside"],
)
def test_pictures_in_an_audio_file_are_not_decoded(tmp_path: Path, make: Any) -> None:
    """macOS and Linux set no memory limit; a few hundred KB must not take gigabytes."""
    file = tmp_path / "file.bin"
    file.write_bytes(make())
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", PEAK, str(file)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-500:]
    seconds, kilobytes = map(int, done.stdout.split())
    assert seconds == 2
    assert kilobytes < 150 * 1024


def test_a_file_with_too_many_streams_is_unreadable(parts: voice_child.SherpaParts) -> None:
    """Each stream costs memory. FFmpeg says `MemoryError` at the limit; that is the file's
    fault, not a computer that is short of memory."""
    out = io.BytesIO()
    with av.open(out, mode="w", format="mp4") as file:
        streams = [file.add_stream("aac", rate=48_000) for _ in range(voice_child.MAX_STREAMS + 1)]
        for stream in streams:  # all before the first packet opens the file
            stream.layout = "mono"
        for stream in streams:
            frame = av.AudioFrame.from_ndarray(
                np.zeros((1, 1024), np.float32), format="fltp", layout="mono"
            )
            frame.sample_rate = 48_000
            for packet in [*stream.encode(frame), *stream.encode(None)]:
                file.mux(packet)
    with pytest.raises(voice.Unreadable):
        parts.decode(out.getvalue())
