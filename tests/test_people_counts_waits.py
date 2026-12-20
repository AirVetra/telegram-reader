"""Telegram's waits in a people count (spec 027, functional 2.2, 2.3 and 2.6): a third wait or a
long wait after a counted message answers the counts so far, with the new closing line; with
nothing counted it is today's wait text; the call log says "ok" for counts and "error" without.

@spec: 027-long-count-waits

Synthetic names only. Fake Telegram, injected `sleep`, no network. Fixed now: 18 December 2026,
12:00, in the Mac's time zone (the tests set UTC).
"""

import datetime
from pathlib import Path
from typing import Any

import pytest
from call_log_world import FIXED, line, read_log
from call_log_world import call as tool_call
from default_access_world import lists
from fakes import FakeTelegram
from people_world import ANNA, BORIS, CLARA, FRIENDS, FRIENDS_NUMBER, logged_server, world
from telethon import errors as telethon_errors
from telethon.tl import types
from test_people_acceptance import _StubClient, _text
from test_poll_voters import big_poll, crowd, voters_of
from test_read_messages import (
    signed_in,  # noqa: F401 - autouse fixture
    utc_zone,  # noqa: F401 - autouse fixture
)
from test_read_period import DAY, long_day, scene
from test_read_period import read as read_period
from test_reader_history_requests import REQUEST_KINDS

from tg_reader import errors, formatting, service
from tg_reader.call_log import CallLog
from tg_reader.errors import FloodWait, LongWait
from tg_reader.server import build_server
from tg_reader.telegram.models import ActivityItem, ChatInfo, ChatKind, PollOptionFacts
from tg_reader.telegram.reader import TelethonReader
from tg_reader.waits import FloodWaiter

NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
NEWEST = datetime.datetime(2026, 12, 18, 11, 57, tzinfo=datetime.UTC)
CLIENT = ChatInfo(4, ChatKind.PERSON, "Ivan Client", None, False)
LIMIT_LINE = "The period holds more messages than one request counts; the counts start at"


def item(
    number: int, who: ChatInfo = ANNA, *, total: int = 12_000, **kwargs: object
) -> ActivityItem:
    """Message `number` of `total`: one every 3 minutes, the newest at 11:57 on 18 Dec 2026."""
    return ActivityItem(
        number,
        NEWEST - datetime.timedelta(minutes=3 * (total - number)),
        sender_source=who,
        sender_name=who.name,
        sender_username=who.username,
        **kwargs,  # type: ignore[arg-type]
    )


def friends(*changed: ActivityItem, total: int = 12_000) -> FakeTelegram:
    """ "Friends" with `total` messages of Anna Test; `changed` replace those of the same number."""
    by_number = {number: item(number, total=total) for number in range(1, total + 1)}
    by_number.update({c.id: c for c in changed})
    fake = FakeTelegram()
    fake.dialogs = [FRIENDS, ANNA, BORIS]
    fake.activity[FRIENDS.chat_id] = sorted(by_number.values(), key=lambda i: -i.id)
    return fake


def waits_after(seconds: int, *pages: int) -> list[FloodWait | None]:
    """The outcomes of the page calls: Telegram asks to wait after each given page. A wait is
    answered by the repeat of the next page, which is the next outcome (None, a success)."""
    out: list[FloodWait | None] = []
    done = 0
    for page in pages:
        out += [None] * (page - done)
        out += [FloodWait(seconds), None]
        done = page + 1
    return out


async def people(
    fake: FakeTelegram, *, days: int = 90, sleeps: list[float] | None = None
) -> service.PeopleResult:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return await service.people_counts(
        FRIENDS.chat_id,
        days,
        None,
        None,
        20,
        lambda _creds: fake,
        FloodWaiter(sleep, lambda _text: None),
        now=NOW,
        sleep=sleep,
    )


async def answer(fake: FakeTelegram, *, days: int = 90) -> str:
    return formatting.people_counts_text(await people(fake, days=days))


async def wait_text(fake: FakeTelegram) -> str:
    with pytest.raises(LongWait) as caught:
        await people(fake)
    return errors.mcp_message_for(caught.value)


def pages(fake: FakeTelegram) -> int:
    return sum(1 for name, _ in fake.calls if name == "activity_page")


async def test_third_wait_answers_the_counts_so_far() -> None:
    fake = friends()
    fake.sequences["activity_page"] = waits_after(10, 20, 40, 60)
    lines = (await answer(fake)).splitlines()
    assert lines[1] == (
        'People in "Friends" (-1001000000001), 2026-12-06 00:00:00 to 2026-12-18 12:00: '
        "6000 messages counted."
    )
    assert lines[-1] == (
        "Telegram asked the reader to wait 10 seconds, so the counts start at "
        "2026-12-06 00:00:00. After the wait, ask for a period that ends there to count the rest."
    )


async def test_a_long_wait_answers_the_counts_so_far() -> None:
    fake = friends()
    fake.sequences["activity_page"] = waits_after(300, 20)
    lines = (await answer(fake)).splitlines()
    assert lines[1] == (
        'People in "Friends" (-1001000000001), 2026-12-14 08:00:00 to 2026-12-18 12:00: '
        "2000 messages counted."
    )
    assert lines[-1] == (
        "Telegram asked the reader to wait 5 minutes, so the counts start at "
        "2026-12-14 08:00:00. After the wait, ask for a period that ends there to count the rest."
    )


async def test_a_long_wait_on_the_first_page_gives_the_wait_text() -> None:
    fake = friends()
    fake.sequences["activity_page"] = [FloodWait(300)]
    assert await wait_text(fake) == (
        "Telegram asks to wait 5 minutes before the next request. Try again after that."
    )


async def test_three_waits_before_anything_is_counted_give_the_wait_text() -> None:
    fake = friends()
    fake.sequences["list_dialogs"] = [FloodWait(10)]
    fake.sequences["activity_page"] = [FloodWait(10), FloodWait(10)]
    assert await wait_text(fake) == (
        "Telegram asks to wait 10 seconds before the next request. Try again after that."
    )


async def test_short_waits_that_are_waited_out_change_nothing() -> None:
    plain = await answer(friends())
    fake = friends()
    fake.sequences["activity_page"] = [None, FloodWait(30), None, None, FloodWait(10)]
    sleeps: list[float] = []
    assert formatting.people_counts_text(await people(fake, sleeps=sleeps)) == plain
    assert 30 in sleeps
    assert 10 in sleeps


async def test_replies_to_pages_not_read_are_not_counted() -> None:
    # The 40th page (newest first) holds numbers 8,001 to 8,100, the 70th 5,001 to 5,100.
    reply = item(8_050, BORIS, reply_to=5_050)
    fake = friends(reply)
    fake.sequences["activity_page"] = waits_after(10, 20, 40, 60)
    text = await answer(fake)
    assert "Boris Test: 1 | 1 | 0 | 0 | 0" in text.splitlines()
    assert "Replies to messages that were not counted: 1." in text.splitlines()


async def test_the_10000_limit_is_kept_after_two_waits() -> None:
    fake = friends()
    fake.sequences["activity_page"] = waits_after(10, 20, 40)
    text = await answer(fake, days=30)
    lines = text.splitlines()
    assert lines[1].endswith(": 10000 messages counted.")
    assert lines[-1].startswith(LIMIT_LINE)
    assert "Telegram asked the reader" not in text


async def test_the_closing_line_names_a_wait_of_an_hour_and_more() -> None:
    fake = friends()
    fake.sequences["activity_page"] = waits_after(3720, 20)
    last = (await answer(fake)).splitlines()[-1]
    assert last.startswith(
        "Telegram asked the reader to wait 1 hour 2 minutes, so the counts start at"
    )


async def test_a_wait_stop_has_no_limit_line_and_one_closing_line() -> None:
    fake = friends()
    fake.sequences["activity_page"] = waits_after(10, 20, 40, 60)
    text = await answer(fake)
    assert LIMIT_LINE not in text
    assert text.count("Telegram asked the reader to wait") == 1


async def test_no_request_is_sent_after_the_stop() -> None:
    fake = friends()
    fake.sequences["activity_page"] = waits_after(10, 20, 40, 60)
    await people(fake)
    assert pages(fake) == 63  # 60 pages and the three asks that met a wait; none after


def call_log_world(tmp_path: Path, fake: FakeTelegram) -> tuple[object, Path]:
    async def sleep(_: float) -> None:
        return None

    folder = tmp_path / "log"
    server = build_server(
        lambda _creds: fake,
        sleep,
        lists(tmp_path, excluded=str(CLIENT.chat_id)),
        lambda: 0.0,
        call_log=CallLog(folder, lambda: FIXED, actions=("people_counts",)),
        now=lambda: FIXED,
    )
    return server, folder


def first_page_of_four(fake_items: int = 450) -> FakeTelegram:
    """Four people on the newest page of "Friends", older pages of Anna."""
    now = datetime.datetime.now(datetime.UTC)
    senders = {
        fake_items: ANNA,
        fake_items - 1: BORIS,
        fake_items - 2: CLARA,
        fake_items - 3: CLIENT,
    }
    items = [
        ActivityItem(
            n,
            now - datetime.timedelta(minutes=fake_items - n + 1),
            sender_source=senders.get(n, ANNA),
            sender_name=senders.get(n, ANNA).name,
        )
        for n in range(1, fake_items + 1)
    ]
    fake = world(*items)
    fake.dialogs.append(CLIENT)
    return fake


async def test_the_call_log_says_ok_with_the_rows_of_a_wait_stop(tmp_path: Path) -> None:
    fake = first_page_of_four()
    fake.sequences["activity_page"] = waits_after(10, 1, 2, 3)
    server, folder = call_log_world(tmp_path, fake)
    failed, text = await tool_call(server, "people_counts", chat=int(FRIENDS_NUMBER))  # type: ignore[arg-type]
    assert not failed
    assert text.splitlines()[-1].startswith("Telegram asked the reader to wait 10 seconds")
    assert read_log(folder) == [line("people_counts", FRIENDS_NUMBER, 4, "ok")]


async def test_the_call_log_says_error_for_the_wait_text(tmp_path: Path) -> None:
    fake = first_page_of_four()
    fake.sequences["activity_page"] = [FloodWait(300)]
    server, folder = call_log_world(tmp_path, fake)
    failed, text = await tool_call(server, "people_counts", chat=int(FRIENDS_NUMBER))  # type: ignore[arg-type]
    assert failed
    assert text == "Telegram asks to wait 5 minutes before the next request. Try again after that."
    assert read_log(folder) == [line("people_counts", FRIENDS_NUMBER, 0, "error")]


WAIT_TEXT = "Telegram asks to wait 10 seconds before the next request. Try again after that."


async def test_a_wait_gets_no_second_pause_before_the_repeated_page() -> None:
    """Functional 2.4: 4,950 messages are 50 pages; one wait after the 35th page."""
    fake = friends(total=4_950)
    fake.sequences["activity_page"] = waits_after(10, 35)
    sleeps: list[float] = []
    result = await people(fake, sleeps=sleeps)
    assert [s for s in sleeps if s != 10] == [0.5] * 20
    assert sleeps.count(10) == 1
    assert "4950 messages counted." in formatting.people_counts_text(result).splitlines()[1]


async def test_without_waits_the_pause_is_20_times_half_a_second() -> None:
    """Functional 2.4: 4,950 messages are 49 full pages and one of 50; Telegram never waits."""
    sleeps: list[float] = []
    result = await people(friends(total=4_950), sleeps=sleeps)
    assert sleeps == [0.5] * 20  # before the 31st to the 50th page
    assert "4950 messages counted." in formatting.people_counts_text(result).splitlines()[1]


async def test_reading_a_period_keeps_the_wait_text_on_a_third_wait(tmp_path: Path) -> None:
    """Functional 2.5: the first chunk is read, then three waits: no part, the wait text."""
    fake = scene(*long_day())
    fake.sequences["messages_after"] = [None] + [FloodWait(10)] * 3
    server, _ = logged_server(fake, tmp_path)
    failed, text = await read_period(server, **DAY)
    assert failed
    assert text == WAIT_TEXT
    assert sum(1 for name, _ in fake.calls if name == "messages_after") == 4


async def test_poll_voters_keep_the_wait_text_on_a_third_wait(tmp_path: Path) -> None:
    fake = world()
    big_poll(fake, crowd(620), (PollOptionFacts(b"\x00", "Pizza", 620),))
    fake.sequences["poll_votes_page"] = [None] + [FloodWait(10)] * 3
    server, _ = logged_server(fake, tmp_path)
    failed, text = await voters_of(server, 20)
    assert failed
    assert text == WAIT_TEXT


class _WaitingStub(_StubClient):
    """The stub of spec 026, whose 2nd to 4th history requests are met with a 10-second wait."""

    async def __call__(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        if len(self.requests) in (1, 2, 3):
            self.requests.append(request)
            raise telethon_errors.FloodWaitError(request=request, capture=10)
        return await super().__call__(request, *args, **kwargs)


async def test_a_wait_stop_sends_only_the_request_kinds_of_spec_026(tmp_path: Path) -> None:
    """Functional 2.8: through the real reader, a count that stops on a third wait sends
    history requests only; the stub saw no request after the third wait."""
    client = _WaitingStub([_text(n) for n in range(250, 0, -1)])
    fake = world()
    reader = TelethonReader(client)
    reader._peers[FRIENDS.chat_id] = types.InputPeerChannel(1000000001, 1)  # type: ignore[attr-defined]
    fake.activity_page = reader.activity_page  # type: ignore[method-assign]
    server, _ = call_log_world(tmp_path, fake)  # a fixed clock: the 2-minute limit stays out
    failed, text = await tool_call(server, "people_counts", chat=int(FRIENDS_NUMBER))  # type: ignore[arg-type]
    assert not failed
    assert "Telegram asked the reader to wait 10 seconds" in text.splitlines()[-1]
    assert {type(r).__name__ for r in client.requests} == set(REQUEST_KINDS)
    assert len(client.requests) == 4  # one page read, three asks met by a wait; none after
