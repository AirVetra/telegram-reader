"""Spec 051: zeros in front of an MP3, and when the line about missing sound is added.
Skipped as a whole without the speech packages. All files are made here."""

import importlib.util
import io
import struct
from collections.abc import Callable, Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from tg_reader import voice, voice_child

if any(importlib.util.find_spec(name) is None for name in ("av", "numpy", "sherpa_onnx")):
    pytest.skip("the speech packages are not installed", allow_module_level=True)

av: Any = importlib.import_module("av")
np: Any = importlib.import_module("numpy")

RATE = 48_000
FRAGMENTS = {"movflags": "frag_keyframe+empty_moov+default_base_moof", "frag_duration": "1000000"}
STRICT = {"strict": "experimental"}


def recording(
    container: str,
    codec: str,
    seconds: float = 6.0,
    pause_at: float | None = None,
    pause: float = 4.0,
    options: dict[str, str] | None = None,
) -> bytes:
    """A tone. With `pause_at` the recorder writes nothing for `pause` seconds from there on:
    no sound is left out of the file, only the times of the frames after it are later."""
    out = io.BytesIO()
    with av.open(out, mode="w", format=container, options=options or {}) as file:
        stream = file.add_stream(codec, rate=RATE)
        stream.layout = "mono"
        wanted = stream.codec_context.codec.audio_formats[0].name
        size = stream.codec_context.frame_size or 960
        resampler = av.AudioResampler(format=wanted, layout="mono", rate=RATE)
        tone = 0.3 * np.sin(2 * np.pi * 440 * np.arange(int(seconds * RATE)) / RATE)
        for at in range(0, len(tone) - size + 1, size):
            chunk = (tone[at : at + size] * 32767).astype(np.int16).reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(chunk, format="s16", layout="mono")
            frame.sample_rate = RATE
            frame = resampler.resample(frame)[0]
            late = pause_at is not None and at >= pause_at * RATE
            frame.pts = at + (int(pause * RATE) if late else 0)
            frame.time_base = Fraction(1, RATE)
            for packet in stream.encode(frame):
                file.mux(packet)
        for packet in stream.encode(None):
            file.mux(packet)
    return out.getvalue()


def read(data: bytes) -> tuple[float, bool]:
    reader = voice_child.SherpaParts(Path("."))
    samples = reader.decode(data)
    return len(samples) / voice.RATE, reader.gaps


def test_zeros_before_the_first_frame_do_not_refuse_an_mp3() -> None:
    frames = recording("mp3", "libmp3lame", options={"id3v2_version": "0"})
    assert frames[:1] == b"\xff"  # no tag in front
    data = bytes(3000) + frames
    seconds, gaps = read(data)
    assert abs(seconds - 6.0) < 0.3 and not gaps
    assert len(voice_child.SherpaParts(Path(".")).tracks(data)) == 1


@pytest.mark.parametrize(
    ("container", "codec"),
    [("ipod", "aac"), ("mp4", "aac"), ("ipod", "alac"), ("mp4", "libopus"), ("mp4", "flac")],
)
@pytest.mark.parametrize("pause_at", [0.02, 3.0], ids=["at-the-start", "in-the-middle"])
def test_a_pause_the_mp4_table_states_is_not_called_missing(
    container: str, codec: str, pause_at: float
) -> None:
    data = recording(container, codec, pause_at=pause_at, options={"strict": "experimental"})
    seconds, gaps = read(data)
    assert abs(seconds - 6.0) < 0.3 and not gaps


def test_a_pause_in_a_fragmented_mp4_is_still_called_missing() -> None:
    """FFmpeg fills in packet lengths of fragments from what follows, so they prove nothing."""
    assert read(recording("mp4", "aac", pause_at=3.0, options=FRAGMENTS))[1]


def boxes(data: bytes) -> Iterator[tuple[bytes, int]]:
    at = 0
    while at + 8 <= len(data):
        yield data[at + 4 : at + 8], at
        at += struct.unpack(">I", data[at : at + 4])[0]


def cut(data: bytes, first: int, count: int) -> bytes:
    """Fragments taken out of the file."""
    starts = [at for kind, at in boxes(data) if kind == b"moof"]
    return data[: starts[first]] + data[starts[first + count] :]


def hide(data: bytes, first: int) -> bytes:
    """The head of one fragment made unreadable; its sound stays in the file."""
    at = [at for kind, at in boxes(data) if kind == b"moof"][first]
    return data[: at + 4] + b"free" + data[at + 8 :]


LOSSES: dict[str, Callable[[bytes], bytes]] = {
    "one-fragment": lambda data: cut(data, 3, 1),
    "three-fragments": lambda data: cut(data, 3, 3),
    "a-damaged-head": lambda data: hide(data, 3),
}


@pytest.mark.parametrize("codec", ["aac", "alac"])
@pytest.mark.parametrize("lose", list(LOSSES.values()), ids=list(LOSSES))
def test_lost_fragments_of_an_mp4_are_still_called_missing(
    codec: str, lose: Callable[[bytes], bytes]
) -> None:
    data = recording("mp4", codec, seconds=10.0, options=FRAGMENTS)
    seconds, gaps = read(lose(data))
    assert seconds < 9.5 and gaps


def last_duration(data: bytes, fragment: int, value: int) -> bytes:
    """The fragment states a length for each of its samples, and `value` for the last one."""
    moof = [at for kind, at in boxes(data) if kind == b"moof"][fragment]
    traf, trun = (data.index(name, moof) - 4 for name in (b"traf", b"trun"))
    size, flags, count = (
        int.from_bytes(data[trun + at : trun + at + 4], "big") for at in (0, 8, 12)
    )
    assert not flags & 0x100 and flags & 0x1
    at = trun + 16
    offset = int.from_bytes(data[at : at + 4], "big", signed=True) + 4 * count
    head = offset.to_bytes(4, "big", signed=True)
    at += 4
    if flags & 0x4:
        head += data[at : at + 4]
        at += 4
    each = 4 * (flags & 0xF00).bit_count()
    body = b""
    for number in range(count):
        length = value if number == count - 1 else 1024
        body += length.to_bytes(4, "big") + data[at : at + each]
        at += each
    new = struct.pack(">I4sII", size + 4 * count, b"trun", flags | 0x100, count) + head + body
    out = bytearray(data[:trun] + new + data[at:])
    for start in (moof, traf):
        grown = int.from_bytes(out[start : start + 4], "big") + 4 * count
        out[start : start + 4] = grown.to_bytes(4, "big")
    return bytes(out)


@pytest.mark.parametrize("value", [0, 48_000 * 4, 48_000 * 1000, 2**31 - 1])
def test_a_stated_length_over_lost_fragments_hides_nothing(value: int) -> None:
    """With a length of 0, FFmpeg states the distance to the next fragment in its place."""
    data = last_duration(recording("mp4", "aac", seconds=10.0, options=FRAGMENTS), 2, value)
    assert read(cut(data, 3, 3))[1]


def box_at(data: bytes, name: bytes) -> int:
    """Where a box of a plain MP4 starts, looked for in its movie header."""
    return data.index(name, data.rindex(b"moov")) - 4


def test_an_edit_list_that_cuts_the_end_is_called_missing() -> None:
    data = bytearray(recording("ipod", "aac", pause_at=2.0, pause=2.0))
    at = box_at(bytes(data), b"elst") + 16
    data[at : at + 4] = (6 * RATE).to_bytes(4, "big")  # the sound without the pause
    seconds, gaps = read(bytes(data))
    assert seconds < 4.5 and gaps


def test_one_wrong_byte_in_the_time_table_is_called_missing() -> None:
    data = bytearray(recording("ipod", "aac"))
    data[box_at(bytes(data), b"stts") + 21] = 1
    seconds, gaps = read(bytes(data))
    assert seconds < 1.0 and gaps


def test_an_edit_list_that_leaves_packets_unheard_is_called_missing() -> None:
    """Every packet arrives, but the decoder gives no sound for the ones the list skips."""
    data = bytearray(recording("ipod", "aac", pause_at=3.0))
    at = box_at(bytes(data), b"elst") + 8
    entries = int.from_bytes(data[at + 4 : at + 8], "big")
    start = at + 8 + 12 * (entries - 1) + 4  # where the sound of the last entry begins
    data[start : start + 4] = RATE.to_bytes(4, "big")
    seconds, gaps = read(bytes(data))
    assert seconds < 5.5 and gaps


def primed(samples: int, pause_at: float) -> bytes:
    """A paused M4A whose edit list leaves out `samples` at the start, as the priming of an
    encoder: the first packets give less sound than the table states."""
    data = bytearray(recording("ipod", "aac", pause_at=pause_at))
    at = box_at(bytes(data), b"elst") + 8
    entries = int.from_bytes(data[at + 4 : at + 8], "big")
    start = at + 8 + 12 * (entries - 1) + 4
    data[start : start + 4] = samples.to_bytes(4, "big")
    return bytes(data)


@pytest.mark.parametrize("pause_at", [0.02, 3.0], ids=["at-the-start", "in-the-middle"])
def test_the_long_priming_of_apple_is_not_called_missing(pause_at: float) -> None:
    """2,112 samples, as Apple's encoder states: two packets give nothing and one gives less."""
    seconds, gaps = read(primed(2112, pause_at))
    assert seconds > 5.8 and not gaps


def test_more_than_a_tenth_of_a_second_missing_at_the_start_is_called_missing() -> None:
    assert read(primed(6144, 3.0))[1]


def test_packets_that_give_more_sound_than_stated_are_called_missing() -> None:
    """A table that states 256 samples for packets of 1,024: the priming then swallows eight
    packets, and each counts as little."""
    data = bytearray(primed(2112, 3.0))
    data[box_at(bytes(data), b"stts") + 22] = 1
    seconds, gaps = read(bytes(data))
    assert seconds < 5.9 and gaps


def test_packets_that_give_less_sound_than_stated_are_called_missing() -> None:
    data = bytearray(recording("mp4", "libopus", pause_at=3.0, options={"strict": "experimental"}))
    with av.open(io.BytesIO(bytes(data)), format="mp4") as file:
        places = [p.pos for p in file.demux(file.streams.audio[0]) if p.size]
    for place in places[20:40]:
        data[place] = 0x80  # an Opus packet that says it holds 2.5 ms, not 20
    seconds, gaps = read(bytes(data))
    assert seconds < 5.8 and gaps


def test_zeroed_packets_at_the_end_are_called_missing_in_a_paused_file() -> None:
    data = bytearray(recording("ipod", "aac", pause_at=3.0))
    with av.open(io.BytesIO(bytes(data)), format="mp4") as file:
        places = [(p.pos, p.size) for p in file.demux(file.streams.audio[0]) if p.size]
    for place, size in places[-20:]:
        data[place : place + size] = bytes(size)
    seconds, gaps = read(bytes(data))
    assert seconds < 5.8 and gaps


def test_a_file_marked_as_fragmented_gets_no_pause_rule() -> None:
    data = recording("ipod", "aac", pause_at=3.0)
    moov = data.rindex(b"moov") - 4
    size = int.from_bytes(data[moov : moov + 4], "big")
    assert moov + size == len(data) and not read(data)[1]
    marked = data[:moov] + struct.pack(">I", size + 8) + data[moov + 4 :]
    assert read(marked + struct.pack(">I4s", 8, b"mvex"))[1]


def test_a_pause_is_still_said_when_the_reading_stops_at_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not every packet was looked at, so the pause rule cannot hold."""
    data = recording("ipod", "aac", pause_at=1.0)
    monkeypatch.setattr(voice, "PART_SECONDS", 3)
    monkeypatch.setattr(voice, "PART_SLACK", 0)
    assert read(data)[1]


@pytest.mark.parametrize(
    ("demuxer", "data", "expected"),
    [
        ("mp4", b"....ftyp....mdat....moov", True),
        ("mp4", b"....ftyp....moov....mvex....", False),
        ("mp4", b"....ftyp....moov....moof....", False),
        ("ogg", b"OggS", False),
        ("flac", b"fLaC", False),
    ],
)
def test_only_a_plain_mp4_has_a_table_to_trust(demuxer: str, data: bytes, expected: bool) -> None:
    assert voice_child._plain_mp4(data, demuxer) is expected


@pytest.mark.parametrize(
    ("start", "stated", "expected"),
    [
        (7.0, 7.0, True),
        (7.0, 7.05, True),
        (7.0, 6.95, True),
        (7.0, 3.0, False),
        (7.0, 11.0, False),
        (7.0, 44_000.0, False),
        (7.0, None, False),
    ],
)
def test_the_stated_end_meets_the_next_sound_from_both_sides(
    start: float, stated: float | None, expected: bool
) -> None:
    assert voice_child._meets(start, stated) is expected


def test_damaged_sound_of_an_mp4_is_still_called_missing() -> None:
    data = recording("ipod", "aac", seconds=10.0)
    at, size = len(data) * 4 // 10, len(data) // 5
    assert read(data[:at] + bytes(size) + data[at + size :])[1]


@pytest.mark.parametrize(("container", "codec"), [("ogg", "libopus"), ("ogg", "flac")])
def test_a_jump_of_the_clock_outside_mp4_is_still_called_missing(
    container: str, codec: str
) -> None:
    """A lost page of Ogg looks the same as a pause the recorder left out."""
    assert read(recording(container, codec, pause_at=3.0))[1]


def damaged_opus(pause_at: float, packets: list[int]) -> bytes:
    """A paused Opus MP4. Each packet of `packets` then says that it holds 2.5 ms, not 20;
    `-1` stands for the packet whose stated length holds the pause."""
    data = bytearray(recording("mp4", "libopus", pause_at=pause_at, options=STRICT))
    with av.open(io.BytesIO(bytes(data)), format="mp4") as file:
        stated = [(p.pos, p.duration) for p in file.demux(file.streams.audio[0]) if p.size]
    holder = max(range(len(stated)), key=lambda at: stated[at][1])
    for number in packets:
        data[stated[holder if number < 0 else number][0]] = 0x80
    return bytes(data)


@pytest.mark.parametrize(
    ("pause_at", "packets"),
    [(3.0, [0]), (3.0, [0, 1, 2, 3, 4]), (3.0, [-1]), (0.02, [-1])],
    ids=["the-first", "the-first-five", "the-one-with-the-pause", "with-the-pause-at-the-start"],
)
def test_short_opus_packets_next_to_a_pause_are_called_missing(
    pause_at: float, packets: list[int]
) -> None:
    seconds, gaps = read(damaged_opus(pause_at, packets))
    assert seconds < 5.99 and gaps


def test_a_short_packet_with_a_pause_in_the_middle_gets_no_allowance_of_the_start() -> None:
    """A file that states 80 ms of priming and leaves out 6.5 ms. What is left of the 80 ms
    belongs to the start, so a later packet with a pause may not give less because of it."""

    def stating_80_ms(data: bytes) -> bytes:
        place = data.index(b"dOps") + 6  # the priming, in samples at 48 kHz
        return data[:place] + (3840).to_bytes(2, "big") + data[place + 2 :]

    whole = read(stating_80_ms(damaged_opus(1.5, [])))
    seconds, gaps = read(stating_80_ms(damaged_opus(1.5, [-1])))
    assert not whole[1]
    assert whole[0] - seconds > 0.01 and gaps


def trimmed_opus(roll: int, damaged: int | None = None) -> bytes:
    """A paused Opus MP4 cut at the start, with `roll` packets of pre-roll that its edit list
    leaves out. `damaged`: that packet then says that it holds 2.5 ms, not 20."""
    source = recording("mp4", "libopus", pause_at=1.5, options=STRICT)
    out = io.BytesIO()
    with (
        av.open(io.BytesIO(source)) as old,
        av.open(out, "w", format="mp4", options=STRICT) as new,
    ):
        sound = old.streams.audio[0]
        stream = new.add_stream_from_template(sound)
        packets = [p for p in old.demux(sound) if p.size][25 - roll :]
        zero = packets[roll].pts
        for packet in packets:
            packet.pts -= zero
            packet.dts = packet.pts
            packet.stream = stream
            new.mux(packet)
    data = bytearray(out.getvalue())
    if damaged is not None:
        with av.open(io.BytesIO(bytes(data)), format="mp4") as file:
            places = [p.pos for p in file.demux(file.streams.audio[0]) if p.size]
        data[places[damaged]] = 0x80
    return bytes(data)


@pytest.mark.parametrize("roll", [1, 2, 3, 4])
def test_a_pre_roll_that_the_edit_list_leaves_out_is_not_called_missing(roll: int) -> None:
    seconds, gaps = read(trimmed_opus(roll))
    assert seconds > 5.4 and not gaps


@pytest.mark.parametrize("damaged", [0, 1, 3, 4, 5, 10])
def test_a_short_packet_in_or_after_the_pre_roll_is_called_missing(damaged: int) -> None:
    whole = read(trimmed_opus(4))[0]
    seconds, gaps = read(trimmed_opus(4, damaged))
    assert whole - seconds > 0.01 and gaps
