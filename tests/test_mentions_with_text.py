"""Acceptance tests of spec 058 for `unanswered_mentions` with `with_text`: the words under
each mention, with the same requests, order and limits as without them.

@spec: 058-waiting-with-words
"""

from pathlib import Path

import pytest
from default_access_world import lists
from fakes import FakeTopic, unread_chat
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture
from test_unanswered_mentions_acceptance import (
    ANNA,
    CLARA,
    FAMILY,
    NOW,
    WORK,
    World,
    ago,
    answer,
    mention,
    reply,
    signed_in,  # noqa: F401 - autouse fixture
)

from tg_reader.formatting import MAX_ANSWER
from tg_reader.telegram.models import ChatKind, Link, ReactionCountFacts


async def test_the_text_stands_under_each_mention_word_for_word() -> None:
    world = World(FAMILY, ANNA)
    first = mention(
        30,
        ago(hours=1),
        ANNA,
        text="who brings\nthe cake?",
        link="https://t.me/c/501/30",
        reactions=(ReactionCountFacts("e:👍", 2),),
    )
    world.mention(FAMILY, first)
    world.mention(FAMILY, reply(20, ago(hours=3), ANNA, text="", media_label="[photo]"))
    plain = await answer(world)
    with_text = await answer(world, with_text=True)
    head, newer, older = plain.splitlines()
    assert with_text.splitlines() == [
        head,
        newer,
        "  who brings",
        "  the cake?",
        "reactions: 👍 2",
        "https://t.me/c/501/30",
        older,
        "reply to 1",
        "  [photo]",
        "no link",
    ]


async def test_the_requests_are_the_same_and_the_default_is_no_text() -> None:
    world = World(FAMILY, ANNA)
    world.mention(FAMILY, mention(30, ago(hours=1), ANNA, text="who brings the cake?"))
    plain = await answer(world)
    calls = list(world.fake.calls)
    world.fake.calls.clear()
    assert await answer(world, with_text=False) == plain
    world.fake.calls.clear()
    text = await answer(world, with_text=True)
    assert [name for name, _ in world.fake.calls] == [name for name, _ in calls]
    assert "cake" not in plain
    assert "cake" in text


async def test_a_long_text_is_cut_at_500() -> None:
    world = World(FAMILY, ANNA)
    world.mention(FAMILY, mention(30, ago(hours=1), ANNA, text="a" * 501))
    text = await answer(world, with_text=True)
    assert "\n  " + "a" * 500 + "… [shortened]\n" in text


async def test_the_topic_is_named_once() -> None:
    world = World(WORK, ANNA)
    world.fake.topics[WORK.chat_id] = {1: FakeTopic("General"), 2: FakeTopic("Budget")}
    world.mention(WORK, mention(30, ago(hours=1), ANNA, topic_id=2, text="the plan"))
    text = await answer(world, with_text=True)
    assert text.count("Budget") == 1
    assert text.splitlines()[2:] == ["  the plan", "no link"]


async def test_a_full_answer_counts_the_rest() -> None:
    world = World(FAMILY, ANNA)
    for n in range(1, 51):
        world.mention(FAMILY, mention(n, ago(hours=60 - n), ANNA, text=f"{n} " + "x\n" * 249))
    text = await answer(world, limit=50, with_text=True)
    shown = sum(line.startswith("-501  ") for line in text.splitlines())
    assert len(text) <= MAX_ANSWER
    assert shown < 50
    assert text.splitlines()[-1] == f"{50 - shown} more mentions."
    assert text.splitlines()[-2] == "no link"  # the last mention is whole


# --- Privacy (AC-15) ------------------------------------------------------------------------------


async def test_a_mention_in_an_excluded_topic_or_group_stays_out(tmp_path: Path) -> None:
    world = World(WORK, FAMILY, ANNA)
    world.fake.topics[WORK.chat_id] = {1: FakeTopic("General"), 2: FakeTopic("Budget")}
    world.mention(WORK, mention(30, ago(hours=1), ANNA, topic_id=2, text="secret plan"))
    world.mention(FAMILY, mention(31, ago(hours=1), ANNA, text="secret cake"))
    path = lists(tmp_path, excluded=f"topic: {WORK.chat_id} 2 Budget\n{FAMILY.chat_id}\n")
    text = await answer(world, path, with_text=True)
    assert text == "No unanswered mentions in the last 7 days."


@pytest.mark.parametrize("excluded", [False, True])
async def test_hidden_names_and_links_are_hidden_in_the_text(
    tmp_path: Path, excluded: bool
) -> None:
    clara = unread_chat(CLARA.chat_id, ChatKind.PERSON, "Clara Test", last=NOW)
    secret = unread_chat(-900, ChatKind.GROUP, "Secret Group", username="secret_group", last=NOW)
    world = World(FAMILY, clara, secret)
    link = Link("https://t.me/secret_group/5", "the list", hidden=True)
    hit = mention(
        30,
        ago(hours=1),
        CLARA,
        text="see the list",
        forward="forwarded from Secret Group",
        forward_source=secret,
        links=(link,),
    )
    world.mention(FAMILY, hit)
    path = lists(tmp_path, excluded=f"{CLARA.chat_id}\n-900\n" if excluded else None)
    text = await answer(world, path, with_text=True)
    assert "see the list" in text
    for name in ("Clara Test", "Secret Group", "secret_group"):
        assert (name in text) is not excluded
    assert ("a hidden chat" in text) is excluded
