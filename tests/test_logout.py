import json

import keyring
import keyring.errors
import pytest
from conftest import MemoryKeyring
from fakes import FakeTelegram

from tg_reader import cli, errors, secrets_store
from tg_reader.commands import logout
from tg_reader.errors import NotAnswering, Offline, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.reader import TelegramPort

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)
KEYS_ONLY = {"api_id": 1, "api_hash": "h" * 32, "session": None}
KEYS_AND_SESSION = {"api_id": 1, "api_hash": "h" * 32, "session": "s"}

BOTH = pytest.mark.parametrize("remove_keys", [False, True], ids=["logout", "logout_all"])


def stored() -> dict[str, object] | None:
    raw = keyring.get_password(*KEY)
    return None if raw is None else json.loads(raw)


def run(fake: FakeTelegram, *, remove_keys: bool = False) -> int:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))

    def factory(_: Credentials) -> TelegramPort:
        return fake

    return logout.run(factory, remove_keys=remove_keys)


def no_client(_: Credentials) -> TelegramPort:
    raise AssertionError("no network without a stored session")


@BOTH
def test_log_out_true_removes_what_the_flag_says(
    remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    assert run(fake, remove_keys=remove_keys) == 0
    text = errors.SIGNED_OUT_ALL if remove_keys else errors.SIGNED_OUT
    assert capsys.readouterr().out == text + "\n"
    assert stored() == (None if remove_keys else KEYS_ONLY)
    assert ("log_out", ()) in fake.calls  # the Devices-list entry is ended by Telegram
    assert ("disconnect", ()) in fake.calls


@BOTH
def test_log_out_false_removes_nothing(
    remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.logout_result = False
    assert run(fake, remove_keys=remove_keys) == 1
    assert capsys.readouterr().out == (
        "Telegram returned an error (LogOutNotConfirmed). Nothing was changed.\n"
    )
    assert stored() == KEYS_AND_SESSION


@BOTH
def test_session_already_ended_is_cleaned(
    remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.me = None
    assert run(fake, remove_keys=remove_keys) == 1
    assert capsys.readouterr().out == errors.SIGN_IN_INVALID + "\n"
    assert stored() == (None if remove_keys else KEYS_ONLY)
    assert not any(name == "log_out" for name, _ in fake.calls)


@BOTH
@pytest.mark.parametrize("error", [Offline("ConnectionError"), NotAnswering("NotAnswering")])
@pytest.mark.parametrize("method", ["connect", "get_me", "log_out"])
def test_offline_removes_nothing(
    remove_keys: bool, method: str, error: Offline, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors[method] = error
    assert run(fake, remove_keys=remove_keys) == 1
    assert capsys.readouterr().out == errors.OFFLINE_SIGN_OUT + "\n"
    assert stored() == KEYS_AND_SESSION


@BOTH
def test_other_telegram_error_removes_nothing(
    remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTelegram()
    fake.errors["log_out"] = TgError("Boom")
    assert run(fake, remove_keys=remove_keys) == 1
    assert capsys.readouterr().out == "Telegram returned an error (Boom). Nothing was changed.\n"
    assert stored() == KEYS_AND_SESSION


def test_keys_only_logout_keeps_keys_and_makes_no_client(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32))
    assert logout.run(no_client) == 0
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN_SIGN_OUT_KEYS_KEPT + "\n"
    assert stored() == KEYS_ONLY


def test_keys_only_logout_all_deletes_keys_and_makes_no_client(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32))
    assert logout.run(no_client, remove_keys=True) == 0
    assert capsys.readouterr().out == errors.KEYS_REMOVED + "\n"
    assert stored() is None


@BOTH
def test_nothing_stored_makes_no_client(
    remove_keys: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    assert logout.run(no_client, remove_keys=remove_keys) == 0
    assert capsys.readouterr().out == errors.NOT_SIGNED_IN_SIGN_OUT + "\n"
    assert stored() is None


@BOTH
def test_keychain_failure_after_sign_out(
    remove_keys: bool,
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_: object) -> None:
        raise keyring.errors.KeyringError("locked")

    monkeypatch.setattr(memory_keyring, "set_password", refuse)
    monkeypatch.setattr(memory_keyring, "delete_password", refuse)
    fake = FakeTelegram()
    memory_keyring.items[KEY] = json.dumps(KEYS_AND_SESSION)

    def factory(_: Credentials) -> TelegramPort:
        return fake

    assert logout.run(factory, remove_keys=remove_keys) == 1
    assert capsys.readouterr().out == errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT + "\n"
    assert ("log_out", ()) in fake.calls


def test_ctrl_c_removes_nothing_and_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTelegram()
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))

    async def interrupt() -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(fake, "log_out", interrupt)
    monkeypatch.setitem(cli.HANDLERS, "logout", lambda: logout.run(lambda _: fake))
    assert cli.main(["logout"]) == 130
    assert stored() == KEYS_AND_SESSION
