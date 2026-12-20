"""Service and formatting of the unread overview (spec 006, tech spec 2.3, 2.5, 2.6)."""

import datetime
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, formatting, names, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import (
    ExclusionListProblem,
    FloodWait,
    InvalidInput,
    LongWait,
    SignInInvalid,
    TgError,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, NotifyDefaults, UnreadState
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.UTC)
NONE_MUTED = NotifyDefaults(False, False, False)


@pytest.fixture(autouse=True)
def utc_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def at(*args: int) -> datetime.datetime:
    return datetime.datetime(*args, tzinfo=datetime.UTC)


def chat(
    chat_id: int,
    kind: ChatKind = ChatKind.PERSON,
    name: str = "Chat",
    *,
    count: int = 1,
    mentions: int = 0,
    marked: bool = False,
    last: datetime.datetime | None = None,
    mute: bool | None = None,
    archived: bool = False,
    username: str | None = None,
    state: bool = True,
) -> ChatInfo:
    unread = UnreadState(count, mentions, marked, last, mute) if state else None
    return ChatInfo(chat_id, kind, name, username, archived, unread=unread)


async def no_sleep(_: float) -> None:
    return None


async def run(
    chats: list[ChatInfo],
    limit: int = 20,
    path: Path | None = None,
    folders: list[FolderRule] | None = None,
    **kw: object,
) -> service.UnreadResult:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = chats
    fake.folders = folders or []
    return await service.unread_chats(
        limit,
        lambda _c: fake,
        FloodWaiter(no_sleep),
        path,
        None,
        now=NOW,
        **kw,  # type: ignore[arg-type]
    )


def ids(result: service.UnreadResult) -> list[int]:
    return [c.chat_id for c in result.chats]


# --- validate_unread ---------------------------------------------------------


def check(
    limit: int = 20,
    chat_type: str | None = None,
    hours: int | None = None,
    since: str | None = None,
) -> service.UnreadQuery:
    return service.validate_unread(limit, chat_type, hours, since, NOW)


def text_of_error(**kw: object) -> str:
    with pytest.raises(InvalidInput) as info:
        check(**kw)  # type: ignore[arg-type]
    return info.value.text


def test_validate_limit_below_one() -> None:
    assert text_of_error(limit=0) == "Ask for at least 1 chat."


def test_validate_bad_chat_type() -> None:
    assert text_of_error(chat_type="bots") == "The type of chat must be people, groups or channels."


def test_validate_both_period_arguments() -> None:
    assert (
        text_of_error(hours=2, since="2026-11-27") == "Give either since_hours or since, not both."
    )


@pytest.mark.parametrize("hours", [0, -1, 8761])
def test_validate_hours_out_of_range(hours: int) -> None:
    assert text_of_error(hours=hours) == "The number of hours must be from 1 to 8,760."


@pytest.mark.parametrize("hours", [1, 8760])
def test_validate_hours_at_the_edges_are_fine(hours: int) -> None:
    assert check(hours=hours).start == NOW - datetime.timedelta(hours=hours)


def test_validate_unreadable_since() -> None:
    assert text_of_error(since="yesterday") == (
        'Could not read the date "yesterday". Use a date and time such as 2026-11-20 14:05.'
    )


def test_validate_order_when_everything_is_wrong() -> None:
    kw: dict[str, object] = {
        "limit": 0,
        "chat_type": "bots",
        "hours": 0,
        "since": "x",
    }
    assert text_of_error(**kw) == errors.ASK_FOR_ONE_CHAT
    del kw["limit"]
    assert text_of_error(**kw) == errors.BAD_CHAT_TYPE
    del kw["chat_type"]
    assert text_of_error(**kw) == errors.BOTH_PERIOD_ARGUMENTS
    del kw["since"]
    assert text_of_error(**kw) == errors.BAD_HOURS
    assert text_of_error(since="x") == errors.bad_since("x")


def test_validate_caps_the_limit_and_keeps_defaults() -> None:
    query = check(limit=150)
    assert (query.limit, query.kinds, query.start) == (100, None, None)


def test_validate_future_start_is_not_an_error() -> None:
    assert check(since="2999-01-01").start is not None


def test_validate_date_alone_is_local_midnight() -> None:
    assert check(since="2026-11-27").start == at(2026, 11, 27, 0, 0)


# --- unread_chats ------------------------------------------------------------


async def test_rule_count_zero_and_not_marked_is_left_out() -> None:
    result = await run([chat(1, count=0), chat(2, count=0, marked=True), chat(3, count=4)])
    assert ids(result) == [2, 3]


async def test_rule_chat_without_state_is_left_out() -> None:
    result = await run([chat(1, state=False), chat(2)])
    assert ids(result) == [2]


async def test_rule_marked_with_count_is_listed_once() -> None:
    result = await run([chat(1, count=4, marked=True)])
    assert ids(result) == [1]


@pytest.mark.parametrize(
    ("chat_type", "expected"),
    [
        ("people", [1, 2, 3]),
        ("groups", [4, 5]),
        ("channels", [6]),
        (None, [1, 2, 3, 4, 5, 6]),
    ],
)
async def test_type_filter(chat_type: str | None, expected: list[int]) -> None:
    chats = [
        chat(1, ChatKind.PERSON),
        chat(2, ChatKind.BOT),
        chat(3, ChatKind.SAVED_MESSAGES),
        chat(4, ChatKind.GROUP),
        chat(5, ChatKind.SUPERGROUP),
        chat(6, ChatKind.CHANNEL),
    ]
    result = await run(chats, chat_type=chat_type)
    assert sorted(ids(result)) == expected


async def test_period_by_hours() -> None:
    chats = [
        chat(1, last=NOW - datetime.timedelta(hours=1)),
        chat(2, last=NOW - datetime.timedelta(days=3)),
    ]
    assert ids(await run(chats, since_hours=24)) == [1]


async def test_period_by_date_with_moment_at_the_start_counted() -> None:
    chats = [
        chat(1, last=at(2026, 11, 27, 8, 0)),
        chat(2, last=at(2026, 11, 26, 23, 0)),
        chat(3, last=at(2026, 11, 27, 0, 0)),
    ]
    assert ids(await run(chats, since="2026-11-27")) == [1, 3]


async def test_period_future_start_lists_nothing() -> None:
    result = await run([chat(1, last=NOW)], since="2999-01-01")
    assert (ids(result), result.more, result.limited) == ([], 0, True)


async def test_period_never_includes_a_chat_without_a_date() -> None:
    chats = [chat(1, marked=True, count=0, last=None), chat(2, last=NOW)]
    assert ids(await run(chats, since_hours=24)) == [2]
    assert ids(await run(chats)) == [2, 1]


async def test_sort_newest_first_none_last_ties_by_number() -> None:
    chats = [
        chat(9, last=None),
        chat(5, last=at(2026, 11, 20, 10, 0)),
        chat(3, last=at(2026, 11, 26, 10, 0)),
        chat(2, last=at(2026, 11, 26, 10, 0)),
        chat(-7, last=None),
    ]
    assert ids(await run(chats)) == [2, 3, 5, -7, 9]


async def test_limit_cut_and_more() -> None:
    chats = [chat(n, last=at(2026, 11, 1, 0, n)) for n in range(1, 26)]
    result = await run(chats)
    assert (len(result.chats), result.more) == (20, 5)
    assert result.chats[0].chat_id == 25


async def test_limit_21_chats_leave_one_more() -> None:
    result = await run([chat(n, last=at(2026, 11, 1, 0, n)) for n in range(1, 22)])
    assert (len(result.chats), result.more) == (20, 1)


async def test_limit_150_asked_gives_100_and_20_more() -> None:
    result = await run([chat(n, last=at(2026, 11, 1, 0, 0)) for n in range(1, 121)], limit=150)
    assert (len(result.chats), result.more) == (100, 20)


async def test_more_counts_only_chats_that_match_type_and_period() -> None:
    chats = [chat(n, ChatKind.GROUP, last=NOW) for n in range(1, 31)] + [
        chat(100 + n, ChatKind.CHANNEL, last=NOW) for n in range(3)
    ]
    result = await run(chats, chat_type="channels")
    assert (len(result.chats), result.more) == (3, 0)


async def test_access_exclusion_by_number_runs_before_the_cut_and_the_count(
    tmp_path: Path,
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("\n".join(str(n) for n in range(100, 130)) + "\n", encoding="utf-8")
    newest = [chat(n, last=at(2026, 11, 26, 0, 0)) for n in range(100, 130)]  # excluded
    others = [chat(n, last=at(2026, 11, 1, 0, 0)) for n in range(1, 23)]  # 22 left
    result = await run(newest + others, path=path)
    assert len(result.chats) == 20
    assert all(c.chat_id < 100 for c in result.chats)
    assert result.more == 2


async def test_access_exclusion_by_folder(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    chats = [chat(1, last=NOW), chat(2, last=NOW), chat(3, last=NOW)]
    folder = FolderRule("Work", included_ids=frozenset({1, 2}))
    result = await run(chats, limit=1, path=path, folders=[folder])
    assert (ids(result), result.more) == ([3], 0)


async def test_nothing_unread_is_empty_and_not_limited() -> None:
    result = await run([chat(1, count=0)])
    assert (ids(result), result.more, result.limited) == ([], 0, False)


@pytest.mark.parametrize(
    "kw", [{"chat_type": "people"}, {"since_hours": 5}, {"since": "2020-01-01"}]
)
async def test_limited_is_true_for_each_limit(kw: dict[str, object]) -> None:
    assert (await run([], **kw)).limited is True


async def test_bad_input_raises_before_any_connection() -> None:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    with pytest.raises(InvalidInput):
        await service.unread_chats(0, lambda _c: fake, FloodWaiter(no_sleep))
    assert fake.calls == []


# --- is_muted ----------------------------------------------------------------


_KINDS = {
    ChatKind.PERSON: "users",
    ChatKind.BOT: "users",
    ChatKind.SAVED_MESSAGES: "users",
    ChatKind.GROUP: "groups",
    ChatKind.SUPERGROUP: "groups",
    ChatKind.CHANNEL: "channels",
}


def only_muted(which: str) -> NotifyDefaults:
    return NotifyDefaults(**{k: k == which for k in ("users", "groups", "channels")})


@pytest.mark.parametrize("kind", list(_KINDS))
def test_own_setting_wins_over_every_default(kind: ChatKind) -> None:
    every = NotifyDefaults(True, True, True)
    assert service.is_muted(chat(1, kind, mute=True), NONE_MUTED) is True
    assert service.is_muted(chat(1, kind, mute=False), every) is False


@pytest.mark.parametrize(("kind", "which"), list(_KINDS.items()))
def test_unset_follows_the_default_of_its_own_type_only(kind: ChatKind, which: str) -> None:
    assert service.is_muted(chat(1, kind), only_muted(which)) is True
    for other in {"users", "groups", "channels"} - {which}:
        assert service.is_muted(chat(1, kind), only_muted(other)) is False
    assert service.is_muted(chat(1, kind), NONE_MUTED) is False


def test_is_muted_without_state_is_false() -> None:
    assert service.is_muted(chat(1, state=False), NotifyDefaults(True, True, True)) is False


# --- display_name -----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Line\nBreak", "Line Break"),
        ("Two  spaces   here", "Two spaces here"),
        ("a‮b", "ab"),
        ("  padded  ", "padded"),
        ("   ", ""),
        ("", ""),
        ("tab\there", "tabhere"),
        ("Bob\u00a0\u00a0unread 99\u00a0\u00a0muted", "Bob unread 99 muted"),
        ("a\u2003\u2003b", "a b"),
        ("a\u3000\u3000b", "a b"),
        ("a \u00a0\u2003 \u3000b", "a b"),
        ("\u00a0\u2003\u3000 ", ""),
    ],
)
def test_overview_name(raw: str, expected: str) -> None:
    # changed on purpose by spec 013: overview_name is now names.display_name
    assert names.display_name(raw) == expected


def test_clean_name_is_unchanged_for_double_spaces() -> None:
    assert formatting.clean_name("a  b") == "a  b"


# --- overview_line -----------------------------------------------------------


def test_line_full_in_order() -> None:
    line = formatting.overview_line(
        chat(
            -100,
            ChatKind.CHANNEL,
            "City News",
            count=0,
            marked=True,
            mentions=2,
            last=at(2026, 11, 25, 8, 0),
            mute=True,
            archived=True,
            username="citynews",
        ),
        NONE_MUTED,
    )
    assert line == (
        "-100  channel  City News  @citynews  marked unread  mentions 2"
        "  last 2026-11-25 08:00  muted  archived"
    )


def test_line_minimal_has_no_optional_parts() -> None:
    line = formatting.overview_line(
        chat(7, name="Anna", count=3, last=at(2026, 11, 26, 22, 3)), NONE_MUTED
    )
    assert line == "7  person  Anna  unread 3  last 2026-11-26 22:03"


def test_line_marked_with_count_shows_only_unread_count() -> None:
    line = formatting.overview_line(chat(7, count=4, marked=True, last=NOW), NONE_MUTED)
    assert "unread 4" in line
    assert "marked unread" not in line


def test_line_without_date_and_zero_mentions() -> None:
    line = formatting.overview_line(
        chat(7, count=0, marked=True, mentions=0, last=None), NONE_MUTED
    )
    assert line.endswith("marked unread  last (none)")
    assert "mentions" not in line
    assert "unread 0" not in line


def test_line_time_is_in_the_mac_time_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Etc/GMT-3")  # UTC+3
    time.tzset()
    line = formatting.overview_line(chat(7, last=at(2026, 11, 27, 9, 14)), NONE_MUTED)
    assert line.endswith("last 2026-11-27 12:14")


def test_line_whitespace_only_name_is_no_name_and_a_wide_space_name_has_no_double_gap() -> None:
    blank = formatting.overview_line(chat(2, name="\u00a0\u3000", last=NOW), NONE_MUTED)
    assert "  (no name)  " in blank
    fake = formatting.overview_line(
        chat(3, name="Bob\u00a0\u00a0unread 99\u00a0\u00a0muted", last=NOW), NONE_MUTED
    )
    assert fake.split(formatting.SEPARATOR)[2] == "Bob unread 99 muted"


def test_line_username_with_wide_spaces_is_collapsed_and_a_blank_one_is_left_out() -> None:
    spaced = formatting.overview_line(chat(4, last=NOW, username="a\u00a0\u00a0b"), NONE_MUTED)
    assert "@a b" in spaced.split(formatting.SEPARATOR)
    blank = formatting.overview_line(chat(5, last=NOW, username="\u3000\u00a0"), NONE_MUTED)
    assert not any(part.startswith("@") for part in blank.split(formatting.SEPARATOR))


def test_line_saved_messages_and_empty_name() -> None:
    saved = formatting.overview_line(chat(1, ChatKind.SAVED_MESSAGES, "Me", last=NOW), NONE_MUTED)
    assert saved.startswith("1  saved messages  Saved Messages  ")
    assert "  (no name)  " in formatting.overview_line(chat(2, name="  \n ", last=NOW), NONE_MUTED)


def test_line_name_with_break_and_spaces_stays_one_line() -> None:
    line = formatting.overview_line(chat(2, name=" A \n  B ", last=NOW, username="x"), NONE_MUTED)
    assert "\n" not in line
    assert "  A B  @x  " in line


# --- unread_chats_text -------------------------------------------------------


def test_text_empty_without_header() -> None:
    plain = formatting.unread_chats_text(service.UnreadResult((), 0, False))
    limited = formatting.unread_chats_text(service.UnreadResult((), 0, True))
    assert plain == "No chats have unread messages."
    assert limited == "No chats have unread messages with these limits."


def test_text_header_lines_and_closing_joined_by_single_breaks() -> None:
    chats = (chat(1, name="A", last=NOW), chat(2, name="B", last=NOW))
    text = formatting.unread_chats_text(service.UnreadResult(chats, 1, False))
    assert text.split("\n") == [
        formatting.HEADER,
        "1  person  A  unread 1  last 2026-11-27 12:00",
        "2  person  B  unread 1  last 2026-11-27 12:00",
        "1 more chats have unread messages; "
        "ask for more chats, one type of chat or a shorter period.",
    ]


def test_text_without_more_has_no_closing_line() -> None:
    text = formatting.unread_chats_text(service.UnreadResult((chat(1, last=NOW),), 0, False))
    assert text.split("\n")[0] == formatting.HEADER
    assert len(text.split("\n")) == 2
    assert "more chats" not in text


def test_text_cap_cuts_at_a_whole_line_with_a_true_closing_number() -> None:
    chats = tuple(chat(n, name="N" * 2000, last=NOW) for n in range(1, 31))
    text = formatting.unread_chats_text(service.UnreadResult(chats, 5, False))
    lines = text.split("\n")
    shown = len(lines) - 2  # header and closing
    assert 0 < shown < 30
    assert len(text) <= formatting.MAX_ANSWER
    assert all(line.startswith(f"{i}  person  ") for i, line in enumerate(lines[1:-1], 1))
    assert lines[-1] == errors.more_unread_chats(5 + 30 - shown)


def test_text_cap_without_more_still_reports_the_dropped_lines() -> None:
    chats = tuple(chat(n, name="N" * 2000, last=NOW) for n in range(1, 31))
    text = formatting.unread_chats_text(service.UnreadResult(chats, 0, False))
    lines = text.split("\n")
    assert lines[-1] == errors.more_unread_chats(30 - (len(lines) - 2))


def test_text_100_lines_of_128_character_names_fit_without_a_cut() -> None:
    chats = tuple(
        chat(
            -1001234567890 - n,
            ChatKind.SUPERGROUP,
            "N" * 128,
            count=2**31,
            mentions=2**31,
            last=NOW,
            mute=True,
            archived=True,
            username="u" * 32,
        )
        for n in range(100)
    )
    text = formatting.unread_chats_text(service.UnreadResult(chats, 0, False))
    assert len(text.split("\n")) == 101
    assert len(text) < formatting.MAX_ANSWER


# --- defaults: order, waits, errors, call log --------------------------------


async def run_fake(
    fake: FakeTelegram, waiter: FloodWaiter | None = None, *, include_muted: bool = False
) -> service.UnreadResult:
    secrets_store.save(CREDS)
    return await service.unread_chats(
        20,
        lambda _c: fake,
        waiter or FloodWaiter(no_sleep),
        None,
        None,
        now=NOW,
        include_muted=include_muted,
    )


async def test_result_carries_the_defaults_and_the_line_shows_muted() -> None:
    fake = FakeTelegram()
    fake.notify_defaults_value = only_muted("channels")
    fake.dialogs = [
        chat(1, ChatKind.CHANNEL, last=NOW),
        chat(2, ChatKind.CHANNEL, mute=False, last=NOW),
        chat(3, ChatKind.GROUP, last=NOW),
    ]
    result = await run_fake(fake, include_muted=True)
    assert result.defaults == only_muted("channels")
    lines = formatting.unread_chats_text(result).splitlines()
    assert [line.endswith("muted") for line in lines[1:4]] == [True, False, False]


async def test_call_log_holds_only_the_allowed_calls_in_order() -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(1, last=NOW)]
    await run_fake(fake)
    names = [name for name, _ in fake.calls]
    assert set(names) <= {
        "connect",
        "get_me",
        "list_folders",
        "notify_defaults",
        "list_dialogs",
        "disconnect",
    }
    assert names.count("notify_defaults") == 1
    assert names.index("get_me") < names.index("notify_defaults") < names.index("disconnect")


async def test_a_short_wait_on_the_defaults_is_waited_out() -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(1, last=NOW)]
    fake.sequences["notify_defaults"] = [FloodWait(5), None]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    result = await run_fake(fake, FloodWaiter(sleep, lambda _t: None))
    assert slept == [5]
    assert ids(result) == [1]
    assert [n for n, _ in fake.calls].count("notify_defaults") == 2


async def test_the_wait_budget_is_shared_with_the_dialog_pass() -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(1, last=NOW)]
    fake.sequences["list_dialogs"] = [FloodWait(1), FloodWait(1)]
    fake.sequences["notify_defaults"] = [FloodWait(1)]
    with pytest.raises(LongWait):
        await run_fake(fake, FloodWaiter(no_sleep, lambda _t: None))


async def test_a_long_wait_on_the_defaults_gives_the_wait_text() -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(1, last=NOW)]
    fake.errors["notify_defaults"] = FloodWait(300)
    with pytest.raises(LongWait) as info:
        await run_fake(fake)
    assert "5 minutes" in errors.mcp_message_for(info.value)


async def test_another_error_on_the_defaults_gives_the_generic_text_and_no_list() -> None:
    fake = FakeTelegram()
    fake.dialogs = [chat(1, last=NOW)]
    fake.errors["notify_defaults"] = TgError("Boom")
    with pytest.raises(TgError) as info:
        await run_fake(fake)  # no result: nothing to list, no fallback to "not muted"
    assert errors.mcp_message_for(info.value) == errors.telegram_error("Boom")


async def test_not_signed_in_never_reaches_the_defaults() -> None:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.me = None
    with pytest.raises(SignInInvalid):
        await run_fake(fake)
    assert "notify_defaults" not in [n for n, _ in fake.calls]


async def test_a_broken_exclusion_list_never_reaches_the_defaults(tmp_path: Path) -> None:
    secrets_store.save(CREDS)
    broken = tmp_path / "excluded.txt"
    broken.write_text("folder: \n", encoding="utf-8")
    fake = FakeTelegram()
    with pytest.raises(ExclusionListProblem):
        await service.unread_chats(
            20, lambda _c: fake, FloodWaiter(no_sleep), broken, None, now=NOW
        )
    assert "notify_defaults" not in [n for n, _ in fake.calls]


# --- an extreme date must give the date text, not a raw error ----------------

_EXTREME = "9999-12-31T23:59:59+00:00"  # overflows when converted to a zone east of UTC
_EXTREME_TEXT = (
    f'Could not read the date "{_EXTREME}". Use a date and time such as 2026-11-20 14:05.'
)


async def test_unread_chats_extreme_since_gives_the_date_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "Etc/GMT-14")
    time.tzset()
    with pytest.raises(InvalidInput) as info:
        await run([chat(1, last=NOW)], since=_EXTREME)
    assert info.value.text == _EXTREME_TEXT


# --- spec 007: muted chats are left out by default ---------------------------

MUTED_LINE = "2 muted chats with unread messages were left out; ask to include muted chats."


def mixed() -> list[ChatInfo]:
    # All four are groups or channels: these tests are about muting, not about the order of types.
    return [
        chat(1, ChatKind.GROUP, last=at(2026, 11, 27, 9, 0)),
        chat(2, ChatKind.CHANNEL, mute=True, last=at(2026, 11, 27, 11, 0)),
        chat(3, ChatKind.CHANNEL, last=at(2026, 11, 27, 8, 0)),
        chat(4, ChatKind.GROUP, mute=True, last=at(2026, 11, 27, 10, 0)),
    ]


async def test_default_leaves_muted_chats_out_and_counts_them() -> None:
    result = await run(mixed())
    assert (ids(result), result.more, result.muted_left_out) == ([1, 3], 0, 2)


async def test_include_muted_lists_them_in_place_and_counts_none_left_out() -> None:
    result = await run(mixed(), include_muted=True)
    assert (ids(result), result.more, result.muted_left_out) == ([2, 4, 1, 3], 0, 0)


async def test_more_counts_only_chats_that_are_not_muted_by_default() -> None:
    chats = [chat(n, last=at(2026, 11, 20, 0, n)) for n in range(1, 4)]
    chats += [chat(n, mute=True, last=at(2026, 11, 27, 0, 0)) for n in range(10, 15)]
    result = await run(chats, limit=2)
    assert (ids(result), result.more, result.muted_left_out) == ([3, 2], 1, 5)
    included = await run(chats, limit=2, include_muted=True)
    assert (len(included.chats), included.more, included.muted_left_out) == (2, 6, 0)


async def test_muted_count_does_not_depend_on_the_limit() -> None:
    chats = [chat(1, last=NOW)] + [chat(n, mute=True, last=NOW) for n in range(10, 17)]
    result = await run(chats, limit=1)
    assert (ids(result), result.more, result.muted_left_out) == ([1], 0, 7)


async def test_muted_by_the_default_of_its_type_is_left_out() -> None:
    chats = [chat(1, ChatKind.CHANNEL, last=NOW), chat(2, ChatKind.CHANNEL, mute=False, last=NOW)]
    fake = FakeTelegram()
    fake.notify_defaults_value = only_muted("channels")
    fake.dialogs = chats
    result = await run_fake(fake)
    assert (ids(result), result.muted_left_out) == ([2], 1)


async def test_muted_count_follows_type_and_period() -> None:
    chats = [
        chat(1, ChatKind.GROUP, mute=True, last=NOW),
        chat(2, ChatKind.CHANNEL, mute=True, last=NOW),
        chat(3, ChatKind.CHANNEL, mute=True, last=NOW - datetime.timedelta(days=3)),
    ]
    by_type = await run(chats, chat_type="channels")
    assert (ids(by_type), by_type.muted_left_out) == ([], 2)
    by_period = await run(chats, since_hours=24)
    assert by_period.muted_left_out == 2


async def test_a_muted_chat_marked_unread_by_hand_is_counted() -> None:
    result = await run([chat(1, count=0, marked=True, mute=True)])
    assert (ids(result), result.muted_left_out) == ([], 1)


async def test_a_muted_chat_with_nothing_unread_is_not_counted() -> None:
    result = await run([chat(1, count=0, mute=True), chat(2, count=0, mute=True, state=True)])
    assert result.muted_left_out == 0


async def test_an_excluded_muted_chat_is_not_counted(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("1\n", encoding="utf-8")
    result = await run([chat(1, mute=True, last=NOW), chat(2, last=NOW)], path=path)
    assert (ids(result), result.muted_left_out) == ([2], 0)


async def test_an_excluded_muted_chat_in_a_folder_is_not_counted(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("folder: Work\n", encoding="utf-8")
    folder = FolderRule("Work", included_ids=frozenset({1}))
    result = await run(
        [chat(1, mute=True, last=NOW), chat(2, mute=True, last=NOW)], path=path, folders=[folder]
    )
    assert result.muted_left_out == 1


def test_validate_copies_include_muted_and_defaults_to_false() -> None:
    assert check().include_muted is False
    assert service.validate_unread(20, None, None, None, NOW, include_muted=True).include_muted


def test_muted_left_out_text_uses_chats_also_for_one() -> None:
    assert errors.muted_left_out(1) == (
        "1 muted chats with unread messages were left out; ask to include muted chats."
    )


def test_text_closing_lines_more_first_and_muted_last() -> None:
    chats = (chat(1, name="A", last=NOW),)
    text = formatting.unread_chats_text(service.UnreadResult(chats, 3, False, NONE_MUTED, 2))
    assert text.split("\n") == [
        formatting.HEADER,
        "1  person  A  unread 1  last 2026-11-27 12:00",
        errors.more_unread_chats(3),
        MUTED_LINE,
    ]


def test_text_muted_line_alone_when_nothing_more() -> None:
    chats = (chat(1, name="A", last=NOW),)
    text = formatting.unread_chats_text(service.UnreadResult(chats, 0, False, NONE_MUTED, 2))
    assert text.split("\n")[1:] == ["1  person  A  unread 1  last 2026-11-27 12:00", MUTED_LINE]


def test_text_no_muted_line_for_zero() -> None:
    chats = (chat(1, name="A", last=NOW),)
    text = formatting.unread_chats_text(service.UnreadResult(chats, 0, False, NONE_MUTED, 0))
    assert "left out" not in text


def test_text_nothing_left_without_a_limit() -> None:
    text = formatting.unread_chats_text(service.UnreadResult((), 0, False, NONE_MUTED, 3))
    assert text == (
        "No chats have unread messages.\n"
        "3 muted chats with unread messages were left out; ask to include muted chats."
    )


def test_text_nothing_left_with_a_limit() -> None:
    text = formatting.unread_chats_text(service.UnreadResult((), 0, True, NONE_MUTED, 3))
    assert text == (
        "No chats have unread messages with these limits.\n"
        "3 muted chats with unread messages were left out; ask to include muted chats."
    )


def test_text_cap_keeps_room_for_both_closing_lines() -> None:
    for size in range(1900, 2100, 3):
        chats = tuple(chat(n, name="N" * size, last=NOW) for n in range(1, 31))
        text = formatting.unread_chats_text(service.UnreadResult(chats, 5, False, NONE_MUTED, 12))
        lines = text.split("\n")
        shown = len(lines) - 3  # header and two closing lines
        assert len(text) <= formatting.MAX_ANSWER, size
        assert lines[-1] == errors.muted_left_out(12)
        assert lines[-2] == errors.more_unread_chats(5 + 30 - shown)
        assert 0 < shown < 30


# --- spec 008: one-to-one chats come first -----------------------------------


async def test_people_come_before_groups_and_channels_even_when_older() -> None:
    chats = [
        chat(1, ChatKind.CHANNEL, last=at(2026, 11, 27, 10, 0)),
        chat(2, ChatKind.PERSON, last=at(2026, 11, 27, 8, 0)),
        chat(3, ChatKind.SUPERGROUP, last=at(2026, 11, 27, 11, 0)),
    ]
    assert ids(await run(chats)) == [2, 3, 1]


async def test_newest_first_inside_each_part() -> None:
    chats = [
        chat(1, ChatKind.PERSON, last=at(2026, 11, 27, 1, 0)),
        chat(2, ChatKind.GROUP, last=at(2026, 11, 27, 5, 0)),
        chat(3, ChatKind.PERSON, last=at(2026, 11, 27, 3, 0)),
        chat(4, ChatKind.CHANNEL, last=at(2026, 11, 27, 6, 0)),
    ]
    assert ids(await run(chats)) == [3, 1, 4, 2]


async def test_no_date_comes_last_inside_its_own_part() -> None:
    chats = [
        chat(1, ChatKind.CHANNEL, last=at(2026, 11, 27, 6, 0)),
        chat(2, ChatKind.PERSON, marked=True, count=0, last=None),
        chat(3, ChatKind.PERSON, last=at(2026, 11, 20, 6, 0)),
        chat(4, ChatKind.GROUP, marked=True, count=0, last=None),
    ]
    assert ids(await run(chats)) == [3, 2, 1, 4]


async def test_saved_messages_is_with_people_and_the_bot_comes_after_it() -> None:
    chats = [
        chat(1, ChatKind.CHANNEL, last=at(2026, 11, 27, 11, 0)),
        chat(2, ChatKind.BOT, last=at(2026, 11, 27, 2, 0)),
        chat(3, ChatKind.SAVED_MESSAGES, marked=True, count=0, last=None),
        chat(4, ChatKind.GROUP, last=at(2026, 11, 27, 10, 0)),
    ]
    assert ids(await run(chats)) == [3, 2, 1, 4]


async def test_ties_in_a_part_go_by_chat_number() -> None:
    same = at(2026, 11, 27, 4, 0)
    chats = [
        chat(9, ChatKind.GROUP, last=same),
        chat(8, ChatKind.PERSON, last=same),
        chat(7, ChatKind.GROUP, last=same),
        chat(6, ChatKind.PERSON, last=same),
    ]
    assert ids(await run(chats)) == [6, 8, 7, 9]


async def test_people_first_keeps_the_numbers_of_the_closing_lines() -> None:
    chats = [
        chat(n, ChatKind.CHANNEL, last=NOW - datetime.timedelta(minutes=n)) for n in range(100, 125)
    ]
    chats += [chat(n, ChatKind.PERSON, last=at(2026, 11, 1, 0, n)) for n in range(1, 4)]
    chats += [chat(n, ChatKind.CHANNEL, mute=True, last=NOW) for n in range(200, 202)]
    result = await run(chats)
    assert ids(result)[:3] == [3, 2, 1]
    assert (len(result.chats), result.more, result.muted_left_out) == (20, 8, 2)


# --- spec 009: bots come after people and Saved Messages ---------------------


async def test_person_is_above_a_newer_bot() -> None:
    chats = [
        chat(1, ChatKind.BOT, last=at(2026, 11, 27, 11, 0)),
        chat(2, ChatKind.PERSON, last=at(2026, 11, 27, 1, 0)),
    ]
    assert ids(await run(chats)) == [2, 1]


async def test_saved_messages_is_above_a_newer_bot() -> None:
    chats = [
        chat(1, ChatKind.BOT, last=at(2026, 11, 27, 11, 0)),
        chat(2, ChatKind.SAVED_MESSAGES, count=0, marked=True, last=at(2026, 11, 20, 1, 0)),
    ]
    assert ids(await run(chats)) == [2, 1]


async def test_bot_is_above_a_newer_channel() -> None:
    chats = [
        chat(1, ChatKind.CHANNEL, last=at(2026, 11, 27, 11, 0)),
        chat(2, ChatKind.BOT, last=at(2026, 11, 27, 1, 0)),
    ]
    assert ids(await run(chats)) == [2, 1]


async def test_two_bots_newest_first() -> None:
    chats = [
        chat(1, ChatKind.BOT, last=at(2026, 11, 27, 1, 0)),
        chat(2, ChatKind.BOT, last=at(2026, 11, 27, 5, 0)),
    ]
    assert ids(await run(chats)) == [2, 1]


async def test_bot_with_no_message_is_last_among_bots() -> None:
    chats = [
        chat(1, ChatKind.BOT, marked=True, count=0, last=None),
        chat(2, ChatKind.BOT, last=at(2026, 11, 1, 1, 0)),
        chat(3, ChatKind.CHANNEL, last=at(2026, 11, 27, 5, 0)),
    ]
    assert ids(await run(chats)) == [2, 1, 3]


async def test_type_people_puts_a_person_above_a_newer_bot() -> None:
    chats = [
        chat(1, ChatKind.BOT, last=at(2026, 11, 27, 11, 0)),
        chat(2, ChatKind.PERSON, last=at(2026, 11, 27, 1, 0)),
    ]
    assert ids(await run(chats, chat_type="people")) == [2, 1]


async def test_bots_after_people_keep_the_numbers_of_the_closing_lines() -> None:
    chats = [
        chat(n, ChatKind.BOT, last=NOW - datetime.timedelta(minutes=n)) for n in range(100, 125)
    ]
    chats += [chat(n, ChatKind.PERSON, last=at(2026, 11, 1, 0, n)) for n in range(1, 4)]
    result = await run(chats)
    assert ids(result)[:3] == [3, 2, 1]
    assert (len(result.chats), result.more, result.muted_left_out) == (20, 8, 0)
