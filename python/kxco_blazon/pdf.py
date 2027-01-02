"""PDF pages for print. Shapes, letters and QR codes are drawn as outlines, so they
stay sharp at any size; photographs, and shapes with ``blur``, are stored as pixels.

Coordinates here are the scene's, with y downwards.
"""

from __future__ import annotations

import math
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import AIImage

__all__ = ["Page", "Paper", "circle", "length", "polygon", "rounded"]

RGBA = tuple[int, int, int, int]
Box = tuple[float, float, float, float]

UNITS = {"mm": 72 / 25.4, "cm": 72 / 2.54, "in": 72.0, "pt": 1.0}
#: The largest page that every reader opens, and a sensible smallest, in points.
LARGEST, SMALLEST = 14400.0, 9.0
MAX_BLEED = 72.0
#: Pictures are stored at no more than this many pixels to the inch.
DENSITY = 400
CURVE = 0.5522848


def length(text: str) -> float:
    """``"210mm"`` in points. Takes mm, cm, in and pt."""
    found = re.fullmatch(r"(\d{1,6}(?:\.\d{1,6})?) ?(mm|cm|in|pt)", text.strip())
    if not found:
        raise ValueError(f"{text[:40]!r} is not a length such as 210mm, 21cm, 8.5in or 595pt")
    return float(found[1]) * UNITS[found[2]]


@dataclass
class Paper:
    """The printed size. Without a ``width``, 96 pixels are one inch.

    ``bleed`` is how far the picture carries on past the trimmed edge. Both are
    in points, see :func:`length`.
    """

    width: float | None = None
    bleed: float = 0.0


def _n(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _ops(*parts: tuple[Sequence[float], str]) -> str:
    return "".join(" ".join([*map(_n, values), op]) + "\n" for values, op in parts)


def polygon(points: Sequence[tuple[float, float]], closed: bool = True) -> str:
    first, *rest = points
    return _ops((first, "m"), *((p, "l") for p in rest)) + ("h\n" if closed else "")


def rounded(x: float, y: float, w: float, h: float, radius: float = 0) -> str:
    r = min(radius, w / 2, h / 2)
    if r <= 0:
        return _ops(((x, y, w, h), "re"))
    a, b, k = x + w, y + h, r * (1 - CURVE)
    return _ops(
        ((x + r, y), "m"),
        ((a - r, y), "l"),
        ((a - k, y, a, y + k, a, y + r), "c"),
        ((a, b - r), "l"),
        ((a, b - k, a - k, b, a - r, b), "c"),
        ((x + r, b), "l"),
        ((x + k, b, x, b - k, x, b - r), "c"),
        ((x, y + r), "l"),
        ((x, y + k, x + k, y, x + r, y), "c"),
        ((), "h"),
    )


def circle(cx: float, cy: float, radius: float) -> str:
    return rounded(cx - radius, cy - radius, 2 * radius, 2 * radius, radius)


class Page:
    """One page, filled in the order things are drawn."""

    def __init__(self, width: int, height: int, paper: Paper) -> None:
        points = width * 0.75 if paper.width is None else paper.width
        self.scale = points / width
        self.width, self.height = width, height
        if not (
            math.isfinite(points)
            and SMALLEST <= min(points, height * self.scale)
            and max(points, height * self.scale) + 2 * MAX_BLEED <= LARGEST
        ):
            raise ValueError("the printed size must be from 3 mm to 5 m a side")
        if not 0 <= paper.bleed <= MAX_BLEED:
            raise ValueError("the bleed goes from 0 to 25 mm")
        #: How far past the edge is still printed, in pixels of the scene.
        self.bleed = paper.bleed / self.scale
        self._content: list[str] = []
        self._objects: list[bytes] = []
        self._images: list[int] = []
        self._alphas: dict[int, int] = {}

    # Drawing

    def _add(self, head: str, data: bytes | None = None) -> int:
        """Store an object, compressed if it is a stream. Numbers start at 4."""
        if data is None:
            self._objects.append(f"<<{head}>>".encode("ascii"))
        else:
            if "/Filter" not in head:
                data, head = zlib.compress(data, 6), head + "/Filter/FlateDecode"
            start = f"<<{head}/Length {len(data)}>>\nstream\n".encode("ascii")
            self._objects.append(start + data + b"\nendstream")
        return len(self._objects) + 3

    def _paint(self, body: str, alpha: int = 255) -> None:
        if alpha < 255:
            if alpha not in self._alphas:
                value = _n(alpha / 255)
                self._alphas[alpha] = self._add(f"/Type/ExtGState/ca {value}/CA {value}")
            body = f"/A{alpha} gs\n{body}"
        self._content.append(f"q\n{body}Q\n")

    def fill(self, path: str, color: RGBA, rule: str = "f") -> None:
        if path and color[3]:
            tint = _ops(([c / 255 for c in color[:3]], "rg"))
            self._paint(f"{tint}{path}{rule}\n", color[3])

    def line(self, path: str, color: RGBA, width: float) -> None:
        if color[3]:
            tint = _ops(([c / 255 for c in color[:3]], "RG"), ((width,), "w"))
            self._paint(f"{tint}1 J 1 j\n{path}S\n", color[3])

    def outline(self, outer: str, inner: str, color: RGBA) -> None:
        """What lies inside ``outer`` and not inside ``inner``."""
        self.fill(outer + inner, color, "f*")

    def image(
        self,
        image: AIImage,
        box: Box,
        clip: str = "",
        opacity: float = 1,
        photo: bool = False,
        smooth: bool = True,
        turn: float = 0,
        about: tuple[float, float] = (0, 0),
    ) -> None:
        """``turn`` is an angle in degrees, clockwise, and ``about`` the point that stays."""
        x, y, w, h = box
        cos, sin = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        left, low = x - about[0], y + h - about[1]
        left, low = about[0] + cos * left - sin * low, about[1] + sin * left + cos * low
        self._place(image, (cos * w, sin * w, sin * h, -cos * h, left, low), clip, opacity, photo, smooth, (w, h))

    def _place(
        self,
        image: AIImage,
        matrix: tuple[float, ...],
        clip: str,
        opacity: float = 1,
        photo: bool = False,
        smooth: bool = True,
        shown: tuple[float, float] | None = None,
    ) -> None:
        if shown:
            wide, high = (max(1, math.ceil(v * self.scale / 72 * DENSITY)) for v in shown)
            if image.width > wide and image.height > high:
                image = image.resize(wide, high)
        head = (
            f"/Type/XObject/Subtype/Image/Width {image.width}/Height {image.height}"
            f"/BitsPerComponent 8/Interpolate {'true' if smooth else 'false'}"
        )
        pixels = image.to_numpy(copy=False)
        color = head + "/ColorSpace/DeviceRGB"
        if image.channels == 4:
            mask = self._add(head + "/ColorSpace/DeviceGray", pixels[..., 3].tobytes())
            color += f"/SMask {mask} 0 R"
        if photo and image.channels == 3:
            number = self._add(color + "/Filter/DCTDecode", image.to_bytes("jpeg", quality=95))
        else:
            # Each row as its difference from the one above, which packs far better.
            rows = np.ascontiguousarray(pixels[..., :3]).reshape(image.height, -1)
            up = np.empty((image.height, rows.shape[1] + 1), np.uint8)
            up[:, 0] = 2
            up[0, 1:] = rows[0]
            up[1:, 1:] = rows[1:] - rows[:-1]
            packing = f"/DecodeParms<</Predictor 15/Colors 3/Columns {image.width}>>"
            number = self._add(
                color + "/Filter/FlateDecode" + packing, zlib.compress(up.tobytes(), 6)
            )
        self._images.append(number)
        cut = f"{clip}W n\n" if clip else ""
        body = f"{cut}{_ops((matrix, 'cm'))}/I{number} Do\n"
        self._paint(body, round(opacity * 255))

    def shade(self, clip: str, start: RGBA, end: RGBA, top: float, height: float) -> None:
        """Fill a shape with a gradient running down it."""
        edge = self.bleed + 1
        across = (-edge, self.width + 2 * edge)
        self._ramp(clip, start, end, (across[0], top), (across[1], 0), (0, max(height, 1)), (0, 1))

    def backdrop(self, start: RGBA, end: RGBA, angle: float = 90) -> None:
        """Cover the page, with a gradient or with one colour."""
        b = self.bleed
        whole = rounded(-b, -b, self.width + 2 * b, self.height + 2 * b)
        if start == end:
            return self.fill(whole, start)
        dx, dy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        cx, cy = self.width / 2, self.height / 2
        reach = max(((self.width - 1) * abs(dx) + (self.height - 1) * abs(dy)) / 2, 1e-3)
        # Past the corners the end colours carry on, for the bleed.
        along, side = reach + 2 * b + 2, math.hypot(cx, cy) + 2 * b + 2
        corner = (cx - dx * along + dy * side, cy - dy * along - dx * side)
        spread = along / reach / 2
        self._ramp(
            whole,
            start,
            end,
            corner,
            (-dy * 2 * side, dx * 2 * side),
            (dx * 2 * along, dy * 2 * along),
            (0.5 - spread, 0.5 + spread),
        )

    def _ramp(
        self,
        clip: str,
        start: RGBA,
        end: RGBA,
        origin: tuple[float, float],
        across: tuple[float, float],
        down: tuple[float, float],
        span: tuple[float, float],
    ) -> None:
        """A strip of colours from ``origin`` along ``down``, as wide as ``across``."""
        steps = min(4096, max(512, math.ceil(math.hypot(*down))))
        edges = np.linspace(span[0], span[1], steps + 1)
        t = np.clip((edges[:-1] + edges[1:]) / 2, 0, 1)[:, None]
        ramp = np.rint(np.float64(start) + (np.float64(end) - np.float64(start)) * t)
        strip = AIImage.from_numpy(np.repeat(ramp.astype(np.uint8)[:, None, :], 2, 1))
        if start[3] == end[3] == 255:
            strip = strip.to_rgb()
        # Images run upwards from their lower left corner.
        corner = (origin[0] + down[0], origin[1] + down[1])
        self._place(strip, (*across, -down[0], -down[1], *corner), clip)

    # Writing

    def to_bytes(self) -> bytes:
        b = self.bleed
        s, w, h = self.scale, (self.width + 2 * b), (self.height + 2 * b)
        frame = _ops(((s, 0, 0, -s, b * s, (self.height + b) * s), "cm"))
        content = self._add("", (frame + "".join(self._content)).encode("ascii"))
        images = "".join(f"/I{n} {n} 0 R" for n in self._images)
        alphas = "".join(f"/A{a} {n} 0 R" for a, n in self._alphas.items())
        trim = " ".join(map(_n, (b * s, b * s, (self.width + b) * s, (self.height + b) * s)))
        objects = [
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            (
                f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {_n(w * s)} {_n(h * s)}]"
                f"/TrimBox[{trim}]/Contents {content} 0 R"
                "/Group<</S/Transparency/CS/DeviceRGB>>"
                f"/Resources<</XObject<<{images}>>/ExtGState<<{alphas}>>>>>>"
            ).encode("ascii"),
            *self._objects,
            b"<</Producer(KXCO Blazon)>>",
        ]
        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        places = []
        for number, body in enumerate(objects, 1):
            places.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
        table = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        out += b"".join(b"%010d 00000 n \n" % at for at in places)
        out += b"trailer\n<</Size %d/Root 1 0 R/Info %d 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (
            len(objects) + 1,
            len(objects),
            table,
        )
        return bytes(out)


def modules(grid: np.ndarray[Any, Any], x: float, y: float, scale: float) -> str:
    """A QR code's dark squares as one shape, so that no gaps show between them."""
    out = []
    for row, line in enumerate(grid):
        edges = np.flatnonzero(np.diff(np.pad(line.astype(np.int8), 1)))
        for a, b in zip(edges[::2], edges[1::2]):
            out.append(rounded(x + int(a) * scale, y + row * scale, int(b - a) * scale, scale))
    return "".join(out)
