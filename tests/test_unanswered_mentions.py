"""Service units of spec 031: `validate_mentions` checks every argument before any connection
(functional 2.4, 2.5), with the refusal texts of the overview of unread chats.

@spec: 031-group-mentions
"""

import datetime

import pytest

from tg_reader import errors
from tg_reader.errors import InvalidInput
from tg_reader.waiting import MAX_MENTION_LIMIT, MENTION_DEFAULT_HOURS, validate_mentions

NOW = datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.UTC)


def query(**kw: object):  # noqa: ANN202 - test helper
    args: dict[str, object] = {"limit": 20, "now": NOW}
    args.update(kw)
    return validate_mentions(**args)  # type: ignore[arg-type]


def refused(**kw: object) -> str:
    with pytest.raises(InvalidInput) as caught:
        query(**kw)
    return caught.value.text


def test_the_defaults_are_20_and_168_hours() -> None:
    q = query()
    assert q.limit == 20
    assert q.start == NOW - datetime.timedelta(hours=MENTION_DEFAULT_HOURS)
    assert MENTION_DEFAULT_HOURS == 168
    assert q.min_wait is None
    assert q.limited is False and q.defaulted is True


@pytest.mark.parametrize("limit", [0, -1, MAX_MENTION_LIMIT + 1, 51])
def test_a_limit_outside_1_to_50_is_refused(limit: int) -> None:
    assert refused(limit=limit) == errors.ASK_MENTIONS


@pytest.mark.parametrize("limit", [1, MAX_MENTION_LIMIT])
def test_the_limit_bounds_are_open(limit: int) -> None:
    assert query(limit=limit).limit == limit


def test_a_period_of_hours() -> None:
    q = query(since_hours=24)
    assert q.start == NOW - datetime.timedelta(hours=24)
    assert q.limited is True and q.defaulted is False


def test_a_period_of_a_date() -> None:
    q = query(since="2026-12-01 09:30")
    assert q.start is not None and q.start < NOW - datetime.timedelta(days=19)
    assert q.limited is True and q.defaulted is False


def test_both_period_forms_are_refused() -> None:
    assert refused(since_hours=24, since="2026-12-01") == errors.BOTH_PERIOD_ARGUMENTS


def test_a_date_that_is_not_a_date_is_refused() -> None:
    text = refused(since="not-a-date")
    assert "not-a-date" in text


@pytest.mark.parametrize("hours", [0, -5, 8761])
def test_an_hours_value_outside_1_to_8760_is_refused(hours: int) -> None:
    assert refused(since_hours=hours) == errors.BAD_HOURS
    assert refused(min_waiting_hours=hours) == errors.BAD_HOURS


def test_a_waiting_limit_alone_keeps_the_default_period() -> None:
    q = query(min_waiting_hours=24)
    assert q.start == NOW - datetime.timedelta(hours=MENTION_DEFAULT_HOURS)
    assert q.min_wait == datetime.timedelta(hours=24)
    assert q.defaulted is True and q.limited is True


def test_a_waiting_limit_with_a_period() -> None:
    q = query(since_hours=48, min_waiting_hours=6)
    assert q.start == NOW - datetime.timedelta(hours=48)
    assert q.min_wait == datetime.timedelta(hours=6)
