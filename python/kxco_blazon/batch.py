"""Many pictures from one template and a table, each sealed by itself.

Recording a batch takes a single ledger entry. It holds the root of a Merkle
tree over the seals, and each seal carries the few hashes that lead to it, so any
one picture can be checked without the others.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import seal, template
from .brand import Brand
from .scene import render

__all__ = ["BatchError", "Done", "read_table", "run"]

MAX_ROWS = 10_000


class BatchError(ValueError):
    """The batch cannot be made. Nothing has been written."""


@dataclass
class Done:
    files: list[str] = field(default_factory=list)
    #: Each starts with the row it is about.
    warnings: list[str] = field(default_factory=list)
    #: The ledger entry for the whole batch.
    anchor: dict[str, Any] | None = None


def read_table(data: bytes) -> list[dict[str, str]]:
    """Rows of a CSV file whose first line names the fields."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise BatchError("the table is not UTF-8; export it as 'CSV UTF-8'") from None
    try:
        lines = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as e:
        raise BatchError(f"the table cannot be read: {e}") from None
    if not lines or not lines[0]:
        raise BatchError("the table is empty")
    head = [h.strip() for h in lines[0]]
    if len(set(head)) != len(head):
        raise BatchError("two columns of the table have the same name")
    rows = []
    for number, line in enumerate(lines[1:], 2):
        if not any(cell.strip() for cell in line):
            continue
        if len(line) != len(head):
            raise BatchError(f"row {number}: {len(line)} cells where the table has {len(head)}")
        rows.append({k: v.strip() for k, v in zip(head, line)})
    if not rows:
        raise BatchError("the table has no rows")
    if len(rows) > MAX_ROWS:
        raise BatchError(f"at most {MAX_ROWS} rows, got {len(rows)}")
    return rows


# One record for many seals


def _leaf(payload_hash: bytes) -> bytes:
    return hashlib.sha256(b"\0" + payload_hash).digest()


def tree(leaves: Sequence[bytes]) -> tuple[bytes, list[list[str]]]:
    """Root of the tree, and for each leaf the way up to it."""
    level = [(leaf, [i]) for i, leaf in enumerate(leaves)]
    paths: list[list[str]] = [[] for _ in leaves]
    while len(level) > 1:
        above = []
        for (left, a), (right, b) in zip(level[::2], level[1::2]):
            for i in a:
                paths[i].append("R" + right.hex())
            for i in b:
                paths[i].append("L" + left.hex())
            above.append((seal.join(left, right), a + b))
        if len(level) % 2:
            above.append(level[-1])
        level = above
    return level[0][0], paths


def _record(made: Sequence[dict[str, Any]], key: seal.Key, record: seal.Record) -> dict[str, Any]:
    hashes = [hashlib.sha256(seal._unb64(m["envelope"]["payload"])).digest() for m in made]
    root, paths = tree([_leaf(h) for h in hashes])
    payload = {"type": seal.BATCH, "root": root.hex(), "count": len(made)}
    envelope = seal.attest(payload, key, record)
    for m, path in zip(made, paths):
        m["batch"] = {"envelope": envelope, "path": path}
    anchor: dict[str, Any] = envelope["anchor"]
    return anchor


def _slug(text: str) -> str:
    return re.sub(r"[^\w]+", "-", text).strip("-_")[:60]


def run(
    scene: Mapping[str, Any],
    rows: Sequence[Mapping[str, str]],
    folder: str | Path,
    *,
    base: str | Path = ".",
    allow: Sequence[str | Path] = (),
    brand: Brand | None = None,
    key: seal.Key | None = None,
    record: seal.Record | None = None,
    label: str | None = None,
    pages: bool = False,
) -> Done:
    """Draw one PNG a row into a new ``folder``: all of them, or none.

    ``label`` names the field used in file names and as the seals' title. ``pages``
    adds a web page for each picture, under ``check/<id>/``.
    """
    folder = Path(folder)
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise BatchError(f"{folder} already exists; choose a new folder")
    if (record or pages) and key is None:
        raise BatchError("records and check pages are for sealed pictures")
    known = template.fields(scene)
    if label is not None and label not in known:
        raise BatchError(f"the template has no field {label[:60]!r}")
    filled = []
    for number, row in enumerate(rows, 1):
        try:
            # An empty cell means the default, if the field has one.
            given = {
                k: v for k, v in row.items() if k in known and (v or "default" not in known[k])
            }
            filled.append(template.fill(scene, given))
        except template.TemplateError as e:
            raise BatchError(f"picture {number}: {e}") from None
    ids = [seal.new_id() for _ in rows]
    digits = max(4, len(str(len(rows))))
    titles = [row.get(label, "") if label else "" for row in rows]
    names = [
        f"{i:0{digits}d}{'-' + _slug(t) if _slug(t) else ''}.png" for i, t in enumerate(titles, 1)
    ]

    folder.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{folder.name}-", dir=folder.parent))
    try:

        def draw(i: int) -> tuple[list[str], dict[str, Any] | None]:
            try:
                out = render(
                    filled[i],
                    base=base,
                    allow=allow,
                    brand=brand,
                    seal_id=ids[i] if key else None,
                )
                data = out.image.to_bytes("png")
                made = None
                if key:
                    title = " ".join(titles[i].split())[:200] or None
                    made = seal.seal(data, key, title=title, seal_id=ids[i])
            except ValueError as e:
                raise BatchError(f"picture {i + 1}: {e}") from None
            (work / names[i]).write_bytes(data)
            return [f"picture {i + 1}: {w}" for w in out.warnings], made

        with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            jobs = [pool.submit(draw, i) for i in range(len(rows))]
            try:
                drawn = [job.result() for job in jobs]
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise
        done = Done(names, [w for warnings, _ in drawn for w in warnings])
        seals = [made for _, made in drawn if made]
        if key and record:
            done.anchor = _record(seals, key, record)
        for name, made in zip(names, seals):
            path = work / name
            path.write_bytes(seal.wrap(path.read_bytes(), made))
            text = json.dumps(made, indent=1) + "\n"
            (work / f"{name}.seal.json").write_text(text, encoding="utf-8")
            if pages:
                _page(work, name, made)
        if folder.exists():
            folder.rmdir()
        # mkdtemp keeps others out, which a finished folder should not.
        work.chmod(0o755)
        work.rename(folder)
        return done
    finally:
        shutil.rmtree(work, ignore_errors=True)


PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Check: {title}</title>
<style>
body {{ font: 17px/1.55 system-ui, sans-serif; color: #14181f; background: #f6f5f2; margin: 0 }}
main {{ max-width: 760px; margin: 0 auto; padding: 32px 20px 64px }}
h1 {{ font-size: 26px; line-height: 1.25; margin: 0 0 8px }}
img {{ width: 100%; height: auto; display: block; margin: 24px 0; box-shadow: 0 1px 8px #0003 }}
dt {{ color: #5a6270; font-size: 14px; margin-top: 14px }}
dd {{ margin: 0; overflow-wrap: anywhere }}
code {{ font-size: 15px }}
</style>
<main>
<h1>{title}</h1>
<p>This is the picture as it was sealed. Compare it with the one you have: if they differ,
yours is not genuine. Check as well that this page is on the issuer's own website.</p>
<img src="{file}" alt="{title}" width="{width}" height="{height}">
<dl>
<dt>Seal</dt><dd><code>{id}</code></dd>
<dt>Sealed</dt><dd>{time}</dd>
<dt>Signer's fingerprint</dt><dd><code>{signer}</code></dd>
{ledger}</dl>
<p>To check the signature yourself, download <a href="{file}" download>the picture</a>,
install Blazon and run:</p>
<p><code>kxco-blazon verify {file} --signer {signer}{chain}</code></p>
</main>
"""


def _page(work: Path, name: str, made: Mapping[str, Any]) -> None:
    opened = seal.open_envelope(made)
    assert opened
    envelope, raw, public = opened
    payload = json.loads(raw)
    folder = work / "check" / payload["id"]
    folder.mkdir(parents=True)
    shutil.copyfile(work / name, folder / "picture.png")
    anchor = made.get("batch", {}).get("envelope", {}).get("anchor")
    ledger = ""
    if anchor:
        ledger = (
            f"<dt>Recorded on Armature</dt><dd>block {anchor['blockNumber']}, "
            f"<code>{anchor['txHash']}</code></dd>\n"
        )
    page = PAGE.format(
        title=html.escape(payload.get("title") or "Sealed picture"),
        file="picture.png",
        width=payload["image"]["width"],
        height=payload["image"]["height"],
        id=payload["id"],
        time=html.escape(envelope["issuedAt"].replace("T", " ")[:16] + " UTC"),
        signer=hashlib.sha256(public).hexdigest(),
        ledger=ledger,
        chain=" --chain" if anchor else "",
    )
    (folder / "index.html").write_text(page, encoding="utf-8")

