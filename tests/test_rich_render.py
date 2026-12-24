"""Spec 040 part A: every block and text class of a rich post.

@spec: 040-rich-posts-and-hidden-links
@regression
"""

import datetime
from typing import Any

from rich_world import cap, info, p, rich, t
from telethon.tl import types

from tg_reader.telegram import rich as renderer

DAY = datetime.datetime(2026, 3, 5, tzinfo=datetime.UTC)


def shown(*blocks: Any, **kwargs: Any) -> list[str]:
    return info(1, rich(*blocks, **kwargs)).text.split("\n")


def item(value: str, **kwargs: Any) -> types.PageListItemText:
    return types.PageListItemText(t(value), **kwargs)


def numbered(words: str, **kwargs: Any) -> types.PageListOrderedItemText:
    return types.PageListOrderedItemText(t(words), **kwargs)


def cell(value: str) -> types.PageTableCell:
    return types.PageTableCell(text=t(value))


def table(title: str, *rows: list[str]) -> types.PageBlockTable:
    return types.PageBlockTable(
        t(title), [types.PageTableRow([cell(value) for value in row]) for row in rows]
    )


def document(number: int, *attributes: Any, size: int = 2048) -> types.Document:
    return types.Document(
        id=number,
        access_hash=1,
        file_reference=b"",
        date=DAY,
        mime_type="application/octet-stream",
        size=size,
        dc_id=1,
        attributes=list(attributes),
    )


def _family(sample: type) -> set[type]:
    return {
        value
        for name, value in vars(types).items()
        if isinstance(value, type)
        and getattr(value, "SUBCLASS_OF_ID", None) == sample.SUBCLASS_OF_ID
        and not name.startswith("Input")
    }


def test_every_block_and_text_class_of_telethon_is_listed() -> None:
    assert {c.__name__ for c in _family(types.PageBlockTitle)} - renderer.HANDLED_BLOCKS == set()
    assert {c.__name__ for c in _family(types.TextPlain)} - renderer.HANDLED_TEXTS == set()


def test_ac_2_every_block_in_its_form_and_order() -> None:
    photo = types.PageBlockPhoto(1, cap("A rose", "Test credit"))
    video = document(2, types.DocumentAttributeVideo(65, 1, 1), size=1024 * 1024)
    audio = document(3, types.DocumentAttributeAudio(61))
    file = document(4, types.DocumentAttributeFilename("plan.pdf"))
    blocks = [
        types.PageBlockTitle(t("Title")),
        types.PageBlockSubtitle(t("Subtitle")),
        types.PageBlockHeader(t("Header")),
        types.PageBlockSubheader(t("Subheader")),
        types.PageBlockHeading1(t("H1")),
        types.PageBlockHeading2(t("H2")),
        types.PageBlockHeading3(t("H3")),
        types.PageBlockHeading4(t("H4")),
        types.PageBlockHeading5(t("H5")),
        types.PageBlockHeading6(t("H6")),
        types.PageBlockKicker(t("Kicker")),
        types.PageBlockAuthorDate(t("Anna Test"), DAY),
        types.PageBlockAuthorDate(types.TextEmpty(), DAY),
        p("Text"),
        types.PageBlockDivider(),
        types.PageBlockAnchor("here"),
        types.PageBlockPreformatted(t("x = 1\ny = 2"), "python"),
        types.PageBlockBlockquote(t("Said\nTwice"), t("Maria Test")),
        types.PageBlockPullquote(t("Pulled"), types.TextEmpty()),
        types.PageBlockBlockquoteBlocks([p("Quoted")], t("Cap")),
        types.PageBlockList(
            [item("one"), item("done", checkbox=True, checked=True), item("open", checkbox=True)]
        ),
        types.PageBlockOrderedList([numbered("first", num="a"), numbered("second", value=7)]),
        types.PageBlockDetails([p("Inside")], t("More"), False),
        table("Prices", ["Item", "Cost"], ["Rose", "5"]),
        types.PageBlockCollage([types.PageBlockPhoto(9, cap())], cap("Collage")),
        types.PageBlockSlideshow([p("Slide")], cap("Show")),
        types.PageBlockCover(p("Cover")),
        photo,
        types.PageBlockVideo(2, cap()),
        types.PageBlockAudio(3, cap()),
        types.PageBlockDocument(4, cap()),
        types.PageBlockMap(types.GeoPoint(1.0, 2.0, 1), 3, 4, 5, cap("Place")),
        types.PageBlockEmbed(cap("Widget"), url="https://example.org", html="<b>secret</b>"),
        types.PageBlockEmbedPost(
            "https://example.org/post", 1, 1, "Anna Test", DAY, [p("Quoted post")], cap()
        ),
        types.PageBlockChannel(
            types.Channel(id=55, title="Garden News Test", photo=types.ChatPhotoEmpty(), date=DAY)
        ),
        types.PageBlockRelatedArticles(
            t("Related"), [types.PageRelatedArticle("https://example.org/a", 1, title="Roses")]
        ),
        types.PageBlockButtonRow(
            [types.PageButton(t("Open"), types.InlineButtonTypeUrl("https://example.org"))]
        ),
        types.PageBlockMath("a+b"),
        types.PageBlockUnsupported(),
    ]
    assert shown(*blocks, photos=[], documents=[video, audio, file]) == [
        "Title", "Subtitle", "Header", "Subheader", "H1", "H2", "H3", "H4", "H5", "H6",
        "Kicker",
        "Anna Test, 2026-03-05",
        "2026-03-05",
        "Text",
        "---",
        "x = 1", "y = 2",
        "> Said", "> Twice", "> — Maria Test",
        "> Pulled",
        "> Quoted", "> — Cap",
        "- one", "- [x] done", "- [ ] open",
        "a. first", "7. second",
        "More", "  Inside",
        "Prices", "Item | Cost", "Rose | 5",
        "[photo]", "Collage",
        "Slide", "Show",
        "Cover",
        "[photo]", "A rose", "Test credit",
        "[video: 1:05, 1.0 MB]",
        "[audio: 1:01, 2 KB]",
        "[file: plan.pdf, 2 KB]",
        "[location]", "Place",
        "[embedded page]", "Widget",
        "Embedded post by Anna Test:", "  Quoted post",
        "[channel: a hidden chat]",
        "Related", "- Roses",
        "[button: Open]",
        "[formula: a+b]",
        "[part not shown]",
    ]  # fmt: skip


def test_ac_3_every_text_class_shows_its_words_once() -> None:
    url = "https://example.org"
    parts = [
        types.TextBold(t("bold ")),
        types.TextItalic(t("italic ")),
        types.TextUnderline(t("underline ")),
        types.TextStrike(t("strike ")),
        types.TextSpoiler(t("spoiler ")),
        types.TextFixed(t("code ")),
        types.TextMarked(t("marked ")),
        types.TextSubscript(t("sub ")),
        types.TextSuperscript(t("super ")),
        types.TextUrl(t("link "), url, 0),
        types.TextEmail(t("mail "), "a@example.org"),
        types.TextPhone(t("phone "), "+10000000000"),
        types.TextAutoUrl(t("auto ")),
        types.TextAutoEmail(t("automail ")),
        types.TextAutoPhone(t("autophone ")),
        types.TextBankCard(t("card ")),
        types.TextBotCommand(t("command ")),
        types.TextCashtag(t("cash ")),
        types.TextHashtag(t("hash ")),
        types.TextMention(t("mention ")),
        types.TextMentionName(t("name "), 5),
        types.TextDate(t("date "), DAY),
        types.TextAnchor(t("anchor "), "a"),
        types.TextCustomEmoji(1, "🌹"),
        types.TextImage(1, 1, 1),
        types.TextMath("x^2"),
        types.TextDiff(t(" new"), t("old")),
        types.TextEmpty(),
        types.TextButton(t("tap"), types.InlineButtonTypeUrl(url)),
    ]
    assert shown(p(types.TextConcat(parts))) == [
        "bold italic underline strike spoiler code marked sub super link mail phone auto "
        "automail autophone card command cash hash mention name date anchor "
        "🌹[image]x^2 new (before: old)[button: tap]"
    ]


def test_an_unknown_text_class_keeps_its_words() -> None:
    class Wrapper:
        text = t("kept")

    class Bare:
        pass

    assert shown(p(types.TextConcat([Wrapper(), Bare()]))) == ["kept[part not shown]"]


def test_ac_4_each_level_is_indented_two_more() -> None:
    inner = types.PageBlockList([item("deep")])
    outer = types.PageBlockList([types.PageListItemBlocks([p("outer"), inner])])
    block = types.PageBlockDetails([outer], t("Fold"), True)
    assert shown(block) == ["Fold", "  - outer", "    - deep"]


def test_ac_5_numbers_from_the_start_and_reversed() -> None:
    three = [numbered(name) for name in "abc"]
    assert shown(types.PageBlockOrderedList(three, start=4)) == ["4. a", "5. b", "6. c"]
    assert shown(types.PageBlockOrderedList(three, reversed=True)) == ["3. a", "2. b", "1. c"]


def test_ac_6_a_cell_keeps_one_line() -> None:
    assert shown(table("", ["a | b", "two\nlines"])) == ["a \\| b | two lines"]


def test_ac_19_nesting_stops_at_16_levels() -> None:
    block: Any = p("bottom")
    for _ in range(40):
        block = types.PageBlockList([types.PageListItemBlocks([p("level"), block])])
    message = info(1, rich(block))
    assert message.rich_incomplete
    assert max(line.index("-") for line in message.text.split("\n") if "-" in line) <= 30
    assert "bottom" not in message.text


def test_the_block_and_character_limits() -> None:
    many = info(1, rich(types.PageBlockList([item("x")] * 1200)))
    assert many.rich_incomplete and many.text.count("- x") <= 1000
    long = info(1, rich(p("y" * 50_000)))
    assert long.rich_incomplete and len(long.text) == 35_000


def test_deeply_nested_text_ends() -> None:
    node: Any = t("core")
    for _ in range(5000):
        node = types.TextBold(node)
    assert info(1, rich(p(node))).rich_incomplete
