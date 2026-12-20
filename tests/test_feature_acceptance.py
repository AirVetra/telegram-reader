"""Acceptance tests for the whole feature, driven through `cli.main`.

@spec: 001-signin-chat-picker-allowlist
@regression

These tests cover criteria that cross slices: the owner's journey from "never signed in" to
sign-out, what a stopped or ended sign-in leaves behind, the terminal guard on `login`, and the
Claude Code deny rules. They use only FakeTelegram, the in-memory keyring and temp files.
"""

import fnmatch
import json
from pathlib import Path

import keyring
import pytest
from fakes import FakeTelegram
from test_login import scripted

from tg_reader import cli, errors, secrets_store
from tg_reader.commands import dialogs, login, logout, status
from tg_reader.errors import ApiKeysRejected, CodeWrong, Offline
from tg_reader.telegram.models import ChatInfo, ChatKind, Me
from tg_reader.terminal import Terminal

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)
REPO = Path(__file__).resolve().parents[1]
API_HASH = "API-HASH-CANARY"
CODE = "CODE-CANARY"
TWO_STEP = "TWO_STEP-CANARY"
SESSION = "SESSION-CANARY"
HEAD = ["12345", API_HASH, "+10000001234"]


def wire(monkeypatch: pytest.MonkeyPatch, fake: FakeTelegram, answers: list[str], log: list[str]):
    """Point the three CLI handlers at `fake` and a scripted terminal."""
    monkeypatch.setitem(
        cli.HANDLERS, "login", lambda: login.run(scripted(answers, log), lambda _: fake)
    )
    monkeypatch.setitem(
        cli.HANDLERS,
        "login --code",
        lambda: login.run(scripted(answers, log), lambda _: fake, use_code=True),
    )
    monkeypatch.setitem(cli.HANDLERS, "dialogs", lambda: dialogs.run(lambda _: fake))
    monkeypatch.setitem(cli.HANDLERS, "logout", lambda: logout.run(lambda _: fake))
    monkeypatch.setitem(
        cli.HANDLERS, "logout --all", lambda: logout.run(lambda _: fake, remove_keys=True)
    )
    monkeypatch.setitem(cli.HANDLERS, "status", lambda: status.run(lambda _: fake))


def stored_item() -> dict[str, object] | None:
    raw = keyring.get_password(*KEY)
    return None if raw is None else json.loads(raw)


def test_owner_journey_sign_in_chat_list_sign_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake = FakeTelegram()
    fake.password_needed = True
    fake.session = SESSION
    fake.dialogs = [
        ChatInfo(11, ChatKind.SAVED_MESSAGES, "Me", None, False),
        ChatInfo(-1002, ChatKind.CHANNEL, "Renamed News", "news", False),
        ChatInfo(33, ChatKind.PERSON, "Zed", None, True),
    ]
    log: list[str] = []
    answers = [*HEAD, CODE, TWO_STEP]
    wire(monkeypatch, fake, answers, log)

    # Never signed in: the chat list says so and shows nothing.
    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"

    # First sign-in with a two-step password: keys first, API hash and password hidden.
    assert cli.main(["login", "--code"]) == 0
    login_out = capsys.readouterr().out
    assert log == [
        "shown:API ID: ",
        "hidden:API hash: ",
        "shown:Phone number (international format, starting with +): ",
        "shown:Login code: ",
        "hidden:Two-step password: ",
    ]
    assert login_out == f"{errors.CODE_NOTICE}\nSigned in as Test User (+•••••••1234).\n"
    stored = json.loads(keyring.get_password(*KEY) or "")
    assert stored == {"api_id": 12345, "api_hash": API_HASH, "session": SESSION}

    # Chat list: every chat, no marks, a plain count.
    assert cli.main(["dialogs"]) == 0
    dialogs_out = capsys.readouterr().out
    assert dialogs_out.splitlines() == [
        "11  saved messages  Me",
        "-1002  channel  Renamed News  @news",
        "33  person  Zed  archived",
        "3 chats",
    ]

    # Signing in again changes nothing and asks for nothing.
    calls_before = [name for name, _ in fake.calls]
    assert cli.main(["login", "--code"]) == 0
    assert (
        capsys.readouterr().out
        == "Already signed in as Test User. Sign out first to use another account.\n"
    )
    assert [name for name, _ in fake.calls].count("send_code") == calls_before.count("send_code")
    assert len(log) == 5

    # Sign-out: session ended on Telegram, app keys kept.
    assert cli.main(["logout"]) == 0
    logout_out = capsys.readouterr().out
    assert logout_out == errors.SIGNED_OUT + "\n"
    assert ("log_out", ()) in fake.calls
    assert json.loads(keyring.get_password(*KEY) or "null")["session"] is None  # keys kept

    # After sign-out the chat list is closed; the app keys stay.
    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"

    # A new sign-in reuses the kept app keys: it says so and asks only for phone, code, password.
    log.clear()
    answers.extend(["+10000001234", CODE, TWO_STEP])
    assert cli.main(["login", "--code"]) == 0
    relogin_out = capsys.readouterr().out
    assert relogin_out == (
        f"{errors.USING_STORED_KEYS}\n{errors.CODE_NOTICE}\n"
        "Signed in as Test User (+•••••••1234).\n"
    )
    assert log == [
        "shown:Phone number (international format, starting with +): ",
        "shown:Login code: ",
        "hidden:Two-step password: ",
    ]
    stored = json.loads(keyring.get_password(*KEY) or "")
    assert stored == {"api_id": 12345, "api_hash": API_HASH, "session": SESSION}

    # No command ever printed a secret, and no file in the temp folder holds one.
    shown = login_out + dialogs_out + logout_out + relogin_out
    for secret in (API_HASH, CODE, TWO_STEP, SESSION, "+10000001234"):
        assert secret not in shown
    for path in tmp_path.rglob("*"):
        if path.is_file():
            content = path.read_text(encoding="utf-8")
            assert not any(s in content for s in (API_HASH, CODE, TWO_STEP, SESSION))


def test_owner_journey_with_the_default_qr_sign_in(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.1.1, 2.3 and 2.5 end to end: `login` with no option signs in by QR code."""
    fake = FakeTelegram()
    fake.session = SESSION
    fake.dialogs = [ChatInfo(11, ChatKind.SAVED_MESSAGES, "Me", None, False)]
    log: list[str] = []
    wire(monkeypatch, fake, ["12345", API_HASH, "54321", API_HASH], log)
    seen: list[str] = []

    def run(*argv: str) -> tuple[int, str]:
        code = cli.main(list(argv))
        captured = capsys.readouterr()
        seen.append(captured.out + captured.err)
        return code, captured.out

    # First sign-in: keys, then the instruction and a QR code, then the scan (scripted).
    code, out = run("login")
    assert code == 0
    assert log == [f"shown:{errors.PROMPT_API_ID}", f"hidden:{errors.PROMPT_API_HASH}"]
    assert out.startswith(errors.QR_INSTRUCTION + "\n")
    assert "█" in out or "▀" in out
    assert out.endswith("Signed in as Test User (+•••••••1234).\n")
    assert fake.qr_start_count == 1
    assert not {"send_code", "sign_in_code"} & {name for name, _ in fake.calls}
    stored = json.loads(keyring.get_password(*KEY) or "")
    assert stored == {"api_id": 12345, "api_hash": API_HASH, "session": SESSION}

    # Signed in: the chat list works.
    code, out = run("dialogs")
    assert (code, out.splitlines()) == (0, ["11  saved messages  Me", "1 chat"])

    # Login again: "Already signed in", no code requested and no QR code shown.
    code, out = run("login")
    assert code == 0
    assert out == errors.already_signed_in("Test User") + "\n"
    assert "█" not in out and "▀" not in out
    assert fake.qr_start_count == 1
    assert len(log) == 2  # nothing was asked

    # Sign-out keeps the app keys; then the chat list is closed.
    code, out = run("logout")
    assert (code, out) == (0, errors.SIGNED_OUT + "\n")
    assert json.loads(keyring.get_password(*KEY) or "null")["session"] is None  # keys kept
    assert run("dialogs") == (1, errors.NOT_SIGNED_IN + "\n")

    # A new sign-in reuses the keys: "Using..." once, no API ID or API hash asked, a new QR code.
    log.clear()
    code, out = run("login")
    assert code == 0
    assert out.startswith(errors.USING_STORED_KEYS + "\n" + errors.QR_INSTRUCTION + "\n")
    assert out.count(errors.USING_STORED_KEYS) == 1
    assert log == []
    assert fake.qr_start_count == 2
    stored = json.loads(keyring.get_password(*KEY) or "")
    assert stored == {"api_id": 12345, "api_hash": API_HASH, "session": SESSION}

    # No output ever held a secret or the tg://login URL text.
    everything = "".join(seen)
    for secret in (API_HASH, SESSION, "tg://login", "SYNTHETIC", "+10000001234"):
        assert secret not in everything


def test_stopped_sign_in_leaves_nothing_and_next_login_asks_for_keys_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [CodeWrong("PhoneCodeInvalid")] * 3
    log: list[str] = []
    wire(monkeypatch, fake, [*HEAD, "1", "2", "3"], log)

    assert cli.main(["login", "--code"]) == 1
    assert capsys.readouterr().out.endswith(errors.CODE_TOO_MANY + "\n")
    assert keyring.get_password(*KEY) is None

    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"

    fresh: list[str] = []
    wire(monkeypatch, FakeTelegram(), [*HEAD, "55555"], fresh)
    assert cli.main(["login", "--code"]) == 0
    assert fresh[:2] == [f"shown:{errors.PROMPT_API_ID}", f"hidden:{errors.PROMPT_API_HASH}"]


def test_session_ended_on_phone_is_cleared_by_chat_list_and_login_reuses_keys(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    log: list[str] = []
    wire(monkeypatch, fake, [*HEAD, "55555"], log)
    assert cli.main(["login", "--code"]) == 0
    capsys.readouterr()

    fake.me = None  # the owner ended the session in Settings -> Devices
    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == errors.SIGN_IN_INVALID + "\n"
    assert json.loads(keyring.get_password(*KEY) or "null")["session"] is None  # keys kept

    fake.me = Me("Test", "User", "+10000001234")
    fresh: list[str] = []
    wire(monkeypatch, fake, ["+10000001234", "55555", TWO_STEP], fresh)
    assert cli.main(["login", "--code"]) == 0
    assert errors.USING_STORED_KEYS in capsys.readouterr().out
    assert not any(errors.PROMPT_API_ID in entry for entry in fresh)


def test_login_started_outside_a_terminal_refuses_and_asks_for_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    keyring.set_password(*KEY, "{not json")  # a damaged item is deleted if the Keychain is read
    asked: list[str] = []

    def never(prompt: str) -> str:
        asked.append(prompt)
        raise AssertionError(f"asked outside a terminal: {prompt}")

    term = Terminal(
        stdin_is_tty=lambda: False, stdout_is_tty=lambda: True, input_fn=never, hidden_fn=never
    )
    assert (
        login.run(term, lambda _: pytest.fail("no Telegram call outside a terminal"), use_code=True)
        == 2
    )
    assert capsys.readouterr().out == "This command must be run by you in a terminal window.\n"
    assert asked == []
    assert keyring.get_password(*KEY) == "{not json"


def _deny_patterns() -> list[str]:
    settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
    rules = settings["permissions"]["deny"]
    # Approximation of Claude Code's matching: the rule text with "*" as a wildcard.
    return [r.removeprefix("Bash(").removesuffix(")") for r in rules if r.startswith("Bash(")]


@pytest.mark.parametrize(
    "command",
    [
        "tg-reader login",
        "tg-reader login --code",
        "uv run tg-reader login",
        "uv run --directory /repo tg-reader login",
        "/repo/.venv/bin/tg-reader login",
        "python -m tg_reader login",
        "uv run python -m tg_reader login",
        'security find-generic-password -s "Telegram Reader" -w',
        "script -q /dev/null bash",
    ],
)
def test_claude_code_deny_rules_cover_every_way_to_run_sign_in(command: str) -> None:
    assert any(fnmatch.fnmatchcase(command, p) for p in _deny_patterns())


@pytest.mark.parametrize(
    "command",
    [
        "uv run tg-reader dialogs",
        "uv run tg-reader status",
        "uv run tg-reader logout",
        "git commit -m 'docs: mention tg-reader login in the guide'",
        "echo 'run tg-reader login yourself'",
    ],
)
def test_claude_code_deny_rules_allow_other_commands_and_mere_mentions(command: str) -> None:
    # Spec 001 amendment: Claude may run dialogs, status and logout, and a command
    # whose text only mentions the sign-in command must not be blocked.
    assert not any(fnmatch.fnmatchcase(command, p) for p in _deny_patterns())


# changed on purpose by spec 020: "Call log: ok" is the last line of these two
STATUS_NO_YES = [errors.STATUS_SIGNED_IN_NO, errors.STATUS_KEYS_YES, errors.STATUS_CALL_LOG_OK]
STATUS_NO_NO = [errors.STATUS_SIGNED_IN_NO, errors.STATUS_KEYS_NO, errors.STATUS_CALL_LOG_OK]


def test_status_tracks_sign_in_sign_out_and_sign_out_all_without_leaking(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.1, 2.5, 2.8 and 2.4: `status` confirms every step, `logout --all` leaves nothing."""
    fake = FakeTelegram()
    fake.session = SESSION
    log: list[str] = []
    wire(monkeypatch, fake, ["12345", API_HASH, "54321", API_HASH], log)
    seen: list[str] = []

    def run(*argv: str) -> tuple[int, list[str]]:
        code = cli.main(list(argv))
        captured = capsys.readouterr()
        seen.append(captured.out + captured.err)
        return code, captured.out.splitlines()

    # Nothing stored: two lines, and Telegram is not contacted.
    assert run("status") == (0, STATUS_NO_NO)
    assert fake.calls == []

    assert run("login")[0] == 0
    assert run("status") == (
        0,
        [
            errors.STATUS_SIGNED_IN_YES,
            errors.STATUS_KEYS_YES,
            errors.status_sessions(1),
            errors.STATUS_PREMIUM_NO,  # changed on purpose by spec 030
            errors.excluded_chats_line(0, 0, 0),
            errors.STATUS_MODE_OPEN,  # changed on purpose by spec 015
            errors.STATUS_CALL_LOG_OK,  # changed on purpose by spec 020
        ],
    )

    # Sign-out keeps the app keys: status shows it and the next sign-in asks for no keys.
    assert run("logout") == (0, [errors.SIGNED_OUT])
    assert run("status") == (0, STATUS_NO_YES)
    log.clear()
    assert run("login")[0] == 0
    assert errors.USING_STORED_KEYS in seen[-1]
    assert log == []

    # logout --all: the app keys go too, nothing is left in the Keychain.
    assert run("logout", "--all") == (0, [errors.SIGNED_OUT_ALL])
    assert keyring.get_password(*KEY) is None
    assert run("status") == (0, STATUS_NO_NO)
    assert run("logout", "--all") == (0, [errors.NOT_SIGNED_IN_SIGN_OUT])
    log.clear()
    assert run("login")[0] == 0
    assert log[:2] == [f"shown:{errors.PROMPT_API_ID}", f"hidden:{errors.PROMPT_API_HASH}"]

    everything = "".join(seen)
    for secret in (API_HASH, SESSION, "tg://login", "+10000001234"):
        assert secret not in everything


def test_keys_only_state_sign_out_variants_and_status_through_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.5: not signed in with app keys stored; plain `logout` keeps them, `--all` removes."""
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash=API_HASH))
    wire(monkeypatch, FakeTelegram(), [], [])
    assert cli.main(["logout"]) == 0
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN_SIGN_OUT_KEYS_KEPT + "\n"
    assert stored_item() == {"api_id": 1, "api_hash": API_HASH, "session": None}
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == STATUS_NO_YES
    assert cli.main(["logout", "--all"]) == 0
    assert capsys.readouterr().out == errors.KEYS_REMOVED + "\n"
    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize("flag", [[], ["--all"]], ids=["logout", "logout_all"])
def test_session_ended_on_phone_then_sign_out_status_and_reuse_of_keys(
    flag: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.5 and 2.8: a session ended elsewhere is cleaned; keys kept unless --all."""
    fake = FakeTelegram()
    wire(monkeypatch, fake, ["12345", API_HASH, "54321", API_HASH], [])
    assert cli.main(["login"]) == 0
    capsys.readouterr()

    fake.me = None  # the owner ended the session in Settings -> Devices
    assert cli.main(["logout", *flag]) == 1
    assert capsys.readouterr().out == errors.SIGN_IN_INVALID + "\n"
    assert not any(name == "log_out" for name, _ in fake.calls)
    if flag:
        assert keyring.get_password(*KEY) is None
    else:
        assert cli.main(["status"]) == 0
        assert capsys.readouterr().out.splitlines() == STATUS_NO_YES


def test_status_for_an_ended_session_clears_it_and_keeps_the_keys(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    wire(monkeypatch, fake, ["12345", API_HASH, "54321", API_HASH], [])
    assert cli.main(["login"]) == 0
    capsys.readouterr()
    fake.me = None
    assert cli.main(["status"]) == 1
    assert capsys.readouterr().out.splitlines() == [errors.SIGN_IN_INVALID, *STATUS_NO_YES]
    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"


@pytest.mark.parametrize("flag", [[], ["--all"]], ids=["logout", "logout_all"])
def test_offline_sign_out_keeps_the_sign_in_and_status_works_again_when_online(
    flag: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.5 and 2.8: no internet means nothing is removed; the owner is still signed in."""
    fake = FakeTelegram()
    wire(monkeypatch, fake, ["12345", API_HASH, "54321", API_HASH], [])
    assert cli.main(["login"]) == 0
    capsys.readouterr()
    before = stored_item()

    fake.errors["connect"] = Offline("ConnectionError")
    assert cli.main(["logout", *flag]) == 1
    assert capsys.readouterr().out == errors.OFFLINE_SIGN_OUT + "\n"
    assert stored_item() == before

    fake.errors["connect"] = Offline("ConnectionError")
    assert cli.main(["status"]) == 1
    assert capsys.readouterr().out == errors.OFFLINE + "\n"
    assert stored_item() == before

    assert cli.main(["status"]) == 0  # back online: signed in, no new sign-in needed
    assert capsys.readouterr().out.splitlines()[0] == errors.STATUS_SIGNED_IN_YES


def test_stopped_sign_in_with_stored_keys_keeps_them_and_the_next_login_reuses_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.2: a stopped attempt keeps keys stored before it, stores no sign-in."""
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash=API_HASH))
    fake = FakeTelegram()
    fake.sequences["sign_in_code"] = [CodeWrong("PhoneCodeInvalid")] * 3
    log: list[str] = []
    wire(monkeypatch, fake, ["+10000001234", "1", "2", "3"], log)

    assert cli.main(["login", "--code"]) == 1
    out = capsys.readouterr().out
    assert out.startswith(errors.USING_STORED_KEYS + "\n")
    assert out.endswith(errors.CODE_TOO_MANY + "\n")
    assert stored_item() == {"api_id": 1, "api_hash": API_HASH, "session": None}

    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == STATUS_NO_YES
    assert cli.main(["dialogs"]) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"

    log.clear()
    wire(monkeypatch, FakeTelegram(), ["+10000001234", "55555"], log)
    assert cli.main(["login", "--code"]) == 0
    assert capsys.readouterr().out.startswith(errors.USING_STORED_KEYS + "\n")
    assert not any(errors.PROMPT_API_ID in entry for entry in log)


@pytest.mark.parametrize("command", ["login", "status", "dialogs"])
def test_rejected_stored_keys_are_removed_by_every_command_and_login_asks_again(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 2.1 and 2.8: rejected stored app keys are removed and reported; next login asks."""
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash=API_HASH, session=SESSION))
    fake = FakeTelegram()
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")
    wire(monkeypatch, fake, [], [])
    assert cli.main([command]) == 1
    assert capsys.readouterr().out.endswith(errors.API_KEYS_STORED_REJECTED + "\n")
    assert keyring.get_password(*KEY) is None

    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == STATUS_NO_NO
    log: list[str] = []
    wire(monkeypatch, FakeTelegram(), ["12345", API_HASH, "54321", API_HASH], log)
    assert cli.main(["login"]) == 0
    assert log[:2] == [f"shown:{errors.PROMPT_API_ID}", f"hidden:{errors.PROMPT_API_HASH}"]
