"""The pure tally and the row order of spec 026 (tech spec 2.4 steps 6 and 7)."""

import datetime

from tg_reader.analytics import Counts, Sender, SenderRow, order_rows, sender_key, tally
from tg_reader.telegram.models import ActivityItem, ChatInfo, ChatKind

NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)


def person(number: int, kind: ChatKind = ChatKind.PERSON) -> ChatInfo:
    return ChatInfo(number, kind, "", None, False)


ANNA = person(1)
BORIS = person(2)
BOT = person(3, ChatKind.BOT)


def item(
    msg_id: int, who: ChatInfo = ANNA, name: str = "Anna Test", **kwargs: object
) -> ActivityItem:
    return ActivityItem(msg_id, NOW, sender_source=who, sender_name=name, **kwargs)  # type: ignore[arg-type]


def test_reply_to_own_message_counts_nowhere() -> None:
    result = tally([item(21, reply_to=20), item(20)])
    assert result.counts[sender_key(item(1))] == Counts(messages=2)
    assert result.unattributed == 0


def test_reply_to_another_sender_is_given_and_received() -> None:
    result = tally([item(21, BORIS, "Boris Test", reply_to=20), item(20)])
    assert result.counts[(2, None)] == Counts(messages=1, replies_given=1)
    assert result.counts[(1, None)] == Counts(messages=1, replies_received=1)
    assert result.unattributed == 0


def test_reply_to_older_message_is_given_not_received() -> None:
    result = tally([item(21, BORIS, "Boris Test", reply_to=5), item(20)])
    assert result.counts[(2, None)].replies_given == 1
    assert sum(c.replies_received for c in result.counts.values()) == 0
    assert result.unattributed == 1


def test_reply_to_deleted_message_is_given_and_unattributed() -> None:
    result = tally([item(21, BORIS, "Boris Test", reply_to=19), item(20)])
    assert result.counts[(2, None)].replies_given == 1
    assert result.unattributed == 1


def test_service_event_is_not_counted() -> None:
    pin = item(30, service=True, reply_to=20)
    result = tally([pin, item(31, BORIS, "Boris Test", reply_to=30), item(20)])
    assert result.counted == 2
    assert result.counts[(1, None)] == Counts(messages=1)  # the pin counts nowhere
    assert result.counts[(2, None)] == Counts(messages=1, replies_given=1)
    assert result.unattributed == 1  # a reply to a service event


def test_reactions_and_forwards_are_summed() -> None:
    result = tally(
        [item(3, reactions=4, forwarded=True), item(2, reactions=3), item(1, forwarded=True)]
    )
    assert result.counts[(1, None)] == Counts(messages=3, reactions=7, forwards=2)


def test_channel_signatures_are_rows_of_their_own() -> None:
    channel = person(-1001, ChatKind.CHANNEL)
    result = tally([item(2, channel, "Ivan Client"), item(1, channel, "Olga Partner")])
    assert set(result.counts) == {(-1001, "Ivan Client"), (-1001, "Olga Partner")}


def row(name: str, number: int, messages: int, who: ChatInfo | None = None) -> SenderRow:
    return SenderRow(Sender(who or person(number), name, None), Counts(messages=messages))


def test_equal_counts_sorted_by_name() -> None:
    rows = [row("boris Test", 1, 4), row("Anna Test", 2, 4), row("Clara Test", 3, 9)]
    ordered = order_rows(rows, 10).rows
    assert [r.sender.name for r in ordered if r.sender] == ["Clara Test", "Anna Test", "boris Test"]


def test_same_shown_text_keeps_number_order() -> None:
    ordered = order_rows([row("Anna Test", 9, 2), row("Anna Test", 4, 2)], 10).rows
    assert [r.number for r in ordered] == [4, 9]


def test_bot_suffix_is_part_of_the_shown_text() -> None:
    bot = SenderRow(Sender(BOT, "Helper Bot", "helper_bot"), Counts(messages=1))
    assert bot.shown_text == "Helper Bot (@helper_bot) (bot)"


def test_rows_beyond_the_limit_are_folded() -> None:
    rows = [row(f"P{n:02}", n, 30 - n) for n in range(25)]
    ordered = order_rows(rows, 20)
    assert len(ordered.rows) == 20
    assert ordered.more_senders == 5
    assert ordered.more_messages == sum(30 - n for n in range(20, 25))


def test_limit_above_row_count_folds_nothing() -> None:
    ordered = order_rows([row("Anna Test", 1, 1)], 20)
    assert (ordered.more_senders, ordered.more_messages) == (0, 0)


def test_name_with_extra_spaces_orders_by_its_single_spaced_text() -> None:
    rows = [row("Anna   Zed", 1, 1), row("Anna Test", 2, 1)]
    ordered = order_rows(rows, 10).rows
    assert [r.shown_text for r in ordered] == ["Anna Test", "Anna Zed"]
