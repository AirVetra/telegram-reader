"""Spec 064: `voice_text` and `attachment_text` do not hold the connection turn during local
work. Synthetic data only."""

import asyncio
import math
import re
import selectors
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

import anyio
import pytest
from attachment_scene import ANNA_SCENE, add_scene
from default_access_world import CREDS
from fakes import FakeFile, FakeTelegram
from test_connection_lock import child_env, finish, is_locked, start
from voice_scene import ANNA, FakeEngine, FakeSession, Spoken, add_speech, scene

from tg_reader import (
    attachment_extract,
    connection_lock,
    errors,
    secrets_store,
    service,
    voice,
)
from tg_reader.errors import FloodWait, LongWait
from tg_reader.waits import FloodWaiter

__all__ = ["child_env"]  # the fixture of `test_connection_lock`

LIMIT = 30.0  # seconds a test waits for something that must happen; never reached when it works

type Hook = Callable[[], Awaitable[None]]


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def nothing() -> None:
    return None


class HookedEngine(FakeEngine):
    """A `FakeEngine` that runs `hook` inside every read."""

    hook: Hook = staticmethod(nothing)

    def session(self) -> "HookedSession":
        self.sessions += 1
        return HookedSession(self)


class HookedSession(FakeSession):
    async def read(
        self, audio: bytes, remaining: float, track: int | None = None
    ) -> voice.Heard | voice.Tracks:
        assert isinstance(self.engine, HookedEngine)
        await self.engine.hook()
        return await super().read(audio, remaining, track)


def three_recordings() -> tuple[FakeTelegram, HookedEngine]:
    fake = scene()
    add_speech(fake, 59, b"audio-59")
    engine = HookedEngine({f"audio-{n}".encode(): Spoken(f"words of {n}") for n in (57, 58, 59)})
    return fake, engine


def files_scene() -> FakeTelegram:
    fake = FakeTelegram()
    add_scene(fake)
    return fake


def waiter() -> FloodWaiter:
    async def no_sleep(_: float) -> None:
        return None

    return FloodWaiter(no_sleep, lambda *_: None)


async def voices(
    fake: FakeTelegram, engine: FakeEngine, *numbers: int, **kwargs: object
) -> service.VoiceResult:
    return await service.voice_text(
        ANNA.chat_id,
        list(numbers),
        lambda _creds: fake,
        waiter(),
        engine=engine,
        clock=engine.clock,
        **kwargs,  # type: ignore[arg-type]
    )


async def files(fake: FakeTelegram, *numbers: int, **kwargs: object) -> service.AttachmentResult:
    return await service.attachment_text(
        ANNA_SCENE.chat_id,
        list(numbers),
        None,
        lambda _creds: fake,
        waiter(),
        **kwargs,  # type: ignore[arg-type]
    )


def steps(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls if name in ("fetch_file", "disconnect")]


async def take_a_turn() -> None:
    """What a second reader does: it must get the lock at once."""
    async with asyncio.timeout(10), connection_lock.held() as waited:
        assert not waited


class Watched(FakeTelegram):
    """Says when it is disconnected, and holds a download while its gate is closed."""

    def __init__(self) -> None:
        super().__init__()
        self.disconnected = asyncio.Event()
        self.gates: dict[int, asyncio.Event] = {}
        self.asked: dict[int, asyncio.Event] = {}
        self.stopped: list[int] = []  # downloads that were cancelled

    async def disconnect(self) -> None:
        await super().disconnect()
        self.disconnected.set()

    async def fetch_file(self, chat: object, *, message: int, max_bytes: int) -> bytes | None:
        self.asked.setdefault(message, asyncio.Event()).set()
        try:
            if message in self.gates:
                await self.gates[message].wait()
        except asyncio.CancelledError:
            self.stopped.append(message)
            raise
        return await super().fetch_file(chat, message=message, max_bytes=max_bytes)  # type: ignore[arg-type]


def watched_recordings() -> tuple[Watched, HookedEngine]:
    plain, engine = three_recordings()
    fake = Watched()
    for name in ("dialogs", "messages", "facts", "files"):
        setattr(fake, name, getattr(plain, name))
    return fake, engine


def watched_files() -> Watched:
    fake = Watched()
    add_scene(fake)
    return fake


def nothing_left() -> None:
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert not is_locked()


# --- what runs at the same time ---------------------------------------------------------------


async def test_recognition_starts_while_the_next_download_runs() -> None:
    fake, engine = watched_recordings()
    fake.gates[58] = asyncio.Event()
    reading = asyncio.Event()

    async def hook() -> None:
        reading.set()

    engine.hook = hook
    async with asyncio.timeout(LIMIT):
        call = asyncio.create_task(voices(fake, engine, 57, 58, 59))
        await reading.wait()  # 59 is being read
        await fake.asked.setdefault(58, asyncio.Event()).wait()
        assert steps(fake) == ["fetch_file"] and is_locked()  # 58 is not there yet
        fake.gates[58].set()
        await call
    assert engine.heard == [b"audio-59", b"audio-58", b"audio-57"]


async def test_reading_of_files_starts_while_the_next_download_runs() -> None:
    fake = watched_files()
    fake.gates[70] = asyncio.Event()
    reading = asyncio.Event()

    async def extractor(
        kind: str, data: bytes, start: int, remaining: float
    ) -> attachment_extract.Extracted:
        reading.set()
        return attachment_extract.Extracted("words", None)

    async with asyncio.timeout(LIMIT):
        call = asyncio.create_task(files(fake, 70, 72, extractor=extractor))
        await reading.wait()  # 72 is being read
        await fake.asked.setdefault(70, asyncio.Event()).wait()
        assert steps(fake) == ["fetch_file"] and is_locked()
        fake.gates[70].set()
        result = await call
    assert [item.message.id for item in result.items] == [72, 70]


async def test_another_reader_gets_a_turn_while_recognition_runs(
    child_env: dict[str, str], tmp_path: Path
) -> None:
    fake, engine = watched_recordings()
    go_on = asyncio.Event()
    locked: list[bool] = []

    async def hook() -> None:
        await fake.disconnected.wait()
        locked.append(is_locked())
        await go_on.wait()

    engine.hook = hook
    events = tmp_path / "events"

    def other_process() -> str:
        return finish(start(child_env, events, "0", "10"))[0]

    async with asyncio.timeout(LIMIT):
        call = asyncio.create_task(voices(fake, engine, 57, 58, 59))
        await fake.disconnected.wait()
        await take_a_turn()
        out = await asyncio.to_thread(other_process)
        go_on.set()
        await call
    assert out.strip() != errors.ANOTHER_CALL_RUNNING
    assert locked == [False] * 3


async def test_the_last_file_is_read_without_the_lock() -> None:
    fake = watched_files()
    reading, go_on = asyncio.Event(), asyncio.Event()

    async def extractor(
        kind: str, data: bytes, start: int, remaining: float
    ) -> attachment_extract.Extracted:
        await fake.disconnected.wait()
        reading.set()
        await go_on.wait()
        return attachment_extract.Extracted("words", None)

    async with asyncio.timeout(LIMIT):
        call = asyncio.create_task(files(fake, 70, 72, extractor=extractor))
        await reading.wait()
        await take_a_turn()
        go_on.set()
        await call


# --- cancel and errors ------------------------------------------------------------------------


class SlowClose(HookedEngine):
    """Its session takes a moment to end, as a helper process does."""

    ended: int = 0

    def session(self) -> "SlowCloseSession":
        self.sessions += 1
        return SlowCloseSession(self)


class SlowCloseSession(HookedSession):
    async def close(self) -> None:
        assert isinstance(self.engine, SlowClose)
        await asyncio.sleep(0.01)
        self.engine.ended += 1


def endless_reading(engine: HookedEngine) -> tuple[asyncio.Event, list[str]]:
    """Each read never ends by itself; its clean-up takes a moment and is noted."""
    reading = asyncio.Event()
    cleaned: list[str] = []

    async def hook() -> None:
        reading.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.append("read")

    engine.hook = hook
    return reading, cleaned


def slow_close_scene() -> tuple[Watched, SlowClose]:
    fake, plain = watched_recordings()
    fake.gates[58] = asyncio.Event()  # never opened
    return fake, SlowClose(plain.spoken)


@pytest.mark.parametrize("while_downloading", [True, False])
async def test_a_cancel_leaves_nothing_behind(while_downloading: bool) -> None:
    fake, engine = slow_close_scene()
    if not while_downloading:
        del fake.gates[58]
    reading, cleaned = endless_reading(engine)

    async def call(scope: anyio.CancelScope) -> None:
        with scope:  # the way the MCP server cancels a tool call
            await voices(fake, engine, 58, 59)

    async with asyncio.timeout(LIMIT):
        scope = anyio.CancelScope()
        task = asyncio.create_task(call(scope))
        await reading.wait()
        if while_downloading:
            await fake.asked.setdefault(58, asyncio.Event()).wait()
        else:
            await fake.disconnected.wait()
        scope.cancel()
        await task
    assert scope.cancelled_caught
    assert cleaned == ["read"]
    assert engine.ended == engine.sessions == 1
    assert fake.stopped == ([58] if while_downloading else [])
    assert steps(fake)[-1] == "disconnect"
    nothing_left()


async def test_an_unexpected_error_in_a_read_ends_the_call_during_a_download() -> None:
    fake, engine = slow_close_scene()
    engine.spoken[b"audio-59"] = Spoken(fail=OSError("no process"))

    async def hook() -> None:
        await fake.asked.setdefault(58, asyncio.Event()).wait()

    engine.hook = hook
    async with asyncio.timeout(LIMIT):
        with pytest.raises(OSError, match="no process"):
            await voices(fake, engine, 57, 58, 59)
    assert fake.stopped == [58]
    assert steps(fake) == ["fetch_file", "disconnect"]
    assert engine.ended == 1
    nothing_left()


async def test_an_unexpected_error_in_the_last_read_is_raised() -> None:
    fake, engine = three_recordings()
    engine.spoken[b"audio-57"] = Spoken(fail=OSError("no process"))
    with pytest.raises(OSError, match="no process"):
        await voices(fake, engine, 57, 58, 59)
    assert engine.closed == 1
    nothing_left()


async def test_a_long_wait_during_a_download_stops_the_reading() -> None:
    fake, engine = three_recordings()
    fake.sequences["fetch_file"] = [None, FloodWait(600)]
    reading, cleaned = endless_reading(engine)

    async with asyncio.timeout(LIMIT):
        with pytest.raises(LongWait):
            await voices(fake, engine, 57, 58, 59)
    assert engine.closed == 1
    assert cleaned == (["read"] if reading.is_set() else [])
    nothing_left()


async def test_an_engine_failure_is_one_line_and_the_rest_is_read() -> None:
    fake, engine = three_recordings()
    engine.spoken[b"audio-58"] = Spoken(fail=voice.Unreadable())
    result = await voices(fake, engine, 57, 58, 59)
    assert [item.notice for item in result.items] == [None, errors.SOUND_NOT_READ, None]
    assert [item.message.id for item in result.items] == [59, 58, 57]
    assert engine.closed == 1
    nothing_left()


# --- the time of one call ---------------------------------------------------------------------
#
# The rule of spec 064: no message gets less than before. Every download and every reading
# starts no later than in the code before it, so this holds for any speed.
# The `OLD_` tables are what that code gives for the same input, taken by running it.

# A virtual clock: a wait moves the time at once, so the downloads and the reading take scripted
# seconds and the time limits of the code act on them.


class _JumpingSelector(selectors.SelectSelector):
    def __init__(self) -> None:
        super().__init__()
        self.now = 1000.0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if not ready and timeout:
            self.now += timeout
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.selector = _JumpingSelector()
        super().__init__(self.selector)

    def time(self) -> float:
        return self.selector.now


def on_virtual_time[T](main: Callable[[], Awaitable[T]]) -> T:
    async def run() -> T:
        return await main()

    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        return runner.run(run())


def virtual_clock() -> float:
    return asyncio.get_running_loop().time()


def score(word: str) -> float:
    """What a message got: all of it, the seconds of reading of a part, or nothing."""
    return math.inf if word == "W" else 0.0 if word == "L" else float(word[1:])


def no_less(new: str, old: str) -> bool:
    pairs = zip(new.split(), old.split(), strict=True)
    return all(score(got) >= score(before) for got, before in pairs)


class TimedSession(FakeSession):
    async def read(
        self, audio: bytes, remaining: float, track: int | None = None
    ) -> voice.Heard | voice.Tracks:
        assert remaining <= voice.VOICE_BUDGET
        script = self.engine.spoken[audio]
        given = max(0.0, min(script.cost, remaining))
        await asyncio.sleep(given)
        if script.cost > remaining:
            return voice.Heard("part", round(given), script.total, False)
        return voice.Heard("all", script.total, script.total, True)


class TimedEngine(FakeEngine):
    def session(self) -> TimedSession:
        self.sessions += 1
        return TimedSession(self)


def recordings(download: float, cost: float, wait: int = 0) -> tuple[str, float]:
    """What three recordings of 5 minutes give, newest first ("W", "P<seconds>" or "L"), and
    how long the call takes. Each download takes `download` seconds and each reading `cost`;
    with `wait`, Telegram asks to wait that long before the second download."""
    fake = FakeTelegram()
    fake.dialogs = [ANNA]
    engine = TimedEngine()
    for number in (59, 58, 57):
        audio = f"audio-{number}".encode()
        add_speech(fake, number, audio, duration=300)
        key = (ANNA.chat_id, number)
        fake.files[key] = replace(fake.files[key], delay=download)
        engine.spoken[audio] = Spoken(cost=cost, total=300)
    if wait:
        fake.sequences["fetch_file"] = [None, FloodWait(wait)]

    async def call() -> tuple[str, float]:
        began = virtual_clock()
        result = await service.voice_text(
            ANNA.chat_id,
            [57, 58, 59],
            lambda _creds: fake,
            FloodWaiter(asyncio.sleep, lambda *_: None),
            engine=engine,
            clock=virtual_clock,
        )
        words = []
        for item in result.items:
            if item.notice is None:
                words.append("W")
            elif item.notice == errors.NOT_READ_TIME:
                words.append("L")
            else:
                found = re.search(r"(\d+):(\d\d)", item.notice)  # where it stopped
                assert found, item.notice
                words.append(f"P{int(found[1]) * 60 + int(found[2])}")
        return " ".join(words), virtual_clock() - began

    return on_virtual_time(call)


def documents(count: int, download: float, cost: float) -> str:
    """The same for 2 or 3 files (73, 72 and 70), which are read whole ("W") or not ("L")."""
    fake = files_scene()
    numbers = (72, 70) if count == 2 else (73, 72, 70)
    for number in numbers:
        key = (ANNA_SCENE.chat_id, number)
        content = fake.files[key].content if key in fake.files else b"%PDF-1.4 synthetic"
        fake.files[key] = FakeFile(content, delay=download)

    async def extractor(
        kind: str, data: bytes, start: int, remaining: float
    ) -> attachment_extract.Extracted:
        await asyncio.sleep(max(0.0, min(cost, remaining)))
        if cost > remaining:
            raise TimeoutError
        return attachment_extract.Extracted("words", None)

    async def call() -> str:
        result = await files(fake, *numbers, extractor=extractor, clock=virtual_clock)
        return " ".join("W" if item.part else "L" for item in result.items)

    return on_virtual_time(call)


OLD_RECORDINGS: dict[tuple[int, int], str] = {
    (1, 4): "W W W",
    (1, 7): "W W W",
    (1, 30): "W W P27",
    (1, 44): "W W L",
    (5, 4): "W W W",
    (5, 7): "W W W",
    (5, 30): "W W P15",
    (5, 44): "W P36 L",
    (12, 4): "W W W",
    (12, 7): "W W W",
    (12, 30): "W W L",
    (12, 44): "W P22 L",
    (20, 4): "W W W",
    (20, 7): "W W W",
    (20, 30): "W P20 L",
    (20, 44): "W P6 L",
    (30, 4): "W W L",
    (30, 7): "W W L",
    (30, 30): "W L L",
    (30, 44): "W L L",
    (40, 4): "W W L",
    (40, 7): "W P3 L",
    (40, 30): "W L L",
    (40, 44): "W L L",
}
OLD_WITH_WAIT: dict[tuple[int, int, int], str] = {
    (5, 30, 40): "W W P15",
    (12, 44, 40): "W P22 L",
    (1, 44, 50): "W W L",
    (20, 30, 60): "W P20 L",
    (5, 44, 20): "W P36 L",
}
OLD_FILES: dict[tuple[int, int, int], str] = {
    (2, 1, 1): "W W",
    (2, 1, 5): "W W",
    (2, 1, 8): "W W",
    (2, 8, 1): "W W",
    (2, 8, 5): "W W",
    (2, 8, 8): "W L",
    (2, 12, 1): "W W",
    (2, 12, 5): "W L",
    (2, 12, 8): "W L",
    (2, 13, 1): "W W",
    (2, 13, 5): "W L",
    (2, 13, 8): "W L",
    (2, 14, 1): "W W",
    (2, 14, 5): "W L",
    (2, 14, 8): "W L",
    (3, 1, 1): "W W W",
    (3, 1, 5): "W W W",
    (3, 1, 8): "W W W",
    (3, 8, 1): "W W W",
    (3, 8, 5): "W W L",
    (3, 8, 8): "W L L",
    (3, 12, 1): "W W L",
    (3, 12, 5): "W L L",
    (3, 12, 8): "W L L",
    (3, 13, 1): "W W L",
    (3, 13, 5): "W L L",
    (3, 13, 8): "W L L",
    (3, 14, 1): "W W L",
    (3, 14, 5): "W L L",
    (3, 14, 8): "W L L",
}


@pytest.mark.parametrize(("download", "cost"), list(OLD_RECORDINGS))
def test_no_recording_gets_less_than_before(download: int, cost: int) -> None:
    got, took = recordings(download, cost)
    assert no_less(got, OLD_RECORDINGS[download, cost]), got
    assert took <= voice.VOICE_BUDGET + 1


@pytest.mark.parametrize(("download", "cost", "wait"), list(OLD_WITH_WAIT))
def test_a_wait_of_telegram_takes_nothing_from_a_recording(
    download: int, cost: int, wait: int
) -> None:
    got, took = recordings(download, cost, wait)
    assert no_less(got, OLD_WITH_WAIT[download, cost, wait]), got
    assert took <= voice.VOICE_BUDGET + wait + 1


@pytest.mark.parametrize(("count", "download", "cost"), list(OLD_FILES))
def test_no_file_is_lost_that_was_read_before(count: int, download: int, cost: int) -> None:
    got = documents(count, download, cost)
    assert no_less(got, OLD_FILES[count, download, cost]), got


def test_a_stuck_later_download_leaves_the_one_held() -> None:
    fake = files_scene()
    key = (ANNA_SCENE.chat_id, 70)
    fake.files[key] = replace(fake.files[key], delay=10_000)

    # Not a .txt file: that one is read in a thread, which a virtual clock cannot model.
    async def extractor(
        kind: str, data: bytes, start: int, remaining: float
    ) -> attachment_extract.Extracted:
        return attachment_extract.Extracted("words", None)

    async def call() -> list[str | None]:
        result = await files(fake, 70, 72, extractor=extractor, clock=virtual_clock)
        return [item.notice for item in result.items]

    assert on_virtual_time(call) == [None, errors.NOT_READ_TIME]


# --- memory -----------------------------------------------------------------------------------


class Tracked(bytes):
    """Bytes that are counted while they are in memory."""

    alive: set[int] = set()

    def __new__(cls, value: bytes) -> "Tracked":
        made = super().__new__(cls, value)
        cls.alive.add(id(made))
        return made

    def __del__(self) -> None:
        Tracked.alive.discard(id(self))


class FreshFiles(Watched):
    """Every download gives a new object, which only the service holds."""

    async def fetch_file(self, chat: object, *, message: int, max_bytes: int) -> bytes | None:
        data = await super().fetch_file(chat, message=message, max_bytes=max_bytes)  # type: ignore[arg-type]
        return None if data is None else Tracked(data)


class Forgetful(FakeEngine):
    """Keeps no audio; notes how many downloads are in memory at each read."""

    held: list[int]
    wait_for_downloads: Hook

    def session(self) -> "ForgetfulSession":
        self.sessions += 1
        return ForgetfulSession(self)


class ForgetfulSession(FakeSession):
    async def read(
        self, audio: bytes, remaining: float, track: int | None = None
    ) -> voice.Heard | voice.Tracks:
        assert isinstance(self.engine, Forgetful)
        await self.engine.wait_for_downloads()
        self.engine.held.append(len(Tracked.alive))
        return voice.Heard("words", 1, 1, True)


async def test_each_recording_is_freed_after_it_was_read() -> None:
    fake = FreshFiles()
    fake.dialogs = [ANNA]
    for number in (57, 58, 59):
        add_speech(fake, number, f"audio-{number}".encode())
    engine = Forgetful()
    engine.held = []
    engine.wait_for_downloads = fake.disconnected.wait
    Tracked.alive.clear()
    await voices(fake, engine, 57, 58, 59)
    assert engine.held == [3, 2, 1]
    assert not Tracked.alive


async def test_each_file_is_freed_after_it_was_read() -> None:
    fake = FreshFiles()
    add_scene(fake)
    held: list[int] = []

    async def extractor(
        kind: str, data: bytes, start: int, remaining: float
    ) -> attachment_extract.Extracted:
        await fake.disconnected.wait()
        held.append(len(Tracked.alive))
        return attachment_extract.Extracted("words", None)

    for key in ((ANNA_SCENE.chat_id, 70), (ANNA_SCENE.chat_id, 72)):
        fake.files[key] = replace(fake.files[key], content=b"%PDF-1.4 synthetic")
    Tracked.alive.clear()
    await files(fake, 70, 72, extractor=extractor)
    assert held == [2, 1]
    assert not Tracked.alive
