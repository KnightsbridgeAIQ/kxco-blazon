"""Charts and tables, laid out as ordinary scene elements.

Figures are written next to the marks exactly as given, so nobody has to read them
off an axis. Bars always start at zero and there is never a second axis.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from . import measure_text

if TYPE_CHECKING:
    from .scene import _Element

MAX_BARS = 60
MAX_SERIES = 4
MAX_VALUES = 1000
MAX_CELLS = 600

Part = dict[str, Any]


class Figures:
    """How numbers are written: ``prefix``, ``suffix`` and ``decimals``."""

    def __init__(self, el: _Element, values: Sequence[float]) -> None:
        self.prefix, self.suffix = el.string("prefix", ""), el.string("suffix", "")
        self.places = max((_places(v) for v in values), default=0)
        if "decimals" in el.raw:
            asked = el.number("decimals", low=0, high=6)
            if asked != int(asked):
                raise el.fail("'decimals' must be a whole number")
            self.places = int(asked)

    def __call__(self, value: float) -> str:
        text = f"{abs(value):,.{self.places}f}"
        # A figure that rounds to nothing is not negative.
        sign = "−" if value < 0 and text.strip("0.,") else ""
        return f"{sign}{self.prefix}{text}{self.suffix}"


def _places(value: float) -> int:
    digits = f"{value:.6f}".rstrip("0")
    return len(digits) - digits.index(".") - 1


class _Layout:
    def __init__(self, el: _Element, font: str) -> None:
        self.el, self.font = el, font
        self.size = el.number("size", low=4, high=500)
        self.box = el.box()
        el.color("ink")
        self.ink = el.raw["ink"]
        self.parts: list[Part] = []

    def width(self, text: str, font: str | None = None) -> int:
        return measure_text(text, self.size, font=font or self.font)[0] if text else 0

    @property
    def line(self) -> int:
        return measure_text("0", self.size, font=self.font)[1]

    def text(
        self, text: str, x: float, y: float, across: float = 0, down: float = 0, font: str | None = None
    ) -> None:
        """Write at ``(x, y)``. ``across`` and ``down`` say which part of the text
        sits there: 0 its left or top, 0.5 the middle, 1 its right or bottom."""
        if not text.strip():
            return
        w, h = measure_text(text, self.size, font=font or self.font)
        box = [x - w * across, y - h * down, w + 1, h + 1]
        self.parts.append(
            {"type": "text", "text": text, "box": box, "size": self.size, "color": self.ink}
            | {"font": font or self.font}
        )

    def rect(self, x: float, y: float, w: float, h: float, color: str) -> None:
        self.parts.append({"type": "rect", "box": [x, y, max(w, 1), max(h, 1)], "color": color})

    def too_small(self) -> Exception:
        return self.el.fail("'box' is too small for this; enlarge it, or use a smaller 'size'")


def _labels(el: _Element, key: str, most: int) -> list[str]:
    value = el.raw[key]
    if (
        not isinstance(value, Sequence)
        or isinstance(value, str)
        or not 1 <= len(value) <= most
        or not all(isinstance(v, str) for v in value)
    ):
        raise el.fail(f"{key!r} must be a list of 1 to {most} texts")
    return list(value)


def _values(el: _Element, value: Any, count: int, key: str, gaps: bool = False) -> list[float | None]:
    if not isinstance(value, Sequence) or isinstance(value, str) or len(value) != count:
        raise el.fail(f"{key!r} must have {count} numbers, one for each label")
    return [None if v is None and gaps else el._number(v, key, -1e15, 1e15) for v in value]


def bars(el: _Element, font: str) -> list[Part]:
    """One bar for each label, each with its figure."""
    out = _Layout(el, font)
    labels = _labels(el, "labels", MAX_BARS)
    values = [v or 0.0 for v in _values(el, el.raw["values"], len(labels), "values")]
    figures = Figures(el, values)
    el.color("color")
    main, rest = el.raw["color"], el.raw.get("rest", el.raw["color"])
    picked = labels
    if "highlight" in el.raw:
        picked = _labels(el, "highlight", MAX_BARS)
        if "rest" not in el.raw or not set(picked) <= set(labels):
            raise el.fail("'highlight' lists labels of the chart and needs 'rest', a colour for the others")
    el.color("rest", main)
    x, y, w, h = out.box
    low, high = min(0.0, *values), max(0.0, *values)
    span = (high - low) or 1.0
    written = [figures(v) for v in values]
    pad = out.size * 0.35
    upright = el.choice("direction", "across", ("across", "up")) == "up"

    if upright:
        tall = out.line
        above = tall + pad if high > 0 or low == 0 else 0.0
        below = tall + pad if low < 0 else 0.0
        room = h - above - below - tall - pad
        band = w / len(labels)
        widest = max(out.width(t) for t in (*labels, *written))
        if room < out.size or band < 3 or widest > band:
            raise out.too_small()
        zero = y + above + room * high / span
        floor = y + h - tall
        for i, (label, value, text) in enumerate(zip(labels, values, written)):
            thick = min(band * 0.64, out.size * 4)
            middle, length = x + band * (i + 0.5), room * abs(value) / span
            top = zero - length if value >= 0 else zero
            color = main if label in picked else rest
            if value:
                out.rect(middle - thick / 2, top, thick, length, color)
            if value >= 0:
                out.text(text, middle, top - pad, 0.5, 1)
            else:
                out.text(text, middle, top + length + pad, 0.5)
            out.text(label, middle, floor, 0.5)
        out.rect(x, zero, w, max(1, out.size / 16), out.ink)
        return out.parts

    names = max(out.width(t) for t in labels)
    after = max((out.width(t) for t, v in zip(written, values) if v >= 0), default=0) + pad
    before = max((out.width(t) for t, v in zip(written, values) if v < 0), default=-pad) + pad
    left = x + names + pad * 2 + before
    room = x + w - after - left
    band = h / len(labels)
    if room < out.size * 2 or band < out.line:
        raise out.too_small()
    zero = left - room * low / span
    for i, (label, value, text) in enumerate(zip(labels, values, written)):
        thick = min(band * 0.64, out.size * 2.2)
        middle, length = y + band * (i + 0.5), room * abs(value) / span
        color = main if label in picked else rest
        if value:
            out.rect(zero if value > 0 else zero - length, middle - thick / 2, length, thick, color)
        if value >= 0:
            out.text(text, zero + length + pad, middle, 0, 0.5)
        else:
            out.text(text, zero - length - pad, middle, 1, 0.5)
        out.text(label, x + names, middle, 1, 0.5)
    out.rect(zero, y, max(1, out.size / 16), h, out.ink)
    return out.parts


def _ticks(low: float, high: float) -> list[float]:
    """Round numbers that cover the range, four to seven of them."""
    if high == low:
        reach = abs(high) * 0.1 or 1.0
        low, high = low - reach, high + reach
    rough = (high - low) / 4
    power = 10.0 ** math.floor(math.log10(rough))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= rough * 0.999)
    first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    return [round(i * step, 10) for i in range(first, last + 1)]


def lines(el: _Element, font: str) -> list[Part]:
    """Up to four lines over the same labels, each named at its end."""
    from .scene import _Element

    out = _Layout(el, font)
    labels = _labels(el, "labels", MAX_VALUES)
    if len(labels) < 2:
        raise el.fail("a line needs at least two labels")
    series = el.raw["series"]
    if (
        not isinstance(series, Sequence)
        or isinstance(series, str)
        or not 1 <= len(series) <= MAX_SERIES
    ):
        raise el.fail(f"'series' must be a list of 1 to {MAX_SERIES} lines; split the rest into a second chart")
    drawn = []
    for i, raw in enumerate(series):
        one = _Element(raw, f"{el.where}: series[{i}]")
        one.check_keys(("name", "values", "color"), ())
        one.color("color")
        values = _values(one, one.raw["values"], len(labels), "values", gaps=True)
        if all(v is None for v in values):
            raise one.fail("has no values")
        drawn.append((one.string("name"), raw["color"], values))
    known = [v for _, _, values in drawn for v in values if v is not None]
    zero = el.raw.get("zero", False)
    if not isinstance(zero, bool):
        raise el.fail("'zero' must be true or false")
    ticks = _ticks(min(known + [0.0] * zero), max(known + [0.0] * zero))
    figures, axis = Figures(el, known), Figures(el, ticks)
    # "decimals" is for the figures; 0.0, 2.0 and 4.0 up the side only add clutter.
    axis.places = min(axis.places, max(map(_places, ticks)))
    grid = el.raw.get("grid", out.ink[:7] + "30")
    el.color("grid", grid)

    x, y, w, h = out.box
    pad, tall = out.size * 0.5, out.line
    marks = [axis(t) for t in ticks]
    left = x + max(out.width(m) for m in marks) + pad
    ends = []
    for name, _, values in drawn:
        last = max(i for i, v in enumerate(values) if v is not None)
        value = values[last]
        assert value is not None
        ends.append((last, value, f"{name} {figures(value)}".strip()))
    right = x + w - max(out.width(t) for _, _, t in ends) - pad * 1.6
    top, bottom = y + tall / 2, y + h - tall - pad
    if right - left < out.size * 3 or bottom - top < tall * 1.2 * max(len(ticks) - 1, len(drawn)):
        raise out.too_small()

    def across(i: int) -> float:
        return left + (right - left) * i / (len(labels) - 1)

    def up(value: float) -> float:
        return bottom - (bottom - top) * (value - ticks[0]) / (ticks[-1] - ticks[0])

    for tick, mark in zip(ticks, marks):
        out.rect(left, up(tick), right - left, max(1, out.size / 24), grid)
        out.text(mark, left - pad, up(tick), 1, 0.5)

    # As many labels as fit, always with the first and last.
    widest = max(out.width(t) for t in labels)
    step = math.ceil((widest + pad * 2) / ((right - left) / (len(labels) - 1)))
    shown = list(range(0, len(labels), step))
    if shown[-1] != len(labels) - 1:
        if len(labels) - 1 - shown[-1] < step and len(shown) > 1:
            shown.pop()
        shown.append(len(labels) - 1)
    for i in shown:
        middle = across(i)
        half = out.width(labels[i]) / 2
        out.text(labels[i], min(max(middle, x + half), x + w - half), y + h, 0.5, 1)

    thick = el.number("width", max(2, out.size * 0.13), low=0.5, high=100)
    for (_, color, values), (last, value, _) in zip(drawn, ends):
        run: list[list[float]] = []
        for i, v in enumerate([*values, None]):
            if v is not None:
                run.append([across(i), up(v)])
            elif run:
                if len(run) > 1:
                    out.parts.append({"type": "line", "points": run, "color": color, "width": thick})
                else:
                    dot = {"type": "circle", "center": run[0], "radius": thick, "color": color}
                    out.parts.append(dot)
                run = []
        spot = [across(last), up(value)]
        out.parts.append({"type": "circle", "center": spot, "radius": thick * 1.9, "color": color})

    # Names sit beside the ends, moved apart where they would collide.
    order = sorted(range(len(ends)), key=lambda i: up(ends[i][1]))
    at = [up(ends[i][1]) for i in order]
    gap = tall * 1.05
    for j in range(1, len(at)):
        at[j] = max(at[j], at[j - 1] + gap)
    limit = bottom + tall / 2
    for j in reversed(range(len(at))):
        at[j] = min(at[j], limit)
        limit = at[j] - gap
    for j, i in enumerate(order):
        color = drawn[i][1]
        if abs(at[j] - up(ends[i][1])) > tall * 0.2:
            out.rect(right + pad * 0.7, at[j] - tall * 0.32, max(3, out.size * 0.2), tall * 0.64, color)
        out.text(ends[i][2], right + pad * 1.6, at[j], 0, 0.5)
    return out.parts


def table(el: _Element, font: str, head: str) -> list[Part]:
    """A table. Numbers are written alike and lined up on the right."""
    out = _Layout(el, font)
    names = _labels(el, "columns", 20)
    rows = el.raw["rows"]
    if (
        not isinstance(rows, Sequence)
        or isinstance(rows, str)
        or not rows
        or not all(
            isinstance(r, Sequence) and not isinstance(r, str) and len(r) == len(names) for r in rows
        )
    ):
        raise el.fail(f"'rows' must be a list of rows with {len(names)} cells each")
    if (len(rows) + 1) * len(names) > MAX_CELLS:
        raise el.fail(f"at most {MAX_CELLS} cells, heading included")
    columns: list[tuple[bool, list[str]]] = []
    for i, name in enumerate(names):
        cells = [r[i] for r in rows]
        numbers = [
            el._number(c, "rows", -1e15, 1e15)
            for c in cells
            if c is not None and not isinstance(c, str)
        ]
        places = max((_places(v) for v in numbers), default=0)
        written = [
            c if isinstance(c, str) else "" if c is None else f"{c:,.{places}f}".replace("-", "−")
            for c in cells
        ]
        columns.append((bool(numbers), [name, *written]))
    x, y, w, h = out.box
    widths = [
        max(out.width(t, head if i == 0 else font) for i, t in enumerate(cells))
        for _, cells in columns
    ]
    gap = (w - sum(widths)) / max(len(names) - 1, 1)
    height = h / (len(rows) + 1)
    if (len(names) > 1 and gap < out.size * 0.6) or gap < 0 or height < out.line * 1.1:
        raise out.too_small()
    rule = el.raw.get("grid", out.ink[:7] + "30")
    el.color("grid", rule)
    thin = max(1, out.size / 24)
    left = x
    for (right, cells), width in zip(columns, widths):
        for i, cell in enumerate(cells):
            at = left + width if right else left
            out.text(cell, at, y + height * (i + 0.5), float(right), 0.5, head if i == 0 else None)
        left += width + gap
    for i in range(1, len(rows) + 1):
        heavy = i == 1
        out.rect(x, y + height * i, w, thin * 2 if heavy else thin, out.ink if heavy else rule)
    return out.parts
