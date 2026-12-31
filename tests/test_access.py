import unicodedata
from pathlib import Path

import pytest
from default_access_world import ANNA, CREDS, call, lists, message, serve
from fakes import FakeTelegram

from tg_reader import access, errors, secrets_store
from tg_reader.access import Access, ExclusionList, FolderRule, ListProblem, Readable
from tg_reader.telegram.models import ChatInfo, ChatKind


def load_text(tmp_path: Path, content: bytes | str) -> ExclusionList:
    path = tmp_path / "list.txt"
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return access.load(path)


def chat(chat_id: int, kind: ChatKind = ChatKind.GROUP, contact: bool | None = None) -> ChatInfo:
    return ChatInfo(chat_id, kind, f"Test {chat_id}", None, False, contact=contact)


# --- parser -----------------------------------------------------------------


# Changed on purpose (fail closed): a missing file is a problem that closes
# everything. Old: test_missing_file_is_empty_list (`load` gave an empty list).
def test_missing_file_is_a_problem(tmp_path: Path) -> None:
    path = tmp_path / "absent.txt"
    result = access.load(path)
    assert result.problem is not None
    assert result.is_empty
    assert result.missing_message == errors.exclusion_list_missing(str(path))


@pytest.mark.parametrize("content", ["", "\n\n", "# only\n   # comments\n\n"])
def test_empty_or_comment_only_excludes_nothing(tmp_path: Path, content: str) -> None:
    result = load_text(tmp_path, content)
    assert result.problem is None
    assert result.is_empty


def test_bom_is_stripped(tmp_path: Path) -> None:
    result = load_text(tmp_path, b"\xef\xbb\xbf12345 Test Chat\n")
    assert result.problem is None
    assert result.notes == {12345: "Test Chat"}


@pytest.mark.parametrize(
    ("line", "chat_id", "note"),
    [
        ("123", 123, None),
        ("-456", -456, None),
        ("-1001234567890 Test Channel", -1001234567890, "Test Channel"),
        ("  789\tTest Person  ", 789, "Test Person"),
        ("5 note with # inside", 5, "note with # inside"),
        ("6\r", 6, None),
    ],
)
def test_entry_with_optional_note(
    tmp_path: Path, line: str, chat_id: int, note: str | None
) -> None:
    result = load_text(tmp_path, f"# header\n\n{line}\n")
    assert result.problem is None
    assert result.notes == {chat_id: note}


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("folder: Work", "Work"),
        ("folder:Work", "Work"),
        ("  folder:   Test Folder 2  ", "Test Folder 2"),
        ("folder: a # b", "a # b"),
    ],
)
def test_folder_line(tmp_path: Path, line: str, name: str) -> None:
    result = load_text(tmp_path, f"# c\n{line}\n")
    assert result.problem is None
    assert result.folders == {name: 2}


def test_folder_name_is_nfc_normalised(tmp_path: Path) -> None:
    decomposed = unicodedata.normalize("NFD", "Café")
    result = load_text(tmp_path, f"folder: {decomposed}\n")
    assert list(result.folders) == [unicodedata.normalize("NFC", "Café")]


@pytest.mark.parametrize(
    ("content", "line_no", "reason"),
    [
        ("0\n", 1, errors.EXCLUSION_ZERO),
        ("# c\n\n12 ok\n0 zero\n", 4, errors.EXCLUSION_ZERO),
        ("-0\n", 1, errors.EXCLUSION_ZERO),
        ("Test Group\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("1\n2\nTest Group 3\n", 3, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("123abc\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("+123\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("- 5\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("1.5\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("#ok\n@name\n", 2, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("Folder: Work\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER),
        ("folder:\n", 1, errors.EXCLUSION_NO_FOLDER_NAME),
        ("1\nfolder:   \n", 2, errors.EXCLUSION_NO_FOLDER_NAME),
        # More digits than Python turns into a number.
        pytest.param("1\n" + "9" * 6000 + "\n", 2, errors.EXCLUSION_NO_CHAT_NUMBER, id="long"),
        pytest.param(
            "topic: -" + "9" * 6000 + " 5\n", 1, errors.EXCLUSION_NO_CHAT_NUMBER, id="long-group"
        ),
        pytest.param(
            "topic: -100 " + "9" * 6000 + "\n",
            1,
            errors.EXCLUSION_NO_TOPIC_NUMBER,
            id="long-topic",
        ),
    ],
)
def test_mistake_names_the_line_and_closes_everything(
    tmp_path: Path, content: str, line_no: int, reason: str
) -> None:
    result = load_text(tmp_path, content)
    assert result.problem == ListProblem(line_no, reason)
    assert result.is_empty  # entries before the mistake are not kept
    assert Access(result).is_excluded(chat(1))


def test_first_mistake_wins(tmp_path: Path) -> None:
    result = load_text(tmp_path, "bad\n0\n")
    assert result.problem == ListProblem(1, errors.EXCLUSION_NO_CHAT_NUMBER)


def test_duplicates_count_once_and_keep_first_note(tmp_path: Path) -> None:
    result = load_text(tmp_path, "7 First\n7 Second\n7\nfolder: A\nfolder: A\n")
    assert result.notes == {7: "First"}
    assert result.folders == {"A": 4}


def test_non_utf8_file_is_a_problem_on_its_line(tmp_path: Path) -> None:
    result = load_text(tmp_path, b"1 ok\n2 caf\xe9\n")
    assert result.problem == ListProblem(2, errors.EXCLUSION_NOT_UTF8)
    assert result.is_empty


def test_unreadable_file_is_a_problem_on_line_1(tmp_path: Path) -> None:
    result = access.load(tmp_path)  # a directory cannot be read as a file
    assert result.problem == ListProblem(1, errors.EXCLUSION_UNREADABLE)


def test_problem_message_uses_the_spec_text() -> None:
    assert ListProblem(3, errors.EXCLUSION_ZERO).message == (
        "The exclusion list has a problem on line 3: 0 is not a chat number. "
        "Nothing can be read until it is fixed."
    )


def test_default_path_is_repo_root_next_to_pyproject() -> None:
    path = access.default_path()
    assert path is not None
    assert path.name == "excluded-chats.txt"
    assert (path.parent / "pyproject.toml").is_file()


# Changed on purpose (fail closed): no folder found is a problem too.
# Old: test_not_found_folder_gives_empty_list.
def test_not_found_folder_is_a_problem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(access, "__file__", str(tmp_path / "a" / "b" / "access.py"))
    assert access.default_path() is None
    assert access.load().missing_message == errors.exclusion_list_missing(None)


# Changed on purpose: only TG_READER_LISTS_FOLDER names a place (below); a
# variable that names the list file itself is still ignored. The test now checks the path and
# never reads the list of the checkout it runs in. Old body: `42 not in access.load().notes`.
def test_no_environment_override_of_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = tmp_path / "x.txt"
    other.write_text("42\n")
    monkeypatch.setenv("TG_READER_EXCLUDED_CHATS", str(other))
    path = access.default_path()
    assert path is not None
    assert path != other
    assert (path.parent / "pyproject.toml").is_file()


# --- TG_READER_LISTS_FOLDER -------------------------------------------------


def test_lists_folder_names_the_folder_of_all_three_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", str(tmp_path))
    path = access.default_path()
    assert path == tmp_path / "excluded-chats.txt"
    assert access.opened_path(path) == tmp_path / "opened-chats.txt"
    assert access.record_path(path) == tmp_path / "known-chats.json"


def test_lists_folder_list_is_the_one_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "excluded-chats.txt").write_text("-42 Test Group\nfolder: Work\n", encoding="utf-8")
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", str(tmp_path))
    result = access.load()
    assert result.notes == {-42: "Test Group"}
    assert result.folders == {"Work": 2}


def test_lists_folder_without_the_list_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "lists"
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", str(folder))
    assert access.load().missing_message == errors.exclusion_list_missing(
        str(folder / "excluded-chats.txt")
    )


def test_lists_folder_with_an_empty_list_excludes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "excluded-chats.txt").touch()
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", str(tmp_path))
    assert access.load() == ExclusionList()


def test_lists_folder_expands_home_and_relative_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    # Windows expands "~" from USERPROFILE (or HOMEDRIVE+HOMEPATH), not HOME.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOMEDRIVE", "")
    monkeypatch.setenv("HOMEPATH", str(tmp_path))
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", "~/lists")
    assert access.default_path() == tmp_path / "lists" / "excluded-chats.txt"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", "rel")
    path = access.default_path()
    assert path is not None and path.is_absolute()
    assert path == Path.cwd() / "rel" / "excluded-chats.txt"


@pytest.mark.parametrize("value", ["", "   "])
def test_a_blank_lists_folder_is_not_set(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TG_READER_LISTS_FOLDER", value)
    path = access.default_path()
    assert path is not None
    assert (path.parent / "pyproject.toml").is_file()


def test_the_variable_name_is_the_one_in_the_refusal() -> None:
    assert access.LISTS_FOLDER_ENV == "TG_READER_LISTS_FOLDER"
    assert access.LISTS_FOLDER_ENV in errors.exclusion_list_missing(None)


# --- folder matching ----------------------------------------------------------

P, B, G, S, C = (
    ChatKind.PERSON,
    ChatKind.BOT,
    ChatKind.GROUP,
    ChatKind.SUPERGROUP,
    ChatKind.CHANNEL,
)


@pytest.mark.parametrize(
    ("rule", "target", "expected"),
    [
        (FolderRule("F", contacts=True), chat(1, P, True), True),
        (FolderRule("F", contacts=True), chat(1, P, False), False),
        (FolderRule("F", non_contacts=True), chat(1, P, False), True),
        (FolderRule("F", non_contacts=True), chat(1, P, True), False),
        (FolderRule("F", contacts=True), chat(1, P, None), True),
        (FolderRule("F", non_contacts=True), chat(1, P, None), True),
        (FolderRule("F", groups=True), chat(1, P, None), False),
        (FolderRule("F", bots=True), chat(1, B), True),
        (FolderRule("F", contacts=True, groups=True), chat(1, B), False),
        (FolderRule("F", groups=True), chat(1, G), True),
        (FolderRule("F", groups=True), chat(1, S), True),
        (FolderRule("F", broadcasts=True), chat(1, G), False),
        (FolderRule("F", broadcasts=True), chat(1, C), True),
        (FolderRule("F", groups=True), chat(1, C), False),
        (FolderRule("F", contacts=True), chat(1, ChatKind.SAVED_MESSAGES), True),
        (FolderRule("F", non_contacts=True), chat(1, ChatKind.SAVED_MESSAGES), True),
        (FolderRule("F", groups=True, bots=True), chat(1, ChatKind.SAVED_MESSAGES), False),
        (FolderRule("F"), chat(1, G), False),
        (FolderRule("F", included_ids=frozenset({1})), chat(1, G), True),
        (FolderRule("F", included_ids=frozenset({2})), chat(1, G), False),
        (FolderRule("F", is_chatlist=True, groups=True), chat(1, G), False),
        (FolderRule("F", is_chatlist=True, included_ids=frozenset({1})), chat(1, G), True),
    ],
)
def test_folder_matching_table(rule: FolderRule, target: ChatInfo, expected: bool) -> None:
    assert rule.matches(target) is expected


def test_archived_and_muted_do_not_save_a_chat() -> None:
    archived = ChatInfo(1, G, "Test", None, True)
    assert FolderRule("F", groups=True).matches(archived)


# --- Access ---------------------------------------------------------------------


def make_access(text: str, rules: list[FolderRule]) -> Access:
    return Access(access.parse(text), rules)


def test_exclusion_by_number_and_by_folder() -> None:
    acc = make_access("5 Test\nfolder: Work\n", [FolderRule("Work", groups=True)])
    assert acc.problem is None
    assert acc.is_excluded(chat(5, P, True))
    assert acc.is_excluded(chat(6, G))
    assert not acc.is_excluded(chat(7, C))


def test_unlisted_folder_does_not_exclude() -> None:
    acc = make_access("folder: Work\n", [FolderRule("Work"), FolderRule("Other", groups=True)])
    assert not acc.is_excluded(chat(1, G))


def test_unknown_folder_is_a_problem_with_its_line() -> None:
    acc = make_access("1\n# c\nfolder: Wrok\n", [FolderRule("Work")])
    assert acc.problem == ListProblem(3, 'no Telegram folder is named "Wrok"')
    assert acc.is_excluded(chat(99))
    assert acc.filter([chat(99)]) == []


def test_folder_name_compared_exactly_with_case() -> None:
    assert make_access("folder: work\n", [FolderRule("Work")]).problem is not None


def test_folder_name_matches_after_nfc() -> None:
    title = unicodedata.normalize("NFD", "Café")
    assert make_access("folder: Café\n", [FolderRule(title, groups=True)]).problem is None


def test_filter_keeps_order() -> None:
    acc = make_access("2\n", [])
    assert [c.chat_id for c in acc.filter([chat(3), chat(2), chat(1)])] == [3, 1]


def test_counts_with_overlap() -> None:
    chats = [chat(1), chat(2), chat(3), chat(4, C)]
    acc = make_access(
        "1\n2\n999\nfolder: Work\n",
        [FolderRule("Work", included_ids=frozenset({2, 3}), groups=True)],
    )
    # 1 and 2 by number (a=2, 999 matches no chat); 2 also in the folder; 3 only by folder.
    # Group 1 is also in the folder by type but is listed by number, so it is not counted in b.
    assert acc.counts(chats) == (3, 2, 1)


def test_counts_empty_list() -> None:
    assert make_access("", []).counts([chat(1)]) == (0, 0, 0)


def test_check_returns_readable() -> None:
    target = chat(1)
    readable = make_access("", []).check(target)
    assert isinstance(readable, Readable)
    assert readable.chat is target


def test_check_raises_for_excluded_by_number() -> None:
    with pytest.raises(errors.ChatExcluded) as info:
        make_access("1\n", []).check(chat(1))
    assert errors.message_for(info.value) == (
        "This chat is excluded by the owner, so it cannot be read."
    )


def test_check_raises_for_excluded_by_folder() -> None:
    acc = make_access("folder: Work\n", [FolderRule("Work", groups=True)])
    with pytest.raises(errors.ChatExcluded):
        acc.check(chat(8, S))


def test_check_raises_list_problem_first() -> None:
    acc = make_access("folder: Wrok\n", [])
    with pytest.raises(errors.ExclusionListProblem) as info:
        acc.check(chat(1))
    assert errors.message_for(info.value) == (
        'The exclusion list has a problem on line 1: no Telegram folder is named "Wrok". '
        "Nothing can be read until it is fixed."
    )


def test_readable_cannot_be_created_outside_access() -> None:
    with pytest.raises(TypeError):
        Readable(chat(1))
    with pytest.raises(TypeError):
        Readable(chat(1), object())


def test_try_check_gives_readable_or_none_and_keeps_the_problem() -> None:
    access_ = Access(ExclusionList(notes={-5: None}))
    ok = access_.try_check(chat(-1))
    assert isinstance(ok, Readable)
    assert ok.chat.chat_id == -1
    assert access_.try_check(chat(-5)) is None
    broken = Access(ExclusionList(problem=ListProblem(1, "x")))
    with pytest.raises(errors.ExclusionListProblem):
        broken.try_check(chat(-1))


# --- hides_name (spec 005) -------------------------------------------------------

OWNER = chat(1, ChatKind.SAVED_MESSAGES)


def name_access(rules: list[FolderRule], listed: str = "") -> Access:
    names = "".join(f"folder: {rule.title}\n" for rule in rules)
    return make_access(listed + names, rules)


@pytest.mark.parametrize("kind", [P, B, G, S, C])
def test_hides_name_by_listed_number_for_every_kind(kind: ChatKind) -> None:
    acc = make_access("5 Test\n", [])
    assert acc.hides_name(chat(5, kind)) is True
    assert acc.hides_name(chat(6, kind)) is False


@pytest.mark.parametrize("kind", [P, B, G, S, C])
def test_hides_name_by_folder_listing_for_every_kind(kind: ChatKind) -> None:
    acc = name_access([FolderRule("F", included_ids=frozenset({5}))])
    assert acc.hides_name(chat(5, kind)) is True
    assert acc.hides_name(chat(6, kind)) is False


@pytest.mark.parametrize("kind", [P, B, G, S, C])
def test_hides_name_by_listing_in_a_shared_folder(kind: ChatKind) -> None:
    acc = name_access([FolderRule("F", included_ids=frozenset({5}), is_chatlist=True)])
    assert acc.hides_name(chat(5, kind)) is True


@pytest.mark.parametrize(
    ("rule", "target", "expected"),
    [
        (FolderRule("F", contacts=True), chat(1, P, True), False),
        (FolderRule("F", contacts=True), chat(1, P, None), False),
        (FolderRule("F", non_contacts=True), chat(1, P, False), False),
        (FolderRule("F", bots=True), chat(1, B), False),
        (FolderRule("F", groups=True), chat(1, G), True),
        (FolderRule("F", groups=True), chat(1, S), True),
        (FolderRule("F", broadcasts=True), chat(1, C), True),
        (FolderRule("F", groups=True), chat(1, C), False),
        (FolderRule("F", broadcasts=True), chat(1, G), False),
    ],
)
def test_hides_name_by_folder_type_only_for_groups_and_channels(
    rule: FolderRule, target: ChatInfo, expected: bool
) -> None:
    assert name_access([rule]).hides_name(target) is expected


def test_hides_name_never_for_the_owner() -> None:
    rule = FolderRule("F", contacts=True, non_contacts=True, included_ids=frozenset({1}))
    acc = name_access([rule], "1 Test\n")
    assert acc.hides_name(OWNER) is False


def test_hides_name_with_a_list_problem_hides_everything_and_does_not_raise() -> None:
    acc = make_access("folder: Absent\n", [])
    assert acc.problem is not None
    for kind in ChatKind:
        assert acc.hides_name(chat(9, kind)) is True


def test_folder_rule_lists_only_the_listed_numbers() -> None:
    rule = FolderRule("F", included_ids=frozenset({1}), contacts=True)
    assert rule.lists(chat(1, P)) is True
    assert rule.lists(chat(2, P, True)) is False


async def test_a_very_long_number_gives_the_text_about_the_list_and_no_chat(
    tmp_path: Path,
) -> None:
    path = lists(tmp_path, excluded="9" * 6000 + "\n")
    fake = FakeTelegram()
    fake.dialogs = [ANNA]
    fake.messages[ANNA.chat_id] = [message(ANNA)]
    secrets_store.save(CREDS)

    failed, text = await call(serve(fake, path), "list_chats")

    assert failed
    assert errors.EXCLUSION_NO_CHAT_NUMBER in text
    assert ANNA.name not in text
