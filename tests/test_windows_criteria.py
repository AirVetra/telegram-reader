"""Spec 036, slice 9: the criteria of Windows that no other test covered. They replace the
system with `platforms.system` and need no time zone of the computer, so they run everywhere.

@spec: 036-windows-and-linux
"""

import datetime
from pathlib import Path

import keyring.backends.Windows
import pytest

from tg_reader import call_log, errors, formatting, platforms, secrets_store
from tg_reader.call_log import CallLog, Line, Outcome
from tg_reader.commands import login, status
from tg_reader.telegram.models import MessageInfo
from tg_reader.terminal import Terminal

NOW = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
EAST = datetime.timezone(datetime.timedelta(hours=3))


@pytest.fixture(autouse=True)
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "system", lambda: "windows")


class ThreeHoursEast(datetime.datetime):
    """A moment on a computer whose local zone is UTC+3."""

    def astimezone(self, tz: datetime.tzinfo | None = None) -> datetime.datetime:
        return super().astimezone(tz or EAST)


def test_the_time_of_a_message_is_the_computers_local_time() -> None:  # D5
    moment = ThreeHoursEast(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
    block = formatting.message_block(
        MessageInfo(
            id=1,
            date=moment,
            sender_name="Anna Test",
            sender_username=None,
            reply_to=None,
            forward=None,
            text="hello",
            media_label=None,
            link=None,
        )
    )
    assert block.startswith("#1  2026-12-24 15:00  Anna Test")


def test_the_time_of_a_log_line_is_the_computers_local_time(  # D5
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> "Clock":
            assert tz is None  # local time, not a zone of the reader's choice
            return cls(2026, 12, 24, 15, 0)

    monkeypatch.setattr(call_log.datetime, "datetime", Clock)
    assert call_log._local_now() == Clock(2026, 12, 24, 15, 0)


def test_status_learns_from_a_failed_write_that_the_log_cannot_be_written(  # E4
    tmp_path: Path,
) -> None:
    folder = tmp_path / "log"
    (folder / call_log.LOG_NAME).mkdir(parents=True)  # nothing can be appended to a folder
    log = CallLog(folder, lambda: NOW, actions=["find_chats"])
    log.write(Line(NOW, "find_chats", "-", 1, Outcome.OK))
    assert status._call_log_line(folder) == errors.STATUS_CALL_LOG_NOT_WRITABLE


def test_without_the_credential_manager_nothing_is_asked_and_no_file_is_made(  # B1, B5
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        secrets_store, "ALLOWED_BACKENDS", (keyring.backends.Windows.WinVaultKeyring,)
    )
    home = tmp_path / "home"  # empty; other fixtures put list files next to it
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.chdir(home)

    def nobody(*_: object) -> str:
        raise AssertionError("no question and no connection before the store is checked")

    terminal = Terminal(lambda: True, lambda: True, nobody, nobody)
    assert login.run(terminal, client_factory=nobody) == 1  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "No safe place for the sign-in was found, so nothing was stored." in out
    assert [path for path in home.rglob("*") if path.is_file()] == []
