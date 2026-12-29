"""Spec 052: a fake Telegram with documents, and a search of file text that runs in this
process. Synthetic names only."""

import datetime
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from default_access_world import CREDS, lists
from fakes import FakeFile, FakeTelegram, FakeTopic

from tg_reader import attachment_extract, file_search, secrets_store, text_match
from tg_reader.telegram.models import AttachmentFacts, ChatInfo, ChatKind, MessageInfo
from tg_reader.waits import FloodWaiter

# This process must never reach the real macOS Keychain, also outside pytest.
secrets_store.forbid_real_keychain()

NOW = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
BOOKS = ChatInfo(-1001000000052, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
MARIA = ChatInfo(5201, ChatKind.PERSON, "Maria Test", "maria_test", False)
NEWS = ChatInfo(-1001000000053, ChatKind.CHANNEL, "News Test", None, False)
LOCKED = ChatInfo(-1001000000054, ChatKind.SUPERGROUP, "Locked Test", None, False, protected=True)
GARDEN = ChatInfo(-1001000000055, ChatKind.SUPERGROUP, "Garden Club Test", None, False, forum=True)
MB = 1024 * 1024


def world() -> FakeTelegram:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [BOOKS, MARIA, NEWS, LOCKED, GARDEN]
    fake.topics[GARDEN.chat_id] = {1: FakeTopic("General"), 2: FakeTopic("Plants")}
    return fake


def add(
    fake: FakeTelegram,
    number: int,
    body: str | bytes = "deposit",
    *,
    chat: ChatInfo = BOOKS,
    name: str | None = "",
    size: int | None = -1,
    hours: float = 1,
    protected: bool = False,
    timer: bool = False,
    sender: ChatInfo | None = None,
    topic: int | None = None,
    caption: str = "",
    delay: float = 0.0,
    fail: Exception | None = None,
) -> None:
    """One document message of `chat`, newest first by number."""
    file_name = f"file-{number}.txt" if name == "" else name
    content = body.encode("utf-8") if isinstance(body, str) else body
    stated = len(content) if size == -1 else size
    message = MessageInfo(
        number,
        NOW - datetime.timedelta(hours=hours),
        sender.name if sender else "Anna Test",
        None,
        caption,
        media_label=f"[file: {file_name}, 1 KB]",
        sender_source=sender,
        topic_id=topic,
    )
    chat_messages = fake.messages.setdefault(chat.chat_id, [])
    chat_messages.append(message)
    chat_messages.sort(key=lambda m: m.id, reverse=True)
    fake.facts[(chat.chat_id, number)] = AttachmentFacts(
        message, True, file_name, stated, protected, timer
    )
    fake.files[(chat.chat_id, number)] = FakeFile(content, delay, fail)  # type: ignore[arg-type]


@dataclass
class Searcher:
    """Text files are searched here; other kinds by the content: b"!notext" and so on."""

    seen: list[str] = field(default_factory=list)
    any_word: bool = False  # spec 072: one of the words is enough

    async def __call__(
        self, kind: str, data: bytes, words: tuple[str, ...], remaining: float
    ) -> attachment_extract.Searched:
        errors = {
            b"!notext": attachment_extract.NoText,
            b"!password": attachment_extract.PasswordProtected,
            b"!damaged": attachment_extract.Damaged,
        }
        if data in errors:
            raise errors[data]
        text = data.decode("utf-8")
        self.seen.append(kind)
        if not self.any_word:
            return attachment_extract.Searched(text_match.find(text, words), len(text), None)
        there, passages = text_match.find_any(text, words)
        found = tuple(words.index(word) for word in there)
        return attachment_extract.Searched(passages, len(text), None, found)


def downloads(fake: FakeTelegram) -> list[int]:
    return [int(args[1]) for name, args in fake.calls if name == "fetch_file"]  # type: ignore[call-overload]


def searches(fake: FakeTelegram) -> list[Sequence[object]]:
    return [args for name, args in fake.calls if name == "content_page"]


async def run(
    fake: FakeTelegram,
    tmp_path: Path,
    words: str = "deposit",
    chat: ChatInfo | str = BOOKS,
    *,
    excluded: str = "",
    sleep: Callable[[float], Awaitable[None]] | None = None,
    **kwargs: object,
) -> file_search.FileSearchResult:
    async def no_sleep(_: float) -> None:
        return None

    kwargs.setdefault("searcher", Searcher())
    return await file_search.search_in_files(
        chat if isinstance(chat, str) else chat.chat_id,
        words,
        lambda _creds: fake,
        FloodWaiter(sleep or no_sleep, lambda *_: None),
        lists(tmp_path, excluded=excluded),
        **kwargs,  # type: ignore[arg-type]
    )


async def answer(fake: FakeTelegram, tmp_path: Path, **kwargs: object) -> str:
    result = await run(fake, tmp_path, **kwargs)  # type: ignore[arg-type]
    return file_search.search_in_files_answer(result).text
