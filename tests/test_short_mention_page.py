"""Spec 069, section 7: a short page with a count of Telegram that is too low."""

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from pinned_world import BOOKS, call, scene, serve
from readable_world import CREDS
from test_whole_review_10_mention_cap import _hits

from tg_reader import access, secrets_store
from tg_reader.telegram.models import MentionsPage

MAY_EXIST = "In 1 group Telegram counted too few mentions, so more may exist."


async def _ask(tmp_path: Path, count: int, total: int) -> str:
    """`count` mentions of which Telegram says there are `total`."""
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs = [BOOKS]
    fake.mentions_hits[BOOKS.chat_id] = _hits(count)
    fake.messages[BOOKS.chat_id] = _hits(count)
    page_of = fake.mentions_page

    async def miscounted(chat: access.Readable, **asked: Any) -> MentionsPage:
        return dataclasses.replace(await page_of(chat, **asked), total=total)

    fake.mentions_page = miscounted  # type: ignore[method-assign]
    return await call(serve(fake, tmp_path), "unanswered_mentions", limit=5)


@pytest.mark.parametrize(("count", "total"), [(40, 30), (140, 100), (250, 200)])
async def test_a_short_page_past_the_count_says_that_more_may_exist(
    tmp_path: Path, count: int, total: int
) -> None:
    assert (await _ask(tmp_path, count, total)).splitlines()[-1] == MAY_EXIST


@pytest.mark.parametrize(("count", "total"), [(40, 40), (140, 140), (40, 90)])
async def test_no_line_when_the_count_is_not_too_low(
    tmp_path: Path, count: int, total: int
) -> None:
    assert MAY_EXIST not in await _ask(tmp_path, count, total)
