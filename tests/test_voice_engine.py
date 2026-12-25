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
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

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
