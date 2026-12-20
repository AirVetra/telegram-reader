"""The single spaces rule (spec 013): `display_name` and the unchanged `clean_name`."""

import pytest

from tg_reader.names import clean_name, display_name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Bob  Smith", "Bob Smith"),
        ("Bob Smith", "Bob Smith"),
        (" ", ""),
        ("a b", "a b"),
        ("a　b", "a b"),
        ("Trip\nGroup", "Trip Group"),
        ("Trip\r\nGroup", "Trip Group"),
        ("Bob\tSmith", "BobSmith"),
        ("  padded  ", "padded"),
        ("   ", ""),
        ("a‮b‏c", "abc"),
        ("a‍b", "a‍b"),
        ("a​b", "a​b"),
    ],
)
def test_display_name(raw: str, expected: str) -> None:
    assert display_name(raw) == expected


def test_clean_name_keeps_double_spaces() -> None:
    assert clean_name("a  b") == "a  b"
