import os

import pytest

from tg_reader.errors import NotInTerminal, message_for
from tg_reader.terminal import Terminal


def make(stdin: bool, stdout: bool, answer: str = "") -> Terminal:
    return Terminal(
        stdin_is_tty=lambda: stdin,
        stdout_is_tty=lambda: stdout,
        input_fn=lambda _prompt: answer,
        hidden_fn=lambda _prompt: "hidden-" + answer,
    )


def test_require_tty_passes_when_both_are_terminals() -> None:
    make(True, True).require_tty()


@pytest.mark.parametrize(("stdin", "stdout"), [(False, True), (True, False), (False, False)])
def test_require_tty_refuses_without_terminal(stdin: bool, stdout: bool) -> None:
    with pytest.raises(NotInTerminal) as info:
        make(stdin, stdout).require_tty()
    assert message_for(info.value) == "This command must be run by you in a terminal window."


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("y", True), ("Y", True), (" yes ", True), ("n", False), ("", False), ("maybe", False)],
)
def test_confirm(answer: str, expected: bool) -> None:
    assert make(True, True, answer).confirm("Send? ") is expected


def test_ask_and_ask_hidden_use_their_own_functions() -> None:
    term = make(True, True, "abc")
    assert term.ask("q ") == "abc"
    assert term.ask_hidden("h ") == "hidden-abc"


@pytest.mark.parametrize(
    ("stdin", "stdout", "env", "expected"),
    [
        (True, True, {}, True),
        (True, True, {"CLAUDECODE": "1"}, False),  # Claude Code's shell: program mode
        (False, True, {}, False),
        (True, False, {}, False),
    ],
)
def test_owner_mode_needs_both_terminals_and_no_claudecode(
    stdin: bool, stdout: bool, env: dict[str, str], expected: bool
) -> None:
    terminal = Terminal(stdin_is_tty=lambda: stdin, stdout_is_tty=lambda: stdout)
    assert terminal.is_owner_mode(env) is expected


def test_the_real_window_counts_before_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("LINES", "60")
    monkeypatch.setattr(os, "get_terminal_size", lambda *_: os.terminal_size((55, 21)))
    assert Terminal().size() == (55, 21)


@pytest.mark.parametrize("answer", [OSError(), os.terminal_size((0, 0))], ids=["none", "zero"])
def test_the_variables_count_when_the_window_does_not_say(
    monkeypatch: pytest.MonkeyPatch, answer: OSError | os.terminal_size
) -> None:
    def ask(*_: object) -> os.terminal_size:
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("LINES", "60")
    monkeypatch.setattr(os, "get_terminal_size", ask)
    assert Terminal().size() == (200, 60)
