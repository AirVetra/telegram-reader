"""The speech model on disk: `tg-reader voice setup | status | remove` (spec 044, technical spec
2.2) and the download that the reader runs in the background (spec 046, technical spec 2.3).
Standard library only, no Telegram client. `voice setup` and the tool `voice_model_download` are
the only places of this feature that use the network besides Telegram; `serve` never downloads by
itself.

One lock file next to the model folder, held by the one process that writes there.

The files come from the maintainer's Hugging Face repository at a fixed commit and, for the
voice detector, from the engine's GitHub release. Each has its size and SHA-256 written here.
"""

import contextlib
import errno
import hashlib
import http.client
import importlib.util
import logging
import os
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from tg_reader import errors, platforms, voice, voice_child

COMMIT = "1b9656b62082e659d631466eedad15e7fa75b2e0"
_REPO = (
    "https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
    f"/resolve/{COMMIT}/"
)
_RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"


@dataclass(frozen=True)
class ModelFile:
    name: str
    url: str
    size: int
    sha256: str


def _file(base: str, name: str, size: int, sha256: str) -> ModelFile:
    return ModelFile(name, base + name, size, sha256)


FILES: tuple[ModelFile, ...] = (
    _file(
        _REPO,
        voice.ENCODER_FILE,
        653_312_901,
        "75746d7d8c3c386eb12e4a853f97bc821c577f2635aba078777ed3466c5dfd2f",
    ),
    _file(
        _REPO,
        voice.DECODER_FILE,
        11_845_274,
        "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5",
    ),
    _file(
        _REPO,
        voice.JOINER_FILE,
        6_355_277,
        "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98",
    ),
    _file(
        _REPO,
        voice.TOKENS_FILE,
        93_939,
        "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
    ),
    _file(
        _RELEASE,
        voice.VAD_FILE,
        643_854,
        "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
    ),
)
NAMES = tuple(item.name for item in FILES)
TOTAL = sum(item.size for item in FILES)
SPARE = 100 * 1000 * 1000  # free space wanted besides the download
_OPTIONS = b"SessionConfig.session.disable_prepacking=1\n"
_CHUNK = 1024 * 1024
_PACKAGES = ("sherpa_onnx", "av", "numpy")

WRONG_FILE = "The downloaded speech model is not the expected file, so it was deleted."
UNFINISHED = "The download did not finish. Run tg-reader voice setup again."
READY = "Voice text is ready."
RUNNING = "A download is running."
LOST = "The connection was lost. Start the download again."
SERVER_REFUSED = "The server refused the download. Start the download again later."
FAILED = "The download did not finish. Start the download again."
NOT_CHECKED = (
    "The secure connection could not be checked, often because of a company proxy or an "
    "antivirus program. A new try does not help."
)
# Python from python.org on a Mac has no certificates until this file is run.
MAC_CERTIFICATES = (
    " With Python from python.org on a Mac, run Install Certificates.command in the Python "
    "folder in Applications, then try again."
)
NOT_WRITABLE = (
    "A file of the speech model cannot be written. Either the model folder does not allow "
    "writing, or another program, such as an antivirus program, holds a file: then a new try "
    "can help. The owner can see the folder with tg-reader voice status."
)
# An antivirus program on Windows can hold a new file for a moment: the rename is tried again.
_RENAME_PAUSE = 0.2  # seconds
_RENAME_TRIES = 11  # about 2 seconds in all
_sleep = time.sleep
_NO_SPACE_ERRORS = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
_PROBE_WAIT = 0.1  # seconds: another probe holds the lock for much less
_LOCK_WAIT = 0.5  # seconds: more than a probe needs

logger = logging.getLogger(__name__)

type Fetch = Callable[[str], AbstractContextManager[IO[bytes]]]
type Say = Callable[[str], object]


class _Wrong(Exception):
    """The bytes are not the pinned file."""


class _NoSpace(Exception):
    def __init__(self, need: int) -> None:
        super().__init__(need)
        self.need = need


def _space_text(need: int) -> str:
    return f"There is not enough free space: about {need // 1_000_000} MB are needed."


def _lock_path(folder: Path) -> Path:
    return folder.with_name(f"{folder.name}.lock")


def _acquire(folder: Path, wait: float, *, create: bool = True) -> int | None:
    """The open, locked lock file, or None when another download holds it. Without `create` the
    file must exist. The system frees the lock of a process that ends, so none stays behind."""
    if create:
        folder.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | (os.O_CREAT if create else 0)
    fd = platforms.open_file(_lock_path(folder), flags, 0o644)
    deadline = time.monotonic() + wait
    while not platforms.try_lock(fd):
        if time.monotonic() >= deadline:
            os.close(fd)
            return None
        time.sleep(0.02)
    return fd


def _release(fd: int) -> None:
    try:
        platforms.unlock(fd)
    finally:
        os.close(fd)


def running(folder: Path) -> bool:
    """A process, this one or another, is writing the model."""
    try:
        fd = _acquire(folder, _PROBE_WAIT, create=False)
    except OSError:  # no lock file yet
        return False
    if fd is None:
        return True
    _release(fd)
    return False


def extra_installed() -> bool:
    """The speech packages can be found; nothing is imported."""
    return all(importlib.util.find_spec(name) is not None for name in _PACKAGES)


def _size_of(path: Path) -> int | None:
    try:
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


def ready(folder: Path) -> bool:
    """Every file is there with its size, and the engine's options file. Hashes are checked by
    `setup` and `status`, not at every use."""
    try:
        options = (folder / voice.OPTIONS_FILE).read_bytes()
    except OSError:
        return False
    return options == _OPTIONS and all(_size_of(folder / f.name) == f.size for f in FILES)


def _matches(path: Path, item: ModelFile) -> bool:
    if _size_of(path) != item.size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == item.sha256


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only to another https address."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "not an https address", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextlib.contextmanager
def fetch(url: str) -> Iterator[IO[bytes]]:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("not an https address")
    opener = urllib.request.build_opener(HttpsOnly)
    with opener.open(url, timeout=60) as response:
        yield response


def _replace(source: Path, target: Path) -> None:
    for _ in range(_RENAME_TRIES - 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            _sleep(_RENAME_PAUSE)
    os.replace(source, target)  # the last try: its error is the caller's


def _not_writable(exc: BaseException) -> bool:
    return isinstance(exc, PermissionError) or (
        isinstance(exc, OSError) and exc.errno == errno.EROFS
    )


def _download(item: ModelFile, folder: Path, get: Fetch) -> None:
    """One file into a `.part` file, counted and hashed, then renamed into place. The part
    file never stays behind."""
    part = folder / f"{item.name}.part"
    part.unlink(missing_ok=True)
    digest = hashlib.sha256()
    count = 0
    try:
        with (
            get(item.url) as source,
            os.fdopen(
                platforms.open_file(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), "wb"
            ) as target,
        ):
            while chunk := source.read(_CHUNK):
                count += len(chunk)
                if count > item.size:  # never fill the disk with a longer file
                    raise _Wrong
                digest.update(chunk)
                target.write(chunk)
        if count < item.size:
            raise ConnectionError("the file ended early")
        if digest.hexdigest() != item.sha256:
            raise _Wrong
        _replace(part, folder / item.name)
    finally:
        # A part file that another program holds stays; the next download deletes it first.
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


def _write_options(folder: Path) -> None:
    """A new file renamed into place, so a link of this name is replaced, not written through."""
    part = folder / f"{voice.OPTIONS_FILE}.part"
    part.unlink(missing_ok=True)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(platforms.open_file(part, flags, 0o644), "wb") as target:
            target.write(_OPTIONS)
        _replace(part, folder / voice.OPTIONS_FILE)
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


def _free(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _need(wanted: list[ModelFile]) -> int:
    return sum(item.size for item in wanted) + SPARE


def _incomplete(folder: Path) -> list[ModelFile]:
    return [item for item in FILES if _size_of(folder / item.name) != item.size]


def _drop_parts(folder: Path) -> None:
    """Delete the part files of a stopped download before the free space is looked at: they are
    written again from their start. The caller holds the lock."""
    for name in (*NAMES, voice.OPTIONS_FILE):
        (folder / f"{name}.part").unlink(missing_ok=True)


def _collect(folder: Path, get: Fetch, say: Say, free: Callable[[Path], int]) -> None:
    """Download what is missing or wrong, check it, and write the engine's options file. The
    caller holds the lock."""
    folder.mkdir(parents=True, exist_ok=True)
    _drop_parts(folder)
    wanted = [item for item in FILES if not _matches(folder / item.name, item)]
    if wanted and free(folder) < _need(wanted):
        raise _NoSpace(_need(wanted))
    for item in wanted:
        say(f"Downloading {item.name} ({item.size / 1_000_000:.1f} MB)...")
        _download(item, folder, get)
    _write_options(folder)


def setup(folder: Path, get: Fetch, say: Say, *, free: Callable[[Path], int] = _free) -> int:
    """`tg-reader voice setup`."""
    if not extra_installed():
        say(errors.VOICE_UNAVAILABLE)
        return 1
    say(
        f"The speech model comes from huggingface.co and github.com: "
        f"about {TOTAL // 1_000_000} MB to download, about the same on disk."
    )
    say(f"Folder: {folder}")
    try:
        fd = _acquire(folder, _LOCK_WAIT)
        if fd is None:
            say(RUNNING)
            return 1
        try:
            _collect(folder, get, say, free)
        finally:
            _release(fd)
    except (_NoSpace, _Wrong, OSError, http.client.HTTPException) as exc:
        reason = _reason(folder, exc)
        # Where the tool only says to start again, the terminal names the command.
        say(UNFINISHED if reason in (LOST, FAILED) else reason)
        return 1
    say(READY)
    return 0


def total_mb() -> int:
    return sum(item.size for item in FILES) // 1_000_000


@dataclass(frozen=True)
class State:
    """What the model is: ready, started, downloading, missing, failed or unavailable."""

    kind: str
    done_mb: int = 0
    reason: str = ""


def _done(folder: Path) -> int:
    """The bytes that are there: complete files and part files."""
    total = 0
    for item in FILES:
        if _size_of(folder / item.name) == item.size:
            total += item.size
        else:
            total += _size_of(folder / f"{item.name}.part") or 0
    return total


class Downloader:
    """The download that the reader runs while it answers other calls. A daemon thread, so a
    stop of the server ends it; only a part file stays, and the next download replaces it."""

    def __init__(
        self,
        folder: Path | None = None,
        get: Fetch = fetch,
        *,
        free: Callable[[Path], int] = _free,
    ) -> None:
        self._folder = folder
        self.get = get
        self._free = free
        self._failure = ""
        self._thread: threading.Thread | None = None

    @property
    def folder(self) -> Path:
        return self._folder or platforms.model_folder()

    def state(self) -> State:
        if not extra_installed():
            return State("unavailable")
        folder = self.folder
        if ready(folder):
            return State("ready")
        if running(folder):
            return State("downloading", done_mb=_done(folder) // 1_000_000)
        if ready(folder):  # the download ended between the two looks
            return State("ready")
        if self._failure:
            return State("failed", reason=self._failure)
        return State("missing")

    def start(self) -> State:
        """Start the download if the model is missing and no process is downloading it. Returns
        at once: the state, or `started`."""
        if not extra_installed():
            return State("unavailable")
        folder = self.folder
        if ready(folder):
            return State("ready")
        try:
            fd = _acquire(folder, _LOCK_WAIT)
            if fd is None:
                return State("downloading", done_mb=_done(folder) // 1_000_000)
            self._failure = ""
            keep = False
            try:
                if ready(folder):  # another process finished while this one waited
                    return State("ready")
                folder.mkdir(parents=True, exist_ok=True)
                _drop_parts(folder)
                wanted = _incomplete(folder)
                if wanted and self._free(folder) < _need(wanted):
                    self._failure = _space_text(_need(wanted))
                    return State("failed", reason=self._failure)
                self._thread = threading.Thread(
                    target=self._run, args=(folder, fd), name="voice-model", daemon=True
                )
                self._thread.start()
                keep = True  # the thread releases the lock
            finally:
                if not keep:
                    _release(fd)
        except OSError as exc:
            logger.exception("the download of the speech model could not start")
            if exc.errno in _NO_SPACE_ERRORS:
                self._failure = _space_text(_need(_incomplete(folder)))
            else:
                self._failure = NOT_WRITABLE if _not_writable(exc) else FAILED
            return State("failed", reason=self._failure)
        return State("started")

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, folder: Path, fd: int) -> None:
        try:
            _collect(folder, self.get, lambda _line: None, self._free)
        except Exception as exc:  # every failure must become a state, not a dead thread
            expected = isinstance(exc, (_NoSpace, _Wrong)) or (
                isinstance(exc, OSError) and exc.errno in _NO_SPACE_ERRORS
            )
            if not expected:
                logger.warning("the download of the speech model failed", exc_info=exc)
            self._failure = _reason(folder, exc)
        finally:
            _release(fd)  # after the reason, so that no one sees "not downloaded" between


def _reason(folder: Path, exc: Exception) -> str:
    """The cause of a failed download, as the tool and `voice setup` say it."""
    if isinstance(exc, _NoSpace):
        return _space_text(exc.need)
    if isinstance(exc, _Wrong):
        return WRONG_FILE
    if isinstance(exc, OSError) and exc.errno in _NO_SPACE_ERRORS:
        return _space_text(_need(_incomplete(folder)))
    if isinstance(exc, urllib.error.HTTPError):
        return SERVER_REFUSED
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        return NOT_CHECKED + (MAC_CERTIFICATES if platforms.system() == "macos" else "")
    if _not_writable(exc):
        return NOT_WRITABLE
    lost = (ConnectionError, TimeoutError, urllib.error.URLError, http.client.HTTPException)
    return LOST if isinstance(exc, lost) else FAILED


def status(folder: Path, say: Say) -> int:
    try:
        complete = ready(folder) and all(_matches(folder / f.name, f) for f in FILES)
    except OSError:
        complete = False
    say(f"Speech packages: {'installed' if extra_installed() else 'not installed'}")
    say(f"Speech model: {'ready' if complete else 'not ready'}")
    say(f"Folder: {folder}")
    return 0


def remove(folder: Path, say: Say) -> int:
    """Delete the files of the model, and the folder when nothing else is in it."""
    if not folder.is_dir() and not running(folder):
        say("There is no speech model to delete.")
        return 0
    try:
        fd = _acquire(folder, _LOCK_WAIT)
    except OSError:
        say("The speech model could not be deleted.")
        return 1
    if fd is None:
        say(RUNNING)
        return 1
    try:
        return _delete(folder, say)
    finally:
        _release(fd)


def file_names() -> tuple[str, ...]:
    """Every name that the download writes in the model folder."""
    parts = (f"{name}.part" for name in (*NAMES, voice.OPTIONS_FILE))
    return (*NAMES, *parts, voice.OPTIONS_FILE)


def lock_path(folder: Path) -> Path:
    """The lock file of the download, next to the model folder."""
    return _lock_path(folder)


@contextlib.contextmanager
def no_download(folder: Path) -> Iterator[bool]:
    """Keep a download away for the body; False while one runs. A lock file that cannot be used
    (a link, read-only) does not stop the body: no download can hold it either."""
    usable = True
    fd = None
    try:
        fd = _acquire(folder, _LOCK_WAIT)
    except OSError:
        usable = False
    try:
        yield fd is not None or not usable
    finally:
        if fd is not None:
            _release(fd)


def _delete(folder: Path, say: Say) -> int:
    found = [folder / name for name in file_names() if os.path.lexists(folder / name)]
    try:
        for path in found:
            path.unlink()
    except OSError:
        say("The speech model could not be deleted.")
        return 1
    with contextlib.suppress(OSError):
        folder.rmdir()
    say("The speech model was deleted." if found else "There is no speech model to delete.")
    return 0


def run(action: str) -> int:
    folder = platforms.model_folder()
    if action == "setup":
        return setup(folder, fetch, print)
    if action == "remove":
        return remove(folder, print)
    return status(folder, print)


class LocalEngine:
    """The engine of this computer, for the tool `voice_text`. Never downloads."""

    def problem(self) -> str | None:
        if not extra_installed():
            return errors.VOICE_UNAVAILABLE
        folder = platforms.model_folder()
        if not ready(folder):
            if running(folder):
                return errors.voice_downloading(_done(folder) // 1_000_000, total_mb())
            if not ready(folder):  # else the download ended between the two looks
                return errors.VOICE_NO_MODEL
        return None

    def session(self) -> Any:
        return voice_child.ChildSession(platforms.model_folder())
