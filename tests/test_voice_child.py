"""Spec 044, slice 3: the process of the speech engine. The parent side runs real subprocesses
with a scripted child; the child's own loop runs here with scripted parts. No engine, no model,
no network.
"""

import asyncio
import contextlib
import ctypes
import io
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import unix_only

from tg_reader import platforms, voice, voice_child

if sys.platform != "win32":
    import resource

# A child that speaks the protocol and does what the first bytes of each audio say.
SCRIPT = """
import json, os, sys, time
inp = sys.stdin.buffer
header = json.loads(inp.readline())
def say(**kw):
    print(json.dumps(kw), flush=True)
while True:
    line = inp.readline()
    if not line:
        break
    data = inp.read(int(line))
    word = data.split()[0]
    if word == b"hog":
        held = b"x" * (300 * 1024 * 1024)
        time.sleep(30)
    if word == b"hoglate":
        say(total=1.0)
        held = b"x" * (300 * 1024 * 1024)
        time.sleep(0.3)
        say(end=True)
        continue
    if word == b"hogunreadable":
        held = b"x" * (300 * 1024 * 1024)
        time.sleep(0.5)
        say(fail="unreadable")
        continue
    if word == b"gaps":
        say(total=1.0, gaps=True)
        say(end=True)
        continue
    if word == b"die":
        os._exit(3)
    if word == b"junk":
        print("not json", flush=True)
        continue
    if word == b"unreadable":
        say(fail="unreadable")
        continue
    if word == b"nolimits":
        say(fail="no_limits")
        sys.exit(0)
    if word == b"deep":
        print("[" * 100000, flush=True)
        continue
    if word == b"bigint":
        print('{"total": 1' + "0" * 400 + "}", flush=True)
        continue
    if word == b"inf":
        print('{"total": Infinity}', flush=True)
        continue
    if word == b"nan":
        print('{"piece": "x", "done": NaN}', flush=True)
        continue
    if word == b"negative":
        say(piece="x", done=-1)
        continue
    if word == b"beyond":
        say(total=10**6)
        continue
    if word == b"number":
        say(piece=5, done=1)
        continue
    if word == b"many":
        for _ in range(1000):
            say(piece="x", done=1.0)
        say(end=True)
        continue
    if word == b"wordy":
        say(total=65.0)
        for _ in range(60):
            say(piece="y" * 10000, done=60.0)
        say(end=True)
        continue
    if word == b"cut":
        say(total=600.0, cut=True)
        say(piece="hello", done=593.0)
        say(end=True, read=593.0, resume=593.0)
        continue
    say(total=65.0)
    say(piece="hello", done=30.0)
    if word == b"slow":
        time.sleep(60)
    say(piece="pid " + str(os.getpid()) + " env " + str(sorted(os.environ)), done=65.0)
    say(end=True)
"""


@pytest.fixture(autouse=True)
def scripted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_child, "_argv", lambda: [sys.executable, "-I", "-B", "-c", SCRIPT])


@pytest.fixture
def pids(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    started: list[int] = []
    real = asyncio.create_subprocess_exec

    async def spy(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
        proc = await real(*args, **kwargs)  # type: ignore[arg-type]
        started.append(proc.pid)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    yield started
    for pid in started:
        with contextlib.suppress(ProcessLookupError, OSError):
            os.kill(pid, 9)


def is_gone(pid: int) -> bool:
    if sys.platform == "win32":  # os.kill(pid, 0) sends a console event there
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 87  # no process has this number
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0  # 0: it has ended
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def test_one_child_reads_every_message_of_a_call(pids: list[int], tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    first = await session.read(b"ok one", 30)
    second = await session.read(b"ok two " + b"x" * (5 * 1024 * 1024), 30)
    await session.close()
    assert first.complete and first.total == 65.0 and first.done == 65.0
    assert first.text.startswith("hello\npid ")
    assert first.text.split()[1] == second.text.split()[1]
    assert len(pids) == 1


@unix_only
async def test_the_child_has_an_empty_environment(tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    heard = await session.read(b"ok", 30)
    await session.close()
    names = heard.text.split("env ", 1)[1]
    assert "TG_" not in names and "HOME" not in names and "PATH" not in names


async def test_time_out_keeps_the_pieces_done_and_kills_the_child(
    pids: list[int], tmp_path: Path
) -> None:
    session = voice_child.ChildSession(tmp_path)
    heard = await session.read(b"slow", 2.0)
    assert heard == voice.Heard("hello", 30.0, 65.0, complete=False)
    await session.close()
    assert is_gone(pids[0])


@pytest.mark.parametrize("word", [b"die", b"junk"])
async def test_a_child_that_fails_is_replaced_for_the_next_message(
    pids: list[int], tmp_path: Path, word: bytes
) -> None:
    session = voice_child.ChildSession(tmp_path)
    with pytest.raises(voice.EngineStopped):
        await session.read(word, 30)
    heard = await session.read(b"ok", 30)
    await session.close()
    assert heard.complete and len(pids) == 2 and all(is_gone(pid) for pid in pids)


@pytest.mark.parametrize(
    "word", [b"deep", b"bigint", b"inf", b"nan", b"negative", b"beyond", b"number", b"many"]
)
async def test_a_malformed_answer_is_a_stopped_engine(
    pids: list[int], tmp_path: Path, word: bytes
) -> None:
    session = voice_child.ChildSession(tmp_path)
    first = await session.read(b"ok", 30)
    with pytest.raises(voice.EngineStopped):
        await session.read(word, 30)
    await session.close()
    assert first.text.startswith("hello")


async def test_the_kept_text_is_bounded(tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    heard = await session.read(b"wordy", 30)
    await session.close()
    assert voice.MAX_ONE_TEXT < len(heard.text) <= voice.MAX_KEPT_TEXT


async def test_a_cut_sound_is_reported(tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    heard = await session.read(b"cut", 30)
    short = await session.read(b"ok", 30)
    await session.close()
    assert heard.cut and not short.cut
    assert (heard.total, heard.resume) == (593.0, 593.0)


async def test_an_unreadable_sound_keeps_the_child(pids: list[int], tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    with pytest.raises(voice.Unreadable):
        await session.read(b"unreadable", 30)
    await session.read(b"ok", 30)
    await session.close()
    assert len(pids) == 1


async def test_no_limits(tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    with pytest.raises(voice.NoLimits):
        await session.read(b"nolimits", 30)
    await session.close()


async def test_a_session_without_a_read_starts_nothing(pids: list[int], tmp_path: Path) -> None:
    await voice_child.ChildSession(tmp_path).close()
    assert pids == []


async def test_cancel_kills_the_child(pids: list[int], tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    task = asyncio.create_task(session.read(b"slow", 60))
    await asyncio.sleep(1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert is_gone(pids[0])
    await session.close()


# --- the child's loop --------------------------------------------------------------------------


class Parts:
    gaps = False

    """Scripted decoder, voice detector and recogniser over a list of "samples"."""

    def __init__(self, samples: int, speech: list[tuple[int, int]]) -> None:
        self.samples = samples
        self.speech = speech
        self.pieces: list[int] = []
        self.indexes: list[int] = []
        self.loaded = 0

    def tracks(self, data: bytes) -> list[tuple[int, voice.Track]]:
        return [(index, voice.Track()) for index in range(int(data.split()[-1]))]

    def decode(self, data: bytes, index: int = 0) -> list[int]:
        self.indexes.append(index)
        if data == b"bad":
            raise voice.Unreadable
        return [0] * self.samples

    def pauses(self, samples: list[int]) -> list[tuple[int, int]]:
        return self.speech

    def recognize(self, piece: list[int]) -> str:
        self.pieces.append(len(piece))
        return f"piece {len(self.pieces)}"


def run_loop(parts: Parts, *audio: bytes) -> list[dict[str, object]]:
    frames = b"".join(f"{len(a)}\n".encode() + a for a in audio)
    out = io.StringIO()
    voice_child.serve(io.BytesIO(frames), out, parts)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_the_loop_sends_the_length_each_piece_and_the_end() -> None:
    rate = voice.RATE
    parts = Parts(40 * rate, [(0, 40 * rate)])
    lines = run_loop(parts, b"one")
    assert lines[0] == {"total": 40.0}
    assert [line.get("piece") for line in lines[1:-1]] == ["piece 1", "piece 2"]
    assert lines[-2]["done"] == 40.0 and lines[-1] == {"end": True}
    assert sum(parts.pieces) == 40 * rate


def test_no_speech_means_no_recognition() -> None:
    parts = Parts(5 * voice.RATE, [])
    assert run_loop(parts, b"one") == [{"total": 5.0}, {"end": True}]
    assert parts.pieces == []


@pytest.mark.parametrize(("extra", "cut"), [(0, False), (1, True)])
def test_the_loop_says_when_sound_was_dropped(extra: int, cut: bool) -> None:
    cap = voice.DECODE_SECONDS * voice.RATE
    parts = Parts(cap + extra, [(0, cap)])
    lines = run_loop(parts, b"one")
    assert lines[0].get("cut", False) is cut
    part = voice.PART_SECONDS if cut else voice.DECODE_SECONDS
    assert lines[0]["total"] == part
    assert sum(parts.pieces) == part * voice.RATE


@pytest.mark.parametrize(
    ("rate", "samples", "allowed"),
    [
        (48_000, 960, True),
        (8_000, 80_000, True),
        (8_000, 80_001, False),
        (7_999, 10, False),
        (5, 192, False),
        (0, 192, False),
    ],
)
def test_which_frames_are_resampled(rate: int, samples: int, allowed: bool) -> None:
    assert voice.frame_allowed(rate, samples) is allowed


def test_the_detector_hears_silence_first(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A word that starts at once is not found without it. The recogniser is not padded."""
    fed: list[float] = []
    pad = voice_child.VAD_PAD

    class Detector:
        def __init__(self) -> None:
            self.queue: list[SimpleNamespace] = []

        def accept_waveform(self, samples: list[float]) -> None:
            fed.extend(samples)

        def flush(self) -> None:
            self.queue = [
                SimpleNamespace(start=pad - 100, samples=[0.0] * 1100),
                SimpleNamespace(start=pad + 2000, samples=[0.0] * 500),
            ]

        def empty(self) -> bool:
            return not self.queue

        @property
        def front(self) -> SimpleNamespace:
            return self.queue[0]

        def pop(self) -> None:
            self.queue.pop(0)

    config = SimpleNamespace(silero_vad=SimpleNamespace(window_size=512), sample_rate=0)
    fake = SimpleNamespace(
        VadModelConfig=lambda: config,
        VoiceActivityDetector=lambda _config, buffer_size_in_seconds: Detector(),
    )
    monkeypatch.setitem(sys.modules, "sherpa_onnx", fake)
    found = voice_child.SherpaParts(tmp_path).pauses([0.5] * 4096)
    assert pad >= voice.RATE // 2
    assert fed[:pad] == [0.0] * pad and fed[pad:] == [0.5] * 4096
    assert found == [(0, 1000), (2000, 2500)]


def test_an_unreadable_sound_does_not_end_the_loop() -> None:
    parts = Parts(voice.RATE, [(0, voice.RATE)])
    lines = run_loop(parts, b"bad", b"ok")
    assert lines[0] == {"fail": "unreadable"} and lines[-1] == {"end": True}


@pytest.mark.parametrize(
    ("data", "demuxer"),
    [
        (b"OggS\x00rest", "ogg"),
        (b"\x00\x00\x00\x20ftypisom", "mp4"),
        (b"ID3\x04rest", "mp3"),
        (b"\xff\xfbrest", "mp3"),
        (b"\xff\xf1rest", "aac"),  # spec 047: AAC without a container, not MP3
        (b"\xff\xf9rest", "aac"),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", "wav"),
        (b"RIFF\x24\x00\x00\x00AVI LIST", None),
        (b"fLaCrest", "flac"),
        (b"#!AMR\nrest", "amr"),
        (b"#!AMR-WB\nrest", "amr"),
        (b"#EXTM3U\nhttp://example.invalid/x", None),
        (b"ffconcat version 1.0\nfile /etc/passwd", None),
        (b"", None),
    ],
)
def test_only_known_containers_are_opened(data: bytes, demuxer: str | None) -> None:
    assert voice.container_format(data) == demuxer


def test_an_output_line_is_bounded() -> None:
    parts = Parts(voice.RATE, [(0, voice.RATE)])
    parts.recognize = lambda piece: "x" * 100_000  # type: ignore[method-assign]
    assert len(json.dumps(run_loop(parts, b"ok"))) < voice_child.MAX_ANSWER


@unix_only
def test_the_limits_of_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[int, tuple[int, int]] = {}
    monkeypatch.setattr(resource, "setrlimit", lambda what, value: seen.update({what: value}))
    voice_child.set_limits()
    assert seen[resource.RLIMIT_FSIZE] == (0, 0)
    assert seen[resource.RLIMIT_CORE] == (0, 0)
    assert seen[resource.RLIMIT_CPU] == (voice_child.CPU_SECONDS,) * 2
    assert voice_child.CPU_SECONDS > voice_child.THREADS * voice.VOICE_BUDGET


def test_windows_limits_are_larger(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(voice_child.platforms, "system", lambda: "windows")
    monkeypatch.setattr(voice_child.windows_job, "kernel32", lambda: object())
    monkeypatch.setattr(voice_child.windows_job, "limit_self", lambda dll, **kw: seen.update(kw))
    voice_child.set_limits()
    assert seen["memory_bytes"] == 4 * 1024**3


# --- spec 047: the memory of the child, watched by the parent --------------------------------

watched = pytest.mark.skipif(sys.platform == "win32", reason="Windows has a job limit")
MB = 1024 * 1024


# Says when it has started, takes 100 MB at a line on its input, and holds it until the next.
HOLDER = """
import sys
print(flush=True)
sys.stdin.readline()
held = b"x" * (100 * 1024 * 1024)
print(flush=True)
sys.stdin.readline()
"""


@watched
def test_the_memory_of_a_process_can_be_read() -> None:
    """Of a fresh process: this one can hold freed memory and use it again without growing."""
    with subprocess.Popen(  # noqa: S603
        [sys.executable, "-I", "-c", HOLDER], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as holder:
        assert holder.stdin is not None and holder.stdout is not None
        assert holder.stdout.readline()
        before = platforms.memory_of(holder.pid)
        holder.stdin.write(b"\n")
        holder.stdin.flush()
        assert holder.stdout.readline()
        after = platforms.memory_of(holder.pid)
    assert before is not None and after is not None and after - before > 80 * MB


@watched
async def test_a_child_that_takes_too_much_memory_is_killed_and_the_next_one_reads(
    monkeypatch: pytest.MonkeyPatch, pids: list[int], tmp_path: Path
) -> None:
    monkeypatch.setattr(voice_child, "DECODE_GROWTH", 100 * MB)
    session = voice_child.ChildSession(tmp_path)
    try:
        with pytest.raises(voice.TooMuchMemory):
            await session.read(b"hog", 20)
        assert is_gone(pids[0])
        assert (await session.read(b"word", 20)).complete
    finally:
        await session.close()


@watched
async def test_recognition_has_the_larger_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(voice_child, "DECODE_GROWTH", 100 * MB)
    session = voice_child.ChildSession(tmp_path)
    try:
        assert (await session.read(b"hoglate", 20)).complete
        monkeypatch.setattr(voice_child, "MEMORY_CEILING", 100 * MB)
        with pytest.raises(voice.TooMuchMemory):
            await session.read(b"hoglate", 20)
    finally:
        await session.close()


async def test_gaps_in_the_sound_are_reported(tmp_path: Path) -> None:
    session = voice_child.ChildSession(tmp_path)
    try:
        assert (await session.read(b"gaps", 20)).gaps
    finally:
        await session.close()


@watched
async def test_a_killed_child_is_not_used_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The answer can be on its way when the child is stopped."""
    monkeypatch.setattr(voice_child, "DECODE_GROWTH", 100 * MB)
    session = voice_child.ChildSession(tmp_path)
    try:
        with pytest.raises((voice.TooMuchMemory, voice.Unreadable)):
            await session.read(b"hogunreadable", 20)
        assert (await session.read(b"word", 20)).complete
    finally:
        await session.close()


class Grown:
    """A process whose memory is over the first limit, but under the one for recognition."""

    pid = 0
    killed = False

    def kill(self) -> None:
        self.killed = True


def grown(monkeypatch: pytest.MonkeyPatch) -> Grown:
    sizes = iter([0])
    used = voice_child.DECODE_GROWTH + 1
    monkeypatch.setattr(voice_child.platforms, "memory_of", lambda pid: next(sizes, used))
    return Grown()


async def test_a_waiting_total_line_is_taken_before_the_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a blocked event loop the watch can run before the reading task."""
    proc = grown(monkeypatch)
    watch = voice_child._Watch(proc)  # type: ignore[arg-type]
    await asyncio.sleep(0)  # the watch looks first
    watch.decoded()
    await asyncio.sleep(5 * voice_child.WATCH_EVERY)
    watch.stop()
    assert not proc.killed and not watch.over


async def test_a_process_that_stays_over_the_limit_is_stopped_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = grown(monkeypatch)
    watch = voice_child._Watch(proc)  # type: ignore[arg-type]
    await asyncio.sleep(5 * voice_child.WATCH_EVERY)
    watch.stop()
    assert proc.killed and watch.over


async def test_the_pieces_come_with_their_end_times(tmp_path: Path) -> None:
    """Spec 057: a search shows where in the recording the words are."""
    session = voice_child.ChildSession(tmp_path)
    heard = await session.read(b"ok", 30)
    cut = await session.read(b"slow", 2.0)
    await session.close()
    assert [end for end, _ in heard.pieces] == [30.0, 65.0]
    assert "\n".join(text for _, text in heard.pieces) == heard.text
    assert cut.pieces == ((30.0, "hello"),)
