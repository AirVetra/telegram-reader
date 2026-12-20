"""Spec 024: `list_folders` also reads what a folder leaves out (offline, Telethon objects)."""

from unittest.mock import AsyncMock, MagicMock

from telethon.tl import types

from tg_reader.access import FolderRule
from tg_reader.telegram.reader import TelethonReader


def _client(result: object, own_id: int = 99) -> MagicMock:
    client = MagicMock()
    client.side_effect = AsyncMock(return_value=result)
    client.get_me = AsyncMock(return_value=types.User(id=own_id, first_name="Anna Test"))
    return client


def _title(text: str) -> types.TextWithEntities:
    return types.TextWithEntities(text, [])


async def test_dialog_filter_fills_excluded_ids() -> None:
    folder = types.DialogFilter(
        id=2,
        title=_title("Work"),
        pinned_peers=[],
        include_peers=[types.InputPeerUser(7, 1)],
        exclude_peers=[types.InputPeerUser(8, 1), types.InputPeerChannel(5, 1)],
    )
    (rule,) = await TelethonReader(_client([folder])).list_folders()
    assert rule.excluded_ids == frozenset({8, -1000000000005})


async def test_dialog_filter_exclude_muted_flag() -> None:
    folder = types.DialogFilter(
        id=2,
        title=_title("Work"),
        pinned_peers=[],
        include_peers=[],
        exclude_peers=[],
        exclude_muted=True,
    )
    (rule,) = await TelethonReader(_client([folder])).list_folders()
    assert (rule.exclude_muted, rule.exclude_read, rule.exclude_archived) == (True, False, False)


async def test_dialog_filter_exclude_read_and_archived_flags() -> None:
    folder = types.DialogFilter(
        id=2,
        title=_title("Work"),
        pinned_peers=[],
        include_peers=[],
        exclude_peers=[],
        exclude_read=True,
        exclude_archived=True,
    )
    (rule,) = await TelethonReader(_client([folder])).list_folders()
    assert (rule.exclude_muted, rule.exclude_read, rule.exclude_archived) == (False, True, True)


async def test_dialog_filter_keeps_existing_fields() -> None:
    folder = types.DialogFilter(
        id=2,
        title=_title("Work"),
        pinned_peers=[types.InputPeerSelf()],
        include_peers=[types.InputPeerUser(7, 1)],
        exclude_peers=[types.InputPeerUser(8, 1)],
        contacts=True,
        bots=True,
        exclude_muted=True,
    )
    (rule,) = await TelethonReader(_client([folder])).list_folders()
    assert rule == FolderRule(
        title="Work",
        included_ids=frozenset({99, 7}),
        contacts=True,
        bots=True,
        excluded_ids=frozenset({8}),
        exclude_muted=True,
    )


async def test_chatlist_keeps_the_defaults() -> None:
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
    rules = await TelethonReader(_client(result)).list_folders()
    assert rules == [FolderRule(title="Shared", included_ids=frozenset({-4}), is_chatlist=True)]
    assert rules[0].excluded_ids == frozenset()
    assert not (rules[0].exclude_muted or rules[0].exclude_read or rules[0].exclude_archived)
