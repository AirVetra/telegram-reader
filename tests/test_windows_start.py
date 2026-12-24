"""Spec 036, slice 4: what the reader needs to start and work on Windows. The Windows branches
are reached here by replacing `platforms.system`; the calls into the system are the real ones of
the machine that runs the test."""

import contextlib
import datetime
import errno
import io
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tg_reader import access, call_log, cli, errors, known_chats, platforms, service
from tg_reader.call_log import CallLog, Line, Outcome
from tg_reader.errors import InvalidInput

NOW = datetime.datetime(2026, 12, 24, 12, 0)


def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "windows")


def a_log(folder: Path, **kwargs: int) -> CallLog:
    return CallLog(folder, lambda: NOW, actions=["find_chats"], **kwargs)


def line() -> Line:
    return Line(NOW, "find_chats", "-", 1, Outcome.OK)


# --- the call log ----------------------------------------------------------------------------


def test_without_the_no_follow_flag_a_link_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platforms, "_NOFOLLOW", 0)  # as on Windows
    target = tmp_path / "target"
    target.write_text("keep\n", encoding="utf-8")
    (tmp_path / "link").symlink_to(target)
    with pytest.raises(OSError) as caught:
        platforms.open_file(tmp_path / "link", os.O_WRONLY | os.O_APPEND)
    assert caught.value.errno == errno.ELOOP
    assert target.read_text(encoding="utf-8") == "keep\n"


def test_the_log_is_written_with_plain_line_feeds(tmp_path: Path) -> None:
    a_log(tmp_path / "log").write(line())
    assert (tmp_path / "log" / "calls.log").read_bytes() == (line().render() + "\n").encode()


def refusing_replace(monkeypatch: pytest.MonkeyPatch, times: int) -> list[int]:
    """`os.replace` fails as Windows does while another process has the file open."""
    calls: list[int] = []
    real = os.replace

    def replace(src: Path, dst: Path) -> None:
        calls.append(1)
        if len(calls) <= times:
            raise PermissionError(errno.EACCES, "in use")
        real(src, dst)

    monkeypatch.setattr(call_log.os, "replace", replace)
    return calls


def test_the_replace_is_retried_on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    windows(monkeypatch)
    log = a_log(tmp_path / "log")
    log.write(line())
    calls = refusing_replace(monkeypatch, 3)
    log.clean_up()
    assert len(calls) == 4
    assert call_log.state(tmp_path / "log") == "ok"


def test_a_replace_that_never_works_is_a_failed_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    windows(monkeypatch)
    monkeypatch.setattr(call_log, "LOCK_WAIT_SECONDS", 0.05)
    log = a_log(tmp_path / "log")
    log.write(line())
    refusing_replace(monkeypatch, 10_000)
    log.clean_up()
    assert call_log.state(tmp_path / "log") == "not writable"


def test_elsewhere_the_replace_is_tried_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "macos")
    log = a_log(tmp_path / "log")
    log.write(line())
    calls = refusing_replace(monkeypatch, 10_000)
    log.clean_up()
    assert len(calls) == 1


HOLD = "import sys; f = open(sys.argv[1], 'rb'); print('open', flush=True); sys.stdin.read()"


@contextlib.contextmanager
def held_open(path: Path) -> Iterator[None]:
    """Another process has the file open."""
    holder = subprocess.Popen(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-c", HOLD, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == b"open"
        yield
    finally:
        holder.communicate(timeout=10)


def counts(folder: Path) -> list[int]:
    text = (folder / "calls.log").read_text(encoding="utf-8")
    return [int(row.split(" | ")[3]) for row in text.splitlines()]


def old_and_new(folder: Path) -> CallLog:
    """A log with a line that the clean-up drops (over 90 days) and one that it keeps."""
    log = a_log(folder)
    log.write(Line(NOW - datetime.timedelta(days=100), "find_chats", "-", 7, Outcome.OK))
    log.write(line())
    return log


def test_clean_up_while_another_process_has_the_log_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows refuses the replace while the other process holds the file: it is retried, the
    log keeps every line and the failure is marked. Elsewhere the first replace works."""
    folder = tmp_path / "log"
    log = old_and_new(folder)
    calls = refusing_replace(monkeypatch, 0)  # counts, refuses nothing itself
    with held_open(folder / "calls.log"):
        log.clean_up()
        held = counts(folder), call_log.state(folder), len(calls)
    if sys.platform != "win32":
        assert held == ([1], "ok", 1)
        return
    assert held[:2] == ([7, 1], "not writable") and held[2] > 1
    log.clean_up()  # the file is free again
    log.write(line())
    assert counts(folder) == [1, 1] and call_log.state(folder) == "ok"


def test_a_line_is_kept_when_the_clean_up_of_its_write_cannot_replace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A write that is due for a clean-up must not lose its line because the file is open."""
    windows(monkeypatch)
    monkeypatch.setattr(call_log, "LOCK_WAIT_SECONDS", 0.05)
    clock = [NOW]
    folder = tmp_path / "log"
    log = CallLog(folder, lambda: clock[0], actions=["find_chats"])
    log.write(line())
    calls = refusing_replace(monkeypatch, 10_000)
    clock[0] = NOW + datetime.timedelta(hours=25)
    log.write(line())
    assert calls and counts(folder) == [1, 1]
    assert call_log.state(folder) == "ok"


# --- two writers (CI: the first line of the second writer was lost) --------------


def two_writers(folder: Path) -> list[int]:
    start = threading.Barrier(2)

    def run(tag: int) -> None:
        log = a_log(folder)
        start.wait()
        for n in range(30):
            log.write(Line(NOW, "find_chats", "-", tag * 100 + n, Outcome.OK))
            if n % 3 == 0:
                log.clean_up()

    threads = [threading.Thread(target=run, args=(tag,)) for tag in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return sorted(counts(folder))


ALL_SIXTY = [tag * 100 + n for tag in (1, 2) for n in range(30)]


def test_on_windows_a_writer_that_waits_behind_a_busy_one_loses_no_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Slow file operations, as on a Windows runner: one writer takes the lock again at once,
    so the other one waits far longer than one operation. The wait is longer than the real
    2 s (tested below): a busy macOS runner stretches the sleeps, and one writer then holds
    the lock for more than 2 s in total."""
    windows(monkeypatch)
    monkeypatch.setattr(call_log, "SLOW_LOCK_WAIT_SECONDS", 30.0)
    real = os.write

    def slow(fd: int, data: bytes) -> int:
        time.sleep(0.008)
        return real(fd, data)

    monkeypatch.setattr(call_log.os, "write", slow)
    for round_ in range(3):
        assert two_writers(tmp_path / str(round_)) == ALL_SIXTY


@pytest.mark.skipif(sys.platform != "win32", reason="the lock and the files of Windows")
def test_two_writers_on_windows_many_times(tmp_path: Path) -> None:
    for round_ in range(40):
        assert two_writers(tmp_path / str(round_)) == ALL_SIXTY, f"round {round_}"


def test_the_lock_waits_200_ms_on_macos_and_2_s_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "macos")
    assert call_log._lock_wait() == 0.2
    for name in ("windows", "linux"):
        monkeypatch.setattr(platforms, "system", lambda name=name: name)
        assert call_log._lock_wait() == 2.0


# --- the record of known chats ---------------------------------------------------------------


def test_the_record_is_written_without_a_folder_sync_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    windows(monkeypatch)
    real_open = os.open

    def no_folder(path: str | Path, flags: int, mode: int = 0o777) -> int:
        if Path(path).is_dir():
            raise PermissionError(errno.EACCES, "a folder cannot be opened on Windows")
        return real_open(path, flags, mode)

    monkeypatch.setattr(known_chats.os, "open", no_folder)
    record = tmp_path / "known-chats.json"
    known_chats._write_once(record, b"{}")
    assert record.read_bytes() == b"{}"


# --- list files (E1, E3) ---------------------------------------------------------------------


def test_a_list_file_with_windows_line_endings_works(tmp_path: Path) -> None:
    path = tmp_path / "excluded-chats.txt"
    path.write_bytes(b"-100123 A\r\nfolder: Work\r\n")
    exclusions = access.load(path)
    assert exclusions.problem is None
    assert "Work" in exclusions.folders


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le"])
def test_a_list_file_in_utf_16_closes_everything(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "excluded-chats.txt"
    path.write_bytes("-100123 A\r\n".encode(encoding))
    assert access.load(path).problem is not None


# --- output and dates ------------------------------------------------------------------------


def piped(monkeypatch: pytest.MonkeyPatch) -> io.BytesIO:
    """stdout as Python 3.13 makes it for a pipe on Windows: the code page of the system."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", newline=""))
    return raw


def test_names_in_every_alphabet_reach_a_pipe_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    windows(monkeypatch)
    raw = piped(monkeypatch)
    monkeypatch.setitem(cli.HANDLERS, "dialogs", lambda: print("Тест 漢 🎉") or 0)
    assert cli.main(["dialogs"]) == 0
    sys.stdout.flush()
    assert raw.getvalue() == "Тест 漢 🎉\n".encode()


def test_output_is_left_alone_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "macos")
    piped(monkeypatch)
    monkeypatch.setitem(cli.HANDLERS, "dialogs", lambda: 0)
    assert cli.main(["dialogs"]) == 0
    assert sys.stdout.encoding == "cp1252"


class NoLocalTime(datetime.datetime):
    """A date the system cannot turn into local time (Windows, before 1970)."""

    def astimezone(self, tz: datetime.tzinfo | None = None) -> "NoLocalTime":
        raise OSError(errno.EINVAL, "Invalid argument")


@pytest.mark.parametrize(
    ("parse", "text"),
    [
        (lambda t: service.parse_period(None, t), errors.bad_since("1960-01-01")),
        (service.parse_moment, errors.BAD_BEFORE),
        (service._date_argument, errors.bad_since("1960-01-01")),
    ],
    ids=["since", "before", "range"],
)
def test_a_date_the_system_cannot_convert_is_a_wrong_date(
    monkeypatch: pytest.MonkeyPatch, parse: object, text: str
) -> None:
    monkeypatch.setattr(service.datetime, "datetime", NoLocalTime)
    with pytest.raises(InvalidInput) as caught:
        parse("1960-01-01")  # type: ignore[operator]
    assert caught.value.text == text


@pytest.mark.parametrize("text", ["1969-12-31", "1900-01-01 00:00", "9000-01-01", "9999-12-31"])
def test_far_dates_give_a_moment_or_the_wrong_date_text(text: str) -> None:
    try:
        assert service.parse_moment(text).tzinfo is not None
    except InvalidInput as exc:
        assert exc.text == errors.BAD_BEFORE
