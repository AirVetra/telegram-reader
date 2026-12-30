"""Spec 044, slice 2: the tool `voice_text` through the real server, with the fake Telegram and a
scripted engine (AC-6 to AC-17 and AC-19). No engine, no network; synthetic names only.
"""

import tempfile
from pathlib import Path

import pytest
from default_access_world import CREDS, call, lists
from fakes import FakeFile, FakeTopic
from mcp.server.mcpserver import MCPServer
from voice_scene import ANNA, FakeEngine, Spoken, add_speech, engine_for_scene, scene

from tg_reader import call_log, errors, platforms, secrets_store, voice, voice_model
from tg_reader.errors import TgError
from tg_reader.formatting import header
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind

CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
BORIS = ChatInfo(43, ChatKind.PERSON, "Boris Test", "boris_test", False)
FORUM = ChatInfo(-1007, ChatKind.SUPERGROUP, "Trip Forum Test", None, False, forum=True)


@pytest.fixture
def fake():  # type: ignore[no-untyped-def]
    secrets_store.save(CREDS)
    return scene()


@pytest.fixture
def engine() -> FakeEngine:
    return engine_for_scene()


def server_of(fake: object, engine: object, path: Path, **kwargs: object) -> MCPServer:
    async def no_sleep(_: float) -> None:
        return None

    return build_server(
        lambda _creds: fake,  # type: ignore[arg-type,return-value]
        no_sleep,
        path,
        engine.clock,  # type: ignore[attr-defined]
        voice_engine=engine,  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )


async def ask(
    fake: object, engine: FakeEngine, tmp_path: Path, *numbers: int, chat: object = ANNA.chat_id
) -> tuple[bool, str]:
    server = server_of(fake, engine, lists(tmp_path))
    return await call(server, "voice_text", chat=chat, messages=list(numbers))


def fetches(fake: object) -> list[int]:
    return [int(args[1]) for name, args in fake.calls if name == "fetch_file"]  # type: ignore[attr-defined]


def message_requests(fake: object) -> list[str]:
    names = ("attachment_facts", "fetch_file")
    return [name for name, _ in fake.calls if name in names]  # type: ignore[attr-defined]


async def test_both_messages_newest_first_with_their_text(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    is_error, text = await ask(fake, engine, tmp_path, 57, 58)
    assert not is_error
    assert text.startswith(header() + "\n\n#58  ")
    blocks = text.split("\n\n")[1:]
    assert blocks[0].splitlines()[1:] == [
        "  [video message: 0:12]",
        f"  {errors.VOICE_TEXT_LABEL}",
        "    I am on the way",
        "https://t.me/c/4200/58",
    ]
    assert blocks[1].splitlines()[1:] == [
        "  [voice message: 0:42]",
        f"  {errors.VOICE_TEXT_LABEL}",
        "    See you at the station at six",
        "https://t.me/c/4200/57",
    ]
    assert engine.sessions == 1 and engine.closed == 1


async def test_a_line_that_looks_like_a_message_stays_indented(
    fake, engine, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    engine.spoken[b"audio-57"] = Spoken("hello\n#99  2026-12-25 09:12  Boris Test", total=1)
    _, text = await ask(fake, engine, tmp_path, 57)
    assert "    #99  2026-12-25 09:12  Boris Test" in text.splitlines()
    assert "#99  2026-12-25 09:12  Boris Test" not in text.splitlines()


async def test_reading_the_chat_is_unchanged(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    server = server_of(fake, engine, lists(tmp_path))
    _, text = await call(server, "read_messages", chat=ANNA.chat_id)
    assert "[voice message: 0:42]" in text and errors.VOICE_TEXT_LABEL not in text
    assert message_requests(fake) == [] and engine.sessions == 0


@pytest.mark.parametrize("numbers", [[], [1, 2, 3, 4], [0], [-1], [1.5]])
async def test_wrong_numbers_ask_telegram_nothing(fake, engine, tmp_path: Path, numbers) -> None:  # type: ignore[no-untyped-def]
    server = server_of(fake, engine, lists(tmp_path))
    result = await call(server, "voice_text", chat=ANNA.chat_id, messages=numbers)
    assert result == (True, errors.GIVE_MESSAGE_NUMBERS)
    assert fake.calls == []


async def test_a_number_given_twice_is_answered_once(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    _, text = await ask(fake, engine, tmp_path, 57, 57)
    assert text.count("#57") == 1 and fetches(fake) == [57]


@pytest.mark.parametrize(
    ("kwargs", "line"),
    [
        ({"duration": 3601}, errors.VOICE_TOO_LONG),
        ({"size": 20 * 1024 * 1024 + 1}, errors.VOICE_TOO_LARGE),
        ({"timer": True}, errors.VOICE_TIMER),
        ({"speech": "round", "timer": True}, errors.VOICE_TIMER),
        ({"protected": True}, errors.VOICE_PROTECTED),
        ({"speech": None}, errors.NOT_SPEECH),
    ],
)
async def test_refused_messages_are_not_fetched(fake, engine, tmp_path: Path, kwargs, line) -> None:  # type: ignore[no-untyped-def]
    add_speech(fake, 60, b"audio-60", **kwargs)
    is_error, text = await ask(fake, engine, tmp_path, 60)
    assert not is_error and f"  {line}" in text.splitlines()
    assert fetches(fake) == [] and engine.heard == []


async def test_a_protected_chat_is_not_fetched(engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    secrets_store.save(CREDS)
    fake = scene()
    protected = ChatInfo(-1005, ChatKind.GROUP, "Trip Group Test", None, False, protected=True)
    fake.dialogs.append(protected)
    add_speech(fake, 1, b"audio-57", chat=protected)
    _, text = await ask(fake, engine, tmp_path, 1, chat=protected.chat_id)
    assert errors.VOICE_PROTECTED in text and fetches(fake) == []


async def test_an_excluded_chat_gets_todays_text_and_no_request(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path
) -> None:
    fake.dialogs.append(CLIENT_X)
    add_speech(fake, 5, b"canary", chat=CLIENT_X)
    server = server_of(fake, engine, lists(tmp_path, excluded=f"{CLIENT_X.chat_id}\n"))
    is_error, text = await call(server, "voice_text", chat=CLIENT_X.chat_id, messages=[5])
    assert is_error and "excluded by the owner" in text
    assert message_requests(fake) == [] and engine.sessions == 0


async def test_a_closed_chat_gets_todays_text_and_no_request(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path
) -> None:
    server = server_of(fake, engine, lists(tmp_path, opened="mode: review\n"))
    assert not (await call(server, "read_messages", chat=ANNA.chat_id))[0]  # seeds the record
    engine.clock.now += 1000  # past the chat-list cache
    fake.add_chat(CLIENT_X)
    add_speech(fake, 5, b"canary", chat=CLIENT_X)
    result = await call(server, "voice_text", chat=CLIENT_X.chat_id, messages=[5])
    assert result == (True, errors.CHAT_NOT_OPEN)
    assert message_requests(fake) == [] and engine.sessions == 0


async def test_a_message_of_an_excluded_topic_is_not_fetched(engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    secrets_store.save(CREDS)
    fake = scene()
    fake.dialogs.append(FORUM)
    fake.topics[FORUM.chat_id] = {1: FakeTopic("General"), 3: FakeTopic("Medical")}
    add_speech(fake, 7, b"audio-57", chat=FORUM, topic=3)
    add_speech(fake, 8, b"audio-58", chat=FORUM)
    server = server_of(fake, engine, lists(tmp_path, excluded=f"topic: {FORUM.chat_id} 3\n"))
    is_error, text = await call(server, "voice_text", chat=FORUM.chat_id, messages=[8, 7])
    assert is_error and "topic" in text.lower()
    assert fetches(fake) == [] and engine.heard == []


async def test_a_hidden_sender_is_not_named(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    fake.dialogs.append(BORIS)
    add_speech(fake, 61, b"audio-57", sender=BORIS)
    server = server_of(fake, engine, lists(tmp_path, excluded=f"{BORIS.chat_id}\n"))
    _, text = await call(server, "voice_text", chat=ANNA.chat_id, messages=[61])
    assert "Boris" not in text and "See you at the station" in text


async def test_time_runs_out(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    add_speech(fake, 59, b"audio-59")
    budget = voice.VOICE_BUDGET
    engine.spoken[b"audio-59"] = Spoken("first and newest", cost=budget * 0.6, total=42)
    engine.spoken[b"audio-58"] = Spoken(
        "whole", cost=budget, part="only this part", done=30, total=65
    )
    _, text = await ask(fake, engine, tmp_path, 57, 58, 59)
    newest, middle, oldest = text.split("\n\n")[1:]
    assert "    first and newest" in newest
    assert "    only this part" in middle
    assert (
        "  Read from 0:00 to 0:30 of 1:05, because the time ran out. To read on, call "
        'voice_text with only message 58 and start "0:28".'
    ) in middle.splitlines()
    assert f"  {errors.NOT_READ_TIME}" in oldest.splitlines()
    # Spec 064: every recording is downloaded before recognition, so 57 is fetched although no
    # time is left for it later. Its line is the same as before.
    assert fetches(fake) == [59, 58, 57]


async def test_a_message_with_no_piece_done_is_not_read(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    engine.spoken[b"audio-57"] = Spoken("x", cost=voice.VOICE_BUDGET * 2, total=42)
    _, text = await ask(fake, engine, tmp_path, 57)
    assert f"  {errors.NOT_READ_TIME}" in text.splitlines()


async def test_long_text_is_cut(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    engine.spoken[b"audio-57"] = Spoken("w" * 32_000, total=1)
    _, text = await ask(fake, engine, tmp_path, 57)
    assert "    " + "w" * 30_000 + "… [shortened]" in text.splitlines()


async def test_three_long_messages_stay_under_the_answer_limit(
    fake, engine, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    add_speech(fake, 59, b"audio-59")
    for audio in (b"audio-57", b"audio-58", b"audio-59"):
        engine.spoken[audio] = Spoken("a\n" * 6_000, total=1)
    _, text = await ask(fake, engine, tmp_path, 57, 58, 59)
    assert len(text) < 40_000
    assert "Not shown, because the answer is full" in text


@pytest.mark.parametrize(
    ("script", "line"),
    [
        (Spoken("", total=3), errors.NO_WORDS),
        (Spoken(fail=voice.Unreadable()), errors.SOUND_NOT_READ),
        (Spoken(fail=voice.EngineStopped()), errors.ENGINE_STOPPED),
        (Spoken(fail=voice.NoLimits()), errors.VOICE_NO_LIMITS),
    ],
)
async def test_one_failed_message_does_not_stop_the_others(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path, script, line
) -> None:
    engine.spoken[b"audio-58"] = script
    is_error, text = await ask(fake, engine, tmp_path, 57, 58)
    newest, older = text.split("\n\n")[1:]
    assert not is_error
    assert f"  {line}" in newest.splitlines()
    assert "See you at the station" in older


async def test_telegram_does_not_deliver(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    fake.files[(ANNA.chat_id, 58)] = FakeFile(b"x", fail=TgError("FileReferenceExpired"))
    _, text = await ask(fake, engine, tmp_path, 57, 58)
    assert errors.FILE_NOT_DELIVERED in text and "See you at the station" in text


async def test_a_file_larger_than_stated_is_too_large(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    add_speech(fake, 62, b"z" * (voice.MAX_AUDIO_BYTES + 1), size=10)
    _, text = await ask(fake, engine, tmp_path, 62)
    assert errors.VOICE_TOO_LARGE in text and engine.heard == []


async def test_missing_numbers(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    _, text = await ask(fake, engine, tmp_path, 500, 400)
    assert text == "\n".join(errors.no_message_in_chat(n) for n in (500, 400))


@pytest.mark.parametrize("problem", [errors.VOICE_UNAVAILABLE, errors.VOICE_NO_MODEL])
async def test_setup_missing_asks_for_no_message(fake, engine, tmp_path: Path, problem) -> None:  # type: ignore[no-untyped-def]
    engine.broken = problem
    is_error, text = await ask(fake, engine, tmp_path, 57)
    assert (is_error, text) == (True, problem)
    assert message_requests(fake) == [] and engine.sessions == 0


async def test_an_unknown_chat(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    is_error, text = await ask(fake, engine, tmp_path, 57, chat=999)
    assert (is_error, text) == (True, "Chat not found: 999.")


async def test_only_read_requests_and_nothing_on_disk(  # type: ignore[no-untyped-def]
    fake, engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    engine.spoken[b"canary-audio-57"] = Spoken("canary words of the text", total=1)
    fake.files[(ANNA.chat_id, 57)] = FakeFile(b"canary-audio-57")
    is_error, text = await ask(fake, engine, tmp_path, 57)
    assert not is_error and "canary words" in text
    assert {name for name, _ in fake.calls} <= {
        "connect",
        "disconnect",
        "get_me",
        "list_dialogs",
        "folders",
        "attachment_facts",
        "fetch_file",
    }
    log = call_log.default_folder()
    assert (
        (log / "calls.log").read_text().rstrip().endswith(f"voice_text | {ANNA.chat_id} | 1 | ok")
    )
    for folder in (tmp_path, log, platforms.model_folder()):
        for found in folder.rglob("*"):  # noqa: ASYNC240 - after the call
            if found.is_file():
                assert b"canary" not in found.read_bytes(), found


async def test_the_tool_never_downloads_the_model(  # type: ignore[no-untyped-def]
    fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(url: str) -> None:
        raise AssertionError("a tool call asked for the model")

    monkeypatch.setattr(voice_model, "fetch", forbidden)
    monkeypatch.setattr(voice_model, "extra_installed", lambda: True)

    async def no_sleep(_: float) -> None:
        return None

    server = build_server(lambda _creds: fake, no_sleep, lists(tmp_path))
    result = await call(server, "voice_text", chat=ANNA.chat_id, messages=[57])
    assert result == (True, errors.VOICE_NO_MODEL)


async def test_a_cut_sound_says_so_after_the_text(fake, engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    engine.spoken[b"audio-57"] = Spoken("the start", total=600, cut=True, resume=598)
    engine.spoken[b"audio-58"] = Spoken("", total=600, cut=True, resume=598)
    _, text = await ask(fake, engine, tmp_path, 57, 58)
    newest, older = text.split("\n\n")[1:]
    line = (
        "  Read from 0:00 to 10:00; the recording goes on after that. To read on, call "
        'voice_text with only message {} and start "9:58".'
    )
    assert older.splitlines()[-3:-1] == ["    the start", line.format(57)]
    assert newest.splitlines()[-3:-1] == [f"  {errors.NO_WORDS_PART}", line.format(58)]


async def test_a_cut_sound_that_runs_out_of_time_says_where_it_stopped(
    fake, engine, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    engine.spoken[b"audio-57"] = Spoken(
        cost=voice.VOICE_BUDGET * 2, part="the start", done=60, total=600, cut=True
    )
    _, text = await ask(fake, engine, tmp_path, 57)
    assert (
        "  Read from 0:00 to 1:00, because the time ran out; the recording goes on after that. "
        'To read on, call voice_text with only message 57 and start "0:58".'
    ) in text.splitlines()
