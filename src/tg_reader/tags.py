"""Saved Messages tags (spec 024): the label of a tag and the rule that finds a tag by text.

A leaf module like `names`, so `service` and `formatting` can both use it without a cycle.
"""

import unicodedata

from tg_reader.names import display_name
from tg_reader.telegram.models import SavedTag

CUSTOM_EMOJI = "[custom emoji]"
# Emoji variation selectors: "⭐" and "⭐️" are one emoji.
_SELECTORS = str.maketrans("", "", "\ufe0f\ufe0e")


class Ambiguous:
    """The answer of `match_tag` when several different tags fit the text."""

    __slots__ = ()


AMBIGUOUS = Ambiguous()


def _name(tag: SavedTag) -> str:
    """The tag's name after cleaning; empty when it has none."""
    return display_name(tag.title) if tag.title else ""


def tag_label(tag: SavedTag) -> str:
    """The emoji (`[custom emoji]` for a custom one), then a space and the name if there is one."""
    head = tag.emoji if tag.emoji is not None else CUSTOM_EMOJI
    name = _name(tag)
    return f"{head} {name}" if name else head


def normalise(text: str) -> str:
    """Single spaces and stripped ends, Unicode NFC, casefold, variation selectors removed."""
    cleaned = display_name(text.translate(_SELECTORS))
    return unicodedata.normalize("NFC", cleaned).casefold()


def _forms(tag: SavedTag) -> set[str]:
    """The texts that find the tag: whole label, name alone, emoji alone (not for a custom one)."""
    forms = {normalise(tag_label(tag))}
    name = _name(tag)
    if name:
        forms.add(normalise(name))
    if tag.emoji is not None:
        forms.add(normalise(tag.emoji))
    forms.discard("")
    return forms


def match_tag(
    tags: list[SavedTag] | tuple[SavedTag, ...], given: str
) -> SavedTag | None | Ambiguous:
    """The one tag that fits `given`, `None` when none does, `AMBIGUOUS` when several do."""
    wanted = normalise(given)
    if not wanted:
        return None
    fits: dict[str, SavedTag] = {}
    for tag in tags:
        if wanted in _forms(tag):
            fits.setdefault(tag.key, tag)
    if not fits:
        return None
    if len(fits) > 1:
        return AMBIGUOUS
    return next(iter(fits.values()))
