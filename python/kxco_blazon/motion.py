"""Short animations, in which the parts of a picture come in one after another.

An element says when it arrives and from where::

    "enter": {"at": 1.0, "take": 0.5, "from": "below"}

The last frame is the finished picture, so one scene serves for both.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import AIImage, _core

__all__ = ["Entrance", "Layer", "MotionError", "Plan", "film"]

FROM = {"none": (0, 0), "left": (-1, 0), "right": (1, 0), "above": (0, -1), "below": (0, 1)}
#: Hundredths of a second for each moving frame.
STEP = 5
MAX_SECONDS = 30.0
MAX_MOVING = 60
MAX_PIXELS = 1 << 22
#: Pixels in all moving frames together.
MAX_FILM = 400_000_000


class MotionError(ValueError):
    """The animation cannot be made. The message says why."""


def _number(spec: Mapping[str, Any], key: str, default: float, low: float, high: float) -> float:
    value = spec.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise MotionError(f"{key!r} must be a number from {low:g} to {high:g}")
    return float(value)


def _keys(spec: Any, what: str, known: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(spec, Mapping):
        raise MotionError(f"{what!r} must be an object with {', '.join(known)}")
    for key in spec:
        if key not in known:
            raise MotionError(f"{what!r} has no {str(key)[:60]!r}; it takes {', '.join(known)}")
    return spec


@dataclass(frozen=True)
class Entrance:
    """When an element arrives, how long it takes, and from where."""

    at: float
    take: float
    way: str

    @classmethod
    def read(cls, spec: Any) -> Entrance:
        spec = _keys(spec, "enter", ("at", "take", "from"))
        way = spec.get("from", "below")
        if not isinstance(way, str) or way not in FROM:
            raise MotionError(f"'from' must be one of {', '.join(FROM)}")
        return cls(
            _number(spec, "at", 0, 0, MAX_SECONDS), _number(spec, "take", 0.5, 0.05, 5), way
        )


@dataclass(frozen=True)
class Plan:
    """What a scene's ``animation`` says."""

    seconds: float | None = None
    loop: bool = True

    @classmethod
    def read(cls, spec: Any) -> Plan:
        spec = _keys(spec, "animation", ("seconds", "loop"))
        loop = spec.get("loop", True)
        if not isinstance(loop, bool):
            raise MotionError("'loop' must be true or false")
        seconds = _number(spec, "seconds", 0, 0.5, MAX_SECONDS) if "seconds" in spec else None
        return cls(seconds, loop)


@dataclass
class Layer:
    """Part of the picture, cut to where it shows."""

    image: AIImage
    left: int
    top: int
    enter: Entrance | None = None

    @classmethod
    def cut(cls, canvas: AIImage, enter: Entrance | None) -> Layer | None:
        pixels = canvas.to_numpy(copy=False)
        shows = pixels[..., 3] > 0
        rows, columns = np.flatnonzero(shows.any(1)), np.flatnonzero(shows.any(0))
        if rows.size == 0:
            return None
        top, left = int(rows[0]), int(columns[0])
        part = pixels[top : int(rows[-1]) + 1, left : int(columns[-1]) + 1]
        return cls(AIImage.from_numpy(np.ascontiguousarray(part)), left, top, enter)

    def onto(self, canvas: AIImage, time: int, far: float) -> AIImage:
        """The canvas with this part as it is at ``time``, in hundredths of a second."""
        if self.enter is None:
            return canvas.alpha_composite(self.image, self.left, self.top)
        done = (time / 100 - self.enter.at) / self.enter.take
        if done <= 0:
            return canvas
        if done >= 1:
            return canvas.alpha_composite(self.image, self.left, self.top)
        # Fast at first, then settling.
        rest = (1 - done) ** 3
        pixels = self.image.to_numpy()
        pixels[..., 3] = np.rint(pixels[..., 3] * (1 - rest))
        dx, dy = (round(way * far * rest) for way in FROM[self.enter.way])
        return canvas.alpha_composite(AIImage.from_numpy(pixels), self.left + dx, self.top + dy)

    @property
    def settled(self) -> int:
        """When this part stops moving, in hundredths of a second."""
        return 0 if self.enter is None else math.ceil((self.enter.at + self.enter.take) * 100)


def _times(layers: Sequence[Layer], end: int) -> list[int]:
    """When a new frame is due. Nothing is drawn while nothing moves."""
    times = {0}
    for layer in layers:
        if layer.enter:
            start = math.floor(layer.enter.at * 100 / STEP) * STEP
            times.update(range(start + STEP, layer.settled + STEP, STEP))
    return sorted(t for t in times if t < end)


def film(backdrop: AIImage, layers: Sequence[Layer], plan: Plan) -> bytes:
    """An animated GIF of ``layers`` arriving on ``backdrop``, in drawing order."""
    size = backdrop.width * backdrop.height
    last = max((layer.settled for layer in layers), default=0)
    end = round(plan.seconds * 100) if plan.seconds else last + 250
    if end < last + STEP:
        raise MotionError(
            f"the last part arrives after {last / 100:g} seconds, but the animation ends "
            f"at {end / 100:g}"
        )
    times = _times(layers, end)
    if len(times) * size > MAX_FILM:
        raise MotionError("too much movement for this size; make it smaller or shorter")
    far = min(backdrop.width, backdrop.height) * 0.08

    def frames() -> Iterator[AIImage]:
        ready, left = backdrop, list(layers)
        for time in times:
            # What has settled underneath need not be drawn again for each frame.
            while left and left[0].settled <= time:
                ready = left.pop(0).onto(ready, time, far)
            frame = ready
            for layer in left:
                frame = layer.onto(frame, time, far)
            yield frame

    # The palette has to serve the picture, and its parts while they fade in.
    final = faded = backdrop
    for layer in layers:
        final = layer.onto(final, end, far)
        middle = layer.enter.at + layer.enter.take * 0.25 if layer.enter else 0
        faded = layer.onto(faded, round(middle * 100), 0)
    movie = _core.Movie([final._core, faded._core], plan.loop)
    for frame, start, until in zip(frames(), times, [*times[1:], end]):
        movie.add(frame._core, until - start)
    return movie.finish()
