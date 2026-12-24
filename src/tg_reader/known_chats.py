"""The record of known chats (spec 015, tech spec 2.3 and 2.4). Standard library only.

The reader writes `known-chats.json` once (the chat numbers of the review day) and never
rewrites it. Nothing here logs a chat number or file content.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
import time
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from tg_reader import platforms

log = logging.getLogger(__name__)

VERSION = 1
MAX_BYTES = 5 * 1024 * 1024
TMP_PREFIX = "known-chats.json.tmp."
STALE_SECONDS = 60
_KEYS = frozenset({"version", "account", "review_day", "chats"})
_DAY_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")

REASON_UNREADABLE = "the file cannot be read"
REASON_EMPTY = "the file is empty"
REASON_INVALID = "the file is not valid"
REASON_VERSION = "the file has a version this reader does not know"
REASON_OTHER_ACCOUNT = "it belongs to another Telegram account"
REASON_ACCOUNT_UNKNOWN = "the account is unknown"
REASON_NOT_SAVED = "it cannot be saved"


@dataclass(frozen=True, slots=True)
class Record:
    chats: frozenset[int]
    review_day: datetime  # UTC


@dataclass(frozen=True, slots=True)
class RecordProblem:
    reason: str


@dataclass(frozen=True, slots=True)
class Missing:
    """No record yet: the caller seeds."""


MISSING = Missing()


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse(data: bytes, account: int) -> Record | RecordProblem:
    if not data:
        return RecordProblem(REASON_EMPTY)
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return RecordProblem(REASON_INVALID)
    if not isinstance(obj, dict):
        return RecordProblem(REASON_INVALID)
    version = obj.get("version")
    if not _is_int(version):
        return RecordProblem(REASON_INVALID)
    if version != VERSION:
        return RecordProblem(REASON_VERSION)
    if obj.keys() != _KEYS:
        return RecordProblem(REASON_INVALID)
    owner, day, chats = obj["account"], obj["review_day"], obj["chats"]
    if not _is_int(owner) or not isinstance(day, str) or not isinstance(chats, list):
        return RecordProblem(REASON_INVALID)
    if not _DAY_RE.fullmatch(day):
        return RecordProblem(REASON_INVALID)
    try:
        review_day = datetime.strptime(day, _DAY_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return RecordProblem(REASON_INVALID)
    if not all(_is_int(c) for c in chats):
        return RecordProblem(REASON_INVALID)
    if any(a >= b for a, b in zip(chats, chats[1:], strict=False)):  # unsorted or duplicate
        return RecordProblem(REASON_INVALID)
    if owner != account:
        return RecordProblem(REASON_OTHER_ACCOUNT)
    return Record(frozenset(chats), review_day)


def load_record(path: Path, account: int) -> Record | RecordProblem | Missing:
    """Read the record; never raises. A missing file is `MISSING`, every other fault a problem."""
    if account == 0:
        return RecordProblem(REASON_ACCOUNT_UNKNOWN)
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return MISSING
    except OSError:
        return RecordProblem(REASON_UNREADABLE)
    if len(data) > MAX_BYTES:
        return RecordProblem(REASON_INVALID)
    return _parse(data, account)


def _payload(account: int, chat_ids: set[int] | frozenset[int] | list[int], now: datetime) -> bytes:
    body = {
        "version": VERSION,
        "account": account,
        "review_day": now.astimezone(UTC).strftime(_DAY_FORMAT),
        "chats": sorted(set(chat_ids)),
    }
    return json.dumps(body).encode("utf-8")


def _fsync_folder(folder: Path) -> None:
    if platforms.system() == "windows":  # a folder cannot be opened there
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_stale(folder: Path) -> None:
    cutoff = time.time() - STALE_SECONDS
    for leftover in folder.glob(TMP_PREFIX + "*"):
        with contextlib.suppress(OSError):
            if leftover.stat().st_mtime < cutoff:
                leftover.unlink()


def _write_once(path: Path, payload: bytes) -> None:
    """Tech spec 2.4 steps 2 and 3. A lost race (`FileExistsError`) is not an error."""
    folder = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=TMP_PREFIX, dir=folder)
    tmp = Path(tmp_name)
    try:
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        with contextlib.suppress(FileExistsError):  # a lost race: the winner's file is read back
            os.link(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
    _fsync_folder(folder)
    _remove_stale(folder)


_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _locks.get(loop)
    if lock is None:
        lock = _locks[loop] = asyncio.Lock()
    return lock


async def ensure_record(
    path: Path,
    account: int,
    chat_ids: set[int] | frozenset[int] | list[int],
    now: datetime,
) -> Record | RecordProblem:
    """Seed the record once if it is missing, then return what the final file says.

    An existing file is never rewritten. With an unknown account (0) nothing is written.
    """
    first = load_record(path, account)
    if not isinstance(first, Missing):
        return first
    async with _lock():
        again = load_record(path, account)  # a competing call in this process may have seeded
        if isinstance(again, Missing):
            try:
                _write_once(path, _payload(account, chat_ids, now))
            except OSError:
                log.warning("the record of known chats could not be saved")
                return RecordProblem(REASON_NOT_SAVED)
            again = load_record(path, account)
        if isinstance(again, Missing):  # cannot happen after a successful link; fail closed
            return RecordProblem(REASON_NOT_SAVED)
        return again
