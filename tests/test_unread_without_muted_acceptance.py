"""Whole-feature acceptance tests for spec 007, through the in-process MCP server.

@spec: 007-unread-overview-without-muted
@regression

These tests prove each acceptance criterion of the functional spec at the outer boundary: the MCP
tool `unread_chats` built by `build_server`, a scripted FakeTelegram, the in-memory keyring and a
temporary exclusion list. Expected texts are written out from the functional spec, not taken from
`errors.py`. Helpers come from the spec 006 acceptance file.

Criterion -> test (18 criteria; "real account" = only the owner's account can show it, the nearest
automated test is named):

 1 Muted channel and person, no option ... test_1_default_lists_only_the_person_and_counts_the_muted
 2 Same scene, muted chats included ... test_2_with_muted_included_both_are_listed_no_left_out_line
 3 Channel with no own setting, silent default ... test_3_a_channel_silent_by_default_is_left_out
 4 Silent default, own setting "not muted" ... test_4_own_not_muted_setting_beats_a_silent_default
 5 30 newest muted, 5 older not muted ... test_5_muted_chats_take_no_places
 6 25 not muted, 40 muted, no option ... test_6_twenty_lines_more_line_then_muted_line
 7 Same scene, muted included ... test_7_with_muted_included_the_more_line_counts_them
 8 Three muted, nothing else ... test_8_all_unread_muted_gives_nothing_left_text_and_the_line
 9 Muted groups, type "groups" ... test_9_nothing_left_with_a_limit_and_the_muted_line
10 Nothing unread at all ... test_10_nothing_unread_is_the_plain_text_only
11 No unread chat muted ... test_11_no_muted_chat_no_left_out_line
12 Type "channels" ... test_12_type_channels_counts_only_channels
13 Period of 24 hours ... test_13_period_limits_the_muted_count
14 Muted, marked unread by hand ... test_14_a_muted_chat_marked_unread_is_counted
15 Excluded muted chat ... test_15_an_excluded_muted_chat_is_not_counted
16 Chat named like the closing line ... test_16_a_chat_named_like_the_closing_line_stays_in_its_line
17 Real account, "what did I miss?" ... real account; nearest:
   test_17_the_default_answer_has_no_muted_status_word_and_ends_with_the_muted_line
18 Setup guide ... test_search_all_acceptance.py::
   test_the_setup_guide_describes_the_overview_of_unread_chats
   (checked there against the README; not repeated here)
"""

from pathlib import Path

from fakes import unread_chat
from test_unread_chats_acceptance import (  # noqa: F401 - signed_in is autouse
    CHAT_LINE,
    HEADER,
    NO_UNREAD,
    NO_UNREAD_LIMITED,
    ago,
    answer,
    chat_lines,
    exclusion_file,
    fake_with,
    many,
    person,
    signed_in,
)

from tg_reader.telegram.models import ChatKind, NotifyDefaults

LEFT_OUT_TAIL = " muted chats with unread messages were left out; ask to include muted chats."


def muted_channel(chat_id: int = -1001, name: str = "Test News", **kw: object) -> object:
    return unread_chat(chat_id, ChatKind.CHANNEL, name, count=9, mute=True, last=ago(hours=1), **kw)  # type: ignore[arg-type]


def muted_many(n: int, first: int, kind: ChatKind = ChatKind.GROUP, **kw: object) -> list[object]:
    return [
        unread_chat(first + i, kind, f"Test Muted {first + i}", count=1, mute=True, **kw)  # type: ignore[arg-type]
        for i in range(n)
    ]


async def test_1_default_lists_only_the_person_and_counts_the_muted() -> None:
    fake = fake_with(muted_channel(), person(2, "Test Friend", last=ago(hours=2)))
    text = await answer(fake)
    lines = chat_lines(text)
    assert len(lines) == 1
    assert "Test Friend" in lines[0]
    assert "Test News" not in text
    assert text.splitlines()[-1] == f"1{LEFT_OUT_TAIL}"


async def test_2_with_muted_included_both_are_listed_no_left_out_line() -> None:
    fake = fake_with(muted_channel(), person(2, "Test Friend", last=ago(hours=2)))
    text = await answer(fake, include_muted=True)
    lines = chat_lines(text)
    assert len(lines) == 2
    channel = next(ln for ln in lines if "Test News" in ln)
    assert channel.endswith("  muted")
    assert "were left out" not in text


async def test_3_a_channel_silent_by_default_is_left_out() -> None:
    fake = fake_with(unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, last=ago(hours=1)))
    fake.notify_defaults_value = NotifyDefaults(False, False, True)
    text = await answer(fake)
    assert "Test News" not in text
    assert text.splitlines()[-1].startswith("1 muted chats with unread messages were left out")


async def test_4_own_not_muted_setting_beats_a_silent_default() -> None:
    chat = unread_chat(-1001, ChatKind.CHANNEL, "Test News", count=3, mute=False, last=ago(hours=1))
    fake = fake_with(chat)
    fake.notify_defaults_value = NotifyDefaults(False, False, True)
    lines = chat_lines(await answer(fake))
    assert len(lines) == 1
    assert "Test News" in lines[0]
    assert "muted" not in lines[0]


async def test_5_muted_chats_take_no_places() -> None:
    newest = muted_many(30, 1000, last=ago(minutes=5))
    older = [
        unread_chat(2000 + i, ChatKind.PERSON, f"Test Open {i}", count=1, last=ago(days=2, hours=i))
        for i in range(5)
    ]
    text = await answer(fake_with(*newest, *older))
    assert len(chat_lines(text)) == 5
    assert "more chats have unread messages" not in text
    assert text.splitlines()[-1].startswith("30 muted chats with unread messages were left out")


async def test_6_twenty_lines_more_line_then_muted_line() -> None:
    fake = fake_with(*many(25), *muted_many(40, 5000, last=ago(days=1)))
    lines = (await answer(fake)).splitlines()
    assert len(chat_lines("\n".join(lines))) == 20
    assert lines[-2].startswith("5 more chats have unread messages")
    assert lines[-1].startswith("40 muted chats with unread messages were left out")


async def test_7_with_muted_included_the_more_line_counts_them() -> None:
    fake = fake_with(*many(25), *muted_many(40, 5000, last=ago(days=1)))
    lines = (await answer(fake, include_muted=True)).splitlines()
    assert len(chat_lines("\n".join(lines))) == 20
    assert lines[-1].startswith("45 more chats have unread messages")


async def test_8_all_unread_muted_gives_nothing_left_text_and_the_line() -> None:
    text = await answer(fake_with(*muted_many(3, 10, last=ago(hours=1))))
    assert text == f"{NO_UNREAD}\n3{LEFT_OUT_TAIL}"
    assert HEADER not in text


async def test_9_nothing_left_with_a_limit_and_the_muted_line() -> None:
    text = await answer(fake_with(*muted_many(2, 10, last=ago(hours=1))), chat_type="groups")
    first, second = text.splitlines()
    assert first == NO_UNREAD_LIMITED
    assert second == f"2{LEFT_OUT_TAIL}"


async def test_10_nothing_unread_is_the_plain_text_only() -> None:
    assert await answer(fake_with(person(1, count=0, last=ago(hours=1)))) == NO_UNREAD


async def test_11_no_muted_chat_no_left_out_line() -> None:
    text = await answer(fake_with(person(1), person(2, "Test Other")))
    assert len(chat_lines(text)) == 2
    assert "were left out" not in text


async def test_12_type_channels_counts_only_channels() -> None:
    fake = fake_with(
        unread_chat(-1, ChatKind.GROUP, "Test Muted Group", count=2, mute=True),
        muted_channel(-1002, "Test Muted Channel"),
        unread_chat(-1003, ChatKind.CHANNEL, "Test Open Channel", count=2, mute=False),
    )
    text = await answer(fake, chat_type="channels")
    lines = chat_lines(text)
    assert len(lines) == 1
    assert "Test Open Channel" in lines[0]
    assert text.splitlines()[-1].startswith("1 muted chats with unread messages were left out")


async def test_13_period_limits_the_muted_count() -> None:
    fake = fake_with(
        unread_chat(-1, ChatKind.GROUP, "Test Recent Muted", count=2, mute=True, last=ago(hours=1)),
        unread_chat(-2, ChatKind.GROUP, "Test Old Muted", count=2, mute=True, last=ago(days=3)),
    )
    text = await answer(fake, since_hours=24)
    assert text.splitlines()[-1].startswith("1 muted chats with unread messages were left out")


async def test_14_a_muted_chat_marked_unread_is_counted() -> None:
    chat = unread_chat(-1, ChatKind.GROUP, "Test Marked", count=0, marked_unread=True, mute=True)
    text = await answer(fake_with(chat))
    assert "Test Marked" not in text
    assert text.splitlines()[-1].startswith("1 muted chats with unread messages were left out")


async def test_15_an_excluded_muted_chat_is_not_counted(tmp_path: Path) -> None:
    secret = -1001000000099
    hidden = unread_chat(secret, ChatKind.GROUP, "Client Project X", count=4, mute=True)
    fake = fake_with(hidden, person(2, "Test Open", last=ago(hours=1)))
    text = await answer(fake, exclusion_file(tmp_path, f"{secret} Client Project X\n"))
    assert len(chat_lines(text)) == 1
    assert "Test Open" in text
    assert "Client Project X" not in text
    assert "were left out" not in text


async def test_16_a_chat_named_like_the_closing_line_stays_in_its_line() -> None:
    name = f"3{LEFT_OUT_TAIL}"
    text = await answer(fake_with(person(7, name)))
    assert name in text
    for line in text.splitlines():
        assert not line.startswith(name)
    (line,) = chat_lines(text)
    assert line.startswith(f"7  person  {name}")


async def test_17_the_default_answer_has_no_muted_status_word_and_ends_with_the_muted_line() -> (
    None
):
    fake = fake_with(
        muted_channel(-1, "Test News"),
        unread_chat(-2, ChatKind.GROUP, "Test Silent Group", count=2, last=ago(hours=2)),
        unread_chat(-3, ChatKind.CHANNEL, "Test Open Channel", count=2, mute=False),
        person(4, "Test Friend", last=ago(hours=3)),
    )
    fake.notify_defaults_value = NotifyDefaults(False, True, False)
    lines = (await answer(fake)).splitlines()
    assert lines[0] == HEADER
    chats = [ln for ln in lines if CHAT_LINE.match(ln)]
    assert len(chats) == 2
    for line in chats:
        assert "muted" not in line.split("  ")[3:]
    assert lines[-1] == f"2{LEFT_OUT_TAIL}"
