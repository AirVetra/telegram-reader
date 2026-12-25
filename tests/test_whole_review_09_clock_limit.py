"""Spec 054, finding 9: the README states what paging with `before` can lose."""

from whole_review_world import readme_words


def test_readme_states_that_the_repeated_hour_can_be_skipped() -> None:
    text = readme_words()

    assert "In the hour that the clocks repeat when they go back" in text
