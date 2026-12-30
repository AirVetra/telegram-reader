"""A missing opened list fails closed.

The opened list is required like the exclusion list: a missing file refuses with one text
before any Telegram call; an empty file is mode A; a file with `mode: review` keeps the
review gate. The exclusion list's refusal comes first.
"""

from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult, TextContent

from tg_reader import access, call_log, errors, secrets_store, server
from tg_reader.access import Access, ExclusionList, OpenedList, load_opened
from tg_reader.commands import dialogs, serve, status
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelegramPort

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
CLUB = ChatInfo(-4, ChatKind.GROUP, "Club", None, False)
EXCLUDED = "excluded-chats" + ".txt"
OPENED = "opened-chats" + ".txt"


async def no_sleep(_: float) -> None:
    return None


def no_client(_: Credentials) -> TelegramPort:
    pytest.fail("no Telegram client may be built when the opened list is missing")


def checkout(tmp_path: Path, opened: str | None = None) -> Path:
    """A folder with an empty exclusion list; returns the exclusion list path."""
    folder = tmp_path / "checkout"
    folder.mkdir()
    (folder / EXCLUDED).touch()
    if opened is not None:
        (folder / OPENED).write_text(opened, encoding="utf-8")
    return folder / EXCLUDED


def missing_text(list_path: Path) -> str:
    return errors.opened_list_missing(str(list_path.parent / OPENED))


# --- the text ----------------------------------------------------------------


def test_the_text_names_the_file_the_place_and_the_empty_file_rule(tmp_path: Path) -> None:
    path = tmp_path / OPENED
    assert errors.opened_list_missing(str(path)) == (
        f"The list of opened chats opened-chats.txt is missing. It was looked for at {path}. "
        "Nothing can be read until the file exists. "
        'An empty file means "no review gate" (mode A). '
        "To use the lists in another folder, set TG_READER_LISTS_FOLDER to that folder."
    )


def test_the_text_without_a_folder_says_the_folder_was_not_found() -> None:
    assert errors.opened_list_missing(None) == (
        "The list of opened chats opened-chats.txt is missing. "
        "The Telegram Reader folder (the folder with pyproject.toml) was not found. "
        "Nothing can be read until the file exists. "
        'An empty file means "no review gate" (mode A). '
        "To use the lists in another folder, set TG_READER_LISTS_FOLDER to that folder."
    )


# --- the list ----------------------------------------------------------------


def test_a_missing_file_is_a_problem_that_closes_every_chat(tmp_path: Path) -> None:
    path = tmp_path / "checkout" / OPENED  # conftest puts an empty one in `tmp_path`
    opened = load_opened(path)
    assert opened.mode == "broken"
    assert opened.missing_message == errors.opened_list_missing(str(path))
    assert load_opened(None).missing_message == errors.opened_list_missing(None)
    problem = opened.problem
    assert problem is not None
    error = problem.error()
    assert isinstance(error, errors.OpenedListMissing)
    assert errors.message_for(error) == errors.opened_list_missing(str(path))
    assert errors.mcp_message_for(error) == errors.opened_list_missing(str(path))
    gate = access.Gate(mode="broken", problem=problem)
    assert Access(ExclusionList()).with_gate(gate).filter([CLUB]) == []


@pytest.mark.parametrize("content", ["", "\n", "# only a comment\n"])
def test_an_empty_file_is_mode_a(tmp_path: Path, content: str) -> None:
    path = tmp_path / OPENED
    path.write_text(content, encoding="utf-8")
    opened = load_opened(path)
    assert opened == OpenedList(mode="open")
    assert opened.missing_message is None


def test_a_review_file_keeps_review_mode(tmp_path: Path) -> None:
    path = tmp_path / OPENED
    path.write_text("mode: review\n-4 Club\n", encoding="utf-8")
    opened = load_opened(path)
    assert opened.mode == "review"
    assert opened.numbers == {-4: 2}
    assert opened.missing_message is None


def test_the_call_log_counts_the_refusal_as_an_error() -> None:
    assert errors.OpenedListMissing in call_log.ERROR


# --- the MCP tools -------------------------------------------------------------


async def test_every_tool_answers_the_text_and_reaches_no_telegram(tmp_path: Path) -> None:
    secrets_store.save(CREDS)
    path = checkout(tmp_path)
    fake = FakeTelegram()
    fake.dialogs = [CLUB]
    mcp = build_server(lambda _creds: fake, no_sleep, path)
    arguments = {
        "find_chats": {"text": "Club"},
        "read_messages": {"chat": -4},
        "search_chat": {"chat": -4, "words": "x"},
        "search_all_chats": {"words": "x"},
        "search_public_posts": {"hashtag": "#x"},
        "list_chats": {},
        "scheduled_messages": {},  # spec 062
        "morning_digest": {},  # spec 069
        "my_messages": {},  # spec 059
        "chats_in_period": {"since": "2026-05-01"},  # spec 076
        "search_public_chats": {"words": "x"},  # spec 062
        "chat_info": {"chat": -1},  # spec 062
        "person_info": {"chat": -1},  # spec 071
        "unread_chats": {},
        "read_around": {"chat": -4, "message": 1},
        "read_replies": {"chat": -4, "message": 1},
        "unanswered_chats": {},
        "sent_chats": {},
        "saved_tags": {},
        "saved_by_tag": {"tag": "x"},
        "chat_folders": {},
        "folder_chats": {"folder": "Work"},
        "folder_digest": {"folder": "Work"},  # changed on purpose by spec 034
        # changed on purpose by spec 023: the new tool needs a row; old text ended above
        "attachment_text": {"chat": -4, "messages": [1]},
        "search_in_files": {"chat": -4, "words": "x"},  # spec 052
        "search_in_voice": {"chat": -4, "words": "x"},  # spec 057
        "view_picture": {"chat": -4, "messages": [1]},  # spec 050
        "voice_text": {"chat": -4, "messages": [1]},  # changed on purpose by spec 044
        "list_topics": {"chat": -4},  # changed on purpose by spec 018: one more tool
        # Changed on purpose by spec 026: `people_counts` added (the old table ended with the
        # folder_chats row).
        "people_counts": {"chat": -4},
        # Changed on purpose by spec 026: `read_period` added.
        "read_period": {"chat": -4},
        # Changed on purpose by spec 026: `poll_voters` added.
        "poll_voters": {"chat": -4, "message": 1},
        # Changed on purpose by spec 038: `message_reactions` added.
        "message_reactions": {"chat": -4, "message": 1},
        "new_reactions": {},  # spec 074
        # Changed on purpose by spec 028: the waiting overview.
        "waiting_chats": {},
        # Changed on purpose by spec 031: the mentions overview.
        "unanswered_mentions": {},
        "status": {},
        "voice_model_download": {},  # spec 046
        "voice_model_status": {},  # spec 046
    }
    tools = [tool.name for tool in await mcp.list_tools()]
    assert sorted(tools) == sorted(arguments), "a new tool needs a row here"
    for name in tools:
        # Changed on purpose by spec 046: the two tools of the speech model read no list.
        if name in ("status", "voice_model_download", "voice_model_status"):
            continue  # status reports missing lists instead of erroring
        result = await mcp.call_tool(name, arguments[name])
        assert isinstance(result, CallToolResult), name
        assert result.is_error is True, name
        block = result.content[0]
        assert isinstance(block, TextContent), name
        assert block.text == missing_text(path), name
    assert fake.calls == []


async def test_the_exclusion_refusal_comes_first(tmp_path: Path) -> None:
    secrets_store.save(CREDS)
    folder = tmp_path / "empty"
    folder.mkdir()
    fake = FakeTelegram()
    mcp = build_server(lambda _creds: fake, no_sleep, folder / EXCLUDED)
    result = await mcp.call_tool("find_chats", {"text": "Club"})
    assert isinstance(result, CallToolResult)
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert block.text == errors.exclusion_list_missing(str(folder / EXCLUDED))


# --- serve, status and dialogs -------------------------------------------------


def test_serve_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = checkout(tmp_path)
    monkeypatch.setattr(access, "default_path", lambda: path)

    def no_server(*_: object, **__: object) -> object:
        pytest.fail("the MCP server may not start when the opened list is missing")

    monkeypatch.setattr(server, "build_server", no_server)
    assert serve.run() == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == missing_text(path) + "\n"


@pytest.mark.parametrize("opened", ["", "mode: review\n"])
def test_serve_starts_with_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened: str
) -> None:
    path = checkout(tmp_path, opened)
    monkeypatch.setattr(access, "default_path", lambda: path)
    started: list[str] = []

    class Stub:
        def run(self, transport: str) -> None:
            started.append(transport)

    monkeypatch.setattr(server, "build_server", lambda *_a, **_k: Stub())
    assert serve.run() == 0
    assert started == ["stdio"]


def test_status_refuses_before_any_network_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    path = checkout(tmp_path)
    assert status.run(no_client, no_sleep, exclusion_path=path) == 1
    assert capsys.readouterr().out == missing_text(path) + "\n"


@pytest.mark.parametrize("owner", [True, False])
def test_dialogs_refuses_before_any_network_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], owner: bool
) -> None:
    secrets_store.save(CREDS)
    path = checkout(tmp_path)
    code = dialogs.run(no_client, no_sleep, exclusion_path=path, owner_mode=lambda: owner)
    assert code == 1
    assert capsys.readouterr().out == missing_text(path) + "\n"


def test_status_with_an_empty_file_shows_mode_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    path = checkout(tmp_path, "")
    fake = FakeTelegram()
    assert status.run(lambda _c: fake, no_sleep, exclusion_path=path) == 0
    assert "Access mode: open" in capsys.readouterr().out.splitlines()
