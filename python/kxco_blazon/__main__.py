"""Command line: draw a scene file, report anything that looks wrong, and seal it."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import __version__, _icons, batch, chain, connector, pdf, seal, template
from .brand import Brand
from .scene import render

FORMATS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}


class _Guide(argparse.Action):
    def __call__(self, parser: argparse.ArgumentParser, *_: object) -> None:
        print((Path(__file__).parent / "guide.md").read_text(encoding="utf-8"))
        parser.exit()


def _kit_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allow",
        metavar="FOLDER",
        action="append",
        default=[],
        help="let the scene use files in this folder too; can be repeated",
    )
    parser.add_argument("--brand", metavar="FOLDER", help="brand kit to draw with")
    parser.add_argument(
        "--brand-signer",
        metavar="KEY",
        help="refuse the kit unless this signer signed it: public key file or fingerprint",
    )


def _kit(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Brand | None:
    if args.brand_signer and not args.brand:
        parser.error("--brand-signer goes with --brand")
    signer = seal.trusted_key(args.brand_signer) if args.brand_signer else None
    return Brand.load(args.brand, signer=signer) if args.brand else None


def _recorder(key: seal.Key, relay: str) -> seal.Record:
    return chain.Chain(key, os.environ.get("KXCO_LICENCE_KEY"), relay=relay).record


def _record_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--title", help="one line to sign and show with the seal; it is public")
    parser.add_argument(
        "--record",
        action="store_true",
        help="also record the seal's hash on Armature; needs KXCO_LICENCE_KEY",
    )
    parser.add_argument("--relay", default=chain.RELAY, help=argparse.SUPPRESS)


def _make_seal(data: bytes, key: seal.Key, args: argparse.Namespace, seal_id: str) -> Any:
    record = _recorder(key, args.relay) if args.record else None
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
        description="Draw a JSON scene as a PNG, JPEG, WebP, PDF or animated GIF.",
        epilog="Other commands: new, icons, batch, brand, keygen, seal, verify, connect. Each has its own --help.",
    )
    parser.add_argument("scene", help='scene file, or "-" for standard input')
    parser.add_argument("output", help="picture to write")
    parser.add_argument(
        "--width", metavar="LENGTH", help="printed width of a PDF, such as 210mm or 8.5in"
    )
    parser.add_argument(
        "--bleed", metavar="LENGTH", help="carry a PDF on past the edge, often 3mm, for trimming"
    )
    _kit_options(parser)
    parser.add_argument(
        "--set",
        metavar="NAME=VALUE",
        action="append",
        default=[],
        help="fill in a field of a template; can be repeated",
    )
    parser.add_argument("--seal", metavar="KEY", help="seal the picture with the key in this folder")
    _record_options(parser)
    parser.add_argument("--guide", action=_Guide, nargs=0, help="print the guide for AI agents")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--only", metavar="NAME", help='draw only this one of the scene\'s versions ("main" for its own)'
    )
    args = parser.parse_args(argv)
    if not args.seal and (args.record or args.title):
        parser.error("--record and --title go with --seal")
    brand = _kit(parser, args)
    values = {}
    for pair in args.set:
        name, equals, value = pair.partition("=")
        if not equals:
            parser.error(f"--set takes NAME=VALUE, got {pair!r}")
        values[name] = value

    if args.scene == "-":
        raw, base = sys.stdin.buffer.read(), Path(".")
    else:
        raw, base = Path(args.scene).read_bytes(), Path(args.scene).parent
    output = Path(args.output)
    kind: Any = FORMATS.get(output.suffix.lower())
    paper = None
    if output.suffix.lower() == ".pdf":
        kind = "pdf"
        paper = pdf.Paper(
            pdf.length(args.width) if args.width else None,
            pdf.length(args.bleed) if args.bleed else 0,
        )
    elif args.width or args.bleed:
        parser.error("--width and --bleed are for a .pdf")
    elif output.suffix.lower() == ".gif":
        kind = "gif"
    scene = json.loads(raw.decode("utf-8-sig"))
    if isinstance(scene, dict) and ("fields" in scene or values):
        scene = template.fill(scene, values)
    key = seal.Key.load(args.seal) if args.seal else None
    if isinstance(scene, dict) and "versions" in scene:
        versions = template.versions(scene)
    else:
        versions = {"": scene}
    if args.only:
        name = "" if args.only == "main" else args.only
        if name not in versions:
            raise ValueError(f"no version {args.only[:60]!r}; there are: main, {', '.join(versions)[2:]}")
        versions = {name: versions[name]}
    if key and kind is None:
        raise seal.SealError(f"{output}: a sealed picture is a .png, .jpg, .webp, .pdf or .gif file")

    white = (255, 255, 255) if kind == "jpeg" else None
    drawn = []
    for name, version in versions.items():
        seal_id = seal.new_id() if key else None
        try:
            result = render(
                version,
                base=base,
                allow=args.allow,
                flatten=white,
                seal_id=seal_id,
                brand=brand,
                paper=paper,
                animate=kind == "gif",
            )
        except ValueError as e:
            raise ValueError(f"version {name!r}: {e}" if name else str(e)) from None
        path = output.with_name(f"{output.stem}-{name}{output.suffix}") if name else output
        drawn.append((path, result, seal_id))
    for path, result, seal_id in drawn:
        image, whole = result.image, result.pdf or result.gif
        if key and seal_id:
            data = whole or image.to_bytes(kind)
            _write_sealed(path, data, _make_seal(data, key, args, seal_id))
        elif whole:
            path.write_bytes(whole)
        else:
            image.save(path)
        print(f"wrote {path} ({image.width}x{image.height})")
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
        prog="kxco-blazon seal", description="Seal a finished PNG, JPEG, WebP, PDF or GIF."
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


def _new(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon new",
        description="Copy a ready-made template to edit, show its fields, or list them all.",
    )
    parser.add_argument("template", nargs="?", help="name of the template")
    parser.add_argument("scene", nargs="?", help="scene file to write")
    args = parser.parse_args(argv)
    if not args.template:
        print("\n".join(template.listing()))
        return 0
    scene = template.load(args.template)
    print(f"{args.template} ({scene['size'][0]}x{scene['size'][1]})")
    for key, entry in template.fields(scene).items():
        default = entry.get("default")
        may = "" if default is None else f" [{default}]" if default else " [optional]"
        print(f"  {key}: {entry.get('about', '')}{may}")
    if args.scene:
        with open(args.scene, "xb") as f:
            f.write((template.FOLDER / f"{args.template}.scene.json").read_bytes())
        print(f"wrote {args.scene}; draw it with --set NAME=VALUE for each field")
    return 0


def _batch(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon batch",
        description="Draw one PNG for each row of a table, into a new folder: all, or none.",
    )
    parser.add_argument("template", help="scene file with fields")
    parser.add_argument("table", help="CSV file (UTF-8) whose first line names the fields")
    parser.add_argument("folder", help="new folder for the pictures")
    parser.add_argument("--label", metavar="FIELD", help="field for file names and seal titles")
    _kit_options(parser)
    parser.add_argument("--seal", metavar="KEY", help="seal each picture with the key in this folder")
    parser.add_argument(
        "--record",
        action="store_true",
        help="put one record for the whole batch on Armature; needs KXCO_LICENCE_KEY",
    )
    parser.add_argument(
        "--pages", action="store_true", help="also write a web page for checking each picture"
    )
    parser.add_argument("--relay", default=chain.RELAY, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if (args.record or args.pages) and not args.seal:
        parser.error("--record and --pages go with --seal")
    brand = _kit(parser, args)
    source = Path(args.template)
    scene = json.loads(source.read_bytes().decode("utf-8-sig"))
    if not isinstance(scene, dict):
        raise ValueError(f"{source}: expected an object")
    rows = batch.read_table(Path(args.table).read_bytes())
    extra = [name for name in rows[0] if name not in template.fields(scene)]
    if extra:
        print(f"columns not used: {', '.join(extra)}")
    key = seal.Key.load(args.seal) if args.seal else None
    done = batch.run(
        scene,
        rows,
        args.folder,
        base=source.parent,
        allow=args.allow,
        brand=brand,
        key=key,
        record=_recorder(key, args.relay) if key and args.record else None,
        label=args.label,
        pages=args.pages,
    )
    print(f"wrote {len(done.files)} pictures to {args.folder}")
    if key:
        print(f"each sealed by key {key.kid} ({key.alg})")
    if done.anchor:
        print(f"all recorded on Armature together, in block {done.anchor['blockNumber']}")
    for warning in done.warnings[:50]:
        print(f"warning: {warning}")
    if len(done.warnings) > 50:
        print(f"and {len(done.warnings) - 50} more warnings")
    if not done.warnings:
        print("no layout problems found")
    return 0


def _find_icons(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon icons", description="Find icons by what they show or stand for."
    )
    parser.add_argument("about", nargs="+", help="such as coffee")
    found = _icons.search(" ".join(parser.parse_args(argv).about))
    print("\n".join(found) or "no icon for that; try another word for it")
    return 0


def _brand(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon brand", description="Check a brand kit, show it, or sign it."
    )
    parser.add_argument("folder", help="folder holding brand.json")
    parser.add_argument("--sign", metavar="KEY", help="sign the kit with the key in this folder")
    parser.add_argument(
        "--signer", metavar="KEY", help="check that this signer signed it: public key or fingerprint"
    )
    args = parser.parse_args(argv)
    brand = Brand.load(args.folder, signer=seal.trusted_key(args.signer) if args.signer else None)
    print(brand.name)
    for what, table in (("colour", brand.colors), ("font", brand.fonts), ("image", brand.images)):
        for name, value in table.items():
            print(f"  {what} ${name}: {value}")
    for name, value in brand.rules.items():
        print(f"  rule {name}: {json.dumps(value)}")
    if args.signer:
        print("signed by that signer, and unchanged since")
    if args.sign:
        key = seal.Key.load(args.sign)
        print(f"signed by key {key.kid}; signature in {brand.sign(key)}")
    return 0


def _connect(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kxco-blazon connect",
        description="Let a chat assistant draw: an MCP server on standard input and output. "
        "The assistant's app starts this, not you.",
    )
    parser.add_argument("folder", help="the one folder it reads from and saves pictures in")
    _kit_options(parser)
    parser.add_argument("--seal", metavar="KEY", help="seal every picture with the key in this folder")
    args = parser.parse_args(argv)
    folder = Path(args.folder).absolute()
    if not folder.is_dir():
        raise ValueError(f"{folder}: no such folder; make it first")
    brand = _kit(parser, args)
    key = seal.Key.load(args.seal) if args.seal else None
    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    # Nothing but messages may reach the other side.
    sys.stdout = sys.stderr
    connector.serve(connector.Connector(folder, args.allow, brand, key), incoming, outgoing)
    return 0


COMMANDS: dict[str, Callable[[Sequence[str]], int]] = {
    "new": _new,
    "icons": _find_icons,
    "batch": _batch,
    "brand": _brand,
    "keygen": _keygen,
    "seal": _seal,
    "verify": _verify,
    "connect": _connect,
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
