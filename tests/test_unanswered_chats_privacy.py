"""Privacy of `unanswered_chats` (spec 019, functional 2.3 and 2.4, tech spec 4.1)."""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram, unread_chat
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
NO_UNANSWERED = "No unanswered chats."


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def serve(fake: FakeTelegram, path: Path | None = None) -> MCPServer:
    return build_server(lambda _creds: fake, _no_sleep, path)


async def ask(fake: FakeTelegram, path: Path | None = None, **args: object) -> CallToolResult:
    result = await serve(fake, path).call_tool("unanswered_chats", args)
    assert isinstance(result, CallToolResult)
    return result


def person(chat_id: int, name: str = "Anna Test", minutes: int = 5, **kw: object) -> ChatInfo:
    kw.setdefault("last_out", False)
    return unread_chat(
        chat_id,
        ChatKind.PERSON,
        name,
        last=NOW - datetime.timedelta(minutes=minutes),
        **kw,  # type: ignore[arg-type]
    )


def fake_with(*chats: ChatInfo) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    return fake


def lists(tmp_path: Path, *, excluded: str | None = None, opened: str | None = None) -> Path:
    if opened is not None:
        (tmp_path / "opened-chats.txt").write_text(opened, encoding="utf-8")
    path = tmp_path / "excluded-chats.txt"
    if excluded is not None:
        path.write_text(excluded, encoding="utf-8")
    return path


async def test_excluded_chat_not_listed(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Clara Test"), person(2, "Anna Test"))
    text = text_of(await ask(fake, lists(tmp_path, excluded="1\n")))
    assert "Clara Test" not in text
    assert "Anna Test" in text


async def test_excluded_folder_chat_not_listed(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Anna Test"), person(2, "Boris Test"))
    fake.folders = [FolderRule("Work", included_ids=frozenset({1}))]
    text = text_of(await ask(fake, lists(tmp_path, excluded="folder: Work\n")))
    assert "Anna Test" not in text
    assert "Boris Test" in text


async def test_closed_chat_not_listed(tmp_path: Path) -> None:
    # Review mode: the record holds only chat 1; chat 2 is new, so it is closed.
    fake = fake_with(person(1, "Anna Test"))
    path = lists(tmp_path, opened="mode: review\n")
    server = serve(fake, path)
    first = await server.call_tool("unanswered_chats", {})
    assert "Anna Test" in text_of(first)  # type: ignore[arg-type]
    fake.add_chat(person(2, "New Client Y", minutes=1))
    server = serve(fake, path)
    text = text_of(await server.call_tool("unanswered_chats", {}))  # type: ignore[arg-type]
    assert "New Client Y" not in text
    assert "more chat" not in text


async def test_more_line_ignores_excluded_chat(tmp_path: Path) -> None:
    # 21 unanswered chats, one excluded: 20 are left, so there is no "more" line.
    chats = [person(i, f"Test Person {i}", minutes=i) for i in range(1, 22)]
    text = text_of(await ask(fake_with(*chats), lists(tmp_path, excluded="21\n")))
    assert len([ln for ln in text.splitlines() if "  last " in ln]) == 20
    assert "more chat" not in text
    assert "Test Person 21" not in text


async def test_broken_exclusion_list_answers_its_own_text(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Client Project X"))
    result = await ask(fake, lists(tmp_path, excluded="# a\n# b\nClient Project X\n"))
    assert result.is_error is True
    assert text_of(result) == (
        "The exclusion list has a problem on line 3: no chat number. "
        "Nothing can be read until it is fixed."
    )
    assert fake.calls == []


async def test_excluded_service_account_not_listed_nor_counted(tmp_path: Path) -> None:
    number = service.TELEGRAM_SERVICE_USER
    fake = fake_with(person(number, "Service Test"), person(2, "Anna Test"))
    text = text_of(await ask(fake, lists(tmp_path, excluded=f"{number}\n"), limit=1))
    assert "Service Test" not in text
    assert "more chat" not in text


async def test_last_message_word_appears_nowhere() -> None:
    fake = fake_with(person(7, "Anna Test", count=3))
    fake.messages[7] = [MessageInfo(1, NOW, "Anna Test", None, "distinctivewordzq")]
    text = text_of(await ask(fake))
    assert "Anna Test" in text
    assert "distinctivewordzq" not in text
    assert "read_messages" not in {name for name, _ in fake.calls}


async def test_nothing_is_marked_as_read() -> None:
    fake = fake_with(person(1, count=4), person(2, "Boris Test", count=2))
    assert "Anna Test" in text_of(await ask(fake))
    assert fake.write_requests == []
    assert not any(
        word in name
        for name, _ in fake.calls
        for word in ("read_history", "mark", "send", "delete", "mute", "archive")
    )
