"""Pure rules for Saved Messages tags (spec 024, technical spec 4.1)."""

from tg_reader.tags import AMBIGUOUS, match_tag, tag_label
from tg_reader.telegram.models import SavedTag

STAR = SavedTag("e:⭐", "⭐", "Read later", 2)
FIRE = SavedTag("e:🔥", "🔥", None, 1)
IDEAS = SavedTag("c:101", None, "Ideas", 3)
BARE = SavedTag("c:102", None, None, 1)
TAGS = [STAR, FIRE, IDEAS, BARE]


def test_emoji_label_with_and_without_name() -> None:
    assert tag_label(STAR) == "⭐ Read later"
    assert tag_label(FIRE) == "🔥"


def test_custom_emoji_label_with_and_without_name() -> None:
    assert tag_label(IDEAS) == "[custom emoji] Ideas"
    assert tag_label(BARE) == "[custom emoji]"


def test_label_name_cannot_hold_a_line_break_or_bidi_mark() -> None:
    tag = SavedTag("e:⭐", "⭐", "Read\nlater \u202eevil", 1)
    assert tag_label(tag) == "⭐ Read later evil"


def test_label_name_empty_after_cleaning_counts_as_none() -> None:
    assert tag_label(SavedTag("e:🔥", "🔥", " \n\u202e ", 1)) == "🔥"
    assert tag_label(SavedTag("c:5", None, "\u200e", 1)) == "[custom emoji]"


def test_whole_label_matches() -> None:
    assert match_tag(TAGS, "⭐ Read later") is STAR


def test_name_alone_matches() -> None:
    assert match_tag(TAGS, "Read later") is STAR


def test_emoji_alone_matches() -> None:
    assert match_tag(TAGS, "🔥") is FIRE
    assert match_tag(TAGS, "⭐") is STAR


def test_tag_given_in_lower_case_matches() -> None:
    assert match_tag(TAGS, "read later") is STAR
    assert match_tag(TAGS, "⭐ READ LATER") is STAR


def test_extra_spaces_do_not_matter() -> None:
    assert match_tag(TAGS, "  Read \t later  ") is STAR


def test_variation_selector_does_not_matter() -> None:
    assert match_tag(TAGS, "⭐\ufe0f") is STAR
    assert match_tag([SavedTag("e:⭐\ufe0f", "⭐\ufe0f", None, 1)], "⭐") is not None
    assert match_tag(TAGS, "⭐\ufe0e Read later") is STAR


def test_custom_tag_matches_by_name_and_by_label() -> None:
    assert match_tag(TAGS, "ideas") is IDEAS
    assert match_tag(TAGS, "[custom emoji] Ideas") is IDEAS


def test_unnamed_custom_tag_matches_by_label() -> None:
    assert match_tag(TAGS, "[custom emoji]") is BARE


def test_two_custom_tags_of_one_name_are_ambiguous() -> None:
    other = SavedTag("c:103", None, "Ideas", 1)
    assert match_tag([IDEAS, other], "Ideas") is AMBIGUOUS
    assert match_tag([IDEAS, other], "[custom emoji] Ideas") is AMBIGUOUS


def test_two_tags_with_one_emoji_are_ambiguous() -> None:
    other = SavedTag("e:⭐x", "⭐", "Later", 1)
    assert match_tag([STAR, other], "⭐") is AMBIGUOUS
    assert match_tag([STAR, other], "Later") is other


def test_no_tag_fits() -> None:
    assert match_tag(TAGS, "Nothing") is None
    assert match_tag(TAGS, "   ") is None
    assert match_tag([], "⭐") is None
