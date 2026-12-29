"""`search_chat` with a period, "before", the next part and the budget (spec 010, slice 1).

Criteria of functional spec 2.1, 2.3, 2.4 (the ones without a sender) and 2.6 step 1.
The simulated "now" is 24 November 2026, 12:00 in the Mac's time zone (UTC in these tests).
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram
from test_read_messages import (
    EXCLUDED,
    group,
    make,
    msg,
    newest_first,
    signed_in,  # noqa: F401 - autouse fixture
    text_of,
    utc_zone,  # noqa: F401 - autouse fixture
)
from test_reader import GROUP, _msg, _readable, _reader_for, _search_client
from test_search_chat import search, searches

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.errors import InvalidInput, TgError
from tg_reader.telegram.models import MessageInfo, MessagePage
from tg_reader.waits import FloodWaiter

UTC = datetime.UTC
NOW = datetime.datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
GIVE_A_WORD = "Give at least one word to search for."
MORE = "More results may exist; ask for results before "


def at(day: int, hour: int = 10, minute: int = 0, second: int = 0) -> datetime.datetime:
    return datetime.datetime(2026, 11, day, hour, minute, second, tzinfo=UTC)


def dated(msg_id: int, when: datetime.datetime, text: str = "invoice") -> MessageInfo:
    return msg(msg_id, text, date=when)


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture
def fake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [group(-1, "Test Group 1")]
    return f


async def ask(fake: FakeTelegram, path: Path | None = None, **kw: object) -> str:
    """The reader's answer through the service with the simulated clock `NOW`."""
    args: dict[str, object] = {"chat": -1, "words": "invoice", "limit": 20, **kw}
    result = await service.search_chat(
        args.pop("chat"),  # type: ignore[arg-type]
        args.pop("words"),  # type: ignore[arg-type]
        args.pop("limit"),  # type: ignore[arg-type]
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        path,
        now=NOW,
        **args,  # type: ignore[arg-type]
    )
    return formatting.search_chat_text(result)


def ids(answer: str) -> list[int]:
    return [int(ln[1:].split()[0]) for ln in answer.split("\n") if ln.startswith("#")]


def last_moment(answer: str) -> str:
    line = answer.split("\n")[-1]
    assert line.startswith(MORE)
    end = len(MORE) + len("2026-11-24 11:13:00")
    assert line[end] == "."  # after it, with `since_hours`, the fixed start of the period
    return line[len(MORE) : end]


# --- 2.1 a period ---------------------------------------------------------------------------


async def test_period_of_hours_keeps_only_recent_messages(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(2, at(24, 9)), dated(1, at(21, 9))]
    assert ids(await ask(fake, since_hours=24)) == [2]


async def test_start_date_and_before_keep_only_the_middle_message(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(3, at(24, 10)), dated(2, at(22, 10)), dated(1, at(20, 10))]
    answer = await ask(fake, since="2026-11-21", before="2026-11-24 00:00:00")
    assert ids(answer) == [2]


async def test_message_exactly_at_the_start_counts(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(2, at(24, 9, 0, 0)), dated(1, at(24, 8, 59, 59))]
    assert ids(await ask(fake, since="2026-11-24 09:00")) == [2]


async def test_message_exactly_at_before_does_not_count(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(3, at(24, 9, 0, 1)), dated(2, at(24, 9, 0, 0)),
                         dated(1, at(24, 8, 59, 59))]  # fmt: skip
    assert ids(await ask(fake, before="2026-11-24 09:00:00")) == [1]


async def test_both_period_arguments_are_refused_before_anything(fake: FakeTelegram) -> None:
    result = await search(make(fake), chat=-1, words="invoice", since_hours=24, since="2026-11-20")
    assert result.is_error is True
    assert text_of(result) == "Give either since_hours or since, not both."
    assert fake.calls == []


async def test_unreadable_before_is_refused_before_anything(fake: FakeTelegram) -> None:
    result = await search(make(fake), chat=-1, words="invoice", before="yesterday")
    assert result.is_error is True
    assert text_of(result) == 'The time in "before" must look like 2026-11-18 19:42:07.'
    assert fake.calls == []


async def test_unreadable_since_is_refused_before_anything(fake: FakeTelegram) -> None:
    result = await search(make(fake), chat=-1, words="invoice", since="last tuesday")
    assert result.is_error is True
    assert text_of(result) == (
        'Could not read the date "last tuesday". Use a date and time such as 2026-11-20 14:05.'
    )
    assert fake.calls == []


@pytest.mark.parametrize("hours", [0, 8761, 9000])
async def test_hours_out_of_range_give_an_error_and_search_nothing(
    fake: FakeTelegram, hours: int
) -> None:
    with pytest.raises(Exception):  # noqa: B017, PT011 - the SDK's own validation error
        await search(make(fake), chat=-1, words="invoice", since_hours=hours)
    assert fake.calls == []


async def test_a_start_after_now_finds_nothing_and_asks_telegram_nothing(
    fake: FakeTelegram,
) -> None:
    fake.messages[-1] = [dated(1, at(24, 9))]
    assert await ask(fake, since="2026-11-25") == (
        'No messages in this chat contain "invoice" with these limits.'
    )
    assert searches(fake) == []


async def test_before_at_or_before_the_start_finds_nothing(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(1, at(22, 9))]
    answer = await ask(fake, since="2026-11-23", before="2026-11-23 00:00:00")
    assert answer == 'No messages in this chat contain "invoice" with these limits.'
    assert searches(fake) == []


async def test_an_excluded_chat_is_still_refused_with_an_empty_period(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("-1 Test Group 1\n", encoding="utf-8")
    result = await search(make(fake, path), chat=-1, words="invoice", since="2999-01-01")
    assert result.is_error is True
    assert text_of(result) == EXCLUDED


async def test_limits_reach_the_reader_as_aware_dates(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(1, at(24, 9))]
    await ask(fake, since_hours=2, before="2026-11-24 11:00:00")
    assert searches(fake) == [(-1, "invoice", 20, None, at(24, 10), at(24, 11))]


# --- 2.6 step 1: no words ---------------------------------------------------------------------


@pytest.mark.parametrize("words", [None, "", "   "])
async def test_no_words_are_refused_before_anything(fake: FakeTelegram, words: str | None) -> None:
    args: dict[str, object] = {} if words is None else {"words": words}
    result = await search(make(fake), chat=-1, **args)
    assert result.is_error is True
    assert text_of(result) == GIVE_A_WORD
    assert fake.calls == []


async def test_no_words_come_before_the_sign_in_check(fake: FakeTelegram) -> None:
    secrets_store.delete()
    result = await search(make(fake), chat=-1)
    assert text_of(result) == GIVE_A_WORD
    assert fake.calls == []


async def test_no_words_come_before_the_period_checks(fake: FakeTelegram) -> None:
    with pytest.raises(InvalidInput) as info:
        service.validate_search_chat("  ", 24, "2026-11-20", "yesterday")
    assert info.value.text == GIVE_A_WORD


# --- 2.3 more results and the next part ---------------------------------------------------------


async def test_next_part_through_before_has_the_older_messages_and_no_repeat(
    fake: FakeTelegram,
) -> None:
    fake.messages[-1] = newest_first(30, text="test")
    server = make(fake)
    first = text_of(await search(server, chat=-1, words="test", limit=20))
    assert ids(first) == list(range(30, 10, -1))
    moment = last_moment(first)
    assert moment == "2026-11-20 14:15:00"  # message 11
    second = text_of(await search(server, chat=-1, words="test", limit=20, before=moment))
    assert ids(second) == list(range(10, 0, -1))
    assert "More results" not in second


async def test_exactly_the_asked_number_has_no_closing_line(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(20, text="test")
    answer = text_of(await search(make(fake), chat=-1, words="test", limit=20))
    assert len(ids(answer)) == 20
    assert "More results" not in answer


async def test_exactly_the_asked_number_with_a_period_has_no_closing_line(
    fake: FakeTelegram,
) -> None:
    fake.messages[-1] = [dated(n, at(24, 11, 60 - n)) for n in range(20, 0, -1)]
    answer = await ask(fake, since_hours=3, limit=20)
    assert len(ids(answer)) == 20
    assert "More results" not in answer


async def test_60_matches_with_50_asked_end_with_the_closing_line(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(60, text="test")
    answer = text_of(await search(make(fake), chat=-1, words="test", limit=50))
    assert len(ids(answer)) == 50
    assert answer.split("\n")[-1].startswith(MORE)


async def test_5_matches_have_no_closing_line(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(5, text="test")
    answer = text_of(await search(make(fake), chat=-1, words="test"))
    assert len(ids(answer)) == 5
    assert "More results" not in answer


async def test_the_old_closing_line_is_gone(fake: FakeTelegram) -> None:
    fake.messages[-1] = newest_first(30, text="test")
    answer = text_of(await search(make(fake), chat=-1, words="test", limit=20))
    assert "More results exist." not in answer


async def test_character_cap_gives_the_moment_of_the_oldest_message_shown(
    fake: FakeTelegram,
) -> None:
    fake.messages[-1] = newest_first(50, text="test " + "x" * 1900)
    answer = text_of(await search(make(fake), chat=-1, words="test", limit=50))
    shown = ids(answer)
    assert len(shown) < 50
    expected = at(20, 14, 5) + datetime.timedelta(minutes=shown[-1] - 1)
    assert last_moment(answer) == expected.strftime("%Y-%m-%d %H:%M:%S")


# --- 2.3 the 15-second budget and the 3,000-message cap -------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def budgeted(
    fake: FakeTelegram, clock: Clock, waiter: FloodWaiter | None = None, **kw: object
) -> str:
    result = await service.search_chat(
        -1,
        "invoice",
        20,
        lambda _creds: fake,
        waiter or FloodWaiter(no_sleep),
        clock=clock,
        now=NOW,
        **kw,  # type: ignore[arg-type]
    )
    return formatting.search_chat_text(result)


def five_messages(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(n, at(24, 11, 10 + n)) for n in range(5, 0, -1)]


async def test_budget_stop_returns_what_it_has_and_the_moment_it_reached(
    fake: FakeTelegram,
) -> None:
    clock = Clock()
    fake.on_scan = lambda: setattr(clock, "now", clock.now + 6.0)  # 6, 12, 18 s
    five_messages(fake)
    answer = await budgeted(fake, clock, since_hours=3)
    # Spec 059: the second of the last message looked at goes whole to the next part.
    assert ids(answer) == [5, 4]
    assert last_moment(answer) == "2026-11-24 11:13:01"


async def test_budget_does_not_count_waits(fake: FakeTelegram) -> None:
    clock = Clock()
    waiter = FloodWaiter(no_sleep)

    def tick() -> None:
        clock.now += 20.0
        waiter.waited += 20.0

    fake.on_scan = tick
    five_messages(fake)
    answer = await budgeted(fake, clock, waiter, since_hours=3)
    assert ids(answer) == [5, 4, 3, 2, 1]
    assert "More results" not in answer


async def test_a_search_without_limits_has_no_budget(fake: FakeTelegram) -> None:
    clock = Clock()
    fake.on_scan = lambda: setattr(clock, "now", clock.now + 20.0)
    five_messages(fake)
    answer = await budgeted(fake, clock)
    assert ids(answer) == [5, 4, 3, 2, 1]
    assert "More results" not in answer


async def test_before_alone_has_the_budget(fake: FakeTelegram) -> None:
    clock = Clock()
    fake.on_scan = lambda: setattr(clock, "now", clock.now + 20.0)
    five_messages(fake)
    answer = await budgeted(fake, clock, before="2026-11-24 12:00:00")
    # Spec 059: the second of the one message looked at goes whole to the next part.
    assert ids(answer) == []
    # That part saw a match, so it does not say that none was found.
    assert answer == "More results may exist; ask for results before 2026-11-24 11:15:01."
    # That part stops inside the second again, so it says so and goes on before it.
    part = await budgeted(fake, clock, before="2026-11-24 11:15:01")
    assert ids(part) == [5]
    assert "Some messages of 2026-11-24 11:15:00 may not have been looked at." in part
    assert last_moment(part) == "2026-11-24 11:15:00"


async def test_scan_cap_stops_with_the_closing_line(
    fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_SCANNED", 2)
    five_messages(fake)
    answer = await budgeted(fake, Clock(), since_hours=3)
    assert ids(answer) == [5]
    assert last_moment(answer) == "2026-11-24 11:14:01"


def stopped(messages: tuple[MessageInfo, ...], scanned_until: datetime.datetime) -> str:
    page = MessagePage(messages, True, scanned_until)
    return formatting.search_chat_text(service.SearchResult(page, "invoice", True))


def test_no_result_in_time_gives_the_moment_without_a_header() -> None:
    answer = stopped((), at(20, 9, 30, 5))
    assert answer == (
        "No messages found in time; ask for results before 2026-11-20 09:30:05, "
        "or use more exact words or a shorter period."
    )


def test_scanned_until_older_than_the_oldest_shown_is_the_moment() -> None:
    answer = stopped((dated(2, at(22, 9)),), at(20, 9, 30, 5))
    assert last_moment(answer) == "2026-11-20 09:30:05"


# --- 2.4 no match ------------------------------------------------------------------------------


async def test_no_match_without_limits_is_unchanged(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(1, at(20), "hello")]
    assert await ask(fake) == 'No messages in this chat contain "invoice".'


async def test_no_match_with_a_period_says_with_these_limits(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(1, at(10), "passport")]
    answer = await ask(fake, words="passport", since_hours=168)
    assert answer == 'No messages in this chat contain "passport" with these limits.'
    assert formatting.HEADER not in answer


async def test_no_match_with_before_says_with_these_limits(fake: FakeTelegram) -> None:
    fake.messages[-1] = [dated(1, at(20))]
    answer = await ask(fake, before="2026-11-19")
    assert answer == 'No messages in this chat contain "invoice" with these limits.'


# --- the reader: Telegram's calls and the local filters --------------------------------------


async def test_reader_without_limits_sends_the_old_keyword_set() -> None:
    client = _search_client([_msg(1)])
    await _reader_for(client).search_messages(_readable(GROUP), words="x", limit=2)
    assert client.iter_call[1] == {"search": "x", "limit": 3}


async def test_reader_before_is_a_hint_and_a_local_exclusive_filter() -> None:
    before = _msg(3, minutes_ago=5).date
    client = _search_client(
        [_msg(1, minutes_ago=0), _msg(2, minutes_ago=5), _msg(3, minutes_ago=9)]
    )
    page = await _reader_for(client).search_messages(
        _readable(GROUP), words="x", limit=5, before=before
    )
    assert client.iter_call[1]["offset_date"] == before.astimezone(UTC)
    assert [m.id for m in page.messages] == [3]


async def test_reader_stops_at_the_first_message_before_the_start_and_includes_the_start() -> None:
    start = _msg(1, minutes_ago=10).date
    client = _search_client(
        [_msg(1, minutes_ago=0), _msg(2, minutes_ago=10), _msg(3, minutes_ago=11)]
    )
    page = await _reader_for(client).search_messages(
        _readable(GROUP), words="x", limit=5, since=start
    )
    assert [m.id for m in page.messages] == [1, 2]
    assert page.more is False
    assert page.scanned_until is None


async def test_reader_budget_stop_sets_more_and_scanned_until() -> None:
    client = _search_client(
        [_msg(1, minutes_ago=0), _msg(2, minutes_ago=5), _msg(3, minutes_ago=9)]
    )
    calls = iter([False, True])
    page = await _reader_for(client).search_messages(
        _readable(GROUP), words="x", limit=5, should_stop=lambda: next(calls)
    )
    assert [m.id for m in page.messages] == [1, 2]
    assert page.more is True
    assert page.scanned_until == _msg(2, minutes_ago=5).date


async def test_reader_scan_cap_stops_too() -> None:
    client = _search_client([_msg(1), _msg(2, minutes_ago=5), _msg(3, minutes_ago=9)])
    page = await _reader_for(client).search_messages(
        _readable(GROUP), words="x", limit=5, scan_limit=1
    )
    assert [m.id for m in page.messages] == [1]
    assert page.more is True
    assert page.scanned_until == _msg(1).date


def test_errors_module_has_no_old_closing_line() -> None:
    assert not hasattr(errors, "MORE_RESULTS_EXIST")


# --- spec 010 slice 2: a sender (functional 2.2, 2.3, 2.4, 2.5, 2.6) -------------------------

from tg_reader.access import FolderRule  # noqa: E402
from tg_reader.telegram.models import ChatInfo, ChatKind  # noqa: E402

REFUSED_NOT_PERSON = "The sender must be a person or a bot."
REFUSED_HIDDEN = "This person is excluded by the owner, so their messages cannot be searched."
NO_FROM_SENDER = "No messages from this sender in this chat."
CLIENT_X = "This chat is excluded by the owner, so it cannot be read."

ANNA = ChatInfo(101, ChatKind.PERSON, "Anna Test", "anna_test", False, contact=True)
BORIS = ChatInfo(102, ChatKind.PERSON, "Boris Test", "boris_test", False, contact=True)
HIDDEN = ChatInfo(103, ChatKind.PERSON, "Hidden Test", "hidden_test", False, contact=True)
OWNER = ChatInfo(104, ChatKind.SAVED_MESSAGES, "Saved Messages", "owner_test", False)
CHANNEL = ChatInfo(-1001, ChatKind.CHANNEL, "Test Channel", "test_channel", False, joined=False)
SUPERGROUP = ChatInfo(-1002, ChatKind.SUPERGROUP, "Test Supergroup", "test_super", False)


def by(person: ChatInfo, msg_id: int, when: datetime.datetime, text: str = "trip") -> MessageInfo:
    return msg(
        msg_id,
        text,
        date=when,
        sender_name=person.name,
        sender_username=person.username,
        sender_source=person,
    )


@pytest.fixture
def sfake() -> FakeTelegram:
    f = FakeTelegram()
    f.dialogs = [
        group(-1, "Test Group 1"),
        group(-2, "Client Project X"),
        SUPERGROUP,
        ANNA,
        BORIS,
        HIDDEN,
        OWNER,
    ]
    return f


def listing(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "list.txt"
    path.write_text(text, encoding="utf-8")
    return path


def names(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls]


async def refusal(fake: FakeTelegram, path: Path | None = None, **kw: object) -> str:
    args: dict[str, object] = {"chat": -1, **kw}
    result = await search(make(fake, path), **args)
    assert result.is_error is True
    return text_of(result)


async def test_sender_by_at_name_keeps_only_that_senders_messages(sfake: FakeTelegram) -> None:
    sfake.messages[-1] = [by(BORIS, 3, at(24, 9)), by(ANNA, 2, at(24, 8)), by(BORIS, 1, at(24, 7))]
    assert ids(await ask(sfake, words="trip", sender="@anna_test")) == [2]


async def test_sender_by_chat_number_with_no_words_gives_all_three_newest_first(
    sfake: FakeTelegram,
) -> None:
    sfake.messages[-1] = [
        by(ANNA, 5, at(24, 9)),
        by(BORIS, 4, at(24, 8)),
        by(ANNA, 3, at(23, 9), "x"),
        by(ANNA, 2, at(22, 9), "y"),
        by(BORIS, 1, at(21, 9)),
    ]
    assert ids(await ask(sfake, words=None, sender=101)) == [5, 3, 2]
    assert ids(await ask(sfake, words=None, sender="101")) == [5, 3, 2]
    assert searches(sfake)[0] == (-1, None, 20, 101, None, None)


@pytest.mark.parametrize("given", ["anna_test", "@anna_test", "@Anna_Test"])
async def test_the_at_sign_is_optional(sfake: FakeTelegram, given: str) -> None:
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9))]
    assert ids(await ask(sfake, words=None, sender=given)) == [1]


async def test_spaces_only_words_with_a_sender_count_as_no_words(sfake: FakeTelegram) -> None:
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9), "anything")]
    assert ids(await ask(sfake, words="   ", sender="@anna_test")) == [1]
    assert searches(sfake)[0][1] is None


async def test_sender_with_a_period_keeps_only_todays_message(sfake: FakeTelegram) -> None:
    sfake.messages[-1] = [by(ANNA, 2, at(24, 9)), by(ANNA, 1, at(21, 9))]
    assert ids(await ask(sfake, words="trip", sender="@anna_test", since_hours=24)) == [2]


async def test_a_forward_counts_as_the_forwarders_message(sfake: FakeTelegram) -> None:
    forwarded = msg(
        1,
        "see this",
        date=at(24, 9),
        sender_name=ANNA.name,
        sender_username=ANNA.username,
        sender_source=ANNA,
        forward="forwarded from Boris Test",
        forward_source=BORIS,
    )
    sfake.messages[-1] = [forwarded]
    assert ids(await ask(sfake, words=None, sender="@anna_test")) == [1]
    assert await ask(sfake, words=None, sender="@boris_test") == NO_FROM_SENDER


async def test_channel_posts_and_anonymous_admin_messages_are_never_found(
    sfake: FakeTelegram,
) -> None:
    group_chat = group(-1, "Test Group 1")
    sfake.messages[-1] = [
        msg(2, "post", date=at(24, 9), sender_source=CHANNEL),
        msg(1, "admin note", date=at(24, 8), sender_source=group_chat),
        msg(3, "no source", date=at(24, 10)),
    ]
    assert await ask(sfake, words=None, sender="@anna_test") == NO_FROM_SENDER


async def test_a_channel_sender_is_refused(sfake: FakeTelegram) -> None:
    sfake.senders["test_channel"] = CHANNEL
    assert await refusal(sfake, words="x", sender="@test_channel") == REFUSED_NOT_PERSON
    assert searches(sfake) == []


@pytest.mark.parametrize("given", [-1, -1002, "@test_super"])
async def test_group_and_supergroup_are_not_senders(sfake: FakeTelegram, given: str | int) -> None:
    """Changed on purpose by spec 012: the owner (104, "@owner_test") is a sender now."""
    assert await refusal(sfake, words="x", sender=given) == REFUSED_NOT_PERSON
    assert searches(sfake) == []


async def test_the_owners_own_name_not_in_the_dialog_pass_is_accepted(sfake: FakeTelegram) -> None:
    """Changed on purpose by spec 012: the owner's @name from Telegram is a sender now."""
    sfake.senders["owner_other"] = OWNER
    sfake.messages[-1] = [by(OWNER, 1, at(24, 9), "x")]
    assert ids(await ask(sfake, words="x", sender="@owner_other")) == [1]
    assert ("resolve_sender", ("owner_other",)) in sfake.calls


@pytest.mark.parametrize(
    "given", ["@nobody_test_404", "nobody_test_404", 9999, "Anna Test", "Anna  Test"]
)
async def test_unknown_senders_are_refused_with_what_was_given(
    sfake: FakeTelegram, given: str | int
) -> None:
    assert await refusal(sfake, words="x", sender=given) == f"Sender not found: {given}."
    assert searches(sfake) == []


async def test_a_display_name_with_a_space_is_never_looked_up(sfake: FakeTelegram) -> None:
    await refusal(sfake, words="x", sender="Anna Test")
    assert "resolve_sender" not in names(sfake)


async def test_a_name_in_the_dialog_pass_is_not_looked_up(sfake: FakeTelegram) -> None:
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9))]
    await ask(sfake, words=None, sender="@anna_test")
    assert "resolve_sender" not in names(sfake)


async def test_a_sender_known_only_by_name_is_resolved_and_searched(sfake: FakeTelegram) -> None:
    far = ChatInfo(201, ChatKind.PERSON, "Far Test", "far_test", False, joined=False)
    sfake.senders["far_test"] = far
    sfake.messages[-1] = [by(far, 1, at(24, 9))]
    assert ids(await ask(sfake, words=None, sender="@far_test")) == [1]
    assert ("resolve_sender", ("far_test",)) in sfake.calls


async def test_a_hidden_person_by_name_is_refused_and_nothing_is_searched(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    sfake.messages[-1] = [by(HIDDEN, 1, at(24, 9))]
    path = listing(tmp_path, "103 Hidden Test\n")
    assert await refusal(sfake, path, words="trip", sender="@hidden_test") == REFUSED_HIDDEN
    assert searches(sfake) == []


async def test_a_hidden_person_by_chat_number_is_refused(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "103 Hidden Test\n")
    assert await refusal(sfake, path, words=None, sender=103) == REFUSED_HIDDEN
    assert searches(sfake) == []


async def test_a_hidden_person_not_in_the_dialog_pass_is_refused_by_number(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    sfake.dialogs.remove(HIDDEN)
    sfake.senders["hidden_test"] = HIDDEN
    path = listing(tmp_path, "103 Hidden Test\n")
    assert await refusal(sfake, path, words=None, sender="@hidden_test") == REFUSED_HIDDEN
    assert searches(sfake) == []


async def test_a_person_listed_in_an_excluded_folder_is_hidden(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    sfake.folders = [FolderRule("Work", included_ids=frozenset({101}))]
    path = listing(tmp_path, "folder: Work\n")
    assert await refusal(sfake, path, words=None, sender="@anna_test") == REFUSED_HIDDEN


async def test_the_contacts_folder_type_does_not_hide_a_person(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    sfake.folders = [FolderRule("Work", contacts=True)]
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9))]
    path = listing(tmp_path, "folder: Work\n")
    answer = await ask(sfake, path, words="trip", sender="@anna_test")
    assert "Anna Test (@anna_test)" in answer
    assert ids(answer) == [1]


async def test_the_not_a_person_text_comes_before_the_hidden_text(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "-1002 Test Supergroup\n")
    sfake.dialogs.remove(SUPERGROUP)
    sfake.dialogs.append(ChatInfo(-1003, ChatKind.GROUP, "Other Group", "other_g", False))
    assert await refusal(sfake, path, words="x", sender=-1003) == REFUSED_NOT_PERSON


async def test_a_sender_peer_the_reader_does_not_know_is_sender_not_found(
    sfake: FakeTelegram,
) -> None:
    sfake.errors["search_messages"] = TgError("SenderNotFound")
    assert await refusal(sfake, words=None, sender="@anna_test") == (
        "Sender not found: @anna_test."
    )


# --- 2.6 the order of the checks --------------------------------------------------------------


async def test_no_words_and_only_spaces_sender_is_refused_before_anything(
    sfake: FakeTelegram,
) -> None:
    assert await refusal(sfake, sender="  ") == GIVE_A_WORD
    assert await refusal(sfake, words="  ", sender="") == GIVE_A_WORD
    assert sfake.calls == []


async def test_arguments_come_before_the_sign_in_check_with_a_sender(sfake: FakeTelegram) -> None:
    secrets_store.delete()
    both = await refusal(sfake, sender="@anna_test", since_hours=24, since="2026-11-20")
    assert both == "Give either since_hours or since, not both."
    assert await refusal(sfake, sender="@anna_test", before="yesterday") == (
        'The time in "before" must look like 2026-11-18 19:42:07.'
    )
    assert sfake.calls == []


async def test_sign_in_comes_before_the_chat_and_the_sender(sfake: FakeTelegram) -> None:
    secrets_store.delete()
    text = await refusal(sfake, chat=999, sender="@nobody_test_404")
    assert text == errors.MCP_NOT_SIGNED_IN
    assert sfake.calls == []


async def test_a_chat_that_is_not_found_comes_before_a_sender_problem(
    sfake: FakeTelegram,
) -> None:
    assert await refusal(sfake, chat=999, sender="@nobody_test_404") == "Chat not found: 999."
    assert "resolve_sender" not in names(sfake)


async def test_an_excluded_chat_beats_an_unknown_sender(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "-2 Client Project X\n")
    text = await refusal(sfake, path, chat=-2, words="x", sender="@nobody_test_404")
    assert text == CLIENT_X
    assert "resolve_sender" not in names(sfake)
    assert searches(sfake) == []


async def test_an_excluded_chat_beats_a_hidden_person_given_by_name(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "-2 Client Project X\n103 Hidden Test\n")
    assert await refusal(sfake, path, chat=-2, words="x", sender="@hidden_test") == CLIENT_X
    assert searches(sfake) == []


async def test_an_excluded_chat_with_a_period_and_a_sender_is_refused(
    sfake: FakeTelegram, tmp_path: Path
) -> None:
    path = listing(tmp_path, "-2 Client Project X\n")
    text = await refusal(sfake, path, chat=-2, words="update", sender="@anna_test", since_hours=24)
    assert text == CLIENT_X
    assert searches(sfake) == []


async def test_an_early_exit_period_still_runs_the_sender_refusals(sfake: FakeTelegram) -> None:
    assert (
        await refusal(sfake, words=None, sender="@nobody_test_404", since="2999-01-01")
        == "Sender not found: @nobody_test_404."
    )


async def test_a_channel_chat_with_a_sender_finds_nothing_without_a_search(
    sfake: FakeTelegram,
) -> None:
    sfake.dialogs.append(ChatInfo(-1005, ChatKind.CHANNEL, "News Test", "news_test", False))
    assert await ask(sfake, chat=-1005, words=None, sender="@anna_test") == NO_FROM_SENDER
    assert searches(sfake) == []


# --- 2.4 no match with a sender -----------------------------------------------------------------


async def test_no_message_from_the_sender_has_its_own_text(sfake: FakeTelegram) -> None:
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9))]
    assert await ask(sfake, words=None, sender="@boris_test") == NO_FROM_SENDER


async def test_no_message_from_the_sender_in_the_period_says_with_these_limits(
    sfake: FakeTelegram,
) -> None:
    sfake.messages[-1] = [by(BORIS, 1, at(17, 9))]
    answer = await ask(sfake, words=None, sender="@boris_test", since_hours=24)
    assert answer == "No messages from this sender in this chat with these limits."


async def test_no_message_from_the_sender_before_a_moment_says_with_these_limits(
    sfake: FakeTelegram,
) -> None:
    answer = await ask(sfake, words=None, sender="@boris_test", before="2026-11-24 10:00:00")
    assert answer == "No messages from this sender in this chat with these limits."


async def test_words_and_a_sender_without_a_match_say_with_these_limits(
    sfake: FakeTelegram,
) -> None:
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9), "trip")]
    answer = await ask(sfake, words="trip", sender="@boris_test")
    assert answer == 'No messages in this chat contain "trip" with these limits.'


# --- 2.3 the own sender loop in a one-to-one chat -----------------------------------------------


async def test_a_one_to_one_search_that_looks_too_long_and_finds_nothing_says_so(
    sfake: FakeTelegram,
) -> None:
    clock = Clock()
    sfake.on_scan = lambda: setattr(clock, "now", clock.now + 6.0)  # 6, 12, 18 s
    sfake.messages[102] = [dated(n, at(24, 11, 10 + n), "hi") for n in range(5, 0, -1)]
    result = await service.search_chat(
        102,
        None,
        20,
        lambda _creds: sfake,
        FloodWaiter(no_sleep),
        clock=clock,
        now=NOW,
        sender="@anna_test",
    )
    answer = formatting.search_chat_text(result)
    assert answer == (
        "No messages found in time; ask for results before 2026-11-24 11:13:01, "
        "or use more exact words or a shorter period."
    )


async def test_a_sender_search_stops_at_the_scan_cap_when_nothing_matches(
    sfake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_SCANNED", 2)
    sfake.messages[102] = [dated(n, at(24, 11, 10 + n), "hi") for n in range(5, 0, -1)]
    result = await service.search_chat(
        102,
        None,
        20,
        lambda _creds: sfake,
        FloodWaiter(no_sleep),
        now=NOW,
        sender="@anna_test",
    )
    assert formatting.search_chat_text(result).startswith(
        "No messages found in time; ask for results before 2026-11-24 11:14:01"
    )


# --- 2.5 nothing is marked as read ----------------------------------------------------------------


async def test_a_sender_and_period_search_makes_only_read_requests(sfake: FakeTelegram) -> None:
    sfake.messages[-1] = [by(ANNA, 1, at(24, 9), "update")]
    await ask(sfake, words="update", sender="@anna_test", since_hours=24)
    assert set(names(sfake)) <= {
        "connect",
        "get_me",
        "list_dialogs",
        "search_messages",
        "disconnect",
        "export_peers",
    }


async def test_a_type_part_that_moved_its_match_does_not_say_that_none_was_found() -> None:
    """The answer of a part whose only match goes to the next part."""
    page = MessagePage((), True, at(20, 9, 30, 6), moved=True)
    answer = formatting.search_chat_text(service.SearchResult(page, "invoice", True))
    assert answer == "More results may exist; ask for results before 2026-11-20 09:30:06."


async def test_a_second_of_before_over_the_limit_never_says_that_nothing_was_found() -> None:
    """More matches in the second of `before` than one search looks at."""
    crowd = [_msg(5000 - n) for n in range(3100)]
    for message in crowd:
        message.date = at(20)
    older = _msg(1)
    older.date = at(19)
    reader = _reader_for(_search_client([*crowd, older]))

    page = await reader.search_messages(_readable(GROUP), words="x", limit=20, before=at(20))

    assert page.messages == () and page.more
    assert page.scanned_until == at(20) - datetime.timedelta(seconds=1)
    answer = formatting.search_chat_text(
        service.SearchResult(service._end_of_words_page(page, at(20)), "x", True)
    )
    assert answer.startswith("Some messages of 2026-11-20 09:59:59 may not have been looked at.")
    assert "ask for results before 2026-11-20 09:59:59" in answer


async def test_fewer_of_that_second_than_the_limit_and_nothing_older_says_nothing_more() -> None:
    message = _msg(2)
    message.date = at(20)
    reader = _reader_for(_search_client([message]))

    page = await reader.search_messages(_readable(GROUP), words="x", limit=20, before=at(20))

    assert page.messages == () and not page.more and page.scanned_until is None
