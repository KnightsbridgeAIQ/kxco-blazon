"""Templates: scenes with ``{{blanks}}`` to fill in.

A template lists its blanks under ``fields``, each with a line about what goes
there, or with a default::

    "fields": {"name": "Who it is for", "place": {"about": "City", "default": "London"}}
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

__all__ = ["TemplateError", "fields", "fill", "included", "load", "versions"]

BLANK = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
MAX_VERSIONS = 20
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
    """Put ``values`` into a template. Text only: a value cannot add elements."""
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

    return {k: put(v) for k, v in scene.items() if k != "fields"}


def versions(scene: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Every version of a scene that comes in several, by name.

    The scene itself has the name ``""``. Each entry under ``versions`` says what
    differs: the ``size``, the ``background``, and elements by their ``id``::

        "versions": {"story": {"size": [1080, 1920], "elements": {
            "headline": {"box": [90, 400, 900, 500]}, "badge": null}}}

    ``null`` leaves the element out.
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
        if not version.keys() <= {"size", "background", "elements"} or not isinstance(changes, Mapping):
            raise TemplateError(f"{where}: takes 'size', 'background' and 'elements' (an object)")
        for key, change in changes.items():
            if key not in names:
                raise TemplateError(f"{where}: no element has the id {str(key)[:60]!r}")
            if change is not None and (not isinstance(change, Mapping) or "type" in change):
                raise TemplateError(f"{where}: {key!r} must be null or what changes, not its type")
        kept = []
        for element in elements:
            change = changes.get(element.get("id"), {}) if isinstance(element, Mapping) else {}
            if change is not None:
                kept.append({**element, **change} if change else element)
        changed = {k: version[k] for k in ("size", "background") if k in version}
        out[str(name)] = {**main, **changed, "elements": kept}
    return out
