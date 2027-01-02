from __future__ import annotations

import io
import json
import math
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kxco_blazon import AIImage, _icons, _path
from kxco_blazon.__main__ import main
from kxco_blazon.connector import Connector
from kxco_blazon.pdf import Paper
from kxco_blazon.scene import SceneError, render

Box = tuple[int, int, int, int]


def scene(**el: Any) -> dict[str, Any]:
    base = {"box": [50, 50, 200, 200], "color": "#FFFFFF"}
    return {"size": [300, 300], "background": "#000000", "elements": [{**base, **el}]}


def ink(image: AIImage) -> Box:
    ys, xs = np.nonzero(image.to_numpy()[..., 0] > 127)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def test_every_icon_can_be_read() -> None:
    for name, icon in _icons._all().items():
        for style in _icons.STYLES:
            x, y, w, h = _path.bounds(_path.parse(icon[style]))
            assert -12 <= x and -12 <= y and x + w <= 268 and y + h <= 268, (name, style)


def test_an_icon_draws_in_its_box() -> None:
    for style in _icons.STYLES:
        out = render(scene(type="icon", name="heart", style=style), paper=Paper())
        left, top, right, bottom = ink(out.image)
        assert out.warnings == [] and 50 <= left < 70 and 50 <= top < 90
        assert 230 < right <= 250 and 220 < bottom <= 250
        assert out.pdf
    filled = render(scene(type="icon", name="heart")).image.to_numpy()
    assert filled[150, 150, 0] == 255
    hollow = render(scene(type="icon", name="heart", style="regular")).image.to_numpy()
    assert hollow[150, 150, 0] == 0


def test_no_company_logos() -> None:
    assert not [n for n in _icons._all() if "logo" in n]


def test_search() -> None:
    assert _icons.search("coffee")[0] == "coffee"
    assert _icons.search("Calendars")[0] == "calendar"
    assert "truck" in _icons.search("delivery")
    assert _icons.search("") == _icons.search("xyzzy") == []
    out = io.StringIO()
    with redirect_stdout(out):
        assert main(["icons", "shopping", "cart"]) == 0
    assert out.getvalue().startswith("shopping-cart\n")


def test_the_connector_finds_icons(tmp_path: Path) -> None:
    ask = {"name": "icons", "arguments": {"about": "coffee"}}
    said = Connector(tmp_path).answer({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": ask})
    assert said["result"]["content"][0]["text"].startswith("coffee\n")
    assert json.dumps(said)


def test_a_wrong_name_gets_suggestions() -> None:
    with pytest.raises(SceneError, match="no icon 'java'; close to it: coffee"):
        render(scene(type="icon", name="java"))


@pytest.mark.parametrize(
    ("d", "box"),
    [
        ("M0 0H10V10H0Z", (50, 50, 250, 250)),
        ("m0,0 10,0 0,10 -10,0z", (50, 50, 250, 250)),
        ("M0 0L20 0 20 10 0 10", (50, 100, 250, 200)),
        ("M0 5a5 5 0 1 0 10 0a5 5 0 1 0-10 0z", (50, 50, 250, 250)),
        ("M0 5a5 5 0 1010 0 5 5 0 10-10 0", (50, 50, 250, 250)),
        ("M0 0h10v10h-10zM1e1 1e1", (50, 50, 250, 250)),
    ],
)
def test_path_data(d: str, box: Box) -> None:
    out = render(scene(type="path", d=d), paper=Paper())
    assert all(abs(a - b) <= 1 for a, b in zip(ink(out.image), box)), ink(out.image)


def test_curves_match_their_formulas() -> None:
    (_, (start,)), *curves = _path.parse("M10 0A10 10 0 0 1 0 10A10 10 0 0 1 -10 0")
    for _, (a, b, c) in curves:
        for t in (0.25, 0.5, 0.75):
            p = [
                (1 - t) ** 3 * s + 3 * (1 - t) ** 2 * t * u + 3 * (1 - t) * t * t * v + t**3 * w
                for s, u, v, w in zip(start, a, b, c)
            ]
            assert math.hypot(*p) == pytest.approx(10, abs=0.01)
        start = c
    smooth = _path.parse("M0 0C0 1 1 2 2 2S4 3 4 4")
    assert smooth == _path.parse("M0 0C0 1 1 2 2 2C3 2 4 3 4 4")
    assert _path.parse("M0 0Q1 1 2 0T4 0") == _path.parse("M0 0Q1 1 2 0Q3 -1 4 0")


def test_drawing_goes_on_from_the_start_after_a_close() -> None:
    steps = _path.parse("M5 5h2v2zh3v3z")
    assert [op for op, _ in steps] == ["m", "l", "l", "h", "m", "l", "l", "h"]
    assert steps[4] == ("m", ((5, 5),)) and steps[5] == ("l", ((8, 5),))


def test_view_places_the_drawing() -> None:
    out = render(scene(type="path", d="M0 0H10V10H0Z", view=[0, 0, 20, 20]))
    assert ink(out.image) == (50, 50, 150, 150)


def test_gradient_and_blur() -> None:
    fade = scene(type="icon", name="square", to="#FF0000")
    arr = render(fade, paper=Paper()).image.to_numpy()
    assert arr[85, 150, 1] > 150 > 60 > arr[215, 150, 1]
    assert render(scene(type="icon", name="square", blur=8), paper=Paper()).warnings == []


@pytest.mark.parametrize(
    "d",
    ["", "L1 1", "M0 0", "M0 0L1", "M0 0X1 1", "M0 0L1 1,,foo", "M0 0L1e99 0", "M0 0L9999999 0"]
    + ["M0 0zz 5 5", "M0 0A1 1 0 2 0 5 5", "M1 1L1 1", "M0 0L" + "1 1 " * 60_000],
)
def test_bad_path_data_is_an_error(d: str) -> None:
    with pytest.raises(SceneError, match=r"elements\[0\]"):
        render(scene(type="path", d=d))


def test_many_steps_are_refused() -> None:
    with pytest.raises(SceneError, match="too many steps"):
        render(scene(type="path", d="M0 0" + "h1" * 20_001))


def test_from_python() -> None:
    img = AIImage.new(100, 100).draw_path("M0 0H10V10H0Z", (255, 255, 255), x=20, y=30, scale=4)
    assert ink(img) == (20, 30, 60, 70)
    for wrong in ("1 m", "1 1 l", "1 2 3 m", "x", "nan 1 m", "1 1 m 3"):
        with pytest.raises(ValueError):
            img._core.draw_path(wrong)
