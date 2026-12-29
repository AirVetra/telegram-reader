"""Spec 062, `chat_info`: a linked chat that is excluded or closed is never named, and nothing
of the people or the invite link reaches the answer (AC-4 to AC-6).

@spec: 062-chat-facts
"""

from dataclasses import replace
from pathlib import Path

import pytest
from chat_facts_world import GARDEN, NEWS, TALK, answer, names, world
from list_chats_world import chat, lists, no_sleep

from tg_reader import secrets_store
from tg_reader.access import Access
from tg_reader.errors import SessionEnded
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatFacts, ChatInfo, ChatKind

HIDDEN = "a hidden chat"
EXCLUDED = f"{TALK.chat_id}\n"
FORMS = [
    "@city_talk_test",
    "(@city_talk_test),",
    "@City_Talk_Test!",
    "t.me/city_talk_test",
    "https://t.me/city_talk_test/5.",
    "tg://resolve?domain=city_talk_test",
    "Chat:t.me/x,(@city_talk_test)",
    "Talk:@city_talk_test",
    "City Talk Test",
    "(CITY TALK TEST)",
    "City\nTalk  Test.",
    "_@city_talk_test_",
    "@city_talk_test__",
    "_City Talk Test_",
]


def _facts(about: str, **extra: object) -> ChatFacts:
    return ChatFacts(about=about, members=1, linked=TALK, **extra)  # type: ignore[arg-type]


def _leaks(text: str) -> bool:
    low = " ".join(text.casefold().split())
    return "city_talk" in low or "city talk" in low or str(TALK.chat_id) in low


@pytest.mark.parametrize("form", FORMS)
async def test_an_excluded_linked_chat_outside_the_list_is_not_named(
    tmp_path: Path, form: str
) -> None:
    fake = world(news=_facts(f"Join {form} now"))
    failed, text = await answer(fake, tmp_path, "chat_info", EXCLUDED, chat=NEWS.chat_id)
    assert not failed, text
    assert not _leaks(text), text
    assert "Discussion group: a hidden chat" in text
    assert HIDDEN in text.split("Description:")[1].split("Subscribers")[0]


async def test_the_linked_chat_closed_by_an_excluded_folder(tmp_path: Path) -> None:
    fake = world(news=_facts("Talk to @city_talk_test"))
    fake.folders = [_folder("Private Test", TALK.chat_id)]
    _, text = await answer(fake, tmp_path, "chat_info", "folder: Private Test\n", chat=NEWS.chat_id)
    assert not _leaks(text), text


async def test_the_linked_chat_closed_by_the_gate_after_a_late_join(tmp_path: Path) -> None:
    fake = world(news=_facts("Talk to @city_talk_test"))
    opened = f"mode: review\n{NEWS.chat_id}\n"
    await answer(fake, tmp_path, "chat_info", "", opened, chat=NEWS.chat_id)
    fake.add_chat(replace(TALK, joined=True))  # joined a moment ago
    fake.calls.clear()
    _, text = await answer(fake, tmp_path, "chat_info", "", opened, chat=NEWS.chat_id)
    assert not _leaks(text), text
    assert "Discussion group: a hidden chat" in text
    assert names(fake).count("chat_facts") == 1


async def test_the_linked_chat_with_an_unchecked_topic_line(tmp_path: Path) -> None:
    fake = world(news=_facts("Talk to @city_talk_test"))
    _, text = await answer(
        fake, tmp_path, "chat_info", f"topic: {TALK.chat_id} 7\n", chat=NEWS.chat_id
    )
    assert "Discussion group: a hidden chat" in text
    assert not _leaks(text), text


async def test_an_address_of_another_excluded_chat_is_replaced(tmp_path: Path) -> None:
    fake = world(garden=ChatFacts(about="See @city_news_test and t.me/city_news_test"))
    _, text = await answer(fake, tmp_path, "chat_info", f"{NEWS.chat_id}\n", chat=-1001000000004)
    assert "city_news" not in text
    assert "See a hidden chat and a hidden chat" in text


async def test_a_cut_cannot_show_a_part_of_a_hidden_name(tmp_path: Path) -> None:
    fake = world(news=_facts("x" * 1990 + " @city_talk_test end"))
    _, text = await answer(fake, tmp_path, "chat_info", EXCLUDED, chat=NEWS.chat_id)
    assert "city" not in text.split("Description:")[1].split("Subscribers")[0]


async def test_an_open_linked_chat_is_named(tmp_path: Path) -> None:
    fake = world(news=_facts("Talk to @city_talk_test, City Talk Test"))
    _, text = await answer(fake, tmp_path, "chat_info", chat=NEWS.chat_id)
    assert "Talk to @city_talk_test, City Talk Test" in text


def _folder(title: str, chat_id: int):  # type: ignore[no-untyped-def]
    from tg_reader.access import FolderRule

    return FolderRule(title, included_ids=frozenset({chat_id}))


# --- forms that kept a hidden name ------------------------------------------------------------


def _about(text: str) -> str:
    return text.split("Description:")[1].split("Subscribers")[0]


async def _linked_hidden(tmp_path: Path, about: str, linked: ChatInfo = TALK) -> str:
    fake = world(news=ChatFacts(about=about, members=1, linked=linked))
    failed, text = await answer(fake, tmp_path, "chat_info", EXCLUDED, chat=NEWS.chat_id)
    assert not failed, text
    return _about(text)


SLASHED = [
    "News/@city_talk_test",
    "@city_news_test/@city_talk_test",
    "(News/@city_talk_test).",
    "a/b/@City_Talk_Test/c",
    "News/＠city_talk_test",
    "News/@city_talk_test_",
    "Новости/@city_talk_test",
    "新闻/@city_talk_test新闻",
    "news.example/@city_talk_test",
    "News/https://a.example/@city_talk_test",
    "https://t.me/@city_talk_test",
    "https://a.example/page?u=@city_talk_test",
    "https://@city_talk_test/x",
    "@one_test,@city_talk_test;@two_test",
]


@pytest.mark.parametrize("form", SLASHED)
async def test_an_at_name_after_a_slash_is_replaced(tmp_path: Path, form: str) -> None:
    about = await _linked_hidden(tmp_path, f"Join {form} now")
    assert "city_talk" not in about.casefold(), about
    assert HIDDEN in about


@pytest.mark.parametrize(
    "form", ["News/@garden_test", "@one_test/@Garden_Test", "x/＠garden_test_"]
)
async def test_another_hidden_chat_after_a_slash_is_replaced(tmp_path: Path, form: str) -> None:
    fake = world(news=ChatFacts(about=f"See {form} now", members=1))
    fake.dialogs = [
        replace(c, username="garden_test") if c.chat_id == GARDEN.chat_id else c
        for c in fake.dialogs
    ]
    _, text = await answer(fake, tmp_path, "chat_info", f"{GARDEN.chat_id}\n", chat=NEWS.chat_id)
    assert "garden_test" not in _about(text).casefold(), text


async def test_a_web_path_of_another_site_may_keep_an_at_name(tmp_path: Path) -> None:
    fake = world(news=ChatFacts(about="(https://a.example/@garden_test) here", members=1))
    fake.dialogs = [
        replace(c, username="garden_test") if c.chat_id == GARDEN.chat_id else c
        for c in fake.dialogs
    ]
    _, text = await answer(fake, tmp_path, "chat_info", f"{GARDEN.chat_id}\n", chat=NEWS.chat_id)
    assert "(https://a.example/@garden_test) here" in text


@pytest.mark.parametrize(
    "name",
    [
        "Secret Circle @city_talk_test",
        "Secret Circle | t.me/city_talk_test",
        "Secret Circle https://t.me/city_talk_test/5",
        "Secret Circle (@city_talk_test)",
    ],
)
@pytest.mark.parametrize("lead", ["Join ", "[", "讨论 "])
async def test_a_name_that_holds_an_address_is_replaced_whole(
    tmp_path: Path, name: str, lead: str
) -> None:
    about = await _linked_hidden(tmp_path, f"{lead}{name}. Welcome", replace(TALK, name=name))
    assert "secret circle" not in about.casefold(), about


@pytest.mark.parametrize(
    "form",
    [
        "city_talk_test",
        "CITY_TALK_TEST.",
        "(city_talk_test)",
        "см.city_talk_test",
        "城city_talk_test城",
        "_city_talk_test_",
        "＠city_talk_test",
        "t.me / city_talk_test",
        "T.ME/ city_talk_test",
        "telegram.me /city_talk_test",
        "-1001000000002",
        "1000000002",
        "id:1000000002,",
        "c/1000000002/5",
        "чат-1001000000002",
    ],
)
async def test_the_username_and_number_of_a_hidden_linked_chat(tmp_path: Path, form: str) -> None:
    about = await _linked_hidden(tmp_path, f"Join {form} now")
    low = about.casefold()
    assert "city_talk" not in low and "1000000002" not in low, about
    assert HIDDEN in about


async def test_every_username_of_the_linked_chat(tmp_path: Path) -> None:
    linked = replace(TALK, usernames=("city_talk_test", "town_talk_test"))
    about = await _linked_hidden(tmp_path, "Or town_talk_test today", linked)
    assert "town_talk" not in about, about


async def test_a_longer_word_or_number_is_not_the_hidden_one(tmp_path: Path) -> None:
    about = await _linked_hidden(tmp_path, "city_talk_tester 10000000021 and 21000000002")
    assert "city_talk_tester 10000000021 and 21000000002" in about


@pytest.mark.parametrize(
    ("name", "about", "gone"),
    [
        ("Городской чат", "Наш Городской чат здесь", "Городской чат"),
        ("City Talk", "欢迎City Talk欢迎", "City Talk"),
        ("城市讨论", "加入城市讨论群", "城市讨论"),
    ],
)
async def test_a_name_next_to_another_script(
    tmp_path: Path, name: str, about: str, gone: str
) -> None:
    said = await _linked_hidden(tmp_path, about, replace(TALK, name=name))
    assert gone not in said, said


async def test_a_guessed_kind_is_checked_for_both_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = replace(TALK, name="", username=None, kind=ChatKind.CHANNEL, kind_known=False)
    real = Access.is_unavailable

    def only_as_a_supergroup(self: Access, chat: ChatInfo) -> bool:
        if chat.chat_id == TALK.chat_id:
            return chat.kind is ChatKind.SUPERGROUP
        return real(self, chat)

    monkeypatch.setattr(Access, "is_unavailable", only_as_a_supergroup)
    fake = world(news=ChatFacts(members=1, linked=linked))
    _, text = await answer(fake, tmp_path, "chat_info", chat=NEWS.chat_id)
    assert "Discussion group: a hidden chat" in text


@pytest.mark.parametrize(
    "form",
    [
        "t.me / garden_test",
        "https://t.me/ garden_test",
        "（News/@garden_test）",
        "[@one_test|news/@garden_test]",
        "@one_test/@garden_test/@two_test",
        "频道/@garden_test频道",
        "News/@garden\u200b_test",
    ],
)
async def test_neighbouring_forms_of_another_hidden_chat(tmp_path: Path, form: str) -> None:
    fake = world(news=ChatFacts(about=f"See {form} now", members=1))
    fake.dialogs = [
        replace(c, username="garden_test") if c.chat_id == GARDEN.chat_id else c
        for c in fake.dialogs
    ]
    _, text = await answer(fake, tmp_path, "chat_info", f"{GARDEN.chat_id}\n", chat=NEWS.chat_id)
    assert "garden" not in _about(text).casefold(), text


@pytest.mark.parametrize("form", ["t.me / open_test", "News/@open_test", "@open_test"])
async def test_the_same_forms_of_an_open_chat_stay(tmp_path: Path, form: str) -> None:
    fake = world(news=ChatFacts(about=f"See {form} now", members=1))
    _, text = await answer(fake, tmp_path, "chat_info", chat=NEWS.chat_id)
    assert f"See {form} now" in text


# --- the second review: every rule reads the original text, one replacement per place ---------

BOTH_EXCLUDED = f"{TALK.chat_id}\n{GARDEN.chat_id}\n"


async def _said(
    tmp_path: Path, about: str, name: str = "City Talk Test", other: str = "garden_test"
) -> str:
    """The description shown when the linked chat `name` (@city_talk_test or the @name in
    `name`) and the chat @`other` are both excluded."""
    username = "news_talk" if name == "News" else "city_talk_test"
    linked = replace(TALK, name=name, username=username)
    fake = world(news=ChatFacts(about=about, members=1, linked=linked))
    fake.dialogs = [
        replace(c, username=other) if c.chat_id == GARDEN.chat_id else c for c in fake.dialogs
    ]
    failed, text = await answer(fake, tmp_path, "chat_info", BOTH_EXCLUDED, chat=NEWS.chat_id)
    assert not failed, text
    return _about(text).strip()


@pytest.mark.parametrize(
    ("name", "about", "said"),
    [
        ("News", "Talk: @news_talk", "Talk: a hidden chat"),
        ("Garden", "Talk: @garden_test", "Talk: a hidden chat"),
        ("Me", "Talk: t.me/garden_test", "Talk: a hidden chat"),
        ("Go Go", "LetsGo Go Go", "LetsGo a hidden chat"),
        ("City Talk Test", "Id 1001000000002.", "Id a hidden chat."),
    ],
)
async def test_each_place_is_replaced_once_and_whole(
    tmp_path: Path, name: str, about: str, said: str
) -> None:
    assert await _said(tmp_path, about, name) == said


@pytest.mark.parametrize(
    ("name", "other", "about"),
    [
        ("City Talk Test", "city_news", "We are @city_news_test and @my_city_news"),
        ("News", "garden_test", "Read @city_news_test, t.me/news_daily and t.me/news/5"),
        ("News", "garden_test", "tg://resolve?domain=news or https://t.me/s/news @news"),
        ("City Talk Test", "yandex", "Write to a@yandex.ru or b.c@yandex.com"),
        (".", "garden_test", "One. Two."),
        ("News", "garden_test", "News2024 and 2News"),
        ("Art", "garden_test", "Smart start, art_club_open"),
    ],
)
async def test_nothing_that_names_no_hidden_chat_is_changed(
    tmp_path: Path, name: str, other: str, about: str
) -> None:
    assert await _said(tmp_path, about, name, other) == about


HIDDEN_FORMS = [
    "@city_talk_test",
    "＠CITY_TALK_TEST",
    "@garden_test",
    "_@garden_test_",
    "t.me/city_talk_test",
    "t.me / garden_test",
    "https://t.me/garden_test/5",
    "tg://resolve?domain=garden_test",
    "city_talk_test",
    "City Talk Test",
    "City  talk\ntest",
    "City Talk Test @city_talk_test",
    "City Talk Test|t.me/garden_test",
    "@city_talk_test,@garden_test",
    "News/@garden_test",
    "-1001000000002",
    "1001000000002",
    "1000000002",
]
OPEN_TEXTS = [
    "Plain words, with City and Talk and Test apart.",
    "@open_test t.me/open_test a@garden.example https://a.example/@garden_test",
    "Call 10000000021 or 21000000002; city_talk_tester, my_garden_test",
]


@pytest.mark.parametrize("form", HIDDEN_FORMS)
@pytest.mark.parametrize("around", ["{}", "See {} now", "({}).", "看{}看", "[{}|{}]"])
async def test_no_part_of_a_hidden_name_is_left_over(
    tmp_path: Path, form: str, around: str
) -> None:
    shown = await _said(tmp_path, around.replace("{}", form))
    assert HIDDEN in shown, shown
    rest = shown.replace(HIDDEN, "").casefold()
    for part in ("city", "talk", "test", "garden", "1000000002", "t.me", "tg:", "@", "＠"):
        assert part not in rest, shown


@pytest.mark.parametrize("about", OPEN_TEXTS)
async def test_a_text_with_only_open_chats_comes_back_unchanged(tmp_path: Path, about: str) -> None:
    assert await _said(tmp_path, about) == about


@pytest.mark.parametrize("about", ["@garden_test_.ru", "_@garden_test_.看"])
async def test_an_underscore_before_a_dot_is_not_a_domain(tmp_path: Path, about: str) -> None:
    assert "garden" not in await _said(tmp_path, about)


# --- spec 071, review: a chat joined a moment ago stands only in the description ----------------


async def test_a_new_closed_chat_in_a_description_of_a_kept_list(tmp_path: Path) -> None:
    fake = world(garden=ChatFacts(about="see @new_group_test"))
    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path, "", "mode: review\n"))
    await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    new = chat(-1001000000077, ChatKind.SUPERGROUP, "New Group Test")
    fake.add_chat(replace(new, username="new_group_test"))
    result = await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    assert "new_group" not in str(result) and HIDDEN in str(result)


@pytest.mark.parametrize("number", ["9" * 5000, "-" + "9" * 20])
async def test_a_very_long_number_is_not_found(tmp_path: Path, number: str) -> None:
    failed, text = await answer(world(), tmp_path, "chat_info", chat=number)
    assert failed and "not found" in text.casefold(), text[:200]


# --- spec 071, second review: signs before and after a name, address forms, an ended sign-in ----


@pytest.mark.parametrize("about", ["\u2764\ufe0fCity Talk Test", "City Talk Test\ufe0f!"])
async def test_a_sign_beside_the_name_of_a_hidden_linked_chat(tmp_path: Path, about: str) -> None:
    text = await _linked_hidden(tmp_path, about)
    assert not _leaks(text), text
    assert HIDDEN in text


@pytest.mark.parametrize("form", ["telegram:{}", "telegram.org/{}", "t.me,{}"])
async def test_an_address_form_of_a_chat_joined_a_moment_ago(tmp_path: Path, form: str) -> None:
    fake = world(garden=ChatFacts(about=f"see {form.format('new_group_test')}"))
    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path, "", "mode: review\n"))
    await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    new = chat(-1001000000077, ChatKind.SUPERGROUP, "New Group Test")
    fake.add_chat(replace(new, username="new_group_test"))
    result = await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    assert "new_group" not in str(result) and HIDDEN in str(result)


async def test_an_ended_sign_in_while_the_list_is_read_again(tmp_path: Path) -> None:
    fake = world(garden=ChatFacts(about="see @new_group_test"))
    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path, "", "mode: review\n"))
    await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    fake.errors["list_dialogs"] = SessionEnded("SessionEnded")
    result = await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    assert "(SessionEnded)" not in str(result), result
    stored = secrets_store.load()
    assert stored is not None and stored.session is None


# --- spec 071, last review: an unseen sign that joins a hidden name to a letter or a digit ----

PLANS = replace(
    chat(-1001000000009, ChatKind.SUPERGROUP, "Secret Plans Test"), username="secret_plans_test"
)
JOINED = [
    "Channel\u3164Secret Plans Test",
    "Secret Plans Test\u3164Channel",
    "1\ufe0fSecret Plans Test",
    "join\u3164secret_plans_test",
    "secret_plans_test\ufe0fx",
    "t.me / secret_plans_test\u3164join",
    "@secret_\ufe0fplans_test\u3164join",
    "t.me / secret_\ufe0fplans_test\u3164join",
    "join\u3164secret_\ufe0fplans_test",
]


async def _plans(tmp_path: Path, about: str, linked: ChatInfo | None) -> str:
    fake = world(news=ChatFacts(about=about, members=1, linked=linked))
    fake.dialogs.append(PLANS)
    excluded = f"{PLANS.chat_id}\n"
    failed, text = await answer(fake, tmp_path, "chat_info", excluded, chat=NEWS.chat_id)
    assert not failed, text
    return _about(text)


@pytest.mark.parametrize("about", JOINED)
async def test_a_name_joined_by_an_unseen_sign_is_hidden(tmp_path: Path, about: str) -> None:
    text = (await _plans(tmp_path, about, PLANS)).casefold()
    assert "secret" not in text and HIDDEN in text, text


async def test_a_spaced_address_of_a_chat_that_is_not_linked(tmp_path: Path) -> None:
    text = await _plans(tmp_path, "t.me / secret_plans_test\u3164join", None)
    assert "secret" not in text and HIDDEN in text, text


@pytest.mark.parametrize("form", ["tg:c/{}/c/{}", "telegram:c/{}/c/{}", "t.me,c/{},c/{}"])
async def test_a_second_chat_number_in_one_address_reads_the_list_again(
    tmp_path: Path, form: str
) -> None:
    fake = world(garden=ChatFacts(about=f"see {form.format(1000000001, 1000000077)}"))
    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path, "", "mode: review\n"))
    await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    fake.add_chat(chat(-1001000000077, ChatKind.SUPERGROUP, "New Group Test"))
    result = await server.call_tool("chat_info", {"chat": GARDEN.chat_id})
    assert "1000000077" not in str(result) and HIDDEN in str(result)


@pytest.mark.parametrize("about", JOINED[-3:-1])
async def test_signs_inside_and_after_a_name_that_is_not_linked(tmp_path: Path, about: str) -> None:
    text = await _plans(tmp_path, about, None)
    assert "plans" not in text and HIDDEN in text, text
