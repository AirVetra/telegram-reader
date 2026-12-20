import pytest

from tg_reader.masking import mask_phone


def test_masks_all_but_last_four_digits() -> None:
    assert mask_phone("+15551231234") == "+•••••••1234"


@pytest.mark.parametrize("short", ["+1234", "+123", "1234", "12", ""])
def test_short_numbers_are_unmasked(short: str) -> None:
    assert mask_phone(short) == short


def test_five_digits_masks_one() -> None:
    assert mask_phone("+12345") == "+•2345"


def test_non_digits_are_kept() -> None:
    assert mask_phone("+1 555-123-1234") == "+• •••-•••-1234"
