from __future__ import annotations

import re
import zlib
from pathlib import Path
from typing import Any

import pytest

from kxco_blazon import AIImage, pdf, seal
from kxco_blazon.__main__ import main
from kxco_blazon.scene import SceneError, render

INK = "#14181F"


def scene(*elements: Any, **over: Any) -> dict[str, Any]:
    return {"size": [400, 200], "background": "#FFFFFF", "elements": list(elements), **over}


def draw(value: dict[str, Any], base: Path = Path("."), **paper: Any) -> tuple[bytes, list[str]]:
    done = render(value, base=base, paper=pdf.Paper(**paper))
    assert done.pdf is not None
    return done.pdf, done.warnings


def objects(data: bytes) -> dict[int, bytes]:
    """Every object, found the way a reader does: through the table at the end."""
    start = re.search(rb"startxref\n(\d+)\n%%EOF\n$", data)
    assert start
    table = data[int(start[1]) :]
    head = re.match(rb"xref\n0 (\d+)\n0000000000 65535 f \n", table)
    assert head
    out = {}
    for i in range(1, int(head[1])):
        line = table[head.end() + (i - 1) * 20 :][:20]
        body = data[int(line[:10]) :]
        assert body.startswith(b"%d 0 obj\n" % i)
        stream = re.match(rb"\d+ 0 obj\n<<([^\n]*)/Length (\d+)>>\nstream\n", body)
        if stream:
            end = stream.end() + int(stream[2])
            assert body[end:].startswith(b"\nendstream\nendobj\n")
            out[i] = stream[1] + b"|" + body[stream.end() : end]
        else:
            out[i] = body[: body.index(b"\nendobj\n")]
    return out


def content(data: bytes) -> str:
    found = objects(data)
    number = re.search(rb"/Contents (\d+) 0 R", found[3])
    assert number
    return zlib.decompress(found[int(number[1])].split(b"|", 1)[1]).decode("ascii")


def test_page_size_and_bleed() -> None:
    plain, _ = draw(scene())
    assert b"/MediaBox[0 0 300 150]/TrimBox[0 0 300 150]" in objects(plain)[3]
    cut, _ = draw(scene(), width=pdf.length("100mm"), bleed=pdf.length("3mm"))
    boxes = re.search(rb"MediaBox\[0 0 (\S+) (\S+)\]/TrimBox\[(\S+) (\S+) (\S+) (\S+)\]", objects(cut)[3])
    assert boxes
    w, h, *trim = (float(v) * 25.4 / 72 for v in boxes.groups())
    assert (w, h) == pytest.approx((106, 56), abs=1e-3)
    assert trim == pytest.approx([3, 3, 103, 53], abs=1e-3)


def test_letters_and_shapes_are_outlines() -> None:
    page, _ = draw(
        scene(
            {"type": "text", "text": "Sharp", "box": [10, 10, 300, 60], "size": 30, "color": INK},
            {"type": "circle", "center": [200, 120], "radius": 30, "color": "#FF000080"},
            {"type": "line", "points": [[10, 150], [390, 150]], "width": 3, "color": INK},
            {"type": "qr", "text": "https://example.com", "box": [300, 20, 90, 90]},
        )
    )
    drawn = content(page)
    assert b"/Image" not in page and " Do" not in drawn
    assert drawn.count(" c\n") > 50
    assert "/A128 gs" in drawn and "/ca 0.502" in page.decode("latin-1")
    assert "3 w\n1 J 1 j\n10 150 m\n390 150 l\nS" in drawn
    assert drawn.count("q\n") == drawn.count("Q\n")


def test_photographs_keep_their_detail(tmp_path: Path) -> None:
    AIImage.gradient(900, 600, (200, 40, 40), (40, 80, 220)).save(tmp_path / "photo.jpg")
    AIImage.new(50, 40, (1, 2, 3, 128)).save(tmp_path / "logo.png")
    page, _ = draw(
        scene(
            {"type": "image", "path": "photo.jpg", "box": [0, 0, 200, 200], "fit": "cover"},
            {"type": "image", "path": "logo.png", "box": [250, 50, 100, 80]},
        ),
        tmp_path,
    )
    images = [o for o in objects(page).values() if b"/Subtype/Image" in o]
    photo, mask, logo = images
    assert b"/Width 900/Height 600" in photo and b"/DCTDecode" in photo
    assert photo.split(b"|", 1)[1].startswith(b"\xff\xd8\xff")
    assert zlib.decompress(mask.split(b"|", 1)[1]) == bytes([128]) * 2000
    rows = zlib.decompress(logo.split(b"|", 1)[1])
    assert rows[:151] == b"\2" + b"\1\2\3" * 50 and rows[151:] == (b"\2" + bytes(150)) * 39
    assert b"/SMask" in logo
    # Printed 50 mm wide, 900 pixels would be more than anyone can see.
    small, _ = draw(
        scene({"type": "image", "path": "photo.jpg", "box": [0, 0, 300, 200]}),
        tmp_path,
        width=pdf.length("40mm"),
    )
    assert b"/Width 473/" in small


def test_every_kind_of_element_has_a_place_in_a_pdf() -> None:
    figures = {"box": [5, 5, 390, 190], "size": 12, "ink": INK}
    for part in (
        {"type": "pills", "items": ["a", "b"], "at": [5, 5], "size": 14, "fill": INK, "color": "#FFFFFF"},
        {"type": "star", "center": [90, 90], "radius": 50, "color": INK},
        {"type": "rect", "box": [5, 5, 90, 90], "color": INK, "to": "#FFFFFF00"},
        {"type": "rect", "box": [5, 5, 90, 90], "color": INK, "blur": 4},
        {"type": "rect", "box": [5, 5, 90, 90], "color": "#FFFFFF00", "stroke": INK},
        {"type": "bars", "labels": ["a", "b"], "values": [1, 2], "color": "#2E5C8A", **figures},
        {"type": "table", "columns": ["a"], "rows": [["b"]], **figures},
    ):
        assert len(content(draw(scene(part))[0])) > len(content(draw(scene())[0])), part


def test_the_same_scene_gives_the_same_file() -> None:
    value = scene(background={"from": "#102030", "to": "#405060", "angle": 30})
    assert draw(value)[0] == draw(value)[0]


def test_stopping_at_the_edge_is_reported() -> None:
    def bar(x: float, w: float) -> dict[str, Any]:
        return {"type": "rect", "box": [x, 50, w, 20], "color": INK}

    bleed = pdf.length("3mm")
    assert draw(scene(bar(0, 400)))[1] == []
    (warning,) = draw(scene(bar(0, 400)), bleed=bleed)[1]
    assert "left and right edge; carry it 12 px further" in warning
    assert draw(scene(bar(-12, 424)), bleed=bleed)[1] == []
    assert draw(scene(bar(20, 360)), bleed=bleed)[1] == []


@pytest.mark.parametrize(
    "paper", [{"width": 1.0}, {"width": 2e4}, {"width": float("nan")}, {"bleed": -1.0}, {"bleed": 100.0}]
)
def test_impossible_paper_is_refused(paper: Any) -> None:
    with pytest.raises(SceneError):
        draw(scene(), **paper)


@pytest.mark.parametrize("text", ["", "210", "-3mm", "nanmm", "1e9mm", "210 m", "٣mm\n/x"])
def test_bad_lengths_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        pdf.length(text)


def test_a_pdf_can_be_sealed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import json

    key, source, out = tmp_path / "key", tmp_path / "a.json", tmp_path / "a.pdf"
    seal.Key.generate().save(key)
    source.write_text(json.dumps(scene()), encoding="utf-8")
    assert main([str(source), str(out), "--width", "21cm", "--bleed", "3mm", "--seal", str(key)]) == 0
    assert out.read_bytes().startswith(b"%PDF-1.7")
    signer = ["--signer", str(key / "public-key.hex")]
    assert main(["verify", str(out), *signer]) == 0
    out.write_bytes(out.read_bytes() + b"\n")
    assert main(["verify", str(out), *signer]) == 1
    assert "CHANGED" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([str(source), str(tmp_path / "a.png"), "--width", "21cm"])


def updated(data: bytes, text: str) -> bytes:
    """``data`` with other drawing instructions added as an incremental update."""
    found = objects(data)
    number = next(int(m[1]) for v in found.values() if (m := re.search(rb"/Contents (\d+) 0 R", v)))
    words = {"type": "text", "text": text, "box": [20, 50, 360, 100], "size": 60, "color": INK}
    other = draw(scene(words))[0]
    body = zlib.compress(content(other).encode("latin-1"))
    old = re.search(rb"trailer\n<<(.*?)>>\nstartxref\n(\d+)\n%%EOF\n$", data, re.S)
    assert old
    new = b"%d 0 obj\n<</Filter/FlateDecode/Length %d>>\nstream\n" % (number, len(body))
    new += body + b"\nendstream\nendobj\n"
    table = b"xref\n%d 1\n%010d 00000 n \n" % (number, len(data))
    tail = b"trailer\n<<%s/Prev %s>>\nstartxref\n%d\n%%%%EOF\n"
    return data + new + table + tail % (old[1], old[2], len(data) + len(new))


def test_a_changed_pdf_never_passes() -> None:
    key = seal.Key.generate()
    words = {"type": "text", "text": "Alice", "box": [20, 50, 360, 100], "size": 60, "color": INK}
    data = draw(scene(words))[0]
    made = seal.seal(data, key)
    found = seal.verify(data, made)
    assert found.status == "genuine" and "pixels" not in found.payload["image"]
    page = render(scene(words)).image
    changed = {
        "incremental update": updated(data, "Mallory"),
        "an update that changes nothing": updated(data, "Alice"),
        "a second end": data + b"%%EOF\n",
        "a line at the end": data + b"\n",
        "another PDF at the end": data + draw(scene())[0],
        "something in front": b"\n" + data,
        "the end cut off": data[:-1],
        "a later version": data.replace(b"%PDF-1.7", b"%PDF-1.4", 1),
        "drawn again": draw(scene({**words, "text": "Mallory"}))[0],
        "a picture of it": page.to_bytes(),
    }
    for how, other in changed.items():
        assert seal.verify(other, made).status == "changed", how
    for at in range(0, len(data), max(1, len(data) // 400)):
        flipped = data[:at] + bytes([data[at] ^ 1]) + data[at + 1 :]
        assert seal.verify(flipped, made).status == "changed", at
    # Nor does a PDF pass for a picture.
    assert seal.verify(data, seal.seal(page.to_bytes(), key)).status == "changed"


def test_a_pdf_cannot_hide_in_a_copy_of_a_picture() -> None:
    """Named .pdf, such a file opens as the PDF and not as the picture."""
    key = seal.Key.generate()
    picture = render(scene()).image
    made = seal.seal(picture.to_bytes(), key)
    inside = draw(scene({"type": "rect", "box": [0, 0, 9, 9], "color": INK}))[0].decode("latin-1")
    copy = picture.to_bytes(metadata={"Comment": inside.replace("\0", " ")})
    assert b"%PDF-" in copy[:1024]
    assert seal.verify(copy, made).status == "changed"
    assert seal.verify(picture.to_bytes(metadata={"Comment": "x"}), made).status == "resaved"
