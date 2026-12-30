import json
import logging
import signal
import threading
from collections.abc import Callable

import keyring
import keyring.errors
import pytest
from fakes import FakeTelegram

from tg_reader import errors, secrets_store
from tg_reader.commands import login
from tg_reader.errors import (
    ApiKeysRejected,
    CodeExpired,
    CodeWrong,
    Offline,
    PasswordWrong,
    PhoneRejected,
    PhoneUnregistered,
    SignInLimited,
    TgError,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import Me
from tg_reader.telegram.reader import TelegramPort
from tg_reader.terminal import Terminal

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)


def scripted(answers: list[str], log: list[str]) -> Terminal:
    def input_fn(prompt: str) -> str:
        log.append(f"shown:{prompt}")
        return answers.pop(0)

    def hidden_fn(prompt: str) -> str:
        log.append(f"hidden:{prompt}")
        return answers.pop(0)

    return Terminal(
        stdin_is_tty=lambda: True,
        stdout_is_tty=lambda: True,
        input_fn=input_fn,
        hidden_fn=hidden_fn,
    )


def factory_for(fake: FakeTelegram) -> Callable[[Credentials], TelegramPort]:
    return lambda creds: fake


def test_happy_path_signs_in_and_writes_keychain_item(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    log: list[str] = []
    term = scripted(["12345", "hash-secret", "+10000001234", "55555"], log)

    assert login.run(term, factory_for(fake), use_code=True) == 0

    out = capsys.readouterr().out
    assert "Telegram sent a login code." in out
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert [entry.split(":")[0] for entry in log] == ["shown", "hidden", "shown", "shown"]
    stored = json.loads(keyring.get_password(*KEY) or "")
    assert stored == {"api_id": 12345, "api_hash": "hash-secret", "session": "fake-session"}
    assert "hash-secret" not in out


def store(session: str = "old-session") -> str:
    value = json.dumps({"api_id": 1, "api_hash": "old-hash", "session": session})
    keyring.set_password(*KEY, value)
    return value


def test_already_signed_in_shows_message_and_requests_no_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    before = store()
    log: list[str] = []

    assert login.run(scripted([], log), factory_for(fake), use_code=True) == 0

    assert capsys.readouterr().out == (
        "Already signed in as Test User. Sign out first to use another account.\n"
    )
    assert "send_code" not in [name for name, _ in fake.calls]
    assert log == []
    assert keyring.get_password(*KEY) == before


def test_ended_session_clears_only_the_session_then_signs_in_with_kept_keys(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    store()
    fake.me = None  # the stored session was ended elsewhere
    log: list[str] = []
    answers = ["+10000001234", "55555"]  # no API ID and no API hash: the keys are kept

    seen: list[str | None] = []
    original = fake.send_code

    async def send_code(phone: str) -> str:
        fake.me = Me("Test", "User", "+10000001234")  # the new sign-in works
        seen.append(keyring.get_password(*KEY))
        return await original(phone)

    fake.send_code = send_code  # type: ignore[method-assign]

    assert login.run(scripted(answers, log), factory_for(fake), use_code=True) == 0

    out = capsys.readouterr().out
    # order: "no longer valid", then "Using the app keys...", then the sign-in itself
    assert out.startswith(errors.SIGN_IN_INVALID + "\n" + errors.USING_STORED_KEYS + "\n")
    assert out.count(errors.USING_STORED_KEYS) == 1
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert log == [f"shown:{errors.PROMPT_PHONE}", f"shown:{errors.PROMPT_CODE}"]
    # before the new sign-in finished the item held the keys and no session
    assert json.loads(seen[0] or "") == {"api_id": 1, "api_hash": "old-hash", "session": None}
    assert json.loads(keyring.get_password(*KEY) or "") == {
        "api_id": 1,
        "api_hash": "old-hash",
        "session": "fake-session",
    }


def store_keys_only() -> str:
    value = json.dumps({"api_id": 1, "api_hash": "old-hash", "session": None})
    keyring.set_password(*KEY, value)
    return value


def test_nothing_stored_asks_for_the_keys_and_saves_only_after_success(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    log: list[str] = []

    assert (
        login.run(
            scripted(["7", "h", "+10000001234", "55555"], log), factory_for(fake), use_code=True
        )
        == 0
    )

    out = capsys.readouterr().out
    assert errors.USING_STORED_KEYS not in out
    assert log[:2] == [f"shown:{errors.PROMPT_API_ID}", f"hidden:{errors.PROMPT_API_HASH}"]
    assert json.loads(keyring.get_password(*KEY) or "")["api_id"] == 7


@pytest.mark.parametrize("use_code", [False, True], ids=["qr", "code"])
def test_keys_only_uses_stored_keys_without_a_network_check_first(
    use_code: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    store_keys_only()
    log: list[str] = []
    answers = ["+10000001234", "55555"] if use_code else []
    factory_creds: list[Credentials] = []

    def factory(creds: Credentials) -> TelegramPort:
        factory_creds.append(creds)
        return fake

    assert login.run(scripted(answers, log), factory, use_code=use_code) == 0

    out = capsys.readouterr().out
    assert out.startswith(errors.USING_STORED_KEYS + "\n")
    assert out.count(errors.USING_STORED_KEYS) == 1  # printed once in both ways
    assert not any(entry.endswith((errors.PROMPT_API_ID, errors.PROMPT_API_HASH)) for entry in log)
    assert "get_me" not in [name for name, _ in fake.calls]  # no check before the sign-in
    assert [c.api_id for c in factory_creds] == [1] and factory_creds[0].api_hash == "old-hash"
    assert json.loads(keyring.get_password(*KEY) or "")["session"] == "fake-session"


def test_ended_session_but_clearing_it_fails_stops_with_the_keychain_text(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeTelegram()
    fake.me = None
    before = store()

    def refuse(*args: object) -> None:
        raise keyring.errors.PasswordSetError("refused")

    monkeypatch.setattr(keyring.get_keyring(), "set_password", refuse)

    assert login.run(scripted([], []), factory_for(fake), use_code=True) == 1

    assert capsys.readouterr().out == errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT + "\n"
    assert keyring.get_password(*KEY) == before
    assert "send_code" not in [name for name, _ in fake.calls]


@pytest.mark.parametrize(
    ("method", "use_code"),
    [("connect", False), ("connect", True), ("qr_start", False), ("send_code", True)],
    ids=["connect-qr", "connect-code", "first-request-qr", "send-code"],
)
def test_rejected_stored_keys_delete_the_item_and_stop(
    method: str, use_code: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    store_keys_only()
    fake.errors[method] = ApiKeysRejected("ApiIdInvalid")
    answers = ["+10000001234"] if use_code else []

    assert login.run(scripted(answers, []), factory_for(fake), use_code=use_code) == 1

    assert capsys.readouterr().out == (
        errors.USING_STORED_KEYS + "\n" + errors.API_KEYS_STORED_REJECTED + "\n"
    )
    assert keyring.get_password(*KEY) is None


def test_rejected_stored_keys_found_while_checking_the_session_delete_the_item(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    store()
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")

    assert login.run(scripted([], []), factory_for(fake), use_code=True) == 1

    assert capsys.readouterr().out == errors.API_KEYS_STORED_REJECTED + "\n"
    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize("method", ["connect", "send_code"])
def test_rejected_typed_keys_use_the_old_text_and_store_nothing(
    method: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors[method] = ApiKeysRejected("ApiIdInvalid")

    assert (
        login.run(scripted(["1", "h", "+10000001234"], []), factory_for(fake), use_code=True) == 1
    )

    assert capsys.readouterr().out == errors.API_KEYS_REJECTED + "\n"
    assert keyring.get_password(*KEY) is None


def test_ctrl_c_with_keys_only_stored_keeps_the_item_and_does_not_say_nothing_was_stored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    before = store_keys_only()

    with pytest.raises(KeyboardInterrupt):
        login.run(interrupting([]), factory_for(fake), use_code=True)  # Ctrl-C at the phone

    out = capsys.readouterr().out
    assert "Nothing was stored" not in out
    assert keyring.get_password(*KEY) == before


def test_stored_item_while_offline_keeps_item_and_stops(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.errors["connect"] = Offline("x")
    before = store()

    assert login.run(scripted([], []), factory_for(fake), use_code=True) == 1

    assert capsys.readouterr().out == (
        "Could not reach Telegram. Check your internet connection and try again.\n"
    )
    assert keyring.get_password(*KEY) == before


def interrupting(answers: list[str]) -> Terminal:
    """Answers the scripted prompts, then raises Ctrl-C at the next one."""

    def input_fn(prompt: str) -> str:
        if not answers:
            raise KeyboardInterrupt
        return answers.pop(0)

    def hidden_fn(prompt: str) -> str:
        return input_fn(prompt)

    return Terminal(
        stdin_is_tty=lambda: True,
        stdout_is_tty=lambda: True,
        input_fn=input_fn,
        hidden_fn=hidden_fn,
    )


def test_ctrl_c_at_api_id_prompt_stores_nothing_and_skips_log_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()

    assert login.run(interrupting([]), factory_for(fake), use_code=True) == 130

    assert capsys.readouterr().out == "Sign-in cancelled. Nothing was stored.\n"
    assert "log_out" not in [name for name, _ in fake.calls]
    assert keyring.get_password(*KEY) is None


def test_ctrl_c_at_code_prompt_logs_out_and_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.errors["log_out"] = Offline("x")  # a failing cleanup must not mask the cancel text

    term = interrupting(["12345", "hash-secret", "+10000001234"])
    assert login.run(term, factory_for(fake), use_code=True) == 130

    out = capsys.readouterr().out
    assert out.endswith("Sign-in cancelled. Nothing was stored.\n")
    assert "log_out" in [name for name, _ in fake.calls]
    assert keyring.get_password(*KEY) is None


def test_prompt_order_and_hidden_prompts_with_two_step_password(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.password_needed = True
    log: list[str] = []
    term = scripted(["12345", "hash-secret", "+10000001234", "55555", "pw-secret"], log)

    assert login.run(term, factory_for(fake), use_code=True) == 0

    assert log == [
        "shown:API ID: ",
        "hidden:API hash: ",
        "shown:Phone number (international format, starting with +): ",
        "shown:Login code: ",
        "hidden:Two-step password: ",
    ]
    out = capsys.readouterr().out
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert "pw-secret" not in out
    assert "hash-secret" not in out
    assert [name for name, _ in fake.calls if name == "sign_in_password"] == ["sign_in_password"]


def test_phone_without_plus_is_asked_again_without_network_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    answers = ["12345", "h", "10000001234", "+10000001234", "55555"]

    assert login.run(scripted(answers, []), factory_for(fake), use_code=True) == 0

    out = capsys.readouterr().out
    assert "Enter the number in international format, starting with +.\n" in out
    assert [n for n, _ in fake.calls].count("send_code") == 1


def test_keychain_is_empty_until_the_moment_of_writing() -> None:
    fake = FakeTelegram()
    seen: list[str | None] = []
    original = fake.export_session

    def export_session() -> str:
        seen.append(keyring.get_password(*KEY))  # the write comes right after this
        return original()

    fake.export_session = export_session  # type: ignore[method-assign]
    answers = ["12345", "h", "+10000001234", "55555"]

    assert login.run(scripted(answers, []), factory_for(fake), use_code=True) == 0

    assert seen == [None]
    assert keyring.get_password(*KEY) is not None


@pytest.mark.parametrize(
    ("method", "password_needed", "error"),
    [
        ("sign_in_code", False, TgError("Boom")),
        ("sign_in_password", True, TgError("Boom")),
    ],
)
def test_failed_sign_in_stores_nothing(
    method: str, password_needed: bool, error: Exception
) -> None:
    fake = FakeTelegram()
    fake.password_needed = password_needed
    fake.errors[method] = error  # type: ignore[assignment]
    answers = ["12345", "h", "+10000001234", "55555", "pw"]

    assert login.run(scripted(answers, []), factory_for(fake), use_code=True) == 1

    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize(
    ("prompt_no", "log_out_expected"),
    [(0, False), (1, False), (2, False), (3, True), (4, True)],
    ids=["api-id", "api-hash", "phone", "code", "password"],
)
def test_ctrl_c_at_each_prompt(
    prompt_no: int, log_out_expected: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.password_needed = True
    answers = ["12345", "h", "+10000001234", "55555", "pw"][:prompt_no]

    assert login.run(interrupting(answers), factory_for(fake), use_code=True) == 130

    assert capsys.readouterr().out.endswith("Sign-in cancelled. Nothing was stored.\n")
    assert ("log_out" in [name for name, _ in fake.calls]) is log_out_expected
    assert keyring.get_password(*KEY) is None


def test_real_sigint_during_code_prompt_cancels_and_logs_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    release = threading.Event()
    original_send_code = fake.send_code

    async def send_code(phone: str) -> str:
        code_hash = await original_send_code(phone)
        signal.raise_signal(signal.SIGINT)  # asyncio.run turns this into a cancel
        return code_hash

    fake.send_code = send_code  # type: ignore[method-assign]
    answers = ["12345", "h", "+10000001234"]

    def input_fn(prompt: str) -> str:
        if answers:
            return answers.pop(0)
        release.wait(10)  # the code prompt stays open until the test ends
        raise KeyboardInterrupt

    term = Terminal(
        stdin_is_tty=lambda: True,
        stdout_is_tty=lambda: True,
        input_fn=input_fn,
        hidden_fn=input_fn,
    )
    before = signal.getsignal(signal.SIGINT)
    try:
        assert login.run(term, factory_for(fake), use_code=True) == 130
    finally:
        release.set()
        signal.signal(signal.SIGINT, before)

    assert capsys.readouterr().out.endswith("Sign-in cancelled. Nothing was stored.\n")
    assert "log_out" in [name for name, _ in fake.calls]
    assert keyring.get_password(*KEY) is None
    assert signal.getsignal(signal.SIGINT) is before


def test_no_secret_in_stdout_stderr_or_logs(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeTelegram()
    fake.password_needed = True
    fake.session = "SESSION-STRING-SECRET"
    secrets = ["API-HASH-SECRET", "99887", "PASSWORD-SECRET", "SESSION-STRING-SECRET"]
    answers = ["12345", secrets[0], "+10000001234", secrets[1], secrets[2]]

    assert login.run(scripted(answers, []), factory_for(fake), use_code=True) == 0

    captured = capsys.readouterr()
    everything = captured.out + captured.err + caplog.text
    for secret in [*secrets, "+10000001234"]:
        assert secret not in everything
    assert "+•••••••1234" in captured.out


WRONG_CODE = CodeWrong("PhoneCodeInvalid")
WRONG_PASSWORD = PasswordWrong("PasswordHashInvalid")
HEAD = ["12345", "h", "+10000001234"]


def sign_in_calls(fake: FakeTelegram, name: str) -> int:
    return [n for n, _ in fake.calls].count(name)


def test_wrong_code_twice_then_right_shows_attempts_left_and_signs_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [WRONG_CODE, WRONG_CODE, None]
    log: list[str] = []

    assert login.run(scripted([*HEAD, "1", "2", "3"], log), factory_for(fake), use_code=True) == 0

    out = capsys.readouterr().out
    first = "That code is not correct. Try again (attempts left: 2).\n"
    second = "That code is not correct. Try again (attempts left: 1).\n"
    assert first + second in out
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert log.count("shown:Login code: ") == 3
    assert keyring.get_password(*KEY) is not None


def test_wrong_code_three_times_stops_and_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [WRONG_CODE, WRONG_CODE, WRONG_CODE]
    log: list[str] = []

    assert login.run(scripted([*HEAD, "1", "2", "3"], log), factory_for(fake), use_code=True) == 1

    out = capsys.readouterr().out
    assert out.endswith(
        "Too many wrong codes. Sign-in stopped. Run the sign-in command again to get a new code.\n"
    )
    assert log.count("shown:Login code: ") == 3
    assert sign_in_calls(fake, "log_out") == 1  # tech spec 2.4 step 7: any failure
    assert keyring.get_password(*KEY) is None


def test_expired_code_yes_sends_new_code_and_resets_attempts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    # wrong, expired, then three fresh attempts: wrong, wrong, right
    fake.sequences["sign_in_code"] = [WRONG_CODE, CodeExpired("x"), WRONG_CODE, WRONG_CODE, None]
    log: list[str] = []
    answers = [*HEAD, "1", "2", "y", "3", "4", "5"]

    assert login.run(scripted(answers, log), factory_for(fake), use_code=True) == 0

    out = capsys.readouterr().out
    assert "shown:That code has expired. Send a new code? (y/n) " in log
    assert sign_in_calls(fake, "send_code") == 2
    # the counter is back at 3: the first wrong code after "y" shows 2 left, not 1
    assert out.count("Try again (attempts left: 2).") == 2
    assert out.count("Telegram sent a login code.") == 2
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")


def test_expired_code_no_stops(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [CodeExpired("x")]

    assert login.run(scripted([*HEAD, "1", "n"], []), factory_for(fake), use_code=True) == 1

    out = capsys.readouterr().out
    assert out.endswith("Sign-in stopped. Run the sign-in command again when you are ready.\n")
    assert sign_in_calls(fake, "send_code") == 1
    assert sign_in_calls(fake, "log_out") == 1
    assert keyring.get_password(*KEY) is None


def test_wrong_password_three_times_stops_with_counter(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.password_needed = True
    fake.sequences["sign_in_password"] = [WRONG_PASSWORD] * 3
    log: list[str] = []

    assert (
        login.run(scripted([*HEAD, "1", "p1", "p2", "p3"], log), factory_for(fake), use_code=True)
        == 1
    )

    out = capsys.readouterr().out
    assert "That password is not correct. Try again (attempts left: 2).\n" in out
    assert "That password is not correct. Try again (attempts left: 1).\n" in out
    assert out.endswith(
        "Too many wrong passwords. Sign-in stopped. Run the sign-in command again.\n"
    )
    assert log.count("hidden:Two-step password: ") == 3
    assert "p1" not in out
    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize("prompt_no", [3, 4, 6])
def test_ctrl_c_at_reasked_code_yn_and_password_prompts(
    prompt_no: int, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.password_needed = True
    # prompts: ..., code(wrong), code(expired), y/n, code, password(wrong), password
    fake.sequences["sign_in_code"] = [WRONG_CODE, CodeExpired("x"), None]
    fake.sequences["sign_in_password"] = [WRONG_PASSWORD]
    answers = [*HEAD, "1", "2", "y", "3", "p1", "p2"]
    # prompt_no counts after the three header answers
    cut = 3 + {3: 1, 4: 3, 6: 5}[prompt_no]

    assert login.run(interrupting(answers[:cut]), factory_for(fake), use_code=True) == 130

    assert capsys.readouterr().out.endswith("Sign-in cancelled. Nothing was stored.\n")
    assert sign_in_calls(fake, "log_out") == 1
    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize(
    ("method", "error", "text", "log_out"),
    [
        (
            "send_code",
            PhoneRejected("x"),
            "Telegram did not accept this phone number. "
            "Check it and run the sign-in command again.",
            True,
        ),
        (
            "sign_in_code",
            PhoneUnregistered("x"),
            "This phone number has no Telegram account. "
            "Check it and run the sign-in command again.",
            True,
        ),
        (
            "send_code",
            ApiKeysRejected("x"),
            "Telegram did not accept the API ID or API hash. "
            "Check them at my.telegram.org and run the sign-in command again.",
            True,
        ),
        (
            "connect",
            Offline("x"),
            "Could not reach Telegram. Check your internet connection and try again.",
            False,
        ),
        (
            "send_code",
            SignInLimited("x"),
            "Telegram is limiting sign-in attempts. Try again later.",
            True,
        ),
        (
            "send_code",
            TgError("SomeOtherError"),
            "Telegram returned an error (SomeOtherError). Nothing was changed.",
            True,
        ),
    ],
    ids=["phone", "no-account", "api-keys", "offline", "limited", "other"],
)
def test_sign_in_problem_shows_exact_text_and_stores_nothing(
    method: str, error: TgError, text: str, log_out: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors[method] = error
    log: list[str] = []

    assert login.run(scripted([*HEAD, "55555"], log), factory_for(fake), use_code=True) == 1

    out = capsys.readouterr().out
    assert out.endswith(text + "\n")
    assert log[:3] == [  # app keys and phone were asked before the failure
        "shown:API ID: ",
        "hidden:API hash: ",
        "shown:Phone number (international format, starting with +): ",
    ]
    assert ("log_out" in [n for n, _ in fake.calls]) is log_out
    assert keyring.get_password(*KEY) is None


def test_keychain_save_failure_logs_out_and_keeps_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeTelegram()

    def refuse(*args: object) -> None:
        raise keyring.errors.PasswordSetError("refused")

    monkeypatch.setattr(keyring.get_keyring(), "set_password", refuse)

    assert login.run(scripted([*HEAD, "55555"], []), factory_for(fake), use_code=True) == 1

    assert capsys.readouterr().out.endswith(errors.KEYCHAIN_SAVE_FAILED + "\n")
    assert [n for n, _ in fake.calls].count("log_out") == 1
    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize(
    ("sequences", "answers", "text", "log_out"),
    [
        # no internet while the code is checked
        ({"sign_in_code": [Offline("x")]}, ["1"], errors.OFFLINE, True),
        # a failure while sending the new code after "y"
        (
            {"sign_in_code": [CodeExpired("x")], "send_code": [None, SignInLimited("x")]},
            ["1", "y"],
            errors.SIGN_IN_LIMITED,
            True,
        ),
        # password step: other Telegram error, and no internet
        ({"sign_in_password": [TgError("Boom")]}, ["1", "p"], errors.telegram_error("Boom"), True),
        ({"sign_in_password": [Offline("x")]}, ["1", "p"], errors.OFFLINE, True),
    ],
    ids=["offline-at-code", "resend-fails", "password-other", "password-offline"],
)
def test_failures_at_later_steps_end_with_exit_1_and_store_nothing(
    sequences: dict[str, list[TgError | None]],
    answers: list[str],
    text: str,
    log_out: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.password_needed = "sign_in_password" in sequences
    fake.sequences.update(sequences)

    assert login.run(scripted([*HEAD, *answers], []), factory_for(fake), use_code=True) == 1

    assert capsys.readouterr().out.endswith(text + "\n")
    assert ("log_out" in [n for n, _ in fake.calls]) is log_out
    assert keyring.get_password(*KEY) is None


def test_an_api_id_of_thousands_of_digits_is_asked_again(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """More digits than Python turns into a number."""
    log: list[str] = []
    answers = ["9" * 6000, "7", "h", "+10000001234", "55555"]

    assert login.run(scripted(answers, log), factory_for(FakeTelegram()), use_code=True) == 0

    assert log[:2] == [f"shown:{errors.PROMPT_API_ID}"] * 2
    assert json.loads(keyring.get_password(*KEY) or "")["api_id"] == 7
    assert "99999" not in capsys.readouterr().out
