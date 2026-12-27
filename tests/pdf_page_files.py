"""Made-up PDFs for the pages as pictures (spec 066). Bytes built in memory, no disk, no real
document."""

import io
import random
import zlib

from PIL import Image
from pypdf import PdfReader, PdfWriter

A4 = (595, 842)


def raw_pdf(objects: dict[int, bytes], trailer: bytes = b"") -> bytes:
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = out.tell()
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, objects[number]))
    size = max(objects) + 1
    xref_at = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for number in range(1, size):
        if number in offsets:
            out.write(b"%010d 00000 n \n" % offsets[number])
        else:
            out.write(b"0000000000 65535 f \n")
    out.write(b"trailer\n<< /Size %d /Root 1 0 R %s >>\n" % (size, trailer))
    out.write(b"startxref\n%d\n%%%%EOF\n" % xref_at)
    return out.getvalue()


def stream(data: bytes, entries: bytes = b"") -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (entries, len(data), data)


def squares(count: int) -> bytes:
    """`count` black squares of 40 points in a row near the top of an A4 page."""
    return b"".join(b"%d 700 40 40 re f\n" % (50 + 60 * i) for i in range(count))


def marked_pdf(pages: int) -> bytes:
    """Page `n` shows `n` black squares, so a picture says which page it is."""
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(pages))
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode(),
    }
    for i in range(pages):
        page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R >>"
        objects[3 + 2 * i] = page % (4 + 2 * i)
        objects[4 + 2 * i] = stream(squares(i + 1))
    return raw_pdf(objects)


def one_page(
    page: bytes = b"",
    content: bytes = b"0 0 100 100 re f\n",
    *,
    catalog: bytes = b"",
    box: bytes = b"/MediaBox [0 0 595 842]",
    more: dict[int, bytes] | None = None,
    entries: bytes = b"",
    parent: bytes = b"",
) -> bytes:
    """A PDF with one page: `page`, `catalog` and `parent` add dictionary entries (the page
    inherits those of `parent`), `more` adds objects from number 5."""
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R %s >>" % catalog,
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 %s >>" % parent,
        3: b"<< /Type /Page /Parent 2 0 R %s %s /Contents 4 0 R >>" % (box, page),
        4: stream(content, entries),
    }
    objects.update(more or {})
    return raw_pdf(objects)


def empty_pdf() -> bytes:
    """A PDF with no page."""
    return raw_pdf(
        {1: b"<< /Type /Catalog /Pages 2 0 R >>", 2: b"<< /Type /Pages /Kids [] /Count 0 >>"}
    )


def stamped_pdf() -> bytes:
    """A page with a stamp annotation and a filled text field, each a black square of its own."""
    black = b"0 0 40 40 re f\n"
    form = b"/Type /XObject /Subtype /Form /BBox [0 0 40 40]"
    return one_page(
        b"/Annots [5 0 R 6 0 R]",
        b"",
        catalog=b"/AcroForm << /Fields [6 0 R] >>",
        more={
            5: b"<< /Type /Annot /Subtype /Stamp /Rect [50 700 90 740] /AP << /N 7 0 R >> >>",
            6: b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (name) /V (x) /F 4 "
            b"/Rect [150 700 190 740] /AP << /N 7 0 R >> >>",
            7: stream(black, form),
        },
    )


def action_pdf() -> bytes:
    """Scripts, a link, a launch action and an attached file: nothing of them may run."""
    return one_page(
        b"/AA << /O 5 0 R >> /Annots [6 0 R]",
        catalog=b"/OpenAction 5 0 R /Names << /JavaScript << /Names [(a) 5 0 R] >> >>",
        more={
            5: b"<< /S /JavaScript /JS (app.alert\\(1\\);) >>",
            6: b"<< /Type /Annot /Subtype /Link /Rect [0 0 100 100] "
            b"/A << /S /Launch /F (tool.exe) >> >>",
        },
    )


def huge_image_pdf(side: int = 30_000) -> bytes:
    """A small file whose content stream opens to `side` * `side` bytes."""
    return one_page(content=packed_spaces(side), entries=b"/Filter /FlateDecode")


def noisy_pdf(pages: int, side: int = 1_400, seed: int = 7) -> bytes:
    """Scanned pages of pure noise: their pictures are as large as a picture can be."""
    source = random.Random(seed)  # noqa: S311 - made-up noise
    images = [
        Image.frombytes("L", (side, side), source.randbytes(side * side)) for _ in range(pages)
    ]
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], quality=95)
    return out.getvalue()


def pages_pdf(*contents: tuple[bytes, bytes]) -> bytes:
    """A4 pages, each from a content stream and the dictionary entries of the stream."""
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(contents)))
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{kids}] /Count {len(contents)} >>".encode(),
    }
    for i, (content, entries) in enumerate(contents):
        page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R >>"
        objects[3 + 2 * i] = page % (4 + 2 * i)
        objects[4 + 2 * i] = stream(content, entries)
    return raw_pdf(objects)


def packed_spaces(side: int) -> bytes:
    """A Flate stream that opens to `side` * `side` bytes."""
    packer = zlib.compressobj(1)
    piece = b" " * (1 << 20)
    parts = [packer.compress(piece) for _ in range(side * side >> 20)]
    parts.append(packer.flush())
    return b"".join(parts)


def grainy_pdf(pages: int, grain: int, side: int = 1_600) -> bytes:
    """Scanned pages of paper with grain: grey values of at most `grain` around light grey."""
    source = random.Random(11)  # noqa: S311 - made-up noise
    images = []
    for _ in range(pages):
        image = Image.frombytes("L", (side, side), source.randbytes(side * side))
        images.append(image.point(lambda v: 200 + (v - 128) * grain // 128))
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], quality=95)
    return out.getvalue()


def empty_password_pdf(data: bytes) -> bytes:
    """Encrypted for changes only: it opens with the empty user password."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(user_password="", owner_password="owner-secret", algorithm="RC4-128")  # noqa: S106
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def picture_of(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data)).convert("L")


def dark(image: Image.Image, x: float, y: float, page: tuple[float, float] = A4) -> bool:
    """Is the picture dark at the point (`x`, `y`) of the page, in points from its lower left?"""
    scale = image.height / page[1]
    return image.getpixel((int(x * scale), int(image.height - y * scale))) < 100


def squares_in(data: bytes) -> int:
    """Which page of `marked_pdf` the picture shows."""
    image = picture_of(data)
    return sum(dark(image, 70 + 60 * i, 720) for i in range(8))
