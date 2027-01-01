"""A copy only counts as the sealed picture if every viewer would show it that way.

Each tampered file here shows the sealed pixels to our own decoder.
"""

from __future__ import annotations

import io
import json
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kxco_blazon import AIImage, seal
from kxco_blazon.__main__ import main
from kxco_blazon.scene import render

KEY = seal.Key.generate()
W, H = 120, 80
PICTURE = AIImage.gradient(W, H, (10, 20, 30), (200, 180, 90))
OTHER = AIImage.gradient(W, H, (250, 0, 0), (0, 0, 250))
PNG, JPEG, WEBP = (PICTURE.to_bytes(f) for f in ("png", "jpeg", "webp"))  # type: ignore[arg-type]
#: EXIF data that turns the picture upside down.
EXIF = b"MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0\x03\0\0\0\0\0\0"
XMP = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"/>'


def check(data: bytes, original: bytes) -> seal.Verdict:
    return seal.verify(data, seal.seal(original, KEY), trusted=[KEY.fingerprint])


# Building files

Chunk = tuple[bytes, bytes]


def chunks(data: bytes) -> Iterator[Chunk]:
    at = 8
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at : at + 8])
        yield kind, data[at + 8 : at + 8 + size]
        at += 12 + size


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(parts: list[Chunk]) -> bytes:
    return seal.PNG + b"".join(chunk(*p) for p in parts)


def added(data: bytes, *new: Chunk, before: bytes = b"IDAT") -> bytes:
    parts = list(chunks(data))
    at = [kind for kind, _ in parts].index(before)
    return png(parts[:at] + list(new) + parts[at:])


def pixels(data: bytes) -> bytes:
    return b"".join(body for kind, body in chunks(data) if kind == b"IDAT")


def split_png(*between: Chunk) -> bytes:
    """The picture with its image data in two parts, and something between them."""
    raw, head = pixels(PNG), next(chunks(PNG))
    return png([head, (b"IDAT", raw[:99]), *between, (b"IDAT", raw[99:]), (b"IEND", b"")])


def block(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("<I", len(body)) + body + b"\0" * (len(body) & 1)


def webp(*blocks: bytes) -> bytes:
    body = b"WEBP" + b"".join(blocks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def long_form(flags: int) -> bytes:
    size = struct.pack("<I", W - 1)[:3] + struct.pack("<I", H - 1)[:3]
    return block(b"VP8X", bytes([flags, 0, 0, 0]) + size)


def frame(image: bytes) -> bytes:
    return block(b"ANMF", b"\0" * 6 + long_form(0)[12:18] + b"\x0a\0\0\0" + image)


def segment(kind: int, body: bytes) -> bytes:
    return bytes([0xFF, kind]) + struct.pack(">H", len(body) + 2) + body


def jpeg_with(new: bytes, data: bytes = JPEG) -> bytes:
    return data[:20] + new + data[20:]


# The attack from the review of pull request 4


def words(text: str) -> bytes:
    box = {"type": "text", "text": text, "box": [50, 100, 800, 300], "size": 90, "color": "#101820"}
    return render({"size": [900, 500], "background": "#FFFFFF", "elements": [box]}).image.to_bytes()


def test_an_animation_cannot_hide_behind_the_sealed_picture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real = words("Awarded to Alice")
    sealed = seal.wrap(real, seal.seal(real, KEY))
    control = struct.pack(">IIIIIHHBB", 0, 900, 500, 0, 0, 1, 1, 0, 0)
    out = added(sealed, (b"acTL", struct.pack(">II", 1, 0)))
    film = struct.pack(">I", 1) + pixels(words("Awarded to Mallory"))
    parts = list(chunks(out))
    out = png([*parts[:-1], (b"fcTL", control), (b"fdAT", film), parts[-1]])
    # Our decoder still sees the sealed picture, which is the whole problem.
    np.testing.assert_array_equal(
        AIImage.from_bytes(out).to_numpy(), AIImage.from_bytes(real).to_numpy()
    )
    found = seal.verify(out, trusted=[KEY.fingerprint])
    assert found.status == "changed" and not found.ok

    KEY.save(tmp_path / "k")
    signer = ["--signer", str(tmp_path / "k")]
    (tmp_path / "a.png").write_bytes(out)
    assert main(["verify", str(tmp_path / "a.png"), *signer]) == 1
    shown = capsys.readouterr().out
    assert "CHANGED" in shown and "GENUINE" not in shown
    (tmp_path / "b.png").write_bytes(sealed)
    assert main(["verify", str(tmp_path / "b.png"), *signer]) == 0


# The same for everything else that can change what is shown

PNG_TRICKS = {
    "after the end": PNG + b"more",
    "a second picture after the end": PNG + OTHER.to_bytes(),
    "gAMA": added(PNG, (b"gAMA", struct.pack(">I", 150000))),
    "sRGB": added(PNG, (b"sRGB", b"\0")),
    "cHRM": added(
        PNG, (b"cHRM", struct.pack(">8I", 31270, 32900, 15000, 6000, 30000, 60000, 64000, 33000))
    ),
    "iCCP": added(PNG, (b"iCCP", b"x\0\0" + zlib.compress(b"profile"))),
    "cICP": added(PNG, (b"cICP", bytes([9, 16, 0, 1]))),
    "late tRNS": added(PNG, (b"tRNS", bytes(6)), before=b"IEND"),
    "pHYs": added(PNG, (b"pHYs", struct.pack(">IIB", 1000, 4000, 1))),
    "bKGD": added(PNG, (b"bKGD", bytes(6))),
    "iDOT": added(PNG, (b"iDOT", bytes(28))),
    "a chunk nobody knows": added(PNG, (b"abCd", b"hi")),
    "XMP": added(PNG, (b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0" + XMP)),
    "EXIF as text": added(PNG, (b"tEXt", b"Raw profile type exif\0\nexif\n 1\n00")),
    "a faulty checksum": PNG[:-4] + b"\0\0\0\0",
}
WEBP_TRICKS = {
    "animation": webp(
        long_form(2),
        block(b"ANIM", b"\0" * 4 + b"\1\0"),
        frame(WEBP[12:]),
        frame(OTHER.to_bytes("webp")[12:]),
    ),
    "ICC": webp(long_form(0x20), block(b"ICCP", b"profile"), WEBP[12:]),
    "XMP": webp(long_form(4), WEBP[12:], block(b"XMP ", XMP)),
    "after the end": WEBP + b"more",
    "a second picture": webp(WEBP[12:], OTHER.to_bytes("webp")[12:]),
    "an unknown block": webp(WEBP[12:], block(b"junk", b"hi")),
}
JPEG_TRICKS = {
    "ICC": jpeg_with(segment(0xE2, b"ICC_PROFILE\0\1\1profile")),
    "XMP": jpeg_with(segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + XMP)),
    "Adobe colours": jpeg_with(segment(0xEE, b"Adobe\0\x64\0\0\0\0\0")),
    "after the end": JPEG + b"more",
    "a second picture after the end": JPEG + OTHER.to_bytes("jpeg"),
    "stretched": JPEG[:14] + struct.pack(">HH", 100, 400) + JPEG[18:],
    "no colour marker": JPEG[:2] + JPEG[20:],
    "the picture sent twice": JPEG[:-2] + JPEG[JPEG.index(b"\xff\xda") :],
}
TRICKS = [
    pytest.param(data, original, id=f"{name}-{trick}")
    for name, original, tricks in (
        ("png", PNG, PNG_TRICKS),
        ("webp", WEBP, WEBP_TRICKS),
        ("jpeg", JPEG, JPEG_TRICKS),
    )
    for trick, data in tricks.items()
]


@pytest.mark.parametrize(("data", "original"), TRICKS)
def test_extras_are_refused(data: bytes, original: bytes) -> None:
    np.testing.assert_array_equal(
        AIImage.from_bytes(data).to_numpy(), AIImage.from_bytes(original).to_numpy()
    )
    assert check(data, original).status == "changed"


@pytest.mark.parametrize("data", [pytest.param(p.values[0], id=p.id) for p in TRICKS])
def test_a_sealed_file_stays_genuine_whatever_it_holds(data: bytes) -> None:
    assert check(data, data).status == "genuine"


@pytest.mark.parametrize(
    "turned",
    [
        added(PNG, (b"eXIf", EXIF)),
        webp(long_form(8), WEBP[12:], block(b"EXIF", EXIF)),
        jpeg_with(segment(0xE1, b"Exif\0\0" + EXIF)),
    ],
    ids=["png", "webp", "jpeg"],
)
def test_rotation_by_exif_is_refused(turned: bytes) -> None:
    """Programs disagree on whether to turn it, so there is no one way it looks."""
    seen = AIImage.from_bytes(turned)
    upright = AIImage.from_bytes(turned, auto_orient=False).to_numpy()
    np.testing.assert_array_equal(seen.to_numpy(), upright[::-1, ::-1])
    assert check(turned, seen.to_bytes()).status == "changed"
    assert check(seen.to_bytes(), turned).status == "changed"


def test_a_colour_profile_cannot_be_taken_away() -> None:
    sealed = added(PNG, (b"gAMA", struct.pack(">I", 150000)))
    assert check(sealed, sealed).status == "genuine"
    assert check(PNG, sealed).status == "changed"


def test_a_seal_cannot_cut_the_picture_short() -> None:
    """Browsers stop drawing at a chunk between two IDATs."""
    whole = split_png()
    made = seal.seal(whole, KEY)
    assert seal.verify(seal.wrap(whole, made)).status == "genuine"
    moved = split_png((seal.CHUNK, json.dumps(made).encode()))
    assert seal.unwrap(moved)[0] == whole
    assert seal.verify(moved).status == "changed"


def test_hidden_transparency_in_webp_is_seen() -> None:
    """Browsers show transparency that the file itself denies having."""
    arr = np.dstack([PICTURE.to_numpy(), np.full((H, W), 255, np.uint8)])
    arr[20:60, 20:100, 3] = 0
    data = AIImage.from_numpy(arr).to_bytes("webp")
    assert data[12:16] == b"VP8L" and data[24] & 0x10
    denied = data[:24] + bytes([data[24] & ~0x10]) + data[25:]
    assert AIImage.from_bytes(denied).channels == 3
    assert check(denied, PNG).status == "changed"


def test_transparency_by_colour_is_part_of_the_picture() -> None:
    from PIL import Image

    flat = AIImage.new(W, H, (9, 9, 9)).to_bytes()
    assert check(added(flat, (b"tRNS", bytes([0, 9] * 3))), flat).status == "changed"
    # Saved with a palette, and seen the same.
    arr = np.full((H, W, 4), 255, np.uint8)
    arr[:, 60:] = (9, 8, 7, 0)
    sealed = AIImage.from_numpy(arr).to_bytes()
    small = Image.new("P", (W, H), 0)
    small.putpalette([255, 255, 255, 9, 8, 7])
    small.paste(1, (60, 0, W, H))
    out = io.BytesIO()
    small.save(out, "PNG", transparency=bytes([255, 0]))
    assert check(out.getvalue(), sealed).status == "resaved"
    # More transparency values than colours: some programs ignore them all.
    parts = [(k, b + bytes(300) if k == b"tRNS" else b) for k, b in chunks(out.getvalue())]
    assert check(png(parts), sealed).status == "changed"


def test_sixteen_bits_are_refused() -> None:
    deep = PICTURE.to_numpy().astype(">u2") * 257
    raw = b"".join(b"\0" + row.tobytes() for row in deep)
    head = struct.pack(">IIBBBBB", W, H, 16, 2, 0, 0, 0)
    data = png([(b"IHDR", head), (b"IDAT", zlib.compress(raw)), (b"IEND", b"")])
    np.testing.assert_array_equal(AIImage.from_bytes(data).to_numpy(), PICTURE.to_numpy())
    assert check(data, PNG).status == "changed"


def test_plain_copies_still_pass() -> None:
    from PIL import Image

    def saved(image: Any, fmt: str, **kw: Any) -> bytes:
        out = io.BytesIO()
        image.save(out, fmt, **kw)
        return out.getvalue()

    alpha = np.dstack([PICTURE.to_numpy(), np.full((H, W), 255, np.uint8)])
    alpha[:9, :, 3] = 77
    for image in (PICTURE, AIImage.from_numpy(alpha)):
        for fmt in ("png", "webp"):
            sealed = image.to_bytes(fmt)  # type: ignore[arg-type]
            inside = Image.open(io.BytesIO(sealed))
            for copy in (
                saved(inside, "PNG", optimize=True),
                saved(inside, "PNG", compress_level=0),
                saved(inside, "WEBP", lossless=True, exact=True),
                image.to_bytes("png", metadata={"Comment": "a copy"}),
            ):
                assert check(copy, sealed).status == "resaved"
    # A JPEG cannot be drawn again without loss, but its notes can change.
    assert check(jpeg_with(segment(0xFE, b"hi")), JPEG).status == "resaved"
    assert check(AIImage.from_bytes(JPEG).to_bytes(), JPEG).status == "resaved"


@pytest.mark.parametrize("data", [PNG, WEBP, JPEG], ids=["png", "webp", "jpeg"])
def test_broken_files_are_never_plain(data: bytes) -> None:
    assert seal._plain(data)
    for cut in range(12, len(data), max(1, len(data) // 300)):
        assert not seal._plain(data[:cut]), cut
