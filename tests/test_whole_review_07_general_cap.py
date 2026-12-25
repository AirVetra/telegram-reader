"""Spec 054, finding 7: the General topic read that stops at its cap says where to go on."""

from typing import Any

from telethon.tl import types
from whole_review_world import Telegram, marked, numbers, supergroup, text_message

from tg_reader import errors

FORUM = marked(20)


def _forum(other: int, general: int) -> Telegram:
    """Telegram refuses the request for the General topic. Newest first: `other` messages of
    another topic, then `general` messages of General."""
    chat = supergroup(20, forum=True)
    header = types.MessageReplyHeader(reply_to_msg_id=2, forum_topic=True)
    history: list[Any] = [
        text_message(n, chat, reply=header if n > general else None)
        for n in range(other + general, 0, -1)
    ]
    names = {1: "General", 2: "Open"}
    return Telegram([chat], {FORUM: history}, topics={FORUM: names}, refuse_replies=True)


async def test_the_cap_names_the_oldest_message_looked_at() -> None:
    telegram = _forum(other=3100, general=10)

    answer = await telegram.call("read_messages", chat=FORUM, topic=1)

    oldest_looked_at = 3110 - 3000 + 1
    assert answer == f"{errors.NO_MESSAGES}\n\n{errors.more_messages_exist(oldest_looked_at)}"
    assert telegram.asked("GetHistoryRequest") == 30  # 3,000 messages, 100 in each


async def test_the_next_part_goes_on_from_there_and_finds_the_general_messages() -> None:
    telegram = _forum(other=3100, general=10)

    answer = await telegram.call("read_messages", chat=FORUM, topic=1, before_message=111)

    assert numbers(answer) == list(range(10, 0, -1))  # newest first


async def test_a_history_below_the_cap_still_has_no_more() -> None:
    telegram = _forum(other=150, general=0)

    answer = await telegram.call("read_messages", chat=FORUM, topic=1)

    assert answer == errors.NO_MESSAGES
