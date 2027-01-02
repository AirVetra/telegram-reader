"""The call log file: line text, grammar, append, modes, symlinks (spec 020)."""

import datetime
import errno
import logging
import multiprocessing
import os
import stat
import threading
import time
from pathlib import Path

import pytest
from conftest import is_root, unix_only

import tg_reader.call_log as call_log_module
from tg_reader import platforms
from tg_reader.call_log import LINE_PATTERN, CallLog, Line, Outcome, parse

NOW = datetime.datetime(2026, 12, 18, 14, 3, 22)
ACTIONS = frozenset({"read_messages", "find_chats"})


def make(folder: Path, **kwargs: int) -> CallLog:
    return CallLog(folder, lambda: NOW, actions=ACTIONS, **kwargs)


def line(action: str = "read_messages", chat: int | str = -1001234567890, count: int = 20) -> Line:
    return Line(NOW, action, chat, count, Outcome.OK)  # type: ignore[arg-type]


def test_render_matches_the_spec_example() -> None:
    assert line().render() == "2026-12-18 14:03:22 | read_messages | -1001234567890 | 20 | ok"


@pytest.mark.parametrize("chat", [-5, 7, "all", "-"])
def test_a_rendered_line_matches_the_grammar(chat: int | str) -> None:
    assert LINE_PATTERN.match(line(chat=chat).render())


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-18 14:03:22 | Read | -5 | 1 | ok",
        "2026-12-18 14:03:22 | read | x | 1 | ok",
        "2026-12-18 14:03:22 | read | -5 | -1 | ok",
        "2026-12-18 14:03:22 | read | -5 | 1 | maybe",
        "2026-12-18 | read | -5 | 1 | ok",
    ],
)
def test_bad_lines_do_not_match(text: str) -> None:
    assert LINE_PATTERN.match(text) is None
    assert parse(text) is None


def test_two_writes_give_two_lines_in_order(tmp_path: Path) -> None:
    log = make(tmp_path / "log")
    log.write(line("find_chats", "all", 3))
    log.write(line("read_messages", -5, 4))
    text = (tmp_path / "log" / "calls.log").read_text()
    assert text.splitlines() == [
        "2026-12-18 14:03:22 | find_chats | all | 3 | ok",
        "2026-12-18 14:03:22 | read_messages | -5 | 4 | ok",
    ]


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@unix_only
def test_modes_are_700_and_600(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    make(folder).write(line())
    assert mode(folder) == 0o700
    assert mode(folder / "calls.log") == 0o600
    assert mode(folder / "calls.lock") == 0o600


@unix_only
def test_an_existing_wide_folder_is_tightened(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    folder.mkdir()
    folder.chmod(0o755)
    make(folder).write(line())
    assert mode(folder) == 0o700


def test_a_symlinked_log_file_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    folder.mkdir()
    target = tmp_path / "target.txt"
    target.write_text("keep\n")
    (folder / "calls.log").symlink_to(target)
    make(folder).write(line())  # a failed write (technical spec 2.7): nothing is raised
    assert target.read_text() == "keep\n"


def test_a_symlinked_folder_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "log").symlink_to(real)
    make(tmp_path / "log").write(line())  # a failed write (technical spec 2.7): nothing is raised
    assert not (real / "calls.log").exists()


def test_an_unknown_action_is_never_written(tmp_path: Path) -> None:
    log = make(tmp_path / "log")
    with pytest.raises(ValueError):
        log.write(line("send_message"))
    assert not (tmp_path / "log" / "calls.log").exists()


def test_lines_returns_recent_lines_and_counts_the_rest(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    log = make(folder)
    old = Line(NOW - datetime.timedelta(days=10), "find_chats", "all", 1, Outcome.OK)
    log.write(old)
    log.write(line())
    with (folder / "calls.log").open("a") as handle:
        handle.write("garbage\n")
    result = log.lines(7)
    assert [entry.action for entry in result.lines] == ["read_messages"]
    assert result.not_understood == 1
    assert len(log.lines(10).lines) == 2  # exactly 10 days old is kept


def test_lines_of_a_missing_file_is_empty(tmp_path: Path) -> None:
    result = make(tmp_path / "none").lines(7)
    assert result.lines == () and result.not_understood == 0


# --- clean-up (technical spec 2.6) ---

DAY = datetime.timedelta(days=1)


def at(when: datetime.datetime, count: int = 10) -> Line:
    return Line(when, "read_messages", -5, count, Outcome.OK)


def seed(folder: Path, *texts: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "calls.log"
    path.write_text("".join(text + "\n" for text in texts), encoding="utf-8")
    return path


def counts(path: Path) -> list[int]:
    return [entry.count for text in path.read_text().splitlines() if (entry := parse(text))]


def test_clean_up_drops_91_days_keeps_90_and_89(tmp_path: Path) -> None:
    """Functional 2.3: a line exactly 90 days old is kept, 91 days old is gone."""
    path = seed(
        tmp_path,
        at(NOW - 91 * DAY, 91).render(),
        at(NOW - 90 * DAY, 90).render(),
        at(NOW - 89 * DAY, 89).render(),
    )
    make(tmp_path).clean_up()
    assert counts(path) == [90, 89]


def test_clean_up_drops_a_line_one_second_past_90_days(tmp_path: Path) -> None:
    older = NOW - 90 * DAY - datetime.timedelta(seconds=1)
    path = seed(tmp_path, at(older, 1).render(), at(NOW - 90 * DAY, 2).render())
    make(tmp_path).clean_up()
    assert counts(path) == [2]


def test_clean_up_drops_lines_outside_the_grammar(tmp_path: Path) -> None:
    good = at(NOW, 7).render()
    path = seed(tmp_path, "garbage", good, "", "2026-12-18 14:03:22 | x | y | 1 | ok")
    make(tmp_path).clean_up()
    assert path.read_text() == good + "\n"


def test_clean_up_keeps_a_future_dated_line(tmp_path: Path) -> None:
    future = at(NOW + 400 * DAY, 5).render()
    path = seed(tmp_path, future)
    make(tmp_path).clean_up()
    assert path.read_text() == future + "\n"


def test_clean_up_removes_a_stale_tmp_file(tmp_path: Path) -> None:
    path = seed(tmp_path, at(NOW, 3).render())
    (tmp_path / "calls.log.tmp").write_text("left by a crash")
    make(tmp_path).clean_up()
    assert not (tmp_path / "calls.log.tmp").exists()
    assert counts(path) == [3]


@unix_only
def test_clean_up_leaves_mode_600(tmp_path: Path) -> None:
    path = seed(tmp_path, at(NOW, 3).render())
    path.chmod(0o644)
    make(tmp_path).clean_up()
    assert mode(path) == 0o600


def test_clean_up_of_a_missing_file_makes_none(tmp_path: Path) -> None:
    make(tmp_path / "log").clean_up()
    assert not (tmp_path / "log" / "calls.log").exists()


def _ten(folder: Path) -> tuple[Path, int]:
    entries = [at(NOW, 10 + n).render() for n in range(10)]
    return seed(folder, *entries), len(entries[0]) + 1


@pytest.mark.parametrize(("delta", "kept"), [(-1, 9), (0, 10), (1, 10)])
def test_clean_up_fits_max_bytes(tmp_path: Path, delta: int, kept: int) -> None:
    path, each = _ten(tmp_path)
    make(tmp_path, max_bytes=10 * each + delta).clean_up()
    assert counts(path) == list(range(20 - kept, 20))
    assert path.stat().st_size <= 10 * each + delta


@pytest.mark.parametrize(("delta", "kept"), [(-1, 9), (0, 10), (1, 10)])
def test_a_new_line_at_max_bytes_boundary(tmp_path: Path, delta: int, kept: int) -> None:
    """max_bytes - 1, max_bytes, max_bytes + 1: the oldest goes only when the new line needs it."""
    path, each = _ten(tmp_path)
    limit = 11 * each + delta
    make(tmp_path, max_bytes=limit).write(at(NOW, 99))
    assert counts(path)[-1] == 99
    assert counts(path)[0] == (10 if delta >= 0 else 11)
    assert len(counts(path)) == kept + 1
    assert path.stat().st_size <= limit


def test_a_line_over_max_bytes_goes_first_when_it_is_the_size_that_counts(tmp_path: Path) -> None:
    path, each = _ten(tmp_path)
    make(tmp_path, max_bytes=2 * each).write(at(NOW, 99))
    assert counts(path) == [19, 99]


def test_daily_clean_up_at_the_first_write_24_hours_after_the_last(tmp_path: Path) -> None:
    clock = [NOW]
    log = CallLog(tmp_path, lambda: clock[0], actions=ACTIONS)
    path = seed(tmp_path, at(NOW - 89 * DAY - datetime.timedelta(hours=1), 1).render())
    clock[0] = NOW + datetime.timedelta(hours=23, minutes=59)  # over 90 days, but no clean-up yet
    log.write(at(clock[0], 2))
    clock[0] = NOW + datetime.timedelta(hours=24)  # 24 hours after the last clean-up: it runs
    log.write(at(clock[0], 3))
    assert counts(path) == [2, 3]
    clock[0] = NOW + datetime.timedelta(hours=25)  # clean-up ran at 24 h: the next is a day away
    log.write(at(clock[0], 4))
    assert counts(path) == [2, 3, 4]


def _slow_fsync(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.fsync

    def slow(fd: int) -> None:
        real(fd)
        time.sleep(0.002)  # widens the window between the read and the replace

    monkeypatch.setattr(os, "fsync", slow)


def test_two_writers_lose_no_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _slow_fsync(monkeypatch)
    folder = tmp_path / "log"
    start = threading.Barrier(2)
    failures: list[BaseException] = []

    def run(tag: int) -> None:
        log = make(folder)
        start.wait()
        try:
            for n in range(30):
                log.write(at(NOW, tag * 100 + n))
                if n % 3 == 0:
                    log.clean_up()
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(tag,)) for tag in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failures == []
    assert sorted(counts(folder / "calls.log")) == sorted(
        tag * 100 + n for tag in (1, 2) for n in range(30)
    )


def _process_writer(folder: str, tag: int) -> None:
    real = os.fsync

    def slow(fd: int) -> None:
        real(fd)
        time.sleep(0.002)

    os.fsync = slow  # type: ignore[assignment]
    log = make(Path(folder))
    for n in range(30):
        log.write(at(NOW, tag * 100 + n))
        if n % 3 == 0:
            log.clean_up()


def test_two_processes_lose_no_line(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_process_writer, args=(str(folder), tag)) for tag in (1, 2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)
    assert [worker.exitcode for worker in workers] == [0, 0]
    assert sorted(counts(folder / "calls.log")) == sorted(
        tag * 100 + n for tag in (1, 2) for n in range(30)
    )


# --- a log that cannot be written (technical spec 2.6 and 2.7) ---

not_root = pytest.mark.skipif(
    is_root(), reason="root ignores file modes, so a read-only file would stay writable"
)
PREFIX = "Call log not writable: "


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def failing_write(monkeypatch: pytest.MonkeyPatch, code: int, path: Path | None = None) -> None:
    def fail(fd: int, data: bytes) -> int:
        raise OSError(code, os.strerror(code), None if path is None else str(path))

    monkeypatch.setattr(call_log_module.os, "write", fail)


@pytest.mark.parametrize("code", [errno.EACCES, errno.ENOSPC, errno.EROFS])
def test_an_os_error_is_one_warning_with_the_errno_name(
    code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "log"
    failing_write(monkeypatch, code)
    with caplog.at_level(logging.WARNING):
        make(folder).write(line())  # nothing is raised
    assert warnings_of(caplog) == [PREFIX + errno.errorcode[code]]
    assert (folder / "calls.failed").exists()


def test_an_os_error_without_an_errno_gets_the_word_unknown(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "log").symlink_to(tmp_path / "real")  # "the log folder is not a real folder"
    with caplog.at_level(logging.WARNING):
        make(tmp_path / "log").write(line())
    assert warnings_of(caplog) == [PREFIX + "UNKNOWN"]


def test_warning_holds_no_path_or_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Row r: the technical log gets the errno name and nothing else."""
    folder = tmp_path / "secret-folder-name"
    failing_write(monkeypatch, errno.EACCES, folder / "calls.log")
    with caplog.at_level(logging.DEBUG):
        make(folder).write(line("read_messages", -1001234567890, 20))
    text = caplog.text
    assert PREFIX + "EACCES" in text
    for forbidden in (
        "secret-folder-name",
        str(tmp_path),
        "1001234567890",
        "read_messages",
        "calls",
    ):
        assert forbidden not in text
    assert all(record.args == ("EACCES",) for record in caplog.records)


def test_held_lock_fails_after_2_s(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Row v: another process holding the lock costs this call 2 s at most, then ELOCKED."""
    wait = 2.0
    folder = tmp_path / "log"
    make(folder).write(line())
    fd = os.open(folder / "calls.lock", os.O_RDWR)
    assert platforms.try_lock(fd)
    # The holder lets go later, so a write that waits (the mutation) ends instead of hanging.
    releaser = threading.Timer(wait + 0.8, os.close, args=(fd,))
    releaser.start()
    try:
        started = time.monotonic()
        with caplog.at_level(logging.WARNING):
            make(folder).write(line("find_chats", "all", 1))
        elapsed = time.monotonic() - started
    finally:
        releaser.join()
    assert wait <= elapsed < wait + 0.3
    assert warnings_of(caplog) == [PREFIX + "ELOCKED"]
    assert (folder / "calls.failed").exists()
    assert "find_chats" not in (folder / "calls.log").read_text()


def test_a_lock_held_for_half_a_second_loses_no_line_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A slow computer: another writer holds the lock for longer than 0.2 s."""
    monkeypatch.setattr(platforms, "system", lambda: "macos")
    folder = tmp_path / "log"
    make(folder).write(line())
    fd = os.open(folder / "calls.lock", os.O_RDWR)
    assert platforms.try_lock(fd)
    releaser = threading.Timer(0.5, os.close, args=(fd,))
    releaser.start()
    try:
        with caplog.at_level(logging.WARNING):
            make(folder).write(line("find_chats", "all", 1))
    finally:
        releaser.join()
    assert counts(folder / "calls.log") == [20, 1]
    assert warnings_of(caplog) == []


@unix_only
def test_failed_marker_is_set_then_cleared_by_the_next_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "log"
    log = make(folder)
    with monkeypatch.context() as broken:
        failing_write(broken, errno.ENOSPC)
        log.write(line())
    assert (folder / "calls.failed").exists()
    assert oct((folder / "calls.failed").stat().st_mode & 0o777) == "0o600"
    log.write(line("find_chats", "all", 2))
    assert not (folder / "calls.failed").exists()


@unix_only
def test_the_start_clean_up_failure_is_a_failed_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "log"
    log = make(folder)
    log.write(line())
    (folder / "calls.log").chmod(0o400)
    if is_root():
        pytest.skip("root ignores file modes")
    with caplog.at_level(logging.WARNING):
        log.clean_up()  # nothing is raised
    assert warnings_of(caplog) == [PREFIX + "EACCES"]
    assert (folder / "calls.failed").exists()


@unix_only
@not_root
def test_clean_up_leaves_read_only_log_alone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Row w: `os.replace` would make a file the owner made read-only writable again."""
    folder = tmp_path / "log"
    log = make(folder)
    old = Line(NOW - 91 * DAY, "read_messages", -5, 1, Outcome.OK)  # a clean-up would drop it
    log.write(old)
    path = folder / "calls.log"
    path.chmod(0o400)
    before = (path.read_text(), path.stat().st_ino)
    with caplog.at_level(logging.WARNING):
        log.clean_up()
        log.write(line())  # and a write is a failed write too
    assert (path.read_text(), path.stat().st_ino) == before
    assert stat.S_IMODE(path.stat().st_mode) == 0o400
    assert not (folder / "calls.log.tmp").exists()
    assert (folder / "calls.failed").exists()


def test_state_ok_before_the_first_line_and_after_one(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    assert call_log_module.state(folder) == "ok"  # no folder yet, the parent is writable
    folder.mkdir()
    assert call_log_module.state(folder) == "ok"
    make(folder).write(line())
    assert call_log_module.state(folder) == "ok"


def test_state_ok_when_the_folder_and_its_parents_can_be_made(tmp_path: Path) -> None:
    """A new home folder: neither `.local` nor `.local/state` exists yet."""
    folder = tmp_path / "home" / ".local" / "state" / "tg-reader"
    (tmp_path / "home").mkdir()
    assert call_log_module.state(folder) == "ok"
    assert not (tmp_path / "home" / ".local").exists()  # the question makes nothing
    make(folder).write(line())
    assert call_log_module.state(folder) == "ok"


def test_state_not_writable_when_a_file_is_in_the_way(tmp_path: Path) -> None:
    (tmp_path / "home").write_text("a file")
    assert call_log_module.state(tmp_path / "home" / "state" / "log") == "not writable"


@unix_only
@not_root
def test_state_not_writable_below_a_read_only_folder(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o500)
    try:
        assert call_log_module.state(home / "state" / "log") == "not writable"
    finally:
        home.chmod(0o700)


def test_state_not_writable_by_marker(tmp_path: Path) -> None:
    """Row n, first mutation: `state` ignores `calls.failed` (the file and the folder are fine)."""
    folder = tmp_path / "log"
    make(folder).write(line())
    (folder / "calls.failed").touch()
    assert call_log_module.state(folder) == "not writable"


@unix_only
@not_root
@pytest.mark.parametrize("case", ["file", "folder", "parent"])
def test_state_not_writable_by_access(case: str, tmp_path: Path) -> None:
    """Row n, second mutation: `state` ignores `os.access` (no marker exists in these cases)."""
    folder = tmp_path / "parent" / "log"
    if case == "file":
        make(folder).write(line())
        (folder / "calls.log").chmod(0o400)
    elif case == "folder":
        folder.mkdir(parents=True)
        folder.chmod(0o500)
    else:
        (tmp_path / "parent").mkdir()
        (tmp_path / "parent").chmod(0o500)
    try:
        assert not (folder / "calls.failed").exists()
        assert call_log_module.state(folder) == "not writable"
    finally:
        for path in (folder, tmp_path / "parent"):
            if path.exists():
                path.chmod(0o700)


def test_state_never_opens_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "log"
    make(folder).write(line())

    def refuse(*args: object, **kwargs: object) -> int:
        raise AssertionError("state must not open anything")

    monkeypatch.setattr(call_log_module.os, "open", refuse)
    assert call_log_module.state(folder) == "ok"
