"""Spec 054, finding 10: a group with more mentions than one check looks at is named in the
answer."""

import dataclasses
import datetime
from pathlib import Path
from typing import Any

import pytest
from pinned_world import BOOKS, GARDEN, NOW, PLANTS, call, scene, serve
from readable_world import CREDS
from telethon.tl import types
from whole_review_world import Telegram, exclude, group, readme_words, text_message

from tg_reader import access, errors, secrets_store
from tg_reader.errors import TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, MentionsPage, MessageInfo
from tg_reader.telegram.reader import TelethonReader

secrets_store.forbid_real_keychain()


def _mention(number: int, age: datetime.timedelta, service: bool = False) -> MessageInfo:
    mention = MessageInfo(number, NOW - age, "Anna Test", None, "@owner look")
    return dataclasses.replace(mention, service=service)


def _hits(count: int) -> list[MessageInfo]:
    """`count` mentions, numbers 1,000 downwards, one a minute."""
    return [_mention(1000 - n, datetime.timedelta(minutes=n + 1)) for n in range(count)]


def _own(number: int) -> MessageInfo:
    """A message of the owner."""
    owner = ChatInfo(scene().me.user_id, ChatKind.PERSON, "Owner Test", None, False)
    return dataclasses.replace(_mention(number, datetime.timedelta(0)), sender_source=owner)


async def _ask(
    tmp_path: Path,
    hits: list[MessageInfo],
    own: MessageInfo | None = None,
    error: Exception | None = None,
) -> tuple[str, int]:
    """The answer and the number of mention pages asked. `own`: a message the owner wrote;
    `error`: what the check for the owner's messages fails with."""
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs = [BOOKS]
    fake.mentions_hits[BOOKS.chat_id] = hits
    fake.messages[BOOKS.chat_id] = hits if own is None else [own, *hits]
    if error is not None:
        fake.errors["search_messages"] = error
    answer = await call(serve(fake, tmp_path), "unanswered_mentions", limit=5)
    return answer, sum(name == "mentions_page" for name, _ in fake.calls)


@pytest.mark.parametrize("count", [301, 450])
async def test_the_answer_says_that_only_the_newest_300_were_looked_at(
    tmp_path: Path, count: int
) -> None:
    hits = [_mention(1000 - n, datetime.timedelta(minutes=n + 1)) for n in range(count)]

    answer, pages = await _ask(tmp_path, hits)

    assert answer.splitlines()[-2:] == ["295 more mentions.", errors.capped_mention_groups(1)]
    assert pages == 3  # no more than before


async def test_no_note_when_every_mention_was_looked_at(tmp_path: Path) -> None:
    hits = [_mention(1000 - n, datetime.timedelta(minutes=n + 1)) for n in range(250)]

    answer, _ = await _ask(tmp_path, hits)

    assert answer.splitlines()[-1] == "245 more mentions."


async def test_no_note_when_the_period_ends_the_paging(tmp_path: Path) -> None:
    fresh = [_mention(1000 - n, datetime.timedelta(minutes=n + 1)) for n in range(250)]
    old = [_mention(700 - n, datetime.timedelta(days=30, minutes=n)) for n in range(200)]

    answer, pages = await _ask(tmp_path, fresh + old)

    assert answer.splitlines()[-1] == "245 more mentions."
    assert pages == 3


async def test_the_note_is_given_also_when_nothing_is_listed(tmp_path: Path) -> None:
    hits = [_mention(1000 - n, datetime.timedelta(minutes=n + 1), service=True) for n in range(450)]

    answer, _ = await _ask(tmp_path, hits)

    assert answer == f"{errors.NO_MENTIONS_CHECKED}\n{errors.capped_mention_groups(1)}"


async def test_the_count_of_the_first_page_decides_the_note(tmp_path: Path) -> None:
    """Telegram may count only the matches from the start of the page asked for; then only the
    count of the first page is the count of all matches."""
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs = [BOOKS]
    fake.mentions_hits[BOOKS.chat_id] = _hits(450)
    fake.messages[BOOKS.chat_id] = _hits(450)
    page_of = fake.mentions_page

    async def counted_from_the_page(chat: access.Readable, **asked: Any) -> MentionsPage:
        page = await page_of(chat, **asked)
        offset = asked["offset_id"]
        left = sum(1 for hit in _hits(450) if not offset or hit.id < offset)
        return dataclasses.replace(page, total=left)

    fake.mentions_page = counted_from_the_page  # type: ignore[method-assign]

    answer = await call(serve(fake, tmp_path), "unanswered_mentions", limit=5)

    assert answer.splitlines()[-1] == errors.capped_mention_groups(1)


async def test_no_note_when_there_are_exactly_300(tmp_path: Path) -> None:
    answer, pages = await _ask(tmp_path, _hits(300))

    assert answer.splitlines()[-1] == "295 more mentions."
    assert pages == 3


@pytest.mark.parametrize("total", [0, 120, 299])
async def test_a_count_lower_than_what_was_read_gives_the_note(tmp_path: Path, total: int) -> None:
    """Three full pages with a count below them: the count is wrong, so more may exist."""
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs = [BOOKS]
    fake.mentions_hits[BOOKS.chat_id] = _hits(450)
    fake.messages[BOOKS.chat_id] = _hits(450)
    page_of = fake.mentions_page

    async def counted_too_low(chat: access.Readable, **asked: Any) -> MentionsPage:
        return dataclasses.replace(await page_of(chat, **asked), total=total)

    fake.mentions_page = counted_too_low  # type: ignore[method-assign]

    answer = await call(serve(fake, tmp_path), "unanswered_mentions", limit=5)

    assert answer.splitlines()[-2:] == ["295 more mentions.", errors.capped_mention_groups(1)]


async def test_no_note_in_a_group_where_a_mention_looked_at_is_answered(tmp_path: Path) -> None:
    answer, _ = await _ask(tmp_path, _hits(450), own=_own(900))

    assert answer.splitlines()[-1] == "95 more mentions."


async def test_all_answered_is_a_definite_answer(tmp_path: Path) -> None:
    answer, _ = await _ask(tmp_path, _hits(450), own=_own(2000))

    assert answer == errors.NO_MENTIONS_DEFAULT


async def test_a_group_whose_check_fails_is_only_in_the_not_checked_line(tmp_path: Path) -> None:
    answer, _ = await _ask(tmp_path, _hits(450), error=TgError("SomethingWrong"))

    assert answer == f"{errors.NO_MENTIONS_CHECKED}\n{errors.could_not_check(1)}"


@pytest.mark.parametrize("count", [99, 300, 450])
async def test_the_reader_gives_the_total_that_telegram_counts(count: int) -> None:
    exclude("")
    chat = group()
    history = [text_message(n, chat) for n in range(count, 0, -1)]
    reader = TelethonReader(Telegram([chat], {-10: history}).client)
    info = ChatInfo(-10, ChatKind.GROUP, "Family Test", None, False)
    reader._peers[-10] = types.InputPeerChat(10)  # type: ignore[attr-defined]

    page = await reader.mentions_page(
        access.Access(access.parse("")).check(info),
        min_date=None,
        offset_id=0,
        limit=100,
        owner_id=100,
        owner_username=None,
    )

    assert page.total == count


async def test_the_note_stays_when_the_mentions_are_all_in_an_excluded_topic(
    tmp_path: Path,
) -> None:
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs = [GARDEN]
    hits = [dataclasses.replace(hit, topic_id=PLANTS) for hit in _hits(450)]
    fake.mentions_hits[GARDEN.chat_id] = hits
    server = serve(fake, tmp_path, f"topic: {GARDEN.chat_id} {PLANTS} Plants\n")

    answer = await call(server, "unanswered_mentions", limit=5)

    assert answer == f"{errors.NO_MENTIONS_CHECKED}\n{errors.capped_mention_groups(1)}"
    assert "Plants" not in answer


def test_the_readme_says_that_an_excluded_topic_counts_toward_the_300() -> None:
    text = readme_words()

    assert "The 300 are counted before excluded topics are left out" in text


def test_the_readme_gives_the_order_of_the_closing_lines() -> None:
    text = readme_words()

    assert "The closing lines come in this order" in text
    assert "when more mentions match, the line before it is" not in text
