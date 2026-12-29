"""A missing exclusion list fails closed.

A `tg-reader serve` started from a checkout without `excluded-chats.txt` (a branch worktree)
used to read every chat. Now every command that reaches Telegram refuses with one text that
names the file, the place it was looked for, and that an empty file means "no exclusions".
A present but empty file excludes nothing, as before.
"""

from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.types import CallToolResult, TextContent

from tg_reader import access, errors, secrets_store, server
from tg_reader.access import Access, ExclusionList
from tg_reader.commands import dialogs, serve, status
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelegramPort

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
CLUB = ChatInfo(-4, ChatKind.GROUP, "Club", None, False)
ALICE = ChatInfo(3, ChatKind.PERSON, "Alice", None, False, contact=True)


async def no_sleep(_: float) -> None:
    return None


def no_client(_: Credentials) -> TelegramPort:
    pytest.fail("no Telegram client may be built when the exclusion list is missing")


def missing_text(path: Path) -> str:
    return errors.exclusion_list_missing(str(path))


# --- the text ----------------------------------------------------------------


def test_the_text_names_the_file_the_place_and_the_empty_file_rule(tmp_path: Path) -> None:
    path = tmp_path / "checkout" / "excluded-chats.txt"
    text = missing_text(path)
    assert text == (
        f"The exclusion list excluded-chats.txt is missing. It was looked for at {path}. "
        "Nothing can be read until the file exists. "
        'An empty file means "no exclusions". '
        "To use the lists in another folder, set TG_READER_LISTS_FOLDER to that folder."
    )


def test_the_text_without_a_folder_says_the_folder_was_not_found() -> None:
    assert errors.exclusion_list_missing(None) == (
        "The exclusion list excluded-chats.txt is missing. "
        "The Telegram Reader folder (the folder with pyproject.toml) was not found. "
        "Nothing can be read until the file exists. "
        'An empty file means "no exclusions". '
        "To use the lists in another folder, set TG_READER_LISTS_FOLDER to that folder."
    )


# --- the list ----------------------------------------------------------------


def test_a_missing_file_is_a_problem_that_closes_every_chat(tmp_path: Path) -> None:
    path = tmp_path / "checkout" / "excluded-chats.txt"
    result = access.load(path)
    assert result.problem is not None
    assert result.problem.message == missing_text(path)
    gate = Access(result)
    assert gate.filter([CLUB, ALICE]) == []
    assert gate.hides_name_by_exclusion(CLUB)
    with pytest.raises(errors.ExclusionListMissing) as caught:
        gate.check(CLUB)
    assert errors.message_for(caught.value) == missing_text(path)
    assert errors.mcp_message_for(caught.value) == missing_text(path)


def test_no_folder_found_is_a_problem_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(access, "default_path", lambda: None)
    result = access.load()
    assert result.problem is not None
    assert result.problem.message == errors.exclusion_list_missing(None)


@pytest.mark.parametrize("content", ["", "\n", "# only a comment\n"])
def test_a_present_empty_file_still_excludes_nothing(tmp_path: Path, content: str) -> None:
    path = tmp_path / "checkout" / "excluded-chats.txt"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    assert access.load(path) == ExclusionList()


def test_a_mistake_keeps_its_line_text(tmp_path: Path) -> None:
    path = tmp_path / "checkout" / "excluded-chats.txt"
    path.parent.mkdir()
    path.write_text("-4\nClient X\n", encoding="utf-8")
    result = access.load(path)
    assert result.problem is not None
    assert result.problem.message == errors.exclusion_problem(2, errors.EXCLUSION_NO_CHAT_NUMBER)


def test_the_call_log_counts_the_refusal_as_an_error() -> None:
    from tg_reader import call_log

    assert errors.ExclusionListMissing in call_log.ERROR


# --- the MCP tools -------------------------------------------------------------


async def test_every_tool_answers_the_text_and_reaches_no_telegram(tmp_path: Path) -> None:
    secrets_store.save(CREDS)
    path = tmp_path / "checkout" / "excluded-chats.txt"
    fake = FakeTelegram()
    fake.dialogs = [CLUB, ALICE]
    mcp = build_server(lambda _creds: fake, no_sleep, path)
    tools = [tool.name for tool in await mcp.list_tools()]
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
    assert sorted(tools) == sorted(arguments), "a new tool needs a row here"
    for name in tools:
        # Changed on purpose by spec 046: the two tools of the speech model read no list.
        if name in ("status", "voice_model_download", "voice_model_status"):
            continue  # status reports missing lists instead of erroring
        result = await mcp.call_tool(name, arguments[name])
        assert isinstance(result, CallToolResult), name
        assert result.is_error is True, name
        assert len(result.content) == 1, name
        block = result.content[0]
        assert isinstance(block, TextContent), name
        assert block.text == missing_text(path), name
    assert fake.calls == []


# --- serve ---------------------------------------------------------------------


def test_serve_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "checkout" / "excluded-chats.txt"
    monkeypatch.setattr(access, "default_path", lambda: path)

    def no_server(*_: object, **__: object) -> object:
        pytest.fail("the MCP server may not start when the exclusion list is missing")

    monkeypatch.setattr(server, "build_server", no_server)
    assert serve.run() == 1
    out, err = capsys.readouterr()
    assert out == ""  # stdout belongs to the MCP protocol
    assert err == missing_text(path) + "\n"


def test_serve_starts_with_an_empty_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "checkout" / "excluded-chats.txt"
    path.parent.mkdir()
    path.write_text("", encoding="utf-8")
    (path.parent / "opened-chats.txt").touch()  # required too
    monkeypatch.setattr(access, "default_path", lambda: path)
    started: list[str] = []

    class Stub:
        def run(self, transport: str) -> None:
            started.append(transport)

    monkeypatch.setattr(server, "build_server", lambda *_a, **_k: Stub())
    assert serve.run() == 0
    assert started == ["stdio"]


def test_serve_starts_with_a_mistake_in_the_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A mistake keeps today's behaviour: the server starts and each call answers the text."""
    path = tmp_path / "checkout" / "excluded-chats.txt"
    path.parent.mkdir()
    path.write_text("nonsense\n", encoding="utf-8")
    (path.parent / "opened-chats.txt").touch()  # required too
    monkeypatch.setattr(access, "default_path", lambda: path)
    started: list[str] = []

    class Stub:
        def run(self, transport: str) -> None:
            started.append(transport)

    monkeypatch.setattr(server, "build_server", lambda *_a, **_k: Stub())
    assert serve.run() == 0
    assert started == ["stdio"]


# --- status and dialogs --------------------------------------------------------


def test_status_refuses_before_any_network_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    path = tmp_path / "checkout" / "excluded-chats.txt"
    assert status.run(no_client, no_sleep, exclusion_path=path) == 1
    assert capsys.readouterr().out == missing_text(path) + "\n"


def test_status_not_signed_in_still_answers_without_telegram(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a sign-in status never reaches Telegram, so it keeps its answer."""
    assert status.run(no_client, exclusion_path=tmp_path / "checkout" / "excluded-chats.txt") == 0
    assert capsys.readouterr().out.splitlines() == [
        "Signed in: no",
        "App keys stored: no",
        "Call log: ok",
    ]


@pytest.mark.parametrize("owner", [True, False])
def test_dialogs_refuses_before_any_network_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], owner: bool
) -> None:
    secrets_store.save(CREDS)
    path = tmp_path / "checkout" / "excluded-chats.txt"
    code = dialogs.run(no_client, no_sleep, exclusion_path=path, owner_mode=lambda: owner)
    assert code == 1
    assert capsys.readouterr().out == missing_text(path) + "\n"


def test_status_uses_the_default_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_store.save(CREDS)
    path = tmp_path / "elsewhere" / "excluded-chats.txt"
    monkeypatch.setattr(access, "default_path", lambda: path)
    assert status.run(no_client, no_sleep) == 1
    assert capsys.readouterr().out == missing_text(path) + "\n"
