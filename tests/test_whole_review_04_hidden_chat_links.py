"""Spec 054, finding 4: a link that names a hidden chat shows "a hidden chat".

The rule is for the class, not for a list of forms: a Telegram address the reader cannot
decide is hidden too.
"""

from urllib.parse import quote

import pytest
from telethon.tl import types
from whole_review_world import (
    Telegram,
    exclude,
    group,
    marked,
    readme_words,
    supergroup,
    text_message,
)

from tg_reader.links import ChatTarget, chat_targets

HIDDEN = "Hidden link: a hidden chat (under: here)"
SHARE = "https://t.me/share/url?url=https%3A%2F%2Fexample.org&text="
ENCODED_RESOLVE = "tg%3A%2F%2Fresolve%3Fdomain%3Dsecret_one"
# Thirty pictures, then a parameter whose words hold a space.
GALLERY = (
    "https://news.example/?"
    + "&".join(f"img{n}=https%3A%2F%2Fcdn.example%2F{n}.jpg" for n in range(30))
    + "&title=two%20words"
)


def _encoded(address: str, rounds: int) -> str:
    """`address` percent-encoded `rounds` times."""
    for _ in range(rounds):
        address = quote(address, safe="")
    return address


def _secret_channel() -> types.Channel:
    """An excluded channel (number -1000000000020) with two active @names."""
    return supergroup(
        20,
        "Secret Test",
        megagroup=False,
        broadcast=True,
        usernames=[
            types.Username("secret_one", editable=True, active=True),
            types.Username("secret_two", active=True),
        ],
    )


async def _line(address: str) -> str:
    exclude(f"{marked(20)} Secret Test\n")
    chat = group()
    message = text_message(1, chat, "here", entities=[types.MessageEntityTextUrl(0, 4, address)])
    telegram = Telegram([chat, _secret_channel()], {-10: [message]})
    text = await telegram.call("read_messages", chat=-10)
    return next(line for line in text.splitlines() if line.startswith("Hidden link"))


@pytest.mark.parametrize(
    "address",
    [
        # the second active @name
        "https://t.me/secret_two/5",
        "tg://resolve?domain=secret_two",
        # instant view and redirects that carry the address
        "https://t.me/iv?url=https%3A%2F%2Ft.me%2Fsecret_one%2F5&rhash=1",
        "https://t.me/iv?rhash=1",
        "https://example.org/go?to=https%3A%2F%2Ft.me%2Fsecret_one",
        "https://example.org/go?to=t.me%2Fsecret_one",
        "https://web.archive.org/web/2026/https://t.me/secret_one/5",
        "https://t.me/share/url?url=https%3A%2F%2Fexample.org&text=https%3A%2F%2Ft.me%2Fsecret_one",
        # the web clients
        "https://web.telegram.org/a/#-1000000000020",
        "https://web.telegram.org/a/#-1000000000020_7",
        "https://web.telegram.org/k/#@secret_one",
        "https://web.telegram.org/k/#-20",
        "https://web.telegram.org/z/#?tgaddr=tg%3A%2F%2Fresolve%3Fdomain%3Dsecret_one",
        "https://web.telegram.org/#/im?p=c20_123456",
        "https://web.telegram.org/#/im?p=@secret_one",
        "https://webk.telegram.org/#@secret_two",
        "https://web.telegram.org/a/#something-new",
        # tg: actions
        "tg://boost?domain=secret_one",
        "tg://boost?channel=20",
        "tg://resolve?domain=open&domain=secret_one",
        "tg://resolve?phone=15550100",
        "tg://contact?token=abc",
        "tg://a_new_action?thing=1",
        "intent://resolve?domain=secret_one#Intent;scheme=tg;end",
        # other ways to write a Telegram address
        "https://t.me/boost/c/20",
        "https://t.me/s/secret_two",
        "https://telesco.pe/secret_one/5",
        "https://t。me/secret_one",
        "https://t.me/contact/abcdef",
        "https://t.me/m/abcdef",
        "https://t.me/not-a-name",
        # a tg: address inside another address
        "https://example.org/go?to=tg%3Aresolve%3Fdomain%3Dsecret_one",
        "https://example.org/go/tg://resolve?domain=secret_one",
        "https://example.org/go?to=tg://a_new_action?thing=1",
        # a Telegram address among the words of a parameter
        "https://t.me/share/url?url=https%3A%2F%2Fexample.org&text=join%20t.me%2Fsecret_one",
        "https://t.me/share/url?url=https%3A%2F%2Fexample.org&text=join+t.me%2Fsecret_one",
        "https://t.me/share/url?url=https%3A%2F%2Fexample.org&text=join%0At.me%2Fsecret_one.",
        "https://wa.me/?text=see%20t.me%2Fsecret_one%2F5",
        "https://wa.me/?text=see (secret_one.t.me)",
        # Android's own forms
        "intent://t.me/secret_one#Intent;package=org.telegram.messenger;scheme=https;end",
        "android-app://org.telegram.messenger/tg/resolve?domain=secret_one",
        "https://example.org/go?to=android-app%3A%2F%2Forg.telegram.messenger%2Ftg%2Fresolve",
        # a tg: address after a break or a word character in a parameter
        SHARE + "join%0A" + ENCODED_RESOLVE,
        SHARE + "join%0D%0A" + ENCODED_RESOLVE,
        SHARE + "join%09" + ENCODED_RESOLVE,
        SHARE + "join%20" + ENCODED_RESOLVE,
        SHARE + "join%E2%80%8B" + ENCODED_RESOLVE,
        SHARE + "see_" + ENCODED_RESOLVE,
        "https://wa.me/?text=see\ntg://resolve?domain=secret_one",
        "https://wa.me/?text=see tg://resolve?domain=secret_one",
        "https://wa.me/?text=see%0Atg:resolve%3Fdomain=secret_one",
        # a tg: address with words after it
        SHARE + ENCODED_RESOLVE + "%0Athanks",
        # a sign right after the name
        "tg://resolve?domain=secret_one.",
        "https://t.me/share/url?url=+tg://resolve?domain=secret_one#y",
        SHARE + "join%20" + ENCODED_RESOLVE + ".",
        SHARE + "join%0Atg%3A%2F%2Fa_new_action%3Fthing%3D1",
        # Android's address of the Telegram app inside another address
        "https://a.example/?x=see%20android-app://org.telegram.messenger/https/t.me/secret_one",
        "https://a.example/go/android-app://org.telegram.messenger/tg/resolve?domain=secret_one",
        # encoded more often than the reader decodes
        "https://a.example/?u=" + _encoded("https://t.me/secret_one", 5),
        "https://a.example/?u=" + _encoded("https://t.me/secret_one", 6),
        "https://a.example/?u=" + _encoded("see t.me/secret_one", 9),
    ],
)
async def test_a_link_that_names_a_hidden_chat_is_hidden(address: str) -> None:
    assert await _line(address) == HIDDEN


@pytest.mark.parametrize(
    "address",
    [
        "https://t.me/someone_else_test/5",
        "https://t.me/c/99/5",
        "https://t.me/+AbCdEf",
        "https://t.me/addstickers/SomeSet",
        "https://t.me/proxy?server=example.org&port=1",
        "https://t.me/share/url?url=https%3A%2F%2Fexample.org&text=hello",
        "https://t.me/iv?url=https%3A%2F%2Fexample.org%2Farticle&rhash=1",
        "https://web.telegram.org/",
        "https://web.telegram.org/a/",
        "https://web.telegram.org/k/#@someone_else_test",
        "tg://join?invite=AbCdEf",
        "https://example.org/a?next=https%3A%2F%2Fexample.org%2Fb",
        # "tg:" that is part of a word, or is followed by nothing Telegram knows
        "https://example.org/search?q=mtg:lands",
        "https://example.org/list?sort=rating:desc",
        "https://example.org/a?tag=tg:news",
        "https://hub.example.org/r/app/bottg:latest",
        "https://example.org/wiki/Portg:resolve",
        "https://example.org/x?utm=tg:",
        "https://wa.me/?text=see%20t.me%2Fsomeone_else_test.",
        "https://wa.me/?text=see%20chart.me%2Fsecret_one",
        "https://example.org/a?ref=t.me",
        "intent://scan/#Intent;scheme=zxing;end",
        "android-app://com.example.reader/https/example.org",
        "https://a.example/go/android-app://com.example.reader/https/example.org",
        "https://example.org/a?note=see%0Atg:news",
        "https://example.org/a?q=mtg%3Alands%20deck",
        "https://a.example/?u=" + _encoded("https://example.org/a b", 4),
        pytest.param(GALLERY, id="gallery"),
    ],
)
async def test_a_link_that_names_no_hidden_chat_keeps_its_address(address: str) -> None:
    assert not (await _line(address)).startswith(HIDDEN)


async def test_a_telegram_host_in_the_path_of_another_site_is_hidden_with_its_name() -> None:
    """Spec 056 changed this: the address holds a sign of Telegram and a hidden name."""
    assert (await _line("https://example.org/t.me/secret_one")).startswith(HIDDEN)


def test_the_readme_states_the_class_of_hidden_links() -> None:
    text = readme_words()

    assert "every active @name of the chat" in text
    assert "A Telegram link that the reader cannot decide shows" in text


def test_what_cannot_be_decided_is_an_empty_target() -> None:
    assert chat_targets("https://web.telegram.org/a/#something-new") == (ChatTarget(),)
    assert chat_targets("tg://contact?token=abc") == (ChatTarget(),)
    assert chat_targets("https://example.org/") == ()


def test_an_address_inside_an_address_is_followed_to_a_limit() -> None:
    address = "https://t.me/someone_else_test"
    for _ in range(12):
        address = f"https://t.me/share/url?url={address}"

    assert ChatTarget() in chat_targets(address)
