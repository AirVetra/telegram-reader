"""Spec 042, all-chats search by type: AC-6, AC-9 to AC-11 and AC-18.

@spec: 042-search-by-type
@regression
"""

import datetime
from pathlib import Path

from content_world import (
    BOOKS,
    MARIA,
    NEWS,
    call,
    file,
    global_page,
    link,
    numbers,
    scene,
    server_for,
    text,
)
from fakes import FakeTelegram, unread_chat
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader import errors
from tg_reader.access import FolderRule
from tg_reader.errors import TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, Content

ME = ChatInfo(123456789, ChatKind.SAVED_MESSAGES, "Test User", None, False)


def day(month: int, number: int) -> datetime.datetime:
    return datetime.datetime(2026, month, number, 12, tzinfo=datetime.UTC)


def global_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "search_global_page"]


async def test_sender_and_period_across_all_chats(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[MARIA.chat_id] = [
        file(3, at=day(6, 1), sender=MARIA),
        file(2, at=day(5, 10), sender=MARIA),
        file(1, at=day(4, 30), sender=MARIA),
    ]
    answer = await call(
        server_for(fake, tmp_path), "search_all_chats", content="files", sender=MARIA.chat_id,
        since="2026-05-01", before="2026-06-01",
    )  # fmt: skip
    assert numbers(answer) == [2]
    assert [c for c in fake.calls if c[0] == "content_page" and c[1][1] is Content.FILES]


async def test_type_alone_over_the_last_week(tmp_path: Path) -> None:
    fake = scene()
    fake.global_pages[None] = global_page(
        (BOOKS, link(1, hours=2)), (NEWS, link(2, hours=200)), (MARIA, file(3, hours=1))
    )
    answer = await call(
        server_for(fake, tmp_path), "search_all_chats", content="links", since_hours=168
    )
    assert numbers(answer) == [1]
    [args] = global_calls(fake)
    assert args[0] == "" and args[-1] is Content.LINKS


async def test_type_of_chat_and_folder(tmp_path: Path) -> None:
    fake = scene()
    fake.global_pages[None] = global_page(
        (BOOKS, link(1, hours=3)), (NEWS, link(2, hours=2)), (MARIA, link(3, hours=1))
    )
    # A folder lists only chats that have a message.
    fake.dialogs[0] = unread_chat(BOOKS.chat_id, BOOKS.kind, BOOKS.name, last=day(5, 1))
    fake.folders = [FolderRule("Reading", frozenset({BOOKS.chat_id}))]
    server = server_for(fake, tmp_path)
    channels = await call(server, "search_all_chats", content="links", chat_type="channels")
    assert numbers(channels) == [2]
    folder = await call(server, "search_all_chats", content="links", folder="Reading")
    assert numbers(folder) == [1]


async def test_owner_as_sender_needs_no_words_with_a_type(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs = [*fake.dialogs, ME]
    fake.global_pages[None] = global_page(
        (BOOKS, file(1, hours=2, sender=ME)), (BOOKS, file(2, hours=1, sender=MARIA))
    )
    server = server_for(fake, tmp_path)
    answer = await call(server, "search_all_chats", content="files", sender=ME.chat_id)
    assert numbers(answer) == [1]
    refused = await call(server, "search_all_chats", sender=ME.chat_id)
    assert refused == errors.GIVE_A_WORD


async def test_without_a_type_the_global_request_is_unchanged(tmp_path: Path) -> None:
    fake = scene()
    await call(server_for(fake, tmp_path), "search_all_chats", words="plan", content="")
    [args] = global_calls(fake)
    assert len(args) == 7


async def test_a_shared_group_not_searched_is_named(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[MARIA.chat_id] = [text(1, sender=MARIA)]
    fake.common_chats[MARIA.chat_id] = [BOOKS.chat_id]
    fake.sequences["content_page"] = [None, TgError("SomethingBroke")]
    answer = await call(
        server_for(fake, tmp_path), "search_all_chats", content="files", sender=MARIA.chat_id
    )
    assert f"Not searched: chats {BOOKS.chat_id};" in answer
