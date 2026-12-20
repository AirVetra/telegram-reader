"""Phone number masking for terminal output."""

_VISIBLE_DIGITS = 4
_MASK = "•"


def mask_phone(phone: str) -> str:
    """Replace every digit except the last four with a bullet.

    Non-digit characters (such as a leading "+") are kept as they are.
    A number with four digits or fewer is returned unchanged.
    """
    total = sum(ch.isdigit() for ch in phone)
    if total <= _VISIBLE_DIGITS:
        return phone
    out: list[str] = []
    seen = 0
    for ch in phone:
        if ch.isdigit():
            out.append(_MASK if seen < total - _VISIBLE_DIGITS else ch)
            seen += 1
        else:
            out.append(ch)
    return "".join(out)
