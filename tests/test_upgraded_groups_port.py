"""Spec 055: the port method that asks what became of basic groups (tech spec section 2)."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from telethon import errors
from telethon.errors import ChatIdInvalidError, PeerIdInvalidError
from telethon.tl import functions, types
from whole_review_world import Telegram, group, upgraded_group

from tg_reader.errors import FloodWait, NotAnswering, Offline, TgError
from tg_reader.telegram import reader
from tg_reader.telegram.models import GroupSuccessors


def port(answer: Callable[[Any], Any]) -> tuple[reader.TelethonReader, list[list[int]]]:
    """A reader whose Telegram answers `GetChatsRequest` with `answer(ids)`."""
    asked: list[list[int]] = []

    async def request(sent: Any) -> Any:
        assert isinstance(sent, functions.messages.GetChatsRequest)
        asked.append(list(sent.id))
        found = answer(list(sent.id))
        if asyncio.iscoroutine(found):
            found = await found
        return types.messages.Chats(chats=found)

    telegram = Telegram([])
    telegram.client.side_effect = request
    return reader.TelethonReader(telegram.client), asked


def _forbidden(number: int) -> types.ChatForbidden:
    return types.ChatForbidden(id=number, title="Family Test")


@pytest.mark.parametrize(
    ("entity", "upgraded", "unexplained"),
    [
        (upgraded_group(10, 20), {-10: -1_000_000_000_020}, set()),
        # a group the owner left that names its new one
        (
            group(10, left=True, migrated_to=types.InputChannel(20, 1)),
            {-10: -1_000_000_000_020},
            set(),
        ),
        (group(10), {}, set()),  # live: only not in the chat list
        (group(10, deactivated=True), {}, {-10}),
        (group(10, left=True), {}, {-10}),
        (group(10, deactivated=True, migrated_to=types.InputChannelEmpty()), {}, {-10}),
        (_forbidden(10), {}, {-10}),
        (types.ChatEmpty(id=10), {}, {-10}),
    ],
    ids=["migrated", "left+migrated", "live", "deactivated", "left", "empty", "forbidden", "gone"],
)
async def test_each_answer(entity: Any, upgraded: dict[int, int], unexplained: set[int]) -> None:
    client, asked = port(lambda _ids: [entity])

    found = await client.group_successors([-10])

    assert found == GroupSuccessors(upgraded, frozenset(unexplained))
    assert asked == [[10]]


async def test_a_number_missing_from_the_answer_is_unexplained() -> None:
    client, _ = port(lambda _ids: [upgraded_group(10, 20)])

    found = await client.group_successors([-10, -11])

    assert found.unexplained == {-11}
    assert found.upgraded == {-10: -1_000_000_000_020}


async def test_at_most_a_hundred_numbers_go_in_one_request() -> None:
    client, asked = port(lambda ids: [group(n) for n in ids])

    await client.group_successors([-n for n in range(1, 251)])

    assert [len(ids) for ids in asked] == [100, 100, 50]


@pytest.mark.parametrize("refusal", [ChatIdInvalidError, PeerIdInvalidError])
async def test_one_invalid_number_does_not_hide_the_others(refusal: type[Exception]) -> None:
    """AC-8."""

    def answer(ids: list[int]) -> list[Any]:
        if 99 in ids:
            raise refusal(None)
        return [upgraded_group(n, n + 10) for n in ids]

    client, asked = port(answer)

    found = await client.group_successors([-10, -99, -11])

    assert set(found.upgraded) == {-10, -11}
    assert found.unexplained == {-99}
    assert asked == [[10, 99, 11], [10], [99, 11], [99], [11]]


@pytest.mark.parametrize(
    "entity",
    [
        types.Channel(id=10, title="x", photo=types.ChatPhotoEmpty(), date=None, access_hash=1),
        types.ChannelForbidden(id=10, access_hash=1, title="x"),
    ],
)
async def test_another_class_of_object_fails(entity: Any) -> None:
    client, _ = port(lambda _ids: [entity])

    with pytest.raises(TgError) as caught:
        await client.group_successors([-10])

    assert caught.value.error_name == "UnknownAnswerType"


@pytest.mark.parametrize(
    ("failure", "raised"),
    [
        (errors.TypeNotFoundError(1, b""), TgError),
        (errors.ChatForbiddenError(None), TgError),
        (errors.FloodWaitError(None, capture=300), FloodWait),
        (ConnectionError(), Offline),
    ],
)
async def test_a_failed_request_raises(failure: Exception, raised: type[TgError]) -> None:
    def answer(_ids: list[int]) -> list[Any]:
        raise failure

    client, _ = port(answer)

    with pytest.raises(raised):
        await client.group_successors([-10])


async def test_no_answer_in_time_is_a_silent_telegram(monkeypatch: pytest.MonkeyPatch) -> None:
    assert reader.GROUP_LOOKUP_TIMEOUT == 10
    monkeypatch.setattr(reader, "GROUP_LOOKUP_TIMEOUT", 0.01)

    async def never() -> list[Any]:
        await asyncio.sleep(60)
        return []

    client, _ = port(lambda _ids: never())

    with pytest.raises(NotAnswering):
        await client.group_successors([-10])


@pytest.mark.parametrize(
    ("bad", "requests"),
    [({40}, 15), ({3, 70}, 25), (set(range(1, 82)), 161)],
    ids=["one", "two", "all"],
)
async def test_a_refused_batch_is_split_in_halves(bad: set[int], requests: int) -> None:
    """One bad number costs about 2 x log2(n) requests; only a number refused alone is
    unexplained."""

    def answer(ids: list[int]) -> list[Any]:
        if bad.intersection(ids):
            raise ChatIdInvalidError(None)
        return [group(n) for n in ids]

    client, asked = port(answer)

    found = await client.group_successors([-n for n in range(1, 82)])

    assert found.unexplained == {-n for n in bad}
    assert not found.upgraded
    assert len(asked) == requests


@pytest.mark.parametrize("live_first", [True, False], ids=["live first", "new first"])
async def test_of_two_entries_for_a_number_the_one_with_a_new_number_wins(
    live_first: bool,
) -> None:
    entries: list[Any] = [group(10), upgraded_group(10, 20)]
    client, _ = port(lambda _ids: entries if live_first else entries[::-1])

    found = await client.group_successors([-10])

    assert found.upgraded == {-10: -1_000_000_000_020}
