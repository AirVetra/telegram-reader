"""The rules of voice text on plain data (spec 044, technical spec 2.3).

A leaf module: no Telegram client, no third-party package and no input or output. The child
process and the service both use it, and every rule can be tested without the speech engine.
"""

from dataclasses import dataclass, field
from itertools import pairwise
from typing import Protocol

from tg_reader import attachments, errors
from tg_reader.telegram.models import AttachmentFacts

MAX_SECONDS = 60 * 60  # the length Telegram states, and how far into a recording is read
PART_SECONDS = 10 * 60  # one call reads at most this much of a message
PART_SLACK = 5  # a rest this short is read with the part before it
DECODE_SECONDS = PART_SECONDS + PART_SLACK  # the most sound of one reading
BORDER_SEARCH_SECONDS = 20  # a part ends in a pause this close to its full length
PART_OVERLAP = 2  # seconds repeated when a part ends where no pause was found
MAX_AUDIO_BYTES = attachments.MAX_FILE_BYTES  # exactly 20 MB is read
MAX_TEXT = 10_000  # characters of one message, when several are asked
MAX_ONE_TEXT = 30_000  # characters of one message asked alone
# Characters of one message the engine side keeps: more than any limit, so none is lost unsaid.
MAX_KEPT_TEXT = MAX_ONE_TEXT + MAX_TEXT + 1
VOICE_BUDGET = 90.0  # seconds for download and recognition of one call
RATE = 16_000  # samples per second the engine gets
MAX_PIECE_SECONDS = 30
MIN_TAIL_SECONDS = 5
SHORTENED = "… [shortened]"
STOP_TOLERANCE = attachments.STOP_TOLERANCE
MIN_SILENCE = 0.15  # seconds of quiet the voice detector counts as a pause
# Sound tracks of one audio file (spec 049).
ASK = 0  # the track number that means: read the file only if it has one sound track
MAX_TRACKS = 8  # listed, and read for "all"
MAX_STATED_LENGTH = 7 * 24 * 3600  # seconds; a track that states more states no length
MAX_ALL_TEXT = 30_000  # characters of all tracks of one message together, so the answer holds
# A frame outside these bounds is refused before it is resampled: a tiny file with a rate of a
# few hertz would grow to gigabytes, and macOS and Linux set no memory limit.
MIN_SAMPLE_RATE = 8_000
# Far above any real recording; a header can declare up to 2 billion.
MAX_SAMPLE_RATE = 768_000
MAX_FRAME_SECONDS = 10
# The files of the speech model, in one folder.
ENCODER_FILE = "encoder.int8.onnx"
DECODER_FILE = "decoder.int8.onnx"
JOINER_FILE = "joiner.int8.onnx"
TOKENS_FILE = "tokens.txt"
VAD_FILE = "silero_vad.onnx"
OPTIONS_FILE = "ort.config"  # the option that saves about 0.5 GB of memory


def classify(facts: AttachmentFacts, chat_protected: bool) -> str | None:
    """`None` if the audio may be fetched, else the line shown in place of the text: protected,
    timer or view-once, not a voice message, round video or audio file, too long, too large. An
    unknown length or size passes; the download cap and the decoder limit apply then."""
    if facts.protected or chat_protected:
        return errors.VOICE_PROTECTED
    if facts.timer:
        return errors.VOICE_TIMER
    if facts.speech is None:
        return errors.NOT_SPEECH
    if facts.silent:
        return errors.VIDEO_NO_SOUND
    if facts.duration is not None and facts.duration > MAX_SECONDS:
        return errors.VOICE_TOO_LONG
    if facts.speech_size is not None and facts.speech_size > MAX_AUDIO_BYTES:
        return errors.VOICE_TOO_LARGE
    return None


def cut_ranges(speech: list[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    """Where to cut `total` samples into pieces for the engine. `speech`: the (start, end) of
    the parts the voice detector found, in order; they only show where the pauses are. The whole
    sound is kept: cuts fall in the middle of a pause (the longest in reach), else at the longest
    piece allowed; a piece is at most 30 s and the last at least 5 s. No speech gives no piece,
    because the engine invents text from silence (technical spec 1.6)."""
    if not speech:
        return []
    longest, tail = MAX_PIECE_SECONDS * RATE, MIN_TAIL_SECONDS * RATE
    pauses = [
        (after[0] - before[1], (before[1] + after[0]) // 2) for before, after in pairwise(speech)
    ]
    starts = [0]
    while total - starts[-1] > longest:
        low = starts[-1] + longest * 2 // 5
        high = min(starts[-1] + longest, total - tail)
        within = [pause for pause in pauses if low <= pause[1] <= high]
        starts.append(max(within)[1] if within else high)
    return list(zip(starts, [*starts[1:], total], strict=True))


def window(start: int) -> tuple[int, int]:
    """(seconds of the part that starts at `start`, most seconds read of it). Nothing past
    `MAX_SECONDS` is a part."""
    part = min(PART_SECONDS, MAX_SECONDS - start)
    return part, part + PART_SLACK


def border(speech: list[tuple[int, int]], total: int) -> tuple[int, float]:
    """Where a part of `total` samples ends when more sound follows: (its last sample, the
    second of the part where the next one starts). The longest pause near the end is used, so
    that no word is cut; without one, the next part repeats the last seconds."""
    reach = total - BORDER_SEARCH_SECONDS * RATE
    pauses = []
    for before, after in pairwise([(0, 0), *speech, (total, total)]):
        low, high = max(before[1], reach), min(after[0], total)
        if high - low >= MIN_SILENCE * RATE:
            pauses.append((high - low, (low + high) // 2))
    if not pauses:
        return total, total / RATE - PART_OVERLAP
    end = max(pauses)[1]
    return end, end / RATE


def container_format(data: bytes) -> str | None:
    """The FFmpeg demuxer of the audio by its first bytes; `None` for anything else. ID3 tags
    in front are cut off before (`voice_check.prepare`)."""
    if data.startswith(b"OggS"):
        return "ogg"
    if data[4:8] == b"ftyp":
        return "mp4"
    if data.startswith(b"fLaC"):
        return "flac"
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "wav"
    if data.startswith((b"#!AMR\n", b"#!AMR-WB\n")):
        return "amr"
    # AAC with no container has the layer bits 00; in an MP3 frame they are never both 0.
    if data[:1] == b"\xff" and len(data) > 1 and data[1] & 0xF6 == 0xF0:
        return "aac"
    if data.startswith(b"ID3") or (data[:1] == b"\xff" and len(data) > 1 and data[1] >= 0xE0):
        return "mp3"
    return None


def frame_allowed(sample_rate: int, samples: int) -> bool:
    """May a decoded frame be resampled? One frame then adds at most `MAX_FRAME_SECONDS`."""
    return (
        MIN_SAMPLE_RATE <= sample_rate <= MAX_SAMPLE_RATE
        and samples <= sample_rate * MAX_FRAME_SECONDS
    )


def clean(text: str) -> str:
    """The text as shown: the cleaning of attachment text, and no empty lines."""
    lines = (line.strip() for line in attachments.normalize_text(text).split("\n"))
    return "\n".join(line for line in lines if line)


def shorten(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit] + SHORTENED


def clock_words(seconds: float) -> str:
    """ "m:ss"."""
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02d}"


# --- the speech engine, as the service sees it ------------------------------------------------


class Unreadable(Exception):
    """The sound of the message could not be read (no sound, or damaged)."""


class EngineStopped(Exception):
    """The process of the engine ended before it finished."""


class TooMuchMemory(Exception):
    """The process of the engine was stopped, because it took more memory than allowed."""


class NoLimits(Exception):
    """The process could not limit itself, so the audio was not opened."""


@dataclass(frozen=True)
class Heard:
    """What the engine made of one message: the text of the pieces done, how far that goes and
    how long the sound is (both in seconds). `complete` is false when the time ran out."""

    text: str
    done: float
    total: float
    complete: bool
    cut: bool = False  # the sound goes on after this part
    gaps: bool = False  # a damaged part of the sound was not decoded
    tracks: int = 1  # the sound tracks of the file, if they were looked for (spec 049)
    # Spec 057: the parts of `text` with the second each one ends at. A part starts where the
    # one before it ends.
    pieces: tuple[tuple[float, str], ...] = field(default=(), compare=False)
    resume: float = 0.0  # with `cut`: the second of this part where the next one starts


@dataclass(frozen=True)
class Track:
    """What a file from outside states about one of its sound tracks; the words are not
    cleaned yet."""

    length: float | None = None  # seconds
    language: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class Tracks:
    """The sound tracks of a file that was not read: there are several and none was chosen, or
    the chosen number is not there. `listed` holds at most `MAX_TRACKS`."""

    count: int
    listed: tuple[Track, ...]


class Session(Protocol):
    async def read(
        self,
        audio: bytes,
        remaining: float,
        track: int | None = None,
        *,
        video: bool = False,
        start: int = 0,
    ) -> Heard | Tracks:
        """The words of one message within `remaining` seconds, of the part that begins at the
        second `start`; all times of the answer count from there. `track` `None`: the first sound
        track, without a look for others. `ASK` or a number from 1: the tracks are counted
        first; `Tracks` is returned for `ASK` and more than one, and for a number that is not
        there. `video` (spec 078): an MP4 with one of the allowed sound codecs, else
        `Unreadable`. Raises `Unreadable`, `EngineStopped`, `TooMuchMemory` or `NoLimits`."""
        ...

    async def close(self) -> None: ...


class Engine(Protocol):
    def problem(self) -> str | None:
        """The answer when the engine cannot be used (not installed, no model), else `None`."""
        ...

    def session(self) -> Session:
        """One session for the messages of one call; nothing is started before the first read."""
        ...
