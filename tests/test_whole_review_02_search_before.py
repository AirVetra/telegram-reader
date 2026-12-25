"""Spec 054, finding 2: paging a search of one chat with `before` loses nothing.

Telegram's upper date is inclusive, so the messages of the `before` second come back. They
are skipped, and they must not use up the limit of the read.
"""

import datetime

from readable_world import NOW
from whole_review_world import Telegram, group, numbers, text_message

CHAT = group()
MORE = "More results may exist; ask for results before "


def _world(count: int, *, same_second: range = range(0)) -> Telegram:
    """`count` matches, one a minute, the newest with the highest number; those of
    `same_second` (counted from the newest) share the second of the first of them."""

    def when(age: int) -> datetime.datetime:
        if age in same_second:
            age = same_second.start
        return NOW - datetime.timedelta(minutes=age + 1)

    history = [text_message(1000 - i, CHAT, f"plan {i}", when=when(i)) for i in range(count)]
    return Telegram([CHAT], {-10: history})


async def _all_parts(telegram: Telegram, **arguments: object) -> list[int]:
    found: list[int] = []
    before: str | None = None
    for _ in range(20):
        extra = {} if before is None else {"before": before}
        text = await telegram.call("search_chat", chat=-10, words="plan", **arguments, **extra)
        found += numbers(text)
        last = text.splitlines()[-1]
        if not last.startswith(MORE):
            return found
        before = last.removeprefix(MORE).rstrip(".")
    raise AssertionError("the parts do not end")


async def test_every_match_is_reached_part_by_part() -> None:
    telegram = _world(200)

    found = await _all_parts(telegram, limit=20)

    assert found == list(range(1000, 800, -1))
    # No more requests than one a part: each asks for up to 100 messages and stops early.
    assert telegram.asked("SearchRequest") == 10


async def test_a_second_with_more_matches_than_the_limit_does_not_end_the_search() -> None:
    telegram = _world(30, same_second=range(4, 7))
    at = (NOW - datetime.timedelta(minutes=5)).astimezone()

    text = await telegram.call(
        "search_chat", chat=-10, words="plan", limit=2, before=f"{at:%Y-%m-%d %H:%M:%S}"
    )

    assert numbers(text) == [993, 992]
    assert text.splitlines()[-1].startswith(MORE)
