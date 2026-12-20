"""Spec 029, privacy: window messages hide excluded and closed names and never come from another
chat or an excluded topic; the call log counts results and holds no words, no folder name and
no window message number. Fake Telegram only; synthetic names.

@spec: 029-search-context-folders
@regression

Criterion -> test:
 2.2 hidden names in a window: test_window_hides_excluded_and_closed_names
 2.3 call log count 3, no "contract": test_call_log_counts_results_with_windows
 3.4 call log without "Family": test_call_log_without_folder_name
"""

from dataclasses import replace
from pathlib import Path

from search_windows_world import (
    ANNA,
    BORIS,
    CLIENT_X,
    FORUM,
    LOG_TIME,
    TRIP,
    found_numbers,
    groups,
    numbers,
    ok,
    scene,
    serve,
)
from test_read_messages import utc_zone  # noqa: F401 - autouse fixture

from tg_reader.telegram.models import HIDDEN_FORWARD, HIDDEN_SENDER, ChatInfo, ChatKind

EXCLUDED = f"{BORIS.chat_id} Boris Test\n{CLIENT_X.chat_id} Client Project X\n"


def log_lines(folder: Path) -> list[str]:
    path = folder / "calls.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


async def test_window_hides_excluded_and_closed_names(tmp_path: Path) -> None:
    """Row a: message 49 by an excluded person, message 51 forwarded from an excluded chat."""
    fake = scene()
    fake.messages[TRIP.chat_id] = [
        replace(m, sender_name=BORIS.name, sender_username=BORIS.username, sender_source=BORIS)
        if m.id == 49
        else replace(m, forward="forwarded from Client Project X", forward_source=CLIENT_X)
        if m.id == 51
        else m
        for m in fake.messages[TRIP.chat_id]
    ]
    text = await ok(
        serve(fake, tmp_path, excluded=EXCLUDED), "search_chat", chat=TRIP.chat_id,
        words="contract", messages_before=2, messages_after=2,
    )  # fmt: skip
    block_49 = text[text.index("#49  ") :].split("\n\n")[0]
    block_51 = text[text.index("#51  ") :].split("\n\n")[0]
    assert block_49.split("\n")[0].endswith(HIDDEN_SENDER)
    assert HIDDEN_FORWARD in block_51
    assert "Client Project X" not in text
    assert "Boris Test" not in text and "boris_test" not in text


async def test_window_hides_a_closed_person_in_a_readable_chat(tmp_path: Path) -> None:
    """Review mode: a person who is not open wrote message 52 of an open group."""
    fake = scene()
    newcomer = ChatInfo(50, ChatKind.PERSON, "Nora Closed Test", "nora_test", False)
    fake.messages[TRIP.chat_id] = [
        replace(m, sender_name=newcomer.name, sender_username="nora_test", sender_source=newcomer)
        if m.id == 52
        else m
        for m in fake.messages[TRIP.chat_id]
    ]
    clock = [0.0]
    server = serve(fake, tmp_path, opened="mode: review\n", clock=clock)
    await ok(server, "read_messages", chat=ANNA.chat_id)  # seeds the record without Nora
    fake.add_chat(newcomer)
    clock[0] += 1000
    text = await ok(server, "search_chat", chat=TRIP.chat_id, words="contract",
                    messages_before=1)  # fmt: skip
    assert text[text.index("#52  ") :].split("\n")[0].endswith(HIDDEN_SENDER)
    assert "Nora" not in text and "nora_test" not in text


async def test_window_never_shows_another_chat(tmp_path: Path) -> None:
    """Row b: each window is read from its own result's chat."""
    fake = scene()
    text = await ok(serve(fake, tmp_path), "search_all_chats", words="contract",
                    messages_before=2, messages_after=2)  # fmt: skip
    chunks = text.split("\n\nIn: ")[1:]
    anna = next(c for c in chunks if c.startswith("Anna Test"))
    assert "plain talk" not in anna and "contract talk" not in anna
    trips = [c for c in chunks if c.startswith("Trip Group Test")]
    assert trips and all("hello" not in c and "contract signed" not in c for c in trips)
    up_to = {args[0] for name, args in fake.calls if name in ("messages_up_to", "messages_after")}
    assert up_to == {ANNA.chat_id, TRIP.chat_id}


async def test_window_never_reaches_an_excluded_chat(tmp_path: Path) -> None:
    fake = scene()
    text = await ok(serve(fake, tmp_path, excluded=f"{ANNA.chat_id} Anna Test\n"),
                    "search_all_chats", words="contract", messages_before=2)  # fmt: skip
    assert "Anna Test" not in text
    assert all(args[0] != ANNA.chat_id for _, args in fake.calls if args)


async def test_excluded_topic_never_in_a_window_of_search_all(tmp_path: Path) -> None:
    excluded = f"topic: {FORUM.chat_id} 3 Secret\n"
    text = await ok(serve(scene(), tmp_path, excluded=excluded), "search_all_chats",
                    words="harbour", messages_before=2, messages_after=2)  # fmt: skip
    assert groups(text) == [[52, 51, 50, 48, 47]]
    assert "Secret" not in text and "#49" not in text


async def test_call_log_counts_results_with_windows(tmp_path: Path) -> None:
    """Row k and functional 2.3: one line, count 3 (results, not window messages)."""
    log = tmp_path / "log"
    text = await ok(serve(scene(), tmp_path, log=log), "search_chat", chat=TRIP.chat_id,
                    words="contract", messages_before=2, messages_after=2)  # fmt: skip
    assert len(numbers(text)) == 13 and found_numbers(text) == [53, 50, 20]
    stamp = f"{LOG_TIME:%Y-%m-%d %H:%M:%S}"
    assert log_lines(log) == [f"{stamp} | search_chat | {TRIP.chat_id} | 3 | ok"]
    raw = (log / "calls.log").read_text(encoding="utf-8")
    assert "contract" not in raw
    for number in (55, 54, 52, 51, 49, 48, 22, 21, 19, 18):
        assert f"| {number} |" not in raw


async def test_call_log_without_folder_name(tmp_path: Path) -> None:
    log = tmp_path / "log"
    server = serve(scene(), tmp_path, log=log)
    await ok(server, "unread_chats", folder="Family")
    await ok(server, "search_all_chats", words="contract", folder="Family", messages_before=1)
    stamp = f"{LOG_TIME:%Y-%m-%d %H:%M:%S}"
    assert log_lines(log) == [
        f"{stamp} | unread_chats | - | 1 | ok",
        f"{stamp} | search_all_chats | all | 1 | ok",
    ]
    raw = (log / "calls.log").read_text(encoding="utf-8")
    assert "Family" not in raw and "contract" not in raw
