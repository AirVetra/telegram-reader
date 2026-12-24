from tg_reader import errors, platforms
from tg_reader.errors import (
    ApiKeysRejected,
    CodeExpired,
    KeychainSaveFailed,
    NextPartExpired,
    NotSignedIn,
    Offline,
    PaidSearchRefused,
    PhoneRejected,
    PhoneUnregistered,
    SignInInvalid,
    SignInLimited,
    TgError,
    mcp_message_for,
    message_for,
)

# The words of the running system (spec 036): the same texts as the macOS ones on a Mac.
_STORE = platforms.store_name()
_HERE = platforms.this_computer()


def test_fixed_messages_match_spec() -> None:
    assert message_for(NotSignedIn()) == "Not signed in. Run the sign-in command first."
    assert message_for(Offline()) == (
        "Could not reach Telegram. Check your internet connection and try again."
    )
    assert message_for(SignInInvalid()) == (
        "Your sign-in is no longer valid (it was ended in Telegram). "
        "Run the sign-in command to sign in again."
    )
    assert message_for(CodeExpired()) == "That code has expired. Send a new code? (y/n)"
    assert message_for(SignInLimited()) == "Telegram is limiting sign-in attempts. Try again later."
    assert message_for(KeychainSaveFailed()) == (
        f"Could not save the sign-in to the {_STORE}. Nothing was kept."
    )
    assert message_for(PhoneRejected()).startswith("Telegram did not accept this phone number.")
    assert message_for(PhoneUnregistered()).startswith("This phone number has no Telegram account.")
    assert message_for(ApiKeysRejected()).startswith(
        "Telegram did not accept the API ID or API hash. Check them at my.telegram.org"
    )


def test_signed_out_keys_kept_text() -> None:
    assert (
        f"Signed out. The session has ended on Telegram and was removed from {_HERE}. "
        "The app keys are kept for the next sign-in; to remove them, run tg-reader logout --all."
    ) == errors.SIGNED_OUT


def test_signed_out_all_text() -> None:
    assert (
        "Signed out. The session has ended on Telegram, and the sign-in and the app keys "
        f"were removed from {_HERE}."
    ) == errors.SIGNED_OUT_ALL


def test_not_signed_in_keys_kept_text() -> None:
    assert errors.NOT_SIGNED_IN_SIGN_OUT_KEYS_KEPT == (
        "Not signed in. Nothing to sign out. "
        "The app keys are kept; to remove them, run tg-reader logout --all."
    )


def test_keys_removed_text() -> None:
    assert f"Not signed in. The app keys were removed from {_HERE}." == errors.KEYS_REMOVED


def test_keychain_failed_after_sign_out_text() -> None:
    assert (
        f"Signed out on Telegram, but the {_STORE} could not be updated. "
        "Run the sign-out command again."
    ) == errors.KEYCHAIN_FAILED_AFTER_SIGN_OUT


def test_using_stored_keys_text() -> None:
    assert f"Using the app keys stored in the {_STORE}." == errors.USING_STORED_KEYS


def test_stored_keys_rejected_text() -> None:
    assert (
        f"Telegram did not accept the stored API ID or API hash. They were removed from {_HERE}. "
        "Check them at my.telegram.org and run the sign-in command again."
    ) == errors.API_KEYS_STORED_REJECTED


def test_unknown_error_shows_its_name() -> None:
    assert message_for(TgError("RpcCallFailError")) == (
        "Telegram returned an error (RpcCallFailError). Nothing was changed."
    )


def test_parameterised_messages_match_spec() -> None:
    assert errors.code_wrong(2) == "That code is not correct. Try again (attempts left: 2)."
    assert errors.password_wrong(1) == (
        "That password is not correct. Try again (attempts left: 1)."
    )
    assert errors.signed_in("Test User", "+•••••••1234") == "Signed in as Test User (+•••••••1234)."
    assert errors.waiting("45 seconds") == "Telegram asked to wait 45 seconds. Waiting…"
    assert errors.wait_long("3 minutes") == (
        "Telegram asks you to wait 3 minutes before trying again. Run the command again after that."
    )


def test_chat_not_found_plain_name_gets_hint() -> None:
    assert errors.chat_not_found("Test") == (
        "Chat not found: Test. Give a chat number or an @name; find_chats finds a chat by its name."
    )
    assert errors.chat_not_found("999") == "Chat not found: 999."
    assert errors.chat_not_found("@nobody_test") == "Chat not found: @nobody_test."


def test_public_post_search_error_texts() -> None:
    assert mcp_message_for(PaidSearchRefused()) == (
        "Telegram asks for Telegram Stars for this search; Telegram Reader never pays, "
        "so nothing was searched."
    )
    assert mcp_message_for(NextPartExpired()) == (
        "This next-part mark is no longer valid; start the search again without it."
    )
