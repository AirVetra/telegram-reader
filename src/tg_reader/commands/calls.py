"""`tg-reader calls [days]`: the call log, read in the owner's own terminal (technical spec 2.8).

The words come as text from `cli.main`, before argparse sees them. The terminal check is first,
so a program gets only the refusal. Reading is without the lock (see `CallLog.lines`).
"""

import datetime
from collections.abc import Callable, Sequence
from pathlib import Path

from tg_reader import call_log, errors
from tg_reader.terminal import Terminal

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

DEFAULT_DAYS = 7
MIN_DAYS = 1
MAX_DAYS = 90

# The order of the tool list in `server.py`; a test keeps the two equal. An action not listed
# here (a later tool) is counted after these, in the order it first appears in the log.
TOOL_ORDER = (
    "find_chats",
    "chat_info",  # spec 062
    "person_info",  # spec 071
    "search_public_chats",  # spec 062
    "scheduled_messages",  # spec 062
    "list_chats",  # spec 060
    "chats_in_period",  # spec 076
    "read_messages",
    "read_around",
    "read_replies",
    "search_chat",
    "search_all_chats",
    "search_in_files",  # spec 052
    "search_public_posts",
    "unread_chats",
    "unanswered_chats",
    "sent_chats",
    "saved_tags",
    "saved_by_tag",
    "chat_folders",
    "folder_chats",
    "folder_digest",  # spec 034
    "my_messages",  # spec 059
    "attachment_text",
    "view_picture",  # spec 050
    "voice_text",  # spec 044
    "search_in_voice",  # spec 057
    "voice_model_download",  # spec 046
    "voice_model_status",  # spec 046
    "list_topics",
    "people_counts",
    "read_period",
    "poll_voters",
    "new_reactions",  # spec 074
    "message_reactions",  # spec 038
    "waiting_chats",  # spec 028
    "unanswered_mentions",  # spec 031
    "morning_digest",  # spec 069
    "status",  # spec: read-only server status, no Telegram client
)


def _days(words: Sequence[str]) -> int | None:
    if not words:
        return DEFAULT_DAYS
    if len(words) != 1:
        return None
    word = words[0].strip()
    if not (word.isascii() and word.isdigit()) or len(word) > 19:  # `int` may fail
        return None
    days = int(word)
    return days if MIN_DAYS <= days <= MAX_DAYS else None


def _counts(lines: Sequence[call_log.Line]) -> list[str]:
    found: dict[str, int] = {}
    for line in lines:
        found[line.action] = found.get(line.action, 0) + 1
    ordered = [a for a in TOOL_ORDER if a in found] + [a for a in found if a not in TOOL_ORDER]
    return [f"{action}: {found[action]}" for action in ordered]


def run(
    words: Sequence[str],
    *,
    folder: Path | None = None,
    terminal: Terminal | None = None,
    now: Callable[[], datetime.datetime] | None = None,
) -> int:
    if not (terminal or Terminal()).is_owner_mode():
        print(errors.CALLS_NOT_OWNER)
        return EXIT_USAGE
    days = _days(words)
    if days is None:
        print(errors.CALLS_BAD_DAYS)
        return EXIT_USAGE
    where = folder if folder is not None else call_log.default_folder()
    if now is None:
        reader = call_log.CallLog(where, actions=TOOL_ORDER)
    else:
        reader = call_log.CallLog(where, now, actions=TOOL_ORDER)
    try:
        read = reader.lines(days)
    except OSError:
        print(errors.CALLS_UNREADABLE)
        return EXIT_FAILED
    if read.lines:
        for line in read.lines:
            print(line.render())
        print()
        print(errors.CALLS_PER_ACTION)
        for text in _counts(read.lines):
            print(text)
        print(errors.calls_total(len(read.lines)))
    else:
        print(errors.calls_none(days))
    if read.not_understood:
        print(errors.calls_not_understood(read.not_understood))
    return EXIT_OK
