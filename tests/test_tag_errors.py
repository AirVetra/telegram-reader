"""The texts of spec 024 tags (functional 2.1, 2.2, 2.6; technical 5.1 (ii))."""

from tg_reader import errors
from tg_reader.errors import TagsNeedPremium, mcp_message_for


def test_tag_texts_word_for_word() -> None:
    assert errors.NO_TAGS == "No tags in Saved Messages."
    assert errors.tag_not_found("Later") == (
        "Tag not found: Later. Ask for the tags to see the list."
    )
    assert errors.more_than_one_tag("Ideas") == (
        "More than one tag fits Ideas. Rename one in Telegram."
    )
    assert errors.TAGS_NEED_PREMIUM == (
        "Tags need Telegram Premium, and the owner's account does not have it now."
    )


def test_tags_need_premium_has_its_fixed_mcp_text() -> None:
    assert mcp_message_for(TagsNeedPremium()) == errors.TAGS_NEED_PREMIUM
