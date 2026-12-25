"""An ended sign-in clears only the session that failed. A newer one, stored while
the call ran (a sign-in in another process), stays."""

import json

import keyring
import pytest
from fakes import FakeTelegram

from tg_reader import errors, secrets_store, service
from tg_reader.commands import dialogs, login, logout, status
from tg_reader.errors import SessionEnded, SignInInvalid, StoredSessionDamaged
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, Me
from tg_reader.terminal import Terminal
from tg_reader.waits import FloodWaiter

API_HASH = "h" * 32
OLD = Credentials(api_id=1, api_hash=API_HASH, session="old-session")
NEW = Credentials(api_id=1, api_hash=API_HASH, session="new-session")
PERSON = ChatInfo(3, ChatKind.PERSON, "Alice", None, False, contact=True)


async def no_sleep(_: float) -> None:
    return None


class SignedInElsewhere(FakeTelegram):
    """While this client is asked who is signed in, another process stores a new sign-in, and
    Telegram refuses the old session."""

    async def get_me(self) -> Me | None:
        await super().get_me()
        secrets_store.save(NEW)
        return None


def test_the_session_that_failed_is_cleared() -> None:
    secrets_store.save(OLD)
    assert secrets_store.clear_session("old-session") == OLD.without_session()
    assert secrets_store.load() == OLD.without_session()


def test_a_newer_session_is_kept() -> None:
    secrets_store.save(NEW)
    assert secrets_store.clear_session("old-session") == NEW
    assert secrets_store.load() == NEW


def test_without_a_failed_session_the_stored_one_is_cleared() -> None:
    secrets_store.save(NEW)
    assert secrets_store.clear_session() == NEW.without_session()
    assert secrets_store.load() == NEW.without_session()


async def _find(fake: FakeTelegram) -> None:
    await service.find_chats("Alice", lambda creds: fake, FloodWaiter(no_sleep))


async def test_a_call_keeps_a_sign_in_made_while_it_ran() -> None:
    secrets_store.save(OLD)
    with pytest.raises(SignInInvalid):
        await _find(SignedInElsewhere())
    assert secrets_store.load() == NEW


async def test_a_session_ended_in_the_middle_of_a_call_keeps_a_newer_sign_in() -> None:
    class EndedAtRead(FakeTelegram):
        async def read_messages(self, *args: object, **kwargs: object) -> None:  # type: ignore[override]
            secrets_store.save(NEW)
            raise SessionEnded("SessionEnded")

    secrets_store.save(OLD)
    fake = EndedAtRead()
    fake.dialogs = [PERSON]
    with pytest.raises(SignInInvalid):
        await service.read_messages(3, 5, None, None, None, lambda c: fake, FloodWaiter(no_sleep))
    assert secrets_store.load() == NEW


async def test_a_session_ended_in_the_middle_of_a_call_is_cleared() -> None:
    secrets_store.save(OLD)
    fake = FakeTelegram()
    fake.dialogs = [PERSON]
    fake.errors["read_messages"] = SessionEnded("SessionEnded")
    with pytest.raises(SignInInvalid):
        await service.read_messages(3, 5, None, None, None, lambda c: fake, FloodWaiter(no_sleep))
    assert secrets_store.load() == OLD.without_session()


@pytest.mark.parametrize("command", [status, dialogs])
def test_a_command_keeps_a_sign_in_made_while_it_ran(command: object) -> None:
    secrets_store.save(OLD)
    fake = SignedInElsewhere()
    assert command.run(lambda creds: fake, no_sleep) == 1  # type: ignore[attr-defined]
    assert secrets_store.load() == NEW


def test_login_uses_a_newer_sign_in_and_makes_no_new_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class OldRefused(FakeTelegram):
        async def get_me(self) -> Me | None:
            me = await super().get_me()
            if secrets_store.load() == OLD:
                secrets_store.save(NEW)
                return None
            return me

    secrets_store.save(OLD)
    fake = OldRefused()
    term = Terminal(stdin_is_tty=lambda: True, stdout_is_tty=lambda: True)
    assert login.run(term, lambda creds: fake, use_code=True) == 0
    assert capsys.readouterr().out == (
        "Already signed in as Test User. Sign out first to use another account.\n"
    )
    assert "send_code" not in [name for name, _ in fake.calls]
    stored = json.loads(keyring.get_password(secrets_store.SERVICE, secrets_store.ACCOUNT) or "")
    assert stored["session"] == "new-session"


def test_sign_out_keeps_a_sign_in_made_while_it_ran() -> None:
    class SignsInDuringLogOut(FakeTelegram):
        async def log_out(self) -> bool:
            secrets_store.save(NEW)
            return await super().log_out()

    secrets_store.save(OLD)
    assert logout.run(lambda creds: SignsInDuringLogOut(), no_sleep) == 1
    assert secrets_store.load() == NEW


class EndsAndSignsInAgain(FakeTelegram):
    """Signing out works, and another process stores a new sign-in meanwhile."""

    async def log_out(self) -> bool:
        secrets_store.save(NEW)
        return await super().log_out()


def test_sign_out_says_that_a_newer_sign_in_is_still_stored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(OLD)
    assert logout.run(lambda creds: EndsAndSignsInAgain(), no_sleep) == 1
    assert capsys.readouterr().out == errors.SIGNED_OUT_NEWER_KEPT + "\n"
    assert secrets_store.load() == NEW


def test_sign_out_of_an_ended_session_says_that_a_newer_sign_in_is_stored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(OLD)
    assert logout.run(lambda creds: SignedInElsewhere(), no_sleep) == 1
    assert capsys.readouterr().out == errors.SIGNED_OUT_NEWER_KEPT + "\n"


def test_sign_out_of_a_damaged_session_leaves_a_newer_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def damaged(creds: Credentials) -> FakeTelegram:
        secrets_store.save(NEW)
        raise StoredSessionDamaged("StoredSessionDamaged")

    secrets_store.save(OLD)
    assert logout.run(damaged, no_sleep) == 1
    assert capsys.readouterr().out == errors.SIGN_OUT_DAMAGED_NEWER_KEPT + "\n"
    assert secrets_store.load() == NEW


def test_status_does_not_say_signed_out_when_a_newer_sign_in_is_stored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(OLD)
    assert status.run(lambda creds: SignedInElsewhere(), no_sleep) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[:2] == [errors.STATUS_NEWER_SIGN_IN, errors.STATUS_KEYS_YES]
    assert errors.STATUS_SIGNED_IN_NO not in out
