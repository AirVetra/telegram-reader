"""Spec 058 and the refusal of unknown inputs: what the README says about them."""

import pytest
from whole_review_world import readme_words

from tg_reader import server


def test_the_new_inputs_and_the_permission_are_named() -> None:
    text = readme_words()
    for words in (
        "With `per_chat` (1 to 10; 0 by default) it also shows the waiting messages",
        "With `with_text`, `unanswered_mentions` shows the text of each mention.",
        "that permission now also covers message text",
        "`chats` (1 to 100 chat numbers)",
        "Your AI app decides this from the text and can be wrong.",
    ):
        assert words in text, words


@pytest.mark.parametrize("name", sorted(server._CLIENT_FIELDS))
def test_every_ignored_field_is_named(name: str) -> None:
    assert f"`{name}`" in readme_words()


def test_a_repeated_hour_and_a_period_in_parts_are_explained() -> None:
    text = readme_words()
    assert "so that a next part asked with `before` skips nothing" in text
    assert "also gives the `since` value to use" in text
