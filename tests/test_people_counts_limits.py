"""The limits, the cost and the waits of `people_counts` (spec 026, functional 2.3): 10,000
counted messages, 2 minutes without Telegram's waits, the waits of today, the pause from the
31st request. The clock and `sleep` are injected, so nothing here takes real time.

Synthetic names only. Fake Telegram, temporary folders, no network.
"""

import datetime
from pathlib import Path

from call_log_world import ACTIONS, FIXED, call
from default_access_world import lists
from mcp.server.mcpserver import MCPServer
from people_world import ANNA, BORIS, FRIENDS_NUMBER, world

from tg_reader import service
from tg_reader.call_log import CallLog
from tg_reader.errors import FloodWait
from tg_reader.server import build_server
from tg_reader.telegram.models import ActivityItem

CLOSING = (
    "The period holds more messages than one request counts; the counts start at {at}. "
    "Ask for a shorter period to count the rest."
)
BASE = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(hours=1)


def messages(total: int, *, older: int = 0) -> list[ActivityItem]:
    """`total` messages, one second apart, ids 1 to `total`; then `older` 40 days back."""
    items = [
        ActivityItem(
            i,
            BASE - datetime.timedelta(seconds=total - i),
            sender_source=ANNA if i % 2 else BORIS,
            sender_name=(ANNA if i % 2 else BORIS).name,
        )
        for i in range(1, total + 1)
    ]
    items += [
        ActivityItem(
            -i, BASE - datetime.timedelta(days=40, seconds=i), sender_source=ANNA, sender_name="A"
        )
        for i in range(1, older + 1)
    ]
    return items


class Run:
    """One server over a fake with the given items. `sleep` is recorded and moves the clock by
    the time slept; `seconds_per_page` makes Telegram slow."""

    def __init__(
        self, tmp_path: Path, items: list[ActivityItem], *, seconds_per_page: float = 0.0
    ) -> None:
        self.fake = world(*items)
        self.sleeps: list[float] = []
        self._slept = 0.0

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self._slept += seconds

        self.server: MCPServer = build_server(
            lambda _creds: self.fake,
            sleep,
            lists(tmp_path),
            lambda: self._slept + seconds_per_page * self.pages(),
            call_log=CallLog(tmp_path / "log", lambda: FIXED, actions=ACTIONS),
            now=lambda: FIXED,
        )

    def pages(self) -> int:
        return sum(1 for name, _ in self.fake.calls if name == "activity_page")

    async def count(self, **args: object) -> tuple[bool, str]:
        return await call(self.server, "people_counts", chat=int(FRIENDS_NUMBER), **args)


def second(moment: datetime.datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


async def test_12000_messages_are_cut_at_10000(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(12_000))
    failed, text = await run.count()
    oldest = BASE - datetime.timedelta(seconds=12_000 - 2001)  # message 2001 is the 10,000th
    assert not failed
    first = text.splitlines()[1]
    assert first.startswith(f'People in "Friends" ({FRIENDS_NUMBER}), {second(oldest)} to ')
    assert first.endswith(": 10000 messages counted.")
    assert text.splitlines()[-1] == CLOSING.format(at=second(oldest))


def test_cap_is_ten_thousand() -> None:
    assert service.MAX_COUNTED == 10_000


async def test_exactly_10000_messages_are_complete(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(10_000))
    failed, text = await run.count()
    assert not failed
    assert text.splitlines()[1].endswith(": 10000 messages counted.")
    assert "The period holds more messages" not in text


async def test_10000_then_the_start_of_the_period_is_complete(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(10_000, older=5))
    failed, text = await run.count()
    assert not failed
    assert text.splitlines()[1].endswith(": 10000 messages counted.")
    assert "The period holds more messages" not in text
    assert run.pages() == 101  # the page that ends at 10,000 does not decide; one more does


async def test_a_slow_telegram_stops_after_two_minutes(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(6000), seconds_per_page=2.875)
    # 40 pages are 115 seconds, and the ten pauses (requests 31 to 40) 5: 120 in all
    failed, text = await run.count()
    oldest = BASE - datetime.timedelta(seconds=6000 - 2001)
    assert not failed
    assert text.splitlines()[1].endswith(": 4000 messages counted.")
    assert text.splitlines()[-1] == CLOSING.format(at=second(oldest))
    assert run.pages() == 40


async def test_waits_do_not_count_against_the_budget(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(250))
    run.fake.sequences["activity_page"] = [None, FloodWait(60), FloodWait(60)]
    failed, text = await run.count()
    assert not failed
    assert run.sleeps == [60, 60]  # 120 seconds of waits, none of them counted
    assert text.splitlines()[1].endswith(": 250 messages counted.")
    assert "The period holds more messages" not in text


async def test_a_wait_of_30_seconds_is_waited_out(tmp_path: Path) -> None:
    plain = await Run(tmp_path / "plain", messages(250)).count()
    run = Run(tmp_path / "wait", messages(250))
    run.fake.sequences["activity_page"] = [None, FloodWait(30)]
    waited = await run.count()
    assert run.sleeps == [30]
    assert not waited[0]
    assert waited == plain


async def test_a_wait_of_300_seconds_gives_no_rows(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(250))
    # changed on purpose by spec 027: a wait after a counted page now answers the counts so far
    # old: [None, FloodWait(300)]
    run.fake.sequences["activity_page"] = [FloodWait(300)]
    failed, text = await run.count()
    assert failed
    assert text == "Telegram asks to wait 5 minutes before the next request. Try again after that."
    assert run.sleeps == []


async def test_third_wait_is_a_long_wait(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(250))
    # changed on purpose by spec 027: a wait after a counted page now answers the counts so far
    # old: [None, FloodWait(10), FloodWait(10), FloodWait(10)]
    run.fake.sequences["activity_page"] = [FloodWait(10), FloodWait(10), FloodWait(10)]
    failed, text = await run.count()
    assert failed
    assert text == "Telegram asks to wait 10 seconds before the next request. Try again after that."
    assert run.sleeps == [10, 10]


async def test_pause_from_the_31st_request(tmp_path: Path) -> None:
    run = Run(tmp_path, messages(3200))  # 32 requests
    failed, text = await run.count()
    assert not failed
    assert text.splitlines()[1].endswith(": 3200 messages counted.")
    assert run.pages() == 32
    assert run.sleeps == [0.5, 0.5]  # before the 31st and the 32nd request only
