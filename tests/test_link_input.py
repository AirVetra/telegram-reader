"""Spec 061, AC-1, AC-5, AC-6: what `link_input.parse` reads from a link. Synthetic names only."""

import pytest

from tg_reader import errors, link_input, links
from tg_reader.errors import InvalidInput
from tg_reader.link_input import LinkInput

NAME = "@city_news_test"
CHANNEL = "-1001234567890"

# (form after the host, expected)
WEB_FORMS = [
    ("city_news_test", LinkInput(NAME)),
    ("city_news_test/900", LinkInput(NAME, 900)),
    ("city_news_test/5/900", LinkInput(NAME, 900, thread=5)),
    ("city_news_test/900?thread=5", LinkInput(NAME, 900, thread=5)),
    ("city_news_test/5/900?thread=5", LinkInput(NAME, 900, thread=5)),
    ("city_news_test/900?comment=77", LinkInput(NAME, 900, comment=77)),
    ("c/1234567890/900", LinkInput(CHANNEL, 900)),
    ("c/1234567890/5/900", LinkInput(CHANNEL, 900, thread=5)),
    ("c/1234567890/900?thread=5&comment=77", LinkInput(CHANNEL, 900, thread=5, comment=77)),
    ("c/1234567890", LinkInput(CHANNEL)),
    ("s/city_news_test", LinkInput(NAME)),
    ("s/city_news_test/900", LinkInput(NAME, 900)),
    ("city_news_test/900?single&t=10&task=1&option=2&profile", LinkInput(NAME, 900)),
    ("city_news_test/900?text=caf%C3%A9", LinkInput(NAME, 900)),
    ("city_news_test/900/", LinkInput(NAME, 900)),
    ("city_news_test/", LinkInput(NAME)),
]
TG_FORMS = [
    ("resolve?domain=city_news_test", LinkInput(NAME)),
    ("resolve?domain=city_news_test&post=900", LinkInput(NAME, 900)),
    ("resolve?domain=city_news_test&post=900&thread=5", LinkInput(NAME, 900, thread=5)),
    ("resolve?domain=city_news_test&post=900&comment=77", LinkInput(NAME, 900, comment=77)),
    ("resolve/?domain=city_news_test&post=900", LinkInput(NAME, 900)),
    ("privatepost?channel=1234567890&post=900", LinkInput(CHANNEL, 900)),
    ("privatepost?channel=1234567890&post=900&thread=5", LinkInput(CHANNEL, 900, thread=5)),
]


@pytest.mark.parametrize("scheme", ["https://", "http://", "", "  HTTPS://", "Http://"])
@pytest.mark.parametrize("host", ["t.me", "telegram.me", "telegram.dog", "T.ME"])
@pytest.mark.parametrize(("form", "expected"), WEB_FORMS)
def test_web_forms(scheme: str, host: str, form: str, expected: LinkInput) -> None:
    assert link_input.parse(f"{scheme}{host}/{form}  ") == expected


@pytest.mark.parametrize("start", ["tg://", "tg:", "TG://"])
@pytest.mark.parametrize(("form", "expected"), TG_FORMS)
def test_tg_forms(start: str, form: str, expected: LinkInput) -> None:
    assert link_input.parse(start + form) == expected


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("city_news_test.t.me", LinkInput(NAME)),
        ("https://city_news_test.t.me/", LinkInput(NAME)),
        ("https://city_news_test.T.me/900", LinkInput(NAME, 900)),
        ("city_news_test.t.me/5/900", LinkInput(NAME, 900, thread=5)),
    ],
)
def test_subdomain_forms(link: str, expected: LinkInput) -> None:
    assert link_input.parse(link) == expected


@pytest.mark.parametrize(
    "link",
    [f"https://t.me/{form}" for form, _ in WEB_FORMS]
    + [f"tg://{form}" for form, _ in TG_FORMS]
    + ["city_news_test.t.me/900"],
)
def test_the_hiding_parser_names_the_same_chat(link: str) -> None:
    found = link_input.parse(link)
    assert found is not None
    targets = links.chat_targets(link)
    if found.chat.startswith("@"):
        assert found.chat[1:].casefold() in {(t.username or "").casefold() for t in targets}
    else:
        assert int(found.chat) in {t.chat_id for t in targets}


@pytest.mark.parametrize(
    "link",
    [
        "https://t.me/+AbCdEf123",
        "t.me/+15550001111",
        "https://t.me/joinchat/AbCdEf123",
        "https://T.me/JoinChat/AbCdEf123",
        "tg://join?invite=AbCdEf123",
        "tg:join?invite=AbCdEf123",
        "tg://resolve?phone=15550001111",
        "https://t.me/+AbC%20def",
    ],
)
def test_invite_and_phone_links(link: str) -> None:
    with pytest.raises(InvalidInput) as caught:
        link_input.parse(link)
    assert caught.value.text == errors.INVITE_OR_PHONE_LINK
    assert "AbC" not in caught.value.text and "1555" not in caught.value.text


@pytest.mark.parametrize(
    "link",
    [
        "https://t.me/city_news_test/s/3",  # story
        "https://t.me/a/city_news_test",  # album
        "https://t.me/addstickers/PackName",
        "https://t.me/boost/city_news_test",
        "https://t.me/boost?c=1234567890",
        "https://t.me/city_news_test?boost",
        "https://t.me/city_news_test?direct",
        "https://t.me/city_news_test?start=abc",
        "https://t.me/city_news_test?startapp=abc",
        "https://t.me/city_news_test/appname",
        "https://t.me/city_news_test/900?unknown=1",
        "https://t.me/city_news_test/900/1/2",
        "https://t.me/city_news_test/0",
        "https://t.me/city_news_test/2147483648",
        "https://t.me/c/0/1",
        "https://t.me/c/1000000000000/1",
        "https://t.me/c/abc/1",
        "https://t.me/c",
        "https://t.me/s/city_news_test?before=5",
        "https://t.me/s/city_news_test/900?single",
        "https://t.me/city_news_test?thread=5",
        "https://t.me/city_news_test?comment=5",
        "https://t.me/abc/900",  # too short a name
        "https://t.me/city_news_test//900",
        "https://t.me:443/city_news_test/900",
        "https://user@t.me/city_news_test/900",
        "https://t.me/city_news_test/900#a@b",
        "https://t.me/city_news_test/900\\x",
        "tg://openmessage?user_id=1",
        "tg://boost?domain=city_news_test",
        "tg://resolve?domain=city_news_test&start=abc",
        "tg://resolve?domain=city_news_test&story=3",
        "tg://resolve",
        "tg://privatepost?post=900",
        "tg://privatepost?channel=1234567890&domain=city_news_test",
        "https://t.me/" + "a" * 600,
    ],
)
def test_other_telegram_links_are_refused_without_the_link(link: str) -> None:
    with pytest.raises(InvalidInput) as caught:
        link_input.parse(link)
    assert caught.value.text == errors.LINK_NAMES_NO_CHAT


@pytest.mark.parametrize(
    ("link", "name"),
    [
        ("https://t.me/city_news_test/5/900?thread=6", "thread"),
        ("https://t.me/city_news_test/900?thread=5&thread=6", "thread"),
        ("https://t.me/city_news_test/900?comment=5&comment=5", "comment"),
        ("tg://resolve?domain=city_news_test&domain=other_test", "domain"),
    ],
)
def test_a_link_that_contradicts_itself(link: str, name: str) -> None:
    with pytest.raises(InvalidInput) as caught:
        link_input.parse(link)
    assert caught.value.text == errors.link_two_values(name)


@pytest.mark.parametrize(
    "text",
    [
        "t.me.example.com/name_test/9",
        "t.me@example.com/name_test",
        "https://t%2Eme/name_test",
        "https://t.me\u200b/name_test",
        "https://t\uff0eme/name_test",
        "https://example.com/t.me/name_test",
        "https://telesco.pe/name_test",
        "https://www.t.me/name_test",
        "joinchat.t.me",
        "ab.t.me/9",
        "t.me",
        "https://t.me/",
        "City News Test",
        "TG: Team updates",
        "tg: resolve",
        "tg:resolved items",
        "tg:join us",
        "tg:notes",
        "@city_news_test",
        "-1001234567890",
        "",
    ],
)
def test_text_that_is_not_a_telegram_link(text: str) -> None:
    assert link_input.parse(text) is None


@pytest.mark.parametrize(
    "link",
    [
        "https://t.me/city%5Fnews_test/9",  # a percent-encoded name
        "https://t.me/city_news\u200b_test/9",  # an invisible character
        "https://t.me/city_news_test/\u0669",  # a non-ASCII digit
        "https://t.me/city_news_test/9\u0669",
        "https://t.me/c/\u0661234/9",
        "https://t.me/city news_test/9",
        "https://t.me/city_news_test/9\n10",
        "tg://resolve?domain=city%5Fnews_test",
    ],
)
def test_a_strange_address_is_never_read_as_a_chat(link: str) -> None:
    with pytest.raises(InvalidInput):
        link_input.parse(link)


@pytest.mark.parametrize("word", sorted(link_input._RESERVED - {"c"}))  # `c/900` is a channel
def test_every_reserved_word_is_refused_or_no_link(word: str) -> None:
    invite = word == "joinchat"
    expected = errors.INVITE_OR_PHONE_LINK if invite else errors.LINK_NAMES_NO_CHAT
    try:
        found = link_input.parse(f"https://t.me/{word}/900")
    except InvalidInput as exc:
        assert exc.text == expected
    else:
        raise AssertionError(f"{word} was read as {found}")
    assert link_input.parse(f"{word}.t.me/900") is None


def test_the_reserved_words_hold_the_lists_of_the_spec() -> None:
    words = {"c", "s", "iv", "bg", "msg", "newbot", "oauth", "web", "addlist", "share"}
    assert words | links._NOT_A_CHAT | links._UNDECIDABLE <= link_input._RESERVED


@pytest.mark.parametrize(
    "link",
    [
        "tg:resolve",
        "tg:join",
        "tg:join/",
        "tg:openmessage?user_id=1",
        # Actions that no list holds, and other marks after the action.
        "tg:contact?token=AbCdEf123",
        "tg:nft?slug=AbCdEf123",
        "tg:stars_topup?balance=1",
        "tg:resolve#a",
        "tg:join&invite=AbCdEf123",
    ],
)
def test_a_tg_action_stays_a_link(link: str) -> None:
    with pytest.raises(InvalidInput):
        link_input.parse(link)
