"""Whole-feature acceptance tests of spec 015 that no slice test states at the tool boundary:
the review day survives switching the gate off and on (functional 2.3), and the reader changes
neither list (functional 2.1).

@spec: 015-default-access-for-new-chats
@regression

Synthetic chats only; the lists and the record live in `tmp_path`.
"""

from pathlib import Path

from default_access_world import (
    ANNA,
    BORIS,
    CHAT_NOT_OPEN,
    NEW_Y,
    call,
    lists,
    read,
    reads_ok,
    serve,
    world,
)

REVIEW = "mode: review\n"


async def test_review_day_survives_switching_the_gate_off_and_on(tmp_path: Path) -> None:
    """2.3: switching B off and on keeps the first review day, so a chat that appeared while
    the gate was off stays closed when it comes back on."""
    fake = world(ANNA, BORIS)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)  # review day: Anna and Boris exist
    lists(tmp_path, opened="mode: open\n")  # gate off
    fake.add_chat(NEW_Y)
    assert reads_ok(await read(server, NEW_Y), NEW_Y)  # mode A: everything reads
    lists(tmp_path, opened=REVIEW)  # gate on again
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    assert reads_ok(await read(server, BORIS), BORIS)  # existing chats stay open


async def test_reader_never_changes_the_lists(tmp_path: Path) -> None:
    """2.1: only the owner changes the mode or the opened list; no tool call, refused or not,
    rewrites either list."""
    fake = world(ANNA, BORIS)
    opened = f"# mine\n{REVIEW}{ANNA.chat_id} Anna Test\n"
    excluded = "# none yet\n"
    path = lists(tmp_path, opened=opened, excluded=excluded)
    server = serve(fake, path)
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(NEW_Y)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    await call(server, "find_chats", text="Client")
    await call(server, "unread_chats")
    await call(server, "search_all_chats", words="hello")
    assert (tmp_path / "opened-chats.txt").read_bytes() == opened.encode()
    assert path.read_bytes() == excluded.encode()
