"""The exclusion list and the one access decision (functional spec 2.5, tech spec 2.5).

A hand-edited text file `excluded-chats.txt`. Access is open: only listed chats (by number)
and chats in listed Telegram folders are closed. A mistake in the list closes everything, and
so does a missing file (an empty file excludes nothing).
Every read goes through `Access.check`, the only code that can create a `Readable`.
This module does not import Telethon.
"""

import copy
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from tg_reader import errors
from tg_reader.telegram.models import ChatInfo, ChatKind, MessageInfo, in_excluded_topic

FILE_NAME = "excluded-chats.txt"
OPENED_FILE_NAME = "opened-chats.txt"
RECORD_FILE_NAME = "known-chats.json"
# The folder that holds the three files, for a checkout without them (a branch worktree).
LISTS_FOLDER_ENV = errors.LISTS_FOLDER_ENV

_ENTRY = re.compile(r"(-?[0-9]+)(?:\s+(.*))?")
_FOLDER_KEYWORD = "folder:"
_TOPIC_KEYWORD = "topic:"
_WHOLE = re.compile(r"-?[0-9]+")
_TOPIC_NUMBER = re.compile(r"[0-9]+")
MAX_TOPIC_NUMBER = 2_147_483_647


def nfc(text: str) -> str:
    """Folder names compare in NFC (as in the exclusion list)."""
    return unicodedata.normalize("NFC", text)


_nfc = nfc


@dataclass(frozen=True)
class ListProblem:
    """The first mistake in the list; `reason` is the "<what is wrong>" text.

    With `missing`, the file does not exist: `where` is the path looked for (`None` when no
    folder was found) and `line` and `reason` are not shown.
    """

    line: int
    reason: str
    missing: bool = False
    where: str | None = None

    @property
    def message(self) -> str:
        if self.missing:
            return errors.exclusion_list_missing(self.where)
        return errors.exclusion_problem(self.line, self.reason)

    def error(self) -> errors.TgError:
        if self.missing:
            return errors.ExclusionListMissing(self.where)
        return errors.ExclusionListProblem(self.line, self.reason)


@dataclass(frozen=True)
class ExclusionList:
    """`notes`: listed chat number -> note. `folders`: NFC folder name -> first line number.

    With a `problem`, both are empty: a mistake means nothing can be read.
    """

    notes: dict[int, str | None] = field(default_factory=dict)
    folders: dict[str, int] = field(default_factory=dict)
    problem: ListProblem | None = None
    # spec 018: topic lines, group chat number -> topic number -> first line number
    topics: dict[int, dict[int, int]] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.notes and not self.folders and not self.topics

    @property
    def missing_message(self) -> str | None:
        """The refusal text when the file does not exist (or no folder was found), else `None`.

        Commands that reach Telegram refuse to start with it.
        """
        if self.problem is None or not self.problem.missing:
            return None
        return self.problem.message


def default_path() -> Path | None:
    """`excluded-chats.txt` in the lists folder, or `None` if no folder is found.

    The folder is `TG_READER_LISTS_FOLDER` when it is set and not blank (the owner's explicit
    choice, for example a real-account round started from a worktree; `~` and a relative path
    are made absolute). Otherwise it comes from this file's location (src/tg_reader/ -> repo
    root), never from the current directory, and must hold `pyproject.toml`. The opened list
    and the record sit in the same folder. A missing list fails closed (`load`), so a variable
    that names a wrong folder closes everything instead of opening it.
    """
    named = os.environ.get(LISTS_FOLDER_ENV, "").strip()
    if named:
        return Path(named).expanduser().absolute() / FILE_NAME
    root = Path(__file__).resolve().parents[2]
    if not (root / "pyproject.toml").is_file():
        return None
    return root / FILE_NAME


def missing_text(exclusion_path: Path | None = None) -> str | None:
    """The refusal when a required list file is missing, else `None`.

    The exclusion list comes first, then the opened list next to it. `None` means the default
    place. Commands that reach Telegram call this before any connection.
    """
    if exclusion_path is None:
        exclusion_path = default_path()
    missing = load(exclusion_path).missing_message
    if missing is not None:
        return missing
    return load_opened(opened_path(exclusion_path)).missing_message


def opened_path(exclusion_path: Path | None) -> Path | None:
    """`opened-chats.txt`, next to the exclusion list (same folder), or `None` without one."""
    return None if exclusion_path is None else exclusion_path.parent / OPENED_FILE_NAME


def record_path(exclusion_path: Path | None) -> Path | None:
    """`known-chats.json`, next to the exclusion list (same folder), or `None` without one."""
    return None if exclusion_path is None else exclusion_path.parent / RECORD_FILE_NAME


def _problem(line: int, reason: str) -> ExclusionList:
    return ExclusionList(problem=ListProblem(line, reason))


@dataclass(frozen=True)
class _Number:
    chat_id: int
    note: str | None


@dataclass(frozen=True)
class _FolderName:
    name: str  # NFC


def _number(digits: str) -> int | None:
    """`None` for more digits than Python turns into a number."""
    try:
        return int(digits)
    except ValueError:
        return None


def _parse_entry_line(line: str, line_no: int) -> _Number | _FolderName | str:
    """One trimmed line that is not blank and not a comment, in the list grammar.

    Returns a number with its note, a folder name, or the reason text of the mistake.
    `line_no` is for the caller's message; the reasons do not name it.
    """
    del line_no
    if line.startswith(_FOLDER_KEYWORD):
        name = _nfc(line[len(_FOLDER_KEYWORD) :].strip())
        return _FolderName(name) if name else errors.EXCLUSION_NO_FOLDER_NAME
    entry = _ENTRY.fullmatch(line)
    if entry is None:
        return errors.EXCLUSION_NO_CHAT_NUMBER
    chat_id = _number(entry.group(1))
    if chat_id is None:
        return errors.EXCLUSION_NO_CHAT_NUMBER
    if chat_id == 0:
        return errors.EXCLUSION_ZERO
    return _Number(chat_id, (entry.group(2) or "").strip() or None)


def _parse_topic_line(line: str) -> tuple[int, int] | str:
    """`topic: <chat number> <topic number> [note]` (spec 018, tech spec 2.1).

    Returns `(group, topic)` or the reason text of the mistake. The note is ignored.
    """
    words = line[len(_TOPIC_KEYWORD) :].split(maxsplit=2)
    if not words or _WHOLE.fullmatch(words[0]) is None:
        return errors.EXCLUSION_NO_CHAT_NUMBER
    chat_id = _number(words[0])
    if chat_id is None:
        return errors.EXCLUSION_NO_CHAT_NUMBER
    if chat_id == 0:
        return errors.EXCLUSION_ZERO
    if chat_id > 0:
        return errors.EXCLUSION_NOT_A_GROUP
    if len(words) < 2 or _TOPIC_NUMBER.fullmatch(words[1]) is None:
        return errors.EXCLUSION_NO_TOPIC_NUMBER
    topic = _number(words[1])
    if topic is None or not 1 <= topic <= MAX_TOPIC_NUMBER:
        return errors.EXCLUSION_NO_TOPIC_NUMBER
    return chat_id, topic


def parse(text: str) -> ExclusionList:
    notes: dict[int, str | None] = {}
    folders: dict[str, int] = {}
    topics: dict[int, dict[int, int]] = {}
    for line_no, raw in enumerate(text.split("\n"), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(_TOPIC_KEYWORD):
            topic_line = _parse_topic_line(line)
            if isinstance(topic_line, str):
                return _problem(line_no, topic_line)
            group, topic = topic_line
            topics.setdefault(group, {}).setdefault(topic, line_no)  # a duplicate counts once
            continue
        parsed = _parse_entry_line(line, line_no)
        if isinstance(parsed, str):
            return _problem(line_no, parsed)
        if isinstance(parsed, _FolderName):
            folders.setdefault(parsed.name, line_no)
        else:
            notes.setdefault(parsed.chat_id, parsed.note)  # a duplicate counts once
    return ExclusionList(notes=notes, folders=folders, topics=topics)


def _missing(where: Path | None) -> ExclusionList:
    where_text = None if where is None else str(where)
    return ExclusionList(problem=ListProblem(0, "", missing=True, where=where_text))


def load(path: Path | None = None) -> ExclusionList:
    """Read the list. Never raises: a failure becomes a problem.

    A missing file, or no folder found, is a problem too (fails closed):
    a checkout without the owner's list must not read every chat. An empty file is no problem.
    """
    if path is None:
        path = default_path()
        if path is None:
            return _missing(None)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return _missing(path)
    except OSError:
        return _problem(1, errors.EXCLUSION_UNREADABLE)
    try:
        text = data.decode("utf-8-sig")  # also drops a leading BOM
    except UnicodeDecodeError as exc:
        return _problem(data.count(b"\n", 0, exc.start) + 1, errors.EXCLUSION_NOT_UTF8)
    return parse(text)


@dataclass(frozen=True)
class FolderRule:
    """One Telegram folder as far as exclusion needs it. Ids are marked chat ids."""

    title: str
    included_ids: frozenset[int] = frozenset()  # pinned and included peers
    is_chatlist: bool = False  # a shared folder: only the peers above count
    contacts: bool = False
    non_contacts: bool = False
    groups: bool = False
    broadcasts: bool = False
    bots: bool = False
    # Spec 024: what the folder leaves out, for listing only. `matches` ignores all four.
    excluded_ids: frozenset[int] = frozenset()
    exclude_muted: bool = False
    exclude_read: bool = False
    exclude_archived: bool = False

    def lists(self, chat: ChatInfo) -> bool:
        """The chat number is one of the folder's listed chats (also for a shared folder)."""
        return chat.chat_id in self.included_ids

    def matches(self, chat: ChatInfo) -> bool:
        """Leans closed: `exclude_peers`, muted, read and archived settings are ignored."""
        if self.lists(chat):
            return True
        if self.is_chatlist:
            return False
        match chat.kind:
            case ChatKind.PERSON:
                if chat.contact is True:
                    return self.contacts
                if chat.contact is False:
                    return self.non_contacts
                return self.contacts or self.non_contacts
            case ChatKind.SAVED_MESSAGES:
                return self.contacts or self.non_contacts
            case ChatKind.BOT:
                return self.bots
            case ChatKind.GROUP | ChatKind.SUPERGROUP:
                return self.groups
            case ChatKind.CHANNEL:
                return self.broadcasts
        return False


_TOKEN = object()
# Marked numbers above this one and below 0 are basic groups.
_BASIC_GROUPS_FROM = -1_000_000_000_000


@dataclass(frozen=True)
class Readable:
    """A chat that passed the check. Only `Access.check` can create one."""

    chat: ChatInfo
    _token: object = field(default=None, repr=False, compare=False)
    skip_topics: frozenset[int] = frozenset()  # spec 018: excluded topics of this chat

    def __post_init__(self) -> None:
        if self._token is not _TOKEN:
            raise TypeError("A Readable can only be created by Access.check.")

    def allows(self, message: MessageInfo) -> bool:
        """False for a message of an excluded topic (no topic header = General, 1).

        Does not look at `chat.forum`: a stale forum flag must not open a topic.
        """
        return not in_excluded_topic(message.topic_id, self.skip_topics)


@dataclass(frozen=True)
class TopicState:
    """The topic check of one call (spec 018, tech spec 2.3).

    `checked`: topic group -> its excluded topic numbers; `unchecked`: topic groups whose
    check failed; `problem`: a topic line naming a topic that does not exist.
    """

    checked: dict[int, frozenset[int]] = field(default_factory=dict)
    unchecked: frozenset[int] = frozenset()
    problem: ListProblem | None = None


class Access:
    """The exclusion list plus the owner's folders, read fresh for each call.

    With a gate (spec 015, `with_gate`) a chat can also be closed; `problem` stays the
    exclusion list's own problem.
    """

    _gate: "Gate | None" = None
    _topics: TopicState = TopicState()
    _upgraded: Mapping[int, int] = MappingProxyType({})  # old group number -> new number
    _unexplained: frozenset[int] = frozenset()  # spec 055: asked, no new number

    def __init__(self, exclusions: ExclusionList, folders: Iterable[FolderRule] = ()) -> None:
        self._exclusions = exclusions
        self._rules = tuple(folders)
        self.problem: ListProblem | None = exclusions.problem or self._unknown_folder()

    def with_gate(self, gate: "Gate") -> "Access":
        """A copy that also applies the review gate."""
        gated = copy.copy(self)
        gated._gate = gate
        return gated

    def with_upgrades(self, upgraded: Mapping[int, int]) -> "Access":
        """A copy that knows the basic groups Telegram made supergroups of (spec 054), old
        chat number -> new one. What excludes the old group excludes the new one. It opens
        nothing: the opened list and the record are read by the new number only."""
        copied = copy.copy(self)
        copied._upgraded = {**self._upgraded, **upgraded}
        return copied

    def _numbers_of(self, chat_id: int) -> tuple[int, ...]:
        """The chat's number and the number it had before an upgrade."""
        return (chat_id, *(old for old, new in self._upgraded.items() if new == chat_id))

    def missing_groups(self, chats: Iterable[ChatInfo]) -> list[int]:
        """The basic group numbers that the exclusion list names (number lines, topic lines,
        chats of excluded folders) and that are neither in the chat list as a group the
        owner has access to nor known as upgraded.
        Telegram is asked what became of them (spec 055)."""
        listed = set(self._exclusions.notes) | set(self._exclusions.topics)
        for rule in self._listed_rules():
            listed |= rule.included_ids
        # a group the owner has no access to is still listed and may live on elsewhere
        known = {chat.chat_id for chat in chats if not chat.forbidden} | set(self._upgraded)
        return sorted(n for n in listed - known if _BASIC_GROUPS_FROM < n < 0)

    def with_unexplained(self, numbers: Iterable[int]) -> "Access":
        """A copy that knows for which group numbers Telegram gave no new number."""
        copied = copy.copy(self)
        copied._unexplained = frozenset(numbers)
        return copied

    def lost_groups(self, chats: Iterable[ChatInfo]) -> int:
        """How many listed group numbers are missing and have no new number from Telegram.
        Such a group may live on under a number that nothing closes."""
        return len(self._unexplained.intersection(self.missing_groups(chats)))

    def with_topics(self, state: TopicState) -> "Access":
        """A copy that knows the topic check of this call; its problem joins `problem`."""
        checked = copy.copy(self)
        checked._topics = state
        checked.problem = self.problem or state.problem
        return checked

    def is_unchecked(self, chat: ChatInfo) -> bool:
        """A topic group without a passed check this call (closed by default). A topic line
        on the number a group had before an upgrade closes the new group whole (spec 055): a
        basic group has no topics, so that line never passes a check."""
        listed = [n for n in self._numbers_of(chat.chat_id) if n in self._exclusions.topics]
        return any(n in self._topics.unchecked or n not in self._topics.checked for n in listed)

    def listed_topics(self, chat_id: int) -> frozenset[int]:
        """The topic numbers the exclusion list names for a group (spec 040): checked or
        not, for an address that points at one of them. Lines on the number the group had
        before an upgrade count too (spec 055)."""
        topics = self._exclusions.topics
        return frozenset(t for n in self._numbers_of(chat_id) for t in topics.get(n, {}))

    def excluded_topics(self, chat: ChatInfo) -> frozenset[int]:
        """The excluded topic numbers of a checked topic group, else empty."""
        return self._topics.checked.get(chat.chat_id, frozenset())

    @property
    def gate(self) -> "Gate | None":
        return self._gate

    def _unknown_folder(self) -> ListProblem | None:
        titles = {_nfc(rule.title) for rule in self._rules}
        missing = [
            (line, name) for name, line in self._exclusions.folders.items() if name not in titles
        ]
        if not missing:
            return None
        line, name = min(missing)
        return ListProblem(line, errors.exclusion_unknown_folder(name))

    def _listed_rules(self) -> list[FolderRule]:
        return [r for r in self._rules if _nfc(r.title) in self._exclusions.folders]

    def _by_number(self, chat: ChatInfo) -> bool:
        return any(n in self._exclusions.notes for n in self._numbers_of(chat.chat_id))

    def _by_folder(self, chat: ChatInfo) -> bool:
        numbers = self._numbers_of(chat.chat_id)
        return any(
            rule.matches(chat) or not rule.included_ids.isdisjoint(numbers)
            for rule in self._listed_rules()
        )

    def is_excluded(self, chat: ChatInfo) -> bool:
        """True when the chat is closed. With a broken list every chat is closed."""
        return self.problem is not None or self._by_number(chat) or self._by_folder(chat)

    def is_closed(self, chat: ChatInfo) -> bool:
        """True when the review gate closes the chat (spec 015, tech spec 2.5).

        A gate problem closes every chat. Otherwise only a chat of the owner's account (in
        this call's dialog pass) that is not Saved Messages, not in the record, not on the
        opened list and not listed by an opened folder is closed.
        """
        gate = self._gate
        if gate is None:
            return False
        if gate.problem is not None:
            return True
        if gate.mode != "review" or chat.chat_id not in gate.account_ids:
            return False
        if chat.kind is ChatKind.SAVED_MESSAGES:
            return False
        if chat.chat_id in gate.baseline or chat.chat_id in gate.opened_numbers:
            return False
        return not any(rule.lists(chat) for rule in gate.opened_rules)

    def is_unavailable(self, chat: ChatInfo) -> bool:
        return self.is_excluded(chat) or self.is_closed(chat) or self.is_unchecked(chat)

    def hides_name_by_exclusion(self, source: ChatInfo) -> bool:
        """The spec 005 answer: the exclusion list only (tech spec 2.3 of spec 005).

        Groups, supergroups and channels hide by every exclusion rule. People and bots hide by
        chat number or by an excluded folder that lists them, never by a folder type. The owner
        never hides. A broken list hides everything. Never raises.
        """
        if self.problem is not None:
            return True
        match source.kind:
            case ChatKind.SAVED_MESSAGES:
                return False
            case ChatKind.PERSON | ChatKind.BOT:
                return self._by_number(source) or any(
                    rule.lists(source) for rule in self._listed_rules()
                )
            case _:
                return self.is_excluded(source)

    def hides_name(self, source: ChatInfo) -> bool:
        """True when the name of this chat must not be shown: excluded, or closed by the gate.

        The owner (Saved Messages) is never hidden by the gate. Never raises.
        """
        if self.hides_name_by_exclusion(source):
            return True
        return source.kind is not ChatKind.SAVED_MESSAGES and self.is_closed(source)

    def filter(self, chats: Iterable[ChatInfo]) -> list[ChatInfo]:
        """The chats that can be read, in the given order. A broken list leaves none."""
        return [chat for chat in chats if not self.is_unavailable(chat)]

    def counts(self, chats: Iterable[ChatInfo]) -> tuple[int, int, int]:
        """`(n, a, b)`: a = listed numbers matching a chat, b = chats closed by a folder only."""
        all_chats = list(chats)
        a = len({chat.chat_id for chat in all_chats if self._by_number(chat)})
        b = sum(1 for chat in all_chats if not self._by_number(chat) and self._by_folder(chat))
        return a + b, a, b

    def try_check(self, chat: ChatInfo) -> Readable | None:
        """A `Readable`, or `None` for an excluded or closed chat.

        Raises `ExclusionListProblem` first, then the gate's problem (`OpenedListProblem` or
        `RecordProblem`).
        """
        if self.problem is not None:
            raise self.problem.error()
        if self._gate is not None and self._gate.problem is not None:
            raise self._gate.problem.error()
        if self.is_unavailable(chat):
            return None
        return Readable(chat, _TOKEN, self.excluded_topics(chat))

    def check(self, chat: ChatInfo) -> Readable:
        """Return a `Readable` or raise a problem, `ChatExcluded` (wins), `ChatNotOpen` or
        `TopicsUnchecked`."""
        readable = self.try_check(chat)
        if readable is None:
            if self.is_excluded(chat):
                raise errors.ChatExcluded("ChatExcluded")
            if self.is_closed(chat):
                raise errors.ChatNotOpen("ChatNotOpen")
            raise errors.TopicsUnchecked("TopicsUnchecked")
        return readable


# --- The opened list (spec 015, tech spec 2.2) -----------------------------

_MODE_PREFIX = "mode:"


@dataclass(frozen=True)
class OpenedProblem:
    """The first mistake in the opened list; `reason` is the "<what is wrong>" text.

    With `missing`, the file does not exist: `where` is the
    path looked for (`None` when no folder was found) and `line` and `reason` are not shown.
    """

    line: int
    reason: str
    missing: bool = False
    where: str | None = None

    @property
    def message(self) -> str:
        if self.missing:
            return errors.opened_list_missing(self.where)
        return errors.opened_problem(self.line, self.reason)

    def error(self) -> errors.TgError:
        if self.missing:
            return errors.OpenedListMissing(self.where)
        return errors.OpenedListProblem(self.line, self.reason)


@dataclass(frozen=True)
class RecordFault:
    """The record of known chats cannot be used (spec 015, tech spec 2.3)."""

    reason: str

    @property
    def message(self) -> str:
        return errors.record_problem(self.reason)

    def error(self) -> errors.TgError:
        return errors.RecordProblem(self.reason)


@dataclass(frozen=True)
class Gate:
    """The review gate of one call (tech spec 2.5). Built after the dialog pass.

    `account_ids`: the chat numbers of this call's dialog pass; a chat outside it is never
    closed. A `problem` closes every chat.
    """

    mode: str
    opened_numbers: frozenset[int] = frozenset()
    opened_rules: tuple[FolderRule, ...] = ()
    baseline: frozenset[int] = frozenset()
    account_ids: frozenset[int] = frozenset()
    problem: OpenedProblem | RecordFault | None = None


@dataclass(frozen=True)
class OpenedList:
    """`mode`: "open", "review" or "broken" ("broken" closes everything).

    `numbers`: opened chat number -> first line number. `folders`: NFC folder name -> first
    line. A `problem` in mode "review" is a bad entry line (it closes everything later, in
    the gate); in mode "broken" it is a mode-line or file mistake.
    """

    mode: str = "open"
    numbers: dict[int, int] = field(default_factory=dict)
    folders: dict[str, int] = field(default_factory=dict)
    problem: OpenedProblem | None = None

    @property
    def missing_message(self) -> str | None:
        """The refusal text when the file does not exist (or no folder was found), else `None`.

        Commands that reach Telegram refuse to start with it.
        """
        if self.problem is None or not self.problem.missing:
            return None
        return self.problem.message


def _opened_broken(line: int, reason: str) -> OpenedList:
    return OpenedList(mode="broken", problem=OpenedProblem(line, reason))


def parse_opened(text: str) -> OpenedList:
    """Pass 1 finds the mode lines; pass 2 (review only) reads the entries."""
    mode_lines: list[tuple[int, str]] = []
    lines = text.split("\n")
    for line_no, raw in enumerate(lines, start=1):
        line = raw.strip()
        if line.startswith(_MODE_PREFIX):
            mode_lines.append((line_no, line[len(_MODE_PREFIX) :].strip()))
    if not mode_lines:
        return OpenedList()
    if len(mode_lines) > 1:
        return _opened_broken(mode_lines[1][0], errors.OPENED_TWO_MODES)
    mode_line, word = mode_lines[0]
    if word == "open":
        return OpenedList()
    if word == "allowlist":
        return _opened_broken(mode_line, errors.OPENED_MODE_NOT_AVAILABLE)
    if word != "review":
        return _opened_broken(mode_line, errors.OPENED_UNKNOWN_MODE)
    numbers: dict[int, int] = {}
    folders: dict[str, int] = {}
    for line_no, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#") or line_no == mode_line:
            continue
        parsed = _parse_entry_line(line, line_no)
        if isinstance(parsed, str):
            # the opened list says what a line may be: a number, a folder line or a mode line
            reason = errors.OPENED_NO_ENTRY if parsed == errors.EXCLUSION_NO_CHAT_NUMBER else parsed
            return OpenedList(mode="review", problem=OpenedProblem(line_no, reason))
        if isinstance(parsed, _FolderName):
            folders.setdefault(parsed.name, line_no)
        else:
            numbers.setdefault(parsed.chat_id, line_no)
    return OpenedList(mode="review", numbers=numbers, folders=folders)


def _opened_missing(where: Path | None) -> OpenedList:
    where_text = None if where is None else str(where)
    return OpenedList(mode="broken", problem=OpenedProblem(0, "", missing=True, where=where_text))


def load_opened(path: Path | None) -> OpenedList:
    """Read the opened list on every call. Never raises.

    A missing file, or no path, is mode "broken" with a missing-file problem: a checkout
    without the opened list must not drop the review gate. An empty file (or one without a
    mode line) is mode A.
    """
    if path is None:
        return _opened_missing(None)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return _opened_missing(path)
    except OSError:
        return _opened_broken(1, errors.EXCLUSION_UNREADABLE)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return _opened_broken(data.count(b"\n", 0, exc.start) + 1, errors.EXCLUSION_NOT_UTF8)
    return parse_opened(text)
