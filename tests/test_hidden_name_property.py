"""Random texts of a hidden name, username or address with neighbours around and inside, against
`chat_facts.clean_about`. Twice a fault of the same kind came from one change of the set of
unseen signs, so both rules are checked on many texts:

1. whatever the reading of the narrow set hid is still hidden;
2. every sign of the wide set inside a username is hidden with the username;
3. so is every sign inside the full name or number of a hidden linked chat, and between the
   spaces of a t.me address.

@spec: 071-person-card
"""

import random
import re

import pytest

from tg_reader import access, chat_facts, errors, links
from tg_reader.formatting import clean_text
from tg_reader.telegram.models import ChatInfo, ChatKind

USERNAME, TITLE, NUMBER = "secret_plans_test", "Secret Plans Test", 1000000009
SECRET = ChatInfo(-1_000_000_000_000 - NUMBER, ChatKind.SUPERGROUP, TITLE, USERNAME, False)

# The reference: the narrow set and the rules before spec 071.
NARROW = "[\u00ad\u200b-\u200f\u2060-\u2064\ufeff]"
RUN = rf"((?:[A-Za-z0-9_]|{NARROW})+)"
NAME_RUN = re.compile(RUN)
AT_NAME = re.compile(rf"(?<![A-Za-z0-9])[@＠]{RUN}")
HOST = r"(?<![A-Za-z0-9])(?:https?://)?(?:t\.me|telegram\.(?:me|dog)|telesco\.pe)\s*/\s*"
HOST_AND_NAME = re.compile(rf"{HOST}[@＠]?{RUN}", re.IGNORECASE)
TELEGRAM_ADDRESS = re.compile(rf"(?:{HOST}|tg:/*)[A-Za-z0-9_@＠+/?=&%#.\-]*", re.IGNORECASE)
DOMAIN_TAIL = re.compile(r"\.[^\W\d_]")

# Every sign of the wide set that `clean_text` keeps (the others never reach the answer): all
# below U+10000, and one of each of the three higher ranges.
SIGNS = [
    char
    for char in map(chr, (*range(0x10000), 0x1BCA0, 0x1D173, 0xE0100))
    if links._UNSEEN.match(char) and clean_text(f"a{char}b") == f"a{char}b"
]
NEIGHBOURS = [*"aZяж中7_ .,!?:;()/@-\n", "😀", "❤️", "t.me/", "1️⃣"]


def _plain(run: str) -> str:
    return re.sub(NARROW, "", run).strip("_").casefold()


def _every(pattern: re.Pattern[str], text: str) -> list[re.Match[str]]:
    found, at = [], pattern.search(text)
    while at is not None:
        found.append(at)
        at = pattern.search(text, at.start() + 1)
    return found


def _narrow_name_places(about: str) -> list[tuple[int, int]]:
    inner = {
        place
        for run in NAME_RUN.finditer(about)
        for place in range(
            run.start() + len(run[0]) - len(run[0].lstrip("_")) + 1,
            run.start() + len(run[0].rstrip("_")),
        )
    }
    addresses = [found.span() for found in TELEGRAM_ADDRESS.finditer(about)]
    pattern = re.compile(r"\s*".join(map(re.escape, TITLE.split())), re.IGNORECASE)
    spans = []
    for found in _every(pattern, about):
        start, end = found.span()
        if (
            start in inner
            or end in inner
            or (start and chat_facts._one_word(about[start - 1], about[start]))
            or (end < len(about) and chat_facts._one_word(about[end - 1], about[end]))
            or (about[start - 1 : start] in ("@", "＠") and NAME_RUN.fullmatch(found[0]))
            or any(first <= start and end <= last for first, last in addresses)
        ):
            continue
        spans.append((start, end))
    return spans


def _narrow_places(about: str, linked: bool) -> set[int]:
    spans = [
        found.span()
        for found in _every(AT_NAME, about)
        if _plain(found[1]) == USERNAME
        and not (found[1][-1] != "_" and DOMAIN_TAIL.match(about, found.end()))
    ]
    spans += (m.span() for m in _every(HOST_AND_NAME, about) if _plain(m[1]) == USERNAME)
    if linked:
        for run in NAME_RUN.finditer(about):
            if _plain(run[0]) == USERNAME:
                at = run.start() - (about[run.start() - 1 : run.start()] in ("@", "＠"))
                spans.append((at, run.end()))
        written = rf"(?<![0-9])(?:-?100)?{NUMBER}(?![0-9])"
        spans += (found.span() for found in re.finditer(written, about))
        spans += _narrow_name_places(about)
    return {place for start, end in spans for place in range(start, end)}


def _hidden_places(about: str, linked: bool, patch: pytest.MonkeyPatch) -> set[int]:
    """The places that `clean_about` replaces."""
    seen: list[tuple[int, int]] = []
    patch.setattr(chat_facts, "_replaced", lambda text, spans: seen.extend(spans) or text)
    rules = access.Access(access.parse(f"{SECRET.chat_id}\n"))
    chat_facts.clean_about(rules, {SECRET.chat_id: SECRET}, about, SECRET if linked else None)
    return {place for start, end in seen for place in range(start, end)}


def _sprinkled(rng: random.Random, word: str, signs: list[str]) -> str:
    chars = list(word)
    for _ in range(rng.choice((0, 0, 1, 2))):
        chars.insert(rng.randrange(1, len(chars)), rng.choice(signs))
    return "".join(chars)


def _side(rng: random.Random, pool: list[str]) -> str:
    return "".join(rng.choice(pool) for _ in range(rng.choice((0, 1, 1, 2, 3))))


def test_the_narrow_reading_is_still_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(71)  # noqa: S311 - the same texts each run
    pool = NEIGHBOURS + SIGNS
    middles = [
        USERNAME,
        "@" + USERNAME,
        "t.me/" + USERNAME,
        "t.me / " + USERNAME,
        TITLE,
        TITLE.replace(" ", ""),
        str(NUMBER),
        f"-100{NUMBER}",
    ]
    hidden_cases = 0
    for _ in range(4000):
        middle = rng.choice(middles)
        if rng.random() < 0.4:
            middle = _sprinkled(rng, middle, pool)
        about = clean_text(_side(rng, pool) + middle + _side(rng, pool))
        for linked in (True, False):
            before = _narrow_places(about, linked)
            hidden_cases += bool(before)
            lost = before - _hidden_places(about, linked, monkeypatch)
            assert not lost, (ascii(about), linked, sorted(lost))
    assert hidden_cases > 1000  # the texts do reach the rules


def test_every_unseen_sign_inside_a_username_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(72)  # noqa: S311
    # Around the username: nothing that could make it a part of a longer one.
    around = [*" ,!?:;()\n", "😀", "❤️", "\u3164", "\ufe0f", "\u200b"]
    for number in range(2000):
        linked = bool(number % 2)
        prefix = rng.choice(("@", "t.me/", "https://t.me/", "t.me / ", *(("",) if linked else ())))
        name = _sprinkled(rng, USERNAME, SIGNS)
        # A sign may also join a neighbouring word to the username.
        left = rng.choice(("", "join" + rng.choice(SIGNS)))
        right = rng.choice(("", rng.choice(SIGNS) + "join"))
        about = _side(rng, around) + " " + left + prefix + name + right + " " + _side(rng, around)
        cleaned = clean_text(about)
        start = cleaned.index(name)
        missed = set(range(start, start + len(name))) - _hidden_places(cleaned, linked, monkeypatch)
        assert not missed, (ascii(cleaned), linked, sorted(missed))


def test_patterns_are_built_only_for_names_in_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """With many hidden chats a pattern for each name would block the server for seconds."""
    many = {-n: ChatInfo(-n, ChatKind.GROUP, "x", f"hidden_{n}_x", False) for n in range(1, 2001)}
    rules = access.Access(access.parse("\n".join(map(str, many))))
    built: list[str] = []
    spelled = chat_facts._spelled
    monkeypatch.setattr(chat_facts, "_spelled", lambda name: built.append(name) or spelled(name))

    assert chat_facts.clean_about(rules, many, "Hello world", None) == "Hello world"
    assert built == []
    about = "See join\u3164@HIDDEN_\ufe0f7_x\u3164now"
    assert "HIDDEN" not in chat_facts.clean_about(rules, many, about, None)
    assert set(built) == {"hidden_7_x"}


def _signed_word(rng: random.Random, word: str) -> str:
    """`word` with one to three signs inside it."""
    chars = list(word)
    for _ in range(rng.choice((1, 1, 2, 3))):
        chars.insert(rng.randrange(1, len(chars)), rng.choice(SIGNS))
    return "".join(chars)


@pytest.mark.parametrize(
    "written", [TITLE, TITLE.replace(" ", ""), TITLE.upper(), str(NUMBER), f"-100{NUMBER}"]
)
def test_a_sign_inside_the_name_or_number_of_a_linked_chat(
    written: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(73)  # noqa: S311
    around = [*" ,!?:;()\n", "😀", "❤️"]
    for _ in range(600):
        middle = _signed_word(rng, written)
        about = clean_text(_side(rng, around) + " " + middle + " " + _side(rng, around))
        start = about.index(middle)
        missed = set(range(start, start + len(middle))) - _hidden_places(about, True, monkeypatch)
        assert not missed, (ascii(about), sorted(missed))


@pytest.mark.parametrize("linked", [True, False])
def test_a_sign_between_the_spaces_of_an_address(
    linked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(74)  # noqa: S311
    for _ in range(1500):
        gaps = [
            "".join(rng.choice([" ", " ", "\n", *SIGNS[:8], rng.choice(SIGNS)]) for _ in range(n))
            for n in (rng.randrange(4), rng.randrange(4))
        ]
        sign = rng.choice(SIGNS)
        gaps[rng.randrange(2)] += f" {sign} "
        name = _sprinkled(rng, USERNAME, SIGNS)
        prefix = rng.choice(("t.me", "https://t.me", "telegram.me", "telesco.pe"))
        address = f"{prefix}{gaps[0]}/{gaps[1]}{rng.choice(('', '@'))}{name}"
        about = clean_text(f"see {address} today")
        start = about.index(name)
        missed = set(range(start, start + len(name))) - _hidden_places(about, linked, monkeypatch)
        assert not missed, (ascii(about), sorted(missed))


NORMAL = [
    "Secret\u200b plans for the test of May",
    "A secret plan\ufe0fs testers meeting",
    "Secret Plans Tes\u200bting starts",
    "Call 1000\u200b0000091 or 9\u200b91000000009x",
    "Phone +1 000\u200b 000 010",
    "t.me \u200b / another_group_test and t.me\u200b today / tomorrow",
    "Write to us \u200b / later, or t. me / nobody",
    "❤️ 1️⃣0️⃣ years of the club 👨‍👩‍👧",
]


@pytest.mark.parametrize("about", NORMAL, ids=range(len(NORMAL)))
def test_normal_text_with_signs_is_not_hidden(about: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not _hidden_places(clean_text(about), True, monkeypatch), ascii(about)


@pytest.mark.parametrize(
    ("title", "written"),
    [
        ("\u2764\ufe0f Heart Club", "\u2764 Heart Club"),
        ("Co\u200bvert Ops", "Covert Ops"),
        ("Covert Ops\ufe0f", "covert  ops"),
    ],
    ids=["emoji", "zero width", "at the end"],
)
def test_a_title_with_a_sign_written_without_it(title: str, written: str) -> None:
    chat = ChatInfo(SECRET.chat_id, ChatKind.SUPERGROUP, title, None, False)
    rules = access.Access(access.parse(f"{chat.chat_id}\n"))

    cleaned = chat_facts.clean_about(rules, {chat.chat_id: chat}, f"Join {written} now", chat)

    assert cleaned == f"Join {errors.HIDDEN_CHAT} now"


@pytest.mark.parametrize(
    "host", ["t.m\ufe07e", "t\u200b.me", "tele\u200bgram.dog", "https://tele\ufe0fsco.pe"]
)
def test_a_sign_inside_the_host_of_a_spaced_address(host: str) -> None:
    rules = access.Access(access.parse(f"{SECRET.chat_id}\n"))
    about = f"see {host} / {USERNAME} today"

    cleaned = chat_facts.clean_about(rules, {SECRET.chat_id: SECRET}, about, None)

    assert USERNAME not in cleaned, ascii(cleaned)
