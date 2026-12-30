"""Spec 057: the tool `search_in_voice` through the real server, with the fake Telegram and a
scripted engine. No engine, no network; synthetic names only.

@spec: 057-search-in-voice
"""

import asyncio
import datetime
import re
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from default_access_world import CREDS, call, lists
from fakes import FakeFile, FakeTopic
from voice_scene import ANNA, Spoken, add_speech
from voice_search_world import (
    BOOKS,
    BORIS,
    FORUM,
    LOCKED,
    fetches,
    say,
    search,
    searches,
    server_of,
    world,
)

from tg_reader import call_log, errors, platforms, secrets_store, voice, voice_search
from tg_reader.errors import FloodWait, Offline, SessionEnded
from tg_reader.formatting import header
from tg_reader.telegram import reader
from tg_reader.telegram.models import Content

MADE_HERE = "Voice text was made on this computer and may contain errors."


async def test_only_the_message_with_all_words_is_shown_with_its_time(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "nothing here")
    pieces = ((30.0, "about the garden"), (60.0, "the venue deposit moves"), (65.0, "bye"))
    say(fake, engine, 2, total=65, pieces=pieces, duration=65)
    say(fake, engine, 3, "only the deposit")
    is_error, text = await search(fake, engine, tmp_path, "deposit venue")
    assert not is_error, text
    lines = text.splitlines()
    assert lines[0] == header()
    assert lines[1].startswith("#2  ")
    assert lines[1].endswith("  from Anna Test  [voice message: 1:05]")
    # The passage holds all three pieces, so the range covers them.
    assert lines[2] == "  between 0:00 and 1:05 of the recording:"
    assert "the venue deposit moves" in text
    assert "#1  " not in text and "#3  " not in text
    assert MADE_HERE in lines
    assert lines[-1] == (
        "Searched 3 voice messages and round videos (2 minutes of sound). "
        "All voice messages of this chat were looked at."
    )


async def test_the_time_range_covers_only_the_pieces_of_the_passage(tmp_path: Path) -> None:
    fake, engine = world()
    far = "word " * 100
    pieces = ((30.0, far), (60.0, f"{far} deposit {far}"), (90.0, far))
    say(fake, engine, 1, total=90, pieces=pieces, duration=90)
    _, text = await search(fake, engine, tmp_path)
    assert "  between 0:30 and 1:00 of the recording:" in text.splitlines()


async def test_a_round_video_is_found(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 4, "the deposit", speech="round", duration=12, total=12)
    _, text = await search(fake, engine, tmp_path)
    assert "[video message: 0:12]" in text and "#4  " in text


async def test_an_audio_file_is_not_listened_to(tmp_path: Path) -> None:
    """Also when a list of Telegram holds one: the reader looks at the facts again."""
    fake, engine = world()
    say(fake, engine, 4, "the deposit", speech="audio")
    message = fake.messages[ANNA.chat_id][0]
    fake.messages[ANNA.chat_id][0] = type(message)(
        message.id, message.date, message.sender_name, None, "", media_label="[voice message: 0:12]"
    )
    _, text = await search(fake, engine, tmp_path)
    assert fetches(fake) == [] and "No voice messages or round videos" in text


async def test_no_hit_is_not_proof(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "hello")
    _, text = await search(fake, engine, tmp_path, "penguin")
    assert text.splitlines()[0] == (
        'No voice message searched so far contains "penguin". '
        "Speech recognition makes mistakes, so this is not proof."
    )


async def test_the_requests_are_the_search_and_the_downloads(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    say(fake, engine, 2)
    await search(fake, engine, tmp_path)
    [page] = searches(fake)
    assert page[:3] == (ANNA.chat_id, Content.VOICE, None)  # the words are not sent
    assert fetches(fake) == [2, 1]
    assert {name for name, _ in fake.calls} <= {
        "connect", "disconnect", "get_me", "list_dialogs", "list_folders", "content_page",
        "fetch_file",
    }  # fmt: skip
    assert fake.write_requests == []


async def test_without_a_model_the_question_and_no_request(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    engine.broken = errors.VOICE_NO_MODEL
    result = await search(fake, engine, tmp_path)
    assert result == (True, errors.VOICE_NO_MODEL)
    assert searches(fake) == [] and fetches(fake) == [] and engine.sessions == 0


async def test_a_protected_chat_is_refused_before_any_search(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, chat=LOCKED)
    result = await search(fake, engine, tmp_path, chat=LOCKED)
    assert result == (
        True,
        "Saving is switched off in this chat, so its voice messages are not read.",
    )
    assert searches(fake) == [] and fetches(fake) == []


async def test_an_excluded_chat_gets_todays_text_and_no_request(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, chat=BOOKS)
    is_error, text = await search(fake, engine, tmp_path, chat=BOOKS, excluded=f"{BOOKS.chat_id}\n")
    assert is_error and "excluded by the owner" in text
    assert searches(fake) == [] and fetches(fake) == []


async def test_a_closed_chat_gets_todays_text_and_no_request(tmp_path: Path) -> None:
    fake, engine = world()
    path = lists(tmp_path, opened="mode: review\n")
    server = server_of(fake, engine, path)
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds the record
    engine.clock.now += 1000  # past the chat-list cache
    late = type(BOOKS)(-1001000000060, BOOKS.kind, "Late Test", None, False)
    fake.add_chat(late)
    say(fake, engine, 5, chat=late)
    result = await search(fake, engine, tmp_path, chat=late, server=server)
    assert result == (True, errors.CHAT_NOT_OPEN)
    assert searches(fake) == [] and fetches(fake) == []


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"protected": True}, "saving is switched off"),
        ({"timer": True}, "it has a timer"),
        ({"duration": 3601}, "too long"),
        ({"size": 20 * 1024 * 1024 + 1}, "too large"),
    ],
)
async def test_a_refused_message_is_named_and_not_downloaded(
    tmp_path: Path, kwargs: dict[str, object], reason: str
) -> None:
    fake, engine = world()
    say(fake, engine, 7, "the deposit", **kwargs)
    _, text = await search(fake, engine, tmp_path)
    assert fetches(fake) == []
    assert f"Not searched: message 7 ({reason})." in text.splitlines()
    assert "looked at" not in text


async def test_a_message_of_an_excluded_topic_is_never_touched(tmp_path: Path) -> None:
    fake, engine = world()
    fake.dialogs.append(FORUM)
    fake.topics[FORUM.chat_id] = {1: FakeTopic("General"), 3: FakeTopic("Medical")}
    say(fake, engine, 7, "deposit canary", chat=FORUM, topic=3)
    say(fake, engine, 8, "the deposit", chat=FORUM, duration=3601)
    _, text = await search(
        fake, engine, tmp_path, chat=FORUM, excluded=f"topic: {FORUM.chat_id} 3\n"
    )
    assert fetches(fake) == [] and "7" not in text.replace("-1001000000059", "")


async def test_a_hidden_sender_is_not_named(tmp_path: Path) -> None:
    fake, engine = world()
    fake.dialogs.append(BORIS)
    say(fake, engine, 9, "the deposit", sender=BORIS)
    _, text = await search(fake, engine, tmp_path, excluded=f"{BORIS.chat_id}\n")
    assert "Boris" not in text and "the deposit" in text


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (voice.Unreadable(), "sound not read"),
        (voice.EngineStopped(), "engine stopped"),
        (voice.TooMuchMemory(), "too much memory"),
    ],
)
async def test_one_failed_message_does_not_stop_the_others(
    tmp_path: Path, failure: Exception, reason: str
) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit")
    say(fake, engine, 2, script=Spoken(fail=failure))
    _, text = await search(fake, engine, tmp_path)
    assert "#1  " in text
    assert f"Not searched: message 2 ({reason})." in text.splitlines()
    assert "looked at" not in text
    assert engine.sessions == 1 and engine.closed == 1


async def test_an_engine_that_cannot_limit_itself_stops_the_call(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    say(fake, engine, 2, script=Spoken(fail=voice.NoLimits()))
    is_error, text = await search(fake, engine, tmp_path)
    assert is_error and "safety limits" in text
    assert fetches(fake) == [2] and engine.closed == 1


async def test_words_without_speech_and_damage_are_said(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, script=Spoken("", total=10))
    say(fake, engine, 2, script=Spoken("a b", total=305, cut=True))
    say(fake, engine, 3, script=Spoken("c d", total=10, gaps=True))
    _, text = await search(fake, engine, tmp_path, "penguin")
    lines = text.splitlines()
    assert "1 message had no words." in lines
    assert (
        "Only the first 10 minutes of message 2 were searched; voice_text reads the rest in parts."
    ) in lines
    assert "Some of the sound of message 3 could not be read." in lines
    assert "looked at" not in text


async def test_the_log_and_the_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fake, engine = world()
    add_speech(fake, 1, b"canary-audio")
    fake.files[(ANNA.chat_id, 1)] = FakeFile(b"canary-audio")
    engine.spoken[b"canary-audio"] = Spoken("the canary words", total=1)
    is_error, text = await search(fake, engine, tmp_path, "canary")
    assert not is_error and "canary words" in text
    log = call_log.default_folder()
    line = (log / "calls.log").read_text().rstrip()
    assert line.endswith(f"search_in_voice | {ANNA.chat_id} | 1 | ok")
    for folder in (tmp_path, log, platforms.model_folder()):
        for found in folder.rglob("*"):  # noqa: ASYNC240 - after the call
            if found.is_file():
                assert b"canary" not in found.read_bytes(), found


async def test_the_tool_is_read_only(tmp_path: Path) -> None:
    fake, engine = world()
    server = server_of(fake, engine, lists(tmp_path))
    [tool] = [t for t in await server.list_tools() if t.name == "search_in_voice"]
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert "not proof" in (tool.description or "")


@pytest.mark.parametrize(
    "arguments", [{"older_than": True}, {"since_hours": True}, {"older_than": 0}]
)
async def test_wrong_numbers_ask_telegram_nothing(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    fake, engine = world()
    server = server_of(fake, engine, lists(tmp_path))
    try:
        is_error, _ = await search(fake, engine, tmp_path, server=server, **arguments)
    except Exception:  # noqa: BLE001 - the check of the SDK refuses with its own error
        is_error = True
    assert is_error and fake.calls == []


# --- limits of one call and the next part ----------------------------------------------------

MB = 1024 * 1024


def older_than(text: str) -> int:
    last = text.splitlines()[-1]
    assert last.startswith("Older messages were not searched yet."), text
    return int(last.rstrip(".").rsplit(" ", 1)[1])


async def test_seventy_messages_take_three_calls_with_no_repeat(tmp_path: Path) -> None:
    fake, engine = world()
    for number in range(1, 71):
        say(fake, engine, number)
    server = server_of(fake, engine, lists(tmp_path))
    _, first = await search(fake, engine, tmp_path, server=server)
    assert older_than(first) == 41 and "looked at" not in first
    _, second = await search(fake, engine, tmp_path, server=server, older_than=41)
    assert older_than(second) == 11 and "looked at" not in second
    _, third = await search(fake, engine, tmp_path, server=server, older_than=11)
    assert "All voice messages of this chat were looked at." in third
    assert sorted(fetches(fake)) == list(range(1, 71))  # none twice, none left out


async def test_more_than_one_page_of_telegram(tmp_path: Path) -> None:
    fake, engine = world()
    for number in range(1, 131):
        say(fake, engine, number, duration=3601)  # refused from the facts: no download
    _, text = await search(fake, engine, tmp_path)
    assert "and 120 more" in text and "looked at" not in text
    assert [page[4] for page in searches(fake)] == [0, 31]


async def test_ten_messages_with_a_hit_end_the_call(tmp_path: Path) -> None:
    fake, engine = world()
    for number in range(1, 13):
        say(fake, engine, number, "the deposit")
    _, text = await search(fake, engine, tmp_path)
    assert older_than(text) == 3 and fetches(fake) == list(range(12, 2, -1))


async def test_the_download_limit_leaves_the_next_message(tmp_path: Path) -> None:
    fake, engine = world()
    for number in (1, 2, 3):
        audio = b"x" * (20 * MB - number)
        add_speech(fake, number, audio, size=len(audio))
        engine.spoken[audio] = Spoken("hello", total=10)
    _, text = await search(fake, engine, tmp_path)
    assert fetches(fake) == [3, 2] and older_than(text) == 2


async def test_a_message_larger_than_stated_at_the_end_of_the_limit_is_kept_for_later(
    tmp_path: Path,
) -> None:
    fake, engine = world()
    for number in (1, 2, 3):
        audio = b"x" * (19 * MB - number)
        add_speech(fake, number, audio, size=1)
        engine.spoken[audio] = Spoken("hello", total=10)
    _, text = await search(fake, engine, tmp_path)
    assert older_than(text) == 2 and "too large" not in text


async def test_a_message_cut_by_the_end_of_the_call_is_first_in_the_next(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit", cost=5)
    part = Spoken("the deposit", cost=20, part="the deposit", done=20, total=30)
    say(fake, engine, 2, script=part)
    say(fake, engine, 3, cost=30)
    server = server_of(fake, engine, lists(tmp_path))
    _, first = await search(fake, engine, tmp_path, server=server)
    assert "#2  " not in first and "Searched 1 voice message " in first
    assert older_than(first) == 3
    _, second = await search(fake, engine, tmp_path, server=server, older_than=3)
    assert "#2  " in second and "#1  " in second and "looked at" in second


async def test_a_message_too_slow_alone_is_searched_as_far_as_heard(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit")
    say(fake, engine, 2, script=Spoken("", cost=90, part="the deposit", done=200, total=280))
    server = server_of(fake, engine, lists(tmp_path))
    _, text = await search(fake, engine, tmp_path, server=server)
    assert "#2  " in text
    assert (
        "Message 2 was searched only up to 3:20; voice_text reads all of it." in text.splitlines()
    )
    assert older_than(text) == 2
    _, rest = await search(fake, engine, tmp_path, server=server, older_than=2)
    assert "#1  " in rest


async def test_a_message_of_which_nothing_was_heard_in_time_is_passed(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    say(fake, engine, 2, script=Spoken("", cost=90))
    _, text = await search(fake, engine, tmp_path, "penguin")
    assert "Not searched: message 2 (it took too long)." in text.splitlines()
    assert older_than(text) == 2 and "looked at" not in text


async def test_a_slow_download_ends_the_call_before_that_message(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    say(fake, engine, 2, cost=59.95)
    fake.files[(ANNA.chat_id, 1)] = FakeFile(b"audio-1", delay=5)
    _, text = await search(fake, engine, tmp_path)
    assert older_than(text) == 2 and "Not searched" not in text


@pytest.mark.parametrize(
    ("failure", "line"),
    [
        (FloodWait(600), "Telegram asks to wait 10 minutes."),
        (Offline("Offline"), errors.SEARCH_STOPPED_OFFLINE),
    ],
)
async def test_a_wait_or_no_connection_keeps_what_was_found(
    tmp_path: Path, failure: Exception, line: str
) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    say(fake, engine, 2, "the deposit")
    fake.files[(ANNA.chat_id, 1)] = FakeFile(b"audio-1", fail=failure)
    is_error, text = await search(fake, engine, tmp_path)
    assert not is_error and "#2  " in text
    assert line in text.splitlines() and older_than(text) == 2
    assert engine.closed == 1
    is_error, again = await search(fake, engine, tmp_path, older_than=2)
    assert is_error, again  # before any message: the text of today


async def test_a_wait_on_the_second_search_page(tmp_path: Path) -> None:
    fake, engine = world()
    for number in range(1, 131):
        say(fake, engine, number, duration=3601)
    say(fake, engine, 200, "the deposit")
    fake.sequences["content_page"] = [None, FloodWait(600)]  # type: ignore[list-item]
    _, text = await search(fake, engine, tmp_path)
    assert "#200  " in text and older_than(text) == 32  # 100 messages in the first page


async def test_three_thousand_messages_at_most(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(voice_search, "MAX_SEARCH_PAGES", 1)
    fake, engine = world()
    for number in range(1, 131):
        say(fake, engine, number, duration=3601)
    _, text = await search(fake, engine, tmp_path)
    assert older_than(text) == 31


async def test_a_long_answer_stays_under_the_limit(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(voice_search, "MAX_ANSWER", 1_500)
    fake, engine = world()
    for number in range(1, 9):
        say(fake, engine, number, "deposit " + "word " * 60)
    _, text = await search(fake, engine, tmp_path)
    shown = [line for line in text.splitlines() if line.startswith("#")]
    assert len(text) < 1_500 and 0 < len(shown) < 8
    assert older_than(text) == int(shown[-1].split()[0][1:])


# --- the text kept in memory -----------------------------------------------------------------


async def test_a_second_search_downloads_nothing(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit")
    say(fake, engine, 2, "about the garden")
    server = server_of(fake, engine, lists(tmp_path))
    await search(fake, engine, tmp_path, server=server)
    _, text = await search(fake, engine, tmp_path, "garden", server=server)
    assert "#2  " in text and fetches(fake) == [2, 1] and engine.sessions == 1
    assert "Searched 2 voice messages" in text
    assert len(searches(fake)) == 2  # Telegram is asked again which messages there are


async def test_kept_messages_do_not_count_to_the_thirty(tmp_path: Path) -> None:
    fake, engine = world()
    for number in range(1, 46):
        say(fake, engine, number)
    server = server_of(fake, engine, lists(tmp_path))
    await search(fake, engine, tmp_path, server=server)
    _, text = await search(fake, engine, tmp_path, server=server)
    assert "looked at" in text and len(fetches(fake)) == 45


async def test_after_an_hour_or_a_restart_it_listens_again(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    path = lists(tmp_path)
    server = server_of(fake, engine, path)
    await search(fake, engine, tmp_path, server=server)
    engine.clock.now += 3601
    await search(fake, engine, tmp_path, server=server)
    assert fetches(fake) == [1, 1]
    await search(fake, engine, tmp_path, server=server_of(fake, engine, path))
    assert fetches(fake) == [1, 1, 1]


@pytest.mark.parametrize("change", ["protected", "timer", "gone", "account"])
async def test_kept_text_never_answers_for_what_may_not_be_read_now(
    tmp_path: Path, change: str
) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit")
    server = server_of(fake, engine, lists(tmp_path))
    _, before = await search(fake, engine, tmp_path, server=server)
    assert "#1  " in before
    key = (ANNA.chat_id, 1)
    if change == "gone":
        fake.messages[ANNA.chat_id] = []
    elif change == "account":
        fake.me = replace(fake.me, user_id=fake.me.user_id + 1)
        engine.spoken[b"audio-1"] = Spoken("another text", total=1)
    else:
        fake.facts[key] = replace(fake.facts[key], **{change: True})
    _, after = await search(fake, engine, tmp_path, server=server)
    assert "the deposit" not in after and "#1  " not in after
    assert len(fetches(fake)) == (2 if change == "account" else 1)


async def test_a_chat_excluded_between_two_searches(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit", chat=BOOKS)
    server = server_of(fake, engine, lists(tmp_path))
    assert "#1  " in (await search(fake, engine, tmp_path, chat=BOOKS, server=server))[1]
    lists(tmp_path, excluded=f"{BOOKS.chat_id}\n")
    is_error, text = await search(fake, engine, tmp_path, chat=BOOKS, server=server)
    assert is_error and "excluded by the owner" in text and "deposit" not in text


async def test_a_topic_excluded_between_two_searches(tmp_path: Path) -> None:
    fake, engine = world()
    fake.dialogs.append(FORUM)
    fake.topics[FORUM.chat_id] = {1: FakeTopic("General"), 3: FakeTopic("Medical")}
    say(fake, engine, 7, "the deposit canary", chat=FORUM, topic=3)
    server = server_of(fake, engine, lists(tmp_path))
    assert "canary" in (await search(fake, engine, tmp_path, chat=FORUM, server=server))[1]
    lists(tmp_path, excluded=f"topic: {FORUM.chat_id} 3\n")
    engine.clock.now += 61
    _, text = await search(fake, engine, tmp_path, chat=FORUM, server=server)
    assert "canary" not in text and "#7" not in text


async def test_a_message_heard_only_in_part_is_not_kept(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, script=Spoken("", cost=90, part="the deposit", done=200, total=280))
    server = server_of(fake, engine, lists(tmp_path))
    await search(fake, engine, tmp_path, server=server)
    await search(fake, engine, tmp_path, server=server)
    assert fetches(fake) == [1, 1]


async def test_a_text_longer_than_the_reader_keeps_is_said(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "word " * 9_000)
    _, text = await search(fake, engine, tmp_path, "penguin")
    assert "Only the start of the text of message 1 was searched." in text.splitlines()
    assert "looked at" not in text


async def test_nothing_searched_is_not_called_not_found(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 7, "the deposit", duration=3601)
    _, text = await search(fake, engine, tmp_path)
    assert text.splitlines() == [
        "No voice message was searched.",
        "Not searched: message 7 (too long).",
    ]


async def test_a_cancelled_call_closes_the_engine(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    fake.files[(ANNA.chat_id, 1)] = FakeFile(b"audio-1", fail=asyncio.CancelledError())  # type: ignore[arg-type]
    say(fake, engine, 2)
    with pytest.raises(asyncio.CancelledError):
        await search(fake, engine, tmp_path)
    assert engine.sessions == 1 and engine.closed == 1


# --- a message heard only in part, and an expired one ----------------------------------------


async def test_a_message_stopped_part_way_counts_only_what_was_heard(tmp_path: Path) -> None:
    """Heard to 0:30 of 5:05, no words so far: it may have words, and 30 seconds were heard."""
    fake, engine = world()
    say(fake, engine, 2, script=Spoken("", cost=90, part="", done=30, total=305, cut=True))
    _, text = await search(fake, engine, tmp_path, "penguin")
    lines = text.splitlines()
    assert "Searched 1 voice message or round video (less than 1 minute of sound)." in lines
    assert "Message 2 was searched only up to 0:30; voice_text reads all of it." in lines
    assert "no words" not in text and "first 10 minutes" not in text


async def test_an_expired_view_once_message_is_named(tmp_path: Path) -> None:
    """Telegram keeps the message and drops its recording: no facts of speech are left."""
    fake, engine = world()
    say(fake, engine, 1)
    say(fake, engine, 2)
    key = (ANNA.chat_id, 2)
    fake.facts[key] = replace(fake.facts[key], speech=None, timer=True)
    _, text = await search(fake, engine, tmp_path, "penguin")
    assert "Not searched: message 2 (it has a timer)." in text.splitlines()
    assert "looked at" not in text and fetches(fake) == [1]


# --- sender, topic and period ----------------------------------------------------------------


def numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"^#(\d+)", text, re.MULTILINE)]


def moment(minute: int, second: int = 0, microsecond: int = 0) -> datetime.datetime:
    return datetime.datetime(2026, 12, 25, 9, minute, second, microsecond).astimezone()


async def test_only_the_messages_of_the_sender(tmp_path: Path) -> None:
    fake, engine = world()
    fake.dialogs.append(BORIS)
    say(fake, engine, 1, "the deposit", sender=BORIS)
    say(fake, engine, 2, "the deposit")
    _, text = await search(fake, engine, tmp_path, sender=BORIS.chat_id)
    assert numbers(text) == [1] and fetches(fake) == [1]
    assert searches(fake)[0][3] == BORIS.chat_id
    assert "All voice messages with these limits were looked at." in text


async def test_only_the_messages_of_the_topic(tmp_path: Path) -> None:
    fake, engine = world()
    fake.dialogs.append(FORUM)
    fake.topics[FORUM.chat_id] = {1: FakeTopic("General"), 3: FakeTopic("Medical")}
    say(fake, engine, 1, "the deposit", chat=FORUM, topic=3)
    say(fake, engine, 2, "the deposit", chat=FORUM)
    _, text = await search(fake, engine, tmp_path, chat=FORUM, topic=3)
    assert numbers(text) == [1] and fetches(fake) == [1]


async def test_since_is_sent_to_telegram_and_checked_again(tmp_path: Path) -> None:
    fake, engine = world()
    for number in (3, 4, 5):
        say(fake, engine, number, "the deposit")
    held = fake.messages[ANNA.chat_id]  # newest first: move 4 just before the period
    held[1] = replace(held[1], date=moment(4, 59, 500_000))
    fake.facts[(ANNA.chat_id, 4)] = replace(fake.facts[(ANNA.chat_id, 4)], message=held[1])
    _, text = await search(fake, engine, tmp_path, since="2026-12-25 09:05")
    assert numbers(text) == [5] and fetches(fake) == [5]
    assert searches(fake)[0][5] == moment(4, 59)  # one second earlier: Telegram's is exclusive


async def test_before_is_sent_to_telegram_and_is_not_inclusive(tmp_path: Path) -> None:
    fake, engine = world()
    for number in (3, 4, 5):
        say(fake, engine, number, "the deposit")
    _, text = await search(fake, engine, tmp_path, before="2026-12-25 09:04")
    assert numbers(text) == [3] and fetches(fake) == [3]
    assert searches(fake)[0][6] == moment(4)


# --- the kept text belongs to one recording of one chat --------------------------------------


async def test_the_same_number_in_two_chats(tmp_path: Path) -> None:
    fake, engine = world()
    for chat, audio in ((ANNA, b"first"), (BOOKS, b"other")):  # one number, length and size
        add_speech(fake, 1, audio, chat=chat)
        engine.spoken[audio] = Spoken(f"the {audio.decode()} deposit", total=30)
    server = server_of(fake, engine, lists(tmp_path))
    await search(fake, engine, tmp_path, server=server)
    _, text = await search(fake, engine, tmp_path, chat=BOOKS, server=server)
    assert "the other deposit" in text and "first" not in text


@pytest.mark.parametrize("change", [{"duration": 43}, {"speech_size": 1001}])
async def test_a_replaced_recording_is_listened_to_again(
    tmp_path: Path, change: dict[str, int]
) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    server = server_of(fake, engine, lists(tmp_path))
    await search(fake, engine, tmp_path, server=server)
    key = (ANNA.chat_id, 1)
    fake.facts[key] = replace(fake.facts[key], **change)
    await search(fake, engine, tmp_path, server=server)
    assert fetches(fake) == [1, 1]


async def test_an_ended_sign_in_stops_the_call_and_drops_the_text(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1)
    server = server_of(fake, engine, lists(tmp_path))
    await search(fake, engine, tmp_path, server=server)
    say(fake, engine, 2)
    fake.sequences["fetch_file"] = [SessionEnded("SessionEnded")]
    is_error, text = await search(fake, engine, tmp_path, server=server)
    assert is_error and "Not searched" not in text, text
    secrets_store.save(CREDS)  # signed in again, the same account
    third = await search(fake, engine, tmp_path, server=server)
    assert not third[0], third[1]
    assert fetches(fake) == [1, 2, 2, 1]  # message 1 again: its text was dropped


# --- time, and what was not heard ------------------------------------------------------------


async def test_a_wait_before_a_later_message_is_not_counted(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit", cost=10)
    say(fake, engine, 2, cost=20)
    server = server_of(fake, engine, lists(tmp_path), waits_pass=True)
    fake.sequences["fetch_file"] = [None, FloodWait(30)]  # type: ignore[list-item]
    _, text = await search(fake, engine, tmp_path, server=server)
    assert numbers(text) == [1] and "looked at" in text


async def test_a_wait_before_the_first_message_is_not_counted(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit", cost=50)
    server = server_of(fake, engine, lists(tmp_path), waits_pass=True)
    fake.sequences["fetch_file"] = [FloodWait(30)]
    _, text = await search(fake, engine, tmp_path, server=server)
    assert numbers(text) == [1] and "looked at" in text


async def test_no_next_page_when_the_time_is_up(tmp_path: Path) -> None:
    fake, engine = world()
    for number in range(1, 131):
        say(fake, engine, number, duration=3601)
    say(fake, engine, 200, cost=90)
    _, text = await search(fake, engine, tmp_path)
    assert len(searches(fake)) == 1 and older_than(text) == 32


async def test_not_all_were_looked_at_after_a_message_heard_in_part(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, script=Spoken("", cost=90, part="the deposit", done=200, total=280))
    _, text = await search(fake, engine, tmp_path)
    assert "searched only up to 3:20" in text and "looked at" not in text


async def test_the_end_of_a_range_is_rounded_up(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, total=64.2, pieces=((64.2, "the deposit"),), duration=65)
    _, text = await search(fake, engine, tmp_path)
    assert "  between 0:00 and 1:05 of the recording:" in text.splitlines()


def reader_error(cause: BaseException) -> Exception:
    """What the real reader raises when `cause` ends a request (spec 069)."""
    gone = reader._ConnectionGone()
    gone.__cause__ = cause
    error = reader.translate(gone)
    assert error is not None
    return error


async def test_a_first_message_that_never_arrives_is_passed(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 1, "the deposit")
    say(fake, engine, 2)
    fake.files[(ANNA.chat_id, 2)] = FakeFile(b"audio-2", fail=reader_error(TimeoutError()))
    is_error, text = await search(fake, engine, tmp_path)
    assert not is_error, text
    assert "Not searched: message 2 (it took too long)." in text.splitlines()
    assert older_than(text) == 2 and errors.SEARCH_STOPPED_OFFLINE not in text
    is_error, again = await search(fake, engine, tmp_path, older_than=2)
    assert not is_error and "#1  " in again


async def test_a_first_message_with_a_dropped_connection_is_not_passed(tmp_path: Path) -> None:
    fake, engine = world()
    say(fake, engine, 2)
    error = reader_error(ConnectionError("dropped"))
    fake.files[(ANNA.chat_id, 2)] = FakeFile(b"audio-2", fail=error)
    is_error, text = await search(fake, engine, tmp_path)
    assert is_error and text.endswith(errors.CONNECTION_LOST), text


@pytest.mark.parametrize(("duration", "searched"), [(600, True), (601, False), (3600, False)])
async def test_a_message_is_searched_up_to_ten_minutes(
    tmp_path: Path, duration: int, searched: bool
) -> None:
    fake, engine = world()
    say(fake, engine, 7, "the deposit", duration=duration)
    _, text = await search(fake, engine, tmp_path)
    named = "Not searched: message 7 (longer than 10 minutes; voice_text reads it in parts)."
    assert (named in text.splitlines()) is not searched
    assert bool(engine.heard) is searched
