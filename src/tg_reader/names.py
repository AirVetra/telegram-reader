"""Chat and sender names (spec 006, spec 013): the cleaning rules, free of other project imports.

A leaf module, so `formatting`, `service` and `commands.dialogs` can all use it without a cycle.
"""

import unicodedata

# Bidirectional marks, embeddings, overrides and isolates (category Cf, but not emoji joiners).
BIDI = frozenset("؜‎‏‪‫‬‭‮⁦⁧⁨⁩")
# The name every answer shows for the owner's own chat; Telegram names it after the owner.
SAVED_MESSAGES = "Saved Messages"

# Added after a text that was cut (message text, an event title).
SHORTENED = "… [shortened]"

LINE_BREAKS = "\n\r\x0b\x0c\x85  "


def clean_name(text: str) -> str:
    """Line breaks become spaces; other control and bidirectional characters are removed."""
    spaced = "".join(" " if ch in LINE_BREAKS else ch for ch in text)
    return "".join(ch for ch in spaced if ch not in BIDI and unicodedata.category(ch) != "Cc")


def display_name(text: str) -> str:
    """`clean_name`, then every run of Unicode whitespace (no-break, em, ideographic spaces
    too) becomes one ordinary space and the ends are stripped (the single spaces rule)."""
    return " ".join(clean_name(text).split())
