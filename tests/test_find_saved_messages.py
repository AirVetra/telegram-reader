"""`find_chats` finds the owner's Saved Messages by the name every other answer shows.

Telegram names that chat after the owner. Fake Telegram only.
"""

from pathlib import Path

from fakes import FakeTelegram

from tg_reader import formatting, secrets_store, service
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter

SAVED = ChatInfo(11, ChatKind.SAVED_MESSAGES, "Owner Own Name", "owner_test", False)
FAN = ChatInfo(12, ChatKind.PERSON, "Saved Messages Fan", None, False, contact=True)
GROUP = ChatInfo(-4, ChatKind.GROUP, "Club", None, False)


async def no_sleep(_: float) -> None:
    return None


async def find(text: str, path: Path | None = None) -> service.FindResult:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    fake = FakeTelegram()
    fake.dialogs = [SAVED, FAN, GROUP]
    return await service.find_chats(text, lambda _c: fake, FloodWaiter(no_sleep), path)


async def test_saved_messages_is_found_by_that_name_and_shown_with_it() -> None:
    result = await find("Saved Messages")
    assert [chat.chat_id for chat in result.chats] == [11, 12]
    lines = formatting.find_chats_text(result, "Saved Messages").splitlines()
    assert "11  saved messages  Saved Messages  @owner_test" in lines
    assert "12  person  Saved Messages Fan" in lines


async def test_part_of_the_name_in_any_case_finds_it() -> None:
    assert [chat.chat_id for chat in (await find("saved")).chats] == [11, 12]
    assert [chat.chat_id for chat in (await find("  SAVED   messages ")).chats] == [11, 12]


async def test_the_owners_own_at_name_still_finds_it() -> None:
    assert [chat.chat_id for chat in (await find("@owner_test")).chats] == [11]


async def test_the_name_telegram_gives_is_no_longer_matched_as_it_is_not_shown() -> None:
    result = await find("Owner Own Name")
    assert result.chats == []
    assert formatting.find_chats_text(result, "Owner Own Name") == (
        'No chat matches "Owner Own Name".'
    )


async def test_an_excluded_saved_messages_stays_hidden(tmp_path: Path) -> None:
    excluded = tmp_path / "excluded-chats.txt"
    excluded.write_text("11\n", encoding="utf-8")
    assert [chat.chat_id for chat in (await find("Saved Messages", excluded)).chats] == [12]
