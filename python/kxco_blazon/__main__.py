"""Command line: draw a scene file and report anything that looks wrong."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .scene import render


class _Guide(argparse.Action):
    def __call__(self, parser: argparse.ArgumentParser, *_: object) -> None:
        print((Path(__file__).parent / "guide.md").read_text(encoding="utf-8"))
        parser.exit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon", description="Draw a JSON scene as a PNG, JPEG or WebP."
    )
    parser.add_argument("scene", help='scene file, or "-" for standard input')
    parser.add_argument("output", help="picture to write")
    parser.add_argument(
        "--allow",
        metavar="FOLDER",
        action="append",
        default=[],
        help="let the scene use files in this folder too; can be repeated",
    )
    parser.add_argument("--guide", action=_Guide, nargs=0, help="print the guide for AI agents")
    parser.add_argument("--version", action="version", version=__version__)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser.parse_args(argv)

    try:
        if args.scene == "-":
            raw, base = sys.stdin.buffer.read(), Path(".")
        else:
            raw, base = Path(args.scene).read_bytes(), Path(args.scene).parent
        jpeg = Path(args.output).suffix.lower() in (".jpg", ".jpeg")
        scene = json.loads(raw.decode("utf-8-sig"))
        white = (255, 255, 255) if jpeg else None
        result = render(scene, base=base, allow=args.allow, flatten=white)
        image = result.image
        image.save(args.output)
    except RecursionError:
        print("error: the scene is nested too deeply", file=sys.stderr)
        return 1
    except (OSError, ValueError, MemoryError) as e:
        print(f"error: {e or 'not enough memory'}", file=sys.stderr)
        return 1

    print(f"wrote {args.output} ({image.width}x{image.height})")
    for line in result.layout:
        print(f"  {line}")
    for warning in result.warnings:
        print(f"warning: {warning}")
    if not result.warnings:
        print("no layout problems found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
