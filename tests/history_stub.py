"""A stand-in for Telegram's message history, shared by the spec 017 reader tests.

`history_page` answers one `messages.getHistory` (or `getReplies`) request the way the
server does: messages below `offset_id`, newest first, shifted by `add_offset`. With
`clamp`, a page that would start above the newest message is filled with older messages
instead, as the real server may do near the newest message.

`iter_messages_stub` emulates Telethon's `iter_messages` for the keywords the reader uses
(`offset_id`, `min_id`, `reverse`, `reply_to`, `limit`): like Telethon, it does not apply
`min_id` itself in reverse mode.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any


def history_page(
    newest_first: Sequence[Any], *, offset_id: int, add_offset: int, limit: int, clamp: bool
) -> list[Any]:
    start = next(
        (i for i, m in enumerate(newest_first) if not offset_id or m.id < offset_id),
        len(newest_first),
    )
    start += add_offset
    if start >= 0:
        return list(newest_first[start : start + limit])
    if clamp:
        return list(newest_first[:limit])
    return list(newest_first[: max(start + limit, 0)])


def in_thread(msg: Any, thread: int) -> bool:
    header = getattr(msg, "reply_to", None)
    return thread in (
        getattr(header, "reply_to_top_id", None),
        getattr(header, "reply_to_msg_id", None),
    )


def iter_messages_stub(
    newest_first: Sequence[Any], calls: list[dict[str, Any]], *, clamp: bool = False
) -> Callable[..., AsyncIterator[Any]]:
    """A replacement for `client.iter_messages`; each call's keywords go to `calls`."""

    def iter_messages(peer: object, **kwargs: Any) -> AsyncIterator[Any]:
        calls.append(kwargs)
        limit = int(kwargs["limit"])
        min_id = int(kwargs.get("min_id", 0))
        reverse = bool(kwargs.get("reverse", False))
        thread = kwargs.get("reply_to")
        items = [m for m in newest_first if thread is None or in_thread(m, thread)]
        if reverse:
            offset = max(int(kwargs.get("offset_id", 0)), min_id) + 1
            page = history_page(
                items, offset_id=offset, add_offset=-limit, limit=limit, clamp=clamp
            )
            page.reverse()  # no min_id filter: Telethon does not apply it in reverse mode
        else:
            offset = int(kwargs.get("offset_id", 0))
            page = history_page(items, offset_id=offset, add_offset=0, limit=limit, clamp=clamp)
            page = [m for m in page if m.id > min_id]

        async def gen() -> AsyncIterator[Any]:
            for item in page:
                yield item

        return gen()

    return iter_messages
