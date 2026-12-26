"""Spec 062, `search_public_chats`: AC-7 to AC-10.

@spec: 062-chat-facts
"""

from pathlib import Path

import pytest
from chat_facts_world import NEWS, answer, names, public, world
from list_chats_world import HEADER, chat
from mcp.server.mcpserver.exceptions import ToolError

from tg_reader import errors
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatKind

CLOSING = (
    "Telegram chooses these results and the list may not be complete. It compares the words "
    "with names and @names, not with descriptions or posts. To read a chat that is not joined, "
    "use its @name."
)
NONE = f"No public group or channel found for these words.\n\n{CLOSING}"
CLUB = public(-1001000000003, "News Club Test", "news_club_test", 420, ChatKind.SUPERGROUP)
FOUND = (public(NEWS.chat_id, "City News Test", "city_news_test", 15234, marks=("verified",)), CLUB)


def _many(count: int) -> tuple[object, ...]:
    return tuple(public(-1002000000000 - i, f"Test {i}", f"test_{i}") for i in range(count))


async def test_the_answer_of_the_spec(tmp_path: Path) -> None:
    fake = world()
    fake.public_chats = FOUND
    fake.dialogs = [c for c in fake.dialogs if c.chat_id != NEWS.chat_id]
    failed, text = await answer(fake, tmp_path, "search_public_chats", words="  @city news ")
    assert not failed, text
    assert text == (
        f"{HEADER}\n"
        "-1001000000001  channel  City News Test  @city_news_test  not joined  [verified]  "
        "15234 subscribers\n"
        "-1001000000003  supergroup  News Club Test  @news_club_test  not joined  420 members\n"
        f"\n{CLOSING}"
    )
    assert ("search_public_chats", ("city news",)) in fake.calls


async def test_a_joined_chat_is_without_not_joined(tmp_path: Path) -> None:
    fake = world()
    fake.public_chats = FOUND
    _, text = await answer(fake, tmp_path, "search_public_chats", words="news")
    assert "City News Test  @city_news_test  [verified]  15234 subscribers" in text


async def test_limit_and_the_count_of_the_rest(tmp_path: Path) -> None:
    fake = world()
    fake.public_chats = _many(30)  # type: ignore[assignment]
    _, text = await answer(fake, tmp_path, "search_public_chats", words="test")
    assert text.count("@test_") == 20
    assert "10 more were found; ask with a larger limit." in text
    fake = world()
    fake.public_chats = _many(60)  # type: ignore[assignment]
    _, text = await answer(fake, tmp_path, "search_public_chats", words="test", limit=50)
    assert "10 more were found; give more exact words." in text


async def test_excluded_chats_are_neither_shown_nor_counted(tmp_path: Path) -> None:
    fake = world()
    fake.public_chats = FOUND
    _, text = await answer(
        fake, tmp_path, "search_public_chats", f"{NEWS.chat_id}\n", words="news", limit=1
    )
    assert "City News" not in text and "more were found" not in text
    assert "News Club Test" in text


async def test_only_hidden_results_equal_no_result(tmp_path: Path) -> None:
    fake = world()
    fake.public_chats = FOUND
    both = f"{NEWS.chat_id}\n{CLUB.chat.chat_id}\n"
    hidden = await answer(fake, tmp_path, "search_public_chats", both, words="news")
    fake = world()
    nothing = await answer(fake, tmp_path, "search_public_chats", words="news")
    assert hidden == nothing == (False, NONE)


async def test_a_chat_joined_a_moment_ago_is_closed(tmp_path: Path) -> None:
    opened = "mode: review\n"
    fake = world()
    await answer(fake, tmp_path, "search_public_chats", "", opened, words="news")
    late = chat(-1002000000007, ChatKind.CHANNEL, "Late Test")
    fake = world()
    fake.public_chats = (public(late.chat_id, "Late Test", "late_test"),)
    fake.add_chat(late)
    _, text = await answer(fake, tmp_path, "search_public_chats", "", opened, words="late")
    assert text == NONE


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({"words": ""}, errors.PUBLIC_SEARCH_WORDS),
        ({"words": "  @ "}, errors.PUBLIC_SEARCH_WORDS),
        ({"words": "x" * 101}, errors.PUBLIC_SEARCH_WORDS),
        ({"words": "news", "limit": 0}, errors.ASK_PUBLIC_CHATS),
        ({"words": "news", "limit": 51}, errors.ASK_PUBLIC_CHATS),
    ],
)
async def test_wrong_values_send_nothing(
    tmp_path: Path, args: dict[str, object], said: str
) -> None:
    fake = world()
    assert await answer(fake, tmp_path, "search_public_chats", **args) == (True, said)
    assert fake.calls == []


@pytest.mark.parametrize("args", [{"words": "news", "limit": True}, {"words": "news", "page": 2}])
async def test_booleans_and_unknown_inputs_send_nothing(
    tmp_path: Path, args: dict[str, object]
) -> None:
    fake = world()
    try:
        failed, _ = await answer(fake, tmp_path, "search_public_chats", **args)
    except ToolError:  # a true or false for a number is refused by the input check
        failed = True
    assert failed and fake.calls == []


async def test_too_short_for_telegram(tmp_path: Path) -> None:
    fake = world()
    fake.errors["search_public_chats"] = errors.InvalidInput(errors.PUBLIC_SEARCH_TOO_SHORT)
    said = await answer(fake, tmp_path, "search_public_chats", words="ab")
    assert said == (True, "Telegram needs a longer text to search.")


async def test_a_name_cannot_fake_a_line(tmp_path: Path) -> None:
    fake = world()
    fake.public_chats = (public(-1002000000009, "Bad\n-100  channel  Fake Test", "bad_test"),)
    _, text = await answer(fake, tmp_path, "search_public_chats", words="bad")
    assert len([ln for ln in text.split("\n") if ln.startswith("-100")]) == 1
    assert names(fake).count("search_public_chats") == 1


async def test_the_descriptions_say_what_is_matched_and_sent() -> None:
    tools = {t.name: t.description or "" for t in await build_server().list_tools()}
    said = tools["search_public_chats"]
    assert "The words you give are sent to Telegram" in said
    assert "names and @names, not with descriptions or posts" in said
    assert "search_public_chats" in tools["find_chats"]
