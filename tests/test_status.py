from pathlib import Path

import keyring
import pytest
from conftest import is_root, unix_only
from fakes import FakeTelegram

from tg_reader import cli, errors, secrets_store
from tg_reader.access import FolderRule
from tg_reader.commands import status
from tg_reader.errors import (
    ApiKeysRejected,
    FloodWait,
    KeychainSaveFailed,
    NotAnswering,
    Offline,
    TgError,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelegramPort

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)
API_HASH = "h" * 32
SESSION = "secret-session-string"
SIGNED = Credentials(api_id=1, api_hash=API_HASH, session=SESSION)


def run(fake: FakeTelegram, creds: Credentials | None = SIGNED) -> int:
    if creds is not None:
        secrets_store.save(creds)

    async def no_sleep(_: float) -> None:
        return None

    return status.run(lambda _: fake, no_sleep)


def no_client(_: Credentials) -> TelegramPort:
    pytest.fail("no client may be built")


def test_nothing_stored(capsys: pytest.CaptureFixture[str]) -> None:
    assert status.run(no_client) == 0
    # changed on purpose by spec 020: "Call log: ok" is the last line
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: no",
        "App keys stored: no",
        "Call log: ok",
    ]


def test_damaged_item_counts_as_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    keyring.set_password(*KEY, "not json")
    assert status.run(no_client) == 0
    # changed on purpose by spec 020: "Call log: ok" is the last line
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: no",
        "App keys stored: no",
        "Call log: ok",
    ]


def test_keys_only(capsys: pytest.CaptureFixture[str]) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash=API_HASH))
    assert status.run(no_client) == 0
    # changed on purpose by spec 020: "Call log: ok" is the last line
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: no",
        "App keys stored: yes",
        "Call log: ok",
    ]


def test_signed_in_online(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.session_count = 2
    assert run(fake) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: yes",
        "App keys stored: yes",
        "Telegram Reader sessions in the Devices list: 2",
        # changed on purpose by spec 030: the Premium line follows the sessions line
        "Telegram Premium: no",
        "Excluded chats: 0 (by number: 0, by folder: 0)",
        # changed on purpose by spec 015: the new line "Access mode: open" comes last
        "Access mode: open",
        # changed on purpose by spec 020: "Call log: ok" is the last line
        "Call log: ok",
    ]
    assert ("count_sessions", (1,)) in fake.calls
    assert ("disconnect", ()) in fake.calls


def test_session_ended_clears_session_keeps_keys(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.me = None
    assert run(fake) == 1
    assert capsys.readouterr().out.splitlines() == [
        errors.SIGN_IN_INVALID,
        "Signed in: no",
        "App keys stored: yes",
        # changed on purpose by spec 020: "Call log: ok" is the last line
        "Call log: ok",
    ]
    assert secrets_store.load() == Credentials(api_id=1, api_hash=API_HASH, session=None)
    assert ("disconnect", ()) in fake.calls


def test_session_ended_and_keychain_refuses_clear(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(failed: str | None = None) -> Credentials | None:
        raise KeychainSaveFailed("KeychainSaveFailed")

    monkeypatch.setattr(secrets_store, "clear_session", refuse)
    fake = FakeTelegram()
    fake.me = None
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT + "\n"


@pytest.mark.parametrize("where", ["connect", "get_me", "count_sessions"])
def test_a_failing_telegram_keeps_item(where: str, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors[where] = NotAnswering("NotAnswering")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.NOT_ANSWERING + "\n"
    assert secrets_store.load() == SIGNED


@pytest.mark.parametrize("where", ["connect", "get_me", "count_sessions"])
def test_offline_keeps_item(where: str, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors[where] = Offline("x")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.OFFLINE + "\n"
    assert secrets_store.load() == SIGNED
    assert ("disconnect", ()) in fake.calls


def test_long_flood_wait_prints_no_partial_status(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["count_sessions"] = FloodWait(3600)
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.wait_long("1 hour") + "\n"


def test_short_flood_wait_then_success(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["get_me"] = FloodWait(5)
    assert run(fake) == 0
    assert capsys.readouterr().out.splitlines() == [
        errors.waiting("5 seconds"),
        "Signed in: yes",
        "App keys stored: yes",
        "Telegram Reader sessions in the Devices list: 1",
        # changed on purpose by spec 030: the Premium line follows the sessions line
        "Telegram Premium: no",
        "Excluded chats: 0 (by number: 0, by folder: 0)",
        # changed on purpose by spec 015: the new line "Access mode: open" comes last
        "Access mode: open",
        # changed on purpose by spec 020: "Call log: ok" is the last line
        "Call log: ok",
    ]


def test_other_telegram_error(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["count_sessions"] = TgError("RpcCallFail")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.telegram_error("RpcCallFail") + "\n"


def test_rejected_stored_keys_are_removed(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.API_KEYS_STORED_REJECTED + "\n"
    assert keyring.get_password(*KEY) is None
    assert ("disconnect", ()) in fake.calls


def test_ctrl_c_exits_130_without_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Interrupted(FakeTelegram):
        async def count_sessions(self, api_id: int) -> int:
            raise KeyboardInterrupt

    secrets_store.save(SIGNED)
    fake = Interrupted()
    monkeypatch.setitem(cli.HANDLERS, "status", lambda: status.run(lambda _: fake))
    assert cli.main(["status"]) == 130
    captured = capsys.readouterr()
    assert captured.out + captured.err == ""
    assert keyring.get_password(*KEY) is not None
    assert ("disconnect", ()) in fake.calls


def test_nothing_secret_or_device_related_is_printed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    # Marked strings that a real authorizations list would carry; the port returns a count only.
    fake.device_marks = ["DEVICE-MARK", "10.9.8.7", "COUNTRY-MARK"]  # type: ignore[attr-defined]
    assert run(fake) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Signed in: yes",
        "App keys stored: yes",
        "Telegram Reader sessions in the Devices list: 1",
        # changed on purpose by spec 030: the Premium line follows the sessions line
        "Telegram Premium: no",
        "Excluded chats: 0 (by number: 0, by folder: 0)",
        # changed on purpose by spec 015: the new line "Access mode: open" comes last
        "Access mode: open",
        # changed on purpose by spec 020: "Call log: ok" is the last line
        "Call log: ok",
    ]
    for secret in (API_HASH, SESSION, "DEVICE-MARK", "10.9.8.7", "COUNTRY-MARK", "Test"):
        assert secret not in captured.out + captured.err


# --- Excluded chats line (spec 002, functional 2.5, tech 2.7) -----------------------------

CLUB = ChatInfo(-4, ChatKind.GROUP, "Club", None, False)
TEAM = ChatInfo(-5, ChatKind.GROUP, "Team", None, False)
ALICE = ChatInfo(3, ChatKind.PERSON, "Alice", None, False, contact=True)


def run_listed(fake: FakeTelegram, tmp_path: Path, list_text: str | None) -> int:
    secrets_store.save(SIGNED)
    path = tmp_path / "excluded-chats.txt"
    if list_text is not None:
        path.write_text(list_text, encoding="utf-8")

    async def no_sleep(_: float) -> None:
        return None

    return status.run(lambda _: fake, no_sleep, exclusion_path=path)


def last_line(capsys: pytest.CaptureFixture[str]) -> str:
    # changed on purpose by spec 015 and spec 020: the excluded line is third to last now
    return capsys.readouterr().out.splitlines()[-3]


def test_excluded_line_counts_by_number_and_by_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work", groups=True)]
    # CLUB is listed by number and sits in the folder: counted once, under "by number".
    fake.dialogs = [ALICE, CLUB, TEAM]
    assert run_listed(fake, tmp_path, "-4 Club\n-999 matches no chat\nfolder: Work\n") == 0
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: yes",
        "App keys stored: yes",
        "Telegram Reader sessions in the Devices list: 1",
        # changed on purpose by spec 030: the Premium line follows the sessions line
        "Telegram Premium: no",
        "Excluded chats: 2 (by number: 1, by folder: 1)",
        # spec 054: -999 is a basic group number that the chat list does not hold
        errors.lost_excluded_groups(1),
        # changed on purpose by spec 015: the new line "Access mode: open" comes last
        "Access mode: open",
        # changed on purpose by spec 020: "Call log: ok" is the last line
        "Call log: ok",
    ]


# Changed on purpose (fail closed): a missing list refuses
# (tests/test_missing_exclusion_list.py). Old: test_empty_or_missing_list_says_zero_without_...
def test_empty_list_says_zero_without_a_dialog_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for text in ("", "# only a comment\n\n"):
        fake = FakeTelegram()
        assert run_listed(fake, tmp_path, text) == 0
        assert last_line(capsys) == "Excluded chats: 0 (by number: 0, by folder: 0)"
        assert "list_dialogs" not in [name for name, _ in fake.calls]
        assert "list_folders" not in [name for name, _ in fake.calls]


def test_broken_list_shows_the_problem_instead_and_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    assert run_listed(fake, tmp_path, "-4\nClient X\n") == 0
    out = capsys.readouterr().out.splitlines()
    # changed on purpose by spec 015 and spec 020: "Access mode: open" and "Call log: ok" follow
    assert out[-3] == errors.exclusion_problem(2, errors.EXCLUSION_NO_CHAT_NUMBER)
    assert not any(line.startswith("Excluded chats") for line in out)
    assert "list_dialogs" not in [name for name, _ in fake.calls]


def test_unknown_folder_shows_the_problem_instead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work")]
    assert run_listed(fake, tmp_path, "folder: Wrok\n") == 0
    assert last_line(capsys) == errors.exclusion_problem(1, errors.exclusion_unknown_folder("Wrok"))


def test_unreadable_folders_show_the_folders_text_instead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors["list_folders"] = TgError("RpcCallFail")
    assert run_listed(fake, tmp_path, "folder: Work\n") == 0
    assert last_line(capsys) == errors.FOLDERS_UNREADABLE


def test_not_signed_in_shows_no_excluded_line_and_reads_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "excluded-chats.txt").write_text("-4\n", encoding="utf-8")
    assert status.run(no_client, exclusion_path=tmp_path / "excluded-chats.txt") == 0
    # changed on purpose by spec 020: "Call log: ok" is the last line
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: no",
        "App keys stored: no",
        "Call log: ok",
    ]


def test_excluded_line_has_no_chat_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [CLUB]
    assert run_listed(fake, tmp_path, "-4 Secret Client Name\n") == 0
    out = capsys.readouterr().out
    assert "Club" not in out
    assert "Secret" not in out


# --- The "Call log" line (spec 020, technical spec 2.7) ------------------------------------


def run_with_log(fake: FakeTelegram | None, folder: Path, creds: Credentials | None) -> int:
    if creds is not None:
        secrets_store.save(creds)

    async def no_sleep(_: float) -> None:
        return None

    factory = no_client if fake is None else (lambda _: fake)
    return status.run(factory, no_sleep, call_log_folder=folder)


def ended_session() -> FakeTelegram:
    fake = FakeTelegram()
    fake.me = None
    return fake


@unix_only
@pytest.mark.parametrize(
    ("path", "exit_code"), [("not signed in", 0), ("signed in", 0), ("sign-in ended", 1)]
)
@pytest.mark.parametrize("how", ["ok before any line", "marker", "read-only file"])
def test_call_log_line_is_last_on_the_three_paths(
    path: str,
    exit_code: int,
    how: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "log"
    expected = errors.STATUS_CALL_LOG_OK
    if how == "marker":
        folder.mkdir()
        (folder / "calls.failed").touch()
        expected = errors.STATUS_CALL_LOG_NOT_WRITABLE
    elif how == "read-only file":
        if is_root():
            pytest.skip("root ignores file modes")
        folder.mkdir()
        (folder / "calls.log").write_text("x\n")
        (folder / "calls.log").chmod(0o400)
        expected = errors.STATUS_CALL_LOG_NOT_WRITABLE
    match path:
        case "not signed in":
            code = run_with_log(None, folder, None)
        case "signed in":
            code = run_with_log(FakeTelegram(), folder, SIGNED)
        case _:
            code = run_with_log(ended_session(), folder, SIGNED)
    assert code == exit_code
    assert capsys.readouterr().out.splitlines()[-1] == expected


def test_call_log_line_is_not_added_to_error_only_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors["get_me"] = Offline()
    assert run_with_log(fake, tmp_path / "log", SIGNED) == 1
    assert "Call log" not in capsys.readouterr().out


def test_call_log_line_uses_the_default_folder_when_none_is_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert status.run(no_client) == 0  # conftest points `default_folder` into a temp folder
    assert capsys.readouterr().out.splitlines()[-1] == errors.STATUS_CALL_LOG_OK
