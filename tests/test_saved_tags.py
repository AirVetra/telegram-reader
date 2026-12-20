"""Service of `saved_tags` (spec 024, tech spec 2.4, 4.1): access first, then the one tag request.

Synthetic names and tags only.
"""

from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import ChatExcluded, ExclusionListProblem
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, SavedTag
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
SAVED = ChatInfo(7, ChatKind.SAVED_MESSAGES, "Test User", None, False)
ANNA = ChatInfo(42, ChatKind.PERSON, "Anna Test", "anna_test", False)
READ_LATER = SavedTag(key="e:⭐", emoji="⭐", title="Read later", count=2)
FIRE = SavedTag(key="e:🔥", emoji="🔥", title=None, count=1)


async def no_sleep(_: float) -> None:
    return None


def scene(*chats: ChatInfo) -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = list(chats) if chats else [ANNA, SAVED]
    fake.saved_tags = [FIRE, READ_LATER]
    return fake


async def run(fake: FakeTelegram, path: Path | None = None) -> service.SavedTagsResult:
    return await service.saved_tags(lambda _c: fake, FloodWaiter(no_sleep), path)


def tag_requests(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls if name == "list_saved_tags"]


def excluded(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "excluded-chats.txt"
    path.write_text(text, encoding="utf-8")
    return path


async def test_excluded_saved_messages_sends_no_tag_request(tmp_path: Path) -> None:
    fake = scene()
    with pytest.raises(ChatExcluded):
        await run(fake, excluded(tmp_path, f"{SAVED.chat_id}\n"))
    assert tag_requests(fake) == []


async def test_access_check_comes_before_tag_request(tmp_path: Path) -> None:
    # Excluded through a folder that includes every person by type (Saved Messages is one).
    fake = scene()
    fake.folders = [FolderRule("Work", contacts=True, non_contacts=True)]
    with pytest.raises(ChatExcluded):
        await run(fake, excluded(tmp_path, "folder: Work\n"))
    assert tag_requests(fake) == []


async def test_broken_exclusion_list_answers_its_text(tmp_path: Path) -> None:
    fake = scene()
    with pytest.raises(ExclusionListProblem) as caught:
        await run(fake, excluded(tmp_path, "# a\nClient Project X\n"))
    assert errors.mcp_message_for(caught.value) == (
        "The exclusion list has a problem on line 2: no chat number. "
        "Nothing can be read until it is fixed."
    )
    assert tag_requests(fake) == []


async def test_no_saved_messages_chat_gives_no_tags_and_no_request() -> None:
    fake = scene(ANNA)
    result = await run(fake)
    assert result.tags == ()
    assert tag_requests(fake) == []


async def test_review_mode_on_sends_the_tag_request(tmp_path: Path) -> None:
    # The gate never closes Saved Messages.
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    fake = scene()
    result = await run(fake, tmp_path / "excluded-chats.txt")
    assert result.tags == (READ_LATER, FIRE)
    assert tag_requests(fake) == ["list_saved_tags"]


async def test_tags_sorted_most_messages_first() -> None:
    fake = scene()
    one = SavedTag(key="e:🍝", emoji="🍝", title=None, count=1)
    fake.saved_tags = [FIRE, READ_LATER, one]
    result = await run(fake)
    assert result.tags == (READ_LATER, FIRE, one)  # ties keep Telegram's order
