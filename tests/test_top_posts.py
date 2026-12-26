"""Spec 061, AC-15: `read_period` with `most_viewed`. Simulated Telegram, synthetic names."""

import datetime
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeTelegram
from link_world import answer
from pinned_world import serve

from tg_reader import errors, secrets_store
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    ChecklistInfo,
    ChecklistItem,
    EventInfo,
    EventKind,
    Link,
    MessageInfo,
)

NOW = datetime.datetime.now(datetime.UTC)
CHANNEL = ChatInfo(-1001234567890, ChatKind.CHANNEL, "City News Test", "city_news_test", False)
GROUP = ChatInfo(-1001234567891, ChatKind.SUPERGROUP, "Book Circle Test", None, False)


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))


def _post(number: int, views: int | None, body: str = "", **extra: Any) -> MessageInfo:
    at = NOW - datetime.timedelta(hours=5000 - number)
    return MessageInfo(
        number, at, "City News Test", None, body or f"post {number}", views=views, **extra
    )


def _scene(*posts: MessageInfo) -> FakeTelegram:
    fake = FakeTelegram()
    fake.dialogs = [CHANNEL, GROUP]
    fake.messages[CHANNEL.chat_id] = sorted(posts, key=lambda m: m.id, reverse=True)
    return fake


def _seven() -> FakeTelegram:
    event = EventInfo(EventKind.PIN)
    return _scene(
        _post(4001, 10),
        _post(4002, 500),
        _post(4003, 500),
        _post(4004, 20),
        # One album of three: shown by the item with text.
        _post(4005, 900, " ", album=7, media_label="[photo]"),
        _post(4006, 900, "the album words", album=7, media_label="[photo]"),
        _post(4007, 900, " ", album=7, media_label="[photo]"),
        _post(4008, 5),
        _post(4009, None),  # no view count
        _post(4010, 9999, event=event, service=True),
    )


async def _ask(tmp_path: Path, fake: FakeTelegram, **arguments: Any) -> tuple[bool, str]:
    server = serve(fake, tmp_path)
    return await answer(server, "read_period", {"chat": CHANNEL.chat_id, **arguments})


def _numbers(text: str) -> list[int]:
    return [int(line[1:].split()[0]) for line in text.split("\n") if line.startswith("#")]


async def test_the_three_most_viewed_in_order(tmp_path: Path) -> None:
    fake = _seven()
    # The default period is 7 days; the posts are 990 hours old.
    failed, text = await _ask(tmp_path, fake, days=366, most_viewed=3)
    assert not failed, text
    assert _numbers(text) == [4006, 4003, 4002]
    assert "3 most viewed of 6 posts" in text and "views: 900" in text
    assert "the album words" in text
    names = {name for name, _ in fake.calls}
    assert names <= {
        "connect", "get_me", "list_dialogs", "list_folders", "notify_defaults",
        "group_successors", "first_in_period", "messages_after", "disconnect",
    }  # fmt: skip
    assert "messages_after" in names


async def test_an_album_without_text_is_shown_by_its_first_item(tmp_path: Path) -> None:
    fake = _scene(
        _post(4001, 3, " ", album=8, media_label="[photo]"),
        _post(4002, 3, " ", album=8, media_label="[photo]"),
    )
    failed, text = await _ask(tmp_path, fake, days=366, most_viewed=5)
    assert not failed and _numbers(text) == [4001] and "1 most viewed of 1 post" in text


async def test_each_post_is_cut_at_500_characters(tmp_path: Path) -> None:
    fake = _scene(_post(4001, 3, "a" * 700))
    _, text = await _ask(tmp_path, fake, days=366, most_viewed=1)
    assert "a" * 500 + "… [shortened]" in text and "a" * 501 not in text


async def test_more_than_3000_messages_says_how_to_ask_for_the_rest(tmp_path: Path) -> None:
    posts = [_post(n, n) for n in range(1, 3101)]
    fake = _scene(*posts)
    failed, text = await _ask(tmp_path, fake, days=366, most_viewed=2)
    assert not failed, text
    assert _numbers(text) == [3000, 2999]
    last = posts[2999].date.astimezone()
    assert f"The first 3,000 messages were compared, up to {last:%Y-%m-%d %H:%M}." in text
    assert "There may be more" in text and "Only the first" not in text
    assert 'Use since "' in text and '" and until "' in text
    assert len([1 for name, _ in fake.calls if name == "messages_after"]) == 30


@pytest.mark.parametrize(
    ("arguments", "text"),
    [
        ({"most_viewed": 0}, "Ask for between 1 and 20 posts."),
        ({"most_viewed": 21}, "Ask for between 1 and 20 posts."),
        ({"most_viewed": 2.5}, "Ask for between 1 and 20 posts."),
        (
            {"most_viewed": 3, "after_message": 5},
            "Give either most_viewed or after_message, not both.",
        ),
        ({"most_viewed": 3, "days": 0}, errors.ASK_DAYS),
    ],
)
async def test_refusals_before_any_connection(
    tmp_path: Path, arguments: dict[str, Any], text: str
) -> None:
    fake = _seven()
    assert await _ask(tmp_path, fake, **arguments) == (True, text)
    assert fake.calls == []


async def test_a_chat_that_is_not_a_channel_is_refused(tmp_path: Path) -> None:
    server = serve(_seven(), tmp_path)
    arguments = {"chat": GROUP.chat_id, "most_viewed": 3}
    result = await answer(server, "read_period", arguments)
    assert result == (True, "Only posts of a channel have view counts.")


async def test_an_excluded_channel_is_refused_as_without_the_input(tmp_path: Path) -> None:
    server = serve(_seven(), tmp_path, f"{CHANNEL.chat_id}\n")
    plain = await answer(server, "read_period", {"chat": CHANNEL.chat_id})
    top = await answer(server, "read_period", {"chat": CHANNEL.chat_id, "most_viewed": 3})
    assert plain[0] and top == plain


async def test_a_period_without_posts(tmp_path: Path) -> None:
    failed, text = await _ask(tmp_path, _scene(), most_viewed=3)
    assert not failed and text == errors.NO_MESSAGES_IN_PERIOD
    failed, text = await _ask(tmp_path, _scene(_post(4001, None)), days=366, most_viewed=3)
    assert not failed and text == errors.NO_VIEWED_POSTS


async def test_without_the_input_read_period_is_as_before(tmp_path: Path) -> None:
    _, text = await _ask(tmp_path, _seven(), days=366)
    assert _numbers(text)[:3] == [4001, 4002, 4003]


def _link_heavy(number: int) -> MessageInfo:
    links = tuple(
        Link(f"https://example.org/{number}/{n}/" + "p" * 200, f"word {n}", True) for n in range(30)
    )
    return _post(number, number, "a" * 400, links=links)


def _checklist_post(number: int) -> MessageInfo:
    items = tuple(ChecklistItem(n, "b" * 200, False) for n in range(1, 31))
    checklist = ChecklistInfo(items)
    return _post(number, number, " ", media_label="[checklist: Plan]", checklist=checklist)


@pytest.mark.parametrize("make", [_link_heavy, _checklist_post], ids=["links", "checklists"])
async def test_posts_that_do_not_fit_are_named(tmp_path: Path, make: Any) -> None:
    fake = _scene(*[make(n) for n in range(1, 3101)])
    failed, text = await _ask(tmp_path, fake, days=366, most_viewed=20)
    assert not failed, text
    shown = len(_numbers(text))
    assert 0 < shown < 20
    assert f": the {shown} most viewed of 3000 posts" in text
    assert errors.posts_not_shown(shown, 20) in text
    assert "There may be more" in text  # the line about the 3,000 messages is there too
    assert len(text) <= 40_000


async def test_all_that_fit_have_no_line_about_the_rest(tmp_path: Path) -> None:
    _, text = await _ask(tmp_path, _seven(), days=366, most_viewed=3)
    assert "fit in this answer" not in text


async def test_exactly_3000_messages_claim_no_more_than_is_known(tmp_path: Path) -> None:
    fake = _scene(*[_post(n, n) for n in range(1, 3001)])
    _, text = await _ask(tmp_path, fake, days=366, most_viewed=1)
    assert "There may be more" in text and "Only the first" not in text


async def test_messages_after_the_period_only_is_an_empty_period(tmp_path: Path) -> None:
    fake = _scene(_post(4999, 10))  # one hour old
    since = (NOW - datetime.timedelta(days=30)).date().isoformat()
    until = (NOW - datetime.timedelta(days=20)).date().isoformat()
    failed, text = await _ask(tmp_path, fake, since=since, until=until, most_viewed=3)
    assert not failed and text == errors.NO_MESSAGES_IN_PERIOD
