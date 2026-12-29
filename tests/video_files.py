"""Small made-up videos for spec 078, built with `av`. No fonts, no system voices, no network.

The picture of second `s` is one flat grey (`grey_of(s)`), so a still tells which second it is.
"""

import io
import struct
from fractions import Fraction
from typing import Any

import av
import numpy as np
from PIL import Image

RATE = 16_000


def grey_of(second: int) -> int:
    return 20 + 25 * second


def second_of(jpeg: bytes) -> int:
    """The second a still of `video()` comes from, by its grey."""
    image = Image.open(io.BytesIO(jpeg)).convert("L")
    level = image.getpixel((image.width // 2, image.height // 2))
    assert isinstance(level, int)
    return round((level - 20) / 25)


def video(
    seconds: float = 8,
    *,
    fps: int = 10,
    width: int = 64,
    height: int = 48,
    codec: str = "libx264",
    sound: str | tuple[str, ...] | None = None,
    aspect: Fraction | None = None,  # of one pixel
    picture: str = "grey",  # "grey", "noise", "left" or "corner" (the top left quarter white)
    streams: int = 1,
    faststart: bool = False,
    frames: int | None = None,
    container: str = "mp4",
) -> bytes:
    out = io.BytesIO()
    options = {"movflags": "+faststart"} if faststart else {}
    random = np.random.default_rng(1)
    with av.open(out, "w", format=container, options=options) as made:
        tracks = []
        for _ in range(streams):
            stream: Any = made.add_stream(codec, rate=fps)
            stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
            if aspect is not None:
                stream.codec_context.sample_aspect_ratio = aspect
            tracks.append(stream)
        sounds = (sound,) if isinstance(sound, str) else sound or ()
        audios: list[Any] = [
            made.add_stream(one, rate=48_000 if one == "libopus" else RATE, layout="mono")
            for one in sounds
        ]
        total = frames if frames is not None else int(seconds * fps)
        for number in range(total):
            if picture == "noise":
                pixels = random.integers(0, 255, (height, width, 3), np.uint8)
            elif picture == "left":
                pixels = np.zeros((height, width, 3), np.uint8)
                pixels[:, : width // 2] = 255
            elif picture == "corner":
                pixels = np.zeros((height, width, 3), np.uint8)
                pixels[: height // 2, : width // 2] = 255
            else:
                pixels = np.full((height, width, 3), grey_of(number // fps), np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            for stream in tracks:
                made.mux(stream.encode(frame))
        for stream in tracks:
            made.mux(stream.encode())
        for audio in audios:
            piece = av.AudioFrame.from_ndarray(
                np.zeros((1, 4_800), np.int16), format="s16", layout="mono"
            )
            piece.sample_rate = audio.rate
            made.mux(audio.encode(piece))
            made.mux(audio.encode())
    return out.getvalue()


def uneven(at: tuple[float, ...]) -> bytes:
    """A video with a variable frame rate, as a screen recorder writes it: a frame at each
    second of `at`; frame `n` has the grey `grey_of(n)`."""
    out = io.BytesIO()
    tick = Fraction(1, 10)
    with av.open(out, "w", format="mp4") as made:
        stream: Any = made.add_stream("libx264", rate=10)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        stream.codec_context.time_base = tick
        for number, second in enumerate(at):
            pixels = np.full((48, 64, 3), grey_of(number), np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = round(second * 10), tick
            made.mux(stream.encode(frame))
        made.mux(stream.encode())
    return out.getvalue()


def timed(
    ticks: list[int],
    rate: Fraction = Fraction(30),
    *,
    codec: str = "libx264",
    params: str = "",
) -> bytes:
    """A video with a frame at each of `ticks` (of `1 / rate` seconds), B-frames as the codec
    makes them by default; each frame has its own grey, so a wrong one is seen."""
    out = io.BytesIO()
    tick = 1 / rate
    name = {"libx264": "x264-params", "libx265": "x265-params"}[codec]
    if codec == "libx265":
        params = f"log-level=none:{params}"
    with av.open(out, "w", format="mp4") as made:
        stream: Any = made.add_stream(codec, rate=rate, options={name: params} if params else {})
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        stream.codec_context.time_base = tick
        for number, at in enumerate(ticks):
            pixels = np.full((48, 64, 3), 20 + number * 37 % 210, np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = at, tick
            made.mux(stream.encode(frame))
        made.mux(stream.encode())
    return out.getvalue()


def stating_pixel_shape(data: bytes, wide: int, high: int) -> bytes:
    """`data` whose container states another shape of a pixel than the picture data does."""
    at = data.index(b"pasp") + 4
    return data[:at] + struct.pack(">II", wide, high) + data[at + 8 :]


def sound_only() -> bytes:
    out = io.BytesIO()
    with av.open(out, "w", format="mp4") as made:
        audio: Any = made.add_stream("aac", rate=RATE, layout="mono")
        piece = av.AudioFrame.from_ndarray(
            np.zeros((1, 4_800), np.int16), format="s16", layout="mono"
        )
        piece.sample_rate = RATE
        made.mux(audio.encode(piece))
        made.mux(audio.encode())
    return out.getvalue()


def with_matrix(data: bytes, a: int, b: int, c: int, d: int) -> bytes:
    """`data` with another track matrix: a point (p, q) is shown at (a*p + c*q, b*p + d*q)."""
    at = data.index(b"tkhd") + 4
    matrix = at + 4 + (32 if data[at] else 20) + 16
    one = 1 << 16
    values = (a * one, b * one, 0, c * one, d * one, 0, 0, 0, 1 << 30)
    return data[:matrix] + struct.pack(">9i", *values) + data[matrix + 36 :]


def turned(data: bytes) -> bytes:
    """The matrix of a phone held upright: shown turned 90° clockwise."""
    return with_matrix(data, 0, 1, -1, 0)


def stating_length(data: bytes, seconds: int) -> bytes:
    """`data` whose headers state another length (0: no length)."""
    out = bytearray(data)
    for name in (b"mvhd", b"mdhd", b"tkhd"):
        at = data.find(name)
        while at >= 0:
            body = at + 4
            assert data[body] == 0  # version 0: 32-bit fields
            if name == b"tkhd":
                scale_at, length_at = None, body + 20
                scale = 1000
            else:
                scale_at, length_at = body + 12, body + 16
                scale = struct.unpack(">I", data[scale_at : scale_at + 4])[0]
            out[length_at : length_at + 4] = struct.pack(">I", seconds * scale)
            at = data.find(name, at + 4)
    return bytes(out)


def stating_size(data: bytes, width: int, height: int) -> bytes:
    """`data` whose sample description states another picture size."""
    at = data.index(b"avc1", data.index(b"stsd")) + 4
    size_at = at + 24
    return data[:size_at] + struct.pack(">HH", width, height) + data[size_at + 4 :]
