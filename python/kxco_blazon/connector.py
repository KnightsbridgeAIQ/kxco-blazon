"""A connector (MCP server) that lets a chat assistant draw with Blazon.

It speaks the Model Context Protocol over standard input and output, one JSON
message a line, and works in a single folder chosen by whoever starts it. It opens
no network port.
"""

from __future__ import annotations

import base64
import json
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from . import AIImage, __version__, _icons, pdf, seal, template
from .brand import Brand
from .scene import SceneError, render

__all__ = ["Connector", "serve"]

#: Each request names its version in ``_meta`` from 2026 on. Before that, a client
#: agreed on one with ``initialize``.
CURRENT = "2026-07-28"
EARLIER = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
META = "io.modelcontextprotocol/"
MAX_LINE = 8 << 20
MAX_LISTED = 200
#: Assistants see pictures no larger than about this anyway.
PREVIEW = 1400
KINDS = {"png": "png", "jpg": "jpeg", "webp": "webp", "pdf": "pdf", "gif": "gif"}
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)", re.I)

INTRO = """\
You are using Blazon through its connector, so where this guide runs a command, use a tool:
- `draw` draws a scene, saves it and the picture, and shows you the result.
- `template` lists the templates, or gives you one to change. Fill its fields with `values`.
- `icons` finds icons by what they show.
- `files` lists the pictures and fonts a scene can use. Name them by the path shown there.
- `verify` checks a sealed picture.
Brand kits, sealing keys and batches are set up by the user, not through the connector.

"""

Json = dict[str, Any]


class _Refused(Exception):
    """A request that breaks the protocol, as its error code and message."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.error: Json = {"code": code, "message": message}
        if data is not None:
            self.error["data"] = data


def _schema(required: Sequence[str] = (), **properties: Json) -> Json:
    out: Json = {"type": "object", "properties": properties, "additionalProperties": False}
    return {**out, "required": list(required)} if required else out


TOOLS: list[Json] = [
    {
        "name": "guide",
        "title": "Read the drawing guide",
        "description": "How to design a picture as a Blazon scene. Read this before the first drawing.",
        "inputSchema": _schema(),
    },
    {
        "name": "draw",
        "title": "Draw a picture",
        "description": (
            "Draw a banner, cover, social post, card, chart or certificate from a JSON scene. "
            "Saves the picture and its scene in the user's Blazon folder, and returns the "
            "picture with a list of layout problems. Fix those and draw again under the same "
            "name. Call guide first to learn the scene format."
        ),
        "inputSchema": _schema(
            ("name", "scene"),
            name={
                "type": "string",
                "description": "File name without an ending: letters, digits, spaces, - and _",
            },
            scene={"type": "object", "description": "The scene, as the guide describes"},
            values={
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "What goes in the fields, if the scene is a template",
            },
            format={"type": "string", "enum": list(KINDS), "default": "png"},
            width={"type": "string", "description": "Printed width of a PDF, such as 210mm"},
            bleed={"type": "string", "description": "Bleed of a PDF, such as 3mm"},
            replace={
                "type": "boolean",
                "default": False,
                "description": "Replace files that were there before this conversation. "
                "Ask the user first.",
            },
        ),
    },
    {
        "name": "template",
        "title": "Get a template",
        "description": "List the ready-made templates, or get the scene of one by name.",
        "inputSchema": _schema(name={"type": "string"}),
    },
    {
        "name": "icons",
        "title": "Find icons",
        "description": "Find the names of icons by what they show or stand for, such as 'coffee'.",
        "inputSchema": _schema(("about",), about={"type": "string"}),
    },
    {
        "name": "files",
        "title": "List pictures and fonts",
        "description": "List the pictures, fonts and scenes in the user's Blazon folder.",
        "inputSchema": _schema(),
    },
    {
        "name": "verify",
        "title": "Check a sealed picture",
        "description": "Check whether a picture in the Blazon folder is exactly as it was sealed.",
        "inputSchema": _schema(
            ("picture",),
            picture={"type": "string", "description": "Its path, as files lists it"},
            signer={
                "type": "string",
                "description": "Fingerprint (64 characters) of the key you expect",
            },
        ),
    },
]
for _tool in TOOLS:
    _reads = _tool["name"] != "draw"
    _tool["annotations"] = {
        "readOnlyHint": _reads,
        "openWorldHint": False,
        **({} if _reads else {"destructiveHint": True, "idempotentHint": True}),
    }


def _say(text: str) -> Json:
    return {"type": "text", "text": text}


@dataclass
class Connector:
    folder: Path
    allow: Sequence[str | Path] = ()
    brand: Brand | None = None
    #: Seals every picture drawn.
    key: seal.Key | None = None
    _mine: set[Path] = field(default_factory=set)

    # Tools

    def guide(self) -> list[Json]:
        text = (Path(__file__).parent / "guide.md").read_text(encoding="utf-8")
        if self.brand:
            text += f"\n## This user's brand kit: {self.brand.name}\n\nUse these names.\n\n"
            for table in (self.brand.colors, self.brand.fonts):
                text += "".join(f"- `${name}`: {Path(v).name}\n" for name, v in table.items())
            text += "".join(f"- `${name}`: a picture\n" for name in self.brand.images)
            text += f"- rules: `{json.dumps(self.brand.rules)}`\n"
        return [_say(INTRO + text)]

    def template(self, name: str | None = None) -> list[Json]:
        if name is not None:
            return [_say(json.dumps(template.load(name), ensure_ascii=False, indent=1))]
        lines = []
        for known in template.included():
            scene = template.load(known)
            lines.append(f"{known} ({scene['size'][0]}x{scene['size'][1]})")
            for key, entry in template.fields(scene).items():
                default = f" [{entry['default']}]" if "default" in entry else ""
                lines.append(f"  {key}: {entry.get('about', '')}{default}")
        return [_say("\n".join(lines))]

    def icons(self, about: str) -> list[Json]:
        found = _icons.search(about[:200])
        return [_say("\n".join(found) or "No icon for that. Try another word for it.")]

    def files(self) -> list[Json]:
        endings = (".png", ".jpg", ".jpeg", ".webp", ".pdf", ".ttf", ".otf", ".ttc", ".scene.json")
        found: list[str] = []
        # Two folders deep: enough for a folder of logos, and never a walk of a whole disk.
        for pattern in ("*", "*/*"):
            for path in self.folder.glob(pattern):
                if path.name.lower().endswith(endings) and not path.name.startswith("."):
                    found.append(path.relative_to(self.folder).as_posix())
                if len(found) > MAX_LISTED:
                    break
        more = f"\nand more than {MAX_LISTED} in all" if len(found) > MAX_LISTED else ""
        return [_say("\n".join(sorted(found[:MAX_LISTED])) + more if found else "The folder is empty.")]

    def verify(self, picture: str, signer: str | None = None) -> list[Json]:
        path = self._inside(picture)
        if signer is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", signer):
            raise ValueError("'signer' is a fingerprint of 64 characters, 0-9 and a-f")
        trusted = [signer] if signer else [self.key.fingerprint] if self.key else None
        data = path.read_bytes()
        beside = path.with_name(path.name + ".seal.json")
        given = None
        if seal.unwrap(data)[1] is None and beside.exists():
            with beside.open("rb") as f:
                given = seal.read(f.read(seal.MAX_SEAL + 1))
        found = seal.verify(data, given, trusted=trusted)
        lines = [f"status: {found.status} ({MEANING[found.status]})"]
        if found.fingerprint:
            lines.append(f"signer: {found.fingerprint}")
            lines.append(
                {
                    True: "This is the expected signer.",
                    False: "WRONG SIGNER: not the expected key.",
                    None: "Signer not checked: anyone can seal a picture with their own key. "
                    "Ask the user for the fingerprint they expect.",
                }[found.trusted]
            )
        return [_say("\n".join(lines))]

    def draw(
        self,
        name: str,
        scene: Json,
        values: Json | None = None,
        format: str = "png",
        width: str | None = None,
        bleed: str | None = None,
        replace: bool = False,
    ) -> list[Json]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,79}", name) or RESERVED.fullmatch(name):
            raise ValueError("'name' is up to 80 letters, digits, spaces, - and _, without an ending")
        if values and not all(isinstance(v, str) for v in values.values()):
            raise ValueError("'values' must all be text")
        paper = None
        if format == "pdf":
            paper = pdf.Paper(
                pdf.length(width) if width else None, pdf.length(bleed) if bleed else 0
            )
        elif width or bleed:
            raise ValueError("'width' and 'bleed' are for the pdf format")

        filled = template.fill(scene, values or {}) if "fields" in scene or values else scene
        versions = template.versions(filled) if "versions" in filled else {"": filled}
        source = self.folder / f"{name}.scene.json"
        paths = {v: self.folder / f"{name}{'-' + v if v else ''}.{format}" for v in versions}
        beside = [p.with_name(p.name + ".seal.json") for p in paths.values()] if self.key else []
        taken = [p.name for p in (source, *paths.values(), *beside) if p not in self._mine and p.exists()]
        if taken and not replace:
            raise ValueError(
                f"already there: {', '.join(taken[:5])}. Choose another name, or ask the user "
                "whether to replace it and then set 'replace'"
            )

        # Everything is drawn before anything is written.
        ready: list[tuple[Path, bytes]] = []
        shown: list[Json] = []
        for version, part in versions.items():
            seal_id = seal.new_id() if self.key else None
            try:
                done = render(
                    part,
                    base=self.folder,
                    allow=self.allow,
                    flatten=(255, 255, 255) if format == "jpg" else None,
                    seal_id=seal_id,
                    brand=self.brand,
                    paper=paper,
                    animate=format == "gif",
                )
            except SceneError as e:
                raise ValueError(f"version {version!r}: {e}" if version else str(e)) from None
            kind: Any = KINDS[format]
            data = done.pdf or done.gif or done.image.to_bytes(kind)
            path = paths[version]
            if self.key:
                made = seal.seal(data, self.key, seal_id=seal_id)
                ready.append(
                    (path.with_name(path.name + ".seal.json"), (json.dumps(made, indent=1) + "\n").encode())
                )
                data = seal.wrap(data, made) if format == "png" else data
            ready.append((path, data))
            report = [f"{path.name} ({done.image.width}x{done.image.height})", *done.layout[:60]]
            report += [f"warning: {w}" for w in done.warnings[:60]]
            if not done.warnings:
                report.append("no layout problems found")
            shown += [_say("\n".join(report)), _preview(done.image)]
        ready.append((source, (json.dumps(scene, ensure_ascii=False, indent=1) + "\n").encode()))
        for path, data in ready:
            path.write_bytes(data)
            self._mine.add(path)
        sealed = f" Sealed by key {self.key.kid}." if self.key else ""
        return [_say(f"Saved in {self.folder}.{sealed}"), *shown]

    def _inside(self, name: str) -> Path:
        path = self.folder / name
        # Judged by name first: on Windows, looking at a network path signs in to it.
        parts = Path(name).parts
        if "\0" in name or not parts or ".." in parts or Path(name).anchor or ":" in name:
            raise ValueError("give a path inside the Blazon folder")
        if not path.resolve().is_relative_to(self.folder.resolve()) or not path.is_file():
            raise ValueError(f"no such file in the Blazon folder: {name[:80]!r}")
        if path.stat().st_size > seal.MAX_PIXELS * 4:
            raise ValueError("the file is too large")
        return path

    # Protocol

    def answer(self, message: Any) -> Any:
        """The reply to one message, or ``None`` if it wants none."""
        if isinstance(message, list):  # only the 2025-03-26 version has these
            if not message:
                return _error(None, _Refused(-32600, "Invalid request"))
            return [r for r in map(self.answer, message[:100]) if r is not None] or None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, _Refused(-32600, "Invalid request"))
        method, number = message.get("method"), message.get("id")
        if "id" not in message or (method is None and ("result" in message or "error" in message)):
            return None  # a notification, or a reply to something we never ask
        if isinstance(number, bool) or not isinstance(number, (str, int)):
            return _error(None, _Refused(-32600, "Invalid request"))
        params = message.get("params", {})
        try:
            if not isinstance(method, str) or not isinstance(params, dict):
                raise _Refused(-32600, "Invalid request")
            return {"jsonrpc": "2.0", "id": number, "result": self._handle(method, params)}
        except _Refused as e:
            return _error(number, e)

    def _handle(self, method: str, params: Json) -> Json:
        about: Json = {"name": "kxco-blazon", "title": "KXCO Blazon", "version": __version__}
        advice = "Draws pictures from JSON scenes. Call the guide tool before the first drawing."
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {
                "protocolVersion": asked if asked in EARLIER else EARLIER[0],
                "capabilities": {"tools": {}},
                "serverInfo": about,
                "instructions": advice,
            }
        meta = params.get("_meta")
        meta = meta if isinstance(meta, dict) else {}
        modern = META + "protocolVersion" in meta
        if modern:
            asked = meta[META + "protocolVersion"]
            if asked != CURRENT:
                raise _Refused(
                    -32022,
                    "Unsupported protocol version",
                    {"supported": [CURRENT, *EARLIER], "requested": str(asked)[:40]},
                )
            if not isinstance(meta.get(META + "clientCapabilities"), dict):
                raise _Refused(-32602, f"Missing {META}clientCapabilities")
        # What a client may keep, and for how long.
        keep = {"ttlMs": 3_600_000, "cacheScope": "public"}
        out: Json
        if method == "server/discover":
            if not modern:
                raise _Refused(-32602, f"Missing {META}protocolVersion")
            out = {
                "supportedVersions": [CURRENT, *EARLIER],
                "capabilities": {"tools": {}},
                "instructions": advice,
                **keep,
            }
        elif method == "tools/list":
            out = {"tools": TOOLS, **(keep if modern else {})}
        elif method == "tools/call":
            out = self._call(params)
        elif method == "ping" and not modern:
            return {}
        else:
            raise _Refused(-32601, "Method not found")
        if modern:
            out = {"resultType": "complete", **out, "_meta": {META + "serverInfo": about}}
        return out

    def _call(self, params: Json) -> Json:
        name, given = params.get("name"), params.get("arguments")
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if tool is None:
            raise _Refused(-32602, f"Unknown tool: {str(name)[:60]}")
        given = {} if given is None else given
        try:
            _check(tool["inputSchema"], given)
            run: Callable[..., list[Json]] = getattr(self, tool["name"])
            return {"content": run(**given), "isError": False}
        except RecursionError:
            problem = "the scene is nested too deeply"
        except (OSError, ValueError, MemoryError) as e:
            problem = str(e) or "not enough memory"
        return {"content": [_say(f"error: {problem}")], "isError": True}


MEANING = {
    "genuine": "exactly the file that was sealed",
    "resaved": "saved again, but every pixel is as sealed",
    "changed": "not the file that was sealed, nor a plain copy of it",
    "forged": "the signature is wrong",
    "unsealed": "no seal in the picture or next to it",
}


def _error(number: Any, refused: _Refused) -> Json:
    return {"jsonrpc": "2.0", "id": number, "error": refused.error}


def _check(schema: Json, given: Any) -> None:
    """The little of JSON Schema that the tools above use."""
    if not isinstance(given, Mapping):
        raise ValueError("'arguments' must be an object")
    types = {"string": str, "object": dict, "boolean": bool}
    for key in schema.get("required", ()):
        if key not in given:
            raise ValueError(f"missing {key!r}")
    for key, value in given.items():
        want = schema["properties"].get(key)
        if want is None:
            raise ValueError(f"unknown argument {str(key)[:60]!r}")
        if not isinstance(value, types[want["type"]]):
            raise ValueError(f"{key!r} must be a JSON {want['type']}")
        if "enum" in want and value not in want["enum"]:
            raise ValueError(f"{key!r} must be one of {', '.join(want['enum'])}")


def _preview(image: AIImage) -> Json:
    """The picture as the assistant gets to see it."""
    scale = PREVIEW / max(image.width, image.height)
    if scale < 1:
        image = image.resize(max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    data, kind = image.to_bytes("png"), "image/png"
    if len(data) > 1 << 20:
        data, kind = image.to_rgb((255, 255, 255)).to_bytes("jpeg", quality=88), "image/jpeg"
    return {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": kind}


def serve(connector: Connector, incoming: IO[bytes], outgoing: IO[bytes]) -> None:
    """Answer messages until the other side closes the line."""
    while line := incoming.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = incoming.readline(MAX_LINE)
            reply: Any = _error(None, _Refused(-32600, "The message is too long"))
        elif not line.strip():
            continue
        else:
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                reply = _error(None, _Refused(-32700, "Parse error"))
            else:
                try:
                    reply = connector.answer(message)
                except Exception as e:  # one bad request must not end the conversation
                    print(f"kxco-blazon: {type(e).__name__}: {e}", file=sys.stderr)
                    number = message.get("id") if isinstance(message, dict) else None
                    reply = _error(number, _Refused(-32603, "Internal error"))
        if reply is not None:
            outgoing.write(json.dumps(reply).encode("ascii") + b"\n")
            outgoing.flush()
