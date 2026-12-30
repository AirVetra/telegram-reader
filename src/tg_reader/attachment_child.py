"""The reader process for PDF, DOCX, XLSX and PPTX files (spec 023, technical spec 2.5).

A file from outside is opened in a separate short-lived process, so that a file made to
overload the Mac costs one process that is killed at the deadline. The child cannot write a file
(`RLIMIT_FSIZE = 0`), leaves no core file and gets an empty environment and no standard error.
On Windows the child limits itself with a job object instead (spec 036, `windows_job`).

Entry: `python -I -B -m tg_reader.attachment_child`. Standard input holds one header line
(`<kind> <start>`) and then the file bytes; standard output gets one line of JSON:
`{"ok": true, "total": N, "pages": N or null, "text": "..."}` (the part of the text from
`start`, at most one window) or `{"ok": false, "why": "no_text" | "password" | "damaged" |
"too_big" | "no_limits"}`. The parent side is `run_in_child`.

To search a file (spec 052) the header is `search <kind> <words>`, the words as a JSON list
without spaces, and the answer holds `"passages": [[position, "text"], ...]` in place of
`"text"`. Plain text is searched here too, so that a slow search can be stopped. The parent
side is `search_in_child`. With `searchany <kind> <words>` (spec 072) one word is enough, and the
answer also holds `"found": [n, ...]`, the positions of the words that are there.

To show pages of a PDF (spec 066) the header is `draw <bytes> <pages>`, the bytes the pictures
may take together and the page numbers as a JSON list without spaces. The answer is
`{"ok": true, "total": N}` and then one line per page as soon as it is drawn, so a finished page
stays when a later one fails or the time runs out. When the child dies or is stopped, the page it
was at gets that reason and a new child draws the pages after it, within the time left. The
parent side is `draw_in_child`; it
watches the memory of the child on macOS and Linux, which set no limit of their own.

To show stills of a video (spec 078) the header is `stills <bytes> <times>`, the times a JSON
list of whole seconds or `null` for stills spread over the video. The answer is
`{"ok": true, "length": seconds, "count": n}` and then one line per still; the same limits and
memory watch as for `draw`. The parent side is `stills_in_child`.
"""

import asyncio
import base64
import binascii
import contextlib
import functools
import importlib
import json
import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, cast

from tg_reader import (
    attachment_extract,
    attachments,
    pictures,
    platforms,
    text_match,
    video,
    windows_job,
)

CPU_SECONDS = 35
MEMORY_BYTES = 1024 * 1024 * 1024  # the job limit on Windows
MAX_ANSWER = 1024 * 1024  # bytes of the answer line the parent accepts
BAD_END = "attachment reader ended without an answer"
DRAW_MEMORY = MEMORY_BYTES  # drawing: the child is killed above this on macOS and Linux
WATCH_EVERY = 0.02  # seconds between two looks at the memory
MAX_PAGES_STATED = 10_000_000  # more pages than a file of 20 MB can hold
# The failures a drawing child can name before its first page; any other word is a bad end.
_DRAW_WHY = ("password", "damaged", "too_big", "no_limits", "unsupported")
_STILL_WHY = ("codec", "no_video", "huge", "damaged")  # of a video that is not read
_NO_PICTURE = ("after_end", "not_drawn", "too_large", "shared")


class Unsupported(Exception):
    """The package that draws pages is not installed on this system (old macOS)."""


type PageResult = Literal[
    "shown", "after_end", "not_drawn", "too_large", "shared", "time", "untried"
]


@dataclass(frozen=True)
class DrawnPage:
    """One asked page: `picture` only when `result` is "shown". `reduced`: smaller than 1,600
    pixels, because the pictures of the answer share one limit ("shared") or because the page
    is too large at full size ("large"). "untried": the time ran out before the page."""

    number: int
    result: PageResult
    picture: pictures.Cleaned | None = None
    reduced: Literal["shared", "large"] | None = None


@dataclass(frozen=True)
class Drawn:
    total: int  # pages of the file
    pages: tuple[DrawnPage, ...]  # one per asked page, in the order asked


_log = logging.getLogger(__name__)

_WHY: tuple[tuple[type[Exception], str], ...] = (
    (attachment_extract.NoText, "no_text"),
    (attachment_extract.PasswordProtected, "password"),
    (attachment_extract.Damaged, "damaged"),
    (attachment_extract.TooBigOpened, "too_big"),
    (Unsupported, "unsupported"),
)
_RAISE: dict[str, type[Exception]] = {
    "no_text": attachment_extract.NoText,
    "password": attachment_extract.PasswordProtected,
    "damaged": attachment_extract.Damaged,
    "too_big": attachment_extract.TooBigOpened,
    "no_limits": attachment_extract.NoLimits,  # Windows: written by `main`, before any read
    "unsupported": Unsupported,
}


# --- the child -------------------------------------------------------------------------------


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


def _failure(error: Exception) -> dict[str, object]:
    why = next((name for kind_, name in _WHY if isinstance(error, kind_)), "damaged")
    return {"ok": False, "why": why}


def _answer(kind: str, data: bytes, start: int) -> dict[str, object]:
    try:
        if kind not in ("pdf", "docx", "xlsx", "pptx"):
            raise attachment_extract.Damaged
        extracted = attachment_extract.extract(cast(attachments.Kind, kind), data, start)
    except Exception as exc:  # noqa: BLE001 - any failure of a foreign file is that file's
        return _failure(exc)
    text, total = extracted.text, extracted.total
    if total is None:  # the whole text; XLSX and PPTX come already cut to the window
        window = attachments.take_window(text, start)
        text, total = window.shown if window else "", len(text)
    empty = [list(part) for part in extracted.empty]
    answer: dict[str, object] = {
        "ok": True,
        "total": total,
        "pages": extracted.pages,
        "text": text,
    }
    if empty:
        answer |= {"empty": empty, "empty_more": extracted.empty_more}
    return answer


def _search_answer(
    kind: str, data: bytes, words: tuple[str, ...], any_word: bool = False
) -> dict[str, object]:
    try:
        if kind not in ("pdf", "docx", "xlsx", "pptx", "text"):
            raise attachment_extract.Damaged
        extracted = attachment_extract.extract(
            cast(attachments.Kind, kind), data, window=text_match.MAX_SEARCHED
        )
        more: dict[str, object] = {}
        if any_word:
            there, passages = text_match.find_any(extracted.text, words, extracted.marks)
            more["found"] = [words.index(word) for word in there]
        else:
            passages = text_match.find(extracted.text, words, extracted.marks)
    except Exception as exc:  # noqa: BLE001 - as in `_answer`
        return _failure(exc)
    total = len(extracted.text) if extracted.total is None else extracted.total
    found = [[passage.position, passage.text] for passage in passages]
    return {"ok": True, "total": total, "pages": extracted.pages, "passages": found} | more


def _header_words(text: str, any_word: bool) -> tuple[str, ...]:
    words = json.loads(text)
    if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
        raise ValueError
    return text_match.parse_words(" ".join(words), any_word)


def _emit(answer: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(answer) + "\n")
    sys.stdout.flush()


def _draw(header: list[str], data: bytes) -> None:
    try:
        budget, numbers = int(header[1]), tuple(int(n) for n in json.loads(header[2]))
        try:
            from tg_reader import attachment_draw  # here: only the child loads PDFium
        except ImportError as exc:
            raise Unsupported from exc
        attachment_draw.draw(data, budget, numbers, _emit)
    except MemoryError:  # only here: the text and search answers stay as they were
        _emit({"ok": False, "why": "too_big"})
    except Exception as exc:  # noqa: BLE001 - as in `_answer`
        _emit(_failure(exc))


def _stills(header: list[str], data: bytes) -> None:
    try:
        budget, times = int(header[1]), json.loads(header[2])
        chosen = None if times is None else tuple(float(n) for n in times)
        try:
            from tg_reader import video_stills  # here: only the child loads FFmpeg

            importlib.import_module("av")
        except ImportError as exc:
            raise Unsupported from exc
        video_stills.draw(data, budget, chosen, _emit)
    except video.NotRead as exc:
        _emit({"ok": False, "why": exc.why})
    except MemoryError:
        _emit({"ok": False, "why": "too_big"})
    except Exception as exc:  # noqa: BLE001 - as in `_answer`
        _emit(_failure(exc))


def main() -> None:
    try:
        set_limits()
    except windows_job.NoLimits:  # before the first read: the file is not opened
        sys.stdout.write(json.dumps({"ok": False, "why": "no_limits"}) + "\n")
        sys.stdout.flush()
        return
    header = sys.stdin.buffer.readline().decode("ascii", "replace").split()
    data = sys.stdin.buffer.read()
    if header[:1] == ["draw"]:
        _draw(header, data)
        return
    if header[:1] == ["stills"]:
        _stills(header, data)
        return
    answer: dict[str, object]
    try:
        if header[:1] in (["search"], ["searchany"]):
            any_word = header[0] == "searchany"
            answer = _search_answer(header[1], data, _header_words(header[2], any_word), any_word)
        else:
            kind, start = header[0], int(header[1])
            answer = _answer(kind, data, max(start, 1))
    except (IndexError, ValueError):
        answer = {"ok": False, "why": "damaged"}
    _emit(answer)


# --- the parent ------------------------------------------------------------------------------


def _argv() -> list[str]:
    return [sys.executable, "-I", "-B", "-m", "tg_reader.attachment_child"]


def _environment() -> dict[str, str]:
    """Nothing of ours. Windows needs `SYSTEMROOT` to start a program."""
    if platforms.system() == "windows":
        return {"SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows")}
    return {}


def _is_count(value: object) -> bool:
    return type(value) is int and 0 <= value <= attachments.MAX_EXPANDED_BYTES


def _answer_of(line: bytes) -> dict[str, object]:
    """The answer line of a good read, or the exception of the failure it names. Anything
    else is a bad end (`ValueError`)."""
    answer = json.loads(line)
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        raise ValueError
    if not answer["ok"]:
        raise _RAISE[answer["why"]]
    if not _is_count(answer["total"]):
        raise ValueError
    if answer["pages"] is not None and not _is_count(answer["pages"]):
        raise ValueError
    return answer


def _parse(line: bytes) -> attachment_extract.Extracted:
    answer = _answer_of(line)
    text = answer["text"]
    if not isinstance(text, str):
        raise ValueError
    pages = cast("int | None", answer["pages"])
    empty, more = _empty_pages(answer.get("empty", []), answer.get("empty_more", 0), pages)
    return attachment_extract.Extracted(
        text, pages, cast(int, answer["total"]), empty=empty, empty_more=more
    )


def _empty_pages(
    value: object, more: object, pages: int | None
) -> tuple[tuple[tuple[int, int], ...], int]:
    """The ranges of pages with no text: in order, inside the file and not too many."""
    if not isinstance(value, list) or len(value) > attachment_extract.MAX_EMPTY_RANGES:
        raise ValueError
    ranges: list[tuple[int, int]] = []
    last = 0
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError
        first, end = item
        if type(first) is not int or type(end) is not int or pages is None:
            raise ValueError
        if not last < first <= end <= pages:
            raise ValueError
        ranges.append((first, end))
        last = end
    if type(more) is not int or not 0 <= more <= (pages or 0):
        raise ValueError
    return tuple(ranges), more


def _found_words(value: object, count: int, hit: bool) -> tuple[int, ...]:
    """The positions of the found words: in order, inside the list of `count` words, and some
    exactly when there is a passage."""
    if not isinstance(value, list) or bool(value) is not hit:
        raise ValueError
    last = -1
    for item in value:
        if type(item) is not int or not last < item < count:
            raise ValueError
        last = item
    return tuple(value)


def _parse_search(line: bytes, any_of: int = 0) -> attachment_extract.Searched:
    """The child read a file of a stranger: its answer is checked against the bounds of a good
    one, and the text is cleaned as file text is."""
    answer = _answer_of(line)
    found = answer["passages"]
    if not isinstance(found, list) or len(found) > text_match.MAX_PASSAGES:
        raise ValueError
    end = min(cast(int, answer["total"]), text_match.MAX_SEARCHED)
    passages = []
    for item in found:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError
        position, text = item
        if type(position) is not int or not isinstance(text, str):
            raise ValueError
        if not 0 < len(text) <= text_match.MAX_PASSAGE_CHARS:
            raise ValueError
        if not 1 <= position <= end - len(text) + 1:
            raise ValueError
        passages.append(text_match.Passage(position, attachments.normalize_text(text)))
    words = _found_words(answer["found"], any_of, bool(passages)) if any_of else ()
    return attachment_extract.Searched(
        tuple(passages), cast(int, answer["total"]), cast("int | None", answer["pages"]), words
    )


async def _feed(stdin: asyncio.StreamWriter, payload: bytes) -> None:
    try:
        stdin.write(payload)
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # the child ended before it read everything; its end tells the rest
    finally:
        stdin.close()


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL and wait, within `STOP_TOLERANCE`; a child already gone is only reaped."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await asyncio.wait_for(proc.wait(), attachments.STOP_TOLERANCE)


async def _run[T](header: str, data: bytes, remaining: float, parse: Callable[[bytes], T]) -> T:
    """One child for one file: `header` and `data` go in, its answer line goes to `parse`."""
    proc = await asyncio.create_subprocess_exec(
        *_argv(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_environment(),
        limit=MAX_ANSWER,
    )
    assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE was asked
    feeder = asyncio.create_task(_feed(proc.stdin, header.encode("ascii") + b"\n" + data))
    try:
        async with asyncio.timeout(remaining):
            try:
                line = await proc.stdout.readline()
            except ValueError:  # an answer line over the cap
                line = b""
            await proc.wait()
    finally:
        feeder.cancel()
        await _stop(proc)
    try:
        if proc.returncode != 0 or not line:
            raise ValueError
        return parse(line)
    except (ValueError, KeyError):
        _log.warning(BAD_END)
        raise attachment_extract.Damaged from None


async def run_in_child(
    kind: attachments.Kind, data: bytes, start: int, remaining: float
) -> attachment_extract.Extracted:
    """The text of a PDF, DOCX, XLSX or PPTX, read in a child process within `remaining` seconds.

    `Extracted.text` is the part from `start` (at most one window) and `total` the length of
    the whole text. The four failures of a file, and `NoLimits` when the child could not limit
    itself, come as their exceptions from `attachment_extract`; a child that ends without a
    valid answer is `Damaged`, with one fixed warning. On a deadline the child is killed and
    awaited, and `TimeoutError` is raised (the service shows the time notice); on a cancel it
    is killed too. A failure to start the process (`OSError`) is not caught: it is not the
    file's fault.
    """
    return await _run(f"{kind} {start}", data, remaining, _parse)


async def search_in_child(
    kind: attachments.Kind,
    data: bytes,
    words: tuple[str, ...],
    remaining: float,
    *,
    any_word: bool = False,
) -> attachment_extract.Searched:
    """The passages of one file that hold `words` (from `text_match.parse_words`), found in a
    child process within `remaining` seconds. Failures and the deadline as in `run_in_child`.
    `any_word`: one of the words is enough, and `found` names those that are there."""
    verb = "searchany" if any_word else "search"
    header = f"{verb} {kind} {json.dumps(list(words), separators=(',', ':'))}"
    parse = functools.partial(_parse_search, any_of=len(words) if any_word else 0)
    return await _run(header, data, remaining, parse)


# --- the parent: pages as pictures (spec 066) -----------------------------------------------------


def _parse_head(line: bytes) -> int:
    """The number of pages of the file, or the exception of the failure the line names."""
    answer = json.loads(line)
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        raise ValueError
    if not answer["ok"]:
        why = answer.get("why")
        if why not in _DRAW_WHY:
            raise ValueError
        raise _RAISE[why]
    total = answer.get("total")
    if type(total) is not int or not 0 <= total <= MAX_PAGES_STATED:
        raise ValueError
    return total


def _parse_page(line: bytes, number: int, total: int, left: int) -> DrawnPage:
    """The line of page `number`: exact form, and a picture that is a JPEG of at most 1,600
    pixels on a side and `left` bytes, cleaned by the parser of `pictures`."""
    answer = json.loads(line)
    if not isinstance(answer, dict) or type(answer.get("page")) is not int:
        raise ValueError
    result = answer.get("result")
    if answer["page"] != number or (result == "after_end") != (number > total):
        raise ValueError
    if result in ("after_end", "not_drawn", "too_large", "shared") and len(answer) == 2:
        return DrawnPage(number, cast(PageResult, result))
    if result != "shown" or set(answer) != {"page", "result", "jpeg", "reduced"}:
        raise ValueError
    encoded, reduced = answer["jpeg"], answer["reduced"]
    if not isinstance(encoded, str) or reduced not in (None, "shared", "large"):
        raise ValueError
    try:
        picture = pictures.clean(base64.b64decode(encoded, validate=True))
    except (binascii.Error, pictures.BadStructure) as exc:
        raise ValueError from exc
    if (
        picture.mime != "image/jpeg"
        or max(picture.width, picture.height) > pictures.MAX_PHOTO_SIDE
        or len(picture.data) > left
    ):
        raise ValueError
    return DrawnPage(number, "shown", picture, cast('Literal["shared", "large"] | None', reduced))


class _Watch:
    """The parent's look at the memory of the drawing child; above `DRAW_MEMORY` it is killed.
    On Windows `memory_of` gives nothing: the job of the child holds the limit."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.over = False
        self._proc = proc
        self.task = asyncio.create_task(self._look())

    async def _look(self) -> None:
        while (used := platforms.memory_of(self._proc.pid)) is not None:
            if used > DRAW_MEMORY:
                self.over = True
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
                return
            await asyncio.sleep(WATCH_EVERY)


type _Stop = Literal["time", "too_large", "not_drawn"]


async def _draw_once(
    data: bytes, numbers: tuple[int, ...], budget: int, remaining: float
) -> tuple[int | None, list[DrawnPage], _Stop | None]:
    """One child: the number of pages of the file (`None` when the child gave no first line),
    the pages it finished, and why it stopped before the last one (`None`: it did not)."""
    proc = await asyncio.create_subprocess_exec(
        *_argv(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_environment(),
        limit=MAX_ANSWER,
    )
    assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE was asked
    header = f"draw {budget} {json.dumps(list(numbers), separators=(',', ':'))}"
    feeder = asyncio.create_task(_feed(proc.stdin, header.encode("ascii") + b"\n" + data))
    watch = _Watch(proc)
    total: int | None = None
    pages: list[DrawnPage] = []
    left = budget
    late = False
    try:
        async with asyncio.timeout(remaining):
            while total is None or len(pages) < len(numbers):
                line = await proc.stdout.readline()
                if not line.endswith(b"\n"):  # the child ended
                    break
                if total is None:
                    total = _parse_head(line)
                    continue
                page = _parse_page(line, numbers[len(pages)], total, left)
                if page.picture is not None:
                    left -= len(page.picture.data)
                pages.append(page)
    except TimeoutError:
        late = True
    except (ValueError, KeyError, TypeError, RecursionError):  # also a line over the cap
        _log.warning(BAD_END)
        raise attachment_extract.Damaged from None
    finally:
        feeder.cancel()
        watch.task.cancel()
        await _stop(proc)
    if total is not None and len(pages) == len(numbers):
        return total, pages, None
    stop: _Stop = "time" if late else "too_large" if watch.over else "not_drawn"
    if stop == "not_drawn":
        _log.warning(BAD_END)
    return total, pages, stop


def _without_picture(number: int, total: int, why: PageResult) -> DrawnPage:
    return DrawnPage(number, "after_end" if number > total else why)


async def draw_in_child(
    data: bytes, numbers: tuple[int, ...], budget: int, remaining: float
) -> Drawn:
    """The pages `numbers` of a PDF as pictures of at most `budget` bytes together, drawn in a
    child process within `remaining` seconds.

    Pages that were finished stay. When a child stops early, the page it was at is "time",
    "too_large" (it needed too much memory) or "not_drawn" (it ended), and a new child draws
    the pages after it; so each page is tried once. With no time left they are "untried".
    Before the first line the failures are those of `run_in_child`, `Unsupported` and
    `TimeoutError`. A line that is not of the exact form is `Damaged`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + remaining
    total, pages, stop = await _draw_once(data, numbers, budget, remaining)
    if total is None:
        if stop == "time":
            raise TimeoutError
        if stop == "too_large":
            raise attachment_extract.TooBigOpened
        raise attachment_extract.Damaged
    while stop is not None:
        pages.append(_without_picture(numbers[len(pages)], total, stop))
        rest = numbers[len(pages) :]
        seconds = deadline - loop.time()
        if not rest:
            break
        if stop == "time" or seconds <= 0:
            pages += [_without_picture(number, total, "untried") for number in rest]
            break
        left = budget - sum(len(p.picture.data) for p in pages if p.picture is not None)
        try:
            again, more, stop = await _draw_once(data, rest, left, seconds)
        except attachment_extract.TooBigOpened:  # no memory to open the file once more
            again, more, stop = None, [], "too_large"
        if again is None and stop == "time":  # the new child did not start in time
            pages += [_without_picture(number, total, "untried") for number in rest]
            break
        if again not in (None, total):
            _log.warning(BAD_END)
            raise attachment_extract.Damaged
        pages += more
    return Drawn(total, tuple(pages))


# --- the parent: stills of a video (spec 078) -----------------------------------------------------


def _is_seconds(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value <= video.MAX_LENGTH + 60  # type: ignore[operator]


def _parse_clip(line: bytes) -> tuple[float, int]:
    """The length and the number of stills, or the exception of the failure the line names."""
    answer = json.loads(line)
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        raise ValueError
    if not answer["ok"]:
        why = answer.get("why")
        if why in _STILL_WHY:
            raise video.NotRead(why)
        if why in ("too_big", "no_limits", "unsupported"):
            raise _RAISE[why]
        raise ValueError
    length, count = answer.get("length"), answer.get("count")
    if not _is_seconds(length) or type(count) is not int or not 1 <= count <= video.MAX_STILLS:
        raise ValueError
    return float(cast(float, length)), count


def _parse_still(line: bytes, wanted: float, left: int) -> video.Still:
    """The still of the time `wanted`: exact form, and a picture that is a JPEG of at most
    `video.MAX_SIDE` pixels on a side and `left` bytes, cleaned by the parser of `pictures`."""
    answer = json.loads(line)
    if not isinstance(answer, dict) or answer.get("wanted") != wanted:
        raise ValueError
    result = answer.get("result")
    if result in _NO_PICTURE and len(answer) == 2:
        return video.Still(wanted, cast(video.Result, result))
    if result == "same" and set(answer) == {"wanted", "result", "at"}:
        if not _is_seconds(answer["at"]):
            raise ValueError
        return video.Still(wanted, "same", float(answer["at"]))
    if result != "shown" or set(answer) != {"wanted", "result", "at", "jpeg", "smaller"}:
        raise ValueError
    at, encoded, smaller = answer["at"], answer["jpeg"], answer["smaller"]
    if not _is_seconds(at) or not isinstance(encoded, str) or type(smaller) is not bool:
        raise ValueError
    try:
        picture = pictures.clean(base64.b64decode(encoded, validate=True))
    except (binascii.Error, pictures.BadStructure) as exc:
        raise ValueError from exc
    if (
        picture.mime != "image/jpeg"
        or max(picture.width, picture.height) > video.MAX_SIDE
        or len(picture.data) > left
    ):
        raise ValueError
    return video.Still(wanted, "shown", float(at), picture, smaller)


@dataclass
class _Pass:
    """What one child gave: the length and the times it was to show (`None`: no first line),
    the stills it finished, why it stopped before the last one (`None`: it did not)."""

    length: float | None
    wanted: tuple[float, ...]
    stills: list[video.Still]
    stop: _Stop | None


async def _stills_once(
    data: bytes, times: tuple[float, ...] | None, budget: int, remaining: float
) -> _Pass:
    proc = await asyncio.create_subprocess_exec(
        *_argv(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_environment(),
        limit=MAX_ANSWER,
    )
    assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE was asked
    asked = None if times is None else list(times)
    header = f"stills {budget} {json.dumps(asked, separators=(',', ':'))}"
    feeder = asyncio.create_task(_feed(proc.stdin, header.encode("ascii") + b"\n" + data))
    watch = _Watch(proc)
    length: float | None = None
    wanted: tuple[float, ...] = ()
    stills: list[video.Still] = []
    left = budget
    late = False
    try:
        async with asyncio.timeout(remaining):
            while length is None or len(stills) < len(wanted):
                line = await proc.stdout.readline()
                if not line.endswith(b"\n"):  # the child ended
                    break
                if length is None:
                    length, count = _parse_clip(line)
                    # The parent's own list: the child cannot change what was asked.
                    wanted = video.default_times(length) if times is None else times
                    if count != len(wanted):
                        raise ValueError
                    continue
                still = _parse_still(line, wanted[len(stills)], left)
                if still.picture is not None:
                    left -= len(still.picture.data)
                stills.append(still)
    except TimeoutError:
        late = True
    except (ValueError, KeyError, TypeError, RecursionError):  # also a line over the cap
        _log.warning(BAD_END)
        raise video.NotRead("damaged") from None
    finally:
        feeder.cancel()
        watch.task.cancel()
        await _stop(proc)
    if length is not None and len(stills) == len(wanted):
        return _Pass(length, wanted, stills, None)
    stop: _Stop = "time" if late else "too_large" if watch.over else "not_drawn"
    if stop == "not_drawn":
        _log.warning(BAD_END)
    return _Pass(length, wanted, stills, stop)


def _without_still(second: float, length: float, why: video.Result) -> video.Still:
    return video.Still(second, "after_end" if length and second > length + 0.5 else why)


def _not_again(stills: list[video.Still], more: list[video.Still]) -> list[video.Still]:
    """`more` of a new child, which does not know what the children before it have shown."""
    seen = [s.at for s in stills if s.picture is not None and s.at is not None]
    return [
        video.Still(s.wanted, "same", s.at)
        if s.picture is not None and any(abs(cast(float, s.at) - at) < 0.001 for at in seen)
        else s
        for s in more
    ]


async def stills_in_child(
    data: bytes, times: tuple[int, ...] | None, budget: int, remaining: float
) -> video.Clip:
    """The stills of a video at `times` (`None`: spread over it), of at most `budget` bytes
    together, made in a child process within `remaining` seconds.

    Stills that were finished stay. When a child stops early, the still it was at is "time",
    "too_large" (it needed too much memory) or "not_drawn" (it ended), and a new child makes
    the stills after it; so each is tried once. With no time left they are "untried". A time
    past the end is "after_end" in every case. Before the first line the failures are
    `video.NotRead`, `TooBigOpened`, `NoLimits`, `Unsupported` and `TimeoutError`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + remaining
    first = await _stills_once(data, times, budget, remaining)
    if first.length is None:
        if first.stop == "time":
            raise TimeoutError
        if first.stop == "too_large":
            raise attachment_extract.TooBigOpened
        raise video.NotRead("damaged")
    length, wanted, stills, stop = first.length, first.wanted, first.stills, first.stop
    while stop is not None:
        stills.append(_without_still(wanted[len(stills)], length, stop))
        rest = wanted[len(stills) :]
        seconds = deadline - loop.time()
        if not rest:
            break
        if stop == "time" or seconds <= 0:
            stills += [_without_still(second, length, "untried") for second in rest]
            break
        left = budget - sum(len(s.picture.data) for s in stills if s.picture is not None)
        try:
            again = await _stills_once(data, rest, left, seconds)
        except attachment_extract.TooBigOpened:  # no memory to open the file once more
            again = _Pass(None, rest, [], "too_large")
        except video.NotRead:
            again = _Pass(None, rest, [], "not_drawn")
        if again.length is None and again.stop == "time":  # the new child did not start in time
            stills += [_without_still(second, length, "untried") for second in rest]
            break
        stills += _not_again(stills, again.stills)
        stop = again.stop
    return video.Clip(length, tuple(stills))


if __name__ == "__main__":
    main()
