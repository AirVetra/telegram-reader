"""Spec 042, empty texts, topics and next part: AC-8, AC-17 and AC-19 to AC-21.

@spec: 042-search-by-type
@regression
"""

import datetime
import re
from pathlib import Path

import pytest
from content_world import (
    BOOKS,
    GARDEN,
    GENERAL,
    MARIA,
    NOW,
    PLANTS,
    call,
    file,
    global_page,
    numbers,
    photo,
    scene,
    server_for,
)
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader import errors
from tg_reader.telegram.models import Content

TYPES = [str(kind) for kind in Content if kind is not Content.VOICE]  # spec 057


def next_before(answer: str) -> str:
    found = re.search(r"ask for results before (.+?)\.?$", answer.split("\n")[-1])
    assert found, answer
    return found.group(1)


async def test_topic_and_general(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[GARDEN.chat_id] = [file(2, topic=PLANTS), file(1, topic=GENERAL)]
    server = server_for(fake, tmp_path)
    plants = await call(server, "search_chat", chat=GARDEN.chat_id, content="files", topic="Plants")
    assert numbers(plants) == [2]
    general = await call(server, "search_chat", chat=GARDEN.chat_id, content="files", topic=1)
    assert numbers(general) == [1]


@pytest.mark.parametrize("kind", TYPES)
async def test_empty_texts_of_one_chat(tmp_path: Path, kind: str) -> None:
    server = server_for(scene(), tmp_path)

    async def ask(**args: object) -> str:
        return await call(server, "search_chat", chat=BOOKS.chat_id, content=kind, **args)

    anna = MARIA.chat_id
    assert await ask() == f"No {kind} in this chat."
    assert await ask(since_hours=1) == f"No {kind} in this chat with these limits."
    assert await ask(words="x y") == f'No {kind} in this chat contain "x y".'
    assert await ask(words="x", since_hours=1) == (
        f'No {kind} in this chat contain "x" with these limits.'
    )
    assert await ask(sender=anna) == f"No {kind} from this sender in this chat."
    assert await ask(sender=anna, since_hours=1) == (
        f"No {kind} from this sender in this chat with these limits."
    )
    assert await ask(sender=anna, words="x") == (
        f'No {kind} in this chat contain "x" with these limits.'
    )


async def test_a_topic_is_a_limit(tmp_path: Path) -> None:
    server = server_for(scene(), tmp_path)
    answer = await call(server, "search_chat", chat=GARDEN.chat_id, content="files", topic="Plants")
    assert answer == "No files in this chat with these limits."


@pytest.mark.parametrize("kind", TYPES)
async def test_empty_texts_of_all_chats(tmp_path: Path, kind: str) -> None:
    server = server_for(scene(), tmp_path)

    async def ask(**args: object) -> str:
        return await call(server, "search_all_chats", content=kind, **args)

    anna = MARIA.chat_id
    assert await ask() == f"No {kind} in your chats."
    assert await ask(since_hours=1) == f"No {kind} in your chats with these limits."
    assert await ask(words="x") == f'No {kind} in your chats contain "x".'
    assert await ask(words="x", chat_type="groups") == (
        f'No {kind} in your chats contain "x" with these limits.'
    )
    assert await ask(sender=anna) == f"No {kind} from this sender in your chats."
    assert await ask(sender=anna, since_hours=1) == (
        f"No {kind} from this sender in your chats with these limits."
    )
    assert await ask(sender=anna, words="x") == (
        f'No {kind} from this sender in your chats contain "x".'
    )
    assert await ask(sender=anna, words="x", since_hours=1) == (
        f'No {kind} from this sender in your chats contain "x" with these limits.'
    )


def files(count: int) -> list[object]:
    return [
        file(n, at=NOW - datetime.timedelta(minutes=count - n + 1)) for n in range(count, 0, -1)
    ]


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_next_part_shows_the_rest_once(tmp_path: Path, tool: str) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = files(25)  # type: ignore[assignment]
    fake.global_pages[None] = global_page(*[(BOOKS, m) for m in fake.messages[BOOKS.chat_id]])
    server = server_for(fake, tmp_path)
    args = {"chat": BOOKS.chat_id} if tool == "search_chat" else {}
    first = await call(server, tool, content="files", **args)
    assert numbers(first) == list(range(25, 5, -1))
    second = await call(server, tool, content="files", before=next_before(first), **args)
    assert numbers(second) == [5, 4, 3, 2, 1]
    assert "More results" not in second


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_an_album_is_never_cut(tmp_path: Path, tool: str) -> None:
    fake = scene()
    album = NOW - datetime.timedelta(hours=2)
    singles = [photo(n, at=NOW - datetime.timedelta(minutes=30 - n)) for n in range(23, 5, -1)]
    fake.messages[BOOKS.chat_id] = [*singles, *[photo(n, at=album) for n in range(5, 0, -1)]]
    fake.global_pages[None] = global_page(*[(BOOKS, m) for m in fake.messages[BOOKS.chat_id]])
    server = server_for(fake, tmp_path)
    args = {"chat": BOOKS.chat_id} if tool == "search_chat" else {}
    first = await call(server, tool, content="photos", **args)
    assert numbers(first) == list(range(23, 5, -1))
    second = await call(server, tool, content="photos", before=next_before(first), **args)
    assert sorted(numbers(second)) == [1, 2, 3, 4, 5]


async def test_the_message_cap_says_where_to_go_on(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[MARIA.chat_id] = [
        file(n, at=NOW - datetime.timedelta(minutes=3200 - n), sender=BOOKS)
        for n in range(3200, 0, -1)
    ]
    fake.messages[MARIA.chat_id][-1] = file(
        1, at=NOW - datetime.timedelta(minutes=3199), sender=MARIA
    )
    answer = await call(
        server_for(fake, tmp_path), "search_chat", chat=MARIA.chat_id, content="files",
        sender=MARIA.chat_id,
    )  # fmt: skip
    moment = next_before(answer.replace(", or use more exact words or a shorter period.", "."))
    assert answer == errors.no_messages_found_in_time(moment)
    assert len([c for c in fake.calls if c[0] == "content_page"]) == 30
