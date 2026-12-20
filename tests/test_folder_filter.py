"""Spec 029, technical spec 2.5 and 4.1 "Folder filter": the folder's own settings in the
overview, the requests a folder adds, dropped hits that still move the continue date, the
30-group cap of the sender search, and the folder matched after a sender step. Fake Telegram.

@spec: 029-search-context-folders
"""

from dataclasses import replace
from pathlib import Path

import pytest
from search_windows_world import (
    ANNA,
    BORIS,
    CLIENT_X,
    FAMILY,
    FAMILY_GROUP,
    FORUM,
    PROJECTS,
    TRIP,
    WORK,
    WindowFake,
    at,
    call,
    msg,
    ok,
    scene,
    serve,
    state,
)
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting
from tg_reader.access import FolderRule
from tg_reader.telegram.models import ChatInfo, ChatKind, GlobalPage, SearchCursor


def names(text: str) -> list[str]:
    rows = [row.split("  ") for row in text.split("\n") if row[:1] in "-0123456789" and row]
    return [parts[2] for parts in rows if len(parts) > 2]


def request_names(fake: WindowFake) -> list[str]:
    return [name for name, _ in fake.calls]


# --- the folder's own settings in the overview ----------------------------------------


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        (FolderRule("Mine", contacts=True), ["Anna Test", "Boris Test"]),
        (FolderRule("Mine", contacts=True, excluded_ids=frozenset({BORIS.chat_id})), ["Anna Test"]),
        (
            FolderRule("Mine", groups=True, exclude_muted=True),
            ["Client Project X", "Trip Group Test"],
        ),
        (
            FolderRule("Mine", groups=True, exclude_archived=True),
            ["Family Group", "Trip Group Test"],
        ),
        (
            FolderRule(
                "Mine", is_chatlist=True, groups=True, included_ids=frozenset({TRIP.chat_id})
            ),
            ["Trip Group Test"],
        ),
        (FolderRule("Mine", included_ids=frozenset({FAMILY_GROUP.chat_id})), ["Family Group"]),
    ],
    ids=["types", "removed", "muted", "archived", "shared", "added"],
)
async def test_overview_folder_settings_apply(
    tmp_path: Path, rule: FolderRule, expected: list[str]
) -> None:
    fake = scene()
    fake.dialogs = [replace(c, archived=True) if c.chat_id == CLIENT_X.chat_id else c
                    for c in fake.dialogs]  # fmt: skip
    fake.folders = [rule]
    text = await ok(serve(fake, tmp_path), "unread_chats", folder="Mine", include_muted=True)
    assert sorted(names(text)) == sorted(expected)


async def test_overview_folder_leaves_out_read_chats(tmp_path: Path) -> None:
    """A folder that leaves out read chats: the overview lists unread chats only anyway; a chat
    marked unread by hand stays in it."""
    fake = scene()
    marked = ChatInfo(48, ChatKind.PERSON, "Eva Test", None, False, contact=True,
                      unread=replace(state(0, 280), marked_unread=True))  # fmt: skip
    fake.dialogs.append(marked)
    fake.folders = [FolderRule("Mine", contacts=True, exclude_read=True)]
    text = await ok(serve(fake, tmp_path), "unread_chats", folder="Mine")
    assert names(text) == ["Anna Test", "Eva Test", "Boris Test"]


async def test_overview_folder_counts_more_and_muted_only_in_folder(tmp_path: Path) -> None:
    """Row v: the folder filter runs before the muted split, so neither last line counts a chat
    outside the folder."""
    fake = scene()
    muted_outside = ChatInfo(-1010, ChatKind.GROUP, "Muted Outside Test", None, False,
                             unread=state(1, 290, mute=True))  # fmt: skip
    fake.dialogs.append(muted_outside)
    text = await ok(serve(fake, tmp_path), "unread_chats", folder="Family", limit=1)
    assert names(text) == ["Anna Test"]
    assert text.split("\n")[-1] == errors.muted_left_out(1)
    assert "more chats" not in text


async def test_no_folder_reads_no_folders(tmp_path: Path) -> None:
    """With no folder and no folder on the exclusion list, the folders are never asked for."""
    fake = scene()
    server = serve(fake, tmp_path)
    await ok(server, "unread_chats")
    await ok(server, "search_all_chats", words="contract")
    assert "list_folders" not in request_names(fake)


async def test_folder_reads_the_folders_once(tmp_path: Path) -> None:
    fake = scene()
    await ok(serve(fake, tmp_path), "unread_chats", folder="Family")
    assert request_names(fake).count("list_folders") == 1
    assert request_names(fake).count("notify_defaults") == 1


# --- search in all chats -------------------------------------------------------------


async def test_search_folder_without_muted_drops_muted_chat_result(tmp_path: Path) -> None:
    """Row f2: a folder that leaves out muted chats needs the real mute defaults in search too.
    "Family Group" has no own setting; groups are muted by default here."""
    fake = scene()
    fake.dialogs = [
        replace(c, unread=state(3, 260, mute=None)) if c.chat_id == FAMILY_GROUP.chat_id else c
        for c in fake.dialogs
    ]
    fake.notify_defaults_value = replace(fake.notify_defaults_value, groups=True)
    fake.folders = [replace(FAMILY, included_ids=frozenset({ANNA.chat_id}), groups=True,
                            exclude_muted=True,
                            excluded_ids=frozenset({TRIP.chat_id, CLIENT_X.chat_id,
                                                    FORUM.chat_id}))]  # fmt: skip
    fake.messages[FAMILY_GROUP.chat_id] = [msg(FAMILY_GROUP, 1, 150, "contract family", ANNA)]
    text = await ok(serve(fake, tmp_path), "search_all_chats", words="contract", folder="Family")
    assert "Family Group" not in text
    assert "In: Anna Test" in text


async def test_search_folder_reads_defaults_only_when_needed(tmp_path: Path) -> None:
    """Row w: the mute defaults are read only for a folder that leaves out muted chats."""
    plain = scene()
    await ok(serve(plain, tmp_path / "a"), "search_all_chats", words="contract", folder="Family")
    assert "notify_defaults" not in request_names(plain)
    needs = scene()
    needs.folders = [replace(FAMILY, exclude_muted=True), PROJECTS, WORK]
    await ok(serve(needs, tmp_path / "b"), "search_all_chats", words="contract", folder="Family")
    assert request_names(needs).count("notify_defaults") == 1


class BudgetFake(WindowFake):
    """Each global page moves the server clock 20 s, so the 15-second budget ends the search
    after the first page (a continue date from the hits looked at)."""

    def __init__(self, clock: list[float]) -> None:
        super().__init__()
        self.clock = clock

    async def search_global_page(  # type: ignore[override]
        self, words: str, **kwargs: object
    ) -> GlobalPage:
        page = await super().search_global_page(words, **kwargs)
        self.clock[0] += 20
        return GlobalPage(page.hits, SearchCursor(1, None, 1), False)


async def test_dropped_folder_hit_moves_continue_date(tmp_path: Path) -> None:
    """Row h: a hit outside the folder is still "checked": it moves the continue date, so the
    next part starts after it and repeats no result."""
    clock = [0.0]
    fake = BudgetFake(clock)
    fake.__dict__.update({k: v for k, v in scene().__dict__.items() if k not in ("calls", "clock")})
    fake.messages[BORIS.chat_id] = [msg(BORIS, 1, 10, "contract old", BORIS)]
    text = await ok(serve(fake, tmp_path, clock=clock), "search_all_chats", words="contract",
                    folder="Projects")  # fmt: skip
    assert text.split("\n")[-1] == errors.more_results_before(formatting.moment_text(at(10)))


def shared_groups_world() -> WindowFake:
    """35 groups shared with "Anna Test", newest first; only the two oldest are in "Mine"."""
    fake = scene()
    shared = [
        ChatInfo(
            -5000 - i, ChatKind.GROUP, f"Shared {i} Test", None, False, unread=state(0, 500 - i)
        )  # fmt: skip
        for i in range(35)
    ]
    fake.dialogs += shared
    for chat in shared:
        fake.messages[chat.chat_id] = [msg(chat, 1, 100, f"note in {chat.name}", ANNA)]
    fake.common_chats[ANNA.chat_id] = [c.chat_id for c in shared]
    fake.folders = [FolderRule("Mine", included_ids=frozenset({-5033, -5034}))]
    return fake


async def test_shared_group_cap_counts_folder_chats_only(tmp_path: Path) -> None:
    """Row i: chats outside the folder never enter the list, so the 30-group cap counts only
    folder chats and the "Not searched" line names none outside it."""
    text = await ok(serve(shared_groups_world(), tmp_path), "search_all_chats",
                    sender="@anna_test", folder="Mine")  # fmt: skip
    chats = sorted(row for row in text.split("\n") if row.startswith("In: "))
    assert chats == ["In: Shared 33 Test (chat -5033)", "In: Shared 34 Test (chat -5034)"]
    assert "Not searched" not in text


async def test_sender_path_folder_results_only_from_folder(tmp_path: Path) -> None:
    """Row r: with a sender and no words, chats outside the folder are not searched at all."""
    fake = scene()
    text = await ok(serve(fake, tmp_path), "search_all_chats", sender="@anna_test",
                    folder="Family")  # fmt: skip
    assert "Trip Group Test" not in text
    searched = {args[0] for name, args in fake.calls if name == "search_messages"}
    assert searched == {ANNA.chat_id, FAMILY_GROUP.chat_id}


async def test_sender_folder_no_match_with_limits(tmp_path: Path) -> None:
    fake = scene()
    fake.folders = [FolderRule("Mine", included_ids=frozenset({BORIS.chat_id}))]
    answer = await call(serve(fake, tmp_path), "search_all_chats", sender="@anna_test",
                        folder="Mine")  # fmt: skip
    assert answer == (False, errors.NO_MESSAGES_FROM_SENDER_IN_CHATS_WITH_LIMITS)


async def test_sender_refusal_before_folder(tmp_path: Path) -> None:
    """Functional 3.1: the other inputs are checked first; a sender refusal wins."""
    answer = await call(serve(scene(), tmp_path), "search_all_chats", sender="@nobody_test",
                        folder="Nothing")  # fmt: skip
    assert answer == (True, errors.sender_not_found("@nobody_test"))


async def test_folder_matched_after_a_sender_step_in_review_mode(tmp_path: Path) -> None:
    """The folder is matched on the chat list as it is after the sender step: a sender found
    by @name refreshes the cached list, which then holds a new group of the folder."""
    fake = scene()
    new_person = ChatInfo(49, ChatKind.PERSON, "Nina Test", "nina_test", False, contact=True,
                          unread=state(0, 310))  # fmt: skip
    new_group = ChatInfo(-1011, ChatKind.GROUP, "Nina Group Test", None, False,
                         unread=state(0, 320))  # fmt: skip
    fake.folders = [FolderRule("Mine", included_ids=frozenset({new_group.chat_id}))]
    clock = [0.0]
    opened = f"mode: review\n{new_person.chat_id}\n{new_group.chat_id}\n"
    server = serve(fake, tmp_path, opened=opened, clock=clock)
    await ok(server, "read_messages", chat=ANNA.chat_id)  # seeds the record, fills the cache
    fake.add_chat(new_person)
    fake.add_chat(new_group)
    fake.senders["nina_test"] = new_person
    fake.messages[new_group.chat_id] = [msg(new_group, 1, 320, "contract nina", new_person)]
    fake.common_chats[new_person.chat_id] = [new_group.chat_id]
    text = await ok(server, "search_all_chats", sender="@nina_test", folder="Mine")
    assert f"In: Nina Group Test (chat {new_group.chat_id})" in text


async def test_folder_search_all_hit_from_closed_chat_answers_empty_folder_text(
    tmp_path: Path,
) -> None:
    """A folder whose only member is closed answers exactly as an empty folder."""
    fake = scene()
    fake.dialogs = [c for c in fake.dialogs if c.chat_id != TRIP.chat_id]
    clock = [0.0]
    server = serve(fake, tmp_path, opened="mode: review\n", clock=clock)
    await ok(server, "read_messages", chat=ANNA.chat_id)
    fake.add_chat(TRIP)
    clock[0] += 1000
    closed = await call(server, "search_all_chats", words="contract", folder="Projects")
    empty = scene()
    empty.folders = [FolderRule("Projects"), FAMILY, WORK]
    expected = await call(serve(empty, tmp_path / "empty"), "search_all_chats",
                          words="contract", folder="Projects")  # fmt: skip
    assert (
        closed
        == expected
        == (
            False,
            'No messages in your chats contain "contract" with these limits.',
        )
    )
