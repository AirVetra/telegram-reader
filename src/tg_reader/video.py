"""The rules of videos on plain data (spec 078).

A leaf module like `pictures`: no Telegram client, no third-party package, no input or output.
The reader process (`video_stills`), the service and the tests use it.
"""

from dataclasses import dataclass
from typing import Literal

from tg_reader import pictures

MAX_STILLS = 6
DEFAULT_STILLS = 4
MAX_SIDE = 1280  # longer side of a still
MAX_PIXELS = 4096 * 2304  # a larger picture inside a video is not decoded
MAX_STREAMS = 16
MAX_PIXEL_SHAPE = 4.0  # a pixel stated wider or taller than this is not believed
MAX_LENGTH = 7 * 24 * 3600  # seconds; a file that states more states no length
VIDEO_CODECS = frozenset({"h264", "hevc"})  # names of the FFmpeg decoders
SOUND_CODECS = frozenset({"aac", "mp3", "mp3float", "opus", "libopus"})
# Longer side and JPEG quality, tried in this order until a still fits its share.
STEPS = ((MAX_SIDE, 70), (MAX_SIDE, 55), (960, 60), (640, 60), (480, 50))

type Why = Literal["damaged", "codec", "no_video", "huge"]
type Result = Literal[
    "shown", "same", "after_end", "not_drawn", "too_large", "shared", "time", "untried"
]


class NotRead(Exception):
    """The file is not opened, or holds nothing to show; `why` says which."""

    def __init__(self, why: Why) -> None:
        super().__init__(why)
        self.why = why


@dataclass(frozen=True)
class Still:
    """One wanted second. `picture` only when `result` is "shown"; `at` is then the second the
    picture is from. `smaller`: made smaller, so that the pictures fit one answer."""

    wanted: float
    result: Result
    at: float | None = None
    picture: pictures.Cleaned | None = None
    smaller: bool = False


@dataclass(frozen=True)
class Clip:
    length: float  # seconds as the file states them; 0 when it states none
    stills: tuple[Still, ...]


def default_times(length: float) -> tuple[float, ...]:
    """Four times spread over the video; the start alone when the length is not known."""
    if length <= 0:
        return (0.0,)
    count = DEFAULT_STILLS
    return tuple(length * (2 * place + 1) / (2 * count) for place in range(count))
