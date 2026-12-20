"""Service of `chat_folders` (spec 024, tech spec 2.5): folders read on every call, visible
folders only, and the member rule of a folder, one step per test.

Synthetic names only. Fixed now: 18 December 2026, 12:00.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import ExclusionListProblem, FoldersUnreadable, TgError
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, NotifyDefaults, UnreadState
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)


def chat(
    chat_id: int,
    kind: ChatKind,
    name: str,
    *,
    count: int = 0,
    mute: bool | None = None,
    marked: bool = False,
    archived: bool = False,
    contact: bool | None = None,
    has_message: bool = True,
) -> ChatInfo:
    last = NOW - datetime.timedelta(hours=chat_id % 7 + 1) if has_message else None
    state = UnreadState(count, 0, marked, last, mute)
    return ChatInfo(chat_id, kind, name, None, archived, contact=contact, unread=state)


ANNA = chat(42, ChatKind.PERSON, "Anna Test", count=2, contact=True)
BORIS = chat(43, ChatKind.PERSON, "Boris Test", count=1, contact=False)
FAMILY_GROUP = chat(-1003, ChatKind.GROUP, "Family Group", mute=True)
TRIP = chat(-1004, ChatKind.GROUP, "Trip Group Test", count=3)


async def no_sleep(_: float) -> None:
    return None


def scene(*chats: ChatInfo, folders: list[FolderRule]) -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    fake.folders = folders
    return fake


async def run(
    fake: FakeTelegram, path: Path | None = None, cache: service.ChatListCache | None = None
) -> list[tuple[str, int]]:
    result = await service.chat_folders(lambda _c: fake, FloodWaiter(no_sleep), path, cache)
    return [(folder.title, folder.count) for folder in result.folders]


def excluded(tmp_path: Path, text: str) -> Path:
    # Changed on purpose (fail closed): a folder of its own, with an empty opened
    # list, so the
    # test's list never replaces the default empty list that conftest puts in `tmp_path`.
    (tmp_path / "own").mkdir(exist_ok=True)
    (tmp_path / "own" / "opened-chats.txt").touch()  # required too
    path = tmp_path / "own" / "excluded-chats.txt"
    path.write_text(text, encoding="utf-8")
    return path


def requests(fake: FakeTelegram, name: str) -> int:
    return sum(1 for called, _ in fake.calls if called == name)


def listing(*chats: ChatInfo, **flags: object) -> FolderRule:
    """A folder named "Family" that lists `chats` by name, with the given flags."""
    ids = frozenset(c.chat_id for c in chats)
    return FolderRule("Family", included_ids=ids, **flags)  # type: ignore[arg-type]


# --- Step 1: a chat with no message is not counted ---------------------------------------------


async def test_chat_without_message_is_not_counted() -> None:
    silent = chat(44, ChatKind.PERSON, "Boris Test", has_message=False)
    fake = scene(ANNA, silent, folders=[listing(ANNA, silent)])
    assert await run(fake) == [("Family", 1)]


# --- Step 2: a chat the owner removed from the folder -------------------------------------------


async def test_removed_chat_is_not_listed() -> None:
    # Row v: the folder takes every group, but the owner removed "Trip Group Test" from it.
    rule = FolderRule("Family", groups=True, excluded_ids=frozenset({TRIP.chat_id}))
    fake = scene(FAMILY_GROUP, TRIP, folders=[rule])
    assert await run(fake) == [("Family", 1)]


async def test_removed_beats_listed_by_name() -> None:
    rule = listing(ANNA, excluded_ids=frozenset({ANNA.chat_id}))
    fake = scene(ANNA, folders=[rule])
    assert await run(fake) == [("Family", 0)]


# --- Step 3: a chat added by name is in, whatever the flags say ---------------------------------


async def test_explicit_include_beats_the_filters() -> None:
    # Row u. Assumption (tech spec 2.5 step 3, unverified for the app): a chat the
    # owner added by name is shown even when the folder leaves out muted, read or archived chats.
    muted_read_archived = chat(-1005, ChatKind.GROUP, "Family Group", mute=True, archived=True)
    rule = listing(
        muted_read_archived, exclude_muted=True, exclude_read=True, exclude_archived=True
    )
    fake = scene(muted_read_archived, folders=[rule])
    assert await run(fake) == [("Family", 1)]


# --- Step 4: a shared folder holds only its listed chats ----------------------------------------


async def test_shared_folder_holds_only_its_chats() -> None:
    # Row w: the type flags of a shared folder do not count.
    rule = FolderRule(
        "Shared", included_ids=frozenset({TRIP.chat_id}), is_chatlist=True, groups=True
    )
    fake = scene(FAMILY_GROUP, TRIP, ANNA, folders=[rule])
    assert await run(fake) == [("Shared", 1)]


# --- Step 5: the type flags ---------------------------------------------------------------------

SAVED = chat(7, ChatKind.SAVED_MESSAGES, "Test User")
BOT = chat(45, ChatKind.BOT, "Test Bot")
SUPERGROUP = chat(-1006, ChatKind.SUPERGROUP, "Client Project X")
CHANNEL = chat(-1007, ChatKind.CHANNEL, "Test Channel")
ALL_KINDS = (ANNA, BORIS, SAVED, BOT, TRIP, SUPERGROUP, CHANNEL)


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ("contacts", {"Anna Test", "Test User"}),
        ("non_contacts", {"Boris Test", "Test User"}),
        ("bots", {"Test Bot"}),
        ("groups", {"Trip Group Test", "Client Project X"}),
        ("broadcasts", {"Test Channel"}),
    ],
)
def test_type_flags_pick_the_chat_types(flag: str, expected: set[str]) -> None:
    rule = FolderRule("Types", **{flag: True})  # type: ignore[arg-type]
    members = service._folder_members(rule, ALL_KINDS, None)
    assert {c.name for c in members} == expected


async def test_folder_with_no_type_and_no_chat_counts_zero() -> None:
    fake = scene(*ALL_KINDS, folders=[FolderRule("Empty")])
    assert await run(fake) == [("Empty", 0)]


# --- Step 6: the three filters ------------------------------------------------------------------


async def test_exclude_muted_leaves_muted_chats_out() -> None:
    # Row r: "Family Group" is muted by its own setting.
    rule = FolderRule("Family", groups=True, exclude_muted=True)
    fake = scene(FAMILY_GROUP, TRIP, folders=[rule])
    assert await run(fake) == [("Family", 1)]


async def test_exclude_muted_follows_the_type_default() -> None:
    rule = FolderRule("Family", groups=True, exclude_muted=True)
    fake = scene(TRIP, folders=[rule])
    fake.notify_defaults_value = NotifyDefaults(users=False, groups=True, channels=False)
    assert await run(fake) == [("Family", 0)]


async def test_exclude_read_leaves_read_chats_out() -> None:
    # Row s: a read chat is out; an unread one and one marked unread by hand stay.
    read = chat(-1008, ChatKind.GROUP, "Read Group Test")
    marked = chat(-1009, ChatKind.GROUP, "Marked Group Test", marked=True)
    rule = FolderRule("Family", groups=True, exclude_read=True)
    fake = scene(read, marked, TRIP, folders=[rule])
    result = await service.chat_folders(lambda _c: fake, FloodWaiter(no_sleep))
    assert [(f.title, f.count) for f in result.folders] == [("Family", 2)]
    assert service._folder_members(rule, [read, marked, TRIP], None) == [marked, TRIP]


async def test_exclude_archived_leaves_archived_chats_out() -> None:
    # Row t.
    archived = chat(-1010, ChatKind.GROUP, "Old Group Test", count=1, archived=True)
    rule = FolderRule("Family", groups=True, exclude_archived=True)
    fake = scene(archived, TRIP, folders=[rule])
    assert await run(fake) == [("Family", 1)]


# --- Reading the folders ------------------------------------------------------------------------


async def test_folders_are_read_on_every_call_even_with_the_cache(tmp_path: Path) -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    cache = service.ChatListCache(clock=lambda: 0.0)
    path = tmp_path / "excluded-chats.txt"  # no list: no exclusion names a folder
    assert await run(fake, path, cache) == [("Family", 1)]
    fake.folders = [listing(ANNA), FolderRule("Projects")]
    assert await run(fake, path, cache) == [("Family", 1), ("Projects", 0)]
    assert requests(fake, "list_folders") == 2
    assert requests(fake, "list_dialogs") == 1  # the chat list came from the cache


async def test_unreadable_folders_raise_folders_unreadable() -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    fake.errors["list_folders"] = TgError("DialogFiltersUnavailable")
    with pytest.raises(FoldersUnreadable) as caught:
        await run(fake)
    assert errors.mcp_message_for(caught.value) == (
        "Could not check your Telegram folders, so nothing can be read right now. Try again later."
    )


async def test_broken_exclusion_list_comes_first_and_reads_no_folder(tmp_path: Path) -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    with pytest.raises(ExclusionListProblem):
        await run(fake, excluded(tmp_path, "# a\nClient Project X\n"))
    assert requests(fake, "list_folders") == 0


async def test_notify_defaults_read_only_when_a_visible_folder_needs_them(
    tmp_path: Path,
) -> None:
    fake = scene(ANNA, TRIP, folders=[listing(ANNA), FolderRule("Groups", groups=True)])
    await run(fake)
    assert requests(fake, "notify_defaults") == 0
    # A folder that leaves out muted chats, but excluded: still no request.
    fake.folders.append(FolderRule("Work", groups=True, exclude_muted=True))
    await run(fake, excluded(tmp_path, "folder: Work\n"))
    assert requests(fake, "notify_defaults") == 0
    fake.folders.append(FolderRule("Quiet", groups=True, exclude_muted=True))
    await run(fake, excluded(tmp_path, "folder: Work\n"))
    assert requests(fake, "notify_defaults") == 1


# --- Visible folders and access -----------------------------------------------------------------


async def test_excluded_family_hides_only_that_folder_and_family_stays(tmp_path: Path) -> None:
    upper = FolderRule("Family", included_ids=frozenset({BORIS.chat_id}))
    lower = FolderRule("family", included_ids=frozenset({ANNA.chat_id, TRIP.chat_id}))
    fake = scene(ANNA, BORIS, TRIP, folders=[upper, lower])
    assert await run(fake, excluded(tmp_path, "folder: Family\n")) == [("family", 2)]


async def test_chat_closed_through_one_folder_is_closed_in_the_others(tmp_path: Path) -> None:
    work = FolderRule("Work", included_ids=frozenset({ANNA.chat_id}))
    family = listing(ANNA, BORIS)
    projects = FolderRule("Projects", contacts=True)  # takes Anna by type
    fake = scene(ANNA, BORIS, folders=[work, family, projects])
    assert await run(fake, excluded(tmp_path, "folder: Work\n")) == [
        ("Family", 1),
        ("Projects", 0),
    ]


async def test_count_leaves_out_chats_excluded_by_number(tmp_path: Path) -> None:
    fake = scene(ANNA, FAMILY_GROUP, folders=[listing(ANNA, FAMILY_GROUP)])
    assert await run(fake) == [("Family", 2)]
    assert await run(fake, excluded(tmp_path, f"{ANNA.chat_id}\n")) == [("Family", 1)]


async def test_two_folders_with_the_same_title_are_both_listed_in_telegram_order() -> None:
    fake = scene(
        ANNA,
        TRIP,
        folders=[FolderRule("Projects", groups=True), listing(ANNA), listing()],
    )
    assert await run(fake) == [("Projects", 1), ("Family", 1), ("Family", 0)]


async def test_no_visible_folder_gives_an_empty_result(tmp_path: Path) -> None:
    fake = scene(ANNA, folders=[FolderRule("Work", contacts=True)])
    assert await run(fake) == [("Work", 1)]
    assert await run(fake, excluded(tmp_path, "folder: Work\n")) == []
    fake.folders = []
    assert await run(fake) == []
