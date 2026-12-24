"""Service of `unanswered_chats` (spec 019, tech spec 2.3, 4.1)."""

import datetime
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import tzset
from fakes import FakeTelegram, unread_chat

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.errors import InvalidInput
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def utc_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    tzset()
    yield
    monkeypatch.undo()
    tzset()


def ago(**kw: float) -> datetime.datetime:
    return NOW - datetime.timedelta(**kw)


def person(chat_id: int, name: str = "Anna Test", **kw: object) -> ChatInfo:
    kw.setdefault("last", ago(hours=1))
    kw.setdefault("last_out", False)
    return unread_chat(chat_id, ChatKind.PERSON, name, **kw)  # type: ignore[arg-type]


async def no_sleep(_: float) -> None:
    return None


async def run(
    chats: list[ChatInfo], limit: int = 20, fake: FakeTelegram | None = None
) -> service.UnansweredResult:
    secrets_store.save(CREDS)
    fake = fake or FakeTelegram()
    fake.dialogs = chats
    return await service.unanswered_chats(
        limit, lambda _c: fake, FloodWaiter(no_sleep), None, None, now=NOW
    )


def ids(result: service.UnansweredResult) -> list[int]:
    return [c.chat_id for c in result.chats]


async def test_chat_with_no_messages_not_listed() -> None:
    # A last message of unknown author (`last_out` None) is not listed, even with a date.
    result = await run([person(1, last_out=None), person(2, last=None, last_out=None), person(3)])
    assert ids(result) == [3]


async def test_signup_notice_not_listed() -> None:
    result = await run([person(1, last_signup=True), person(2)])
    assert ids(result) == [2]


async def test_telegram_service_account_not_listed() -> None:
    result = await run([person(service.TELEGRAM_SERVICE_USER, "Telegram"), person(2)])
    assert ids(result) == [2]


async def test_limit_above_100_gives_100() -> None:
    chats = [person(i, last=ago(minutes=i)) for i in range(1, 121)]
    result = await run(chats, limit=150)
    assert len(result.chats) == 100
    assert result.more == 20


async def test_newest_first_ties_by_chat_number() -> None:
    same = ago(hours=2)
    result = await run([person(9, last=same), person(3, last=same), person(5, last=ago(hours=1))])
    assert ids(result) == [5, 3, 9]


async def test_owner_last_and_deleted_and_other_kinds_not_listed() -> None:
    chats = [
        person(1, last_out=True),
        person(2, deleted=True),
        unread_chat(3, ChatKind.BOT, "Bot Test", last=ago(hours=1), last_out=False),
        unread_chat(4, ChatKind.GROUP, "Family Group", last=ago(hours=1), last_out=False),
        person(5),
    ]
    assert ids(await run(chats)) == [5]


async def test_now_is_given_once() -> None:
    assert (await run([person(1)])).now == NOW


async def test_bad_limit_checked_before_connecting() -> None:
    fake = FakeTelegram()
    with pytest.raises(InvalidInput) as raised:
        await run([person(1)], limit=0, fake=fake)
    assert raised.value.text == errors.ASK_FOR_ONE_CHAT
    assert fake.calls == []


def test_validate_cuts_at_100(tmp_path: Path) -> None:
    assert service.validate_unanswered(150).limit == 100


async def run_with(
    chats: list[ChatInfo], fake: FakeTelegram | None = None, **limits: object
) -> service.UnansweredResult:
    secrets_store.save(CREDS)
    fake = fake or FakeTelegram()
    fake.dialogs = chats
    return await service.unanswered_chats(
        20,
        lambda _c: fake,
        FloodWaiter(no_sleep),
        None,
        None,
        now=NOW,
        **limits,  # type: ignore[arg-type]
    )


async def test_period_includes_start() -> None:
    chats = [person(1, last=ago(hours=24)), person(2, last=ago(hours=24, seconds=1))]
    assert ids(await run_with(chats, since_hours=24)) == [1]


async def test_waiting_limit_includes_boundary() -> None:
    chats = [person(1, last=ago(hours=48)), person(2, last=ago(hours=48, seconds=-1))]
    assert ids(await run_with(chats, min_waiting_hours=48)) == [1]


async def test_waiting_limit_alone_gives_limits_text() -> None:
    result = await run_with([person(1, last=ago(hours=2))], min_waiting_hours=48)
    assert result.chats == ()
    assert result.limited is True
    assert formatting.unanswered_chats_text(result) == errors.NO_UNANSWERED_WITH_LIMITS


async def test_limited_for_each_input_alone_and_not_without() -> None:
    chat = [person(1)]
    assert (await run_with(chat)).limited is False
    assert (await run_with(chat, since_hours=5)).limited is True
    assert (await run_with(chat, since="2026-01-01")).limited is True
    assert (await run_with(chat, min_waiting_hours=1)).limited is True


async def test_period_and_waiting_limit_together_use_the_same_date() -> None:
    chats = [person(1, last=ago(hours=6)), person(2, last=ago(days=3))]
    result = await run_with(chats, since_hours=24, min_waiting_hours=48)
    assert result.chats == ()


async def test_naive_since_is_the_local_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    tzset()
    # 20:00 in Tokyo is 11:00 UTC.
    chats = [person(1, last=ago(minutes=30)), person(2, last=ago(hours=1, minutes=30))]
    assert ids(await run_with(chats, since="2026-12-18 20:00")) == [1]


async def test_bad_hours_checked_before_connecting() -> None:
    fake = FakeTelegram()
    for limits, text in [
        ({"since_hours": 0}, errors.BAD_HOURS),
        ({"since_hours": 8761}, errors.BAD_HOURS),
        ({"min_waiting_hours": 0}, errors.BAD_HOURS),
        ({"min_waiting_hours": 8761}, errors.BAD_HOURS),
        ({"since_hours": 5, "since": "2026-12-01"}, errors.BOTH_PERIOD_ARGUMENTS),
        ({"since": "not a date"}, errors.bad_since("not a date")),
    ]:
        with pytest.raises(InvalidInput) as raised:
            await run_with([person(1)], fake=fake, **limits)
        assert raised.value.text == text
    assert fake.calls == []


async def test_validator_order() -> None:
    # `limit` first, then both period inputs, then the hours ranges, `since` parsed last.
    def text_of(**kw: object) -> str:
        with pytest.raises(InvalidInput) as raised:
            service.validate_unanswered(**kw)  # type: ignore[arg-type]
        return raised.value.text

    assert (
        text_of(limit=0, since_hours=0, since="x", min_waiting_hours=0) == errors.ASK_FOR_ONE_CHAT
    )
    assert text_of(limit=1, since_hours=0, since="x") == errors.BOTH_PERIOD_ARGUMENTS
    assert text_of(limit=1, since_hours=0, min_waiting_hours=0) == errors.BAD_HOURS
    assert text_of(limit=1, since="x", min_waiting_hours=0) == errors.BAD_HOURS
    assert text_of(limit=1, since="x", min_waiting_hours=1) == errors.bad_since("x")
