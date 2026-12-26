"""Spec 061, AC-7 and AC-10: a link gives the same answer and the same requests as the number or
@name, and no file or log line holds it. Synthetic names only.
"""

import logging
from pathlib import Path
from typing import Any

import pytest
from link_world import BOOKS, LINK, NEWS, answer, run, scene
from voice_scene import FakeEngine
from voice_search_world import server_of

from tg_reader import call_log, errors, secrets_store
from tg_reader.commands.calls import TOOL_ORDER
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server

TOOLS = [
    ("read_around", "message", {}),
    ("read_replies", "message", {}),
    ("message_reactions", "message", {}),
    ("attachment_text", "messages", {}),
    ("read_messages", None, {}),
    ("search_chat", None, {"words": "word"}),
    ("unread_chats", None, {}),
    ("unanswered_mentions", None, {}),
]


def _file_texts(folder: Path) -> list[str]:
    return [p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file()]


async def _close_the_news(tmp_path: Path) -> None:
    """Review mode closes a chat that appears after the first chat list: that list holds only
    the other chat here, so "City News Test" is closed from then on."""
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    path = tmp_path / "list.txt"
    path.write_text("", encoding="utf-8")
    fake = scene()
    fake.dialogs = [BOOKS]
    await answer(server_of(fake, FakeEngine(), path), "read_messages", {"chat": BOOKS.chat_id})


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))


async def _both(
    tmp_path: Path,
    tool: str,
    name: str | None,
    extra: dict[str, Any],
    chat: str | int,
    link: str,
    exclusions: str = "",
) -> None:
    number = {} if name is None else {name: 900 if name == "message" else [900]}
    plain = await run(tmp_path, tool, {"chat": chat, **number, **extra}, exclusions)
    linked = await run(tmp_path, tool, {"chat": link, **extra}, exclusions)
    (failed, text), requests = plain
    no_match = text == errors.no_chat_matches(str(chat))
    if failed or name is not None or no_match:
        assert linked == plain, tool
    else:  # an open chat: only the last line is added, word for word
        assert linked == ((False, f"{text}\n\n{_last_line(tool, link)}"), requests), tool


def _last_line(tool: str, link: str) -> str:
    line = errors.link_message_not_used(900)
    if tool not in ("read_messages", "search_chat"):  # the tools with a `topic` input
        return line
    if link.endswith("/5/900"):
        return f"{line} {errors.link_topic_to_give(5)}"
    return f"{line} {errors.link_may_be_a_topic(900)}"


@pytest.mark.parametrize(("tool", "name", "extra"), TOOLS)
async def test_an_excluded_chat(
    tmp_path: Path, tool: str, name: str | None, extra: dict[str, Any]
) -> None:
    hidden = f"{NEWS.chat_id}\n"
    link = "https://t.me/city_news_test/900"
    await _both(tmp_path, tool, name, extra, "@city_news_test", link, hidden)
    private = "https://t.me/c/1234567891/900"
    await _both(tmp_path, tool, name, extra, BOOKS.chat_id, private, f"{BOOKS.chat_id}\n")


@pytest.mark.parametrize(("tool", "name", "extra"), TOOLS)
async def test_an_unknown_number_and_a_chat_the_owner_is_not_in(
    tmp_path: Path, tool: str, name: str | None, extra: dict[str, Any]
) -> None:
    link = "https://t.me/c/999999999/900"
    await _both(tmp_path, tool, name, extra, -1000999999999, link)
    other = "https://t.me/other_club_test/900"
    await _both(tmp_path, tool, name, extra, "@other_club_test", other)


@pytest.mark.parametrize(("tool", "name", "extra"), TOOLS)
async def test_a_closed_chat(
    tmp_path: Path, tool: str, name: str | None, extra: dict[str, Any]
) -> None:
    await _close_the_news(tmp_path)
    link = "https://t.me/city_news_test/900"
    await _both(tmp_path, tool, name, extra, "@city_news_test", link)


async def test_the_closed_and_excluded_scenes_refuse(tmp_path: Path) -> None:
    """The comparisons above mean something only when the chat or topic is really closed."""
    (failed, text), _ = await run(tmp_path, "read_around", {"chat": LINK}, f"{NEWS.chat_id}\n")
    assert failed, text
    (failed, text), _ = await run(
        tmp_path, "read_around", {"chat": LINK}, f"topic: {NEWS.chat_id} 5\n"
    )
    assert failed, text
    await _close_the_news(tmp_path)
    (failed, text), _ = await run(tmp_path, "read_around", {"chat": LINK})
    assert failed, text


@pytest.mark.parametrize(("tool", "name", "extra"), TOOLS[:6])
async def test_an_excluded_topic(
    tmp_path: Path, tool: str, name: str | None, extra: dict[str, Any]
) -> None:
    hidden = f"topic: {NEWS.chat_id} 5\n"  # message 900 is in topic 5
    link = "https://t.me/city_news_test/5/900"
    number = {} if name is None else {name: 900 if name == "message" else [900]}
    plain = await run(tmp_path, tool, {"chat": NEWS.chat_id, **number, **extra}, hidden)
    linked = await run(tmp_path, tool, {"chat": link, **extra}, hidden)
    assert linked[1] == plain[1]
    (failed, text), requests = plain
    if failed or name is not None:
        assert linked == plain
    else:
        assert linked == ((False, f"{text}\n\n{_last_line(tool, link)}"), requests)


async def test_a_long_positive_number_gets_the_hint(tmp_path: Path) -> None:
    (failed, text), _ = await run(tmp_path, "read_messages", {"chat": "1234567890"})
    assert failed and text == f"Chat not found: 1234567890. {errors.LONG_NUMBER_HINT}"
    (_, short), _ = await run(tmp_path, "read_messages", {"chat": "123456789"})
    assert short == "Chat not found: 123456789."


async def test_no_file_and_no_log_line_holds_a_link(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    (tmp_path / "list.txt").write_text("", encoding="utf-8")
    log = call_log.CallLog(tmp_path / "log", actions=TOOL_ORDER)

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(lambda _c: scene(), no_sleep, tmp_path / "list.txt", call_log=log)
    await answer(server, "read_around", {"chat": "https://t.me/city_news_test/900"})
    await answer(server, "read_around", {"chat": "https://t.me/+AbCdEf123"})
    await answer(server, "read_around", {"chat": "https://t.me/city_news_test"})
    lines = log.lines(1).lines
    assert [(line.action, line.chat, line.outcome) for line in lines] == [
        ("read_around", NEWS.chat_id, call_log.Outcome.OK),
        ("read_around", "-", call_log.Outcome.REFUSED),
        ("read_around", "-", call_log.Outcome.REFUSED),
    ]
    for text in [*_file_texts(tmp_path), caplog.text]:
        assert "t.me" not in text and "AbCdEf123" not in text
