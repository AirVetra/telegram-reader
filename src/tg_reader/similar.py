"""Similar channels: `search_public_chats` with `similar_to` (spec 075).

One channel only. An excluded or closed channel is refused before the request, and hidden
channels leave the answer before the limit and any count. Nothing is joined.
"""

from pathlib import Path

from tg_reader import errors, link_input, service
from tg_reader.chat_facts import (
    _CLOSING_ROOM,
    MAX_PUBLIC_CHATS,
    PublicChatsResult,
    _open_public_chats,
    _public_line,
)
from tg_reader.errors import InvalidInput, SessionEnded, SignInInvalid
from tg_reader.formatting import MAX_ANSWER, Answer, header
from tg_reader.service import ChatListCache, ChatNote, ClientFactory
from tg_reader.telegram.models import ChatKind
from tg_reader.waits import FloodWaiter


async def similar_channels(
    similar_to: str | int,
    limit: int,
    client_factory: ClientFactory,
    waiter: FloodWaiter,
    exclusion_path: Path | None = None,
    cache: ChatListCache | None = None,
    note: ChatNote | None = None,
) -> PublicChatsResult:
    """The public channels Telegram names as similar to one channel that may be read."""
    link = link_input.parse(similar_to) if isinstance(similar_to, str) else None
    wanted = link.chat if link is not None else similar_to  # a message number is not needed
    if not 1 <= limit <= MAX_PUBLIC_CHATS:
        raise InvalidInput(errors.ASK_PUBLIC_CHATS)
    async with service.call_context(client_factory, waiter, exclusion_path, cache) as ctx:
        target = await service.resolve_chat(ctx, waiter, wanted)
        if note is not None:
            note.chat = target.chat_id
        ctx = service.current(ctx)
        readable = ctx.access.check(target)
        if readable.chat.kind is not ChatKind.CHANNEL:
            raise InvalidInput(errors.SIMILAR_CHANNELS_ONLY)
        try:
            found = await waiter.call(lambda: ctx.client.channel_recommendations(readable))
        except SessionEnded as exc:
            raise SignInInvalid("SignInInvalid") from exc
        shown, more = await _open_public_chats(ctx, found.chats, limit)
    return PublicChatsResult(shown, more, limit, cut=found.cut)


def similar_channels_answer(result: PublicChatsResult) -> Answer:
    """One line per channel as for a word search; Telegram's own count is never printed."""
    cut = [errors.SIMILAR_PREMIUM] if result.cut else []
    if not result.shown:
        return Answer("\n".join([errors.NO_SIMILAR_CHANNELS, *cut]), 0)
    lines = [header()]
    size = len(lines[0])
    for item in result.shown:
        line = _public_line(item)
        if size + 1 + len(line) + _CLOSING_ROOM > MAX_ANSWER:
            break
        lines.append(line)
        size += 1 + len(line)
    shown = len(lines) - 1
    left = result.more + len(result.shown) - shown
    if left:
        how = "ask with a larger limit" if result.limit < MAX_PUBLIC_CHATS else "not shown"
        lines.append(f"{left} more {'was' if left == 1 else 'were'} found; {how}.")
    lines.extend((*cut, "", errors.SIMILAR_CLOSING))
    return Answer("\n".join(lines), shown)
