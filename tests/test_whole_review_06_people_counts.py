"""Spec 054, finding 6: a page that is wholly in an excluded topic does not end a people count.

The count goes on from the lowest message looked at. It stops at the start of the period, so it
sends no more requests than the period needs.
"""

import datetime
from typing import Any

import pytest
from telethon.tl import types
from whole_review_world import Telegram, exclude, marked, readme_words, supergroup, text_message

from tg_reader import errors, service

OPEN, SECRET = 2, 5
FORUM = marked(20)
PERIOD = {"since": "2026-12-17", "until": "2026-12-19"}
BEFORE_THE_PERIOD = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC)


def _forum(*runs: tuple[int, int, datetime.datetime | None]) -> Telegram:
    """A forum with an excluded topic. `runs`, newest first: how many messages, their topic,
    their date (`None` for a date inside the period)."""
    chat = supergroup(20, forum=True)
    number = sum(count for count, _, _ in runs)
    history: list[Any] = []
    for count, topic, when in runs:
        for _ in range(count):
            header = types.MessageReplyHeader(reply_to_msg_id=topic, forum_topic=True)
            history.append(text_message(number + 100, chat, reply=header, when=when))
            number -= 1
    exclude(f"topic: {FORUM} {SECRET} Secret\n")
    names = {1: "General", OPEN: "Open", SECRET: "Secret"}
    return Telegram([chat], {FORUM: history}, topics={FORUM: names})


@pytest.mark.parametrize(
    "runs",
    [
        ((3, OPEN, None), (250, SECRET, None), (40, OPEN, None)),
        ((250, SECRET, None), (43, OPEN, None)),
    ],
    ids=["between", "newest"],
)
async def test_messages_behind_a_page_of_an_excluded_topic_are_counted(
    runs: tuple[tuple[int, int, None], ...],
) -> None:
    telegram = _forum(*runs)

    answer = await telegram.call("people_counts", chat=FORUM, **PERIOD)

    assert "43 messages counted" in answer
    assert telegram.asked("GetHistoryRequest") == 3  # one for each 100 messages of the period


async def test_an_excluded_topic_before_the_period_costs_no_further_request() -> None:
    telegram = _forum((3, OPEN, None), (250, SECRET, BEFORE_THE_PERIOD))

    answer = await telegram.call("people_counts", chat=FORUM, **PERIOD)

    assert "3 messages counted" in answer
    assert telegram.asked("GetHistoryRequest") == 1


async def test_a_count_that_ran_out_of_time_with_nothing_counted_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "COUNT_BUDGET", -1.0)  # spent after the first request
    telegram = _forum((250, SECRET, None), (43, OPEN, None))

    answer = await telegram.call("people_counts", chat=FORUM, **PERIOD)

    assert answer == errors.NO_COUNTS_WITH_LIMITS
    assert telegram.asked("GetHistoryRequest") == 1


async def test_a_period_without_messages_still_says_so() -> None:
    telegram = _forum((3, OPEN, BEFORE_THE_PERIOD))

    answer = await telegram.call("people_counts", chat=FORUM, **PERIOD)

    assert answer == errors.NO_MESSAGES_IN_PERIOD


async def test_the_advice_after_nothing_was_counted_leads_to_the_older_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "COUNT_BUDGET", -1.0)
    telegram = _forum((250, SECRET, None), (43, OPEN, None))
    oldest_excluded = telegram.histories[FORUM][249].date

    advice = await telegram.call("people_counts", chat=FORUM, **PERIOD)
    earlier = await telegram.call(
        "people_counts", chat=FORUM, since=PERIOD["since"], until=oldest_excluded.isoformat()
    )

    assert "Ask for a period that ends earlier (until)." in advice
    assert "43 messages counted" in earlier


def test_the_readme_describes_the_answer_with_nothing_counted() -> None:
    text = readme_words()

    assert errors.NO_COUNTS_WITH_LIMITS in text
