"""Rejected app keys delete only the item that holds those keys. An item with other
keys, stored while the call ran (a sign-in in another process), stays."""

import keyring
import pytest
from fakes import FakeTelegram
from test_login import scripted

from tg_reader import errors, secrets_store, service
from tg_reader.commands import dialogs, login, status
from tg_reader.errors import ApiKeysRejected
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server

OLD = Credentials(api_id=1, api_hash="h" * 32, session="old-session")
NEW = Credentials(api_id=2, api_hash="k" * 32, session="new-session")
KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)


async def no_sleep(_: float) -> None:
    return None


class RejectedAfterNewSignIn(FakeTelegram):
    """While `method` runs, another process stores other keys, and Telegram rejects the old."""

    def __init__(self, method: str = "connect") -> None:
        super().__init__()
        self.method = method

    def _record(self, name: str, *args: object) -> None:
        super()._record(name, *args)
        if name == self.method and secrets_store.load() != NEW:
            secrets_store.save(NEW)
            raise ApiKeysRejected("ApiIdInvalid")


def assert_no_secret(text: str) -> None:
    for creds in (OLD, NEW):
        assert creds.api_hash not in text
        assert str(creds.session) not in text


@pytest.mark.parametrize("session", ["old-session", "another-session", None])
def test_an_item_with_the_rejected_keys_is_deleted(session: str | None) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session=session))
    assert secrets_store.delete(OLD) is None
    assert keyring.get_password(*KEY) is None


@pytest.mark.parametrize(
    "stored",
    [
        NEW,
        Credentials(api_id=2, api_hash="h" * 32, session="new-session"),
        Credentials(api_id=1, api_hash="k" * 32, session="new-session"),
        NEW.without_session(),
    ],
    ids=["both", "api-id", "api-hash", "keys-only"],
)
def test_an_item_with_other_keys_is_kept(stored: Credentials) -> None:
    secrets_store.save(stored)
    assert secrets_store.delete(OLD) == stored
    assert secrets_store.load() == stored


def test_nothing_is_deleted_when_the_rejected_keys_are_not_known() -> None:
    secrets_store.save(NEW)
    assert service.reject_stored_keys(None) == errors.API_KEYS_REJECTED
    assert secrets_store.load() == NEW


async def test_a_tool_call_keeps_a_sign_in_made_while_it_ran() -> None:
    secrets_store.save(OLD)
    server = build_server(lambda _creds: RejectedAfterNewSignIn(), no_sleep, None)
    result = await server.call_tool("find_chats", {"text": "x"})
    text = result.content[0].text  # type: ignore[union-attr]
    assert result.is_error is True  # type: ignore[union-attr]
    assert text == errors.API_KEYS_REJECTED_NEWER_KEPT
    assert_no_secret(text)
    assert secrets_store.load() == NEW


@pytest.mark.parametrize("command", [status, dialogs])
def test_a_command_keeps_a_sign_in_made_while_it_ran(
    command: object, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(OLD)
    fake = RejectedAfterNewSignIn()
    assert command.run(lambda creds: fake, no_sleep) == 1  # type: ignore[attr-defined]
    assert capsys.readouterr().out == errors.API_KEYS_REJECTED_NEWER_KEPT + "\n"
    assert secrets_store.load() == NEW


@pytest.mark.parametrize(
    ("stored", "method", "use_code", "answers"),
    [
        (OLD, "connect", True, []),
        (OLD.without_session(), "connect", False, []),
        (OLD.without_session(), "qr_start", False, []),
        (OLD.without_session(), "send_code", True, ["+10000001234"]),
    ],
    ids=["checking-the-session", "connect", "qr", "send-code"],
)
def test_login_keeps_and_checks_a_sign_in_made_while_it_ran(
    stored: Credentials,
    method: str,
    use_code: bool,
    answers: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(stored)
    fake = RejectedAfterNewSignIn(method)
    term = scripted(answers, [])
    assert login.run(term, lambda creds: fake, use_code=use_code) == 0
    out = capsys.readouterr().out
    assert out.endswith(errors.already_signed_in("Test User") + "\n")
    assert errors.API_KEYS_STORED_REJECTED not in out
    assert_no_secret(out)
    assert secrets_store.load() == NEW


def test_the_error_does_not_show_the_rejected_keys() -> None:
    error = ApiKeysRejected("ApiIdInvalid")
    error.keys = OLD.without_session()
    assert_no_secret(f"{error!r} {error} {error.args} {error.keys!r}")
