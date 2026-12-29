"""Telethon contract of spec 071: the request of the profile of a person and what the reader
keeps of its answer, against a real `TelegramClient` whose `__call__` records and answers.
Nothing connects.

@spec: 071-person-card
"""

import datetime
import logging
from dataclasses import fields
from typing import Any

import pytest
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions, types

from tg_reader.access import Access, parse
from tg_reader.errors import ChatNotFound, FloodWait, SessionEnded, TgError
from tg_reader.telegram.models import ChatInfo, ChatKind, PersonFacts
from tg_reader.telegram.reader import TelethonReader

T0 = datetime.datetime(2026, 12, 29, 12, 0, tzinfo=datetime.UTC)
IVAN = ChatInfo(2002, ChatKind.PERSON, "Ivan Test", "ivan_test", False)
PEER = types.InputPeerUser(2002, 9)
CANARY = "zebracanary"


class Stub(TelegramClient):  # type: ignore[misc]
    def __init__(self, answer: Any) -> None:
        super().__init__(StringSession(), 1, "0" * 32)
        self.answer = answer
        self.requests: list[Any] = []

    async def __call__(
        self, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None
    ) -> Any:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _reader(client: Stub) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers[IVAN.chat_id] = PEER
    return reader


def _readable() -> Any:
    return Access(parse("")).check(IVAN)


def _user(number: int = 2002, **kw: Any) -> types.User:
    return types.User(id=number, access_hash=9, first_name="Ivan", **kw)


def _full(number: int = 2002, about: str | None = "Designer", **kw: Any) -> types.UserFull:
    return types.UserFull(
        id=number,
        settings=types.PeerSettings(
            phone_country=CANARY, registration_month=CANARY, name_change_date=T0
        ),
        notify_settings=types.PeerNotifySettings(),
        common_chats_count=41,
        about=about,
        **kw,
    )


def _answer(full: types.UserFull | None = None, *users: types.User) -> types.users.UserFull:
    return types.users.UserFull(full_user=full or _full(), chats=[], users=list(users))


async def test_the_request_and_its_field() -> None:
    client = Stub(_answer(None, _user()))
    await _reader(client).person_facts(_readable())
    (request,) = client.requests
    assert isinstance(request, functions.users.GetFullUserRequest)
    assert request.id == types.InputUser(2002, 9)


async def test_what_is_kept() -> None:
    user = _user(
        contact=True,
        scam=True,
        username="ivan_test",
        usernames=[
            types.Username("ivan_test", active=True),  # the primary name again
            types.Username("ivan_shop_test", active=True),
            types.Username("old_test"),
        ],
    )
    facts = await _reader(Stub(_answer(None, user))).person_facts(_readable())
    assert facts == PersonFacts(
        about="Designer",
        contact=True,
        marks=("scam",),
        usernames=("ivan_test", "ivan_shop_test"),
    )


async def test_facts_that_are_left_out_never_leave_the_reader() -> None:
    assert {f.name for f in fields(PersonFacts)} == {"about", "contact", "marks", "usernames"}
    user = _user(
        phone=CANARY,
        status=types.UserStatusOffline(was_online=T0),
        lang_code=CANARY,
    )
    full = _full(
        birthday=types.Birthday(1, 2, 1990),
        personal_channel_id=777,
        private_forward_name=CANARY,
        business_location=types.BusinessLocation(address=CANARY),
        business_intro=types.BusinessIntro(title=CANARY, description=CANARY),
        note=types.TextWithEntities(CANARY, []),
    )
    facts = await _reader(Stub(_answer(full, user))).person_facts(_readable())
    assert CANARY not in repr(facts) and "1990" not in repr(facts) and "41" not in repr(facts)


@pytest.mark.parametrize("users", [[], [_user(min=True, contact=True, username="x_test")]])
async def test_no_full_user_entry(users: list[types.User]) -> None:
    facts = await _reader(Stub(_answer(None, *users))).person_facts(_readable())
    assert facts == PersonFacts(about="Designer", contact=None)


async def test_no_bio() -> None:
    facts = await _reader(Stub(_answer(_full(about=None), _user()))).person_facts(_readable())
    assert facts.about == "" and facts.contact is False


@pytest.mark.parametrize("answer", [_answer(_full(number=5)), types.users.Users([])])
async def test_an_unknown_answer(answer: Any) -> None:
    with pytest.raises(TgError) as raised:
        await _reader(Stub(answer)).person_facts(_readable())
    assert str(raised.value) == "UnknownAnswerType"


@pytest.mark.parametrize(
    ("error", "wanted"),
    [
        (errors.UserIdInvalidError(None), ChatNotFound),
        (errors.AuthKeyUnregisteredError(None), SessionEnded),
        (errors.FloodWaitError(None, capture=30), FloodWait),
        (errors.ChannelPrivateError(None), TgError),
    ],
)
async def test_errors(error: Exception, wanted: type[Exception]) -> None:
    with pytest.raises(wanted):
        await _reader(Stub(error)).person_facts(_readable())


async def test_an_empty_list_of_names_is_not_a_missing_entry() -> None:
    facts = await _reader(Stub(_answer(None, _user()))).person_facts(_readable())
    assert facts.usernames == ()
    facts = await _reader(Stub(_answer(None))).person_facts(_readable())
    assert facts.usernames is None


async def test_nothing_of_an_unknown_answer_reaches_the_error_or_a_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(TgError) as raised:
        await _reader(Stub(_answer(_full(number=5, about=CANARY)))).person_facts(_readable())
    assert CANARY not in caplog.text + repr(raised.value)


async def test_no_peer_sends_nothing() -> None:
    client = Stub(_answer())
    reader = TelethonReader(client)
    with pytest.raises(ChatNotFound):
        await reader.person_facts(_readable())
    assert client.requests == []
