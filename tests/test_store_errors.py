"""Spec 036 B1, B3, B4: with no safe store or a locked one, every command and tool answers
with a plain text. No store is read and nothing reaches Telegram."""

from typing import Any

import keyring
import keyring.errors
import pytest
from conftest import MemoryKeyring
from fakes import FakeTelegram
from mcp.types import CallToolResult, TextContent

from tg_reader import errors, secrets_store
from tg_reader.commands import dialogs, login, logout, status
from tg_reader.server import build_server
from tg_reader.terminal import Terminal


class Locked(MemoryKeyring):
    def get_password(self, service: str, username: str) -> str | None:
        raise keyring.errors.KeyringLocked("secret detail")


def missing(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", ())
    return errors.NO_SAFE_STORE


def locked(monkeypatch: pytest.MonkeyPatch) -> str:
    keyring.set_keyring(Locked())
    return errors.STORE_LOCKED


STATES = pytest.mark.parametrize("state", [missing, locked])


def no_client(_creds: object) -> Any:
    raise AssertionError("no client may be built")


def no_prompt(_prompt: str) -> str:
    raise AssertionError("nothing may be asked")


TERMINAL = Terminal(lambda: True, lambda: True, no_prompt, no_prompt)


@STATES
@pytest.mark.parametrize(
    "command",
    [
        lambda: status.run(no_client),
        lambda: dialogs.run(no_client),
        lambda: logout.run(no_client),
        lambda: logout.run(no_client, remove_keys=True),
        lambda: login.run(TERMINAL, no_client),
        lambda: login.run(TERMINAL, no_client, use_code=True),
    ],
    ids=["status", "dialogs", "logout", "logout_all", "login", "login_code"],
)
def test_every_command_prints_the_store_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: Any, command: Any
) -> None:
    expected = state(monkeypatch)
    assert command() == 1
    out = capsys.readouterr()
    assert out.out == expected + "\n"
    assert out.err == ""


ARGUMENTS: dict[str, dict[str, Any]] = {
    "find_chats": {"text": "a"},
    "read_messages": {"chat": -1},
    "read_around": {"chat": -1, "message": 1},
    "read_replies": {"chat": -1, "message": 1},
    "search_chat": {"chat": -1, "words": "a"},
    "search_all_chats": {"words": "a"},
    "search_public_posts": {"hashtag": "#abc"},
    "list_chats": {},
    "scheduled_messages": {},  # spec 062
    "morning_digest": {},  # spec 069
    "my_messages": {},  # spec 059
    "chats_in_period": {"since": "2026-05-01"},  # spec 076
    "search_public_chats": {"words": "x"},  # spec 062
    "chat_info": {"chat": -1},  # spec 062
    "person_info": {"chat": -1},  # spec 071
    "unread_chats": {},
    "unanswered_chats": {},
    "sent_chats": {},
    "saved_tags": {},
    "saved_by_tag": {"tag": "a"},
    "chat_folders": {},
    "folder_chats": {"folder": "a"},
    "folder_digest": {"folder": "a"},
    "attachment_text": {"chat": -1, "messages": [1]},
    "search_in_files": {"chat": -1, "words": "x"},  # spec 052
    "search_in_voice": {"chat": -1, "words": "x"},  # spec 057
    "view_picture": {"chat": -1, "messages": [1]},  # spec 050
    "voice_text": {"chat": -1, "messages": [1]},  # changed on purpose by spec 044
    "list_topics": {"chat": -1},
    "people_counts": {"chat": -1},
    "read_period": {"chat": -1},
    "poll_voters": {"chat": -1, "message": 1},
    "message_reactions": {"chat": -1, "message": 1},
    "new_reactions": {},  # spec 074
    "waiting_chats": {},
    "unanswered_mentions": {},
}


def text_of(result: object) -> str:
    if isinstance(result, CallToolResult):
        block = result.content[0]
    else:
        block = result[0][0] if isinstance(result, tuple) else result[0]  # type: ignore[index]
    assert isinstance(block, TextContent)
    return block.text


@STATES
async def test_every_tool_answers_with_the_store_text(
    monkeypatch: pytest.MonkeyPatch, state: Any
) -> None:
    expected = state(monkeypatch)
    server = build_server(no_client)
    names = {tool.name for tool in await server.list_tools()}
    # Changed on purpose by spec 046: the two tools of the speech model need no sign-in.
    assert names == {*ARGUMENTS, "status", "voice_model_download", "voice_model_status"}
    answers = {
        name: text_of(await server.call_tool(name, arguments))
        for name, arguments in ARGUMENTS.items()
    }
    assert answers == dict.fromkeys(ARGUMENTS, expected)


@STATES
async def test_the_status_tool_names_the_problem(
    monkeypatch: pytest.MonkeyPatch, state: Any
) -> None:
    expected = state(monkeypatch)
    fake = FakeTelegram()
    text = text_of(await build_server(lambda _creds: fake).call_tool("status", {}))
    assert text.startswith("Sign-in stored: unknown\n")
    assert expected in text.splitlines()


class DeleteFails(MemoryKeyring):
    def delete_password(self, service: str, username: str) -> None:
        raise keyring.errors.KeyringError("secret detail")


def test_rejected_stored_keys_with_a_store_that_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from tg_reader import service

    keys = secrets_store.Credentials(api_id=1, api_hash="h" * 32)
    keyring.set_keyring(DeleteFails())
    assert service.reject_stored_keys(keys) == errors.KEYCHAIN_SAVE_FAILED
    assert service.reject_stored_keys(keys) == errors.KEYCHAIN_SAVE_FAILED
    monkeypatch.setattr(secrets_store, "ALLOWED_BACKENDS", ())
    assert service.reject_stored_keys(keys) == errors.NO_SAFE_STORE
