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

__all__ = ["TemplateError", "fields", "fill", "included", "load"]

BLANK = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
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
