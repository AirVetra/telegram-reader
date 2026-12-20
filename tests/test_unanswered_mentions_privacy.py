"""Privacy of `unanswered_mentions` (spec 031, functional 2.4, tech spec 4.1): a closed group
is never searched, listed or counted; no message text and no planted word reaches the answer;
the call-log line holds the tool name, a dash, a count and the outcome only.

@spec: 031-group-mentions
@regression
"""

from pathlib import Path

import pytest
from call_log_world import ACTIONS, CallLog, read_log
from default_access_world import lists
from test_read_messages import text_of, utc_zone  # noqa: F401 - autouse fixture
from test_unanswered_mentions_acceptance import (
    ANNA,
    FAMILY,
    NOW,
    World,
    ago,
    answer,
    group,
    mention,
    message,
)

from tg_reader import secrets_store
from tg_reader.server import build_server

CREDS = secrets_store.Credentials(api_id=1, api_hash="h" * 32, session="s")
PLANTED = "zqcanaryword"


@pytest.fixture(autouse=True)
def signed_in() -> None:
    secrets_store.save(CREDS)


async def _no_sleep(_: float) -> None:
    return None


async def test_a_closed_group_is_never_searched_listed_or_counted(tmp_path: Path) -> None:
    closed = group(-502, "Closed Group")
    world = World(FAMILY, ANNA)
    world.mention(FAMILY, mention(20, ago(hours=1), ANNA))
    world.mention(closed, mention(21, ago(hours=1), ANNA))
    path = lists(tmp_path, opened="mode: review\n")
    # The first call seeds the record of known chats; the closed group joins after it.
    await answer(world, path)
    world.fake.add_chat(closed)
    text = await answer(world, path)
    assert "Closed Group" not in text
    searched = [args[0] for name, args in world.fake.calls if name == "mentions_page"]
    assert closed.chat_id not in searched
    assert "-501" in text and "-502" not in text


async def test_an_excluded_group_is_never_searched(tmp_path: Path) -> None:
    excluded = group(-503, "Excluded Group")
    world = World(FAMILY, excluded, ANNA)
    world.mention(FAMILY, mention(20, ago(hours=1), ANNA))
    world.mention(excluded, mention(21, ago(hours=1), ANNA))
    path = lists(tmp_path, excluded="-503\n")
    text = await answer(world, path)
    assert "Excluded Group" not in text
    searched = [args[0] for name, args in world.fake.calls if name == "mentions_page"]
    assert excluded.chat_id not in searched
    assert "Not checked" not in text  # a closed or excluded group is unknown, never counted


async def test_no_message_text_or_planted_word_reaches_the_answer() -> None:
    world = World(FAMILY, ANNA)
    world.mention(FAMILY, message(20, ago(hours=1), ANNA, text=f"hi {PLANTED} there"))
    text = await answer(world)
    assert "Anna Test" in text
    assert PLANTED not in text
    assert "hi " not in text


async def test_the_call_log_line_is_the_dash_count_and_outcome(tmp_path: Path) -> None:
    world = World(FAMILY, ANNA)
    world.mention(FAMILY, mention(20, ago(hours=1), ANNA, text=f"secret {PLANTED}"))
    folder = tmp_path / "log"
    ticks = iter(range(0, 10**6, 1000))

    def clock() -> float:
        return float(next(ticks))

    server = build_server(
        lambda _creds: world.script(),
        _no_sleep,
        lists(tmp_path),
        clock,
        call_log=CallLog(folder, lambda: NOW, actions=ACTIONS),
        now=lambda: NOW,
    )
    result = await server.call_tool("unanswered_mentions", {})
    assert not result.is_error  # type: ignore[union-attr]
    await server.call_tool("unanswered_mentions", {"limit": 0})
    fixed = f"{NOW:%Y-%m-%d %H:%M:%S}"
    assert read_log(folder) == [
        f"{fixed} | unanswered_mentions | - | 1 | ok",
        f"{fixed} | unanswered_mentions | - | 0 | refused",
    ]
    written = (folder / "calls.log").read_text(encoding="utf-8")
    assert PLANTED not in written and "Anna Test" not in written and "-501" not in written
