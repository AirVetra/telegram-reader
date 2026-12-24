"""Spec 042 safety: AC-22 to AC-26 on the simulated Telegram, with a canary word.

@spec: 042-search-by-type
@regression
"""

from dataclasses import replace
from pathlib import Path

import pytest
from call_log_world import logged_server
from content_world import (
    BOARD,
    BOOKS,
    GARDEN,
    MARIA,
    PLANTS,
    call,
    file,
    global_page,
    msg,
    numbers,
    scene,
    server_for,
)
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader.telegram.models import Link

CANARY = "zebracanary"
SEARCHES = ("content_page", "search_global_page", "search_messages")


def searched(fake: object) -> list[str]:
    return [name for name, _ in fake.calls if name in SEARCHES]  # type: ignore[attr-defined]


def everything_written(folder: Path) -> bytes:
    return b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())


def secret_file(number: int, **kwargs: object) -> object:
    return file(number, CANARY, name=f"{CANARY}.pdf", **kwargs)


async def test_excluded_chat_is_refused_and_not_asked(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = [secret_file(1)]  # type: ignore[list-item]
    server = server_for(fake, tmp_path, f"{BOOKS.chat_id} Book Circle Test\n")
    typed = await call(server, "search_chat", chat=BOOKS.chat_id, content="files")
    plain = await call(server, "search_chat", chat=BOOKS.chat_id, words="x")
    assert typed == plain
    assert searched(fake) == []


async def test_nothing_of_excluded_chats_and_topics_is_shown(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[GARDEN.chat_id] = [
        secret_file(2, topic=BOARD),  # type: ignore[list-item]
        file(1, topic=PLANTS),
    ]
    fake.global_pages[None] = global_page(
        (BOOKS, secret_file(3, hours=1)),  # type: ignore[arg-type]
        (GARDEN, secret_file(2, hours=2, topic=BOARD)),  # type: ignore[arg-type]
        (GARDEN, file(1, hours=3, topic=PLANTS)),
    )
    excluded = f"{BOOKS.chat_id} Book Circle Test\ntopic: {GARDEN.chat_id} {BOARD}\n"
    server = server_for(fake, tmp_path, excluded)
    for tool, args in (("search_chat", {"chat": GARDEN.chat_id}), ("search_all_chats", {})):
        answer = await call(server, tool, content="files", **args)
        assert numbers(answer) == [1], tool
        assert CANARY not in answer and "More results" not in answer


async def test_only_excluded_matches_read_as_no_matches(tmp_path: Path) -> None:
    fake = scene()
    fake.global_pages[None] = global_page((BOOKS, secret_file(1)))  # type: ignore[arg-type]
    server = server_for(fake, tmp_path, f"{BOOKS.chat_id} Book Circle Test\n")
    assert await call(server, "search_all_chats", content="files") == "No files in your chats."


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_a_missing_list_stops_the_search(tmp_path: Path, tool: str) -> None:
    fake = scene()
    server = server_for(fake, tmp_path, None)
    args = {"chat": BOOKS.chat_id} if tool == "search_chat" else {}
    typed = await server.call_tool(tool, {"content": "files", **args})
    assert typed.is_error  # type: ignore[union-attr]
    assert searched(fake) == []


async def test_forward_from_an_excluded_source_is_hidden(tmp_path: Path) -> None:
    fake = scene()
    forwarded = replace(file(1), forward=f"forwarded from {MARIA.name}", forward_source=MARIA)
    fake.messages[BOOKS.chat_id] = [forwarded]
    server = server_for(fake, tmp_path, f"{MARIA.chat_id} Maria Test\n")
    answer = await call(server, "search_chat", chat=BOOKS.chat_id, content="files")
    assert "forwarded from a hidden sender" in answer and MARIA.name not in answer


async def test_nothing_of_a_type_search_is_written_to_disk(tmp_path: Path) -> None:
    fake = scene()
    address = f"https://example.org/{CANARY}"
    hidden = Link(address, "here", hidden=True)
    fake.messages[BOOKS.chat_id] = [
        msg(2, f"{CANARY} here", links=(hidden,)),
        secret_file(1),  # type: ignore[list-item]
    ]
    server, folder = logged_server(fake, tmp_path)
    for content in ("links", "files"):
        answer = await call(server, "search_chat", chat=BOOKS.chat_id, content=content)
        assert CANARY in answer
    assert (folder / "calls.log").exists()
    assert CANARY.encode() not in everything_written(tmp_path)
