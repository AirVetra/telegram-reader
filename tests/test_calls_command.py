"""`tg-reader calls [days]` (technical spec 2.8): synthetic log lines in a temporary folder, a
fixed clock (18 December 2026, 14:03:22) and an injected terminal. No real log is touched."""

import asyncio
import datetime
from pathlib import Path

import pytest
from call_log_world import logged_server
from conftest import is_root, unix_only
from fakes import FakeTelegram

from tg_reader import cli, errors
from tg_reader.commands import calls
from tg_reader.terminal import Terminal

NOW = datetime.datetime(2026, 12, 18, 14, 3, 22)
OWNER = Terminal(stdin_is_tty=lambda: True, stdout_is_tty=lambda: True)
REFUSAL = "The call log can be read only in the owner's own terminal.\n"
BAD_DAYS = "Ask for between 1 and 90 days.\n"


def stamp(days_ago: float) -> str:
    return (NOW - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")


def entry(days_ago: float, action: str = "read_messages", chat: str = "-5", count: int = 3) -> str:
    return f"{stamp(days_ago)} | {action} | {chat} | {count} | ok"


def write_log(folder: Path, *lines: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calls.log").write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")


@pytest.fixture(autouse=True)
def not_in_claude_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDECODE", raising=False)


def read(folder: Path, words: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = calls.run(words, folder=folder, terminal=OWNER, now=lambda: NOW)
    return code, capsys.readouterr().out


@pytest.mark.parametrize("words", [[], ["30"], ["-x"], ["--help"], ["0"], ["abc"]])
@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty", "claude_code"),
    [(False, True, False), (True, False, False), (False, False, False), (True, True, True)],
)
def test_program_gets_only_the_refusal(
    words: list[str],
    stdin_tty: bool,
    stdout_tty: bool,
    claude_code: bool,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Functional 2.2: a program gets the refusal and nothing else, before the words are looked
    at and before the file is opened (the folder here does not even exist)."""
    if claude_code:
        monkeypatch.setenv("CLAUDECODE", "1")
    terminal = Terminal(stdin_is_tty=lambda: stdin_tty, stdout_is_tty=lambda: stdout_tty)
    folder = tmp_path / "missing"
    assert calls.run(words, folder=folder, terminal=terminal, now=lambda: NOW) == 2
    assert capsys.readouterr().out == REFUSAL
    assert not folder.exists()


def test_program_through_the_cli_gets_only_the_refusal(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    for words in (["-x"], ["--help"], []):
        assert cli.main(["calls", *words]) == 2
        captured = capsys.readouterr()
        assert (captured.out, captured.err) == (REFUSAL, "")


@pytest.mark.parametrize("word", ["0", "91", "2.5", "-3", "abc", "", "1e1", "\u0663", "+5"])
def test_days_outside_1_to_90_refused(
    word: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(tmp_path, entry(1))
    assert read(tmp_path, [word], capsys) == (2, BAD_DAYS)


@pytest.mark.parametrize("words", [["1", "2"], ["--help"], ["-x"]])
def test_other_words_refused(
    words: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert read(tmp_path, words, capsys) == (2, BAD_DAYS)


@pytest.mark.parametrize("word", [" 30 ", "1", "90", "007"])
def test_good_days_accepted(word: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_log(tmp_path, entry(1))
    code, out = read(tmp_path, [word], capsys)
    assert code == 0
    assert BAD_DAYS not in out


def test_window_keeps_a_line_exactly_n_days_old(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(tmp_path, entry(2.0001, count=1), entry(2, count=2), entry(1, count=3))
    code, out = read(tmp_path, ["2"], capsys)
    assert code == 0
    assert out.splitlines()[:2] == [entry(2, count=2), entry(1, count=3)]


def test_one_day_says_day(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_log(tmp_path, entry(5))
    assert read(tmp_path, ["1"], capsys) == (0, "No calls in the last 1 day.\n")


def test_empty_and_missing_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert read(tmp_path / "none", [], capsys) == (0, "No calls in the last 7 days.\n")
    write_log(tmp_path)
    assert read(tmp_path, ["30"], capsys) == (0, "No calls in the last 30 days.\n")


def test_lines_not_understood_come_last(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_log(tmp_path, "free text", entry(1, count=4), "2026-12-18 | x", "another one")
    code, out = read(tmp_path, [], capsys)
    assert code == 0
    assert out.splitlines()[-1] == "Lines not understood: 3."
    assert out.splitlines()[-2] == "Total: 1"
    write_log(tmp_path, "free text")
    assert read(tmp_path, [], capsys) == (
        0,
        "No calls in the last 7 days.\nLines not understood: 1.\n",
    )


def test_counts_block_in_tool_list_order_then_unknown_actions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(
        tmp_path,
        entry(3, "unread_chats", "all"),
        entry(3, "zeta_tool", "-"),
        entry(2, "find_chats", "-"),
        entry(2, "alpha_tool", "-"),
        entry(1, "unread_chats", "all"),
        entry(1, "read_messages"),
        entry(1, "zeta_tool", "-"),
    )
    code, out = read(tmp_path, [], capsys)
    assert code == 0
    lines = out.splitlines()
    assert lines[:7] == [
        entry(3, "unread_chats", "all"),
        entry(3, "zeta_tool", "-"),
        entry(2, "find_chats", "-"),
        entry(2, "alpha_tool", "-"),
        entry(1, "unread_chats", "all"),
        entry(1, "read_messages"),
        entry(1, "zeta_tool", "-"),
    ]
    assert lines[7:] == [
        "",
        "Calls per action:",
        "find_chats: 1",
        "read_messages: 1",
        "unread_chats: 2",
        "zeta_tool: 2",
        "alpha_tool: 1",
        "Total: 7",
    ]


def test_tool_order_is_the_servers_order(tmp_path: Path) -> None:
    server, _ = logged_server(FakeTelegram(), tmp_path)  # the log folder is in tmp_path
    names = [tool.name for tool in asyncio.run(server.list_tools())]
    assert tuple(names) == calls.TOOL_ORDER


def test_unreadable_log_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "calls.log").mkdir()  # a folder where the file should be
    assert read(tmp_path, [], capsys) == (1, "The call log cannot be read.\n")


@unix_only
@pytest.mark.skipif(is_root(), reason="root can read any file")
def test_unreadable_by_permission(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_log(tmp_path, entry(1))
    (tmp_path / "calls.log").chmod(0)
    try:
        assert read(tmp_path, [], capsys) == (1, "The call log cannot be read.\n")
    finally:
        (tmp_path / "calls.log").chmod(0o600)


def test_texts_live_in_errors() -> None:
    assert REFUSAL.strip() == errors.CALLS_NOT_OWNER
    assert BAD_DAYS.strip() == errors.CALLS_BAD_DAYS
