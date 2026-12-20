"""Shared scene for the spec 026 tests that go through the reader: a fake Telegram with the
group "Friends" and its senders, the lists in a temporary folder, the real server and a call log.

Synthetic names only. The activity is dated from the real clock (a few hours ago), because the
service reads the period from it; the call-log clock is fixed by `call_log_world`.
"""

import datetime

from call_log_world import logged_server
from default_access_world import CREDS
from fakes import FakeTelegram

from tg_reader import secrets_store
from tg_reader.telegram.models import ActivityItem, ChatInfo, ChatKind

# Test helper: this process must never reach the real macOS Keychain, also when a script
# imports this module outside pytest (see `secrets_store.forbid_real_keychain`).
secrets_store.forbid_real_keychain()

FRIENDS = ChatInfo(-1001000000001, ChatKind.GROUP, "Friends", None, False)
ANNA = ChatInfo(1, ChatKind.PERSON, "Anna Test", "anna_test", False)
BORIS = ChatInfo(2, ChatKind.PERSON, "Boris Test", None, False)
CLARA = ChatInfo(3, ChatKind.PERSON, "Clara Test", None, False)
FRIENDS_NUMBER = str(FRIENDS.chat_id)


def post(msg_id: int, who: ChatInfo = ANNA, **kwargs: object) -> ActivityItem:
    """One counted message, `msg_id` minutes after a point a few hours ago."""
    when = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(
        hours=5, minutes=-msg_id
    )
    return ActivityItem(
        msg_id,
        when,
        sender_source=who,
        sender_name=who.name,
        sender_username=who.username,
        **kwargs,  # type: ignore[arg-type]
    )


def world(*items: ActivityItem) -> FakeTelegram:
    """A signed-in fake: "Friends" with the given activity (newest first) and its senders."""
    secrets_store.save(CREDS)
    fake = FakeTelegram()
    fake.dialogs = [FRIENDS, ANNA, BORIS, CLARA]
    fake.activity[FRIENDS.chat_id] = sorted(items, key=lambda i: -i.id)
    return fake


def three_senders() -> FakeTelegram:
    """Anna 3 messages, Boris 2, Clara 1."""
    return world(post(1), post(2), post(3), post(4, BORIS), post(5, BORIS), post(6, CLARA))


__all__ = [
    "ANNA",
    "BORIS",
    "CLARA",
    "FRIENDS",
    "FRIENDS_NUMBER",
    "logged_server",
    "post",
    "three_senders",
    "world",
]
