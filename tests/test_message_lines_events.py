"""Spec 025: the block of a service event (`formatting.message_block`)."""

import datetime

from tg_reader.formatting import message_block
from tg_reader.names import SHORTENED
from tg_reader.telegram.models import (
    EventInfo,
    EventKind,
    MessageInfo,
    Person,
    PollInfo,
    PollOption,
    TopicLabel,
)

WHEN = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)


def block(event: EventInfo | None, **kw: object) -> list[str]:
    msg = MessageInfo(5, WHEN, "Anna Test", None, "", event=event, **kw)  # type: ignore[arg-type]
    return message_block(msg).split("\n")


def test_event_block_has_the_label_indented_and_no_link() -> None:
    lines = block(EventInfo(EventKind.ADD, people=(Person("Boris Test", None),)))
    assert lines[0].startswith("#5  ")
    assert lines[0].endswith("Anna Test")
    assert lines[1:] == ["  [added Boris Test]", "no link"]


def test_pin_block_keeps_the_reply_line_before_the_label() -> None:
    lines = block(EventInfo(EventKind.PIN), reply_to=20)
    assert lines[1:] == ["reply to 20", "  [pinned a message]", "no link"]


def test_title_of_300_characters_is_cut_at_200() -> None:
    lines = block(EventInfo(EventKind.TITLE_CHANGED, title="y" * 300))
    assert lines[1] == f'  [changed the title to "{"y" * 200}{SHORTENED}"]'


def test_title_with_a_line_break_stays_on_one_line() -> None:
    lines = block(EventInfo(EventKind.CHANNEL_CREATED, title="Trip\nfake line\r\nmore"))
    assert lines[1:] == ['  [created "Trip fake line more"]', "no link"]


def test_a_message_without_an_event_keeps_its_label() -> None:
    msg = MessageInfo(5, WHEN, "Anna Test", None, "hi", media_label="[photo]")
    assert message_block(msg).split("\n")[1:] == ["  [photo] hi", "no link"]


# --- polls (functional 2.5) -----------------------------------------------------------------------


def poll_block(poll: PollInfo, label: str = "[poll: Lunch?]", text: str = "") -> list[str]:
    msg = MessageInfo(12, WHEN, "Anna Test", None, text, media_label=label, poll=poll)
    return message_block(msg).split("\n")


def test_poll_block_shape_with_the_example_of_the_spec() -> None:
    poll = PollInfo(
        quiz=False,
        closed=False,
        multiple=False,
        hide_results=False,
        voters=8,
        options=(PollOption("Pizza", 5, False, False), PollOption("Sushi", 3, True, False)),
    )
    assert poll_block(poll)[1:] == [
        "  [poll: Lunch?]",
        "    1. Pizza: 5 votes",
        "    2. Sushi: 3 votes (your vote)",
        "  8 voters",
        "no link",
    ]


def test_poll_with_a_line_break_in_the_question_and_an_option_stays_on_its_lines() -> None:
    poll = PollInfo(False, False, False, False, 1, (PollOption("a\nfake line", 1, False, False),))
    assert poll_block(poll, "[poll: Q\nfake]")[1:] == [
        "  [poll: Q fake]",
        "    1. a fake line: 1 vote",
        "  1 voter",
        "no link",
    ]


def test_poll_of_3000_characters_is_cut_after_2000_and_loses_the_last_line() -> None:
    options = tuple(PollOption("o" * 400, 1, False, False) for _ in range(6))
    poll = PollInfo(False, False, False, False, 6, options)
    lines = poll_block(poll, "[poll: " + "q" * 600 + "]")
    body = lines[1:-1]
    assert body[0].startswith("  [poll: qqq")
    assert all(line.startswith("    ") for line in body[1:])
    assert body[-1].endswith(SHORTENED)
    assert len("\n".join(line.lstrip() for line in body)) == 2000 + len(SHORTENED)
    assert not any("voters" in line for line in lines)


def test_text_of_a_poll_message_follows_on_its_own_line() -> None:
    poll = PollInfo(False, False, False, False, None, (PollOption("A", None, False, False),))
    assert poll_block(poll, text="please vote")[1:] == [
        "  [poll: Lunch?]",
        "    1. A",
        "  no votes yet",
        "  please vote",
        "no link",
    ]


def test_forum_topic_line_comes_before_the_event_label_and_the_poll() -> None:
    # Slice 7, spec 018 check: a forum message keeps the topic line of spec 018 above the
    # spec 025 body (the reply line of a pin, an event label, the poll lines).
    topic = TopicLabel(3, "Trip plans")
    lines = block(EventInfo(EventKind.PIN), reply_to=20, topic=topic)
    assert lines[1:] == ["topic: Trip plans (3)", "reply to 20", "  [pinned a message]", "no link"]
    poll = PollInfo(
        quiz=False,
        closed=False,
        multiple=False,
        hide_results=False,
        voters=1,
        options=(PollOption("Yes", 1, chosen=False, correct=False),),
    )
    lines = block(None, topic=topic, media_label="[poll: Lunch?]", poll=poll)
    assert lines[1] == "topic: Trip plans (3)"
    assert lines[2] == "  [poll: Lunch?]"
