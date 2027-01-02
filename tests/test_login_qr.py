"""QR sign-in (functional spec 2.1.1): the default way of `tg-reader login`."""

import asyncio
import json
import logging
import signal

import keyring
import pytest
from fakes import FakeTelegram
from test_login import KEY, factory_for, scripted, store

from tg_reader import cli, errors
from tg_reader.commands import login
from tg_reader.errors import ApiKeysRejected, FloodWait, Offline, PasswordWrong, QrExpired
from tg_reader.telegram.models import Me
from tg_reader.terminal import Terminal

URL = "tg://login?token=SYNTHETIC"


class FakeClock:
    """A monotonic clock that moves by `step` seconds on every read."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_default_login_shows_instruction_and_qr_and_asks_no_phone_or_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    log: list[str] = []
    term = scripted(["12345", "hash-secret"], log)

    assert login.run(term, factory_for(fake)) == 0

    out = capsys.readouterr().out
    assert out.startswith(errors.QR_INSTRUCTION + "\n")
    assert "█" in out or "▀" in out
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert log == [f"shown:{errors.PROMPT_API_ID}", f"hidden:{errors.PROMPT_API_HASH}"]
    assert [c[0] for c in fake.calls if c[0] in ("send_code", "sign_in_code")] == []
    stored = json.loads(keyring.get_password(*KEY) or "")
    assert stored == {"api_id": 12345, "api_hash": "hash-secret", "session": "fake-session"}


def test_the_login_url_is_never_printed(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.qr_url = URL
    assert login.run(scripted(["1", "h"], []), factory_for(fake)) == 0
    captured = capsys.readouterr()
    assert "SYNTHETIC" not in captured.out + captured.err
    assert "tg://" not in captured.out + captured.err


def test_expired_code_is_replaced_once_and_then_sign_in_succeeds(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired"), fake.me]
    assert login.run(scripted(["1", "h"], []), factory_for(fake)) == 0
    out = capsys.readouterr().out
    assert fake.qr_start_count == 2
    assert out.count(errors.QR_INSTRUCTION) == 1  # the text is not repeated
    assert out.count("\x1b[") >= 2  # the old code was erased in place
    assert keyring.get_password(*KEY) is not None


def test_two_step_password_is_asked_after_the_scan(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.qr_results = [None]
    log: list[str] = []
    assert login.run(scripted(["1", "h", "pw"], log), factory_for(fake)) == 0
    assert log[-1] == f"hidden:{errors.PROMPT_PASSWORD}"
    assert ("sign_in_password", ("pw",)) in fake.calls


def test_nothing_scanned_for_120_seconds_stops_with_the_timeout_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired")] * 20  # expires every time, never scanned
    fake.qr_expires_in = 30.0
    clock = FakeClock(step=25.0)

    code = login.run(scripted(["1", "h"], []), factory_for(fake), clock=clock)

    out = capsys.readouterr().out
    assert code == 1
    assert out.endswith(errors.QR_TIMEOUT + "\n")
    assert keyring.get_password(*KEY) is None
    assert 1 < fake.qr_start_count < 20
    assert ("log_out", ()) in fake.calls  # best effort end of the unstored session


def test_wait_time_never_passes_the_time_left() -> None:
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired"), fake.me]
    fake.qr_expires_in = 500.0
    login.run(scripted(["1", "h"], []), factory_for(fake), clock=FakeClock(step=50.0))
    waits = [c[1][0] for c in fake.calls if c[0] == "qr_wait"]
    assert all(isinstance(w, float) and w <= 120 for w in waits)


def test_bad_keys_show_no_qr(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["qr_start"] = ApiKeysRejected("ApiIdInvalid")
    assert login.run(scripted(["1", "h"], []), factory_for(fake)) == 1
    out = capsys.readouterr().out
    assert out == errors.API_KEYS_REJECTED + "\n"
    assert keyring.get_password(*KEY) is None


def test_ctrl_c_while_the_qr_is_shown_stores_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()

    async def interrupted(_wait: float) -> Me | None:
        signal.raise_signal(signal.SIGINT)  # asyncio.run turns this into a cancel
        await asyncio.sleep(10)
        return None

    fake.qr_wait = interrupted  # type: ignore[method-assign]
    before = signal.getsignal(signal.SIGINT)
    try:
        assert login.run(scripted(["1", "h"], []), factory_for(fake)) == 130
    finally:
        signal.signal(signal.SIGINT, before)
    assert capsys.readouterr().out.endswith(errors.SIGN_IN_CANCELLED + "\n")
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


def test_only_the_qr_client_is_built_with_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    def fake_connect_client(creds: object, *, receive_updates: bool = False) -> FakeTelegram:
        seen.append(receive_updates)
        return FakeTelegram()

    monkeypatch.setattr(login, "connect_client", fake_connect_client)
    assert login.run(scripted(["1", "h"], []), fake_connect_client) == 0
    assert seen == [True]


def test_code_option_asks_for_the_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTelegram()
    log: list[str] = []
    answers = ["1", "h", "+10000001234", "55555"]
    monkeypatch.setitem(
        cli.HANDLERS,
        "login --code",
        lambda: login.run(scripted(answers, log), factory_for(fake), use_code=True),
    )
    assert cli.main(["login", "--code"]) == 0
    assert f"shown:{errors.PROMPT_PHONE}" in log
    assert fake.qr_start_count == 0


def test_url_never_reaches_stdout_stderr_or_logs(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeTelegram()
    fake.qr_url = URL
    fake.qr_results = [QrExpired("QrExpired"), None]
    assert login.run(scripted(["1", "h", "pw"], []), factory_for(fake)) == 0
    captured = capsys.readouterr()
    for text in (captured.out, captured.err, caplog.text):
        assert "SYNTHETIC" not in text
        assert "tg://" not in text


def _no_qr(out: str) -> bool:
    return errors.QR_INSTRUCTION not in out and "█" not in out and "▀" not in out


@pytest.mark.parametrize("method", ["connect", "qr_start"])
def test_offline_shows_the_offline_text_and_no_qr(
    capsys: pytest.CaptureFixture[str], method: str
) -> None:
    fake = FakeTelegram()
    fake.errors[method] = Offline("ConnectionError")
    assert login.run(scripted(["1", "h"], []), factory_for(fake)) == 1
    out = capsys.readouterr().out
    assert out == errors.OFFLINE + "\n"
    assert _no_qr(out)
    assert keyring.get_password(*KEY) is None


def test_wrong_two_step_password_after_scan_counts_attempts_and_stops(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.qr_results = [None]
    fake.sequences["sign_in_password"] = [PasswordWrong("x")] * 3
    assert login.run(scripted(["1", "h", "a", "b", "c"], []), factory_for(fake)) == 1
    out = capsys.readouterr().out
    assert errors.password_wrong(2) in out
    assert errors.password_wrong(1) in out
    assert out.endswith(errors.TOO_MANY_WRONG_PASSWORDS + "\n")
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


def test_ctrl_c_at_the_password_prompt_after_a_scan_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.qr_results = [None]
    answers = ["1", "h"]

    def input_fn(prompt: str) -> str:
        return answers.pop(0)

    def hidden_fn(prompt: str) -> str:
        if answers:
            return answers.pop(0)
        raise KeyboardInterrupt  # Ctrl-C at the password prompt

    term = Terminal(
        stdin_is_tty=lambda: True,
        stdout_is_tty=lambda: True,
        input_fn=input_fn,
        hidden_fn=hidden_fn,
    )
    assert login.run(term, factory_for(fake)) == 130
    assert capsys.readouterr().out.endswith(errors.SIGN_IN_CANCELLED + "\n")
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


def test_already_signed_in_shows_no_qr(capsys: pytest.CaptureFixture[str]) -> None:
    value = store()
    fake = FakeTelegram()
    assert login.run(scripted([], []), factory_for(fake)) == 0
    out = capsys.readouterr().out
    assert out == errors.already_signed_in("Test User") + "\n"
    assert _no_qr(out)
    assert fake.qr_start_count == 0
    assert keyring.get_password(*KEY) == value


def test_short_flood_wait_at_qr_start_waits_then_shows_the_qr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.errors["qr_start"] = FloodWait(5)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    assert login.run(scripted(["1", "h"], []), factory_for(fake), sleep=sleep) == 0
    out = capsys.readouterr().out
    assert out.startswith(errors.waiting("5 seconds") + "\n" + errors.QR_INSTRUCTION)
    assert slept == [5]


def test_long_flood_wait_at_qr_start_stops_and_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.errors["qr_start"] = FloodWait(300)
    assert login.run(scripted(["1", "h"], []), factory_for(fake)) == 1
    out = capsys.readouterr().out
    assert out == errors.wait_long("5 minutes") + "\n"
    assert _no_qr(out)
    assert keyring.get_password(*KEY) is None


def test_qr_sign_in_with_stored_keys_asks_nothing_and_prints_using_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    keyring.set_password(*KEY, json.dumps({"api_id": 9, "api_hash": "kept-hash", "session": None}))
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired"), fake.me]  # a renewed code must not repeat the text
    log: list[str] = []

    assert login.run(scripted([], log), factory_for(fake)) == 0

    out = capsys.readouterr().out
    assert out.startswith(errors.USING_STORED_KEYS + "\n" + errors.QR_INSTRUCTION)
    assert out.count(errors.USING_STORED_KEYS) == 1
    assert log == []
    assert json.loads(keyring.get_password(*KEY) or "") == {
        "api_id": 9,
        "api_hash": "kept-hash",
        "session": "fake-session",
    }


def sized(term: Terminal, columns: int, lines: int) -> Terminal:
    term.size = lambda: (columns, lines)
    return term


@pytest.mark.parametrize(("columns", "lines"), [(36, 40), (80, 19)], ids=["narrow", "low"])
def test_a_small_window_gets_the_needed_size_and_no_picture(
    capsys: pytest.CaptureFixture[str], columns: int, lines: int
) -> None:
    fake = FakeTelegram()
    fake.qr_url = "tg://login?token=" + "syntheticA" * 4 + "abc"  # 37 columns, 19 lines
    term = sized(scripted(["1", "h"], []), columns, lines)

    assert login.run(term, factory_for(fake)) == 1

    out = capsys.readouterr().out
    assert "█" not in out and "▀" not in out
    assert out.count("\n") == 1
    assert keyring.get_password(*KEY) is None
    assert ("log_out", ()) in fake.calls


def test_the_needed_size_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.qr_url = "tg://login?token=" + "syntheticA" * 4 + "abc"
    term = sized(scripted(["1", "h"], []), 30, 10)
    assert login.run(term, factory_for(fake)) == 1
    assert capsys.readouterr().out == errors.qr_window_too_small(37, 20) + "\n"


@pytest.mark.parametrize("size", [(37, 20), None], ids=["just enough", "unknown"])
def test_the_code_is_drawn_when_it_fits_or_the_size_is_unknown(
    capsys: pytest.CaptureFixture[str], size: tuple[int, int] | None
) -> None:
    fake = FakeTelegram()
    fake.qr_url = "tg://login?token=" + "syntheticA" * 4 + "abc"
    term = scripted(["1", "h"], [])
    term.size = lambda: size
    assert login.run(term, factory_for(fake)) == 0
    assert "▀" in capsys.readouterr().out


def test_a_window_made_small_before_the_renewal_gets_the_line_and_no_broken_picture(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired"), fake.me]
    sizes = [(80, 40), (20, 10)]
    term = scripted(["1", "h"], [])
    term.size = lambda: sizes.pop(0)

    assert login.run(term, factory_for(fake)) == 1

    out = capsys.readouterr().out
    after = out.split("\x1b[J")[1]  # what follows the erase of the first code
    assert "▀" not in after
    assert after.count("\n") == 1
    assert keyring.get_password(*KEY) is None


def test_a_terminal_without_escape_codes_gets_none(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired"), fake.me]
    term = scripted(["1", "h"], [])
    term.env = {"TERM": "dumb"}
    assert login.run(term, factory_for(fake)) == 0
    assert "\x1b" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("env", "colour", "moves"),
    [
        ({"TERM": "xterm-256color"}, True, True),
        ({}, True, True),  # Windows sets no TERM
        ({"NO_COLOR": "1"}, False, True),
        ({"NO_COLOR": ""}, True, True),
        ({"TERM": "dumb"}, False, False),
    ],
)
def test_what_the_terminal_can_show(env: dict[str, str], colour: bool, moves: bool) -> None:
    term = Terminal(env=env)
    assert (term.colour(), term.moves_cursor()) == (colour, moves)
