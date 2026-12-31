"""One list of hostile spellings, used on every place that hides or compares names.

A new spelling goes into `SPELLINGS`, and every place gets it. A new place that hides or
compares a name gets a test here with the same list.

Look-alike letters of another alphabet are a stated limit of free text (README, "chat_info"),
so they are used only where a spelling must never open or find a hidden chat.
"""

import dataclasses
import unicodedata
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import pytest
from default_access_world import CREDS, call, lists
from fakes import FakeTelegram, FakeTopic
from recurring_world import make_server, said, text_of_call

from tg_reader import access, chat_facts, errors, links, message_extras, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatInfo, ChatKind

USERNAME, TITLE, NUMBER = "secret_plans_test", "Café Secret Plans", 1000000009
SECRET = ChatInfo(-1_000_000_000_000 - NUMBER, ChatKind.SUPERGROUP, TITLE, USERNAME, False)
OPEN = ChatInfo(-1001, ChatKind.SUPERGROUP, "Cafégarden", "garden_club_test", False)
SECRET_TEXT = "zqsecret message"  # noqa: S105
# The signs that show nothing: zero width, joiners, soft hyphen, fillers, selectors, a tag
# character, a bidirectional mark and others.
UNSEEN = {
    "zero-width space": "\u200b",
    "zero-width joiner": "\u200d",
    "zero-width non-joiner": "\u200c",
    "soft hyphen": "\u00ad",
    "word joiner": "\u2060",
    "byte order mark": "\ufeff",
    "variation selector": "\ufe0f",
    "hangul filler": "\u3164",
    "invisible times": "\u2062",
    "mongolian separator": "\u180e",
    "grapheme joiner": "\u034f",
    "right-to-left mark": "\u200f",
    "tag character": "\U000e0041",
}


def _inside(sign: str) -> Callable[[str], str]:
    return lambda word: word[:4] + sign + word[4:]


def _full_width(word: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in word)


SPELLINGS: dict[str, Callable[[str], str]] = {
    "as written": lambda w: w,
    "capitals": str.upper,
    "swapped case": str.swapcase,
    "title case": str.title,
    "decomposed accents": lambda w: unicodedata.normalize("NFD", w),
    "full width": _full_width,
    **{name: _inside(sign) for name, sign in UNSEEN.items()},
    "unseen before an accent": lambda w: "".join(
        "\u200b" + c if unicodedata.combining(c) else c for c in unicodedata.normalize("NFD", w)
    ),
}
LOOK_ALIKE: dict[str, Callable[[str], str]] = {
    "cyrillic look-alikes": lambda w: w.translate(str.maketrans("aceop", "асеор")),
    "latin to cyrillic sounds": lambda w: "кафе секрет планс" if " " in w else "сецрет_планс_тест",
    "combining mark added": lambda w: w[:2] + "\u0301" + w[2:],
}
ALL = {**SPELLINGS, **LOOK_ALIKE}
# The same name for a reader of the screen, for a comparison that says "found".
SAME_NAME = ("as written", "capitals", "swapped case", "title case", "decomposed accents")


def _bare(text: str) -> str:
    """The letters a reader sees: no unseen sign, plain width, one case."""
    text = unicodedata.normalize("NFKC", text)
    for sign in UNSEEN.values():
        text = text.replace(sign, "")
    return unicodedata.normalize("NFC", text).casefold()


def _rules(excluded: str = f"{SECRET.chat_id}\n") -> tuple[access.Access, dict[int, ChatInfo]]:
    return access.Access(access.parse(excluded)), {SECRET.chat_id: SECRET, OPEN.chat_id: OPEN}


# --- places that hide -------------------------------------------------------------------------

ADDRESSES = {
    "@name": "@{}",
    "full-width at": "＠{}",
    "t.me": "t.me/{}",
    "https t.me": "https://t.me/{}",
    "telegram.me": "telegram.me/{}/12",
    "spaced slash": "t.me / {}",
}


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("form", ADDRESSES)
def test_a_description_hides_the_username(spelling: str, form: str) -> None:
    """`chat_facts.clean_about`: description, bio, quote, preview text and button label."""
    rules, by_number = _rules()
    written = ADDRESSES[form].format(SPELLINGS[spelling](USERNAME))

    cleaned = chat_facts.clean_about(rules, by_number, f"Join {written} now", None)

    assert USERNAME not in _bare(cleaned), ascii(cleaned)
    assert errors.HIDDEN_CHAT in cleaned


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_quote_or_button_line_hides_the_username(spelling: str) -> None:
    rules, by_number = _rules()
    lookup = message_extras.Lookup(rules, by_number)
    written = SPELLINGS[spelling](USERNAME)

    for text in (f"see @{written} today", f"see t.me/{written} today"):
        line = message_extras._line(lookup, text, 500)
        assert USERNAME not in _bare(line), ascii(line)


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_description_hides_the_full_name_of_a_hidden_linked_chat(spelling: str) -> None:
    rules, by_number = _rules()
    written = SPELLINGS[spelling](TITLE)

    cleaned = chat_facts.clean_about(rules, by_number, f"Also in {written} now", SECRET)

    assert "secret plans" not in _bare(cleaned), ascii(cleaned)


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("before", ["\u2460", "\u2474", "\u00b2", "\u216b"])
def test_a_number_sign_before_the_full_name_does_not_keep_it(spelling: str, before: str) -> None:
    rules, by_number = _rules()
    written = SPELLINGS[spelling](TITLE)

    cleaned = chat_facts.clean_about(rules, by_number, f"Top {before}{written} now", SECRET)

    assert "secret plans" not in _bare(cleaned), ascii(cleaned)


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize(
    "form",
    [
        "@{}https://example.org/x",
        "@{}http://example.org",
        "https://example.org@{}",
        "https://example.org/x@{}",
        "https://example.org/?q=1@{}",
    ],
)
def test_a_username_glued_to_another_address_is_hidden(spelling: str, form: str) -> None:
    rules, by_number = _rules()
    text = f"Join {form.format(SPELLINGS[spelling](USERNAME))} now"

    for linked in (None, SECRET):
        cleaned = chat_facts.clean_about(rules, by_number, text, linked)

        assert USERNAME not in _bare(cleaned), ascii(cleaned)


@pytest.mark.parametrize(
    "text",
    [
        "Write anna@secret_plans_test today",
        "Write anna@secret_plans_test.org today",
        "See https://example.org/@secret_plans_test today",
        "See https://example.org/a@secret_plans_test.org today",
        "See @secret_plans_testing https://example.org today",
        "See @secret_plans_testhttps today",
        "See https://example.org/x@garden_club_test today",
    ],
)
def test_a_text_that_names_no_hidden_chat_stays(text: str) -> None:
    rules, by_number = _rules()

    assert chat_facts.clean_about(rules, by_number, text, None) == text


@pytest.mark.parametrize("name", ["t.me/other_plans_test", "https://t.me/other_plans_test"])
def test_a_full_name_that_is_a_telegram_address_is_hidden(name: str) -> None:
    rules, _ = _rules()
    chat = dataclasses.replace(SECRET, name=name)

    for text in (f"Also {name} now", f"Also {name.upper()} now", f"Also ({name}) now"):
        cleaned = chat_facts.clean_about(rules, {chat.chat_id: chat}, text, chat)

        assert "other_plans" not in cleaned.casefold(), ascii(cleaned)


@pytest.mark.parametrize("stored", ["NFC", "NFD"])
def test_a_stored_name_with_an_unseen_sign_before_an_accent_is_hidden(stored: str) -> None:
    rules, _ = _rules()
    chat = dataclasses.replace(SECRET, name=SPELLINGS["unseen before an accent"](TITLE))
    text = f"Also in {unicodedata.normalize(stored, TITLE)} now"

    cleaned = chat_facts.clean_about(rules, {chat.chat_id: chat}, text, chat)

    assert cleaned == f"Also in {errors.HIDDEN_CHAT} now", ascii(cleaned)


# More cases: invisible signs before an accent, numbers, time.
ZW, ACCENT = "\u200b", "\u0301"


def _linked(name: str, text: str) -> str:
    rules, _ = _rules()
    chat = dataclasses.replace(SECRET, name=name)
    return chat_facts.clean_about(rules, {chat.chat_id: chat}, text, chat)


@pytest.mark.parametrize(
    ("name", "written"),
    [
        ("Caf\u00e9 Plans", f"Cafe{ACCENT} Plans{ZW}{ACCENT}"),
        ("Secret Plans", _full_width("Secret") + " " + _full_width("Plans") + ZW + ACCENT),
        ("Secret Plans", f"\uff45{ZW}{ACCENT}" + " " + _full_width("Secret Plans")),
    ],
    ids=["after the name", "after a full-width name", "before a full-width name"],
)
def test_an_unseen_sign_before_an_accent_beside_the_name(name: str, written: str) -> None:
    cleaned = _linked(name, f"x {written} y")

    assert errors.HIDDEN_CHAT in cleaned and "plans" not in _bare(cleaned), ascii(cleaned)


@pytest.mark.parametrize("number", ["\u2461", "\u216b"])
def test_a_name_with_a_number_sign_after_another_one(number: str) -> None:
    name = f"Caf\u00e9 {number} Plans"

    cleaned = _linked(name, f"Top \u2460Cafe{ACCENT} {number} Plans now")

    assert cleaned == f"Top \u2460{errors.HIDDEN_CHAT} now", ascii(cleaned)


@pytest.mark.parametrize(
    "name", [f"t.me/other{ZW}_plans_test", f"https://t{ZW}.me/other_plans_test"]
)
def test_a_stored_address_name_with_an_unseen_sign_is_hidden(name: str) -> None:
    written = name.replace(ZW, "")

    cleaned = _linked(name, f"Also {written} now")

    assert "other_plans" not in cleaned, ascii(cleaned)


@pytest.mark.parametrize(
    "text",
    [
        "https://example.org@new_chat_test",
        "https://example.org/x@new_chat_test",
        "https://example.org/?q=1\uff20new_chat_test",
    ],
)
def test_a_glued_username_of_an_unknown_chat_asks_for_a_new_list(text: str) -> None:
    assert chat_facts.names_unknown_chat(text, [])
    known = dataclasses.replace(OPEN, username="new_chat_test")
    assert not chat_facts.names_unknown_chat(text, [known])


@pytest.mark.parametrize(
    "unit",
    [ZW, ZW + ACCENT, ACCENT + ZW, "a" + ZW * 50],
    ids=["signs", "sign-accent", "accent-sign", "letters and signs"],
)
def test_the_work_on_unseen_signs_grows_with_the_text(
    unit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Counted, not timed: the signs looked at and the characters composed."""
    work = 0
    unseen, normalize = links._UNSEEN, unicodedata.normalize

    class Counted:
        def match(self, text: str) -> object:
            nonlocal work
            work += 1
            return unseen.match(text)

        def sub(self, new: str, text: str) -> str:
            return unseen.sub(new, text)

    def counted(form: str, text: str) -> str:
        nonlocal work
        work += len(text)
        return normalize(form, text)  # type: ignore[arg-type]

    monkeypatch.setattr(links, "_UNSEEN", Counted())
    monkeypatch.setattr(unicodedata, "normalize", counted)
    done = []
    for size in (500, 2000):
        work = 0
        chat_facts._composed("a" + unit * size, over_unseen=True)
        done.append(work)

    assert done[1] < done[0] * 6, done


# The text around a hidden name stays as it is written, also when it has such signs itself.
AROUND = ("Cafe\u0301 \uff21\uff22 ", " \uff08x\uff09 \u2026 \u2116 1\ufb01")


@pytest.mark.parametrize("spelling", ["as written", "decomposed accents", "full width"])
@pytest.mark.parametrize("name", [TITLE, f"t.me / {USERNAME}"], ids=["full name", "address"])
def test_only_the_place_of_a_hidden_name_is_replaced(name: str, spelling: str) -> None:
    rules, by_number = _rules()
    before, after = AROUND
    written = (
        SPELLINGS[spelling](name)
        if " / " not in name
        else ("t.me / " + SPELLINGS[spelling](USERNAME))
    )

    cleaned = chat_facts.clean_about(rules, by_number, f"{before}{written}{after}", SECRET)

    assert cleaned == f"{before}{errors.HIDDEN_CHAT}{after}", ascii(cleaned)


@pytest.mark.parametrize("stored", ["NFC", "NFD"])
def test_a_name_stored_either_way_is_hidden(stored: str) -> None:
    rules, _ = _rules()
    chat = dataclasses.replace(SECRET, name=unicodedata.normalize(stored, TITLE))
    for written in ("NFC", "NFD"):
        text = f"Also in {unicodedata.normalize(written, TITLE)} now"

        cleaned = chat_facts.clean_about(rules, {chat.chat_id: chat}, text, chat)

        assert cleaned == f"Also in {errors.HIDDEN_CHAT} now", (stored, written, ascii(cleaned))


LINKS = {
    "t.me": "https://t.me/{}",
    "tg resolve": "tg://resolve?domain={}",
    "host label": "https://{}.t.me",
    "percent encoded": "https://t.me/{quoted}",
    "carried": "https://example.org/go?url=https%3A%2F%2Ft.me%2F{quoted}",
    "web app": "https://web.telegram.org/k/#@{}",
}


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("form", LINKS)
def test_a_link_to_a_hidden_chat_is_hidden(spelling: str, form: str) -> None:
    """`service._address_hidden`: links, drafts, previews and buttons."""
    rules, by_number = _rules()
    name = SPELLINGS[spelling](USERNAME)
    address = LINKS[form].format(name, quoted=quote(name))

    assert service._address_hidden(rules, by_number, address), ascii(address)


# --- tools that are given a name ----------------------------------------------------------------


def _world(*, folder: str = "Work", topic: str = "Zq Café") -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    forum = ChatInfo(-1002, ChatKind.SUPERGROUP, "Book Forum", None, False, forum=True)
    fake.dialogs = [SECRET, OPEN, forum]
    fake.folders = [FolderRule(folder, included_ids=frozenset({SECRET.chat_id}))]
    fake.messages[SECRET.chat_id] = [said(1, SECRET, SECRET_TEXT)]
    fake.messages[OPEN.chat_id] = [said(2, OPEN, "open message")]
    fake.messages[forum.chat_id] = [said(3, text=SECRET_TEXT, topic_id=9), said(4, topic_id=1)]
    fake.topics[forum.chat_id] = {1: FakeTopic("General"), 9: FakeTopic(topic)}
    fake.public[USERNAME] = SECRET
    fake.senders[USERNAME] = SECRET
    return fake


def _not_shown(text: str) -> None:
    assert SECRET_TEXT not in text, text
    assert str(NUMBER) not in text, text


@pytest.mark.parametrize("spelling", ALL)
async def test_no_spelling_finds_or_opens_a_hidden_chat(tmp_path: Path, spelling: str) -> None:
    server = make_server(_world(), lists(tmp_path, excluded=f"{SECRET.chat_id}\n"))
    name, username = ALL[spelling](TITLE), ALL[spelling](USERNAME)

    calls = [
        ("find_chats", {"text": name}),
        ("find_chats", {"text": f"@{username}"}),
        ("unread_chats", {"chat": name}),
        ("search_all_chats", {"words": "message", "sender": f"@{username}"}),
    ]
    for chat in (f"@{username}", f"t.me/{username}", f"https://t.me/{username}/1"):
        calls.append(("read_messages", {"chat": chat}))
        calls.append(("search_chat", {"chat": chat, "words": "message"}))
    for tool, args in calls:
        _, text = await text_of_call(server, tool, args)
        _not_shown(text)


@pytest.mark.parametrize("spelling", ALL)
async def test_a_folder_title_in_any_spelling_never_opens_an_excluded_chat(
    tmp_path: Path, spelling: str
) -> None:
    """The list says "Work Café"; Telegram's title is a variation of it."""
    fake = _world(folder=ALL[spelling]("Work Café"))
    server = make_server(fake, lists(tmp_path, excluded="folder: Work Café\n"))

    for tool, args in (
        ("read_messages", {"chat": SECRET.chat_id}),
        ("search_all_chats", {"words": "message"}),
        ("folder_chats", {"folder": "Work Café"}),
    ):
        _, text = await text_of_call(server, tool, args)
        _not_shown(text)


@pytest.mark.parametrize("spelling", ALL)
async def test_no_spelling_of_a_topic_name_reads_an_excluded_topic(
    tmp_path: Path, spelling: str
) -> None:
    server = make_server(_world(), lists(tmp_path, excluded="topic: -1002 9\n"))
    name = ALL[spelling]("Zq Café")

    for tool, args in (
        ("read_messages", {"chat": -1002, "topic": name}),
        ("search_chat", {"chat": -1002, "topic": name, "words": "message"}),
    ):
        _, text = await text_of_call(server, tool, args)
        assert SECRET_TEXT not in text, text


# --- places that compare a name to find an open thing -------------------------------------------


@pytest.mark.parametrize("spelling", SAME_NAME)
async def test_find_chats_finds_an_open_chat(tmp_path: Path, spelling: str) -> None:
    server = make_server(_world(), lists(tmp_path))

    _, text = await call(server, "find_chats", text=SPELLINGS[spelling](OPEN.name))

    assert str(OPEN.chat_id) in text, text


@pytest.mark.parametrize("spelling", SAME_NAME)
async def test_folder_chats_finds_the_folder(tmp_path: Path, spelling: str) -> None:
    server = make_server(_world(folder="Work Café"), lists(tmp_path))

    failed, text = await call(server, "folder_chats", folder=SPELLINGS[spelling]("Work Café"))

    assert not failed, text


@pytest.mark.parametrize("spelling", SAME_NAME)
async def test_a_topic_is_found_by_its_name(tmp_path: Path, spelling: str) -> None:
    server = make_server(_world(), lists(tmp_path))

    failed, text = await call(
        server, "read_messages", chat=-1002, topic=SPELLINGS[spelling]("Zq Café")
    )

    assert not failed and SECRET_TEXT in text, text


async def test_a_name_stored_with_accent_signs_is_found_and_shown_as_it_is(
    tmp_path: Path,
) -> None:
    stored = unicodedata.normalize("NFD", "Café Forum")
    title = unicodedata.normalize("NFD", "Work Café")
    fake = _world(folder=title, topic=stored)
    fake.dialogs = [dataclasses.replace(c, name=stored) if c.forum else c for c in fake.dialogs]
    server = make_server(fake, lists(tmp_path))
    typed = unicodedata.normalize("NFC", stored)

    _, found = await call(server, "find_chats", text=typed)
    folder_failed, folder = await call(server, "folder_chats", folder="Work Café")
    topic_failed, topic = await call(server, "read_messages", chat=-1002, topic=typed)

    assert "-1002" in found and stored in found, found
    assert not folder_failed, folder
    assert not topic_failed and SECRET_TEXT in topic, topic


@pytest.mark.parametrize("typed", ["Cafe", "kafe"])
async def test_a_name_stored_with_accent_signs_is_still_found_without_the_accent(
    tmp_path: Path, typed: str
) -> None:
    fake = _world()
    stored = unicodedata.normalize("NFD", "Café Forum")
    fake.dialogs = [dataclasses.replace(c, name=stored) if c.forum else c for c in fake.dialogs]

    _, found = await call(make_server(fake, lists(tmp_path)), "find_chats", text=typed)

    assert "-1002" in found, found


@pytest.mark.parametrize("stored", ["NFC", "NFD"])
@pytest.mark.parametrize("typed", ["NFC", "NFD"])
@pytest.mark.parametrize("name", ["R\u00e9sidence", "\u0410\u043d\u0434\u0440\u0435\u0439"])
async def test_one_word_of_a_name_is_found_with_either_accents(
    tmp_path: Path, name: str, typed: str, stored: str
) -> None:
    """The word fallback: the whole text matches nothing, one of its words does."""
    fake = _world()
    title = unicodedata.normalize(stored, f"{name} Forum")
    fake.dialogs = [dataclasses.replace(c, name=title) if c.forum else c for c in fake.dialogs]
    text = f"{unicodedata.normalize(typed, name)} zzzzz"

    _, found = await call(make_server(fake, lists(tmp_path)), "find_chats", text=text)

    assert "-1002" in found, found


@pytest.mark.parametrize("spelling", SAME_NAME)
def test_the_list_takes_a_folder_title_with_composed_or_decomposed_accents(spelling: str) -> None:
    """The exclusion list compares folder titles in NFC; case counts, on purpose."""
    exclusions = access.parse(f"folder: {SPELLINGS[spelling]('Work Café')}\n")
    rules = access.Access(exclusions, [FolderRule("Work Café")])

    if unicodedata.normalize("NFC", SPELLINGS[spelling]("Work Café")) == "Work Café":
        assert rules.problem is None
    else:
        assert rules.problem is not None  # closed: nothing is read
