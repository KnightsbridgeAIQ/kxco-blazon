"""Accent words, fitting, trimming, turning, and what photographs can do."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import kxco_blazon.scene as blazon
from kxco_blazon import AIImage
from kxco_blazon.brand import Brand
from kxco_blazon.pdf import Paper
from kxco_blazon.scene import SceneError, render
from kxco_blazon.template import mirror

RED, BLUE = (255, 0, 0), (0, 0, 255)


def scene(*els: dict[str, Any], size: tuple[int, int] = (600, 400)) -> dict[str, Any]:
    return {"size": list(size), "background": "#000000", "elements": list(els)}


def text(**over: Any) -> dict[str, Any]:
    base = {"type": "text", "text": "HELLO", "box": [50, 50, 500, 300], "size": 60}
    return {**base, "color": "#FFFFFF", "font": "inter-bold", **over}


def ink(image: AIImage, channel: int | None = None) -> tuple[int, int, int, int]:
    arr = image.to_numpy()[..., :3].astype(int)
    on = arr.max(axis=2) > 127
    if channel is not None:
        on &= arr[..., channel] - np.delete(arr, channel, 2).max(axis=2) > 60
    ys, xs = np.nonzero(on)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


# Marked words


def test_marked_words_take_their_own_colour_and_font() -> None:
    plain = render(scene(text(text="Up to 40% off"))).image
    out = render(scene(text(text="Up to **40%** off", mark={"color": "#FF0000"})), paper=Paper())
    assert out.warnings == [] and "'Up to 40% off'" in out.layout[0]
    # The same letters in the same places.
    np.testing.assert_allclose(
        out.image.to_numpy()[..., 0].astype(int), plain.to_numpy()[..., 0], atol=2
    )
    left, _, right, _ = ink(out.image, 0)
    assert ink(plain)[0] < left < right < ink(plain)[2]
    wide = render(scene(text(text="Up to **40%** off", mark={"font": "archivo-wide"}))).image
    assert ink(wide)[2] > ink(plain)[2] + 20


def test_marks_reach_over_line_breaks_and_wrapping() -> None:
    marked = text(text="one **two\nthree** four", mark={"color": "#FF0000"})
    image = render(scene(marked)).image
    half = ink(image)[1] + (ink(image)[3] - ink(image)[1]) // 2
    top = image.to_numpy()[:half]
    low = image.to_numpy()[half:]
    for part in (top, low):
        red = (part[..., 0] > 200) & (part[..., 1] < 60)
        white = part[..., 1] > 200
        assert red.any() and white.any()
    long = text(text="aaa **bbb ccc ddd** eee", box=[50, 50, 130, 340], size=40)
    assert render(scene({**long, "mark": {"color": "#FF0000"}})).warnings == []


def test_marks_in_arabic_run_the_right_way() -> None:
    el = text(text="افتتاح **المعرض**", font="cairo-bold", align="right", mark={"color": "#FF0000"})
    image = render(scene(el)).image
    assert ink(image, 0)[2] < ink(image)[2] - 20  # the second word is on the left
    assert ink(image, 0)[0] == ink(image)[0]


def test_mark_mistakes() -> None:
    with pytest.raises(SceneError, match="without a partner"):
        render(scene(text(text="a **b", mark={"color": "#FF0000"})))
    with pytest.raises(SceneError, match="mark: unknown key 'size'"):
        render(scene(text(text="a **b**", mark={"size": 3})))
    assert "does nothing" in render(scene(text(mark={"color": "#FF0000"}))).warnings[0]
    faint = render(scene(text(text="a **b**", mark={"color": "#111111"}))).warnings
    assert "marked part: hard to read" in faint[0]
    # Without 'mark', stars are just stars.
    assert "'2 ** 3'" in render(scene(text(text="2 ** 3"))).layout[0]
    absent = render(scene(text(text="a **ع**", mark={"font": "anton"}))).warnings
    assert "cannot draw" in absent[0]


def test_mark_follows_the_brand() -> None:
    kit = Brand("A", {"a": "#FF0000", "w": "#FFFFFF", "k": "#000000"}, {"h": "inter-bold"})
    el = text(text="a **b**", mark={"color": "$a", "font": "$h"}, font="$h")
    assert ink(render(scene(el), brand=kit).image, 0)
    kit.rules = {"colors": True, "fonts": True}
    bad = {**el, "mark": {"color": "#00FF00", "font": "anton"}}
    with pytest.raises(SceneError, match=r"(?s)mark: 'color' is #00FF00.*mark font 'anton'"):
        render(scene(bad), brand=kit)


# Fitting


def test_fit_fills_the_box_quietly() -> None:
    big = text(size=500, box=[50, 50, 300, 300])
    assert "shrank" in render(scene(big)).warnings[0]
    out = render(scene({**big, "fit": True}))
    left, _, right, _ = ink(out.image)
    assert out.warnings == [] and "asked" not in out.layout[0] and right - left > 275


@pytest.mark.parametrize("font", ["sans", "inter-bold", "anton", "fraunces-bold", "great-vibes"])
@pytest.mark.parametrize("valign", ["top", "middle", "bottom"])
def test_trim_places_the_letters_themselves(font: str, valign: str) -> None:
    el = text(text="HIH", font=font, trim=True, valign=valign, size=80, line_height=1.3)
    _, top, _, bottom = ink(render(scene(el)).image)
    if font == "great-vibes":  # script capitals do not keep to a line
        return
    want = {"top": top - 50, "bottom": bottom - 350, "middle": (top + bottom) / 2 - 200}
    assert abs(want[valign]) <= 2


def test_trim_fits_by_the_letters() -> None:
    el = text(text="HIH", size=400, box=[10, 50, 580, 100], fit=True, trim=True)
    _, top, _, bottom = ink(render(scene(el)).image)
    assert 96 <= bottom - top <= 101


def test_balance_evens_out_the_lines() -> None:
    words = "Switch energy supplier in four easy steps"
    box = [20, 20, 520, 300]
    rows = []
    for balance in (False, True):
        el = text(text=words, size=50, box=box, balance=balance)
        arr = render(scene(el), paper=Paper()).image.to_numpy().max(axis=2) > 127
        lines = np.split(arr, [20 + 61], axis=0)
        rows.append([int(np.nonzero(line.any(axis=0))[0].max()) for line in lines if line.any()])
    assert len(rows[0]) == len(rows[1])
    assert max(rows[1]) - min(rows[1]) < max(rows[0]) - min(rows[0])


def test_empty_space_is_not_a_collision() -> None:
    one = text(text="ONE", size=100, font="amiri-bold", box=[50, 0, 500, 180])
    two = text(text="TWO", size=100, font="amiri-bold", box=[50, 110, 500, 180])
    assert render(scene(one, two)).warnings == []
    two["box"] = [50, 50, 500, 180]
    assert "overlaps" in render(scene(one, two)).warnings[0]


def test_lines_limits_how_many() -> None:
    el = text(text="ENDS SUNDAY", size=90, box=[20, 20, 400, 300], fit=True)
    two = render(scene(el)).image
    one = render(scene({**el, "lines": 1})).image
    assert ink(one)[3] - ink(one)[1] < (ink(two)[3] - ink(two)[1]) / 2
    stuck = render(scene(text(text="A\nB", lines=1))).warnings
    assert "does not fit" in stuck[0]


# Turning


def test_text_up_the_side() -> None:
    flat = ink(render(scene(text(box=[170, 160, 260, 80], align="center"))).image)
    el = text(box=[170, 160, 260, 80], align="center", rotate=90)
    out = render(scene(el), paper=Paper())
    left, top, right, bottom = ink(out.image)
    assert out.warnings == []
    assert abs((bottom - top) - (flat[2] - flat[0])) <= 2
    assert abs((right - left) - (flat[3] - flat[1])) <= 2
    off = render(scene(text(box=[0, 0, 260, 80], rotate=90, align="center"))).warnings
    assert any("runs off the edge" in w for w in off)


@pytest.mark.parametrize(
    "el",
    [
        {"type": "rect", "box": [200, 150, 200, 100], "radius": 10},
        {"type": "rect", "box": [200, 150, 200, 100], "stroke": "#FF0000", "stroke_width": 9},
        {"type": "rect", "box": [200, 150, 200, 100], "to": "#FF0000"},
        {"type": "polygon", "points": [[200, 150], [400, 150], [400, 250], [200, 250]]},
        {"type": "path", "d": "M0 0H2V1H0Z", "box": [200, 150, 200, 100]},
        {"type": "line", "points": [[200, 200], [400, 200]], "width": 100},
    ],
)
def test_shapes_turn_about_their_middle(el: dict[str, Any]) -> None:
    out = render(scene({"color": "#FFFFFF", **el, "rotate": 90}), paper=Paper())
    left, top, right, bottom = ink(out.image)
    assert out.warnings == []
    assert abs(left + right - 600) <= 2 and abs(top + bottom - 400) <= 2
    assert abs(right - left - 100) <= 2
    slant = render(scene({"color": "#FFFFFF", **el, "rotate": 45})).image
    assert ink(slant)[1] < 110


def test_turned_text_is_judged_where_its_letters_are() -> None:
    label = {"type": "rect", "box": [100, 150, 400, 80], "color": "#FFFFFF", "rotate": 20}
    on = text(box=[120, 150, 360, 80], valign="middle", align="center", rotate=20, color="#000000")
    assert render(scene(label, on)).warnings == []
    assert "hard to read" in render(scene(label, {**on, "color": "#EEEEEE"})).warnings[0]


def test_mirror_turns_the_other_way() -> None:
    assert mirror(scene(text(rotate=5)))["elements"][0]["rotate"] == -5


# Photographs


@pytest.fixture
def photo(tmp_path: Path) -> Path:
    """Red on top, blue below, twice as high as wide."""
    AIImage.new(100, 200, RED).draw_rounded_rect(0, 100, 100, 100, 0, BLUE).save(tmp_path / "p.png")
    return tmp_path


def image(**over: Any) -> dict[str, Any]:
    return {"type": "image", "path": "p.png", "box": [200, 100, 200, 200], "fit": "cover", **over}


@pytest.mark.parametrize(("focus", "red"), [([0.5, 0], 200), ([0.5, 0.5], 100), ([0.5, 1], 0)])
def test_focus(photo: Path, focus: list[float], red: int) -> None:
    out = render(scene(image(focus=focus)), base=photo, paper=Paper())
    arr = out.image.to_numpy()[:, 300]
    assert out.warnings == [] and abs(int((arr[:, 0] > 127).sum()) - red) <= 2


def test_duotone(photo: Path) -> None:
    out = render(scene(image(duotone=["#000000", "#00FF00"])), base=photo, paper=Paper())
    arr = out.image.to_numpy()
    assert arr[..., 0].max() == arr[..., 2].max() == 0
    assert arr[150, 300, 1] > arr[250, 300, 1] > 10  # red is lighter than blue
    for wrong in ("#000000", ["#000000"], ["#000000", 5]):
        with pytest.raises(SceneError, match="duotone"):
            render(scene(image(duotone=wrong)), base=photo)


def test_a_turned_picture(photo: Path) -> None:
    out = render(scene(image(rotate=90)), base=photo, paper=Paper())
    arr = out.image.to_numpy()
    assert tuple(arr[200, 380]) == RED and tuple(arr[200, 220]) == BLUE  # clockwise
    assert ink(out.image) == (200, 100, 400, 300)
    slant = render(scene(image(rotate=30, radius=20, opacity=0.5)), base=photo).image
    assert 100 < slant.to_numpy().max() < 140
    still = render(scene(image(rotate=360)), base=photo).image.to_numpy().astype(int)
    assert np.abs(still - render(scene(image()), base=photo).image.to_numpy()).max() <= 1


def test_a_turned_picture_costs_what_is_seen_of_it(
    photo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = []
    real = blazon._turned

    def spy(*args: Any) -> AIImage:
        made.append(real(*args).size)
        return real(*args)

    monkeypatch.setattr(blazon, "_turned", spy)
    huge = image(box=[-3900, -3900, 8190, 8190], rotate=45, radius=40)
    render(scene(huge), base=photo)
    assert made == [(600, 400)]
    # What is seen counts towards the limit.
    monkeypatch.setattr(blazon, "MAX_WORK", 600 * 400 * blazon.TURN_COST)
    with pytest.raises(SceneError, match="too long to draw"):
        render(scene(image(box=[-200, -300, 1000, 1000], fit="cover", rotate=45)), base=photo)


@pytest.mark.parametrize("angle", [1, 45, 90, 200])
def test_a_turned_picture_cut_by_the_edge_is_the_same_picture(photo: Path, angle: float) -> None:
    el = {"rotate": angle, "radius": 30, "opacity": 0.7, "fit": "cover"}
    whole = render(scene(image(box=[400, 400, 700, 500], **el), size=(1500, 1300)), base=photo)
    cut = render(scene(image(box=[-100, -50, 700, 500], **el)), base=photo)
    assert np.array_equal(cut.image.to_numpy(), whole.image.to_numpy()[450:850, 500:1100])


def test_a_picture_turned_into_view(photo: Path) -> None:
    # Its box lies above the canvas, but standing on end it reaches in.
    el = image(box=[0, -150, 400, 100], fit="cover", rotate=90)
    out = render(scene(el), base=photo)
    assert out.warnings == [] and out.image.to_numpy().any()
    assert "outside" in render(scene({**el, "rotate": 0}), base=photo).warnings[0]


def test_round_corners_have_no_seams(photo: Path) -> None:
    # Taller than one strip of the work.
    el = image(box=[0, 0, 600, 600], fit="cover", radius=300)
    out = render({**scene(el, size=(600, 600)), "background": "#00000000"}, base=photo).image
    whole = AIImage.new(600, 600, (0, 0, 0, 0)).draw_rounded_rect(0, 0, 600, 600, 300, (0, 0, 0))
    assert np.array_equal(out.to_numpy()[..., 3], whole.to_numpy()[..., 3])


def test_focus_mistakes(photo: Path) -> None:
    with pytest.raises(SceneError, match="from 0 to 1"):
        render(scene(image(focus=[2, 0])), base=photo)
    out = render(scene(image(focus=[1, 0], fit="contain")), base=photo)
    assert "'focus' does nothing" in out.warnings[0]


LINE: dict[str, Any] = {"type": "text", "text": "Hello", "box": [20, 20, 360, 80], "size": 40, "color": "#000000"}


def page(*els: dict[str, Any]) -> dict[str, Any]:
    return {**scene(*els), "background": "#FFFFFF"}


def test_contrast_is_judged_behind_the_letters() -> None:
    # The line is taller than the panel, but the letters are not.
    panel = {"type": "rect", "box": [20, 62, 360, 76], "color": "#14532D"}
    word = {"type": "text", "text": "666", "box": [20, 40, 360, 120], "size": 80, "font": "nunito-black", "color": "#FFF7E0"}
    word |= {"align": "center", "valign": "middle"}
    assert render(page(panel, word)).warnings == []
    # One letter in eleven runs onto a pale circle.
    dark = {"type": "rect", "box": [0, 0, 400, 300], "color": "#0B4F55"}
    label = {**LINE, "text": "Senior nurse", "font": "bold", "size": 50, "color": "#FFFFFF"}
    spot = render(page(dark, label)).layout[0]
    x, w = (float(re.search(p, spot)[1]) for p in (r"x=(-?\d+)", r" (\d+)x\d+$"))  # type: ignore[index]
    half = {"type": "rect", "box": [x + w * 0.93, 0, 400, 300], "color": "#FFCC4D"}
    assert render(page(dark, label)).warnings == []
    assert "hard to read" in render(page(dark, half, label)).warnings[0]


def test_letters_that_hang_into_other_text_are_reported() -> None:
    tails = {**LINE, "text": "gyjgyj", "size": 80, "trim": True, "box": [20, 40, 360, 80]}
    under = {**tails, "text": "HHHHHH", "size": 40}
    base = re.search(r"y=(\d+) \d+x(\d+)", render(page(tails)).layout[0])
    assert base
    low = float(base[1]) + float(base[2])
    near = render(page(tails, {**under, "box": [20, low + 4, 360, 40]})).warnings
    assert any("its letters run into those of elements[0]" in w for w in near), near
    assert render(page(tails, {**under, "box": [20, low + 40, 360, 40]})).warnings == []


def test_notes_that_keep_things_short() -> None:
    out = [{"type": "rect", "box": [1000 + i, 0, 9, 9], "color": "#000000"} for i in range(40)]
    warnings = render(page(*out)).warnings
    assert len(warnings) == 1 and "and 37 more: lie completely outside" in warnings[0]
    item = {"type": "text", "text": "Hello", "size": 100, "color": "#000000"}
    stack = {"type": "stack", "box": [10, 10, 380, 68], "items": [item]}
    done = render(page(stack))
    assert "(asked 100)" in done.layout[0] and done.warnings == []
