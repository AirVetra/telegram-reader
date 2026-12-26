"""Words for what a message carries besides text: lengths and sizes (spec 025).

Pure: no Telegram, no service, no formatting.
"""

import math
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal
from typing import TypeGuard

from tg_reader.names import SHORTENED, clean_name, display_name
from tg_reader.telegram.models import (
    HIDDEN_SENDER,
    CallInfo,
    CallResult,
    ChecklistInfo,
    EventInfo,
    EventKind,
    Person,
    PollInfo,
    SharedContact,
)

_KB = 1024
_MB = 1024 * 1024
_GB = 1024 * 1024 * 1024


def _valid(value: object) -> TypeGuard[int | float]:
    """A number Telegram gave: int or float, not bool, finite, not negative."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value) and value >= 0


def whole_seconds(seconds: object) -> int | None:
    """Seconds rounded half up; `None` for a value that is not a length."""
    if not _valid(seconds):
        return None
    return int(Decimal(repr(seconds)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def duration_text(seconds: object) -> str | None:
    """ "2:14" or "1:02:05"; seconds round half up; `None` for a value that is not a length."""
    total = whole_seconds(seconds)
    if total is None:
        return None
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _tenths(value: int) -> str:
    return f"{value // 10}.{value % 10}"


def size_text(size: object) -> str | None:
    """KB below 1 MB, then MB or GB with one decimal; always rounded up. Integers only."""
    if not _valid(size):
        return None
    nbytes = size if isinstance(size, int) else math.ceil(size)
    if nbytes < _MB:
        kb = -(-nbytes // _KB)
        return "1.0 MB" if kb >= _KB else f"{kb} KB"
    if nbytes < _GB:
        tenths = -(-nbytes * 10 // _MB)
        return "1.0 GB" if tenths >= 10240 else f"{_tenths(tenths)} MB"
    return f"{_tenths(-(-nbytes * 10 // _GB))} GB"


def is_audio_type(mime: object) -> bool:
    """A MIME type that begins with "audio/" (spec 047)."""
    return isinstance(mime, str) and mime.lower().startswith("audio/")


def file_label(
    word: str, *, name: str | None = None, duration: object = None, size: object = None
) -> str:
    """ "[video: 1:24, 12.4 MB]", "[file: report.pdf, 84 KB]", "[file, 84 KB]"; a missing or
    invalid part is left out."""
    parts = [duration_text(duration), size_text(size)]
    shown = [part for part in (name or None, *parts) if part is not None]
    if not shown:
        return f"[{word}]"
    if word == "file" and not name:
        return f"[file, {', '.join(shown)}]"
    return f"[{word}: {', '.join(shown)}]"


def call_label(info: CallInfo) -> str:
    """ "[call: incoming, answered, 2:14]"; the duration only for an answered call above 0 s."""
    parts = ["outgoing" if info.outgoing else "incoming"]
    if info.result is not None:
        parts.append(info.result.value)
        if info.result is CallResult.ANSWERED and info.duration:
            parts.append(duration_text(info.duration) or "")
    word = "video call" if info.video else "call"
    return f"[{word}: {', '.join(parts)}]"


_MAX_TITLE = 200
_SOMEONE = "someone"


def names_text(people: tuple[Person, ...], others: int = 0) -> str:
    """ "A", "A and B", "A, B and C"; with `others` the names, then " and N more". A person with
    no name (or one that is empty once cleaned) reads "someone"."""
    names = [display_name(person.name or "") or _SOMEONE for person in people]
    if not names:
        return _SOMEONE
    if others > 0:
        return f"{', '.join(names)} and {others} more"
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _title(title: str | None) -> str:
    """The title cleaned to one line, cut to 200 characters; quotation marks stay."""
    clean = display_name(title or "")
    return clean[:_MAX_TITLE] + SHORTENED if len(clean) > _MAX_TITLE else clean


# --- the words of a place and the name of a contact (spec 048) ----------------------------------

# Letters and symbols that show nothing.
_FILLERS = frozenset("\u115f\u1160\u2800\u3164\uffa0")
_INVISIBLE = frozenset(("Cc", "Cf", "Mn", "Me"))
_PLAIN = {"\u066b": ".", "\u2212": "-"}  # the Arabic decimal sign and the minus sign

# Only clear forms (spec 048, 2.1): other ways to write the same values pass.
_DECIMAL = r"\d[.,]\d{3,}"
_PHONE_JOINT = r"[ ().\[\]/-]*"
_PRIVATE = re.compile(
    rf"{_DECIMAL}.{{0,20}}?{_DECIMAL}"  # a pair of coordinates
    r"|\d *° *(?:\d|[NSEW](?![^\W\d_]))"  # degrees with minutes or a direction
    r"|://|\b(?i:geo:|www\.\w|maps\.(?:google|apple|app|yandex)\b|goo\.gl\b|2gis\.[a-z]{2}"
    r"|(?:openstreetmap|osm)\.org\b|(?:google|yandex)(?:\.[a-z]{2,3}){1,2}/maps)"
    rf"|\+{_PHONE_JOINT}(?:\d{_PHONE_JOINT}){{7}}"  # an international phone number
)


def _plain_form(text: str) -> str:
    """The text as a reader sees it, for the checks only: compatibility forms and every kind of
    digit become ASCII, dashes and spaces become one kind, and invisible characters go."""
    text = text.replace("\u00ba", "°").replace("\u02da", "°")  # before NFKC, which loses them
    plain = []
    for ch in unicodedata.normalize("NFKC", text):
        category = unicodedata.category(ch)
        digit = unicodedata.digit(ch, None)
        if ch.isspace():
            plain.append(" ")
        elif category in _INVISIBLE or ch in _FILLERS:
            continue
        elif digit is not None:
            plain.append(str(digit))
        elif category == "Pd":
            plain.append("-")
        else:
            plain.append(_PLAIN.get(ch, ch))
    return re.sub(" +", " ", "".join(plain))  # the answer shows a run of spaces as one


def contact_name(text: str) -> str | None:
    """A contact's name as it may be kept; `None` when it is blank or is a number: 7 or more
    digits, or 3 or more digits and no letter."""
    plain = _plain_form(text)
    digits = sum(ch.isdigit() for ch in plain)
    number = digits >= 7 or (digits >= 3 and not any(ch.isalpha() for ch in plain))
    return None if number or not plain.strip() else text


def location_label(
    title: str | None = None, address: str | None = None, *, live: bool = False
) -> str:
    """ "[location: <title>, <address>]" for a venue, else only what was shared (spec 048).
    When the two texts together hold a clear private value, both are left out."""
    if live:
        return "[live location]"
    texts = [title or "", address or ""]
    parts = [_title(text) for text in texts if _plain_form(text).strip()]
    shown = ", ".join(parts)
    # The raw text and the shown one: cleaning and the cut can join what the raw text separates.
    if not parts or any(_PRIVATE.search(_plain_form(text)) for text in (" ".join(texts), shown)):
        return "[location]"
    return f"[location: {shown}]"


def contact_label(contact: SharedContact) -> str:
    """The name only; a name that was not cleared to be shown is a hidden sender (spec 048)."""
    who = (_title(contact.name) or _SOMEONE) if contact.shown else HIDDEN_SENDER
    return f"[contact: {who}, phone number not shown]"


def event_label(event: EventInfo) -> str:
    """The label of a service event, word for word as in functional 2.3."""
    names = names_text(event.people, event.others)
    match event.kind:
        case EventKind.SELF_JOIN:
            return "[joined]"
        case EventKind.JOIN_BY_LINK:
            return f"[joined by the invite link of {names}]"
        case EventKind.JOIN_BY_REQUEST:
            return "[joined after an admin accepted the request]"
        case EventKind.ADD:
            return f"[added {names}]"
        case EventKind.LEAVE:
            return "[left]"
        case EventKind.REMOVE:
            return f"[removed {names}]"
        case EventKind.GROUP_CREATED:
            return f'[created the group "{_title(event.title)}"]'
        case EventKind.CHANNEL_CREATED:
            return f'[created "{_title(event.title)}"]'
        case EventKind.TITLE_CHANGED:
            return f'[changed the title to "{_title(event.title)}"]'
        case EventKind.PHOTO_CHANGED:
            return "[changed the photo]"
        case EventKind.PHOTO_REMOVED:
            return "[removed the photo]"
        case EventKind.PIN:
            return "[pinned a message]"
        case EventKind.VIDEO_CHAT_STARTED:
            return "[video chat started]"
        case EventKind.VIDEO_CHAT_ENDED:
            length = duration_text(event.duration) if event.duration else None
            return f"[video chat ended, {length}]" if length else "[video chat ended]"
        case EventKind.UPGRADED_TO_SUPERGROUP:
            return "[upgraded the group to a supergroup]"
        case EventKind.CREATED_FROM_GROUP:
            return "[this supergroup was created from a group]"
        case EventKind.JOINED_TELEGRAM:
            return "[joined Telegram]"
        case EventKind.CHECKLIST_MARKED:
            parts = [
                f"marked {word}: {_item_numbers(numbers)}"
                for word, numbers in (("done", event.done), ("open", event.undone))
                if numbers
            ]
            return f"[checklist: {'; '.join(parts)}]"
        case EventKind.CHECKLIST_ADDED:
            texts = ", ".join(f'{number}. "{_title(text)}"' for number, text in event.added)
            more = f" and {event.others} more" if event.others else ""
            return f"[checklist: added {texts}{more}]"


_MAX_POLL = 2000
_MAX_CHECKLIST = 4000


def _item_numbers(numbers: tuple[int, ...]) -> str:
    """ "item 2" or "items 1, 3"."""
    word = "item" if len(numbers) == 1 else "items"
    return f"{word} {', '.join(map(str, numbers))}"


def checklist_lines(label: str, checklist: ChecklistInfo) -> list[str]:
    """The lines of a checklist, indented: label and count 2, items 4 (spec 061). The state
    stands before the text, so an item text cannot imitate it. The lines, counted without their
    indent and with one character per line break, are cut after 4,000 characters."""
    done = sum(item.done for item in checklist.items)
    lines = [clean_name(label), f"{done} of {len(checklist.items)} items done"]
    lines.extend(
        f"{item.number}. {'done' if item.done else 'open'}: {clean_name(item.text)}"
        for item in checklist.items
    )
    joined = "\n".join(lines)
    if len(joined) > _MAX_CHECKLIST:
        lines = (joined[:_MAX_CHECKLIST] + SHORTENED).split("\n")
    return ["  " + line for line in lines[:2]] + ["    " + line for line in lines[2:]]


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def poll_lines(label: str, poll: PollInfo) -> list[str]:
    """The lines of a poll, indented: label 2, options 4, totals 2 (functional 2.5).

    Voters are never named (`PollInfo` has no field for one). The lines, counted without their
    indent and with one character per line break, are cut after 2,000 characters.
    """
    voters = poll.voters or 0
    hidden = poll.hide_results and not poll.closed
    shown = voters > 0 and not hidden
    lines = [clean_name(label)]
    for number, option in enumerate(poll.options, start=1):
        line = f"{number}. {clean_name(option.text)}"
        if shown:
            line += f": {_plural(option.votes or 0, 'vote')}"
        if option.chosen:
            line += " (your vote)"
        if option.correct:
            line += " (correct answer)"
        lines.append(line)
    if shown:
        last = _plural(voters, "voter")
    elif hidden and poll.voters != 0:
        last = "results are hidden until the poll closes"
    else:
        last = "no votes yet"
    if poll.closed:
        last += ", closed"
    if poll.multiple:
        last += ", several answers allowed"
    lines.append(last)
    joined = "\n".join(lines)
    if len(joined) > _MAX_POLL:
        lines = (joined[:_MAX_POLL] + SHORTENED).split("\n")
        # The cut part, the last line included, is gone: no kept line is the totals line.
        return ["  " + lines[0]] + ["    " + line for line in lines[1:]]
    return ["  " + lines[0]] + ["    " + line for line in lines[1:-1]] + ["  " + lines[-1]]
