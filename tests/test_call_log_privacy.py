"""No planted text reaches the call log or the technical log (spec 020, functional 2.1).

@spec: 020-local-call-log
"""

import datetime
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from call_log_world import (
    ANNA,
    BORIS,
    GROUP,
    NEW_Y,
    SECRET,
    call,
    line,
    logged_server,
    msg,
    read_log,
    scene,
)
from fakes import FAKE_USER_ID, unread_chat

from tg_reader.access import FolderRule
from tg_reader.call_log import LINE_PATTERN
from tg_reader.telegram.models import (
    ChatInfo,
    ChatKind,
    ChecklistInfo,
    ChecklistItem,
    DraftInfo,
    EventInfo,
    EventKind,
    GlobalPage,
    Hit,
    PostHit,
    PostsPage,
)

PLANTED = (
    "zebracanary",  # a word in messages and searches
    "plantedtag",  # a hashtag
    "Walter Hidden",  # a sender's name
    "walter_hidden",  # a sender's @name
    "boris_test",
    "Boris Test",
    "2019-03-04",  # a period
    "Client Project X",
    "Secret Group 5",
    "New Client Y",
    "Anna Test",
    "test_channel",
    "t.me",  # spec 061: a link is never written
)


async def run_every_action(server: object, fake: object) -> None:
    calls: list[tuple[str, dict[str, object]]] = [
        ("find_chats", {"text": "Client Project X"}),
        ("find_chats", {"text": "zebracanary"}),
        ("read_messages", {"chat": GROUP.chat_id, "since": "2019-03-04"}),
        ("read_messages", {"chat": "@test_channel"}),
        ("read_messages", {"chat": "https://t.me/test_channel/5"}),  # spec 061
        ("read_around", {"chat": "https://t.me/+plantedtag"}),  # spec 061, refused
        ("read_period", {"chat": "@test_channel", "most_viewed": 3}),  # spec 061
        ("read_messages", {"chat": SECRET.chat_id}),  # excluded
        ("read_messages", {"chat": NEW_Y.chat_id}),  # closed
        (
            "search_chat",
            {
                "chat": GROUP.chat_id,
                "words": "zebracanary",
                "sender": "@boris_test",
                "since": "2019-03-04",
            },
        ),
        (
            "search_chat",
            {"chat": GROUP.chat_id, "words": "zebracanary", "sender": "@walter_hidden"},
        ),
        (
            "search_all_chats",
            {"words": "zebracanary", "sender": "@boris_test", "before": "2019-03-04"},
        ),
        ("search_public_posts", {"hashtag": "plantedtag"}),
        ("search_public_posts", {"words": "zebracanary"}),  # spec 065
        ("search_public_posts", {"words": "zebracanary", "next_part": "zebracanary"}),
        ("unread_chats", {"since": "2019-03-04"}),
        ("unanswered_chats", {"since": "2019-03-04"}),
        ("unanswered_chats", {}),
        ("read_around", {"chat": GROUP.chat_id, "message": 12}),
        ("read_replies", {"chat": GROUP.chat_id, "message": 20}),
        ("unanswered_mentions", {}),  # changed on purpose by spec 031
        ("unanswered_mentions", {"chat": GROUP.chat_id, "limit": 51}),  # spec 031
        ("folder_digest", {"folder": "Family", "since": "2019-03-04"}),  # spec 034
    ]
    for tool, args in calls:
        await call(server, tool, **args)  # type: ignore[arg-type]


async def test_log_holds_no_planted_text(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    fake = scene()
    when = msg(1, "x").date
    fake.messages[GROUP.chat_id] = [
        msg(
            n,
            f"zebracanary #plantedtag {n}",
            ANNA if n % 2 else BORIS,
            reply_to=20 if n in (21, 22) else None,
        )
        for n in range(25, 0, -1)
    ]
    # Spec 061: a checklist and an event of it are read like any message; no text is logged.
    checklist = ChecklistInfo((ChecklistItem(1, "zebracanary", True),))
    added = EventInfo(EventKind.CHECKLIST_ADDED, added=((2, "zebracanary"),))
    fake.messages[GROUP.chat_id][:0] = [
        replace(msg(27, "", ANNA), event=added, service=True),
        replace(msg(26, "", ANNA), media_label="[checklist: plantedtag]", checklist=checklist),
    ]
    fake.global_pages[None] = GlobalPage(
        (Hit(GROUP.chat_id, when, fake.messages[GROUP.chat_id][0]),), None, True
    )
    fake.posts_pages[None] = PostsPage(
        (PostHit(fake.public["test_channel"], when, msg(9, "zebracanary #plantedtag")),), None, True
    )
    fake.dialogs.append(
        unread_chat(-77, ChatKind.GROUP, "Client Project X Two", count=3, last=when)
    )
    fake.dialogs.append(
        unread_chat(-88, ChatKind.PERSON, "Walter Hidden", count=1, last=when, last_out=False)
    )
    fake.senders["walter_hidden"] = ANNA.__class__(
        99, ChatKind.PERSON, "Walter Hidden", "walter_hidden", False
    )
    fake.folders = [FolderRule("Family", frozenset({GROUP.chat_id, ANNA.chat_id}))]  # spec 034
    caplog.set_level(logging.DEBUG)
    server, folder = logged_server(
        fake, tmp_path, excluded=f"{SECRET.chat_id}\n", opened="mode: review\n"
    )
    await call(server, "read_messages", chat=ANNA.chat_id)  # seeds the record
    fake.add_chat(NEW_Y)
    await run_every_action(server, fake)

    lines = read_log(folder)
    assert len(lines) == 24  # changed on purpose by specs 034, 061 and 065 (two word searches)
    assert all(LINE_PATTERN.match(text) for text in lines), lines
    haystacks = {
        "the log file": (folder / "calls.log").read_text(encoding="utf-8"),
        "the technical log": "\n".join(r.getMessage() for r in caplog.records),
    }
    leaked = [
        (place, word) for place, text in haystacks.items() for word in PLANTED if word in text
    ]
    assert leaked == []


async def test_sent_chats_log_line_has_no_names(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Spec 022: no period word, chat name, chat number, time or read state reaches a log."""
    when = msg(1, "x").date
    fake = scene()
    for number, name, read in (
        (7771, "Sent Canary Person", 90),
        (7772, "Other Canary Person", 100),
    ):
        fake.dialogs.append(
            unread_chat(
                number,
                ChatKind.PERSON,
                name,
                last=when,
                last_out=True,
                last_id=100,
                outbox_read_max=read,
            )
        )
    caplog.set_level(logging.DEBUG)
    server, folder = logged_server(fake, tmp_path)
    await call(server, "sent_chats")
    await call(server, "sent_chats", since="canaryperiodword")  # refused
    assert read_log(folder) == [
        "2026-12-18 14:03:22 | sent_chats | - | 2 | ok",
        "2026-12-18 14:03:22 | sent_chats | - | 0 | refused",
    ]
    haystacks = (folder / "calls.log").read_text(encoding="utf-8") + "\n".join(
        r.getMessage() for r in caplog.records
    )
    planted = ("canaryperiodword", "Canary Person", "7771", "7772", "not read yet", "read 2026")
    assert [word for word in planted if word in haystacks] == []


def file_texts(folder: Path) -> list[str]:
    return [p.read_bytes().decode("utf-8") for p in folder.rglob("*") if p.is_file()]


async def test_the_words_of_waiting_messages_reach_no_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Spec 058, AC-16: with `per_chat` and `with_text` the log holds the tool, the number of
    shown messages and the outcome, and no file and no log line holds a text or a name."""
    recent = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    fake = scene()
    fake.dialogs.append(
        unread_chat(7771, ChatKind.PERSON, "Waiting Canary", last=recent, last_out=False)
    )
    person = ChatInfo(7771, ChatKind.PERSON, "Waiting Canary", None, False)
    fake.messages[7771] = [
        msg(3, "canaryword three", person),
        msg(2, "canaryword two", person),
        msg(1, "canaryword before", BORIS, out=True),
    ]
    ping = replace(msg(30, "canaryword ping", ANNA, names_owner=True), date=recent)
    fake.mentions_hits[GROUP.chat_id] = [ping]
    caplog.set_level(logging.DEBUG)
    server, folder = logged_server(fake, tmp_path, steady_clock=True)
    shown = [
        await call(server, "waiting_chats", per_chat=2),
        await call(server, "waiting_chats", per_chat=1, chats=[7771, 8888]),
        await call(server, "unanswered_mentions", with_text=True),
    ]
    assert all("canaryword" in text for _, text in shown)
    await call(server, "waiting_chats", per_chat=11)
    stamp = "2026-12-18 14:03:22 | "
    assert read_log(folder) == [
        f"{stamp}waiting_chats | - | 2 | ok",  # not the message before the waiting ones
        f"{stamp}waiting_chats | - | 1 | ok",
        f"{stamp}unanswered_mentions | - | 1 | ok",
        f"{stamp}waiting_chats | - | 0 | refused",
    ]
    places = file_texts(tmp_path)
    places += [record.getMessage() for record in caplog.records]
    planted = ("canaryword", "Waiting Canary", "7771", "8888")
    assert [word for word in planted if any(word in place for place in places)] == []


async def test_list_chats_draft_text_log_line_has_the_count_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Spec 060, AC-15."""
    fake = scene()
    draft = DraftInfo("zebracanary", msg(1, "x").date, (), None, None, False)
    fake.dialogs = [replace(ANNA, draft=draft)]
    caplog.set_level(logging.DEBUG)
    server, folder = logged_server(fake, tmp_path)

    await call(server, "list_chats", only_drafts=True, draft_text=True)

    assert read_log(folder) == [line("list_chats", "-", 1, "ok")]
    assert "zebracanary" not in "\n".join(r.getMessage() for r in caplog.records)


async def test_my_messages_log_line_has_the_count_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Spec 059, AC-15: the tool, the number of shown messages and the outcome; no file and no
    log line holds a text or a name."""
    recent = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    fake = scene()
    fake.dialogs.append(unread_chat(7771, ChatKind.PERSON, "Promise Canary", last=recent))
    owner = ChatInfo(FAKE_USER_ID, ChatKind.PERSON, "Test User", None, False)
    fake.messages[7771] = [replace(msg(3, "canaryword three", owner), date=recent)]
    caplog.set_level(logging.DEBUG)
    server, folder = logged_server(fake, tmp_path, steady_clock=True)

    is_error, text = await call(server, "my_messages", chats=[7771, 8888])
    assert not is_error
    assert "canaryword three" in text
    await call(server, "my_messages", chat_type="canaryword")

    stamp = "2026-12-18 14:03:22 | "
    assert read_log(folder) == [
        f"{stamp}my_messages | - | 1 | ok",
        f"{stamp}my_messages | - | 0 | refused",
    ]
    places = file_texts(tmp_path)
    places += [record.getMessage() for record in caplog.records]
    planted = ("canaryword", "Promise Canary", "7771", "8888")
    assert [word for word in planted if any(word in place for place in places)] == []
