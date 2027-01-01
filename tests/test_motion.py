from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import test_connector
from PIL import Image

from kxco_blazon import AIImage, _core, motion, seal, template
from kxco_blazon.__main__ import main
from kxco_blazon.connector import Connector
from kxco_blazon.scene import SceneError, render

TITLE = {"type": "text", "text": "Hi", "box": [10, 10, 180, 40], "size": 24, "color": "#14181F"}


def block(**over: Any) -> dict[str, Any]:
    return {"type": "rect", "box": [50, 60, 40, 30], "color": "#C03020", **over}


def scene(*elements: Any, **over: Any) -> dict[str, Any]:
    return {"size": [200, 120], "background": "#FFFFFF", "elements": [TITLE, *elements], **over}


def film(value: dict[str, Any]) -> tuple[bytes, list[str]]:
    done = render(value, animate=True)
    assert done.gif is not None
    return done.gif, done.warnings


def frames(data: bytes) -> list[tuple[int, Any]]:
    """Each frame as its start, in milliseconds, and its pixels."""
    out, at = [], 0
    with Image.open(io.BytesIO(data)) as im:
        for i in range(getattr(im, "n_frames", 1)):
            im.seek(i)
            out.append((at, np.asarray(im.convert("RGB")).astype(int)))
            at += im.info["duration"]
    return [*out, (at, None)]


def test_parts_arrive_when_told_and_settle() -> None:
    value = scene(block(enter={"at": 1, "take": 0.5, "from": "left"}), animation={"seconds": 3})
    data, warnings = film(value)
    assert warnings == []
    *shown, (end, _) = frames(data)
    assert end == 3000 and len(shown) == 11
    still = render(value).image.to_numpy().astype(int)
    assert (shown[-1][1] == still).all()

    def left_edge(pixels: Any) -> int | None:
        # Red, however faint.
        found = np.flatnonzero((pixels[60:90, :, 0] - pixels[60:90, :, 2] > 20).any(0))
        return int(found[0]) if found.size else None

    edges = [(at, left_edge(p)) for at, p in shown]
    assert all(e is None for at, e in edges if at <= 1000)
    seen = [e for _, e in edges if e is not None]
    assert seen[0] < 50 and seen == sorted(seen) and seen[-1] == 50
    assert edges[-1][0] == 1500


def test_a_picture_without_movement_is_one_frame() -> None:
    data, warnings = film(scene(block()))
    assert "nothing moves" in warnings[0]
    *shown, (end, _) = frames(data)
    assert len(shown) == 1 and end == 2500


def test_drawing_order_is_kept() -> None:
    under = block(color="#2060C0", enter={"at": 0.5})
    data, _ = film(scene(under, block(box=[60, 60, 40, 30])))
    last = frames(data)[-2][1]
    assert tuple(last[70, 70]) == (0xC0, 0x30, 0x20) and tuple(last[70, 55]) == (0x20, 0x60, 0xC0)


def test_an_empty_first_frame_is_reported() -> None:
    value = scene()
    value["elements"] = [{**TITLE, "enter": {}}]
    assert any("first frame has no text" in w for w in film(value)[1])
    # It makes no difference to a still picture.
    assert render(value).warnings == []


def test_loops_unless_told_not_to() -> None:
    assert b"NETSCAPE2.0" in film(scene(block(enter={})))[0]
    assert b"NETSCAPE2.0" not in film(scene(block(enter={}), animation={"loop": False}))[0]


@pytest.mark.parametrize(
    "enter",
    [1, [], {"at": -1}, {"at": 31}, {"at": float("nan")}, {"at": True}, {"take": 0}, {"from": "up"}]
    + [{"from": []}, {"delay": 1}],
)
def test_wrong_entrances_are_refused_even_in_a_still(enter: Any) -> None:
    with pytest.raises(SceneError, match=r"elements\[1\]"):
        render(scene(block(enter=enter)))


@pytest.mark.parametrize("plan", [3, {"seconds": 0}, {"seconds": 1e9}, {"loop": 1}, {"fps": 60}])
def test_wrong_plans_are_refused(plan: Any) -> None:
    with pytest.raises(SceneError):
        render(scene(animation=plan))


def test_cost_is_limited() -> None:
    late = scene(block(enter={"at": 5}), animation={"seconds": 4})
    with pytest.raises(SceneError, match="arrives after 5.5 seconds"):
        render(late, animate=True)
    with pytest.raises(SceneError, match="goes up to"):
        render(scene(block(enter={}), size=[4000, 2000]), animate=True)
    many = [block(enter={"at": 0.1 * i}) for i in range(motion.MAX_MOVING + 1)]
    with pytest.raises(SceneError, match="can move"):
        render(scene(*many), animate=True)
    long = [block(enter={"at": i, "take": 1}) for i in range(29)]
    with pytest.raises(SceneError, match="too much movement"):
        render(scene(*long, size=[2000, 2000]), animate=True)


def test_exact_colours_survive_a_busy_picture() -> None:
    rng = np.random.default_rng(3)
    noise = rng.integers(0, 256, (128, 256, 3), np.uint8)
    noise[:40, :60] = (224, 160, 48)
    image = AIImage.from_numpy(noise)
    movie = _core.Movie([image._core])
    movie.add(image._core, 10)
    (_, shown), _ = frames(movie.finish())
    assert (shown[:40, :60] == (224, 160, 48)).all()
    assert np.abs(shown - noise.astype(int)).mean() < 20


def test_the_writer_checks_its_frames() -> None:
    with pytest.raises(ValueError):
        _core.Movie([])
    movie = _core.Movie([AIImage.new(9, 9)._core])
    with pytest.raises(ValueError, match="same size"):
        movie.add(AIImage.new(9, 8)._core, 1)
    movie.add(AIImage.new(9, 9)._core, 1)
    movie.finish()
    with pytest.raises(ValueError, match="finished"):
        movie.add(AIImage.new(9, 9)._core, 1)


def test_mirrored_parts_come_from_the_other_side() -> None:
    value = scene(block(enter={"from": "left"}), versions={"ar": {"mirror": True}})
    turned = template.versions(value)["ar"]["elements"][1]
    assert turned["enter"] == {"from": "right"}


def test_gif_from_the_command_line_and_the_connector(tmp_path: Path) -> None:
    key, source, out = tmp_path / "key", tmp_path / "a.json", tmp_path / "a.gif"
    seal.Key.generate().save(key)
    source.write_text(json.dumps(scene(block(enter={}))), encoding="utf-8")
    assert main([str(source), str(out), "--seal", str(key)]) == 0
    assert out.read_bytes().startswith(b"GIF89a")
    signer = ["--signer", str(key / "public-key.hex")]
    assert main(["verify", str(out), *signer]) == 0
    out.write_bytes(out.read_bytes() + b"\0")
    assert main(["verify", str(out), *signer]) == 1
    Connector(tmp_path).draw("b", scene(block(enter={})), format="gif")
    assert (tmp_path / "b.gif").read_bytes().startswith(b"GIF89a")


def extra_frame(data: bytes, picture: Any) -> bytes:
    """``data`` with another picture as its last frame, colours and all."""
    out = io.BytesIO()
    picture.save(out, "GIF")
    one = out.getvalue()
    bits = one[10] & 7
    colours = one[13 : 13 + (6 << bits)]
    at = 13 + len(colours)
    while one[at] == 0x21:  # extensions
        at += 2
        while one[at]:
            at += 1 + one[at]
        at += 1
    assert one[at] == 0x2C and data[-1:] == one[-1:] == b"\x3b"
    place = one[at : at + 9] + bytes([0x80 | bits])
    return data[:-1] + place + colours + one[at + 10 :]


def test_a_changed_gif_never_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key = seal.Key.generate()
    key.save(tmp_path / "key")
    link = Connector(tmp_path, key=key)
    value = scene(block(enter={"at": 0.2, "take": 0.3}), animation={"seconds": 1})
    link.draw("a", value, format="gif")
    path = tmp_path / "a.gif"
    data, made = path.read_bytes(), json.loads((tmp_path / "a.gif.seal.json").read_bytes())
    red = Image.new("RGB", (200, 120), (255, 0, 0))
    added = extra_frame(data, red)
    with Image.open(io.BytesIO(added)) as im:
        im.seek(getattr(im, "n_frames", 1) - 1)
        assert im.convert("RGB").getpixel((100, 60)) == (255, 0, 0)
    first = io.BytesIO()
    red.save(first, "GIF")
    with Image.open(io.BytesIO(data)) as im:
        again = io.BytesIO()
        im.save(again, "GIF", save_all=True)
    delay = data.index(b"\x21\xf9\x04") + 4
    changed = {
        "another last frame": added,
        "another film": film(scene(block(color="#0000FF", enter={})))[0],
        "one still": first.getvalue(),
        "a comment": data[:-1] + b"\x21\xfe\x02hi\0\x3b",
        "another speed": data[:delay] + b"\xff\xff" + data[delay + 2 :],
        "other colours": data[:13] + bytes(30) + data[43:],
        "after the end": data + b"more",
        "another film after the end": data + first.getvalue(),
        "the end cut off": data[:-1],
        "saved again": again.getvalue(),
        "the still picture": render(value).image.to_bytes(),
    }
    assert test_connector.verdict(tmp_path, "a.gif", data, made, key) == "genuine"
    signer = ["--signer", str(tmp_path / "key")]
    assert main(["verify", str(path), *signer]) == 0
    for how, other in changed.items():
        assert other != data, how
        assert test_connector.verdict(tmp_path, "a.gif", other, made, key) == "changed", how
        capsys.readouterr()
        assert main(["verify", str(path), *signer]) == 1, how
        assert "GENUINE" not in capsys.readouterr().out, how
    for at in range(0, len(data), max(1, len(data) // 400)):
        flipped = data[:at] + bytes([data[at] ^ 1]) + data[at + 1 :]
        assert seal.verify(flipped, made).status == "changed", at


def test_a_gif_never_passes_for_a_picture() -> None:
    key = seal.Key.generate()
    still = render(scene())
    made = seal.seal(still.image.to_bytes(), key)
    assert "pixels" in seal.verify(still.image.to_bytes(), made).payload["image"]
    assert seal.verify(film(scene(block(enter={})))[0], made).status == "changed"
    out = io.BytesIO()
    Image.open(io.BytesIO(still.image.to_bytes())).save(out, "GIF")
    assert seal.verify(out.getvalue(), made).status == "changed"
