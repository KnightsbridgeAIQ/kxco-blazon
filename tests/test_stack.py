from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import kxco_blazon.scene as blazon
from kxco_blazon import AIImage, measure_text
from kxco_blazon.brand import PLAIN, Brand
from kxco_blazon.pdf import Paper
from kxco_blazon.scene import SceneError, render
from kxco_blazon.template import mirror

Raw = dict[str, Any]
RED, GREEN, BLUE = "#FF0000", "#00FF00", "#0000FF"


def draw(*items: Raw, **over: Any) -> Any:
    stack = {"type": "stack", "box": [50, 50, 500, 300], "gap": 20, "items": list(items), **over}
    return render(page(stack), paper=Paper())


def page(*els: Raw) -> Raw:
    return {"size": [600, 400], "background": "#000000", "elements": list(els)}


def rect(color: str, height: float | None = 40, **over: Any) -> Raw:
    return {"type": "rect", "color": color, **({"height": height} if height else {}), **over}


def text(words: str = "HIH", size: float = 50, **over: Any) -> Raw:
    return {"type": "text", "text": words, "size": size, "color": "#FFFFFF", "font": "inter-bold", **over}


def spot(image: AIImage, color: str) -> tuple[int, int, int, int]:
    """Left, top, right and bottom of what has this colour."""
    want = np.array(list(bytes.fromhex(color[1:])), int)
    ys, xs = np.nonzero(np.abs(image.to_numpy()[..., :3].astype(int) - want).max(axis=2) < 100)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def test_down() -> None:
    out = draw(rect(RED), rect(GREEN, 60, width=100), rect(BLUE, 10, space=50))
    assert out.warnings == []
    assert spot(out.image, RED) == (50, 50, 550, 90)
    assert spot(out.image, GREEN) == (50, 110, 150, 170)
    assert spot(out.image, BLUE) == (50, 220, 550, 230)


@pytest.mark.parametrize(
    ("valign", "tops"), [("top", (50, 110)), ("middle", (150, 210)), ("bottom", (250, 310)), ("spread", (50, 310))]
)
def test_where_the_items_sit(valign: str, tops: tuple[int, int]) -> None:
    out = draw(rect(RED), rect(GREEN, width=100), valign=valign, align="right")
    assert (spot(out.image, RED)[1], spot(out.image, GREEN)[1]) == tops
    assert spot(out.image, GREEN)[0] == 450


@pytest.mark.parametrize(
    ("align", "lefts"), [("left", (50, 170)), ("center", (190, 310)), ("right", (330, 450)), ("spread", (50, 450))]
)
def test_across(align: str, lefts: tuple[int, int]) -> None:
    small, large = rect(RED, 40, width=100), rect(GREEN, 80, width=100)
    out = draw(small, large, direction="across", align=align, valign="bottom")
    assert (spot(out.image, RED)[0], spot(out.image, GREEN)[0]) == lefts
    assert spot(out.image, RED)[1::2] == (310, 350)


def test_gaps_run_from_letter_to_letter() -> None:
    for font in ("inter-bold", "anton", "amiri-bold", "bebas"):
        out = draw(text(font=font), rect(RED, 10), text(font=font), rect(GREEN, 10))
        white = out.image.to_numpy().min(axis=2) > 127
        rows = np.nonzero(white.any(axis=1))[0]
        red, green = spot(out.image, RED), spot(out.image, GREEN)
        first, second = rows[rows < red[1]], rows[rows > red[3]]
        for gap in (red[1] - first.max() - 1, second.min() - red[3], green[1] - second.max() - 1):
            assert abs(gap - 20) <= 1.5, font
        assert abs(first.min() - 50) <= 1, font


def test_longer_text_moves_the_rest_along() -> None:
    short = draw(text("One line"), rect(RED))
    long = draw(text("One line that goes on for a good deal longer"), rect(RED))
    assert short.warnings == long.warnings == []
    assert spot(long.image, RED)[1] > spot(short.image, RED)[1] + 40


def test_text_shrinks_together_to_fit() -> None:
    out = draw(text("AAA", 200), text("BBB", 100), box=[50, 50, 500, 150])
    sizes = [int(n) for n in re.findall(r"(\d+) px", " ".join(out.layout))]
    assert "its text was drawn at" in out.warnings[0] and len(out.warnings) == 1
    assert abs(sizes[0] - 2 * sizes[1]) <= 1
    none = draw(rect(RED, 200), rect(GREEN, 200))
    assert "need 420 px of height and the box has 300" in none.warnings[0]


def test_rows_share_the_width() -> None:
    words = "a description that is far too long for the room there is beside a price"
    row = {"type": "stack", "direction": "across", "align": "spread", "gap": 30}
    row["items"] = [text(words, 30), text("$45", 30, color=RED)]
    out = draw(row, rect(GREEN, 10))
    assert out.warnings == []
    # The price keeps its width at the right-hand side, and the description wraps.
    assert abs(spot(out.image, RED)[2] - 550) <= 3
    assert spot(out.image, GREEN)[1] > 100


def test_a_button_is_as_wide_as_its_words() -> None:
    inner = {"type": "stack", "width": "fit", "fill": RED, "radius": 10, "pad": [30, 20]}
    inner["items"] = [text("GO", 40)]
    left, top, right, bottom = spot(draw(inner).image, RED)
    assert (left, top) == (50, 50) and right - left < 160 and 66 <= bottom - top <= 72
    wide = draw({**inner, "width": 300}).image
    assert spot(wide, RED)[2] == 350
    middle = draw(inner, align="center").image
    assert abs(sum(spot(middle, RED)[::2]) - 600) <= 2


def test_a_rule_between_columns_is_as_tall_as_the_row() -> None:
    row = {"type": "stack", "direction": "across"}
    row["items"] = [rect(RED, 90, width=50), rect(BLUE, None, width=4), rect(GREEN, 30, width=50)]
    assert spot(draw(row).image, BLUE) == (124, 50, 128, 140)


def test_everything_that_fits_in_a_stack(tmp_path: Path) -> None:
    AIImage.new(10, 10, (255, 0, 0)).save(tmp_path / "p.png")
    items = [
        {"type": "pills", "items": ["one", "two"], "size": 14, "fill": RED, "color": "#000000"},
        {"type": "icon", "name": "heart", "color": RED, "height": 30},
        {"type": "path", "d": "M0 0h1v1z", "color": RED, "height": 20},
        {"type": "image", "path": "p.png", "height": 20},
        {"type": "qr", "text": "hi", "height": 90},
        {"type": "table", "columns": ["a"], "rows": [["1"]], "size": 14, "ink": "#FFFFFF", "height": 60},
    ]
    stack = {"type": "stack", "box": [50, 10, 500, 380], "gap": 8, "items": items}
    out = render(page(stack), base=tmp_path, paper=Paper())
    assert [w for w in out.warnings if "too fine" not in w] == []


def test_brand_kits_reach_inside() -> None:
    kit = Brand("A", {"a": RED}, {"h": "anton"}, rules={"colors": True, "fonts": True})
    inner = {"type": "stack", "fill": "$a", "items": [rect("$a"), text(font="$h", color="$a")]}
    stack = {"type": "stack", "box": [0, 0, 600, 400], "items": [inner]}
    scene = {**page(stack), "background": "$a"}
    render(scene, brand=kit)
    inner["items"][1]["color"] = BLUE
    with pytest.raises(SceneError, match=r"items\[0\] \(stack\) items\[1\] \(text\): 'color' is #0000FF"):
        render(scene, brand=kit)
    logo = {"type": "image", "path": "$logo", "height": 50}
    plain = {"type": "stack", "box": [0, 0, 600, 400], "items": [rect(RED), logo]}
    assert render(page(plain), brand=PLAIN).warnings == []


def test_mirror_turns_a_row_round() -> None:
    row = {"type": "stack", "box": [50, 50, 500, 100], "direction": "across", "gap": 10}
    row["items"] = [rect(RED, width=50), rect(GREEN, width=50, space=40), rect(BLUE, width=50)]
    image = render(mirror(page(row))).image
    assert spot(image, RED)[2] == 550 and spot(image, GREEN)[2] == 460 and spot(image, BLUE)[2] == 400
    down = {"type": "stack", "box": [50, 50, 400, 300], "items": [text(color=RED)]}
    assert abs(spot(render(mirror(page(down))).image, RED)[2] - 550) <= 4


def test_it_can_move() -> None:
    stack = {"type": "stack", "box": [50, 50, 500, 300], "items": [text()], "enter": {"at": 0.2}}
    still = text(box=[50, 300, 500, 80])
    out = render(page(still, stack), animate=True)
    assert out.gif and out.warnings == []


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([], "must be a list"),
        ("abc", "must be a list"),
        ([{"type": "circle"}], "'circle' cannot go in a stack"),
        ([rect(RED, None)], "give it a 'height'"),
        ([rect(RED, box=[0, 0, 1, 1])], "leave out 'box'"),
        ([text(height=5)], "follows from the text"),
        ([text(enter={"at": 1})], "leave out 'enter'"),
        ([text(colour="x")], r"items\[0\] \(text\): unknown key 'colour'; did you mean 'color'"),
        ([text(size=9999)], "out of range"),
        ([text("x" * 10_001)], "too much text"),
        ([5], "expected an object"),
    ],
)
def test_mistakes(items: Any, message: str) -> None:
    with pytest.raises(SceneError, match=message):
        render(page({"type": "stack", "box": [0, 0, 100, 100], "items": items}))


def test_limits() -> None:
    nested: Raw = text()
    for _ in range(7):
        nested = {"type": "stack", "items": [nested]}
    with pytest.raises(SceneError, match="6 deep"):
        render(page({**nested, "box": [0, 0, 100, 100]}))
    with pytest.raises(SceneError, match="at most 1000"):
        draw(*[rect(RED, 1)] * 1001)


def test_a_hostile_stack_is_not_slow() -> None:
    nested: list[Raw] = [text("word " * 30, 60)] * 50
    for _ in range(5):
        nested = [{"type": "stack", "direction": "across", "items": nested}] * 2
    start = time.monotonic()
    with pytest.raises(SceneError):
        draw(*nested)
    assert time.monotonic() - start < 20


def test_text_with_fit_gives_way_before_the_rest() -> None:
    from kxco_blazon.scene import render

    def sizes(**more: Any) -> tuple[list[str], list[str]]:
        items = [
            {"type": "text", "text": "Winter sale", "size": 300, "color": "#000000", **more},
            {"type": "text", "text": "Ends Sunday", "size": 40, "color": "#000000"},
        ]
        el = {"type": "stack", "box": [50, 50, 700, 400], "items": items}
        out = render({"size": [800, 500], "background": "#FFFFFF", "elements": [el]})
        return out.layout, out.warnings

    layout, warnings = sizes(fit=True, lines=1)
    assert warnings == []
    assert any("Ends Sunday" in line and "40 px" in line for line in layout)
    layout, warnings = sizes(lines=1)
    assert "drawn at" in warnings[0]


def test_measuring_counts_towards_the_work_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    line = {"type": "text", "text": "Short text", "size": 40, "color": "#000000", "font": "inter"}
    label = {"type": "pills", "items": ["Short"], "size": 20, "color": "#000000", "fill": "#FFFFFF"}

    def spec(item: dict[str, Any], n: int) -> dict[str, Any]:
        pile = {"type": "stack", "box": [0, 0, 300, 100], "items": [item] * n}
        return {"size": [400, 400], "background": "#FFFFFF", "elements": [pile]}

    monkeypatch.setattr(blazon, "MAX_WORK", 50_000_000)
    for item in ({**line, "fit": True, "lines": 2}, line, label):
        render(spec(item, 1))
        with pytest.raises(SceneError, match="takes too long to fit"):
            render(spec(item, 900))


def test_measuring_does_not_ask_the_disk_every_time(tmp_path: Path) -> None:
    font = tmp_path / "font.ttf"
    fonts = Path(blazon.__file__).parent / "fonts"
    anton, archivo = ((fonts / f"{n}.ttf").read_bytes() for n in ("anton", "archivo-black"))

    def unasked() -> bool:
        font.write_bytes(anton)
        time.sleep(0.15)
        narrow = measure_text("Hello", 40, font=font)
        font.write_bytes(archivo)
        return measure_text("Hello", 40, font=font) == narrow

    # A busy machine may take longer over the writing than the font is trusted for.
    assert any(unasked() for _ in range(10))
    # A new font is still noticed, a moment later.
    narrow = measure_text("Hello", 40, font=fonts / "anton.ttf")
    time.sleep(0.15)
    assert measure_text("Hello", 40, font=font)[0] > narrow[0] * 1.3
