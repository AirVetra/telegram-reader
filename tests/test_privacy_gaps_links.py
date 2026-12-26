"""Spec 056, gaps 2 and 3: an address with a hidden name and a sign of Telegram, or with an
"@name" outside the path of a web address, shows "a hidden chat". Synthetic names only."""

import gc
import time
from typing import Any

import pytest
from readable_world import NOW
from rich_world import cap, p, rich, t
from telethon.tl import types
from telethon.tl.custom import Message as CustomMessage
from whole_review_world import Telegram, exclude, marked, supergroup

from tg_reader.links import chat_targets, link_lines, loose_reading
from tg_reader.telegram.models import Link

HIDDEN_NUMBER, OTHER_NUMBER = marked(20), marked(30)
HIDDEN_LINE = "Hidden link: a hidden chat (under: here)"

# AC-6: the four forms known before, then the twelve others of the same kind.
FORMS = [
    "https://example.com/?text=web.telegram.org/k/#@familytest",
    "https://example.com/see%20t.me/familytest",
    "android-app://org.thunderdog.challegram/tg/resolve?domain=familytest",
    "https://example.com/?u=t.me%2523/familytest",
    "https://example.com/see+t.me/familytest",
    "https://example.com/go/t.me/familytest",
    "https://example.com/a,t.me/familytest",
    "https://example.com/(t.me/familytest)",
    "https://example.com/see%20web.telegram.org/k/%23@familytest",
    "https://example.com/page#@familytest",
    "https://example.com/?u=t.me%253F/familytest",
    "https://example.com/?text=web.telegram.org/a/#-1000000000020",
    "https://example.com/see%20t.me/c/20/2",
    "android-app://tw.nekomimi.nekogram/tg/resolve?domain=familytest",
    "android-app://org.thunderdog.challegram/https/t.me/familytest",
    "ios-app://686449807/tg/resolve?domain=familytest",
]
# AC-7: share text.
SHARE = [
    "https://t.me/share/url?url=https%3A%2F%2Fexample.com&text=%40familytest",
    "https://t.me/share?url=https%3A%2F%2Fexample.com&text=join%20%40familytest%20now",
    "tg://msg?text=%40familytest",
    "tg://msg_url?url=https%3A%2F%2Fexample.com&text=%40familytest",
    "tg://share?url=x&text=%40familytest",
    "https://t.me/share/url?url=%40familytest",
    "https://t.me/garden_test?text=%40familytest",
    "https://t.me/share/url?url=https%3A%2F%2Fexample.com&text=familytest",
    "https://example.com/share?text=%40familytest",
    "mailto:x@example.com?body=%40familytest",
]
# Technical 2.4: hidden with no sign of Telegram.
OUTSIDE_THE_PATH = [
    "https://example.com/?user=@familytest",
    "https://example.com/?u=https%3A%2F%2Fyoutube.com%2F%40familytest",
    "https://example.com/#/@familytest",
    "https://example.com/x%23@familytest",
    "https://example.com/x%2F@familytest",
    "https://example.com/see%20@familytest",
    "https://youtube.com%2F@familytest",
    "ftp://example.com/@familytest",
    "https://youtube.com/@familytest?ref=telegram",
]
# AC-8, also with "@" written as "%40".
SHOWN = [
    "https://example.com/familytest",
    "https://example.com/familytest_2?via=t.me",
    "mailto:familytest@example.com",
    "https://t.me/garden_test/20",
    "https://youtube.com/@familytest",
    "youtube.com/@familytest",
    "https://tiktok.com/@familytest",
    "https://medium.com/@familytest/some-post",
    "https://example.com/redirect/@familytest",
    "https://youtube.com/@familytest?si=abc#about",
    "https://youtube.com/%40familytest",
    "https://youtube.com/%2540familytest",
    "https://tiktok.com/%40familytest",
    "https://medium.com/%40familytest/some-post",
    "https://example.com/?u=t-me.example/familytest",
    "https://example.com/chat.me/familytest",
]


def _world(address: str, *, lines: str | None = None, **message: Any) -> Telegram:
    """An excluded "Family Test" (@familytest) and a message of another group with a link."""
    exclude(f"{HIDDEN_NUMBER}\n" if lines is None else lines)
    family = supergroup(20, username="familytest")
    other = supergroup(30, "Garden Test")
    if not message:
        message = {
            "message": "here",
            "entities": [types.MessageEntityTextUrl(0, 4, address)],
        }
    sent = CustomMessage(
        id=1, peer_id=types.PeerChannel(30), date=NOW, from_id=types.PeerUser(7), **message
    )
    return Telegram([family, other], {OTHER_NUMBER: [sent]})


async def _read(telegram: Telegram) -> str:
    return await telegram.call("read_messages", chat=OTHER_NUMBER)


@pytest.mark.parametrize("address", FORMS + SHARE + OUTSIDE_THE_PATH)
async def test_the_address_is_a_hidden_chat(address: str) -> None:
    """AC-6, AC-7."""
    answer = await _read(_world(address))

    assert HIDDEN_LINE in answer.split("\n")
    assert "familytest" not in answer


@pytest.mark.parametrize("address", SHOWN)
async def test_the_address_is_still_shown(address: str) -> None:
    """AC-8."""
    answer = await _read(_world(address))

    assert f"Hidden link: {address} (under: here)" in answer.split("\n")


@pytest.mark.parametrize(
    "address", ["https://example.com/see%20t.me/familytest", "tg://msg?text=%40familytest"]
)
async def test_with_nothing_excluded_the_address_is_shown(address: str) -> None:
    """The control: the form is hidden because of the list, not because of its shape."""
    answer = await _read(_world(address, lines=""))

    assert "a hidden chat" not in answer


@pytest.mark.parametrize(
    "address",
    [
        "https://example.com/see%20t.me/familytest",
        "https://example.com/page#@familytest",
        "https://example.com/see%20t.me/c/20/2",
    ],
)
async def test_a_rich_post_hides_the_form_in_every_part(address: str) -> None:
    """AC-6: a link line, a button, a related article and an embedded post."""
    content = rich(
        p(types.TextUrl(t("word"), address, 0)),
        types.PageBlockButtonRow(
            [types.PageButton(t("Secret label"), types.InlineButtonTypeUrl(address))]
        ),
        types.PageBlockRelatedArticles(
            types.TextEmpty(), [types.PageRelatedArticle(address, 1, title="Secret title")]
        ),
        types.PageBlockEmbedPost(address, 1, 1, "Anna Test", NOW, [p("Secret body")], cap()),
    )

    answer = await _read(_world(address, message="", rich_message=content))

    assert "a hidden chat" in answer
    assert "familytest" not in answer and "t.me/c/20" not in answer
    for secret in ("Secret label", "Secret title", "Secret body"):
        assert secret not in answer


async def test_a_rich_part_with_a_shown_address_is_not_replaced() -> None:
    address = "https://youtube.com/@familytest"
    content = rich(
        types.PageBlockButtonRow(
            [types.PageButton(t("Open it"), types.InlineButtonTypeUrl(address))]
        )
    )

    answer = await _read(_world(address, message="", rich_message=content))

    assert "[button: Open it]" in answer


@pytest.mark.parametrize(
    "address", ["https://example.com/see%20t.me/familytest", "tg://msg?text=%40familytest"]
)
def test_an_unchecked_link_line_is_closed_by_default(address: str) -> None:
    (line,) = link_lines([Link(address, "here", hidden=True)])

    assert line == HIDDEN_LINE


def test_a_bare_number_is_not_a_chat_number() -> None:
    names, numbers = loose_reading("https://t.me/garden_test/20")

    assert "garden_test" in names and not numbers


@pytest.mark.parametrize(
    ("address", "number"),
    [
        ("https://example.com/see%20t.me/c/20/2", marked(20)),
        ("https://example.com/?x=t.me%20channel=20", marked(20)),
        ("https://example.com/telegram?chat_id=20", -20),
        ("https://example.com/telegram?chat_id=20", marked(20)),
        ("https://example.com/telegram#-1000000000020", marked(20)),
    ],
)
def test_the_ways_an_address_writes_a_chat_number(address: str, number: int) -> None:
    assert number in loose_reading(address)[1]


HOSTILE = [
    "https://example.com/" + "@a " * 1300,
    "https://example.com/?" + "@a&" * 1300,
    "https://telegram.org/" + "a b " * 1000,
    "https://telegram.org/" + "c/1 " * 1000,
    "https://telegram.org/?x=" + "-100" * 1000,
    "https://example.com/" + "@" * 4000,
    "https://example.com/" + "a/" * 2000,
    "https://[" + "@a " * 1300,
]


@pytest.mark.parametrize("address", HOSTILE, ids=range(len(HOSTILE)))
def test_a_hostile_address_is_read_fast(address: str) -> None:
    assert len(address) <= 4096
    gc.collect()  # a cleanup of what earlier tests left is not counted
    began = time.process_time()

    for _ in range(20):
        chat_targets(address)
        loose_reading(address)

    assert time.process_time() - began < 0.7


async def test_many_hostile_links_and_many_chats_are_read_fast() -> None:
    """The whole answer: ten long addresses, and 300 chats to compare the names with."""
    exclude(f"{HIDDEN_NUMBER}\n")
    chats = [supergroup(n, f"Chat Test {n}", username=f"chattest{n}") for n in range(20, 320)]
    address = "https://telegram.org/" + " ".join(f"w{n}" for n in range(700))
    history = [
        CustomMessage(
            id=n,
            peer_id=types.PeerChannel(30),
            date=NOW,
            from_id=types.PeerUser(7),
            message="here",
            entities=[types.MessageEntityTextUrl(0, 4, address[:4000])],
        )
        for n in range(10, 0, -1)
    ]
    telegram = Telegram(chats, {OTHER_NUMBER: history})

    gc.collect()  # a cleanup of what earlier tests left is not counted
    began = time.process_time()
    answer = await telegram.call("read_messages", chat=OTHER_NUMBER, limit=20)

    assert time.process_time() - began < 1.5
    assert "here" in answer


# A person or bot excluded by number.
PERSON = 777000111
PERSON_FORMS = [
    f"android-app://org.thunderdog.challegram/tg/user?id={PERSON}",
    f"ios-app://686449807/tg/user?id={PERSON}",
    f"ios-app://686449807/tg/openmessage?user_id={PERSON}",
    f"https://example.com/?text=web.telegram.org/k/#{PERSON}",
    f"tg://passport?bot_id={PERSON}",
    f"tg://resolve?domain=telegrampassport&bot_id={PERSON}",
]


@pytest.mark.parametrize("address", PERSON_FORMS)
async def test_the_number_of_an_excluded_person_is_a_hidden_chat(address: str) -> None:
    answer = await _read(_world(address, lines=f"{PERSON} excluded person\n"))

    assert HIDDEN_LINE in answer.split("\n")
    assert str(PERSON) not in answer


@pytest.mark.parametrize(
    "address",
    [
        "ios-app://686449807/tg/user?id=777000222",
        f"https://example.com/telegram#{PERSON}",  # "#N" counts only after the web app's host
        f"https://example.com/telegram?msg_id={PERSON}",
    ],
)
async def test_another_number_stays_shown(address: str) -> None:
    answer = await _read(_world(address, lines=f"{PERSON} excluded person\n"))

    assert f"Hidden link: {address} (under: here)" in answer.split("\n")


@pytest.mark.parametrize(
    "written",
    ["web.telegram.org/#", "web.telegram.org/a/#", "web.telegram.org/z#", "web.telegram.org/k/%23"],
)
def test_a_person_number_after_a_web_app_address(written: str) -> None:
    assert PERSON in loose_reading(f"https://example.com/?u={written}{PERSON}")[1]
