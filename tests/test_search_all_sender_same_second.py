"""`search_all_chats` with a sender and no words: messages from the same second at the edge of
a part are not lost (the known edge of spec 014).

The continue point is exclusive to the second. When unshown messages may share the second of
the oldest shown message, the part ends before that second and the next part starts with it.
Fake Telegram only.
"""

import datetime

import pytest
from fakes import FakeTelegram, unread_chat
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store, service
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

UTC = datetime.UTC
T = datetime.datetime(2026, 11, 20, 14, 0, 0, tzinfo=UTC)
ANNA = ChatInfo(101, ChatKind.PERSON, "Anna Test", "anna_test", False, contact=True)
TRIP = unread_chat(-1, ChatKind.GROUP, "Trip Group", last=T)


def msg(msg_id: int, text: str, seconds: int) -> MessageInfo:
    """Within a chat the fakes list messages newest first, higher numbers first."""
    when = T + datetime.timedelta(seconds=seconds)
    return MessageInfo(msg_id, when, ANNA.name, ANNA.username, text, sender_source=ANNA)


def fake_with(one_to_one: list[MessageInfo], trip: list[MessageInfo]) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [unread_chat(ANNA.chat_id, ANNA.kind, ANNA.name, username=ANNA.username), TRIP]
    fake.messages = {ANNA.chat_id: one_to_one, TRIP.chat_id: trip}
    fake.common_chats = {ANNA.chat_id: [TRIP.chat_id]}
    return fake


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s"))


async def no_sleep(_: float) -> None:
    return None


async def run(fake: FakeTelegram, limit: int, before: str | None) -> service.SearchAllResult:
    return await service.search_all_chats(
        None,
        limit,
        lambda _creds: fake,
        FloodWaiter(no_sleep),
        None,
        sender="@anna_test",
        before=before,
    )


async def all_parts(fake: FakeTelegram, limit: int) -> list[list[str]]:
    parts: list[list[str]] = []
    before: str | None = None
    for _ in range(10):
        page = await run(fake, limit, before)
        parts.append([s.message.text for s in page.shown])
        if not page.more:
            return parts
        assert page.continue_before is not None
        before = page.continue_before.isoformat()
    raise AssertionError("paging did not end")


async def test_a_message_of_another_chat_in_the_same_second_is_not_lost() -> None:
    # "new" and "tie-1" are the two newest; "tie-2" in the group has the second of "tie-1".
    fake = fake_with([msg(2, "new", 10), msg(1, "tie-1", 0)], [msg(3, "tie-2", 0)])
    parts = await all_parts(fake, limit=2)
    assert parts[:2] == [["new"], ["tie-1", "tie-2"]]
    assert sum(parts, []) == ["new", "tie-1", "tie-2"]  # none lost, none repeated


async def test_the_next_part_starts_with_the_second_it_left_out() -> None:
    fake = fake_with([msg(2, "new", 10), msg(1, "tie-1", 0)], [msg(3, "tie-2", 0)])
    first = await run(fake, 2, None)
    assert first.more is True
    assert first.continue_before == T + datetime.timedelta(seconds=1)


async def test_an_unfetched_message_of_the_same_chat_in_the_same_second_is_not_lost() -> None:
    # The one-to-one chat gives 2 of its 3 messages; the third shares the second of the second.
    fake = fake_with([msg(4, "new", 10), msg(3, "tie-1", 0), msg(2, "tie-3", 0)], [])
    parts = await all_parts(fake, limit=2)
    assert parts[:2] == [["new"], ["tie-1", "tie-3"]]
    assert sum(parts, []) == ["new", "tie-1", "tie-3"]  # none lost, none repeated


async def test_without_a_shared_second_the_part_keeps_the_asked_number() -> None:
    fake = fake_with([msg(2, "a", 30), msg(1, "b", 20)], [msg(3, "c", 10)])
    first = await run(fake, 2, None)
    assert [s.message.text for s in first.shown] == ["a", "b"]
    assert first.continue_before == T + datetime.timedelta(seconds=20)
    assert await all_parts(fake, limit=2) == [["a", "b"], ["c"]]


async def test_a_part_all_in_one_second_is_still_shown_and_paging_ends() -> None:
    # Accepted rest of the edge: more messages in one second than the asked number.
    fake = fake_with([msg(2, "s1", 0), msg(1, "s2", 0)], [msg(3, "s3", 0)])
    first = await run(fake, 2, None)
    assert [s.message.text for s in first.shown] == ["s1", "s2"]
    assert first.continue_before == T
    assert await all_parts(fake, limit=2) == [["s1", "s2"], []]
