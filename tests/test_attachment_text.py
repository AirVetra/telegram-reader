"""Spec 023, slice 1: the service `attachment_text` and the request validator (technical spec
2.1, 2.6, 2.7). Fake Telegram only; synthetic names.
"""

from dataclasses import replace
from pathlib import Path

import pytest
from attachment_files import utf8_text
from attachment_scene import ANNA_SCENE, add_scene, local
from default_access_world import CREDS, call, lists, serve
from fakes import FakeFile, FakeTelegram

from tg_reader import attachment_extract, errors, secrets_store, service
from tg_reader.errors import (
    ChatExcluded,
    FloodWait,
    InvalidInput,
    LongWait,
    Offline,
    SessionEnded,
    SignInInvalid,
    TgError,
)
from tg_reader.telegram.models import AttachmentFacts, ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

CLIENT_X = ChatInfo(-1001, ChatKind.GROUP, "Client Project X", None, False)
NEW_Y = ChatInfo(-1002, ChatKind.GROUP, "New Client Y", None, False)


@pytest.fixture
def fake() -> FakeTelegram:
    secrets_store.save(CREDS)
    f = FakeTelegram()
    add_scene(f)
    return f


def facts_calls(fake: FakeTelegram) -> list[int]:
    return [int(args[1]) for name, args in fake.calls if name == "attachment_facts"]  # type: ignore[call-overload]


def fetch_calls(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "fetch_file"]


async def run(
    fake: FakeTelegram,
    messages: list[int | float] | None,
    start: int | float | None = None,
    path: Path | None = None,
    **kwargs: object,
) -> service.AttachmentResult:
    async def no_sleep(_: float) -> None:
        return None

    waiter = FloodWaiter(no_sleep, lambda *_: None)
    return await service.attachment_text(
        ANNA_SCENE.chat_id,
        messages,
        start,
        lambda _creds: fake,
        waiter,
        path,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("messages", "start", "text"),
    [
        (None, None, errors.GIVE_MESSAGE_NUMBERS),
        ([], None, errors.GIVE_MESSAGE_NUMBERS),
        ([0], None, errors.GIVE_MESSAGE_NUMBERS),
        ([-5], None, errors.GIVE_MESSAGE_NUMBERS),
        ([2.5], None, errors.GIVE_MESSAGE_NUMBERS),
        ([True], None, errors.GIVE_MESSAGE_NUMBERS),
        ([float("nan")], None, errors.GIVE_MESSAGE_NUMBERS),
        ([1, 2, 3, 4], None, errors.GIVE_MESSAGE_NUMBERS),
        ([70, 70, 70, 70], None, errors.GIVE_MESSAGE_NUMBERS),  # a number given twice counts twice
        # The numbers come first, then the start value, then "one message only".
        ([0], 0, errors.GIVE_MESSAGE_NUMBERS),
        ([1, 2, 3, 4], 0, errors.GIVE_MESSAGE_NUMBERS),
        ([70, 71], 0, errors.START_NOT_WHOLE),  # the value text wins over the count text
        ([70], -3, errors.START_NOT_WHOLE),
        ([70], 1.5, errors.START_NOT_WHOLE),
        ([70, 71], 15001, errors.START_ONE_MESSAGE),
    ],
)
def test_validator_order(
    messages: list[int | float] | None, start: float | None, text: str
) -> None:
    with pytest.raises(InvalidInput) as info:
        service.validate_attachment_request(messages, start)
    assert info.value.text == text


def test_validator_accepts_and_orders() -> None:
    query = service.validate_attachment_request([70, 71.0, 74], None)
    assert query.numbers == (74, 71, 70)
    assert query.start is None
    # The same number twice with a start position counts as one message number.
    assert service.validate_attachment_request([70, 70], 15001).start == 15001


async def test_bad_request_refused_before_any_connection(fake: FakeTelegram) -> None:
    with pytest.raises(InvalidInput):
        await run(fake, [1, 2, 3, 4])
    assert fake.calls == []


async def test_numbers_checked_before_exclusion(fake: FakeTelegram, tmp_path: Path) -> None:
    """Row b: 4 numbers in an excluded chat give the numbers text, not the exclusion text."""
    path = lists(tmp_path, excluded=f"{ANNA_SCENE.chat_id}\n")
    with pytest.raises(InvalidInput) as info:
        await run(fake, [1, 2, 3, 4], path=path)
    assert info.value.text == errors.GIVE_MESSAGE_NUMBERS
    with pytest.raises(ChatExcluded):
        await run(fake, [71], path=path)


async def test_excluded_chat_refused_no_request(fake: FakeTelegram, tmp_path: Path) -> None:
    """Row a: an excluded chat is refused and nothing is asked about a message or a file."""
    server = serve(fake, lists(tmp_path, excluded=f"{ANNA_SCENE.chat_id}\n"))
    is_error, text = await call(server, "attachment_text", chat=ANNA_SCENE.chat_id, messages=[71])
    assert (is_error, text) == (True, errors.CHAT_EXCLUDED)
    assert facts_calls(fake) == [] and fetch_calls(fake) == []


async def test_closed_chat_refused_no_request(fake: FakeTelegram, tmp_path: Path) -> None:
    """Row a: a chat the review gate keeps closed is refused with no request."""
    server = serve(fake, lists(tmp_path, opened="mode: review\n"))
    assert not (await call(server, "read_messages", chat=ANNA_SCENE.chat_id))[0]  # seeds the record
    fake.add_chat(NEW_Y)
    fake.messages[NEW_Y.chat_id] = [MessageInfo(3, local(9, 0), "Anna Test", None, "")]
    is_error, text = await call(server, "attachment_text", chat=NEW_Y.chat_id, messages=[3])
    assert (is_error, text) == (True, errors.CHAT_NOT_OPEN)
    assert facts_calls(fake) == [] and fetch_calls(fake) == []


async def test_lookups_newest_first_and_numbers_once(fake: FakeTelegram) -> None:
    result = await run(fake, [70, 71, 71])
    assert facts_calls(fake) == [71, 70]
    assert [item.message.id for item in result.items] == [71, 70]


async def test_missing_numbers_highest_first_with_no_fetch(fake: FakeTelegram) -> None:
    result = await run(fake, [400, 500, 2**31])
    assert result.missing == (2**31, 500, 400)
    assert 2**31 not in facts_calls(fake)  # cannot exist: no request
    assert facts_calls(fake) == [500, 400]


async def test_no_fetch_for_unsupported_too_large_or_no_file(fake: FakeTelegram) -> None:
    result = await run(fake, [75, 76, 74])
    big = await run(fake, [77])
    assert fetch_calls(fake) == []
    assert [item.notice for item in result.items] == [
        errors.NO_FILE,
        errors.NO_FILE,
        errors.TYPE_NOT_SUPPORTED,
    ]
    assert big.items[0].notice == errors.TOO_BIG


# Changed on purpose by spec 035: the file name was "data.xlsx".
async def test_protection_checked_before_type(fake: FakeTelegram) -> None:
    """Row d: a protected message that is also an unsupported type shows the protection text."""
    key = (ANNA_SCENE.chat_id, 74)
    old = fake.facts[key]
    fake.facts[key] = AttachmentFacts(old.message, True, "data.xls", 8192, True, False)
    result = await run(fake, [74])
    assert result.items[0].notice == errors.PROTECTED_MESSAGE
    assert fetch_calls(fake) == []


async def test_text_file_is_fetched_once_with_the_cap(fake: FakeTelegram) -> None:
    result = await run(fake, [71])
    assert fetch_calls(fake) == [(ANNA_SCENE.chat_id, 71, 20 * 1024 * 1024)]
    part = result.items[0].part
    assert part is not None
    assert (part.text, part.first, part.last, part.total, part.more) == (
        "Buy milk\nCall Boris",
        1,
        19,
        19,
        False,
    )
    assert part.size == 19


# Changed on purpose by spec 023 slice 2 (was test_pdf_and_docx_are_unreadable_until_slice_2_and_
# not_fetched): with no extractor given, PDF and DOCX are fetched and read in the child process.
async def test_default_extractor_is_the_child_and_the_pdf_is_fetched(fake: FakeTelegram) -> None:
    result = await run(fake, [70])
    part = result.items[0].part
    assert part is not None
    assert part.text.startswith("[page 1]\nPayment is due in 30 days.")
    assert (part.pages, part.size, part.first, part.last, part.total) == (2, 86_016, 1, 66, 66)
    assert len(fetch_calls(fake)) == 1


async def test_injected_extractor_gets_the_pdf(fake: FakeTelegram) -> None:
    seen: list[tuple[str, bytes, int]] = []

    async def extractor(
        kind: str, data: bytes, start: int, remaining: float
    ) -> attachment_extract.Extracted:
        seen.append((kind, data, start))
        return attachment_extract.Extracted("hello", 2)

    result = await run(fake, [70], extractor=extractor)
    assert seen == [("pdf", fake.files[(ANNA_SCENE.chat_id, 70)].content, 1)]
    part = result.items[0].part
    assert part is not None and part.text == "hello" and part.pages == 2


@pytest.mark.parametrize(
    ("content", "notice"),
    [
        (utf8_text("a") + b"\xff\xfe\xfa", errors.COULD_NOT_READ),  # not UTF-8
        (b"", errors.start_after_end(0)),
        (b"x" * (20 * 1024 * 1024 + 1), errors.TOO_BIG),  # larger than Telegram said
    ],
)
async def test_bad_content_notices(fake: FakeTelegram, content: bytes, notice: str) -> None:
    fake.files[(ANNA_SCENE.chat_id, 71)] = FakeFile(content)
    result = await run(fake, [71])
    assert result.items[0].notice == notice


async def test_start_after_the_end_notice(fake: FakeTelegram) -> None:
    result = await run(fake, [71], 50)
    assert result.items[0].notice == errors.start_after_end(19)


async def test_names_follow_the_hidden_rules(fake: FakeTelegram, tmp_path: Path) -> None:
    """The senders of the items go through `hide_excluded_names` (functional 2.6)."""
    boris = ChatInfo(43, ChatKind.PERSON, "Boris Test", "boris_test", False)
    fake.dialogs.append(boris)
    old = fake.facts[(ANNA_SCENE.chat_id, 71)]
    message = replace(old.message, sender_name="Boris Test", sender_source=boris)
    fake.facts[(ANNA_SCENE.chat_id, 71)] = replace(old, message=message)
    path = lists(tmp_path, excluded=f"{boris.chat_id}\n")
    result = await run(fake, [71], path=path)
    assert result.items[0].message.sender_name == "a hidden sender"


def test_start_with_two_numbers_refused() -> None:
    """Functional 2.4: a start position goes with exactly one different message number."""
    with pytest.raises(InvalidInput) as info:
        service.validate_attachment_request([80, 81], 15_001)
    assert info.value.text == errors.START_ONE_MESSAGE


# --- slice 4: the time budget, waits and files Telegram does not deliver ----------------------

SMALL = 0.3  # the budget in these tests; fake delays are 0.4 s (too slow) and 0.01 s (fast)
NOT_READ = errors.NOT_READ_TIME


def slow(fake: FakeTelegram, number: int, delay: float) -> None:
    key = (ANNA_SCENE.chat_id, number)
    fake.files[key] = replace(fake.files[key], delay=delay)


def notices(result: service.AttachmentResult) -> dict[int, str | None]:
    return {item.message.id: item.notice for item in result.items}


async def test_wait_not_counted_in_budget(fake: FakeTelegram) -> None:
    """Row m: a wait of 20 s that Telegram asks for does not use the 0.3 s budget (the fake clock
    moves by the wait while the waiter sleeps)."""
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    slow(fake, 71, 0.01)  # the fetch really takes a moment, so a spent budget would cut it
    fake.sequences["fetch_file"] = [FloodWait(20), None]
    waiter = FloodWaiter(sleep, lambda *_: None)
    result = await service.attachment_text(
        ANNA_SCENE.chat_id,
        [71],
        None,
        lambda _creds: fake,
        waiter,
        clock=lambda: now[0],
        budget=SMALL,
    )
    assert now[0] == 20
    assert result.items[0].part is not None
    assert len(fetch_calls(fake)) == 2


async def test_later_files_get_time_notice(fake: FakeTelegram) -> None:
    """Row n: 71 is too slow, so 71 and 70 both get the time notice and 70 is not fetched."""
    slow(fake, 71, 0.4)
    result = await run(fake, [70, 71], budget=SMALL)
    assert notices(result) == {71: NOT_READ, 70: NOT_READ}
    assert [args[1] for args in fetch_calls(fake)] == [71]


async def test_finished_files_keep_their_text(fake: FakeTelegram) -> None:
    slow(fake, 70, 0.4)
    result = await run(fake, [70, 71], budget=SMALL)
    assert notices(result) == {71: None, 70: NOT_READ}
    assert result.items[0].part is not None


async def test_files_fetched_newest_first(fake: FakeTelegram) -> None:
    """Row o: the files are fetched from the highest number down, left-out blocks included."""
    await run(fake, [80, 82, 81])
    assert [args[1] for args in fetch_calls(fake)] == [82, 81, 80]


@pytest.mark.parametrize(
    "error",
    [
        TgError("FileReferenceExpired"),
        TgError("FileIdInvalid"),
        Offline("Offline"),
        TgError("SomethingElse"),
    ],
)
async def test_failed_delivery_notice_and_the_rest_are_read(
    fake: FakeTelegram, error: TgError
) -> None:
    fake.files[(ANNA_SCENE.chat_id, 71)] = FakeFile(b"x", fail=error)
    result = await run(fake, [70, 71])
    assert notices(result)[71] == errors.FILE_NOT_DELIVERED
    assert result.items[1].part is not None


async def test_long_wait_ends_the_call(fake: FakeTelegram) -> None:
    fake.sequences["fetch_file"] = [FloodWait(90)]
    with pytest.raises(LongWait):
        await run(fake, [71])


async def test_session_ended_while_fetching_is_sign_in_invalid(fake: FakeTelegram) -> None:
    fake.sequences["fetch_file"] = [SessionEnded("x")]
    with pytest.raises(SignInInvalid):
        await run(fake, [71])
