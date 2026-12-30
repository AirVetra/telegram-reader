"""Spec 061, AC-2, AC-3, AC-4, AC-8, AC-9: a message link as `chat` in all tools that have a
`chat` input. The tools come from the published schemas, so a later `chat` tool is not missed.
Synthetic names only.
"""

import datetime
from pathlib import Path
from typing import Any

import pytest
from link_world import BOOKS, LINK, NEWS, answer, message, run, scene
from pinned_world import serve

from tg_reader import errors, secrets_store
from tg_reader.secrets_store import Credentials
from tg_reader.server import build_server

MESSAGE_TOOLS = {
    "read_around": "message",
    "read_replies": "message",
    "poll_voters": "message",
    "message_reactions": "message",
    "attachment_text": "messages",
    "view_picture": "messages",
    "voice_text": "messages",
}
WHOLE_CHAT_TOOLS = {
    "read_messages": {},
    "search_chat": {"words": "word"},
    "search_in_files": {"words": "word"},
    "search_in_voice": {"words": "word"},
    "list_topics": {},
    "people_counts": {},
    "read_period": {},
    "unread_chats": {},
    "chat_info": {},  # spec 062
    "person_info": {},  # spec 071
    "scheduled_messages": {},  # spec 062
    "unanswered_mentions": {},
    "new_reactions": {},  # spec 074
}
TOPIC_TOOLS = {"read_messages", "search_chat", "search_in_files", "search_in_voice"}


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))


def _given(tool: str, number: int) -> dict[str, Any]:
    name = MESSAGE_TOOLS[tool]
    return {name: number if name == "message" else [number]}


async def test_every_tool_with_a_chat_is_in_one_group() -> None:
    server = build_server()
    found = {t.name for t in await server.list_tools() if "chat" in t.input_schema["properties"]}
    assert found == set(MESSAGE_TOOLS) | set(WHOLE_CHAT_TOOLS)
    assert len(found) == 20  # spec 074: new_reactions


async def test_the_schemas_ask_for_chat_and_not_for_message() -> None:
    for tool in await build_server().list_tools():
        if tool.name not in MESSAGE_TOOLS and tool.name not in WHOLE_CHAT_TOOLS:
            continue
        required = tool.input_schema.get("required", [])
        assert "message" not in required, tool.name
        # spec 062: without `chat`, scheduled_messages reads Saved Messages
        optional = ("unread_chats", "unanswered_mentions", "scheduled_messages", "new_reactions")
        if tool.name not in optional:
            assert "chat" in required, tool.name
        assert "t.me link" in tool.input_schema["properties"]["chat"]["description"], tool.name


@pytest.mark.parametrize("tool", sorted(MESSAGE_TOOLS))
async def test_a_link_alone_answers_as_chat_and_number(tmp_path: Path, tool: str) -> None:
    plain = await run(tmp_path, tool, {"chat": NEWS.chat_id, **_given(tool, 900)})
    linked = await run(tmp_path, tool, {"chat": LINK})
    assert linked == plain
    assert await run(tmp_path, tool, {"chat": LINK, **_given(tool, 900)}) == plain


# Spec 071: `person_info` refuses this channel; its links are in `test_person_info_tool.py`.
@pytest.mark.parametrize("tool", sorted(set(WHOLE_CHAT_TOOLS) - {"person_info"}))
async def test_a_whole_chat_tool_adds_one_line(tmp_path: Path, tool: str) -> None:
    extra = WHOLE_CHAT_TOOLS[tool]
    (failed, text), requests = await run(tmp_path, tool, {"chat": "@city_news_test", **extra})
    linked, linked_requests = await run(tmp_path, tool, {"chat": LINK, **extra})
    assert linked_requests == requests
    assert not failed, text
    line = errors.link_message_not_used(900)
    if "topic" in await _inputs(tool):
        line += " " + errors.link_may_be_a_topic(900)
    assert linked == (False, f"{text}\n\n{line}")
    bare = await run(tmp_path, tool, {"chat": "https://t.me/city_news_test", **extra})
    assert bare == ((failed, text), requests)


async def _inputs(tool: str) -> set[str]:
    tools = {t.name: t for t in await build_server().list_tools()}
    return set(tools[tool].input_schema["properties"])


async def test_the_topic_sentences(tmp_path: Path) -> None:
    link = "https://t.me/city_news_test/5/900"
    (_, text), _ = await run(tmp_path, "read_messages", {"chat": link})
    expected = errors.link_message_not_used(900) + " " + errors.link_topic_to_give(5)
    assert text.endswith("\n\n" + expected)
    # The topic is already given: nothing more to say about it.
    (_, text), _ = await run(tmp_path, "read_messages", {"chat": link, "topic": 5})
    assert text.endswith("\n\n" + errors.link_message_not_used(900))
    # The only number of the link is given as the topic: no line at all.
    one = "https://t.me/city_news_test/5"
    plain = await run(tmp_path, "read_messages", {"chat": NEWS.chat_id, "topic": 5})
    assert await run(tmp_path, "read_messages", {"chat": one, "topic": 5}) == plain
    assert await run(tmp_path, "read_messages", {"chat": one, "topic": "5"}) == (
        await run(tmp_path, "read_messages", {"chat": NEWS.chat_id, "topic": "5"})
    )


async def test_a_refusal_of_the_tool_has_no_last_line(tmp_path: Path) -> None:
    (failed, text), _ = await run(tmp_path, "people_counts", {"chat": LINK, "days": 0})
    assert failed and "does not use" not in text


@pytest.mark.parametrize(
    ("tool", "arguments", "text"),
    [
        (
            "read_around",
            {"chat": LINK, "message": 901},
            errors.link_conflict("message", 900, "message", "901"),
        ),
        (
            "attachment_text",
            {"chat": LINK, "messages": [901, 902]},
            errors.link_conflict("message", 900, "messages", "901, 902"),
        ),
        (
            "read_messages",
            {"chat": "t.me/city_news_test/5/900", "topic": 6},
            errors.link_conflict("topic", 5, "topic", "6"),
        ),
        (
            "search_chat",
            {"chat": "t.me/city_news_test/5/900", "topic": "6", "words": "word"},
            errors.link_conflict("topic", 5, "topic", "6"),
        ),
        ("read_around", {"chat": "t.me/city_news_test"}, errors.LINK_NEEDS_A_MESSAGE),
        ("attachment_text", {"chat": "t.me/city_news_test"}, errors.LINK_NEEDS_A_MESSAGE),
        ("read_around", {"chat": NEWS.chat_id}, errors.LINK_NEEDS_A_MESSAGE),
        ("read_around", {"chat": "t.me/+AbCdEf123"}, errors.INVITE_OR_PHONE_LINK),
        ("read_messages", {"chat": "t.me/addstickers/Pack"}, errors.LINK_NAMES_NO_CHAT),
    ],
)
async def test_a_conflict_opens_no_client(
    tmp_path: Path, tool: str, arguments: dict[str, Any], text: str
) -> None:
    result, requests = await run(tmp_path, tool, arguments)
    assert result == (True, text)
    assert requests == []


async def test_messages_without_a_link_keep_their_own_refusal(tmp_path: Path) -> None:
    (failed, text), _ = await run(tmp_path, "attachment_text", {"chat": NEWS.chat_id})
    assert failed and text == "Give between 1 and 3 message numbers."


async def test_equal_numbers_pass(tmp_path: Path) -> None:
    plain = await run(tmp_path, "attachment_text", {"chat": NEWS.chat_id, "messages": [900, 901]})
    assert await run(tmp_path, "attachment_text", {"chat": LINK, "messages": [900, 901]}) == plain


async def test_messages_as_json_text_still_conflict(tmp_path: Path) -> None:
    result, requests = await run(tmp_path, "view_picture", {"chat": LINK, "messages": "[901]"})
    assert result == (True, errors.link_conflict("message", 900, "messages", "901"))
    assert requests == []


async def test_a_topic_name_is_not_compared(tmp_path: Path) -> None:
    arguments = {"chat": "t.me/city_news_test/5/900", "topic": "Board"}
    (failed, text), _ = await run(tmp_path, "read_messages", arguments)
    assert not failed and text.endswith(errors.link_message_not_used(900))


# --- comment links -----------------------------------------------------------------------------

POST = ChatInfoPost = NEWS  # the post channel is the scene's chat
COMMENT_LINK = "https://t.me/city_news_test/900?comment=77"


def _with_comments() -> Any:
    import dataclasses

    from tg_reader.telegram.models import ChatKind

    fake = scene()
    channel = dataclasses.replace(NEWS, kind=ChatKind.CHANNEL, forum=False)
    fake.dialogs = [channel, BOOKS]
    start = datetime.datetime(2026, 12, 20, tzinfo=datetime.UTC)
    fake.messages[channel.chat_id] = [
        dataclasses.replace(
            message(900, channel), date=start, comments=80, comments_group=BOOKS.chat_id
        )
    ]
    fake.comments[(channel.chat_id, 900)] = [message(n, BOOKS) for n in range(80, 40, -1)]
    return fake


async def test_a_comment_link_starts_at_the_comment(tmp_path: Path) -> None:
    fake = _with_comments()
    failed, text = await answer(
        serve(fake, tmp_path), "read_replies", {"chat": COMMENT_LINK, "limit": 3}
    )
    assert not failed, text
    assert [line[:4] for line in text.split("\n") if line.startswith("#7")] == [
        "#77 ",
        "#76 ",
        "#75 ",
    ]
    assert text.endswith("\n\n" + errors.link_newer_comments(77))


async def test_an_own_before_message_wins_over_the_comment(tmp_path: Path) -> None:
    fake = _with_comments()
    arguments = {"chat": COMMENT_LINK, "limit": 2, "before_message": 60}
    failed, text = await answer(serve(fake, tmp_path), "read_replies", arguments)
    assert not failed and "#59 " in text and "#60 " not in text
    assert errors.link_newer_comments(77) not in text


async def test_the_last_comment_number_adds_no_paging(tmp_path: Path) -> None:
    fake = _with_comments()
    link = "https://t.me/city_news_test/900?comment=2147483647"
    failed, text = await answer(serve(fake, tmp_path), "read_replies", {"chat": link})
    assert not failed and "#80 " in text and "newer comments" not in text


@pytest.mark.parametrize("tool", sorted(set(MESSAGE_TOOLS) - {"read_replies"}))
async def test_other_message_tools_refuse_a_comment_link(tmp_path: Path, tool: str) -> None:
    result, requests = await run(tmp_path, tool, {"chat": COMMENT_LINK})
    assert result == (True, errors.link_comment_refused(77, 900))
    assert requests == []


async def test_a_whole_chat_tool_uses_the_channel_of_a_comment_link(tmp_path: Path) -> None:
    (failed, text), _ = await run(tmp_path, "read_messages", {"chat": COMMENT_LINK})
    assert not failed and errors.link_message_not_used(900) in text


# --- every printed link works as input ---------------------------------------------------------


@pytest.mark.parametrize("chat", [NEWS, BOOKS], ids=["public", "private"])
async def test_every_printed_link_opens_its_message(tmp_path: Path, chat: Any) -> None:
    (_, text), _ = await run(tmp_path, "read_messages", {"chat": chat.chat_id})
    printed = [line for line in text.split("\n") if line.startswith("https://t.me/")]
    assert printed
    for link in printed:
        (failed, around), _ = await run(tmp_path, "read_around", {"chat": link})
        assert not failed, around
        assert f"{link}" in around and "(this message)" in around


async def test_a_printed_comment_link_opens_in_read_replies(tmp_path: Path) -> None:
    server = serve(_with_comments(), tmp_path)
    _, text = await answer(server, "read_replies", {"chat": LINK, "limit": 100})
    printed = next(line for line in text.split("\n") if "?comment=" in line and "77" in line)
    failed, again = await answer(server, "read_replies", {"chat": printed})
    assert not failed and "#77 " in again, again


async def test_a_chat_named_with_tg_and_a_colon_is_still_found_by_name(tmp_path: Path) -> None:
    import dataclasses

    fake = scene()
    fake.dialogs.append(dataclasses.replace(BOOKS, chat_id=-1001234567899, name="TG: Team updates"))
    failed, text = await answer(serve(fake, tmp_path), "unread_chats", {"chat": "TG: Team updates"})
    assert not failed and "TG: Team updates" in text and "No chat matches" not in text, text


@pytest.mark.parametrize("extra", [{}, {"per_chat": 2}])
async def test_no_line_when_no_chat_matched(tmp_path: Path, extra: dict[str, int]) -> None:
    arguments = {"chat": "https://t.me/other_club_test/900", **extra}
    (failed, text), _ = await run(tmp_path, "unread_chats", arguments)
    assert not failed and text == errors.no_chat_matches("@other_club_test")


async def test_a_chat_name_cannot_remove_the_line(tmp_path: Path) -> None:
    import dataclasses

    fake = scene()
    fake.dialogs[0] = dataclasses.replace(NEWS, name="No chat matches")
    failed, text = await answer(serve(fake, tmp_path), "unread_chats", {"chat": LINK})
    assert not failed and text.endswith("\n\n" + errors.link_message_not_used(900)), text
