"""Whole-feature acceptance test for spec 010, through the in-process MCP server.

@spec: 010-search-chat-period-and-sender
@regression

The slice tests prove each rule of functional spec 2.1 to 2.6 one by one. This test proves the
sentence that opens the spec ("Success looks like this") as one journey at the outer boundary:
the MCP tool `search_chat` built by `build_server`, a scripted FakeTelegram and the in-memory
keyring. Sender, period and the next part work together, and the same question for an excluded
person is refused.

Where each criterion is checked (31 criteria; all have a test, the journey adds the combination
that no other test runs). Slice tests, in tests/test_search_chat_filters.py unless named:
 2.1 period (7): the "period", "start", "before", "both", "hours_out_of_range" and "start_after_now"
     tests of the 2.1 block.
 2.2 sender (10): the sender tests of the 2.2 block, the hidden-person tests and the no-words tests.
 2.3 next part (5): the next-part, exact-number, 60-of-50, 5-matches and one-to-one-timeout tests.
 2.4 no match (3): the no-match tests with a period and with a sender.
 2.5 unchanged (4): the excluded-chat tests, the read-requests-only test and
     tests/test_readme_search_chat.py.
 2.6 order (2): the no-words-before-sign-in and excluded-beats-unknown-sender tests.
 journey: test_anna_in_the_group_this_week_then_the_older_part_then_an_excluded_person (below)
"""

import datetime
from pathlib import Path

from fakes import FakeTelegram
from test_read_messages import (
    group,
    make,
    signed_in,  # noqa: F401 - autouse fixture
    text_of,
    utc_zone,  # noqa: F401 - autouse fixture
)
from test_search_chat import search
from test_search_chat_filters import ANNA, BORIS, HIDDEN, REFUSED_HIDDEN, by, ids, last_moment


def hours_ago(hours: int) -> datetime.datetime:
    now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    return now - datetime.timedelta(hours=hours)


async def test_anna_in_the_group_this_week_then_the_older_part_then_an_excluded_person(
    tmp_path: Path,
) -> None:
    fake = FakeTelegram()
    fake.dialogs = [group(-1, "Test Trip Group"), ANNA, BORIS, HIDDEN]
    # Newest first. Anna wrote 5 times in the last 5 days and once 10 days ago; Boris and the
    # hidden person wrote in between.
    fake.messages[-1] = [
        by(ANNA, 9, hours_ago(2)),
        by(BORIS, 8, hours_ago(10)),
        by(ANNA, 7, hours_ago(26)),
        by(HIDDEN, 6, hours_ago(40)),
        by(ANNA, 5, hours_ago(50)),
        by(BORIS, 4, hours_ago(60)),
        by(ANNA, 3, hours_ago(74)),
        by(ANNA, 2, hours_ago(98)),
        by(ANNA, 1, hours_ago(240)),
    ]
    excluded = tmp_path / "list.txt"
    excluded.write_text("103 Hidden Test\n", encoding="utf-8")
    server = make(fake, excluded)

    first = text_of(
        await search(server, chat=-1, words="trip", sender="@anna_test", since_hours=120, limit=3)
    )
    assert ids(first) == [9, 7, 5]
    assert "Boris Test" not in first
    assert "Hidden Test" not in first and "a hidden sender" not in first
    assert "Anna Test (@anna_test)" in first
    moment = last_moment(first)

    second = text_of(
        await search(
            server,
            chat=-1,
            words="trip",
            sender="@anna_test",
            since_hours=120,
            limit=3,
            before=moment,
        )
    )
    assert ids(second) == [3, 2]  # the message of 10 days ago is outside the period
    assert "More results" not in second

    refused = await search(server, chat=-1, words="trip", sender="@hidden_test", since_hours=120)
    assert refused.is_error is True
    assert text_of(refused) == REFUSED_HIDDEN
