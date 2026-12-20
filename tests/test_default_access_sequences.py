"""Spec 015, tech spec 4.1 "Sequences": a fake whose chat list and lists change between calls.

Synthetic chats only; the lists and the record live in `tmp_path`.
"""

import asyncio
import json
from pathlib import Path

from default_access_world import (
    ANNA,
    BORIS,
    CHAT_NOT_OPEN,
    CLIENT_X,
    NEW_Y,
    SAVED,
    WHEN,
    lists,
    read,
    reads_ok,
    serve,
    world,
)
from fakes import FakeTelegram

from tg_reader import service
from tg_reader.telegram.models import MessageInfo
from tg_reader.waits import FloodWaiter

REVIEW = "mode: review\n"


def record_chats(tmp_path: Path) -> list[int]:
    data = json.loads((tmp_path / "known-chats.json").read_text(encoding="utf-8"))
    return list(data["chats"])


def file_names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


async def test_seed_then_new_chat_is_refused(tmp_path: Path) -> None:
    fake = world(ANNA, BORIS)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, BORIS), BORIS)
    fake.add_chat(NEW_Y)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    assert reads_ok(await read(server, ANNA), ANNA)


async def test_first_call_seeds_before_deciding(tmp_path: Path) -> None:
    """The very first call (no record yet) seeds from its own pass, then decides from it."""
    fake = world(ANNA, CLIENT_X)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, CLIENT_X), CLIENT_X)
    assert record_chats(tmp_path) == [CLIENT_X.chat_id, ANNA.chat_id]


async def test_chat_added_later_stays_closed_on_third_call(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    assert reads_ok(await read(server, ANNA), ANNA)
    fake.add_chat(NEW_Y)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    assert record_chats(tmp_path) == [ANNA.chat_id]


async def test_opened_list_edit_applies_at_next_call(tmp_path: Path) -> None:
    fake = world(ANNA)
    path = lists(tmp_path, opened=REVIEW)
    server = serve(fake, path)
    await read(server, ANNA)
    fake.add_chat(NEW_Y)
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)
    lists(tmp_path, opened=f"{REVIEW}{NEW_Y.chat_id} New Client Y\n")
    assert reads_ok(await read(server, NEW_Y), NEW_Y)
    lists(tmp_path, opened=REVIEW)  # taken off again
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)


async def test_leave_and_join_again_keeps_state(tmp_path: Path) -> None:
    fake = world(ANNA, CLIENT_X)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    await read(server, ANNA)
    fake.add_chat(NEW_Y)
    fake.remove_chat(CLIENT_X.chat_id)
    fake.remove_chat(NEW_Y.chat_id)
    await read(server, ANNA)  # a call while both are gone
    fake.add_chat(CLIENT_X)
    fake.add_chat(NEW_Y)
    assert reads_ok(await read(server, CLIENT_X), CLIENT_X)  # existing: stays open
    assert await read(server, NEW_Y) == (True, CHAT_NOT_OPEN)  # new: stays closed


async def test_saved_messages_first_seen_after_review_day(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    await read(server, ANNA)
    fake.add_chat(SAVED)
    fake.messages[SAVED.chat_id] = fake.messages[ANNA.chat_id]
    assert not (await read(server, SAVED))[0]


async def test_mistake_first_then_fixed_seeds_on_first_good_call(tmp_path: Path) -> None:
    fake = world(ANNA)
    server = serve(fake, lists(tmp_path, opened="mode: review\nAnna Test\n"))
    assert (await read(server, ANNA))[0]
    assert not (tmp_path / "known-chats.json").exists()
    fake.add_chat(NEW_Y)  # appears while the list is wrong: counts as existing (R1b)
    lists(tmp_path, opened=REVIEW)
    assert reads_ok(await read(server, NEW_Y), NEW_Y)
    assert record_chats(tmp_path) == [NEW_Y.chat_id, ANNA.chat_id]


async def test_two_concurrent_first_calls_end_with_one_record(tmp_path: Path) -> None:
    path = lists(tmp_path, opened=REVIEW)
    first = world(ANNA)
    second = FakeTelegram()
    second.dialogs = [ANNA, NEW_Y]
    second.messages = first.messages

    async def no_sleep(_: float) -> None:
        return None

    async def one(fake: FakeTelegram) -> object:
        return await service.read_messages(
            ANNA.chat_id, 5, None, None, None, lambda _: fake, FloodWaiter(no_sleep), path
        )

    await asyncio.gather(one(first), one(second))
    # Changed on purpose (fail closed): the empty exclusion list is a file now.
    assert file_names(tmp_path) == [
        "excluded-chats.txt",
        "known-chats.json",
        "opened-chats.txt",
    ]  # no temp left
    chats = record_chats(tmp_path)
    assert chats in ([ANNA.chat_id], [NEW_Y.chat_id, ANNA.chat_id])


async def test_person_who_starts_chat_becomes_hidden_by_name(tmp_path: Path) -> None:
    """R12: Boris has no chat with the owner and is shown by name in the open group; once he
    writes to the owner his chat is new (closed), and his name there becomes hidden."""
    fake = world(ANNA, CLIENT_X)
    said = MessageInfo(2, WHEN, "Boris Test", "boris_test", "group note", sender_source=BORIS)
    fake.messages[CLIENT_X.chat_id] = [said]
    server = serve(fake, lists(tmp_path, opened=REVIEW))
    _, before = await read(server, CLIENT_X)
    assert "Boris Test" in before
    fake.add_chat(BORIS)
    is_error, after = await read(server, CLIENT_X)
    assert not is_error
    assert "a hidden sender" in after and "Boris" not in after and "group note" in after
