from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from kxco_blazon import template
from kxco_blazon.brand import Brand
from kxco_blazon.chart import Figures, _ticks
from kxco_blazon.scene import SceneError, _Element, render

INK = "#101010"
BARS: dict[str, Any] = {
    "type": "bars",
    "box": [20, 20, 760, 360],
    "labels": ["One", "Two", "Three"],
    "values": [10, 25, 50],
    "size": 24,
    "color": "#0000FF",
    "ink": INK,
}
LINES: dict[str, Any] = {
    "type": "lines",
    "box": [20, 20, 760, 360],
    "labels": ["Jan", "Feb", "Mar", "Apr"],
    "series": [
        {"name": "A", "values": [1, 2, 3, 4], "color": "#0000FF"},
        {"name": "B", "values": [4, None, 3, 3.9], "color": "#FF0000"},
    ],
    "size": 20,
    "ink": INK,
}
TABLE: dict[str, Any] = {
    "type": "table",
    "box": [20, 20, 760, 360],
    "columns": ["Name", "Count"],
    "rows": [["Alpha", 1234.5], ["Beta", -7], ["Gamma", None]],
    "size": 24,
    "ink": INK,
}


def draw(el: dict[str, Any], **kw: Any) -> Any:
    return render({"size": [800, 400], "background": "#FFFFFF", "elements": [el]}, **kw)


def runs(line: np.ndarray[Any, Any]) -> list[int]:
    """Lengths of the stretches of blue."""
    blue = (line[:, 2] == 255) & (line[:, 0] == 0) & (line[:, 1] == 0)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], blue.view(np.int8), [0]])))
    return [int(b - a) for a, b in zip(edges[::2], edges[1::2])]


@pytest.mark.parametrize("direction", ["across", "up"])
def test_bars_are_to_scale(direction: str) -> None:
    out = draw({**BARS, "direction": direction})
    assert out.warnings == []
    arr = out.image.to_numpy()
    if direction == "across":
        arr = arr.transpose(1, 0, 2)
    lengths = [max(runs(arr[:, i]) or [0]) for i in range(arr.shape[1])]
    found = [n for i, n in enumerate(lengths) if n > 10 and n != lengths[i - 1]]
    assert len(found) == 3
    assert found[1] / found[0] == pytest.approx(2.5, rel=0.03)
    assert found[2] / found[0] == pytest.approx(5, rel=0.03)


@pytest.mark.parametrize("direction", ["across", "up"])
def test_bars_below_zero(direction: str) -> None:
    for values in ([-5, 0, 10], [-5, -1, -3], [0, 0, 0]):
        out = draw({**BARS, "direction": direction, "values": values})
        assert out.warnings == []
    assert any("'−3'" in line for line in draw({**BARS, "values": [-5, -1, -3]}).layout)


def test_highlight() -> None:
    el = {**BARS, "highlight": ["Two"], "rest": "#CCCCCC"}
    arr = draw(el).image.to_numpy()
    assert (arr == (0, 0, 255)).all(-1).any() and (arr == (204, 204, 204)).all(-1).any()
    for bad in ({"highlight": ["Two"]}, {"highlight": ["Nine"], "rest": "#CCCCCC"}):
        with pytest.raises(SceneError, match="highlight"):
            draw({**BARS, **bad})


def test_figures_are_exact() -> None:
    def write(value: float, among: list[float] | None = None, **keys: Any) -> str:
        return Figures(_Element(keys, "x"), among or [value])(value)

    assert write(1234567) == "1,234,567"
    assert write(0.1) == "0.1" and write(2, [2, 2.25]) == "2.00"
    assert write(-3.5, prefix="$", suffix="bn") == "−$3.5bn"
    assert write(2.349, decimals=1) == "2.3" and write(-0.001, decimals=1) == "0.0"
    assert write(10, decimals=0) == "10"


@pytest.mark.parametrize(
    "span", [(0, 1), (3, 97), (-5, 5), (1e-4, 3e-4), (1e9, 1.2e9), (7, 7), (0, 0), (-1e15, 1e15)]
)
def test_ticks_cover_the_range(span: tuple[float, float]) -> None:
    ticks = _ticks(*span)
    assert ticks[0] <= span[0] and ticks[-1] >= span[1] and 2 <= len(ticks) <= 8
    steps = np.diff(ticks)
    np.testing.assert_allclose(steps, steps[0], rtol=1e-6)


def test_lines() -> None:
    out = draw(LINES)
    assert out.warnings == []
    assert any("'A 4.0'" in line for line in out.layout) and any("'B 3.9'" in x for x in out.layout)
    same = [{"name": n, "values": [1, 2, 3, 4], "color": "#0000FF"} for n in "ABCD"]
    assert draw({**LINES, "series": same}).warnings == []
    many = {**LINES, "labels": [f"Day {i}" for i in range(300)]}
    one = {"name": "A", "values": [(i * 7) % 50 for i in range(300)], "color": "#0000FF"}
    assert draw({**many, "series": [one]}).warnings == []


def test_table_lines_numbers_up() -> None:
    out = draw(TABLE)
    assert out.warnings == []
    text = " ".join(out.layout)
    assert "'1,234.5'" in text and "'−7.0'" in text


@pytest.mark.parametrize(
    ("el", "change", "why"),
    [
        (BARS, {"values": [1, 2]}, "must have 3 numbers"),
        (BARS, {"values": [1, 2, None]}, "must be a number"),
        (BARS, {"values": [1, 2, float("nan")]}, "out of range"),
        (BARS, {"labels": []}, "list of 1 to"),
        (BARS, {"box": [0, 0, 60, 40]}, "too small"),
        (BARS, {"box": [0, 0, 60, 40], "direction": "up"}, "too small"),
        (BARS, {"decimals": 1.5}, "whole number"),
        (LINES, {"labels": ["a"]}, "two labels"),
        (LINES, {"series": LINES["series"] * 3}, "second chart"),
        (LINES, {"series": [{"name": "A", "values": [None] * 4, "color": INK}]}, "no values"),
        (LINES, {"series": [{"name": "A", "values": [1] * 4}]}, "missing 'color'"),
        (LINES, {"box": [0, 0, 90, 60]}, "too small"),
        (LINES, {"zero": 1}, "true or false"),
        (TABLE, {"rows": [["a"]]}, "2 cells"),
        (TABLE, {"rows": [["a", 1]] * 400}, "at most"),
        (TABLE, {"rows": [["a", []]]}, "must be a number"),
        (TABLE, {"box": [0, 0, 90, 60]}, "too small"),
        (TABLE, {"ink": "black"}, "#RRGGBB"),
    ],
)
def test_bad_charts(el: dict[str, Any], change: dict[str, Any], why: str) -> None:
    with pytest.raises(SceneError, match=why):
        draw({**el, **change})


def test_charts_follow_the_brand() -> None:
    kit = Brand("Acme", {"ink": INK, "a": "#0000FF"}, {"b": "sans"}, rules={"colors": True, "fonts": True})
    one = {"name": "A", "values": [1, 2, 3, 4], "color": "$a"}
    white = {"size": [800, 400], "background": "$ink@00"}
    good = {**LINES, "series": [one], "ink": "$ink", "font": "$b"}
    render({**white, "elements": [good]}, brand=kit)
    with pytest.raises(SceneError) as e:
        render({**white, "elements": [{**LINES}, TABLE]}, brand=kit)
    assert "series[1]" in str(e.value) and "head_font 'bold'" in str(e.value)


def test_mirror() -> None:
    scene: dict[str, Any] = {
        "size": [400, 200],
        "background": {"from": "#000000", "to": "#FFFFFF", "angle": 0},
        "elements": [
            {"id": "r", "type": "rect", "box": [10, 20, 100, 30], "color": "#FF0000"},
            {"id": "t", "type": "text", "box": [10, 60, 200, 30], "text": "a", "size": 9, "color": INK},
            {"id": "p", "type": "pills", "at": [10, 100], "items": ["a"], "size": 9},
            {"id": "c", "type": "circle", "center": [30, 150], "radius": 5, "color": INK},
            {"id": "l", "type": "line", "points": [[0, 0], [100, 50]], "color": INK},
        ],
        "versions": {"ar": {"mirror": True, "elements": {"t": {"text": "ب"}, "c": {"radius": 6}}}},
    }
    ar = template.versions(scene)["ar"]
    rect, text, pills, circle, line = ar["elements"]
    assert rect["box"] == [290, 20, 100, 30]
    assert text["box"] == [190, 60, 200, 30] and text["align"] == "right" and text["text"] == "ب"
    assert pills["at"] == [0, 100] and pills["max_width"] == 390 and pills["align"] == "right"
    assert circle["center"] == [370, 150] and circle["radius"] == 6
    assert line["points"] == [[400, 0], [300, 50]] and ar["background"]["angle"] == 180
    main = template.versions(scene)[""]
    back = template.mirror(template.mirror(main))
    assert back["elements"][0] == main["elements"][0]
    assert back["elements"][1]["box"] == main["elements"][1]["box"]
    for junk in ({}, {"size": [1]}, {"size": [1, 1], "elements": [1, {"box": 5, "points": [1]}]}):
        template.mirror(junk)


def test_an_axis_has_no_decimals_it_does_not_need() -> None:
    from kxco_blazon.scene import render

    chart = {
        "type": "lines", "box": [20, 20, 760, 440], "size": 24, "ink": "#000000", "decimals": 1,
        "suffix": "%", "labels": ["2024", "2025", "2026"],
        "series": [{"name": "Rate", "values": [0.5, 4.8, 3.2], "color": "#AA0000"}],
    }  # fmt: skip
    layout = " ".join(render({"size": [800, 480], "background": "#FFFFFF", "elements": [chart]}).layout)
    assert "3.2%" in layout and "'2%'" in layout and "2.0%" not in layout
