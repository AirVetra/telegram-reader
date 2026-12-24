"""Spec 042, the criteria the slice tests did not reach: a closed chat (AC-22, AC-23) and a
broken exclusion list (AC-24). The other criteria are covered in:

 AC-1 to AC-4, AC-6, AC-7, AC-12  test_search_content.py
 AC-6, AC-9 to AC-11, AC-18       test_search_content_all.py
 AC-8, AC-17, AC-19 to AC-21      test_search_content_pages.py
 AC-13 to AC-16, AC-28            test_search_content_links.py
 AC-22 to AC-26                   test_search_content_privacy.py
 AC-S1                            test_readme_search_content.py
 AC-5, AC-27                      live checks on the real account, not run

@spec: 042-search-by-type
@regression
"""

from pathlib import Path

import pytest
from content_world import BOOKS, MARIA, file, global_page, scene
from search_windows_world import call, ok, serve
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader.telegram.models import ChatInfo, ChatKind

NEWCOMER = ChatInfo(-1001000000061, ChatKind.SUPERGROUP, "Nora Closed Test", None, False)


async def test_a_closed_chat_is_refused_and_never_shown(tmp_path: Path) -> None:
    fake = scene()
    clock = [0.0]
    server = serve(fake, tmp_path, opened="mode: review\n", clock=clock)
    await call(server, "read_messages", chat=MARIA.chat_id)  # records the chats of today
    fake.add_chat(NEWCOMER)
    fake.messages[NEWCOMER.chat_id] = [file(2, name="closedcanary.pdf")]
    fake.global_pages[None] = global_page(
        (NEWCOMER, fake.messages[NEWCOMER.chat_id][0]), (BOOKS, file(1, hours=2))
    )
    clock[0] += 1000

    typed = await call(server, "search_chat", chat=NEWCOMER.chat_id, content="files")
    plain = await call(server, "search_chat", chat=NEWCOMER.chat_id, words="x")
    assert typed == plain and typed[0]
    assert not [c for c in fake.calls if c[0] == "content_page"]

    answer = await ok(server, "search_all_chats", content="files")
    assert "#1  " in answer
    assert "closedcanary" not in answer and NEWCOMER.name not in answer


@pytest.mark.parametrize("tool", ["search_chat", "search_all_chats"])
async def test_a_broken_list_stops_the_search(tmp_path: Path, tool: str) -> None:
    fake = scene()
    server = serve(fake, tmp_path, excluded="not a chat number\n")
    args = {"chat": BOOKS.chat_id} if tool == "search_chat" else {}
    error, _ = await call(server, tool, content="files", **args)
    assert error
    assert not [c for c in fake.calls if c[0] in ("content_page", "search_global_page")]
