"""A stored session string Telethon cannot read counts as "not signed in".

`tg-reader login` crashed with `ValueError: Not a valid string` from Telethon's `StringSession`
when the Keychain item held the test session "s". `connect_client` raises
`StoredSessionDamaged` before any network use, and login, status, logout and the MCP tools
answer with a clear text instead of a traceback. All in memory; no network.
"""

import json
from pathlib import Path

import keyring
import pytest
from default_access_world import call, lists
from fakes import FakeTelegram

from tg_reader import errors, secrets_store
from tg_reader.commands import login, logout, status
from tg_reader.errors import StoredSessionDamaged
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.reader import TelegramPort, connect_client
from tg_reader.terminal import Terminal

KEY = (secrets_store.SERVICE, secrets_store.ACCOUNT)
DAMAGED = Credentials(api_id=1, api_hash="h" * 32, session="s")


def stored() -> dict[str, object] | None:
    raw = keyring.get_password(*KEY)
    return None if raw is None else json.loads(raw)


@pytest.mark.parametrize("session", ["s", "1abc", "not a session"])
def test_connect_client_refuses_a_damaged_session_without_a_traceback(session: str) -> None:
    with pytest.raises(StoredSessionDamaged):
        connect_client(Credentials(api_id=1, api_hash="h" * 32, session=session))


def test_connect_client_still_builds_a_client_for_no_session() -> None:
    assert connect_client(Credentials(api_id=1, api_hash="h" * 32, session=None)) is not None


def test_status_says_not_signed_in_and_changes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(DAMAGED)
    before = stored()

    assert status.run(connect_client) == status.EXIT_FAILED

    assert capsys.readouterr().out.splitlines() == [
        errors.STORED_SIGN_IN_DAMAGED,
        "Signed in: no",
        "App keys stored: yes",
        "Call log: ok",
    ]
    assert stored() == before


def test_login_drops_the_damaged_session_and_offers_a_fresh_sign_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secrets_store.save(DAMAGED)
    fake = FakeTelegram()
    seen: list[dict[str, object] | None] = []
    original = fake.send_code

    async def send_code(phone: str) -> str:
        seen.append(stored())
        return await original(phone)

    fake.send_code = send_code  # type: ignore[method-assign]

    def factory(creds: Credentials) -> TelegramPort:
        # The stored session goes through the real check; the new sign-in uses the fake.
        return connect_client(creds) if creds.session else fake

    answers = ["+10000001234", "55555"]  # the stored app keys are used, so no keys are asked
    term = Terminal(
        stdin_is_tty=lambda: True,
        stdout_is_tty=lambda: True,
        input_fn=lambda _prompt: answers.pop(0),
        hidden_fn=lambda _prompt: answers.pop(0),
    )

    assert login.run(term, factory, use_code=True) == 0

    out = capsys.readouterr().out
    assert out.startswith(errors.STORED_SIGN_IN_DAMAGED + "\n" + errors.USING_STORED_KEYS + "\n")
    assert "Traceback" not in out
    assert seen == [{"api_id": 1, "api_hash": "h" * 32, "session": None}]
    assert stored() == {"api_id": 1, "api_hash": "h" * 32, "session": "fake-session"}


@pytest.mark.parametrize(
    ("remove_keys", "text", "after"),
    [
        (
            False,
            errors.SIGN_OUT_SESSION_DAMAGED,
            {"api_id": 1, "api_hash": "h" * 32, "session": None},
        ),
        (True, errors.SIGN_OUT_SESSION_DAMAGED_ALL, None),
    ],
    ids=["logout", "logout_all"],
)
def test_logout_removes_the_damaged_session_from_this_mac_only(
    capsys: pytest.CaptureFixture[str],
    remove_keys: bool,
    text: str,
    after: dict[str, object] | None,
) -> None:
    secrets_store.save(DAMAGED)

    assert logout.run(connect_client, remove_keys=remove_keys) == logout.EXIT_FAILED

    assert capsys.readouterr().out == text + "\n"
    assert stored() == after


async def test_an_mcp_tool_answers_with_the_damaged_text(tmp_path: Path) -> None:
    secrets_store.save(DAMAGED)

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(connect_client, no_sleep, lists(tmp_path))

    assert await call(server, "unread_chats") == (True, errors.MCP_STORED_SIGN_IN_DAMAGED)
