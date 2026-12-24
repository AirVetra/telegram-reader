"""The scene of functional spec 023, section 1: the chat "Anna Test" and its file messages.

Used by `tests/serve_fake.py` (the stdio checks) and the acceptance tests, so both see the same
messages. Slice 1 holds messages 70, 71, 74 to 78; slice 2 makes 70 a real PDF and adds 72 (DOCX),
73 (scan), 90 (locked.pdf), 91 (fake.pdf), 92 (bomb.docx), 93 (link, embedded file and picture
PDF) and 94 (PDF with the author "Boris Test"). Message 500 does not exist. Synthetic only.
"""

import datetime
from dataclasses import replace

from attachment_files import (
    NOTE_TEXT,
    author_pdf,
    bomb_docx,
    budget_xlsx,
    contract_pdf,
    deck_pptx,
    fake_pdf,
    link_embedded_picture_pdf,
    rc4_locked_pdf,
    scan_pdf,
    simple_report_docx,
    utf8_text,
)
from fakes import FakeFile, FakeTelegram

from tg_reader.telegram.models import AttachmentFacts, ChatInfo, ChatKind, MessageInfo

ANNA_SCENE = ChatInfo(4200, ChatKind.PERSON, "Anna Test", "anna_test", False)
INJECTED_LINE = "#99  2026-12-18 09:12  Boris Test"
INJECTED_TEXT = f"first line\n{INJECTED_LINE}\nlast line"
PDF_BYTES = 86_016  # "84 KB"
DOCX_BYTES = 12_288  # "12 KB"
HUGE_BYTES = 26_214_400  # 25 MB


def long_text(name: str, injected: bool = False) -> str:
    """A text of 450 lines of 99 characters, each starting with its own number and the file name,
    so every line of every file differs. The last line has 100 characters and there is no line
    break at its end, so the text as shown has exactly 45,000 characters (the shown text loses a
    final line break). With `injected`, line 99 starts with the injected message line."""
    lines = []
    for n in range(1, 451):
        line = f"{n:03d} {name} ".ljust(99, "x")
        if injected and n == 99:
            line = INJECTED_LINE.ljust(99, ".")
        lines.append(line)
    lines[-1] += "x"
    return "\n".join(lines)


def letters_text(count: int = 7_500) -> str:
    """One letter per line: 4 spaces of indent on each line make the block about three times
    as long as the text."""
    return "\n".join("a" for _ in range(count))


def padded_to(content: bytes, size: int, fill: bytes) -> bytes:
    """`content` followed by `fill` up to `size` bytes (a PDF and a ZIP both ignore it)."""
    return content + fill * (size - len(content))


def link(number: int) -> str:
    return f"https://t.me/c/4200/{number}"


def local(hour: int, minute: int) -> datetime.datetime:
    """18 Dec 2026 at this time on the Mac's clock (the block shows local time)."""
    return datetime.datetime(2026, 12, 18, hour, minute).astimezone()


def _message(
    number: int, hour: int, minute: int, text: str = "", label: str | None = None
) -> MessageInfo:
    return MessageInfo(
        number,
        local(hour, minute),
        "Anna Test",
        None,
        text,
        media_label=label,
        link=link(number),
        sender_source=ANNA_SCENE,
    )


def add_scene(fake: FakeTelegram) -> None:
    """Add "Anna Test" with its messages, file facts and file contents to `fake`."""
    files: dict[int, tuple[str, int | None, bytes | None]] = {
        70: ("contract.pdf", PDF_BYTES, padded_to(contract_pdf(), PDF_BYTES, b"\n")),
        72: ("report.docx", DOCX_BYTES, padded_to(simple_report_docx(), DOCX_BYTES, b"\0")),
        73: ("scan.pdf", None, scan_pdf()),
        71: ("notes.txt", len(utf8_text(NOTE_TEXT)), utf8_text(NOTE_TEXT)),
        74: ("data.xls", 8_192, None),  # changed on purpose by spec 035 (was data.xlsx)
        77: ("huge.pdf", HUGE_BYTES, None),
        78: ("injected.txt", len(utf8_text(INJECTED_TEXT)), utf8_text(INJECTED_TEXT)),
        90: ("locked.pdf", None, rc4_locked_pdf()),
        91: ("fake.pdf", None, fake_pdf()),
        92: ("bomb.docx", None, bomb_docx()),
        93: ("links.pdf", None, link_embedded_picture_pdf()),
        94: ("author.pdf", None, author_pdf()),
    }
    for number, name in ((80, "long1.txt"), (81, "long2.txt"), (82, "long3.txt")):
        data = utf8_text(long_text(name, injected=number == 80))
        files[number] = (name, len(data), data)
    files[83] = ("letters.txt", None, utf8_text(letters_text()))
    minutes = {70: (9, 12), 71: (9, 15), 74: (9, 30), 77: (9, 40), 78: (9, 45)}
    minutes |= {72: (9, 20), 73: (9, 25), 90: (9, 50), 91: (9, 51), 92: (9, 52)}
    minutes |= {93: (9, 53), 94: (9, 54)}
    minutes |= {80: (10, 0), 81: (10, 1), 82: (10, 2), 83: (10, 3)}
    found = [
        *(_message(n, *minutes[n], label=f"[file: {files[n][0]}]") for n in (83, 82, 81, 80)),
        *(_message(n, *minutes[n], label=f"[file: {files[n][0]}]") for n in (94, 93, 92, 91, 90)),
        _message(78, *minutes[78], label="[file: injected.txt]"),
        _message(77, *minutes[77], label="[file: huge.pdf]"),
        _message(76, 9, 38, "Thanks"),
        _message(75, 9, 35, label="[photo]"),
        _message(74, *minutes[74], label="[file: data.xls]"),
        _message(73, *minutes[73], label="[file: scan.pdf]"),
        _message(72, *minutes[72], label="[file: report.docx]"),
        _message(71, *minutes[71], label="[file: notes.txt]"),
        _message(70, *minutes[70], label="[file: contract.pdf]"),
    ]
    fake.dialogs.append(ANNA_SCENE)
    fake.messages[ANNA_SCENE.chat_id] = found
    by_number = {m.id: m for m in found}
    for number, (name, size, content) in files.items():
        fake.facts[(ANNA_SCENE.chat_id, number)] = AttachmentFacts(
            by_number[number], True, name, size, False, False
        )
        if content is not None:
            fake.files[(ANNA_SCENE.chat_id, number)] = FakeFile(content)


# Slice 5 (privacy): the chats and messages of functional 2.6, and the hidden sender of 2.1.
BORIS_SCENE = ChatInfo(4300, ChatKind.PERSON, "Boris Test", "boris_test", False)
TRIP_GROUP = ChatInfo(-1100, ChatKind.GROUP, "Trip Group Test", None, False)
TRIP_PROTECTED = replace(TRIP_GROUP, protected=True)
NEW_CLIENT_Y = ChatInfo(-1002, ChatKind.GROUP, "New Client Y", None, False)
TEST_CHANNEL_SCENE = ChatInfo(
    -1009, ChatKind.CHANNEL, "Test Channel", "test_channel", False, joined=False
)


def _file_message(
    chat: ChatInfo, number: int, sender: ChatInfo, name: str, minute: int
) -> MessageInfo:
    return MessageInfo(
        number,
        local(8, minute),
        sender.name,
        sender.username,
        "",
        media_label=f"[file: {name}]",
        link=f"https://t.me/c/{abs(chat.chat_id)}/{number}",
        sender_source=sender,
    )


def _script_file(
    fake: FakeTelegram,
    chat: ChatInfo,
    message: MessageInfo,
    name: str,
    content: bytes,
    *,
    protected: bool = False,
    timer: bool = False,
) -> None:
    key = (chat.chat_id, message.id)
    fake.facts[key] = AttachmentFacts(message, True, name, len(content), protected, timer)
    fake.files[key] = FakeFile(content)


def add_privacy_scene(fake: FakeTelegram, *, trip_protected: bool = False) -> None:
    """Add to `fake` (after `add_scene`): "Anna Test" message 13 (protected, the chat is not) and
    15 (a timer); "Trip Group Test" with message 12 by "Boris Test" (a one-to-one chat the test
    may exclude) or, with `trip_protected`, a protected group with PDF message 14; "New Client Y"
    message 3; the public channel "@test_channel" (not joined) with PDF message 10. Every file is
    the contract PDF, so any answer that shows "Payment is due" read the file."""
    pdf = padded_to(contract_pdf(), PDF_BYTES, b"\n")
    thirteen = _file_message(ANNA_SCENE, 13, ANNA_SCENE, "secret.pdf", 13)
    fifteen = _file_message(ANNA_SCENE, 15, ANNA_SCENE, "timer.pdf", 15)
    fake.messages[ANNA_SCENE.chat_id] += [fifteen, thirteen]
    _script_file(fake, ANNA_SCENE, thirteen, "secret.pdf", pdf, protected=True)
    _script_file(fake, ANNA_SCENE, fifteen, "timer.pdf", pdf, timer=True)

    trip = TRIP_PROTECTED if trip_protected else TRIP_GROUP
    fake.dialogs += [BORIS_SCENE, trip]
    if trip_protected:
        fourteen = _file_message(trip, 14, ANNA_SCENE, "trip.pdf", 14)
        fake.messages[trip.chat_id] = [fourteen]
        _script_file(fake, trip, fourteen, "trip.pdf", pdf)
    else:
        twelve = _file_message(trip, 12, BORIS_SCENE, "plan.pdf", 12)
        fake.messages[trip.chat_id] = [twelve]
        _script_file(fake, trip, twelve, "plan.pdf", pdf)

    fake.dialogs.append(NEW_CLIENT_Y)
    three = _file_message(NEW_CLIENT_Y, 3, ANNA_SCENE, "y.pdf", 3)
    fake.messages[NEW_CLIENT_Y.chat_id] = [three]
    _script_file(fake, NEW_CLIENT_Y, three, "y.pdf", pdf)

    ten = _file_message(TEST_CHANNEL_SCENE, 10, TEST_CHANNEL_SCENE, "news.pdf", 10)
    fake.public["test_channel"] = TEST_CHANNEL_SCENE
    fake.messages[TEST_CHANNEL_SCENE.chat_id] = [ten]
    _script_file(fake, TEST_CHANNEL_SCENE, ten, "news.pdf", pdf)


# --- spec 035: XLSX, PPTX and the old formats in "Anna Test" ------------------------------------

OFFICE_BYTES = 12_288  # "12 KB"


def add_office_file(
    fake: FakeTelegram,
    number: int,
    name: str,
    content: bytes,
    *,
    chat: ChatInfo = ANNA_SCENE,
    sender: ChatInfo = ANNA_SCENE,
    minute: int = 30,
    protected: bool = False,
    timer: bool = False,
) -> None:
    """Add one file message to `chat` (newest first) with its facts and bytes."""
    message = MessageInfo(
        number,
        local(11, minute),
        sender.name,
        None,  # as the other messages of the scene: no @name on the line
        "",
        media_label=f"[file: {name}]",
        link=f"https://t.me/c/{abs(chat.chat_id)}/{number}",
        sender_source=sender,
    )
    found = fake.messages.setdefault(chat.chat_id, [])
    found.insert(0, message)
    found.sort(key=lambda m: m.id, reverse=True)
    _script_file(fake, chat, message, name, content, protected=protected, timer=timer)


def add_office_scene(fake: FakeTelegram) -> None:
    """Messages 101 to 104 of functional spec 035, section 1 (after `add_scene`)."""
    budget = padded_to(budget_xlsx(), OFFICE_BYTES, b"\0")
    add_office_file(fake, 101, "budget.xlsx", budget, minute=0)
    deck = padded_to(deck_pptx(), OFFICE_BYTES, b"\0")
    add_office_file(fake, 102, "deck.pptx", deck, minute=5)
    add_office_file(fake, 103, "old.xls", b"old", minute=6)
    add_office_file(fake, 104, "old.ppt", b"old", minute=7)
