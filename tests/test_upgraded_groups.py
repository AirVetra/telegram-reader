"""Spec 055: an excluded group stays excluded after Telegram upgraded it. Synthetic names."""

import asyncio
import logging
from typing import Any

import pytest
from mcp.types import TextContent
from readable_world import CREDS, NOW, _no_sleep
from telethon import errors as telethon_errors
from telethon.tl import functions, types
from telethon.tl.custom import Message as CustomMessage
from whole_review_world import (
    Telegram,
    exclude,
    group,
    marked,
    supergroup,
    text_message,
    upgraded_group,
)

from tg_reader import access, errors, secrets_store
from tg_reader.server import build_server
from tg_reader.telegram import reader
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.telegram.reader import TelethonReader

OLD, NEW = 10, 20
NEW_NUMBER = marked(NEW)


OTHER = 30
OTHER_NUMBER = marked(OTHER)


def world(*, old: bool = False, joined: bool = True, **fields: object) -> Telegram:
    """A supergroup with two messages; with `old`, the upgraded basic group is listed too."""
    new = supergroup(NEW, **fields)
    history = [text_message(2, new, "private text"), text_message(1, new, "first")]
    chats = ([upgraded_group(OLD, NEW)] if old else []) + ([new] if joined else [])
    return Telegram(chats, {NEW_NUMBER: history})


async def test_a_topic_line_on_the_old_number_closes_the_new_group() -> None:
    """AC-4: the upgrade is known from the chat list."""
    exclude("topic: -10 5\n")

    read = await world(old=True).call("read_messages", chat=NEW_NUMBER)

    assert "private text" not in read


def test_the_topics_of_the_old_number_are_listed_for_the_new_one() -> None:
    """AC-4: the address rule of links and comments reads `listed_topics`."""
    checker = access.Access(access.parse("topic: -10 5\n")).with_upgrades({-10: NEW_NUMBER})
    chat = ChatInfo(NEW_NUMBER, ChatKind.SUPERGROUP, "Family Test", None, False)

    assert checker.listed_topics(NEW_NUMBER) == frozenset({5})
    assert checker.is_unchecked(chat)


# --- the new number is found by asking (AC-1 to AC-3, AC-6) ---


def lost(**kwargs: Any) -> Telegram:
    """`world` without the old group in the chat list; Telegram names the new one."""
    telegram = world(**kwargs)
    telegram.groups[OLD] = upgraded_group(OLD, NEW)
    return telegram


def folder_answer(request: Any) -> Any:
    if not isinstance(request, functions.messages.GetDialogFiltersRequest):
        return None
    listed = types.DialogFilter(
        id=1,
        title=types.TextWithEntities("Medical", []),
        pinned_peers=[],
        include_peers=[types.InputPeerChat(OLD)],
        exclude_peers=[],
    )
    return types.messages.DialogFilters(filters=[listed], tags_enabled=False)


@pytest.mark.parametrize("line", ["-10\n", "folder: Medical\n", "topic: -10 5\n"])
async def test_the_new_number_cannot_be_read_found_or_searched(line: str) -> None:
    """AC-1, AC-2, AC-4."""
    exclude(line)
    telegram = lost()
    telegram.answer = folder_answer

    read = await telegram.call("read_messages", chat=NEW_NUMBER)
    found = await telegram.call("find_chats", text="Family")
    searched = await telegram.call("search_chat", chat=NEW_NUMBER, words="private")

    assert "private text" not in read + searched
    assert "Family Test" not in found
    assert telegram.asked("GetChatsRequest") == 3  # one for each call, none without a cache
    assert [r.id for r in telegram.requests if type(r).__name__ == "GetChatsRequest"][0] == [OLD]


def overview_answer(request: Any) -> Any:
    if isinstance(request, functions.account.GetNotifySettingsRequest):
        return types.PeerNotifySettings()
    return None


@pytest.mark.parametrize("line", ["", "-10\n"], ids=["control", "excluded"])
async def test_the_new_number_is_in_no_list_or_count(line: str) -> None:
    """AC-1. Without the line the group is listed, so the assertion can fail."""
    exclude(line)
    telegram = lost()
    telegram.unread[NEW_NUMBER] = 5
    telegram.answer = overview_answer

    overview = await telegram.call("unread_chats")

    assert ("Family Test" in overview) is (not line)


@pytest.mark.parametrize("line", ["", "-10\n"], ids=["control", "excluded"])
async def test_search_in_all_chats_leaves_the_new_group_out(line: str) -> None:
    exclude(line)
    telegram = lost()
    new = supergroup(NEW)
    hit = text_message(2, new, "private text")
    telegram.answer = lambda request: (
        types.messages.Messages(messages=[hit], chats=[new], users=[], topics=[])
        if isinstance(request, functions.messages.SearchGlobalRequest)
        else None
    )

    found = await telegram.call("search_all_chats", words="private")

    assert ("private text" in found) is (not line)


async def test_a_public_group_the_owner_is_not_in_is_refused_by_name() -> None:
    """AC-3."""
    exclude("-10\n")
    telegram = lost(joined=False, username="familytest")
    new = supergroup(NEW, username="familytest")
    telegram.answer = lambda request: (
        types.contacts.ResolvedPeer(types.PeerChannel(NEW), [new], [])
        if isinstance(request, functions.contacts.ResolveUsernameRequest)
        else None
    )

    read = await telegram.call("read_messages", chat="@familytest")
    found = await telegram.call("find_chats", text="@familytest")

    assert "excluded by the owner" in read
    assert "private text" not in read
    assert "Family Test" not in found


async def test_the_name_and_the_links_of_the_new_group_are_hidden() -> None:
    """AC-3: in another chat, as a forward's source and in a link."""
    exclude("-10\n")
    other = supergroup(OTHER, "Garden Test")
    forwarded = CustomMessage(
        id=1,
        peer_id=types.PeerChannel(OTHER),
        date=NOW,
        message="see this",
        from_id=types.PeerUser(7),
        fwd_from=types.MessageFwdHeader(date=NOW, from_id=types.PeerChannel(NEW)),
        entities=[types.MessageEntityTextUrl(4, 4, "https://t.me/c/20/2")],
    )
    telegram = Telegram([other], {OTHER_NUMBER: [forwarded]})
    telegram.groups[OLD] = upgraded_group(OLD, NEW)

    read = await telegram.call("read_messages", chat=OTHER_NUMBER)

    assert "forwarded from a hidden sender" in read
    assert "a hidden chat" in read
    assert "t.me/c/20" not in read


async def test_a_public_post_of_the_new_group_is_left_out() -> None:
    exclude("-10\n")
    new = supergroup(NEW, username="familytest")
    post = text_message(1, new, "private text #garden")
    telegram = lost(joined=False, username="familytest")
    telegram.answer = lambda request: (
        types.messages.Messages(messages=[post], chats=[new], users=[], topics=[])
        if isinstance(request, functions.channels.SearchPostsRequest)
        else None
    )

    found = await telegram.call("search_public_posts", hashtag="#garden")

    assert "private text" not in found
    assert telegram.asked("SearchPostsRequest") == 1


# --- when nothing is asked (AC-5), and the cache (AC-6) ---


@pytest.mark.parametrize("line", ["", "-30\n", "-1000000000099\n", "7\n"])
async def test_no_request_without_a_missing_basic_group(line: str) -> None:
    """AC-5: nothing listed, a basic group that is in the chat list, or no basic group."""
    exclude(line)
    telegram = Telegram([group(30), supergroup(NEW)])

    await telegram.call("find_chats", text="Family")

    assert telegram.asked("GetChatsRequest") == 0


def server_for(telegram: Telegram) -> Any:
    secrets_store.save(CREDS)
    return build_server(lambda _creds: TelethonReader(telegram.client), _no_sleep)


async def ask(server: Any, tool: str, **arguments: Any) -> str:
    block = (await server.call_tool(tool, arguments)).content[0]
    assert isinstance(block, TextContent)
    return block.text


def asked_numbers(telegram: Telegram) -> list[list[int]]:
    return [r.id for r in telegram.requests if type(r).__name__ == "GetChatsRequest"]


async def test_one_request_for_all_and_a_cached_list_asks_only_new_lines() -> None:
    """AC-6: and a cached entry never hides a line that was added."""
    exclude("-11\n-12\n")
    telegram = lost()
    server = server_for(telegram)

    first = await ask(server, "read_messages", chat=NEW_NUMBER)
    second = await ask(server, "read_messages", chat=NEW_NUMBER)
    exclude("-11\n-12\n-10\n")
    third = await ask(server, "read_messages", chat=NEW_NUMBER)

    assert "private text" in first and "private text" in second  # not listed yet
    assert "private text" not in third
    assert asked_numbers(telegram) == [[12, 11], [10]]
    assert telegram.client.iter_dialogs.call_count == 2


async def test_one_invalid_number_does_not_open_or_block_the_others() -> None:
    """AC-8."""
    exclude("-10\n-99\n")
    telegram = lost()
    telegram.groups[99] = telethon_errors.ChatIdInvalidError(None)
    telegram.chats.append(supergroup(OTHER, "Garden Test"))
    telegram.histories[OTHER_NUMBER] = [text_message(1, supergroup(OTHER), "garden note")]

    closed = await telegram.call("read_messages", chat=NEW_NUMBER)
    open_ = await telegram.call("read_messages", chat=OTHER_NUMBER)

    assert "private text" not in closed
    assert "garden note" in open_


async def test_an_opened_group_that_was_upgraded_stays_closed() -> None:
    """AC-9: the opened list does not follow an upgrade, also when Telegram is asked."""
    path = access.opened_path(access.default_path())
    assert path is not None
    path.write_text("mode: review\n-10\n", encoding="utf-8")
    await Telegram([group(OLD)]).call("find_chats", text="Family")  # the record
    exclude("-99\n")

    read = await lost().call("read_messages", chat=NEW_NUMBER)

    assert "not open" in read
    assert "private text" not in read


# --- a failed check reads nothing (AC-7) ---

CALLS: dict[str, dict[str, Any]] = {
    "find_chats": {"text": "Family"},
    "list_chats": {},  # spec 060
    "scheduled_messages": {},  # spec 062
    "morning_digest": {},  # spec 069
    "my_messages": {},  # spec 059
    "chats_in_period": {"since": "2026-05-01"},  # spec 076
    "search_public_chats": {"words": "x"},  # spec 062
    "chat_info": {"chat": -1},  # spec 062
    "person_info": {"chat": -1},  # spec 071
    "read_messages": {"chat": NEW_NUMBER},
    "read_around": {"chat": NEW_NUMBER, "message": 1},
    "read_replies": {"chat": NEW_NUMBER, "message": 1},
    "read_period": {"chat": NEW_NUMBER},
    "search_chat": {"chat": NEW_NUMBER, "words": "private"},
    "search_all_chats": {"words": "private"},
    "search_in_files": {"chat": NEW_NUMBER, "words": "private"},
    "search_in_voice": {"chat": NEW_NUMBER, "words": "private"},
    "search_public_posts": {"hashtag": "#garden"},
    "unread_chats": {},
    "unanswered_chats": {},
    "sent_chats": {},
    "saved_tags": {},
    "saved_by_tag": {"tag": "⭐"},
    "chat_folders": {},
    "folder_chats": {"folder": "Medical"},
    "folder_digest": {"folder": "Medical"},
    "attachment_text": {"chat": NEW_NUMBER, "messages": [1]},
    "view_picture": {"chat": NEW_NUMBER, "messages": [1]},
    "voice_text": {"chat": NEW_NUMBER, "messages": [1]},
    "list_topics": {"chat": NEW_NUMBER},
    "people_counts": {"chat": NEW_NUMBER, "days": 1},
    "poll_voters": {"chat": NEW_NUMBER, "message": 1},
    "message_reactions": {"chat": NEW_NUMBER, "message": 1},
    "new_reactions": {},  # spec 074
    "waiting_chats": {},
    "unanswered_mentions": {},
}
NO_CHAT_CONTENT = {"status", "voice_model_download", "voice_model_status"}  # no chat is read
CHECK_REQUESTS = {"GetDialogFiltersRequest", "GetChatsRequest"}


async def test_every_tool_that_reads_chats_is_listed_here() -> None:
    names = {tool.name for tool in await server_for(Telegram([])).list_tools()}

    assert names - NO_CHAT_CONTENT == set(CALLS)


@pytest.mark.parametrize("tool", sorted(CALLS))
async def test_a_failed_check_reads_nothing(tool: str) -> None:
    exclude("-10\n")
    telegram = lost()
    telegram.groups[OLD] = telethon_errors.ChatForbiddenError(None)

    answer = await telegram.call(tool, **CALLS[tool])

    assert answer == errors.UPGRADE_CHECK_FAILED
    assert {type(r).__name__ for r in telegram.requests} <= CHECK_REQUESTS
    telegram.client.iter_messages.assert_not_called()
    telegram.client.iter_download.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (telethon_errors.ChatForbiddenError(None), errors.UPGRADE_CHECK_FAILED),
        (telethon_errors.TypeNotFoundError(1, b""), errors.UPGRADE_CHECK_FAILED),
        (telethon_errors.FloodWaitError(None, capture=300), errors.mcp_wait_long("5 minutes")),
        (ConnectionError(), errors.MCP_OFFLINE),
    ],
    ids=["refused", "unknown answer", "long wait", "offline"],
)
async def test_each_failure_has_its_text_and_is_asked_again(
    failure: Exception, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    exclude("-10\n")
    telegram = lost()
    telegram.groups[OLD] = failure
    server = server_for(telegram)

    failed = await ask(server, "read_messages", chat=NEW_NUMBER)
    telegram.groups[OLD] = upgraded_group(OLD, NEW)
    after = await ask(server, "read_messages", chat=NEW_NUMBER)

    assert failed == text
    assert "excluded by the owner" in after  # nothing of the failure was cached
    assert "-10" not in caplog.text and "Family" not in caplog.text


async def test_no_answer_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "GROUP_LOOKUP_TIMEOUT", 0.01)
    exclude("-10\n")
    telegram = lost()

    async def request(sent: Any) -> Any:
        if isinstance(sent, functions.messages.GetChatsRequest):
            await asyncio.sleep(60)
        return await telegram._request(sent)

    telegram.client.side_effect = request

    assert await telegram.call("read_messages", chat=NEW_NUMBER) == errors.NOT_ANSWERING


async def test_a_short_wait_is_waited_out() -> None:
    exclude("-10\n")
    telegram = lost()
    waits = [telethon_errors.FloodWaitError(None, capture=5)]

    async def request(sent: Any) -> Any:
        if isinstance(sent, functions.messages.GetChatsRequest) and waits:
            raise waits.pop()
        return await telegram._request(sent)

    telegram.client.side_effect = request

    assert "excluded by the owner" in await telegram.call("read_messages", chat=NEW_NUMBER)


# --- review mode reads the chat list again (tech spec 2.6 of spec 015) ---


async def _upgraded_between_two_calls(failure: Exception | None) -> str:
    """Review mode: the first call caches the list with the basic group. Then it is upgraded
    and Claude asks for the new group by @name, which reads the list again."""
    path = access.opened_path(access.default_path())
    assert path is not None
    path.write_text("mode: review\n-10\n", encoding="utf-8")
    exclude("-10\n")
    new = supergroup(NEW, username="familytest")
    telegram = Telegram([group(OLD)], {NEW_NUMBER: [text_message(2, new, "private text")]})
    telegram.answer = lambda request: (
        types.contacts.ResolvedPeer(types.PeerChannel(NEW), [new], [])
        if isinstance(request, functions.contacts.ResolveUsernameRequest)
        else None
    )
    server = server_for(telegram)
    await ask(server, "find_chats", text="Family")
    telegram.chats[:] = [new]
    telegram.groups[OLD] = failure or upgraded_group(OLD, NEW)
    return await ask(server, "read_messages", chat="@familytest")


async def test_a_list_read_again_closes_the_upgraded_group() -> None:
    read = await _upgraded_between_two_calls(None)

    assert "excluded by the owner" in read
    assert "private text" not in read


async def test_a_failed_check_after_the_list_is_read_again_reads_nothing() -> None:
    read = await _upgraded_between_two_calls(telethon_errors.ChatForbiddenError(None))

    assert read == errors.UPGRADE_CHECK_FAILED


async def test_a_number_does_not_count_as_asked_before_the_answer() -> None:
    """A cached list, a new line, a failed check: the next call asks again."""
    exclude("-11\n")
    telegram = lost()
    server = server_for(telegram)
    await ask(server, "read_messages", chat=NEW_NUMBER)
    exclude("-11\n-10\n")
    telegram.groups[OLD] = telethon_errors.ChatForbiddenError(None)
    failed = await ask(server, "read_messages", chat=NEW_NUMBER)
    telegram.groups[OLD] = upgraded_group(OLD, NEW)

    again = await ask(server, "read_messages", chat=NEW_NUMBER)

    assert failed == errors.UPGRADE_CHECK_FAILED
    assert "excluded by the owner" in again
    assert asked_numbers(telegram) == [[11], [10], [10]]


async def test_topic_lines_on_both_numbers_close_the_group_when_one_is_unchecked() -> None:
    """The new number's topic passes its check; the old number's never can."""
    exclude(f"topic: -10 5\ntopic: {NEW_NUMBER} 3\n")
    telegram = world(old=True, forum=True)
    telegram.topics[NEW_NUMBER] = {1: "General", 3: "Plans"}

    read = await telegram.call("read_messages", chat=NEW_NUMBER)

    assert "private text" not in read
