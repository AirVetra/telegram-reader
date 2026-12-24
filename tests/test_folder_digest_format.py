"""The answer of `folder_digest` (spec 034, functional 2.2, 2.4, 2.6; tech spec 2.4): every
text word for word, the group lines, the silent line, the "More messages" line, the closing
lines of a cut answer and the 40,000-character cap.

Synthetic names only; the result objects are built by hand, no Telegram.
"""

import datetime
import re

from tg_reader import digest, formatting
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    MessageInfo,
    NotifyDefaults,
    UnreadState,
)

HEADER = formatting.HEADER
NOW = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.UTC)
START = NOW - datetime.timedelta(hours=24)
DEFAULTS = NotifyDefaults(False, False, False)


def chat(
    chat_id: int,
    name: str,
    *,
    mute: bool | None = None,
    archived: bool = False,
) -> ChatInfo:
    state = UnreadState(0, 0, False, NOW, mute)
    return ChatInfo(chat_id, ChatKind.GROUP, name, None, archived, unread=state)


def msg(n: int, text: str = "hello") -> MessageInfo:
    return MessageInfo(n, NOW - datetime.timedelta(hours=1), "Anna Test", None, text)


def result(
    *entries: digest.DigestEntry,
    not_covered: int = 0,
    gone: int = 0,
    wait_stop: str | None = None,
    no_more: bool = False,
) -> digest.DigestResult:
    return digest.DigestResult(entries, not_covered, START, wait_stop, DEFAULTS, gone, no_more)


def entry(
    chat_id: int, name: str, count: int = 1, more: bool = False, **kw: object
) -> digest.DigestEntry:
    return digest.DigestEntry(
        chat(chat_id, name, **kw),  # type: ignore[arg-type]
        tuple(msg(n) for n in range(count, 0, -1)),
        more,
    )


def test_a_full_answer_is_the_header_and_one_part_per_chat() -> None:
    answer = digest.folder_digest_answer(
        result(entry(-1003, "Family Group"), entry(42, "Anna Test", count=2))
    )
    lines = answer.text.splitlines()
    assert lines[0] == HEADER
    assert lines[1] == ""
    assert lines[2] == "In: Family Group (chat -1003)"
    # Two message blocks of Anna Test, newest first, "#2" before "#1".
    assert "In: Anna Test (chat 42)" in lines
    anna = answer.text[answer.text.index("In: Anna Test") :]
    assert anna.index("#2") < anna.index("#1")  # newest first inside her entry
    assert "Not covered" not in answer.text
    assert answer.shown == 3  # one + two message blocks (the call log count)


def test_the_group_line_marks_muted_and_archived() -> None:
    answer = digest.folder_digest_answer(
        result(entry(-1003, "Family Group", mute=True, archived=True))
    )
    assert "In: Family Group (chat -1003), muted, archived" in answer.text.splitlines()
    # Muted by the group default of Telegram, not by the chat's own setting.
    by_default = digest.DigestResult(
        (entry(-1004, "Trip Group Test"),),
        0,
        START,
        None,
        NotifyDefaults(False, True, False),
    )
    assert (
        "In: Trip Group Test (chat -1004), muted"
        in digest.folder_digest_answer(by_default).text.splitlines()
    )


def test_a_silent_chat_says_no_messages_in_the_period() -> None:
    silent = digest.DigestEntry(chat(-1003, "Family Group"), (), False)
    answer = digest.folder_digest_answer(result(silent))
    assert answer.text.splitlines()[2:4] == [
        "In: Family Group (chat -1003)",
        "No messages in the period.",
    ]
    assert answer.shown == 0


def test_the_more_messages_line_names_the_oldest_shown_message() -> None:
    answer = digest.folder_digest_answer(result(entry(42, "Anna Test", count=3, more=True)))
    assert (
        "More messages in this chat in the period; read_messages of this chat with "
        "before_message 1 shows the next, older part."
    ) in answer.text
    # The line belongs to its own chat: it comes before the next "In:" line.
    two = digest.folder_digest_answer(
        result(entry(42, "Anna Test", count=2, more=True), entry(43, "Boris Test"))
    )
    assert two.text.index("before_message 1") < two.text.index("In: Boris Test")


def test_a_complete_answer_has_no_closing_lines() -> None:
    # Everything covered and everything shown: no "Not covered", no "Ask again".
    answer = digest.folder_digest_answer(
        result(entry(10, "A Test"), entry(20, "B Test"), entry(30, "C Test"), not_covered=0)
    )
    assert "Not covered" not in answer.text
    assert "Ask again" not in answer.text


def test_not_covered_counts_the_chats_without_an_entry() -> None:
    answer = digest.folder_digest_answer(
        result(entry(10, "A Test"), entry(20, "B Test"), not_covered=2)
    )
    assert answer.text.endswith(
        "Not covered: 2 chats.\n"
        f"Ask again with after_chat 20 and since {START.isoformat()} for the next part."
    )


def test_the_wait_line_comes_before_the_not_covered_lines() -> None:
    answer = digest.folder_digest_answer(
        result(entry(10, "A Test"), not_covered=1, wait_stop="2 minutes")
    )
    assert answer.text.endswith(
        "Telegram asked the reader to wait 2 minutes, so the answer stops here. "
        f"Ask again after the wait with after_chat 10 and since {START.isoformat()}.\n"
        "Not covered: 1 chat.\n"
        f"Ask again with after_chat 10 and since {START.isoformat()} for the next part."
    )


def test_no_chats_is_the_plain_text_without_a_header() -> None:
    answer = digest.folder_digest_answer(result())
    assert answer.text == "No chats in this folder."
    assert answer.shown == 0
    assert HEADER not in answer.text


def test_entries_are_cut_whole_at_the_answer_cap() -> None:
    # Nineteen entries of one maximal message and a twentieth sized so that it fits only
    # when the closing lines are not reserved: without the reserve the answer passes
    # 40,000 characters, so the reserve is what keeps it inside the cap.
    def texts_of(*parts: int) -> tuple[MessageInfo, ...]:
        return tuple(
            MessageInfo(n, NOW, "Anna Test", None, "x" * size) for n, size in enumerate(parts, 1)
        )

    entries = [
        digest.DigestEntry(chat(100 + i, f"Chat {i} Test"), texts_of(1900), False)
        for i in range(19)
    ]
    entries.append(digest.DigestEntry(chat(119, "Chat 19 Test"), texts_of(1900, 442), False))
    answer = digest.folder_digest_answer(
        digest.DigestResult(tuple(entries), 2, START, None, DEFAULTS)
    )
    assert len(answer.text) <= formatting.MAX_ANSWER
    assert "Not covered:" in answer.text
    assert "Ask again with after_chat" in answer.text
    # The twentieth entry does not fit with the closing room reserved: the last shown
    # chat is the nineteenth, and the continuation names it.
    last_in = answer.text.rindex("In: Chat ")
    shown_chat = int(answer.text[last_in:].split("(")[1].split(")")[0].split()[1])
    assert shown_chat == 118
    assert "after_chat 118 " in answer.text


def test_the_first_entry_is_cut_at_a_whole_message_block() -> None:
    """Review fix: the first entry is not exempt from the 40,000-character cap — it is cut
    at a whole message block and gets its own "More messages" line."""
    big = digest.DigestEntry(
        chat(10, "Big Test"),
        tuple(MessageInfo(n, NOW, "Anna Test", None, "x" * 1900) for n in range(25, 0, -1)),
        False,
    )
    small = digest.DigestEntry(chat(20, "Small Test"), (msg(1, "hi"),), False)
    answer = digest.folder_digest_answer(result(big, small))
    assert len(answer.text) <= formatting.MAX_ANSWER
    tail = answer.text[answer.text.index("In: Big Test") :]
    match = re.search(r"before_message (\d+) shows the next, older part\.", tail)
    assert match, tail[-400:]
    oldest_shown = int(match.group(1))
    assert f"#{oldest_shown} " in tail  # the oldest block kept is named
    assert f"#{oldest_shown - 1} " not in tail  # the cut is at a whole block
    assert "In: Small Test" not in answer.text
    assert "Not covered: 1 chat." in answer.text
    assert answer.shown < 25


def test_a_scan_cap_stop_with_no_messages_says_more_messages_exist() -> None:
    """Review fix: a forum read stopped at the scan cap can return no message; the entry
    must not claim "No messages in the period." — it follows the `read_messages` rule."""
    capped = digest.DigestEntry(chat(-1005, "Work Forum"), (), True, scanned_to=77)
    answer = digest.folder_digest_answer(result(capped))
    assert answer.text.splitlines()[2:] == [
        "In: Work Forum (chat -1005)",
        "No messages in the period.",
        "",
        "More messages exist; ask for messages before 77.",
    ]
    assert "topic" not in answer.text and "excluded" not in answer.text


def test_a_scan_cap_stop_names_the_oldest_message_looked_at() -> None:
    entry = digest.DigestEntry(chat(42, "Anna Test"), (msg(9), msg(8)), True, scanned_to=7)
    answer = digest.folder_digest_answer(result(entry))
    assert "before_message 7 shows the next, older part." in answer.text


def test_gone_chats_get_their_own_line_without_ask_again() -> None:
    """Review fix: a chat Telegram refused can never be covered by asking again, so it is
    counted in a line of its own and never produces an "Ask again"."""
    answer = digest.folder_digest_answer(result(entry(10, "A Test"), gone=1))
    assert answer.text.endswith("Could not be read: 1 chat.")
    assert "Ask again" not in answer.text
    assert "Not covered" not in answer.text


def test_not_covered_and_gone_lines_stand_together() -> None:
    answer = digest.folder_digest_answer(result(entry(10, "A Test"), not_covered=2, gone=1))
    assert answer.text.endswith(
        "Not covered: 2 chats.\n"
        f"Ask again with after_chat 10 and since {START.isoformat()} for the next part.\n"
        "Could not be read: 1 chat."
    )


def test_only_gone_chats_still_get_the_header_and_their_line() -> None:
    answer = digest.folder_digest_answer(result(gone=2))
    assert answer.text.startswith(HEADER)
    assert answer.text.endswith("Could not be read: 2 chats.")
    assert "Ask again" not in answer.text


def test_after_the_last_chat_says_no_more_chats() -> None:
    answer = digest.folder_digest_answer(result(no_more=True))
    assert answer.text == "No more chats in this folder."
    assert answer.shown == 0
