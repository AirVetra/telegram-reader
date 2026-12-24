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
"""

import asyncio
import contextlib
import json
import logging
import os
import sys
from typing import cast

from tg_reader import attachment_extract, attachments, platforms, windows_job

CPU_SECONDS = 35
MEMORY_BYTES = 1024 * 1024 * 1024  # the job limit on Windows
MAX_ANSWER = 1024 * 1024  # bytes of the answer line the parent accepts
BAD_END = "attachment reader ended without an answer"

_log = logging.getLogger(__name__)

_WHY: tuple[tuple[type[Exception], str], ...] = (
    (attachment_extract.NoText, "no_text"),
    (attachment_extract.PasswordProtected, "password"),
    (attachment_extract.Damaged, "damaged"),
    (attachment_extract.TooBigOpened, "too_big"),
)
_RAISE: dict[str, type[Exception]] = {
    "no_text": attachment_extract.NoText,
    "password": attachment_extract.PasswordProtected,
    "damaged": attachment_extract.Damaged,
    "too_big": attachment_extract.TooBigOpened,
    "no_limits": attachment_extract.NoLimits,  # Windows: written by `main`, before any read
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


def _answer(kind: str, data: bytes, start: int) -> dict[str, object]:
    try:
        if kind not in ("pdf", "docx", "xlsx", "pptx"):
            raise attachment_extract.Damaged
        extracted = attachment_extract.extract(cast(attachments.Kind, kind), data, start)
    except Exception as exc:  # noqa: BLE001 - any failure of a foreign file is that file's
        why = next((name for kind_, name in _WHY if isinstance(exc, kind_)), "damaged")
        return {"ok": False, "why": why}
    text, total = extracted.text, extracted.total
    if total is None:  # the whole text; XLSX and PPTX come already cut to the window
        window = attachments.take_window(text, start)
        text, total = window.shown if window else "", len(text)
    return {"ok": True, "total": total, "pages": extracted.pages, "text": text}


def main() -> None:
    try:
        set_limits()
    except windows_job.NoLimits:  # before the first read: the file is not opened
        sys.stdout.write(json.dumps({"ok": False, "why": "no_limits"}) + "\n")
        sys.stdout.flush()
        return
    header = sys.stdin.buffer.readline().decode("ascii", "replace").split()
    data = sys.stdin.buffer.read()
    try:
        kind, start = header[0], int(header[1])
    except (IndexError, ValueError):
        answer: dict[str, object] = {"ok": False, "why": "damaged"}
    else:
        answer = _answer(kind, data, max(start, 1))
    sys.stdout.write(json.dumps(answer) + "\n")
    sys.stdout.flush()


# --- the parent ------------------------------------------------------------------------------


def _argv() -> list[str]:
    return [sys.executable, "-I", "-B", "-m", "tg_reader.attachment_child"]


def _environment() -> dict[str, str]:
    """Nothing of ours. Windows needs `SYSTEMROOT` to start a program."""
    if platforms.system() == "windows":
        return {"SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows")}
    return {}


def _parse(line: bytes) -> attachment_extract.Extracted:
    """The answer line as `Extracted`, or the exception of the failure it names. Anything
    else is a bad end (`ValueError`)."""
    answer = json.loads(line)
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        raise ValueError
    if answer["ok"]:
        text, total, pages = answer["text"], answer["total"], answer["pages"]
        if not isinstance(text, str) or not isinstance(total, int):
            raise ValueError
        if pages is not None and not isinstance(pages, int):
            raise ValueError
        return attachment_extract.Extracted(text, pages, total)
    raise _RAISE[answer["why"]]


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
    proc = await asyncio.create_subprocess_exec(
        *_argv(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_environment(),
        limit=MAX_ANSWER,
    )
    assert proc.stdin is not None and proc.stdout is not None  # noqa: S101 - PIPE was asked
    feeder = asyncio.create_task(_feed(proc.stdin, f"{kind} {start}\n".encode() + data))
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
        return _parse(line)
    except (ValueError, KeyError):
        _log.warning(BAD_END)
        raise attachment_extract.Damaged from None


if __name__ == "__main__":
    main()
