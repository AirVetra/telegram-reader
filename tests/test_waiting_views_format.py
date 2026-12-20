"""Answer text of spec 028: the 40,000-character cap cuts at a whole line and the "more" numbers
count what it dropped (technical spec 2.3). Results are built in memory.

@spec: 028-waiting-views
"""

import datetime

from fakes import unread_chat

from tg_reader.formatting import MAX_ANSWER
from tg_reader.service import UnansweredResult
from tg_reader.telegram.models import ChatInfo, ChatKind, NotifyDefaults
from tg_reader.waiting import (
    WaitingLine,
    WaitingResult,
    waiting_chats_answer,
)

NOW = datetime.datetime(2026, 12, 19, 12, 0, tzinfo=datetime.UTC)
DEFAULTS = NotifyDefaults(False, False, False)
LONG = "N" * 900  # a long name: 50 + 50 lines cannot fit in one answer


def person(n: int, mine: bool) -> ChatInfo:
    return unread_chat(
        n,
        ChatKind.PERSON,
        f"{LONG} {n}",
        last=NOW - datetime.timedelta(hours=n),
        last_out=mine,
        last_id=10,
        outbox_read_max=9,
    )


def test_the_waiting_overview_stays_under_the_cap_and_counts_what_it_cut() -> None:
    you = tuple(person(i, False) for i in range(1, 51))
    them = tuple(WaitingLine(person(100 + i, True), False) for i in range(1, 51))
    result = WaitingResult(
        UnansweredResult(you, 3, False, DEFAULTS, NOW), them, 4, False, DEFAULTS, NOW
    )
    answer = waiting_chats_answer(result)
    assert len(answer.text) <= MAX_ANSWER
    lines = answer.text.splitlines()
    you_part = lines[: lines.index("Waiting for them:")]
    them_part = lines[lines.index("Waiting for them:") + 1 :]
    shown_you = sum(1 for ln in you_part if "  " in ln)
    shown_them = sum(1 for ln in them_part if "  " in ln)
    assert shown_you >= 1 and shown_them >= 1  # the second part always gets a line
    assert you_part[-1] == f"{50 + 3 - shown_you} more chats."
    assert them_part[-1] == f"{50 + 4 - shown_them} more chats."
    assert answer.shown == shown_you + shown_them
