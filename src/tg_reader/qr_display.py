"""Draw a URL as a QR code made of text characters.

The URL is a short-lived login credential: this module never logs or prints it.
It only returns the drawing; the caller prints it.
"""

import qrcode
from qrcode.constants import ERROR_CORRECT_M

_BORDER = 4  # quiet zone in modules; the QR standard asks for at least 4
_START = "\x1b[30;47m"  # black on white, so it scans on dark and light terminals
_END = "\x1b[0m"
# Two matrix rows per text line. Index: top module dark (1) and bottom module dark (2).
_GLYPHS = (" ", "▀", "▄", "█")


def render(url: str) -> str:
    """Return the QR code for `url` as lines of half-block characters.

    Black modules on a white background, with a 4-module white border. Half blocks
    keep the code square (a text cell is about twice as tall as it is wide) and half
    as tall as one line per module, so it fits in a normal window.
    """
    qr = qrcode.QRCode(border=_BORDER, error_correction=ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    if len(matrix) % 2:
        matrix.append([False] * len(matrix[0]))  # pad a white row so rows pair up
    lines = []
    for top, bottom in zip(matrix[::2], matrix[1::2], strict=True):
        row = "".join(
            _GLYPHS[(1 if t else 0) | (2 if b else 0)] for t, b in zip(top, bottom, strict=True)
        )
        lines.append(f"{_START}{row}{_END}")
    return "\n".join(lines)
