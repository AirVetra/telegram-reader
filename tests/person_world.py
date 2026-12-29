"""The synthetic scene of spec 071: a person with a chat, a stranger known by @name, groups that
both share with the owner, a bot, a channel, a deleted account and Saved Messages. No network."""

from dataclasses import replace
from pathlib import Path

from fakes import FakeTelegram
from list_chats_world import chat, lists, no_sleep, scene

from tg_reader import person_facts
from tg_reader.service import ChatListCache, ChatNote
from tg_reader.telegram.models import ChatInfo, ChatKind, PersonFacts
from tg_reader.waits import FloodWaiter

IVAN = replace(chat(2002, ChatKind.PERSON, "Ivan Test"), username="ivan_test", contact=False)
STRANGER = ChatInfo(3003, ChatKind.PERSON, "Olga Test", "olga_test", False, joined=False)
TALK = replace(
    chat(-1001000000002, ChatKind.SUPERGROUP, "City Talk Test", minutes=10),
    username="city_talk_test",
)
HIKING = chat(-3001, ChatKind.GROUP, "Hiking Club Test", minutes=500)
SECRET = replace(
    chat(-1001000000009, ChatKind.SUPERGROUP, "Secret Plans Test", minutes=1),
    username="secret_plans_test",
)
NEWS = replace(chat(-1001000000001, ChatKind.CHANNEL, "City News Test"), username="city_news_test")
BOT = replace(chat(7002, ChatKind.BOT, "Helper Bot Test"), username="helper_test_bot")
GONE = chat(7003, ChatKind.PERSON, "Deleted Account", deleted=True)
SAVED = replace(chat(1000, ChatKind.SAVED_MESSAGES, "Test User"), username="owner_test")


def world(*more: ChatInfo, about: str = "Product designer.") -> FakeTelegram:
    fake = scene(IVAN, TALK, HIKING, NEWS, BOT, GONE, SAVED, *more)
    fake.senders["olga_test"] = STRANGER
    fake.person_facts_by[IVAN.chat_id] = PersonFacts(
        about=about, contact=False, usernames=("ivan_test",)
    )
    fake.person_facts_by[STRANGER.chat_id] = PersonFacts(
        about=about, contact=False, usernames=("olga_test",)
    )
    fake.common_chats[IVAN.chat_id] = [HIKING.chat_id, TALK.chat_id]
    fake.common_chats[STRANGER.chat_id] = [HIKING.chat_id, TALK.chat_id]
    return fake


async def card(
    fake: FakeTelegram,
    tmp_path: Path,
    who: str | int,
    excluded: str = "",
    opened: str = "",
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> str:
    """The text of the card; a refusal raises, as in the service."""
    path = lists(tmp_path, excluded, opened)
    result = await person_facts.person_info(
        who, lambda _creds: fake, FloodWaiter(no_sleep, lambda _line: None), path, cache, note
    )
    return person_facts.person_info_answer(result).text


def names(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls]


def requested(fake: FakeTelegram) -> list[str]:
    """The requests about a person: the profile and the shared groups."""
    return [n for n in names(fake) if n in ("person_facts", "common_chats_page")]
