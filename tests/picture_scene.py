"""The pictures of spec 050, added to the chat "Anna Test" of `attachment_scene` (call
`add_scene` first). Used by the tests and by `serve_fake.py`. Synthetic pictures only."""

from attachment_scene import ANNA_SCENE, link, local
from fakes import FakeFile, FakeTelegram
from picture_files import jpeg, jpeg_metadata, png, png_metadata

from tg_reader.telegram.models import (
    AttachmentFacts,
    MessageInfo,
    PictureFacts,
    PictureSize,
)

PHOTO, PNG_FILE, BIG_JPEG, WEBP, PREVIEW, TIMER, PROTECTED, BROKEN = range(200, 208)


def add_picture(
    fake: FakeTelegram,
    number: int,
    picture: PictureFacts | None,
    *,
    label: str = "[photo]",
    caption: str = "",
    copies: dict[str, bytes] | None = None,
    content: bytes | None = None,
    size: int | None = None,
    protected: bool = False,
    timer: bool = False,
) -> None:
    message = MessageInfo(
        number,
        local(11, number % 60),
        "Anna Test",
        None,
        caption,
        media_label=label,
        link=link(number),
        sender_source=ANNA_SCENE,
    )
    chat = ANNA_SCENE.chat_id
    fake.messages[chat].insert(0, message)
    is_file = picture is not None and picture.kind == "file"
    if size is None and content is not None:
        size = len(content)
    fake.facts[(chat, number)] = AttachmentFacts(
        message, is_file, "p.jpg" if is_file else None, size, protected, timer, picture=picture
    )
    for key, data in (copies or {}).items():
        fake.pictures[(chat, number, key)] = FakeFile(data)
    if content is not None:
        fake.files[(chat, number)] = FakeFile(content)


def photo_facts(copies: dict[str, bytes], sides: dict[str, tuple[int, int]]) -> PictureFacts:
    sizes = tuple(PictureSize(k, *sides[k], len(data)) for k, data in copies.items())
    return PictureFacts("photo", sizes)


def add_photo(fake: FakeTelegram, number: int, width: int = 1280, height: int = 960, **kw) -> None:
    copies = {"m": jpeg(320, 240), "y": jpeg(width, height)}
    facts = photo_facts(copies, {"m": (320, 240), "y": (width, height)})
    add_picture(fake, number, facts, copies=copies, **kw)


def add_pictures(fake: FakeTelegram) -> None:
    add_photo(fake, PHOTO, caption="the receipt")
    add_picture(
        fake,
        PNG_FILE,
        PictureFacts("file"),
        label="[file: chart.png]",
        content=png(40, 24, extra=png_metadata()),
    )
    big = jpeg(4000, 3000, extra=jpeg_metadata())
    add_picture(
        fake,
        BIG_JPEG,
        PictureFacts("file", (PictureSize("m", 320, 240, len(jpeg(320, 240))),)),
        label="[file: big.jpg]",
        content=big,
        copies={"m": jpeg(320, 240)},
    )
    add_picture(fake, WEBP, PictureFacts("other"), label="[file: a.webp]")
    add_picture(fake, PREVIEW, PictureFacts("preview"), label="")
    add_photo(fake, TIMER, timer=True)
    add_photo(fake, PROTECTED, protected=True)
    add_picture(fake, BROKEN, PictureFacts("file"), label="[file: broken.jpg]", content=jpeg()[:30])
