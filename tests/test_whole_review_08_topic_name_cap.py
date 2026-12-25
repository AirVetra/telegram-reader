"""Spec 054, finding 8: a topic name is looked for among the first 1,000 topics, and the
answer says so when the group has more."""

import pytest
from whole_review_world import Telegram, marked, supergroup, text_message

from tg_reader import errors

FORUM = marked(20)


def _forum(topics: int) -> Telegram:
    chat = supergroup(20, forum=True)
    names = {1: "General"} | {n: f"T{n}" for n in range(2, topics + 1)}
    return Telegram([chat], {FORUM: [text_message(5000, chat)]}, topics={FORUM: names})


async def test_a_name_that_may_be_beyond_the_checked_topics_says_so() -> None:
    telegram = _forum(1299)

    answer = await telegram.call("read_messages", chat=FORUM, topic="T1250")

    assert answer == errors.NO_TOPIC_NAME_IN_FIRST
    assert telegram.asked("GetForumTopicsRequest") == 10  # no more than before


@pytest.mark.parametrize("topics", [3, 1000])
async def test_a_name_that_no_topic_has_is_refused_as_before(topics: int) -> None:
    answer = await _forum(topics).call("read_messages", chat=FORUM, topic="Absent")

    assert answer == errors.NO_TOPIC_NAME
