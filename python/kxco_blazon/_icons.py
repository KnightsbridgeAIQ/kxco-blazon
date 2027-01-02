"""The icons that come with Blazon."""

from __future__ import annotations

import difflib
import gzip
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

__all__ = ["SIDE", "STYLES", "search", "shape"]

#: Icons are drawn on a square of this size.
SIDE = 256
STYLES = ("fill", "regular", "bold")


@lru_cache(maxsize=1)
def _all() -> dict[str, dict[str, Any]]:
    raw = (Path(__file__).parent / "icons.json.gz").read_bytes()
    icons: dict[str, dict[str, Any]] = json.loads(gzip.decompress(raw))
    return icons


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def search(words: str, most: int = 24) -> list[str]:
    """Names of icons about ``words``, the best first."""
    asked = [_stem(w) for w in re.findall(r"[a-z0-9]+", words.lower())]
    scores: dict[str, float] = {}
    for name, icon in _all().items():
        parts = [_stem(p) for p in name.split("-")]
        tags = [[_stem(w) for w in tag.lower().split()] for tag in icon["tags"]]
        score = 0.0
        for word in asked:
            if word in parts:
                score += 10 - len(parts)
            elif [word] in tags:
                score += 4 - 0.02 * tags.index([word])
            elif any(word in tag for tag in tags):
                score += 2
            elif len(word) > 3 and any(p.startswith(word) for p in parts):
                score += 1
        if score:
            scores[name] = score
    return sorted(scores, key=lambda n: (-scores[n], len(n), n))[:most]


def shape(name: str, style: str) -> str:
    """Path data of an icon. Raises :class:`KeyError` with names that come close."""
    icons = _all()
    if name not in icons:
        near = [*search(name, 4), *difflib.get_close_matches(name, icons, 2)]
        raise KeyError(", ".join(dict.fromkeys(near)))
    data: str = icons[name][style]
    return data
