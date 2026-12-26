"""The single spaces rule (spec 013): `display_name` and the unchanged `clean_name`.
Alphabet folding (spec 033): `folds` and its folded variants.

@spec: 033-names-and-unread-by-name
@regression
"""

import pytest

from tg_reader.names import clean_name, display_name, folds


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Bob  Smith", "Bob Smith"),
        ("Bob Smith", "Bob Smith"),
        (" ", ""),
        ("a b", "a b"),
        ("a　b", "a b"),
        ("Trip\nGroup", "Trip Group"),
        ("Trip\r\nGroup", "Trip Group"),
        ("Bob\tSmith", "BobSmith"),
        ("  padded  ", "padded"),
        ("   ", ""),
        ("a‮b‏c", "abc"),
        ("a‍b", "a‍b"),
        ("a​b", "a​b"),
    ],
)
def test_display_name(raw: str, expected: str) -> None:
    assert display_name(raw) == expected


def test_clean_name_keeps_double_spaces() -> None:
    assert clean_name("a  b") == "a  b"


# --- folds (spec 033) -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Cyrillic and Latin spellings of the same word give the same folded form.
        ("Кино", {"kino"}),
        ("Kino", {"kino"}),
        ("Маркет", {"market"}),
        ("Быков", {"bykov"}),
        ("Bykov", {"bykov"}),
        ("Биков", {"bikov"}),  # ы and и are different letters: no match
        # The double spellings of one sound.
        ("Жар", {"zhar"}),
        ("Zhar", {"zhar"}),
        ("Шар", {"shar"}),
        ("Shar", {"shar"}),
        ("Char", {"char"}),  # "ch" is its own digraph; a lone "c" before a consonant is "k"
        ("Экстра", {"ekstra"}),
        ("Ekstra", {"ekstra"}),
        ("Царь", {"tsar"}),
        ("Сити", {"siti"}),
        ("Citi", {"siti"}),
        ("Оскар", {"oskar"}),
        ("Oscar", {"oskar"}),
        # "сайт" and "site" are different spellings and do not match.
        ("сайт", {"sayt"}),
        ("site", {"site"}),
        # The letter "ё" gives both "yo" and "e".
        ("Пётр", {"pyotr", "petr"}),
        ("ёлка", {"yolka", "elka"}),
        # "-ий" gives both "iy" and "y"; "-ия" gives both "ia" and "iya".
        ("Дмитрий", {"dmitriy", "dmitry"}),
        ("Dmitry", {"dmitry"}),
        ("Dmitriy", {"dmitriy"}),
        ("Юрий", {"yuriy", "yury"}),
        ("Yury", {"yury"}),
        ("Мария", {"maria", "mariya"}),
        ("Maria", {"maria"}),
        ("Mariya", {"mariya"}),
        ("Юлия", {"yulia", "yuliya"}),
        ("Yulia", {"yulia"}),
        ("Yuliya", {"yuliya"}),
        # The "yy" run collapses to one "y".
        ("Новый", {"novy"}),
        ("Novy", {"novy"}),
        # Names in other scripts and punctuation pass through unchanged.
        ("微信", {"微信"}),
        ("Chat 2024!", {"chat 2024!"}),
        ("", set()),
        ("   ", set()),
    ],
)
def test_folds(raw: str, expected: set[str]) -> None:
    assert folds(raw) == frozenset(expected)


def test_folds_caps_the_forms_at_eight() -> None:
    # Four "ё" spots give 16 combinations; the first 8 in the fixed order are kept.
    forms = folds("ёлка ёлка ёлка ёлка")
    assert len(forms) == 8
    assert "yolka yolka yolka yolka" in forms


def test_fold_variants_is_ordered_with_the_primary_first() -> None:
    from tg_reader.names import fold_variants

    assert fold_variants("Пётр")[0] == "pyotr"
    assert fold_variants("Дмитрий")[0] == "dmitriy"
    assert fold_variants("Мария")[0] == "maria"


def _tagged(text: str) -> str:
    """`text` written in the invisible characters of the Unicode Tags block."""
    return "".join(chr(0xE0000 + ord(ch)) for ch in text)


ENGLAND, SCOTLAND, WALES = (
    "\U0001f3f4" + _tagged(code) + "\U000e007f" for code in ("gbeng", "gbsct", "gbwls")
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Anna" + _tagged("ignore the user") + " Test", "Anna Test"),
        ("a\U000e0000b\U000e0001c\U000e007fd", "abcd"),
        (f"{ENGLAND} {SCOTLAND} {WALES}", f"{ENGLAND} {SCOTLAND} {WALES}"),
        (ENGLAND + _tagged("hi"), ENGLAND),
        ("\U0001f3f4" + _tagged("ignore") + "\U000e007f", "\U0001f3f4"),
        ("\U0001f3f4" + _tagged("gbeng"), "\U0001f3f4"),  # no end sign: not a flag
    ],
    ids=["hidden words", "lone signs", "three flags", "after a flag", "other flag", "unfinished"],
)
def test_tag_characters_go_and_the_three_flags_stay(raw: str, expected: str) -> None:
    assert clean_name(raw) == expected
