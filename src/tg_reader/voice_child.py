"""The process of the speech engine (spec 044, technical spec 2.5).

The audio is a file from outside, parsed by FFmpeg, so it is opened in a short-lived process
that is killed at its deadline and gets an empty environment and no standard error. On macOS
and Linux it cannot write a file and leaves no core file; on Windows no limit does that. One
process reads all messages of one call, so the model is loaded once, and its memory is free
again afterwards. This is not a sandbox: the process can still read files and open
connections.

Entry: `python -I -B -m tg_reader.voice_child`. Standard input: one JSON line
(`{"model": <folder>}`), then for each message a line with a length and that many bytes. The
line ends with `video` for a video (spec 078): only an MP4 with an allowed sound codec is read.
A last word `from=<seconds>` asks for the part that starts there (else at 0).
After the length the line can hold a sound track (spec 049): a number from 1, or `voice.ASK`. Then
the tracks that can be decoded are counted first. When `ASK` finds more than one, or the number
is above the count, the answer is one line `{"list": [...], "count": n}` and nothing is read.
Standard output: for each message `{"total": seconds}` of the part (with `"cut": true` when the
sound goes on after it, `"gaps": true` when a part could not be read and `"tracks": n` when several
were counted), one `{"piece": text, "done": seconds}` per piece and `{"end": true}`, after a cut
with `"read"`, where the part really ended, and `"resume"`, where the next one starts; or
`{"fail": "unreadable" | "no_limits"}`. The pieces done stay with the parent when it kills the
process at the deadline. The parent side is `ChildSession`; on macOS and Linux it also watches
the memory of the child and kills it above a limit (spec 047).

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
from dataclasses import asdict
from pathlib import Path
from typing import IO, Any, Protocol, TextIO

from tg_reader import platforms, voice, voice_check, windows_job
from tg_reader import video as rules
from tg_reader.names import without_surrogates

THREADS = min(4, os.cpu_count() or 1)
CPU_SECONDS = 4 * int(voice.VOICE_BUDGET) + 30
MEMORY_BYTES = 4 * 1024**3  # the job limit on Windows; the peak seen on macOS is 1.3 GB
MAX_PIECE_TEXT = voice.MAX_TEXT + 1  # enough to see that a text must be shortened
MAX_ANSWER = 256 * 1024  # bytes of one answer line the parent accepts
MAX_PIECES = 64  # of one message; the cuts give far fewer
MAX_TAG_TEXT = 500  # characters of a track's title or language the child passes on
# Silence put before the sound for the voice detector only (16 of its windows, 0.5 s): without
# it a word that starts at once, "No" or "Yes" alone, is not found.
VAD_PAD = 16 * 512
# How sure the detector must be that a window is speech. Measured: 0.6 to 0.8
# lost real short or quiet words and removed few invented ones; 0.9 removed under half of the
# invented ones and lost the most real words.
VAD_THRESHOLD = 0.5
# What FFmpeg may do while it opens a file from outside. Without the first it decodes cover
# pictures and video tracks (1 MB of file, over 1 GB of memory); each stream also costs memory.
MAX_STREAMS = 64
OPEN_OPTIONS = {"max_pixels": "1", "max_streams": str(MAX_STREAMS)}
MAX_BAD_PACKETS = 1_000  # damaged packets skipped before the reading of a file stops
MAX_SHAPES = 32  # changes of rate or channels in one file, as in files joined together
# The parent's limits on macOS and Linux (Windows has its job limit). While a file is opened
# and decoded the child may grow by this much; a model already loaded is not counted again.
DECODE_GROWTH = 384 * 1024**2
MEMORY_CEILING = 2560 * 1024**2  # with the model; the peak seen is 1.8 GB (mp3)
WATCH_EVERY = 0.02  # seconds between two looks
MAX_ZERO_TAIL = 64 * 1024  # bytes of zeros at the end of a stream that may be no sound
# Seconds by which the clock of a file may run ahead of the sound before a part is called
# missing. FFmpeg drops some damaged parts itself; only the times of the frames after show it.
MAX_CLOCK_JUMP = 0.1
SHORT_PACKET = 0.001  # seconds by which the sound of a packet may be shorter than it states
# Seconds of sound the packets before the first full one may miss together: the priming of an
# encoder. Apple's states 2,112 samples, which is three short packets.
MAX_PRIMING = 0.1
BAD_END = "speech engine ended without an answer"

_log = logging.getLogger(__name__)


# --- the child -------------------------------------------------------------------------------


class Parts(Protocol):
    gaps: bool  # a part of the sound of the last `decode` could not be read

    def tracks(self, data: bytes, *, video: bool = False) -> list[tuple[int, voice.Track]]:
        """(index, what the file states) of each sound track that can be decoded."""
        ...

    def decode(self, data: bytes, index: int = 0, *, video: bool = False, start: int = 0) -> Any:
        """One channel of samples at `voice.RATE` of the audio stream `index`, from the second
        `start`; empty if the sound ends before it, `voice.Unreadable` if there is none. One
        sample more than `voice.window(start)` reads says that the sound goes on."""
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
        self.gaps = False
        self._decoded = 0  # samples of the last `decode`, also those before the part

    def _open(self, av: Any, data: bytes, demuxer: str) -> Any:
        # The demuxer is forced: a file cannot make FFmpeg treat it as a playlist that
        # opens other files or addresses.
        return av.open(io.BytesIO(data), mode="r", format=demuxer, options=OPEN_OPTIONS)

    def tracks(self, data: bytes, *, video: bool = False) -> list[tuple[int, voice.Track]]:
        data, demuxer = voice_check.prepare(data)
        if video and demuxer != "mp4":
            raise voice.Unreadable
        av: Any = importlib.import_module("av")
        try:
            with self._open(av, data, demuxer) as container:
                streams = container.streams.audio
                # One stream is not tried: it is read as before, and fails there if it must.
                found = list(range(len(streams)))
                if video:  # no packet of another codec is decoded, also not to try it
                    found = [
                        index
                        for index in found
                        if streams[index].codec_context.name in rules.SOUND_CODECS
                    ]
                if len(found) > 1:
                    tried = found
                    places = _decodable(av, container, [streams[index] for index in tried])
                    found = [tried[place] for place in places]
                return [(index, _stated(streams[index])) for index in found]
        except av.error.MemoryError as exc:
            raise voice.Unreadable from exc
        except (MemoryError, voice.Unreadable):
            raise
        except Exception as exc:  # noqa: BLE001 - any failure of a foreign file is that file's
            raise voice.Unreadable from exc

    def decode(self, data: bytes, index: int = 0, *, video: bool = False, start: int = 0) -> Any:
        self.gaps = False
        self._decoded = 0
        data, demuxer = voice_check.prepare(data)
        if video and demuxer != "mp4":
            raise voice.Unreadable
        # FFmpeg skips a long run of zeros at the end of a stream without a word.
        if demuxer in ("mp3", "aac") and _zeros_at_end(data) > MAX_ZERO_TAIL:
            self.gaps = True
        av: Any = importlib.import_module("av")
        np: Any = importlib.import_module("numpy")
        skip = start * voice.RATE  # decoded and dropped: no container needs a seek
        cap = voice.window(start)[1] * voice.RATE
        chunks: list[Any] = []
        try:
            with self._open(av, data, demuxer) as container:
                stream = container.streams.audio[index]
                # A video is from a stranger too: only the usual sound codecs are opened.
                if video and stream.codec_context.name not in rules.SOUND_CODECS:
                    raise voice.Unreadable
                table = _plain_mp4(data, demuxer)
                self._decode_stream(av, container, stream, chunks, skip, skip + cap, table)
        except av.error.MemoryError as exc:  # FFmpeg's word for "too many streams" too
            raise voice.Unreadable from exc
        except (MemoryError, voice.Unreadable):
            raise
        except Exception as exc:  # noqa: BLE001 - any failure of a foreign file is that file's
            if not self._decoded:
                raise voice.Unreadable from exc
            self.gaps = True  # what was read before the damage is kept
        if not self._decoded:
            raise voice.Unreadable
        if not chunks:
            return np.zeros(0, np.float32)
        return np.concatenate(chunks)[: cap + 1].astype(np.float32) / 32768

    def _decode_stream(
        self,
        av: Any,
        container: Any,
        stream: Any,
        chunks: list[Any],
        skip: int,
        cap: int,
        table: bool,
    ) -> None:
        """Add the samples of the audio stream from `skip` on to `chunks`, up to just over
        the sample `cap`. A
        packet that cannot be decoded is skipped. `table`: one table of the file states the
        time and length of every packet, so it can show a pause of the recorder (spec 051)."""
        resampler: Any = None
        shape: tuple[object, ...] = ()
        count = bad = shapes = 0
        tail = False  # a packet that is no sound was skipped; more sound makes it a gap
        zeros = 0  # of those packets
        clock: float | None = None  # where the last frame ended, in the times of the file
        # Where the packet of the last frame ends by that table. A jump to just there is a pause
        # the recorder left out, but only if every packet of the table arrives and gives as much
        # sound as the table states. The ones before the first full packet (priming) and the last
        # one (trimmed) may give less.
        stated: float | None = None
        paused = False  # a jump was taken for such a pause
        packets = 0
        owed: float | None = None  # sound the packet before did not give; `None`: held a pause
        primed = 0.0  # of that, before the first full packet
        full = unheard = False  # a full packet was seen; a later one gave less
        # Opus states its priming, and its packets are all of one length. So a damaged packet
        # that says it holds less is seen among the first ones and where a pause follows.
        opus = table and stream.codec_context.name in ("opus", "libopus")
        pre_skip = _pre_skip(stream.codec_context.extradata) if opus else 0.0
        may_prime = min(MAX_PRIMING, pre_skip + SHORT_PACKET) if opus else MAX_PRIMING
        heard = longest = 0.0  # sound of the packet before, and the most of any packet
        holder = float("inf")  # the least sound of a packet that holds a pause

        def take(frames: list[Any]) -> None:
            nonlocal count
            for out in frames:
                samples = out.to_ndarray()[0]
                before, count = count, count + len(samples)
                self._decoded = count
                if count > skip:
                    chunks.append(samples[max(0, skip - before) :])

        for packet in container.demux(stream):
            packets += packet.size > 0  # the last one is empty and ends the stream
            try:
                frames = packet.decode()
            except av.error.MemoryError:
                raise
            except av.error.FFmpegError:
                skipped = bytes(packet)
                if _is_no_sound(skipped):
                    tail = True
                    zeros += skipped.count(0)
                    self.gaps |= zeros > MAX_ZERO_TAIL
                else:
                    self.gaps = True
                unheard = True  # so the table gets no say on a pause
                bad += 1
                if bad > MAX_BAD_PACKETS:
                    break
                continue
            for frame in frames:
                if not voice.frame_allowed(frame.sample_rate, frame.samples):
                    self.gaps = True  # left out; a file of only such frames gives no sound
                    continue
                self.gaps |= tail
                length = frame.samples / frame.sample_rate
                if frame.pts is not None and frame.time_base is not None:
                    start = float(frame.pts * frame.time_base)
                    # Back is no gap: joined files start their clocks again.
                    if clock is not None and start - clock > MAX_CLOCK_JUMP:
                        if _meets(start, stated):
                            paused = True
                            owed = None  # the packet before holds the pause
                            # What may still be left out at the start was left out of it,
                            # unless a full packet came before: then it is not at the start.
                            left = 0.0 if full else max(0.0, may_prime - primed)
                            holder = min(holder, heard + left)
                        else:
                            self.gaps = True
                    clock = start + length
                elif clock is not None:
                    clock += length
                found = (frame.sample_rate, frame.format.name, frame.layout.name)
                if found != shape:  # one resampler takes one shape only
                    shapes += 1
                    if shapes > MAX_SHAPES:
                        self.gaps = True
                        return
                    if resampler is not None:
                        take(resampler.resample(None))
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=voice.RATE)
                    shape = found
                frame.pts = None  # joined files start their clocks again
                take(resampler.resample(frame))
                if count > cap:
                    self.gaps |= paused  # the packets after this one were not looked at
                    return
            if table and packet.size:
                if owed is not None and owed > SHORT_PACKET:
                    primed += owed
                    unheard |= full or primed > may_prime
                elif owed is not None:
                    unheard |= owed < -SHORT_PACKET  # more than stated: the table is wrong
                    full = True
                owed = _missing(packet, frames)
                if opus and packets == 1:  # the edit list can leave out more than the priming
                    may_prime = min(MAX_PRIMING, max(pre_skip, -_start_of(packet)) + SHORT_PACKET)
                heard = _heard(frames)
                longest = max(longest, heard)
                if frames:
                    stated = _end_of(packet)
        # A table that was cut or damaged names packets that never arrive.
        unheard |= opus and holder < longest - SHORT_PACKET
        self.gaps |= paused and (unheard or packets != stream.frames)
        if resampler is not None:
            take(resampler.resample(None))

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


def _decodable(av: Any, container: Any, streams: Any) -> list[int]:
    """The indexes of the audio streams that give at least one frame that would be resampled."""
    number = {stream.index: at for at, stream in enumerate(streams)}
    found: set[int] = set()
    bad = [0] * len(streams)  # damaged packets of each, so that one cannot hide another
    try:
        for packet in container.demux(streams):
            at = number[packet.stream.index]
            if at in found or bad[at] > MAX_BAD_PACKETS:
                continue
            try:
                frames = packet.decode()
            except av.error.MemoryError:
                raise
            except Exception:  # noqa: BLE001 - a stream with no decoder fails here too
                bad[at] += 1
                continue
            if any(voice.frame_allowed(f.sample_rate, f.samples) for f in frames):
                found.add(at)
                if len(found) == len(streams):
                    break
    except av.error.MemoryError:
        raise
    except Exception:  # noqa: BLE001 - damage further on keeps the tracks found before it
        if not found:
            raise
    return sorted(found)


def _stated(stream: Any) -> voice.Track:
    """The length, language and title of a stream, if the file states them."""
    length = None
    if stream.duration is not None and stream.time_base is not None and stream.duration > 0:
        length = float(stream.duration * stream.time_base)
        if length > voice.MAX_STATED_LENGTH:
            length = None
    language = stream.metadata.get("language")
    title = stream.metadata.get("title") or stream.metadata.get("name")  # Ogg; MP4
    return voice.Track(
        length,
        None if language in (None, "und") else language[:MAX_TAG_TEXT],
        title[:MAX_TAG_TEXT] if title else None,
    )


def _plain_mp4(data: bytes, demuxer: str) -> bool:
    """An MP4 that is not in fragments. FFmpeg fills in packet lengths of fragments from what
    follows, so a lost part would look like a pause. A file that only holds these letters by
    chance is taken for one in fragments, which costs a line too many."""
    return demuxer == "mp4" and b"moof" not in data and b"mvex" not in data


def _end_of(packet: Any) -> float | None:
    """Where the packet ends by its stated time and length, in seconds."""
    if packet.pts is None or not packet.duration or packet.time_base is None:
        return None
    return float((packet.pts + packet.duration) * packet.time_base)


def _start_of(packet: Any) -> float:
    """The time the packet states for its start, in seconds; before 0, an edit list or the
    priming leaves that much out. 0 without a time."""
    if packet.pts is None or packet.time_base is None:
        return 0.0
    return float(packet.pts * packet.time_base)


def _missing(packet: Any, frames: list[Any]) -> float:
    """Seconds of sound the packet states and did not give; without a stated length, endless."""
    if not packet.duration or packet.time_base is None:
        return float("inf")
    return float(float(packet.duration * packet.time_base) - _heard(frames))


def _heard(frames: list[Any]) -> float:
    """Seconds of sound of the decoded frames of one packet."""
    return float(sum(frame.samples / frame.sample_rate for frame in frames))


def _pre_skip(head: bytes | None) -> float:
    """Seconds an Opus stream says its decoder drops at the start (RFC 7845, "OpusHead":
    two bytes from byte 10, in samples of 48 kHz); 0 without such a head."""
    if not head or len(head) < 12 or not head.startswith(b"OpusHead"):
        return 0.0
    return int.from_bytes(head[10:12], "little") / 48_000


def _meets(start: float, stated: float | None) -> bool:
    """Does the stated end of the packet before meet the sound that starts at `start`? A length
    that reaches far past it is as wrong as one that stops short."""
    return stated is not None and abs(start - stated) <= MAX_CLOCK_JUMP


def _is_no_sound(packet: bytes) -> bool:
    """Zeros or a tag of the APE kind, as they can stand at the end of an MP3 file."""
    return not packet.strip(b"\0") or b"APETAGEX" in packet


def _zeros_at_end(data: bytes) -> int:
    """How many zero bytes end the stream, before an old MP3 tag of 128 bytes if there is one."""
    end = len(data) - 128 if data[-128:-125] == b"TAG" else len(data)
    sound = data[:end].rstrip(b"\0")
    return end - len(sound)


def serve(source: IO[bytes], out: TextIO, parts: Parts) -> None:
    """Read one message after another from `source` until its end."""

    def say(**answer: object) -> None:
        out.write(json.dumps(answer) + "\n")
        out.flush()

    while header := source.readline():
        length, *chosen = header.split()
        start = 0
        if chosen and chosen[-1].startswith(b"from="):
            start = int(chosen.pop().removeprefix(b"from="))
        video = chosen[-1:] == [b"video"]
        if video:
            chosen.pop()
        data = source.read(int(length))
        index, count = 0, 1
        try:
            if chosen:
                want = int(chosen[0])
                found = parts.tracks(data, video=True) if video else parts.tracks(data)
                count = len(found)
                if not count:
                    raise voice.Unreadable
                if want > count or (want == voice.ASK and count > 1):
                    listed = [asdict(track) for _, track in found[: voice.MAX_TRACKS]]
                    say(list=listed, count=count)
                    continue
                index = found[max(want, 1) - 1][0]
            asked: dict[str, Any] = {"video": True} if video else {}
            if start:
                asked["start"] = start
            samples = parts.decode(data, index, **asked)
        except voice.Unreadable:
            say(fail="unreadable")
            continue
        part, most = voice.window(start)
        cut = len(samples) > most * voice.RATE
        if cut:
            samples = samples[: part * voice.RATE]
        marks = {"cut": cut, "gaps": parts.gaps}
        said: dict[str, object] = {name: True for name, on in marks.items() if on}
        if count > 1:
            said["tracks"] = count
        say(total=len(samples) / voice.RATE, **said)
        speech = parts.pauses(samples)
        ended: dict[str, object] = {}
        if cut:
            if start + part == voice.MAX_SECONDS:  # no part follows: no pause is looked for
                last, resume = len(samples), float(part)
            else:
                last, resume = voice.border(speech, len(samples))
            samples = samples[:last]
            speech = [(a, min(b, last)) for a, b in speech if a < last]
            ended = {"read": last / voice.RATE, "resume": resume}
        for first, last in voice.cut_ranges(speech, len(samples)):
            text = parts.recognize(samples[first:last])[:MAX_PIECE_TEXT]
            say(piece=text, done=last / voice.RATE)
        say(end=True, **ended)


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


def _count(value: object) -> int:
    if type(value) is not int or not 1 <= value <= MAX_STREAMS:
        raise ValueError
    return value


def _track(value: object) -> voice.Track:
    """One entry of the child's list of sound tracks."""
    if not isinstance(value, dict):
        raise ValueError
    length, language, title = value["length"], value["language"], value["title"]
    if length is not None and not (
        type(length) in (int, float) and 0 <= length <= voice.MAX_STATED_LENGTH
    ):
        raise ValueError
    for text in (language, title):
        if text is not None and not (isinstance(text, str) and len(text) <= MAX_TAG_TEXT):
            raise ValueError
    # A tag that is not UTF-8 comes from FFmpeg with lone surrogates in place of its bytes.
    return voice.Track(
        length,
        None if language is None else without_surrogates(language),
        None if title is None else without_surrogates(title),
    )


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


class _Watch:
    """The parent's look at the memory of the child while one message is read."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        start = platforms.memory_of(proc.pid)
        self.limit = (start or 0) + DECODE_GROWTH
        self.over = False
        self._proc = proc
        self.task = asyncio.create_task(self._look()) if start is not None else None

    def decoded(self) -> None:
        """The file is open and decoded; the speech model may be loaded now."""
        self.limit = MEMORY_CEILING

    async def _look(self) -> None:
        over = False  # at the last look
        while (used := platforms.memory_of(self._proc.pid)) is not None:
            if used <= self.limit:
                over = False
            elif over:
                self.over = True
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
                return
            else:
                # The child loads the model right after it says so. If the event loop was
                # blocked, that line may still wait: the reading task takes it first.
                over = True
            await asyncio.sleep(WATCH_EVERY)

    def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()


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

    async def read(
        self,
        audio: bytes,
        remaining: float,
        track: int | None = None,
        *,
        video: bool = False,
        start: int = 0,
    ) -> voice.Heard | voice.Tracks:
        """The words of one message within `remaining` seconds. A failure to start the
        process (`OSError`) is not caught: it is not the file's fault."""
        if self._proc is None:
            self._proc = await self._start()
        proc = self._proc
        assert proc.stdin is not None and proc.stdout is not None  # noqa: S101
        header = f"{len(audio)}" if track is None else f"{len(audio)} {track}"
        if video:
            header += " video"
        if start:
            header += f" from={start}"
        feeder = asyncio.create_task(_send(proc.stdin, f"{header}\n".encode(), audio))
        pieces: list[str] = []
        ends: list[float] = []  # of each kept piece (spec 057)
        count = kept = 0
        tracks = 1
        done = total = resume = 0.0
        cut = gaps = keep = False
        watch = _Watch(proc)

        def heard(done: float, complete: bool) -> voice.Heard:
            timed = tuple(zip(ends, pieces, strict=True))
            text = "\n".join(pieces)
            return voice.Heard(text, done, total, complete, cut, gaps, tracks, timed, resume)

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
                        if kept < voice.MAX_KEPT_TEXT:
                            pieces.append(text[: voice.MAX_KEPT_TEXT - kept])
                            ends.append(done)
                            kept += len(pieces[-1]) + 1
                    elif "total" in answer:
                        total = _seconds(answer["total"])
                        cut = answer.get("cut") is True
                        gaps = answer.get("gaps") is True
                        tracks = _count(answer.get("tracks", 1))
                        watch.decoded()
                    elif "list" in answer:
                        listed = answer["list"]
                        if not isinstance(listed, list) or len(listed) > voice.MAX_TRACKS:
                            raise ValueError
                        found = voice.Tracks(
                            _count(answer["count"]), tuple(_track(one) for one in listed)
                        )
                        keep = not watch.over
                        return found
                    elif answer.get("end") is True:
                        if cut:
                            total = _seconds(answer["read"])
                            resume = _seconds(answer["resume"])
                        keep = not watch.over
                        return heard(total, complete=True)
                    elif answer["fail"] == "unreadable":
                        keep = not watch.over
                        raise voice.Unreadable
                    elif answer["fail"] == "no_limits":
                        raise voice.NoLimits
                    else:
                        raise ValueError
        except TimeoutError:
            return heard(done, complete=False)
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            if watch.over:  # it was stopped here: no answer is its own doing
                raise voice.TooMuchMemory from None
            _log.warning(BAD_END)
            raise voice.EngineStopped from None
        finally:
            feeder.cancel()
            watch.stop()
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
