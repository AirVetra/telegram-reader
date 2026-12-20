"""Acceptance tests of spec 029, functional 3.1 to 3.4 (a folder filter in the overview of
unread chats and in search in all chats), through the real server over a fake Telegram.

@spec: 029-search-context-folders
@regression

Criterion -> test:
 3.1 "Work" and "Nothing" in the overview: test_excluded_folder_not_found
 3.1 "Work" in search in all chats: test_search_all_excluded_folder_not_found
 3.1 two folders "Family": test_two_folders_with_one_name
 3.1 folders unreadable: test_folders_unreadable
 3.1 limit 0 with "Nothing": test_limit_refusal_before_folder
 3.1 no folder, answers as before: test_search_windows.py::test_no_window_answer_unchanged
 3.2 "Family": test_overview_family_lists_anna_and_the_muted_line
 3.2 "family " with muted: test_overview_folder_name_case_and_spaces
 3.2 "Family" and "groups": test_overview_folder_and_type
 3.2 folder leaves out muted: test_folder_without_muted_hides_muted_with_include_muted
 3.2 25 chats of "Projects": test_overview_folder_more_line
 3.2 nothing unread in "Projects": test_overview_folder_no_match_with_limits
 3.2 "Anna Test" excluded by number: test_excluded_chat_in_folder_not_listed_or_counted
 3.2 "Family Group" closed: test_closed_chat_in_folder_not_listed_or_counted
 3.3 "Projects": test_search_all_projects_only_trip
 3.3 "Family": test_search_all_family_only_anna
 3.3 "zebra" in "Family": test_search_all_folder_no_match_with_limits
 3.3 "Projects" and "people": test_search_all_folder_and_type_no_match
 3.3 sender, no words, "Family": test_search_all_sender_folder_family
 3.3 30 pages outside "Projects": test_search_all_folder_found_in_time
 3.3 "Projects" and 1 before: test_search_all_folder_with_windows
 3.4 excluded "Work" holds "Anna Test": test_excluded_folder_hides_its_chats_in_both_actions
 3.4 call log: tests/test_search_windows_privacy.py

Synthetic names only; the lists and the record live in the test's temporary folder.
"""

import datetime
from dataclasses import replace
from pathlib import Path

from fakes import FakeTelegram
from search_windows_world import (
    ANNA,
    BORIS,
    FAMILY,
    FAMILY_GROUP,
    HEADER,
    PROJECTS,
    TRIP,
    WORK,
    WindowFake,
    at,
    call,
    found_numbers,
    groups,
    msg,
    ok,
    scene,
    serve,
    state,
)
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, formatting
from tg_reader.access import FolderRule
from tg_reader.errors import TgError
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    GlobalPage,
    Hit,
    SearchCursor,
)

WORK_EXCLUDED = "folder: Work\n"


def names(text: str) -> list[str]:
    """The chat names of the overview lines, in order."""
    return [
        part
        for row in text.split("\n")
        if row[:1] in "-0123456789" and row
        for part in row.split("  ")[2:3]
    ]


# --- 3.1 naming a folder -------------------------------------------------------


async def test_excluded_folder_not_found(tmp_path: Path) -> None:
    """Row q: an excluded folder answers as a folder that does not exist."""
    server = serve(scene(), tmp_path, excluded=WORK_EXCLUDED)
    assert await call(server, "unread_chats", folder="Work") == (True, "Folder not found: Work.")
    assert await call(server, "unread_chats", folder=" Nothing ") == (
        True,
        "Folder not found: Nothing.",
    )


async def test_search_all_excluded_folder_not_found(tmp_path: Path) -> None:
    server = serve(scene(), tmp_path, excluded=WORK_EXCLUDED)
    answer = await call(server, "search_all_chats", words="contract", folder="Work")
    assert answer == (True, "Folder not found: Work.")


async def test_two_folders_with_one_name(tmp_path: Path) -> None:
    fake = scene()
    fake.folders.append(FolderRule("Family", included_ids=frozenset({BORIS.chat_id})))
    answer = await call(serve(fake, tmp_path), "unread_chats", folder="Family")
    assert answer == (True, "More than one folder has the name Family. Rename one in Telegram.")


async def test_folders_unreadable(tmp_path: Path) -> None:
    fake = scene()
    fake.errors["list_folders"] = TgError("FolderReadFailed")
    answer = await call(serve(fake, tmp_path), "unread_chats", folder="Family")
    assert answer == (True, errors.FOLDERS_UNREADABLE)


async def test_limit_refusal_before_folder(tmp_path: Path) -> None:
    fake = scene()
    answer = await call(serve(fake, tmp_path), "unread_chats", folder="Nothing", limit=0)
    assert answer == (True, "Ask for at least 1 chat.")
    assert fake.calls == []


# --- 3.2 the overview of one folder ------------------------------------------------


async def test_overview_family_lists_anna_and_the_muted_line(tmp_path: Path) -> None:
    text = await ok(serve(scene(), tmp_path), "unread_chats", folder="Family")
    assert names(text) == ["Anna Test"]
    assert text.split("\n")[-1] == errors.muted_left_out(1)


async def test_overview_folder_name_case_and_spaces(tmp_path: Path) -> None:
    text = await ok(serve(scene(), tmp_path), "unread_chats", folder="family ", include_muted=True)
    assert names(text) == ["Anna Test", "Family Group"]
    assert "Boris Test" not in text and "Trip Group Test" not in text


async def test_overview_folder_and_type(tmp_path: Path) -> None:
    text = await ok(
        serve(scene(), tmp_path), "unread_chats", folder="Family", chat_type="groups",
        include_muted=True,
    )  # fmt: skip
    assert names(text) == ["Family Group"]


async def test_folder_without_muted_hides_muted_with_include_muted(tmp_path: Path) -> None:
    """Row f: the folder's own setting leaves "Family Group" (muted) out, also with
    `include_muted`; no muted line counts it."""
    fake = scene()
    # Spec 024: a chat added by name is in the folder whatever its settings say, so here
    # "Family" takes groups by type and leaves out the other groups by name.
    by_type = FolderRule(
        "Family", included_ids=frozenset({ANNA.chat_id}), groups=True, exclude_muted=True,
        excluded_ids=frozenset({TRIP.chat_id, -1001, -1001000000029}),
    )  # fmt: skip
    fake.folders = [by_type, PROJECTS, WORK]
    text = await ok(serve(fake, tmp_path), "unread_chats", folder="Family", include_muted=True)
    assert names(text) == ["Anna Test"]
    assert "muted" not in text


def projects_world(count: int) -> WindowFake:
    fake = scene()
    chats = [
        ChatInfo(
            -3000 - i, ChatKind.GROUP, f"Project {i} Test", None, False, unread=state(1, 400 - i)
        )  # fmt: skip
        for i in range(count)
    ]
    fake.dialogs += chats
    fake.folders = [FAMILY, FolderRule("Projects", groups=True, excluded_ids=frozenset(
        {FAMILY_GROUP.chat_id, TRIP.chat_id, -1001, -1001000000029}))]  # fmt: skip
    return fake


async def test_overview_folder_more_line(tmp_path: Path) -> None:
    text = await ok(serve(projects_world(25), tmp_path), "unread_chats", folder="Projects")
    assert len(names(text)) == 20
    assert text.split("\n")[-1] == errors.more_unread_chats(5)


async def test_overview_folder_no_match_with_limits(tmp_path: Path) -> None:
    """Row u: a folder is a limit, so the text is the "with these limits" form."""
    fake = scene()
    fake.dialogs = [
        replace(c, unread=state(0, 100)) if c.chat_id == TRIP.chat_id else c for c in fake.dialogs
    ]
    answer = await call(serve(fake, tmp_path), "unread_chats", folder="Projects")
    assert answer == (False, errors.NO_UNREAD_WITH_LIMITS)


async def test_excluded_chat_in_folder_not_listed_or_counted(tmp_path: Path) -> None:
    """Row g: the folder filter works on the access-filtered chats."""
    server = serve(scene(), tmp_path, excluded=f"{ANNA.chat_id} Anna Test\n")
    text = await ok(server, "unread_chats", folder="Family", include_muted=True, limit=1)
    assert names(text) == ["Family Group"]
    assert "more chats" not in text
    assert "Anna Test" not in text


async def test_closed_chat_in_folder_not_listed_or_counted(tmp_path: Path) -> None:
    fake = scene()
    fake.dialogs = [c for c in fake.dialogs if c.chat_id != FAMILY_GROUP.chat_id]
    clock = [0.0]
    server = serve(fake, tmp_path, opened="mode: review\n", clock=clock)
    await ok(server, "read_messages", chat=ANNA.chat_id)  # seeds the record without the group
    fake.add_chat(FAMILY_GROUP)
    clock[0] += 1000  # past the chat-list cache: the new group is in the pass, closed
    text = await ok(server, "unread_chats", folder="Family", include_muted=True, limit=1)
    assert names(text) == ["Anna Test"]
    assert "more chats" not in text and "Family Group" not in text


# --- 3.3 search in all chats of one folder ----------------------------------------


async def test_search_all_projects_only_trip(tmp_path: Path) -> None:
    text = await ok(serve(scene(), tmp_path), "search_all_chats", words="contract",
                    folder="Projects")  # fmt: skip
    results = [row for row in text.split("\n") if row.startswith("In: ")]
    assert results == [f"In: Trip Group Test (chat {TRIP.chat_id})"] * 3
    assert "Anna Test" not in "\n".join(results)


async def test_search_all_family_only_anna(tmp_path: Path) -> None:
    text = await ok(serve(scene(), tmp_path), "search_all_chats", words="contract",
                    folder="Family")  # fmt: skip
    assert [row for row in text.split("\n") if row.startswith(("In: ", "#"))] == [
        f"In: Anna Test (chat {ANNA.chat_id})",
        text.split("\n")[3],
    ]
    assert text.split("\n")[3].startswith("#5  ")


async def test_search_all_folder_no_match_with_limits(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BORIS.chat_id] = [msg(BORIS, 1, 249, "zebra crossing", BORIS)]
    answer = await call(serve(fake, tmp_path), "search_all_chats", words="zebra", folder="Family")
    assert answer == (False, 'No messages in your chats contain "zebra" with these limits.')


async def test_search_all_folder_and_type_no_match(tmp_path: Path) -> None:
    answer = await call(
        serve(scene(), tmp_path), "search_all_chats", words="contract", folder="Projects",
        chat_type="people",
    )  # fmt: skip
    assert answer == (False, 'No messages in your chats contain "contract" with these limits.')


async def test_search_all_sender_folder_family(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[FAMILY_GROUP.chat_id] = [msg(FAMILY_GROUP, 1, 150, "family plans", ANNA)]
    text = await ok(serve(fake, tmp_path), "search_all_chats", sender="@anna_test",
                    folder="Family")  # fmt: skip
    chats = {row for row in text.split("\n") if row.startswith("In: ")}
    assert chats == {
        f"In: Anna Test (chat {ANNA.chat_id})",
        f"In: Family Group (chat {FAMILY_GROUP.chat_id})",
    }
    assert "Not searched" not in text


class PagedFake(WindowFake):
    """Telegram's global search gives 30 pages of 100 hits from "Boris Test" first."""

    async def search_global_page(  # type: ignore[override]
        self, words: str, **kwargs: object
    ) -> GlobalPage:
        await FakeTelegram.search_global_page(self, words, **kwargs)  # type: ignore[arg-type]
        cursor = kwargs.get("cursor")
        page = 0 if cursor is None else cursor.offset_id  # type: ignore[attr-defined]
        hits = tuple(
            Hit(BORIS.chat_id, at(250) - datetime.timedelta(minutes=page * 100 + i),
                msg(BORIS, 100_000 - page * 100 - i, 0, "contract copy", BORIS))
            for i in range(100)
        )  # fmt: skip
        return GlobalPage(hits, SearchCursor(1, None, page + 1), False)


async def test_search_all_folder_found_in_time(tmp_path: Path) -> None:
    fake = PagedFake()
    fake.__dict__.update({k: v for k, v in scene().__dict__.items() if k != "calls"})
    answer = await call(serve(fake, tmp_path), "search_all_chats", words="contract",
                        folder="Projects")  # fmt: skip
    oldest = at(250) - datetime.timedelta(minutes=29 * 100 + 99)
    assert answer == (False, errors.no_messages_found_in_time(formatting.moment_text(oldest)))


async def test_search_all_folder_with_windows(tmp_path: Path) -> None:
    text = await ok(
        serve(scene(), tmp_path), "search_all_chats", words="contract", folder="Projects",
        messages_before=1,
    )  # fmt: skip
    assert groups(text) == [[53, 52], [50, 49], [20, 19]]
    assert text.count(f"In: Trip Group Test (chat {TRIP.chat_id})") == 3
    assert found_numbers(text) == [53, 50, 20]


# --- 3.4 privacy ---------------------------------------------------------------------


async def test_excluded_folder_hides_its_chats_in_both_actions(tmp_path: Path) -> None:
    fake = scene()
    fake.folders = [FAMILY, PROJECTS, replace(WORK, included_ids=WORK.included_ids | {42})]
    server = serve(fake, tmp_path, excluded=WORK_EXCLUDED)
    overview = await ok(server, "unread_chats", folder="Family", include_muted=True)
    search = await call(server, "search_all_chats", words="contract", folder="Family")
    for text in (overview, search[1]):
        assert "Anna Test" not in text
        assert "Work" not in text
    assert names(overview) == ["Family Group"]
    assert search == (False, 'No messages in your chats contain "contract" with these limits.')
    assert HEADER in overview
