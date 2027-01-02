"""Brand kits: a folder that holds an organisation's colours, fonts, logo and rules.

A scene names them as ``$accent``, ``$heading`` or ``$logo`` instead of spelling
them out, so one design serves any brand, and the kit's rules decide what may be
drawn with it. A kit can be signed, so that an altered one is noticed.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import seal
from ._fonts import BUILT_IN

__all__ = ["PLAIN", "Brand", "BrandError"]

KIND = "kxco-blazon-brand/1"
FILE, SIGNATURE = "brand.json", "brand.seal.json"
COLOR_KEYS = ("color", "to", "stroke", "fill", "background", "ink", "rest", "grid")
#: Fonts used where a scene names none.
DEFAULT_FONTS = {
    "text": {"font": "sans"},
    "pills": {"font": "bold"},
    "bars": {"font": "sans"},
    "lines": {"font": "sans"},
    "table": {"font": "sans", "head_font": "bold"},
}
NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}")
TOKEN = re.compile(r"\$([A-Za-z0-9_-]+)(?:@([0-9A-Fa-f]{2}))?")
MAX_FILE = 64 << 20
#: Stands for an element that is left out, so that the others keep their numbers.
SKIP: Any = object()


class BrandError(ValueError):
    """The kit cannot be used. The message says why."""


@dataclass
class Brand:
    name: str
    colors: dict[str, str]
    #: Built-in font names or full paths.
    fonts: dict[str, str]
    #: Full paths.
    images: dict[str, str] = field(default_factory=dict)
    #: Any of ``colors``, ``fonts`` (use only the kit's), ``logo`` (must appear)
    #: and ``min_text`` (pixels).
    rules: dict[str, Any] = field(default_factory=dict)
    folder: Path | None = None
    #: Stands in where there is no kit. It has no logo, and a scene may set its values.
    plain: bool = False

    @classmethod
    def load(cls, folder: str | Path, *, signer: str | None = None) -> Brand:
        """Read a kit. With ``signer``, a public key fingerprint, it must also
        carry that signer's signature over every file it uses."""
        folder = Path(os.path.realpath(folder))
        raw = _read(folder / FILE)
        try:
            spec = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError) as e:
            raise BrandError(f"{FILE}: {e}") from None
        if not isinstance(spec, dict):
            raise BrandError(f"{FILE}: expected an object")
        for key in spec:
            if key not in ("name", "colors", "fonts", "images", "rules"):
                raise BrandError(f"{FILE}: unknown key {str(key)[:60]!r}")
        name = spec.get("name")
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise BrandError(f"{FILE}: 'name' must be one line of text")

        colors = _table(spec, "colors")
        for key, value in colors.items():
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
                raise BrandError(f"{FILE}: colour {key!r} must be #RRGGBB, got {value[:60]!r}")
        fonts = {
            key: value if value in BUILT_IN else _inside(folder, value)
            for key, value in _table(spec, "fonts").items()
        }
        images = {k: _inside(folder, v) for k, v in _table(spec, "images").items()}
        rules = spec.get("rules", {})
        if not isinstance(rules, dict):
            raise BrandError(f"{FILE}: 'rules' must be an object")
        for key, value in rules.items():
            if key in ("colors", "fonts", "logo"):
                good = isinstance(value, bool)
            else:
                good = key == "min_text" and type(value) in (int, float) and 0 < value <= 2000
            if not good:
                raise BrandError(f"{FILE}: rule {str(key)[:60]!r} is unknown or has a bad value")
        if rules.get("logo") and "logo" not in images:
            raise BrandError(f"{FILE}: the rules ask for a logo but 'images' has none")
        brand = cls(name, colors, fonts, images, rules, folder)
        if signer is not None:
            brand.check(signer)
        return brand

    # Signing

    def _hashes(self) -> dict[str, str]:
        assert self.folder is not None
        used = {v for v in (*self.fonts.values(), *self.images.values()) if v not in BUILT_IN}
        names = {FILE, *(Path(os.path.relpath(v, self.folder)).as_posix() for v in used)}
        return {n: hashlib.sha256(_read(self.folder / n)).hexdigest() for n in sorted(names)}

    def sign(self, key: seal.Key) -> Path:
        """Sign the kit as it is now. Gives the signature file."""
        if self.folder is None:
            raise BrandError("only a kit loaded from a folder can be signed")
        payload = {"type": KIND, "name": self.name, "files": self._hashes()}
        made = {"envelope": seal.attest(payload, key), "publicKey": seal._b64(key.public)}
        path = self.folder / SIGNATURE
        path.write_text(json.dumps(made, indent=1) + "\n", encoding="utf-8")
        return path

    def check(self, signer: str) -> None:
        """Raise :class:`BrandError` unless ``signer`` signed the kit as it is now."""
        if self.folder is None:
            raise BrandError("only a kit loaded from a folder can be checked")
        path = self.folder / SIGNATURE
        if not path.exists():
            raise BrandError(f"{self.name}: the kit is not signed")
        try:
            opened = seal.open_envelope(seal.read(_read(path)))
            payload = seal.read(opened[1]) if opened else {}
        except seal.SealError as e:
            raise BrandError(f"{SIGNATURE}: {e}") from None
        if not opened or payload.get("type") != KIND:
            raise BrandError(f"{SIGNATURE}: the signature is wrong")
        if hashlib.sha256(opened[2]).hexdigest() != signer.lower():
            raise BrandError(f"{self.name}: the kit is signed by someone else")
        if payload.get("files") != self._hashes():
            raise BrandError(f"{self.name}: the kit has changed since it was signed")

    # Use

    def with_look(self, look: Any) -> Brand:
        """The kit with the values a scene asks for under ``look``."""
        known = (*self.colors, *self.fonts)
        if not isinstance(look, Mapping) or not all(isinstance(v, str) for v in look.values()):
            raise BrandError(f"scene: 'look' must be an object with any of {', '.join(known)}, as text")
        for name, value in look.items():
            if name not in known:
                raise BrandError(f"scene: 'look' has no {str(name)[:60]!r}; it takes {', '.join(known)}")
            if name in self.colors and not re.fullmatch("#[0-9A-Fa-f]{6}", value):
                raise BrandError(f"scene: 'look' {name!r} must be a colour such as #2F5D8C")
            if value.startswith("$"):
                raise BrandError(f"scene: 'look' {name!r} must name a font")
        return replace(
            self,
            colors={k: look.get(k, v) for k, v in self.colors.items()},
            fonts={k: look.get(k, v) for k, v in self.fonts.items()},
        )

    def _look_up(self, what: str, table: Mapping[str, str], name: str, where: str) -> str:
        if name in table:
            return table[name]
        close = difflib.get_close_matches(name, table, 1)
        hint = f"did you mean '${close[0]}'?" if close else f"it has: {', '.join(table) or 'none'}"
        raise BrandError(f"{where}: {self.name} has no {what} '${name}'; {hint}")

    def _color(self, value: Any, where: str) -> Any:
        match = TOKEN.fullmatch(value) if isinstance(value, str) else None
        if not match:
            return value
        return self._look_up("colour", self._palette(), match[1], where) + (match[2] or "")

    def _palette(self) -> dict[str, str]:
        """The colours, with those that depend on what is behind them.

        A design cannot know whether a kit's accent is light or dark. ``on-accent`` is
        ``paper`` or ``ink``, whichever reads better on the accent. ``accent-on-ink``
        and ``accent-on-paper`` are the accent, or the other one where it would not stand out. A kit may set them.
        """
        try:
            paper, ink, accent = (self.colors[k] for k in ("paper", "ink", "accent"))
        except KeyError:
            return self.colors
        made = {
            "on-accent": max((paper, ink), key=lambda c: _contrast(c, accent)),
            "accent-on-ink": accent if _contrast(accent, ink) >= 3 else paper,
            "accent-on-paper": accent if _contrast(accent, paper) >= 3 else ink,
        }
        return made | self.colors

    def apply(self, scene: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Replace the ``$`` names in a scene. Also lists where it breaks the rules.

        Anything malformed is left alone, for the renderer to report.
        """
        broken: list[str] = []
        palette = {c.lower() for c in self.colors.values()}
        fonts = set(self.fonts.values())

        def judge(value: Any, where: str, key: str) -> None:
            if not self.rules.get("colors") or not isinstance(value, str):
                return
            if value[7:9] != "00" and value[:7].lower() not in palette:
                broken.append(f"{where}: {key!r} is {value[:9]}, not a {self.name} colour")

        out = dict(scene)
        ground = scene.get("background")
        if isinstance(ground, Mapping):
            out["background"] = ground = dict(ground)
            for key in ("from", "to"):
                if key in ground:
                    ground[key] = self._color(ground[key], "background")
                    judge(ground[key], "background", key)
        elif ground is not None:
            out["background"] = self._color(ground, "scene")
            judge(out["background"], "scene", "background")

        elements = scene.get("elements")
        if not isinstance(elements, Sequence) or isinstance(elements, str):
            return out, broken
        logos: list[str] = []

        def resolve(raw: Any, where: str, depth: int = 0) -> Any:
            if not isinstance(raw, Mapping) or depth > 20:
                return raw
            el, kind = dict(raw), raw.get("type")
            where = f"{where} ({kind})"
            if kind == "stack" and isinstance(el.get("items"), list):
                items = [resolve(r, f"{where} items[{i}]", depth + 1) for i, r in enumerate(el["items"])]
                el["items"] = [item for item in items if item is not SKIP]
            for key in COLOR_KEYS:
                if key in el:
                    el[key] = self._color(el[key], where)
                    judge(el[key], where, key)
                elif self.rules.get("colors") and kind in ("qr", "seal") and key in ("color", "background"):
                    broken.append(f"{where}: give it a {key!r} from the kit")
            series = el.get("series")
            if isinstance(series, list):
                el["series"] = series = [dict(s) if isinstance(s, Mapping) else s for s in series]
                for j, one in enumerate(series):
                    if isinstance(one, dict) and "color" in one:
                        one["color"] = self._color(one["color"], f"{where}: series[{j}]")
                        judge(one["color"], f"{where}: series[{j}]", "color")
            if isinstance(el.get("duotone"), list):
                el["duotone"] = [self._color(c, where) for c in el["duotone"]]
                for c in el["duotone"]:
                    judge(c, where, "duotone")
            mark = el.get("mark")
            if isinstance(mark, Mapping):
                el["mark"] = mark = dict(mark)
                if "color" in mark:
                    mark["color"] = self._color(mark["color"], f"{where}: mark")
                    judge(mark["color"], f"{where}: mark", "color")
                font = mark.get("font")
                if isinstance(font, str) and font.startswith("$"):
                    mark["font"] = font = self._look_up("font", self.fonts, font[1:], where)
                if self.rules.get("fonts") and font is not None and font not in fonts:
                    broken.append(f"{where}: mark font {str(font)[:60]!r} is not a {self.name} font")
            defaults = DEFAULT_FONTS.get(kind, {}) if isinstance(kind, str) else {}
            for key in ("font", "head_font"):
                font = el.get(key)
                if isinstance(font, str) and font.startswith("$"):
                    el[key] = font = self._look_up("font", self.fonts, font[1:], where)
                if self.rules.get("fonts") and key in defaults:
                    used = defaults[key] if font is None else font
                    if used not in fonts:
                        broken.append(f"{where}: {key} {str(used)[:60]!r} is not a {self.name} font")
            path = el.get("path")
            if isinstance(path, str) and path.startswith("$"):
                if self.plain:
                    return SKIP  # a plain picture has no logo
                el["path"] = self._look_up("image", self.images, path[1:], where)
                if path == "$logo":
                    logos.append(where)
            return el

        out["elements"] = [resolve(raw, f"elements[{i}]") for i, raw in enumerate(elements)]
        if self.rules.get("logo") and not logos:
            broken.append(f"scene: the {self.name} logo is missing; add an image with path '$logo'")
        return out, broken


#: Used by scenes with ``$`` names when no kit is given.
PLAIN = Brand(
    "the plain kit",
    {"paper": "#FFFFFF", "ink": "#14181F", "accent": "#2F5D8C", "muted": "#5A6270"},
    {"heading": "inter-bold", "body": "inter"},
    plain=True,
)


def _contrast(one: str, other: str) -> float:
    def light(color: str) -> float:
        parts = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    low, high = sorted((light(one), light(other)))
    return (high + 0.05) / (low + 0.05)


def _read(path: Path) -> bytes:
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_FILE + 1)
    except FileNotFoundError:
        raise BrandError(f"{path} does not exist") from None
    if len(raw) > MAX_FILE:
        raise BrandError(f"{path.name} is larger than {MAX_FILE >> 20} MiB")
    return raw


def _table(spec: Mapping[str, Any], key: str) -> dict[str, str]:
    table = spec.get(key, {})
    if not isinstance(table, dict):
        raise BrandError(f"{FILE}: {key!r} must be an object")
    for name, value in table.items():
        if not NAME.fullmatch(name):
            raise BrandError(f"{FILE}: {name[:60]!r} is not a usable name; use a-z, 0-9, - and _")
        if not isinstance(value, str):
            raise BrandError(f"{FILE}: {key} {name!r} must be text")
    return dict(table)


def _inside(folder: Path, name: str) -> str:
    """The full path of a kit's file, which must be in the kit's own folder."""
    path = os.path.normpath(os.path.join(folder, name))
    # Judged by name first: on Windows, looking at a network path signs in to it.
    for candidate in (path, None):
        real = candidate or os.path.realpath(path)
        try:
            inside = os.path.commonpath([os.path.normcase(real), os.path.normcase(folder)])
        except ValueError:
            inside = ""
        if "\0" in name or inside != os.path.normcase(str(folder)):
            raise BrandError(f"{FILE}: {name[:60]!r} is outside the kit's folder")
    if not os.path.isfile(path):
        raise BrandError(f"{FILE}: {name[:60]!r} does not exist")
    return path
