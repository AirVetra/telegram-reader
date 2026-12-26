"""A Telegram host with an invisible character in it is read as the clean host.
Synthetic names only."""

import time

import pytest
from readable_world import NOW
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage
from whole_review_world import Telegram, exclude, marked, supergroup

from tg_reader.links import ChatTarget, chat_targets, mask

HIDDEN_NUMBER, OTHER_NUMBER = marked(20), marked(30)
HIDDEN_LINE = "Hidden link: a hidden chat (under: here)"
# Characters that Unicode calls ignorable and that are no format characters, two that are,
# and two full-width forms that become ignorable under NFKC.
UNSEEN = ["\ufe0f", "\ufe00", "\u034f", "\u180b", "\U000e0100", "\u115f", "\u17b4"]
UNSEEN += ["\u200b", "\u00ad", "\u3164", "\uffa0", "%EF%B8%8F", "%E2%80%8B"]


def _telegram(address: str) -> Telegram:
    """An excluded "Family Test" (@familytest) and a message of another group with a link."""
    exclude(f"{HIDDEN_NUMBER}\n")
    family = supergroup(20, username="familytest")
    other = supergroup(30, "Garden Test")
    sent = CustomMessage(
        id=1,
        peer_id=types.PeerChannel(30),
        date=NOW,
        from_id=types.PeerUser(7),
        message="here",
        entities=[types.MessageEntityTextUrl(0, 4, address)],
    )
    return Telegram([family, other], {OTHER_NUMBER: [sent]})


async def _read(address: str) -> str:
    return await _telegram(address).call("read_messages", chat=OTHER_NUMBER)


@pytest.mark.parametrize("unseen", UNSEEN, ids=ascii)
@pytest.mark.parametrize(
    "form",
    [
        "t{}.me/familytest",
        "https://t{}.me/familytest",
        "https://telegram{}.me/familytest",
        "https://familytest.t{}.me",
        "https://t.m{}e/c/20/2",
        "https://web.tele{}gram.org/k/#@familytest",
        "https://example.com/?u=t{}.me/familytest",
        "https://example.com/?u=https://t{}.me/familytest",
        "https://example.com/?text=join%20t{}.me/familytest",
        "https://example.com/see/t{}.me/familytest",
    ],
)
async def test_a_host_with_an_unseen_character_is_hidden(form: str, unseen: str) -> None:
    answer = await _read(form.format(unseen))

    assert HIDDEN_LINE in answer.split("\n")
    assert "familytest" not in answer


@pytest.mark.parametrize(
    "address",
    [
        "https://exam\ufe0fple.com/familytest",
        "https://example.com/familytest\ufe0f",
        "https://cha\ufe0ft.example/familytest",
        "https://t\ufe0f.me/garden_test/20",
        "https://\u2764\ufe0f.example/familytest",
        "https://example.com/?q=\u2764\ufe0f&u=t-me.example/familytest",
    ],
    ids=ascii,
)
async def test_an_ordinary_link_with_such_a_character_is_still_shown(address: str) -> None:
    answer = await _read(address)

    assert "a hidden chat" not in answer
    assert f"Hidden link: {address} (under: here)" in answer.split("\n")


def test_an_invite_code_of_such_a_host_is_masked() -> None:
    assert mask("https://t\ufe0f.me/+abcdef") == "https://t\ufe0f.me/+…"


def test_a_long_run_of_unseen_characters_is_checked_quickly() -> None:
    address = ("https://example.com/?x=" + "t\ufe0f.me/a%20" * 500)[:4096]

    began = time.process_time()
    for _ in range(10):
        chat_targets(address)

    assert time.process_time() - began < 0.7


@pytest.mark.parametrize(
    "host",
    [
        "web.tele\ufe0fgram.org/k/#-20",
        "web.tele\u200bgram.org/k/#-20",
        "web.%74elegram.org/k/#-20",
        "web.\uff54elegram.org/a/#20",
        "t\ufe0f.me/familytest/7",
        "%74.me/familytest/7",
        "t\ufe0f.me/m/abc",
        "\uff54.me/m/abc",
    ],
    ids=ascii,
)
def test_an_address_that_no_parser_accepts_is_read_like_the_clean_one(host: str) -> None:
    """A user part with U+2100 makes `urlsplit` fail."""
    assert chat_targets(f"https://a\u2100@{host}") == (ChatTarget(),)


def test_an_address_that_no_parser_accepts_and_is_not_telegram_is_not_hidden() -> None:
    assert chat_targets("https://a\u2100@exam\ufe0fple.com/familytest") == ()
