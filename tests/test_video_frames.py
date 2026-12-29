"""Spec 078: which frame a still is. The oracle is a full decode of the same made-up file: the
last frame at or before the time, else the first one. No network, no account.

@spec: 078-video
"""

import io
import random
from fractions import Fraction
from typing import Any

import av
import numpy as np
import pytest
import video_files as files

from tg_reader import video, video_stills


def bursts(count: int, offset: int = 0) -> list[int]:
    """Frames of 1/30 s in bursts, with pauses of random length, as a screen recorder writes."""
    chance = random.Random(7)  # noqa: S311 - a fixed made-up file
    ticks: list[int] = []
    at = offset
    while len(ticks) < count:
        for _ in range(chance.randint(5, 60)):
            ticks.append(at)
            at += 1
        at += chance.randint(15, 240)
    return ticks[:count]


def opened(data: bytes) -> Any:
    return av.open(io.BytesIO(data), format="mp4", options=video_stills.OPEN_OPTIONS)


def decoded(data: bytes) -> list[tuple[float, Any]]:
    with opened(data) as container:
        stream = video_stills._video_stream(container)
        start = stream.start_time or 0
        return [
            (float((f.pts - start) * stream.time_base), f.to_ndarray(format="rgb24"))
            for f in container.decode(stream)
        ]


def wrong_stills(data: bytes) -> list[tuple[float, float, float]]:
    """(asked, right, got) of each time whose still is not the frame of a full decode."""
    frames = decoded(data)
    wrong = []
    with opened(data) as container:
        stream = video_stills._video_stream(container)
        for half in range(int(frames[-1][0] * 2) + 3):
            wanted = half / 2
            before = [one for one in frames if one[0] <= wanted + 0.001]
            right_at, right = before[-1] if before else frames[0]
            frame, at = video_stills._frame_at(container, stream, wanted)
            picture = frame.to_ndarray(format="rgb24")
            if abs(at - right_at) > 0.001 or not np.array_equal(picture, right):
                wrong.append((wanted, right_at, at))
    return wrong


X265 = pytest.mark.skipif("libx265" not in av.codecs_available, reason="no libx265 encoder")
STEADY = list(range(24 * 6))


@pytest.mark.parametrize(
    "ticks, rate, codec, params",
    [
        pytest.param(bursts(600), 30, "libx264", "", id="bursts"),
        pytest.param(bursts(600), 30, "libx264", "keyint=40:min-keyint=40", id="bursts-keys"),
        pytest.param(bursts(600, 1500), 30, "libx264", "keyint=40", id="first-time-not-zero"),
        pytest.param(STEADY, 24, "libx264", "keyint=17:min-keyint=17", id="x264-short-gop"),
        pytest.param(STEADY, 24, "libx264", "keyint=24:open-gop=1:bframes=3", id="x264-open"),
        pytest.param(
            STEADY, 24, "libx265", "keyint=17:min-keyint=17:open-gop=0", id="x265", marks=X265
        ),
        pytest.param(
            STEADY, 24, "libx265", "keyint=17:min-keyint=17:open-gop=1", id="x265-open", marks=X265
        ),
        pytest.param(
            list(range(24 * 12)),
            24,
            "libx265",
            "keyint=17:bframes=8:b-adapt=0",
            id="x265-many-b",
            marks=X265,
        ),
        pytest.param(bursts(300), 30, "libx265", "keyint=17", id="x265-bursts", marks=X265),
    ],
)
def test_a_still_is_the_frame_of_a_full_decode(
    ticks: list[int], rate: int, codec: str, params: str
) -> None:
    data = files.timed(ticks, Fraction(rate), codec=codec, params=params)
    assert wrong_stills(data) == []


class LateStream:
    """A file whose every seek lands on a later frame: the worst case of going back."""

    start_time = 0
    time_base = Fraction(1, 1000)

    def __init__(self) -> None:
        self.seeks: list[int] = []

    def seek(self, offset: int, **_: Any) -> None:
        self.seeks.append(offset)

    def decode(self, _: Any) -> Any:
        yield type("Frame", (), {"pts": (video.MAX_LENGTH + 100) * 1000})()


def test_going_back_takes_few_seeks_and_ends_at_the_start() -> None:
    late = LateStream()
    _, at = video_stills._frame_at(late, late, video.MAX_LENGTH)
    assert at == video.MAX_LENGTH + 100  # accepted only after the start was tried
    assert len(late.seeks) <= 13 and late.seeks[-1] < 0
