"""The canary test: hidden chats and an excluded topic, put in every field and link form the
fake Telegram can carry (`recurring_world.py`), reach no tool's answer, error text or call log
line.

The tools come from the server itself: a new tool without a row in `CASES` fails. Every row that
can show the data is also run with an empty exclusion list, where the canaries must appear; so a
row cannot pass because its call reaches nothing.
"""

import datetime
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from recurring_world import (
    ANNA,
    CLUB,
    EXCLUDED,
    FORUM,
    H_CHANNEL,
    H_GROUP,
    H_PERSON,
    HIDDEN,
    HIDDEN_TOPIC_MESSAGE,
    NEWS,
    NOW,
    OWN,
    OWN_SMALL,
    SAVED,
    SMALL,
    TOPIC,
    answer_of,
    build_fake,
    found_canaries,
    log_text,
    make_server,
    without_echo,
)

RECENT = (NOW - datetime.timedelta(days=30)).date().isoformat()


@dataclass(frozen=True)
class Case:
    args: dict[str, Any] = field(default_factory=dict)
    shows: bool = True  # the canaries appear when nothing is excluded


def messages(chat: Any, *offsets: int) -> list[int]:
    base = {ANNA: 100, CLUB: 200, NEWS: 300, FORUM: 400}[chat]
    return [base + n for n in offsets]


def c(shows: bool = True, /, **args: Any) -> Case:
    return Case(args, shows)


def _each_chat(**extra: Any) -> list[Case]:
    return [c(chat=chat.chat_id, **extra) for chat in (ANNA, CLUB, NEWS, FORUM)]


CASES: dict[str, list[Case]] = {
    "find_chats": [c(text="Person"), c(text="a")],
    "chat_info": [c(chat=CLUB.chat_id), c(chat=NEWS.chat_id)],
    "person_info": [c(chat=ANNA.chat_id)],
    "search_public_chats": [c(words="open"), c(similar_to=NEWS.chat_id)],
    "scheduled_messages": [c(chat=ANNA.chat_id), c()],
    "list_chats": [c(limit=50, draft_text=True), c(only_drafts=True)],
    "chats_in_period": [
        c(since=RECENT),
        c(since=RECENT, chat_type="groups"),
        c(since=RECENT, chat_type="channels"),
    ],
    "read_messages": [
        *_each_chat(limit=100),
        c(chat=SAVED.chat_id, limit=100),
        c(chat=CLUB.chat_id, pinned_only=True),
        c(chat=FORUM.chat_id, pinned_only=True),
    ],
    "read_around": [
        c(chat=CLUB.chat_id, message=208, messages_before=25, messages_after=25),
        c(chat=FORUM.chat_id, message=408, messages_before=25, messages_after=25),
    ],
    "read_replies": [c(chat=CLUB.chat_id, message=201), c(chat=FORUM.chat_id, message=401)],
    "search_chat": [
        *_each_chat(words="meet", limit=50),
        c(chat=CLUB.chat_id, words="meet", messages_before=5, messages_after=5),
    ],
    "search_all_chats": [
        c(words="meet", limit=50),
        c(words="meet", limit=50, messages_before=3, messages_after=3),
        c(words="meet", folder="Family", limit=50),
    ],
    "search_in_files": _each_chat(words="meet"),
    "search_public_posts": [c(hashtag="#word", limit=50)],
    "unread_chats": [
        c(per_chat=10, limit=50, include_muted=True),
        c(folder="Family", per_chat=5),
    ],
    "unanswered_chats": [c()],
    "sent_chats": [c(False)],  # no chat of the world has the owner's message last
    "saved_tags": [c(False)],  # tag names are the owner's own
    "saved_by_tag": [c(tag="⭐", limit=50)],
    "chat_folders": [c(False)],
    "folder_chats": [c(folder="Family", limit=50)],
    "folder_digest": [c(folder="Family", per_chat=10, since_hours=700)],
    "my_messages": [c(since_hours=700)],
    "attachment_text": [c(chat=CLUB.chat_id, messages=messages(CLUB, 21))],
    "view_picture": [c(chat=CLUB.chat_id, messages=messages(CLUB, 23))],
    "voice_text": [c(chat=CLUB.chat_id, messages=messages(CLUB, 22))],
    "search_in_voice": _each_chat(words="spoken"),
    "voice_model_download": [c(False)],  # reads nothing from Telegram
    "voice_model_status": [c(False)],  # reads nothing from Telegram
    "list_topics": [c(chat=FORUM.chat_id, draft_text=True, limit=100)],
    "people_counts": [c(chat=CLUB.chat_id), c(chat=FORUM.chat_id)],
    "read_period": [c(chat=chat.chat_id, days=30) for chat in (ANNA, CLUB, FORUM)],
    "poll_voters": [c(chat=CLUB.chat_id, message=OWN)],
    "new_reactions": [c(), c(chat=CLUB.chat_id)],
    "message_reactions": [
        c(chat=CLUB.chat_id, message=OWN),
        c(chat=SMALL.chat_id, message=OWN_SMALL, seen_by=True),
    ],
    "waiting_chats": [c(per_chat=5, limit=30)],
    "unanswered_mentions": [c(limit=50, with_text=True), c(chat=FORUM.chat_id, with_text=True)],
    "morning_digest": [c(since_hours=100, for_duet=True)],
    "status": [c(False)],
}


async def test_every_tool_of_the_server_has_a_canary_row(tmp_path: Path) -> None:
    tools = await make_server(build_fake(), tmp_path / "none.txt").list_tools()
    assert {t.name for t in tools} == set(CASES), "a new tool needs a canary row in CASES"


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_the_canaries_reach_no_answer_and_no_log_line(tmp_path: Path, tool: str) -> None:
    for number, case in enumerate(CASES[tool]):
        folder = tmp_path / str(number)
        _, text = await answer_of(folder / "hidden", tool, case.args, excluded=EXCLUDED)
        found = found_canaries(without_echo(text, case.args))
        assert not found, f"{case.args}: {found}\n{text}"
        if case.shows:
            failed, text = await answer_of(folder / "open", tool, case.args, excluded="")
            shown = found_canaries(without_echo(text, case.args))
            assert not failed and shown, f"{case.args}: the row reaches no canary\n{text}"
    _assert_clean_log()


def _assert_clean_log() -> None:
    """A line holds a time, the tool, a chat number, a count and an outcome."""
    logged = log_text()
    assert "zq" not in logged.casefold(), logged
    numbers = [str(chat.chat_id) for chat in HIDDEN]
    assert not [x for x in numbers if x in logged], logged


def _direct(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Calls that name a hidden chat or the excluded topic in every input that takes one. Each
    is valid otherwise: with nothing excluded it works, or the chat is of the wrong kind."""
    inputs = schema.get("properties", {})
    others: dict[str, Any] = {"tag": "⭐", "folder": "Family", "since": RECENT}
    base = {k: v for k, v in others.items() if k in schema.get("required", [])}
    given: dict[str, Any] = {"words": "meet", "message": 1, "messages": [1]}
    base |= {k: v for k, v in given.items() if k in inputs}
    # A link into the excluded topic names a message of that topic.
    in_topic: dict[str, Any] = {
        "message": HIDDEN_TOPIC_MESSAGE,
        "messages": [HIDDEN_TOPIC_MESSAGE],
    }
    in_topic = {k: v for k, v in in_topic.items() if k in inputs}
    calls: list[dict[str, Any]] = []
    handles: list[Any] = []
    for chat in HIDDEN:
        handles += [chat.chat_id, f"@{chat.username}"]
    names = handles + [f"https://t.me/{chat.username}/1" for chat in HIDDEN]
    names += [f"https://t.me/c/{str(chat.chat_id).removeprefix('-100')}/1" for chat in HIDDEN[1:]]
    if "chat" in inputs:
        calls += [{**base, "chat": name} for name in names]
        calls += [
            {**base, **in_topic, "chat": link}
            for link in (
                f"https://t.me/open_forum/{TOPIC}/{HIDDEN_TOPIC_MESSAGE}",
                f"https://t.me/c/1111000003/{TOPIC}/{HIDDEN_TOPIC_MESSAGE}",
            )
        ]
        if "topic" in inputs:
            calls += [{**base, "chat": FORUM.chat_id, "topic": TOPIC}]
            calls += [{**base, "chat": FORUM.chat_id, "topic": "Zqtopic"}]
        if "sender" in inputs:
            senders = (H_PERSON.chat_id, f"@{H_PERSON.username}", f"@{H_CHANNEL.username}")
            calls += [{**base, "chat": CLUB.chat_id, "sender": s} for s in senders]
    elif "sender" in inputs:  # a sender is a number or an @name, never a link
        calls += [{**base, "sender": name} for name in handles]
    if "chats" in inputs:  # accepted only with `per_chat` above 0
        extra = {"per_chat": 3} if "per_chat" in inputs else {}
        calls += [
            {**base, **extra, "chats": [chat.chat_id]} for chat in (H_PERSON, H_CHANNEL, H_GROUP)
        ]
    if "similar_to" in inputs:
        calls += [{"similar_to": name} for name in names]
    if "text" in inputs:
        calls += [{"text": name} for name in ("zqcanary", f"@{H_PERSON.username}", "Zqtopic")]
    return calls


# The refusals that come from the kind of the named chat, not from the input or the exclusions.
WRONG_KIND = (
    "is for groups and channels only",
    "is for persons only",
    "exist for channels only",
    "This chat has no topics",
    "The sender must be a person or a bot",
)


def _wrong_kind(tool: str, args: dict[str, Any], text: str) -> bool:
    # `unanswered_mentions` takes a group only: a person or a channel is "not found".
    not_a_group = any(
        str(chat.chat_id).removeprefix("-100") in str(args) or str(chat.username) in str(args)
        for chat in (H_PERSON, H_CHANNEL)
    )
    if tool == "unanswered_mentions" and not_a_group and "Chat not found" in text:
        return True
    return any(reason in text for reason in WRONG_KIND)


async def test_naming_a_hidden_chat_directly_says_nothing_about_it(tmp_path: Path) -> None:
    server = make_server(build_fake(), tmp_path / "none.txt")
    tools = await server.list_tools()
    calls = [(tool.name, args) for tool in tools for args in _direct(tool.input_schema)]
    for index, (tool, args) in enumerate(calls):
        failed, text = await answer_of(tmp_path / f"open-{index}", tool, args, excluded="")
        assert not failed or _wrong_kind(tool, args, text), (
            f"{tool} {args}: refused with nothing excluded\n{text}"
        )
    before = log_text()  # the calls above may name everything: nothing was excluded
    for index, (tool, args) in enumerate(calls):
        _, text = await answer_of(tmp_path / f"hidden-{index}", tool, args, excluded=EXCLUDED)
        # A refusal may repeat what Claude gave (a number, a name, a link), nothing more.
        rest = without_echo(text, args)
        for number in re.findall(r"[0-9]{4,}", " ".join(map(str, args.values()))):
            rest = rest.replace(number, "")
        for chat in HIDDEN:  # a link's @name comes back as "@name"
            if any(str(chat.username) in str(v) for v in args.values()):
                rest = rest.replace(f"@{chat.username}", "")
        for value in [v for v in args.values() if isinstance(v, list)]:
            rest = rest.replace(str(value[0]), "")
        assert not found_canaries(rest), f"{tool} {args}\n{text}"
    # Spec 020: a refused call logs the number of the chat that Claude
    # asked for, so the owner sees attempts. No name, and no number with a result.
    logged = log_text().removeprefix(before)
    assert logged
    assert "zq" not in logged.casefold(), logged
    numbers = [str(chat.chat_id) for chat in HIDDEN]
    for line in logged.splitlines():
        if any(number in line for number in numbers):
            assert line.endswith("| 0 | refused"), line
