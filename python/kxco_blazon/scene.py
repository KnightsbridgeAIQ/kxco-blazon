"""Scenes: a picture described as JSON, and the code that draws it.

The format is meant to be written by a language model. Text goes in boxes and is
sized to fit, so the author never has to measure anything, and :func:`render`
reports what a person would notice at a glance: overlaps, faint text, things
hanging off the edge.
"""

from __future__ import annotations

import difflib
import math
import os
import reprlib
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from itertools import groupby
from pathlib import Path
from typing import Any, TypeVar, cast

import numpy as np

from . import AIImage, Align, _core, _icons, _path, chart, measure_text, missing_characters, motion, pdf, stack
from ._fonts import BUILT_IN
from ._fonts import file as font_file
from .brand import PLAIN, SKIP, Brand, BrandError

__all__ = ["Rendered", "SceneError", "render"]

# Scenes may come from anywhere, so each has a ceiling on what it can cost.
MAX_SIDE = 8192
MAX_PIXELS = 1 << 25
MAX_ELEMENTS = 1000
MAX_LABELS = 1000
MAX_POINTS = 20_000
MAX_TOTAL_POINTS = 200_000
MAX_TEXT = 10_000
MAX_TOTAL_TEXT = 50_000
MAX_PICTURE_PIXELS = 1 << 26
MAX_PICTURE_BYTES = 256 << 20
#: Pixels copied, with slower steps counted several times. About a minute.
MAX_WORK = 12_000_000_000
BLUR_COST = 40
DECODE_COST = 8
TURN_COST = 60
MEASURE_COST = 3000
LETTER_COST = 800
#: Pictures are worked on in strips or squares of this many pixels.
STRIP = 256
CLEAR = (0, 0, 0, 0)
#: Starts and ends marked words for the engine. Not a character, so no text needs it.
_MARK = "\ufdd0"

Box = tuple[float, float, float, float]
RGBA = tuple[int, int, int, int]
_T = TypeVar("_T")


class SceneError(ValueError):
    """The scene cannot be drawn. The message says which element and why."""


@dataclass
class Rendered:
    image: AIImage
    #: Problems worth fixing. Empty when everything fits and is readable.
    warnings: list[str] = field(default_factory=list)
    #: Where each text ended up and at what size.
    layout: list[str] = field(default_factory=list)
    #: The same picture as a PDF file, if a paper size was given.
    pdf: bytes | None = None
    #: The picture coming together, as an animated GIF, if asked for.
    gif: bytes | None = None


REQUIRED: dict[str, tuple[str, ...]] = {
    "text": ("text", "box", "size", "color"),
    "pills": ("items", "at", "size", "fill", "color"),
    "rect": ("box", "color"),
    "circle": ("center", "radius", "color"),
    "star": ("center", "radius", "color"),
    "polygon": ("points", "color"),
    "line": ("points", "color"),
    "icon": ("name", "box", "color"),
    "path": ("d", "box", "color"),
    "image": ("path", "box"),
    "qr": ("text", "box"),
    "seal": ("url", "box"),
    "bars": ("box", "labels", "values", "size", "color", "ink"),
    "lines": ("box", "labels", "series", "size", "ink"),
    "table": ("box", "columns", "rows", "size", "ink"),
    "stack": ("box", "items"),
}
OPTIONAL: dict[str, tuple[str, ...]] = {
    "text": ("font", "align", "valign", "line_height", "tracking")
    + ("fit", "balance", "trim", "lines", "mark", "rotate"),
    "pills": ("font", "gap", "max_width", "align"),
    "rect": ("radius", "to", "blur", "stroke", "stroke_width", "rotate"),
    "circle": ("to", "blur", "stroke", "stroke_width"),
    "star": ("tips", "inner", "to", "blur", "rotate"),
    "polygon": ("smooth", "to", "blur", "rotate"),
    "line": ("smooth", "width", "blur", "rotate"),
    "icon": ("style", "to", "blur", "rotate"),
    "path": ("view", "to", "blur", "rotate"),
    "image": ("fit", "opacity", "radius", "focus", "duotone", "rotate"),
    "qr": ("color", "background"),
    "seal": ("color", "background", "label", "radius"),
    "bars": ("direction", "highlight", "rest", "prefix", "suffix", "decimals", "font"),
    "lines": ("zero", "grid", "width", "prefix", "suffix", "decimals", "font"),
    "table": ("grid", "font", "head_font"),
    "stack": ("direction", "gap", "align", "valign", "fill", "radius", "pad"),
}


def _font_folders() -> list[str]:
    """Where the operating system keeps fonts."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
        return [
            os.path.join(os.environ.get("SYSTEMROOT", "C:\\Windows"), "Fonts"),
            os.path.join(local, "Microsoft", "Windows", "Fonts"),
        ]
    if sys.platform == "darwin":
        return ["/System/Library/Fonts", "/Library/Fonts", f"{home}/Library/Fonts"]
    return [
        "/usr/share/fonts",
        "/usr/local/share/fonts",
        f"{home}/.fonts",
        f"{home}/.local/share/fonts",
    ]


def _within(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    try:
        return os.path.commonpath([path, folder]) == os.path.normpath(folder)
    except ValueError:  # different drives
        return False


_repr = reprlib.Repr()
_repr.maxstring = _repr.maxother = _repr.maxlong = 60


class _Element:
    """Typed access to one element, with errors that say where the problem is."""

    def __init__(self, raw: Any, where: str) -> None:
        self.where = where
        if not isinstance(raw, Mapping):
            raise SceneError(f"{where}: expected an object, got {type(raw).__name__}")
        self.raw = raw

    def fail(self, message: str) -> SceneError:
        return SceneError(f"{self.where}: {message}")

    def check_keys(self, required: Sequence[str], optional: Sequence[str]) -> None:
        for key in required:
            if key not in self.raw:
                raise self.fail(f"missing {key!r}")
        known = {"type", "note", "id", "enter", *required, *optional}
        for key in self.raw:
            if key not in known:
                close = difflib.get_close_matches(str(key), known, 1)
                hint = f"; did you mean {close[0]!r}?" if close else f"; known: {sorted(known)}"
                raise self.fail(f"unknown key {key!r}{hint}")

    def number(
        self, key: str, default: float | None = None, low: float = -1e5, high: float = 1e5
    ) -> float:
        return self._number(self.raw.get(key, default), key, low, high)

    def _number(self, value: Any, key: str, low: float = -1e5, high: float = 1e5) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise self.fail(f"{key!r} must be a number, got {_repr.repr(value)}")
        # NaN fails the comparison, and whole numbers of any length survive it.
        if not low <= value <= high:
            raise self.fail(f"{key!r} is out of range: {_repr.repr(value)}")
        return float(value)

    def numbers(self, key: str, count: int) -> tuple[float, ...]:
        value = self.raw.get(key)
        if not isinstance(value, Sequence) or isinstance(value, str) or len(value) != count:
            raise self.fail(f"{key!r} must be a list of {count} numbers, got {_repr.repr(value)}")
        return tuple(self._number(v, key) for v in value)

    def box(self) -> Box:
        x, y, w, h = self.numbers("box", 4)
        if w <= 0 or h <= 0:
            raise self.fail("'box' is [x, y, width, height] and needs a positive size")
        return x, y, w, h

    def flag(self, key: str) -> bool:
        value = self.raw.get(key, False)
        if not isinstance(value, bool):
            raise self.fail(f"{key!r} must be true or false, got {_repr.repr(value)}")
        return value

    def part(self, key: str, optional: Sequence[str]) -> _Element:
        """An object inside this one."""
        part = _Element(self.raw[key], f"{self.where}: {key}")
        for name in part.raw:
            if name not in optional:
                raise part.fail(f"unknown key {_repr.repr(name)}; known: {', '.join(optional)}")
        return part

    def points(self, least: int) -> list[tuple[float, float]]:
        value = self.raw.get("points")
        if not isinstance(value, Sequence) or isinstance(value, str) or len(value) < least:
            raise self.fail(f"'points' must be a list of at least {least} [x, y] pairs")
        if len(value) > MAX_POINTS:
            raise self.fail(f"'points' goes up to {MAX_POINTS} points, got {len(value)}")
        out = []
        for p in value:
            if not isinstance(p, Sequence) or isinstance(p, str) or len(p) != 2:
                raise self.fail(f"each point is [x, y], got {_repr.repr(p)}")
            out.append((self._number(p[0], "points"), self._number(p[1], "points")))
        return _curve(out, closed=least > 2) if self.flag("smooth") else out

    def string(self, key: str, default: str | None = None) -> str:
        value = self.raw.get(key, default)
        if not isinstance(value, str):
            raise self.fail(f"{key!r} must be text, got {_repr.repr(value)}")
        return value

    def choice(self, key: str, default: str, options: Sequence[str]) -> str:
        value = self.string(key, default)
        if value not in options:
            raise self.fail(f"{key!r} must be one of {', '.join(options)}; got {_repr.repr(value)}")
        return value

    def color(self, key: str, default: str | None = None) -> RGBA:
        value = self.string(key, default)
        digits = value.removeprefix("#")
        try:
            if len(digits) not in (6, 8) or not value.startswith("#"):
                raise ValueError
            r, g, b, *a = bytes.fromhex(digits)
        except ValueError:
            raise self.fail(f"{key!r} must be #RRGGBB or #RRGGBBAA, got {_repr.repr(value)}") from None
        return r, g, b, a[0] if a else 255


@dataclass
class _Ink:
    """Sample of the pixels a piece of text coloured, to tell if it stays visible."""

    name: str
    box: Box
    #: How many shapes were drawn before it.
    after: int
    where: tuple[slice, slice]
    mask: np.ndarray[Any, Any]
    pixels: np.ndarray[Any, Any]


@dataclass
class _Setting:
    """A text and how it is set, apart from its size."""

    #: With :data:`_MARK` around marked words, and without.
    text: str
    plain: str
    font: str
    mark_font: str | None
    leading: float
    tracking: float
    #: Told how many letters are about to be measured.
    counted: Callable[[int], None]

    def __post_init__(self) -> None:
        self.face = font_file(self.font)
        self.other = None if self.mark_font is None else font_file(self.mark_font)
        self.words: list[str] = []
        on = False
        for word in self.text.split():
            self.words.append(_MARK + word if on else word)
            on ^= word.count(_MARK) % 2 == 1

    def _size(
        self, text: str, size: float, room: float | None = None, balance: bool = False
    ) -> tuple[int, int]:
        self.counted(len(text))
        return _core.measure_text(
            text, size, self.face, room, self.leading, self.tracking, self.other, balance
        )

    def measure(
        self, size: float, room: float | None, balance: bool = False
    ) -> tuple[int, int]:
        return self._size(self.text, size, room, balance)

    def longest(self, size: float) -> int:
        """Width of the longest word."""
        return max((self._size(word, size)[0] for word in self.words), default=0)

    def pitch(self, size: float) -> int:
        """Height of one line."""
        return self._size("H", size)[1]

    def air(self, size: float) -> tuple[float, float]:
        """Space above the capitals of the first line and below the last baseline."""
        self.counted(1)
        letter = _core.text_outline("H", 0, 0, size, self.face, None, self.leading)
        if not letter:
            return 0, 0
        _, top, _, tall = _path.bounds(_path.read(letter))
        return top, self.pitch(size) - top - tall


#: ``draw(image, color, dx, dy, inset)`` draws a shape moved by ``(-dx, -dy)``.
_Draw = Callable[[AIImage, RGBA, int, int, float], AIImage]
#: ``outline(inset)`` is the same shape as PDF path operators.
_Outline = Callable[[float], str]


class _Renderer:
    def __init__(
        self,
        image: AIImage,
        base: Path,
        allow: Sequence[str | Path] = (),
        seal_id: str | None = None,
        page: pdf.Page | None = None,
    ) -> None:
        self.image = image
        self.page = page
        self.seal_id = seal_id
        self.base = os.path.abspath(base)
        self.folders = [self.base, *(os.path.abspath(a) for a in allow)]
        self.out = Rendered(image)
        self.texts: list[tuple[str, Box]] = []
        self.shapes: list[tuple[str, Box]] = []
        self.inks: list[_Ink] = []
        self.sizes: list[tuple[str, float]] = []
        self.work = self.letters = self.labels = self.corners = 0
        self.items = self.planned = 0
        #: Elements that cannot be seen at all.
        self.outside: list[str] = []
        #: The size asked of a text that a stack has made smaller.
        self.asked: float | None = None
        #: Which text has letters where, on a grid of every few pixels; -1 is none.
        self.grid = max(1, math.ceil(math.sqrt(image.width * image.height / 2_000_000)))
        self.taken = np.full(
            (-(-image.height // self.grid), -(-image.width // self.grid)), -1, np.int32
        )

    def draw(self, el: _Element) -> None:
        drawers: dict[str, Callable[[_Element], None]] = {
            "text": self.text,
            "pills": self.pills,
            "rect": self.rect,
            "circle": self.circle,
            "star": self.star,
            "polygon": self.polygon,
            "line": self.line,
            "icon": self.icon,
            "path": self.path,
            "image": self.picture,
            "qr": self.qr,
            "seal": self.seal,
            "bars": self.bars,
            "lines": self.lines,
            "table": self.table,
            "stack": self.stack,
        }
        drawers[el.raw["type"]](el)

    def spend(self, el: _Element, region: int = 0) -> None:
        """Count one pass over the picture, and ``region`` pixels on top of it."""
        self.work += self.image.width * self.image.height + region
        if self.work > MAX_WORK:
            raise el.fail(
                "the scene takes too long to draw; use a smaller 'size', fewer elements "
                "or less 'blur'"
            )

    def measured(self, el: _Element, letters: int, calls: int = 1) -> None:
        """Count text that is measured, which fitting does over and over."""
        self.work += calls * MEASURE_COST + letters * LETTER_COST
        if self.work > MAX_WORK:
            raise el.fail("the text takes too long to fit; use fewer or shorter texts")

    def find(self, el: _Element, name: str, folders: Sequence[str] = ()) -> Path:
        """Locate a file named by the scene, which may only reach into the scene's
        own folder, folders the caller allowed, and ``folders``.

        The name is judged before the disk is touched: on Windows, merely looking
        at a network path signs in to the server it names.
        """
        path = os.path.normpath(os.path.join(self.base, name))
        if "\0" in name:
            raise el.fail(f"not a file name: {name!r}")
        if any(_within(path, f) for f in folders):
            return Path(path)
        real = os.path.realpath
        if not any(_within(path, f) for f in self.folders) or not any(
            _within(real(path), real(f)) for f in self.folders
        ):
            raise el.fail(
                f"{name!r} is outside the scene's folder; copy the file there, "
                "or allow its folder (--allow on the command line)"
            )
        return Path(path)

    def font(self, el: _Element, default: str, key: str = "font") -> str:
        name = el.string(key, default)
        if name in BUILT_IN:
            return name
        path = self.find(el, name, _font_folders())
        if not path.is_file():
            close = difflib.get_close_matches(name.lower(), BUILT_IN, 1)
            hint = f"; did you mean {close[0]!r}?" if close else ""
            raise el.fail(f"font {name!r} is neither built in nor an existing file{hint}")
        return str(path)

    # Shapes

    def region(self, bounds: Box, reach: int, past: int = 0) -> tuple[int, int, int, int]:
        """The part of the picture within ``reach`` of ``bounds``. ``past`` adds a
        margin around the picture."""
        x, y, w, h = bounds
        left, top = max(-past, math.floor(x) - reach), max(-past, math.floor(y) - reach)
        right = min(self.image.width + past, math.ceil(x + w) + reach)
        bottom = min(self.image.height + past, math.ceil(y + h) + reach)
        return left, top, right, bottom

    def shape(
        self, el: _Element, bounds: Box, draw: _Draw, outline: _Outline, pen: float = 0
    ) -> None:
        """Draw directly, or on a layer when the shape is blurred or a gradient.

        ``pen`` is the width of a line, whose ``outline`` is then only its course.
        """
        color = el.color("color")
        blur = el.number("blur", 0, low=0, high=1000)
        if "stroke_width" in el.raw and "stroke" not in el.raw:
            self.out.warnings.append(f"{el.where}: 'stroke_width' does nothing without 'stroke'")
        x, y, w, h = bounds
        margin = blur * 3
        if (
            x - margin >= self.image.width
            or y - margin >= self.image.height
            or x + w + margin <= 0
            or y + h + margin <= 0
        ):
            self.outside.append(el.where)
            return
        self.shapes.append((el.where, (x - margin, y - margin, w + 2 * margin, h + 2 * margin)))
        if self.page and not blur:
            if "to" in el.raw:
                self.page.shade(outline(0), color, el.color("to"), y, h)
            elif pen:
                self.page.line(outline(0), color, pen)
            else:
                self.page.fill(outline(0), color)
        if "to" not in el.raw and not blur:
            self.spend(el)
            self.image = draw(self.image, color, 0, 0, 0)
            return
        # Only the part the shape can reach is worth blurring.
        past = math.ceil(self.page.bleed) if self.page else 0
        left, top, right, bottom = self.region(bounds, math.ceil(margin) + 3, past)
        width, height = right - left, bottom - top
        self.spend(el, width * height * (BLUR_COST if blur else 4))
        layer = AIImage.new(width, height, CLEAR)
        if "to" in el.raw:
            cover = draw(layer, (255, 255, 255, 255), left, top, 0).to_numpy(copy=False)
            rows = np.arange(top, bottom, dtype=np.float32)
            t = np.clip((rows - y) / max(h, 1), 0, 1)[:, None]
            start, end = np.float32(color), np.float32(el.color("to"))
            ramp = start + (end - start) * t
            pixels = np.empty((height, width, 4), np.uint8)
            pixels[..., :3] = np.rint(ramp[:, None, :3])
            pixels[..., 3] = np.rint(cover[..., 3] * (ramp[:, 3:] / np.float32(255)))
            layer = AIImage.from_numpy(pixels)
        else:
            layer = draw(layer, color, left, top, 0)
        if blur:
            layer = layer.blur(blur)
            if self.page:
                self.page.image(layer, (left, top, width, height))
        self.image = self.image.alpha_composite(layer, left, top)

    def turn(
        self, el: _Element, bounds: Box, draw: _Draw, outline: _Outline
    ) -> tuple[Box, _Draw, _Outline]:
        """The same shape after the element's 'rotate'."""
        angle = el.number("rotate", 0)
        if not angle:
            return bounds, draw, outline
        x, y, w, h = bounds
        middle = (x + w / 2, y + h / 2)

        def path(inset: float) -> _path.Path:
            return _path.turned(_path.read(outline(inset)), angle, middle)

        def turned(img: AIImage, color: RGBA, dx: int, dy: int, inset: float) -> AIImage:
            shifted = _path.operators(_path.moved(path(inset), 1, -dx, -dy))
            return AIImage(img._core.draw_path(shifted, color))

        return _path.bounds(path(0)), turned, lambda inset: _path.operators(path(inset))

    def stroke(self, el: _Element, bounds: Box, draw: _Draw, outline: _Outline) -> None:
        """Outline just inside the edge, made by cutting a smaller copy out."""
        if "stroke" not in el.raw:
            return
        width = el.number("stroke_width", 2, low=0.1)
        r, g, b, a = el.color("stroke")
        left, top, right, bottom = self.region(bounds, 2)
        if left >= right or top >= bottom:
            return
        # Anything finer rounds down to nothing at all.
        width = max(width, 0.25)
        if self.page:
            self.page.outline(outline(0), outline(width), (r, g, b, a))
        self.spend(el, (right - left) * (bottom - top) * 8)
        layer = AIImage.new(right - left, bottom - top, CLEAR)
        white = (255, 255, 255, 255)
        outer = draw(layer, white, left, top, 0).to_numpy(copy=False)[..., 3].astype(np.int16)
        inner = draw(layer, white, left, top, width).to_numpy(copy=False)[..., 3]
        pixels = np.empty((*outer.shape, 4), np.uint8)
        pixels[...] = (r, g, b, 0)
        pixels[..., 3] = np.clip(outer - inner, 0, 255).astype(np.uint16) * a // 255
        self.image = self.image.alpha_composite(AIImage.from_numpy(pixels), left, top)

    def points(self, el: _Element, least: int) -> list[tuple[float, float]]:
        points = el.points(least)
        self.corners += len(points)
        if len(points) > MAX_POINTS or self.corners > MAX_TOTAL_POINTS:
            raise el.fail(
                f"too many points after smoothing; the limits are {MAX_POINTS} for one "
                f"element and {MAX_TOTAL_POINTS} for the scene"
            )
        return points

    def rect(self, el: _Element) -> None:
        x, y, w, h = (round(v) for v in el.box())
        w, h = max(w, 1), max(h, 1)
        radius = el.number("radius", 0, low=0)

        def draw(img: AIImage, color: RGBA, dx: int, dy: int, i: float) -> AIImage:
            if w <= 2 * i or h <= 2 * i:
                return img
            return img.draw_rounded_rect(
                x + i - dx, y + i - dy, w - 2 * i, h - 2 * i, max(radius - i, 0), color
            )

        def outline(i: float) -> str:
            if w <= 2 * i or h <= 2 * i:
                return ""
            return pdf.rounded(x + i, y + i, w - 2 * i, h - 2 * i, max(radius - i, 0))

        form = self.turn(el, (x, y, w, h), draw, outline)
        self.shape(el, *form)
        self.stroke(el, *form)

    def circle(self, el: _Element) -> None:
        cx, cy = el.numbers("center", 2)
        radius = el.number("radius", low=0.1)

        def draw(img: AIImage, color: RGBA, dx: int, dy: int, inset: float) -> AIImage:
            if inset >= radius:
                return img
            return img.draw_circle(cx - dx, cy - dy, radius - inset, color)

        def outline(inset: float) -> str:
            return "" if inset >= radius else pdf.circle(cx, cy, radius - inset)

        box = (cx - radius, cy - radius, 2 * radius, 2 * radius)
        self.shape(el, box, draw, outline)
        self.stroke(el, box, draw, outline)

    def star(self, el: _Element) -> None:
        cx, cy = el.numbers("center", 2)
        radius = el.number("radius", low=0.1)
        tips = int(el.number("tips", 5, low=3))
        inner = el.number("inner", 0.4, low=0.01)
        if tips > 100 or inner > 1:
            raise el.fail("'tips' goes up to 100 and 'inner' up to 1")
        points = []
        for i in range(tips * 2):
            r = radius if i % 2 == 0 else radius * inner
            angle = math.pi * (i / tips - 0.5)
            points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
        box = (cx - radius, cy - radius, 2 * radius, 2 * radius)
        self.outline(el, points, box)

    def polygon(self, el: _Element) -> None:
        points = self.points(el, 3)
        self.outline(el, points, _bounds(points))

    def outline(self, el: _Element, points: list[tuple[float, float]], box: Box) -> None:
        def draw(img: AIImage, color: RGBA, dx: int, dy: int, _: float) -> AIImage:
            return img.draw_polygon([(x - dx, y - dy) for x, y in points], color)

        self.shape(el, *self.turn(el, box, draw, lambda _: pdf.polygon(points)))

    def line(self, el: _Element) -> None:
        points = self.points(el, 2)
        width = el.number("width", 2, low=0.1)
        x, y, w, h = _bounds(points)
        if angle := el.number("rotate", 0):
            steps: _path.Path = [("l", (p,)) for p in points]
            steps = _path.turned(steps, angle, (x + w / 2, y + h / 2))
            points = [p for _, (p,) in steps]
            x, y, w, h = _bounds(points)
        bounds = (x - width / 2, y - width / 2, w + width, h + width)

        def draw(img: AIImage, color: RGBA, dx: int, dy: int, _: float) -> AIImage:
            return img.draw_line([(px - dx, py - dy) for px, py in points], color, width)

        self.shape(el, bounds, draw, lambda _: pdf.polygon(points, closed=False), width)

    def icon(self, el: _Element) -> None:
        style = el.choice("style", "fill", _icons.STYLES)
        name = el.string("name")
        try:
            data = _icons.shape(name, style)
        except KeyError as e:
            near = f"; close to it: {e.args[0]}" if e.args[0] else ""
            raise el.fail(f"no icon {_repr.repr(name)}{near}") from None
        self.vector(el, _path.parse(data), (0, 0, _icons.SIDE, _icons.SIDE))

    def path(self, el: _Element) -> None:
        try:
            path = _path.parse(el.string("d"))
        except ValueError as e:
            raise el.fail(str(e)) from None
        view = el.numbers("view", 4) if "view" in el.raw else _path.bounds(path)
        if view[2] < 0 or view[3] < 0 or max(view[2:]) <= 0:
            raise el.fail("'view' is [x, y, width, height] and needs a positive size")
        self.vector(el, path, view)

    def vector(self, el: _Element, path: _path.Path, view: Sequence[float]) -> None:
        """Fit the part of a path within ``view`` into the element's box."""
        self.corners += len(path)
        if len(path) > MAX_POINTS or self.corners > MAX_TOTAL_POINTS:
            raise el.fail("the path has too many steps")
        x, y, w, h = el.box()
        scale = min(w / view[2] if view[2] else math.inf, h / view[3] if view[3] else math.inf)
        left = x + (w - view[2] * scale) / 2 - view[0] * scale
        top = y + (h - view[3] * scale) / 2 - view[1] * scale
        if not max(scale, abs(left), abs(top)) < 1e7:
            raise el.fail("'box' is too large for this path")
        placed = _path.moved(path, scale, left, top)

        def draw(img: AIImage, color: RGBA, dx: int, dy: int, _: float) -> AIImage:
            shifted = _path.operators(_path.moved(placed, 1, -dx, -dy))
            return AIImage(img._core.draw_path(shifted, color))

        form = self.turn(el, _path.bounds(placed), draw, lambda _: _path.operators(placed))
        self.shape(el, *form)

    def picture(self, el: _Element) -> None:
        x, y, w, h = (round(v) for v in el.box())
        path = self.find(el, el.string("path"))
        fit = el.choice("fit", "contain", ("contain", "cover"))
        opacity = el.number("opacity", 1, low=0)
        if opacity > 1:
            raise el.fail("'opacity' goes from 0 to 1")
        radius = el.number("radius", 0, low=0)
        angle = el.number("rotate", 0)
        fx, fy = el.numbers("focus", 2) if "focus" in el.raw else (0.5, 0.5)
        if not (0 <= fx <= 1 and 0 <= fy <= 1):
            raise el.fail("'focus' is [x, y], each from 0 to 1")
        if "focus" in el.raw and fit != "cover":
            self.out.warnings.append(f"{el.where}: 'focus' does nothing without 'fit': 'cover'")
        if not 0 < max(w, h) <= MAX_SIDE or min(w, h) < 1:
            raise el.fail("'box' is too large or too small for a picture")
        try:
            if path.stat().st_size > MAX_PICTURE_BYTES:
                raise el.fail(f"picture file is larger than {MAX_PICTURE_BYTES >> 20} MiB")
            src = AIImage.open(path, max_pixels=MAX_PICTURE_PIXELS)
        except SceneError:
            raise
        except (OSError, ValueError) as e:
            raise el.fail(str(e)) from None
        self.spend(el, src.width * src.height * DECODE_COST + w * h * 4)
        if "duotone" in el.raw:
            self.spend(el, src.width * src.height * DECODE_COST)
            src = _duotone(src, *self.tones(el))
        full = src if self.page else None  # not kept longer than it is needed
        if fit == "cover":
            if (fx, fy) != (0.5, 0.5):
                scale = max(w / src.width, h / src.height)
                part = (
                    max(1, min(src.width, round(w / scale))),
                    max(1, min(src.height, round(h / scale))),
                )
                spare = (src.width - part[0], src.height - part[1])
                src = src.crop(round(spare[0] * fx), round(spare[1] * fy), *part)
            src = src.resize(w, h, fit="cover")
        else:
            scale = min(w / src.width, h / src.height)
            size = max(1, round(src.width * scale)), max(1, round(src.height * scale))
            src = src.resize(*size)
            x, y = x + (w - size[0]) // 2, y + (h - size[1]) // 2
        if radius or opacity < 1:
            self.spend(el, src.width * src.height * DECODE_COST)
            src = _faded(src, radius, opacity)
        left, top = x, y
        cx, cy = x + src.width / 2, y + src.height / 2
        w, h = src.size
        if angle:
            w, h = _turned_size(src, angle)
            x, y = round(cx - w / 2), round(cy - h / 2)
        if x >= self.image.width or y >= self.image.height or x + w <= 0 or y + h <= 0:
            self.outside.append(el.where)
            return
        if self.page and full is not None:
            sides = (src.width / full.width, src.height / full.height)
            grow = max(sides) if fit == "cover" else min(sides)
            wide, high = full.width * grow, full.height * grow
            spot = (left + (src.width - wide) * fx, top + (src.height - high) * fy, wide, high)
            clip = pdf.rounded(left, top, src.width, src.height, radius)
            if angle:
                clip = _path.operators(_path.turned(_path.read(clip), angle, (cx, cy)))
            with path.open("rb") as f:
                photo = f.read(3) == b"\xff\xd8\xff"
            self.page.image(
                full, spot, clip, opacity, photo and "duotone" not in el.raw, turn=angle,
                about=(cx, cy),
            )
        self.shapes.append((el.where, (x, y, w, h)))
        if angle:
            # Only what lands on the picture is worth turning.
            window = (
                max(0, -x), max(0, -y),
                min(w, self.image.width - x), min(h, self.image.height - y),
            )
            self.spend(el, (window[2] - window[0]) * (window[3] - window[1]) * TURN_COST)
            src = _turned(src, angle, window)
            x, y = x + window[0], y + window[1]
        self.image = self.image.alpha_composite(src, x, y)

    def tones(self, el: _Element) -> tuple[RGBA, RGBA]:
        pair = el.raw["duotone"]
        if not isinstance(pair, Sequence) or isinstance(pair, str) or len(pair) != 2:
            raise el.fail("'duotone' is [colour of the dark parts, colour of the light parts]")
        sub = _Element({"dark": pair[0], "light": pair[1]}, f"{el.where}: duotone")
        return sub.color("dark"), sub.color("light")

    def qr(self, el: _Element) -> None:
        x, y, w, h = el.box()
        text = el.string("text")
        dark, light = el.color("color", "#000000"), el.color("background", "#FFFFFF")
        if not text:
            raise el.fail("'text' is empty")
        if dark[3] < 255 or light[3] < 255:
            raise el.fail("a QR code needs solid colours")
        self.count(el, text)
        try:
            side, modules = _core.qr_modules(text)
        except ValueError as e:
            raise el.fail(str(e)) from None
        # Four modules of margin on each side are part of the standard.
        cells = side + 8
        scale = int(min(w, h)) // cells
        if scale < 1:
            raise el.fail(f"'box' is too small for this QR code, which needs {cells} px a side")
        if min(w, h) > MAX_SIDE:
            raise el.fail("'box' is too large")
        if scale < 3:
            self.out.warnings.append(
                f"{el.where}: its squares are only {scale} px, too fine for many phones; "
                f"make the box at least {cells * 3} px or shorten the text"
            )
        a, b = (_luminance(np.array(c[:3], np.float64)) for c in (dark, light))
        if (b + 0.05) / (a + 0.05) < 4:
            self.out.warnings.append(
                f"{el.where}: phones need a dark 'color' on a much lighter 'background'"
            )
        grid = np.pad(np.frombuffer(modules, np.uint8).reshape(side, side), 4)
        squares, grid = grid, grid.repeat(scale, 0).repeat(scale, 1)
        pixels = np.where(grid[..., None] == 1, np.uint8(dark[:3]), np.uint8(light[:3]))
        size = cells * scale
        left, top = round(x + (w - size) / 2), round(y + (h - size) / 2)
        if left < 0 or top < 0 or left + size > self.image.width or top + size > self.image.height:
            self.out.warnings.append(f"{el.where}: runs off the edge, so it will not scan")
        if self.page:
            self.page.fill(pdf.rounded(left, top, size, size), light)
            self.page.fill(pdf.modules(squares, left, top, scale), dark)
        self.spend(el, size * size * 4)
        self.image = self.image.alpha_composite(AIImage.from_numpy(pixels), left, top)
        bounds = (float(left), float(top), float(size), float(size))
        self.shapes.append((el.where, bounds))
        l, t, r, b_ = self.region(bounds, 0)
        if l < r and t < b_:
            step = math.ceil(size / 200)
            where = slice(t, b_, step), slice(l, r, step)
            shown = self.image.to_numpy(copy=False)[where]
            mask = np.ones(shown.shape[:2], bool)
            self.inks.append(_Ink(el.where, bounds, len(self.shapes), where, mask, shown[mask]))

    def seal(self, el: _Element) -> None:
        """A visible mark that leads to the page where the seal can be checked."""
        x, y, w, h = el.box()
        url = el.string("url")
        if "{id}" not in url or not url.startswith("https://"):
            raise el.fail("'url' must be an https address containing {id}")
        if self.seal_id is None:
            raise el.fail("this mark says the picture is sealed; draw it with --seal")
        color = el.string("color", "#14181F")
        background = el.string("background", "#FFFFFF")
        label = el.string("label", "Sealed")
        pad = h * 0.08

        def part(kind: str, **keys: Any) -> _Element:
            sub = _Element(keys, el.where)
            sub.check_keys(REQUIRED[kind], OPTIONAL[kind])
            return sub

        radius = el.number("radius", h * 0.08, low=0)
        self.rect(part("rect", box=[x, y, w, h], color=background, radius=radius))
        side = min(w, h) - 2 * pad
        text = url.replace("{id}", self.seal_id)
        code = [x + pad, y + pad, side, side]
        self.qr(part("qr", text=text, box=code, color=color, background=background))
        left, room = x + pad + side, w - side - 3 * pad
        if room < h * 0.5:
            return
        words = {"color": color, "box": [left, y + h * 0.2, room, h * 0.34]}
        big = h * 0.24
        if label.strip():
            big = max(1.0, min(big, big * room / (measure_text(label, big, font="bold")[0] + 1)))
        self.text(part("text", text=label, font="bold", size=big, valign="bottom", **words))
        # The id goes on two lines where one would be too small to read.
        narrow = room < h * 1.4
        words["box"] = [left, y + h * 0.56, room, h * 0.36]
        halves = [self.seal_id[:8], self.seal_id[8:]]
        spaced = ("\n" if narrow else " ").join(halves).strip()
        small = min(h * 0.13, room / (5.2 if narrow else 10.6))
        self.text(part("text", text=spaced, font="mono", size=small, **words))

    def stack(self, el: _Element) -> None:
        stack.Stack(self, el).draw()

    # Charts

    def assemble(self, el: _Element, parts: list[dict[str, Any]]) -> None:
        draw = {"text": self.text, "rect": self.rect, "circle": self.circle, "line": self.line}
        for part in parts:
            draw[part["type"]](_Element(part, el.where))

    def bars(self, el: _Element) -> None:
        self.assemble(el, chart.bars(el, self.font(el, "sans")))

    def lines(self, el: _Element) -> None:
        self.assemble(el, chart.lines(el, self.font(el, "sans")))

    def table(self, el: _Element) -> None:
        head = self.font(el, "bold", "head_font")
        self.assemble(el, chart.table(el, self.font(el, "sans"), head))

    # Text

    def count(self, el: _Element, text: str) -> None:
        self.letters += len(text)
        if len(text) > MAX_TEXT or self.letters > MAX_TOTAL_TEXT:
            raise el.fail(
                f"too much text; the limits are {MAX_TEXT} characters for one element "
                f"and {MAX_TOTAL_TEXT} for the scene"
            )

    def letter(
        self,
        el: _Element,
        name: str,
        box: Box,
        texts: Sequence[tuple[str, str]],
        draw: Callable[[], AIImage],
    ) -> None:
        """Draw text that has been placed, and remember what it looked like."""
        absent = "".join(missing_characters(text, font=font) for text, font in texts)
        if absent:
            shown = ", ".join(repr(c) for c in absent[:8]) + (", ..." if absent[8:] else "")
            self.out.warnings.append(
                f"{name}: the font cannot draw {shown}, so the text is wrong; "
                "use a font that has these characters, or remove them"
            )
        self.spend(el)
        before, self.image = self.image, draw()
        left, top, right, bottom = self.region(box, 1)
        if left >= right or top >= bottom:
            return
        step = math.ceil(math.sqrt((right - left) * (bottom - top) / 40_000))
        where = slice(top, bottom, step), slice(left, right, step)
        new = self.image.to_numpy(copy=False)[where]
        mask = _differs(new, before.to_numpy(copy=False)[where])
        if mask.any():
            self.inks.append(_Ink(name, box, len(self.shapes), where, mask, new[mask]))

    def check_covered(self) -> None:
        """Report text that something drawn later has hidden."""
        final = self.image.to_numpy(copy=False)
        for ink in self.inks:
            gone = _differs(final[ink.where][ink.mask], ink.pixels).mean()
            if gone <= 0.03:
                continue
            x, y, w, h = ink.box
            over = [
                where
                for where, (sx, sy, sw, sh) in self.shapes[ink.after :]
                if sx < x + w and x < sx + sw and sy < y + h and y < sy + sh
            ]
            if over:
                more = f" and {len(over) - 3} more" if len(over) > 3 else ""
                self.out.warnings.append(
                    f"{ink.name}: covered by {', '.join(over[:3])}{more}, drawn after it"
                )

    def check_bleed(self) -> None:
        """Report shapes that stop right at the edge, where a cut shows paper."""
        past = self.page.bleed if self.page else 0
        if past < 1:
            return
        width, height = self.image.size
        for where, (x, y, w, h) in self.shapes:
            gaps = {"left": x, "top": y, "right": width - x - w, "bottom": height - y - h}
            short = [side for side, gap in gaps.items() if -past + 1 < gap < 1]
            if short:
                self.out.warnings.append(
                    f"{where}: reaches the {' and '.join(short)} edge; "
                    f"carry it {math.ceil(past)} px further for the bleed"
                )

    def setting(self, el: _Element) -> _Setting:
        text = el.string("text").replace(_MARK, "")
        font, mark_font, plain = self.font(el, "sans"), None, text
        if "mark" in el.raw:
            mark_font = self.font(el.part("mark", ("color", "font")), font)
            if text.count("**") % 2:
                raise el.fail("'text' has a ** without a partner")
            plain, text = text.replace("**", ""), text.replace("**", _MARK)
        return _Setting(
            text,
            plain,
            font,
            mark_font,
            el.number("line_height", 1, low=0.5),
            el.number("tracking", 0, low=-2000, high=2000),
            lambda letters: self.measured(el, letters),
        )

    def text(self, el: _Element) -> None:
        x, y, w, h = el.box()
        wanted = el.number("size", low=1)
        color = el.color("color")
        align = cast(Align, el.choice("align", "left", ("left", "center", "right")))
        valign = el.choice("valign", "top", ("top", "middle", "bottom"))
        angle = el.number("rotate", 0)
        fit, balance, trim = el.flag("fit"), el.flag("balance"), el.flag("trim")
        most = el.number("lines", 1000, low=1)
        kind = self.setting(el)
        text, plain, tracking, mark_font = kind.text, kind.plain, kind.tracking, kind.mark_font
        mark_color = color
        if "mark" in el.raw:
            mark = el.part("mark", ("color", "font"))
            if "color" in mark.raw:
                mark_color = mark.color("color")
            if _MARK not in text:
                self.out.warnings.append(f"{el.where}: 'mark' does nothing without **words** in 'text'")
        self.count(el, plain)
        leading = kind.leading
        if wanted > 2000 or leading > 10:
            raise el.fail("'size' goes up to 2000 and 'line_height' up to 10")
        if not plain.strip():
            return
        if tracking < -wanted / 4:
            self.out.warnings.append(f"{el.where}: 'tracking' is so tight that letters collide")
        face, other = kind.face, kind.other

        def fits(size: float) -> bool:
            # A word that would have to be broken counts as not fitting.
            if kind.longest(size) > w:
                return False
            tall = kind.measure(size, w)[1]
            if "lines" in el.raw and tall > (most + 0.5) * kind.pitch(size):
                return False
            return tall - (sum(kind.air(size)) if trim else 0) <= h

        size = wanted
        while size > 6 and not fits(size):
            size = max(6.0, size - max(0.5, size * 0.02))
        tw, th = kind.measure(size, w, balance)
        above, below = kind.air(size)
        body = th - above - below
        lift, tall = (above, body) if trim else (0.0, float(th))
        top = y - lift + {"top": 0.0, "middle": (h - tall) / 2, "bottom": h - tall}[valign]
        left = x + {"left": 0.0, "center": (w - tw) / 2, "right": w - tw}[align]
        name = f"{el.where} {_short(plain)}"
        if not fits(size):
            self.out.warnings.append(f"{name}: does not fit its box even at {size:g} px")
        elif size < wanted * 0.9 and not fit:
            self.out.warnings.append(
                f"{name}: shrank from {wanted:g} to {size:.0f} px to fit; "
                "enlarge the box, shorten the text, or set 'fit' if that is fine"
            )
        middle = (x + w / 2, y + h / 2)

        def turned(box: Box) -> Box:
            if not angle:
                return box
            return _path.bounds(_path.turned(_path.read(pdf.rounded(*box)), angle, middle))

        letters = turned((left, top + above, tw, body))
        inner = turned((left, top, tw, th))
        def outline(marked: bool | None) -> str:
            path = _core.text_outline(
                text, x, top, size, face, w, leading, tracking, align, other, marked, balance
            )
            if angle and path:
                path = _path.operators(_path.turned(_path.read(path), angle, middle))
            return path

        parts = [(None, color)] if other is None else [(False, color), (True, mark_color)]
        two = other is not None and mark_color != color
        asked = None if fit else self.asked or wanted
        plainly = outline(False) if two else None
        self.place(name, letters, color, size, inner, asked, outline(None), plainly)
        if two and (marked_part := outline(True)):
            self.readable(f"{name}, marked part", inner, mark_color, size, marked_part)

        if self.page:
            for marked, tint in parts:
                self.page.fill(outline(marked), tint)

        def draw() -> AIImage:
            core = self.image._core
            if angle:
                for marked, tint in parts:
                    core = core.draw_path(outline(marked), tint)
                return AIImage(core)
            return AIImage(
                core.draw_text(
                    text, round(x), round(top), size, color, face, w, leading, tracking, align,
                    other, mark_color, balance,
                )
            )

        check = [(plain, kind.font)]
        if mark_font is not None:
            pieces = text.split(_MARK)
            check = [("".join(pieces[::2]), kind.font), ("".join(pieces[1::2]), mark_font)]
        self.letter(el, name, inner, check, draw)

    def pills(self, el: _Element) -> None:
        items = el.raw["items"]
        if (
            not isinstance(items, Sequence)
            or isinstance(items, str)
            or not items
            or not all(isinstance(i, str) and i.strip() for i in items)
        ):
            raise el.fail("'items' must be a list of labels")
        self.labels += len(items)
        if self.labels > MAX_LABELS:
            raise el.fail(f"at most {MAX_LABELS} labels in a scene")
        self.count(el, "".join(items))
        x, y = el.numbers("at", 2)
        size = el.number("size", low=4)
        if size > 500:
            raise el.fail("'size' goes up to 500")
        font = self.font(el, "bold")
        gap = el.number("gap", size * 0.6, low=0)
        room = el.number("max_width", max(self.image.width - x, 1), low=1)
        align = el.choice("align", "left", ("left", "center", "right"))
        fill, color = el.color("fill"), el.color("color")

        height = round(size * 2)
        for row in _pill_rows(items, size, font, gap, room):
            total = sum(width for _, width, _ in row) + gap * (len(row) - 1)
            at = x + {"left": 0.0, "center": (room - total) / 2, "right": room - total}[align]
            for item, width, th in row:
                left, top = round(at), round(y)
                self.spend(el)
                self.image = self.image.draw_rounded_rect(
                    left, top, width, height, height / 2, fill
                )
                spot = (left + size * 0.9, top + (height - th) / 2)
                if self.page:
                    self.page.fill(pdf.rounded(left, top, width, height, height / 2), fill)
                    self.page.fill(_core.text_outline(item, *spot, size, font_file(font)), color)
                box = (float(left), float(top), float(width), float(height))
                letters = (spot[0], spot[1], width - size * 1.8, float(th))
                name = f"{el.where} {_short(item)}"
                self.shapes.append((el.where, box))
                self.place(name, box, color, size, letters)
                draw = partial(
                    self.image.draw_text,
                    item,
                    round(spot[0]),
                    round(spot[1]),
                    size,
                    color,
                    font=font,
                )
                self.letter(el, name, letters, [(item, font)], draw)
                at += width + gap
            y += height + gap

    def place(
        self,
        name: str,
        box: Box,
        color: RGBA,
        size: float,
        inner: Box | None = None,
        asked: float | None = None,
        shape: str = "",
        colored: str | None = None,
    ) -> None:
        """Record a piece of text, and check it against the picture so far.

        ``box`` is the space it takes up, ``inner`` the part the letters cover.
        ``shape`` is their outline, and ``colored`` that of the letters in ``color``, if
        others have another one.
        """
        x, y, w, h = box
        self.sizes.append((name, size))
        width, height = self.image.size
        shrunk = f" (asked {asked:g})" if asked and size < asked else ""
        self.out.layout.append(
            f"{name}: {size:.0f} px{shrunk} at x={x:.0f} y={y:.0f} {w:.0f}x{h:.0f}"
        )
        if x < -1 or y < -1 or x + w > width + 1 or y + h > height + 1:
            self.out.warnings.append(f"{name}: runs off the edge of the picture")
        hit = self.touched(shape) if shape else set[int]()
        for i, (other, (ox, oy, ow, oh)) in enumerate(self.texts):
            # Line boxes include some air, so they may touch without colliding.
            slack = min(h, oh) * 0.18
            if min(x + w, ox + ow) - max(x, ox) > 2 and (
                min(y + h, oy + oh) - max(y, oy) > slack
            ):
                self.out.warnings.append(f"{name}: overlaps {other}")
            elif i in hit:
                self.out.warnings.append(f"{name}: its letters run into those of {other}")
        self.texts.append((name, box))

        if colored != "":
            self.readable(name, inner or box, color, size, colored or shape)

    def letters_of(self, shape: str) -> tuple[int, int, np.ndarray[Any, Any]] | None:
        """Left, top and a mask of an outline, where it is inside the picture."""
        path = _path.read(shape)
        x, y, w, h = _path.bounds(path)
        left, top = max(0, math.floor(x)), max(0, math.floor(y))
        right = min(self.image.width, math.ceil(x + w))
        bottom = min(self.image.height, math.ceil(y + h))
        if left >= right or top >= bottom:
            return None
        sheet = AIImage.new(right - left, bottom - top, CLEAR)
        moved = _path.operators(_path.moved(path, 1, -left, -top))
        drawn = sheet._core.draw_path(moved, (255, 255, 255, 255)).to_numpy(False)
        return left, top, drawn[..., 3] > 127

    def touched(self, shape: str) -> set[int]:
        """Which earlier texts have letters where these are. Remembers these, too."""
        letters = self.letters_of(shape)
        if letters is None:
            return set()
        left, top, mask = letters
        step = self.grid
        mask = mask[-top % step :: step, -left % step :: step]
        row, column = -(-top // step), -(-left // step)
        spot = self.taken[row : row + mask.shape[0], column : column + mask.shape[1]]
        found, count = np.unique(spot[mask], return_counts=True)
        spot[mask] = len(self.texts)
        # A few pixels are only edges that meet.
        return {int(i) for i, n in zip(found, count) if i >= 0 and n * step * step >= 12}

    def readable(self, name: str, box: Box, color: RGBA, size: float, shape: str = "") -> None:
        """Check that text in this colour stands out from what is behind it."""
        x, y, w, h = box
        pixels = self.image.to_numpy(copy=False)
        if shape:
            letters = self.letters_of(shape)
            if letters is None:
                return
            left, top, mask = letters
            area = pixels[top : top + mask.shape[0], left : left + mask.shape[1]][mask]
        else:
            left, top = max(0, math.floor(x)), max(0, math.floor(y))
            area = pixels[
                top : max(top, math.ceil(y + h)), left : max(left, math.ceil(x + w))
            ]
        if area.shape[-1] == 4:
            # What will show through a transparent background is anyone's guess.
            area = area[area[..., 3] >= 128]
        area = area[..., :3]
        if area.size == 0:
            return
        # The worst part of the background decides, not the average: enough of it to
        # hide one letter of a short line.
        flat = area.reshape(-1, 3)[:: max(1, area.size // 30000)].astype(np.float64)
        alpha = color[3] / 255
        ink = np.array(color[:3]) * alpha + flat * (1 - alpha)
        a, b = _luminance(ink), _luminance(flat)
        ratios = (np.maximum(a, b) + 0.05) / (np.minimum(a, b) + 0.05)
        worst = float(np.percentile(ratios, 5 if shape else 10))
        needed = 3.0 if size >= 24 else 4.5
        if worst < needed:
            self.out.warnings.append(
                f"{name}: hard to read, contrast {worst:.1f} where {needed:g} is needed"
            )


def _pill_rows(
    items: Sequence[str], size: float, font: str, gap: float, room: float
) -> list[list[tuple[str, int, int]]]:
    """Which labels go on which row, each with its width and the height of its text."""
    rows: list[list[tuple[str, int, int]]] = [[]]
    used = 0.0
    for item in items:
        tw, th = measure_text(item, size, font=font)
        width = round(tw + size * 1.8)
        if rows[-1] and used + width > room:
            rows.append([])
            used = 0.0
        rows[-1].append((item, width, th))
        used += width + gap
    return rows


def _differs(a: np.ndarray[Any, Any], b: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Where two sets of pixels are clearly different colours."""
    return cast("np.ndarray[Any, Any]", np.abs(a.astype(np.int16) - b).max(axis=-1) > 60)


def _luminance(rgb: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    c = rgb / 255
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return cast("np.ndarray[Any, Any]", linear @ np.array([0.2126, 0.7152, 0.0722]))


def _duotone(image: AIImage, dark: RGBA, light: RGBA) -> AIImage:
    """The picture in shades from ``dark`` to ``light``."""
    arr = image.to_numpy(copy=False)
    grey = (arr[..., :3] @ np.array([54, 183, 19], np.uint32)) >> 8
    t = np.arange(256)[:, None] / 255
    ramp = np.rint(np.array(dark[:3]) * (1 - t) + np.array(light[:3]) * t).astype(np.uint8)
    out = ramp[np.minimum(grey, 255)]
    return AIImage.from_numpy(np.dstack([out, arr[..., 3]]) if image.channels == 4 else out)


def _faded(image: AIImage, radius: float, opacity: float) -> AIImage:
    """The picture with rounded corners, or see-through. Worked out in strips,
    to save memory."""
    w, h = image.size
    arr = image.to_numpy(copy=False)
    corner = AIImage.new(w, h, CLEAR).draw_rounded_rect(0, 0, w, h, radius, (0, 0, 0))
    shown = corner.to_numpy(copy=False)[..., 3]
    out = np.empty((h, w, 4), np.uint8)
    for top in range(0, h, STRIP):
        rows = slice(top, top + STRIP)
        alpha = arr[rows, :, 3] if image.channels == 4 else 255
        out[rows, :, :3] = arr[rows, :, :3]
        out[rows, :, 3] = np.rint(alpha * (shown[rows] / 255 * opacity))
    del corner, shown  # before the copy below
    return AIImage.from_numpy(out)


def _turned_size(image: AIImage, degrees: float) -> tuple[int, int]:
    """The size of the canvas that just holds the turned picture."""
    cos, sin = abs(math.cos(math.radians(degrees))), abs(math.sin(math.radians(degrees)))
    w, h = image.size
    return math.ceil(w * cos + h * sin - 1e-6) + 2, math.ceil(w * sin + h * cos - 1e-6) + 2


def _turned(image: AIImage, degrees: float, window: tuple[int, int, int, int]) -> AIImage:
    """The picture turned clockwise, on a transparent canvas that just holds it. Only
    ``window`` of that canvas (left, top, right, bottom) is worked out, in small squares,
    so time and memory follow what is seen and not the size of the picture."""
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    w, h = image.size
    wide, high = _turned_size(image, degrees)
    arr = image.to_numpy(copy=False)
    left, top, right, bottom = window
    out = np.zeros((bottom - top, right - left, 4), np.uint8)
    for row in range(top, bottom, STRIP):
        down = np.arange(row, min(row + STRIP, bottom), dtype=np.float32)[:, None] + 0.5 - high / 2
        for col in range(left, right, STRIP):
            across = np.arange(col, min(col + STRIP, right), dtype=np.float32) + 0.5 - wide / 2
            x = cos * across + sin * down + w / 2 + 0.5
            y = cos * down - sin * across + h / 2 + 0.5
            seen = (x > 0) & (y > 0) & (x < w + 1) & (y < h + 1)
            if not seen.any():
                continue
            x, y = x[seen], y[seen]
            i, j = np.minimum(x.astype(np.intp), w), np.minimum(y.astype(np.intp), h)
            u, v = (x - i)[:, None], (y - j)[:, None]
            # The piece of the picture under this square, with a clear margin for soft edges.
            i0, j0 = int(i.min()), int(j.min())
            piece = arr[max(j0 - 1, 0) : j.max() + 1, max(i0 - 1, 0) : i.max() + 1]
            src = np.zeros((int(j.max()) - j0 + 2, int(i.max()) - i0 + 2, 4), np.float32)
            at = src[int(j0 == 0) :, int(i0 == 0) :][: len(piece), : piece.shape[1]]
            # Colours count by their opacity.
            at[..., 3:] = piece[..., 3:] if image.channels == 4 else 255
            at[..., :3] = piece[..., :3] * (at[..., 3:] / np.float32(255))
            i, j = i - i0, j - j0
            mix = (src[j, i] * (1 - u) + src[j, i + 1] * u) * (1 - v)
            mix += (src[j + 1, i] * (1 - u) + src[j + 1, i + 1] * u) * v
            solid = np.maximum(mix[:, 3:], 1e-3) / 255
            mix[:, :3] = np.minimum(mix[:, :3] / solid, 255)
            out[row - top : row - top + STRIP, col - left : col - left + STRIP][seen] = np.rint(mix)
    return AIImage.from_numpy(out)


def _bounds(points: Sequence[tuple[float, float]]) -> Box:
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _curve(points: list[tuple[float, float]], closed: bool) -> list[tuple[float, float]]:
    """A rounded path through every point (Catmull-Rom)."""
    n = len(points)
    if n < 3:
        return points
    out = []
    for i in range(n if closed else n - 1):
        at = [i + k if closed else min(max(i + k, 0), n - 1) for k in (-1, 0, 1, 2)]
        p, a, b, q = (points[j % n] for j in at)
        steps = min(64, max(2, math.ceil(math.dist(a, b) / 4)))
        for t in (s / steps for s in range(steps)):
            weights = (
                (-t + 2 * t**2 - t**3) / 2,
                (2 - 5 * t**2 + 3 * t**3) / 2,
                (t + 4 * t**2 - 3 * t**3) / 2,
                (t**3 - t**2) / 2,
            )
            out.append(
                (
                    sum(w * v[0] for w, v in zip(weights, (p, a, b, q))),
                    sum(w * v[1] for w, v in zip(weights, (p, a, b, q))),
                )
            )
    return out if closed else [*out, points[-1]]


def _short(text: str) -> str:
    line = " ".join(text.split())
    return repr(line if len(line) <= 28 else line[:27] + "…")


def _background(top: _Element, width: int, height: int, page: pdf.Page | None) -> AIImage:
    spec = top.raw["background"]
    if isinstance(spec, str):
        color = top.color("background")
        image = AIImage.new(width, height, color)
        if page:
            page.backdrop(color, color)
        opaque = color[3] == 255
    else:
        el = _Element(spec, "background")
        el.check_keys(("from", "to"), ("angle",))
        start, end = el.color("from"), el.color("to")
        angle = el.number("angle", 90)
        image = AIImage.gradient(width, height, start, end, angle)
        if page:
            page.backdrop(start, end, angle)
        opaque = start[3] == end[3] == 255
    return image.to_rgb() if opaque else image


def _motion(el: _Element, key: str, read: Callable[[Any], _T]) -> _T | None:
    if el.raw.get(key) is None:
        return None
    try:
        return read(el.raw[key])
    except motion.MotionError as e:
        raise el.fail(str(e)) from None


def _film(
    r: _Renderer,
    backdrop: AIImage,
    parts: Sequence[tuple[_Element, motion.Entrance | None]],
    plan: motion.Plan,
) -> bytes:
    """Draw each moving element on its own, and those between them together."""
    moving = sum(enter is not None for _, enter in parts)
    if backdrop.width * backdrop.height > motion.MAX_PIXELS:
        raise motion.MotionError(
            f"an animation goes up to {motion.MAX_PIXELS} pixels; "
            f"this is {backdrop.width}x{backdrop.height}"
        )
    if moving > motion.MAX_MOVING:
        raise motion.MotionError(f"at most {motion.MAX_MOVING} elements can move, got {moving}")
    if not moving:
        r.out.warnings.append("scene: nothing moves; give elements an 'enter'")
    words = [enter for el, enter in parts if el.raw["type"] in ("text", "pills", "stack")]
    if words and all(words):
        r.out.warnings.append(
            "scene: the first frame has no text, and many places show only that frame; "
            "leave the most important text without 'enter'"
        )
    clear = AIImage.new(backdrop.width, backdrop.height, CLEAR)
    layers: list[motion.Layer] = []
    for enter, run in groupby(parts, key=lambda part: part[1] and id(part[0])):
        brush = _Renderer(clear, Path(r.base), r.folders[1:], r.seal_id)
        brush.work = r.work
        for el, when in run:
            brush.spend(el, backdrop.width * backdrop.height * 4)
            brush.items = brush.planned = 0
            brush.draw(el)
        r.work = brush.work
        layer = motion.Layer.cut(brush.image, when)
        if layer:
            layers.append(layer)
    return motion.film(backdrop, layers, plan)


def render(
    scene: Mapping[str, Any],
    *,
    base: str | Path = ".",
    allow: Sequence[str | Path] = (),
    flatten: tuple[int, int, int] | None = None,
    seal_id: str | None = None,
    brand: Brand | None = None,
    paper: pdf.Paper | None = None,
    animate: bool = False,
) -> Rendered:
    """Draw a scene. Font and picture paths are relative to ``base``.

    Files outside ``base`` are refused, except in the folders listed in ``allow``
    and, for fonts, the system's own font folders. ``flatten`` is the colour to
    put behind a transparent background, for formats that have no transparency.
    ``seal_id`` is the id a "seal" element shows; pass the same one to
    :func:`kxco_blazon.seal.seal` afterwards.
    ``brand`` supplies what ``$`` names stand for, and its rules are enforced.
    ``paper`` also makes the picture a PDF, in the result's ``pdf``, and ``animate`` an
    animated GIF, in its ``gif``.

    Raises :class:`SceneError` if the scene is malformed. Anything that can be
    drawn but looks wrong is listed in the result's ``warnings`` instead.
    """
    top = _Element(scene, "scene")
    if "fields" in scene:
        raise top.fail("this is a template; fill it in first (--set name=value)")
    if "versions" in scene:
        raise top.fail("the scene has several versions; pick one with template.versions()")
    top.check_keys(("size", "background", "elements"), ("animation", "about", "look"))
    width, height = (round(v) for v in top.numbers("size", 2))
    if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE):
        raise top.fail(f"'size' is [width, height], each from 1 to {MAX_SIDE}")
    if width * height > MAX_PIXELS:
        raise top.fail(f"{width}x{height} is too large; the limit is {MAX_PIXELS} pixels")
    elements = scene["elements"]
    if not isinstance(elements, Sequence) or isinstance(elements, str):
        raise top.fail("'elements' must be a list")
    if len(elements) > MAX_ELEMENTS:
        raise top.fail(f"at most {MAX_ELEMENTS} elements, got {len(elements)}")

    try:
        # Checked even where the kit decides, so that a scene is not right only by luck.
        plain = PLAIN.with_look(scene.get("look", {}))
        kit = brand or plain
        scene, broken = kit.apply(scene)
    except BrandError as e:
        raise SceneError(str(e)) from None
    if kit.folder is not None:
        allow = [*allow, kit.folder]
    top = _Element(scene, "scene")
    elements = scene["elements"]
    try:
        page = pdf.Page(width, height, paper) if paper else None
    except ValueError as e:
        raise top.fail(str(e)) from None
    if (paper or animate) and flatten is None:
        flatten = (255, 255, 255)
    image = _background(top, width, height, page)
    clear = flatten is not None and image.channels == 4
    r = _Renderer(image.to_rgb(flatten) if clear else image, Path(base), allow, seal_id, page)
    if clear:
        r.out.warnings.append(
            "background: this format has no transparency, so it was filled in; "
            "use PNG or WebP to keep it"
        )
    plan = _motion(top, "animation", motion.Plan.read) or motion.Plan()
    backdrop, parts = r.image, list[tuple[_Element, motion.Entrance | None]]()
    for i, raw in enumerate(elements):
        if raw is SKIP:
            continue
        el = _Element(raw, f"elements[{i}]")
        kind = el.string("type", "")
        if kind not in REQUIRED:
            raise el.fail(f"unknown type {kind!r}; use one of {', '.join(REQUIRED)}")
        note = raw.get("note")
        el.where = f"elements[{i}] ({kind}{', ' + _short(str(note)) if note else ''})"
        el.check_keys(REQUIRED[kind], OPTIONAL[kind])
        parts.append((el, _motion(el, "enter", motion.Entrance.read)))
        r.draw(el)
    smallest = float(kit.rules.get("min_text", 0))
    for name, size in r.sizes:
        if size < smallest:
            broken.append(f"{name}: {size:.0f} px, and {kit.name} text is at least {smallest:g} px")
    if broken:
        more = f"\n  and {len(broken) - 20} more" if len(broken) > 20 else ""
        raise SceneError(f"not in the {kit.name} style:\n  " + "\n  ".join(broken[:20]) + more)
    r.check_covered()
    if r.outside:
        more = f" and {len(r.outside) - 3} more" if r.outside[3:] else ""
        lies = "lie" if r.outside[1:] else "lies"
        r.out.warnings.append(f"{', '.join(r.outside[:3])}{more}: {lies} completely outside the picture")
    r.out.image = r.image
    if page:
        r.check_bleed()
        r.out.pdf = page.to_bytes()
    if animate:
        try:
            r.out.gif = _film(r, backdrop, parts, plan)
        except motion.MotionError as e:
            raise top.fail(str(e)) from None
    return r.out
