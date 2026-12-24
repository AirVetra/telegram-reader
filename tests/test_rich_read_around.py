"""Acceptance tests of spec 040 A3: partial and long rich posts.

@spec: 040-rich-posts-and-hidden-links
@regression
"""

from pathlib import Path

import pytest
from rich_world import CHAT, body, call, info, p, rich, scene, serve, t
from telethon.tl import types
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader import errors, secrets_store
from tg_reader.errors import FloodWait, Offline, TgError
from tg_reader.secrets_store import Credentials

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
PARTIAL = info(2, rich(p("first part"), part=True))
WHOLE = info(2, rich(p("first part"), p("second part")))


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


def rest_calls(fake: object) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "full_rich"]  # type: ignore[attr-defined]


async def test_ac_13_read_messages_shows_the_part_and_asks_no_rest(tmp_path: Path) -> None:
    fake = scene(PARTIAL)
    text = await call(serve(fake, tmp_path), "read_messages", chat=CHAT)
    assert body(text) == ["first part"]
    assert errors.RICH_NOT_WHOLE in text.split("\n")
    assert rest_calls(fake) == []


async def test_ac_14_read_around_reads_the_rest_once(tmp_path: Path) -> None:
    fake = scene(PARTIAL)
    fake.rest[(CHAT, 2)] = WHOLE
    text = await call(serve(fake, tmp_path), "read_around", chat=CHAT, message=2)
    assert body(text) == ["first part", "second part"]
    assert "Rich post:" not in text
    assert rest_calls(fake) == [(CHAT, 2)]


async def test_ac_15_a_partial_neighbour_is_not_fetched(tmp_path: Path) -> None:
    fake = scene(PARTIAL, info(3, text="after"))
    text = await call(serve(fake, tmp_path), "read_around", chat=CHAT, message=3)
    assert errors.RICH_NOT_WHOLE in text.split("\n")
    assert rest_calls(fake) == []


async def test_ac_16_a_long_post(tmp_path: Path) -> None:
    long = info(2, rich(p("x" * 5000)))
    server = serve(scene(long), tmp_path)
    around = await call(server, "read_around", chat=CHAT, message=2)
    assert "x" * 5000 in around and "Rich post:" not in around
    read = await call(server, "read_messages", chat=CHAT)
    assert "x" * 2000 + "… [shortened]" in read
    assert errors.RICH_NOT_WHOLE in read.split("\n")


async def test_ac_17_a_long_plain_message_is_cut_as_before(tmp_path: Path) -> None:
    long = info(2, text="x" * 5000)
    server = serve(scene(long), tmp_path)
    around = await call(server, "read_around", chat=CHAT, message=2)
    assert "x" * 2000 + "… [shortened]" in around and "x" * 2001 not in around
    assert "Rich post:" not in around


@pytest.mark.parametrize(
    "rest",
    [None, info(2, rich(p("still"), part=True)), info(9, rich(p("another")))],
)
async def test_ac_18_no_rest_is_said(tmp_path: Path, rest: object) -> None:
    fake = scene(PARTIAL)
    if rest is not None:
        fake.rest[(CHAT, 2)] = rest  # type: ignore[assignment]
    text = await call(serve(fake, tmp_path), "read_around", chat=CHAT, message=2)
    assert body(text) == ["first part"]
    assert errors.RICH_REST_FAILED in text.split("\n")
    assert errors.RICH_NOT_WHOLE not in text


@pytest.mark.parametrize("problem", [TgError("MessageIdInvalid"), FloodWait(100_000)])
async def test_ac_18_a_failed_request_keeps_the_part(tmp_path: Path, problem: TgError) -> None:
    fake = scene(PARTIAL)
    fake.errors["full_rich"] = problem
    text = await call(serve(fake, tmp_path), "read_around", chat=CHAT, message=2)
    assert errors.RICH_REST_FAILED in text.split("\n")


async def test_offline_stays_an_error(tmp_path: Path) -> None:
    fake = scene(PARTIAL)
    fake.errors["full_rich"] = Offline("Offline")
    text = await call(serve(fake, tmp_path), "read_around", chat=CHAT, message=2)
    assert "first part" not in text


async def test_ac_20_a_huge_post_stays_within_the_answer_limit(tmp_path: Path) -> None:
    linked = [
        p(types.TextUrl(t(f"word {n}"), f"https://example.org/{n}/" + "a" * 500, 0))
        for n in range(30)
    ]
    huge = info(2, rich(*linked, p("y\n" * 50_000)))
    server = serve(scene(huge), tmp_path)
    text = await call(server, "read_around", chat=CHAT, message=2)
    assert len(text) <= 40_000
    lines = text.split("\n")
    assert errors.RICH_PART_NOT_SHOWN in lines
    assert sum(line.startswith("Hidden link: ") for line in lines) == 20
    assert errors.more_hidden_links(10) in lines
    assert text.endswith("no link\n\nThis is the start of the chat.")
