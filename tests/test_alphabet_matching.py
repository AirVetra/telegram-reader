"""Finding a chat by a name in Cyrillic or Latin letters (spec 033, slice 1).

`find_chats` matches when today's comparison matches OR a folded comparison matches;
exact folded matches are listed first, stable inside each group. Fake Telegram only.

@spec: 033-names-and-unread-by-name
@regression
"""

from pathlib import Path

from fakes import FakeTelegram

from tg_reader import secrets_store, service
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")


def chat(n: int, name: str, username: str | None = None, **kw: object) -> ChatInfo:
    return ChatInfo(-n, ChatKind.GROUP, name, username, False, **kw)  # type: ignore[arg-type]


async def no_sleep(_: float) -> None:
    return None


async def find(chats: list[ChatInfo], text: str, path: Path | None = None) -> service.FindResult:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = chats
    return await service.find_chats(text, lambda _c: fake, FloodWaiter(no_sleep), path)


def ids(result: service.FindResult) -> list[int]:
    return [c.chat_id for c in result.chats]


# --- the reported case, both directions --------------------------------------------------------


async def test_cyrillic_text_finds_the_latin_name() -> None:
    result = await find([chat(1, "Kino Market Test")], "Кино")
    assert ids(result) == [-1]


async def test_latin_text_finds_the_cyrillic_name() -> None:
    result = await find([chat(1, "Маркет Тест")], "market")
    assert ids(result) == [-1]


async def test_both_spellings_of_one_word_find_each_other() -> None:
    chats = [chat(1, "Kino Market Test"), chat(2, "Кино Новости")]
    assert ids(await find(chats, "кино")) == [-1, -2]
    assert ids(await find(chats, "kino")) == [-1, -2]


# --- the folded variants ------------------------------------------------------------------------


async def test_bykov_and_dmitry_and_yury_in_both_directions() -> None:
    chats = [
        chat(1, "Быков Тест"),
        chat(2, "Dmitry Test"),
        chat(3, "Дмитрий Тест"),
        chat(4, "Юрий Тест"),
    ]
    assert ids(await find(chats, "Bykov")) == [-1]
    assert ids(await find(chats, "Биков")) == []
    assert ids(await find(chats, "дмитрий")) == [-2, -3]
    assert ids(await find(chats, "Dmitry")) == [-2, -3]
    assert ids(await find(chats, "Yury")) == [-4]
    assert ids(await find(chats, "Юрий")) == [-4]


async def test_yo_and_e_spellings_match_each_other() -> None:
    chats = [chat(1, "Pyotr Test"), chat(2, "Пётр Тест"), chat(3, "Петр Тест")]
    assert ids(await find(chats, "petr")) == [-2, -3]
    assert ids(await find(chats, "Pyotr")) == [-1, -2]
    assert ids(await find(chats, "Пётр")) == [-1, -2, -3]
    assert ids(await find(chats, "Петр")) == [-2, -3]


async def test_ia_and_iya_endings_match() -> None:
    chats = [chat(1, "Мария Тест"), chat(2, "Юлия Тест")]
    assert ids(await find(chats, "Maria")) == [-1]
    assert ids(await find(chats, "Mariya")) == [-1]
    assert ids(await find(chats, "Yulia")) == [-2]
    assert ids(await find(chats, "Yuliya")) == [-2]


async def test_the_spec_double_spellings() -> None:
    chats = [
        chat(1, "Жар Тест"),
        chat(2, "Шар Тест"),
        chat(3, "Экстра Тест"),
    ]
    assert ids(await find(chats, "Zhar")) == [-1]
    assert ids(await find(chats, "Shar")) == [-2]
    assert ids(await find(chats, "Char")) == []
    assert ids(await find(chats, "Ekstra")) == [-3]


# --- today's comparison stays, as an alternative ------------------------------------------------


async def test_a_partial_word_still_matches_through_today_comparison() -> None:
    # "Mic" folds to "mik", which is not inside "michael"; the plain comparison saves it.
    result = await find([chat(1, "Michael Test")], "Mic")
    assert ids(result) == [-1]


async def test_site_and_sayt_do_not_match() -> None:
    chats = [chat(1, "Site Test"), chat(2, "Сайт Тест")]
    assert ids(await find(chats, "site")) == [-1]
    assert ids(await find(chats, "сайт")) == [-2]


# --- exact matches first -------------------------------------------------------------------------


async def test_exact_name_matches_come_first_stable_inside_groups() -> None:
    chats = [
        chat(1, "Kino Market Test"),
        chat(2, "Кино"),
        chat(3, "Kino News"),
        chat(4, "kino"),
    ]
    result = await find(chats, "kino")
    # Exact folded matches (-2 "Кино", -4 "kino") first in chat-list order, then the partials.
    assert ids(result) == [-2, -4, -1, -3]


async def test_no_exact_match_keeps_the_chat_list_order() -> None:
    chats = [chat(1, "Kino Market Test"), chat(2, "Кино Новости")]
    assert ids(await find(chats, "кино")) == [-1, -2]


# --- privacy and the unchanged parts --------------------------------------------------------------


async def test_an_excluded_chat_never_matches(tmp_path: Path) -> None:
    path = tmp_path / "excluded-chats.txt"
    path.write_text("-1\n", encoding="utf-8")
    chats = [chat(1, "Кино Тест"), chat(2, "Kino Market Test")]
    result = await find(chats, "Кино", path)
    assert ids(result) == [-2]


async def test_an_unknown_text_gives_the_same_no_match() -> None:
    result = await find([chat(1, "Kino Market Test")], "Зед")
    assert result.chats == []
    assert result.more == 0


async def test_the_at_name_path_is_unchanged() -> None:
    chats = [chat(1, "Kino Market Test", "kino_test"), chat(2, "Other", "other_test")]
    result = await find(chats, "@kino_test")
    assert ids(result) == [-1]
    # The folded name matching does not touch @name text either.
    result = await find(chats, "@Кино")
    assert ids(result) == []


# --- a text that folds to nothing -----------------------------------------------------------------


async def test_a_soft_sign_text_matches_only_todays_comparison() -> None:
    # "ь" and "ъ" fold to nothing and "ь ь" folds to one space; none may match by folding.
    chats = [
        chat(1, "Test Group"),
        chat(2, "Sign ь Test"),
        chat(3, "Sign Ъ Test"),
        chat(4, "ь"),
    ]
    assert ids(await find(chats, "ь")) == [-2, -4]
    assert ids(await find(chats, "Ъ")) == [-3]
    assert ids(await find(chats, "ь ь")) == []
