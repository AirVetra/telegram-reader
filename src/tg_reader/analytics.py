"""People counts (spec 026, tech spec 2.2 and 2.4 steps 6 and 7). Pure: no Telethon, no service.

The tally runs on sender keys. A later step may merge the keys of hidden senders into one
row (`Counts.plus` is there for that; a row with `sender=None` is the hidden row). A person's
name never reaches a row before that test.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from tg_reader.names import clean_name, display_name
from tg_reader.telegram.models import ActivityItem, ChatInfo, ChatKind

NO_NAME = "(no name)"

type SenderKey = tuple[int | None, str | None]


def sender_key(item: ActivityItem) -> SenderKey:
    """One key per sender. A group or channel source keys on its number and the name, so each
    channel signature is a row; a person keys on the number; no source keys on the name."""
    source = item.sender_source
    if source is None:
        return (None, item.sender_name)
    if source.kind in (ChatKind.GROUP, ChatKind.SUPERGROUP, ChatKind.CHANNEL):
        return (source.chat_id, item.sender_name)
    return (source.chat_id, None)


@dataclass(frozen=True)
class Counts:
    messages: int = 0
    replies_given: int = 0
    replies_received: int = 0
    reactions: int = 0
    forwards: int = 0

    def plus(self, other: "Counts") -> "Counts":
        return Counts(
            self.messages + other.messages,
            self.replies_given + other.replies_given,
            self.replies_received + other.replies_received,
            self.reactions + other.reactions,
            self.forwards + other.forwards,
        )


@dataclass(frozen=True)
class Sender:
    """Who a key stands for, taken from the newest counted item of that key."""

    source: ChatInfo | None
    name: str
    username: str | None


@dataclass(frozen=True)
class SenderRow:
    """One row. `sender` is `None` for the merged row of hidden senders: it has no name,
    @name, bot flag or number."""

    sender: Sender | None
    counts: Counts

    @property
    def number(self) -> int:
        source = None if self.sender is None else self.sender.source
        return 0 if source is None else source.chat_id

    @property
    def is_bot(self) -> bool:
        source = None if self.sender is None else self.sender.source
        return source is not None and source.kind is ChatKind.BOT

    @property
    def shown_text(self) -> str:
        """The sender as the answer shows it: name, (@name), (bot). Empty for a hidden row."""
        if self.sender is None:
            return ""
        text = display_name(self.sender.name) or NO_NAME
        if self.sender.username:
            text += f" (@{clean_name(self.sender.username)})"
        if self.is_bot:
            text += " (bot)"
        return text


@dataclass(frozen=True)
class Tally:
    counted: int
    unattributed: int  # replies to a message that is not a counted item
    senders: dict[SenderKey, Sender]
    counts: dict[SenderKey, Counts]


def tally(items: Iterable[ActivityItem]) -> Tally:
    """Count the items of one period. Service items are not counted, also not as replies.

    A reply is resolved after all items are known, because scanning newest first meets a reply
    before its target. A reply to one's own message counts nowhere. A reply to a message that
    is not a counted item is given, and counted as unattributed."""
    counted = [item for item in items if not item.service]
    owner_of = {item.id: sender_key(item) for item in counted}
    senders: dict[SenderKey, Sender] = {}
    counts: dict[SenderKey, Counts] = {}
    unattributed = 0

    def add(key: SenderKey, delta: Counts) -> None:
        counts[key] = counts.get(key, Counts()).plus(delta)

    for item in counted:  # newest first: the first item of a key names it
        key = sender_key(item)
        senders.setdefault(key, Sender(item.sender_source, item.sender_name, item.sender_username))
        add(key, Counts(messages=1, reactions=item.reactions, forwards=int(item.forwarded)))
        if item.reply_to is None:
            continue
        target = owner_of.get(item.reply_to)
        if target is None:
            add(key, Counts(replies_given=1))
            unattributed += 1
        elif target != key:
            add(key, Counts(replies_given=1))
            add(target, Counts(replies_received=1))
    return Tally(len(counted), unattributed, senders, counts)


@dataclass(frozen=True)
class OrderedRows:
    rows: tuple[SenderRow, ...]
    more_senders: int
    more_messages: int


def order_rows(rows: Iterable[SenderRow], limit: int) -> OrderedRows:
    """Messages descending, then the casefolded shown text, then the Telegram number, both
    ascending. Rows beyond `limit` are folded into a sender count and a message total."""
    ordered = sorted(rows, key=lambda r: (-r.counts.messages, r.shown_text.casefold(), r.number))
    rest = ordered[limit:]
    return OrderedRows(tuple(ordered[:limit]), len(rest), sum(row.counts.messages for row in rest))
