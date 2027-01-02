"""SVG path data, as in ``<path d="...">``, turned into lines and cubic curves."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

__all__ = ["Path", "bounds", "moved", "operators", "parse", "read", "turned"]

Point = tuple[float, float]
#: Steps as PDF names them: ``m`` move, ``l`` line, ``c`` curve, ``h`` close.
Path = list[tuple[str, tuple[Point, ...]]]

MAX_LENGTH = 200_000
LIMIT = 1e6
NUMBER = re.compile(r"[\s,]*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d{1,3})?)")
FLAG = re.compile(r"[\s,]*([01])")
COMMAND = re.compile(r"[\s,]*([A-Za-z])")
TAKES = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


def parse(text: str) -> Path:
    """Read path data. Raises :class:`ValueError` if it is not valid."""
    if len(text) > MAX_LENGTH:
        raise ValueError(f"the path is longer than {MAX_LENGTH} characters")
    out: Path = []
    at = start = (0.0, 0.0)
    bend = at  # the last control point, which S and T mirror
    last, pos, command = "", 0, ""

    def number(pattern: re.Pattern[str] = NUMBER) -> float:
        nonlocal pos
        found = pattern.match(text, pos)
        if not found:
            raise ValueError(f"the path breaks off or is wrong near {text[pos : pos + 20]!r}")
        pos = found.end()
        value = float(found[1])
        if not abs(value) <= LIMIT:
            raise ValueError("a number in the path is too large")
        return value

    while text[pos:].strip(" \t\r\n,"):
        found = COMMAND.match(text, pos)
        if found:
            command, pos = found[1], found.end()
            if command.upper() not in TAKES:
                raise ValueError(f"the path has an unknown command {command!r}")
        elif not command or command in "Zz":
            raise ValueError(f"the path needs a command before {text[pos : pos + 20].strip()!r}")
        elif command in "Mm":
            command = "L" if command == "M" else "l"
        kind, relative = command.upper(), command.islower()
        if not out and kind != "M":
            raise ValueError("the path must start with M")
        if kind == "A":
            args = [number(FLAG if i in (3, 4) else NUMBER) for i in range(7)]
        else:
            args = [number() for _ in range(TAKES[kind])]
        ox, oy = at if relative else (0.0, 0.0)
        if kind == "Z":
            out.append(("h", ()))
            at = bend = start
        elif kind == "H":
            at = bend = (args[0] + ox, at[1])
            out.append(("l", (at,)))
        elif kind == "V":
            at = bend = (at[0], args[0] + oy)
            out.append(("l", (at,)))
        elif kind == "A":
            end = (args[5] + ox, args[6] + oy)
            out += _arc(at, args[0], args[1], args[2], args[3] == 1, args[4] == 1, end)
            at = bend = end
        else:
            points = [(args[i] + ox, args[i + 1] + oy) for i in range(0, len(args), 2)]
            mirrored = (2 * at[0] - bend[0], 2 * at[1] - bend[1])
            if kind in "ML":
                if kind == "L" and out[-1][0] == "h":
                    out.append(("m", (at,)))
                out.append((kind.lower(), (points[0],)))
                bend = points[0]
                if kind == "M":
                    start = points[0]
            elif kind in "CS":
                first = points[0] if kind == "C" else mirrored if last in "CS" else at
                out.append(("c", (first, points[-2], points[-1])))
                bend = points[-2]
            else:
                bend = points[0] if kind == "Q" else mirrored if last in "QT" else at
                end = points[-1]
                out.append(("c", (_toward(at, bend), _toward(end, bend), end)))
            at = points[-1]
        last = kind
        if max(abs(at[0]), abs(at[1])) > LIMIT:
            raise ValueError("the path goes too far")
    if not any(op in "lc" for op, _ in out):
        raise ValueError("the path draws nothing")
    return _reopened(out)


def _toward(end: Point, bend: Point) -> Point:
    return end[0] + (bend[0] - end[0]) * 2 / 3, end[1] + (bend[1] - end[1]) * 2 / 3


def _reopened(path: Path) -> Path:
    """Drawing may go on after a close, from where that part began."""
    out: Path = []
    start: tuple[Point, ...] = ()
    for op, points in path:
        if op == "m":
            start = points
        elif op != "h" and out[-1][0] == "h":
            out.append(("m", start))
        out.append((op, points))
    return out


def _arc(
    a: Point, rx: float, ry: float, tilt: float, large: bool, sweep: bool, b: Point
) -> Path:
    """An elliptical arc as curves, by the formulas in the SVG standard, F.6."""
    rx, ry = abs(rx), abs(ry)
    if a == b:
        return []
    if not rx or not ry:
        return [("l", (b,))]
    cos, sin = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
    dx, dy = (a[0] - b[0]) / 2, (a[1] - b[1]) / 2
    x, y = cos * dx + sin * dy, cos * dy - sin * dx
    grow = math.hypot(x / rx, y / ry)
    if grow > 1:
        rx, ry = rx * grow, ry * grow
    off = (x / rx) ** 2 + (y / ry) ** 2
    k = math.sqrt(max(0.0, 1 / off - 1)) * (1 if large != sweep else -1) if off else 0.0
    cx, cy = k * rx * y / ry, -k * ry * x / rx
    mx, my = cos * cx - sin * cy + (a[0] + b[0]) / 2, sin * cx + cos * cy + (a[1] + b[1]) / 2
    begin = math.atan2((y - cy) / ry, (x - cx) / rx)
    turn = math.atan2((-y - cy) / ry, (-x - cx) / rx) - begin
    if sweep and turn < 0:
        turn += 2 * math.pi
    elif not sweep and turn > 0:
        turn -= 2 * math.pi
    steps = max(1, math.ceil(abs(turn) / (math.pi / 2) - 1e-9))
    step = turn / steps
    reach = 4 / 3 * math.tan(step / 4)

    def spot(u: float, v: float) -> Point:
        return mx + cos * rx * u - sin * ry * v, my + sin * rx * u + cos * ry * v

    out: Path = []
    for i in range(steps):
        t, s = begin + i * step, begin + (i + 1) * step
        out.append(
            (
                "c",
                (
                    spot(math.cos(t) - reach * math.sin(t), math.sin(t) + reach * math.cos(t)),
                    spot(math.cos(s) + reach * math.sin(s), math.sin(s) - reach * math.cos(s)),
                    b if i == steps - 1 else spot(math.cos(s), math.sin(s)),
                ),
            )
        )
    return out


def moved(path: Path, scale: float = 1, dx: float = 0, dy: float = 0) -> Path:
    """The path made ``scale`` times as large, then shifted."""
    return [(op, tuple((x * scale + dx, y * scale + dy) for x, y in points)) for op, points in path]


def turned(path: Path, degrees: float, center: Point) -> Path:
    """The path turned clockwise about ``center``."""
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    cx, cy = center

    def turn(p: Point) -> Point:
        x, y = p[0] - cx, p[1] - cy
        return cx + cos * x - sin * y, cy + sin * x + cos * y

    return [(op, tuple(map(turn, points))) for op, points in path]


def bounds(path: Path) -> tuple[float, float, float, float]:
    """``(x, y, width, height)`` of a box that holds the path."""
    xs, ys = zip(*(p for _, points in path for p in points))
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def operators(path: Path) -> str:
    """The path as PDF operators, which the engine reads too."""

    def line(op: str, points: Sequence[Point]) -> str:
        return " ".join([*(f"{x:.3f} {y:.3f}" for x, y in points), op])

    return "".join(line(op, points) + "\n" for op, points in path)


def read(text: str) -> Path:
    """What :func:`operators` wrote, or the PDF module. Nothing else is expected."""
    out: Path = []
    for line in text.splitlines():
        *numbers, op = line.split()
        n = [float(v) for v in numbers]
        if op == "re":
            x, y, w, h = n
            corners = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
            out += [("m" if i == 0 else "l", (p,)) for i, p in enumerate(corners)]
            out.append(("h", ()))
        else:
            out.append((op, tuple(zip(n[::2], n[1::2]))))
    return out
