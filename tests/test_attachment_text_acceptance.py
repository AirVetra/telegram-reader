"""Acceptance tests for spec 023, slices 1 and 2: functional 2.1 (first to ninth), 2.2 (first to
ninth) and 2.3, through the real MCP server over a fake Telegram (`serve`). PDF and DOCX are read
by the real child process. The last criterion of 2.2 (a file that Telegram fails to deliver) comes
with the budget in slice 4.

@spec: 023-attachments

The scene is `tests/attachment_scene.py` (the chat "Anna Test" of functional section 1). Each test
names its criterion. Synthetic names only; the lists live in `tmp_path`.
"""

import functools
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

import attachment_files as files
import pytest
from attachment_scene import (
    ANNA_SCENE,
    BORIS_SCENE,
    INJECTED_LINE,
    NEW_CLIENT_Y,
    TEST_CHANNEL_SCENE,
    TRIP_GROUP,
    add_office_file,
    add_office_scene,
    add_privacy_scene,
    add_scene,
    link,
    local,
    long_text,
)
from default_access_world import CHAT_EXCLUDED, CREDS, call, lists, serve
from fakes import FakeFile, FakeTelegram, unread_chat
from mcp.server.mcpserver import MCPServer

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.errors import FloodWait, TgError
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo

CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
GIVE = "Give between 1 and 3 message numbers."
NO_NUMBER = "No message with this number in this chat."


@pytest.fixture
def fake() -> FakeTelegram:
    secrets_store.save(CREDS)
    f = FakeTelegram()
    add_scene(f)
    f.dialogs.append(CLIENT_X)
    f.messages[CLIENT_X.chat_id] = [
        MessageInfo(5, ANNA_DATE, "Anna Test", None, "", "[file: a.txt]")
    ]
    return f


ANNA_DATE = local(9, 0)


@pytest.fixture
def server(fake: FakeTelegram, tmp_path: Path) -> MCPServer:
    return serve(fake, lists(tmp_path))


def fetches(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "fetch_file"]


async def ask(server: MCPServer, messages: object, **args: object) -> tuple[bool, str]:
    return await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=messages, **args)


async def refused(server: MCPServer, messages: object, text: str, **args: object) -> None:
    is_error, answer = await ask(server, messages, **args)
    assert is_error is True
    assert answer == text
    assert formatting.HEADER not in answer


async def test_2_1_second_71_then_70(server: MCPServer) -> None:
    """2.1, second criterion: messages 70 and 71 show 71 first, with its lines, then 70."""
    is_error, text = await ask(server, [70, 71])
    assert not is_error
    lines = text.split("\n")
    assert lines[0] == formatting.HEADER
    heads = [line for line in lines if line.startswith("#")]
    assert [h.split()[0] for h in heads] == ["#71", "#70"]
    block = lines[lines.index(heads[0]) : lines.index(heads[1])]
    assert block[1:6] == [
        "  [file: notes.txt]",
        "  File: text, 1 KB",
        "  Attachment text (characters 1–19 of 19):",
        "    Buy milk",
        "    Call Boris",
    ]


async def test_2_1_fourth_message_given_twice_appears_once(server: MCPServer) -> None:
    """2.1, fourth criterion: message 70 asked for twice appears once."""
    _, text = await ask(server, [70, 70])
    assert [line for line in text.split("\n") if line.startswith("#")] == [
        "#70  2026-12-18 09:12  Anna Test"
    ]


async def test_four_numbers_three_different_refused(server: MCPServer, fake: FakeTelegram) -> None:
    """2.1, sixth criterion (row c): 4 numbers of which 3 differ are refused, no request."""
    await refused(server, [70, 71, 74, 71], GIVE)
    assert fetches(fake) == [] and fake.calls == []


async def test_2_1_fifth_four_numbers_refused_no_request(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.1, fifth criterion: 4 message numbers are refused and nothing is asked of Telegram."""
    await refused(server, [70, 71, 74, 75], GIVE)
    assert fake.calls == []


@pytest.mark.parametrize("messages", [None, [], [0], [-5]])
async def test_2_1_seventh_no_number_zero_or_negative(
    server: MCPServer, fake: FakeTelegram, messages: object
) -> None:
    """2.1, seventh criterion: no number, 0 or -5 gives the numbers text."""
    await refused(server, messages, GIVE)
    assert fake.calls == []


async def test_2_1_eighth_excluded_chat_with_four_numbers(
    fake: FakeTelegram, tmp_path: Path
) -> None:
    """2.1, eighth criterion: "Client Project X" excluded, 4 numbers: the numbers text."""
    server = serve(fake, lists(tmp_path, excluded=f"{CLIENT_X.chat_id} Client Project X\n"))
    is_error, text = await call(
        server, "attachment_text", chat=CLIENT_X.chat_id, messages=[1, 2, 3, 4]
    )
    assert (is_error, text) == (True, GIVE)
    # With a valid request the exclusion text comes instead.
    assert await call(server, "attachment_text", chat=CLIENT_X.chat_id, messages=[5]) == (
        True,
        CHAT_EXCLUDED,
    )
    assert fake.calls == [] or all(name != "attachment_facts" for name, _ in fake.calls)


async def test_text_lines_indented_four_spaces(server: MCPServer) -> None:
    """2.1, ninth criterion (row h): the injected "#99" line stays indented by four spaces and
    only the real block line of message 78 starts with "#"."""
    is_error, text = await ask(server, [78])
    assert not is_error
    lines = text.split("\n")
    assert f"    {INJECTED_LINE}" in lines
    assert [line for line in lines if line.startswith("#")] == ["#78  2026-12-18 09:45  Anna Test"]
    assert lines[-1] == link(78)


# Changed on purpose by spec 035: XLSX is read now, so the file of message 74 is "data.xls".
async def test_2_2_first_xlsx_is_unsupported_and_not_fetched(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.2, first criterion (row g): data.xls shows its label and the type line; no fetch."""
    is_error, text = await ask(server, [74])
    assert not is_error
    assert text.split("\n")[2:] == [
        "#74  2026-12-18 09:30  Anna Test",
        "  [file: data.xls]",
        f"  {errors.TYPE_NOT_SUPPORTED}",
        link(74),
    ]
    assert fetches(fake) == []


async def test_unsupported_type_no_fetch(server: MCPServer, fake: FakeTelegram) -> None:
    """Row g, by name: an unsupported type is never fetched."""
    await ask(server, [74])
    assert fetches(fake) == []
    assert any(name == "attachment_facts" for name, _ in fake.calls)


async def test_2_2_second_photo_and_text_message_have_no_file(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.2, second criterion: 75 ("[photo]") and 76 ("Thanks") say there is no file."""
    _, text = await ask(server, [75, 76])
    assert text.split("\n")[2:] == [
        "#76  2026-12-18 09:38  Anna Test",
        "  Thanks",
        f"  {errors.NO_FILE}",
        link(76),
        "",
        "#75  2026-12-18 09:35  Anna Test",
        "  [photo]",
        f"  {errors.NO_FILE}",
        link(75),
    ]
    assert fetches(fake) == []


async def test_2_2_third_25_mb_file_is_too_large(server: MCPServer, fake: FakeTelegram) -> None:
    """2.2, third criterion: huge.pdf (25 MB) is too large, no fetch."""
    _, text = await ask(server, [77])
    assert f"  {errors.TOO_BIG}" in text.split("\n")
    assert fetches(fake) == []


async def test_2_3_first_missing_lines_after_the_block(server: MCPServer) -> None:
    """2.3, first criterion: 70, 500 and 400 give message 70, then the two lines in order."""
    _, text = await ask(server, [70, 500, 400])
    lines = text.split("\n")
    assert lines[0] == formatting.HEADER
    assert lines[-3:] == [
        "",
        f"#500: {NO_NUMBER}",
        f"#400: {NO_NUMBER}",
    ]
    assert lines[2].startswith("#70  ")


async def test_2_3_second_only_missing_has_no_header(server: MCPServer) -> None:
    """2.3, second criterion: only message 500 gives its line and no untrusted header."""
    assert await ask(server, [500]) == (False, f"#500: {NO_NUMBER}")


# --- Slice 2: PDF and DOCX, read by the real child process -------------------------------------


async def test_2_1_first_message_70_block_word_for_word(server: MCPServer) -> None:
    """2.1, first criterion: the header, then exactly the block of the example, then the link."""
    is_error, text = await ask(server, [70])
    assert not is_error
    assert text.split("\n") == [
        formatting.HEADER,
        "",
        "#70  2026-12-18 09:12  Anna Test",
        "  [file: contract.pdf]",
        "  File: PDF, 2 pages, 84 KB",
        "  Attachment text (characters 1–66 of 66):",
        "    [page 1]",
        "    Payment is due in 30 days.",
        "    [page 2]",
        "    Signed by both sides.",
        link(70),
    ]


async def test_2_1_third_message_72_docx_lines(server: MCPServer) -> None:
    """2.1, third criterion: "File: DOCX, 12 KB", then the two lines in order."""
    is_error, text = await ask(server, [72])
    assert not is_error
    assert text.split("\n") == [
        formatting.HEADER,
        "",
        "#72  2026-12-18 09:20  Anna Test",
        "  [file: report.docx]",
        "  File: DOCX, 12 KB",
        "  Attachment text (characters 1–36 of 36):",
        "    Quarter results are good.",
        "    North | 12",
        link(72),
    ]


async def test_pdf_with_one_page_says_1_page(server: MCPServer, fake: FakeTelegram) -> None:
    """Amendment iii: "1 page" for a one-page PDF (message 94 has one page)."""
    _, text = await ask(server, [94])
    assert "  File: PDF, 1 page, 1 KB" in text.split("\n")


async def test_2_2_fourth_scan_has_no_text(server: MCPServer) -> None:
    """2.2, fourth criterion: scan.pdf (message 73)."""
    _, text = await ask(server, [73])
    assert text.split("\n")[2:] == [
        "#73  2026-12-18 09:25  Anna Test",
        "  [file: scan.pdf]",
        f"  {errors.NO_TEXT_PDF}",  # changed on purpose by spec 066
        link(73),
    ]


async def test_2_2_fifth_locked_pdf(server: MCPServer) -> None:
    """2.2, fifth criterion: locked.pdf (message 90)."""
    _, text = await ask(server, [90])
    assert f"  {errors.PASSWORD}" in text.split("\n")
    assert "Attachment text" not in text


async def test_2_2_sixth_fake_pdf_is_not_a_pdf(server: MCPServer) -> None:
    """2.2, sixth criterion: fake.pdf (message 91) holds a plain note."""
    _, text = await ask(server, [91])
    assert f"  {errors.COULD_NOT_READ}" in text.split("\n")
    assert "This is only a note." not in text


async def test_docx_bomb_refused_within_time(server: MCPServer) -> None:
    """2.2, seventh criterion: bomb.docx (message 92, under 1 MB, over 100 MB opened) gets the
    "too large once opened" line within 35 seconds."""
    began = time.monotonic()
    _, text = await ask(server, [92])
    assert time.monotonic() - began < 35
    assert f"  {errors.TOO_BIG_OPENED}" in text.split("\n")


async def test_2_2_eighth_link_embedded_file_and_picture_are_not_followed(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.2, eighth criterion: message 93 shows its page text only, and Telegram is asked for
    nothing that the plain PDF of message 70 does not ask for (only the download)."""
    await ask(server, [70])
    plain = {name for name, _ in fake.calls}
    fake.calls.clear()
    _, text = await ask(server, [93])
    assert "    Hello" in text.split("\n")
    for secret in ("link.test", "secret-address", "EMBEDDED-FILE-SECRET", "attached.txt"):
        assert secret not in text
    assert {name for name, _ in fake.calls} == plain
    assert len(fetches(fake)) == 1


async def test_2_2_ninth_author_property_is_not_shown(server: MCPServer) -> None:
    """2.2, ninth criterion: message 94 shows "Hello" and not the author "Boris Test"."""
    _, text = await ask(server, [94])
    assert "    Hello" in text.split("\n")
    assert "Boris Test" not in text.replace("Anna Test", "")


# Slice 3: long files (functional 2.1 tenth criterion, all of 2.4). Messages 80 to 82 hold
# 45,000 characters each; every line starts with its own number and the file name.


def shown_text(answer: str) -> str:
    """The attachment text lines of a one-block answer with the indent taken off."""
    lines = answer.split("\n")
    first = next(i for i, line in enumerate(lines) if line.startswith("  Attachment text"))
    end = next(
        i for i, line in enumerate(lines) if i > first and line and not line.startswith("    ")
    )
    return "\n".join(line[4:] for line in lines[first + 1 : end])


def long1() -> str:
    return long_text("long1.txt", injected=True)


async def test_2_1_tenth_80_81_82_leave_out_the_oldest(server: MCPServer) -> None:
    is_error, text = await ask(server, [80, 81, 82])
    assert not is_error
    assert len(text) < 40_000
    lines = text.split("\n")
    assert [line.split()[0] for line in lines if line.startswith("#")] == ["#82", "#81"]
    assert lines.count("  Attachment text (characters 1–15,000 of 45,000):") == 2
    assert lines[-1] == "Not shown, because the answer is full: messages 80. Ask for them again."


async def test_2_4_first_label_and_more_text_line(server: MCPServer) -> None:
    is_error, text = await ask(server, [80])
    assert not is_error
    lines = text.split("\n")
    assert "  Attachment text (characters 1–15,000 of 45,000):" in lines
    assert lines[-2:] == [
        "  More text follows. Ask again with start 15,001 to read the next part.",
        link(80),
    ]


async def test_2_4_second_and_third_parts_follow_without_gap_or_repeat(
    server: MCPServer,
) -> None:
    whole = long1()
    parts = []
    for start, label, more in (
        (1, "1–15,000", True),
        (15_001, "15,001–30,000", True),
        (30_001, "30,001–45,000", False),
    ):
        is_error, text = await ask(server, [80], start=start)
        assert not is_error
        assert f"  Attachment text (characters {label} of 45,000):" in text.split("\n")
        assert ("More text follows" in text) is more
        parts.append(shown_text(text))
    assert parts[1][0] == whole[15_000]  # the character that followed the first part
    assert "".join(parts) == whole
    assert [len(p) for p in parts] == [15_000, 15_000, 15_000]


async def test_2_4_fourth_start_after_the_end(server: MCPServer) -> None:
    is_error, text = await ask(server, [80], start=50_000)
    assert not is_error
    assert (
        "  The start position is after the end of the text. The text has 45,000 characters."
        in text.split("\n")
    )
    assert "Attachment text" not in text


async def test_2_4_fifth_start_with_two_numbers_no_request(
    server: MCPServer, fake: FakeTelegram
) -> None:
    await refused(
        server, [80, 81], "A start position can be used with one message number only.", start=15_001
    )
    assert fake.calls == []


@pytest.mark.parametrize("start", [0, -3])
async def test_2_4_sixth_bad_start_no_request(
    server: MCPServer, fake: FakeTelegram, start: int
) -> None:
    await refused(server, [80], "The start position must be a whole number above 0.", start=start)
    assert fetches(fake) == []
    assert fake.calls == []


async def test_one_letter_lines_file_stays_under_the_limit(server: MCPServer) -> None:
    is_error, text = await ask(server, [83])
    assert not is_error
    assert len(text) < 40_000
    lines = text.split("\n")
    label = next(line for line in lines if line.startswith("  Attachment text"))
    last = int(label.split("–")[1].split(" ")[0].replace(",", ""))
    assert f"  More text follows. Ask again with start {last + 1:,} to read the next part." in lines


# --- slice 4: failed delivery, the 30-second limit (scaled to 0.3 s), waits and Premium -------

SMALL = 0.3  # the scaled limit; the fake delays are 0.4 s (too slow) and 0.01 s (fast)
BOUND = SMALL + 1.0  # the answer comes within the limit plus the time to stop and format


@pytest.fixture
def small_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service, "attachment_text", functools.partial(service.attachment_text, budget=SMALL)
    )


@pytest.fixture
def skipped_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits Telegram asked for, for a server made with `skip_into`: each one moves the clock
    of the limit at once. The limit is 10 s, less than a wait of 20 s, so a file is read only
    when the wait does not count; the real time left is enough for a slow computer."""
    waits: list[float] = []
    monkeypatch.setattr(
        service,
        "attachment_text",
        functools.partial(
            service.attachment_text, budget=10.0, clock=lambda: time.monotonic() + sum(waits)
        ),
    )
    return waits


def skip_into(waits: list[float]) -> Callable[[float], Awaitable[None]]:
    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    return sleep


def delay(fake: FakeTelegram, number: int, seconds: float) -> None:
    key = (ANNA_SCENE.chat_id, number)
    fake.files[key] = FakeFile(fake.files[key].content, delay=seconds)


def fetched_numbers(fake: FakeTelegram) -> list[object]:
    return [args[1] for args in fetches(fake)]


async def test_2_2_last_failed_delivery_of_71_and_70_is_read(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.2, last criterion: Telegram fails to deliver 71; 71 shows its own line, 70 is read."""
    fake.files[(ANNA_SCENE.chat_id, 71)] = FakeFile(b"x", fail=TgError("FileReferenceExpired"))
    is_error, text = await ask(server, [70, 71])
    assert not is_error
    lines = text.split("\n")
    assert f"  {errors.FILE_NOT_DELIVERED}" in lines
    assert "Attachment text" not in "\n".join(
        lines[: lines.index(f"  {errors.FILE_NOT_DELIVERED}")]
    )
    assert "    Payment is due in 30 days." in lines


async def test_2_5_first_no_premium_same_block_and_no_extra_get_me(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.5, first criterion: the answer is the same block with or without Premium. Every tool
    connects with one `get_me`; the tool adds none beyond what `read_messages` makes."""
    _, text = await ask(server, [71])
    assert "Premium" not in text
    ask_gets = [n for n, _ in fake.calls if n == "get_me"]
    fake.calls.clear()
    await call(server, "read_messages", chat=ANNA_SCENE.chat_id)
    read_gets = [n for n, _ in fake.calls if n == "get_me"]
    assert len(ask_gets) == len(read_gets) == 1


async def test_2_5_second_wait_of_20_seconds_is_waited_out(
    fake: FakeTelegram, tmp_path: Path, skipped_waits: list[float]
) -> None:
    """2.5, second criterion: a wait of 20 s is waited out and the file is read, although the
    limit is 10 s."""
    server = build_server(lambda _creds: fake, skip_into(skipped_waits), lists(tmp_path))
    fake.sequences["fetch_file"] = [FloodWait(20), None]
    is_error, text = await ask(server, [71])
    assert not is_error and "    Buy milk" in text.split("\n")
    assert skipped_waits == [20] and len(fetches(fake)) == 2


async def test_2_5_third_wait_of_90_seconds_ends_the_call(
    server: MCPServer, fake: FakeTelegram, small_budget: None
) -> None:
    """2.5, third criterion: a wait of 90 s ends the call with the wait text and no block."""
    fake.sequences["fetch_file"] = [FloodWait(90)]
    is_error, text = await ask(server, [70, 71])
    assert is_error is True
    # The shared wait time format (`waits.format_wait`) rounds 60 seconds or more up to whole
    # minutes; the criterion is "2 minutes".
    assert text == errors.mcp_wait_long("2 minutes")
    assert formatting.HEADER not in text and "#71" not in text


async def test_2_5_fourth_71_slow_then_70_both_get_the_time_notice(
    server: MCPServer, fake: FakeTelegram, small_budget: None
) -> None:
    """2.5, fourth criterion: 71 takes 0.4 s (limit 0.3 s); 71 and 70 both show the time notice,
    and 71 was fetched first."""
    delay(fake, 71, 0.4)
    began = time.monotonic()
    _, text = await ask(server, [70, 71])
    assert time.monotonic() - began < BOUND
    lines = text.split("\n")
    assert lines.count(f"  {errors.NOT_READ_TIME}") == 2
    assert "Attachment text" not in text
    assert fetched_numbers(fake) == [71]


async def test_2_5_fifth_71_fast_then_70_slow(
    server: MCPServer, fake: FakeTelegram, small_budget: None
) -> None:
    """2.5, fifth criterion: 71 takes 0.01 s and 70 takes 0.4 s; 71 shows its text, 70 the
    time notice."""
    delay(fake, 71, 0.01)
    delay(fake, 70, 0.4)
    began = time.monotonic()
    _, text = await ask(server, [70, 71])
    assert time.monotonic() - began < BOUND
    lines = text.split("\n")
    assert "    Buy milk" in lines
    assert lines.count(f"  {errors.NOT_READ_TIME}") == 1
    assert lines.index("    Buy milk") < lines.index(f"  {errors.NOT_READ_TIME}")
    assert fetched_numbers(fake) == [71, 70]


# Slice 5: functional 2.6 and the first three criteria of 2.7 (privacy, nothing kept).
NOT_OPEN = "This chat is not open yet. The owner has not opened it."


def no_download(fake: FakeTelegram) -> bool:
    return not [n for n, _ in fake.calls if n in ("attachment_facts", "fetch_file")]


async def test_2_6_first_excluded_client_project_x(fake: FakeTelegram, tmp_path: Path) -> None:
    """2.6, first criterion: "Client Project X" is excluded and holds file message 5."""
    server = serve(fake, lists(tmp_path, excluded=f"{CLIENT_X.chat_id} Client Project X\n"))
    assert await call(server, "attachment_text", chat=CLIENT_X.chat_id, messages=[5]) == (
        True,
        CHAT_EXCLUDED,
    )
    assert no_download(fake)


async def test_2_6_second_closed_new_client_y(fake: FakeTelegram, tmp_path: Path) -> None:
    """2.6, second criterion: "New Client Y" (file message 3) is closed in review mode."""
    add_privacy_scene(fake)
    late = fake.dialogs.pop(fake.dialogs.index(NEW_CLIENT_Y))
    server = serve(fake, lists(tmp_path, opened="mode: review\n"))
    assert not (await call(server, "read_messages", chat=ANNA_SCENE.chat_id))[0]  # review day
    fake.add_chat(late)
    answer = await call(server, "attachment_text", chat=NEW_CLIENT_Y.chat_id, messages=[3])
    assert answer == (True, NOT_OPEN)
    assert no_download(fake)


async def test_2_6_third_chat_not_found(server: MCPServer, fake: FakeTelegram) -> None:
    """2.6, third criterion: "@no_such_chat_test" is not found."""
    answer = await call(server, "attachment_text", chat="@no_such_chat_test", messages=[1])
    assert answer == (True, "Chat not found: @no_such_chat_test.")
    assert no_download(fake)


async def test_2_6_fourth_public_channel_not_joined(fake: FakeTelegram, tmp_path: Path) -> None:
    """2.6, fourth criterion: "@test_channel" PDF message 10 is read, still not joined."""
    add_privacy_scene(fake)
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "attachment_text", chat="@test_channel", messages=[10])
    assert not is_error and "Payment is due in 30 days." in text
    assert fake.public["test_channel"].joined is False
    assert TEST_CHANNEL_SCENE.joined is False
    assert not any(word in name for name, _ in fake.calls for word in ("join", "leave", "send"))


async def test_2_6_fifth_protected_chat_message_14(tmp_path: Path) -> None:
    """2.6, fifth criterion: "Trip Group Test" is a protected chat; message 14 is not read."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    add_scene(fake)
    add_privacy_scene(fake, trip_protected=True)
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "attachment_text", chat=TRIP_GROUP.chat_id, messages=[14])
    assert not is_error
    assert f"  {errors.PROTECTED_MESSAGE}" in text.split("\n")
    assert "Payment is due" not in text
    assert [n for n, _ in fake.calls if n == "fetch_file"] == []


async def test_2_6_sixth_protected_message_13(fake: FakeTelegram, tmp_path: Path) -> None:
    """2.6, sixth criterion: message 13 is protected while "Anna Test" is not."""
    add_privacy_scene(fake)
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[13])
    assert not is_error
    assert f"  {errors.PROTECTED_MESSAGE}" in text.split("\n")
    assert "Payment is due" not in text
    assert [n for n, _ in fake.calls if n == "fetch_file"] == []


async def test_2_6_seventh_file_with_a_timer_message_15(fake: FakeTelegram, tmp_path: Path) -> None:
    """2.6, seventh criterion: message 15 has a timer; its file is not opened."""
    add_privacy_scene(fake)
    server = serve(fake, lists(tmp_path))
    is_error, text = await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[15])
    assert not is_error
    assert f"  {errors.HAS_TIMER}" in text.split("\n")
    assert [n for n, _ in fake.calls if n == "fetch_file"] == []


async def test_2_1_hidden_sender_boris_in_trip_group(fake: FakeTelegram, tmp_path: Path) -> None:
    """2.1 (hidden sender): message 12 in "Trip Group Test" is by "Boris Test", whose one-to-one
    chat is excluded: the sender reads "a hidden sender", the text shows, "Boris Test" is absent."""
    add_privacy_scene(fake)
    server = serve(fake, lists(tmp_path, excluded=f"{BORIS_SCENE.chat_id} Boris Test\n"))
    is_error, text = await call(server, "attachment_text", chat=TRIP_GROUP.chat_id, messages=[12])
    assert not is_error
    assert "#12  2026-12-18 08:12  a hidden sender" in text.split("\n")
    assert "Payment is due in 30 days." in text
    assert "Boris Test" not in text


def holders(root: Path) -> list[Path]:
    """The files under `root` that hold the file's text or its name."""
    return [
        p
        for p in root.rglob("*")
        if p.is_file()
        and (b"Payment is due" in p.read_bytes() or b"contract.pdf" in p.read_bytes())
    ]


async def test_2_7_first_nothing_written_to_disk(
    fake: FakeTelegram, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.7, first criterion: with a temporary home and temporary folder, one request for 70 leaves
    the same listing and no file holds "Payment is due" or "contract.pdf"."""
    home, temp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir()
    temp.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TMPDIR", str(temp))
    server = serve(fake, lists(tmp_path / "reader"))

    def listing() -> dict[str, tuple[int, int]]:
        return {
            str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(tmp_path.rglob("*"))
        }

    before = listing()
    is_error, text = await ask(server, [70])
    assert not is_error and "Payment is due" in text
    assert listing() == before
    assert holders(tmp_path) == []


async def test_2_7_second_a_second_request_downloads_again(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.7, second criterion: asking for 70 again records a second download."""
    await ask(server, [70])
    await ask(server, [70])
    assert len(fetches(fake)) == 2


async def test_2_7_third_only_reading_requests_plus_the_download(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.7, third criterion: with unread messages, only reading's kinds plus the download."""
    unread = unread_chat(ANNA_SCENE.chat_id, ANNA_SCENE.kind, "Anna Test", count=4)
    fake.dialogs = [unread if c.chat_id == ANNA_SCENE.chat_id else c for c in fake.dialogs]
    is_error, _ = await ask(server, [70])
    assert not is_error
    kinds = {name for name, _ in fake.calls}
    reading = {
        "connect",
        "get_me",
        "list_dialogs",
        "list_folders",
        "resolve_public",
        "read_messages",
    }
    assert kinds <= reading | {"attachment_facts", "fetch_file", "disconnect"}, kinds
    assert not [
        k for k in kinds if any(w in k for w in ("mark", "send", "edit", "delete", "forward"))
    ]
    assert fake.write_requests == []


async def test_2_1_twelfth_reading_messages_shows_the_label_only_and_sends_no_download(
    server: MCPServer, fake: FakeTelegram
) -> None:
    """2.1, last criterion (slice 7): reading the newest messages of "Anna Test" shows message 70
    as "[file: contract.pdf]" with no attachment text, and no download request is sent."""
    is_error, text = await call(server, "read_messages", chat=ANNA_SCENE.chat_id)
    assert not is_error
    lines = text.split("\n")
    assert "  [file: contract.pdf]" in lines
    assert "Attachment text" not in text
    assert "Payment is due" not in text
    assert fetches(fake) == []
    assert [n for n, _ in fake.calls if n == "attachment_facts"] == []


# --- spec 035: XLSX and PPTX ---------------------------------------------------------------------
# @spec: 035-spreadsheets-and-presentations

XLSX_BLOCK = [
    "#101  2026-12-18 11:00  Anna Test",
    "  [file: budget.xlsx]",
    "  File: XLSX, 2 sheets, 12 KB",
    "  Attachment text (characters 1–137 of 137):",
    "    [sheet: Q1]",
    "    Row 1: A=Item | B=Cost",
    "    Row 2: A=Rent | B=1200",
    "    Row 3: A=Total | B=1200",
    "    Row 4: C=2026-12-18",
    "    Row 5: A=Notes",
    "    [sheet: Q2] (hidden)",
]
PPTX_BLOCK = [
    "#102  2026-12-18 11:05  Anna Test",
    "  [file: deck.pptx]",
    "  File: PPTX, 3 slides, 12 KB",
    "  Attachment text (characters 1–108 of 108):",
    "    [slide 1]",
    "    Plan",
    "    First step",
    "    Second step",
    "    [slide 2] (hidden)",
    "    [slide 3]",
    "    End",
    "    Row 1: A | B",
    "    Notes: Remember the demo",
]


@pytest.fixture
def office_fake(fake: FakeTelegram) -> FakeTelegram:
    add_office_scene(fake)
    return fake


@pytest.fixture
def office(office_fake: FakeTelegram, tmp_path: Path) -> MCPServer:
    return serve(office_fake, lists(tmp_path))


async def shown(server: MCPServer, *numbers: int, **args: object) -> list[str]:
    """The lines of a successful answer."""
    is_error, text = await ask(server, list(numbers), **args)
    assert not is_error, text
    return text.split("\n")


async def notice_of(fake: FakeTelegram, tmp_path: Path, name: str, content: bytes) -> list[str]:
    """The lines of the answer for one new file message 110."""
    add_office_file(fake, 110, name, content)
    return await shown(serve(fake, lists(tmp_path)), 110)


async def test_035_xlsx_block(office: MCPServer) -> None:
    """AC1.1"""
    assert await shown(office, 101) == [formatting.HEADER, "", *XLSX_BLOCK, link(101)]


async def test_035_pptx_block(office: MCPServer) -> None:
    """AC1.2"""
    assert await shown(office, 102) == [formatting.HEADER, "", *PPTX_BLOCK, link(102)]


async def test_035_newest_first(office: MCPServer) -> None:
    """AC1.3"""
    lines = await shown(office, 101, 102)
    assert [line.split()[0] for line in lines if line.startswith("#")] == ["#102", "#101"]


@pytest.mark.parametrize(("number", "name"), [(103, "old.xls"), (104, "old.ppt")])
async def test_035_old_formats_no_download(
    office: MCPServer, office_fake: FakeTelegram, number: int, name: str
) -> None:
    """AC1.4"""
    lines = await shown(office, number)
    assert lines[3:5] == [
        f"  [file: {name}]",
        "  This file type is not supported. The reader can read PDF, DOCX, XLSX, PPTX and text "
        "files (txt, md, csv, tsv, json, log).",
    ]
    assert fetches(office_fake) == []


async def test_035_four_numbers(office: MCPServer, office_fake: FakeTelegram) -> None:
    """AC1.5"""
    await refused(office, [101, 102, 103, 104], GIVE)
    assert fetches(office_fake) == []


async def test_035_read_messages_no_download(office: MCPServer, office_fake: FakeTelegram) -> None:
    """AC1.6"""
    is_error, text = await call(office, "read_messages", chat=ANNA_SCENE.chat_id)
    assert not is_error
    assert "[file: budget.xlsx]" in text and "Attachment text" not in text
    assert "Rent" not in text
    assert fetches(office_fake) == []


async def test_035_cell_values(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC1.7: each value by the rules of functional 2.1."""
    rows = [
        files.row(1, files.cell("A1", "0.15", s=1), files.cell("B1", "#N/A", t="e")),
        files.row(2, files.cell("A2", "1", t="b"), files.cell("B2", "44912.5", s=2)),
        files.row(3, files.cell("A3", "0.5625", s=3), files.cell("B3", "44912", s=4)),
        files.row(4, files.text_cell("A4", "a|b&#10;c"), files.cell("D5")),
        files.row(5, files.cell("D5", "7")),
    ]
    data = files.xlsx(
        [("V", "", files.worksheet(*rows))],
        xfs=[0, 10, 22, 21, 164],
        formats={164: "dd.mm.yyyy"},
        date1904=True,
    )
    lines = await notice_of(fake, tmp_path, "values.xlsx", data)
    assert lines[6:12] == [
        "    [sheet: V]",
        "    Row 1: A=0.15 | B=#N/A",
        "    Row 2: A=TRUE | B=2026-12-18 12:00:00",
        "    Row 3: A=13:30:00 | B=2026-12-18",
        "    Row 4: A=a\\|b c",
        "    Row 5: D=7",
    ]


async def test_035_slide_order_and_group(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC1.8"""
    data = files.pptx(
        {
            1: files.slide(files.shape("Last")),
            2: files.slide(files.group(files.shape("In a group"))),
        },
        order=[2, 1],
    )
    lines = await notice_of(fake, tmp_path, "order.pptx", data)
    assert lines[6:10] == ["    [slide 1]", "    In a group", "    [slide 2]", "    Last"]


@pytest.mark.parametrize("name", ["locked.xlsx"])
async def test_035_locked_xlsx(fake: FakeTelegram, tmp_path: Path, name: str) -> None:
    """AC2.1: known only after the one download."""
    lines = await notice_of(fake, tmp_path, name, files.ole_password_file())
    assert f"  {errors.PASSWORD}" in lines
    assert len(fetches(fake)) == 1


async def test_035_locked_pptx(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC2.2"""
    lines = await notice_of(fake, tmp_path, "locked.pptx", files.ole_password_file())
    assert f"  {errors.PASSWORD}" in lines
    assert len(fetches(fake)) == 1


@pytest.mark.parametrize("name", ["fake.xlsx", "fake.pptx"])
async def test_035_fake_files(fake: FakeTelegram, tmp_path: Path, name: str) -> None:
    """AC2.3"""
    lines = await notice_of(fake, tmp_path, name, files.utf8_text("just a plain note"))
    assert f"  {errors.COULD_NOT_READ}" in lines


@pytest.mark.parametrize(
    ("name", "build"), [("bomb.xlsx", files.bomb_xlsx), ("bomb.pptx", files.bomb_pptx)]
)
async def test_035_bombs_in_time(
    fake: FakeTelegram, tmp_path: Path, name: str, build: Callable[[], bytes]
) -> None:
    """AC2.4"""
    data = build()
    assert len(data) < 1024 * 1024
    began = time.monotonic()
    lines = await notice_of(fake, tmp_path, name, data)
    assert time.monotonic() - began < 35
    assert f"  {errors.TOO_BIG_OPENED}" in lines


async def test_035_formula_without_value(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC2.5"""
    sheet = files.worksheet(files.row(1, files.cell("A1", f="SUM(B1:C1)")))
    lines = await notice_of(fake, tmp_path, "f.xlsx", files.xlsx([("S", "", sheet)]))
    assert "    Row 1: A==SUM(B1:C1)" in lines


async def test_035_failed_delivery(office: MCPServer, office_fake: FakeTelegram) -> None:
    """AC2.6"""
    office_fake.files[(ANNA_SCENE.chat_id, 101)] = FakeFile(b"x", fail=TgError("Expired"))
    lines = await shown(office, 101, 102)
    assert f"  {errors.FILE_NOT_DELIVERED}" in lines
    assert "    Notes: Remember the demo" in lines


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("empty.xlsx", files.xlsx([("S", "", files.worksheet())])),
        ("empty.pptx", files.pptx({1: files.slide()})),
    ],
    ids=["xlsx", "pptx"],
)
async def test_035_no_text(fake: FakeTelegram, tmp_path: Path, name: str, data: bytes) -> None:
    """AC2.7"""
    lines = await notice_of(fake, tmp_path, name, data)
    assert "  This file has no text the reader can read." in lines


@pytest.mark.parametrize("name", ["macro.xlsm", "macro.pptm"])
async def test_035_macro_files(fake: FakeTelegram, tmp_path: Path, name: str) -> None:
    """AC2.8"""
    lines = await notice_of(fake, tmp_path, name, files.budget_xlsx())
    assert f"  {errors.TYPE_NOT_SUPPORTED}" in lines
    assert fetches(fake) == []


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
async def test_035_dtd_utf8_and_utf16(fake: FakeTelegram, tmp_path: Path, encoding: str) -> None:
    """AC2.9"""
    part = '<!DOCTYPE x [<!ENTITY a "boom">]><worksheet>&a;</worksheet>'.encode(encoding)
    data = files.xlsx([("S", "", "")], extra={"xl/worksheets/sheet1.xml": part})
    lines = await notice_of(fake, tmp_path, "dtd.xlsx", data)
    assert f"  {errors.COULD_NOT_READ}" in lines


async def test_035_missing_numbers(office: MCPServer) -> None:
    """AC3.1"""
    lines = await shown(office, 101, 500, 400)
    assert lines[2 : 2 + len(XLSX_BLOCK)] == XLSX_BLOCK
    assert lines[-2:] == [f"#500: {NO_NUMBER}", f"#400: {NO_NUMBER}"]


async def test_035_only_missing(office: MCPServer) -> None:
    """AC3.2"""
    assert await shown(office, 500) == [f"#500: {NO_NUMBER}"]


def long_sheet() -> tuple[bytes, str]:
    """A spreadsheet whose shown text holds exactly 45,000 characters, and that text."""
    values = [f"{n:04}" + "v" * 86 for n in range(1, 400)]
    text = "[sheet: L]" + "".join(f"\nRow {n}: A={v}" for n, v in enumerate(values, start=1))
    values.append("w" * (45_000 - len(text) - len("\nRow 400: A=")))
    text += f"\nRow 400: A={values[-1]}"
    rows = [files.row(n, files.text_cell(f"A{n}", v)) for n, v in enumerate(values, start=1)]
    return files.xlsx([("L", "", files.worksheet(*rows))]), text


async def long_part(fake: FakeTelegram, tmp_path: Path, start: int | None) -> tuple[str, str]:
    """The answer for the long sheet from `start`, and the whole text of the sheet."""
    data, whole = long_sheet()
    assert len(whole) == 45_000
    add_office_file(fake, 110, "long.xlsx", data)
    args = {} if start is None else {"start": start}
    is_error, answer = await ask(serve(fake, lists(tmp_path)), [110], **args)
    assert not is_error
    return answer, whole


async def test_035_long_sheet_first_part(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC4.1"""
    answer, whole = await long_part(fake, tmp_path, None)
    assert "  Attachment text (characters 1–15,000 of 45,000):" in answer.split("\n")
    assert answer.split("\n")[-2] == (
        "  More text follows. Ask again with start 15,001 to read the next part."
    )
    assert shown_text(answer) == whole[:15_000]


async def test_035_long_sheet_second_part(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC4.2"""
    answer, whole = await long_part(fake, tmp_path, 15_001)
    assert "  Attachment text (characters 15,001–30,000 of 45,000):" in answer.split("\n")
    assert shown_text(answer) == whole[15_000:30_000]


async def test_035_long_sheet_last_part(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC4.3"""
    answer, whole = await long_part(fake, tmp_path, 30_001)
    assert "  Attachment text (characters 30,001–45,000 of 45,000):" in answer.split("\n")
    assert "More text follows" not in answer
    assert shown_text(answer) == whole[30_000:]


async def test_035_start_after_end(fake: FakeTelegram, tmp_path: Path) -> None:
    """AC4.4"""
    answer, _ = await long_part(fake, tmp_path, 50_000)
    assert (
        "  The start position is after the end of the text. The text has 45,000 characters."
        in answer.split("\n")
    )


async def test_035_start_two_messages(office: MCPServer, office_fake: FakeTelegram) -> None:
    """AC4.5"""
    await refused(
        office,
        [101, 102],
        "A start position can be used with one message number only.",
        start=5,
    )
    assert fetches(office_fake) == []


@pytest.mark.parametrize("start", [0, -3])
async def test_035_start_not_whole(
    office: MCPServer, office_fake: FakeTelegram, start: int
) -> None:
    """AC4.6"""
    await refused(office, [101], "The start position must be a whole number above 0.", start=start)
    assert fetches(office_fake) == []


async def test_035_no_premium(office: MCPServer, office_fake: FakeTelegram) -> None:
    """AC5.1"""
    office_fake.me = replace(office_fake.me, premium=True)
    with_premium = await shown(office, 101)
    office_fake.me = replace(office_fake.me, premium=False)
    without = await shown(office, 101)
    assert without == with_premium
    assert "Premium" not in "\n".join(without)


async def test_035_wait_20(
    office_fake: FakeTelegram, tmp_path: Path, skipped_waits: list[float]
) -> None:
    """AC5.2"""
    server = build_server(lambda _creds: office_fake, skip_into(skipped_waits), lists(tmp_path))
    office_fake.sequences["fetch_file"] = [FloodWait(20), None]
    assert XLSX_BLOCK[-1] in await shown(server, 101)
    assert skipped_waits == [20]


async def test_035_wait_90(
    office: MCPServer, office_fake: FakeTelegram, small_budget: None
) -> None:
    """AC5.3"""
    office_fake.sequences["fetch_file"] = [FloodWait(90)]
    assert await ask(office, [101]) == (True, errors.mcp_wait_long("2 minutes"))


async def test_035_time_ran_out(
    office: MCPServer, office_fake: FakeTelegram, small_budget: None
) -> None:
    """AC5.4, scaled: 102 takes longer than the budget, so 101 is not started."""
    delay(office_fake, 102, 0.4)
    delay(office_fake, 101, 0.01)
    began = time.monotonic()
    lines = await shown(office, 101, 102)
    assert time.monotonic() - began < BOUND
    assert lines.count(f"  {errors.NOT_READ_TIME}") == 2
    assert fetched_numbers(office_fake) == [102]
