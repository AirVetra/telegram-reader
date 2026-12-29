"""Spec 057: what the README says about `search_in_voice`."""

from whole_review_world import readme_words


def test_the_tool_is_listed_and_the_line_to_allow_it_is_given() -> None:
    text = readme_words()
    assert "The server exposes thirty-seven tools." in text
    assert "- `search_in_voice`: finds words inside the voice messages" in text
    assert '"mcp__telegram-reader__search_in_voice"' in text


def test_the_limits_and_the_kept_text_are_named() -> None:
    text = readme_words()
    for words in (
        "at most 30 messages listened to, 50 MB downloaded",
        "at most 10 messages with a hit",
        "at most 3,000 messages looked at",
        "at most 2,000,000 characters",
        "at most 60 minutes after its last use",
        "Time that the computer sleeps counts.",
        "swap or hibernation file",
        "`voice_text` and `search_in_voice` say that voice text is not available",
        "these times are calculated, not measured",
    ):
        assert words in text, words
