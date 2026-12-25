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
from hostile_files import cmov_movie, id3, movie, packed_frame, tables, title_frame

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

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak >> (20 if sys.platform == "darwin" else 10)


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
    assert seconds(parts().decode(first + middle + other)) > 3.5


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


def _movie_file(container: str, codec: str, length: float, options: dict[str, str]) -> bytes:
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
