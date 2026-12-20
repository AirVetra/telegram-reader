"""Tests for the text QR code drawing."""

import re

import qrcode
from qrcode.constants import ERROR_CORRECT_M

from tg_reader.qr_display import render

URL = "tg://login?token=SYNTHETIC-TOKEN-0123456789"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_DARK = {" ": (False, False), "▀": (True, False), "▄": (False, True), "█": (True, True)}


def _decode_to_matrix(text: str) -> list[list[bool]]:
    rows: list[list[bool]] = []
    for line in _ANSI.sub("", text).split("\n"):
        pairs = [_DARK[ch] for ch in line]
        rows.append([p[0] for p in pairs])
        rows.append([p[1] for p in pairs])
    return rows


def test_output_is_not_empty() -> None:
    assert render(URL).strip()


def test_output_is_deterministic() -> None:
    assert render(URL) == render(URL)


def test_output_does_not_contain_the_url() -> None:
    out = render(URL)
    assert URL not in out
    assert "SYNTHETIC-TOKEN" not in out


def test_renders_the_matrix_of_the_url() -> None:
    qr = qrcode.QRCode(border=4, error_correction=ERROR_CORRECT_M)
    qr.add_data(URL)
    qr.make(fit=True)
    expected = qr.get_matrix()
    got = _decode_to_matrix(render(URL))
    assert got[: len(expected)] == expected
    assert not any(any(row) for row in got[len(expected) :])  # only a white padding row


def test_has_a_white_quiet_zone() -> None:
    got = _decode_to_matrix(render(URL))
    assert not any(got[0]) and not any(got[3])
    assert all(not any(row[:4]) and not any(row[-4:]) for row in got)


def test_different_urls_give_different_codes() -> None:
    assert render(URL) != render(URL + "x")
