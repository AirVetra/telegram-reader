"""Spec 054, finding 5: a reply to a message of another chat is not a reply in this chat.

The number in such a header belongs to the other chat. It is not shown, it does not join the
thread of a message here that has the same number, and it is never taken as a topic number.
A topic message with such a header and no topic number may be in any topic, so a group with
excluded topics leaves it out.
"""

from typing import Any

import pytest
from telethon.tl import types
from whole_review_world import (
    Telegram,
    exclude,
    group,
    marked,
    numbers,
    supergroup,
    text_message,
)

from tg_reader.telegram.models import UNKNOWN_TOPIC
from tg_reader.telegram.reader import _message_info

OTHER = types.PeerChannel(555)
HIDDEN = f"{marked(555)} Secret channel\n"


def _foreign(number: int, **fields: Any) -> types.MessageReplyHeader:
    """A reply to (or a quote of) a message of another chat."""
    fields.setdefault("reply_to_peer_id", OTHER)
    return types.MessageReplyHeader(
        reply_to_msg_id=number, quote=True, quote_text="quoted words of the other chat", **fields
    )


def _here(number: int) -> types.MessageReplyHeader:
    return types.MessageReplyHeader(reply_to_msg_id=number)


def _family(chat: Any, *messages: tuple[int, str, Any]) -> Telegram:
    history = [text_message(mid, chat, text, reply=reply) for mid, text, reply in messages]
    exclude(HIDDEN)
    number = -chat.id if isinstance(chat, types.Chat) else marked(chat.id)
    return Telegram([chat], {number: history})


def _basic() -> Telegram:
    return _family(
        group(10),
        (9, "look what they wrote there", _foreign(4)),
        (8, "yes, agreed", _here(4)),
        (7, "from there, no such number here", _foreign(4321)),
        (4, "Shall we meet on Friday?", None),
    )


async def test_replies_of_a_message_do_not_hold_a_reply_to_another_chat() -> None:
    answer = await _basic().call("read_replies", chat=-10, message=4)

    assert numbers(answer) == [4, 8]  # the message itself, then its one reply


@pytest.mark.parametrize(
    "call",
    [
        ("read_messages", {"chat": -10}),
        ("search_chat", {"chat": -10, "words": "there"}),
        ("search_all_chats", {"words": "there"}),
    ],
    ids=lambda call: call[0],
)
async def test_no_number_of_the_other_chat_is_shown(call: tuple[str, dict[str, Any]]) -> None:
    telegram = _basic()
    telegram.answer = _search_everywhere(telegram)

    answer = await telegram.call(call[0], **call[1])

    assert "from there, no such number here" in answer
    assert "reply to 4321" not in answer
    assert "reply to 4\n" not in answer.split("#8 ")[0]  # #9 comes first and answers nothing here
    assert "quoted words" not in answer


async def test_a_reply_with_only_the_origin_of_the_other_message_shows_no_number() -> None:
    origin = types.MessageFwdHeader(date=None, from_name="Someone")
    header = types.MessageReplyHeader(reply_to_msg_id=4321, reply_from=origin)
    telegram = _family(group(10), (9, "an outside reply", header))

    answer = await telegram.call("read_messages", chat=-10)

    assert "an outside reply" in answer
    assert "4321" not in answer


async def test_the_thread_of_a_message_that_quotes_another_chat_is_its_own() -> None:
    chat = supergroup(20)
    telegram = _family(
        chat,
        (52, "I agree", _here(50)),
        (51, "Good find", _here(50)),
        (50, "See this from there", _foreign(7)),
        (8, "ok", _here(7)),
        (7, "Old talk", None),
    )

    answer = await telegram.call("read_replies", chat=marked(20), message=50)

    assert sorted(numbers(answer)) == [50, 51, 52]
    assert "No replies" not in answer


@pytest.mark.parametrize(
    "header",
    [
        types.MessageReplyHeader(reply_to_msg_id=30, reply_to_peer_id=OTHER, forum_topic=True),
        types.MessageReplyHeader(
            reply_to_msg_id=30,
            reply_from=types.MessageFwdHeader(date=None, from_name="Someone"),
            forum_topic=True,
        ),
    ],
    ids=["other chat", "origin only"],
)
def test_a_number_of_another_chat_is_never_a_topic_number(
    header: types.MessageReplyHeader,
) -> None:
    message = text_message(9, supergroup(20, forum=True), reply=header)

    info = _message_info(message, None)

    assert (info.reply_to, info.topic_id) == (None, UNKNOWN_TOPIC)


def test_the_topic_of_this_chat_stays_on_a_reply_to_another_chat() -> None:
    header = types.MessageReplyHeader(
        reply_to_msg_id=30, reply_to_peer_id=OTHER, reply_to_top_id=12, forum_topic=True
    )

    info = _message_info(text_message(9, supergroup(20, forum=True), reply=header), None)

    assert (info.reply_to, info.reply_top, info.topic_id) == (None, 12, 12)


UNKNOWN = "the topic of this one is not known"


def _forum(*excluded: str) -> Telegram:
    """A forum group with one message whose header does not tell its topic."""
    chat = supergroup(20, forum=True)
    header = types.MessageReplyHeader(reply_to_msg_id=30, reply_to_peer_id=OTHER, forum_topic=True)
    history = [
        text_message(9, chat, UNKNOWN, reply=header),
        text_message(8, chat, "a plain note of this group"),
    ]
    exclude("".join([HIDDEN, *excluded]))
    names = {1: "General", 12: "Plants"}
    # Telegram refuses the General topic by number here, so it is read from the whole chat.
    telegram = Telegram(
        [chat], {marked(20): history}, topics={marked(20): names}, refuse_replies=True
    )
    telegram.answer = _search_everywhere(telegram)
    return telegram


READS = [
    ("read_messages", {"chat": marked(20)}),
    ("read_messages", {"chat": marked(20), "topic": 1}),
    ("search_chat", {"chat": marked(20), "words": "o"}),
    ("search_all_chats", {"words": "o"}),
    ("read_around", {"chat": marked(20), "message": 8}),
]


def _ids(call: tuple[str, dict[str, Any]]) -> str:
    return "-".join([call[0], *("topic" for key in call[1] if key == "topic")])


@pytest.mark.parametrize("call", READS, ids=_ids)
async def test_a_message_of_an_unknown_topic_is_left_out_beside_excluded_topics(
    call: tuple[str, dict[str, Any]],
) -> None:
    telegram = _forum(f"topic: {marked(20)} 12 Plants\n")

    answer = await telegram.call(call[0], **call[1])

    assert "a plain note of this group" in answer
    assert UNKNOWN not in answer


@pytest.mark.parametrize("call", READS, ids=_ids)
async def test_a_message_of_an_unknown_topic_is_shown_without_excluded_topics(
    call: tuple[str, dict[str, Any]],
) -> None:
    answer = await _forum().call(call[0], **call[1])

    assert UNKNOWN in answer


async def test_a_message_of_an_unknown_topic_is_not_counted_beside_excluded_topics() -> None:
    kept = await _forum().call("people_counts", chat=marked(20))
    left_out = await _forum(f"topic: {marked(20)} 12 Plants\n").call(
        "people_counts", chat=marked(20)
    )

    assert "Anna Test: 2 |" in kept
    assert "Anna Test: 1 |" in left_out


def _search_everywhere(telegram: Telegram) -> Any:
    """Answers the search over all chats from the histories of `telegram`."""

    def answer(request: Any) -> Any:
        if type(request).__name__ != "SearchGlobalRequest":
            return None
        found = [
            message
            for history in telegram.histories.values()
            for message in history
            if request.q in message.message
        ]
        return types.messages.Messages(messages=found, chats=telegram.chats, users=[], topics=[])

    return answer
