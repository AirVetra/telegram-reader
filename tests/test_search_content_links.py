"""Spec 042, addresses in a link search and a refused type: AC-13 to AC-16 and AC-28.

@spec: 042-search-by-type
@regression
"""

from pathlib import Path

import pytest
from content_world import (
    BOOKS,
    MARIA,
    call,
    global_page,
    msg,
    scene,
    server_for,
)
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader import errors
from tg_reader.errors import ContentRefused
from tg_reader.telegram.models import ChatInfo, ChatKind, Link, MessageInfo

SECRET = ChatInfo(-1001000000055, ChatKind.SUPERGROUP, "Hidden Club Test", "hidden_club", False)
LATE = "https://example.org/late"


def seen(address: str) -> Link:
    return Link(address, address, hidden=False)


def long_message(*addresses: str, number: int = 1) -> MessageInfo:
    body = "x" * 2100 + " " + " ".join(addresses)
    return msg(number, body, links=tuple(seen(a) for a in addresses))


async def both(tmp_path: Path, message: MessageInfo, exclusions: str = "", **args: object) -> dict:  # type: ignore[type-arg]
    fake = scene()
    fake.dialogs = [*fake.dialogs, SECRET]
    fake.messages[BOOKS.chat_id] = [message]
    fake.global_pages[None] = global_page((BOOKS, message))
    server = server_for(fake, tmp_path, exclusions)
    return {
        "chat": await call(server, "search_chat", chat=BOOKS.chat_id, content="links", **args),
        "all": await call(server, "search_all_chats", content="links", **args),
    }


async def test_hidden_link_is_the_line_of_spec_040_once(tmp_path: Path) -> None:
    link = Link("https://example.org/rules", "here", hidden=True)
    answers = await both(tmp_path, msg(1, "rules are here", links=(link,)))
    for answer in answers.values():
        assert answer.count("Hidden link: https://example.org/rules (under: here)") == 1
        assert "\nLink: " not in answer


async def test_address_after_the_cut_is_shown(tmp_path: Path) -> None:
    answers = await both(tmp_path, long_message(LATE))
    for answer in answers.values():
        assert f"\nLink: {LATE}\n" in answer


async def test_the_same_in_the_messages_around_a_result(tmp_path: Path) -> None:
    answers = await both(tmp_path, long_message(LATE), messages_before=1)
    for answer in answers.values():
        assert f"\nLink: {LATE}\n" in answer


async def test_without_a_type_no_line(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = [long_message(LATE)]
    answer = await call(server_for(fake, tmp_path), "search_chat", chat=BOOKS.chat_id, words="x")
    assert "#1" in answer and LATE not in answer


async def test_an_address_before_the_cut_gets_no_line(tmp_path: Path) -> None:
    early = "https://example.org/a"
    answers = await both(tmp_path, msg(1, f"see {early}", links=(seen(early),)))
    for answer in answers.values():
        assert "\nLink: " not in answer


async def test_cut_address_of_an_excluded_chat_and_a_secret(tmp_path: Path) -> None:
    message = long_message("https://t.me/hidden_club/5", "https://example.org/b?token=abc")
    answers = await both(tmp_path, message, exclusions=f"{SECRET.chat_id} Hidden Club Test\n")
    for answer in answers.values():
        assert "\nLink: a hidden chat\n" in answer
        assert "hidden_club" not in answer and "abc" not in answer
        assert "\nLink: https://example.org/b?token=…\n" in answer


async def test_twenty_lines_at_most(tmp_path: Path) -> None:
    message = long_message(*[f"https://example.org/{n}" for n in range(25)])
    answers = await both(tmp_path, message)
    for answer in answers.values():
        assert sum(line.startswith("Link: ") for line in answer.split("\n")) == 20
        assert "\n5 more links are not shown.\n" in answer


@pytest.mark.parametrize(
    "tool, method, args",
    [
        ("search_chat", "content_page", {"chat": BOOKS.chat_id}),
        ("search_all_chats", "search_global_page", {}),
        ("search_all_chats", "content_page", {"sender": MARIA.chat_id}),
    ],
)
async def test_a_refused_type_is_an_error_text(
    tmp_path: Path, tool: str, method: str, args: dict[str, object]
) -> None:
    fake = scene()
    fake.errors[method] = ContentRefused("ContentRefused")
    server = server_for(fake, tmp_path)
    result = await server.call_tool(tool, {"content": "photos", **args})
    assert result.is_error  # type: ignore[union-attr]
    assert result.content[0].text == errors.CONTENT_REFUSED  # type: ignore[union-attr]
