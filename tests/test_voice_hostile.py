"""Spec 047, AC-8: each small hostile file in a process of its own, with a bound on the peak
memory; and damaged packets. Needs the speech packages (no model). Synthetic only.
"""

import importlib.util
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hostile_files import (
    box,
    cmov_movie,
    id3,
    movie,
    movie_with_a_handler_in_minf,
    movie_with_many_runs,
    movie_with_many_tag_values,
    movie_with_overlapped_tables,
    movie_with_tables_in_a_tag,
    packed_frame,
    tables,
    title_frame,
    video_movie,
    wav_with_a_hidden_tag_chunk,
)

if any(importlib.util.find_spec(name) is None for name in ("av", "numpy")):
    pytest.skip("the speech packages are not installed", allow_module_level=True)

from test_voice_engine import audio_file, av, flac_with_covers, np, tone, video_and_sound

from tg_reader import voice, voice_child

PEAK_BOUND = 200  # MB; before the checks these files took 400 MB to several GB

PEAK = r"""
import sys
from pathlib import Path
from tg_reader import voice, voice_child


def peak_mb():
    if sys.platform == "linux":  # ru_maxrss there starts with the memory of the parent
        with open("/proc/self/status") as status:
            return next(int(x.split()[1]) for x in status if x.startswith("VmHWM")) >> 10
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t)
                for name in ("peak", "now", "qpp", "qp", "qpnp", "qnp", "page", "peak_page")
            ]

        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        get = kernel.K32GetProcessMemoryInfo
        get.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        counters = Counters(cb=ctypes.sizeof(Counters))
        assert get(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        return counters.peak >> 20
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss >> 20


try:
    voice_child.SherpaParts(Path(".")).decode(Path(sys.argv[1]).read_bytes())
    print("read", peak_mb())
except voice.Unreadable:
    print("refused", peak_mb())
"""


def mp3() -> bytes:
    return audio_file(tone(2.0, 44_100), 44_100, "mp3", "libmp3lame")


def aac() -> bytes:
    return audio_file(tone(2.0, 44_100), 44_100, "adts", "aac")


def ogg() -> bytes:
    return audio_file(tone(2.0, 48_000), 48_000, "ogg", "libopus")


def flac() -> bytes:
    return audio_file(tone(2.0, 48_000), 48_000, "flac", "flac")


def tagged(version: int, kind: bytes, mib: int, frames: int) -> bytes:
    start = b"\0image/png\0\x03\0" if kind == b"APIC" else b"a\0"
    return id3(*[packed_frame(kind, start, mib, version)] * frames, version=version)


HOSTILE: dict[str, Callable[[], bytes]] = {
    "id3v2.3-apic": lambda: tagged(3, b"APIC", 100, 8) + mp3(),
    "id3v2.4-apic": lambda: tagged(4, b"APIC", 100, 8) + mp3(),
    "id3v2.4-priv": lambda: tagged(4, b"PRIV", 100, 4) + mp3(),
    "id3v2.3-text": lambda: tagged(3, b"TIT2", 50, 8) + mp3(),
    "id3-in-the-middle-of-aac": lambda: aac() + tagged(4, b"PRIV", 100, 4) + aac(),
    "id3-before-aac": lambda: tagged(4, b"APIC", 100, 4) + aac(),
    "mp4-packed-header": lambda: cmov_movie(600 << 20),
    "mp4-stsz-25M": lambda: movie(*tables(25_000_000)),
    "mp4-stsz-in-20-tracks": lambda: movie(*tables(1_000_000), tracks=20),
    "mp4-stsz-that-fits": lambda: movie(*tables(15_000_000), tracks=4, pad=19_000_000),
    "mp4-video-inside": lambda: video_and_sound(8192),
    "flac-cover-pictures": lambda: flac_with_covers(3, 12_000),
    "flac-one-pixel-cover": lambda: flac_with_covers(6, 1),
    "mp4-overlapped-names": lambda: movie_with_overlapped_tables(10_000_000),
    "mp4-video-by-chunks": lambda: video_movie(19_000_000),
    "mp4-tables-in-a-tag": lambda: movie_with_tables_in_a_tag(10_000_000),
    "mp4-20-mb-of-runs": lambda: movie_with_many_runs(1_600_000),
    "mp4-20-mb-of-tag-values": lambda: movie_with_many_tag_values(2_400_000),
    # Not wiped: these readers must not read the tag.
    "id3-after-mp4": lambda: movie(*tables(10)) + tagged(4, b"PRIV", 100, 4),
    "id3-inside-ogg": lambda: ogg() + tagged(4, b"PRIV", 100, 4) + ogg(),
    "id3-inside-flac": lambda: flac() + tagged(4, b"PRIV", 100, 4),
    "mp4-20-mb-of-tracks": lambda: (
        movie(*tables(10), extra=b"") + box(b"moov", box(b"trak") * 2_400_000)
    ),
    "wav-hidden-tag-chunk": lambda: wav_with_a_hidden_tag_chunk(
        tagged(4, b"PRIV", 100, 3), bytes(1000)
    ),
    "mp4-video-handler-in-minf": lambda: movie_with_a_handler_in_minf(
        movie(*tables(19_000_000, delta=1), pad=19_000_100), b"vide"
    ),
    "mp3-20-mb-of-chance-tags": lambda: mp3() + b"ID3\x91\0\0\0\0\0\0" * 2_000_000,
}


@pytest.mark.parametrize("name", list(HOSTILE))
def test_a_hostile_file_takes_little_memory(tmp_path: Path, name: str) -> None:
    file = tmp_path / "file.bin"
    file.write_bytes(HOSTILE[name]())
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", PEAK, str(file)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-500:]
    _, peak = done.stdout.split()
    assert int(peak) < PEAK_BOUND


def parts() -> voice_child.SherpaParts:
    return voice_child.SherpaParts(Path("."))


def seconds(samples: Any) -> float:
    return len(samples) / voice.RATE


@pytest.mark.parametrize(
    ("container", "codec"),
    [("mp3", "libmp3lame"), ("adts", "aac")],
    ids=["mp3", "aac"],
)
def test_a_tag_in_front_does_not_hide_the_format(container: str, codec: str) -> None:
    data = id3(packed_frame(b"PRIV", b"a\0", 0, 4)) + audio_file(
        tone(2.0, 44_100), 44_100, container, codec
    )
    reader = parts()
    assert abs(seconds(reader.decode(data)) - 2.0) < 0.3 and not reader.gaps


def test_flac_with_a_tag_in_front_is_read() -> None:
    flac = audio_file(tone(2.0, 48_000), 48_000, "flac", "flac")
    assert abs(seconds(parts().decode(id3() + flac)) - 2.0) < 0.3


def test_a_damaged_packet_does_not_lose_the_recording() -> None:
    data = audio_file(tone(6.0, 44_100), 44_100, "adts", "aac")
    half = len(data) // 2
    reader = parts()
    samples = reader.decode(data[:half] + b"\x55" * 50 + data[half + 50 :])
    assert seconds(samples) > 4.0 and reader.gaps


def test_a_healthy_recording_has_no_gaps() -> None:
    reader = parts()
    reader.decode(mp3())
    assert not reader.gaps


@pytest.mark.parametrize(("rate", "second"), [(44_100, 44_100), (44_100, 16_000)])
def test_joined_mp3_files_are_read_to_the_end(rate: int, second: int) -> None:
    first = audio_file(tone(2.0, rate), rate, "mp3", "libmp3lame")
    other = audio_file(tone(2.0, second), second, "mp3", "libmp3lame")
    middle = id3(packed_frame(b"PRIV", b"a\0", 0, 4))
    reader = parts()
    assert seconds(reader.decode(first + middle + other)) > 3.5
    assert not reader.gaps


def test_after_too_many_damaged_packets_it_stops_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice_child, "MAX_BAD_PACKETS", 2)
    data = bytearray(audio_file(tone(6.0, 44_100), 44_100, "adts", "aac"))
    for at in range(len(data) // 3, len(data), 97):
        data[at : at + 8] = b"\x55" * 8
    reader = parts()
    samples = reader.decode(bytes(data))
    assert 1.0 < seconds(samples) < 4.5 and reader.gaps


def test_the_usual_mp4_kinds_are_still_read() -> None:
    """A movie in fragments, uncompressed sound and a long recording."""
    fragmented = _movie_file("mp4", "aac", 2.0, {"movflags": "frag_keyframe+empty_moov"})
    plain = _movie_file("mov", "pcm_s16le", 90.0, {})
    long = _movie_file("ipod", "aac", 300.0, {})
    for data, length in ((fragmented, 2.0), (plain, 90.0), (long, 300.0)):
        assert abs(seconds(parts().decode(data)) - length) < 0.5


def _movie_file(
    container: str, codec: str, length: float, options: dict[str, str], start: float = 0.0
) -> bytes:
    import io

    out = io.BytesIO()
    with av.open(out, mode="w", format=container, options=options) as file:
        stream = file.add_stream(codec, rate=48_000)
        stream.layout = "mono"
        size = stream.codec_context.frame_size or 1024
        wanted = stream.codec_context.codec.audio_formats[0].name
        resampler = av.AudioResampler(format=wanted, layout="mono", rate=48_000, frame_size=size)
        frame = av.AudioFrame.from_ndarray(
            (tone(length) * 32767).astype(np.int16).reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = 48_000
        frame.pts = int(start * 48_000)
        for piece in [*resampler.resample(frame), *resampler.resample(None)]:
            for packet in stream.encode(piece):
                file.mux(packet)
        for packet in stream.encode(None):
            file.mux(packet)
    return out.getvalue()


@pytest.mark.parametrize(("container", "codec"), [("mp3", "libmp3lame"), ("adts", "aac")])
def test_joined_files_with_their_tags_and_ends_miss_nothing(container: str, codec: str) -> None:
    """Each file brings its own tag in front, and an old MP3 its tag of 128 bytes at the end."""
    part = id3(title_frame()) + audio_file(tone(2.0, 44_100), 44_100, container, codec)
    old_tag = b"TAG" + bytes(125) if container == "mp3" else b""
    reader = parts()
    assert seconds(reader.decode(part + old_tag + part + old_tag)) > 3.8
    assert not reader.gaps


CHANCE = b"ID3\x91\x20\x55\x35\x12\x44\x08"
# The same with a version, revision and length that a true header can have.
LIKELY = b"ID3\x04\x00\x00\x00\x10\x00\x00"


@pytest.mark.parametrize("header", [CHANCE, LIKELY], ids=["any", "plausible"])
@pytest.mark.parametrize(
    ("container", "codec", "rate"),
    [
        ("mp3", "libmp3lame", 44_100),
        ("adts", "aac", 44_100),
        ("flac", "flac", 48_000),
    ],
    ids=["mp3", "aac", "flac"],
)
def test_a_chance_tag_loses_no_sound_in_silence(
    container: str, codec: str, rate: int, header: bytes
) -> None:
    data = audio_file(tone(60.0, rate), rate, container, codec)
    at = len(data) // 10
    reader = parts()
    length = seconds(reader.decode(data[:at] + header + data[at + len(header) :]))
    assert length > 59.5 or reader.gaps


def ape_tag(header: bool) -> bytes:
    item = (3).to_bytes(4, "little") + bytes(4) + b"Title\x00abc"
    size = (32 + len(item)).to_bytes(4, "little") + (1).to_bytes(4, "little")

    def end(flags: int) -> bytes:
        version = (2000).to_bytes(4, "little")
        return b"APETAGEX" + version + size + flags.to_bytes(4, "little") + bytes(8)

    return (end(0xA000_0000) if header else b"") + item + end(0x8000_0000 if header else 0)


@pytest.mark.parametrize(
    "tail",
    [bytes(4000), ape_tag(False), ape_tag(True), ape_tag(False) + b"TAG" + bytes(125)],
    ids=["zeros", "ape-footer", "ape", "ape-and-old-tag"],
)
def test_an_end_that_is_no_sound_is_not_called_missing(tail: bytes) -> None:
    reader = parts()
    assert seconds(reader.decode(mp3() + tail)) > 1.9
    assert not reader.gaps


def test_a_skipped_end_is_called_missing_when_sound_follows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice_child, "_is_no_sound", lambda packet: True)
    data = audio_file(tone(6.0, 44_100), 44_100, "adts", "aac")
    half = len(data) // 2
    reader = parts()
    reader.decode(data[:half] + b"\x55" * 50 + data[half + 50 :])
    assert reader.gaps


def test_a_frame_of_a_refused_rate_keeps_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def allowed(rate: int, samples: int) -> bool:
        nonlocal calls
        calls += 1
        return calls != 20

    monkeypatch.setattr(voice, "frame_allowed", allowed)
    reader = parts()
    assert seconds(reader.decode(mp3())) > 1.5 and reader.gaps


@pytest.mark.parametrize(("container", "codec"), [("mp3", "libmp3lame"), ("adts", "aac")])
@pytest.mark.parametrize(
    "end",
    [b"", b"TAG" + bytes(125), ape_tag(False)],
    ids=["zeros", "zeros-old-tag", "zeros-ape"],
)
def test_a_long_end_of_zeros_is_called_missing(container: str, codec: str, end: bytes) -> None:
    data = audio_file(tone(60.0, 44_100), 44_100, container, codec)
    half = len(data) // 2
    reader = parts()
    assert seconds(reader.decode(data[:half] + bytes(half) + end)) < 40.0
    assert reader.gaps


def test_a_short_end_of_zeros_is_not() -> None:
    reader = parts()
    reader.decode(mp3() + bytes(voice_child.MAX_ZERO_TAIL))
    assert not reader.gaps


# --- sound that FFmpeg drops before a packet reaches the reader: the clock jumps ---------------


@pytest.mark.parametrize(
    ("container", "codec"), [("ogg", "libopus"), ("flac", "flac")], ids=["ogg", "flac"]
)
def test_sound_dropped_inside_ffmpeg_is_called_missing(container: str, codec: str) -> None:
    data = audio_file(tone(10.0, 48_000), 48_000, container, codec)
    at = len(data) * 4 // 10
    size = len(data) // 5
    reader = parts()
    assert seconds(reader.decode(data[:at] + bytes(size) + data[at + size :])) < 9.0
    assert reader.gaps


@pytest.mark.parametrize(
    "data",
    [
        lambda: ogg(),
        lambda: ogg() + audio_file(tone(3.0, 48_000), 48_000, "ogg", "libopus"),
        lambda: flac(),
        lambda: mp3() + mp3(),
        lambda: aac() + aac(),
        lambda: _movie_file("ipod", "aac", 5.0, {}),
        lambda: _movie_file("mp4", "aac", 5.0, {"movflags": "frag_keyframe+empty_moov"}),
        lambda: _movie_file("ipod", "aac", 5.0, {}, start=3.0),
    ],
    ids=["opus", "opus-chained", "flac", "mp3-twice", "aac-twice", "m4a", "fragments", "late"],
)
def test_the_clock_of_an_ordinary_file_has_no_holes(data: Callable[[], bytes]) -> None:
    reader = parts()
    assert seconds(reader.decode(data())) > 1.9
    assert not reader.gaps
