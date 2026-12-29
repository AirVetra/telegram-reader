"""Finding words in the text of a file (spec 052, technical spec 2).

A leaf module: no Telegram client and no third-party package, and no input or output. The text
is the text as `attachment_text` shows it and is never changed here, so a position means the
same in both. What the reader itself wrote into the text ("[page 2]", "Row 3: A=") is given as
`marks` and holds no word.
"""

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from tg_reader.attachments import normalize_text

MAX_WORDS = 10
MAX_WORD_CHARS = 50
MAX_SEARCHED = 2_000_000  # characters of one file that are searched
PASSAGE_SIDE = 150  # characters before and after the found word
MAX_PASSAGES = 3
MAX_PASSAGE_CHARS = 2 * PASSAGE_SIDE + MAX_WORD_CHARS
_SPAN = 2 * PASSAGE_SIDE  # found words this close together fit into one passage
_MAX_HITS = 1000  # places of one word that a passage is chosen from
_REPS = 5  # places kept for one set of words
_EDGES = "\"'«»“”„‘’‚‛‟‹›`´,.;:!?…()[]{}<>-‐‑‒–—―−*_~|、。，．：；！？（）「」『』【】《》¿¡"
_APOSTROPHES = "'’‘ʼ′＇"
_HYPHENS = "-\u2010\u2011"  # the plain, the typographic and the non-breaking one
_JOINERS = "\u200c\u200d"
# Scripts that are written without spaces, so a word may start anywhere: Thai, Lao, Burmese,
# Khmer, Japanese and Chinese.
_NO_SPACES = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf"
    "\u4e00-\u9fff\uaa60-\uaa7f\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff"
)
_HAS_NO_SPACES = re.compile(f"[{_NO_SPACES}]")
_SPACE = re.compile(r"\s")


class BadWords(ValueError):
    """The words cannot be searched for."""


class NoWords(BadWords):
    pass


class TooManyWords(BadWords):
    pass


class WordTooLong(BadWords):
    pass


@dataclass(frozen=True)
class Passage:
    """`position`: the first character of `text` in the whole text, counted from 1, as the
    `start` of `attachment_text`."""

    position: int
    text: str


def _trimmed(part: str) -> str:
    """`part` without the signs around it; "$300", "C++" and ".env" keep theirs."""
    word = part.rstrip(_EDGES).lstrip(_EDGES.replace(".", ""))
    if word.startswith(".") and not (len(word) > 1 and word[1].isalnum()):
        word = word.lstrip(_EDGES)
    return word


def _composed(text: str) -> str:
    """NFC, but a letter that NFC would take apart ("\u0958") stays as it is."""
    pieces = re.split("([\u0958-\u095f\u09dc-\u09df\ufb1d-\ufb4e])", text)
    return "".join(
        piece if at % 2 else unicodedata.normalize("NFC", piece) for at, piece in enumerate(pieces)
    )


def parse_words(text: str, any_word: bool = False) -> tuple[str, ...]:
    """The words of `text`, cleaned as file text is, without the signs around them, without
    words that are only signs and without repeats. `any_word` (spec 072): a repeat differs
    in capital letters only, because matching does not find "Strasse" for "Straße"."""
    words: dict[str, str] = {}
    # A joiner does not count: the pattern of a word steps over the joiners of the file.
    cleaned = _composed(normalize_text(text).translate(dict.fromkeys(map(ord, _JOINERS))))
    for part in cleaned.split():
        word = _trimmed(part)
        if not any(ch.isalnum() for ch in word):
            continue
        if len(word) > MAX_WORD_CHARS:
            raise WordTooLong
        key = word.lower() if any_word else word.casefold()
        key = key.replace("ё", "е").replace("\u2010", "-").replace("\u2011", "-")
        words.setdefault(key, word)
        if len(words) > MAX_WORDS:
            raise TooManyWords
    if not words:
        raise NoWords
    return tuple(words.values())


def _character(ch: str) -> str:
    """The pattern of one character of a word: itself, or what stands for it in a file."""
    if ch in "еёЕЁ":
        return "(?:[её]\u0308?)"
    if ch in _APOSTROPHES:
        return f"[{_APOSTROPHES}]"
    if ch in _HYPHENS:
        return f"[\\{_HYPHENS}]"
    parts = unicodedata.normalize("NFD", ch)
    if len(parts) > 1:  # "й" as one character or as "и" and its mark
        return f"(?:{re.escape(ch)}|{re.escape(parts)})"
    return re.escape(ch)


def _body(word: str, between: str) -> str:
    """The pattern of the characters of a word. A cell of a sheet shows "a|b" as "a\\|b" and one
    backslash as two, so a run of them is one count: a count for each would take forever to
    fail on a long run. `between`: what may stand between two of the characters."""
    pieces: list[str] = []
    for run in re.finditer(r"(\\*)(\|?)([^\\|]?)", word):
        slashes, bar, ch = len(run[1]), run[2], run[3]
        if bar:
            pieces.append(rf"\\{{{slashes},{2 * slashes + 1}}}\|")
        elif slashes:
            pieces.append(rf"\\{{{slashes},{2 * slashes}}}")
        if ch:
            pieces.append(_character(ch))
    return between.join(pieces)


def _inside_marks(text: str) -> str:
    """The marks of `text` that belong to the letter before them, for a character class."""
    found = [
        ch
        for ch in set(text)
        if unicodedata.category(ch) in ("Mn", "Mc")
        and not "\ufe00" <= ch <= "\ufe0f"
        and not _HAS_NO_SPACES.match(ch)  # after a Thai letter and its mark a word may start
    ]
    return re.escape("".join(sorted(found)))


def _pattern(word: str, marks: str, between: str) -> re.Pattern[str]:
    """`word` at the start of a word, capitals ignored. Every character is escaped, so no word
    is a pattern. A letter or digit before it, or a mark of the letter before, or one of these
    and a joiner, means no start; "_", the scripts without spaces and a joiner on its own do
    not."""
    body = _body(word, between)
    first = word[0]
    if _HAS_NO_SPACES.match(first):
        before = ""
    elif first.isalnum():
        letter = f"[^\\W_{_NO_SPACES}]"
        before = f"(?<!{letter})(?<!{letter}[{_JOINERS}])"
        if marks:
            before += f"(?<![{marks}])(?<![{marks}][{_JOINERS}])"
    else:  # a long run of one sign is tried once, not at each place
        before = f"(?<!{re.escape(first)})"
    return re.compile(before + body, re.IGNORECASE)


def _blank(text: str, marks: Sequence[tuple[int, int]]) -> str:
    """`text` with the reader's own parts replaced by a character that no word holds, one for
    one, so that every position stays."""
    pieces: list[str] = []
    done = 0
    for start, end in marks:
        start, end = min(start, len(text)), min(end, len(text))
        pieces += (text[done:start], "\0" * (end - start))
        done = end
    pieces.append(text[done:])
    return "".join(pieces)


def _hits(text: str, words: tuple[str, ...], every: bool) -> list[list[tuple[int, int]]] | None:
    """The places (start, end) of each word, in text order. `every`: `None` when a word is not
    there; without it, that word has no places."""
    inside = _inside_marks(text)
    # Few texts have joiners, and only they pay for stepping over them. A few in one place are
    # enough, and a found word stays short.
    between = f"[{_JOINERS}]{{0,3}}" if any(joiner in text for joiner in _JOINERS) else ""
    patterns = [_pattern(word, inside, between) for word in words]
    places: list[dict[int, int]] = []
    capped: list[int] = []
    for number, pattern in enumerate(patterns):
        found: dict[int, int] = {}
        for match in pattern.finditer(text):
            found[match.start()] = match.end()
            if len(found) == _MAX_HITS:
                capped.append(number)
                break
        if not found and every:
            return None
        places.append(found)
    # A common word has more places than are kept: look for it also near the other words.
    for number in capped:
        for other, found in enumerate(places):
            if other not in capped:
                for start in list(found):
                    near = patterns[number].search(text, max(0, start - _SPAN), start + _SPAN)
                    if near:
                        places[number][near.start()] = near.end()
    return [sorted(found.items()) for found in places]


@dataclass(frozen=True)
class _Place:
    """Words found close together: from `first` to `last`, holding the words of `words` (one
    bit for each)."""

    first: int
    last: int
    words: int


def _places(hits: list[list[tuple[int, int]]]) -> Iterator[_Place]:
    """For each found word the place that starts with it, in text order."""
    starts = [[start for start, _ in found] for found in hits]
    for first in sorted({start for found in starts for start in found}):
        last, words = first, 0
        for number, found in enumerate(hits):
            at = bisect_left(starts[number], first)
            if at < len(found) and found[at][1] <= first + _SPAN:
                words |= 1 << number
                last = max(last, found[at][1])
        if words:
            yield _Place(first, last, words)


def _pool(places: list[_Place]) -> list[_Place]:
    """A few places of each set of words that do not overlap: enough to add passages from."""
    kept: dict[int, list[_Place]] = {}
    for place in places:
        same = kept.setdefault(place.words, [])
        if len(same) < _REPS and (not same or place.first >= same[-1].last):
            same.append(place)
    return [place for same in kept.values() for place in same]


def _apart(a: _Place, b: _Place, gap: int = 0) -> bool:
    return a.first >= b.last + gap or a.last + gap <= b.first


def _cover(places: list[_Place], full: int) -> list[_Place]:
    """At most `MAX_PASSAGES` (3) places, one after another, that together hold every word, or
    none when there are none. All places count, not a sample of them: of the places with one
    set of words, a later one never ends earlier, so the first one that starts late enough is
    the best one to go on from."""
    by_words: dict[int, list[_Place]] = {}
    for place in places:
        by_words.setdefault(place.words, []).append(place)
    firsts = {words: [p.first for p in same] for words, same in by_words.items()}
    if full in by_words:
        return [by_words[full][0]]
    one: dict[int, tuple[_Place, ...]] = {words: (same[0],) for words, same in by_words.items()}
    two: dict[int, tuple[_Place, ...]] = {}
    for covered, chain in one.items():
        after = chain[-1].last
        for words, same in by_words.items():
            if not words & ~covered:
                continue
            at = bisect_left(firsts[words], after)
            if at == len(same):
                continue
            union = covered | words
            known = two.get(union)
            if known is None or same[at].last < known[-1].last:
                two[union] = (*chain, same[at])
    if full in two:
        return list(two[full])
    # For each set of missing words, the place that holds them all and starts last.
    latest: list[_Place | None] = [None] * (full + 1)
    for words, same in by_words.items():
        latest[words] = same[-1]
    for number in range(full.bit_length()):
        for need in range(full + 1):
            if not need >> number & 1:
                more = latest[need | 1 << number]
                known_place = latest[need]
                if more and (known_place is None or more.first > known_place.first):
                    latest[need] = more
    for covered, chain in two.items():
        need = full & ~covered
        last = latest[need]
        if last and last.first >= chain[-1].last:
            found = min(
                (
                    same[bisect_left(firsts[words], chain[-1].last)]
                    for words, same in by_words.items()
                    if words & need == need and same[-1].first >= chain[-1].last
                ),
                key=lambda p: p.first,
            )
            return [*chain, found]
    return []


def _choose(places: list[_Place], full: int) -> list[_Place]:
    """Places that show every word where `MAX_PASSAGES` can, then more places: one that adds a
    word first, then one with more words, then the earlier one."""
    chosen = _cover(places, full)
    pool = _pool(places)
    shown = 0
    for place in chosen:
        shown |= place.words
    while len(chosen) < MAX_PASSAGES:
        free = [p for p in pool if all(_apart(p, other, _SPAN) for other in chosen)]
        if not free:
            break
        best = max(
            free,
            key=lambda p: ((p.words & ~shown).bit_count(), p.words.bit_count(), -p.first),
        )
        chosen.append(best)
        shown |= best.words
    return sorted(chosen, key=lambda p: (-p.words.bit_count(), p.first))


def _passage(text: str, place: _Place, low: int, high: int) -> Passage:
    """The found words of `place` with text on each side, between `low` and `high`, cut at
    spaces."""
    first, last = place.first, place.last
    side = max(0, min(PASSAGE_SIDE, (MAX_PASSAGE_CHARS - (last - first)) // 2))
    left, right = max(low, first - side), min(high, last + side, len(text))
    if left and not text[left - 1].isspace():
        space = _SPACE.search(text, left, first)
        left = space.end() if space else left
    if right < len(text) and not text[right].isspace():
        spaces = (m.start() for m in _SPACE.finditer(text, last, right))
        right = max(spaces, default=right)
    while left < first and text[left].isspace():
        left += 1
    return Passage(left + 1, text[left:right].rstrip())


def find(
    text: str, words: tuple[str, ...], marks: Sequence[tuple[int, int]] = ()
) -> tuple[Passage, ...]:
    """Up to `MAX_PASSAGES` passages of the first `MAX_SEARCHED` characters of `text`, or none
    when not every word is there. Passages do not overlap; every word is in one of them where
    that many passages can hold them all; the one with the most words comes first. `marks`:
    the parts (start, end) that the reader wrote, in text order; no word is found in them."""
    text = text[:MAX_SEARCHED]
    hits = _hits(_blank(text, marks), words, every=True)
    return () if hits is None else _passages(text, hits)


def find_any(
    text: str, words: tuple[str, ...], marks: Sequence[tuple[int, int]] = ()
) -> tuple[tuple[str, ...], tuple[Passage, ...]]:
    """As `find`, but one word is enough (spec 072): the words of `words` that are there, in
    their order, and the passages of those words. Both are empty when none is there."""
    text = text[:MAX_SEARCHED]
    hits = _hits(_blank(text, marks), words, every=False) or []
    there = [(word, places) for word, places in zip(words, hits, strict=True) if places]
    if not there:
        return (), ()
    return tuple(w for w, _ in there), _passages(text, [places for _, places in there])


def _passages(text: str, hits: list[list[tuple[int, int]]]) -> tuple[Passage, ...]:
    """The passages of `text` for the places of the words that are there."""
    chosen = _choose(list(_places(hits)), (1 << len(hits)) - 1)
    # Each passage may reach half of the way to its neighbours' words, so none overlap.
    ordered = sorted(chosen, key=lambda p: p.first)
    between = [(a.last + b.first) // 2 for a, b in zip(ordered, ordered[1:], strict=False)]
    bounds = dict(
        zip(ordered, zip([0, *between], [*between, len(text)], strict=False), strict=False)
    )
    return tuple(_passage(text, place, *bounds[place]) for place in chosen)
