"""Service of `sent_chats` (spec 022, tech spec 2.3 steps 3 and 4, 4.1)."""

import datetime
import time
from collections.abc import Iterator

import pytest
from fakes import FakeTelegram, unread_chat

from tg_reader import errors, secrets_store, service
from tg_reader.errors import FloodWait, InvalidInput, LongWait, Offline, SessionEnded, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.service import ReadState
from tg_reader.telegram.models import ChatInfo, ChatKind, OutboxRead
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def utc_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def ago(**kw: float) -> datetime.datetime:
    return NOW - datetime.timedelta(**kw)


def person(chat_id: int, name: str = "Anna Test", **kw: object) -> ChatInfo:
    """A person whose last message (number 10) is the owner's and not read yet."""
    kw.setdefault("last", ago(hours=1))
    kw.setdefault("last_out", True)
    kw.setdefault("last_id", 10)
    kw.setdefault("outbox_read_max", 9)
    return unread_chat(chat_id, ChatKind.PERSON, name, **kw)  # type: ignore[arg-type]


async def no_sleep(_: float) -> None:
    return None


async def run(
    chats: list[ChatInfo], limit: int = 20, fake: FakeTelegram | None = None
) -> service.SentResult:
    secrets_store.save(CREDS)
    fake = fake or FakeTelegram()
    fake.dialogs = chats
    return await service.sent_chats(
        limit, lambda _c: fake, FloodWaiter(no_sleep), None, None, now=NOW
    )


def ids(result: service.SentResult) -> list[int]:
    return [line.chat.chat_id for line in result.lines]


async def test_chat_with_no_messages_not_listed() -> None:
    # A last message of unknown author (`last_out` None) is not listed, even with a date.
    result = await run([person(1, last_out=None), person(2, last=None, last_out=None), person(3)])
    assert ids(result) == [3]


async def test_other_sides_last_message_not_listed() -> None:
    assert ids(await run([person(1, last_out=False), person(2)])) == [2]


async def test_service_message_not_listed() -> None:
    assert ids(await run([person(1, last_service=True), person(2)])) == [2]


async def test_other_kinds_and_deleted_not_listed() -> None:
    chats = [
        unread_chat(1, ChatKind.BOT, "Bot Test", last=ago(hours=1), last_out=True, last_id=3,
                    outbox_read_max=3),
        unread_chat(-2, ChatKind.GROUP, "Family Group", last=ago(hours=1), last_out=True,
                    last_id=3, outbox_read_max=3),
        unread_chat(-3, ChatKind.CHANNEL, "Client Project X", last=ago(hours=1), last_out=True,
                    last_id=3, outbox_read_max=3),
        unread_chat(7, ChatKind.SAVED_MESSAGES, "Test User", last=ago(hours=1), last_out=True,
                    last_id=3, outbox_read_max=3),
        person(4, deleted=True),
        person(5),
    ]  # fmt: skip
    assert ids(await run(chats)) == [5]


async def test_no_unread_state_not_listed() -> None:
    chats = [ChatInfo(1, ChatKind.PERSON, "Anna Test", None, False), person(2)]
    assert ids(await run(chats)) == [2]


async def test_missing_date_number_or_marker_not_listed() -> None:
    chats = [person(1, last=None), person(2, last_id=None), person(3, outbox_read_max=None)]
    assert ids(await run([*chats, person(4)])) == [4]


async def test_message_equal_to_marker_is_read() -> None:
    result = await run([person(1, last_id=10, outbox_read_max=10)])
    assert [line.state for line in result.lines] == [ReadState.READ_NO_TIME]


async def test_read_states_below_and_above_marker() -> None:
    result = await run(
        [person(1, last_id=10, outbox_read_max=11, last=ago(hours=1)), person(2, last=ago(hours=2))]
    )
    assert [(line.chat.chat_id, line.state) for line in result.lines] == [
        (1, ReadState.READ_NO_TIME),
        (2, ReadState.NOT_READ),
    ]
    assert all(line.read_at is None for line in result.lines)


async def test_newest_first_ties_by_chat_number() -> None:
    same = ago(hours=2)
    result = await run([person(9, last=same), person(3, last=same), person(5, last=ago(hours=1))])
    assert ids(result) == [5, 3, 9]


async def test_more_counts_sent_chats_beyond_limit() -> None:
    chats = [person(i, last=ago(minutes=i)) for i in range(1, 31)]
    chats.append(person(99, last_out=False))  # not sent: not counted
    result = await run(chats)
    assert ids(result) == list(range(1, 21))
    assert result.more == 10


async def test_no_sent_chat_gives_empty_result() -> None:
    result = await run([person(1, last_out=False)])
    assert result.lines == ()
    assert result.more == 0
    assert result.limited is False


async def test_now_is_given_once() -> None:
    assert (await run([person(1)])).now == NOW


async def test_no_message_request_is_sent() -> None:
    fake = FakeTelegram()
    await run([person(1), person(2, last_id=5, outbox_read_max=5)], fake=fake)
    # Changed on purpose by spec 022 (slice 2): the read time request is allowed too. Old value:
    # {"connect", "get_me", "list_dialogs", "list_folders", "notify_defaults", "disconnect"}
    allowed = {
        "connect",
        "get_me",
        "list_dialogs",
        "list_folders",
        "notify_defaults",
        "disconnect",
        "outbox_read_date",
    }
    assert {name for name, _ in fake.calls} <= allowed


@pytest.mark.parametrize("limit", [0, 51, -1])
async def test_bad_limit_checked_before_connecting(limit: int) -> None:
    fake = FakeTelegram()
    with pytest.raises(InvalidInput) as raised:
        await run([person(1)], limit=limit, fake=fake)
    assert raised.value.text == errors.ASK_SENT_CHATS == "Ask for between 1 and 50 chats."
    assert fake.calls == []


@pytest.mark.parametrize("limit", [1, 50])
def test_validate_accepts_1_and_50(limit: int) -> None:
    assert service.validate_sent(limit) == service.SentQuery(limit)


# --- Read time requests (slice 2, tech spec 2.3 step 6) ----------------------------------


def read(chat_id: int, name: str = "Boris Test", **kw: object) -> ChatInfo:
    """A person whose last message (number 10) is the owner's and read."""
    kw.setdefault("outbox_read_max", 10)
    return person(chat_id, name, **kw)


def asked(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "outbox_read_date"]


READ_AT = datetime.datetime(2026, 12, 16, 9, 40, tzinfo=datetime.UTC)


async def test_read_time_given_shows_read_with_time() -> None:
    fake = FakeTelegram()
    fake.outbox_reads[1] = OutboxRead(READ_AT)
    result = await run([read(1, last_id=12, outbox_read_max=12)], fake=fake)
    assert [(line.state, line.read_at) for line in result.lines] == [(ReadState.READ, READ_AT)]
    assert asked(fake) == [(1, 12)]


async def test_no_time_given_shows_read_no_time() -> None:
    result = await run([read(1)])
    assert [(line.state, line.read_at) for line in result.lines] == [(ReadState.READ_NO_TIME, None)]


async def test_requests_only_for_chosen_chats() -> None:
    fake = FakeTelegram()
    chats = [read(i, last=ago(minutes=i)) for i in range(1, 22)]
    result = await run(chats, fake=fake)
    assert result.more == 1
    assert asked(fake) == [(i, 10) for i in range(1, 21)]


async def test_no_request_for_not_read_or_older_chat() -> None:
    fake = FakeTelegram()
    chats = [person(1), read(2, last=ago(days=8)), read(3, last=ago(days=2))]
    result = await run(chats, fake=fake)
    assert [line.state for line in result.lines] == [
        ReadState.NOT_READ,
        ReadState.READ_NO_TIME,
        ReadState.READ_NO_TIME,
    ]
    assert asked(fake) == [(3, 10)]


async def test_three_read_under_7_days_and_one_older_give_three_requests() -> None:
    fake = FakeTelegram()
    chats = [read(i, last=ago(days=i)) for i in (1, 2, 3)] + [read(4, last=ago(days=9))]
    await run(chats, fake=fake)
    assert asked(fake) == [(1, 10), (2, 10), (3, 10)]


async def test_seven_days_exactly_still_asks() -> None:
    fake = FakeTelegram()
    chats = [read(1, last=ago(days=7)), read(2, last=ago(days=7, seconds=1))]
    await run(chats, fake=fake)
    assert asked(fake) == [(1, 10)]


async def test_owner_block_stops_further_requests() -> None:
    fake = FakeTelegram()
    fake.outbox_reads[2] = OutboxRead(None, owner_blocked=True)
    fake.outbox_reads[3] = OutboxRead(READ_AT)
    chats = [read(i, last=ago(hours=i)) for i in (1, 2, 3, 4)] + [person(5, last=ago(hours=5))]
    result = await run(chats, fake=fake)
    assert asked(fake) == [(1, 10), (2, 10)]
    assert [line.state for line in result.lines] == [ReadState.READ_NO_TIME] * 4 + [
        ReadState.NOT_READ
    ]


async def test_exact_tg_error_gives_no_time_and_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeTelegram()
    fake.outbox_reads[1] = TgError("BadRequest")
    fake.outbox_reads[2] = OutboxRead(READ_AT)
    with caplog.at_level("WARNING"):
        result = await run([read(1, last=ago(hours=1)), read(2, last=ago(hours=2))], fake=fake)
    assert [line.state for line in result.lines] == [ReadState.READ_NO_TIME, ReadState.READ]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == ["read time request failed: BadRequest"]


async def test_short_wait_is_waited_and_list_complete() -> None:
    fake = FakeTelegram()
    fake.sequences["outbox_read_date"] = [FloodWait(30), None]
    fake.outbox_reads[1] = OutboxRead(READ_AT)
    result = await run([read(1)], fake=fake)
    assert [line.state for line in result.lines] == [ReadState.READ]
    assert asked(fake) == [(1, 10), (1, 10)]


async def test_long_wait_raises() -> None:
    fake = FakeTelegram()
    fake.errors["outbox_read_date"] = FloodWait(120)
    with pytest.raises(LongWait):
        await run([read(1)], fake=fake)


@pytest.mark.parametrize("error", [SessionEnded("SessionEnded"), Offline("ConnectionError")])
async def test_lost_sign_in_or_offline_ends_the_call(error: TgError) -> None:
    fake = FakeTelegram()
    fake.outbox_reads[1] = error
    with pytest.raises(type(error)):
        await run([read(1)], fake=fake)


# --- Period and "not read only" (slice 3, tech spec 2.3 steps 1 and 4) -------------------


async def run_with(
    chats: list[ChatInfo], fake: FakeTelegram | None = None, limit: int = 20, **limits: object
) -> service.SentResult:
    secrets_store.save(CREDS)
    fake = fake or FakeTelegram()
    fake.dialogs = chats
    return await service.sent_chats(
        limit,
        lambda _c: fake,
        FloodWaiter(no_sleep),
        None,
        None,
        now=NOW,
        **limits,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ({"limit": 0, "since_hours": 24, "since": "2026-12-01"}, errors.ASK_SENT_CHATS),
        ({"limit": 51, "since_hours": 0}, errors.ASK_SENT_CHATS),
        ({"since_hours": 0, "since": "not a date"}, errors.BOTH_PERIOD_ARGUMENTS),
        ({"since_hours": 0}, errors.BAD_HOURS),
        ({"since_hours": 8761}, errors.BAD_HOURS),
        ({"since": "not a date"}, errors.bad_since("not a date")),
    ],
)
def test_validate_sent_order(args: dict[str, object], text: str) -> None:
    args.setdefault("limit", 20)
    with pytest.raises(InvalidInput) as raised:
        service.validate_sent(now=NOW, **args)  # type: ignore[arg-type]
    assert raised.value.text == text


@pytest.mark.parametrize(
    "limits",
    [
        {"since_hours": 0},
        {"since_hours": 8761},
        {"since_hours": 24, "since": "2026-12-01"},
        {"since": "not a date"},
    ],
)
async def test_bad_hours_checked_before_connecting(limits: dict[str, object]) -> None:
    fake = FakeTelegram()
    with pytest.raises(InvalidInput):
        await run_with([person(1)], fake, **limits)
    assert fake.calls == []


@pytest.mark.parametrize("hours", [1, 8760])
def test_validate_accepts_1_and_8760_hours(hours: int) -> None:
    query = service.validate_sent(20, since_hours=hours, now=NOW)
    assert query.start == NOW - datetime.timedelta(hours=hours)


async def test_period_includes_start() -> None:
    chats = [person(1, last=ago(hours=24)), person(2, last=ago(hours=24, seconds=1))]
    assert ids(await run_with(chats, since_hours=24)) == [1]


async def test_since_date_without_offset_is_local_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")  # UTC+9, no daylight saving
    time.tzset()
    chats = [
        person(1, last=datetime.datetime(2026, 12, 18, 0, 30, tzinfo=datetime.UTC)),
        person(2, last=datetime.datetime(2026, 12, 17, 23, 30, tzinfo=datetime.UTC)),
    ]
    # 09:00 in Tokyo is 00:00 UTC: read as UTC, chat 1 would be left out too.
    assert ids(await run_with(chats, since="2026-12-18T09:00")) == [1]


@pytest.mark.parametrize(
    "limits",
    [{"since_hours": 24}, {"since": "2026-12-01"}, {"not_read_only": True}],
)
def test_limited_for_each_limit_alone(limits: dict[str, object]) -> None:
    assert service.validate_sent(20, now=NOW, **limits).limited  # type: ignore[arg-type]
    assert not service.validate_sent(20, now=NOW).limited


async def test_not_read_only_alone_gives_limits_text() -> None:
    result = await run_with([person(1, outbox_read_max=10)], not_read_only=True)
    assert result.lines == ()
    assert result.limited


async def test_not_read_only_keeps_not_read_and_sends_no_request() -> None:
    fake = FakeTelegram()
    chats = [person(1), person(2, "Boris Test", outbox_read_max=10)]
    result = await run_with(chats, fake, not_read_only=True)
    assert ids(result) == [1]
    assert [line.state for line in result.lines] == [ReadState.NOT_READ]
    assert asked(fake) == []


async def test_more_counts_only_not_read_chats() -> None:
    chats = [person(i, last=ago(hours=i)) for i in range(1, 4)]
    chats += [person(i, last=ago(hours=i), outbox_read_max=10) for i in range(4, 9)]
    result = await run_with(chats, limit=1, not_read_only=True)
    assert (ids(result), result.more) == ([1], 2)


async def test_period_and_not_read_only_together() -> None:
    chats = [
        person(1, last=ago(hours=3)),
        person(2, last=ago(days=2)),
        person(3, last=ago(hours=1), outbox_read_max=10),
    ]
    assert ids(await run_with(chats, since_hours=24, not_read_only=True)) == [1]
