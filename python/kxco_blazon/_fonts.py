"""The fonts that come with Blazon."""

from __future__ import annotations

from os import PathLike
from pathlib import Path

__all__ = ["BUILT_IN", "FONTS", "file"]

FOLDER = Path(__file__).parent / "fonts"

#: Kept as files next to this one, with what each is good for.
FONTS = {
    "inter": "clear and neutral, for small text",
    "inter-bold": "clear and neutral headlines",
    "archivo-black": "heavy and confident headlines",
    "archivo-wide": "broad and loud, for a few words",
    "bebas": "tall capitals, for posters",
    "anton": "tall, heavy and loud, for posters",
    "fraunces": "warm text with serifs",
    "fraunces-bold": "warm headlines with character",
    "cormorant": "fine and elegant, for large text",
    "cormorant-bold": "elegant headlines",
    "cormorant-italic": "elegant quotations",
    "cinzel": "Roman capitals, formal",
    "space-grotesk": "technical text",
    "space-grotesk-bold": "technical headlines",
    "nunito": "rounded and friendly text",
    "nunito-black": "rounded and friendly headlines",
    "caveat": "handwriting",
    "pacifico": "a brush script, for a word or two",
    "great-vibes": "a formal script, for names",
    "jetbrains-mono": "code and figures of equal width",
    "cairo": "modern Arabic, with Latin to match",
    "cairo-bold": "modern Arabic headlines",
    "amiri": "classical Arabic text",
    "amiri-bold": "classical Arabic headlines",
}

#: Names that work wherever a font is asked for. The first three are part of the engine.
BUILT_IN = ("sans", "bold", "mono", *FONTS)


def file(font: str | PathLike[str]) -> str | PathLike[str]:
    """What the engine calls a font: the path of one of ours, or ``font`` itself."""
    return FOLDER / f"{font}.ttf" if isinstance(font, str) and font in FONTS else font
