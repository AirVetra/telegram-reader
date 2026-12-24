"""Acceptance tests of spec 040 part B: the address of a hidden link.

@spec: 040-rich-posts-and-hidden-links
@regression
"""

from pathlib import Path
from typing import Any

import pytest
from rich_world import NOW, cap, every_action, info, p, read, rich, t
from telethon.tl import types
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import secrets_store
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import MessageInfo

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


def linked(text: str, *links: tuple[str, str], number: int = 2) -> MessageInfo:
    """A message whose words (the first UTF-16 place of each) carry the addresses."""
    entities: list[Any] = []
    for words, address in links:
        before = text[: text.index(words)]
        entities.append(
            types.MessageEntityTextUrl(
                len(before.encode("utf-16-le")) // 2,
                len(words.encode("utf-16-le")) // 2,
                address,
            )
        )
    return info(number, text=text, entities=entities)


def hidden_lines(text: str) -> list[str]:
    return [
        line
        for line in text.split("\n")
        if line.startswith("Hidden link") or "more hidden links" in line
    ]


async def test_ac_24_the_address_under_a_word(tmp_path: Path) -> None:
    text = await read(tmp_path, linked("rules are here", ("here", "https://example.org/rules")))
    assert "  rules are here\nHidden link: https://example.org/rules (under: here)\nno link" in text


async def test_ac_25_a_visible_address_has_no_line(tmp_path: Path) -> None:
    address = "https://example.org/a"
    message = linked(f"see {address}", (address, address))
    plain = info(3, text=f"see {address}", entities=[types.MessageEntityUrl(4, len(address))])
    text = await read(tmp_path, message, plain)
    assert hidden_lines(text) == []
    assert [link.hidden for link in (*message.links, *plain.links)] == [False, False]
    assert plain.links[0].address == address


async def test_ac_26_the_words_after_an_emoji(tmp_path: Path) -> None:
    text = await read(tmp_path, linked("🌹 see here", ("here", "https://example.org")))
    assert hidden_lines(text) == ["Hidden link: https://example.org (under: here)"]


async def test_ac_27_at_most_twenty_lines(tmp_path: Path) -> None:
    words = [f"w{n:02}" for n in range(25)]
    links = [(word, f"https://example.org/{word}") for word in words]
    message = linked(" ".join(words), *links, links[0])
    lines = hidden_lines(await read(tmp_path, message))
    assert len(lines) == 21
    assert lines[-1] == "5 more hidden links are not shown."


async def test_long_words_and_a_long_address_are_cut(tmp_path: Path) -> None:
    message = linked("w" * 100, ("w" * 100, "https://example.org/" + "a" * 600))
    [line] = hidden_lines(await read(tmp_path, message))
    address, _, words = line.removeprefix("Hidden link: ").partition(" (under: ")
    assert address == ("https://example.org/" + "a" * 600)[:500] + "… [shortened]"
    assert words == "w" * 80 + ")"


async def test_ac_29_every_reading_action_shows_the_line(tmp_path: Path) -> None:
    message = linked("the plan is here", ("here", "https://example.org/a?token=1"))
    for action, text in (await every_action(tmp_path, message)).items():
        assert "Hidden link: https://example.org/a?token=… (under: here)" in text, action


async def test_a_message_without_links_is_unchanged(tmp_path: Path) -> None:
    text = await read(tmp_path, info(2, text="nothing here"))
    assert "  nothing here\nno link" in text


def _button(label: str, kind: Any) -> types.PageButton:
    return types.PageButton(t(label), kind)


async def test_ac_28_every_kind_of_rich_link(tmp_path: Path) -> None:
    base = "https://example.org/"
    post = rich(
        p(types.TextUrl(t("word"), base + "word", 0)),
        p(types.TextEmail(t("write"), "a@example.org")),
        p(types.TextPhone(t("call"), "+10000000000")),
        types.PageBlockPhoto(1, cap(), url=base + "photo"),
        types.PageBlockEmbed(cap(), url=base + "embed"),
        types.PageBlockEmbedPost(base + "post", 1, 1, "Anna Test", NOW, [p("x")], cap()),
        types.PageBlockRelatedArticles(
            types.TextEmpty(), [types.PageRelatedArticle(base + "article", 1, title="Roses")]
        ),
        types.PageBlockButtonRow(
            [
                _button("Open", types.InlineButtonTypeUrl(base + "button")),
                _button("Auth", types.InlineButtonTypeUrlAuth(base + "auth", 1)),
                _button("App", types.InlineButtonTypeWebView(base + "app")),
                _button("Data", types.InlineButtonTypeCallback(b"SECRET-DATA")),
                _button("Copy", types.InlineButtonTypeCopy("SECRET-COPY")),
                _button("Who", types.InlineButtonTypeUserProfile(987654321)),
            ]
        ),
        p(types.TextButton(t("inline"), types.InlineButtonTypeUrl(base + "inline"))),
    )
    text = await read(tmp_path, info(2, post))
    assert hidden_lines(text) == [
        f"Hidden link: {base}word (under: word)",
        "Hidden link: mailto:a@example.org (under: write)",
        "Hidden link: tel:+10000000000 (under: call)",
        f"Hidden link: {base}photo (under: [photo])",
        f"Hidden link: {base}embed (under: [embedded page])",
        f"Hidden link: {base}post (under: [embedded post])",
        f"Hidden link: {base}article (under: Roses)",
        f"Hidden link: {base}button (under: Open)",
        f"Hidden link: {base}auth (under: Auth)",
        f"Hidden link: {base}app (under: App)",
        f"Hidden link: {base}inline (under: inline)",
    ]
    for secret in ("SECRET", "987654321"):
        assert secret not in text


def test_visible_rich_addresses_are_kept_and_not_printed() -> None:
    address = "https://example.org/a"
    message = info(2, rich(p(types.TextAutoUrl(t(address))), p("x")))
    assert [(link.address, link.hidden) for link in message.links] == [(address, False)]


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        pytest.param(
            "https://u:pw@example.org/a?v=1&access_token=abc#key=def",
            "https://…@example.org/a?v=1&access_token=…#key=…",
            id="ac-30",
        ),
        pytest.param("https://t.me/+AbCdEf", "https://t.me/+…", id="ac-31"),
    ],
)
async def test_ac_30_31_secrets_are_masked_in_the_answer(
    tmp_path: Path, address: str, shown: str
) -> None:
    text = await read(tmp_path, linked("rules are here", ("here", address)))
    assert hidden_lines(text) == [f"Hidden link: {shown} (under: here)"]
    assert address not in text
