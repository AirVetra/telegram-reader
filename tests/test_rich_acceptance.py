"""Acceptance tests of spec 040 part A: the text of a rich post in the reading actions.

@spec: 040-rich-posts-and-hidden-links
@regression
"""

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from rich_world import (
    BOOKS,
    CHAT,
    NOW,
    body,
    call,
    cap,
    every_action,
    info,
    p,
    raw,
    read,
    rich,
    scene,
    serve,
    t,
)
from telethon.tl import types
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, secrets_store
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.reader import _activity_item

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


class BlockFromTheFuture:
    """A block class this version of the reader does not know."""


async def test_ac_1_title_paragraph_and_divider(tmp_path: Path) -> None:
    post = rich(types.PageBlockTitle(t("Plan")), p("Water the plants"), types.PageBlockDivider())
    text = await read(tmp_path, info(1, post))
    assert body(text) == ["Plan", "Water the plants", "---"]
    assert "Rich post:" not in text


async def test_ac_10_an_unsupported_block_is_said(tmp_path: Path) -> None:
    text = await read(tmp_path, info(1, rich(p("Hello"), types.PageBlockUnsupported())))
    assert body(text) == ["Hello", "[part not shown]"]
    assert errors.RICH_PART_NOT_SHOWN in text.split("\n")


async def test_ac_11_an_unknown_block_class(tmp_path: Path) -> None:
    text = await read(tmp_path, info(1, rich(p("Hello"), BlockFromTheFuture())))
    assert body(text) == ["Hello", "[part not shown]"]
    assert errors.RICH_PART_NOT_SHOWN in text.split("\n")


@pytest.mark.parametrize("blocks", [(), (types.PageBlockAnchor("top"),)])
async def test_ac_12_nothing_to_show_is_said(tmp_path: Path, blocks: tuple[object, ...]) -> None:
    text = await read(tmp_path, info(1, rich(*blocks)))
    lines = text.split("\n")
    assert errors.RICH_NOTHING in lines
    assert lines[lines.index(errors.RICH_NOTHING) + 1] == "no link"
    assert errors.RICH_PART_NOT_SHOWN not in lines


async def test_ac_7_plain_text_first_and_the_rich_text_only_when_it_differs(
    tmp_path: Path,
) -> None:
    same = await read(tmp_path, info(1, rich(p("Hi")), text="Hi"))
    assert body(same) == ["Hi"]
    both = await read(tmp_path, info(1, rich(p("More")), text="Hi"))
    assert body(both) == ["Hi", "More"]


async def test_ac_8_every_reading_action_shows_the_rich_text(tmp_path: Path) -> None:
    message = info(2, rich(types.PageBlockTitle(t("The plan")), p("Water the plants")))
    answers = await every_action(tmp_path, message)
    for action, text in answers.items():
        assert "  The plan\n  Water the plants" in text, action


async def test_ac_8_a_forwarded_rich_post(tmp_path: Path) -> None:
    message = dataclasses.replace(info(2, rich(p("Passed on"))), forward="forwarded from Anna Test")
    text = await read(tmp_path, message)
    assert "forwarded from Anna Test\n  Passed on" in text


async def test_ac_22_files_inside_a_rich_post_are_said(tmp_path: Path) -> None:
    document = types.Document(
        id=4,
        access_hash=1,
        file_reference=b"",
        date=NOW,
        mime_type="application/pdf",
        size=2048,
        dc_id=1,
        attributes=[types.DocumentAttributeFilename("plan.pdf")],
    )
    message = info(2, rich(types.PageBlockDocument(4, cap()), documents=[document]))
    fake = scene(message)
    server = serve(fake, tmp_path)
    text = await call(server, "attachment_text", chat=CHAT, messages=[2])
    assert "[file: plan.pdf, 2 KB]" in text
    assert errors.RICH_FILES_NOT_READ in text
    assert errors.NO_FILE not in text
    assert not any(name == "fetch_file" for name, _ in fake.calls)


async def test_ac_23_people_counts_counts_a_rich_post(tmp_path: Path) -> None:
    fake = scene()
    fake.activity[CHAT] = [_activity_item(raw(2, rich(p("Hello"))), BOOKS)]
    text = await call(serve(fake, tmp_path), "people_counts", chat=CHAT)
    assert "1 message counted" in text


async def test_ac_19_deep_lists_stop_at_16_levels(tmp_path: Path) -> None:
    block: Any = p("bottom")
    for level in range(40, 0, -1):
        item = types.PageListItemBlocks([p(f"level {level}"), block])
        block = types.PageBlockList([item])
    text = await read(tmp_path, info(2, rich(block)))
    # The outer list is level 1, so the words inside the 15th list are on the 16th level.
    assert "level 15" in text
    assert "level 16" not in text
    assert "bottom" not in text
    assert errors.RICH_PART_NOT_SHOWN in text.split("\n")
