"""Spec 061, AC-16 to AC-18: checklists and their events, from the Telegram object to the
lines. Offline Telethon objects; synthetic names only.
"""

import dataclasses
import datetime
from pathlib import Path
from typing import Any

from fakes import FakeTelegram
from pinned_world import call, serve
from telethon.tl import types

from tg_reader import formatting, secrets_store
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo
from tg_reader.telegram.reader import _message_info

T0 = datetime.datetime(2026, 12, 19, 18, 0, tzinfo=datetime.UTC)
GROUP = ChatInfo(-1001234567891, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
SECRET = ChatInfo(555, ChatKind.PERSON, "Hidden Person Test", "hidden_person_test", False)
CLUB = ChatInfo(-1001234567892, ChatKind.SUPERGROUP, "Secret Club Test", "secret_club_test", False)


def _text(text: str, *entities: Any) -> types.TextWithEntities:
    return types.TextWithEntities(text=text, entities=list(entities))


def _item(number: int, text: str, *entities: Any) -> types.TodoItem:
    return types.TodoItem(id=number, title=_text(text, *entities))


def _raw(number: int, **fields: Any) -> Any:
    values: dict[str, Any] = {"id": number, "peer_id": types.PeerChannel(1234567891)}
    values |= {"date": T0, "message": ""}
    return types.Message(**values | fields)


def _event(number: int, action: Any) -> Any:
    reply = types.MessageReplyHeader(reply_to_msg_id=77)
    return types.MessageService(
        id=number, peer_id=types.PeerChannel(1234567891), date=T0, action=action, reply_to=reply
    )


def _checklist(
    items: list[types.TodoItem], done: tuple[int, ...] = (), title: Any = None
) -> MessageInfo:
    completions = [
        types.TodoCompletion(id=n, completed_by=types.PeerUser(SECRET.chat_id), date=T0)
        for n in done
    ]
    todo = types.TodoList(title=title or _text("Trip packing"), list=items)
    media = types.MessageMediaToDo(todo=todo, completions=completions or None)
    return _message_info(_raw(77, media=media), GROUP)


def _body(msg: MessageInfo) -> list[str]:
    return formatting.message_body(msg).split("\n")


def _marked(number: int, done: list[int], open_: list[int]) -> MessageInfo:
    action = types.MessageActionTodoCompletions(completed=done, incompleted=open_)
    return _message_info(_event(number, action), GROUP)


def test_a_checklist_as_in_the_spec() -> None:
    items = [_item(1, "Passports"), _item(2, "Tickets"), _item(4, "Umbrella")]
    assert _body(_checklist(items, done=(1,)))[:-1] == [
        "  [checklist: Trip packing]",
        "  1 of 3 items done",
        "    1. done: Passports",
        "    2. open: Tickets",
        "    4. open: Umbrella",
    ]


def test_an_item_text_cannot_imitate_the_state() -> None:
    lines = _body(_checklist([_item(1, "done: x\nviews: 9")]))
    assert "    1. open: done: x views: 9" in lines
    assert lines[1] == "  0 of 1 items done"


def test_a_long_checklist_is_shortened() -> None:
    items = [_item(n, "x" * 300) for n in range(1, 31)]
    body = "\n".join(_body(_checklist(items))[:-1])
    assert body.endswith("… [shortened]") and len(body) < 4_200


def test_the_events_as_in_the_spec() -> None:
    assert _body(_marked(80, [1], []))[:-1] == ["reply to 77", "  [checklist: marked done: item 1]"]
    assert "  [checklist: marked done: items 1, 3; marked open: item 2]" in _body(
        _marked(80, [1, 3], [2])
    )
    assert "  [checklist: marked open: items 2, 4]" in _body(_marked(80, [], [2, 4]))
    added = types.MessageActionTodoAppendTasks(list=[_item(4, "Umbrella")])
    info = _message_info(_event(81, added), GROUP)
    assert _body(info)[:-1] == ["reply to 77", '  [checklist: added 4. "Umbrella"]']


def test_at_most_five_added_texts_are_shown_and_each_is_cut() -> None:
    items = [_item(n, "y" * 250 if n == 4 else f"thing {n}") for n in range(4, 11)]
    info = _message_info(_event(81, types.MessageActionTodoAppendTasks(list=items)), GROUP)
    line = _body(info)[1]
    assert f'4. "{"y" * 200}… [shortened]"' in line
    assert line.endswith('8. "thing 8" and 2 more]') and "thing 9" not in line


def test_an_event_without_a_number_or_an_item_stays_a_service_message() -> None:
    for action in (
        types.MessageActionTodoCompletions(completed=[], incompleted=[]),
        types.MessageActionTodoAppendTasks(list=[]),
    ):
        info = _message_info(_event(80, action), GROUP)
        assert info.event is None and "  [service message]" in _body(info)


def test_the_person_who_marked_an_item_appears_nowhere() -> None:
    info = _checklist([_item(1, "Passports")], done=(1,))
    text = formatting.message_block(info)
    assert str(SECRET.chat_id) not in text and "Hidden Person" not in text
    assert str(SECRET.chat_id) not in repr(info)


def _hidden(words: str, address: str) -> types.MessageEntityTextUrl:
    return types.MessageEntityTextUrl(offset=0, length=len(words), url=address)


def test_a_hidden_address_gives_a_link_line() -> None:
    items = [_item(1, "tickets", _hidden("tickets", "https://example.org/t"))]
    title = _text("plan", _hidden("plan", "https://example.org/plan"))
    lines = _body(_checklist(items, title=title))
    found = [line for line in lines if line.startswith("Hidden link:")]
    assert len(found) == 2
    assert "https://example.org/plan" in found[0] and "https://example.org/t" in found[1]


async def test_an_address_of_an_excluded_chat_is_a_hidden_chat(tmp_path: Path) -> None:
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32, session="s"))
    address = "https://t.me/secret_club_test/3"
    listed = _checklist([_item(1, "join us", _hidden("join us", address))])
    added = types.MessageActionTodoAppendTasks(
        list=[_item(2, "and us", _hidden("and us", address))]
    )
    event = _message_info(_event(81, added), GROUP)
    fake = FakeTelegram()
    fake.dialogs = [GROUP, CLUB]
    fake.messages[GROUP.chat_id] = [event, listed]
    text = await call(
        serve(fake, tmp_path, f"{CLUB.chat_id}\n"), "read_messages", chat=GROUP.chat_id
    )
    assert "a hidden chat" in text and "secret_club_test" not in text
    assert "join us" in text and "and us" in text


def test_the_before_that_label_is_the_title() -> None:
    info = dataclasses.replace(_checklist([_item(1, "a")]), sender_name="Anna Test")
    assert formatting.message_label(info) == "[checklist: Trip packing]"


def test_a_payment_notice_stays_a_service_message() -> None:
    action = types.MessageActionPaymentSent(currency="XTR", total_amount=50)
    info = _message_info(_event(80, action), GROUP)
    assert "  [service message]" in _body(info)
