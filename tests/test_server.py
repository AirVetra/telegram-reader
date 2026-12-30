"""The MCP server in process: tool list, per-call checks as error results, find_chats output."""

import ast
import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

import tg_reader
from tg_reader import access, errors, formatting, secrets_store
from tg_reader.access import FolderRule
from tg_reader.errors import ApiKeysRejected, FloodWait, NotAnswering, Offline, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, Me

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
SRC = Path(tg_reader.__file__).resolve().parent


def chat(chat_id: int, name: str, username: str | None = None, **kw: object) -> ChatInfo:
    return ChatInfo(chat_id, ChatKind.GROUP, name, username, False, **kw)  # type: ignore[arg-type]


def make(fake: FakeTelegram, path: Path | None = None) -> MCPServer:
    async def no_sleep(_: float) -> None:
        return None

    return build_server(lambda _creds: fake, no_sleep, path)


async def find(server: MCPServer, text: str) -> CallToolResult:
    result = await server.call_tool("find_chats", {"text": text})
    assert isinstance(result, CallToolResult)
    return result


def only_text(result: CallToolResult) -> str:
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


@pytest.fixture
def signed_in() -> None:
    secrets_store.save(CREDS)


# Changed on purpose by spec 017: eight tools, `read_around` and `read_replies` added.
# Old names: test_tools_are_exactly_the_six_and_read_only,
# test_tools_are_exactly_the_seven_and_read_only
# Changed on purpose by spec 019: nine tools, `unanswered_chats` added.
# Old name: test_tools_are_exactly_the_eight_and_read_only
# Changed on purpose by spec 022: ten tools, `sent_chats` added.
# Old name: test_tools_are_exactly_the_nine_and_read_only
# Changed on purpose by spec 024: eleven tools, `saved_tags` added.
# Old name: test_tools_are_exactly_the_ten_and_read_only (the set above without `saved_tags`)
# Changed on purpose by spec 024: twelve tools, `saved_by_tag` added.
# Old name: test_tools_are_exactly_the_eleven_and_read_only (the set above without `saved_by_tag`)
# Changed on purpose by spec 024: thirteen tools, `chat_folders` added.
# Old name: test_tools_are_exactly_the_twelve_and_read_only (the set above without `chat_folders`)
# Changed on purpose by spec 024: fourteen tools, `folder_chats` added.
# Old name: test_tools_are_exactly_the_thirteen_and_read_only (the set above without `folder_chats`)
# Changed on purpose by spec 023: fifteen tools, `attachment_text` added.
# Old name: test_tools_are_exactly_the_fourteen_and_read_only (the set above without
# `attachment_text`)
# Changed on purpose by spec 018: sixteen tools, `list_topics` added.
# Old name: test_tools_are_exactly_the_fifteen_and_read_only (the set above without `list_topics`)
# Changed on purpose by spec 026: seventeen tools, `people_counts` added (`poll_voters` follows in
# a later slice).
# Old name: test_tools_are_exactly_the_sixteen_and_read_only (the set below without
# `people_counts`)
# Changed on purpose by spec 026: eighteen tools, `read_period` added.
# Old name: test_tools_are_exactly_the_seventeen_and_read_only (the set below without `read_period`)
# Changed on purpose by spec 026: nineteen tools, `poll_voters` added.
# Old name: test_tools_are_exactly_the_eighteen_and_read_only (the set below without `poll_voters`)
# Changed on purpose by spec 028: one more tool (`waiting_chats`);
# the old name was `test_tools_are_exactly_the_nineteen_and_read_only`.
# Changed on purpose by spec 031: one more tool (`unanswered_mentions`);
# the old name was `test_tools_are_exactly_the_twenty_and_read_only`.
# Changed on purpose by this slice: one more tool (`status`);
# the old name was `test_tools_are_exactly_the_twenty_one_and_read_only`.
# Changed on purpose by spec 034: one more tool (`folder_digest`);
# the old name was `test_tools_are_exactly_the_twenty_two_and_read_only`.
# Changed on purpose by spec 044: one more tool (`voice_text`);
# the old name was `test_tools_are_exactly_the_twenty_three_and_read_only`.
# Changed on purpose by spec 046: two more tools; `voice_model_download` is the one tool that is
# not read only (it writes the model files and changes nothing in Telegram).
# Changed on purpose by specs 050 and 052: twenty-nine tools, `view_picture` and
# `search_in_files` added. Old name:
# `test_tools_are_exactly_the_twenty_seven_and_read_only_but_the_download`.
# Changed on purpose by spec 057: thirty tools, `search_in_voice` added.
# Changed on purpose by spec 060: thirty-one tools, `list_chats` added.
# Changed on purpose by spec 062: thirty-two tools, `chat_info` added.
# Changed on purpose by spec 062: thirty-three tools, `search_public_chats` added.
# Changed on purpose by spec 062: thirty-four tools, `scheduled_messages` added.
# Changed on purpose by spec 069: thirty-five tools, `morning_digest` added, and one prompt.
# Changed on purpose by specs 059 and 071: thirty-seven tools.
# Changed on purpose by specs 074 and 076: thirty-nine tools.
async def test_tools_are_exactly_the_thirty_nine_and_read_only_but_the_download() -> None:
    server = make(FakeTelegram())
    tools = await server.list_tools()
    assert {t.name for t in tools} == {
        "find_chats",
        "list_chats",  # changed on purpose by spec 060
        "scheduled_messages",  # spec 062
        "search_public_chats",  # spec 062
        "chat_info",  # spec 062
        "read_messages",
        "read_around",
        "read_replies",
        "search_chat",
        "search_all_chats",
        "search_in_files",  # changed on purpose by spec 052
        "search_in_voice",  # changed on purpose by spec 057
        "search_public_posts",
        "unread_chats",
        "unanswered_chats",
        "sent_chats",
        "saved_tags",
        "saved_by_tag",
        "chat_folders",
        "folder_chats",
        "folder_digest",
        "attachment_text",
        "view_picture",  # changed on purpose by spec 050
        "voice_text",  # changed on purpose by spec 044
        "voice_model_download",
        "voice_model_status",
        "list_topics",
        "people_counts",
        "read_period",
        "poll_voters",
        "message_reactions",  # changed on purpose by spec 038
        "waiting_chats",
        "unanswered_mentions",
        "status",
        "morning_digest",  # spec 069
        "my_messages",  # spec 059
        "person_info",  # spec 071
        "new_reactions",  # spec 074
        "chats_in_period",  # spec 076
    }
    for tool in tools:
        annotations = tool.annotations
        assert annotations is not None
        assert annotations.read_only_hint is (tool.name != "voice_model_download")
        assert annotations.destructive_hint is False
        assert annotations.idempotent_hint is True
        assert annotations.open_world_hint is True
        assert tool.output_schema is None  # one plain text block, no structured copy
    assert await server.list_resources() == []
    assert [prompt.name for prompt in await server.list_prompts()] == ["morning"]


async def test_not_signed_in_is_an_error_result_with_the_exact_text() -> None:
    fake = FakeTelegram()
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == (
        "Telegram Reader is not signed in. "
        "Ask the owner to run the sign-in command in their own terminal."
    )
    assert fake.calls == []  # no client, no network


async def test_list_problem_comes_before_any_connection(signed_in: None, tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("nonsense\n", encoding="utf-8")
    fake = FakeTelegram()
    result = await find(make(fake, path), "x")
    assert result.is_error is True
    assert only_text(result) == errors.exclusion_problem(1, errors.EXCLUSION_NO_CHAT_NUMBER)
    assert fake.calls == []


async def test_offline(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.errors["connect"] = Offline("x")
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == (
        "Could not reach Telegram. Check the internet connection and try again."
    )


@pytest.mark.parametrize("where", ["connect", "list_dialogs"])
async def test_a_failing_telegram_is_not_an_unexpected_error(signed_in: None, where: str) -> None:
    fake = FakeTelegram()
    fake.errors[where] = NotAnswering("NotAnswering")
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == (
        "Telegram is not answering this request now. Try again in a few minutes."
    )


async def test_ended_sign_in_is_cleared_and_reported(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.me = None
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == (
        "The Telegram sign-in is no longer valid (it was ended in Telegram). "
        "Ask the owner to run the sign-in command in their own terminal."
    )
    assert secrets_store.load() == Credentials(api_id=1, api_hash="h" * 32, session=None)


async def test_ended_sign_in_and_keychain_refuses_the_clear_gives_the_same_text(
    signed_in: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(failed: str | None = None) -> Credentials | None:
        raise errors.KeychainSaveFailed("KeychainSaveFailed")

    monkeypatch.setattr(secrets_store, "clear_session", refuse)
    fake = FakeTelegram()
    fake.me = None
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == errors.MCP_SIGN_IN_INVALID
    assert "sign-out" not in only_text(result)


async def test_unreadable_folders(signed_in: None, tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.errors["list_folders"] = TgError("RpcCallFail")
    result = await find(make(fake, path), "x")
    assert result.is_error is True
    assert only_text(result) == errors.FOLDERS_UNREADABLE


async def test_unknown_folder_gives_the_list_problem_with_its_line(
    signed_in: None, tmp_path: Path
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("# c\nfolder: Wrok\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work")]
    result = await find(make(fake, path), "x")
    assert result.is_error is True
    assert only_text(result) == errors.exclusion_problem(2, 'no Telegram folder is named "Wrok"')


async def test_long_wait_text(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.errors["list_dialogs"] = FloodWait(3600)
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == (
        "Telegram asks to wait 1 hour before the next request. Try again after that."
    )


async def test_rejected_stored_keys_are_deleted_and_returned_as_text(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")
    result = await find(make(fake), "x")
    assert result.is_error is True
    assert only_text(result) == errors.API_KEYS_STORED_REJECTED
    assert secrets_store.load() is None


async def test_rejected_keys_and_keychain_refuses_the_delete(
    signed_in: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # spec 036: `delete` reports a store failure with this error
    def refuse(_rejected: object) -> None:
        raise errors.KeychainSaveFailed("KeychainSaveFailed")

    monkeypatch.setattr(secrets_store, "delete", refuse)
    fake = FakeTelegram()
    fake.errors["connect"] = ApiKeysRejected("ApiIdInvalid")
    result = await find(make(fake), "x")
    assert only_text(result) == errors.KEYCHAIN_SAVE_FAILED


async def test_the_client_is_disconnected_after_each_call(signed_in: None) -> None:
    fake = FakeTelegram()
    await find(make(fake), "x")
    assert [n for n, _ in fake.calls][-1] == "disconnect"


async def test_empty_text_is_refused_by_the_schema(signed_in: None) -> None:
    fake = FakeTelegram()
    with pytest.raises(Exception):  # noqa: B017, PT011 - the SDK's own validation error
        await find(make(fake), "")
    assert fake.calls == []


async def test_matches_come_with_the_header_in_one_text_block(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1"), chat(-2, "Other")]
    result = await find(make(fake), "test group")
    assert not result.is_error
    assert only_text(result).splitlines() == [formatting.HEADER, "-1  group  Test Group 1"]
    assert result.structured_content is None


@pytest.mark.parametrize("text", ["nothing here", "Client Project"])
async def test_no_match_has_no_header(signed_in: None, tmp_path: Path, text: str) -> None:
    path = tmp_path / "list.txt"
    path.write_text("-3 Client Project X\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1"), chat(-3, "Client Project X")]
    result = await find(make(fake, path), text)
    assert not result.is_error
    assert only_text(result) == f'No chat matches "{text}".'


async def test_the_flood_wait_notice_goes_to_the_log_not_stdout(
    signed_in: None, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeTelegram()
    fake.errors["list_dialogs"] = FloodWait(5)
    fake.dialogs = [chat(-1, "Test Group 1")]
    result = await find(make(fake), "test")
    assert not result.is_error
    assert capsys.readouterr().out == ""
    assert "Telegram asked to wait 5 seconds. Waiting…" in caplog.text


async def test_an_unexpected_error_is_logged_to_stderr_not_stdout(
    signed_in: None, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeTelegram()
    fake.errors["list_dialogs"] = RuntimeError("synthetic failure")
    with pytest.raises(Exception, match="Error executing tool find_chats"):
        await make(fake).call_tool("find_chats", {"text": "test"})
    assert capsys.readouterr().out == ""
    assert "Unexpected error in find_chats" in caplog.text
    assert "RuntimeError" in caplog.text  # by class and place, never its text (spec 054)
    assert "synthetic failure" not in caplog.text


# --- no print() on the serve path ------------------------------------------------------------


def _serve_path_files() -> set[Path]:
    """Every tg_reader module that `server.py` imports, directly or through other modules."""
    todo, seen = [SRC / "server.py"], set[Path]()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            for mod in mods:
                if not mod.startswith("tg_reader."):
                    continue
                rel = Path(*mod.split(".")[1:])
                for candidate in (SRC / rel.with_suffix(".py"), SRC / rel / "__init__.py"):
                    if candidate.is_file():
                        todo.append(candidate)
    return seen


def print_calls(source: str) -> list[int]:
    return [
        n.lineno
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
    ]


def test_no_print_call_in_any_module_the_serve_path_imports() -> None:
    files = _serve_path_files()
    names = {p.name for p in files}
    assert {"server.py", "service.py", "access.py", "formatting.py", "waits.py"} <= names
    assert "dialogs.py" not in names  # the commands that print are not on the path
    bad = {p.name: print_calls(p.read_text(encoding="utf-8")) for p in files}
    assert {k: v for k, v in bad.items() if v} == {}


def test_the_print_check_sees_a_print_call() -> None:
    assert print_calls("x = 1\nprint('a')\n") == [2]
    assert print_calls("def f(n=print): ...\n") == []


# --- the 60-second chat-list cache (tech spec 2.2) -------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_cached(fake: FakeTelegram, path: Path | None = None) -> tuple[MCPServer, Clock]:
    async def no_sleep(_: float) -> None:
        return None

    clock = Clock()
    return build_server(lambda _creds: fake, no_sleep, path, clock), clock


def names(fake: FakeTelegram) -> list[str]:
    return [n for n, _ in fake.calls]


async def read(server: MCPServer, chat_ref: str | int) -> CallToolResult:
    result = await server.call_tool("read_messages", {"chat": chat_ref})
    assert isinstance(result, CallToolResult)
    return result


async def test_second_call_within_60_s_skips_the_dialog_pass_but_reads_folders_and_the_list(
    signed_in: None, tmp_path: Path
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1")]
    fake.folders = [FolderRule(title="Work", included_ids=frozenset({-9}))]
    server, clock = make_cached(fake, path)
    await find(server, "test")
    fake.calls.clear()
    path.write_text("folder: Work\n-77 Other\n", encoding="utf-8")  # the list is read again
    clock.now += 59
    result = await find(server, "test")
    assert only_text(result).splitlines()[-1] == "-1  group  Test Group 1"
    assert "list_dialogs" not in names(fake)
    assert names(fake).count("list_folders") == 1
    assert names(fake).count("get_me") == 1


async def test_chat_moved_into_the_excluded_folder_is_refused_on_the_cache_hit(
    signed_in: None, tmp_path: Path
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1")]
    fake.folders = [FolderRule(title="Work", included_ids=frozenset())]
    server, _ = make_cached(fake, path)
    assert not (await read(server, -1)).is_error
    fake.folders = [FolderRule(title="Work", included_ids=frozenset({-1}))]
    fake.calls.clear()
    second = await read(server, -1)
    assert second.is_error is True
    assert "list_dialogs" not in names(fake)
    assert "read_messages" not in names(fake)


async def test_after_60_s_the_dialog_pass_runs_again(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1")]
    server, clock = make_cached(fake)
    await find(server, "test")
    fake.calls.clear()
    await find(server, "test")
    assert "list_dialogs" not in names(fake)  # the cache is in use before the drop
    clock.now += 60
    fake.calls.clear()
    await find(server, "test")
    assert names(fake).count("list_dialogs") == 1


async def test_a_new_session_string_drops_the_cache(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1")]
    server, _ = make_cached(fake)
    await find(server, "test")
    fake.calls.clear()
    await find(server, "test")
    assert "list_dialogs" not in names(fake)  # the cache is in use before the drop
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="other"))
    fake.calls.clear()
    await find(server, "test")
    assert names(fake).count("list_dialogs") == 1


async def test_an_ended_session_drops_the_cache(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1")]
    server, _ = make_cached(fake)
    await find(server, "test")
    fake.calls.clear()
    await find(server, "test")
    assert "list_dialogs" not in names(fake)  # the cache is in use before the drop
    fake.me = None
    ended = await find(server, "test")
    assert ended.is_error is True
    fake.me = Me("Test", "User", "+10000001234")
    secrets_store.save(CREDS)
    fake.calls.clear()
    await find(server, "test")
    assert names(fake).count("list_dialogs") == 1


async def test_a_cache_hit_hands_the_peer_index_to_the_new_client(signed_in: None) -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(-1, "Test Group 1")]
    server, _ = make_cached(fake)
    await read(server, -1)
    assert fake.peers_loaded == []  # a miss builds the index itself
    await read(server, -1)
    assert fake.peers_loaded == [{-1: "peer--1"}]


async def test_both_search_tools_say_the_owner_can_be_the_sender() -> None:
    """Spec 012: the owner can be the sender in both search tools, so both descriptions say so."""
    tools = {t.name: t for t in await make(FakeTelegram()).list_tools()}
    for name in ("search_chat", "search_all_chats"):
        tool = tools[name]
        assert "or the owner by own @name or the Saved Messages chat number" in (
            tool.description or ""
        )
        sender = tool.input_schema["properties"]["sender"]
        assert sender["description"] == (
            "Only messages from this person or bot, or the owner: chat number or @name"
        )


async def test_message_tool_texts_name_the_new_lines() -> None:
    # Spec 025, functional 2.8 criterion 3.
    tools = {t.name: (t.description or "") for t in await make(FakeTelegram()).list_tools()}
    for name in (
        "read_messages",
        "search_chat",
        "search_all_chats",
        "search_public_posts",
        "read_around",
        "read_replies",
    ):
        for word in ("calls", "polls", "durations", "sizes"):
            assert word in tools[name].lower(), (name, word)
    assert "missed call" in tools["unanswered_chats"]
    assert "an answered call does not list the chat" in tools["unanswered_chats"]


_ANALYSED = "do not know they are analysed"


async def test_people_tool_texts_name_the_limits() -> None:
    """Spec 026, functional 2.7 and 2.9: what the three tool texts tell Claude."""
    tools = {t.name: (t.description or "") for t in await make(FakeTelegram()).list_tools()}
    # read_period has its own check in tests/test_read_period_reader.py.
    for phrase in ("activity only", "your impression", "links", _ANALYSED):
        assert phrase in tools["people_counts"], phrase
    voters = tools["poll_voters"]
    for phrase in (
        _ANALYSED,
        "channel polls and anonymous polls cannot be read",
        "the owner must have voted",
    ):
        assert phrase in voters, phrase


async def test_reactions_tool_text_names_what_is_not_shown() -> None:
    """Spec 038, AC26."""
    tools = {t.name: (t.description or "") for t in await make(FakeTelegram()).list_tools()}
    for phrase in ("does not mean that nobody reacted", "hidden", "do not know"):
        assert phrase in tools["message_reactions"], phrase


async def test_people_counts_text_names_the_counts_so_far() -> None:
    """Spec 027, functional 2.7: the tool text tells Claude a long wait gives the counts so far."""
    tools = {t.name: (t.description or "") for t in await make(FakeTelegram()).list_tools()}
    assert "the counts so far" in tools["people_counts"]


# --- status (read-only, no Telegram client) -------------------------------------------------


async def test_status_never_builds_a_client_and_prints_no_secrets() -> None:
    fake = FakeTelegram()
    server = make(fake)
    result = await server.call_tool("status", {})
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    text = only_text(result)
    assert fake.calls == []  # no client, no network
    assert "Sign-in stored: no" in text
    assert "Run tg-reader login in your own terminal." in text
    for secret in (
        CREDS.api_hash,
        CREDS.session,
        str(SRC.parent),
        "excluded-chats",
        "opened-chats",
        "known-chats",
    ):  # noqa: E501
        if len(secret) > 1:
            assert secret not in text


async def test_status_signed_in_no_login_step(signed_in: None) -> None:
    server = make(FakeTelegram())
    lines = only_text(await server.call_tool("status", {})).splitlines()
    assert lines[0] == "Sign-in stored: yes"
    assert "Run tg-reader login in your own terminal." not in lines


async def test_status_lists_found_with_line_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    list_file = tmp_path / "excluded-chats.txt"
    list_file.write_text("-1 one\n-2 two\n# comment\n", encoding="utf-8")
    (tmp_path / "opened-chats.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(access, "default_path", lambda: list_file)
    server = make(FakeTelegram())
    lines = only_text(await server.call_tool("status", {})).splitlines()
    assert lines[1] == "Exclusion list: found (3 lines)"
    assert lines[2] == "Opened list: found (0 lines)"
    assert lines[3] == "Lists folder set: no"
    assert lines[4] == "Server version: 1.19.0"


async def test_status_missing_lists(
    signed_in: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access, "default_path", lambda: tmp_path / "missing" / "excluded-chats.txt")
    server = make(FakeTelegram())
    lines = only_text(await server.call_tool("status", {})).splitlines()
    assert lines[0] == "Sign-in stored: yes"
    assert lines[1] == "Exclusion list: missing (0 lines)"
    assert lines[2] == "Opened list: missing (0 lines)"
    assert "Run tg-reader login in your own terminal." not in lines
    assert any(line.startswith("Create the exclusion list") for line in lines)


async def test_status_does_not_delete_a_damaged_item(memory_keyring) -> None:
    memory_keyring.set_password(secrets_store.SERVICE, secrets_store.ACCOUNT, "{not valid json")
    server = make(FakeTelegram())
    result = await server.call_tool("status", {})
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    text = only_text(result)
    assert "Sign-in stored: damaged" in text
    assert "Run tg-reader login in your own terminal." in text
    # The damaged item must still be there: status never deletes or changes anything.
    assert (
        memory_keyring.get_password(secrets_store.SERVICE, secrets_store.ACCOUNT)
        == "{not valid json"
    )  # noqa: E501


async def test_status_writes_only_the_call_log_line(tmp_path: Path) -> None:
    from tg_reader.call_log import CallLog

    def no_sleep(_: float) -> None:
        return None

    folder = tmp_path / "log"
    now = datetime.datetime(2026, 12, 21, 0, 0, 0)
    server = build_server(
        lambda _creds: FakeTelegram(),
        no_sleep,
        tmp_path / "lists",
        lambda: 0.0,
        call_log=CallLog(folder, lambda: now, actions=["status"]),
        now=lambda: now,
    )

    def tree() -> dict[str, bytes]:
        return {
            p.relative_to(tmp_path).as_posix(): p.read_bytes()
            for p in tmp_path.rglob("*")
            if p.is_file()
        }

    before = tree()
    result = await server.call_tool("status", {})
    after = tree()
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    changed = {name for name in after if after[name] != before.get(name)}
    assert changed == {"log/calls.log"}


async def test_status_output_never_contains_chat_number_path_phone_or_key() -> None:
    secrets_store.save(CREDS)
    server = make(FakeTelegram())
    result = await server.call_tool("status", {})
    assert isinstance(result, CallToolResult)
    assert not result.is_error
    text = only_text(result)
    for secret in (
        CREDS.api_hash,
        CREDS.session,
        str(SRC.parent),
        "1234567890",  # a chat number
        "+15550001234",  # a phone number
    ):
        if len(secret) > 1:
            assert secret not in text
