"""The stills of a video as JPEG (spec 078).

Imported only in the reader process of `attachment_child`: FFmpeg is native code that reads a
file from a stranger, and `av` and `pillow` are loaded only there. Every check (the tables of
the file, the container, the streams, the codec, the picture size) comes before the first frame
is decoded. Nothing but the picture is read: no sound, subtitle or attached file.
"""

import base64
import importlib
import io
import math
from collections.abc import Callable
from typing import Any

from PIL import ImageOps

from tg_reader import pictures, video, voice, voice_check

OPEN_OPTIONS = {"max_pixels": "1", "max_streams": str(video.MAX_STREAMS)}
ATTACHED_PICTURE = 0x400  # `AV_DISPOSITION_ATTACHED_PIC`: a cover picture, not the video
BEFORE_START = 60.0  # seconds; a seek that far back gives the first key frame

type Emit = Callable[[dict[str, object]], None]


def _length(stream: Any, container: Any) -> float:
    """Seconds as the file states them, or 0 when it states none that can be true."""
    for value in (
        None if stream.duration is None else float(stream.duration * stream.time_base),
        None if container.duration is None else container.duration / 1_000_000,
    ):
        if value is not None and math.isfinite(value) and 0 < value <= video.MAX_LENGTH:
            return value
    return 0.0


def _video_stream(container: Any) -> Any:
    """The first video stream with an allowed codec and size; nothing is decoded yet."""
    found = [s for s in container.streams.video if not int(s.disposition) & ATTACHED_PICTURE]
    if not found:
        raise video.NotRead("no_video")
    stream = found[0]
    context = stream.codec_context
    if context is None or context.name not in video.VIDEO_CODECS:
        raise video.NotRead("codec")
    if context.width * context.height > video.MAX_PIXELS:
        raise video.NotRead("huge")
    # The decoder also gets the limit: the file's own headers can state more than the container.
    context.options = {"max_pixels": str(video.MAX_PIXELS)}
    context.thread_count = 2
    context.thread_type = "SLICE"
    return stream


def _frames_from(container: Any, stream: Any, second: float) -> Any:
    """The frames with their seconds, from the key frame that a seek to `second` gives."""
    start = stream.start_time or 0
    container.seek(start + int(second / stream.time_base), stream=stream, backward=True)
    for frame in container.decode(stream):
        yield frame, 0.0 if frame.pts is None else float((frame.pts - start) * stream.time_base)


def _frame_at(container: Any, stream: Any, wanted: float) -> tuple[Any, float]:
    """The frame on the screen at `wanted` seconds, and its second: the last one at or before
    that time, or the first one when the video starts later. With a variable frame rate the
    next frame can be many seconds later.

    A seek goes by the decoding time, so with B-frames it can give a key frame that is shown
    after `wanted`. Then it is repeated further back (1, 4, 16 ... seconds), at last from
    before the start; only there is a later frame taken."""
    back = 0.0
    while True:
        from_start = back >= wanted
        frames = _frames_from(container, stream, -BEFORE_START if from_start else wanted - back)
        first = next(frames, None)
        if from_start or (first is not None and first[1] <= wanted + 0.001):
            break
        back = back * 4 or 1.0
    if first is None:
        raise ValueError("no frame")
    found: tuple[Any, float] = first
    if first[0].pts is not None and first[1] < wanted - 0.001:
        for frame, at in frames:
            if at > wanted + 0.001:
                break
            found = frame, at
            if frame.pts is None or at >= wanted - 0.001:
                break
    return found


def _pixel_shape(stream: Any) -> float:
    """Width of a pixel over its height, as the container states it, else the picture data; 1
    when that cannot be true. Known only after a frame was decoded."""
    stated = stream.sample_aspect_ratio or stream.codec_context.sample_aspect_ratio
    ratio = float(stated) if stated else 1.0
    return ratio if 1 / video.MAX_PIXEL_SHAPE <= ratio <= video.MAX_PIXEL_SHAPE else 1.0


def _jpeg(
    frame: Any, shape: float, mirrored: bool, turn: int, share: int
) -> tuple[bytes, bool] | None:
    """The frame as it is shown, as JPEG in at most `share` bytes, and whether it was made
    smaller than the steps allow at first; `None` if no step fits."""
    image = frame.to_image()
    if shape != 1.0:
        image = image.resize((max(1, round(image.width * shape)), image.height))
    if mirrored:
        image = ImageOps.mirror(image)
    if turn:
        image = image.rotate(turn, expand=True)  # counter-clockwise
    longer = max(image.size)
    for side, quality in video.STEPS:
        small = image.copy()
        small.thumbnail((side, side))
        out = io.BytesIO()
        small.save(out, "JPEG", quality=quality)
        if out.tell() <= share:
            return out.getvalue(), side < min(longer, video.MAX_SIDE)
    return None


def _still(
    container: Any, stream: Any, wanted: float, mirrored: bool, turn: int, share: int
) -> tuple[dict[str, object], Any]:
    try:
        frame, at = _frame_at(container, stream, wanted)
        made = _jpeg(frame, _pixel_shape(stream), mirrored, turn, share)
    except MemoryError:
        return {"wanted": wanted, "result": "too_large"}, None
    except Exception:  # noqa: BLE001 - any failure of a foreign file is that still's
        return {"wanted": wanted, "result": "not_drawn"}, None
    if made is None:
        return {"wanted": wanted, "result": "shared"}, None
    data, smaller = made
    answer: dict[str, object] = {
        "wanted": wanted,
        "result": "shown",
        "at": max(0.0, round(at, 3)),
        "jpeg": base64.b64encode(data).decode("ascii"),
        "smaller": smaller,
    }
    return answer, at


def draw(data: bytes, budget: int, times: tuple[float, ...] | None, emit: Emit) -> None:
    """One line with the length and the number of stills, then one line per still as soon as it
    is made. The stills share `budget`: what one does not use goes to the next."""
    try:
        data, demuxer = voice_check.prepare(data)
    except voice.Unreadable as exc:
        raise video.NotRead("damaged") from exc
    if demuxer != "mp4":
        raise video.NotRead("damaged")
    mirrored, turn = voice_check.video_turn(data)
    av: Any = importlib.import_module("av")
    try:
        container = av.open(io.BytesIO(data), mode="r", format=demuxer, options=OPEN_OPTIONS)
    except Exception as exc:  # noqa: BLE001 - as above
        raise video.NotRead("damaged") from exc
    with container:
        stream = _video_stream(container)
        length = _length(stream, container)
        wanted = tuple(float(t) for t in times) if times is not None else None
        if wanted is None:
            wanted = video.default_times(length)
        emit({"ok": True, "length": length, "count": len(wanted)})
        left = budget
        waiting = len(wanted)
        previous: float | None = None
        for second in wanted:
            share = pictures.share(left, waiting)
            waiting -= 1
            if length and second > length + 0.5:
                emit({"wanted": second, "result": "after_end"})
                continue
            answer, at = _still(container, stream, second, mirrored, turn, share)
            if at is not None and previous is not None and abs(at - previous) < 0.001:
                shown_at = max(0.0, round(at, 3))
                emit({"wanted": second, "result": "same", "at": shown_at})
                continue
            if at is not None:
                previous = at
                left -= len(base64.b64decode(str(answer["jpeg"])))
            emit(answer)
