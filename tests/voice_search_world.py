"""Spec 057: helpers of the voice search tests. Synthetic names only."""

from pathlib import Path

from default_access_world import CREDS, call, lists
from fakes import FakeTelegram
from mcp.server.mcpserver import MCPServer
from voice_scene import ANNA, FakeEngine, Spoken, add_speech

from tg_reader import secrets_store
from tg_reader.server import build_server
from tg_reader.telegram.models import ChatInfo, ChatKind

# This process must never reach the real macOS Keychain, also outside pytest.
secrets_store.forbid_real_keychain()

BOOKS = ChatInfo(-1001000000057, ChatKind.SUPERGROUP, "Book Circle Test", None, False)
LOCKED = ChatInfo(-1001000000058, ChatKind.SUPERGROUP, "Locked Test", None, False, protected=True)
FORUM = ChatInfo(-1001000000059, ChatKind.SUPERGROUP, "Garden Club Test", None, False, forum=True)
BORIS = ChatInfo(43, ChatKind.PERSON, "Boris Test", "boris_test", False)


def world() -> tuple[FakeTelegram, FakeEngine]:
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [ANNA, BOOKS, LOCKED]
    return fake, FakeEngine()


def say(
    fake: FakeTelegram,
    engine: FakeEngine,
    number: int,
    text: str = "hello",
    *,
    cost: float = 0.0,
    total: float = 30,
    pieces: tuple[tuple[float, str], ...] = (),
    script: Spoken | None = None,
    **kwargs: object,
) -> None:
    """One voice message of the chat and what the engine hears in it."""
    audio = f"audio-{number}".encode()
    add_speech(fake, number, audio, **kwargs)  # type: ignore[arg-type]
    engine.spoken[audio] = script or Spoken(text, cost=cost, total=total, pieces=pieces)


def server_of(
    fake: object, engine: FakeEngine, path: Path, *, waits_pass: bool = False, **kwargs: object
) -> MCPServer:
    """`waits_pass`: a wait that Telegram asks for moves the clock, as in real life."""

    async def no_sleep(seconds: float) -> None:
        if waits_pass:
            engine.clock.now += seconds

    return build_server(
        lambda _creds: fake,  # type: ignore[arg-type,return-value]
        no_sleep,
        path,
        engine.clock,
        kept_clock=engine.clock,
        voice_engine=engine,  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )


async def search(
    fake: object,
    engine: FakeEngine,
    tmp_path: Path,
    words: str = "deposit",
    chat: ChatInfo = ANNA,
    *,
    excluded: str = "",
    server: MCPServer | None = None,
    **arguments: object,
) -> tuple[bool, str]:
    server = server or server_of(fake, engine, lists(tmp_path, excluded=excluded))
    return await call(server, "search_in_voice", chat=chat.chat_id, words=words, **arguments)


def fetches(fake: FakeTelegram) -> list[int]:
    return [int(args[1]) for name, args in fake.calls if name == "fetch_file"]  # type: ignore[call-overload]


def searches(fake: FakeTelegram) -> list[tuple[object, ...]]:
    return [args for name, args in fake.calls if name == "content_page"]
