"""Shared handling of app keys that Telegram rejected (tech spec 2.4 step 3).

Used by `login` now, and by `status` and `dialogs` later: when keys that came from the
Keychain are rejected, the item is removed (it can never work) and the owner is told.
"""

from tg_reader import service
from tg_reader.secrets_store import Credentials


def remove_rejected_stored_keys(rejected: Credentials) -> None:
    """Delete the Keychain item that holds the `rejected` keys and print what happened.

    The caller ends its command with exit 1. An item with other keys stays and the text says
    so. If the Keychain refuses the delete, the Keychain-failure text is printed instead and
    the item stays.
    """
    print(service.reject_stored_keys(rejected))
