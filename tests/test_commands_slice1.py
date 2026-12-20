import keyring
import pytest

from tg_reader import cli, secrets_store
from tg_reader.commands import dialogs, login, logout
from tg_reader.terminal import Terminal

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)
NOT_IN_TERMINAL = "This command must be run by you in a terminal window."
NOT_SIGNED_IN = "Not signed in. Run the sign-in command first."
NOTHING_TO_SIGN_OUT = "Not signed in. Nothing to sign out."


def term(stdin: bool = True, stdout: bool = True) -> Terminal:
    return Terminal(stdin_is_tty=lambda: stdin, stdout_is_tty=lambda: stdout)


def test_dialogs_without_terminal_runs_and_says_not_signed_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert dialogs.run() == 1
    assert capsys.readouterr().out == NOT_SIGNED_IN + "\n"


@pytest.mark.parametrize(("stdin", "stdout"), [(False, True), (True, False), (False, False)])
def test_login_without_terminal_refuses_with_exit_2_and_skips_keychain(
    stdin: bool, stdout: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    # A damaged item is deleted by load(); if it survives, the Keychain was not read.
    keyring.set_password(*KEY, "{not json")
    assert login.run(term(stdin, stdout)) == 2
    assert capsys.readouterr().out == NOT_IN_TERMINAL + "\n"
    assert keyring.get_password(*KEY) == "{not json"


def test_logout_with_nothing_stored(capsys: pytest.CaptureFixture[str]) -> None:
    assert logout.run() == 0
    assert capsys.readouterr().out == NOTHING_TO_SIGN_OUT + "\n"


def test_main_dispatches_to_real_dialogs(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == NOT_SIGNED_IN + "\n"


def test_main_dispatches_to_real_logout(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["logout"]) == 0
    assert capsys.readouterr().out == NOTHING_TO_SIGN_OUT + "\n"


def test_main_returns_130_on_ctrl_c(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt() -> int:
        raise KeyboardInterrupt

    monkeypatch.setitem(cli.HANDLERS, "login --code", interrupt)
    assert cli.main(["login", "--code"]) == 130
