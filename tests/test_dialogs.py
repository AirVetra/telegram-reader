import io
from pathlib import Path

import keyring
import pytest
from fakes import FakeTelegram

from tg_reader import cli, errors, secrets_store
from tg_reader.access import FolderRule
from tg_reader.commands import dialogs
from tg_reader.errors import ApiKeysRejected, KeychainSaveFailed, Offline, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelegramPort

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)


def run(fake: FakeTelegram) -> int:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))

    def factory(_: Credentials) -> TelegramPort:
        return fake

    return dialogs.run(factory)


def test_one_line_per_chat_in_exact_format(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.dialogs = [
        ChatInfo(1, ChatKind.SAVED_MESSAGES, "Me", None, False),
        ChatInfo(2, ChatKind.BOT, "Helper", "helper_bot", False),
        ChatInfo(3, ChatKind.PERSON, "Alice", None, True),
        ChatInfo(-4, ChatKind.GROUP, "Club", None, False),
        ChatInfo(-1000000000005, ChatKind.SUPERGROUP, "Big", "big", True),
        ChatInfo(-1000000000006, ChatKind.CHANNEL, "News", "news", False),
    ]
    assert run(fake) == 0
    assert capsys.readouterr().out.splitlines() == [
        "1  saved messages  Me",
        "2  bot  Helper  @helper_bot",
        "3  person  Alice  archived",
        "-4  group  Club",
        "-1000000000005  supergroup  Big  @big  archived",
        "-1000000000006  channel  News  @news",
        "6 chats",
    ]
    assert ("disconnect", ()) in fake.calls


def test_empty_name_shows_no_name(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(7, ChatKind.PERSON, "", None, False)]
    assert run(fake) == 0
    assert capsys.readouterr().out.splitlines()[0] == "7  person  (no name)"


def test_footer_singular_and_zero(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(7, ChatKind.PERSON, "A", None, False)]
    run(fake)
    assert capsys.readouterr().out.splitlines()[-1] == "1 chat"
    fake.dialogs = []
    run(fake)
    assert capsys.readouterr().out == "0 chats\n"


def test_session_ended_clears_session_and_keeps_keys(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.me = None
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.SIGN_IN_INVALID + "\n"
    assert secrets_store.load() == Credentials(api_id=1, api_hash="h" * 32, session=None)
    assert ("list_dialogs", ()) not in fake.calls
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
    assert ("disconnect", ()) in fake.calls


def test_keys_only_item_says_not_signed_in_and_builds_no_client(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32))

    def no_client(_: Credentials) -> TelegramPort:
        pytest.fail("no client for a keys-only item")

    assert dialogs.run(no_client) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"
    assert secrets_store.load() == Credentials(api_id=1, api_hash="h" * 32)


@pytest.mark.parametrize("where", ["connect", "get_me", "list_dialogs"])
def test_offline_keeps_item(where: str, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors[where] = Offline("x")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.OFFLINE + "\n"
    assert keyring.get_password(*KEY) is not None
    assert ("disconnect", ()) in fake.calls


def test_other_error_uses_table_text(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["list_dialogs"] = TgError("ChatAdminRequired")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.telegram_error("ChatAdminRequired") + "\n"


def test_offline_then_reconnect_lists_chats_with_same_item(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(7, ChatKind.PERSON, "A", None, False)]
    fake.errors["connect"] = Offline("x")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.OFFLINE + "\n"
    stored = keyring.get_password(*KEY)
    assert stored is not None
    # Connection is back: same stored item, no sign-in step.
    assert dialogs.run(lambda _: fake) == 0
    assert capsys.readouterr().out == "7  person  A\n1 chat\n"
    assert keyring.get_password(*KEY) == stored
    assert not any(name in ("send_code", "sign_in_code") for name, _ in fake.calls)


def test_session_ended_then_next_run_says_not_signed_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTelegram()
    fake.me = None
    assert run(fake) == 1
    capsys.readouterr()
    assert dialogs.run(lambda _: fake) == 1
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN + "\n"


def test_ctrl_c_exits_130_without_traceback_and_keeps_item(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Interrupted(FakeTelegram):
        async def list_dialogs(self) -> list[ChatInfo]:
            raise KeyboardInterrupt

    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    fake = Interrupted()
    # `cli.main` calls `dialogs.run()`; give it our factory.
    monkeypatch.setitem(cli.HANDLERS, "dialogs", lambda: dialogs.run(lambda _: fake))
    assert cli.main(["dialogs"]) == 130
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out + captured.err
    assert keyring.get_password(*KEY) is not None
    assert ("disconnect", ()) in fake.calls


def test_output_never_says_allowed(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.dialogs = [
        ChatInfo(1, ChatKind.PERSON, "Alice", None, False),
        ChatInfo(-2, ChatKind.GROUP, "Club", None, True),
    ]
    assert run(fake) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "2 chats"
    assert "allowed" not in out.lower()


def test_runs_without_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # not a TTY
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(7, ChatKind.PERSON, "A", None, False)]
    assert run(fake) == 0
    assert capsys.readouterr().out == "7  person  A\n1 chat\n"


def test_rejected_stored_keys_are_removed(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeTelegram()
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")
    assert run(fake) == 1
    assert capsys.readouterr().out == errors.API_KEYS_STORED_REJECTED + "\n"
    assert keyring.get_password(*KEY) is None
    assert ("disconnect", ()) in fake.calls


# --- Exclusions (spec 002, functional 2.6, tech 2.7) ---------------------------------------

CLUB = ChatInfo(-4, ChatKind.GROUP, "Club", None, False)
ALICE = ChatInfo(3, ChatKind.PERSON, "Alice", None, False, contact=True)
NEWS = ChatInfo(-1000000000006, ChatKind.CHANNEL, "News", "news", False)


def run_with(fake: FakeTelegram, tmp_path: Path, list_text: str | None, *, owner: bool) -> int:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    path = tmp_path / "excluded-chats.txt"
    if list_text is not None:
        path.write_text(list_text, encoding="utf-8")

    async def no_sleep(_: float) -> None:
        return None

    return dialogs.run(lambda _: fake, no_sleep, exclusion_path=path, owner_mode=lambda: owner)


def test_owner_mode_marks_excluded_chats_and_counts_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ALICE, CLUB, NEWS]
    assert run_with(fake, tmp_path, "-4 Club\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        "3  person  Alice",
        "-4  group  Club  excluded",
        "-1000000000006  channel  News  @news",
        "3 chats, 1 excluded",
    ]
    assert "list_folders" not in [name for name, _ in fake.calls]


def test_owner_mode_marks_chats_of_an_excluded_folder_and_archived_keeps_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work", groups=True)]
    fake.dialogs = [ALICE, ChatInfo(-4, ChatKind.GROUP, "Club", None, True)]
    assert run_with(fake, tmp_path, "folder: Work\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        "3  person  Alice",
        "-4  group  Club  archived  excluded",
        "2 chats, 1 excluded",
    ]


def test_owner_mode_footer_singular_and_no_exclusions_keeps_the_plain_footer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [CLUB]
    assert run_with(fake, tmp_path, "-4\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "1 chat, 1 excluded"
    assert run_with(fake, tmp_path, "-999 matches nothing\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == ["-4  group  Club", "1 chat"]


def test_program_mode_leaves_excluded_chats_out_and_counts_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ALICE, CLUB, NEWS]
    assert run_with(fake, tmp_path, "-4 Club\n", owner=False) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "3  person  Alice",
        "-1000000000006  channel  News  @news",
        "2 chats",
    ]
    assert "Club" not in out
    assert "excluded" not in out


# Changed on purpose (fail closed): a missing list refuses
# (tests/test_missing_exclusion_list.py). Old: test_program_mode_with_a_missing_list_shows_...
def test_program_mode_with_an_empty_list_shows_everything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ALICE, CLUB]
    assert run_with(fake, tmp_path, "", owner=False) == 0
    assert capsys.readouterr().out == "3  person  Alice\n-4  group  Club\n2 chats\n"


def test_owner_mode_broken_list_shows_text_above_every_chat_without_marks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ALICE, CLUB]
    assert run_with(fake, tmp_path, "-4\nClient X\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        errors.exclusion_problem(2, errors.EXCLUSION_NO_CHAT_NUMBER),
        "3  person  Alice",
        "-4  group  Club",
        "2 chats",
    ]


def test_program_mode_broken_list_shows_text_and_no_chats_without_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [ALICE]
    assert run_with(fake, tmp_path, "0\n", owner=False) == 1
    assert capsys.readouterr().out == errors.exclusion_problem(1, errors.EXCLUSION_ZERO) + "\n"
    assert fake.calls == []


def test_unknown_folder_owner_and_program_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = errors.exclusion_problem(1, errors.exclusion_unknown_folder("Wrok"))
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work")]
    fake.dialogs = [ALICE]
    assert run_with(fake, tmp_path, "folder: Wrok\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [text, "3  person  Alice", "1 chat"]
    assert run_with(fake, tmp_path, "folder: Wrok\n", owner=False) == 1
    assert capsys.readouterr().out == text + "\n"


def test_owner_mode_unreadable_folders_shows_text_above_every_chat_without_marks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors["list_folders"] = TgError("RpcCallFail")
    fake.dialogs = [ALICE, CLUB]
    assert run_with(fake, tmp_path, "-4\nfolder: Work\n", owner=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        errors.FOLDERS_UNREADABLE,
        "3  person  Alice",
        "-4  group  Club",
        "2 chats",
    ]


def test_program_mode_unreadable_folders_shows_text_and_no_chats(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors["list_folders"] = TgError("RpcCallFail")
    fake.dialogs = [ALICE]
    assert run_with(fake, tmp_path, "folder: Work\n", owner=False) == 1
    assert capsys.readouterr().out == errors.FOLDERS_UNREADABLE + "\n"
    assert ("disconnect", ()) in fake.calls


def test_default_mode_is_program_mode_under_test_without_terminals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    path = tmp_path / "excluded-chats.txt"
    path.write_text("-4\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [CLUB, ALICE]
    assert dialogs.run(lambda _: fake, exclusion_path=path) == 0
    assert capsys.readouterr().out == "3  person  Alice\n1 chat\n"
