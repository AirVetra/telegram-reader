"""Spec 054, finding 9: the README says what paging with `before` does when the clocks go back."""

from whole_review_world import readme_words


def test_readme_explains_the_repeated_hour() -> None:
    text = readme_words()

    assert "in the hour that the clocks repeat when they go back" in text
    assert "A `before` without an offset in that hour is read as the first of the two." in text
