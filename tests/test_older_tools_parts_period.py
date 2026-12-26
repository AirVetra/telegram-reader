"""The same moving period in the older tools that answer in parts: the second part is asked
one minute later, the way the last line of the first part says. Synthetic names only."""

import datetime
import re
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import tzset
from default_access_world import CREDS, lists
from fakes import FakeTelegram, unread_chat

from tg_reader import catchup, digest, formatting, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatInfo, ChatKind, GlobalPage, Hit, MessageInfo
from tg_reader.waits import FloodWaiter

NOW = datetime.datetime(2026, 12, 18, 12, 0, 0, 500_000, tzinfo=datetime.UTC)
LATER = NOW + datetime.timedelta(minutes=1)
GROUP = ChatInfo(-1001000000061, ChatKind.SUPERGROUP, "Chess Club Test", None, False)
FIXED = re.compile(r'since "?([0-9][0-9T:.+-]+[0-9])"?')
OLD = "oldest deposit"


def message(number: int, ago: datetime.timedelta, text: str = "new deposit") -> MessageInfo:
    return MessageInfo(number, NOW - ago, "Anna Test", None, text)


def three(period: datetime.timedelta) -> list[MessageInfo]:
    """Newest first; the oldest is half a minute inside `period`."""
    return [
        message(3, datetime.timedelta(minutes=1)),
        message(2, datetime.timedelta(minutes=2)),
        message(1, period - datetime.timedelta(seconds=30), OLD),
    ]


def world(chats: list[ChatInfo], messages: dict[int, list[MessageInfo]]) -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = chats
    fake.messages = messages
    return fake


async def _no_sleep(_: float) -> None:
    return None


def connect(fake: FakeTelegram, tmp_path: Path) -> tuple[object, FloodWaiter, Path]:
    return lambda _creds: fake, FloodWaiter(_no_sleep, lambda *_: None), lists(tmp_path)


@pytest.fixture
def moment(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime.datetime], None]:
    """Sets "now" for the tools that take no clock."""
    real = service.parse_period
    now = [NOW]

    def at(hours: int | None, since: str | None, _now: object = None) -> datetime.datetime | None:
        return real(hours, since, now[0])

    monkeypatch.setattr(service, "parse_period", at)
    monkeypatch.setattr(digest, "parse_period", at)
    return lambda value: now.__setitem__(0, value)


def period_of(text: str) -> dict[str, object]:
    """What a reader of the answer gives for the period of the next part."""
    found = FIXED.search(text)
    return {"since": found[1]} if found else {"since_hours": 1}


async def test_read_messages(moment: Callable[..., None], tmp_path: Path) -> None:
    fake = world([GROUP], {GROUP.chat_id: three(datetime.timedelta(hours=1))})

    async def part(before: int | None, **given: object) -> str:
        result = await service.read_messages(
            GROUP.chat_id, 2, before, given.get("since_hours"), given.get("since"),  # type: ignore[arg-type]
            *connect(fake, tmp_path),  # type: ignore[arg-type]
        )  # fmt: skip
        return formatting.read_messages_answer(result).text

    first = await part(None, since_hours=1)
    assert "ask for messages before 2" in first
    moment(LATER)
    second = await part(2, **period_of(first))
    assert OLD in second


@pytest.mark.parametrize("window", [0, 1])
async def test_search_chat(window: int, tmp_path: Path) -> None:
    fake = world([GROUP], {GROUP.chat_id: three(datetime.timedelta(hours=1))})

    async def part(now: datetime.datetime, **inputs: object) -> str:
        factory, waiter, path = connect(fake, tmp_path)
        result = await service.search_chat(
            GROUP.chat_id,
            "deposit",
            2,
            factory,
            waiter,
            path,
            now=now,  # type: ignore[arg-type]
            messages_before=window,
            **inputs,  # type: ignore[arg-type]
        )
        return formatting.search_chat_answer(result).text

    first = await part(NOW, since_hours=1)
    before = re.search(r"results before ([0-9-]+ [0-9:]+)", first)
    assert before, first
    assert OLD not in first.split("results before")[1]
    second = await part(LATER, before=before[1], **period_of(first))
    assert OLD in second


async def test_search_all_chats(moment: Callable[..., None], tmp_path: Path) -> None:
    found = three(datetime.timedelta(hours=1))
    fake = world([GROUP], {GROUP.chat_id: found})
    hits = tuple(Hit(GROUP.chat_id, m.date, m) for m in found)
    fake.global_pages = {None: GlobalPage(hits, None, True)}

    async def part(**inputs: object) -> str:
        factory, waiter, path = connect(fake, tmp_path)
        result = await service.search_all_chats("deposit", 2, factory, waiter, path, **inputs)  # type: ignore[arg-type]
        return formatting.search_all_answer(result).text

    first = await part(since_hours=1)
    before = re.search(r"results before ([0-9-]+ [0-9:]+)", first)
    assert before, first
    moment(LATER)
    second = await part(before=before[1], **period_of(first))
    assert OLD in second


@pytest.mark.parametrize("inputs", [{"days": 1}, {}, {"days": 366}])
async def test_read_period(inputs: dict[str, int], tmp_path: Path) -> None:
    """Oldest first: a short part ends inside the minute that passes before the next one."""
    days = inputs.get("days", 7)
    period = datetime.timedelta(days=days)
    texts = [
        message(3, datetime.timedelta(hours=1)),
        message(2, period - datetime.timedelta(seconds=40), OLD),
        message(1, period - datetime.timedelta(seconds=20)),
    ]
    texts[1:] = [
        message(2, period - datetime.timedelta(seconds=20), OLD),
        message(1, period - datetime.timedelta(seconds=40)),
    ]
    fake = world([GROUP], {GROUP.chat_id: texts})

    async def part(now: datetime.datetime, after: int | None, **given: object) -> str:
        factory, waiter, path = connect(fake, tmp_path)
        result = await service.read_period(
            GROUP.chat_id,
            given.get("days"),
            given.get("since"),
            given.get("until"),
            after,  # type: ignore[arg-type]
            factory,
            waiter,
            lambda _message: 1,
            3,
            path,
            now=now,  # type: ignore[arg-type]
        )
        return formatting.period_answer(result).text

    first = await part(NOW, None, **inputs)
    assert "after message 1" in first
    fixed = dict(re.findall(r'(since|until) "([^"]+)"', first)) or inputs
    second = await part(LATER, 1, **fixed)
    assert OLD in second


@pytest.mark.parametrize("given", [{"since": "2026-12-18"}, {"until": "2026-12-18T11:00:00+00:00"}])
async def test_read_period_with_a_fixed_start_says_nothing_more(
    given: dict[str, str], tmp_path: Path
) -> None:
    hours = datetime.timedelta(hours=1)
    fake = world([GROUP], {GROUP.chat_id: [message(2, 2 * hours), message(1, 3 * hours)]})
    factory, waiter, path = connect(fake, tmp_path)
    result = await service.read_period(
        GROUP.chat_id, None, given.get("since"), given.get("until"), None,
        factory, waiter, lambda _message: 1, 3, path, now=NOW,  # type: ignore[arg-type]
    )  # fmt: skip
    text = formatting.period_answer(result).text
    assert text.endswith("ask for the next part after message 1.")


# --- the two that already give a fixed start -------------------------------------------------


async def test_folder_digest_already_keeps_the_period(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(digest, "MAX_DIGEST_READS", 1)
    chats = [
        unread_chat(number, ChatKind.GROUP, f"Group {number} Test", last=NOW)
        for number in (-62, -61)
    ]
    fake = world(chats, {-61: [message(1, datetime.timedelta(minutes=59, seconds=30), OLD)]})
    fake.messages[-62] = [message(1, datetime.timedelta(minutes=1))]
    fake.folders = [FolderRule("Family", groups=True)]

    async def part(now: datetime.datetime, after: int | None, **inputs: object) -> str:
        factory, waiter, path = connect(fake, tmp_path)
        result = await digest.folder_digest(
            "Family", inputs.get("since_hours"), inputs.get("since"), 5, after,  # type: ignore[arg-type]
            factory, waiter, path, now=now,  # type: ignore[arg-type]
        )  # fmt: skip
        return digest.folder_digest_answer(result).text

    first = await part(NOW, None, since_hours=1)
    assert "after_chat -62 and since " in first
    second = await part(LATER, -62, **period_of(first))
    assert OLD in second


async def test_unread_chats_with_per_chat_already_keeps_the_period(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(catchup, "MAX_CATCHUP_READS", 1)
    chats = [
        unread_chat(-61, ChatKind.GROUP, "Group 61 Test", count=1, last=NOW),
        unread_chat(-62, ChatKind.GROUP, "Group 62 Test", count=1, last=NOW),
    ]
    fake = world(chats, {-61: [message(1, datetime.timedelta(minutes=59, seconds=30), OLD)]})
    fake.messages[-62] = [message(1, datetime.timedelta(minutes=1))]

    async def part(now: datetime.datetime, numbers: list[int] | None, **inputs: object) -> str:
        factory, waiter, path = connect(fake, tmp_path)
        result = await catchup.unread_messages(
            5, None, inputs.get("since_hours"), inputs.get("since"),  # type: ignore[arg-type]
            factory, waiter, path, now=now, chats=numbers,  # type: ignore[arg-type]
        )  # fmt: skip
        return catchup.unread_messages_answer(result).text

    first = await part(NOW, [-62, -61], since_hours=1)
    assert "since " in first and "chats [-61]" in first, first
    second = await part(LATER, [-61], **period_of(first))
    assert OLD in second


async def _period_part(
    fake: FakeTelegram,
    tmp_path: Path,
    now: datetime.datetime,
    after: int | None,
    given: dict[str, object],
) -> str:
    factory, waiter, path = connect(fake, tmp_path)
    result = await service.read_period(
        GROUP.chat_id, given.get("days"), given.get("since"), given.get("until"), after,  # type: ignore[arg-type]
        factory, waiter, lambda _message: 1, 3, path, now=now,  # type: ignore[arg-type]
    )  # fmt: skip
    return formatting.period_answer(result).text


@pytest.mark.parametrize("days", [365, 366])
@pytest.mark.parametrize("delay", [datetime.timedelta(minutes=1), datetime.timedelta(days=3)])
async def test_a_year_long_period_keeps_its_newest_second_and_is_not_refused_later(
    days: int, delay: datetime.timedelta, tmp_path: Path
) -> None:
    newest = MessageInfo(2, NOW.replace(microsecond=0), "Anna Test", None, OLD)
    older = message(1, datetime.timedelta(days=days - 1))
    fake = world([GROUP], {GROUP.chat_id: [newest, older]})
    first = await _period_part(fake, tmp_path, NOW, None, {"days": days})
    assert "after message 1" in first
    fixed = dict(re.findall(r'(since|until) "([^"]+)"', first))
    assert set(fixed) == {"since", "until"}, first
    second = await _period_part(fake, tmp_path, NOW + delay, 1, fixed)
    assert OLD in second


# --- the printed `before` in the hour that the clocks repeat ---------------------------------


@pytest.fixture
def berlin(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    if not hasattr(time, "tzset"):
        pytest.skip("the time zone cannot be set")
    monkeypatch.setenv("TZ", "Europe/Berlin")
    tzset()
    yield
    monkeypatch.undo()
    tzset()


@pytest.mark.parametrize(
    ("hour", "offset"),
    [(0, ""), (1, "+01:00")],  # 02:xx summer time, then 02:xx winter time
)
@pytest.mark.parametrize("window", [0, 1])
async def test_search_chat_before_in_the_repeated_hour(
    berlin: None, hour: int, offset: str, window: int, tmp_path: Path
) -> None:
    found = [
        MessageInfo(
            number,
            datetime.datetime(2026, 10, 25, hour, number * 10, tzinfo=datetime.UTC),
            "Anna Test",
            None,
            OLD if number == 1 else "new deposit",
        )
        for number in (3, 2, 1)
    ]
    fake = world([GROUP], {GROUP.chat_id: found})

    async def part(**inputs: object) -> str:
        factory, waiter, path = connect(fake, tmp_path)
        result = await service.search_chat(
            GROUP.chat_id, "deposit", 2, factory, waiter, path,  # type: ignore[arg-type]
            messages_before=window, **inputs,  # type: ignore[arg-type]
        )  # fmt: skip
        return formatting.search_chat_answer(result).text

    first = await part()
    before = re.search(r"results before (.+)\.$", first)
    assert before, first
    assert before[1] == f"2026-10-25 02:20:00{offset}"
    assert OLD in await part(before=before[1])
