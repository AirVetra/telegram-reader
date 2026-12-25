"""Spec 036 F1 and F2: no text says "Mac" or "Keychain" outside macOS; macOS texts are unchanged.

`errors` builds its texts at import, so each system is loaded in its own process.
"""

import json
import subprocess
import sys

import pytest

SCRIPT = """
import json, sys
from tg_reader import platforms
platforms.system = lambda: sys.argv[1]
from tg_reader import errors
print(json.dumps({k: v for k, v in vars(errors).items() if k.isupper() and isinstance(v, str)}))
"""


def texts(system: str) -> dict[str, str]:
    out = subprocess.run(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-c", SCRIPT, system], capture_output=True, check=True
    )
    result: dict[str, str] = json.loads(out.stdout)
    return result


@pytest.mark.parametrize("system", ["windows", "linux"])
def test_no_mac_words_outside_macos(system: str) -> None:
    # Changed on purpose by spec 046: the explanation of the speech model gives a time measured
    # "on a Mac with an M4 Pro" next to the times of Windows and Linux computers.
    measured = "on a Mac with an M4 Pro"
    found = {
        k: v
        for k, v in texts(system).items()
        if "Mac" in v.replace(measured, "") or "Keychain" in v
    }
    assert found == {}


def test_windows_and_linux_texts_name_their_store() -> None:
    assert texts("windows")["KEYCHAIN_SAVE_FAILED"] == (
        "Could not save the sign-in to the Credential Manager. Nothing was kept."
    )
    assert texts("linux")["USING_STORED_KEYS"] == "Using the app keys stored in the keyring."


def test_macos_texts_are_unchanged() -> None:
    mac = texts("macos")
    assert {k: mac[k] for k in MACOS} == MACOS


MACOS = {
    "KEYCHAIN_SAVE_FAILED": "Could not save the sign-in to the Keychain. Nothing was kept.",
    "USING_STORED_KEYS": "Using the app keys stored in the Keychain.",
    "API_KEYS_STORED_REJECTED": (
        "Telegram did not accept the stored API ID or API hash. They were removed from this Mac. "
        "Check them at my.telegram.org and run the sign-in command again."
    ),
    "SIGNED_OUT": (
        "Signed out. The session has ended on Telegram and was removed from this Mac. "
        "The app keys are kept for the next sign-in; to remove them, run tg-reader logout --all."
    ),
    "SIGNED_OUT_ALL": (
        "Signed out. The session has ended on Telegram, and the sign-in and the app keys "
        "were removed from this Mac."
    ),
    "KEYS_REMOVED": "Not signed in. The app keys were removed from this Mac.",
    "KEYCHAIN_FAILED_AFTER_SIGN_OUT": (
        "Signed out on Telegram, but the Keychain could not be updated. "
        "Run the sign-out command again."
    ),
    "STORED_SIGN_IN_DAMAGED": (
        "The sign-in stored on this Mac is damaged and cannot be used. "
        "Run the sign-in command to sign in again."
    ),
    "SIGN_OUT_SESSION_DAMAGED": (
        "The sign-in stored on this Mac was damaged, so it could not be used to sign out on "
        "Telegram. It was removed from this Mac; the app keys are kept. If this Mac still shows "
        "in Telegram → Settings → Devices, end it there."
    ),
    "SIGN_OUT_SESSION_DAMAGED_ALL": (
        "The sign-in stored on this Mac was damaged, so it could not be used to sign out on "
        "Telegram. It was removed from this Mac with the app keys. If this Mac still shows "
        "in Telegram → Settings → Devices, end it there."
    ),
    "MCP_STORED_SIGN_IN_DAMAGED": (
        "The Telegram sign-in stored on this Mac is damaged and cannot be used. "
        "Ask the owner to run the sign-in command in their own terminal."
    ),
}
