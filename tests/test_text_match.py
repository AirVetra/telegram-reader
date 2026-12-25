"""Spec 052, slice 1: words and passages on plain text (technical spec 2). No input or output."""

import time
from pathlib import Path

import pytest

from tg_reader import text_match
from tg_reader.text_match import Passage, find, parse_words


def search(text: str, words: str) -> tuple[Passage, ...]:
    return find(text, parse_words(words))


# --- the words -------------------------------------------------------------------------------


def test_words_are_split_trimmed_and_not_repeated() -> None:
    assert parse_words('  "Early",  termination. EARLY  ') == ("Early", "termination")
    assert parse_words("ёлка елка ЁЛКА") == ("ёлка",)
    assert parse_words("C++ $300") == ("C++", "$300")


@pytest.mark.parametrize("text", ["", "   ", '"..." !?'])
def test_no_word_is_refused(text: str) -> None:
    with pytest.raises(text_match.NoWords):
        parse_words(text)


def test_word_count_and_length_have_limits() -> None:
    ten = " ".join(f"w{i}" for i in range(text_match.MAX_WORDS))
    assert len(parse_words(ten)) == 10
    with pytest.raises(text_match.TooManyWords):
        parse_words(ten + " more")
    assert parse_words("x" * 50) == ("x" * 50,)
    with pytest.raises(text_match.WordTooLong):
        parse_words("x" * 51)
    with pytest.raises(text_match.WordTooLong):
        parse_words("y " * 3 + "x" * 1_000_000)


# --- matching (AC-1, AC-3) -------------------------------------------------------------------


def test_every_word_must_be_in_the_text_in_any_order() -> None:
    text = "Either side may use early termination with notice."
    assert search(text, "termination early")
    assert search(text, "termination penalty") == ()


@pytest.mark.parametrize(
    ("text", "words", "found"),
    [
        ("Termination of the lease", "terminat", True),
        ("We start on Monday", "art", False),
        ("Modern art show", "art", True),
        ("Купили ёлку, ёлка стоит", "елка", True),
        ("Елка у окна", "ёлка", True),
        ("Е\u0308лка у окна", "ёлка", True),  # the two dots as their own character
        ("Ёлка у окна", "е\u0308лка", True),
        ("ДОГОВОР АРЕНДЫ", "договор", True),
        ("the pre-term clause", "term", True),
        ("price (a+b) stated", "(a+b)", True),
        ("price aab stated", "a+b", False),  # no character of a word is a pattern
        ("fee is $300 now", "$300", True),
        ("the C++ part", "c++", True),
        ("file .env here", ".env", True),
    ],
)
def test_a_word_matches_at_the_start_of_a_word(text: str, words: str, found: bool) -> None:
    assert bool(search(text, words)) is found


# --- passages --------------------------------------------------------------------------------


def test_the_position_is_the_first_character_of_the_passage_counted_from_1() -> None:
    assert search("early termination", "termination") == (Passage(1, "early termination"),)
    text = "line one\n" * 100 + "the deposit is here\n" + "line two\n" * 100
    (passage,) = search(text, "deposit")
    assert text[passage.position - 1 :].startswith(passage.text)
    assert "deposit" in passage.text and "\n" in passage.text
    assert passage.position - 1 > 0 and text[passage.position - 2].isspace()  # whole words
    assert len(passage.text) <= 2 * text_match.PASSAGE_SIDE + text_match.MAX_WORD_CHARS


def test_at_most_three_passages_that_do_not_overlap() -> None:
    text = ("clause " + "filler " * 100) * 6
    got = search(text, "clause")
    assert len(got) == 3
    spans = sorted((p.position, p.position + len(p.text)) for p in got)
    assert all(a_end <= b for (_, a_end), (b, _) in zip(spans, spans[1:], strict=False))


def test_passages_with_the_most_words_come_first_and_each_word_is_shown() -> None:
    filler = "filler " * 100
    text = filler.join(["notice ", "notice ", "notice ", "early notice ", "penalty "])
    got = search(text, "early notice penalty")
    assert "early notice" in got[0].text
    assert any("penalty" in p.text for p in got)


def test_a_rare_word_after_many_hits_of_a_common_one_is_shown() -> None:
    text = "the " * 300_000 + "clause"
    got = search(text, "the clause")
    assert any("clause" in p.text for p in got)


def test_only_the_first_two_million_characters_are_searched() -> None:
    head = "x " * (text_match.MAX_SEARCHED // 2)
    assert search(head + "deposit", "deposit") == ()
    assert search(head[:-8] + "deposit", "deposit")


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("a-" * 1_000_000, "a-" * 24 + "b"),
        ("a" * 2_000_000, "a" * 49 + "b"),
        ("-" * 2_000_000, "-" * 49 + "b"),
        ("a " * 1_000_000, "a"),
    ],
)
def test_a_hostile_text_is_searched_in_time(text: str, word: str) -> None:
    words = (word, *(f"{word[:40]}{i}" for i in range(9)))
    started = time.monotonic()
    find(text, (word,))
    find(text, words)
    assert time.monotonic() - started < 10


def test_many_places_that_never_hold_every_word_are_chosen_from_in_time() -> None:
    words = tuple(f"w{i}" for i in range(10))
    blocks = "".join((f"w{i} w{(i + 1) % 9} " + "q " * 40) * 400 for i in range(9))
    text = blocks + "f " * 1000 + "w9"
    started = time.monotonic()
    got = find(text, words)
    assert time.monotonic() - started < 10
    assert len(got) == 3


def test_the_module_reads_and_writes_nothing() -> None:
    source = Path(text_match.__file__).read_text(encoding="utf-8")
    assert "open(" not in source and "import os" not in source


# --- the reader's own lines (review finding 1) -------------------------------------------------


def test_words_in_the_readers_own_lines_are_not_the_files() -> None:
    text = "[page 1]\nDeposit is due.\n[page 2]\nSee [page 3] of the annex."
    marks = ((0, 8), (25, 33))
    assert find(text, parse_words("page 30"), marks) == ()
    assert find(text, parse_words("deposit 2"), marks) == ()
    (passage,) = find(text, parse_words("page 3"), marks)  # written in the file
    assert passage == Passage(1, text)  # the passage and its position are the whole text's


# --- the query is cleaned like the file (finding 2) ------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "early - termination",
        "early — termination",
        "early termination…",
        "`early` `termination`",
        "ter\u00admination early",
        "\u200btermination early",
        "\ufefftermination early",
        "\u2060 termination early",
        "(early) *termination* – …",
    ],
)
def test_signs_around_and_between_words_do_not_matter(query: str) -> None:
    assert parse_words(query) in (("early", "termination"), ("termination", "early"))


def test_words_of_signs_only_are_dropped() -> None:
    assert parse_words("a - … | ** +") == ("a",)
    with pytest.raises(text_match.NoWords):
        parse_words("- — … .* $")
    assert parse_words('".env" (.env) "...so" $300 C++ #tag') == (
        ".env",
        "so",
        "$300",
        "C++",
        "#tag",
    )


# --- matching (findings 3 to 6, 9) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "words", "found"),
    [
        ("the lessor’s duty", "lessor's", True),
        ("the lessor's duty", "lessor’s", True),
        ("the lessorʼs duty", "lessor's", True),
        ("за\u0301мок", "мок", False),
        ("cafe\u0301art", "art", False),
        ("किताब", "ताब", False),
        ("किताब", "किताब", True),
        ("Договор найма, раи\u0306он", "район", True),
        ("раи\u0306он", "он", False),
        ("cafe\u0301 here", "café", True),
        ("❤\ufe0ftermination", "termination", True),
        ("_Termination_ of lease", "termination", True),
        ("early_termination = 1", "termination", True),
        ("租赁合同条款", "合同", True),
        ("天天气很好", "天气", True),
        ("สัญญาเช่า", "เช่า", True),
        ("使用API接口", "api", True),
        ("これは契約書です", "契約", True),
        ("\u0958लम", "\u0958लम", True),
        ("price a\\|b deposit", "a|b", True),
        ("price a|b deposit", "a|b", True),
        ("path C:\\\\temp", "C:\\temp", True),
    ],
)
def test_word_borders_and_equal_signs(text: str, words: str, found: bool) -> None:
    assert bool(search(text, words)) is found


# --- every word is shown where three passages can hold them (finding 7) -----------------------


def shown(passages: tuple[Passage, ...], words: tuple[str, ...]) -> set[str]:
    return {w for w in words for p in passages if find(p.text, (w,))}


@pytest.mark.parametrize("gap", [50, 110, 150, 200, 250, 290, 320, 500])
def test_two_words_are_both_shown(gap: int) -> None:
    text = "x " * 200 + "alpha " + "y " * (gap // 2) + "beta " + "z " * 200
    got = search(text, "alpha beta")
    assert shown(got, ("alpha", "beta")) == {"alpha", "beta"}
    for p in got:
        assert text[p.position - 1 :].startswith(p.text)
        assert len(p.text) <= text_match.MAX_PASSAGE_CHARS


def test_six_words_in_three_pairs_far_apart_are_all_shown() -> None:
    far = "filler " * 300
    words = ("aa", "bb", "cc", "dd", "ee", "ff")
    text = far.join(["aa " + "q " * 100 + "bb", "cc dd", "ee " + "q " * 100 + "ff"])
    assert shown(search(text, " ".join(words)), words) == set(words)


def test_four_words_that_need_the_right_choice_are_all_shown() -> None:
    # A passage that holds the most words here would leave two words for two more places.
    def at(position: int, word: str, text: list[str]) -> None:
        text[position : position + len(word)] = word

    text = list(" " * 4000)
    for position, word in [(0, "aa"), (200, "bb"), (290, "cc"), (450, "dd"), (2000, "ee")]:
        at(position, word, text)
    words = ("aa", "bb", "cc", "dd", "ee")
    assert shown(search("".join(text), " ".join(words)), words) == set(words)


def test_a_common_word_far_from_its_first_places_is_shown_with_a_rare_one() -> None:
    far = "f " * 500
    text = "the " * 2000 + far + "clause" + far + "penalty the"
    got = search(text, "the clause penalty")
    assert shown(got, ("the", "clause", "penalty")) == {"the", "clause", "penalty"}


# --- the second check ------------------------------------------------------------------------


def test_a_long_run_of_backslashes_is_searched_in_time() -> None:
    started = time.process_time()
    assert search("\\" * 60 + " b", "\\" * 40 + "b") == ()
    assert search("path " + "\\" * 80 + "b", "\\" * 40 + "b")  # each shown twice in a sheet
    assert search("a " + "\\" * 3 + "|b", "\\\\|b")
    assert time.process_time() - started < 2


def _at(places: dict[int, str], length: int) -> str:
    """A text of `length` characters with each word at its place and dots between."""
    text = list("." * length)
    for at, word in places.items():
        text[at - 1 : at + len(word) + 1] = f" {word} " if at else f"{word}  "
    return "".join(text)[:length]


def test_a_place_that_overlaps_an_earlier_one_is_still_tried() -> None:
    places = {0: "bb", 91: "bb", 94: "bb", 297: "dd", 440: "cc", 443: "dd"}
    text = _at(places, 456)
    shown = " ".join(passage.text for passage in search(text, "cc bb dd"))
    assert all(word in shown for word in ("bb", "cc", "dd"))


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("ใช้API ใหม่", "API"),  # after a Thai tone mark
        ("ที่2567", "2567"),
        ("は\u3099API", "API"),
        ("x \u200ctermination", "termination"),
        ("\u200dtermination", "termination"),
        ("a non\u2011compete clause", "non-compete"),
        ("a non-compete clause", "non\u2011compete"),
    ],
)
def test_marks_of_other_scripts_stray_joiners_and_hard_hyphens(text: str, words: str) -> None:
    assert search(text, words)


@pytest.mark.parametrize("text", ["می\u200cخواهم", "می\u200dخواهم", "е\u0301خواهم"])
def test_a_joiner_or_mark_between_letters_still_joins(text: str) -> None:
    assert search(text, "خواهم") == ()


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("early termination", "\u200ctermination"),
        ("early termination", "termination\u200d"),
        ("early termination", "termi\u200cnation"),
        ("termi\u200cnation", "termination"),
        ("می\u200cخواهم", "می\u200cخواهم"),
        ("می\u200cخواهم", "میخواهم"),
        ("میخواهم", "می\u200cخواهم"),
    ],
)
def test_joiners_do_not_count_in_the_words_or_inside_a_found_word(text: str, words: str) -> None:
    assert search(text, words)
