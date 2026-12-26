"""Acceptance criteria of functional spec 020, section 2.1 (what a log line holds), through the
real MCP server over a fake Telegram, a log in a temporary folder and the clock at
2026-12-18 14:03:22.

@spec: 020-local-call-log
"""

import asyncio
import datetime
import logging
from pathlib import Path

import pytest
from call_log_world import (
    ANNA,
    BORIS,
    CHANNEL,
    FIXED,
    GROUP,
    NEW_Y,
    SECRET,
    call,
    logged_server,
    msg,
    read_log,
    scene,
)
from conftest import is_root
from fakes import FakeTelegram, unread_chat

from tg_reader.commands import calls, status
from tg_reader.errors import FloodWait
from tg_reader.telegram.models import ChatKind, GlobalPage, Hit, PostHit, PostsPage, PostsQuota
from tg_reader.terminal import Terminal

WHEN = datetime.datetime(2026, 12, 17, 9, 0, tzinfo=datetime.UTC)


def whole(folder: Path) -> str:
    return (folder / "calls.log").read_text(encoding="utf-8")


async def test_read_20_messages_gives_the_example_line(tmp_path: Path) -> None:
    """2.1, criterion 1: reading 20 messages of chat -1001234567890 gives the exact line."""
    server, folder = logged_server(scene(), tmp_path)
    await call(server, "read_messages", chat=-1001234567890, limit=20)
    assert read_log(folder) == ["2026-12-18 14:03:22 | read_messages | -1001234567890 | 20 | ok"]


async def test_excluded_chat_gives_refused_with_its_number(tmp_path: Path) -> None:
    """2.1, criterion 2: an excluded chat gives its number, 0 results and "refused"."""
    server, folder = logged_server(scene(), tmp_path, excluded=f"{SECRET.chat_id}\n")
    await call(server, "read_messages", chat=SECRET.chat_id)
    assert read_log(folder) == ["2026-12-18 14:03:22 | read_messages | -5 | 0 | refused"]


async def test_closed_chat_gives_refused_with_its_number(tmp_path: Path) -> None:
    """2.1 and amendment (ii): a chat closed by review mode (spec 015) is logged like an
    excluded one: its number, 0 results and "refused".

    @regression
    """
    fake = scene()
    server, folder = logged_server(fake, tmp_path, opened="mode: review\n")
    await call(server, "read_messages", chat=ANNA.chat_id)  # the first call seeds the record
    fake.add_chat(NEW_Y)  # a chat that appeared after the record: closed until the owner opens it
    is_error, _ = await call(server, "read_messages", chat=NEW_Y.chat_id)
    assert is_error
    assert read_log(folder)[-1] == (
        f"2026-12-18 14:03:22 | read_messages | {NEW_Y.chat_id} | 0 | refused"
    )


async def test_search_all_logs_all_and_not_the_word(tmp_path: Path) -> None:
    """2.1, criterion 3: search in all chats for "contract" gives "all" and a count, no word."""
    fake = scene()
    fake.global_pages[None] = GlobalPage(
        (Hit(GROUP.chat_id, WHEN, msg(7, "the contract")),), None, True
    )
    server, folder = logged_server(fake, tmp_path)
    await call(server, "search_all_chats", words="contract")
    assert read_log(folder) == ["2026-12-18 14:03:22 | search_all_chats | all | 1 | ok"]
    assert "contract" not in whole(folder)


async def test_search_chat_with_sender_and_period_logs_number_and_count_only(
    tmp_path: Path,
) -> None:
    """2.1, criterion 4: one chat, "contract", "@boris_test" and a period: number and count only."""
    fake = scene()
    fake.senders["boris_test"] = BORIS
    server, folder = logged_server(fake, tmp_path)
    await call(
        server,
        "search_chat",
        chat=GROUP.chat_id,
        words="contract",
        sender="@boris_test",
        since="2026-01-01",
    )
    [only] = read_log(folder)
    assert only.startswith("2026-12-18 14:03:22 | search_chat | -1001234567890 | ")
    assert "contract" not in whole(folder) and "boris_test" not in whole(folder)


async def test_overview_logs_a_dash(tmp_path: Path) -> None:
    """2.1, criterion 5: the overview of unread chats has "-" as the chat entry."""
    fake = scene()
    fake.dialogs.append(unread_chat(-77, ChatKind.GROUP, "Unread Group", count=2, last=WHEN))
    server, folder = logged_server(fake, tmp_path)
    await call(server, "unread_chats")
    assert read_log(folder) == ["2026-12-18 14:03:22 | unread_chats | - | 1 | ok"]


async def test_unanswered_overview_logs_a_dash(tmp_path: Path) -> None:
    """2.1, criterion 5 for the later tool: "-" as the chat entry, no name in the file."""
    fake = scene()
    fake.dialogs.append(
        unread_chat(-88, ChatKind.PERSON, "Walter Hidden", count=1, last=WHEN, last_out=False)
    )
    server, folder = logged_server(fake, tmp_path)
    await call(server, "unanswered_chats")
    assert read_log(folder) == ["2026-12-18 14:03:22 | unanswered_chats | - | 1 | ok"]
    assert "Walter" not in whole(folder)


async def test_sent_overview_logs_a_dash(tmp_path: Path) -> None:
    """Spec 022: "-" as the chat entry, the lines shown, no name in the file."""
    fake = scene()
    for number, name in ((-91, "Walter Hidden"), (-92, "Zora Hidden")):
        fake.dialogs.append(
            unread_chat(
                number,
                ChatKind.PERSON,
                name,
                last=WHEN,
                last_out=True,
                last_id=100,
                outbox_read_max=90,
            )
        )
    server, folder = logged_server(fake, tmp_path)
    await call(server, "sent_chats")
    assert read_log(folder) == ["2026-12-18 14:03:22 | sent_chats | - | 2 | ok"]
    assert "Walter" not in whole(folder)


async def test_hashtag_search_holds_no_hashtag(tmp_path: Path) -> None:
    """2.1, criterion 6: a search for the hashtag "news" leaves no hashtag in the line."""
    fake = scene()
    fake.posts_pages[None] = PostsPage(
        (PostHit(CHANNEL, WHEN, msg(9, "#news", CHANNEL)),), None, True
    )
    server, folder = logged_server(fake, tmp_path)
    await call(server, "search_public_posts", hashtag="news")
    assert read_log(folder) == ["2026-12-18 14:03:22 | search_public_posts | - | 1 | ok"]
    assert "news" not in whole(folder)


async def test_word_search_holds_neither_the_words_nor_the_mark(tmp_path: Path) -> None:
    """Spec 065, criterion 9."""
    fake = scene()
    fake.posts_pages[None] = PostsPage(
        tuple(PostHit(CHANNEL, WHEN, msg(n, "text", CHANNEL)) for n in (9, 8)), None, True
    )
    server, folder = logged_server(fake, tmp_path)
    first = await server.call_tool("search_public_posts", {"words": "zebracanary", "limit": 1})
    mark = first.content[0].text.split('with "')[1].split('"')[0]
    fake.quota = PostsQuota(10, 9, True, None)  # the repeat of the first request is free
    await call(server, "search_public_posts", words="zebracanary", next_part=mark)
    assert read_log(folder) == [
        "2026-12-18 14:03:22 | search_public_posts | - | 1 | ok",
        "2026-12-18 14:03:22 | search_public_posts | - | 1 | ok",
    ]
    assert "zebracanary" not in whole(folder) and mark not in whole(folder)


async def test_a_wait_gives_error_and_zero(tmp_path: Path) -> None:
    """2.1, criterion 7: Telegram asking to wait gives one line, 0 results, "error"."""
    fake = scene()
    fake.errors["list_dialogs"] = FloodWait(100)
    server, folder = logged_server(fake, tmp_path)
    await call(server, "find_chats", text="Client")
    assert read_log(folder) == ["2026-12-18 14:03:22 | find_chats | - | 0 | error"]


async def test_distinctive_word_and_sender_name_stay_out_of_the_file(tmp_path: Path) -> None:
    """2.1, criterion 8: a distinctive word and a sender's name are not in the file."""
    fake = scene()
    walter = ANNA.__class__(99, ChatKind.PERSON, "Walter Hidden", "walter_hidden", False)
    fake.messages[GROUP.chat_id] = [msg(1, "zebracanary", walter)]
    server, folder = logged_server(fake, tmp_path)
    _, text = await call(server, "read_messages", chat=GROUP.chat_id)
    assert "zebracanary" in text and "Walter Hidden" in text  # Claude does get them
    assert "zebracanary" not in whole(folder) and "Walter" not in whole(folder)
    assert "walter_hidden" not in whole(folder)


# --- functional 2.3: how long the log is kept ---

DAY = datetime.timedelta(days=1)
FIXED_AT = datetime.datetime(2026, 12, 18, 14, 3, 22)


def old_line(age: datetime.timedelta, count: int) -> str:
    stamp = (FIXED_AT - age).strftime("%Y-%m-%d %H:%M:%S")
    return f"{stamp} | find_chats | - | {count} | ok"


def clocked_server(tmp_path: Path, folder: Path, clock: list[datetime.datetime], **kwargs: int):  # type: ignore[no-untyped-def]
    """The real server with a call log whose clock the test moves."""
    from call_log_world import ACTIONS, lists

    from tg_reader.call_log import CallLog
    from tg_reader.server import build_server

    async def no_sleep(_: float) -> None:
        return None

    fake = scene()
    ticks = iter(range(0, 10**9, 1000))
    return build_server(
        lambda _creds: fake,
        no_sleep,
        lists(tmp_path),
        lambda: float(next(ticks)),
        call_log=CallLog(folder, lambda: clock[0], actions=ACTIONS, **kwargs),
        now=lambda: clock[0],
    )


def seed_log(folder: Path, *texts: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    # Bytes, not text: the program writes LF only (`O_BINARY`), so the seed must too —
    # a text-mode write would turn every "\n" into "\r\n" on Windows and pass the limit.
    (folder / "calls.log").write_bytes("".join(text + "\n" for text in texts).encode("utf-8"))


def test_start_removes_the_91_day_line_and_keeps_the_89_day_line(tmp_path: Path) -> None:
    """2.3, criterion 1: a 91-day line is gone and an 89-day line stays when the reader starts."""
    folder = tmp_path / "log"
    seed_log(folder, old_line(91 * DAY, 1), old_line(89 * DAY, 2))
    clocked_server(tmp_path, folder, [FIXED_AT])
    assert read_log(folder) == [old_line(89 * DAY, 2)]


async def test_daily_clean_up_after_25_hours(tmp_path: Path) -> None:
    """2.3, criterion 2: 25 hours on, a line now over 90 days old is gone after the next call."""
    folder = tmp_path / "log"
    # 89 days and 12 hours old at the start: 90.5 days old 25 hours later
    seed_log(folder, old_line(89 * DAY + datetime.timedelta(hours=12), 1))
    clock = [FIXED_AT]
    server = clocked_server(tmp_path, folder, clock)
    assert len(read_log(folder)) == 1  # the start clean-up keeps it
    clock[0] = FIXED_AT + datetime.timedelta(hours=25)
    await call(server, "find_chats", text="Client")
    [only] = read_log(folder)
    assert only.endswith("| find_chats | - | 1 | ok") and only.startswith("2026-12-19 15:03:22")


async def test_log_never_passes_5_mb(tmp_path: Path) -> None:
    """2.3, criterion 3: a log of exactly 5 MB and one more call: the oldest line is removed, the
    new line is last and the file is at most 5,242,880 bytes."""
    folder = tmp_path / "log"
    limit = 5_242_880
    each = len(old_line(DAY, 1)) + 1
    count = limit // each
    pad = limit - (count - 1) * each - 1 - len(old_line(DAY, 2).replace("| - |", "| -1 |"))
    filler = old_line(DAY, 2).replace("| - |", "| -" + "1" * (pad + 1) + " |")
    lines = [old_line(DAY, 7)] + [old_line(DAY, 1)] * (count - 2) + [filler]
    seed_log(folder, *lines)
    assert (folder / "calls.log").stat().st_size == limit
    server = clocked_server(tmp_path, folder, [FIXED_AT])
    assert (folder / "calls.log").stat().st_size == limit  # nothing to drop at the start
    await call(server, "find_chats", text="Client")
    assert (folder / "calls.log").stat().st_size <= limit
    written = read_log(folder)
    assert written[-1] == "2026-12-18 14:03:22 | find_chats | - | 1 | ok"
    assert old_line(DAY, 7) not in written  # the oldest line went first


# --- 2.4 and 2.5: a log that cannot be written never changes an answer -----------------------

not_root = pytest.mark.skipif(
    is_root(), reason="root ignores file modes, so a read-only file would stay writable"
)


def block(folder: Path) -> None:
    """The owner makes the log file read-only."""
    folder.mkdir(exist_ok=True)
    path = folder / "calls.log"
    path.touch()
    path.chmod(0o400)


async def status_last_line(
    fake: FakeTelegram, folder: Path, capsys: pytest.CaptureFixture[str]
) -> str:
    async def no_sleep(_: float) -> None:
        return None

    capsys.readouterr()
    # `status.run` starts its own event loop, so it runs in a thread beside the test's loop
    assert (
        await asyncio.to_thread(status.run, lambda _: fake, no_sleep, call_log_folder=folder) == 0
    )
    return capsys.readouterr().out.splitlines()[-1]


@not_root
async def test_read_only_log_still_answers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """2.4, criterion 1: the log file is read-only, Claude reads a chat and gets the messages.
    One warning with an errno name and nothing else goes to the technical log."""
    server, folder = logged_server(scene(), tmp_path)
    block(folder)
    with caplog.at_level(logging.WARNING):
        is_error, text = await call(server, "read_messages", chat=GROUP.chat_id, limit=3)
    assert not is_error
    assert "plain talk" in text or "contract draft" in text
    assert [r.getMessage() for r in caplog.records if r.name == "tg_reader.call_log"] == [
        "Call log not writable: EACCES"
    ]
    assert (folder / "calls.log").read_text() == ""


@not_root
async def test_status_shows_not_writable_and_ok_before_the_first_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.4, criterion 2: "Call log: not writable" for a read-only file, before and after a call;
    "Call log: ok" when no line has been written yet and the file can be written."""
    fake = scene()
    server, folder = logged_server(fake, tmp_path)
    assert await status_last_line(fake, folder, capsys) == "Call log: ok"  # no folder, no line yet
    block(folder)
    assert (
        await status_last_line(fake, folder, capsys) == "Call log: not writable"
    )  # by the file's mode
    await call(server, "read_messages", chat=GROUP.chat_id, limit=3)
    assert (folder / "calls.failed").exists()
    assert await status_last_line(fake, folder, capsys) == "Call log: not writable"  # by the marker


@not_root
async def test_status_ok_again_after_next_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.4, criterion 3: the file is writable again, one more call ends, status says "ok"."""
    fake = scene()
    server, folder = logged_server(fake, tmp_path)
    block(folder)
    await call(server, "read_messages", chat=GROUP.chat_id, limit=3)
    assert await status_last_line(fake, folder, capsys) == "Call log: not writable"
    (folder / "calls.log").chmod(0o600)
    assert (
        await status_last_line(fake, folder, capsys) == "Call log: not writable"
    )  # the marker stays
    await call(server, "read_messages", chat=GROUP.chat_id, limit=3)
    assert read_log(folder) == ["2026-12-18 14:03:22 | read_messages | -1001234567890 | 3 | ok"]
    assert await status_last_line(fake, folder, capsys) == "Call log: ok"


@not_root
async def test_answer_identical_with_log_blocked(tmp_path: Path) -> None:
    """2.5, criterion 1: the same call with a writable log and with a blocked one gives two
    identical answers: the log adds no text."""
    open_server, _ = logged_server(scene(), tmp_path / "open")
    blocked_server, blocked_folder = logged_server(scene(), tmp_path / "blocked")
    block(blocked_folder)
    for tool, args in (
        ("read_messages", {"chat": GROUP.chat_id, "limit": 5}),
        ("search_chat", {"chat": GROUP.chat_id, "words": "contract"}),
        ("find_chats", {"text": "Client"}),
    ):
        assert await call(open_server, tool, **args) == await call(blocked_server, tool, **args)
    assert (blocked_folder / "calls.failed").exists()


def ten_days_of_lines(folder: Path) -> list[str]:
    """One line a day, 10 days back to today at 14:03:22 on 2026-12-18, plus a second line on the
    newest day; written oldest first."""
    lines = []
    for ago in range(9, -1, -1):
        day = FIXED - datetime.timedelta(days=ago)
        lines.append(f"{day:%Y-%m-%d %H:%M:%S} | read_messages | -5 | 2 | ok")
    lines.append(f"{FIXED:%Y-%m-%d %H:%M:%S} | find_chats | - | 1 | ok")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calls.log").write_text("".join(x + "\n" for x in lines), encoding="utf-8")
    return lines


def test_owner_reads_the_last_7_days_with_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.2, criterion 1: a log with lines of the last 10 days, owner terminal, no input: the
    lines of the last 7 days, oldest first, and the count per action."""
    monkeypatch.delenv("CLAUDECODE", raising=False)
    lines = ten_days_of_lines(tmp_path)
    owner = Terminal(stdin_is_tty=lambda: True, stdout_is_tty=lambda: True)
    assert calls.run([], folder=tmp_path, terminal=owner, now=lambda: FIXED) == 0
    assert capsys.readouterr().out.splitlines() == [
        *lines[2:],
        "",
        "Calls per action:",
        "find_chats: 1",
        "read_messages: 8",
        "Total: 9",
    ]


def test_program_reading_the_log_gets_only_the_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.2, criterion 2: the same log read by a program gives the refusal and no log line."""
    monkeypatch.setenv("CLAUDECODE", "1")
    ten_days_of_lines(tmp_path)
    owner_like = Terminal(stdin_is_tty=lambda: True, stdout_is_tty=lambda: True)
    assert calls.run([], folder=tmp_path, terminal=owner_like, now=lambda: FIXED) == 2
    assert capsys.readouterr().out == "The call log can be read only in the owner's own terminal.\n"
