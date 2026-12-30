"""Honest answers: a read that is cut, skipped, refused, offline or timed out never looks like a
complete one.

Every tool runs on a healthy synthetic account, then again with one fault at each kind of request
it made. When the fault changes a successful answer, or the answer says that there is nothing,
the answer must hold a line that says what was not read. An error result is honest by itself.
Cuts by size are tested in `test_parts_equal_whole.py`: every part that is cut goes on.

The tools and their inputs are the rows of the canary test, which fails for a new tool.
"""

import collections
import dataclasses
import datetime
import re
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeTelegram
from recurring_world import build_fake, lists, make_server, text_of_call
from test_canary_all_tools import CASES

from tg_reader import errors

# The lines that say what was not read. A new wording of such a line is added here.
NOT_READ = re.compile(
    r"not searched|not checked|not fully checked|not covered|not read|not be read|could not"
    r"|not shown|stops here|searched only back to|did not deliver|counts not available"
    r"|more (?:chats?|groups?) to look at",
    re.IGNORECASE,
)
NOTHING = re.compile(
    r"\bno (?:new |more )?(?:\w+ ){0,3}(?:found|matches|was|were|wait|to\b|from\b)"
    r"|^no [a-z].*\.$|\bnone\b|\ball \w+ (?:of this chat )?were\b|nothing",
    re.IGNORECASE | re.MULTILINE,
)
# Requests that read no content: a fault there cannot leave something unread.
NO_CONTENT = {"connect", "disconnect", "get_me", "notify_defaults"}
FAULTS = ("offline", "timeout", "wait", "refused", "slow")
QUIET_FAULTS = ("offline", "wait", "refused")  # where a silent "nothing" can come from


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def _world(quiet: bool) -> FakeTelegram:
    """The account of the canary test; `quiet`: nothing is new, waiting or found."""
    fake = build_fake()
    if not quiet:
        return fake
    fake.messages = {chat: [] for chat in fake.messages}
    fake.dialogs = [
        dataclasses.replace(
            c,
            draft=None,
            unread=dataclasses.replace(c.unread, count=0, mentions=0, reactions=0, last_out=None),
        )
        for c in fake.dialogs
        if c.unread is not None
    ]
    for store in (
        fake.pinned, fake.mentions_hits, fake.reaction_pages, fake.global_pages,
        fake.posts_pages, fake.scheduled, fake.activity, fake.common_chats, fake.similar_by,
    ):  # fmt: skip
        store.clear()
    fake.public_chats, fake.saved_tags = (), []
    return fake


def _inject(fake: FakeTelegram, clock: Clock, method: str, at: int, fault: str) -> None:
    """The request number `at` of `method` fails; offline, every later one too. `slow`: it
    succeeds and the time of the call is over."""
    record = fake._record
    seen = [0]

    def faulty(name: str, *args: object) -> None:
        record(name, *args)
        if name != method:
            return
        number, seen[0] = seen[0], seen[0] + 1
        if number != at and not (fault == "offline" and number > at):
            return
        if fault == "offline":
            raise errors.Offline("Offline")
        if fault == "timeout":
            raise errors.Unanswered("Unanswered")
        if fault == "wait":
            raise errors.FloodWait(3600)
        if fault == "refused":
            raise errors.TgError("ChatAdminRequired")
        clock.now += 100_000

    fake._record = faulty  # type: ignore[method-assign]


async def _run(
    fake: FakeTelegram, clock: Clock, path: Path, tool: str, args: dict[str, Any]
) -> tuple[bool, str]:
    return await text_of_call(make_server(fake, path, clock=clock), tool, args)


# How many hours before now the periods of the calls below begin: an answer may name that minute.
PERIOD_STARTS = (0, 700, 30 * 24)


def without_now(text: str, began: datetime.datetime) -> str:
    """`text` with the minutes from `began` until now as one word, also those of the start of a
    period: they can change between the healthy run and the faulty one."""
    moment, end = began, datetime.datetime.now(datetime.UTC)
    while moment.replace(second=0, microsecond=0) <= end:
        for hours in PERIOD_STARTS:
            start = moment - datetime.timedelta(hours=hours)
            minute = start.astimezone().strftime("%Y-%m-%d %H:%M")
            text = re.sub(rf"{minute}(?::\d\d)?", "<now>", text)
        moment += datetime.timedelta(minutes=1)
    return text


def without_offer(text: str) -> str:
    """The offer of a morning task comes once, and not when the time is over: nothing unread."""
    return text.split("After the digest, ask the person once")[0].rstrip()


def says_what_was_not_read(healthy: str, text: str) -> bool:
    """A line of `text` that the healthy answer does not have says what was not read. A label
    that every healthy answer may hold is no such line."""
    before = set(healthy.splitlines())
    return any(
        NOT_READ.search(line.replace("phone number not shown", ""))
        for line in text.splitlines()
        if line not in before
    )


def dishonest(healthy: str, failed: bool, text: str, method: str, fault: str) -> bool:
    # `topic_titles` gives names of topics only: without it an answer shows their numbers.
    if failed or method == "topic_titles" or says_what_was_not_read(healthy, text):
        return False
    if text == healthy:
        # The same "nothing" although a content request did not answer.
        return method not in NO_CONTENT and fault != "slow" and bool(NOTHING.search(text))
    return without_offer(healthy) != without_offer(text)


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_a_faulty_read_never_looks_complete(tmp_path: Path, tool: str) -> None:
    path = lists(tmp_path)
    args = CASES[tool][0].args
    wrong: list[str] = []
    began = datetime.datetime.now(datetime.UTC)
    for quiet in (False, True):
        fake = _world(quiet)
        _, healthy = await _run(fake, Clock(), path, tool, args)
        healthy = without_now(healthy, began)
        requests = collections.Counter(name for name, _ in fake.calls)
        for method, count in requests.items():
            for at in sorted({0, count - 1}):
                for fault in QUIET_FAULTS if quiet else FAULTS:
                    fake, clock = _world(quiet), Clock()
                    _inject(fake, clock, method, at, fault)
                    failed, text = await _run(fake, clock, path, tool, args)
                    text = without_now(text, began)
                    if dishonest(healthy, failed, text, method, fault):
                        wrong.append(f"{fault} at {method}[{at}], quiet={quiet}:\n{text}")
    assert not wrong, f"{len(wrong)} answers, the first: {wrong[0]}"


@pytest.mark.parametrize(
    "answer",
    [
        "No new reactions to your messages.",
        "No messages found.",
        'No chat matches "x".',
        "Waiting for you:\nNone.",
        "Searched 3 files. All files of this chat were looked at.",
    ],
)
def test_the_words_of_nothing_are_recognised(answer: str) -> None:
    assert NOTHING.search(answer)
    assert not NOT_READ.search(answer)


def test_a_label_of_the_healthy_answer_is_no_word_of_a_cut_read() -> None:
    healthy = "Name: Anna\nphone number not shown\nShared groups: 3"
    assert not says_what_was_not_read(healthy, "Name: Anna\nphone number not shown")
    assert not says_what_was_not_read(healthy + "\nA link is not shown.", "A link is not shown.")
    assert says_what_was_not_read(healthy, healthy + "\nShared groups: not read.")


def test_a_new_minute_is_no_change_of_the_answer() -> None:
    now = datetime.datetime.now(datetime.UTC)
    began = now - datetime.timedelta(minutes=2)
    for form in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        first, second = (m.astimezone().strftime(form) for m in (began, now))
        assert first != second
        assert without_now(f"Before {first}: 3 chats.", began) == "Before <now>: 3 chats."
        assert without_now(f"Before {second}: 3 chats.", began) == "Before <now>: 3 chats."


class _AnyDatetime(type):
    def __instancecheck__(cls, value: object) -> bool:
        return isinstance(value, REAL_DATETIME)


REAL_DATETIME = datetime.datetime


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_a_new_minute_changes_no_answer_of_a_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """The comparison above must hold when a minute begins between two runs: also the start of
    a period ("from 30 days ago") moves with the clock."""
    path = lists(tmp_path)
    args = CASES[tool][0].args
    began = datetime.datetime.now(datetime.UTC)
    _, first = await _run(_world(False), Clock(), path, tool, args)

    class Later(REAL_DATETIME, metaclass=_AnyDatetime):
        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> Any:
            return REAL_DATETIME.now(tz) + datetime.timedelta(minutes=1)

    monkeypatch.setattr(datetime, "datetime", Later)
    _, second = await _run(_world(False), Clock(), path, tool, args)
    before, after = (without_offer(without_now(text, began)) for text in (first, second))
    assert before == after
