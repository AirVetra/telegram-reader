"""The one writer (spec 020, technical spec 2.5): every tool and outcome leaves exactly one line.

@spec: 020-local-call-log

The real server over a fake Telegram, a call log in a temporary folder, a fixed clock.
"""

import asyncio
import contextlib
import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from call_log_world import (
    ANNA,
    CHANNEL,
    GROUP,
    NEW_Y,
    SECRET,
    WHEN,
    call,
    line,
    logged_server,
    msg,
    read_log,
    scene,
)
from fakes import FakeTelegram, unread_chat
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from tg_reader import call_log, service
from tg_reader.access import FolderRule
from tg_reader.errors import ChatNotFound, FloodWait, TgError
from tg_reader.service import SearchAllResult
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    PostHit,
    PostsPage,
    UnreadState,
)

NUMBER = str(GROUP.chat_id)


async def test_read_messages_by_number_logged(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    is_error, _ = await call(server, "read_messages", chat=GROUP.chat_id, limit=20)
    assert not is_error
    assert read_log(folder) == [line("read_messages", NUMBER, 20, "ok")]


async def test_at_name_logged_as_number(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    is_error, _ = await call(server, "read_messages", chat="@test_channel")
    assert not is_error
    assert read_log(folder) == [line("read_messages", str(CHANNEL.chat_id), 1, "ok")]


async def test_excluded_chat_logged_with_number_refused(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path, excluded=f"{SECRET.chat_id}\n")
    is_error, _ = await call(server, "read_messages", chat=SECRET.chat_id)
    assert is_error
    assert read_log(folder) == [line("read_messages", "-5", 0, "refused")]


async def test_excluded_chat_by_at_name_logged_with_number(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path, excluded=f"{CHANNEL.chat_id}\n")
    is_error, _ = await call(server, "search_chat", chat="@test_channel", words="news")
    assert is_error
    assert read_log(folder) == [line("search_chat", str(CHANNEL.chat_id), 0, "refused")]


async def test_closed_chat_logged_with_number_refused(tmp_path: Path) -> None:
    fake = scene()
    server, folder = logged_server(fake, tmp_path, opened="mode: review\n")
    await call(server, "read_messages", chat=ANNA.chat_id)  # the first call seeds the record
    fake.add_chat(NEW_Y)
    is_error, _ = await call(server, "read_messages", chat=NEW_Y.chat_id)
    assert is_error
    assert read_log(folder)[-1] == line("read_messages", str(NEW_Y.chat_id), 0, "refused")


async def test_sender_refusal_keeps_the_chat_number(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    is_error, _ = await call(server, "search_chat", chat=GROUP.chat_id, words="x", sender="@nobody")
    assert is_error
    assert read_log(folder) == [line("search_chat", NUMBER, 0, "refused")]


async def test_not_found_after_resolve_keeps_the_number(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["read_messages"] = TgError("ChatNotFound")
    server, folder = logged_server(fake, tmp_path)
    is_error, _ = await call(server, "read_messages", chat=GROUP.chat_id)
    assert is_error
    assert read_log(folder) == [line("read_messages", NUMBER, 0, "refused")]


async def test_chat_not_found_before_resolve_is_a_dash(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    is_error, _ = await call(server, "read_messages", chat=99999)
    assert is_error
    assert read_log(folder) == [line("read_messages", "-", 0, "refused")]


async def test_refused_and_error_calls_leave_a_line(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["list_dialogs"] = FloodWait(100)  # longer than 60 s: a long wait
    server, folder = logged_server(fake, tmp_path)
    is_error, _ = await call(server, "find_chats", text="Client")
    assert is_error
    is_error, _ = await call(server, "read_messages", chat=99999)
    assert is_error
    assert read_log(folder) == [
        line("find_chats", "-", 0, "error"),
        line("read_messages", "-", 0, "refused"),
    ]


async def test_all_and_dash_chat_entries_and_counts(tmp_path: Path) -> None:
    fake = scene()
    when = datetime.datetime(2026, 12, 17, 9, 0, tzinfo=datetime.UTC)
    hits = tuple(Hit(GROUP.chat_id, when, msg(n, f"contract {n}")) for n in (7, 6))
    fake.global_pages[None] = GlobalPage(hits, None, True)
    fake.posts_pages[None] = PostsPage(
        (PostHit(CHANNEL, when, msg(9, "news #news", CHANNEL)),), None, True
    )
    fake.dialogs.append(unread_chat(-77, ChatKind.GROUP, "Unread Group", count=3, last=when))
    server, folder = logged_server(fake, tmp_path)
    await call(server, "search_all_chats", words="contract")
    await call(server, "search_public_posts", hashtag="news")
    await call(server, "unread_chats")
    await call(server, "find_chats", text="Client")
    await call(server, "search_chat", chat=GROUP.chat_id, words="contract")
    await call(server, "read_around", chat=GROUP.chat_id, message=12)
    await call(server, "read_replies", chat=GROUP.chat_id, message=20)
    assert read_log(folder) == [
        line("search_all_chats", "all", 2, "ok"),
        line("search_public_posts", "-", 1, "ok"),
        line("unread_chats", "-", 1, "ok"),
        line("find_chats", "-", 1, "ok"),
        line("search_chat", NUMBER, 2, "ok"),
        line("read_around", NUMBER, 11, "ok"),
        line("read_replies", NUMBER, 2, "ok"),
    ]


async def test_count_is_blocks_kept_after_cut(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[GROUP.chat_id] = [msg(n, "w" * 1900) for n in range(40, 0, -1)]
    server, folder = logged_server(fake, tmp_path)
    is_error, text = await call(server, "read_messages", chat=GROUP.chat_id, limit=40)
    assert not is_error
    kept = sum(1 for part in text.split("\n") if part.startswith("#"))
    assert 0 < kept < 40  # the 40,000-character cut dropped some
    assert read_log(folder) == [line("read_messages", NUMBER, kept, "ok")]


async def test_zero_on_every_empty_and_no_match_path(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[GROUP.chat_id] = [msg(1, "alone")]
    server, folder = logged_server(fake, tmp_path)
    await call(server, "read_messages", chat=ANNA.chat_id, since_hours=1)  # nothing that recent
    await call(server, "search_chat", chat=GROUP.chat_id, words="zzz")
    await call(server, "search_all_chats", words="zzz")
    await call(server, "search_public_posts", hashtag="nothing")
    await call(server, "unread_chats")
    await call(server, "find_chats", text="zzz")
    await call(server, "read_replies", chat=GROUP.chat_id, message=1)
    assert read_log(folder) == [
        line("read_messages", str(ANNA.chat_id), 0, "ok"),
        line("search_chat", NUMBER, 0, "ok"),
        line("search_all_chats", "all", 0, "ok"),
        line("search_public_posts", "-", 0, "ok"),
        line("unread_chats", "-", 0, "ok"),
        line("find_chats", "-", 0, "ok"),
        line("read_replies", NUMBER, 0, "ok"),
    ]


async def test_crash_gives_exactly_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic crash")

    monkeypatch.setattr(service, "find_chats", boom)
    server, folder = logged_server(scene(), tmp_path)
    with pytest.raises(UnexpectedToolError):
        await server.call_tool("find_chats", {"text": "Client"})
    assert read_log(folder) == [line("find_chats", "-", 0, "error")]


async def test_formatter_error_gives_one_error_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    broken = SearchAllResult(shown=(), words="x", more=True, continue_before=None)

    async def fake_search(*_args: object, **_kwargs: object) -> SearchAllResult:
        return broken

    monkeypatch.setattr(service, "search_all_chats", fake_search)
    server, folder = logged_server(scene(), tmp_path)
    with pytest.raises(UnexpectedToolError):
        await server.call_tool("search_all_chats", {"words": "x"})
    assert read_log(folder) == [line("search_all_chats", "all", 0, "error")]
    # The formatter runs inside the tool's `try`, so the technical log has the traceback too.
    assert "Unexpected error in search_all_chats" in caplog.text


async def test_cancelled_call_gives_one_error_line(tmp_path: Path) -> None:
    started = asyncio.Event()

    class Hanging(FakeTelegram):
        async def list_dialogs(self) -> list[object]:  # type: ignore[override]
            started.set()
            await asyncio.Event().wait()
            return []

    fake = Hanging()
    fake.__dict__.update(scene().__dict__)
    server, folder = logged_server(fake, tmp_path)
    task = asyncio.create_task(server.call_tool("find_chats", {"text": "Client"}))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert read_log(folder) == [line("find_chats", "-", 0, "error")]


async def test_sdk_refused_input_logged_refused(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    with pytest.raises(Exception, match="read_messages"):
        await server.call_tool("read_messages", {"chat": GROUP.chat_id, "limit": 0})
    assert read_log(folder) == [line("read_messages", "-", 0, "refused")]


async def test_unknown_tool_gives_no_line(tmp_path: Path) -> None:
    server, folder = logged_server(scene(), tmp_path)
    with pytest.raises(Exception, match="nope"):
        await server.call_tool("nope", {})
    assert read_log(folder) == []


async def test_default_log_folder_is_resolved_in_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no `call_log`, the folder comes from `call_log.default_folder()` (patched by the
    conftest) and the actions are the registered tool names."""
    from call_log_world import lists

    from tg_reader.server import build_server

    chosen = tmp_path / "elsewhere"
    monkeypatch.setattr(call_log, "default_folder", lambda: chosen)
    fake = scene()

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path))
    await call(server, "find_chats", text="Client")
    assert len(read_log(chosen)) == 1
    assert read_log(chosen)[0].endswith(" | find_chats | - | 1 | ok")


def _all_subclasses(cls: type[BaseException]) -> set[type[BaseException]]:
    found: set[type[BaseException]] = set()
    for sub in cls.__subclasses__():
        found.add(sub)
        found |= _all_subclasses(sub)
    return found


def test_every_tg_error_in_exactly_one_set() -> None:
    classes = {TgError} | _all_subclasses(TgError)
    assert len(classes) > 20  # the walk really found the hierarchy
    sets = (call_log.REFUSED, call_log.ERROR, call_log.NOT_ON_SERVER)
    for cls in classes:
        assert sum(cls in group for group in sets) == 1, cls.__name__
    for group in sets:
        assert all(cls in classes for cls in group)


def test_outcome_for_uses_the_most_specific_class() -> None:
    from tg_reader.errors import ChatExcluded, LongWait

    assert call_log.outcome_for(ChatExcluded) is call_log.Outcome.REFUSED
    assert call_log.outcome_for(LongWait) is call_log.Outcome.ERROR
    assert call_log.outcome_for(ChatNotFound) is call_log.Outcome.REFUSED
    assert call_log.outcome_for(None) is call_log.Outcome.ERROR


def _waiting(chat_id: int, name: str = "Waiting Person") -> ChatInfo:
    return unread_chat(chat_id, ChatKind.PERSON, name, last=WHEN, last_out=False)


async def test_unanswered_chats_logs_a_dash_and_the_lines_shown(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs += [_waiting(-21), _waiting(-22), _waiting(-23)]
    server, folder = logged_server(fake, tmp_path)
    await call(server, "unanswered_chats")
    assert read_log(folder) == [line("unanswered_chats", "-", 3, "ok")]


async def test_unanswered_chats_zero_on_both_no_match_texts(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs += [_waiting(-21)]
    server, folder = logged_server(fake, tmp_path)
    await call(server, "unanswered_chats", since_hours=1)  # with limits: nothing that recent
    fake.dialogs = [GROUP]
    await call(server, "unanswered_chats")  # without limits
    assert read_log(folder) == [
        line("unanswered_chats", "-", 0, "ok"),
        line("unanswered_chats", "-", 0, "ok"),
    ]


async def test_unanswered_chats_count_is_lines_kept_after_cut(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs += [_waiting(-100 - n, f"Person {n} " + "w" * 900) for n in range(100)]
    server, folder = logged_server(fake, tmp_path)
    is_error, text = await call(server, "unanswered_chats", limit=100)
    assert not is_error
    kept = sum(1 for part in text.split("\n") if "Person " in part)
    assert 0 < kept < 100  # the 40,000-character cut dropped some
    assert read_log(folder) == [line("unanswered_chats", "-", kept, "ok")]


@pytest.mark.parametrize(
    "arguments",
    [
        {"since_hours": 2, "since": "2026-01-01"},
        {"min_waiting_hours": 0},
        {"limit": 0},
        {"since_hours": "abc"},  # refused by the SDK before the tool body runs
    ],
)
async def test_unanswered_chats_refused_input_logged_refused(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    server, folder = logged_server(scene(), tmp_path)
    with contextlib.suppress(Exception):  # the SDK refusal arrives as an exception
        await call(server, "unanswered_chats", **arguments)  # type: ignore[arg-type]
    assert read_log(folder) == [line("unanswered_chats", "-", 0, "refused")]


def _sent(chat_id: int, name: str = "Sent Person", read: int = 100) -> ChatInfo:
    """A chat whose last message is the owner's; `read` below 100 means "not read yet"."""
    return unread_chat(
        chat_id,
        ChatKind.PERSON,
        name,
        last=WHEN,
        last_out=True,
        last_id=100,
        outbox_read_max=read,
    )


async def test_sent_chats_logs_a_dash_and_the_lines_shown(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs += [_sent(-31, read=90), _sent(-32), _sent(-33)]
    server, folder = logged_server(fake, tmp_path)
    await call(server, "sent_chats")
    assert read_log(folder) == [line("sent_chats", "-", 3, "ok")]


async def test_sent_chats_zero_on_both_no_match_texts(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs += [_sent(-31)]
    server, folder = logged_server(fake, tmp_path)
    _, with_limits = await call(server, "sent_chats", since_hours=1)  # nothing that recent
    fake.dialogs = [GROUP]
    _, without_limits = await call(server, "sent_chats")
    assert with_limits == "No sent chats with these limits."
    assert without_limits == "No sent chats."
    assert read_log(folder) == [
        line("sent_chats", "-", 0, "ok"),
        line("sent_chats", "-", 0, "ok"),
    ]


async def test_sent_chats_count_is_lines_kept_after_cut(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs += [_sent(-100 - n, f"Person {n} " + "w" * 900) for n in range(50)]
    server, folder = logged_server(fake, tmp_path)
    is_error, text = await call(server, "sent_chats", limit=50)
    assert not is_error
    kept = sum(1 for part in text.split("\n") if "Person " in part)
    assert 0 < kept < 50  # the 40,000-character cut dropped some
    assert read_log(folder) == [line("sent_chats", "-", kept, "ok")]


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 51},
        {"since": "not-a-period"},
        {"since_hours": 2, "since": "2026-01-01"},
    ],
)
async def test_sent_chats_refused_input_logged_refused(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    server, folder = logged_server(scene(), tmp_path)
    is_error, _ = await call(server, "sent_chats", **arguments)  # type: ignore[arg-type]
    assert is_error
    assert read_log(folder) == [line("sent_chats", "-", 0, "refused")]


async def test_sent_chats_long_wait_logged_error(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["list_dialogs"] = FloodWait(120)  # longer than 60 s: a long wait
    server, folder = logged_server(fake, tmp_path)
    is_error, _ = await call(server, "sent_chats")
    assert is_error
    assert read_log(folder) == [line("sent_chats", "-", 0, "error")]


async def test_unanswered_mentions_logs_a_dash_and_the_lines_shown(tmp_path: Path) -> None:
    """Spec 031, tech spec 2.5: `<tool> | - | <shown> | ok`; the chat column stays a dash even
    with the `chat` input."""
    fake = scene()
    recent = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    ping = replace(msg(30, "ping", ANNA, names_owner=True), date=recent)  # in the default 7 days
    fake.mentions_hits[GROUP.chat_id] = [ping]
    server, folder = logged_server(fake, tmp_path)
    await call(server, "unanswered_mentions")
    await call(server, "unanswered_mentions", chat=GROUP.chat_id)
    assert read_log(folder) == [
        line("unanswered_mentions", "-", 1, "ok"),
        line("unanswered_mentions", "-", 1, "ok"),
    ]


async def test_unanswered_mentions_zero_on_both_no_match_texts(tmp_path: Path) -> None:
    fake = scene()
    # One group only: the ticking clock of `logged_server` would otherwise spend the
    # 15-second budget on a second candidate and add a "Not checked" line.
    fake.dialogs = [c for c in fake.dialogs if c.kind is not ChatKind.GROUP]
    server, folder = logged_server(fake, tmp_path)
    _, with_limits = await call(server, "unanswered_mentions", since_hours=1)
    _, without_limits = await call(server, "unanswered_mentions")
    assert with_limits == "No unanswered mentions with these limits."
    assert without_limits == "No unanswered mentions in the last 7 days."
    assert read_log(folder) == [
        line("unanswered_mentions", "-", 0, "ok"),
        line("unanswered_mentions", "-", 0, "ok"),
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 0},
        {"limit": 51},
        {"since_hours": 2, "since": "2026-01-01"},
        {"min_waiting_hours": 0},
        {"since": "not-a-period"},
    ],
)
async def test_unanswered_mentions_refused_input_logged_refused(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    server, folder = logged_server(scene(), tmp_path)
    is_error, _ = await call(server, "unanswered_mentions", **arguments)  # type: ignore[arg-type]
    assert is_error
    assert read_log(folder) == [line("unanswered_mentions", "-", 0, "refused")]


async def test_unanswered_mentions_long_wait_logged_error(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["list_dialogs"] = FloodWait(120)  # longer than 60 s: a long wait
    server, folder = logged_server(fake, tmp_path)
    is_error, _ = await call(server, "unanswered_mentions")
    assert is_error
    assert read_log(folder) == [line("unanswered_mentions", "-", 0, "error")]


def _digest_scene() -> FakeTelegram:
    """The call-log scene plus a "Family" folder of the group and Anna, with unread
    states so `folder_digest` covers them (spec 034)."""
    fake = scene()
    fake.folders = [FolderRule("Family", frozenset({GROUP.chat_id, ANNA.chat_id}))]
    fake.dialogs = [
        replace(GROUP, unread=UnreadState(25, 0, False, WHEN, None, last_id=25)),
        replace(ANNA, unread=UnreadState(1, 0, False, WHEN, None, last_id=1)),
        *fake.dialogs[2:],
    ]
    return fake


async def test_folder_digest_logs_a_dash_and_the_blocks_shown(tmp_path: Path) -> None:
    """Spec 034, tech spec 2.5: `<tool> | - | <shown> | ok`; `shown` counts the message
    blocks, not the chat entries (the group gives 5 of its 25, Anna gives 1)."""
    server, folder = logged_server(_digest_scene(), tmp_path, steady_clock=True)
    is_error, _ = await call(server, "folder_digest", folder="Family", since="2020-01-01")
    assert not is_error
    is_error, _ = await call(
        server, "folder_digest", folder="Family", per_chat=1, since="2020-01-01"
    )
    assert not is_error
    assert read_log(folder) == [
        line("folder_digest", "-", 6, "ok"),
        line("folder_digest", "-", 2, "ok"),
    ]


async def test_folder_digest_refused_input_logged_refused(tmp_path: Path) -> None:
    server, folder = logged_server(_digest_scene(), tmp_path, steady_clock=True)
    is_error, _ = await call(
        server, "folder_digest", folder="Family", per_chat=0, since="2020-01-01"
    )
    assert is_error
    is_error, _ = await call(server, "folder_digest", folder="Nothing")
    assert is_error
    assert read_log(folder) == [
        line("folder_digest", "-", 0, "refused"),
        line("folder_digest", "-", 0, "refused"),
    ]


async def test_folder_digest_long_wait_logged_error(tmp_path: Path) -> None:
    fake = _digest_scene()
    fake.errors["list_folders"] = FloodWait(120)  # longer than 60 s: a long wait
    server, folder = logged_server(fake, tmp_path, steady_clock=True)
    is_error, _ = await call(server, "folder_digest", folder="Family", since="2020-01-01")
    assert is_error
    assert read_log(folder) == [line("folder_digest", "-", 0, "error")]
