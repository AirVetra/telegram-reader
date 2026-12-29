import asyncio
import datetime
import inspect
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import readable_world as world
from fakes import FakeTelegram
from telethon import errors, utils
from telethon.tl import functions, types
from telethon.tl.custom import Forward
from telethon.tl.custom import Message as CustomMessage

from tg_reader import platforms
from tg_reader.access import Access, FolderRule, Readable, parse
from tg_reader.errors import (
    LOST_IN_SEARCH,
    POSTS_WORDS_CANNOT_SEND_ONCE,
    POSTS_WORDS_NEED_PREMIUM,
    ApiKeysRejected,
    CodeExpired,
    CodeWrong,
    FloodWait,
    InvalidInput,
    NextPartExpired,
    NotAnswering,
    Offline,
    PaidSearchRefused,
    PasswordWrong,
    PhoneRejected,
    PhoneUnregistered,
    QrExpired,
    SessionEnded,
    SignInLimited,
    TgError,
    mcp_message_for,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import (
    CallInfo,
    CallResult,
    ChatInfo,
    ChatKind,
    EventInfo,
    EventKind,
    GlobalPage,
    Me,
    MessageInfo,
    MessagePage,
    NotifyDefaults,
    OutboxRead,
    Person,
    PostsCursor,
    PostsPage,
    PostsQuota,
    QrToken,
    SearchCursor,
    UnreadState,
    message_link,
)
from tg_reader.telegram.reader import (
    TelegramPort,
    TelethonReader,
    _finish_init,
    connect_client,
    translate,
)


def _rpc(cls: type[errors.RPCError]) -> errors.RPCError:
    return cls(request=None)


def test_fake_satisfies_port() -> None:
    port: TelegramPort = FakeTelegram()
    assert port is not None
    # Spec 017: the two new methods have the port's exact signatures.
    for name in ("messages_up_to", "messages_after"):
        fake_sig = inspect.signature(getattr(FakeTelegram, name))
        assert fake_sig == inspect.signature(getattr(TelegramPort, name))
        assert fake_sig == inspect.signature(getattr(TelethonReader, name))
    # Changed on purpose by spec 018: the new method `topic_titles` has the port's signature.
    # Old test: the loop above only.
    fake_sig = inspect.signature(FakeTelegram.topic_titles)
    assert fake_sig == inspect.signature(TelegramPort.topic_titles)
    assert fake_sig == inspect.signature(TelethonReader.topic_titles)


def test_connect_client_settings() -> None:
    reader = connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""))
    client = reader._client  # type: ignore[attr-defined]
    assert client.flood_sleep_threshold == 0
    assert client._connection_retries == 1
    assert client._init_request.device_model == platforms.device_model()


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (_rpc(errors.PhoneCodeInvalidError), CodeWrong),
        (_rpc(errors.PhoneCodeExpiredError), CodeExpired),
        (_rpc(errors.PasswordHashInvalidError), PasswordWrong),
        (_rpc(errors.PhoneNumberInvalidError), PhoneRejected),
        (_rpc(errors.PhoneNumberBannedError), PhoneRejected),
        (_rpc(errors.PhoneNumberUnoccupiedError), PhoneUnregistered),
        (_rpc(errors.ApiIdInvalidError), ApiKeysRejected),
        (_rpc(errors.ConnectionApiIdInvalidError), ApiKeysRejected),
        (_rpc(errors.PhoneNumberFloodError), SignInLimited),
        (_rpc(errors.SendCodeUnavailableError), SignInLimited),
        (ConnectionError("x"), Offline),
        (OSError("x"), Offline),
        (TimeoutError(), Offline),
        # Telethon's words when its own retries are used up.
        (ValueError("Request was unsuccessful 6 time(s)"), NotAnswering),
        (_rpc(errors.ChatAdminRequiredError), TgError),
    ],
)
async def test_errors_are_translated(raised: Exception, expected: type[TgError]) -> None:
    client = MagicMock()
    client.send_code_request = AsyncMock(side_effect=raised)
    with pytest.raises(expected) as info:
        await TelethonReader(client).send_code("+10000001234")
    assert type(info.value) is expected
    assert info.value.__cause__ is raised


async def test_another_value_error_is_not_translated() -> None:
    client = MagicMock()
    client.send_code_request = AsyncMock(side_effect=ValueError("a mistake of our own"))
    with pytest.raises(ValueError, match="a mistake of our own"):
        await TelethonReader(client).send_code("+10000001234")


@pytest.mark.parametrize(
    "kind", [errors.ServerError, errors.RpcCallFailError, errors.TimedOutError]
)
async def test_a_server_error_that_stays_is_not_answering(
    monkeypatch: pytest.MonkeyPatch, kind: type[errors.RPCError]
) -> None:
    """The real retry loop of Telethon, so a change of its words is seen here."""
    reader = connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""))
    client = reader._client  # type: ignore[attr-defined]
    sent: list[object] = []
    error = _rpc(kind) if kind is errors.RpcCallFailError else kind(None, "TEST", 500)

    def send(request: object, ordered: bool = False) -> asyncio.Future[object]:
        sent.append(request)
        future: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        future.set_exception(error)
        return future

    monkeypatch.setattr(client, "_sender", MagicMock(send=send))
    monkeypatch.setattr("telethon.client.users.asyncio.sleep", AsyncMock())
    with pytest.raises(NotAnswering):
        await reader.list_folders()
    assert len(sent) > 1


async def test_flood_wait_carries_seconds() -> None:
    client = MagicMock()
    client.send_code_request = AsyncMock(
        side_effect=errors.FloodWaitError(request=None, capture=42)
    )
    with pytest.raises(FloodWait) as info:
        await TelethonReader(client).send_code("+10000001234")
    assert info.value.seconds == 42


async def test_other_rpc_error_keeps_name() -> None:
    client = MagicMock()
    client.send_code_request = AsyncMock(side_effect=_rpc(errors.ChatAdminRequiredError))
    with pytest.raises(TgError) as info:
        await TelethonReader(client).send_code("+10000001234")
    assert info.value.error_name == "ChatAdminRequired"


async def test_get_me_returns_none_when_session_ended() -> None:
    client = AsyncMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    client.get_me = AsyncMock(return_value=None)  # what Telethon answers to any 401
    assert await TelethonReader(client).get_me() is None


async def test_get_me_fills_user_id() -> None:
    client = MagicMock()
    client.is_user_authorized = AsyncMock(return_value=True)
    client.get_me = AsyncMock(return_value=_user(123456789, phone="1"))
    me = await TelethonReader(client).get_me()
    assert me is not None and me.user_id == 123456789


async def test_get_me_fills_username() -> None:
    # Changed on purpose by spec 031: `Me` gains `username` (the owner's own @name).
    client = MagicMock()
    client.is_user_authorized = AsyncMock(return_value=True)
    client.get_me = AsyncMock(return_value=_user(123456789, username="test_user"))
    me = await TelethonReader(client).get_me()
    assert me is not None and me.username == "test_user"


async def test_get_me_offline_is_not_none() -> None:
    client = MagicMock()
    client.get_me = AsyncMock(side_effect=ConnectionError("x"))
    with pytest.raises(Offline):
        await TelethonReader(client).get_me()


async def test_sign_in_code_returns_none_when_password_needed() -> None:
    client = MagicMock()
    client.sign_in = AsyncMock(side_effect=_rpc(errors.SessionPasswordNeededError))
    assert await TelethonReader(client).sign_in_code("+1", "1", "h") is None


@pytest.mark.parametrize(
    ("method", "raised", "expected"),
    [
        ("sign_in_code", errors.PhoneCodeInvalidError, CodeWrong),
        ("sign_in_code", errors.PhoneCodeExpiredError, CodeExpired),
        ("sign_in_code", errors.PhoneNumberUnoccupiedError, PhoneUnregistered),
        ("sign_in_password", errors.PasswordHashInvalidError, PasswordWrong),
        ("send_code", errors.PhoneNumberInvalidError, PhoneRejected),
        ("send_code", errors.PhoneNumberBannedError, PhoneRejected),
        ("send_code", errors.ApiIdInvalidError, ApiKeysRejected),
        ("send_code", errors.ConnectionApiIdInvalidError, ApiKeysRejected),
        ("send_code", errors.PhoneNumberFloodError, SignInLimited),
        ("send_code", errors.SendCodeUnavailableError, SignInLimited),
    ],
)
async def test_real_telethon_errors_through_the_method_that_raises_them(
    method: str, raised: type[errors.RPCError], expected: type[TgError]
) -> None:
    client = MagicMock()
    client.send_code_request = AsyncMock(side_effect=_rpc(raised))
    client.sign_in = AsyncMock(side_effect=_rpc(raised))
    reader = TelethonReader(client)
    calls = {
        "send_code": lambda: reader.send_code("+10000001234"),
        "sign_in_code": lambda: reader.sign_in_code("+10000001234", "1", "h"),
        "sign_in_password": lambda: reader.sign_in_password("pw"),
    }
    with pytest.raises(expected) as info:
        await calls[method]()
    assert type(info.value) is expected


@pytest.mark.parametrize("raised", [ConnectionError("x"), OSError("x"), TimeoutError()])
async def test_connect_failures_become_offline(raised: Exception) -> None:
    client = MagicMock()
    client.connect = AsyncMock(side_effect=raised)
    with pytest.raises(Offline):
        await TelethonReader(client).connect()


# --- list_dialogs ----------------------------------------------------------


def _dialog(
    entity: object,
    name: str,
    *,
    unread_count: int = 0,
    mentions: int = 0,
    date: datetime.datetime | None = None,
    unread_mark: bool | None = None,
    notify_settings: types.PeerNotifySettings | None = None,
) -> MagicMock:
    dialog = MagicMock()
    dialog.entity = entity
    dialog.id = utils.get_peer_id(entity)
    dialog.name = name
    dialog.unread_count = unread_count
    dialog.unread_mentions_count = mentions
    dialog.date = date
    dialog.dialog = SimpleNamespace(unread_mark=unread_mark, notify_settings=notify_settings)
    return dialog


def _user(uid: int, **kw: object) -> types.User:
    kw.setdefault("access_hash", 1)
    return types.User(id=uid, first_name="U", **kw)  # type: ignore[arg-type]


def _chat(cid: int, **kw: object) -> types.Chat:
    return types.Chat(
        id=cid,
        title="G",
        photo=types.ChatPhotoEmpty(),
        participants_count=3,
        date=None,
        version=1,
        **kw,  # type: ignore[arg-type]
    )


def _channel(cid: int, **kw: object) -> types.Channel:
    return types.Channel(
        id=cid,
        title="C",
        photo=types.ChatPhotoEmpty(),
        date=None,
        access_hash=1,
        **kw,  # type: ignore[arg-type]
    )


def _client_with(main: list[MagicMock], archive: list[MagicMock]) -> MagicMock:
    calls: list[dict[str, object]] = []

    def iter_dialogs(**kwargs: object) -> object:
        calls.append(kwargs)
        items = main if kwargs["folder"] == 0 else archive

        async def gen() -> AsyncIterator[MagicMock]:
            for item in items:
                yield item

        return gen()

    client = MagicMock()
    client.iter_dialogs = MagicMock(side_effect=iter_dialogs)
    client.iter_calls = calls
    return client


async def test_list_dialogs_main_then_archive_with_ignore_migrated() -> None:
    client = _client_with(
        [_dialog(_user(1), "Alice")],
        [_dialog(_channel(5, broadcast=True, username="news"), "News")],
    )
    result = await TelethonReader(client).list_dialogs()
    assert client.iter_calls == [
        {"folder": 0, "ignore_migrated": False},
        {"folder": 1, "ignore_migrated": False},
    ]
    assert [(c.chat_id, c.archived, c.username) for c in result] == [
        (1, False, None),
        (-1000000000005, True, "news"),
    ]


async def test_list_dialogs_skips_deactivated_left_and_migrated() -> None:
    client = _client_with(
        [
            _dialog(_chat(1, deactivated=True), "Dead"),
            _dialog(_chat(2, left=True), "Left"),
            _dialog(_chat(3, migrated_to=types.InputChannel(9, 1)), "Old"),
            _dialog(_channel(4, left=True, megagroup=True), "Left super"),
            _dialog(_chat(5), "Kept"),
        ],
        [],
    )
    result = await TelethonReader(client).list_dialogs()
    assert [c.name for c in result] == ["Kept"]


async def test_list_dialogs_removes_duplicates_keeping_first() -> None:
    client = _client_with(
        [_dialog(_user(1), "Alice")],
        [_dialog(_user(1), "Alice"), _dialog(_user(2), "Bob")],
    )
    result = await TelethonReader(client).list_dialogs()
    assert [(c.chat_id, c.archived) for c in result] == [(1, False), (2, True)]


async def test_list_dialogs_maps_every_kind() -> None:
    client = _client_with(
        [
            _dialog(_user(1, is_self=True), "Saved"),
            _dialog(_user(2, bot=True), "Helper"),
            _dialog(_user(3), "Person"),
            _dialog(_chat(4), "Group"),
            _dialog(_channel(5, megagroup=True), "Super"),
            _dialog(_channel(6, broadcast=True), "Channel"),
        ],
        [],
    )
    result = await TelethonReader(client).list_dialogs()
    assert [(c.chat_id, str(c.kind)) for c in result] == [
        (1, "saved messages"),
        (2, "bot"),
        (3, "person"),
        (-4, "group"),
        (-1000000000005, "supergroup"),
        (-1000000000006, "channel"),
    ]


async def test_list_dialogs_translates_errors() -> None:
    client = MagicMock()
    client.iter_dialogs = MagicMock(side_effect=ConnectionError("x"))
    with pytest.raises(Offline):
        await TelethonReader(client).list_dialogs()


async def test_list_dialogs_unauthorized_is_session_ended() -> None:
    client = MagicMock()
    client.iter_dialogs = MagicMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await TelethonReader(client).list_dialogs()


async def test_fake_list_dialogs_returns_scripted_chats() -> None:
    fake = FakeTelegram()
    fake.dialogs = [ChatInfo(1, ChatKind.PERSON, "A", None, False)]
    assert await fake.list_dialogs() == fake.dialogs


async def test_upgraded_group_is_listed_once_with_its_supergroup_number() -> None:
    # A stub that ignores `ignore_migrated` and returns BOTH the old group and the supergroup.
    old = _dialog(_chat(10, migrated_to=types.InputChannel(20, 1)), "Club")
    new = _dialog(_channel(20, megagroup=True), "Club")
    client = _client_with([old, new], [])
    result = await TelethonReader(client).list_dialogs()
    assert [(c.chat_id, str(c.kind), c.name) for c in result] == [
        (-1000000000020, "supergroup", "Club")
    ]


# --- QR sign-in ------------------------------------------------------------

_QR_URL = "tg://login?token=SYNTHETIC-TOKEN"


def _qr_stub(seconds: float = 30.0) -> MagicMock:
    qr = MagicMock()
    qr.url = _QR_URL
    qr.expires = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=seconds)
    qr.recreate = AsyncMock()
    qr.wait = AsyncMock(
        return_value=types.User(id=1, first_name="Test", last_name="User", phone="1")
    )
    return qr


def _qr_client(qr: MagicMock) -> MagicMock:
    client = MagicMock()
    client.qr_login = AsyncMock(return_value=qr)
    return client


async def test_qr_start_first_call_uses_qr_login_then_recreate() -> None:
    qr = _qr_stub()
    client = _qr_client(qr)
    reader = TelethonReader(client)
    first = await reader.qr_start()
    assert client.qr_login.await_count == 1
    qr.recreate.assert_not_awaited()
    assert first.url == _QR_URL
    assert 0 < first.expires_in_seconds <= 30
    await reader.qr_start()
    assert client.qr_login.await_count == 1
    assert qr.recreate.await_count == 1


async def test_qr_wait_success_returns_me() -> None:
    qr = _qr_stub()
    reader = TelethonReader(_qr_client(qr))
    await reader.qr_start()
    # changed on purpose by spec 015: Me now carries the user number (the stub user is 1)
    assert await reader.qr_wait(12.5) == Me("Test", "User", "1", 1)
    qr.wait.assert_awaited_once_with(12.5)


async def test_qr_wait_timeout_becomes_qr_expired() -> None:
    qr = _qr_stub()
    qr.wait = AsyncMock(side_effect=TimeoutError())
    reader = TelethonReader(_qr_client(qr))
    await reader.qr_start()
    with pytest.raises(QrExpired):
        await reader.qr_wait(1)


async def test_qr_wait_password_needed_returns_none() -> None:
    qr = _qr_stub()
    qr.wait = AsyncMock(side_effect=_rpc(errors.SessionPasswordNeededError))
    reader = TelethonReader(_qr_client(qr))
    await reader.qr_start()
    assert await reader.qr_wait(1) is None


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (errors.ApiIdInvalidError(request=None), ApiKeysRejected),
        (ConnectionError("x"), Offline),
        (errors.FloodWaitError(request=None, capture=7), FloodWait),
    ],
)
async def test_qr_start_translates_errors(raised: Exception, expected: type[TgError]) -> None:
    client = MagicMock()
    client.qr_login = AsyncMock(side_effect=raised)
    with pytest.raises(expected):
        await TelethonReader(client).qr_start()


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (errors.ApiIdInvalidError(request=None), ApiKeysRejected),
        (ConnectionError("x"), Offline),
        (errors.FloodWaitError(request=None, capture=7), FloodWait),
    ],
)
async def test_qr_wait_translates_errors(raised: Exception, expected: type[TgError]) -> None:
    qr = _qr_stub()
    qr.wait = AsyncMock(side_effect=raised)
    reader = TelethonReader(_qr_client(qr))
    await reader.qr_start()
    with pytest.raises(expected):
        await reader.qr_wait(1)


def test_qr_token_repr_hides_the_url() -> None:
    token = QrToken(_QR_URL, 30.0)
    assert "SYNTHETIC-TOKEN" not in repr(token)
    assert "SYNTHETIC-TOKEN" not in str(token)


@pytest.mark.parametrize(("kwargs", "expected"), [({}, False), ({"receive_updates": True}, True)])
def test_only_the_qr_client_receives_updates(
    monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, bool], expected: bool
) -> None:
    constructor = MagicMock()
    monkeypatch.setattr("tg_reader.telegram.reader.TelegramClient", constructor)
    connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""), **kwargs)
    assert constructor.call_args.kwargs["receive_updates"] is expected


async def test_fake_scripts_qr_results() -> None:
    fake = FakeTelegram()
    fake.qr_results = [QrExpired("QrExpired"), None, fake.me]
    await fake.qr_start()
    with pytest.raises(QrExpired):
        await fake.qr_wait(5)
    assert await fake.qr_wait(5) is None
    assert await fake.qr_wait(5) == fake.me
    assert fake.qr_start_count == 1


async def test_count_sessions_counts_only_our_api_id() -> None:
    def auth(api_id: int) -> MagicMock:
        return MagicMock(api_id=api_id, device_model="SYNTHETIC-DEVICE", ip="203.0.113.7")

    client = AsyncMock()
    client.return_value = MagicMock(authorizations=[auth(111), auth(111), auth(222)])
    assert await TelethonReader(client).count_sessions(111) == 2
    request = client.call_args.args[0]
    assert type(request).__name__ == "GetAuthorizationsRequest"


async def test_count_sessions_translates_errors() -> None:
    raised = ConnectionError("x")
    client = AsyncMock(side_effect=raised)
    with pytest.raises(Offline) as info:
        await TelethonReader(client).count_sessions(111)
    assert info.value.__cause__ is raised


async def test_fake_scripts_count_sessions() -> None:
    fake = FakeTelegram()
    fake.session_count = 3
    assert await fake.count_sessions(111) == 3
    assert fake.calls[-1] == ("count_sessions", (111,))
    fake.errors["count_sessions"] = Offline("x")
    with pytest.raises(Offline):
        await fake.count_sessions(111)


# --- contact flag and peer index -------------------------------------------


async def test_list_dialogs_fills_contact_for_users_only() -> None:
    client = _client_with(
        [
            _dialog(_user(1, contact=True), "Friend"),
            _dialog(_user(2), "Stranger"),
            _dialog(_chat(3), "Group"),
        ],
        [],
    )
    result = await TelethonReader(client).list_dialogs()
    assert [c.contact for c in result] == [True, False, None]


async def test_list_dialogs_keeps_an_input_peer_index() -> None:
    channel = _channel(5, broadcast=True)
    client = _client_with([_dialog(_chat(3), "Group"), _dialog(channel, "News")], [])
    reader = TelethonReader(client)
    await reader.list_dialogs()
    assert reader._peers == {  # type: ignore[attr-defined]
        -3: types.InputPeerChat(3),
        -1000000000005: types.InputPeerChannel(5, 1),
    }


# --- list_folders ----------------------------------------------------------


def _folders_client(result: object, own_id: int = 99) -> MagicMock:
    client = MagicMock()
    client.side_effect = AsyncMock(return_value=result)
    client.get_me = AsyncMock(return_value=_user(own_id))
    return client


def _title(text: str) -> types.TextWithEntities:
    return types.TextWithEntities(text, [])


async def test_list_folders_maps_a_dialog_filter() -> None:
    folder = types.DialogFilter(
        id=2,
        title=_title("Work"),
        pinned_peers=[types.InputPeerSelf()],
        include_peers=[types.InputPeerUser(7, 1), types.InputPeerChannel(5, 1)],
        exclude_peers=[types.InputPeerUser(8, 1)],
        contacts=True,
        bots=True,
        exclude_muted=True,
    )
    rules = await TelethonReader(_folders_client([folder])).list_folders()
    # Changed on purpose by spec 024: the reader now also keeps `exclude_peers` and the three
    # filter flags (`FolderRule.matches` ignores them). Old expectation: the same FolderRule
    # without `excluded_ids` and `exclude_muted`.
    assert rules == [
        FolderRule(
            title="Work",
            included_ids=frozenset({99, 7, -1000000000005}),
            contacts=True,
            bots=True,
            excluded_ids=frozenset({8}),
            exclude_muted=True,
        )
    ]


async def test_list_folders_maps_a_chatlist_and_skips_the_default_filter() -> None:
    result = types.messages.DialogFilters(
        filters=[
            types.DialogFilterDefault(),
            types.DialogFilterChatlist(
                id=3,
                title=_title("Shared"),
                pinned_peers=[],
                include_peers=[types.InputPeerChat(4)],
            ),
        ],
        tags_enabled=False,
    )
    rules = await TelethonReader(_folders_client(result)).list_folders()
    assert rules == [FolderRule(title="Shared", included_ids=frozenset({-4}), is_chatlist=True)]


async def test_list_folders_accepts_a_plain_title_string() -> None:
    folder = types.DialogFilter(
        id=2, title="Plain", pinned_peers=[], include_peers=[], exclude_peers=[]
    )
    rules = await TelethonReader(_folders_client([folder])).list_folders()
    assert [r.title for r in rules] == ["Plain"]


async def test_list_folders_translates_errors() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=ConnectionError("x"))
    with pytest.raises(Offline):
        await TelethonReader(client).list_folders()


async def test_list_folders_unauthorized_is_session_ended() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await TelethonReader(client).list_folders()


async def test_list_dialogs_lists_a_user_without_access_hash() -> None:
    client = _client_with([_dialog(types.User(id=1, first_name="U"), "Odd")], [])
    reader = TelethonReader(client)
    assert [c.chat_id for c in await reader.list_dialogs()] == [1]
    assert reader._peers == {}  # type: ignore[attr-defined]


def _resolved(peer: object, *chats: object) -> MagicMock:
    result = MagicMock()
    result.peer = peer
    result.chats = list(chats)
    return result


def _public_channel(*, megagroup: bool) -> types.Channel:
    return types.Channel(
        id=777,
        title="Public Test",
        photo=types.ChatPhotoEmpty(),
        date=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        username="public_test_channel",
        access_hash=5,
        megagroup=megagroup,
        broadcast=not megagroup,
    )


@pytest.mark.parametrize(
    ("megagroup", "kind"), [(False, ChatKind.CHANNEL), (True, ChatKind.SUPERGROUP)]
)
async def test_resolve_public_returns_a_channel_or_supergroup_not_joined(
    megagroup: bool, kind: ChatKind
) -> None:
    channel = _public_channel(megagroup=megagroup)
    client = MagicMock()
    client.side_effect = AsyncMock(return_value=_resolved(types.PeerChannel(777), channel))
    chat = await TelethonReader(client).resolve_public("public_test_channel")
    assert chat == ChatInfo(
        -1000000000777, kind, "Public Test", "public_test_channel", False, joined=False
    )
    (request,) = client.call_args.args
    assert type(request).__name__ == "ResolveUsernameRequest"
    assert request.username == "public_test_channel"


async def test_resolve_public_ignores_a_user_and_an_unknown_name() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(return_value=_resolved(types.PeerUser(5)))
    assert await TelethonReader(client).resolve_public("some_user_name") is None
    client.side_effect = AsyncMock(side_effect=_rpc(errors.UsernameNotOccupiedError))
    assert await TelethonReader(client).resolve_public("nobody_here") is None


async def test_resolve_public_translates_errors() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=ConnectionError("x"))
    with pytest.raises(Offline):
        await TelethonReader(client).resolve_public("public_test_channel")


async def test_resolve_public_unauthorized_is_session_ended() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await TelethonReader(client).resolve_public("public_test_channel")


# --- read_messages ---------------------------------------------------------

UTC = datetime.UTC
T0 = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _person(uid: int, first: str, last: str | None = None, **kw: object) -> types.User:
    return types.User(id=uid, first_name=first, last_name=last, access_hash=1, **kw)  # type: ignore[arg-type]


def _readable(chat: ChatInfo) -> Readable:
    return Access(parse("")).check(chat)


GROUP = ChatInfo(-3, ChatKind.GROUP, "Test Group", None, False)
NEWS = ChatInfo(-1000000000005, ChatKind.CHANNEL, "News", None, False)


def _msg(
    mid: int,
    text: str = "hello",
    *,
    media: object = None,
    minutes_ago: int = 0,
    sender: object = None,
    chat: object = None,
    reply_to: object = None,
    fwd_from: object = None,
    forward: object = None,
    post_author: str | None = None,
    action: object = None,
) -> CustomMessage:
    msg = CustomMessage(
        id=mid,
        peer_id=types.PeerUser(1),
        date=T0 - datetime.timedelta(minutes=minutes_ago),
        message=text,
        media=media,
        reply_to=reply_to,
        fwd_from=fwd_from,
        post_author=post_author,
        action=action,
    )
    msg._sender = sender if sender is not None else _person(7, "Ann", "Test")
    msg._chat = chat
    msg._forward = forward
    return msg


def _history_client(messages: list[CustomMessage]) -> MagicMock:
    """A client whose `iter_messages` honours `offset_id` and `limit` like Telegram."""
    client = MagicMock()
    client.iter_calls = []

    def iter_messages(peer: object, **kwargs: object) -> object:
        client.iter_calls.append((peer, kwargs))
        offset = int(kwargs["offset_id"])  # type: ignore[call-overload]
        limit = int(kwargs["limit"])  # type: ignore[call-overload]
        items = [m for m in messages if not offset or m.id < offset][:limit]

        async def gen() -> AsyncIterator[CustomMessage]:
            for item in items:
                yield item

        return gen()

    client.iter_messages = MagicMock(side_effect=iter_messages)
    return client


def _reader_for(client: MagicMock, chat: ChatInfo = GROUP) -> TelethonReader:
    reader = TelethonReader(client)
    reader._peers[chat.chat_id] = types.InputPeerChat(3)  # type: ignore[attr-defined]
    return reader


async def _read(
    messages: list[CustomMessage],
    chat: ChatInfo = GROUP,
    *,
    limit: int = 20,
    before: int | None = None,
    since: datetime.datetime | None = None,
) -> MessagePage:
    reader = _reader_for(_history_client(messages), chat)
    return await reader.read_messages(_readable(chat), limit=limit, before=before, since=since)


async def test_read_messages_pages_with_offset_id_and_repeats_nothing() -> None:
    msgs = [_msg(i, minutes_ago=10 - i) for i in range(10, 0, -1)]
    client = _history_client(msgs)
    reader = _reader_for(client)
    first = await reader.read_messages(_readable(GROUP), limit=4, before=None, since=None)
    assert [m.id for m in first.messages] == [10, 9, 8, 7]
    assert first.more is True
    second = await reader.read_messages(_readable(GROUP), limit=4, before=7, since=None)
    assert [m.id for m in second.messages] == [6, 5, 4, 3]
    assert client.iter_calls[0][1] == {"limit": 5, "offset_id": 0}
    assert client.iter_calls[1][1] == {"limit": 5, "offset_id": 7}
    assert client.iter_calls[0][0] == types.InputPeerChat(3)


async def test_read_messages_more_is_false_when_the_chat_ends() -> None:
    page = await _read([_msg(2), _msg(1)], limit=2)
    assert [m.id for m in page.messages] == [2, 1]
    assert page.more is False


async def test_read_messages_stops_at_the_first_message_older_than_since() -> None:
    msgs = [_msg(4, minutes_ago=5), _msg(3, minutes_ago=30), _msg(2, minutes_ago=90)]
    page = await _read(msgs, since=T0 - datetime.timedelta(minutes=60))
    assert [m.id for m in page.messages] == [4, 3]
    assert page.more is False  # the older message is outside the period


async def test_read_messages_more_counts_only_messages_inside_the_period() -> None:
    msgs = [_msg(4, minutes_ago=5), _msg(3, minutes_ago=10), _msg(2, minutes_ago=20)]
    page = await _read(msgs, limit=2, since=T0 - datetime.timedelta(minutes=60))
    assert [m.id for m in page.messages] == [4, 3]
    assert page.more is True


async def test_read_messages_empty_chat() -> None:
    page = await _read([])
    assert page == MessagePage((), False)


def _doc(*attrs: object, mime: str = "application/octet-stream") -> types.MessageMediaDocument:
    return types.MessageMediaDocument(
        document=types.Document(
            id=1,
            access_hash=1,
            file_reference=b"",
            date=T0,
            mime_type=mime,
            size=1,
            dc_id=1,
            attributes=list(attrs),
        )
    )


_VIDEO = types.DocumentAttributeVideo(duration=1, w=1, h=1)
_NOTE = types.DocumentAttributeVideo(duration=1, w=1, h=1, round_message=True)
_PHOTO = types.MessageMediaPhoto(
    photo=types.Photo(id=1, access_hash=1, file_reference=b"", date=T0, sizes=[], dc_id=1)
)
_POLL = types.MessageMediaPoll(
    poll=types.Poll(
        id=1,
        question=types.TextWithEntities("Lunch?", []),
        answers=[],
        hash=0,
    ),
    results=types.PollResults(),
)


@pytest.mark.parametrize(
    ("media", "label"),
    [
        (_PHOTO, "[photo]"),
        # changed on purpose by spec 025: was "[video]"
        (_doc(_VIDEO), "[video: 0:01, 1 KB]"),
        # changed on purpose by spec 025: was "[video message]"
        (_doc(_NOTE), "[video message: 0:01]"),  # a video note also has a video attribute
        # changed on purpose by spec 025: was "[voice message]"
        (_doc(types.DocumentAttributeAudio(duration=1, voice=True)), "[voice message: 0:01]"),
        # changed on purpose by spec 025: was "[audio]"
        (_doc(types.DocumentAttributeAudio(duration=1)), "[audio: 0:01, 1 KB]"),
        # changed on purpose by spec 025: was "[file: report.pdf]"
        (_doc(types.DocumentAttributeFilename("report.pdf")), "[file: report.pdf, 1 KB]"),
        # changed on purpose by spec 025: was "[file]"
        (_doc(), "[file, 1 KB]"),
        (
            _doc(types.DocumentAttributeSticker(alt="x", stickerset=types.InputStickerSetEmpty())),
            "[sticker]",
        ),
        (_doc(types.DocumentAttributeAnimated(), _VIDEO), "[GIF]"),  # a GIF is an mp4 too
        (_POLL, "[poll: Lunch?]"),
        (types.MessageMediaGeo(geo=types.GeoPoint(lat=1.0, long=2.0, access_hash=1)), "[location]"),
        (
            types.MessageMediaVenue(
                geo=types.GeoPoint(lat=1.0, long=2.0, access_hash=1),
                title="t",
                address="a",
                provider="p",
                venue_id="v",
                venue_type="x",
            ),
            # changed on purpose by spec 048: was "[location]"
            "[location: t, a]",
        ),
        (
            types.MessageMediaContact(
                phone_number="+10000000000",
                first_name="A",
                last_name="B",
                vcard="",
                user_id=0,
            ),
            "[contact]",
        ),
        # changed on purpose by spec 061: was "[media]"
        (types.MessageMediaDice(value=1, emoticon="x"), "[dice]"),
        # Spec 061: labels only, without a channel, price, prize or winner.
        (types.MessageMediaStory(peer=types.PeerChannel(1), id=3), "[story]"),
        (types.MessageMediaPaidMedia(stars_amount=50, extended_media=[]), "[paid media]"),
        (
            types.MessageMediaGiveaway(
                channels=[1], quantity=5, until_date=None, prize_description="A prize", stars=9
            ),
            "[giveaway]",
        ),
        (
            types.MessageMediaGiveawayResults(
                channel_id=1,
                launch_msg_id=2,
                winners_count=1,
                unclaimed_count=0,
                winners=[7],
                until_date=None,
                prize_description="A prize",
            ),
            "[giveaway results]",
        ),
        (types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1)), None),
        (types.MessageMediaEmpty(), None),
        (None, None),
    ],
)
async def test_media_labels(media: object, label: str | None) -> None:
    page = await _read([_msg(1, media=media)])
    assert page.messages[0].media_label == label


def _file_msg(*attrs: object, size: object = 1, mime: str = "application/octet-stream") -> Any:
    media = _doc(*attrs, mime=mime)
    media.document.size = size  # type: ignore[union-attr]
    return _msg(1, media=media)


def _audio(duration: object, *, voice: bool = False) -> types.DocumentAttributeAudio:
    return types.DocumentAttributeAudio(duration=duration, voice=voice)  # type: ignore[arg-type]


def _video(duration: object, *, round_message: bool = False) -> types.DocumentAttributeVideo:
    return types.DocumentAttributeVideo(
        duration=duration,  # type: ignore[arg-type]
        w=1,
        h=1,
        round_message=round_message,
    )


@pytest.mark.parametrize(
    ("attrs", "size", "label"),
    [
        ((_audio(42, voice=True),), 1, "[voice message: 0:42]"),
        ((_video(15.4, round_message=True),), 1, "[video message: 0:15]"),
        ((_video(83.5),), 13_000_000, "[video: 1:24, 12.4 MB]"),
        ((_video(83.5),), 0, "[video: 1:24, 0 KB]"),
        ((_audio(205),), 4_194_304, "[audio: 3:25, 4.0 MB]"),
        ((types.DocumentAttributeFilename("report.pdf"),), 86_016, "[file: report.pdf, 84 KB]"),
        ((), 86_017, "[file, 85 KB]"),
        ((), 1_048_000, "[file, 1.0 MB]"),
        ((), 2_000_000_000, "[file, 1.9 GB]"),
        ((), 1_073_700_000, "[file, 1.0 GB]"),
        ((_video(0),), 1, "[video: 0:00, 1 KB]"),
    ],
)
async def test_length_and_size_in_labels(attrs: tuple[object, ...], size: int, label: str) -> None:
    page = await _read([_file_msg(*attrs, size=size)])
    assert page.messages[0].media_label == label


async def test_missing_duration_is_left_out() -> None:
    # A voice message and a video: a duration Telegram does not give is not shown as 0:00.
    voice = _file_msg(_audio(None, voice=True))
    video = _file_msg(_video(None), size=13_000_000)
    sized_less = _file_msg(_video(83.5), size=None)
    page = await _read([voice, video, sized_less])
    assert [m.media_label for m in page.messages] == [
        "[voice message]",
        "[video: 12.4 MB]",
        "[video: 1:24]",
    ]


async def test_invalid_duration_and_size_are_left_out() -> None:
    page = await _read([_file_msg(_video(-1), size=-5), _file_msg(_video(True), size=True)])
    assert [m.media_label for m in page.messages] == ["[video]", "[video]"]


async def test_photo_has_no_size() -> None:
    # Telegram gives a photo only the size of a preview: it is there, and it is not shown.
    sized = types.MessageMediaPhoto(
        photo=types.Photo(
            id=1,
            access_hash=1,
            file_reference=b"",
            date=T0,
            sizes=[types.PhotoSize(type="x", w=1, h=1, size=86_016)],
            dc_id=1,
        )
    )
    page = await _read([_msg(1, "sunset", media=sized)])
    assert (page.messages[0].media_label, page.messages[0].text) == ("[photo]", "sunset")


async def test_a_web_page_preview_with_a_photo_is_not_media() -> None:
    web = types.WebPage(
        id=1,
        url="https://example.com",
        display_url="example.com",
        hash=0,
        photo=_PHOTO.photo,
    )
    page = await _read([_msg(1, "see https://example.com", media=types.MessageMediaWebPage(web))])
    assert page.messages[0].media_label is None


async def test_service_message_label_comes_first() -> None:
    # changed on purpose by spec 025: a photo change is now an event, so the old claim uses an
    # unlisted action. Old: action = types.MessageActionChatEditPhoto(photo=_PHOTO.photo)
    action = types.MessageActionScreenshotTaken()
    page = await _read([_msg(1, "", action=action)])
    assert page.messages[0].media_label == "[service message]"


async def test_photo_change_is_an_event_without_a_label() -> None:
    action = types.MessageActionChatEditPhoto(photo=_PHOTO.photo)
    page = await _read([_msg(1, "", action=action)])
    assert page.messages[0].media_label is None
    assert page.messages[0].event == EventInfo(EventKind.PHOTO_CHANGED)


async def test_caption_stays_in_text_next_to_the_label() -> None:
    page = await _read([_msg(1, "sunset", media=_PHOTO)])
    assert (page.messages[0].media_label, page.messages[0].text) == ("[photo]", "sunset")


async def test_text_is_the_raw_message_not_the_markdown_render() -> None:
    msg = _msg(1, "a_b_c *x*")
    msg.entities = [types.MessageEntityItalic(0, 3)]
    page = await _read([msg])
    assert page.messages[0].text == "a_b_c *x*"


async def test_reply_and_forum_topic_rule() -> None:
    reply = types.MessageReplyHeader(reply_to_msg_id=5)
    topic_plain = types.MessageReplyHeader(reply_to_msg_id=9, forum_topic=True)
    topic_reply = types.MessageReplyHeader(reply_to_msg_id=5, reply_to_top_id=9, forum_topic=True)
    story = types.MessageReplyStoryHeader(peer=types.PeerUser(1), story_id=1)
    page = await _read(
        [
            _msg(4, reply_to=reply),
            _msg(3, reply_to=topic_plain),
            _msg(2, reply_to=topic_reply),
            _msg(1, reply_to=story),
        ]
    )
    assert [m.reply_to for m in page.messages] == [5, None, 5, None]


def _forward(header: types.MessageFwdHeader, *entities: object) -> Forward:
    by_id = {utils.get_peer_id(utils.get_input_peer(e)): e for e in entities}
    return Forward(MagicMock(_mb_entity_cache=MagicMock(get=lambda _: None)), header, by_id)


async def test_forwards_named_hidden_and_unknown() -> None:
    bob = _person(20, "Bob", "Test")
    wire = _channel(30, broadcast=True)
    wire.title = "Wire"
    named = types.MessageFwdHeader(date=T0, from_id=types.PeerUser(20))
    from_channel = types.MessageFwdHeader(date=T0, from_id=types.PeerChannel(30))
    hidden = types.MessageFwdHeader(date=T0, from_name="Someone")
    unknown = types.MessageFwdHeader(date=T0, from_id=types.PeerUser(99))
    page = await _read(
        [
            _msg(5, fwd_from=named, forward=_forward(named, bob)),
            _msg(4, fwd_from=from_channel, forward=_forward(from_channel, wire)),
            _msg(3, fwd_from=hidden, forward=_forward(hidden)),
            _msg(2, fwd_from=unknown, forward=_forward(unknown)),
            _msg(1),
        ]
    )
    assert [m.forward for m in page.messages] == [
        "forwarded from Bob Test",
        "forwarded from Wire",
        "forwarded from a hidden sender",
        "forwarded from (unknown)",
        None,
    ]


def _no_sender(msg: CustomMessage) -> CustomMessage:
    msg._sender = None
    return msg


async def test_sender_names() -> None:
    chan = _channel(5, broadcast=True)
    chan.title = "News"
    page = await _read(
        [
            _msg(4, sender=_person(1, "Ann", "Test", username="ann_t")),
            _msg(3, sender=chan),
            _msg(2, sender=chan, post_author="Editor"),
            _no_sender(_msg(1)),
        ]
    )
    msgs = page.messages
    assert (msgs[0].sender_name, msgs[0].sender_username) == ("Ann Test", "ann_t")
    assert msgs[1].sender_name == "News"
    assert msgs[2].sender_name == "Editor"
    assert msgs[3].sender_name == "(unknown)"


async def test_sender_is_never_fetched() -> None:
    msg = _msg(1)
    msg.get_sender = AsyncMock(side_effect=AssertionError("get_sender called"))  # type: ignore[method-assign]
    await _read([msg])


# --- links -----------------------------------------------------------------

_PRIVATE_SUPERGROUP = ChatInfo(-1000000000042, ChatKind.SUPERGROUP, "Private SG", None, False)
_PUBLIC_CHANNEL = ChatInfo(-1000000000005, ChatKind.CHANNEL, "News", "news", False)


@pytest.mark.parametrize(
    ("chat", "entity", "expected"),
    [
        (_PUBLIC_CHANNEL, None, "https://t.me/news/9"),
        (NEWS, _channel(5, broadcast=True, username="news_live"), "https://t.me/news_live/9"),
        (
            NEWS,
            _channel(
                5,
                broadcast=True,
                usernames=[
                    types.Username("old_one", active=False),
                    types.Username("second_name", active=True),
                ],
            ),
            "https://t.me/second_name/9",
        ),
        (_PRIVATE_SUPERGROUP, None, "https://t.me/c/42/9"),
        (NEWS, None, "https://t.me/c/5/9"),
        (ChatInfo(1, ChatKind.PERSON, "Ann", "ann_t", False), None, None),
        (ChatInfo(2, ChatKind.BOT, "Bot", "test_bot", False), None, None),
        (ChatInfo(-3, ChatKind.GROUP, "Group", None, False), None, None),
        (ChatInfo(4, ChatKind.SAVED_MESSAGES, "Saved", None, False), None, None),
    ],
)
async def test_links_per_chat_type(chat: ChatInfo, entity: object, expected: str | None) -> None:
    page = await _read([_msg(9, chat=entity)], chat)
    assert page.messages[0].link == expected


# --- errors and read-only --------------------------------------------------


async def test_unauthorized_during_a_read_becomes_session_ended() -> None:
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    reader = _reader_for(client)
    with pytest.raises(SessionEnded):
        await reader.read_messages(_readable(GROUP), limit=5, before=None, since=None)


async def test_flood_wait_during_a_read_is_translated() -> None:
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=errors.FloodWaitError(request=None, capture=30))
    with pytest.raises(FloodWait) as info:
        await _reader_for(client).read_messages(_readable(GROUP), limit=5, before=None, since=None)
    assert info.value.seconds == 30


async def test_a_chat_without_a_known_peer_is_not_found() -> None:
    reader = TelethonReader(_history_client([_msg(1)]))
    with pytest.raises(TgError) as info:
        await reader.read_messages(_readable(GROUP), limit=5, before=None, since=None)
    assert info.value.error_name == "ChatNotFound"


async def test_an_unjoined_public_chat_is_read_through_the_peer_kept_by_resolve_public() -> None:
    channel = _public_channel(megagroup=False)
    client = _history_client([_msg(2), _msg(1)])
    client.side_effect = AsyncMock(return_value=_resolved(types.PeerChannel(777), channel))
    reader = TelethonReader(client)
    chat = await reader.resolve_public("public_test_channel")
    assert chat is not None and chat.joined is False
    page = await reader.read_messages(_readable(chat), limit=5, before=None, since=None)
    assert [m.id for m in page.messages] == [2, 1]
    assert client.iter_calls[0][0] == types.InputPeerChannel(777, 5)
    assert page.messages[0].link == "https://t.me/public_test_channel/2"


async def test_reading_never_marks_messages_as_read() -> None:
    client = _history_client([_msg(2), _msg(1)])
    await _reader_for(client).read_messages(_readable(GROUP), limit=5, before=None, since=None)
    assert [c[0] for c in client.mock_calls if not c[0].startswith("iter_messages")] == []
    assert client.call_count == 0  # no raw request (ReadHistory etc.) was sent


async def test_fake_read_messages_honours_bounds_and_records_the_chat_id() -> None:
    fake = FakeTelegram()
    fake.messages[-3] = [
        MessageInfo(i, T0 - datetime.timedelta(hours=10 - i), "A", None, "t") for i in (9, 8, 7, 6)
    ]
    chat = _readable(GROUP)
    page = await fake.read_messages(chat, limit=2, before=9, since=None)
    assert [m.id for m in page.messages] == [8, 7] and page.more is True
    page = await fake.read_messages(
        chat, limit=5, before=None, since=T0 - datetime.timedelta(hours=2)
    )
    assert [m.id for m in page.messages] == [9, 8] and page.more is False
    assert [c[1][0] for c in fake.calls if c[0] == "read_messages"] == [-3, -3]


# --- search_messages -------------------------------------------------------


def _search_client(messages: list[CustomMessage]) -> MagicMock:
    client = MagicMock()

    def iter_messages(peer: object, **kwargs: object) -> object:
        client.iter_call = (peer, kwargs)
        items = messages[: int(kwargs["limit"])]  # type: ignore[call-overload]

        async def gen() -> AsyncIterator[CustomMessage]:
            for item in items:
                yield item

        return gen()

    client.iter_messages = MagicMock(side_effect=iter_messages)
    return client


async def test_search_messages_passes_the_words_and_asks_for_one_extra() -> None:
    client = _search_client([_msg(3), _msg(2), _msg(1)])
    page = await _reader_for(client).search_messages(_readable(GROUP), words="budget plan", limit=2)
    assert client.iter_call == (types.InputPeerChat(3), {"search": "budget plan", "limit": 3})
    assert [m.id for m in page.messages] == [3, 2]
    assert page.more is True


async def test_search_messages_more_is_false_when_matches_run_out() -> None:
    client = _search_client([_msg(2), _msg(1)])
    page = await _reader_for(client).search_messages(_readable(GROUP), words="x", limit=2)
    assert [m.id for m in page.messages] == [2, 1]
    assert page.more is False


@pytest.mark.parametrize(("later", "named"), [(0, True), (1, False)])
async def test_search_messages_names_the_second_of_the_one_more_match(
    later: int, named: bool
) -> None:
    """`not_shown_at` is set only when the match beyond `limit` shares the last second."""
    client = _search_client([_msg(2, minutes_ago=-later), _msg(1)])
    page = await _reader_for(client).search_messages(_readable(GROUP), words="x", limit=1)
    assert page.more is True
    assert page.not_shown_at == (T0 if named else None)


async def test_unauthorized_during_a_search_becomes_session_ended() -> None:
    client = MagicMock()
    client.iter_messages = MagicMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await _reader_for(client).search_messages(_readable(GROUP), words="x", limit=5)


async def test_search_in_a_chat_without_a_known_peer_is_not_found() -> None:
    reader = TelethonReader(_search_client([_msg(1)]))
    with pytest.raises(TgError) as info:
        await reader.search_messages(_readable(GROUP), words="x", limit=5)
    assert info.value.error_name == "ChatNotFound"


# --- username: the main one, else the first active extra one ----------------


def _extra(*items: tuple[str, bool]) -> list[types.Username]:
    return [types.Username(username=n, active=a) for n, a in items]


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"usernames": _extra(("old_name", False), ("live_name", True))}, "live_name"),
        ({"username": "main_name", "usernames": _extra(("live_name", True))}, "main_name"),
        ({"usernames": _extra(("old_name", False))}, None),
        ({}, None),
    ],
)
async def test_list_dialogs_username_falls_back_to_the_active_extra_one(
    kw: dict[str, object], expected: str | None
) -> None:
    client = _client_with([_dialog(_channel(5, broadcast=True, **kw), "Channel")], [])
    (chat,) = await TelethonReader(client).list_dialogs()
    assert chat.username == expected


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"usernames": _extra(("old_name", False), ("live_name", True))}, "live_name"),
        ({"username": "main_name", "usernames": _extra(("live_name", True))}, "main_name"),
        ({"usernames": _extra(("old_name", False))}, None),
        ({}, None),
    ],
)
async def test_resolve_public_username_falls_back_to_the_active_extra_one(
    kw: dict[str, object], expected: str | None
) -> None:
    channel = types.Channel(
        id=777,
        title="Public Test",
        photo=types.ChatPhotoEmpty(),
        date=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        access_hash=5,
        broadcast=True,
        **kw,  # type: ignore[arg-type]
    )
    client = MagicMock()
    client.side_effect = AsyncMock(return_value=_resolved(types.PeerChannel(777), channel))
    chat = await TelethonReader(client).resolve_public("durov_test")
    assert chat is not None
    assert chat.username == expected


async def test_peer_index_exported_by_one_reader_lets_a_new_reader_read_by_chat_number() -> None:
    first = _reader_for(_history_client([]))
    exported = first.export_peers()
    assert exported == {GROUP.chat_id: types.InputPeerChat(3)}
    fresh = TelethonReader(_history_client([_msg(1)]))
    with pytest.raises(TgError):  # no index yet: chat not found
        await fresh.read_messages(_readable(GROUP), limit=5, before=None, since=None)
    fresh.load_peers(exported)
    page = await fresh.read_messages(_readable(GROUP), limit=5, before=None, since=None)
    assert [m.id for m in page.messages] == [1]


# --- search_global_page ---------------------------------------------------


def _raw(
    mid: int, channel_id: int = 777, text: str = "match", minutes_ago: int = 0
) -> types.Message:
    return types.Message(
        id=mid,
        peer_id=types.PeerChannel(channel_id),
        date=T0 - datetime.timedelta(minutes=minutes_ago),
        message=text,
        from_id=types.PeerUser(7),
    )


def _empty(mid: int) -> types.MessageEmpty:
    return types.MessageEmpty(id=mid, peer_id=types.PeerChannel(777))


def _global_client(response: object) -> MagicMock:
    client = MagicMock()
    client._mb_entity_cache.get.return_value = None  # no cached peer: no input peer is known
    client.side_effect = AsyncMock(return_value=response)
    client._sender._reconnecting = False
    client._sender._user_connected = True
    return client


def _slice(messages: list[object], *, next_rate: int | None = 42) -> types.messages.MessagesSlice:
    return types.messages.MessagesSlice(
        count=500,
        messages=messages,  # type: ignore[arg-type]
        topics=[],
        chats=[_public_channel(megagroup=False)],
        users=[_person(7, "Ann", "Test")],
        next_rate=next_rate,
    )


async def _global(
    client: MagicMock, **kw: object
) -> tuple[object, functions.messages.SearchGlobalRequest]:
    args: dict[str, object] = {
        "chat_type": None,
        "min_date": None,
        "max_date": None,
        "cursor": None,
        "limit": 100,
    }
    args.update(kw)
    page = await TelethonReader(client).search_global_page("test words", **args)  # type: ignore[arg-type]
    assert client.side_effect.await_count == 1  # exactly one request per page
    return page, client.side_effect.await_args.args[0]


async def test_global_page_sends_one_search_global_request_without_folder_or_community() -> None:
    _, request = await _global(_global_client(_slice([])))
    assert isinstance(request, functions.messages.SearchGlobalRequest)
    assert request.q == "test words"
    assert isinstance(request.filter, types.InputMessagesFilterEmpty)
    assert isinstance(request.offset_peer, types.InputPeerEmpty)
    assert (request.offset_rate, request.offset_id, request.limit) == (0, 0, 100)
    assert request.folder_id is None
    assert request.community is None
    assert (request.users_only, request.groups_only, request.broadcasts_only) == (None,) * 3


@pytest.mark.parametrize(
    ("chat_type", "flag"),
    [("people", "users_only"), ("groups", "groups_only"), ("channels", "broadcasts_only")],
)
async def test_global_page_maps_the_chat_type_to_one_flag(chat_type: str, flag: str) -> None:
    _, request = await _global(_global_client(_slice([])), chat_type=chat_type)
    flags = {f: getattr(request, f) for f in ("users_only", "groups_only", "broadcasts_only")}
    assert flags == {f: (True if f == flag else None) for f in flags}


async def test_global_page_sends_the_dates_cursor_and_folder() -> None:
    cursor = SearchCursor(rate=9, peer=types.InputPeerChannel(5, 1), offset_id=77)
    _, request = await _global(
        _global_client(_slice([])),
        min_date=T0,
        max_date=T0 + datetime.timedelta(days=1),
        cursor=cursor,
        folder_id=1,
    )
    assert request.min_date == T0
    assert request.max_date == T0 + datetime.timedelta(days=1)
    assert (request.offset_rate, request.offset_id) == (9, 77)
    assert request.offset_peer == types.InputPeerChannel(5, 1)
    assert request.folder_id == 1


async def test_global_page_maps_hits_with_marked_chat_ids_and_no_link() -> None:
    response = _slice([_raw(30, minutes_ago=1), _raw(20, 6, "other", minutes_ago=2)])
    page, _ = await _global(_global_client(response))
    assert isinstance(page, GlobalPage)
    assert [(h.chat_id, h.message.id, h.message.text) for h in page.hits] == [
        (-1000000000777, 30, "match"),
        (-1000000000006, 20, "other"),
    ]
    assert page.hits[0].date == T0 - datetime.timedelta(minutes=1)
    assert page.hits[0].message.sender_name == "Ann Test"
    assert page.hits[0].message.link is None
    assert page.exhausted is False


async def test_global_page_sender_source_shapes_for_the_sender_filter() -> None:
    """Spec 011: the number a hit's `sender_source` carries, for each message shape."""
    when = T0
    group = types.Chat(
        id=3, title="Test Group", photo=types.ChatPhotoEmpty(), participants_count=2,
        date=when, version=1,
    )  # fmt: skip
    channel = _public_channel(megagroup=False)  # 777
    supergroup = types.Channel(
        id=888, title="Test Super", photo=types.ChatPhotoEmpty(), date=when, megagroup=True,
        access_hash=6,
    )  # fmt: skip
    owner = _person(1, "Owner", "Test", is_self=True)
    forwarder = _person(7, "Ann", "Test")
    original = _person(20, "Bob", "Test")
    fwd = types.MessageFwdHeader(date=when, from_id=types.PeerUser(20))

    def raw(mid: int, peer: object, **kw: object) -> types.Message:
        return types.Message(id=mid, peer_id=peer, date=when, message="x", **kw)  # type: ignore[arg-type]

    messages: list[object] = [
        raw(1, types.PeerChat(3), from_id=types.PeerUser(7)),  # a group message
        raw(2, types.PeerChat(3), from_id=types.PeerUser(7), fwd_from=fwd),  # forward
        raw(3, types.PeerChannel(777), post=True),  # a channel post
        raw(4, types.PeerChannel(888), from_id=types.PeerChannel(888)),  # an anonymous admin
        raw(5, types.PeerUser(7)),  # incoming private: no from_id
        raw(6, types.PeerUser(7), out=True, from_id=types.PeerUser(1)),  # outgoing private
        raw(7, types.PeerUser(1), out=True, from_id=types.PeerUser(1)),  # Saved Messages
    ]
    response = types.messages.Messages(
        messages=messages,  # type: ignore[arg-type]
        topics=[],
        chats=[group, channel, supergroup],
        users=[owner, forwarder, original],
    )
    page, _ = await _global(_global_client(response))
    assert isinstance(page, GlobalPage)
    sources = {h.message.id: h.message.sender_source for h in page.hits}
    assert {mid: src.chat_id if src else None for mid, src in sources.items()} == {
        1: 7,
        2: 7,
        3: -1000000000777,
        4: -1000000000888,
        5: 7,
        6: 1,
        7: 1,
    }
    assert sources[3] is not None and sources[3].kind is ChatKind.CHANNEL
    assert sources[4] is not None and sources[4].chat_id < 0


async def test_global_page_request_has_the_same_fields_and_no_sender() -> None:
    _, request = await _global(_global_client(_slice([])))
    assert set(request.to_dict()) - {"_"} == {
        "q", "filter", "min_date", "max_date", "offset_rate", "offset_peer", "offset_id",
        "limit", "broadcasts_only", "groups_only", "users_only", "folder_id", "community",
    }  # fmt: skip


async def test_global_page_skips_empty_messages() -> None:
    response = _slice([_raw(30), _empty(25), _raw(20)])
    page, _ = await _global(_global_client(response))
    assert isinstance(page, GlobalPage)
    assert [h.message.id for h in page.hits] == [30, 20]


async def test_global_page_next_cursor_uses_next_rate_and_the_last_hit() -> None:
    page, _ = await _global(_global_client(_slice([_raw(30), _raw(20), _empty(5)])))
    assert isinstance(page, GlobalPage)
    assert page.next_cursor == SearchCursor(42, types.InputPeerChannel(777, 5), 20)


async def test_global_page_cursor_falls_back_to_an_empty_peer_and_the_date() -> None:
    # The hit's chat is not among the response entities: no input peer is known.
    response = types.messages.MessagesSlice(
        count=1, messages=[_raw(30, 9)], topics=[], chats=[], users=[]
    )
    page, _ = await _global(_global_client(response))
    assert isinstance(page, GlobalPage)
    rate = int(_raw(30, 9).date.timestamp())
    assert page.next_cursor == SearchCursor(rate, types.InputPeerEmpty(), 30)


async def test_global_page_with_no_messages_has_no_cursor_but_is_not_exhausted() -> None:
    page, _ = await _global(_global_client(_slice([_empty(1)])))
    assert isinstance(page, GlobalPage)
    assert (page.hits, page.next_cursor, page.exhausted) == ((), None, False)


async def test_global_page_non_slice_response_is_exhausted() -> None:
    response = types.messages.Messages(
        messages=[_raw(30)],
        topics=[],
        chats=[_public_channel(megagroup=False)],
        users=[_person(7, "Ann")],
    )
    page, _ = await _global(_global_client(response))
    assert isinstance(page, GlobalPage)
    assert [h.message.id for h in page.hits] == [30]
    assert (page.next_cursor, page.exhausted) == (None, True)


async def test_global_page_ended_sign_in_is_session_ended() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await TelethonReader(client).search_global_page(
            "x", chat_type=None, min_date=None, max_date=None, cursor=None, limit=100
        )


async def test_global_page_flood_wait_carries_seconds() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=errors.FloodWaitError(request=None, capture=12))
    with pytest.raises(FloodWait) as info:
        await TelethonReader(client).search_global_page(
            "x", chat_type=None, min_date=None, max_date=None, cursor=None, limit=100
        )
    assert info.value.seconds == 12


def test_finish_init_fills_the_sender_from_the_response_entities() -> None:
    msg = _raw(30)
    assert msg.sender is None  # not finished yet
    user = _person(7, "Ann", "Test")
    _finish_init(MagicMock(), msg, {utils.get_peer_id(types.PeerUser(7)): user})
    assert msg.sender is user


@pytest.mark.parametrize(
    ("chat", "expected"),
    [
        (NEWS, "https://t.me/c/5/9"),
        (
            ChatInfo(-1000000000005, ChatKind.SUPERGROUP, "G", "pubgroup", False),
            "https://t.me/pubgroup/9",
        ),
        (GROUP, None),
        (ChatInfo(1, ChatKind.PERSON, "P", "someone", False), None),
    ],
)
def test_message_link_is_pure(chat: ChatInfo, expected: str | None) -> None:
    assert message_link(chat, 9) == expected


async def test_fake_search_global_page_serves_pages_by_cursor_and_logs_calls() -> None:
    fake = FakeTelegram()
    cursor = SearchCursor(1, "peer", 5)
    first = GlobalPage((), cursor, False)
    fake.global_pages = {None: first}
    assert (
        await fake.search_global_page(
            "w", chat_type=None, min_date=None, max_date=None, cursor=None, limit=100
        )
        == first
    )
    last = await fake.search_global_page(
        "w", chat_type="people", min_date=None, max_date=None, cursor=cursor, limit=100
    )
    assert last.exhausted is True  # an unscripted cursor ends the search
    assert [c[1][4] for c in fake.calls] == [None, cursor]


# --- search_posts_page ----------------------------------------------------


def _post_channel(cid: int = 777, **kw: object) -> types.Channel:
    return types.Channel(
        id=cid,
        title=f"Channel {cid}",
        photo=types.ChatPhotoEmpty(),
        date=T0,
        username=None,
        access_hash=5,
        broadcast=True,
        usernames=[
            types.Username("old_name", editable=False, active=False),
            types.Username(f"active_{cid}", editable=True, active=True),
        ],
        **kw,  # type: ignore[arg-type]
    )


def _posts_slice(
    messages: list[object], chats: list[object] | None = None, *, next_rate: int | None = 42
) -> types.messages.MessagesSlice:
    return types.messages.MessagesSlice(
        count=500,
        messages=messages,  # type: ignore[arg-type]
        topics=[],
        chats=chats if chats is not None else [_post_channel()],  # type: ignore[arg-type]
        users=[],
        next_rate=next_rate,
    )


async def _posts(
    response: object, *, cursor: PostsCursor | None = None
) -> tuple[PostsPage, functions.channels.SearchPostsRequest]:
    client = _global_client(response)
    page = await TelethonReader(client).search_posts_page("ai", cursor=cursor, limit=100)
    assert client.side_effect.await_count == 1  # exactly one request per page
    return page, client.side_effect.await_args.args[0]


async def test_posts_page_sends_one_request_with_the_hashtag_only() -> None:
    _, request = await _posts(_posts_slice([]))
    assert isinstance(request, functions.channels.SearchPostsRequest)
    assert request.hashtag == "ai"
    assert request.query is None
    assert request.allow_paid_stars is None
    assert isinstance(request.offset_peer, types.InputPeerEmpty)
    assert (request.offset_rate, request.offset_id, request.limit) == (0, 0, 100)


async def test_posts_page_sends_the_cursor() -> None:
    cursor = PostsCursor(rate=9, peer=types.InputPeerChannel(5, 1), offset_id=77)
    _, request = await _posts(_posts_slice([]), cursor=cursor)
    assert (request.offset_rate, request.offset_id) == (9, 77)
    assert request.offset_peer == types.InputPeerChannel(5, 1)


async def test_posts_page_builds_the_chat_from_the_channel_entity() -> None:
    chats = [_post_channel(777, verified=True, fake=True), _post_channel(6)]
    page, _ = await _posts(
        _posts_slice([_raw(30, 777, "a #ai post"), _raw(20, 6, "b")], chats), cursor=None
    )
    first, second = page.hits
    assert first.chat == ChatInfo(
        -1000000000777,
        ChatKind.CHANNEL,
        "Channel 777",
        "active_777",
        False,
        joined=False,
        marks=("verified", "fake"),
    )
    assert second.chat.marks == ()
    assert (first.message.id, first.message.text, first.message.link) == (30, "a #ai post", None)
    assert first.date == T0


async def test_posts_page_marks_come_in_the_fixed_order() -> None:
    chats = [_post_channel(777, scam=True, verified=True)]
    page, _ = await _posts(_posts_slice([_raw(30)], chats))
    assert page.hits[0].chat.marks == ("verified", "scam")


async def test_posts_page_skips_hits_without_a_channel_entity_and_empty_messages() -> None:
    response = _posts_slice([_raw(30, 9), _empty(25), _raw(20)])  # chat 9 has no entity
    page, _ = await _posts(response)
    assert [h.message.id for h in page.hits] == [20]


async def test_posts_page_next_cursor_uses_next_rate_and_the_last_message() -> None:
    page, _ = await _posts(_posts_slice([_raw(30), _raw(20), _empty(5)]))
    assert page.next_cursor == PostsCursor(42, types.InputPeerChannel(777, 5), 20)
    assert page.exhausted is False


async def test_posts_page_cursor_falls_back_to_the_last_date_when_next_rate_is_missing() -> None:
    page, _ = await _posts(_posts_slice([_raw(30, minutes_ago=3)], next_rate=None))
    assert page.next_cursor is not None
    expected = int((T0 - datetime.timedelta(minutes=3)).timestamp())
    assert page.next_cursor.rate == expected


async def test_posts_page_cursor_uses_an_empty_peer_when_none_is_known() -> None:
    response = types.messages.MessagesSlice(
        count=1, messages=[_raw(30, 9)], topics=[], chats=[], users=[], next_rate=7
    )
    page, _ = await _posts(response)
    assert page.hits == ()
    assert page.next_cursor == PostsCursor(7, types.InputPeerEmpty(), 30)


async def test_posts_page_with_no_messages_has_no_cursor_but_is_not_exhausted() -> None:
    page, _ = await _posts(_posts_slice([_empty(1)]))
    assert (page.hits, page.next_cursor, page.exhausted) == ((), None, False)


async def test_posts_page_non_slice_response_is_exhausted() -> None:
    response = types.messages.Messages(
        messages=[_raw(30)], topics=[], chats=[_post_channel()], users=[]
    )
    page, _ = await _posts(response)
    assert [h.message.id for h in page.hits] == [30]
    assert (page.next_cursor, page.exhausted) == (None, True)


async def test_posts_page_ended_sign_in_is_session_ended() -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await TelethonReader(client).search_posts_page("ai", cursor=None, limit=100)


def test_translate_maps_premium_flood_wait_like_flood_wait() -> None:
    result = translate(errors.FloodPremiumWaitError(request=None, capture=45))
    assert isinstance(result, FloodWait)
    assert result.seconds == 45


async def _posts_error(raised: Exception) -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=raised)
    await TelethonReader(client).search_posts_page("ai", cursor=None, limit=100)


@pytest.mark.parametrize(
    "raised",
    [
        errors.RPCError(request=None, message="PAYMENT_REQUIRED", code=402),
        errors.RPCError(request=None, message="SOMETHING_ELSE", code=402),
        errors.RPCError(request=None, message="STARS_BALANCE_TOO_LOW", code=400),
        errors.RPCError(request=None, message="paid_search_needed", code=400),
        errors.RPCError(request=None, message="PAYMENT_X", code=400),
        errors.RPCError(request=None, message="BALANCE_X", code=400),
    ],
)
async def test_posts_page_payment_refusal_is_paid_search_refused(raised: Exception) -> None:
    with pytest.raises(PaidSearchRefused):
        await _posts_error(raised)


async def test_posts_page_other_rpc_error_stays_generic() -> None:
    with pytest.raises(TgError) as info:
        await _posts_error(errors.RPCError(request=None, message="BOOM", code=500))
    assert type(info.value) is TgError


async def test_posts_page_premium_required_keeps_generic_path() -> None:
    with pytest.raises(TgError) as info:
        await _posts_error(errors.PremiumAccountRequiredError(request=None))
    assert type(info.value) is TgError


async def test_posts_page_offset_peer_invalid_is_mark_rejected() -> None:
    with pytest.raises(NextPartExpired):
        await _posts_error(errors.OffsetPeerIdInvalidError(request=None))


@pytest.mark.parametrize(
    "raised",
    [
        errors.ChannelInvalidError(request=None),
        errors.ChannelPrivateError(request=None),
        errors.PeerIdInvalidError(request=None),
    ],
)
async def test_posts_page_gone_channel_behind_a_mark_is_mark_expired(raised: Exception) -> None:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=raised)
    cursor = PostsCursor(rate=9, peer=types.InputPeerChannel(5, 1), offset_id=77)
    with pytest.raises(NextPartExpired):
        await TelethonReader(client).search_posts_page("ai", cursor=cursor, limit=100)


@pytest.mark.parametrize(
    "raised",
    [
        errors.ChannelInvalidError(request=None),
        errors.ChannelPrivateError(request=None),
        errors.PeerIdInvalidError(request=None),
    ],
)
async def test_posts_page_gone_channel_without_a_mark_stays_generic(raised: Exception) -> None:
    with pytest.raises(TgError) as info:
        await _posts_error(raised)
    assert type(info.value) is TgError


async def test_posts_page_premium_flood_wait_carries_seconds() -> None:
    with pytest.raises(FloodWait) as info:
        await _posts_error(errors.FloodPremiumWaitError(request=None, capture=9))
    assert info.value.seconds == 9


@pytest.mark.parametrize(
    ("remains", "free", "has_posts", "refused"),
    [
        (0, None, False, True),
        (0, None, True, False),
        (0, True, True, False),
        (3, None, True, False),
    ],
)
async def test_posts_page_search_flood_guard(
    remains: int, free: bool | None, has_posts: bool, refused: bool
) -> None:
    response = _posts_slice([_raw(30)] if has_posts else [])
    response.search_flood = types.SearchPostsFlood(
        total_daily=5, remains=remains, stars_amount=10, query_is_free=free
    )
    if refused:
        with pytest.raises(PaidSearchRefused):
            await _posts(response)
    else:
        page, _ = await _posts(response)
        assert [h.message.id for h in page.hits] == [30]


# --- spec 065: public posts by words ---------------------------------------


def _flood(**kw: object) -> types.SearchPostsFlood:
    fields: dict[str, object] = {"total_daily": 10, "remains": 9, "stars_amount": 10, **kw}
    return types.SearchPostsFlood(**fields)  # type: ignore[arg-type]


async def _quota(response: object) -> object:
    client = _global_client(response)
    quota = await TelethonReader(client).posts_quota("tram line")
    assert client.side_effect.await_count == 1
    request = client.side_effect.await_args.args[0]
    assert isinstance(request, functions.channels.CheckSearchPostsFloodRequest)
    assert request.query == "tram line"
    return quota


async def test_the_question_gives_the_numbers_and_the_time() -> None:
    assert await _quota(_flood()) == PostsQuota(10, 9, False, None)
    moment = int(T0.timestamp())
    assert await _quota(_flood(remains=0, query_is_free=True, wait_till=moment)) == PostsQuota(
        10, 0, True, T0
    )


@pytest.mark.parametrize(
    "response",
    [
        _flood(remains=None),
        _flood(remains=-1),
        _flood(remains="3"),
        _flood(remains=True),
        _flood(total_daily=None),
        _flood(total_daily=-1),
        _flood(query_is_free="yes"),
        _flood(query_is_free=1),
        _flood(wait_till=-5),
        _flood(wait_till="soon"),
        None,
        True,
        MagicMock(),
    ],
)
async def test_an_unclear_answer_to_the_question_is_none(response: object) -> None:
    assert await _quota(response) is None


@pytest.mark.parametrize(
    "raised",
    [
        errors.PremiumAccountRequiredError(request=None),
        errors.RPCError(request=None, message="PREMIUM_ACCOUNT_REQUIRED", code=403),
    ],
)
async def test_words_without_premium_is_its_own_text(raised: Exception) -> None:
    for name in ("posts_quota", "search_posts_words_page"):
        client = _global_client(None)
        client.side_effect = AsyncMock(side_effect=raised)
        method = getattr(TelethonReader(client), name)
        args = ("tram",)
        kwargs = {} if name == "posts_quota" else {"cursor": None, "limit": 100}
        with pytest.raises(InvalidInput) as info:
            await method(*args, **kwargs)
        assert info.value.text == POSTS_WORDS_NEED_PREMIUM
        assert "tram" not in info.value.text


async def _words_page(
    response: object, cursor: PostsCursor | None = None
) -> tuple[PostsPage, functions.channels.SearchPostsRequest]:
    client = _global_client(response)
    reader = TelethonReader(client)
    page = await reader.search_posts_words_page("tram line", cursor=cursor, limit=100)
    assert client.side_effect.await_count == 1
    return page, client.side_effect.await_args.args[0]


async def test_a_word_page_sends_the_words_and_never_a_hashtag_or_payment() -> None:
    cursor = PostsCursor(rate=9, peer=types.InputPeerChannel(5, 1), offset_id=77)
    _, request = await _words_page(_posts_slice([]), cursor)
    assert request.query == "tram line"
    assert request.hashtag is None
    assert request.allow_paid_stars is None
    assert (request.offset_rate, request.offset_id, request.limit) == (9, 77, 100)


async def test_a_word_page_carries_the_numbers_of_its_answer() -> None:
    response = _posts_slice([_raw(30)])
    response.search_flood = _flood(remains=4)
    page, _ = await _words_page(response)
    assert page.quota == PostsQuota(10, 4, False, None)
    page, _ = await _words_page(_posts_slice([_raw(30)]))
    assert page.quota is None


async def test_an_empty_word_page_with_the_last_free_search_used_is_not_a_refusal() -> None:
    # The same answer refuses a hashtag search (above). For words it is what the last free
    # search, or a free next page, looks like when nothing matches.
    response = _posts_slice([])
    response.search_flood = _flood(remains=0)
    page, _ = await _words_page(response)
    assert page.hits == () and page.quota == PostsQuota(10, 0, False, None)


async def test_a_page_of_empty_messages_keeps_the_way_on_for_words_only() -> None:
    response = _posts_slice([_empty(9), _empty(5)])
    page, _ = await _words_page(response)
    assert page.hits == ()
    assert page.next_cursor == PostsCursor(42, types.InputPeerEmpty(), 5)
    # A hashtag search is as before: no cursor, so it ends here.
    assert (await _posts(response))[0].next_cursor is None
    # Without a rate there is nothing to page on.
    assert (await _words_page(_posts_slice([_empty(5)], next_rate=None)))[0].next_cursor is None


async def test_a_word_page_payment_refusal_is_paid_search_refused() -> None:
    client = _global_client(None)
    client.side_effect = AsyncMock(
        side_effect=errors.RPCError(request=None, message="PAYMENT_REQUIRED", code=402)
    )
    with pytest.raises(PaidSearchRefused):
        await TelethonReader(client).search_posts_words_page("tram", cursor=None, limit=100)


# --- spec 065: a search by words is handed to Telegram once -----------------
# On the real Telethon client and sender, with no network: the client is never connected.

_REQUEST_RETRIES = 5  # Telethon's default, which the reader does not change


def _real_reader() -> tuple[TelethonReader, Any]:
    reader = connect_client(Credentials(api_id=1, api_hash="h" * 32, session=""))
    assert isinstance(reader, TelethonReader)
    return reader, reader._client


def _settings(client: Any) -> tuple[int, bool]:
    return client._request_retries, client._sender._auto_reconnect


def _connected_sender(client: Any) -> Any:
    """The real sender as it is while connected: `send` queues, and a reconnect succeeds."""
    sender = client._sender

    async def connected() -> None:
        return None

    class Connection:
        async def disconnect(self) -> None:
            return None

    sender._connect = connected
    sender._connection = Connection()
    sender._user_connected = True
    return sender


def _name(request: Any) -> str:
    """The request's class; the reader's client wraps each one to get no updates."""
    if isinstance(request, functions.InvokeWithoutUpdatesRequest):
        request = request.query
    return type(request).__name__


def _queued_searches(sender: Any) -> list[str]:
    names = [_name(state.request) for state in sender._send_queue._deque]
    return [name for name in names if name == "SearchPostsRequest"]


async def _on_the_wire(sender: Any) -> None:
    """What the send loop does: the queued request is now sent and waits for its answer."""
    for _ in range(100):
        if sender._send_queue._deque:
            break
        await asyncio.sleep(0)
    sender._pending_state[1] = sender._send_queue._deque.popleft()


@pytest.mark.parametrize(
    "error",
    [ConnectionError("lost"), asyncio.IncompleteReadError(b"", 4), OSError("lost"), None],
    ids=["connection", "closed by the server", "os", "no answer to a ping"],
)
async def test_a_drop_sends_a_word_search_exactly_once(error: Exception | None) -> None:
    reader, client = _real_reader()
    sender = _connected_sender(client)
    call = asyncio.ensure_future(reader.search_posts_words_page("tram", cursor=None, limit=100))
    await _on_the_wire(sender)
    sender._start_reconnect(error)
    with pytest.raises(Offline) as info:
        await asyncio.wait_for(call, 5)
    assert info.value.error_name == LOST_IN_SEARCH
    assert mcp_message_for(info.value) == (
        "The connection was lost during the search. It is not known whether a free search was used."
    )
    assert _queued_searches(sender) == []  # not queued again
    assert _settings(client) == (_REQUEST_RETRIES, True)


async def test_a_drop_would_send_it_again_with_the_settings_of_every_other_request() -> None:
    """The control of the test above: the library does send a pending request again."""
    reader, client = _real_reader()
    sender = _connected_sender(client)
    call = asyncio.ensure_future(reader.search_posts_page("tram", cursor=None, limit=100))
    await _on_the_wire(sender)
    sender._start_reconnect(ConnectionError("lost"))
    await sender._reconnect_task
    assert _queued_searches(sender) == ["SearchPostsRequest"]
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_a_cancel_of_the_call_stays_a_cancel_and_restores_the_settings() -> None:
    reader, client = _real_reader()
    sender = _connected_sender(client)
    call = asyncio.ensure_future(reader.search_posts_words_page("tram", cursor=None, limit=100))
    await _on_the_wire(sender)
    assert _settings(client) == (0, False)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert _settings(client) == (_REQUEST_RETRIES, True)


def _failing_sender(client: Any, seen: list[tuple[str, tuple[int, bool]]]) -> None:
    """Every request is answered with a server error."""

    def send(request: Any, ordered: bool = False) -> asyncio.Future[object]:
        seen.append((_name(request), _settings(client)))
        future: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        future.set_exception(errors.RpcCallFailError(request))
        return future

    client._sender.send = send


async def test_a_server_error_sends_a_word_search_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: real_sleep(0))  # Telethon waits 2 s
    reader, client = _real_reader()
    seen: list[tuple[str, tuple[int, bool]]] = []
    _failing_sender(client, seen)
    client._sender._user_connected = True
    with pytest.raises(NotAnswering):
        await reader.search_posts_words_page("tram", cursor=None, limit=100)
    assert seen == [("SearchPostsRequest", (0, False))]
    assert _settings(client) == (_REQUEST_RETRIES, True)

    # The question about free searches and a hashtag search keep the settings of today.
    for name, call in (
        ("CheckSearchPostsFloodRequest", lambda: reader.posts_quota("tram")),
        ("SearchPostsRequest", lambda: reader.search_posts_page("ai", cursor=None, limit=100)),
    ):
        seen.clear()
        with pytest.raises(NotAnswering):
            await call()
        assert seen == [(name, (_REQUEST_RETRIES, True))] * (_REQUEST_RETRIES + 1)


@pytest.mark.parametrize(
    "client",
    [
        SimpleNamespace(_sender=SimpleNamespace(_auto_reconnect=True)),
        SimpleNamespace(_request_retries=5),
        SimpleNamespace(_request_retries=5, _sender=SimpleNamespace()),
        SimpleNamespace(
            _request_retries=5,
            _sender=SimpleNamespace(_auto_reconnect=True, _user_connected=True),
        ),
        SimpleNamespace(
            _request_retries=5,
            _sender=SimpleNamespace(_auto_reconnect=True, _reconnecting=False),
        ),
    ],
    ids=["no retries", "no sender", "no auto reconnect", "no reconnecting", "no connected"],
)
async def test_a_library_without_a_setting_gets_no_word_search(client: Any) -> None:
    # `client` cannot be called, so a request would fail this test with a TypeError.
    with pytest.raises(InvalidInput) as info:
        await TelethonReader(client).search_posts_words_page("tram", cursor=None, limit=100)
    assert info.value.text == POSTS_WORDS_CANNOT_SEND_ONCE


async def test_fake_search_posts_page_serves_pages_by_cursor_and_logs_calls() -> None:
    fake = FakeTelegram()
    cursor = PostsCursor(1, "peer", 5)
    first = PostsPage((), cursor, False)
    fake.posts_pages = {None: first}
    assert await fake.search_posts_page("ai", cursor=None, limit=100) == first
    last = await fake.search_posts_page("ai", cursor=cursor, limit=100)
    assert last.exhausted is True
    assert [c[1][1] for c in fake.calls] == [None, cursor]


async def test_forward_source_kind_and_number() -> None:
    bot = _person(21, "Helper", bot=True)
    mega = _channel(31, megagroup=True)
    chan = _channel(32, broadcast=True)
    cases = [
        (types.PeerUser(20), _person(20, "Bob"), 20, ChatKind.PERSON),
        (types.PeerUser(21), bot, 21, ChatKind.BOT),
        (types.PeerChat(40), None, -40, ChatKind.GROUP),
        (types.PeerChannel(31), mega, -1000000000031, ChatKind.SUPERGROUP),
        (types.PeerChannel(32), chan, -1000000000032, ChatKind.CHANNEL),
    ]
    messages = []
    for index, (peer, entity, _, _) in enumerate(cases, start=1):
        header = types.MessageFwdHeader(date=T0, from_id=peer)
        entities = (entity,) if entity is not None else ()
        messages.append(_msg(index, fwd_from=header, forward=_forward(header, *entities)))
    hidden = types.MessageFwdHeader(date=T0, from_name="Someone")
    messages.append(_msg(9, fwd_from=hidden, forward=_forward(hidden)))
    messages.append(_msg(10))
    page = await _read(messages)
    got = [
        (m.forward_source.chat_id, m.forward_source.kind) if m.forward_source else None
        for m in page.messages
    ]
    assert got == [(c, k) for _, _, c, k in cases] + [None, None]


async def test_sender_source_kind_and_number() -> None:
    owner = _person(1, "Me", is_self=True)
    bot = _person(21, "Helper", bot=True)
    mega = _channel(31, megagroup=True)
    chan = _channel(32, broadcast=True)
    group = _chat(40)
    cases = [
        (owner, 1, ChatKind.SAVED_MESSAGES),
        (bot, 21, ChatKind.BOT),
        (_person(20, "Bob"), 20, ChatKind.PERSON),
        (chan, -1000000000032, ChatKind.CHANNEL),
        (mega, -1000000000031, ChatKind.SUPERGROUP),
        (group, -40, ChatKind.GROUP),
    ]
    page = await _read([_msg(i, sender=s) for i, (s, _, _) in enumerate(cases, start=1)])
    got = [
        (m.sender_source.chat_id, m.sender_source.kind) for m in page.messages if m.sender_source
    ]
    assert got == [(c, k) for _, c, k in cases]
    first = page.messages[0].sender_source
    assert first is not None
    assert (first.name, first.username, first.contact) == ("", None, None)


async def test_sender_source_from_peer_when_sender_not_loaded() -> None:
    by_user = _no_sender(_msg(3))
    by_user.from_id = types.PeerUser(20)
    by_channel = _no_sender(_msg(2))
    by_channel.from_id = types.PeerChannel(32)
    page = await _read([by_user, by_channel, _no_sender(_msg(1))])
    got = [
        (m.sender_source.chat_id, m.sender_source.kind) if m.sender_source else None
        for m in page.messages
    ]
    assert got == [(20, ChatKind.PERSON), (-1000000000032, ChatKind.CHANNEL), None]


async def test_forward_source_kind_known_only_with_a_loaded_entity() -> None:
    chan = _channel(32, broadcast=True)
    loaded = types.MessageFwdHeader(date=T0, from_id=types.PeerChannel(32))
    bare = types.MessageFwdHeader(date=T0, from_id=types.PeerChannel(33))
    page = await _read(
        [
            _msg(2, fwd_from=bare, forward=_forward(bare)),
            _msg(1, fwd_from=loaded, forward=_forward(loaded, chan)),
        ]
    )
    got = [m.forward_source.kind_known if m.forward_source else None for m in page.messages]
    assert got == [False, True]


# --- unread state (spec 006) -------------------------------------------------

_NOW = datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.UTC)


async def _unread_of(dialog: MagicMock) -> UnreadState | None:
    client = _client_with([dialog], [])
    result = await TelethonReader(client, clock=lambda: _NOW).list_dialogs()
    return result[0].unread


async def test_unread_count_mentions_and_date_are_copied() -> None:
    date = datetime.datetime(2026, 11, 26, 8, 30, tzinfo=datetime.UTC)
    state = await _unread_of(_dialog(_user(1), "A", unread_count=7, mentions=2, date=date))
    assert state == UnreadState(count=7, mentions=2, marked_unread=False, last_date=date, mute=None)


async def test_unread_mark_unset_is_false() -> None:
    state = await _unread_of(_dialog(_user(1), "A", unread_mark=None))
    assert state is not None
    assert state.marked_unread is False


async def test_unread_mark_set_is_true() -> None:
    state = await _unread_of(_dialog(_user(1), "A", unread_mark=True))
    assert state is not None
    assert state.marked_unread is True


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (types.PeerNotifySettings(mute_until=_NOW + datetime.timedelta(hours=1)), True),
        (types.PeerNotifySettings(mute_until=_NOW - datetime.timedelta(hours=1)), False),
        (
            types.PeerNotifySettings(mute_until=datetime.datetime.fromtimestamp(0, datetime.UTC)),
            False,
        ),
        (types.PeerNotifySettings(silent=True), True),
        (types.PeerNotifySettings(silent=False), False),
        (types.PeerNotifySettings(), None),
        (None, None),
    ],
    ids=["future", "past", "zero", "silent", "not-silent", "unset", "no-settings"],
)
async def test_explicit_mute(
    settings: types.PeerNotifySettings | None, expected: bool | None
) -> None:
    state = await _unread_of(_dialog(_user(1), "A", notify_settings=settings))
    assert state is not None
    assert state.mute is expected


async def test_bare_magicmock_dialog_has_no_unread() -> None:
    entity = _user(1)
    dialog = MagicMock()
    dialog.entity = entity
    dialog.id = utils.get_peer_id(entity)
    dialog.name = "A"
    state = await _unread_of(dialog)
    assert state == UnreadState(count=0, mentions=0, marked_unread=False, last_date=None, mute=None)


async def test_dialog_without_unread_mark_attribute() -> None:
    dialog = _dialog(_user(1), "A", unread_count=3)
    dialog.dialog = SimpleNamespace()  # a raw dialog with no unread_mark and no notify_settings
    state = await _unread_of(dialog)
    assert state is not None
    assert (state.count, state.marked_unread, state.mute) == (3, False, None)


# --- last message and deleted flag (spec 019) --------------------------------


def _last(message: object) -> MagicMock:
    dialog = _dialog(_user(1), "Anna Test")
    dialog.message = message
    return dialog


def _plain(out: object) -> types.Message:
    return types.Message(
        id=1,
        peer_id=types.PeerUser(1),
        date=_NOW,
        message="synthetic",
        out=out,  # type: ignore[arg-type]
    )


def _non_bool_out() -> types.Message:
    message = _plain(False)
    message.out = "yes"  # type: ignore[assignment]  # the constructor coerces, so set it after
    return message


def _service(action: object, *, out: bool = False) -> types.MessageService:
    return types.MessageService(
        id=1,
        peer_id=types.PeerUser(1),
        date=_NOW,
        action=action,  # type: ignore[arg-type]
        out=out,
    )


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (_plain(True), True),
        (_plain(False), False),
        (_service(types.MessageActionPhoneCall(call_id=1), out=False), False),
        (_service(types.MessageActionPhoneCall(call_id=1), out=True), True),
        (None, None),
        (_non_bool_out(), None),
    ],
    ids=["out", "in", "call-in", "call-out", "none", "non-bool"],
)
async def test_last_out_read_from_message(message: object, expected: bool | None) -> None:
    state = await _unread_of(_last(message))
    assert state is not None
    assert state.last_out is expected


async def test_message_empty_gives_no_last_out() -> None:
    empty = types.MessageEmpty(id=1, peer_id=types.PeerUser(1), date=_NOW)  # type: ignore[call-arg]
    state = await _unread_of(_last(empty))
    assert state is not None
    assert state.last_out is None
    assert state.last_signup is False


async def test_last_out_ignores_raw_dialog() -> None:
    dialog = _last(_plain(False))
    dialog.dialog = SimpleNamespace(out=True)
    state = await _unread_of(dialog)
    assert state is not None
    assert state.last_out is False


async def test_signup_notice_sets_last_signup() -> None:
    state = await _unread_of(_last(_service(types.MessageActionContactSignUp())))
    assert state is not None
    assert state.last_signup is True


async def test_phone_call_is_not_signup() -> None:
    state = await _unread_of(_last(_service(types.MessageActionPhoneCall(call_id=1))))
    assert state is not None
    assert state.last_signup is False


async def test_last_call_comes_from_last_message() -> None:
    # Spec 025: the oldest message of the chat is an answered video call, the last one a missed
    # voice call. Only the last message counts, so a mutation that takes the first message fails.
    oldest = _service(
        types.MessageActionPhoneCall(
            call_id=1, video=True, reason=types.PhoneCallDiscardReasonHangup(), duration=60
        )
    )
    last = _service(
        types.MessageActionPhoneCall(call_id=2, reason=types.PhoneCallDiscardReasonMissed())
    )
    dialog = _last(last)
    dialog.dialog_messages = [last, oldest]  # newest first; the reader must not look at these
    state = await _unread_of(dialog)
    assert state is not None
    assert state.last_call == CallInfo(
        video=False, outgoing=False, result=CallResult.MISSED, duration=None
    )


async def test_last_call_is_none_for_other_messages() -> None:
    for message in (_plain(False), _service(types.MessageActionContactSignUp()), None):
        state = await _unread_of(_last(message))
        assert state is not None
        assert state.last_call is None


async def test_plain_message_is_not_signup() -> None:
    state = await _unread_of(_last(_plain(False)))
    assert state is not None
    assert state.last_signup is False


@pytest.mark.parametrize(
    ("entity", "expected"),
    [
        (_user(1, deleted=True), True),
        (_user(2, deleted=False), False),
        (_user(3), False),
        (_user(4, bot=True, deleted=False), False),
        (_chat(5), False),
        (_channel(6), False),
    ],
    ids=["deleted", "not-deleted", "unset", "bot", "group", "channel"],
)
async def test_deleted_flag_from_user(entity: object, expected: bool) -> None:
    client = _client_with([_dialog(entity, "X")], [])
    result = await TelethonReader(client, clock=lambda: _NOW).list_dialogs()
    assert result[0].deleted is expected


# --- notify_defaults ---------------------------------------------------------

_NOW = datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.UTC)


def _defaults_client(*results: object) -> MagicMock:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=list(results))
    return client


def _requests_sent(client: MagicMock) -> list[object]:
    return [call.args[0] for call in client.call_args_list]


async def test_notify_defaults_sends_three_requests_with_the_three_input_types() -> None:
    plain = types.PeerNotifySettings()
    client = _defaults_client(plain, plain, plain)
    await TelethonReader(client, clock=lambda: _NOW).notify_defaults()
    sent = _requests_sent(client)
    assert [type(r) for r in sent] == [functions.account.GetNotifySettingsRequest] * 3
    assert [type(r.peer) for r in sent] == [  # type: ignore[attr-defined]
        types.InputNotifyUsers,
        types.InputNotifyChats,
        types.InputNotifyBroadcasts,
    ]


async def test_notify_defaults_maps_each_result_to_its_own_type() -> None:
    future = _NOW + datetime.timedelta(days=30)
    client = _defaults_client(
        types.PeerNotifySettings(silent=False),
        types.PeerNotifySettings(mute_until=future),
        types.PeerNotifySettings(silent=True),
    )
    result = await TelethonReader(client, clock=lambda: _NOW).notify_defaults()
    assert result == NotifyDefaults(users=False, groups=True, channels=True)


async def test_notify_defaults_unset_and_past_date_mean_not_muted() -> None:
    past = _NOW - datetime.timedelta(days=1)
    client = _defaults_client(
        types.PeerNotifySettings(), types.PeerNotifySettings(mute_until=past), object()
    )
    result = await TelethonReader(client, clock=lambda: _NOW).notify_defaults()
    assert result == NotifyDefaults(False, False, False)


async def test_notify_defaults_translates_an_error_in_one_request() -> None:
    plain = types.PeerNotifySettings()
    client = _defaults_client(plain, _rpc(errors.FloodWaitError), plain)
    with pytest.raises(TgError):
        await TelethonReader(client, clock=lambda: _NOW).notify_defaults()
    assert len(_requests_sent(client)) == 2  # stopped at the error, no fallback


async def test_notify_defaults_flood_wait_keeps_seconds() -> None:
    err = errors.FloodWaitError(request=None, capture=7)
    client = _defaults_client(types.PeerNotifySettings(), types.PeerNotifySettings(), err)
    with pytest.raises(FloodWait) as info:
        await TelethonReader(client, clock=lambda: _NOW).notify_defaults()
    assert info.value.seconds == 7


async def test_notify_defaults_unauthorized_is_session_ended() -> None:
    client = _defaults_client(_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await TelethonReader(client, clock=lambda: _NOW).notify_defaults()


async def test_fake_scripts_notify_defaults() -> None:
    fake = FakeTelegram()
    assert await fake.notify_defaults() == NotifyDefaults(False, False, False)
    fake.notify_defaults_value = NotifyDefaults(True, False, True)
    fake.errors["notify_defaults"] = Offline()
    with pytest.raises(Offline):
        await fake.notify_defaults()
    assert await fake.notify_defaults() == NotifyDefaults(True, False, True)
    assert [c[0] for c in fake.calls] == ["notify_defaults"] * 3


async def test_dialog_pass_plus_defaults_send_only_allowed_request_classes() -> None:
    client = _client_with([_dialog(_user(1), "A")], [])
    plain = types.PeerNotifySettings()
    client.side_effect = AsyncMock(side_effect=[plain, plain, plain])
    reader = TelethonReader(client, clock=lambda: _NOW)
    await reader.list_dialogs()
    await reader.notify_defaults()
    classes = {type(r).__name__ for r in _requests_sent(client)}
    allowed = {"GetNotifySettingsRequest"}  # the dialog pass sends through iter_dialogs only
    assert classes <= allowed and len(_requests_sent(client)) == 3
    assert client.iter_dialogs.call_count == 2


# --- search_messages with a sender (spec 010, slice 2) ---------------------

PARTNER = ChatInfo(7, ChatKind.PERSON, "Anna Test", "anna_test", False)


def _from(mid: int, uid: int, minutes_ago: int = 0) -> CustomMessage:
    """A message written by the user `uid` (a marked sender number, as Telethon sets it)."""
    msg = _msg(mid, minutes_ago=minutes_ago)
    msg._sender_id = uid
    return msg


def _anna_peer() -> types.InputPeerUser:
    return types.InputPeerUser(user_id=7, access_hash=11)


def _reader_with_sender(client: MagicMock, chat: ChatInfo = GROUP) -> TelethonReader:
    reader = _reader_for(client, chat)
    reader._peers[7] = _anna_peer()  # type: ignore[attr-defined]
    return reader


async def test_group_sender_is_sent_as_an_input_peer_object_and_words_are_left_out() -> None:
    client = _search_client([_from(2, 7), _from(1, 7)])
    page = await _reader_with_sender(client).search_messages(
        _readable(GROUP), words=None, limit=5, sender=7
    )
    peer, kwargs = client.iter_call
    assert peer == types.InputPeerChat(3)
    assert type(kwargs["from_user"]) is types.InputPeerUser
    assert kwargs == {"limit": 6, "from_user": _anna_peer()}
    assert [m.id for m in page.messages] == [2, 1]


async def test_group_sender_with_words_sends_search_and_before_hint() -> None:
    before = _msg(1).date
    client = _search_client([_from(1, 7, minutes_ago=5)])
    await _reader_with_sender(client).search_messages(
        _readable(GROUP), words="trip", limit=5, sender=7, before=before
    )
    kwargs = client.iter_call[1]
    assert kwargs["search"] == "trip"
    assert kwargs["offset_date"] == before.astimezone(UTC)
    assert type(kwargs["from_user"]) is types.InputPeerUser


async def test_a_sender_without_a_known_peer_is_not_found_and_nothing_is_sent() -> None:
    client = _search_client([_from(1, 7)])
    with pytest.raises(TgError) as info:
        await _reader_for(client).search_messages(_readable(GROUP), words=None, limit=5, sender=7)
    assert info.value.error_name == "SenderNotFound"
    client.iter_messages.assert_not_called()


async def test_one_to_one_chat_sends_no_from_user_and_filters_by_sender_itself() -> None:
    client = _search_client([_from(3, 99), _from(2, 7), _from(1, 99)])
    reader = _reader_for(client, PARTNER)
    reader._peers[7] = types.InputPeerUser(user_id=7, access_hash=11)  # type: ignore[attr-defined]
    page = await reader.search_messages(
        _readable(PARTNER), words=None, limit=5, sender=7, scan_limit=3000
    )
    assert "from_user" not in client.iter_call[1]
    assert client.iter_call[1]["limit"] == 3000
    assert [m.id for m in page.messages] == [2]


async def test_own_filter_finds_a_far_back_message_past_250_others() -> None:
    messages = [_from(300 - i, 99, minutes_ago=i) for i in range(250)]
    messages.append(_from(1, 7, minutes_ago=300))
    reader = _user_chat_reader(messages)
    page = await reader.search_messages(
        _readable(PARTNER), words=None, limit=5, sender=7, scan_limit=3000
    )
    assert [m.id for m in page.messages] == [1]
    assert page.more is False


def _user_chat_reader(messages: list[CustomMessage]) -> TelethonReader:
    """A reader whose chat 7 is a one-to-one chat (an InputPeerUser, so the own filter runs)."""
    reader = _reader_for(_search_client(messages), PARTNER)
    reader._peers[7] = _anna_peer()  # type: ignore[attr-defined]
    return reader


async def test_own_filter_budget_stop_counts_messages_that_are_not_results() -> None:
    reader = _user_chat_reader([_from(n, 99, minutes_ago=n) for n in range(1, 6)])
    calls = iter([False, False, True])
    page = await reader.search_messages(
        _readable(PARTNER), words=None, limit=5, sender=7, should_stop=lambda: next(calls)
    )
    assert page.messages == ()
    assert page.more is True
    assert page.scanned_until == _from(3, 99, minutes_ago=3).date


async def test_own_filter_scan_cap_stops_when_nothing_matches() -> None:
    reader = _user_chat_reader([_from(n, 99, minutes_ago=n) for n in range(1, 6)])
    page = await reader.search_messages(
        _readable(PARTNER), words=None, limit=5, sender=7, scan_limit=2
    )
    assert page.messages == ()
    assert page.more is True
    assert page.scanned_until == _from(2, 99, minutes_ago=2).date


def _resolved_user(user: types.User) -> MagicMock:
    result = MagicMock()
    result.peer = types.PeerUser(user.id)
    result.users = [user]
    result.chats = []
    return result


async def test_resolve_sender_returns_a_person_and_keeps_the_input_peer() -> None:
    user = _person(7, "Anna", "Test", username="anna_test")
    client = MagicMock()
    client.side_effect = AsyncMock(return_value=_resolved_user(user))
    reader = TelethonReader(client)
    info = await reader.resolve_sender("anna_test")
    assert info == ChatInfo(7, ChatKind.PERSON, "Anna Test", "anna_test", False, joined=False)
    (request,) = client.call_args.args
    assert type(request).__name__ == "ResolveUsernameRequest"
    assert type(reader._peers[7]) is types.InputPeerUser  # type: ignore[attr-defined]


async def test_resolve_sender_kinds_bot_owner_supergroup_channel() -> None:
    cases = [
        (_resolved_user(_person(8, "Bot", bot=True, username="helper_test_bot")), ChatKind.BOT),
        (
            _resolved_user(_person(9, "Own", is_self=True, username="owner_test")),
            ChatKind.SAVED_MESSAGES,
        ),
    ]
    for resolved, kind in cases:
        client = MagicMock()
        client.side_effect = AsyncMock(return_value=resolved)
        info = await TelethonReader(client).resolve_sender("x_test_name")
        assert info is not None
        assert info.kind is kind
    for megagroup, kind in ((True, ChatKind.SUPERGROUP), (False, ChatKind.CHANNEL)):
        client = MagicMock()
        client.side_effect = AsyncMock(
            return_value=_resolved(types.PeerChannel(777), _public_channel(megagroup=megagroup))
        )
        reader = TelethonReader(client)
        info = await reader.resolve_sender("public_test_channel")
        assert info is not None
        assert info.kind is kind
        assert -1000000000777 not in reader._peers  # type: ignore[attr-defined]


async def test_resolve_sender_unknown_and_invalid_names_give_none() -> None:
    for error in (errors.UsernameNotOccupiedError, errors.UsernameInvalidError):
        client = MagicMock()
        client.side_effect = AsyncMock(side_effect=_rpc(error))
        assert await TelethonReader(client).resolve_sender("nobody_test_404") is None


async def test_own_filter_counts_a_forward_as_the_forwarders_message() -> None:
    forwarded = _from(2, 7)  # written (forwarded) by user 7 ...
    forwarded.fwd_from = types.MessageFwdHeader(date=T0, from_id=types.PeerUser(99))  # ... from 99
    reader = _user_chat_reader([forwarded, _from(1, 99)])
    page = await reader.search_messages(_readable(PARTNER), words=None, limit=5, sender=7)
    assert [m.id for m in page.messages] == [2]


# --- common_chats_page (spec 014) ------------------------------------------


def _common_reader(*results: object) -> tuple[TelethonReader, MagicMock]:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=list(results))
    reader = TelethonReader(client)
    reader._peers[5] = types.InputPeerUser(5, 99)  # type: ignore[attr-defined]
    return reader, client


async def test_common_chats_sends_one_request_with_an_input_user_max_id_and_limit() -> None:
    reader, client = _common_reader(types.messages.Chats(chats=[]))
    await reader.common_chats_page(5, max_id=7, limit=100)
    (request,) = _requests_sent(client)
    assert isinstance(request, functions.messages.GetCommonChatsRequest)
    assert isinstance(request.user_id, types.InputUser)
    assert (request.user_id.user_id, request.max_id, request.limit) == (5, 7, 100)


async def test_common_chats_gives_the_same_marked_numbers_as_the_dialog_pass() -> None:
    chats = [_chat(10), _channel(20, megagroup=True)]
    reader, _ = _common_reader(types.messages.Chats(chats=chats))
    page = await reader.common_chats_page(5, max_id=0, limit=100)
    assert page.chat_ids == (utils.get_peer_id(chats[0]), utils.get_peer_id(chats[1]))
    assert page.chat_ids == (-10, -1000000000020)
    assert page.next_max_id is None


async def test_common_chats_a_full_page_or_a_larger_count_gives_the_next_max_id() -> None:
    full, _ = _common_reader(types.messages.Chats(chats=[_chat(10), _chat(11)]))
    assert (await full.common_chats_page(5, max_id=0, limit=2)).next_max_id == 11
    sliced, _ = _common_reader(types.messages.ChatsSlice(chats=[_chat(10)], count=3))
    assert (await sliced.common_chats_page(5, max_id=0, limit=100)).next_max_id == 10


async def test_common_chats_a_person_with_no_known_peer_is_not_found() -> None:
    reader, client = _common_reader()
    with pytest.raises(TgError) as caught:
        await reader.common_chats_page(6, max_id=0, limit=100)
    assert caught.value.error_name == "SenderNotFound"
    assert _requests_sent(client) == []


async def test_common_chats_an_invalid_user_gives_an_empty_page() -> None:
    reader, _ = _common_reader(_rpc(errors.UserIdInvalidError))
    page = await reader.common_chats_page(5, max_id=0, limit=100)
    assert (page.chat_ids, page.next_max_id) == ((), None)


async def test_common_chats_other_errors_are_translated() -> None:
    reader, _ = _common_reader(_rpc(errors.MsgIdInvalidError))
    with pytest.raises(TgError) as caught:
        await reader.common_chats_page(5, max_id=0, limit=100)
    assert caught.value.error_name == "MsgIdInvalid"
    reader, _ = _common_reader(errors.FloodWaitError(request=None, capture=7))
    with pytest.raises(FloodWait) as flood:
        await reader.common_chats_page(5, max_id=0, limit=100)
    assert flood.value.seconds == 7
    reader, _ = _common_reader(_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await reader.common_chats_page(5, max_id=0, limit=100)


async def test_fake_pages_the_shared_list_with_an_opaque_max_id() -> None:
    fake = FakeTelegram()
    fake.common_chats = {5: [-1, -2, -3]}
    first = await fake.common_chats_page(5, max_id=0, limit=2)
    second = await fake.common_chats_page(5, max_id=first.next_max_id or 0, limit=2)
    assert (first.chat_ids, second.chat_ids, second.next_max_id) == ((-1, -2), (-3,), None)


# Spec 022: last message number, service flag and the peer's read marker.
def _with_outbox(marker: object) -> MagicMock:
    dialog = _last(_plain(True))
    dialog.dialog = types.Dialog(
        peer=types.PeerUser(1),
        top_message=1,
        read_inbox_max_id=0,
        read_outbox_max_id=0,
        unread_count=0,
        unread_mentions_count=0,
        unread_reactions_count=0,
        unread_poll_votes_count=0,
        notify_settings=types.PeerNotifySettings(),
    )
    dialog.dialog.read_outbox_max_id = marker  # type: ignore[assignment]
    return dialog


async def test_last_id_guard() -> None:
    empty = types.MessageEmpty(id=5, peer_id=types.PeerUser(1), date=_NOW)  # type: ignore[call-arg]
    bool_id = _plain(True)
    bool_id.id = True  # type: ignore[assignment]
    cases = [
        (_plain(True), 1),
        (_service(types.MessageActionPhoneCall(call_id=1)), 1),
        (None, None),
        (empty, None),
        (bool_id, None),
        (MagicMock(), None),
    ]
    for message, expected in cases:
        state = await _unread_of(_last(message))
        assert state is not None
        assert state.last_id == expected


async def test_last_service_only_for_service_message() -> None:
    call = await _unread_of(_last(_service(types.MessageActionPhoneCall(call_id=1))))
    plain = await _unread_of(_last(_plain(False)))
    mock = await _unread_of(_last(MagicMock()))
    assert call is not None and plain is not None and mock is not None
    assert (call.last_service, plain.last_service, mock.last_service) == (True, False, False)


async def test_outbox_marker_guard() -> None:
    cases = [(12, 12), (True, None)]
    for marker, expected in cases:
        state = await _unread_of(_with_outbox(marker))
        assert state is not None
        assert state.outbox_read_max == expected
    state = await _unread_of(_last(_plain(True)))
    assert state is not None
    assert state.outbox_read_max is None


# --- outbox_read_date (spec 022, slice 2) --------------------------------------------------

_READ_AT = datetime.datetime(2026, 12, 18, 9, 40, tzinfo=datetime.UTC)


def _outbox_reader(*results: object) -> tuple[TelethonReader, MagicMock]:
    client = MagicMock()
    client.side_effect = AsyncMock(side_effect=list(results))
    reader = TelethonReader(client)
    reader._peers[5] = types.InputPeerUser(5, 99)  # type: ignore[attr-defined]
    reader._peers[-10] = types.InputPeerChat(10)  # type: ignore[attr-defined]
    return reader, client


def _bad_request(message: str) -> errors.RPCError:
    return errors.BadRequestError(request=None, message=message)


async def test_outbox_read_date_success_gives_the_date() -> None:
    reader, client = _outbox_reader(types.OutboxReadDate(date=_READ_AT))
    assert await reader.outbox_read_date(5, 12) == OutboxRead(_READ_AT)
    (request,) = _requests_sent(client)
    assert isinstance(request, functions.messages.GetOutboxReadDateRequest)
    assert (request.peer, request.msg_id) == (types.InputPeerUser(5, 99), 12)


async def test_outbox_read_date_without_a_datetime_gives_none() -> None:
    reader, _ = _outbox_reader(types.OutboxReadDate(date=None))
    assert await reader.outbox_read_date(5, 12) == OutboxRead(None)


@pytest.mark.parametrize(
    "refusal",
    [
        _rpc(errors.UserPrivacyRestrictedError),
        _rpc(errors.MessageIdInvalidError),
        _rpc(errors.PeerIdInvalidError),
        _bad_request("MESSAGE_NOT_READ_YET"),
        _bad_request("MESSAGE_TOO_OLD"),
        _bad_request("message_too_old"),
    ],
)
async def test_outbox_read_date_expected_refusal_gives_none(refusal: errors.RPCError) -> None:
    reader, _ = _outbox_reader(refusal)
    assert await reader.outbox_read_date(5, 12) == OutboxRead(None)


async def test_named_privacy_error_matched_by_class() -> None:
    # The trap: the named class carries its base's generic message, not its own name.
    refusal = _rpc(errors.UserPrivacyRestrictedError)
    assert refusal.message == "FORBIDDEN"
    reader, _ = _outbox_reader(refusal)
    assert await reader.outbox_read_date(5, 12) == OutboxRead(None)


async def test_outbox_read_date_owner_setting_gives_owner_blocked() -> None:
    refusal = errors.ForbiddenError(request=None, message="YOUR_PRIVACY_RESTRICTED")
    reader, _ = _outbox_reader(refusal)
    assert await reader.outbox_read_date(5, 12) == OutboxRead(None, owner_blocked=True)


async def test_outbox_read_date_flood_wait_becomes_flood_wait() -> None:
    reader, _ = _outbox_reader(errors.FloodWaitError(request=None, capture=30))
    with pytest.raises(FloodWait) as caught:
        await reader.outbox_read_date(5, 12)
    assert caught.value.seconds == 30


async def test_outbox_read_date_unknown_error_becomes_tg_error() -> None:
    reader, _ = _outbox_reader(_rpc(errors.MsgIdInvalidError))
    with pytest.raises(TgError) as caught:
        await reader.outbox_read_date(5, 12)
    assert type(caught.value) is TgError
    assert caught.value.error_name == "MsgIdInvalid"


async def test_outbox_read_date_unauthorized_becomes_session_ended() -> None:
    reader, _ = _outbox_reader(_rpc(errors.AuthKeyUnregisteredError))
    with pytest.raises(SessionEnded):
        await reader.outbox_read_date(5, 12)


async def test_outbox_read_date_no_peer_or_non_user_peer_sends_nothing() -> None:
    reader, client = _outbox_reader()
    assert await reader.outbox_read_date(6, 12) == OutboxRead(None)
    assert await reader.outbox_read_date(-10, 12) == OutboxRead(None)
    assert _requests_sent(client) == []


# --- spec 025: calls (functional 2.1) ---


def _call_msg(reason: object = None, *, out: bool = False, **kw: Any) -> Any:
    action = types.MessageActionPhoneCall(call_id=1, reason=reason, **kw)  # type: ignore[arg-type]
    msg = _msg(1, "", action=action)
    msg.out = out
    return msg


@pytest.mark.parametrize(
    ("reason", "out", "label"),
    [
        (types.PhoneCallDiscardReasonMissed(), False, "[call: incoming, missed]"),
        (types.PhoneCallDiscardReasonBusy(), False, "[call: incoming, declined]"),
        (types.PhoneCallDiscardReasonHangup(), False, "[call: incoming, answered]"),
        (types.PhoneCallDiscardReasonDisconnect(), False, "[call: incoming, answered]"),
        (
            types.PhoneCallDiscardReasonMigrateConferenceCall(slug="x"),
            False,
            "[call: incoming, answered]",
        ),
        (types.PhoneCallDiscardReasonMissed(), True, "[call: outgoing, not answered]"),
        (types.PhoneCallDiscardReasonBusy(), True, "[call: outgoing, not answered]"),
        (types.PhoneCallDiscardReasonHangup(), True, "[call: outgoing, answered]"),
        (types.PhoneCallDiscardReasonDisconnect(), True, "[call: outgoing, answered]"),
        (None, True, "[call: outgoing]"),
        (None, False, "[call: incoming]"),
    ],
)
async def test_call_endings(reason: object, out: bool, label: str) -> None:
    page = await _read([_call_msg(reason, out=out)])
    assert page.messages[0].media_label == label


async def test_unknown_ending_shows_direction_only() -> None:
    class Unknown(types.PhoneCallDiscardReasonHangup):  # a class the table does not know
        pass

    class Other:
        pass

    page = await _read([_call_msg(Other(), out=True, duration=60)])
    assert page.messages[0].media_label == "[call: outgoing]"
    # a subclass of a known class still counts as that class
    page = await _read([_call_msg(Unknown(), duration=60)])
    assert page.messages[0].media_label == "[call: incoming, answered, 1:00]"


async def test_video_call_word() -> None:
    page = await _read([_call_msg(types.PhoneCallDiscardReasonHangup(), video=True, duration=725)])
    assert page.messages[0].media_label == "[video call: incoming, answered, 12:05]"


@pytest.mark.parametrize(
    ("duration", "text"),
    [(0, ""), (None, ""), (3725, ", 1:02:05"), (60, ", 1:00")],
)
async def test_call_duration(duration: int | None, text: str) -> None:
    page = await _read([_call_msg(types.PhoneCallDiscardReasonHangup(), duration=duration)])
    assert page.messages[0].media_label == f"[call: incoming, answered{text}]"


async def test_migrate_to_a_conference_call_is_answered() -> None:
    reason = types.PhoneCallDiscardReasonMigrateConferenceCall(slug="x")
    page = await _read([_call_msg(reason, duration=60)])
    assert page.messages[0].media_label == "[call: incoming, answered, 1:00]"


async def test_other_actions_stay_service_messages() -> None:
    # changed on purpose by spec 025: "joined Telegram" is now an event. Old action:
    # types.MessageActionContactSignUp()
    page = await _read([_msg(1, "", action=types.MessageActionScreenshotTaken())])
    assert page.messages[0].media_label == "[service message]"


# --- service events as data (spec 025, technical 2.3) ---------------------------------------


def _event_msg(
    action: object,
    *,
    sender_id: int | None = 7,
    entities: list[object] | None = None,
) -> CustomMessage:
    msg = _msg(1, "", action=action)
    msg._sender_id = sender_id  # type: ignore[attr-defined]
    if entities is not None:
        msg._action_entities = entities  # type: ignore[attr-defined]
    return msg


async def _event(msg: CustomMessage) -> EventInfo | None:
    return (await _read([msg])).messages[0].event


_ANNA = _person(7, "Anna", "Test")
_BORIS = _person(8, "Boris", "Test")
_CLARA = _person(9, "Clara", "Test")


async def test_add_by_the_sender_is_a_join() -> None:
    added = types.MessageActionChatAddUser(users=[7])
    assert await _event(_event_msg(added, sender_id=7)) == EventInfo(EventKind.SELF_JOIN)


async def test_add_of_others_names_the_people() -> None:
    added = types.MessageActionChatAddUser(users=[8, 9])
    event = await _event(_event_msg(added, entities=[_BORIS, _CLARA]))
    assert event is not None
    assert event.kind is EventKind.ADD
    assert [p.name for p in event.people] == ["Boris Test", "Clara Test"]
    assert [p.source for p in event.people] == [
        ChatInfo(8, ChatKind.PERSON, "", None, False),
        ChatInfo(9, ChatKind.PERSON, "", None, False),
    ]


async def test_add_of_the_sender_and_another_is_an_add() -> None:
    added = types.MessageActionChatAddUser(users=[7, 8])
    event = await _event(_event_msg(added, entities=[_ANNA, _BORIS]))
    assert event is not None
    assert event.kind is EventKind.ADD


async def test_add_with_no_known_sender_is_an_add() -> None:
    added = types.MessageActionChatAddUser(users=[7])
    event = await _event(_event_msg(added, sender_id=None, entities=[_ANNA]))
    assert event is not None
    assert event.kind is EventKind.ADD


async def test_added_owner_is_saved_messages() -> None:
    me = types.User(id=100, first_name="Owner", last_name="Test", access_hash=1, is_self=True)
    event = await _event(_event_msg(types.MessageActionChatAddUser(users=[100]), entities=[me]))
    assert event is not None
    assert event.people[0].source is not None
    assert event.people[0].source.kind is ChatKind.SAVED_MESSAGES


async def test_only_five_people_are_read_and_the_rest_counted() -> None:
    ids = list(range(20, 27))
    users = [_person(i, f"P{i}") for i in ids]
    event = await _event(
        _event_msg(types.MessageActionChatAddUser(users=ids), entities=list(users))
    )
    assert event is not None
    assert (len(event.people), event.others) == (5, 2)


async def test_missing_entities_give_nameless_people() -> None:
    added = types.MessageActionChatAddUser(users=[8, 9])
    for entities in (None, [None, _CLARA], [_BORIS]):
        event = await _event(_event_msg(added, entities=entities))
        assert event is not None
        assert len(event.people) == 2
    event = await _event(_event_msg(added, entities=[None, _CLARA]))
    assert event is not None
    assert (event.people[0], event.people[1].name) == (Person(None, None), "Clara Test")


async def test_a_user_with_an_empty_name_is_nameless() -> None:
    blank = types.User(id=8, first_name=" ", last_name=None, access_hash=1)
    event = await _event(_event_msg(types.MessageActionChatAddUser(users=[8]), entities=[blank]))
    assert event is not None
    assert event.people == (Person(None, None),)


async def test_add_with_no_ids_has_no_people() -> None:
    event = await _event(_event_msg(types.MessageActionChatAddUser(users=[])))
    assert event == EventInfo(EventKind.ADD)


async def test_delete_by_the_sender_is_a_leave() -> None:
    gone = types.MessageActionChatDeleteUser(user_id=7)
    assert await _event(_event_msg(gone, sender_id=7)) == EventInfo(EventKind.LEAVE)


async def test_delete_of_another_is_a_remove() -> None:
    gone = types.MessageActionChatDeleteUser(user_id=8)
    event = await _event(_event_msg(gone, entities=[_BORIS]))
    assert event is not None
    assert (event.kind, [p.name for p in event.people]) == (EventKind.REMOVE, ["Boris Test"])


async def test_delete_with_no_known_sender_is_a_remove() -> None:
    gone = types.MessageActionChatDeleteUser(user_id=7)
    event = await _event(_event_msg(gone, sender_id=None))
    assert event is not None
    assert event.kind is EventKind.REMOVE


async def test_join_by_link_names_the_inviter() -> None:
    link = types.MessageActionChatJoinedByLink(inviter_id=7)
    event = await _event(_event_msg(link, sender_id=8, entities=[_ANNA]))
    assert event is not None
    assert (event.kind, [p.name for p in event.people]) == (EventKind.JOIN_BY_LINK, ["Anna Test"])


async def test_join_by_link_without_the_inviter_entity() -> None:
    event = await _event(_event_msg(types.MessageActionChatJoinedByLink(inviter_id=7)))
    assert event == EventInfo(EventKind.JOIN_BY_LINK, people=(Person(None, None),))


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        (types.MessageActionChatJoinedByRequest(), EventInfo(EventKind.JOIN_BY_REQUEST)),
        (
            types.MessageActionChatCreate(title="Trip", users=[7]),
            EventInfo(EventKind.GROUP_CREATED, title="Trip"),
        ),
        (
            types.MessageActionChannelCreate(title="Trip"),
            EventInfo(EventKind.CHANNEL_CREATED, title="Trip"),
        ),
        (
            types.MessageActionChatEditTitle(title="Holiday"),
            EventInfo(EventKind.TITLE_CHANGED, title="Holiday"),
        ),
        (types.MessageActionChatEditPhoto(photo=_PHOTO.photo), EventInfo(EventKind.PHOTO_CHANGED)),
        (types.MessageActionChatDeletePhoto(), EventInfo(EventKind.PHOTO_REMOVED)),
        (types.MessageActionPinMessage(), EventInfo(EventKind.PIN)),
        (
            types.MessageActionGroupCall(call=types.InputGroupCall(id=1, access_hash=1)),
            EventInfo(EventKind.VIDEO_CHAT_STARTED),
        ),
        (
            types.MessageActionGroupCall(
                call=types.InputGroupCall(id=1, access_hash=1), duration=3730
            ),
            EventInfo(EventKind.VIDEO_CHAT_ENDED, duration=3730),
        ),
        (
            types.MessageActionGroupCall(
                call=types.InputGroupCall(id=1, access_hash=1), duration=0
            ),
            EventInfo(EventKind.VIDEO_CHAT_ENDED, duration=0),
        ),
        (
            types.MessageActionChatMigrateTo(channel_id=5),
            EventInfo(EventKind.UPGRADED_TO_SUPERGROUP),
        ),
        (
            types.MessageActionChannelMigrateFrom(title="Trip", chat_id=3),
            EventInfo(EventKind.CREATED_FROM_GROUP),
        ),
        (types.MessageActionContactSignUp(), EventInfo(EventKind.JOINED_TELEGRAM)),
    ],
)
async def test_every_other_listed_action_class(action: object, expected: EventInfo) -> None:
    page = await _read([_event_msg(action)])
    assert page.messages[0].event == expected
    assert page.messages[0].media_label is None


_CALL_REF = types.InputGroupCall(id=1, access_hash=1)


@pytest.mark.parametrize(
    "action",
    [
        types.MessageActionPaymentSent(currency="USD", total_amount=100),
        types.MessageActionGiftPremium(currency="USD", amount=100, days=30),
        types.MessageActionGiftStars(currency="USD", amount=100, stars=50),
        types.MessageActionGiveawayLaunch(),
        types.MessageActionSetChatTheme(theme=types.ChatTheme(emoticon="x")),
        types.MessageActionSetMessagesTTL(period=3600),
        types.MessageActionScreenshotTaken(),
        types.MessageActionGameScore(game_id=1, score=5),
        types.MessageActionTopicCreate(title="Topic", icon_color=0),
        types.MessageActionTopicEdit(title="Topic"),
        types.MessageActionInviteToGroupCall(call=_CALL_REF, users=[8]),
        types.MessageActionGroupCallScheduled(call=_CALL_REF, schedule_date=T0),
        types.MessageActionConferenceCall(call_id=1),
    ],
)
async def test_unlisted_event_stays_service_message(action: object) -> None:
    page = await _read([_event_msg(action)])
    assert page.messages[0].media_label == "[service message]"
    assert page.messages[0].event is None


async def test_a_call_keeps_its_label_and_has_no_event() -> None:
    action = types.MessageActionPhoneCall(
        call_id=1, reason=types.PhoneCallDiscardReasonMissed(), duration=None
    )
    page = await _read([_event_msg(action)])
    assert page.messages[0].media_label == "[call: incoming, missed]"
    assert page.messages[0].event is None


# --- polls (spec 025): `_poll_info` through the reader ----------------------------------------


async def _poll_of(media: object) -> Any:
    page = await _read([_msg(1, "", media=media)])
    return page.messages[0]


async def test_empty_poll_results_give_options_without_counts() -> None:
    msg = await _poll_of(world.poll("Lunch?", "Pizza", "Sushi"))
    assert msg.media_label == "[poll: Lunch?]"
    assert msg.poll.voters is None
    assert [(o.text, o.votes, o.chosen, o.correct) for o in msg.poll.options] == [
        ("Pizza", None, False, False),
        ("Sushi", None, False, False),
    ]


async def test_poll_counts_chosen_and_flags_are_matched_by_option() -> None:
    media = world.poll(
        "Lunch?", "Pizza", "Sushi", "Soup", votes=[5, 3, None], total=8, chosen=[1], closed=True
    )
    msg = await _poll_of(media)
    assert msg.poll.voters == 8
    assert msg.poll.closed is True
    assert [(o.votes, o.chosen) for o in msg.poll.options] == [(5, False), (3, True), (None, False)]


async def test_min_results_carry_no_own_vote() -> None:
    media = world.poll("Q?", "A", "B", votes=[2, 1], chosen=[0], total=3, minimal=True)
    msg = await _poll_of(media)
    assert [o.chosen for o in msg.poll.options] == [False, False]
    assert [o.votes for o in msg.poll.options] == [2, 1]


async def test_poll_that_hides_its_results_is_flagged() -> None:
    msg = await _poll_of(world.poll("Q?", "A", votes=[3], total=3, hide_results=True))
    assert msg.poll.hide_results is True


async def test_quiz_label_and_correct_answer() -> None:
    media = world.poll("Capital?", "Paris", "Rome", votes=[2, 1], correct=[0], total=3, quiz=True)
    msg = await _poll_of(media)
    assert msg.media_label == "[quiz: Capital?]"
    assert msg.poll.quiz is True
    assert [o.correct for o in msg.poll.options] == [True, False]


async def test_poll_with_several_answers() -> None:
    msg = await _poll_of(world.poll("Q?", "A", "B", votes=[3, 3], total=4, multiple=True))
    assert msg.poll.multiple is True


async def test_public_poll_voters_are_not_named() -> None:
    boris = types.User(id=91234, first_name="Boris", last_name="Test", access_hash=1)
    clara = types.User(id=95678, first_name="Clara", last_name="Test", access_hash=1)
    media = world.poll("Lunch?", "Pizza", votes=[2], total=2, recent_voters=[boris, clara])
    page = await _read([_msg(1, "", media=media)])
    msg = page.messages[0]
    assert "Boris" not in repr(msg)
    assert "Clara" not in repr(msg)
    assert "91234" not in repr(msg)  # not even the number of a voter
    assert "95678" not in repr(msg)
    assert not hasattr(msg.poll, "recent_voters")


async def test_quiz_explanation_is_not_printed() -> None:
    media = world.poll(
        "Capital?", "Paris", votes=[1], correct=[0], total=1, quiz=True, solution="Because ZXQV-7"
    )
    msg = await _poll_of(media)
    assert "ZXQV-7" not in repr(msg)


async def test_missing_total_is_the_sum_for_one_answer() -> None:
    msg = await _poll_of(world.poll("Q?", "A", "B", votes=[5, 3]))
    assert msg.poll.voters == 8


async def test_missing_total_is_the_largest_count_for_several_answers() -> None:
    msg = await _poll_of(world.poll("Q?", "A", "B", votes=[5, 3], multiple=True))
    assert msg.poll.voters == 5


async def test_a_message_without_a_poll_has_none() -> None:
    page = await _read([_msg(1, "hello")])
    assert page.messages[0].poll is None


# --- Spec 059: the owner as sender without a Saved Messages chat ---------------------------------


async def _signed_in(reader: TelethonReader, client: MagicMock, uid: int) -> None:
    client.get_me = AsyncMock(return_value=_person(uid, "Test", "User", phone="10000001234"))
    await reader.get_me()


async def test_the_owner_without_saved_messages_is_sent_as_self_in_a_group() -> None:
    client = _search_client([_from(2, 99), _from(1, 99)])
    reader = _reader_for(client)
    await _signed_in(reader, client, 99)
    page = await reader.search_messages(_readable(GROUP), words=None, limit=5, sender=99)
    assert client.iter_call[1]["from_user"] == types.InputPeerSelf()
    assert [m.id for m in page.messages] == [2, 1]


async def test_the_owner_without_saved_messages_is_filtered_in_a_one_to_one_chat() -> None:
    client = _search_client([_from(3, 99), _from(2, 7)])
    reader = _user_chat_reader([])
    reader._client = client  # type: ignore[attr-defined]
    await _signed_in(reader, client, 99)
    page = await reader.search_messages(_readable(PARTNER), words=None, limit=5, sender=99)
    assert "from_user" not in client.iter_call[1]
    assert [m.id for m in page.messages] == [3]


async def test_another_sender_without_a_peer_is_still_not_found() -> None:
    client = _search_client([_from(1, 7)])
    reader = _reader_for(client)
    await _signed_in(reader, client, 99)
    with pytest.raises(TgError) as info:
        await reader.search_messages(_readable(GROUP), words=None, limit=5, sender=7)
    assert info.value.error_name == "SenderNotFound"
    client.iter_messages.assert_not_called()
