"""Command line: draw a scene file, report anything that looks wrong, and seal it."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import __version__, chain, seal
from .scene import render

FORMATS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}


class _Guide(argparse.Action):
    def __call__(self, parser: argparse.ArgumentParser, *_: object) -> None:
        print((Path(__file__).parent / "guide.md").read_text(encoding="utf-8"))
        parser.exit()


def _record_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--title", help="one line to sign and show with the seal; it is public")
    parser.add_argument(
        "--record",
        action="store_true",
        help="also record the seal's hash on Armature; needs KXCO_LICENCE_KEY",
    )
    parser.add_argument("--relay", default=chain.RELAY, help=argparse.SUPPRESS)


def _make_seal(data: bytes, key: seal.Key, args: argparse.Namespace, seal_id: str) -> Any:
    record = None
    if args.record:
        record = chain.Chain(key, os.environ.get("KXCO_LICENCE_KEY"), relay=args.relay).record
    return seal.seal(data, key, title=args.title, seal_id=seal_id, record=record)


def _seal_path(picture: Path) -> Path:
    return picture.with_name(picture.name + ".seal.json")


def _write_sealed(path: Path, data: bytes, made: dict[str, Any]) -> None:
    beside = _seal_path(path)
    beside.write_text(json.dumps(made, indent=1) + "\n", encoding="utf-8")
    path.write_bytes(seal.wrap(data, made) if data.startswith(seal.PNG) else data)
    env = made["envelope"]
    print(f"sealed by key {env['kid']} ({env['alg']}); seal kept in {beside}")
    if "anchor" in env:
        print(f"recorded on Armature in block {env['anchor']['blockNumber']}")


def _draw(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon",
        description="Draw a JSON scene as a PNG, JPEG or WebP.",
        epilog="Other commands: keygen, seal, verify. Each has its own --help.",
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
    parser.add_argument("--seal", metavar="KEY", help="seal the picture with the key in this folder")
    _record_options(parser)
    parser.add_argument("--guide", action=_Guide, nargs=0, help="print the guide for AI agents")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    if not args.seal and (args.record or args.title):
        parser.error("--record and --title go with --seal")

    if args.scene == "-":
        raw, base = sys.stdin.buffer.read(), Path(".")
    else:
        raw, base = Path(args.scene).read_bytes(), Path(args.scene).parent
    output = Path(args.output)
    kind: Any = FORMATS.get(output.suffix.lower())
    scene = json.loads(raw.decode("utf-8-sig"))
    key = seal.Key.load(args.seal) if args.seal else None
    seal_id = seal.new_id() if key else None
    white = (255, 255, 255) if kind == "jpeg" else None
    result = render(scene, base=base, allow=args.allow, flatten=white, seal_id=seal_id)
    image = result.image
    if key and seal_id:
        if kind is None:
            raise seal.SealError(f"{output}: a sealed picture is a .png, .jpg or .webp file")
        data = image.to_bytes(kind)
        _write_sealed(output, data, _make_seal(data, key, args, seal_id))
    else:
        image.save(output)

    print(f"wrote {output} ({image.width}x{image.height})")
    for line in result.layout:
        print(f"  {line}")
    for warning in result.warnings:
        print(f"warning: {warning}")
    if not result.warnings:
        print("no layout problems found")
    return 0


def _keygen(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon keygen", description="Make an ML-DSA-87 key to seal pictures with."
    )
    parser.add_argument("folder", help="new folder for the key")
    args = parser.parse_args(argv)
    key = seal.Key.generate()
    key.save(args.folder)
    print(f"wrote {args.folder}")
    print(f"fingerprint: {key.fingerprint}")
    print("Publish the fingerprint or public-key.hex, so others can check your seals.")
    print("Keep secret-key.hex private and backed up. Anyone who has it can seal as you.")
    return 0


def _seal(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon seal", description="Seal a finished PNG, JPEG or WebP picture."
    )
    parser.add_argument("picture")
    parser.add_argument("--key", required=True, metavar="FOLDER", help="folder holding the key")
    _record_options(parser)
    args = parser.parse_args(argv)
    path = Path(args.picture)
    data, _ = seal.unwrap(path.read_bytes())
    made = _make_seal(data, seal.Key.load(args.key), args, seal.new_id())
    _write_sealed(path, data, made)
    return 0


def _verify(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon verify",
        description="Check a picture against its seal.",
        epilog="Exit status: 0 if the picture is as sealed by a signer you named, "
        "1 if not, 3 if it is as sealed but you named no signer.",
    )
    parser.add_argument("picture")
    parser.add_argument(
        "--seal", metavar="FILE", help="seal file, if not inside the picture or next to it"
    )
    parser.add_argument(
        "--signer",
        metavar="KEY",
        action="append",
        help="a signer you trust: public key file or 64-character fingerprint; can be repeated",
    )
    parser.add_argument("--chain", action="store_true", help="look the record up on Armature")
    parser.add_argument(
        "--rpc", default=chain.RPC, metavar="URL", help="Armature server to ask, such as your own"
    )
    args = parser.parse_args(argv)
    path = Path(args.picture)
    data = path.read_bytes()
    trusted = [seal.trusted_key(s) for s in args.signer] if args.signer else None
    beside = Path(args.seal) if args.seal else _seal_path(path)
    given = None
    if args.seal or (beside.exists() and seal.unwrap(data)[1] is None):
        with beside.open("rb") as f:
            given = seal.read(f.read(seal.MAX_SEAL + 1))
    found = seal.verify(data, given, trusted=trusted)

    # "Genuine" is kept for a signer the caller named. Anyone can seal a picture.
    word = "GENUINE" if found.trusted else "UNCHANGED"
    if found.trusted is False and found.status in ("genuine", "resaved"):
        print("WRONG SIGNER: sealed with a key that is not one you named")
    else:
        print(
            {
                "genuine": f"{word}: exactly the file that was sealed",
                "resaved": f"{word}, but saved again: every pixel is as sealed, the file is not",
                "changed": "CHANGED: this is not the file that was sealed, nor a plain copy of it",
                "forged": "FORGED OR DAMAGED: the signature is wrong",
                "unsealed": "NOT SEALED: no seal in the picture or next to it",
            }[found.status]
        )
    if found.status in ("forged", "unsealed"):
        return 1
    print(f"  signer: {found.fingerprint}")
    title, name = found.payload.get("title"), found.payload.get("id")
    if isinstance(title, str) and title.isprintable():
        print(f"  title:  {title[:200]}")
    if isinstance(name, str) and name.isprintable():
        print(f"  id:     {name[:64]}")
    print(f"  sealed: {found.claimed_time}, by the signer's own clock")
    if found.status == "changed" or found.trusted is False:
        return 1

    if args.chain:
        if not found.anchor or not found.payload_hash:
            print("NOT RECORDED: the seal names no record on Armature")
            return 1
        record = chain.look_up(found.anchor, found.payload_hash, rpc=args.rpc)
        print(f"  ledger: on Armature since {record.time:%Y-%m-%d %H:%M:%S} UTC, block {record.block}")
    elif found.anchor:
        print("  ledger: names a record on Armature; add --chain to look it up")
    if found.trusted is None:
        print("SIGNER NOT CHECKED: anyone can seal a picture with their own key.")
        print("Compare the signer above with one they published, or name it with --signer.")
        return 3
    return 0


COMMANDS: dict[str, Callable[[Sequence[str]], int]] = {
    "keygen": _keygen,
    "seal": _seal,
    "verify": _verify,
}


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] in COMMANDS:
            return COMMANDS[argv[0]](argv[1:])
        return _draw(argv)
    except RecursionError:
        print("error: the scene is nested too deeply", file=sys.stderr)
    except (OSError, ValueError, MemoryError) as e:
        print(f"error: {e or 'not enough memory'}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
