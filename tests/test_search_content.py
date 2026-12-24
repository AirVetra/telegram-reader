"""Spec 042, one-chat search by type: AC-1 to AC-4, AC-6, AC-7 and AC-12.

@spec: 042-search-by-type
@regression
"""

import datetime
from pathlib import Path

from content_world import (
    BOOKS,
    MARIA,
    call,
    file,
    link,
    numbers,
    photo,
    scene,
    server_for,
    text,
)
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader import errors

PLAIN_EMPTY = "Give at least one word to search for."


def four() -> list[object]:
    return [text(4), photo(3), file(2), link(1)]


async def test_each_type_shows_only_its_message(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = four()  # type: ignore[assignment]
    server = server_for(fake, tmp_path)
    for content, number in (("files", 2), ("links", 1), ("photos", 3)):
        answer = await call(server, "search_chat", chat=BOOKS.chat_id, content=content)
        assert numbers(answer) == [number], content


async def test_case_and_spaces_of_the_type_are_ignored(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = four()  # type: ignore[assignment]
    server = server_for(fake, tmp_path)
    a = await call(server, "search_chat", chat=BOOKS.chat_id, content=" Files ")
    b = await call(server, "search_chat", chat=BOOKS.chat_id, content="files")
    assert a == b


async def test_another_type_is_refused_before_any_connection(tmp_path: Path) -> None:
    fake = scene()
    server = server_for(fake, tmp_path)
    answer = await call(server, "search_chat", chat=BOOKS.chat_id, content="videos")
    assert answer == "The content must be links, files or photos."
    assert fake.calls == []


async def test_without_a_type_nothing_changes(tmp_path: Path) -> None:
    fake = scene()
    server = server_for(fake, tmp_path)
    for args in ({}, {"content": ""}, {"content": "  "}):
        answer = await call(server, "search_chat", chat=BOOKS.chat_id, **args)
        assert answer == PLAIN_EMPTY == errors.GIVE_A_WORD
    await call(server, "search_chat", chat=BOOKS.chat_id, words="x", content="")
    assert [name for name, _ in fake.calls if name in ("search_messages", "content_page")] == [
        "search_messages"
    ]


async def test_type_with_sender_and_period_in_a_one_to_one_chat(tmp_path: Path) -> None:
    fake = scene()
    day = lambda m, d: datetime.datetime(2026, m, d, 12, tzinfo=datetime.UTC)  # noqa: E731
    fake.messages[MARIA.chat_id] = [
        file(3, at=day(6, 1), sender=MARIA),
        file(2, at=day(5, 10), sender=MARIA),
        file(1, at=day(4, 30), sender=MARIA),
    ]
    answer = await call(
        server_for(fake, tmp_path), "search_chat", chat=MARIA.chat_id, content="files",
        sender=MARIA.chat_id, since="2026-05-01", before="2026-06-01",
    )  # fmt: skip
    assert numbers(answer) == [2]


async def test_words_and_type_together_and_the_file_label(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = [file(2, "the budget"), file(1, "a plan")]
    answer = await call(
        server_for(fake, tmp_path), "search_chat", chat=BOOKS.chat_id, content="files",
        words="budget",
    )  # fmt: skip
    assert numbers(answer) == [2]
    assert "[file: report.pdf, 84 KB]" in answer
    assert not [c for c in fake.calls if c[0] == "fetch_file"]
