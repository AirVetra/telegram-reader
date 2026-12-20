"""Privacy of `sent_chats` (spec 022, functional 2.4, tech spec 4.1)."""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram, unread_chat
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.access import FolderRule
from tg_reader.errors import TgError
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
# Changed on purpose by spec 022 (slice 2): the read time request joins the read-only calls.
# Old value: {"connect", "get_me", "list_dialogs", "list_folders", "notify_defaults",
# "disconnect"}
READ_ONLY_CALLS = {
    "connect",
    "get_me",
    "list_dialogs",
    "list_folders",
    "notify_defaults",
    "disconnect",
    "outbox_read_date",
}


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


def serve(fake: FakeTelegram, path: Path | None = None) -> MCPServer:
    return build_server(lambda _creds: fake, _no_sleep, path)


async def ask(fake: FakeTelegram, path: Path | None = None, **args: object) -> CallToolResult:
    result = await serve(fake, path).call_tool("sent_chats", args)
    assert isinstance(result, CallToolResult)
    return result


def person(chat_id: int, name: str = "Anna Test", minutes: int = 5, **kw: object) -> ChatInfo:
    """A person whose last message is the owner's and read."""
    kw.setdefault("last_out", True)
    kw.setdefault("last_id", 10)
    kw.setdefault("outbox_read_max", 10)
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


def only_read_only_calls(fake: FakeTelegram) -> bool:
    return fake.write_requests == [] and {name for name, _ in fake.calls} <= READ_ONLY_CALLS


async def test_excluded_chat_not_listed(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Clara Test"), person(2, "Anna Test"))
    text = text_of(await ask(fake, lists(tmp_path, excluded="1\n")))
    assert "Clara Test" not in text
    assert "Anna Test" in text
    assert only_read_only_calls(fake)


async def test_excluded_folder_chat_not_listed_nor_counted(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Anna Test", minutes=1), person(2, "Boris Test"))
    fake.folders = [FolderRule("Work", included_ids=frozenset({1}))]
    text = text_of(await ask(fake, lists(tmp_path, excluded="folder: Work\n"), limit=1))
    assert "Anna Test" not in text
    assert "Boris Test" in text
    assert "more chat" not in text


async def test_closed_chat_not_listed(tmp_path: Path) -> None:
    # Review mode: the record holds only chat 1; chat 2 is new, so it is closed.
    fake = fake_with(person(1, "Anna Test"))
    path = lists(tmp_path, opened="mode: review\n")
    first = await serve(fake, path).call_tool("sent_chats", {})
    assert "Anna Test" in text_of(first)  # type: ignore[arg-type]
    fake.add_chat(person(2, "New Client Y", minutes=1))
    text = text_of(await serve(fake, path).call_tool("sent_chats", {}))  # type: ignore[arg-type]
    assert "New Client Y" not in text
    assert "more chat" not in text
    assert only_read_only_calls(fake)


async def test_more_line_ignores_excluded_chat(tmp_path: Path) -> None:
    # 21 sent chats, one excluded: 20 are left, so there is no "more" line.
    chats = [person(i, f"Test Person {i}", minutes=i) for i in range(1, 22)]
    text = text_of(await ask(fake_with(*chats), lists(tmp_path, excluded="21\n")))
    assert len([ln for ln in text.splitlines() if "  sent " in ln]) == 20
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


async def test_last_message_word_appears_nowhere() -> None:
    fake = fake_with(person(7, "Anna Test"))
    fake.messages[7] = [MessageInfo(10, NOW, "Test User", None, "distinctivewordzq")]
    text = text_of(await ask(fake))
    assert "Anna Test" in text
    assert "distinctivewordzq" not in text
    assert "read_messages" not in {name for name, _ in fake.calls}


async def test_nothing_is_marked_as_read() -> None:
    fake = fake_with(person(1, count=4), person(2, "Boris Test", outbox_read_max=9))
    assert "Anna Test" in text_of(await ask(fake))
    assert only_read_only_calls(fake)
    assert not any(
        word in name
        for name, _ in fake.calls
        for word in ("read_history", "mark", "send", "delete", "mute", "archive")
    )


# --- Read time requests (slice 2) ---------------------------------------------------------


def asked_chats(fake: FakeTelegram) -> set[object]:
    return {args[0] for name, args in fake.calls if name == "outbox_read_date"}


async def test_no_request_for_excluded_chat(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Clara Test"), person(2, "Anna Test"))
    fake.folders = [FolderRule("Work", included_ids=frozenset({3}))]
    fake.add_chat(person(3, "Dana Test"))
    await ask(fake, lists(tmp_path, excluded="1\nfolder: Work\n"))
    assert asked_chats(fake) == {2}


async def test_no_request_for_closed_chat(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Anna Test"))
    path = lists(tmp_path, opened="mode: review\n")
    await serve(fake, path).call_tool("sent_chats", {})
    fake.calls.clear()
    fake.add_chat(person(2, "New Client Y", minutes=1))
    await serve(fake, path).call_tool("sent_chats", {})
    assert asked_chats(fake) == {1}


async def test_no_request_with_broken_exclusion_list(tmp_path: Path) -> None:
    fake = fake_with(person(1, "Anna Test"))
    await ask(fake, lists(tmp_path, excluded="Anna Test\n"))
    assert asked_chats(fake) == set()


async def test_warning_holds_only_the_error_name(caplog: pytest.LogCaptureFixture) -> None:
    fake = fake_with(person(987654321, "Zyxwname Test", minutes=17))
    fake.outbox_reads[987654321] = TgError("BadRequest")
    with caplog.at_level("DEBUG"):
        text = text_of(await ask(fake))
    assert "read, time not available" in text
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "read time request failed: BadRequest" in logged
    when = (NOW - datetime.timedelta(minutes=17)).astimezone()
    for planted in ("987654321", "Zyxwname", f"{when:%H:%M}", f"{when:%Y-%m-%d}"):
        assert planted not in logged
