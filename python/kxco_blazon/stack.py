"""Stacks: elements placed one after another, so that nobody has to add up positions.

Everything in a stack is measured first. If it does not fit, its text is made smaller,
all by the same amount, and only then is anything drawn.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .scene import _Element, _Renderer, _Setting

__all__ = ["Stack"]

ACROSS, DOWN = ("left", "center", "right"), ("top", "middle", "bottom")
#: What may go in a stack besides text, labels and stacks. Each needs a height, and a
#: width as well in a stack that runs across.
SIZED = ("rect", "icon", "path", "image", "qr", "bars", "lines", "table")
#: Keys that only mean something in a stack.
OWN = ("width", "height", "space")
MAX_DEPTH = 6
LEAST = 0.3
#: How far text with ``fit`` gives way before the rest has to.
FIT_LEAST = 0.5

#: What text is multiplied by next to the size asked: with ``fit``, and without.
_Shrink = tuple[float, float]


@dataclass
class _Item:
    el: _Element
    kind: str
    width: float | None
    height: float | None
    space: float
    stack: Stack | None = None
    setting: _Setting | None = None


class Stack:
    def __init__(self, r: _Renderer, el: _Element, depth: int = 0) -> None:
        from .scene import MAX_ELEMENTS, MAX_TEXT, MAX_TOTAL_TEXT, OPTIONAL, REQUIRED, _Element

        self.r, self.el = r, el
        if depth >= MAX_DEPTH:
            raise el.fail(f"stacks go up to {MAX_DEPTH} deep")
        self.across = el.choice("direction", "down", ("down", "across")) == "across"
        self.gap = el.number("gap", 24, low=0)
        self.align = el.choice("align", "left", (*ACROSS, *(("spread",) if self.across else ())))
        self.valign = el.choice("valign", "top", (*DOWN, *(() if self.across else ("spread",))))
        self.pad = self._pad()
        if "radius" in el.raw and "fill" not in el.raw:
            r.out.warnings.append(f"{el.where}: 'radius' does nothing without 'fill'")
        raw = el.raw["items"]
        if not isinstance(raw, Sequence) or isinstance(raw, str) or not raw:
            raise el.fail("'items' must be a list of elements")
        r.items += len(raw)
        if r.items > MAX_ELEMENTS:
            raise el.fail(f"at most {MAX_ELEMENTS} elements in all stacks")
        self.items: list[_Item] = []
        self._widths: dict[tuple[float, _Shrink], list[float]] = {}
        self._heights: dict[tuple[float, _Shrink], float] = {}
        self._naturals: dict[_Shrink, float] = {}
        self._sizes: dict[tuple[int, float, float], float] = {}
        for i, given in enumerate(raw):
            sub = _Element(given, f"{el.where} items[{i}]")
            kind = sub.string("type", "")
            if kind not in ("text", "pills", "stack", *SIZED):
                allowed = ", ".join(("text", "pills", "stack", *SIZED))
                raise sub.fail(f"type {kind[:60]!r} cannot go in a stack; use one of {allowed}")
            sub.where = f"{sub.where} ({kind})"
            place = ("at", "max_width") if kind == "pills" else ("box",)
            for key in (*place, "enter"):
                if key in sub.raw:
                    raise sub.fail(f"leave out {key!r}: the stack places its items")
            needs = [k for k in REQUIRED[kind] if k not in place]
            sub.check_keys(needs, [*(k for k in OPTIONAL[kind] if k not in place), *OWN])
            item = _Item(
                sub,
                kind,
                sub.number("width", low=1) if "width" in sub.raw and sub.raw["width"] != "fit" else None,
                sub.number("height", low=1) if "height" in sub.raw else None,
                sub.number("space", self.gap, low=-10_000) if i else 0,
            )
            if kind in SIZED and item.height is None and not (self.across and kind == "rect"):
                raise sub.fail("give it a 'height'")
            if kind in SIZED and item.width is None and self.across:
                raise sub.fail("give it a 'width'")
            if kind in ("text", "pills") and item.height is not None:
                raise sub.fail("leave out 'height': it follows from the text")
            if kind == "text":
                # Measured many times over, so the limits count from the start.
                r.planned += len(sub.string("text"))
                if len(sub.string("text")) > MAX_TEXT or r.planned > MAX_TOTAL_TEXT:
                    raise sub.fail("too much text")
                sub.number("size", low=1, high=2000)
                item.setting = r.setting(sub)
            if kind == "stack":
                item.stack = Stack(r, sub, depth + 1)
            self.items.append(item)

    def _pad(self) -> tuple[float, float, float, float]:
        """Left, top, right and bottom."""
        value = self.el.raw.get("pad", 0)
        if isinstance(value, Sequence) and not isinstance(value, str):
            x, y = self.el.numbers("pad", 2)
        else:
            x = y = self.el.number("pad", 0)
        if min(x, y) < 0:
            raise self.el.fail("'pad' cannot be negative")
        return x, y, x, y

    # Measuring. ``shrink`` is how large text is, next to what was asked.

    def _fits(self) -> bool:
        """Whether any text in here has ``fit``."""
        return any(i.stack._fits() if i.stack else i.setting and i.el.flag("fit") for i in self.items)

    def _size(self, item: _Item, shrink: _Shrink, width: float | None = None) -> float:
        """The size of a text. With ``fit`` it also keeps to ``width`` on its own."""
        size = item.el.number("size", low=1)
        if not item.el.flag("fit"):
            return size * shrink[1]
        size *= shrink[0]
        if width is None:
            return size
        key = (id(item), size, width)
        if key not in self._sizes:
            least = size * LEAST
            while size > least and not self._fits_across(item, size, width):
                size *= 0.98
            self._sizes[key] = size
        return self._sizes[key]

    @staticmethod
    def _fits_across(item: _Item, size: float, width: float) -> bool:
        assert item.setting
        if item.setting.longest(size) > width:
            return False
        if "lines" not in item.el.raw:
            return True
        most = item.el.number("lines", low=1)
        return item.setting.measure(size, width)[1] <= (most + 0.5) * item.setting.pitch(size)

    def _natural(self, item: _Item, shrink: _Shrink) -> float:
        """The width an item takes if nothing stops it."""
        from .scene import _pill_rows

        if item.width is not None:
            return item.width
        if item.stack:
            return item.stack.natural(shrink)
        if item.setting:
            size = self._size(item, shrink)
            return float(item.setting.measure(size, None)[0])
        if item.kind == "pills":
            size, gap, font, labels = self._pills(item, shrink)
            row = _pill_rows(labels, size, font, gap, float("inf"))[0]
            return sum(w for _, w, _ in row) + gap * (len(row) - 1)
        return 1.0

    def natural(self, shrink: _Shrink) -> float:
        if shrink not in self._naturals:
            widths = [self._natural(i, shrink) for i in self.items]
            inner = sum(widths) + self._spaces() if self.across else max(widths)
            self._naturals[shrink] = inner + self.pad[0] + self.pad[2]
        return self._naturals[shrink]

    def _spaces(self) -> float:
        return sum(i.space for i in self.items)

    def _pills(self, item: _Item, shrink: _Shrink) -> tuple[float, float, str, list[str]]:
        labels = item.el.raw["items"]
        good = isinstance(labels, Sequence) and not isinstance(labels, str) and labels
        if not good or not all(isinstance(t, str) and t.strip() for t in labels):
            raise item.el.fail("'items' must be a list of labels")
        size = item.el.number("size", low=4, high=500) * shrink[1]
        gap = item.el.number("gap", size * 0.6, low=0)
        self.r.measured(item.el, sum(map(len, labels)), len(labels))
        return size, gap, self.r.font(item.el, "bold"), list(labels)

    def _height(self, item: _Item, width: float, shrink: _Shrink) -> float:
        from .scene import _pill_rows

        if item.height is not None:
            return item.height
        if item.stack:
            return item.stack.height(width, shrink)
        if item.setting:
            size = self._size(item, shrink, width)
            air = sum(item.setting.air(size)) if self._trimmed(item) else 0
            return item.setting.measure(size, width)[1] - air
        if item.kind == "pills":
            size, gap, font, labels = self._pills(item, shrink)
            rows = len(_pill_rows(labels, size, font, gap, width))
            return rows * round(size * 2) + (rows - 1) * gap
        return 0.0  # a rule in a stack that runs across is as tall as the rest

    @staticmethod
    def _trimmed(item: _Item) -> bool:
        return "trim" not in item.el.raw or item.el.flag("trim")

    def widths(self, room: float, shrink: _Shrink) -> list[float]:
        """How wide each item gets, if they share ``room``."""
        if (room, shrink) not in self._widths:
            self._widths[room, shrink] = self._share(room, shrink)
        return self._widths[room, shrink]

    def _share(self, room: float, shrink: _Shrink) -> list[float]:
        room -= self.pad[0] + self.pad[2]
        if not self.across:
            out = []
            for item in self.items:
                hug = item.stack and item.el.raw.get("width") == "fit"
                wide = self._natural(item, shrink) if hug else item.width or room
                out.append(min(wide, room))
            return out
        out = [self._natural(i, shrink) for i in self.items]
        room -= self._spaces()
        # What has a width of its own keeps it. The others share the rest, and those that
        # need less than an equal share leave it to the longer ones.
        loose = [k for k, i in enumerate(self.items) if i.width is None]
        left = room - sum(w for k, w in enumerate(out) if k not in loose)
        for n, k in enumerate(sorted(loose, key=lambda k: out[k])):
            out[k] = max(1.0, min(out[k], left / (len(loose) - n)))
            left -= out[k]
        return out

    def height(self, room: float, shrink: _Shrink) -> float:
        if (room, shrink) not in self._heights:
            widths = self.widths(room, shrink)
            tall = [self._height(i, w, shrink) for i, w in zip(self.items, widths)]
            inner = max(tall) if self.across else sum(tall) + self._spaces()
            self._heights[room, shrink] = inner + self.pad[1] + self.pad[3]
        return self._heights[room, shrink]

    def fits(self, width: float, height: float | None, shrink: _Shrink) -> bool:
        widths = self.widths(width, shrink)
        inner = width - self.pad[0] - self.pad[2]
        if self.across and sum(widths) + self._spaces() > inner + 1:
            return False
        for item, wide in zip(self.items, widths):
            if item.setting:
                if not self._fits_across(item, self._size(item, shrink, wide), wide):
                    return False
            if item.stack and not item.stack.fits(wide, item.height, shrink):
                return False
        return height is None or self.height(width, shrink) <= height + 0.5

    # Drawing

    def draw(self) -> None:
        x, y, w, h = self.el.box()
        # Text with "fit" gives way first, and then everything does.
        least = FIT_LEAST if self._fits() else 1.0
        fit = rest = 1.0
        while rest > LEAST and not self.fits(w, h, (fit, rest)):
            if fit > least:
                fit -= 0.02
            else:
                rest -= 0.02
                fit = least * rest
        shrink = (fit, rest)
        if not self.fits(w, h, shrink):
            needs = self.height(w, (1, 1))
            self.r.out.warnings.append(
                f"{self.el.where}: does not fit; its items need {needs:.0f} px of height and "
                f"the box has {h:.0f}. Enlarge the box, or make items, gaps or words fewer"
            )
        elif rest < 0.9:
            self.r.out.warnings.append(
                f"{self.el.where}: its text was drawn at {rest:.0%} of the size asked, to fit; "
                "enlarge the box or shorten the text"
            )
        self.put((x, y, w, h), shrink)

    def put(self, box: Sequence[float], shrink: _Shrink) -> None:
        x, y, w, h = box
        if "fill" in self.el.raw:
            panel = {"type": "rect", "box": [x, y, w, h], "color": self.el.string("fill")}
            self._hand_over(self.el, panel | {"radius": self.el.number("radius", 0, low=0)})
        left, top = x + self.pad[0], y + self.pad[1]
        w, h = w - self.pad[0] - self.pad[2], h - self.pad[1] - self.pad[3]
        widths = self.widths(box[2], shrink)
        talls = [self._height(i, wide, shrink) for i, wide in zip(self.items, widths)]
        used = sum(widths if self.across else talls) + self._spaces()
        spare = (w if self.across else h) - used
        how = self.align if self.across else self.valign
        extra = max(spare, 0) / (len(self.items) - 1) if how == "spread" and self.items[1:] else 0
        part = {"center": 0.5, "right": 1, "middle": 0.5, "bottom": 1}
        at = (left if self.across else top) + max(spare, 0) * part.get(how, 0)
        for i, (item, wide, tall) in enumerate(zip(self.items, widths, talls)):
            at += item.space + (extra if i else 0)
            if self.across:
                if item.kind == "rect" and item.height is None:
                    tall = h
                spot = [at, top + (h - tall) * part.get(self.valign, 0), wide, tall]
                at += wide
            else:
                spot = [left + (w - wide) * part.get(self.align, 0), at, wide, tall]
                at += tall
            self._draw(item, spot, shrink)

    def _draw(self, item: _Item, box: list[float], shrink: _Shrink) -> None:
        raw: dict[str, Any] = {k: v for k, v in item.el.raw.items() if k not in OWN}
        if item.stack:
            item.stack.put(box, shrink)
            return
        side = "left" if self.across else self.align
        if item.kind == "text":
            size = self._size(item, shrink, box[2])
            # Half a pixel over, so that rounding never makes a word wrap or shrink.
            x, y, w, h = box
            raw = {"align": side, "trim": True, **raw, "size": size, "box": [x, y, w + 0.5, h + 0.5]}
        elif item.kind == "pills":
            size, gap, _, _ = self._pills(item, shrink)
            raw = {"align": side, **raw, "size": size, "gap": gap, "at": box[:2]}
            raw["max_width"] = max(box[2], 1) + 0.5
        else:
            raw["box"] = box
        self.r.asked = item.el.number("size", low=1) if item.kind == "text" else None
        self._hand_over(item.el, raw)
        self.r.asked = None

    def _hand_over(self, el: _Element, raw: Mapping[str, Any]) -> None:
        from .scene import _Element

        self.r.draw(_Element(raw, el.where))
