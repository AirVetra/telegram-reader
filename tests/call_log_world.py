"""Shared scene for the spec 020 tests: the real server over a fake Telegram, a call log in a
temporary folder and a fixed clock (18 December 2026, 14:03:22). Synthetic names only.
"""

import datetime
import time
from pathlib import Path

from default_access_world import ANNA, BORIS, CLIENT_X, CREDS, NEW_Y, call, lists
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer

from tg_reader import secrets_store
from tg_reader.call_log import CallLog
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

# Test helper: this process must never reach the real macOS Keychain, also when a script
# imports this module outside pytest (see `secrets_store.forbid_real_keychain`).
secrets_store.forbid_real_keychain()

FIXED = datetime.datetime(2026, 12, 18, 14, 3, 22)
ACTIONS = (
    "find_chats",
    "list_chats",
    "scheduled_messages",  # spec 062
    "morning_digest",  # spec 069
    "search_public_chats",  # spec 062
    "chat_info",  # spec 062
    "person_info",  # spec 071
    "read_messages",
    "search_chat",
    "search_all_chats",
    "my_messages",  # spec 059
    "chats_in_period",  # spec 076
    "search_public_posts",
    "unread_chats",
    "unanswered_chats",
    "sent_chats",
    "read_around",
    "read_replies",
    "saved_tags",
    "saved_by_tag",
    "chat_folders",
    "folder_chats",
    "attachment_text",
    "view_picture",  # spec 050
    "list_topics",
    "people_counts",
    "read_period",
    "poll_voters",
    "message_reactions",  # changed on purpose by spec 038
    "waiting_chats",  # changed on purpose by spec 028
    "unanswered_mentions",  # changed on purpose by spec 031
    "status",  # changed on purpose by the tool-descriptions-status spec
    "folder_digest",  # changed on purpose by spec 034
)
GROUP = ChatInfo(-1001234567890, ChatKind.SUPERGROUP, "Client Project X", None, False)
SECRET = ChatInfo(-5, ChatKind.GROUP, "Secret Group 5", None, False)
CHANNEL = ChatInfo(-1009, ChatKind.CHANNEL, "Test Channel", "test_channel", False, joined=False)
WHEN = datetime.datetime(2026, 12, 18, 9, 30, tzinfo=datetime.UTC)

__all__ = ["ANNA", "BORIS", "CLIENT_X", "NEW_Y", "call", "lists"]


def msg(n: int, text: str, sender: ChatInfo = ANNA, **extra: object) -> MessageInfo:
    return MessageInfo(
        n,
        WHEN + datetime.timedelta(minutes=n),
        sender.name,
        sender.username,
        text,
        sender_source=sender,
        **extra,  # type: ignore[arg-type]
    )


def scene() -> FakeTelegram:
    """A signed-in fake: a group of 25 messages (50 and 51 hold "contract"), Anna, Boris, a
    secret group, a public channel and a reply thread in the group."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [GROUP, ANNA, BORIS, SECRET]
    fake.messages[GROUP.chat_id] = [
        msg(
            n,
            f"contract draft {n}" if n in (24, 25) else f"plain talk {n}",
            ANNA if n % 2 else BORIS,
            reply_to=20 if n in (21, 22) else None,
        )
        for n in range(25, 0, -1)
    ]
    fake.messages[SECRET.chat_id] = [msg(1, "secret words")]
    fake.messages[ANNA.chat_id] = [msg(1, "hello Anna")]
    fake.senders["boris_test"] = BORIS
    fake.public["test_channel"] = CHANNEL
    fake.messages[CHANNEL.chat_id] = [msg(9, "news post", CHANNEL)]
    return fake


def read_log(folder: Path) -> list[str]:
    """The lines of `calls.log` in `folder` (an empty list when there is no file)."""
    path = folder / "calls.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def line(action: str, chat: str, count: int, outcome: str) -> str:
    return f"{FIXED:%Y-%m-%d %H:%M:%S} | {action} | {chat} | {count} | {outcome}"


def logged_server(
    fake: FakeTelegram,
    tmp_path: Path,
    *,
    excluded: str | None = None,
    opened: str | None = None,
    log: Path | None = None,
    steady_clock: bool = False,
) -> tuple[MCPServer, Path]:
    """The real server with a call log in `tmp_path/log` and the fixed clock.

    `steady_clock` gives the service `time.monotonic` instead of the jumping ticks: tools
    with a wall-clock budget (spec 034's 60 s) would see the budget spent at once.
    """
    folder = log or tmp_path / "log"
    path = lists(tmp_path, opened=opened, excluded=excluded)

    async def no_sleep(_: float) -> None:
        return None

    ticks = iter(range(0, 10**9, 1000))  # the 60-second chat-list cache never hides a change
    server = build_server(
        lambda _creds: fake,
        no_sleep,
        path,
        time.monotonic if steady_clock else lambda: float(next(ticks)),
        call_log=CallLog(folder, lambda: FIXED, actions=ACTIONS),
        now=lambda: FIXED,
    )
    return server, folder
