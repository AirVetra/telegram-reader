"""Spec 054, finding 4, after its review: whatever a link holds, checking it never fails an
answer and never takes long. A link that cannot be checked is hidden."""

import time
from typing import Any

import pytest
from telethon.tl import types
from whole_review_world import Telegram, exclude, group, text_message

from tg_reader import links
from tg_reader.links import ChatTarget, chat_targets

HIDDEN = "Hidden link: a hidden chat (under: here)"
MANY_PREFIXES = "t.me/" + "s/" * 2000
CALLS = [
    ("read_messages", {"chat": -10}),
    ("search_chat", {"chat": -10, "words": "t"}),
    ("read_around", {"chat": -10, "message": 2}),
]


def _telegram(*addresses: str) -> Telegram:
    """A group: a plain message, then one message for each address, hidden under "here"."""
    exclude("")
    chat = group()
    history = [
        text_message(
            number, chat, "here it is", entities=[types.MessageEntityTextUrl(0, 4, address)]
        )
        for number, address in enumerate(addresses, start=2)
    ]
    return Telegram([chat], {-10: [*reversed(history), text_message(1, chat, "important text")]})


@pytest.mark.parametrize("call", CALLS, ids=lambda call: call[0])
async def test_a_link_with_many_prefixes_is_hidden_and_the_answer_stays(
    call: tuple[str, dict[str, Any]],
) -> None:
    answer = await _telegram(MANY_PREFIXES).call(call[0], **call[1])

    assert HIDDEN in answer
    assert "here it is" in answer


@pytest.mark.parametrize(
    "address",
    [
        MANY_PREFIXES,
        "https://t.me/" + "boost/" * 600 + "x",
        "https://t.me/s/boost/someone",
        "https://t.me/s/s/someone",
    ],
    ids=["s", "boost", "s boost", "s s"],
)
def test_two_prefixes_cannot_be_decided(address: str) -> None:
    assert chat_targets(address) == (ChatTarget(),)


def test_one_prefix_is_still_read() -> None:
    assert chat_targets("https://t.me/s/someone") == (ChatTarget(username="someone"),)
    assert chat_targets("https://t.me/boost/someone") == (ChatTarget(username="someone"),)
    assert chat_targets("https://t.me/s") == ()


async def test_an_error_while_a_link_is_checked_hides_that_link_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("a fault of the link check")

    monkeypatch.setattr(links._AddressReader, "read", broken)

    answer = await _telegram("https://example.org/a").call("read_messages", chat=-10)

    assert HIDDEN in answer
    assert "important text" in answer


def _fill(head: str, piece: str, length: int) -> str:
    return (head + piece * (length // len(piece) + 1))[:length]


SHAPES = {
    "tg": ("", "tg:"),
    "tg slashes": ("", "tg://"),
    "http": ("", "https://"),
    "t.me in t.me": ("", "https://t.me/"),
    "share in share": ("", "https://t.me/share?url="),
    "intent": ("", "intent:scheme=tg"),
    "many parameters": ("https://a/?", "t.me/a&"),
    "many names": ("tg://resolve?", "domain=a&"),
    "percent": ("https://a/?", "%25"),
    "dots": ("t.me/", "../"),
    "token look-alike": ("https://a/?", "eyJ"),
    "user look-alike": ("https://a/", "//"),
    "ordinary": ("https://example.org/", "a"),
    "hosts among words": ("https://a/?x=", "%20t.me/a"),
    "long word": ("https://a/?x=", "a-"),
    "word starts": ("https://a/?x=", "%20a."),
}
# A message holds 4,096 characters; the second length is what a rich post can hold.
LENGTHS = (4096, 32768)


@pytest.mark.parametrize("length", LENGTHS)
@pytest.mark.parametrize("shape", SHAPES)
async def test_ten_messages_with_hostile_links_are_read_in_well_under_a_second(
    shape: str, length: int
) -> None:
    head, piece = SHAPES[shape]
    # The best of three tries: after thousands of tests, one cleanup of memory by Python can
    # take a second on a slow machine and fall into one try. Slow code is slow in every try.
    best = float("inf")
    for part in range(3):
        texts = (_fill(f"{head}{part}{n}", piece, length) for n in range(10))
        telegram = _telegram(*texts)
        began = time.process_time()  # the reader's own work, whatever else the machine does
        answer = await telegram.call("read_messages", chat=-10, limit=20)
        best = min(best, time.process_time() - began)
        assert "important text" in answer
        if best < 0.7:
            break

    assert best < 0.7


@pytest.mark.parametrize(
    "address",
    [
        _fill("https://example.org/", "a", 4097),  # longer than a message
        "https://example.org/?" + "u=https://t.me/a" * 40,  # more addresses than are followed
        "https://example.org/?x=" + "http:" * 80,  # more addresses inside than are looked at
        "tg://resolve?" + "&".join(f"domain=a{n}" for n in range(40)),  # more names
    ],
    ids=["too long", "too many addresses", "too many inside", "too many names"],
)
def test_what_was_not_checked_is_hidden(address: str) -> None:
    assert chat_targets(address) == (ChatTarget(),)


def test_an_ordinary_long_link_is_still_read() -> None:
    address = "https://example.org/search?" + "&".join(f"filter{n}=value" for n in range(200))

    assert len(address) < 4096
    assert chat_targets(address) == ()
