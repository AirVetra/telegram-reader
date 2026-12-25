"""A search by type with a sender and no chat, that found nothing but did not read
every chat, does not say there is nothing. Synthetic scene of spec 042; fake Telegram only.
"""

from pathlib import Path

import pytest
from content_world import BOOKS, MARIA, call, file, numbers, scene, server_for, text
from test_read_messages import signed_in, utc_zone  # noqa: F401 - autouse fixtures

from tg_reader.errors import TgError

NOT_SEARCHED = f"Not searched: chats {BOOKS.chat_id}; search them one by one, or ask again later."


def part(kind: str, limits: str = "") -> str:
    return (
        f"No {kind} from this sender found in the searched part of your chats{limits}."
        " Use search_chat to search a chat further."
    )


@pytest.mark.parametrize(
    ("kind", "extra", "limits"),
    [("files", {}, ""), ("links", {}, ""), ("photos", {"since_hours": 48}, " with these limits")],
)
async def test_a_group_that_was_not_read_leaves_the_answer_open(
    tmp_path: Path, kind: str, extra: dict[str, int], limits: str
) -> None:
    fake = scene()
    fake.messages[MARIA.chat_id] = [text(1, sender=MARIA)]
    fake.common_chats[MARIA.chat_id] = [BOOKS.chat_id]
    fake.sequences["content_page"] = [None, TgError("SomethingBroke")]
    answer = await call(
        server_for(fake, tmp_path),
        "search_all_chats",
        content=kind,
        sender=MARIA.chat_id,
        **extra,
    )
    assert answer == f"{part(kind, limits)}\n{NOT_SEARCHED}"


async def test_search_chat_finds_what_the_part_did_not_reach(tmp_path: Path) -> None:
    fake = scene()
    fake.messages[BOOKS.chat_id] = [file(7, sender=MARIA)]
    server = server_for(fake, tmp_path)
    answer = await call(
        server, "search_chat", chat=BOOKS.chat_id, content="files", sender=MARIA.chat_id
    )
    assert numbers(answer) == [7]


async def test_when_every_chat_was_read_the_answer_still_says_no(tmp_path: Path) -> None:
    fake = scene()
    fake.common_chats[MARIA.chat_id] = [BOOKS.chat_id]
    answer = await call(
        server_for(fake, tmp_path), "search_all_chats", content="files", sender=MARIA.chat_id
    )
    assert answer == "No files from this sender in your chats."


@pytest.mark.parametrize(
    ("extra", "limits"), [({}, ""), ({"since_hours": 48}, " with these limits")]
)
async def test_a_sender_search_without_type_or_words_leaves_the_answer_open(
    tmp_path: Path, extra: dict[str, int], limits: str
) -> None:
    fake = scene()
    fake.common_chats[MARIA.chat_id] = [BOOKS.chat_id]
    fake.sequences["search_messages"] = [TgError("SomethingBroke")]
    answer = await call(
        server_for(fake, tmp_path), "search_all_chats", sender=MARIA.chat_id, **extra
    )
    first, second = answer.split("\n")
    assert first == part("messages", limits)
    assert second.startswith("Not searched: chats ")
