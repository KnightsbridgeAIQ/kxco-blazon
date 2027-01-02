"""Templates: scenes with ``{{blanks}}`` to fill in.

A template lists its blanks under ``fields``, each with a line about what goes
there, or with a default::

    "fields": {"name": "Who it is for", "place": {"about": "City", "default": "London"}}

What is filled in with nothing is left out of the picture, so a default of ``""`` makes
a field optional.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

__all__ = ["TemplateError", "fields", "fill", "included", "listing", "load", "mirror", "versions"]

BLANK = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
MAX_VERSIONS = 20
#: What an element is pointless without.
CONTENT = {"text": ("text",), "image": ("path",), "icon": ("name",), "qr": ("text",), "path": ("d",)}
#: What does not stand by itself in a stack.
DECORATION = ("rect", "icon")
FOLDER = Path(__file__).parent / "templates"


class TemplateError(ValueError):
    """The template or the values given for it are wrong."""


def included() -> list[str]:
    """Names of the templates that come with Blazon."""
    return sorted(p.name.removesuffix(".scene.json") for p in FOLDER.glob("*.scene.json"))


def load(name: str) -> dict[str, Any]:
    """One of the templates that come with Blazon."""
    if name not in included():
        raise TemplateError(f"no template {name[:60]!r}; there are: {', '.join(included())}")
    scene: dict[str, Any] = json.loads((FOLDER / f"{name}.scene.json").read_text("utf-8"))
    return scene


def listing() -> list[str]:
    """One line on each of them: name, size, other versions and what it is for."""
    out = []
    for name in included():
        scene = load(name)
        more = f"; also {', '.join(scene['versions'])}" if "versions" in scene else ""
        out.append(f"{name} ({scene['size'][0]}x{scene['size'][1]}{more}): {scene.get('about', '')}")
    return out


def fields(scene: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """What a template asks for: ``{name: {"about": ..., "default": ...}}``."""
    spec = scene.get("fields", {})
    if not isinstance(spec, Mapping):
        raise TemplateError("'fields' must be an object")
    out = {}
    for name, value in spec.items():
        entry = {"about": value} if isinstance(value, str) else value
        if (
            not BLANK.fullmatch("{{" + str(name) + "}}")
            or not isinstance(entry, Mapping)
            or not entry.keys() <= {"about", "default"}
            or not all(isinstance(v, str) for v in entry.values())
        ):
            raise TemplateError(
                f"field {str(name)[:60]!r}: use letters, digits and _ for the name, and give "
                "a description or an object with 'about' and 'default'"
            )
        out[str(name)] = dict(entry)
    return out


def fill(scene: Mapping[str, Any], values: Mapping[str, str]) -> dict[str, Any]:
    """Put ``values`` into a template. Text only: a value cannot add elements.

    Elements whose text, picture or icon comes out empty are left out. So are stacks that
    lost something and have only rules and icons left, and rows, across, with nothing left
    that was filled in: a label or a tick does not stay behind by itself.
    """
    known = fields(scene)
    unknown = [k for k in values if k not in known]
    if unknown:
        raise TemplateError(
            f"the template has no field {unknown[0][:60]!r}; it has: {', '.join(known) or 'none'}"
        )
    text = {k: v["default"] for k, v in known.items() if "default" in v} | dict(values)
    missing = [k for k in known if k not in text]
    if missing:
        raise TemplateError(f"no value for: {', '.join(missing)}")

    def put(value: Any, depth: int = 0) -> Any:
        if depth > 50:
            raise TemplateError("the template is nested too deeply")
        if isinstance(value, str):
            return BLANK.sub(one, value)
        if isinstance(value, Mapping):
            return {k: put(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [put(v, depth + 1) for v in value]
        return value

    def one(match: re.Match[str]) -> str:
        if match[1] not in text:
            raise TemplateError(f"the blank {match[0][:60]} is not listed under 'fields'")
        return text[match[1]]

    def filled(raw: Any, done: Any) -> bool:
        """Whether an element shows something that was filled in, icons aside."""
        if not isinstance(raw, Mapping) or raw.get("type") in DECORATION:
            return False
        if raw.get("type") == "stack" and isinstance(raw.get("items"), list):
            return any(filled(r, d) for r, d in zip(raw["items"], done["items"]))
        return bool(BLANK.search(json.dumps(raw)))

    def emptied(raw: Any, done: Any, depth: int = 0) -> bool:
        """Whether an element lost its content. Takes such items out of stacks."""
        if not isinstance(raw, Mapping) or depth > 20:
            return False
        for key in CONTENT.get(str(raw.get("type")), ()):
            if isinstance(raw.get(key), str) and BLANK.search(raw[key]) and not done[key].strip():
                return True
        items = raw.get("items")
        if not isinstance(items, list):
            return False
        if raw.get("type") == "pills":
            left = [
                (r, d)
                for r, d in zip(items, done["items"])
                if not isinstance(r, str) or d.strip() or not r.strip()
            ]
        elif raw.get("type") == "stack":
            left = [(r, d) for r, d in zip(items, done["items"]) if not emptied(r, d, depth + 1)]
        else:
            return False
        if len(left) == len(items):
            return False
        across = raw.get("direction") == "across"
        keep = [not across and not (isinstance(r, Mapping) and r.get("type") in DECORATION) for r, _ in left]
        bare = not any(keep) and not any(filled(r, d) for r, d in left)
        done["items"] = [d for _, d in left]
        return bare

    out = {k: put(v) for k, v in scene.items() if k != "fields"}
    before = scene.get("elements")
    if not isinstance(before, list):
        return out
    kinds = {}
    out["elements"] = kept = []
    for raw, done in zip(before, put(before)):
        gone = emptied(raw, done)
        if isinstance(raw, Mapping) and isinstance(raw.get("id"), str):
            kinds[raw["id"]] = None if gone else raw.get("type")
        if not gone:
            kept.append(done)
    spec = scene.get("versions")
    for name, version in spec.items() if isinstance(spec, Mapping) else ():
        changes = version.get("elements") if isinstance(version, Mapping) else None
        if isinstance(changes, Mapping):
            made = out["versions"][name]["elements"]
            for key, raw in changes.items():
                if key in kinds and kinds[key] is None:
                    del made[key]
                elif isinstance(raw, Mapping) and emptied({**raw, "type": kinds.get(key)}, made[key]):
                    made[key] = None
    return out


def versions(scene: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Every version of a scene that comes in several, by name.

    The scene itself has the name ``""``. Each entry under ``versions`` says what
    differs: the ``size``, the ``background``, and elements by their ``id``::

        "versions": {"story": {"size": [1080, 1920], "elements": {
            "headline": {"box": [90, 400, 900, 500]}, "badge": null}}}

    ``null`` leaves the element out. ``"mirror": true`` turns the layout round first,
    for a version in Arabic or Hebrew.
    """
    main = {k: v for k, v in scene.items() if k != "versions"}
    out = {"": main}
    spec = scene.get("versions", {})
    elements = scene.get("elements")
    if not isinstance(spec, Mapping) or not isinstance(elements, list):
        raise TemplateError("'versions' must be an object and 'elements' a list")
    names = [e.get("id") for e in elements if isinstance(e, Mapping) and "id" in e]
    if not all(isinstance(n, str) for n in names) or len(set(names)) != len(names):
        raise TemplateError("each 'id' must be text and used once")
    if len(spec) > MAX_VERSIONS:
        raise TemplateError(f"at most {MAX_VERSIONS} versions, got {len(spec)}")
    for name, version in spec.items():
        where = f"version {str(name)[:40]!r}"
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(name)):
            raise TemplateError(f"{where}: use a-z, 0-9 and - for the name")
        if not isinstance(version, Mapping) or not version:
            raise TemplateError(f"{where}: must be an object saying what differs")
        changes = version.get("elements", {})
        if not version.keys() <= {"size", "background", "elements", "mirror"} or not isinstance(changes, Mapping):
            raise TemplateError(f"{where}: takes 'size', 'background', 'mirror' and 'elements' (an object)")
        for key, change in changes.items():
            if key not in names:
                raise TemplateError(f"{where}: no element has the id {str(key)[:60]!r}")
            if change is not None and (not isinstance(change, Mapping) or "type" in change):
                raise TemplateError(f"{where}: {key!r} must be null or what changes, not its type")
        changed: dict[str, Any] = {k: version[k] for k in ("size", "background") if k in version}
        flip = version.get("mirror", False)
        if not isinstance(flip, bool):
            raise TemplateError(f"{where}: 'mirror' must be true or false")
        # Turned round first, so that changes are written as they should end up.
        laid = mirror(main)["elements"] if flip else elements
        if flip and "background" not in changed:
            changed["background"] = mirror(main).get("background")
        kept = []
        for element in laid:
            change = changes.get(element.get("id"), {}) if isinstance(element, Mapping) else {}
            if change is not None:
                kept.append({**element, **change} if change else element)
        out[str(name)] = {**main, **changed, "elements": kept}
    return out


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _pair(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(map(_number, value))


def mirror(scene: Mapping[str, Any]) -> dict[str, Any]:
    """The scene laid out from right to left.

    Positions and alignment turn round. Pictures, charts and letters do not.
    Anything malformed is left alone, for the renderer to report.
    """
    out = dict(scene)
    size, elements = scene.get("size"), scene.get("elements")
    if not _pair(size) or not isinstance(elements, list):
        return out
    wide = scene["size"][0]
    other = {"left": "right", "right": "left"}
    ground = scene.get("background")
    if isinstance(ground, Mapping) and _number(ground.get("angle", 90)):
        out["background"] = {**ground, "angle": 180 - ground.get("angle", 90)}

    def one(raw: Any, depth: int = 0) -> Any:
        if not isinstance(raw, Mapping) or depth > 20:
            return raw
        el = dict(raw)
        if el.get("type") == "stack" and isinstance(el.get("items"), list):
            el["items"] = [one(item, depth + 1) for item in el["items"]]
            if el.get("direction") == "across":
                el["items"].reverse()
                # A gap goes before an item, so each moves over to its neighbour.
                items = [i for i in el["items"] if isinstance(i, dict)]
                spaces = [i.pop("space", None) for i in items]
                for item, space in zip(items[1:], spaces):
                    if space is not None:
                        item["space"] = space
        # The items of a stack get their places and, unless they say otherwise, their
        # alignment from it.
        inside = depth > 0
        box, at, points = el.get("box"), el.get("at"), el.get("points")
        if isinstance(box, list) and len(box) == 4 and all(map(_number, box)):
            el["box"] = [wide - box[0] - box[2], *box[1:]]
        if _pair(el.get("center")):
            el["center"] = [wide - raw["center"][0], raw["center"][1]]
        if isinstance(points, list) and all(map(_pair, points)):
            el["points"] = [[wide - x, y] for x, y in points]
        if _pair(at) and _number(el.get("max_width", 0)):
            room = el.get("max_width", wide - raw["at"][0])
            el["at"], el["max_width"] = [wide - raw["at"][0] - room, raw["at"][1]], room
        aligned = "align" in el or not inside
        if aligned and el.get("type") in ("text", "pills", "stack") and isinstance(el.get("align", "left"), str):
            align = el.get("align", "left")
            el["align"] = other.get(align, align)
        if _number(el.get("rotate")):
            el["rotate"] = -el["rotate"]
        enter = el.get("enter")
        if isinstance(enter, Mapping) and isinstance(enter.get("from"), str):
            el["enter"] = {**enter, "from": other.get(enter["from"], enter["from"])}
        return el

    out["elements"] = [one(raw) for raw in elements]
    return out
