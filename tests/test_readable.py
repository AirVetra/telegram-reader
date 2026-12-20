import pytest

from tg_reader.names import SHORTENED
from tg_reader.readable import (
    call_label,
    duration_text,
    event_label,
    file_label,
    names_text,
    poll_lines,
    size_text,
)
from tg_reader.telegram.models import (
    CallInfo,
    CallResult,
    EventInfo,
    EventKind,
    Person,
    PollInfo,
    PollOption,
)

BAD = [None, -1, -0.5, float("nan"), float("inf"), float("-inf"), True, False, "12", b"1"]


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(42, "0:42"), (15.4, "0:15"), (83.5, "1:24"), (205, "3:25"), (134, "2:14"), (0, "0:00"),
     (59.5, "1:00"), (3599.5, "1:00:00"), (0.49999999999999994, "0:00"), (0.5, "0:01"),
     (3600, "1:00:00"), (3725, "1:02:05")],
)  # fmt: skip
def test_duration_rounds_half_up(seconds: float, text: str) -> None:
    assert duration_text(seconds) == text


def test_duration_with_hours() -> None:
    assert duration_text(3725) == "1:02:05"
    assert duration_text(3600) == "1:00:00"


@pytest.mark.parametrize("value", BAD)
def test_duration_of_a_non_length_is_none(value: object) -> None:
    assert duration_text(value) is None


@pytest.mark.parametrize(
    ("size", "text"),
    [(86_016, "84 KB"), (1_048_000, "1.0 MB"), (4_194_304, "4.0 MB"), (13_000_000, "12.4 MB")],
)
def test_size_rounds_up(size: int, text: str) -> None:
    assert size_text(size) == text
    assert size_text(86_017) == "85 KB"
    assert size_text(1) == "1 KB"
    assert size_text(0) == "0 KB"
    assert size_text(1023 * 1024) == "1023 KB"


def test_size_kb_rolls_to_mb() -> None:
    assert size_text(1023 * 1024 + 1) == "1.0 MB"
    assert size_text(1_048_000) == "1.0 MB"
    assert size_text(1_048_575) == "1.0 MB"
    assert size_text(1_048_576) == "1.0 MB"
    assert size_text(1_048_577) == "1.1 MB"


def test_size_mb_rolls_to_gb() -> None:
    assert size_text(1_073_700_000) == "1.0 GB"
    assert size_text(1024 * 1024 * 1024 - 1) == "1.0 GB"
    assert size_text(1024 * 1024 * 1024) == "1.0 GB"
    assert size_text(1024 * 1024 * 1024 + 1) == "1.1 GB"
    assert size_text(2_000_000_000) == "1.9 GB"


def test_size_of_a_float_rounds_up_to_the_byte() -> None:
    assert size_text(86_016.0) == "84 KB"
    assert size_text(86_016.5) == "85 KB"
    assert size_text(1024.0 * 1024 * 1024) == "1.0 GB"


@pytest.mark.parametrize("value", BAD)
def test_size_of_a_non_size_is_none(value: object) -> None:
    assert size_text(value) is None


def test_file_label_parts() -> None:
    assert file_label("video", duration=83.5, size=13_000_000) == "[video: 1:24, 12.4 MB]"
    assert file_label("video", size=13_000_000) == "[video: 12.4 MB]"
    assert file_label("video", duration=83.5) == "[video: 1:24]"
    assert file_label("video") == "[video]"
    assert file_label("file", name="report.pdf", size=86_016) == "[file: report.pdf, 84 KB]"
    assert file_label("file", size=86_016) == "[file, 84 KB]"
    assert file_label("file") == "[file]"
    assert file_label("voice message", duration=0) == "[voice message: 0:00]"


def _call(
    result: CallResult | None,
    *,
    outgoing: bool = False,
    video: bool = False,
    duration: int | None = None,
) -> str:
    return call_label(CallInfo(video, outgoing, result, duration))


@pytest.mark.parametrize(
    ("result", "outgoing", "label"),
    [
        (CallResult.MISSED, False, "[call: incoming, missed]"),
        (CallResult.DECLINED, False, "[call: incoming, declined]"),
        (CallResult.ANSWERED, False, "[call: incoming, answered]"),
        (CallResult.NOT_ANSWERED, True, "[call: outgoing, not answered]"),
        (CallResult.ANSWERED, True, "[call: outgoing, answered]"),
        (None, True, "[call: outgoing]"),
        (None, False, "[call: incoming]"),
    ],
)
def test_call_label_for_each_row_of_the_table(
    result: CallResult | None, outgoing: bool, label: str
) -> None:
    assert _call(result, outgoing=outgoing) == label


def test_outgoing_busy_is_not_answered() -> None:
    # The owner called and the line was busy: the reader gives NOT_ANSWERED, the label says so.
    assert _call(CallResult.NOT_ANSWERED, outgoing=True) == "[call: outgoing, not answered]"


def test_missed_call_has_no_duration() -> None:
    assert _call(CallResult.MISSED, duration=30) == "[call: incoming, missed]"


def test_hangup_with_zero_seconds_has_no_duration() -> None:
    assert _call(CallResult.ANSWERED, duration=0) == "[call: incoming, answered]"
    assert _call(CallResult.ANSWERED, duration=None) == "[call: incoming, answered]"


def test_answered_call_shows_the_duration() -> None:
    assert _call(CallResult.ANSWERED, duration=134) == "[call: incoming, answered, 2:14]"
    assert _call(CallResult.ANSWERED, duration=3725) == "[call: incoming, answered, 1:02:05]"
    assert (
        _call(CallResult.ANSWERED, outgoing=True, video=True, duration=725)
        == "[video call: outgoing, answered, 12:05]"
    )


def test_duration_without_an_ending_shows_only_the_direction() -> None:
    assert _call(None, outgoing=True, duration=60) == "[call: outgoing]"


# --- service events (spec 025, functional 2.3) -------------------------------------------------


def people(*names: str | None) -> tuple[Person, ...]:
    return tuple(Person(name, None) for name in names)


NAMES = (
    "Anna Test",
    "Boris Test",
    "Clara Test",
    "Dmitri Test",
    "Erin Test",
    "Frank Test",
    "Ivan Client",
)


@pytest.mark.parametrize(
    ("count", "others", "text"),
    [
        (1, 0, "Anna Test"),
        (2, 0, "Anna Test and Boris Test"),
        (3, 0, "Anna Test, Boris Test and Clara Test"),
        (5, 0, "Anna Test, Boris Test, Clara Test, Dmitri Test and Erin Test"),
        (5, 1, "Anna Test, Boris Test, Clara Test, Dmitri Test, Erin Test and 1 more"),
        (5, 2, "Anna Test, Boris Test, Clara Test, Dmitri Test, Erin Test and 2 more"),
    ],
)
def test_names_text(count: int, others: int, text: str) -> None:
    assert names_text(people(*NAMES[:count]), others) == text


def test_sixth_person_is_counted_not_named() -> None:
    # six people added: the reader keeps five and counts one more
    label = event_label(EventInfo(EventKind.ADD, people=people(*NAMES[:5]), others=1))
    assert label == "[added Anna Test, Boris Test, Clara Test, Dmitri Test, Erin Test and 1 more]"
    assert "Frank Test" not in label


def test_no_people_and_nameless_people_read_someone() -> None:
    assert names_text(()) == "someone"
    assert names_text(people(None)) == "someone"
    assert names_text(people("Anna Test", None, "  ")) == "Anna Test, someone and someone"


def test_names_are_cleaned_to_one_line() -> None:
    assert names_text(people("Anna\n  Test")) == "Anna Test"


@pytest.mark.parametrize(
    ("event", "label"),
    [
        (EventInfo(EventKind.SELF_JOIN), "[joined]"),
        (
            EventInfo(EventKind.JOIN_BY_LINK, people=people("Boris Test")),
            "[joined by the invite link of Boris Test]",
        ),
        (
            EventInfo(EventKind.JOIN_BY_LINK, people=people(None)),
            "[joined by the invite link of someone]",
        ),
        (EventInfo(EventKind.JOIN_BY_REQUEST), "[joined after an admin accepted the request]"),
        (EventInfo(EventKind.ADD, people=people("Boris Test")), "[added Boris Test]"),
        (EventInfo(EventKind.ADD), "[added someone]"),
        (EventInfo(EventKind.LEAVE), "[left]"),
        (EventInfo(EventKind.REMOVE, people=people("Boris Test")), "[removed Boris Test]"),
        (EventInfo(EventKind.GROUP_CREATED, title="Trip"), '[created the group "Trip"]'),
        (EventInfo(EventKind.CHANNEL_CREATED, title="Trip"), '[created "Trip"]'),
        (
            EventInfo(EventKind.TITLE_CHANGED, title="Holiday"),
            '[changed the title to "Holiday"]',
        ),
        (EventInfo(EventKind.PHOTO_CHANGED), "[changed the photo]"),
        (EventInfo(EventKind.PHOTO_REMOVED), "[removed the photo]"),
        (EventInfo(EventKind.PIN), "[pinned a message]"),
        (EventInfo(EventKind.VIDEO_CHAT_STARTED), "[video chat started]"),
        (EventInfo(EventKind.VIDEO_CHAT_ENDED, duration=3730), "[video chat ended, 1:02:10]"),
        (EventInfo(EventKind.VIDEO_CHAT_ENDED, duration=0), "[video chat ended]"),
        (EventInfo(EventKind.VIDEO_CHAT_ENDED), "[video chat ended]"),
        (EventInfo(EventKind.UPGRADED_TO_SUPERGROUP), "[upgraded the group to a supergroup]"),
        (EventInfo(EventKind.CREATED_FROM_GROUP), "[this supergroup was created from a group]"),
        (EventInfo(EventKind.JOINED_TELEGRAM), "[joined Telegram]"),
    ],
)
def test_event_label(event: EventInfo, label: str) -> None:
    assert event_label(event) == label


def test_long_title_is_cut_at_200() -> None:
    label = event_label(EventInfo(EventKind.TITLE_CHANGED, title="x" * 300))
    assert label == f'[changed the title to "{"x" * 200}{SHORTENED}"]'
    exact = event_label(EventInfo(EventKind.TITLE_CHANGED, title="x" * 200))
    assert exact == f'[changed the title to "{"x" * 200}"]'


def test_title_is_cleaned_and_keeps_its_quotation_marks() -> None:
    label = event_label(EventInfo(EventKind.GROUP_CREATED, title='He said\n  "hi"\u202e'))
    assert label == '[created the group "He said "hi""]'


# --- polls (functional 2.5) -----------------------------------------------------------------------


def opt(
    text: str, votes: int | None = None, *, chosen: bool = False, correct: bool = False
) -> PollOption:
    return PollOption(text, votes, chosen, correct)


def poll_of(*options: PollOption, **kw: object) -> PollInfo:
    fields: dict[str, object] = {
        "quiz": False,
        "closed": False,
        "multiple": False,
        "hide_results": False,
        "voters": None,
        **kw,
    }
    return PollInfo(options=options, **fields)  # type: ignore[arg-type]


def test_poll_with_counts_and_my_vote() -> None:
    poll = poll_of(opt("Pizza", 5), opt("Sushi", 3, chosen=True), voters=8)
    assert poll_lines("[poll: Lunch?]", poll) == [
        "  [poll: Lunch?]",
        "    1. Pizza: 5 votes",
        "    2. Sushi: 3 votes (your vote)",
        "  8 voters",
    ]


def test_one_vote_and_one_voter_are_singular() -> None:
    lines = poll_lines("[poll: Q]", poll_of(opt("A", 1), opt("B", 0), voters=1))
    assert lines[1:] == ["    1. A: 1 vote", "    2. B: 0 votes", "  1 voter"]


def test_closed_poll_with_several_answers() -> None:
    poll = poll_of(opt("A", 8), voters=8, closed=True, multiple=True)
    assert poll_lines("[poll: Q]", poll)[-1] == "  8 voters, closed, several answers allowed"


def test_quiz_marks_the_correct_answer_and_both_marks_in_order() -> None:
    poll = poll_of(opt("Paris", 2, correct=True), opt("Rome", 1), quiz=True, voters=3)
    assert poll_lines("[quiz: Capital?]", poll)[:3] == [
        "  [quiz: Capital?]",
        "    1. Paris: 2 votes (correct answer)",
        "    2. Rome: 1 vote",
    ]
    both = poll_of(opt("Paris", 2, chosen=True, correct=True), voters=2)
    assert poll_lines("[quiz: Q]", both)[1] == "    1. Paris: 2 votes (your vote) (correct answer)"


def test_nobody_voted_has_no_numbers() -> None:
    poll = poll_of(opt("A"), opt("B"), voters=None)
    assert poll_lines("[poll: Q]", poll) == [
        "  [poll: Q]",
        "    1. A",
        "    2. B",
        "  no votes yet",
    ]
    assert poll_lines("[poll: Q]", poll_of(opt("A", 0), voters=0))[-1] == "  no votes yet"


def test_closed_poll_nobody_voted() -> None:
    poll = poll_of(opt("A"), closed=True)
    assert poll_lines("[poll: Q]", poll)[-1] == "  no votes yet, closed"


def test_several_answers_marks_two_options() -> None:
    poll = poll_of(opt("A", 4, chosen=True), opt("B", 3, chosen=True), voters=5, multiple=True)
    lines = poll_lines("[poll: Q]", poll)
    assert lines[1].endswith("(your vote)")
    assert lines[2].endswith("(your vote)")
    assert lines[-1] == "  5 voters, several answers allowed"


def test_option_without_votes_reads_zero() -> None:
    poll = poll_of(opt("Pizza", 8), opt("Sushi", None), voters=8)
    assert poll_lines("[poll: Q]", poll)[2] == "    2. Sushi: 0 votes"


def test_hidden_results_show_no_numbers() -> None:
    poll = poll_of(opt("A", 4), opt("B", 2, chosen=True), voters=6, hide_results=True)
    assert poll_lines("[poll: Q]", poll) == [
        "  [poll: Q]",
        "    1. A",
        "    2. B (your vote)",
        "  results are hidden until the poll closes",
    ]
    closed = poll_of(opt("A", 4), voters=4, hide_results=True, closed=True)
    assert poll_lines("[poll: Q]", closed)[1:] == ["    1. A: 4 votes", "  4 voters, closed"]


def test_no_choice_known_means_no_mark() -> None:
    lines = poll_lines("[poll: Q]", poll_of(opt("A", 2), voters=2))
    assert not any("your vote" in line for line in lines)


def test_question_and_options_stay_on_one_line_each() -> None:
    poll = poll_of(opt("a\nb\r\nc", 1), voters=1)
    assert poll_lines("[poll: x\ny]", poll) == [
        "  [poll: x y]",
        "    1. a b  c: 1 vote",
        "  1 voter",
    ]


def test_poll_cut_counts_all_lines() -> None:
    poll = poll_of(*(opt("o" * 500, 1) for _ in range(6)), voters=6)
    lines = poll_lines("[poll: " + "q" * 500 + "]", poll)
    plain = "\n".join(line.lstrip() for line in lines)
    assert plain.endswith(SHORTENED)
    assert len(plain) == 2000 + len(SHORTENED)
    assert not any("voters" in line for line in lines)
    assert lines[0].startswith("  [poll: ") and lines[1].startswith("    1. ")


def test_poll_of_exactly_2000_characters_is_not_cut() -> None:
    # label 15 + "\n" + "1. " + text + ": 1 vote" ... fill to exactly 2000 without indents.
    base = poll_of(opt("", 1), voters=1)
    fixed = len("\n".join(line.lstrip() for line in poll_lines("[poll: ]", base)))
    poll = poll_of(opt("x" * (2000 - fixed), 1), voters=1)
    lines = poll_lines("[poll: ]", poll)
    assert len("\n".join(line.lstrip() for line in lines)) == 2000
    assert SHORTENED not in "".join(lines)
    longer = poll_of(opt("x" * (2001 - fixed), 1), voters=1)
    assert SHORTENED in "".join(poll_lines("[poll: ]", longer))


def test_poll_cut_inside_the_totals_line_leaves_its_start_on_a_last_option_indent_line() -> None:
    # Pins today's behaviour (no spec rule): the cut lands inside "1 voter", so the kept start
    # of the totals line stays, followed by the mark, and it carries the 4-space indent of options.
    base = poll_of(opt("", 1), voters=1)
    fixed = len("\n".join(line.lstrip() for line in poll_lines("[poll: ]", base)))
    lines = poll_lines("[poll: ]", poll_of(opt("x" * (2000 - fixed + 3), 1), voters=1))
    assert lines[-1] == "    1 vo… [shortened]"
    assert len(lines) == 3
