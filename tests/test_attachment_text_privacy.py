"""Spec 023, slice 5 (technical spec 2.7, 3.1): the tool keeps the access rules, sends no download
before the checks, sends only reading's request kinds plus the download, and writes nothing.

Guard tests read the source; the rest run `attachment_text` through the real server over a fake
Telegram. Synthetic names only; the lists, the home and the temporary folder live in `tmp_path`.

@spec: 023-attachments
"""

import ast
from pathlib import Path

import attachment_files as files
import pytest
from attachment_scene import (
    ANNA_SCENE,
    BORIS_SCENE,
    NEW_CLIENT_Y,
    TEST_CHANNEL_SCENE,
    TRIP_GROUP,
    TRIP_PROTECTED,
    add_office_file,
    add_office_scene,
    add_privacy_scene,
    add_scene,
)
from default_access_world import CREDS, call, lists, serve
from fakes import FakeTelegram, unread_chat

from tg_reader import errors, formatting, secrets_store
from tg_reader.telegram import reader
from tg_reader.telegram.models import ChatInfo, ChatKind

SRC = Path(reader.__file__).resolve().parents[1]
FEATURE_MODULES = (  # spec 035 added the last module
    "attachments.py",
    "attachment_extract.py",
    "attachment_child.py",
    "attachment_office.py",
)
WRITE_NAMES = {"NamedTemporaryFile", "mkstemp", "write_bytes", "write_text", "tempfile"}


def write_calls(source: str) -> list[str]:
    """Every write call in `source`: `open(...)` with a mode that writes, a temporary file, a
    `write_bytes`, `write_text` or `os.replace`, and any `tempfile` import."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [a.name for a in node.names]
            module = node.module if isinstance(node, ast.ImportFrom) else None
            if "tempfile" in names or module == "tempfile":
                found.append(f"import tempfile (line {node.lineno})")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in WRITE_NAMES:
            found.append(f"{name} (line {node.lineno})")
        if (
            name == "replace"
            and isinstance(func, ast.Attribute)
            and getattr(func.value, "id", "") == "os"
        ):
            found.append(f"os.replace (line {node.lineno})")
        if name == "open":
            modes = node.args[1:2] + [k.value for k in node.keywords if k.arg == "mode"]
            for mode in modes:
                writes = isinstance(mode, ast.Constant) and bool(set(str(mode.value)) & set("wax+"))
                if writes:
                    found.append(f"open for writing (line {node.lineno})")
    return found


def test_write_scan_sees_each_kind_of_write() -> None:
    planted = (
        "import tempfile\nfrom tempfile import mkstemp\nimport os\n"
        "open('p', 'wb')\nopen('p', mode='a')\np.write_text('x')\nos.replace('a', 'b')\n"
        "tempfile.NamedTemporaryFile()\n"
    )
    assert len(write_calls(planted)) == 7
    assert write_calls("open('p')\nopen('p', 'rb')\narchive.open(info)\n") == []


@pytest.mark.parametrize("module", [*FEATURE_MODULES, "telegram/reader.py"])
def test_no_write_call_in_feature_modules(module: str) -> None:
    """Row u (source guard): nothing in the feature modules or the reader writes to disk."""
    assert write_calls((SRC / module).read_text(encoding="utf-8")) == []


def test_iter_download_only_inside_fetch_file() -> None:
    """The download calls sit in `fetch_file` and, since spec 050 (changed on purpose), in
    `fetch_picture`; no other function and no other module has one."""
    hits: list[tuple[str, str]] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(func):
                if isinstance(node, ast.Attribute) and node.attr == "iter_download":
                    hits.append((path.name, func.name))
    assert set(hits) == {("reader.py", "fetch_file"), ("reader.py", "fetch_picture")}


@pytest.mark.parametrize("word", ["download_media", "download_file"])
def test_other_download_calls_appear_nowhere_in_src(word: str) -> None:
    assert [p.name for p in SRC.rglob("*.py") if word in p.read_text(encoding="utf-8")] == []


@pytest.fixture
def fake() -> FakeTelegram:
    secrets_store.save(CREDS)
    f = FakeTelegram()
    add_scene(f)
    add_privacy_scene(f)
    return f


def downloads(fake: FakeTelegram) -> list[str]:
    return [n for n, _ in fake.calls if n in ("attachment_facts", "fetch_file")]


async def test_excluded_chat_refused_no_request(fake: FakeTelegram, tmp_path: Path) -> None:
    """Row a: an excluded chat is refused and nothing is asked about a message or a file."""
    server = serve(fake, lists(tmp_path, excluded=f"{TRIP_GROUP.chat_id} Trip Group Test\n"))
    answer = await call(server, "attachment_text", chat=TRIP_GROUP.chat_id, messages=[12])
    assert answer == (True, errors.CHAT_EXCLUDED)
    assert downloads(fake) == []


async def test_closed_chat_refused_no_request(fake: FakeTelegram, tmp_path: Path) -> None:
    """Row a: a chat the review gate keeps closed is refused with no request."""
    late = NEW_CLIENT_Y
    fake.dialogs.remove(late)  # "New Client Y" appears only after the review day
    server = serve(fake, lists(tmp_path, opened="mode: review\n"))
    assert not (await call(server, "read_messages", chat=ANNA_SCENE.chat_id))[0]  # seeds
    fake.add_chat(late)
    answer = await call(server, "attachment_text", chat=late.chat_id, messages=[3])
    assert answer == (True, errors.CHAT_NOT_OPEN)
    assert downloads(fake) == []


async def test_protected_chat_no_request(tmp_path: Path) -> None:
    """Row v: a protected chat is refused by the chat flag, with no download."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    add_scene(fake)
    add_privacy_scene(fake, trip_protected=True)
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "attachment_text", chat=TRIP_GROUP.chat_id, messages=[14])
    assert not is_error
    assert f"  {errors.PROTECTED_MESSAGE}" in text.split("\n")
    assert "Payment is due" not in text
    assert [n for n, _ in fake.calls if n == "fetch_file"] == []


async def test_disk_unchanged_after_request(
    fake: FakeTelegram, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row u: with a temporary home and temporary folder, one request for message 70 leaves the
    listing equal and no file with the text or the file name."""
    home, temp, folder = tmp_path / "home", tmp_path / "tmp", tmp_path / "lists"
    for path in (home, temp):
        path.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TMPDIR", str(temp))
    server = serve(fake, lists(folder))
    before = listing(tmp_path)
    is_error, text = await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70])
    assert not is_error and "Payment is due" in text
    assert listing(tmp_path) == before
    for path in (home, temp, folder):
        for item in path.rglob("*"):
            if item.is_file():
                data = item.read_bytes()
                assert b"Payment is due" not in data and b"contract.pdf" not in data
    assert BORIS_SCENE.name not in text


def listing(root: Path) -> dict[str, tuple[int, int]]:
    """Every path under `root` with its size and modification time."""
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
    }


async def test_second_request_downloads_again(fake: FakeTelegram, tmp_path: Path) -> None:
    server = serve(fake, lists(tmp_path))
    for _ in range(2):
        assert not (await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70]))[
            0
        ]
    assert [n for n, _ in fake.calls if n == "fetch_file"] == ["fetch_file", "fetch_file"]


READING_KINDS = {
    "connect",
    "get_me",
    "list_dialogs",
    "list_folders",
    "resolve_public",
    "read_messages",
    "messages_up_to",
    "messages_after",
    "disconnect",
}
BANNED_WORDS = ("mark", "send", "edit", "delete", "forward", "join", "leave", "history", "ack")


async def test_request_kinds_in_a_chat_with_unread_messages(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    """Functional 2.7: reading's request kinds plus the download, nothing that marks read."""
    unread = unread_chat(ANNA_SCENE.chat_id, ANNA_SCENE.kind, "Anna Test", count=3)
    fake.dialogs = [unread if c.chat_id == ANNA_SCENE.chat_id else c for c in fake.dialogs]
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[70])
    assert not is_error and "Payment is due" in text
    kinds = {name for name, _ in fake.calls}
    assert "fetch_file" in kinds
    assert kinds <= READING_KINDS | {"attachment_facts", "fetch_file"}, kinds
    assert not [k for k in kinds if any(w in k for w in BANNED_WORDS)]
    assert fake.write_requests == []


OTHER_TOOL_ARGS: dict[str, dict[str, object]] = {
    "find_chats": {"text": "Anna"},
    "read_messages": {"chat": ANNA_SCENE.chat_id},
    "read_around": {"chat": ANNA_SCENE.chat_id, "message": 70},
    "read_replies": {"chat": ANNA_SCENE.chat_id, "message": 70},
    "search_chat": {"chat": ANNA_SCENE.chat_id, "words": "milk"},
    "search_all_chats": {"words": "milk"},
    "search_public_posts": {"hashtag": "golden"},
    "list_chats": {},
    "scheduled_messages": {},  # spec 062
    "morning_digest": {},  # spec 069
    "my_messages": {},  # spec 059
    "chats_in_period": {"since": "2026-05-01"},  # spec 076
    "search_public_chats": {"words": "x"},  # spec 062
    "chat_info": {"chat": -1},  # spec 062
    "person_info": {"chat": -1},  # spec 071
    "unread_chats": {},
    "unanswered_chats": {},
    "sent_chats": {},
    "saved_tags": {},
    "saved_by_tag": {"tag": "x"},
    "chat_folders": {},
    "folder_chats": {"folder": "Family"},
    "folder_digest": {"folder": "Family"},  # changed on purpose by spec 034
    # Changed on purpose by spec 018: one more tool, `list_topics` (a person chat has no topics).
    "list_topics": {"chat": ANNA_SCENE.chat_id},
    # Changed on purpose by spec 026: one more tool, `people_counts` (old text ended above).
    "people_counts": {"chat": ANNA_SCENE.chat_id},
    "read_period": {"chat": ANNA_SCENE.chat_id},  # changed on purpose by spec 026
    "poll_voters": {"chat": ANNA_SCENE.chat_id, "message": 1},  # changed on purpose by spec 026
    # changed on purpose by spec 038
    "message_reactions": {"chat": ANNA_SCENE.chat_id, "message": 1},
    "new_reactions": {},  # spec 074
    "waiting_chats": {},  # changed on purpose by spec 028
    "unanswered_mentions": {},  # changed on purpose by spec 031
    "status": {},
    # changed on purpose by spec 044: no speech model here, so it answers before any fetch
    "voice_text": {"chat": ANNA_SCENE.chat_id, "messages": [70]},
    "voice_model_download": {},  # spec 046
    "voice_model_status": {},  # spec 046
}


async def test_every_other_tool_sends_no_download(fake: FakeTelegram, tmp_path: Path) -> None:
    server = serve(fake, lists(tmp_path))
    names = {tool.name for tool in await server.list_tools()}
    # specs 050, 052 and 057 (changed on purpose): these three download files too.
    downloading = {"attachment_text", "search_in_files", "search_in_voice", "view_picture"}
    assert names - downloading == set(OTHER_TOOL_ARGS)
    for name, args in OTHER_TOOL_ARGS.items():
        await call(server, name, **args)
    assert downloads(fake) == []


# --- spec 035: the same rules for XLSX and PPTX --------------------------------------------------
# @spec: 035-spreadsheets-and-presentations

CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)


def office_world(*, trip_protected: bool = False) -> FakeTelegram:
    """The scene of functional 035 section 1 and the chats of its criteria 2.6."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    add_scene(fake)
    add_office_scene(fake)
    add_privacy_scene(fake, trip_protected=trip_protected)
    budget = files.budget_xlsx()
    deck = files.deck_pptx()
    add_office_file(fake, 13, "secret.xlsx", budget, protected=True)
    add_office_file(fake, 15, "timer.pptx", deck, timer=True)
    fake.messages[NEW_CLIENT_Y.chat_id] = []
    add_office_file(fake, 3, "y.pptx", deck, chat=NEW_CLIENT_Y)
    fake.messages[TEST_CHANNEL_SCENE.chat_id] = []
    add_office_file(
        fake, 10, "news.xlsx", budget, chat=TEST_CHANNEL_SCENE, sender=TEST_CHANNEL_SCENE
    )
    trip = TRIP_PROTECTED if trip_protected else TRIP_GROUP
    fake.messages[trip.chat_id] = []
    if trip_protected:
        add_office_file(fake, 14, "trip.xlsx", budget, chat=trip)
    else:
        add_office_file(fake, 12, "plan.xlsx", budget, chat=trip, sender=BORIS_SCENE)
    fake.dialogs.append(CLIENT_X)
    add_office_file(fake, 5, "x.xlsx", budget, chat=CLIENT_X)
    return fake


async def ask_office(
    fake: FakeTelegram, tmp_path: Path, chat: int | str, message: int, **kwargs: str
) -> tuple[bool, str]:
    server = serve(fake, lists(tmp_path, **kwargs))
    return await call(server, "attachment_text", chat=chat, messages=[message])


def no_request(fake: FakeTelegram) -> bool:
    return downloads(fake) == []


async def test_035_excluded_chat(tmp_path: Path) -> None:
    """AC6.1"""
    fake = office_world()
    excluded = f"{CLIENT_X.chat_id} Client Project X\n"
    answer = await ask_office(fake, tmp_path, CLIENT_X.chat_id, 5, excluded=excluded)
    assert answer == (True, errors.CHAT_EXCLUDED)
    assert no_request(fake)


async def test_035_closed_chat(tmp_path: Path) -> None:
    """AC6.2"""
    fake = office_world()
    fake.dialogs.remove(NEW_CLIENT_Y)
    server = serve(fake, lists(tmp_path, opened="mode: review\n"))
    assert not (await call(server, "read_messages", chat=ANNA_SCENE.chat_id))[0]  # review day
    fake.add_chat(NEW_CLIENT_Y)
    answer = await call(server, "attachment_text", chat=NEW_CLIENT_Y.chat_id, messages=[3])
    assert answer == (True, errors.CHAT_NOT_OPEN)
    assert no_request(fake)


async def test_035_chat_not_found(tmp_path: Path) -> None:
    """AC6.3"""
    fake = office_world()
    answer = await ask_office(fake, tmp_path, "@no_such_chat_test", 1)
    assert answer == (True, "Chat not found: @no_such_chat_test.")
    assert no_request(fake)


async def test_035_public_channel_not_joined(tmp_path: Path) -> None:
    """AC6.4"""
    fake = office_world()
    is_error, text = await ask_office(fake, tmp_path, "@test_channel", 10)
    assert not is_error and "Row 2: A=Rent | B=1200" in text
    assert fake.public["test_channel"].joined is False
    assert not any(word in name for name, _ in fake.calls for word in ("join", "leave", "send"))


@pytest.mark.parametrize(
    ("number", "chat", "protected_group", "notice"),
    [
        (14, TRIP_GROUP.chat_id, True, errors.PROTECTED_MESSAGE),
        (13, ANNA_SCENE.chat_id, False, errors.PROTECTED_MESSAGE),
    ],
    ids=["chat", "message"],
)
async def test_035_protected(
    tmp_path: Path, number: int, chat: int, protected_group: bool, notice: str
) -> None:
    """AC6.5 and AC6.6"""
    fake = office_world(trip_protected=protected_group)
    is_error, text = await ask_office(fake, tmp_path, chat, number)
    assert not is_error and f"  {notice}" in text.split("\n")
    assert "Rent" not in text
    assert [n for n, _ in fake.calls if n == "fetch_file"] == []


async def test_035_timer(tmp_path: Path) -> None:
    """AC6.7"""
    fake = office_world()
    is_error, text = await ask_office(fake, tmp_path, ANNA_SCENE.chat_id, 15)
    assert not is_error and f"  {errors.HAS_TIMER}" in text.split("\n")
    assert [n for n, _ in fake.calls if n == "fetch_file"] == []


async def test_035_hidden_sender(tmp_path: Path) -> None:
    """AC6.8"""
    fake = office_world()
    excluded = f"{BORIS_SCENE.chat_id} Boris Test\n"
    is_error, text = await ask_office(fake, tmp_path, TRIP_GROUP.chat_id, 12, excluded=excluded)
    assert not is_error and "Row 2: A=Rent | B=1200" in text
    assert "a hidden sender" in text and "Boris Test" not in text
    assert formatting.HEADER in text


async def test_035_nothing_on_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC7.1: with a temporary home and temporary folder, the listing stays equal."""
    home, temp, folder = tmp_path / "home", tmp_path / "tmp", tmp_path / "lists"
    for path in (home, temp):
        path.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TMPDIR", str(temp))
    server = serve(office_world(), lists(folder))
    before = listing(tmp_path)
    is_error, text = await call(
        server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[101, 102]
    )
    assert not is_error and "A=Rent" in text and "Remember the demo" in text
    assert listing(tmp_path) == before
    for path in (home, temp, folder):
        for item in path.rglob("*"):
            if item.is_file():
                data = item.read_bytes()
                for word in (b"Rent", b"Remember the demo", b"budget.xlsx", b"deck.pptx"):
                    assert word not in data


async def test_035_second_download(tmp_path: Path) -> None:
    """AC7.2"""
    fake = office_world()
    server = serve(fake, lists(tmp_path))
    for _ in range(2):
        answer = await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[101])
        assert not answer[0]
    assert [n for n, _ in fake.calls if n == "fetch_file"] == ["fetch_file", "fetch_file"]


async def test_035_request_kinds(tmp_path: Path) -> None:
    """AC7.3"""
    fake = office_world()
    unread = unread_chat(ANNA_SCENE.chat_id, ANNA_SCENE.kind, "Anna Test", count=3)
    fake.dialogs = [unread if c.chat_id == ANNA_SCENE.chat_id else c for c in fake.dialogs]
    is_error, text = await ask_office(fake, tmp_path, ANNA_SCENE.chat_id, 101)
    assert not is_error and "A=Rent" in text
    kinds = {name for name, _ in fake.calls}
    assert "fetch_file" in kinds
    assert kinds <= READING_KINDS | {"attachment_facts", "fetch_file"}, kinds
    assert not [k for k in kinds if any(w in k for w in BANNED_WORDS)]
    assert fake.write_requests == []
