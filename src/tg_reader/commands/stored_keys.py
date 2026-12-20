"""Shared handling of app keys that Telegram rejected (tech spec 2.4 step 3).

Used by `login` now, and by `status` and `dialogs` later: when keys that came from the
Keychain are rejected, the item is removed (it can never work) and the owner is told.
"""

from tg_reader import service


def remove_rejected_stored_keys() -> None:
    """Delete the whole Keychain item and print the stored-keys-rejected text.

    The caller ends its command with exit 1. If the Keychain refuses the delete, the
    Keychain-failure text is printed instead and the item stays.
    """
    print(service.reject_stored_keys())
