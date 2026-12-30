"""Spec 044: a scripted speech engine and the scene of the voice tests. Synthetic only."""

import datetime
from dataclasses import dataclass, field

from fakes import FakeFile, FakeTelegram

from tg_reader import voice
from tg_reader.telegram.models import AttachmentFacts, ChatInfo, ChatKind, MessageInfo

ANNA = ChatInfo(4200, ChatKind.PERSON, "Anna Test", "anna_test", False)


@dataclass
class Spoken:
    """What the fake engine says for one audio: `text` after `cost` seconds; when the cost is
    more than the time left, only `part` is done, up to `done` of `total` seconds."""

    text: str = ""
    cost: float = 0.0
    part: str = ""
    done: float = 0.0
    total: float = 0.0
    fail: Exception | None = None
    cut: bool = False
    gaps: bool = False
    tracks: list["Spoken"] = field(default_factory=list)  # spec 049: one for each sound track
    stated: tuple[voice.Track, ...] = ()  # what the file states about them
    pieces: tuple[tuple[float, str], ...] = ()  # spec 057: (end second, text); else one
    resume: float = 0.0  # with `cut`: where the next part starts, from this one's start


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeEngine:
    spoken: dict[bytes, Spoken] = field(default_factory=dict)
    broken: str | None = None
    clock: Clock = field(default_factory=Clock)
    heard: list[bytes] = field(default_factory=list)
    sessions: int = 0
    closed: int = 0
    looks: list[int | None] = field(default_factory=list)
    videos: list[bool] = field(default_factory=list)  # spec 078: read as a video
    starts: list[int] = field(default_factory=list)  # the second each reading started at

    def problem(self) -> str | None:
        return self.broken

    def session(self) -> "FakeSession":
        self.sessions += 1
        return FakeSession(self)


class FakeSession:
    def __init__(self, engine: FakeEngine) -> None:
        self.engine = engine

    async def read(
        self,
        audio: bytes,
        remaining: float,
        track: int | None = None,
        *,
        video: bool = False,
        start: int = 0,
    ) -> voice.Heard | voice.Tracks:
        engine = self.engine
        engine.starts.append(start)
        engine.heard.append(audio)
        engine.looks.append(track)
        engine.videos.append(video)
        script = engine.spoken[audio]
        count = len(script.tracks) or 1
        looked = count if track is not None else 1
        if track is not None:
            if track > count or (track == voice.ASK and count > 1):
                stated = script.stated or tuple(voice.Track() for _ in range(count))
                return voice.Tracks(count, stated[: voice.MAX_TRACKS])
            if script.tracks:
                script = script.tracks[max(track, 1) - 1]
        if script.fail is not None:
            raise script.fail
        if script.cost > remaining:
            engine.clock.now += remaining
            part = ((script.done, script.part),) if script.done else ()
            return voice.Heard(
                script.part, script.done, script.total, False, script.cut, False, looked, part
            )
        engine.clock.now += script.cost
        pieces = script.pieces or ((script.total, script.text),)
        text = "\n".join(t for _, t in script.pieces) if script.pieces else script.text
        return voice.Heard(
            text,
            script.total,
            script.total,
            True,
            script.cut,
            script.gaps,
            looked,
            pieces,
            script.resume,
        )

    async def close(self) -> None:
        self.engine.closed += 1


def add_speech(
    fake: FakeTelegram,
    number: int,
    audio: bytes,
    *,
    chat: ChatInfo = ANNA,
    speech: str | None = "voice",
    duration: float | None = 42,
    size: int | None = 1000,
    protected: bool = False,
    timer: bool = False,
    caption: str = "",
    sender: ChatInfo | None = None,
    topic: int | None = None,
) -> None:
    """One message with its facts and, for a fetch, its bytes."""
    words = {"voice": "voice", "round": "video"}.get(speech or "")
    length = voice.clock_words(duration or 0)
    message = MessageInfo(
        number,
        datetime.datetime(2026, 12, 25, 9, number % 60).astimezone(),
        sender.name if sender else chat.name,
        None,
        caption,
        media_label=(
            f"[audio: {length}]"
            if speech == "audio"
            else (f"[{words} message: {length}]" if words else "[photo]")
        ),
        sender_source=sender,
        topic_id=topic,
        link=f"https://t.me/c/4200/{number}",
    )
    held = fake.messages.setdefault(chat.chat_id, [])
    held.append(message)
    held.sort(key=lambda m: m.id, reverse=True)
    fake.facts[(chat.chat_id, number)] = AttachmentFacts(
        message, False, None, None, protected, timer, speech, duration, size
    )
    fake.files[(chat.chat_id, number)] = FakeFile(audio)


def scene() -> FakeTelegram:
    """ "Anna Test" with voice message 57 and round video 58 (functional 2.2)."""
    fake = FakeTelegram()
    fake.dialogs = [ANNA]
    add_speech(fake, 57, b"audio-57")
    add_speech(fake, 58, b"audio-58", speech="round", duration=12)
    return fake


def engine_for_scene() -> FakeEngine:
    return FakeEngine(
        {
            b"audio-57": Spoken("See you at the station at six", total=42),
            b"audio-58": Spoken("I am on the way", total=12),
        }
    )
