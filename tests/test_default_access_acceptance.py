"""Acceptance tests of spec 015 on `serve(fake)`: functional 2.1, 2.2, 2.3 (read and opening),
2.5 (forward line, sender refusal, search in all chats), 2.6, and `mode: allowlist` closing
everything (mode C is not built).

@spec: 015-default-access-for-new-chats
@regression

Criteria that name mode C are checked in their review-mode form. Synthetic chats only.
"""

from pathlib import Path

from default_access_world import (
    ANNA,
    BORIS,
    CHAT_EXCLUDED,
    CHAT_NOT_OPEN,
    CLIENT_X,
    NEW_Y,
    TEST_CHANNEL,
    WHEN,
    call,
    lists,
    read,
    reads_ok,
    serve,
    world,
)

from tg_reader import errors
from tg_reader.access import FolderRule
from tg_reader.telegram.models import GlobalPage, Hit, MessageInfo

REVIEW = "mode: review\n"


async def test_no_opened_list_reads_as_before(tmp_path: Path) -> None:
    server = serve(world(ANNA, BORIS, CLIENT_X), lists(tmp_path, excluded=f"{CLIENT_X.chat_id}\n"))
    assert reads_ok(await read(server, ANNA), ANNA)
    assert reads_ok(await read(server, BORIS), BORIS)
    assert await read(server, CLIENT_X) == (True, CHAT_EXCLUDED)
    assert not (tmp_path / "known-chats.json").exists()


async def test_both_lists_by_folder_give_excluded_text(tmp_path: Path) -> None:
    fake = world(ANNA, CLIENT_X)
    fake.folders = [
        FolderRule("Open", included_ids=frozenset({ANNA.chat_id, CLIENT_X.chat_id})),
        FolderRule("Work", included_ids=frozenset({CLIENT_X.chat_id})),
    ]
    path = lists(tmp_path, opened=f"{REVIEW}folder: Open\n", excluded="folder: Work\n")
    server = serve(fake, path)
    assert reads_ok(await read(server, ANNA), ANNA)
    assert await read(server, CLIENT_X) == (True, CHAT_EXCLUDED)


async def test_wrong_mode_in_line_2_closes_everything(tmp_path: Path) -> None:
    server = serve(world(ANNA), lists(tmp_path, opened="# my list\nmode: strict\n"))
    assert await read(server, ANNA) == (
        True,
        'The list of opened chats has a mistake in line 2: the mode is not "open" or "review".',
    )


async def test_mode_a_with_bad_line_reads_as_before(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened="mode: open\nAnna Test\n0\n"))
    assert reads_ok(await read(server, ANNA), ANNA)
    assert not (tmp_path / "known-chats.json").exists()


async def test_allowlist_closes_everything_with_line(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened=f"# c\nmode: allowlist\n{ANNA.chat_id}\n"))
    assert await read(server, ANNA) == (
        True,
        "The list of opened chats has a mistake in line 2: this mode is not available yet.",
    )
    assert await read(server, "@test_channel") == (
        True,
        "The list of opened chats has a mistake in line 2: this mode is not available yet.",
    )


async def test_mode_a_new_chat_reads(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path))
    await read(server, ANNA)
    fake.add_chat(NEW_Y)
    assert reads_ok(await read(server, NEW_Y), NEW_Y)


async def test_review_old_chat_reads_new_chat_refused_then_opened(tmp_path: Path) -> None:
    fake = world(ANNA, BORIS)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(NEW_Y)
    assert reads_ok(await read(server, ANNA), ANNA)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    lists(tmp_path, opened=f"{REVIEW}{NEW_Y.chat_id}\n")
    assert reads_ok(await read(server, NEW_Y), NEW_Y)


async def test_review_new_chat_opened_by_listed_folder(tmp_path: Path) -> None:
    fake = world(ANNA, BORIS)
    server = serve(fake, lists(tmp_path, opened=f"{REVIEW}folder: Open\n"))
    fake.folders = [FolderRule("Open")]
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(NEW_Y)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    fake.folders = [FolderRule("Open", included_ids=frozenset({NEW_Y.chat_id}))]
    assert reads_ok(await read(server, NEW_Y), NEW_Y)


async def test_chat_outside_account_stays_open(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)
    assert reads_ok(await read(server, "@test_channel"), TEST_CHANNEL)


async def test_review_opened_anna_only_reads_public_channel(tmp_path: Path) -> None:
    """Functional 2.6 (criterion in review-mode form): an opened list naming only Anna."""
    fake = world(ANNA, BORIS)
    server = serve(fake, lists(tmp_path, opened=f"{REVIEW}{ANNA.chat_id} Anna Test\n"))
    assert reads_ok(await read(server, "@test_channel"), TEST_CHANNEL)


async def new_client_y(tmp_path: Path):  # type: ignore[no-untyped-def]
    fake = world(ANNA, BORIS)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)  # seeds
    fake.add_chat(NEW_Y)
    return fake, server


async def test_forward_from_new_chat_reads_hidden_sender(tmp_path: Path) -> None:
    fake, server = await new_client_y(tmp_path)
    fake.messages[ANNA.chat_id] = [
        MessageInfo(
            3,
            WHEN,
            "Anna Test",
            "anna_test",
            "the budget draft",
            forward="forwarded from New Client Y",
            forward_source=NEW_Y,
        )
    ]
    is_error, text = await call(server, "search_chat", chat=ANNA.chat_id, words="budget")
    assert not is_error
    assert "forwarded from a hidden sender" in text
    assert "New Client Y" not in text


async def test_closed_sender_refused_with_person_text(tmp_path: Path) -> None:
    """Criterion in review-mode form: "Boris Test" starts his chat after the review day."""
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(BORIS)
    assert await call(server, "search_chat", chat=ANNA.chat_id, sender="@boris_test") == (
        True,
        "This person is not open yet. The owner has not opened their chat.",
    )


async def test_search_all_only_new_chat_has_word_gives_no_match(tmp_path: Path) -> None:
    fake, server = await new_client_y(tmp_path)
    fake.global_pages[None] = GlobalPage(
        (Hit(NEW_Y.chat_id, WHEN, MessageInfo(8, WHEN, "Anna Test", None, "the zephyr plan")),),
        None,
        True,
    )
    answer = await call(server, "search_all_chats", words="zephyr")
    assert answer == (False, errors.no_messages_in_chats_contain("zephyr"))
