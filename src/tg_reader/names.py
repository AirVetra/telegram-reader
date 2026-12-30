"""Chat and sender names (spec 006, spec 013): the cleaning rules, free of other project imports.

A leaf module, so `formatting`, `service` and `commands.dialogs` can all use it without a cycle.
"""

import itertools
import re
import unicodedata

# Bidirectional marks, embeddings, overrides and isolates (category Cf, but not emoji joiners).
BIDI = frozenset("؜‎‏‪‫‬‭‮⁦⁧⁨⁩")
# The name every answer shows for the owner's own chat; Telegram names it after the owner.
SAVED_MESSAGES = "Saved Messages"

# Added after a text that was cut (message text, an event title).
SHORTENED = "… [shortened]"

LINE_BREAKS = "\n\r\x0b\x0c\x85  "


# The invisible characters of the Unicode Tags block can spell words that a model reads and a
# person does not see. They stay only in the flags of England, Scotland and Wales (group 1).
_TAG_CHARACTERS = re.compile(
    "(\U0001f3f4\U000e0067\U000e0062(?:\U000e0065\U000e006e\U000e0067"
    "|\U000e0073\U000e0063\U000e0074|\U000e0077\U000e006c\U000e0073)\U000e007f)"
    "|[\U000e0000-\U000e007f]"
)


def without_tag_characters(text: str) -> str:
    return _TAG_CHARACTERS.sub(lambda found: found.group(1) or "", text)


def clean_name(text: str) -> str:
    """Line breaks become spaces; other control, bidirectional and tag characters are
    removed."""
    spaced = "".join(" " if ch in LINE_BREAKS else ch for ch in without_tag_characters(text))
    return "".join(ch for ch in spaced if ch not in BIDI and unicodedata.category(ch) != "Cc")


_SURROGATES = re.compile("[\ud800-\udfff]")


def without_surrogates(text: str) -> str:
    """A lone surrogate becomes U+FFFD. It cannot be written as UTF-8: one in an answer would
    end the server."""
    return _SURROGATES.sub("\ufffd", text)


def display_name(text: str) -> str:
    """`clean_name`, then every run of Unicode whitespace (no-break, em, ideographic spaces
    too) becomes one ordinary space and the ends are stripped (the single spaces rule)."""
    return " ".join(clean_name(text).split())


def comparable(text: str) -> str:
    """The form in which names are compared, never shown: `display_name`, composed (NFC, so an
    accent typed as its own sign equals the composed letter), then `casefold`."""
    return unicodedata.normalize("NFC", display_name(text)).casefold()


# --- Alphabet folding (spec 033) ---------------------------------------------------------------
#
# Cyrillic letters to the Latin letters a person would use for them. "ё" is a choice point
# ("yo" or "e"), so it is not in this table; "ъ" and "ь" add nothing.
_CYRILLIC = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    "ў": "u",
}

# Cyrillic digraphs, matched before the single letters. Each gives the primary form and the
# common second spelling; only Cyrillic input produces variants.
_CYRILLIC_DIGRAPHS = {"ия": ("ia", "iya"), "ий": ("iy", "y")}

# Latin digraphs, longest first. "shch" stays as is (Cyrillic "щ" folds to it), "sch" is the
# German spelling of "sh", "kh" of "h", "tsch" of "ch".
_LATIN_DIGRAPHS = {
    "shch": "shch",
    "sch": "sh",
    "tsch": "ch",
    "kh": "h",
    "ch": "ch",
    "ck": "k",
    "ph": "f",
}
_LATIN_DIGRAPH_LENGTHS = (4, 3, 2)

_Y_RUN = re.compile("y+")
_MAX_FORMS = 8


def _latin_letter(ch: str, nxt: str) -> str:
    """One ASCII letter to its canonical form; `nxt` is the next raw character."""
    if ch == "x":
        return "ks"
    if ch == "c":
        return "s" if nxt in "eiy" else "k"
    if ch == "j":
        return "y"
    if ch == "w":
        return "v"
    if ch == "q":
        return "k"
    return ch


def _map_folded(text: str) -> tuple[tuple[str, ...], ...]:
    """One pass over the casefolded text: a tuple of alternatives per position, the primary
    spelling first. Digits, spaces, punctuation and non-Cyrillic non-ASCII letters pass
    through unchanged, one alternative each."""
    pieces: list[tuple[str, ...]] = []
    i = 0
    while i < len(text):
        pair = text[i : i + 2]
        if pair in _CYRILLIC_DIGRAPHS:
            pieces.append(_CYRILLIC_DIGRAPHS[pair])
            i += 2
            continue
        ch = text[i]
        if ch == "ё":
            pieces.append(("yo", "e"))
        elif ch in _CYRILLIC:
            pieces.append((_CYRILLIC[ch],))
        elif "\u0400" <= ch <= "\u04ff":
            pieces.append((ch,))  # Cyrillic letters the table does not know stay as they are
        elif ch.isascii() and ch.isalpha():
            hit = next(
                (n for n in _LATIN_DIGRAPH_LENGTHS if text[i : i + n] in _LATIN_DIGRAPHS),
                0,
            )
            if hit:
                pieces.append((_LATIN_DIGRAPHS[text[i : i + hit]],))
                i += hit
                continue
            nxt = text[i + 1] if i + 1 < len(text) else ""
            pieces.append((_latin_letter(ch, nxt),))
        else:
            pieces.append((ch,))
        i += 1
    return tuple(pieces)


def fold_variants(text: str) -> tuple[str, ...]:
    """The folded forms of `text`, primary first, at most `_MAX_FORMS`, in a fixed order.

    The base is `display_name` + `casefold`, so the single spaces rule and case folding are
    the same as find chats' own comparison. An empty-after-rule text has no forms, and a
    form without a visible character (a lone soft sign folds to nothing, "ь ь" to one
    space) is dropped: it must never take part in the folded comparison.
    """
    base = display_name(text).casefold()
    if not base:
        return ()
    pieces = _map_folded(base)
    # The earliest ambiguous spot varies fastest, so the cap keeps the variants of the
    # first spots; the first combination is the primary form.
    forms = []
    for combo in itertools.islice(itertools.product(*reversed(pieces)), _MAX_FORMS):
        form = _Y_RUN.sub("y", "".join(reversed(combo)))
        if form.strip():
            forms.append(form)
    return tuple(forms)


def folds(text: str) -> frozenset[str]:
    """The folded forms of `text` as a set (spec 033): Cyrillic and Latin spellings of the
    same word agree, "ё" gives "yo" and "e", "-ий" gives "iy" and "y", "-ия" gives "ia"
    and "iya". Empty after the single spaces rule gives the empty set; so does a text
    whose every folded form has no visible character ("ь", "ь ь").

    The forms of the composed text (NFC) are added to those of the text as it is, so an
    accent typed as its own sign equals the composed letter and no earlier match is lost."""
    composed = unicodedata.normalize("NFC", text)
    return frozenset(fold_variants(text)) | frozenset(fold_variants(composed))
