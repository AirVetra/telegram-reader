"""The local call log: one line per tool call, in a private folder of the user.

Standard library and the package's own error classes. A line holds the time, the tool name, the
chat number, a count and the outcome; never message text or a name (technical spec 2.2). The
folder is an argument, no variable and no setting moves it: `None` is resolved by the callers
through `default_folder()` read as a module attribute, so a test patch reaches every caller.
"""

import contextlib
import contextvars
import datetime
import errno
import logging
import os
import re
import stat
import time
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from tg_reader import errors, platforms
from tg_reader.secrets_store import NotARealSignIn, UnsafeKeyringBackend

LOG_NAME = "calls.log"
LOCK_NAME = "calls.lock"
TMP_NAME = "calls.log.tmp"
FAILED_NAME = "calls.failed"  # present while the last write failed (technical spec 2.7)
# What `uninstall` deletes as the log (spec 068); `LOCK_NAME` is a service file.
FILE_NAMES = (LOG_NAME, TMP_NAME, FAILED_NAME)
CLEAN_UP_EVERY = datetime.timedelta(hours=24)
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
# How long a writer tries for the lock. A writer that waits can miss every short gap of one that
# writes again at once, so on a slow machine 0.2 s lost a line (specs 020 and 036).
LOCK_WAIT_SECONDS = 2.0
LOCK_STEP_SECONDS = 0.01
REPLACE_WAIT_SECONDS = 0.2  # Windows: another program has the log open

# One line of the log (technical spec 2.2). The log command and the clean-up use it too.
LINE_PATTERN = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| ([a-z_]+) \| (-?\d+|all|-) \| (\d+) "
    r"\| (ok|refused|error)$"
)
ACTION_PATTERN = re.compile(r"^[a-z_]+$")
# The word for a failure that has no `errno` (for example "the log folder is not a real folder").
NO_ERRNO_NAME = "UNKNOWN"
LOCK_BUSY_NAME = "ELOCKED"

_log = logging.getLogger(__name__)


def default_folder() -> Path:
    """The system's place for per-user logs (`platforms.log_folder`)."""
    return platforms.log_folder()


def state(folder: Path) -> Literal["ok", "not writable"]:
    """What `tg-reader status` says about the log (technical spec 2.7). Never opens `calls.log`:
    the marker `calls.failed` is the main signal, then what `os.access` says about the file, the
    folder or, when there is no folder yet, the nearest folder above it that exists (a write
    makes the ones between). Also "ok" before the first line."""
    if os.path.lexists(folder / FAILED_NAME):
        return "not writable"
    path = folder / LOG_NAME
    if os.path.lexists(path):
        return "ok" if os.access(path, os.W_OK) else "not writable"
    place = folder
    while not os.path.lexists(place) and place != place.parent:
        place = place.parent
    return "ok" if os.path.isdir(place) and os.access(place, os.W_OK | os.X_OK) else "not writable"


def _replace(tmp: Path, path: Path) -> None:
    """`os.replace`, tried again on Windows while another process has the log open."""
    deadline = time.monotonic() + REPLACE_WAIT_SECONDS
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if platforms.system() != "windows" or time.monotonic() >= deadline:
                raise
            time.sleep(LOCK_STEP_SECONDS)


def _local_now() -> datetime.datetime:
    return datetime.datetime.now()


class Outcome(StrEnum):
    OK = "ok"
    REFUSED = "refused"
    ERROR = "error"


@dataclass(slots=True)
class CallNote:
    """What a tool call tells the one writer (technical spec 2.3, 2.5): the chat number once the
    chat is found, how many results the answer shows, and the class of the expected error."""

    chat: int | None = None
    shown: int = 0
    error: type[BaseException] | None = None


# The note of the call that is running; set by the server's `call_tool`, read by the tool bodies.
current_note: contextvars.ContextVar[CallNote | None] = contextvars.ContextVar(
    "call_note", default=None
)

# Where each TgError class goes (technical spec 2.5). A test requires every subclass in one set.
REFUSED: frozenset[type[BaseException]] = frozenset(
    {
        errors.ChatExcluded,
        errors.ChatNotOpen,
        errors.ChatNotFound,
        errors.InvalidInput,
        errors.SenderNotFound,
        errors.SenderNotPerson,
        errors.SenderHidden,
        errors.SenderNotOpen,
        errors.PaidSearchRefused,
        errors.NextPartExpired,
        errors.MessageNotFound,
        errors.NotAReply,
        errors.NoCommentSection,
        errors.CommentsRefused,
        errors.CommentsHidden,
        errors.TagsNeedPremium,
        errors.NoTopics,
        errors.NoSuchTopic,
        errors.NoTopicName,
        errors.NoTopicNameInFirst,
        errors.TopicNameNotUnique,
        errors.TopicExcluded,
        errors.NotMember,
        errors.ChatFactsRefused,  # spec 062
        errors.ScheduledNeedsAdmin,  # spec 062
        errors.NoMoreAfter,
        errors.NotAPoll,
        errors.ChannelPoll,
        errors.AnonymousPoll,
        errors.NoVotesYet,
        errors.NotVoted,
        errors.ReactionsNotMember,
        errors.VoiceUnavailable,  # spec 044
    }
)
ERROR: frozenset[type[BaseException]] = frozenset(
    {
        errors.TgError,
        errors.AnotherCallRunning,  # spec 063
        errors.NotSignedIn,
        errors.SignInInvalid,
        errors.SignInNotRecognised,
        errors.SignInRefused,
        errors.SessionEnded,
        errors.StoredSessionDamaged,
        errors.Offline,
        errors.NotAnswering,
        errors.Unanswered,
        errors.FloodWait,
        errors.LongWait,
        errors.FoldersUnreadable,
        errors.UpgradeCheckFailed,  # spec 055
        errors.TopicsUnchecked,
        errors.ContentRefused,  # spec 042
        errors.ExclusionListProblem,
        errors.ExclusionListMissing,
        errors.OpenedListMissing,
        errors.OpenedListProblem,
        errors.RecordProblem,
        errors.ApiKeysRejected,
        errors.NoSafeStore,
        errors.StoreLocked,
        errors.StoreUnreadable,
        UnsafeKeyringBackend,  # a TgError of secrets_store: a reader problem, so an error
    }
)
# Sign-in and terminal only; if one ever reaches the server it counts as an error.
NOT_ON_SERVER: frozenset[type[BaseException]] = frozenset(
    {
        errors.NotInTerminal,
        errors.SignInLimited,
        errors.PhoneRejected,
        errors.PhoneUnregistered,
        errors.CodeWrong,
        errors.CodeExpired,
        errors.PasswordWrong,
        errors.KeychainSaveFailed,
        errors.SignInLost,
        errors.SignInCopyLeft,
        errors.SignInUnchecked,
        errors.QrExpired,
        errors.QrTimeout,
        NotARealSignIn,  # only a save refuses with it, and the server never saves
    }
)


def outcome_for(error_class: type[BaseException] | None) -> Outcome:
    """The outcome word for an expected error: found by `issubclass`, most specific class first
    (so `LongWait` is a `FloodWait`). Anything not in `REFUSED` is an error."""
    if error_class is None:
        return Outcome.ERROR
    for known in error_class.__mro__:
        if known in REFUSED:
            return Outcome.REFUSED
        if known in ERROR or known in NOT_ON_SERVER:
            return Outcome.ERROR
    return Outcome.ERROR


@dataclass(frozen=True, slots=True)
class Line:
    time: datetime.datetime
    action: str
    chat: int | Literal["all", "-"]
    count: int
    outcome: Outcome

    def render(self) -> str:
        """The only way from a `Line` to text (no newline)."""
        stamp = self.time.strftime(TIME_FORMAT)
        return f"{stamp} | {self.action} | {self.chat} | {self.count} | {self.outcome.value}"


@dataclass(frozen=True, slots=True)
class LogLines:
    """What `CallLog.lines` read: the lines that fit, and how many lines were not understood."""

    lines: tuple[Line, ...]
    not_understood: int


def parse(text: str) -> Line | None:
    """The `Line` for one line of the file, or None when it does not match the grammar."""
    found = LINE_PATTERN.match(text)
    if found is None:
        return None
    stamp, action, chat, count, outcome = found.groups()
    try:
        when = datetime.datetime.strptime(stamp, TIME_FORMAT)
    except ValueError:
        return None
    place: int | Literal["all", "-"]
    match chat:
        case "all" | "-":
            place = chat
        case _:
            place = int(chat)
    return Line(when, action, place, int(count), Outcome(outcome))


class CallLog:
    """Appends lines to `calls.log` in `folder`. `actions` are the registered tool names."""

    def __init__(
        self,
        folder: Path,
        now: Callable[[], datetime.datetime] = _local_now,
        max_bytes: int = 5_242_880,
        keep_days: int = 90,
        *,
        actions: Collection[str],
    ) -> None:
        self._folder = folder
        self._now = now
        self._max_bytes = max_bytes
        self._keep_days = keep_days
        self._actions = frozenset(actions)
        self._last_clean_up = now()  # the start counts: the server cleans up once when it builds

    def write(self, line: Line) -> None:
        """Append one line. Raises ValueError for an unknown action (nothing is written). Any
        `OSError` (the lock timeout included) is a failed write: it never leaves this method
        (technical spec 2.7)."""
        if line.action not in self._actions or ACTION_PATTERN.match(line.action) is None:
            raise ValueError("action is not a registered tool name")
        data = (line.render() + "\n").encode("utf-8")
        try:
            with self._locked():
                path = self._folder / LOG_NAME
                try:
                    size = path.lstat().st_size
                except FileNotFoundError:
                    size = 0
                due = self._now() - self._last_clean_up >= CLEAN_UP_EVERY
                if due or size + len(data) > self._max_bytes:
                    try:
                        self._clean_up_locked(len(data))
                    except PermissionError:
                        if platforms.system() != "windows":
                            raise
                        # Another program has the log open, so it cannot be replaced. The line
                        # is still added; a log that is read-only fails at the open below.
                        _log.warning("Call log not cleaned up: %s", errno.errorcode[errno.EACCES])
                flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
                fd = platforms.open_file(path, flags, 0o600)
                try:
                    os.write(fd, data)
                finally:
                    os.close(fd)
        except OSError as exc:
            self._failed(exc)
            return
        self._drop_failed_flag()  # after any good line, whatever caused the earlier failure

    def clean_up(self) -> None:
        """Drop lines that are not in the grammar or are older than `keep_days`, then the oldest
        lines until the file fits `max_bytes`. An `OSError` is a failed write, as in `write`."""
        try:
            with self._locked():
                self._clean_up_locked(0)
        except OSError as exc:
            self._failed(exc)

    def _failed(self, exc: OSError) -> None:
        """One warning with the `errno` name only (never the path or the line), then the marker."""
        if isinstance(exc, TimeoutError):
            name = LOCK_BUSY_NAME
        else:
            name = errno.errorcode.get(exc.errno or 0, NO_ERRNO_NAME)
        _log.warning("Call log not writable: %s", name)
        with contextlib.suppress(OSError):  # the warning is already written
            fd = platforms.open_file(self._folder / FAILED_NAME, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)

    def _drop_failed_flag(self) -> None:
        with contextlib.suppress(OSError):
            (self._folder / FAILED_NAME).unlink(missing_ok=True)

    def _clean_up_locked(self, waiting: int) -> None:
        """The clean-up; the caller holds the lock. `waiting` is the size of the line about to be
        appended, which must fit too."""
        self._last_clean_up = self._now()
        path = self._folder / LOG_NAME
        if os.path.lexists(path) and not os.access(path, os.W_OK):
            # `os.replace` would make a file the owner made read-only writable again (2.6).
            raise PermissionError(errno.EACCES, "the call log is read-only")
        try:
            fd = platforms.open_file(path, os.O_RDONLY)
        except FileNotFoundError:
            return
        with os.fdopen(fd, encoding="utf-8", errors="replace") as handle:
            raw = handle.read().splitlines()
        limit = self._now() - datetime.timedelta(days=self._keep_days)
        kept: list[bytes] = []
        for text in raw:
            parsed = parse(text)
            if parsed is not None and parsed.time >= limit:  # a future-dated line is kept
                kept.append((text + "\n").encode("utf-8"))
        total = sum(len(entry) for entry in kept)
        first = 0
        while first < len(kept) and total + waiting > self._max_bytes:
            total -= len(kept[first])
            first += 1
        tmp = self._folder / TMP_NAME
        tmp.unlink(missing_ok=True)  # left by a crash
        tmp_fd = platforms.open_file(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(tmp_fd, b"".join(kept[first:]))
            os.fsync(tmp_fd)
        finally:
            os.close(tmp_fd)
        _replace(tmp, path)
        path.chmod(0o600)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self._prepare_folder()
        lock_fd = platforms.open_file(self._folder / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            self._lock(lock_fd)
            try:
                yield
            finally:
                platforms.unlock(lock_fd)
        finally:
            os.close(lock_fd)

    def lines(self, days: int) -> LogLines:
        """The lines of the last `days` days (not older than now() minus `days`), and the count of
        lines that do not match the grammar. Reads without the lock; a missing file is empty."""
        limit = self._now() - datetime.timedelta(days=days)
        try:
            fd = platforms.open_file(self._folder / LOG_NAME, os.O_RDONLY)
        except FileNotFoundError:
            return LogLines((), 0)
        with os.fdopen(fd, encoding="utf-8", errors="replace") as handle:
            raw = handle.read().splitlines()
        kept: list[Line] = []
        unknown = 0
        for text in raw:
            if not text:
                continue
            parsed = parse(text)
            if parsed is None:
                unknown += 1
            elif parsed.time >= limit:
                kept.append(parsed)
        return LogLines(tuple(kept), unknown)

    def _prepare_folder(self) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        if not stat.S_ISDIR(self._folder.lstat().st_mode):  # a symlink is not a directory here
            raise OSError("the log folder is not a real folder")
        self._folder.chmod(0o700)

    @staticmethod
    def _lock(fd: int) -> None:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while not platforms.try_lock(fd):
            if time.monotonic() >= deadline:
                raise TimeoutError("the call log lock is busy")
            time.sleep(LOCK_STEP_SECONDS)
