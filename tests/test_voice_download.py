"""Spec 046, slice 2: the download in the background and its state.
The fetch is injected and the folders are temporary: nothing is downloaded.
"""

import errno
import http.client
import io
import os
import ssl
import subprocess
import sys
import time
import urllib.error
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from voice_download_fakes import CONTENT, Gate, small_files

from tg_reader import voice, voice_model

CHILD = Path(__file__).resolve().parent / "voice_download_fakes.py"
FIRST = voice_model.NAMES[0]
PART = f"{FIRST}.part"


@pytest.fixture(autouse=True)
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_model, "FILES", small_files())
    monkeypatch.setattr(voice_model, "extra_installed", lambda: True)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "tg-reader" / "models"


@pytest.fixture
def gate() -> Iterator[Gate]:
    gate = Gate()
    yield gate
    gate.release.set()


def plain() -> Gate:
    gate = Gate(at="")
    return gate


def finish(downloader: voice_model.Downloader) -> voice_model.State:
    downloader.join(10)
    return downloader.state()


def child(folder: Path, mode: str) -> "subprocess.Popen[str]":
    env = {**os.environ, "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
    process = subprocess.Popen(  # noqa: S603 - our own test file
        [sys.executable, str(CHILD), str(folder), mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    return process


def lines(process: "subprocess.Popen[str]", count: int) -> list[str]:
    assert process.stdout is not None and process.stderr is not None
    found = [process.stdout.readline().strip() for _ in range(count)]
    if "" in found:
        process.kill()
        raise AssertionError(process.stderr.read())
    return found


def test_start_returns_at_once_and_the_megabytes_grow(folder: Path, gate: Gate) -> None:
    downloader = voice_model.Downloader(folder, gate)
    assert downloader.state().kind == "missing"
    assert downloader.start().kind == "started"
    assert gate.blocked.wait(10)
    during = downloader.state()
    assert (during.kind, during.done_mb) == ("downloading", 2)
    gate.release.set()
    assert finish(downloader).kind == "ready"
    assert voice_model.ready(folder)


def test_a_second_start_in_the_same_reader_is_one_download(folder: Path, gate: Gate) -> None:
    downloader = voice_model.Downloader(folder, gate)
    downloader.start()
    assert gate.blocked.wait(10)
    assert downloader.start().kind == "downloading"
    gate.release.set()
    assert finish(downloader).kind == "ready"
    assert len(gate.urls) == len(voice_model.FILES)


def test_two_processes_give_one_download(folder: Path, capsys: Any) -> None:
    """One download at a time, also with `voice setup` and `voice remove` during a download."""
    other = child(folder, "hold")
    try:
        assert lines(other, 2) == ["started", "blocked"]
        fetch = plain()
        here = voice_model.Downloader(folder, fetch)
        assert here.state().kind == "downloading"
        assert here.start().kind == "downloading"
        said: list[str] = []
        assert voice_model.setup(folder, fetch, said.append) == 1
        assert said[-1] == "A download is running."
        assert voice_model.remove(folder, said.append) == 1
        assert said[-1] == "A download is running."
        assert fetch.urls == [] and (folder / PART).exists()
        assert other.stdin is not None
        other.stdin.write("go\n")
        other.stdin.flush()
        assert lines(other, 1) == ["ready"]
    finally:
        other.kill()
        other.communicate(timeout=10)
    assert here.state().kind == "ready"
    for name, data in CONTENT.items():
        assert (folder / name).read_bytes() == data, name


def test_a_killed_process_leaves_no_lock(folder: Path) -> None:
    """After a stop, a new download succeeds and replaces the part file."""
    other = child(folder, "hold")
    try:
        assert lines(other, 2) == ["started", "blocked"]
    finally:
        other.kill()
        other.communicate(timeout=10)
    assert (folder / PART).exists()
    downloader = voice_model.Downloader(folder, plain())
    assert downloader.state().kind == "missing"
    assert downloader.start().kind == "started"
    assert finish(downloader).kind == "ready"
    assert not (folder / PART).exists()


def test_a_stop_in_the_middle_ends_the_process_and_leaves_the_part_file(folder: Path) -> None:
    other = child(folder, "exit")
    try:
        assert lines(other, 2) == ["started", "blocked"]
        began = time.monotonic()
        other.wait(timeout=5)
        assert time.monotonic() - began < 5
    finally:
        other.kill()
        other.communicate(timeout=10)
    assert other.returncode == 0
    assert [p.name for p in folder.iterdir()] == [PART]


class FullDisk(io.FileIO):
    """A target file that takes one chunk, then the disk is full."""

    def write(self, data: Any) -> int:
        if self.tell():
            raise OSError(errno.ENOSPC, "No space left on device")
        return super().write(bytes(data[:1000]))


def test_the_disk_is_full_in_the_middle(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    second = voice_model.NAMES[1]
    real = os.fdopen

    def fdopen(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if mode == "wb" and (folder / f"{second}.part").exists():
            return FullDisk(fd, "wb")
        return real(fd, mode, *args, **kwargs)

    class TwoChunks(Gate):
        @contextmanager
        def __call__(self, url: str) -> Iterator[io.BytesIO]:
            data = CONTENT[url.rsplit("/", 1)[1]]
            stream = io.BytesIO(data)

            class Stream(io.BytesIO):
                def read(self, size: int | None = -1) -> bytes:
                    return stream.read(8)

            yield Stream()

    monkeypatch.setattr(voice_model.os, "fdopen", fdopen)
    downloader = voice_model.Downloader(folder, TwoChunks())
    monkeypatch.setitem(CONTENT, FIRST, CONTENT[FIRST][:64])
    monkeypatch.setattr(voice_model, "FILES", small_files())
    assert downloader.start().kind == "started"
    state = finish(downloader)
    assert state.kind == "failed"
    assert state.reason == "There is not enough free space: about 100 MB are needed."
    assert sorted(p.name for p in folder.iterdir()) == [FIRST]  # the complete file stays
    monkeypatch.setattr(voice_model.os, "fdopen", real)
    assert downloader.start().kind == "started"
    assert finish(downloader).kind == "ready"


def test_too_little_space_before_the_start(folder: Path) -> None:
    fetch = plain()
    downloader = voice_model.Downloader(folder, fetch, free=lambda _folder: 1000)
    state = downloader.start()
    assert state.kind == "failed"
    assert state.reason == "There is not enough free space: about 104 MB are needed."
    assert fetch.urls == [] and not any(folder.iterdir())
    assert downloader.state() == state
    assert not voice_model.running(folder)


LOST = "The connection was lost. Start the download again."
NOT_CHECKED = (
    "The secure connection could not be checked, often because of a company proxy or an "
    "antivirus program. A new try does not help."
)
NOT_WRITABLE = (
    "A file of the speech model cannot be written. Either the model folder does not allow "
    "writing, or another program, such as an antivirus program, holds a file: then a new try "
    "can help. The owner can see the folder with tg-reader voice status."
)
FAILED = "The download did not finish. Start the download again."


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ConnectionResetError(), LOST),
        (TimeoutError(), LOST),
        (urllib.error.URLError("no route"), LOST),
        (http.client.IncompleteRead(b""), LOST),
        (
            urllib.error.HTTPError("https://x", 503, "busy", http.client.HTTPMessage(), None),
            "The server refused the download. Start the download again later.",
        ),
        (PermissionError(), NOT_WRITABLE),
        (ssl.SSLCertVerificationError(1, "verify failed"), NOT_CHECKED),
        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "verify failed")), NOT_CHECKED),
        (RuntimeError("surprise"), "The download did not finish. Start the download again."),
    ],
)
def test_a_failure_has_a_clear_state_and_a_new_start_works(
    folder: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str
) -> None:
    """The files that were complete stay and are not fetched again."""
    monkeypatch.setattr(voice_model.platforms, "system", lambda: "linux")
    second = voice_model.NAMES[1]

    class Broken(Gate):
        @contextmanager
        def __call__(self, url: str) -> Iterator[io.BytesIO]:
            if url.endswith(second):
                raise error
            yield io.BytesIO(CONTENT[url.rsplit("/", 1)[1]])

    downloader = voice_model.Downloader(folder, Broken())
    downloader.start()
    state = finish(downloader)
    assert (state.kind, state.reason) == ("failed", reason)
    assert sorted(p.name for p in folder.iterdir()) == [FIRST]
    again = voice_model.Downloader(folder, plain())
    again.start()
    assert finish(again).kind == "ready"
    assert len(again.get.urls) == len(voice_model.FILES) - 1  # type: ignore[attr-defined]


def test_a_file_that_ends_early_or_is_wrong(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = CONTENT[FIRST]
    for data, reason in (
        (good[:10], LOST),
        (good.upper(), "The downloaded speech model is not the expected file, so it was deleted."),
    ):

        class Bad(Gate):
            @contextmanager
            def __call__(self, url: str, data: bytes = data) -> Iterator[io.BytesIO]:
                yield io.BytesIO(data)

        downloader = voice_model.Downloader(folder, Bad())
        downloader.start()
        state = finish(downloader)
        assert (state.kind, state.reason) == ("failed", reason)
        assert not any(folder.iterdir())


def test_a_complete_model_is_ready_and_nothing_is_fetched(folder: Path) -> None:
    first = voice_model.Downloader(folder, plain())
    first.start()
    finish(first)
    fetch = plain()
    again = voice_model.Downloader(folder, fetch)
    assert again.start().kind == "ready" and fetch.urls == []
    assert (folder / voice.OPTIONS_FILE).is_file()


def test_without_the_packages_nothing_is_written(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_model, "extra_installed", lambda: False)
    fetch = plain()
    downloader = voice_model.Downloader(folder, fetch)
    assert downloader.start().kind == "unavailable"
    assert downloader.state().kind == "unavailable"
    assert fetch.urls == [] and not folder.parent.exists()


def test_remove_and_a_probe_create_nothing(folder: Path) -> None:
    said: list[str] = []
    assert not voice_model.running(folder)
    assert voice_model.remove(folder, said.append) == 0
    assert said == ["There is no speech model to delete."]
    assert not folder.parent.exists()


def test_a_download_that_ends_between_two_looks_is_ready(
    folder: Path, gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state looks at the files, then at the lock: the end can fall between."""
    downloader = voice_model.Downloader(folder, gate)
    downloader.start()
    assert gate.blocked.wait(10)
    real = voice_model.running

    def ends_first(where: Path) -> bool:
        gate.release.set()
        downloader.join(10)
        return real(where)

    monkeypatch.setattr(voice_model, "running", ends_first)
    assert downloader.state().kind == "ready"


def stale_part(folder: Path) -> Any:
    """A part file of a stopped download, and a disk that has room for the whole model only
    without it."""
    folder.mkdir(parents=True)
    (folder / PART).write_bytes(b"x" * 3_900_000)
    room = sum(f.size for f in voice_model.FILES) + voice_model.SPARE + 1_000_000

    def free(where: Path) -> int:
        return room - sum(p.stat().st_size for p in where.iterdir())

    return free


def test_the_part_file_of_a_stopped_download_blocks_no_later_one(folder: Path) -> None:
    free = stale_part(folder)
    downloader = voice_model.Downloader(folder, plain(), free=free)
    assert downloader.state().kind == "missing"
    assert (folder / PART).stat().st_size == 3_900_000  # a look writes and deletes nothing
    assert downloader.start().kind == "started"
    assert finish(downloader).kind == "ready"


def test_voice_setup_deletes_the_part_file_before_it_looks_at_the_space(folder: Path) -> None:
    free = stale_part(folder)
    said: list[str] = []
    assert voice_model.setup(folder, plain(), said.append, free=free) == 0, said
    assert not (folder / PART).exists()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (PermissionError(errno.EACCES, "denied"), NOT_WRITABLE),
        (OSError(errno.EROFS, "read only"), NOT_WRITABLE),
        (OSError(errno.EMFILE, "too many open files"), FAILED),
        (OSError(errno.EIO, "input/output error"), FAILED),
        (
            OSError(errno.ENOSPC, "full"),
            "There is not enough free space: about 104 MB are needed.",
        ),
    ],
)
def test_a_folder_that_cannot_be_written_is_named_before_the_start(
    folder: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, reason: str
) -> None:
    def refuse(*_args: object) -> int:
        raise error

    monkeypatch.setattr(voice_model.platforms, "open_file", refuse)
    fetch = plain()
    state = voice_model.Downloader(folder, fetch).start()
    assert (state.kind, state.reason) == ("failed", reason)
    assert fetch.urls == []


def test_voice_setup_and_status_without_the_packages(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_model, "extra_installed", lambda: False)
    fetch = plain()
    said: list[str] = []
    assert voice_model.setup(folder, fetch, said.append) == 1
    assert said == ["Voice text is not available on this computer."]
    assert fetch.urls == []
    said.clear()
    assert voice_model.status(folder, said.append) == 0
    assert said[0] == "Speech packages: not installed"
    assert not any("extra" in line.lower() for line in said)
    monkeypatch.setattr(voice_model, "extra_installed", lambda: True)
    said.clear()
    voice_model.status(folder, said.append)
    assert said[0] == "Speech packages: installed"


def held_file(monkeypatch: pytest.MonkeyPatch, refusals: int) -> tuple[list[str], list[float]]:
    """`os.replace` of the first file is refused `refusals` times, as when an antivirus program
    holds the finished part file. No real wait: the pauses are only recorded."""
    tries: list[str] = []
    pauses: list[float] = []
    real = os.replace

    def replace(source: Any, target: Any) -> None:
        if Path(source).name == PART:
            tries.append(PART)
            if len(tries) <= refusals:
                raise PermissionError(errno.EACCES, "in use")
        real(source, target)

    monkeypatch.setattr(voice_model.os, "replace", replace)
    monkeypatch.setattr(voice_model, "_sleep", pauses.append, raising=False)
    return tries, pauses


def test_a_file_held_for_a_moment_is_renamed_at_a_later_try(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries, pauses = held_file(monkeypatch, 2)
    downloader = voice_model.Downloader(folder, plain())
    downloader.start()
    assert finish(downloader).kind == "ready"
    assert len(tries) == 3 and len(pauses) == 2


def test_voice_setup_waits_for_a_held_file_too(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries, _ = held_file(monkeypatch, 2)
    said: list[str] = []
    assert voice_model.setup(folder, plain(), said.append) == 0, said
    assert len(tries) == 3 and voice_model.ready(folder)


def test_a_file_that_stays_held_ends_after_about_two_seconds_with_a_true_text(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries, pauses = held_file(monkeypatch, 10_000)
    downloader = voice_model.Downloader(folder, plain())
    downloader.start()
    state = finish(downloader)
    assert (state.kind, state.reason) == ("failed", NOT_WRITABLE)
    assert 1.5 <= sum(pauses) <= 2.5 and max(pauses) <= 0.25
    assert len(tries) == len(pauses) + 1
    assert not any(folder.iterdir())
    said: list[str] = []
    assert voice_model.setup(folder, plain(), said.append) == 1
    assert said[-1] == NOT_WRITABLE


def test_another_error_of_the_rename_is_not_tried_again(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []

    def replace(_source: Any, _target: Any) -> None:
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(voice_model.os, "replace", replace)
    monkeypatch.setattr(voice_model, "_sleep", pauses.append, raising=False)
    downloader = voice_model.Downloader(folder, plain())
    downloader.start()
    assert finish(downloader).reason == FAILED
    assert pauses == []


RUN_AGAIN = "The download did not finish. Run tg-reader voice setup again."
CERTIFICATES = (
    " With Python from python.org on a Mac, run Install Certificates.command in the Python "
    "folder in Applications, then try again."
)


def refused(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://x", code, "no", http.client.HTTPMessage(), None)


@pytest.mark.parametrize(
    ("error", "said_last"),
    [
        (ssl.SSLCertVerificationError(1, "verify failed"), NOT_CHECKED),
        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "verify failed")), NOT_CHECKED),
        (PermissionError(errno.EACCES, "denied"), NOT_WRITABLE),
        (OSError(errno.ENOSPC, "full"), "There is not enough free space: about 104 MB are needed."),
        (refused(403), "The server refused the download. Start the download again later."),
        (ConnectionResetError(), RUN_AGAIN),
        (http.client.IncompleteRead(b""), RUN_AGAIN),
        (OSError(errno.EIO, "input/output error"), RUN_AGAIN),
    ],
)
def test_voice_setup_names_the_cause_of_a_failure(
    folder: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, said_last: str
) -> None:
    monkeypatch.setattr(voice_model.platforms, "system", lambda: "linux")

    class Broken(Gate):
        @contextmanager
        def __call__(self, url: str) -> Iterator[io.BytesIO]:
            raise error
            yield io.BytesIO()

    said: list[str] = []
    assert voice_model.setup(folder, Broken(), said.append) == 1
    assert said[-1] == said_last


@pytest.mark.parametrize(
    ("system", "added"), [("macos", CERTIFICATES), ("windows", ""), ("linux", "")]
)
def test_the_certificate_text_names_the_step_of_a_python_org_python(
    folder: Path, monkeypatch: pytest.MonkeyPatch, system: str, added: str
) -> None:
    monkeypatch.setattr(voice_model.platforms, "system", lambda: system)

    class Broken(Gate):
        @contextmanager
        def __call__(self, url: str) -> Iterator[io.BytesIO]:
            raise ssl.SSLCertVerificationError(1, "verify failed")
            yield io.BytesIO()

    downloader = voice_model.Downloader(folder, Broken())
    downloader.start()
    assert finish(downloader).reason == NOT_CHECKED + added
    said: list[str] = []
    assert voice_model.setup(folder, Broken(), said.append) == 1
    assert said[-1] == NOT_CHECKED + added
