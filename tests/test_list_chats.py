"""`list_chats` (spec 060, AC-2 to AC-6): the chats, the filters and the wrong inputs."""

from pathlib import Path

import pytest
from list_chats_world import HEADER, call, chat, lists, numbers, scene

from tg_reader import errors
from tg_reader.telegram.models import ChatKind, NotifyDefaults


async def test_default_lists_the_20_newest_chats(tmp_path: Path) -> None:
    fake = scene(*(chat(n, minutes=n) for n in range(25, 0, -1)))
    text = await call(fake, lists(tmp_path))
    assert text.split("\n")[0] == HEADER
    assert numbers(text) == list(range(1, 21))
    assert text.split("\n")[-1].startswith("5 more chats. For the next part, ")


async def test_only_the_chat_list_and_mute_defaults_are_asked(tmp_path: Path) -> None:
    fake = scene(chat(1))
    await call(fake, lists(tmp_path))
    asked = {name for name, _ in fake.calls} - {"connect", "disconnect", "get_me"}
    assert asked == {"list_dialogs", "notify_defaults"}


@pytest.mark.parametrize(
    ("args", "answer"),
    [
        ({"limit": 0}, errors.ASK_FOR_ONE_CHAT),
        ({"limit": True}, "Give a number here, not true or false."),
        ({"chat_type": "bots"}, errors.BAD_CHAT_TYPE),
        ({"name": "Anna"}, "Unknown input: name. Nothing was done."),
    ],
)
async def test_wrong_inputs_are_refused_before_telegram(
    tmp_path: Path, args: dict[str, object], answer: str
) -> None:
    fake = scene(chat(1))
    try:
        text = await call(fake, lists(tmp_path), **args)
    except Exception as exc:  # the schema check raises in process
        text = str(exc)
    assert answer in text
    assert fake.calls == []


async def test_limit_above_100_is_read_as_100(tmp_path: Path) -> None:
    fake = scene(*(chat(n, minutes=n) for n in range(1, 106)))
    text = await call(fake, lists(tmp_path), limit=500)
    assert len(numbers(text)) == 100
    assert "\n5 more chats. " in text


@pytest.mark.parametrize(
    ("chat_type", "expected"),
    [("channels", [5]), ("people", [1, 2, 6]), ("groups", [3, 4])],
)
async def test_chat_type_keeps_one_type(
    tmp_path: Path, chat_type: str, expected: list[int]
) -> None:
    fake = scene(
        chat(1, ChatKind.PERSON, minutes=1),
        chat(2, ChatKind.BOT, minutes=2),
        chat(3, ChatKind.GROUP, minutes=3),
        chat(4, ChatKind.SUPERGROUP, minutes=4),
        chat(5, ChatKind.CHANNEL, minutes=5),
        chat(6, ChatKind.SAVED_MESSAGES, minutes=6),
    )
    assert numbers(await call(fake, lists(tmp_path), chat_type=chat_type)) == expected


@pytest.mark.parametrize(("archived", "expected"), [(True, [2]), (False, [1]), (None, [1, 2])])
async def test_archived_has_three_states(
    tmp_path: Path, archived: bool | None, expected: list[int]
) -> None:
    fake = scene(chat(1, minutes=1), chat(2, minutes=2, archived=True))
    text = await call(fake, lists(tmp_path), archived=archived)
    assert numbers(text) == expected
    assert ("archived" in text) is (2 in expected)


@pytest.mark.parametrize(("muted", "expected"), [(True, [2, 3]), (False, [1]), (None, [1, 2, 3])])
async def test_muted_has_three_states_also_by_type_default(
    tmp_path: Path, muted: bool | None, expected: list[int]
) -> None:
    fake = scene(
        chat(1, minutes=1),
        chat(2, minutes=2, mute=True),
        chat(3, ChatKind.CHANNEL, minutes=3),  # muted by the default of its type
    )
    fake.notify_defaults_value = NotifyDefaults(users=False, groups=False, channels=True)
    text = await call(fake, lists(tmp_path), muted=muted)
    assert numbers(text) == expected


async def test_chat_without_message_comes_last(tmp_path: Path) -> None:
    fake = scene(chat(1, minutes=None), chat(3, minutes=5), chat(2, minutes=5))
    text = await call(fake, lists(tmp_path))
    assert numbers(text) == [2, 3, 1]
    assert "last (none)" in text.split("\n")[-1]


async def test_the_two_empty_texts_have_no_header(tmp_path: Path) -> None:
    assert await call(scene(), lists(tmp_path)) == "No chats."
    assert await call(scene(chat(1)), lists(tmp_path), archived=True) == (
        "No chats with these filters."
    )


async def test_excluded_and_closed_chats_are_in_no_line_or_number(tmp_path: Path) -> None:
    fake = scene(*(chat(n, minutes=n) for n in (1, 2, 3)))
    text = await call(fake, lists(tmp_path, excluded="2\n"), limit=1)
    assert numbers(text) == [1]
    assert "\n1 more chat. " in text
