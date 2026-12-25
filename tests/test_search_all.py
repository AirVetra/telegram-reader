"""`service.search_all_chats`, one page: mapping, dropping and the check order (spec 003)."""

import datetime
from pathlib import Path

import pytest
from conftest import tzset
from fakes import FakeTelegram

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import (
    ExclusionListProblem,
    InvalidInput,
    LongWait,
    NotSignedIn,
    Offline,
    SessionEnded,
    SignInInvalid,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    MessageInfo,
    SearchCursor,
)
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
WHEN = datetime.datetime(2026, 11, 20, 14, 5, tzinfo=datetime.UTC)
OPEN_GROUP = ChatInfo(-1, ChatKind.GROUP, "Test Open Group", None, False)
CHANNEL = ChatInfo(-1001000000002, ChatKind.CHANNEL, "Test Channel", "test_chan", False)
SECRET = ChatInfo(-5, ChatKind.GROUP, "Test Secret Group", None, False)
BOT = ChatInfo(7, ChatKind.BOT, "Test Bot", None, False)


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


def hit(chat_id: int, msg_id: int, text: str = "budget") -> Hit:
    info = MessageInfo(msg_id, WHEN, "Alice Test", "alice_t", f"{text} {msg_id}")
    return Hit(chat_id, WHEN, info)


def fake_with(*hits: Hit, dialogs: tuple[ChatInfo, ...] = (OPEN_GROUP, CHANNEL, SECRET, BOT)):
    fake = FakeTelegram()
    fake.dialogs = list(dialogs)
    fake.global_pages[None] = GlobalPage(hits, SearchCursor(1, None, 1), True)
    return fake


async def run(
    fake: FakeTelegram,
    path: Path | None = None,
    words: str = "budget",
    limit: int = 20,
    clock=None,  # type: ignore[no-untyped-def]
    waiter: FloodWaiter | None = None,
    since: datetime.datetime | None = None,
    before: str | None = None,
    chat_type: str | None = None,
    since_hours: int | None = None,
    since_text: str | None = None,
):
    kwargs = {} if clock is None else {"clock": clock}
    return await service.search_all_chats(
        words,
        limit,
        lambda _creds: fake,
        waiter or FloodWaiter(no_sleep),
        path,
        since=since_text if since_text is not None else since,
        before=before,
        chat_type=chat_type,
        since_hours=since_hours,
        **kwargs,
    )


def page_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "search_global_page"]


def shown_ids(result: service.SearchAllResult) -> list[tuple[int, int]]:
    return [(s.readable.chat.chat_id, s.message.id) for s in result.shown]


def list_file(tmp_path: Path, text: str, name: str = "list.txt") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


async def test_hits_map_to_chats_with_links_and_the_first_page_is_asked_for() -> None:
    fake = fake_with(hit(-1, 3), hit(CHANNEL.chat_id, 9))
    result = await run(fake)
    assert shown_ids(result) == [(-1, 3), (CHANNEL.chat_id, 9)]
    assert [s.message.link for s in result.shown] == [None, "https://t.me/test_chan/9"]
    assert result.words == "budget"
    assert page_calls(fake) == [("budget", None, None, None, None, service.PAGE_SIZE, None)]


async def test_words_are_passed_as_given_not_stripped() -> None:
    fake = fake_with()
    await run(fake, words="  budget plan ")
    assert page_calls(fake)[0][0] == "  budget plan "


async def test_excluded_by_number_is_dropped_at_every_position(tmp_path: Path) -> None:
    hits = (hit(-5, 1), hit(-1, 2), hit(-5, 3), hit(-1, 4), hit(-5, 5))
    result = await run(fake_with(*hits), list_file(tmp_path, "-5 secret\n"))
    assert shown_ids(result) == [(-1, 2), (-1, 4)]
    assert "Secret" not in repr(result)


async def test_excluded_by_folder_listed_chat_and_type_rule(tmp_path: Path) -> None:
    fake = fake_with(hit(-5, 1), hit(-1, 2), hit(7, 3), hit(CHANNEL.chat_id, 4))
    fake.folders = [FolderRule("Work", included_ids=frozenset({-5})), FolderRule("Bots", bots=True)]
    result = await run(fake, list_file(tmp_path, "folder: Work\nfolder: Bots\n"))
    assert shown_ids(result) == [(-1, 2), (CHANNEL.chat_id, 4)]


async def test_unknown_and_left_chats_are_dropped() -> None:
    result = await run(fake_with(hit(-999, 1), hit(-1, 2), hit(-888, 3)))
    assert shown_ids(result) == [(-1, 2)]


async def test_only_readable_results_exist_and_all_excluded_gives_nothing(tmp_path: Path) -> None:
    result = await run(fake_with(hit(-5, 1)), list_file(tmp_path, "-5\n"))
    assert result.shown == ()
    result = await run(fake_with(hit(-1, 1)))
    assert type(result.shown[0].readable).__name__ == "Readable"


async def test_limit_keeps_the_newest_up_to_the_limit_and_above_50_is_50() -> None:
    hits = tuple(hit(-1, n) for n in range(80))
    assert len((await run(fake_with(*hits), limit=3)).shown) == 3
    assert len((await run(fake_with(*hits), limit=500)).shown) == 50


async def test_session_ended_during_the_page_clears_it() -> None:
    fake = fake_with(hit(-1, 1))
    fake.errors["search_global_page"] = SessionEnded("x")
    with pytest.raises(SignInInvalid):
        await run(fake)
    creds = secrets_store.load()
    assert creds is not None
    assert creds.session is None


async def test_empty_words_checked_first_with_no_connection() -> None:
    secrets_store.clear_session()
    fake = fake_with()
    for words in ("", "   "):
        with pytest.raises(InvalidInput) as info:
            await run(fake, words=words, limit=0)
        assert info.value.text == errors.GIVE_A_WORD
    assert fake.calls == []


async def test_limit_below_one_is_checked_before_sign_in() -> None:
    secrets_store.clear_session()
    secrets_store.delete()
    fake = fake_with()
    for limit in (0, -3):
        with pytest.raises(InvalidInput) as info:
            await run(fake, limit=limit)
        assert info.value.text == errors.ASK_FOR_ONE_RESULT
    assert fake.calls == []


async def test_check_order_after_the_arguments(tmp_path: Path) -> None:
    broken = list_file(tmp_path, "nonsense\n")
    unknown_folder = list_file(tmp_path, "folder: Nope\n", "folder.txt")
    # not signed in comes before the list problem
    secrets_store.delete()
    with pytest.raises(NotSignedIn):
        await run(fake_with(), broken)
    secrets_store.save(CREDS)
    # list problem comes before offline
    fake = fake_with()
    fake.errors["connect"] = Offline("x")
    with pytest.raises(ExclusionListProblem):
        await run(fake, broken)
    assert fake.calls == []
    # offline comes before the ended sign-in
    fake = fake_with()
    fake.errors["connect"] = Offline("x")
    fake.me = None
    with pytest.raises(Offline):
        await run(fake, unknown_folder)
    # the ended sign-in comes before folders
    fake = fake_with()
    fake.me = None
    with pytest.raises(SignInInvalid):
        await run(fake, unknown_folder)
    assert "list_folders" not in [name for name, _ in fake.calls]
    secrets_store.save(CREDS)
    # folders last
    fake = fake_with()
    with pytest.raises(ExclusionListProblem):
        await run(fake, unknown_folder)
    assert "search_global_page" not in [name for name, _ in fake.calls]


# --- paging loop (tech spec 2.4) ---------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def ticker(self, seconds: float):  # type: ignore[no-untyped-def]
        def tick() -> None:
            self.now += seconds

        return tick


def dated(chat_id: int, msg_id: int, minutes: int) -> Hit:
    when = WHEN - datetime.timedelta(minutes=minutes)
    info = MessageInfo(msg_id, when, "Alice Test", "alice_t", f"budget {msg_id}")
    return Hit(chat_id, when, info)


def cur(n: int) -> SearchCursor:
    return SearchCursor(n, None, n)


def script(fake: FakeTelegram, *pages: tuple[Hit, ...], exhausted_last: bool = False) -> None:
    """Pages in order; page i is asked for with cursor i (the first with None)."""
    fake.global_pages = {}
    for i, hits in enumerate(pages):
        last = i == len(pages) - 1
        fake.global_pages[None if i == 0 else cur(i)] = GlobalPage(
            hits, cur(i + 1), exhausted_last and last
        )


async def test_excluded_hits_at_start_middle_and_end_of_pages_do_not_take_places(
    tmp_path: Path,
) -> None:
    fake = fake_with()
    script(
        fake,
        (hit(-5, 1), hit(-1, 2), hit(-5, 3)),
        (hit(-1, 4), hit(-5, 5), hit(-5, 6), hit(-1, 7)),
        (hit(-5, 8), hit(-1, 9)),
    )
    result = await run(fake, list_file(tmp_path, "-5\n"), limit=4)
    assert shown_ids(result) == [(-1, 2), (-1, 4), (-1, 7), (-1, 9)]
    # One page more: one result past the limit tells whether the last second is whole.
    assert len(page_calls(fake)) == 4


async def test_twenty_newest_excluded_and_five_older_shown_with_no_more_flag(
    tmp_path: Path,
) -> None:
    fake = fake_with()
    first = tuple(hit(-5, n) for n in range(100, 120)) + tuple(hit(-1, n) for n in range(2))
    script(fake, first, tuple(hit(-1, n) for n in range(2, 5)), exhausted_last=True)
    result = await run(fake, list_file(tmp_path, "-5\n"))
    assert shown_ids(result) == [(-1, n) for n in range(5)]
    assert result.more is False
    assert len(page_calls(fake)) == 2


async def test_a_short_page_does_not_end_the_search() -> None:
    fake = fake_with()
    script(fake, (hit(-1, 1),), (hit(-1, 2),), (hit(-1, 3),), exhausted_last=True)
    result = await run(fake)
    assert shown_ids(result) == [(-1, 1), (-1, 2), (-1, 3)]
    assert result.more is False
    assert len(page_calls(fake)) == 3


async def test_all_hits_excluded_gives_nothing_and_no_more_when_telegram_ends(
    tmp_path: Path,
) -> None:
    fake = fake_with()
    script(fake, (hit(-5, 1), hit(-5, 2)), (hit(-5, 3),), exhausted_last=True)
    result = await run(fake, list_file(tmp_path, "-5\n"))
    assert result.shown == ()
    assert result.more is False
    assert result.earliest_checked == WHEN


async def test_reaching_the_limit_sets_more_without_looking_at_later_hits() -> None:
    fake = fake_with()
    script(fake, (hit(-1, 1), hit(-1, 2), hit(-1, 3)), exhausted_last=True)
    result = await run(fake, limit=2)
    assert len(result.shown) == 2
    assert result.more is True


async def test_budget_reached_with_results_stops_and_sets_more() -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(6.0)
    script(fake, *[(hit(-1, n),) for n in range(10)])
    result = await run(fake, clock=clock)
    assert len(page_calls(fake)) == 3  # 6 s, 12 s, 18 s: checked before the fourth
    assert len(result.shown) == 3
    assert result.more is True


async def test_budget_reached_without_results_sets_more_and_gives_the_checked_date(
    tmp_path: Path,
) -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(20.0)
    script(fake, (dated(-5, 1, 3), dated(-5, 2, 9)), (dated(-5, 3, 12),))
    result = await run(fake, list_file(tmp_path, "-5\n"), clock=clock)
    assert len(page_calls(fake)) == 1  # the first page is always asked for, then 20 s > 15 s
    assert result.shown == ()
    assert result.more is True
    assert result.earliest_checked == WHEN - datetime.timedelta(minutes=9)


async def test_the_budget_starts_after_the_connection_steps() -> None:
    clock = Clock()

    class SlowConnect(FakeTelegram):
        async def get_me(self):  # type: ignore[no-untyped-def]
            clock.now += 100.0
            return await super().get_me()

    fake = SlowConnect()
    fake.dialogs = [OPEN_GROUP]
    fake.on_global_page = clock.ticker(1.0)
    script(fake, (hit(-1, 1),), (hit(-1, 2),), exhausted_last=True)
    result = await run(fake, clock=clock)
    assert len(result.shown) == 2
    assert result.more is False


async def test_flood_waits_are_not_counted_against_the_budget() -> None:
    clock = Clock()

    async def sleep(seconds: float) -> None:
        clock.now += seconds  # a real wait takes real time

    fake = fake_with()
    fake.on_global_page = clock.ticker(1.0)
    fake.sequences["search_global_page"] = [errors.FloodWait(40), None, None]
    script(fake, (hit(-1, 1),), (hit(-1, 2),), (hit(-1, 3),), exhausted_last=True)
    waiter = FloodWaiter(sleep, lambda _text: None)
    result = await run(fake, clock=clock, waiter=waiter)
    assert len(result.shown) == 3
    assert result.more is False
    assert waiter.waited == 40


async def test_a_third_wait_gives_the_long_wait_error() -> None:
    fake = fake_with()
    script(fake, (hit(-1, 1),), (hit(-1, 2),), (hit(-1, 3),))
    fake.sequences["search_global_page"] = [errors.FloodWait(5)] * 3
    waiter = FloodWaiter(no_sleep, lambda _text: None)
    with pytest.raises(LongWait) as info:
        await run(fake, waiter=waiter)
    assert errors.message_for(info.value) == errors.wait_long("5 seconds")


async def test_a_wait_over_60_seconds_gives_the_long_wait_error() -> None:
    fake = fake_with()
    script(fake, (hit(-1, 1),))
    fake.errors["search_global_page"] = errors.FloodWait(61)
    with pytest.raises(LongWait) as info:
        await run(fake)
    assert errors.message_for(info.value) == errors.wait_long("2 minutes")


async def test_page_cap_stops_at_30_pages_and_sets_more() -> None:
    fake = fake_with()
    script(fake, *[(hit(-1, n),) for n in range(100)])
    result = await run(fake, limit=50)
    assert len(page_calls(fake)) == service.MAX_PAGES == 30
    assert len(result.shown) == 30
    assert result.more is True


async def test_a_page_of_only_seen_hits_ends_the_search() -> None:
    fake = fake_with()
    same = (hit(-1, 1), hit(-1, 2))
    script(fake, *[same for _ in range(40)])  # a different cursor each time, same hits
    result = await run(fake)
    assert shown_ids(result) == [(-1, 1), (-1, 2)]
    assert len(page_calls(fake)) == 2
    assert result.more is False


async def test_an_unchanged_cursor_ends_the_search() -> None:
    fake = fake_with()
    fake.global_pages[None] = GlobalPage((hit(-1, 1),), cur(1), False)
    fake.global_pages[cur(1)] = GlobalPage((hit(-1, 2),), cur(1), False)
    result = await run(fake)
    assert shown_ids(result) == [(-1, 1), (-1, 2)]
    assert len(page_calls(fake)) == 2


async def test_an_empty_page_ends_the_search() -> None:
    fake = fake_with()
    fake.global_pages[None] = GlobalPage((hit(-1, 1),), cur(1), False)
    fake.global_pages[cur(1)] = GlobalPage((), cur(2), False)
    fake.global_pages[cur(2)] = GlobalPage((hit(-1, 9),), cur(3), False)
    result = await run(fake)
    assert shown_ids(result) == [(-1, 1)]
    assert len(page_calls(fake)) == 2
    assert result.more is False


async def test_a_page_wholly_older_than_since_ends_the_search() -> None:
    fake = fake_with()
    since = WHEN - datetime.timedelta(minutes=10)
    script(fake, (dated(-1, 1, 2), dated(-1, 2, 30)), (dated(-1, 3, 40),), (dated(-1, 4, 5),))
    result = await run(fake, since=since)
    assert shown_ids(result) == [(-1, 1)]
    assert len(page_calls(fake)) == 2
    assert result.more is False


# --- continue point and `before` (tech spec 2.5) ----------------------------------------


def moment(minutes: int) -> str:
    return formatting.moment_text(WHEN - datetime.timedelta(minutes=minutes))


async def test_the_next_part_repeats_no_shown_result_even_if_telegram_ignores_before() -> None:
    hits = tuple(dated(-1, n, n) for n in range(1, 7))  # newest first, a minute apart
    first = fake_with()
    script(first, hits, exhausted_last=True)
    part_one = await run(first, limit=3)
    assert part_one.more is True
    text = formatting.search_all_text(part_one)
    assert text.endswith(errors.more_results_before(moment(3)))
    second = fake_with()
    script(second, hits, exhausted_last=True)  # Telegram sends everything again
    part_two = await run(second, limit=3, before=moment(3))
    assert shown_ids(part_two) == [(-1, 4), (-1, 5), (-1, 6)]
    assert not set(shown_ids(part_one)) & set(shown_ids(part_two))


async def test_before_is_a_hint_for_telegram_in_utc_and_a_local_filter() -> None:
    fake = fake_with()
    script(fake, (dated(-1, 1, 1),), exhausted_last=True)
    await run(fake, before=moment(0))
    max_date = page_calls(fake)[0][3]
    assert max_date == WHEN
    assert max_date.utcoffset() == datetime.timedelta(0)


async def test_hits_at_or_after_before_are_skipped_not_checked() -> None:
    fake = fake_with()
    script(fake, (dated(-1, 1, 1), dated(-1, 2, 5)), exhausted_last=True)
    result = await run(fake, before=moment(3))
    assert shown_ids(result) == [(-1, 2)]
    assert result.earliest_checked == WHEN - datetime.timedelta(minutes=5)


async def test_nothing_checked_continues_from_before() -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(20.0)
    script(fake, (dated(-1, 1, 1),), (dated(-1, 2, 2),))
    result = await run(fake, clock=clock, before=moment(5))
    assert result.more is True
    assert result.continue_before == WHEN - datetime.timedelta(minutes=5)
    assert result.earliest_checked is None


async def test_a_dropped_excluded_hit_may_set_the_date_but_nothing_else_from_it(
    tmp_path: Path,
) -> None:
    clock = Clock()
    fake = fake_with()
    fake.on_global_page = clock.ticker(20.0)
    script(fake, (dated(-5, 1, 7),), (dated(-5, 2, 9),))
    result = await run(fake, list_file(tmp_path, "-5\n"), clock=clock)
    text = formatting.search_all_text(result)
    assert text == errors.no_messages_found_in_time(moment(7))
    assert "Secret" not in text
    assert "-5" not in text
    assert "budget" not in text


async def test_an_invalid_before_is_checked_after_the_arguments_and_before_sign_in() -> None:
    secrets_store.delete()
    fake = fake_with()
    with pytest.raises(InvalidInput) as info:
        await run(fake, before="yesterday")
    assert info.value.text == errors.BAD_BEFORE
    assert fake.calls == []
    with pytest.raises(InvalidInput) as info:
        await run(fake, words="", before="yesterday")
    assert info.value.text == errors.GIVE_A_WORD


def test_parse_moment_reads_a_date_as_local_midnight_and_a_time_as_given() -> None:
    assert service.parse_moment("2026-11-18") == datetime.datetime(2026, 11, 18).astimezone()
    assert (
        service.parse_moment(" 2026-11-18 19:42:07 ")
        == datetime.datetime(2026, 11, 18, 19, 42, 7).astimezone()
    )
    for bad in ("", "tomorrow", "2026-13-45"):
        with pytest.raises(InvalidInput):
            service.parse_moment(bad)


# --- chat type, period and limits text (spec 003 slice 3) -------------------------------

PERSON = ChatInfo(8, ChatKind.PERSON, "Test Person", None, False)
SUPER = ChatInfo(-1001000000003, ChatKind.SUPERGROUP, "Test Super", None, False)
SAVED = ChatInfo(9, ChatKind.SAVED_MESSAGES, "Test Me", None, False)
KIND_DIALOGS = (OPEN_GROUP, SUPER, CHANNEL, BOT, PERSON, SAVED)
KIND_HITS = tuple(dated(c.chat_id, i, i) for i, c in enumerate(KIND_DIALOGS, start=1))


@pytest.mark.parametrize(
    ("chat_type", "flag", "chats"),
    [
        ("people", "people", {BOT.chat_id, PERSON.chat_id, SAVED.chat_id}),
        ("groups", "groups", {OPEN_GROUP.chat_id, SUPER.chat_id}),
        ("channels", "channels", {CHANNEL.chat_id}),
    ],
)
async def test_chat_type_sends_the_flag_and_keeps_only_that_kind(
    chat_type: str, flag: str, chats: set[int]
) -> None:
    fake = fake_with(dialogs=KIND_DIALOGS)
    script(fake, KIND_HITS, exhausted_last=True)
    result = await run(fake, chat_type=chat_type)
    assert page_calls(fake)[0][1] == flag
    assert {chat for chat, _ in shown_ids(result)} == chats


async def test_a_hit_of_the_wrong_kind_is_dropped_even_when_the_flag_was_sent() -> None:
    fake = fake_with(dialogs=KIND_DIALOGS)
    script(fake, (dated(CHANNEL.chat_id, 1, 1), dated(-1, 2, 2)), exhausted_last=True)
    result = await run(fake, chat_type="groups")
    assert page_calls(fake)[0][1] == "groups"
    assert shown_ids(result) == [(-1, 2)]
    # checked: the dropped newer hit does not move the continue date past the shown one
    assert result.earliest_checked == WHEN - datetime.timedelta(minutes=2)


async def test_no_chat_type_sends_no_flag_and_keeps_all_kinds() -> None:
    fake = fake_with(dialogs=KIND_DIALOGS)
    script(fake, KIND_HITS, exhausted_last=True)
    result = await run(fake)
    assert page_calls(fake)[0][1] is None
    assert len(result.shown) == len(KIND_DIALOGS)


@pytest.mark.parametrize("bad", ["People", "person", "", " groups", "all"])
async def test_a_chat_type_must_match_exactly(bad: str) -> None:
    fake = fake_with()
    with pytest.raises(InvalidInput) as info:
        await run(fake, chat_type=bad)
    assert info.value.text == "The type of chat must be people, groups or channels."
    assert fake.calls == []


async def test_since_is_a_hint_one_second_early_and_a_local_filter() -> None:
    fake = fake_with()
    since = WHEN - datetime.timedelta(minutes=3)
    script(fake, (dated(-1, 1, 1), dated(-1, 2, 3), dated(-1, 3, 4)), exhausted_last=True)
    result = await run(fake, since=since)
    assert page_calls(fake)[0][2] == since - datetime.timedelta(seconds=1)
    assert shown_ids(result) == [(-1, 1), (-1, 2)]


async def test_since_hours_and_since_text_are_read_like_read_messages() -> None:
    fake = fake_with()
    script(fake, (dated(-1, 1, 1),), exhausted_last=True)
    await run(fake, since_hours=2)
    sent = page_calls(fake)[0][2]
    assert isinstance(sent, datetime.datetime)
    assert sent.utcoffset() == datetime.timedelta(0)
    fake = fake_with()
    script(fake, (dated(-1, 1, 1),), exhausted_last=True)
    await run(fake, since_text="2026-11-20 14:00:00+00:00")
    assert page_calls(fake)[0][2] == datetime.datetime(
        2026, 11, 20, 13, 59, 59, tzinfo=datetime.UTC
    )


async def test_both_period_arguments_and_a_bad_since_are_refused_before_sign_in() -> None:
    secrets_store.delete()
    fake = fake_with()
    with pytest.raises(InvalidInput) as info:
        await run(fake, since_hours=2, since_text="2026-11-20")
    assert info.value.text == errors.BOTH_PERIOD_ARGUMENTS
    with pytest.raises(InvalidInput) as info:
        await run(fake, since_text="last tuesday")
    assert info.value.text == errors.bad_since("last tuesday")
    assert fake.calls == []


async def test_period_and_before_together_give_the_window() -> None:
    fake = fake_with()
    script(
        fake,
        (dated(-1, 1, 1), dated(-1, 2, 3), dated(-1, 3, 5), dated(-1, 4, 9)),
        exhausted_last=True,
    )
    since = WHEN - datetime.timedelta(minutes=6)
    result = await run(fake, since=since, before=moment(2))
    assert shown_ids(result) == [(-1, 2), (-1, 3)]
    args = page_calls(fake)[0]
    assert args[2] == since - datetime.timedelta(seconds=1)
    assert args[3] == WHEN - datetime.timedelta(minutes=2)


async def test_check_order_words_limit_chat_type_period_before_then_sign_in() -> None:
    secrets_store.delete()
    fake = fake_with()
    bad = {"chat_type": "x", "since_text": "nope", "before": "nope"}
    with pytest.raises(InvalidInput) as info:
        await run(fake, words="", limit=0, **bad)
    assert info.value.text == errors.GIVE_A_WORD
    with pytest.raises(InvalidInput) as info:
        await run(fake, limit=0, **bad)
    assert info.value.text == errors.ASK_FOR_ONE_RESULT
    with pytest.raises(InvalidInput) as info:
        await run(fake, **bad)
    assert info.value.text == errors.BAD_CHAT_TYPE
    with pytest.raises(InvalidInput) as info:
        await run(fake, since_text="nope", before="nope")
    assert info.value.text == errors.bad_since("nope")
    with pytest.raises(InvalidInput) as info:
        await run(fake, before="nope")
    assert info.value.text == errors.BAD_BEFORE
    with pytest.raises(NotSignedIn):
        await run(fake)
    assert fake.calls == []


@pytest.mark.parametrize(
    "limits",
    [
        {"since_hours": 5},
        {"since_text": "2026-11-20"},
        {"chat_type": "groups"},
        {"before": "2026-11-21 10:00:00"},
    ],
)
async def test_no_match_with_a_limit_says_with_these_limits(limits: dict[str, object]) -> None:
    fake = fake_with()
    result = await run(fake, **limits)  # type: ignore[arg-type]
    assert formatting.search_all_text(result) == (
        'No messages in your chats contain "budget" with these limits.'
    )


async def test_no_match_without_a_limit_keeps_the_plain_text() -> None:
    result = await run(fake_with())
    assert formatting.search_all_text(result) == 'No messages in your chats contain "budget".'


async def test_an_extreme_since_and_before_give_the_date_texts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extreme = "9999-12-31T23:59:59+00:00"
    monkeypatch.setenv("TZ", "Etc/GMT-14")
    tzset()
    try:
        with pytest.raises(InvalidInput) as since_info:
            await run(fake_with(), since_text=extreme)
        with pytest.raises(InvalidInput) as before_info:
            await run(fake_with(), before=extreme)
    finally:
        monkeypatch.undo()
        tzset()
    assert since_info.value.text == (
        f'Could not read the date "{extreme}". Use a date and time such as 2026-11-20 14:05.'
    )
    assert before_info.value.text == 'The time in "before" must look like 2026-11-18 19:42:07.'
