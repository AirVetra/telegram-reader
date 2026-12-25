"""The per-call checks of tech spec 2.4 that need no specific chat, in order."""

from pathlib import Path

import pytest
from fakes import FakeTelegram

from tg_reader import errors, formatting, secrets_store, service
from tg_reader.access import ExclusionList, FolderRule
from tg_reader.errors import (
    ApiKeysRejected,
    ExclusionListProblem,
    FloodWait,
    FoldersUnreadable,
    KeychainSaveFailed,
    LongWait,
    NotSignedIn,
    Offline,
    SignInInvalid,
    TgError,
)
from tg_reader.secrets_store import Credentials
from tg_reader.telegram.models import ChatInfo, ChatKind
from tg_reader.waits import FloodWaiter

CREDS = Credentials(api_id=1, api_hash="h" * 32, session="s")
GROUP = ChatInfo(-4, ChatKind.GROUP, "Club", None, False)
PERSON = ChatInfo(3, ChatKind.PERSON, "Alice", None, False, contact=True)


async def no_sleep(_: float) -> None:
    return None


def waiter() -> FloodWaiter:
    return FloodWaiter(no_sleep)


def names(fake: FakeTelegram) -> list[str]:
    return [name for name, _ in fake.calls]


def test_load_signed_in_returns_stored_sign_in() -> None:
    secrets_store.save(CREDS)
    assert service.load_signed_in() == CREDS


def test_load_signed_in_nothing_stored_or_keys_only() -> None:
    with pytest.raises(NotSignedIn):
        service.load_signed_in()
    secrets_store.save(Credentials(api_id=1, api_hash="h" * 32))
    with pytest.raises(NotSignedIn):
        service.load_signed_in()


def test_load_exclusions_uses_the_given_path(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("-4 Club\nfolder: Work\n", encoding="utf-8")
    result = service.load_exclusions(path)
    assert result.notes == {-4: "Club"}
    assert result.folders == {"Work": 2}


# Changed on purpose (fail closed): conftest's default is an empty file.
# Old: test_load_exclusions_default_path_missing_file_is_empty.
def test_load_exclusions_default_path_empty_file_is_empty() -> None:
    exclusions = service.load_exclusions()
    assert exclusions.is_empty
    assert exclusions.problem is None


def test_require_list_ok_raises_for_a_mistake(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("ok\n", encoding="utf-8")
    with pytest.raises(ExclusionListProblem) as caught:
        service.require_list_ok(service.load_exclusions(path))
    assert (caught.value.line, caught.value.reason) == (1, errors.EXCLUSION_NO_CHAT_NUMBER)
    service.require_list_ok(ExclusionList())  # no mistake: no error


async def test_sign_in_check_connects_then_asks_who_is_signed_in() -> None:
    fake = FakeTelegram()
    me = await service.sign_in_check(fake, waiter())
    assert me == fake.me
    assert names(fake) == ["connect", "get_me"]


async def test_connect_failure_is_raised_and_get_me_is_not_asked() -> None:
    fake = FakeTelegram()
    fake.errors["connect"] = Offline("x")
    with pytest.raises(Offline):
        await service.sign_in_check(fake, waiter())
    assert names(fake) == ["connect"]


async def test_ended_sign_in_is_cleared_and_keys_stay() -> None:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.me = None
    with pytest.raises(SignInInvalid), service.clearing_ended_session(CREDS.session):
        await service.sign_in_check(fake, waiter())
    assert secrets_store.load() == Credentials(api_id=1, api_hash="h" * 32, session=None)


async def test_ended_sign_in_and_keychain_refuses_the_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(failed: str | None = None) -> Credentials | None:
        raise KeychainSaveFailed("KeychainSaveFailed")

    monkeypatch.setattr(secrets_store, "clear_session", refuse)
    fake = FakeTelegram()
    fake.me = None
    with pytest.raises(KeychainSaveFailed), service.clearing_ended_session(CREDS.session):
        await service.sign_in_check(fake, waiter())


async def test_flood_wait_on_get_me_is_waited_out() -> None:
    fake = FakeTelegram()
    fake.errors["get_me"] = FloodWait(5)
    assert await service.sign_in_check(fake, waiter()) == fake.me
    assert names(fake) == ["connect", "get_me", "get_me"]


async def test_prepare_runs_the_steps_in_order_and_reads_folders_only_when_named() -> None:
    fake = FakeTelegram()
    fake.dialogs = [GROUP, PERSON]
    ctx = await service.prepare(fake, waiter(), ExclusionList(notes={-4: None}))
    assert names(fake) == ["connect", "get_me", "list_dialogs"]  # no list_folders
    assert ctx.chats == [GROUP, PERSON]
    assert ctx.me == fake.me
    assert ctx.client is fake
    assert ctx.access.problem is None
    assert ctx.access.filter(ctx.chats) == [PERSON]


async def test_prepare_reads_folders_before_the_dialog_pass() -> None:
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work", groups=True)]
    fake.dialogs = [GROUP, PERSON]
    ctx = await service.prepare(fake, waiter(), ExclusionList(folders={"Work": 1}))
    assert names(fake) == ["connect", "get_me", "list_folders", "list_dialogs"]
    assert ctx.access.filter(ctx.chats) == [PERSON]


async def test_unreadable_folders_raise_the_folders_error() -> None:
    fake = FakeTelegram()
    fake.errors["list_folders"] = TgError("RpcCallFail")
    with pytest.raises(FoldersUnreadable) as caught:
        await service.prepare(fake, waiter(), ExclusionList(folders={"Work": 1}))
    assert errors.message_for(caught.value) == (
        "Could not check your Telegram folders, so nothing can be read right now. Try again later."
    )
    assert "list_dialogs" not in names(fake)


async def test_unreadable_folders_tolerated_gives_a_flag_and_no_marks() -> None:
    fake = FakeTelegram()
    fake.errors["list_folders"] = Offline("x")
    fake.dialogs = [GROUP]
    ctx = await service.prepare(
        fake, waiter(), ExclusionList(folders={"Work": 1}), tolerate_folders_failure=True
    )
    assert ctx.folders_unreadable
    assert service.problem_text(ctx) == errors.FOLDERS_UNREADABLE
    assert ctx.chats == [GROUP]
    assert not ctx.access.is_excluded(GROUP)


async def test_unknown_folder_is_a_problem_on_access_not_an_exception() -> None:
    fake = FakeTelegram()
    fake.folders = [FolderRule("Work")]
    ctx = await service.prepare(fake, waiter(), ExclusionList(folders={"Wrok": 2}))
    assert ctx.access.problem is not None
    assert service.problem_text(ctx) == errors.exclusion_problem(
        2, errors.exclusion_unknown_folder("Wrok")
    )
    assert ctx.access.filter(ctx.chats) == []


async def test_a_long_wait_or_rejected_keys_on_folders_are_not_folders_errors() -> None:
    fake = FakeTelegram()
    fake.errors["list_folders"] = FloodWait(3600)
    with pytest.raises(LongWait):
        await service.prepare(fake, waiter(), ExclusionList(folders={"Work": 1}))
    fake = FakeTelegram()
    fake.errors["list_folders"] = ApiKeysRejected("ApiIdInvalid")
    with pytest.raises(ApiKeysRejected):
        await service.prepare(fake, waiter(), ExclusionList(folders={"Work": 1}))


async def test_a_broken_list_reads_no_folders_and_closes_everything() -> None:
    fake = FakeTelegram()
    fake.dialogs = [GROUP]
    broken = service.access.parse("nonsense")
    ctx = await service.prepare(fake, waiter(), broken)
    assert "list_folders" not in names(fake)
    assert ctx.access.problem is not None
    assert ctx.access.filter(ctx.chats) == []


# --- find_chats ------------------------------------------------------------------------------


def _chat(n: int, name: str, username: str | None = None, **kw: object) -> ChatInfo:
    return ChatInfo(-n, ChatKind.GROUP, name, username, False, **kw)  # type: ignore[arg-type]


async def _find(fake: FakeTelegram, text: str, path: Path | None = None) -> service.FindResult:
    secrets_store.save(CREDS)
    return await service.find_chats(text, lambda _c: fake, waiter(), path)


async def test_find_ignores_case_matches_name_and_at_name_and_keeps_order() -> None:
    fake = FakeTelegram()
    fake.dialogs = [
        _chat(1, "Zeta Team"),
        _chat(2, "Other", "team_alpha"),
        _chat(3, "no match"),
        _chat(4, "alpha TEAM"),
    ]
    result = await _find(fake, "TEAM")
    assert [c.chat_id for c in result.chats] == [-1, -2, -4]
    assert result.more == 0
    result = await _find(fake, "@team_alpha")
    assert [c.chat_id for c in result.chats] == [-2]


async def test_find_excluded_chats_are_removed_before_the_cut_and_the_count(
    tmp_path: Path,
) -> None:
    path = tmp_path / "list.txt"
    path.write_text("\n".join(f"-{n}" for n in range(1, 6)) + "\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [_chat(n, f"project {n}") for n in range(1, 31)]  # 1..5 excluded, 25 left
    result = await _find(fake, "project", path=path)
    assert len(result.chats) == 20
    assert result.chats[0].chat_id == -6  # the excluded ones did not take the first places
    assert result.more == 5  # 25 matches - 20, not 30 - 20


async def test_find_exactly_20_matches_has_no_more() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(n, f"project {n}") for n in range(1, 21)]
    result = await _find(fake, "project")
    assert (len(result.chats), result.more) == (20, 0)


async def test_find_unjoined_public_channel_by_exact_at_name() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Other")]
    public = ChatInfo(
        -1009, ChatKind.CHANNEL, "Public Test", "public_test_channel", False, joined=False
    )
    fake.public["public_test_channel"] = public
    result = await _find(fake, "@public_test_channel")
    assert result.chats == [public]
    assert ("resolve_public", ("public_test_channel",)) in fake.calls
    assert not any(n == "join" for n, _ in fake.calls)


async def test_find_does_not_resolve_when_the_name_is_in_the_dialogs_or_invalid() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Mine", "my_channel")]
    await _find(fake, "@MY_CHANNEL")
    await _find(fake, "@x")  # too short for a username
    await _find(fake, "@1bad_name")  # starts with a digit
    await _find(fake, "plain text")  # no "@"
    assert "resolve_public" not in names(fake)


async def test_find_excluded_public_channel_is_not_listed(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("-1009 secret\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.public["public_test_channel"] = ChatInfo(
        -1009, ChatKind.CHANNEL, "Public Test", "public_test_channel", False, joined=False
    )
    result = await _find(fake, "@public_test_channel", path=path)
    assert result.chats == []


async def test_find_a_user_or_nothing_from_resolve_adds_no_match() -> None:
    fake = FakeTelegram()  # resolve_public returns None
    assert (await _find(fake, "@some_user_name")).chats == []


# --- find_chats ignores repeated spaces (spec 013) --------------------------------------------


async def _found_ids(fake: FakeTelegram, text: str) -> list[int]:
    return [c.chat_id for c in (await _find(fake, text)).chats]


async def test_find_name_with_two_spaces_is_found_by_one_space() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Bob  Smith"), _chat(2, "Other")]
    assert await _found_ids(fake, "Bob Smith") == [-1]


async def test_find_text_with_two_spaces_finds_name_with_one_and_ignores_case() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Trip Group"), _chat(2, "Other")]
    assert await _found_ids(fake, "trip  group") == [-1]


async def test_find_name_on_two_lines_is_found_by_one_space() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Trip\nGroup"), _chat(2, "Other")]
    assert await _found_ids(fake, "Trip Group") == [-1]


async def test_find_text_of_only_spaces_matches_no_chat_and_runs_no_lookup() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Trip  Group"), _chat(2, "   ", "blank_test"), _chat(3, "Other")]
    result = await _find(fake, "   ")
    assert result.chats == [] and result.more == 0
    assert formatting.find_chats_text(result, "   ") == 'No chat matches "   ".'
    assert "resolve_public" not in names(fake)


async def test_find_text_of_a_line_break_and_spaces_matches_no_chat() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Trip Group")]
    assert await _found_ids(fake, " \n ") == []


async def test_find_unknown_text_still_matches_nothing() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Trip  Group")]
    result = await _find(fake, "Zed")
    assert formatting.find_chats_text(result, "Zed") == 'No chat matches "Zed".'


async def test_find_at_name_still_matches_after_the_rule() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Anna Test", "anna_test"), _chat(2, "Other")]
    assert await _found_ids(fake, "@anna_test") == [-1]


async def test_find_at_name_with_a_leading_space_does_not_crash() -> None:
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Anna Test", "anna_test")]
    assert await _found_ids(fake, " @anna_test") == [-1]
    assert "resolve_public" not in names(fake)


async def test_find_excluded_chat_is_not_found_by_collapsed_name(tmp_path: Path) -> None:
    path = tmp_path / "list.txt"
    path.write_text("-1 secret\n", encoding="utf-8")
    fake = FakeTelegram()
    fake.dialogs = [_chat(1, "Bob  Smith"), _chat(2, "Bob Smith Two")]
    result = await _find(fake, "Bob Smith", path)
    assert [c.chat_id for c in result.chats] == [-2]
