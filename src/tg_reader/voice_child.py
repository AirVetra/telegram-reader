"""The process of the speech engine (spec 044, technical spec 2.5).

The audio is a file from outside, parsed by FFmpeg, so it is opened in a short-lived process
that is killed at its deadline and gets an empty environment and no standard error. On macOS
and Linux it cannot write a file and leaves no core file; on Windows no limit does that. One
process reads all messages of one call, so the model is loaded once, and its memory is free
again afterwards. This is not a sandbox: the process can still read files and open
connections.

Entry: `python -I -B -m tg_reader.voice_child`. Standard input: one JSON line
(`{"model": <folder>}`), then for each message a line with a length and that many bytes.
Standard output: for each message `{"total": seconds}` (with `"cut": true` when the sound is
longer than is decoded), one `{"piece": text, "done": seconds}` per piece and `{"end": true}`,
or `{"fail": "unreadable" | "no_limits"}`. The pieces done stay with the parent when it kills
the process at the deadline. The parent side is `ChildSession`.

The engine, FFmpeg and numpy are imported only here, in the child, and only when a message is
read, so no default install needs them.
"""

import asyncio
import contextlib
import importlib
import io
import json
import logging
import os
import sys
from pathlib import Path
from typing import IO, Any, Protocol, TextIO

from tg_reader import platforms, voice, windows_job

THREADS = min(4, os.cpu_count() or 1)
CPU_SECONDS = 4 * int(voice.VOICE_BUDGET) + 30
MEMORY_BYTES = 4 * 1024**3  # the job limit on Windows; the peak seen on macOS is 1.3 GB
MAX_PIECE_TEXT = voice.MAX_TEXT + 1  # enough to see that a text must be shortened
MAX_ANSWER = 256 * 1024  # bytes of one answer line the parent accepts
MAX_PIECES = 64  # of one message; the cuts give far fewer
MAX_KEPT_TEXT = 2 * voice.MAX_TEXT  # characters of one message the parent keeps
# Silence put before the sound for the voice detector only (16 of its windows, 0.5 s): without
# it a word that starts at once, "No" or "Yes" alone, is not found.
VAD_PAD = 16 * 512
# How sure the detector must be that a window is speech. Measured: 0.6 to 0.8
# lost real short or quiet words and removed few invented ones; 0.9 removed under half of the
# invented ones and lost the most real words.
VAD_THRESHOLD = 0.5
BAD_END = "speech engine ended without an answer"

_log = logging.getLogger(__name__)


# --- the child -------------------------------------------------------------------------------


class Parts(Protocol):
    def decode(self, data: bytes) -> Any:
        """One channel of samples at `voice.RATE`; `voice.Unreadable` if there is none. One
        sample more than `voice.DECODE_SECONDS` says that sound was dropped."""
        ...

    def pauses(self, samples: Any) -> list[tuple[int, int]]:
        """(start, end) of each part with speech."""
        ...

    def recognize(self, piece: Any) -> str: ...


class SherpaParts:
    """PyAV, the Silero voice detector and the Parakeet model through sherpa-onnx."""

    def __init__(self, model: Path) -> None:
        self.model = model
        self._recognizer: Any = None

    def decode(self, data: bytes) -> Any:
        demuxer = voice.container_format(data)
        if demuxer is None:
            raise voice.Unreadable
        av: Any = importlib.import_module("av")
        np: Any = importlib.import_module("numpy")
        cap = voice.DECODE_SECONDS * voice.RATE
        chunks: list[Any] = []
        count = 0
        try:
            # The demuxer is forced: a file cannot make FFmpeg treat it as a playlist that
            # opens other files or addresses.
            with av.open(io.BytesIO(data), mode="r", format=demuxer) as container:
                resampler = av.AudioResampler(format="s16", layout="mono", rate=voice.RATE)
                for frame in container.decode(container.streams.audio[0]):
                    if not voice.frame_allowed(frame.sample_rate, frame.samples):
                        raise voice.Unreadable
                    for out in resampler.resample(frame):
                        chunks.append(out.to_ndarray()[0])
                        count += len(chunks[-1])
                    if count > cap:
                        break
                else:
                    chunks.extend(out.to_ndarray()[0] for out in resampler.resample(None))
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure of a foreign file is that file's
            raise voice.Unreadable from exc
        if not chunks:
            raise voice.Unreadable
        return np.concatenate(chunks)[: cap + 1].astype(np.float32) / 32768

    def pauses(self, samples: Any) -> list[tuple[int, int]]:
        sherpa: Any = importlib.import_module("sherpa_onnx")
        config = sherpa.VadModelConfig()
        config.silero_vad.model = str(self.model / voice.VAD_FILE)
        config.silero_vad.threshold = VAD_THRESHOLD
        config.silero_vad.min_silence_duration = voice.MIN_SILENCE
        config.silero_vad.max_speech_duration = 2 * voice.DECODE_SECONDS  # never split speech
        config.sample_rate = voice.RATE
        detector = sherpa.VoiceActivityDetector(
            config, buffer_size_in_seconds=voice.DECODE_SECONDS + 5
        )
        found: list[tuple[int, int]] = []

        def drain() -> None:
            while not detector.empty():
                start = detector.front.start - VAD_PAD
                end = start + len(detector.front.samples)
                if end > 0:
                    found.append((max(start, 0), end))
                detector.pop()

        window = config.silero_vad.window_size
        detector.accept_waveform([0.0] * VAD_PAD)
        for at in range(0, len(samples) - window + 1, window):
            detector.accept_waveform(samples[at : at + window])
            drain()
        detector.flush()
        drain()
        return found

    def recognize(self, piece: Any) -> str:
        if self._recognizer is None:
            sherpa: Any = importlib.import_module("sherpa_onnx")
            options = self.model / voice.OPTIONS_FILE
            self._recognizer = sherpa.OfflineRecognizer.from_transducer(
                encoder=str(self.model / voice.ENCODER_FILE),
                decoder=str(self.model / voice.DECODER_FILE),
                joiner=str(self.model / voice.JOINER_FILE),
                tokens=str(self.model / voice.TOKENS_FILE),
                model_type="nemo_transducer",
                num_threads=THREADS,
                # The engine splits at the first colon only, so a drive letter stays whole.
                provider=f"cpu:{options}" if options.is_file() else "cpu",
            )
        stream = self._recognizer.create_stream()
        stream.accept_waveform(voice.RATE, piece)
        self._recognizer.decode_stream(stream)
        return str(stream.result.text).strip()


def serve(source: IO[bytes], out: TextIO, parts: Parts) -> None:
    """Read one message after another from `source` until its end."""

    def say(**answer: object) -> None:
        out.write(json.dumps(answer) + "\n")
        out.flush()

    while header := source.readline():
        data = source.read(int(header))
        try:
            samples = parts.decode(data)
        except voice.Unreadable:
            say(fail="unreadable")
            continue
        cap = voice.DECODE_SECONDS * voice.RATE
        cut = len(samples) > cap
        samples = samples[:cap]
        say(total=len(samples) / voice.RATE, **({"cut": True} if cut else {}))
        for start, end in voice.cut_ranges(parts.pauses(samples), len(samples)):
            text = parts.recognize(samples[start:end])[:MAX_PIECE_TEXT]
            say(piece=text, done=end / voice.RATE)
        say(end=True)


def set_limits() -> None:
    """Limits of the child. Unix: CPU time, no file written, no core file. Windows: CPU time,
    memory and no second process (`windows_job`); `NoLimits` if they cannot be set."""
    if platforms.system() == "windows":
        windows_job.limit_self(
            windows_job.kernel32(), cpu_seconds=CPU_SECONDS, memory_bytes=MEMORY_BYTES
        )
    elif sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main() -> None:
    # Keep the answer channel: whatever the libraries print goes nowhere.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    nowhere = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, 1)
    os.dup2(nowhere, 2)
    try:
        set_limits()
    except windows_job.NoLimits:  # before the first read: nothing is opened
        out.write(json.dumps({"fail": "no_limits"}) + "\n")
        out.flush()
        return
    header = json.loads(sys.stdin.buffer.readline())
    serve(sys.stdin.buffer, out, SherpaParts(Path(header["model"])))


# --- the parent ------------------------------------------------------------------------------


def _argv() -> list[str]:
    return [sys.executable, "-I", "-B", "-m", "tg_reader.voice_child"]


def _environment() -> dict[str, str]:
    """Nothing of ours. Windows needs `SYSTEMROOT` to start a program."""
    if platforms.system() == "windows":
        return {"SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows")}
    return {}


def _seconds(value: object) -> float:
    """A time of the child's answer: a finite number from 0 to `voice.DECODE_SECONDS`."""
    if type(value) not in (int, float) or not 0 <= value <= voice.DECODE_SECONDS:  # type: ignore[operator]
        raise ValueError
    return float(value)  # type: ignore[arg-type]


async def _send(stdin: asyncio.StreamWriter, *payload: bytes) -> None:
    try:
        for part in payload:
            stdin.write(part)
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # the child ended; its missing answer tells the rest


class ChildSession:
    """One call's child process: started at the first message, fed one message at a time,
    killed at the deadline or on a cancel, and started anew after it failed."""

    def __init__(self, model: Path) -> None:
        self._model = model
        self._proc: asyncio.subprocess.Process | None = None

    async def _start(self) -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec(
            *_argv(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=_environment(),
            limit=MAX_ANSWER,
        )
        assert proc.stdin is not None  # noqa: S101 - PIPE was asked
        proc.stdin.write(json.dumps({"model": str(self._model)}).encode() + b"\n")
        return proc

    async def read(self, audio: bytes, remaining: float) -> voice.Heard:
        """The words of one message within `remaining` seconds. A failure to start the
        process (`OSError`) is not caught: it is not the file's fault."""
        if self._proc is None:
            self._proc = await self._start()
        proc = self._proc
        assert proc.stdin is not None and proc.stdout is not None  # noqa: S101
        feeder = asyncio.create_task(_send(proc.stdin, f"{len(audio)}\n".encode(), audio))
        pieces: list[str] = []
        count = kept = 0
        done = total = 0.0
        cut = keep = False

        def heard(done: float, complete: bool) -> voice.Heard:
            return voice.Heard("\n".join(pieces), done, total, complete, cut)

        try:
            async with asyncio.timeout(remaining):
                while True:
                    answer = json.loads(await proc.stdout.readline())
                    if not isinstance(answer, dict):
                        raise ValueError
                    if "piece" in answer:
                        text, done = answer["piece"], _seconds(answer["done"])
                        count += 1
                        if not isinstance(text, str) or count > MAX_PIECES:
                            raise ValueError
                        if kept < MAX_KEPT_TEXT:
                            pieces.append(text[: MAX_KEPT_TEXT - kept])
                            kept += len(pieces[-1]) + 1
                    elif "total" in answer:
                        total = _seconds(answer["total"])
                        cut = answer.get("cut") is True
                    elif answer.get("end") is True:
                        keep = True
                        return heard(total, complete=True)
                    elif answer["fail"] == "unreadable":
                        keep = True
                        raise voice.Unreadable
                    elif answer["fail"] == "no_limits":
                        raise voice.NoLimits
                    else:
                        raise ValueError
        except TimeoutError:
            return heard(done, complete=False)
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            _log.warning(BAD_END)
            raise voice.EngineStopped from None
        finally:
            feeder.cancel()
            if not keep:
                await self.close()

    async def close(self) -> None:
        """Kill and wait, within `STOP_TOLERANCE`; no process is left."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        if proc.stdin is not None:
            proc.stdin.close()
        await asyncio.wait_for(proc.wait(), voice.STOP_TOLERANCE)


if __name__ == "__main__":
    main()
