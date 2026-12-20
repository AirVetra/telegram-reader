"""Service of `folder_chats` (spec 024, tech spec 2.5): the folder picked among the visible
folders by its shown name, the member rule one step per test, newest first, `limit` read as at
most 100 and `more` counted after the access filter.

Synthetic names only. Fixed now: 18 December 2026, 12:00.
"""

import datetime
from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, secrets_store, service
from tg_reader.access import FolderRule
from tg_reader.errors import InvalidInput
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, UnreadState
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)


def chat(
    chat_id: int,
    kind: ChatKind,
    name: str,
    *,
    hours: int = 1,
    count: int = 0,
    mute: bool | None = None,
    marked: bool = False,
    archived: bool = False,
    contact: bool | None = None,
    has_message: bool = True,
) -> ChatInfo:
    last = NOW - datetime.timedelta(hours=hours) if has_message else None
    state = UnreadState(count, 0, marked, last, mute)
    return ChatInfo(chat_id, kind, name, None, archived, contact=contact, unread=state)


ANNA = chat(42, ChatKind.PERSON, "Anna Test", hours=3, count=2, contact=True)
BORIS = chat(43, ChatKind.PERSON, "Boris Test", hours=4, count=1, contact=False)
FAMILY_GROUP = chat(-1003, ChatKind.GROUP, "Family Group", hours=4, mute=True)
TRIP = chat(-1004, ChatKind.GROUP, "Trip Group Test", hours=1, count=3)
CHANNEL = chat(-1005, ChatKind.CHANNEL, "@test_channel", hours=2)
BOT = chat(44, ChatKind.BOT, "Helper Bot Test", hours=5)


async def no_sleep(_: float) -> None:
    return None


def scene(*chats: ChatInfo, folders: list[FolderRule]) -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = list(chats)
    fake.folders = folders
    return fake


async def run(
    fake: FakeTelegram, folder: str = "Family", limit: int = 20, path: Path | None = None
) -> service.FolderChatsResult:
    return await service.folder_chats(folder, limit, lambda _c: fake, FloodWaiter(no_sleep), path)


async def names(fake: FakeTelegram, folder: str = "Family", path: Path | None = None) -> list[str]:
    return [c.name for c in (await run(fake, folder, path=path)).chats]


def listing(*chats: ChatInfo, title: str = "Family", **flags: object) -> FolderRule:
    ids = frozenset(c.chat_id for c in chats)
    return FolderRule(title, included_ids=ids, **flags)  # type: ignore[arg-type]


def excluded(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "excluded-chats.txt"
    path.write_text(text, encoding="utf-8")
    return path


# --- arguments -------------------------------------------------------------------------------


def test_limit_below_one_is_refused_before_any_connection() -> None:
    with pytest.raises(InvalidInput) as caught:
        service.validate_folder_chats(0)
    assert caught.value.text == errors.ASK_FOR_ONE_CHAT


async def test_limit_zero_makes_no_request() -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    with pytest.raises(InvalidInput):
        await run(fake, limit=0)
    assert fake.calls == []


def test_limit_above_maximum_reads_as_maximum() -> None:
    assert service.validate_folder_chats(101) == 100
    assert service.validate_folder_chats(20) == 20


# --- picking the folder ----------------------------------------------------------------------


async def test_folder_name_ignores_case_and_end_spaces() -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    assert await names(fake, "  fAMILY ") == ["Anna Test"]


async def test_unknown_folder_echoes_the_trimmed_text() -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    with pytest.raises(InvalidInput) as caught:
        await run(fake, " Nothing ")
    assert caught.value.text == "Folder not found: Nothing."


async def test_excluded_folder_is_not_found(tmp_path: Path) -> None:
    fake = scene(ANNA, folders=[listing(ANNA), listing(ANNA, title="Work")])
    with pytest.raises(InvalidInput) as caught:
        await run(fake, "Work", path=excluded(tmp_path, "folder: Work\n"))
    assert caught.value.text == "Folder not found: Work."


async def test_two_visible_folders_with_one_name_are_refused() -> None:
    fake = scene(ANNA, folders=[listing(ANNA), listing(ANNA, title="family")])
    with pytest.raises(InvalidInput) as caught:
        await run(fake, "Family")
    assert caught.value.text == "More than one folder has the name Family. Rename one in Telegram."


async def test_excluded_twin_leaves_the_visible_folder(tmp_path: Path) -> None:
    fake = scene(ANNA, TRIP, folders=[listing(TRIP), listing(ANNA, title="family")])
    assert await names(fake, "Family", excluded(tmp_path, "folder: Family\n")) == ["Anna Test"]


async def test_folder_number_is_not_accepted() -> None:
    fake = scene(ANNA, folders=[listing(ANNA)])
    with pytest.raises(InvalidInput):
        await run(fake, "1")


# --- the member rule, one step per test ------------------------------------------------------


async def test_step1_chat_without_message_is_not_listed() -> None:
    silent = chat(45, ChatKind.PERSON, "Silent Test", has_message=False)
    fake = scene(ANNA, silent, folders=[listing(ANNA, silent)])
    assert await names(fake) == ["Anna Test"]


async def test_step2_removed_chat_is_not_listed() -> None:
    rule = FolderRule("Family", groups=True, excluded_ids=frozenset({TRIP.chat_id}))
    fake = scene(TRIP, FAMILY_GROUP, folders=[rule])
    assert await names(fake) == ["Family Group"]


async def test_step2_removed_beats_listed_by_name() -> None:
    rule = listing(ANNA, excluded_ids=frozenset({ANNA.chat_id}))
    assert await names(scene(ANNA, folders=[rule])) == []


async def test_step3_explicit_include_beats_the_filters() -> None:
    # The assumption of tech spec 2.5 step 3 (checked on the real account, step 5).
    archived = chat(46, ChatKind.PERSON, "Archived Test", archived=True)
    rule = listing(
        FAMILY_GROUP, archived, exclude_muted=True, exclude_read=True, exclude_archived=True
    )
    fake = scene(FAMILY_GROUP, archived, folders=[rule])
    assert await names(fake) == ["Archived Test", "Family Group"]


async def test_step4_shared_folder_holds_only_its_chats() -> None:
    rule = FolderRule("Family", frozenset({TRIP.chat_id}), groups=True, is_chatlist=True)
    fake = scene(TRIP, FAMILY_GROUP, folders=[rule])
    assert await names(fake) == ["Trip Group Test"]


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ("contacts", ["Anna Test"]),
        ("non_contacts", ["Boris Test"]),
        ("groups", ["Trip Group Test", "Family Group"]),
        ("broadcasts", ["@test_channel"]),
        ("bots", ["Helper Bot Test"]),
    ],
)
async def test_step5_type_flags_pick_the_chat_types(flag: str, expected: list[str]) -> None:
    rule = FolderRule("Family", **{flag: True})  # type: ignore[arg-type]
    fake = scene(ANNA, BORIS, FAMILY_GROUP, TRIP, CHANNEL, BOT, folders=[rule])
    assert await names(fake) == expected


async def test_step6_exclude_muted_leaves_muted_chats_out() -> None:
    rule = FolderRule("Family", groups=True, exclude_muted=True)
    assert await names(scene(TRIP, FAMILY_GROUP, folders=[rule])) == ["Trip Group Test"]


async def test_step6_exclude_read_keeps_unread_and_marked_chats() -> None:
    marked = chat(-1006, ChatKind.GROUP, "Marked Group Test", hours=6, marked=True)
    rule = FolderRule("Family", groups=True, exclude_read=True)
    fake = scene(TRIP, FAMILY_GROUP, marked, folders=[rule])
    assert await names(fake) == ["Trip Group Test", "Marked Group Test"]


async def test_step6_exclude_archived_leaves_archived_chats_out() -> None:
    old = chat(-1007, ChatKind.GROUP, "Old Group Test", archived=True)
    rule = FolderRule("Family", groups=True, exclude_archived=True)
    assert await names(scene(TRIP, old, folders=[rule])) == ["Trip Group Test"]


# --- order, access, limit and more -----------------------------------------------------------


async def test_newest_first_ties_by_chat_number() -> None:
    # BORIS (43) and FAMILY_GROUP (-1003) share the time: the smaller number comes first.
    rule = listing(ANNA, BORIS, FAMILY_GROUP, TRIP)
    fake = scene(ANNA, BORIS, FAMILY_GROUP, TRIP, folders=[rule])
    assert await names(fake) == ["Trip Group Test", "Anna Test", "Family Group", "Boris Test"]


async def test_chat_excluded_by_number_is_left_out(tmp_path: Path) -> None:
    fake = scene(ANNA, FAMILY_GROUP, folders=[listing(ANNA, FAMILY_GROUP)])
    path = excluded(tmp_path, f"{FAMILY_GROUP.chat_id}\n")
    assert await names(fake, path=path) == ["Anna Test"]


async def test_chat_closed_through_another_folder_is_left_out(tmp_path: Path) -> None:
    folders = [listing(ANNA, FAMILY_GROUP), listing(ANNA, title="Work")]
    fake = scene(ANNA, FAMILY_GROUP, folders=folders)
    path = excluded(tmp_path, "folder: Work\n")
    assert await names(fake, path=path) == ["Family Group"]


async def test_closed_chat_is_neither_listed_nor_counted(tmp_path: Path) -> None:
    path = excluded(tmp_path, "")
    (tmp_path / "opened-chats.txt").write_text("mode: review\n", encoding="utf-8")
    many = [chat(100 + i, ChatKind.PERSON, f"Person {i} Test", hours=i + 1) for i in range(20)]
    fake = scene(*many, folders=[listing(*many)])
    seeded = await run(fake, path=path)
    assert (len(seeded.chats), seeded.more) == (20, 0)
    new = chat(99, ChatKind.PERSON, "New Client Y", hours=0)
    fake.add_chat(new)
    fake.folders = [listing(*many, new)]
    result = await run(fake, path=path)
    assert "New Client Y" not in [c.name for c in result.chats]
    assert (len(result.chats), result.more) == (20, 0)


async def test_twentyone_chats_give_twenty_and_one_more() -> None:
    many = [chat(100 + i, ChatKind.PERSON, f"Person {i} Test", hours=i + 1) for i in range(21)]
    result = await run(scene(*many, folders=[listing(*many)]))
    assert (len(result.chats), result.more) == (20, 1)


async def test_limit_is_cut_at_the_maximum() -> None:
    # Row x: 120 chats, limit 150 -> 100 lines and "20 more chats.".
    many = [chat(1000 + i, ChatKind.PERSON, f"Person {i} Test", hours=i + 1) for i in range(120)]
    fake = scene(*many, folders=[listing(*many)])
    result = await service.folder_chats("Family", 150, lambda _c: fake, FloodWaiter(no_sleep), None)
    lines = formatting_lines(result)
    assert len(lines) == 1 + 100 + 1
    assert lines[-1] == "20 more chats."


async def test_more_line_ignores_excluded_chat(tmp_path: Path) -> None:
    # Row y: 21 chats in the folder, one excluded by number -> 20 lines and no "more" line.
    many = [chat(100 + i, ChatKind.PERSON, f"Person {i} Test", hours=i + 1) for i in range(21)]
    fake = scene(*many, folders=[listing(*many)])
    result = await run(fake, path=excluded(tmp_path, f"{many[5].chat_id}\n"))
    lines = formatting_lines(result)
    assert len(lines) == 1 + 20
    assert "more chat" not in lines[-1]


def formatting_lines(result: service.FolderChatsResult) -> list[str]:
    from tg_reader import formatting

    return formatting.folder_chats_text(result).splitlines()


async def test_count_of_chat_folders_equals_the_lines_of_folder_chats(tmp_path: Path) -> None:
    marked = chat(-1006, ChatKind.GROUP, "Marked Group Test", hours=6, marked=True)
    silent = chat(45, ChatKind.PERSON, "Silent Test", has_message=False)
    old = chat(-1007, ChatKind.GROUP, "Old Group Test", archived=True)
    folders = [
        listing(ANNA, FAMILY_GROUP, silent),
        FolderRule("All groups", groups=True, excluded_ids=frozenset({TRIP.chat_id})),
        FolderRule("Quiet", groups=True, exclude_muted=True, exclude_archived=True),
        FolderRule("Unread", contacts=True, non_contacts=True, groups=True, exclude_read=True),
        FolderRule("Shared", frozenset({TRIP.chat_id}), groups=True, is_chatlist=True),
        FolderRule("Robots", bots=True, broadcasts=True),
        listing(BORIS, title="Work"),
    ]
    chats = (ANNA, BORIS, FAMILY_GROUP, TRIP, CHANNEL, BOT, marked, silent, old)
    path = excluded(tmp_path, f"folder: Work\n{CHANNEL.chat_id}\n")
    fake = scene(*chats, folders=folders)
    counted = await service.chat_folders(lambda _c: fake, FloodWaiter(no_sleep), path)
    assert [f.title for f in counted.folders] == [
        "Family", "All groups", "Quiet", "Unread", "Shared", "Robots"
    ]  # fmt: skip
    for folder in counted.folders:
        result = await run(fake, folder.title, limit=100, path=path)
        assert (folder.title, len(result.chats) + result.more) == (folder.title, folder.count)
