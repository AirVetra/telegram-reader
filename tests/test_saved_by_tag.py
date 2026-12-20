"""Service of `saved_by_tag` (spec 024, tech spec 2.4, 4.1): checks before any connection,
access before any tag request, the tag rules, then one tag search.

Synthetic names and tags only.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import (
    ChatExcluded,
    ChatNotFound,
    InvalidInput,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import HIDDEN_FORWARD, ChatInfo, ChatKind, MessageInfo, SavedTag
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", "anna_test", False)
BORIS = ChatInfo(43, ChatKind.PERSON, "Boris Test", "boris_test", False)
READ_LATER = SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2)
FIRE = SavedTag(key="e:🔥", emoji="🔥", title=None, count=1)
MSG_11 = MessageInfo(11, NOW - datetime.timedelta(hours=1), "Test User", None, "Trip plan")
MSG_10 = MessageInfo(
    10,
    NOW - datetime.timedelta(hours=2),
    "Test User",
    None,
    "Pasta recipe",
    forward="forwarded from Boris Test",
    forward_source=BORIS,
)
TAG_CALLS = ("list_saved_tags", "search_tagged")


async def no_sleep(_: float) -> None:
    return None


def scene(*chats: ChatInfo) -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = list(chats) if chats else [ANNA, BORIS, SAVED]
    fake.saved_tags = [READ_LATER, FIRE]
    fake.messages[SAVED.chat_id] = [MSG_11, MSG_10]
    fake.message_tags = {11: ("e:⭐", "e:🔥"), 10: ("e:⭐",)}
    return fake


async def run(
    fake: FakeTelegram,
    tag: str = "Read later",
    path: Path | None = None,
    *,
    words: str | None = None,
    limit: int = 20,
    before: str | None = None,
) -> service.TaggedResult:
    return await service.saved_by_tag(
        tag, words, limit, before, lambda _c: fake, FloodWaiter(no_sleep), path
    )


def tag_requests(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls if name in TAG_CALLS]


def excluded(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "excluded-chats.txt"
    path.write_text(text, encoding="utf-8")
    return path


async def test_excluded_saved_messages_sends_no_tag_request(tmp_path: Path) -> None:
    fake = scene()
    with pytest.raises(ChatExcluded):
        await run(fake, path=excluded(tmp_path, f"{SAVED.chat_id}\n"))
    assert tag_requests(fake) == []


async def test_excluded_by_people_folder_sends_no_tag_request(tmp_path: Path) -> None:
    fake = scene()
    fake.folders = [FolderRule("Work", contacts=True, non_contacts=True)]
    with pytest.raises(ChatExcluded):
        await run(fake, path=excluded(tmp_path, "folder: Work\n"))
    assert tag_requests(fake) == []


@pytest.mark.parametrize("limit", [0, -3])
async def test_limit_below_one_refused_before_connection(limit: int) -> None:
    fake = scene()
    with pytest.raises(InvalidInput) as caught:
        await run(fake, limit=limit)
    assert errors.mcp_message_for(caught.value) == errors.ASK_FOR_ONE_RESULT
    assert fake.calls == []


async def test_bad_before_refused_before_connection() -> None:
    fake = scene()
    with pytest.raises(InvalidInput) as caught:
        await run(fake, before="yesterday")
    assert errors.mcp_message_for(caught.value) == errors.BAD_BEFORE
    assert fake.calls == []


def test_validate_tagged_cuts_at_fifty() -> None:
    assert service.validate_tagged(51, None) == (50, None)
    assert service.validate_tagged(1, None) == (1, None)


async def test_no_saved_messages_chat_gives_tag_not_found_and_no_request() -> None:
    fake = scene(ANNA)
    with pytest.raises(InvalidInput) as caught:
        await run(fake, " Read later ")
    assert errors.mcp_message_for(caught.value) == errors.tag_not_found("Read later")
    assert tag_requests(fake) == []


async def test_unknown_tag_sends_no_search() -> None:
    fake = scene()
    with pytest.raises(InvalidInput) as caught:
        await run(fake, "Cooking ")
    assert errors.mcp_message_for(caught.value) == errors.tag_not_found("Cooking")
    assert tag_requests(fake) == ["list_saved_tags"]


async def test_ambiguous_tag_sends_no_search() -> None:
    fake = scene()
    fake.saved_tags = [
        SavedTag(key="c:1", emoji=None, title="Ideas", count=1),
        SavedTag(key="c:2", emoji=None, title="Ideas", count=1),
    ]
    with pytest.raises(InvalidInput) as caught:
        await run(fake, "Ideas")
    assert errors.mcp_message_for(caught.value) == errors.more_than_one_tag("Ideas")
    assert tag_requests(fake) == ["list_saved_tags"]


async def test_search_gets_the_tag_words_limit_and_before() -> None:
    fake = scene()
    result = await run(fake, "⭐", words="Pasta", limit=5, before="2026-12-18 11:30:00+00:00")
    searches = [args for name, args in fake.calls if name == "search_tagged"]
    before = datetime.datetime(2026, 12, 18, 11, 30, tzinfo=datetime.UTC)
    assert searches == [(SAVED.chat_id, "e:⭐", "Pasta", 5, before)]
    assert [m.id for m in result.page.messages] == [10]
    assert result.words == "Pasta"
    assert result.limited is True
    assert result.tag == READ_LATER


async def test_blank_words_count_as_none() -> None:
    result = await run(scene(), words="  ")
    assert result.words is None
    assert result.limited is False


async def test_messages_carry_tag_labels_in_tag_order() -> None:
    result = await run(scene())
    assert [(m.id, m.tags) for m in result.page.messages] == [
        (11, ("⭐ Read later", "🔥")),
        (10, ("⭐ Read later",)),
    ]


async def test_tags_line_follows_the_tags_action_order() -> None:
    # Telegram lists the fire tag (1 message) before "Read later" (2); the tags action shows
    # most messages first, so the labels must come in that order too (decision 5 (v)).
    fake = scene()
    fake.saved_tags = [FIRE, READ_LATER]
    result = await run(fake)
    assert result.page.messages[0].tags == ("⭐ Read later", "🔥")


async def test_forward_from_excluded_chat_is_hidden(tmp_path: Path) -> None:
    result = await run(scene(), path=excluded(tmp_path, f"{BORIS.chat_id}\n"))
    assert result.page.messages[1].forward == HIDDEN_FORWARD


async def test_session_ended_clears_session_and_signs_out() -> None:
    fake = scene()
    fake.errors["search_tagged"] = SessionEnded("AuthKeyUnregistered")
    with pytest.raises(SignInInvalid):
        await run(fake)
    kept = secrets_store.load()
    assert kept is not None
    assert kept.session is None


async def test_chat_not_found_from_reader_names_saved_messages() -> None:
    fake = scene()
    fake.errors["search_tagged"] = TgError("ChatNotFound")
    with pytest.raises(ChatNotFound):
        await run(fake)
