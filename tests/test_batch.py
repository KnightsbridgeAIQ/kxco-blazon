from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from test_seal import Ledger, ledger  # noqa: F401

from kxco_blazon import AIImage, batch, seal, template
from kxco_blazon.__main__ import main
from kxco_blazon.scene import SceneError, render

KEY = seal.Key.generate()
SCENE: dict[str, Any] = {
    "fields": {"name": "Who", "place": {"default": "Here"}},
    "size": [300, 120],
    "background": "$paper",
    "elements": [
        {"type": "text", "text": "{{name}}", "box": [10, 10, 280, 50], "size": 24, "color": "$ink"},
        {"type": "text", "text": "{{place}}", "box": [10, 70, 280, 40], "size": 24, "color": "$ink"},
    ],
}


def rows(count: int) -> list[dict[str, str]]:
    return [{"name": f"Person {i}"} for i in range(count)]


def anchor(_: str) -> dict[str, Any]:
    return {"txHash": "0x" + "ab" * 32, "blockNumber": 7}


@pytest.mark.parametrize("count", [1, 2, 3, 5, 8, 13])
def test_one_record_proves_every_picture(tmp_path: Path, count: int) -> None:
    asked: list[str] = []

    def record(digest: str) -> dict[str, Any]:
        asked.append(digest)
        return anchor(digest)

    done = batch.run(SCENE, rows(count), tmp_path / "out", key=KEY, record=record, label="name")
    assert len(asked) == 1 and len(done.files) == count and done.anchor == anchor("")
    for name in done.files:
        found = seal.verify((tmp_path / "out" / name).read_bytes(), trusted=[KEY.fingerprint])
        assert found.ok and found.anchor == anchor("") and found.payload_hash == asked[0]
    assert found.payload["title"] == f"Person {count - 1}"


def test_a_seal_cannot_borrow_a_record(tmp_path: Path) -> None:
    out = tmp_path / "out"
    done = batch.run(SCENE, rows(3), out, key=KEY, record=anchor)
    data = (out / done.files[0]).read_bytes()
    bare, good = seal.unwrap(data)
    other = seal.unwrap((out / done.files[1]).read_bytes())[1]
    assert good and other
    late = seal.seal(bare, KEY)
    path = good["batch"]["path"]
    for changed in (
        {**late, "batch": good["batch"]},
        {**good, "batch": other["batch"]},
        {**good, "batch": {**good["batch"], "path": path[:-1]}},
        {**good, "batch": {**good["batch"], "path": ["X" + path[0][1:], *path[1:]]}},
        {**good, "batch": {**good["batch"], "path": path * 40}},
        {**good, "batch": {**good["batch"], "path": None}},
        {**good, "batch": []},
        {**good, "batch": {"path": path, "envelope": late["envelope"]}},
    ):
        assert seal.verify(bare, changed).status == "forged"
    stranger = seal.Key.generate()
    _, theirs = batch.tree([b"x" * 32])
    fake = seal.attest({"type": seal.BATCH, "root": "00", "count": 1}, stranger, anchor)
    swapped = {**good, "batch": {"envelope": fake, "path": theirs[0]}}
    assert seal.verify(bare, swapped).status == "forged"


def test_tree_shape() -> None:
    leaves = [hashlib.sha256(bytes([i])).digest() for i in range(3)]
    root, paths = batch.tree(leaves)
    pair = hashlib.sha256(b"\1" + leaves[0] + leaves[1]).digest()
    assert root == hashlib.sha256(b"\1" + pair + leaves[2]).digest()
    assert [len(p) for p in paths] == [2, 2, 1]


def test_all_or_nothing(tmp_path: Path) -> None:
    def refuse(_: str) -> dict[str, Any]:
        raise OSError("no")

    bad = {**SCENE, "elements": [*SCENE["elements"], {"type": "image", "path": "{{name}}", "box": [0, 0, 9, 9]}]}
    with pytest.raises(batch.BatchError, match="picture 1"):
        batch.run(bad, rows(4), tmp_path / "out", key=KEY)
    with pytest.raises(batch.BatchError, match="picture 2: no value for: name"):
        batch.run(SCENE, [{"name": "a"}, {"place": "b"}], tmp_path / "out")
    with pytest.raises(OSError, match="no"):
        batch.run(SCENE, rows(2), tmp_path / "out", key=KEY, record=refuse)
    for options in ({"record": anchor}, {"pages": True}, {"label": "nope"}):
        with pytest.raises(batch.BatchError):
            batch.run(SCENE, rows(1), tmp_path / "out", **options)  # type: ignore[arg-type]
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "mine.txt").write_text("keep")
    with pytest.raises(batch.BatchError, match="already exists"):
        batch.run(SCENE, rows(1), tmp_path / "out")
    assert (tmp_path / "out" / "mine.txt").read_text() == "keep"


def test_names_cannot_lead_anywhere(tmp_path: Path) -> None:
    people = ["../../up", "CON", "a/b\\c", "Zoë Ångström", "", "x" * 300, "same", "SAME"]
    done = batch.run(SCENE, [{"name": p} for p in people], tmp_path / "out", label="name")
    assert done.files[0] == "0001-up.png" and done.files[3] == "0004-Zoë-Ångström.png"
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == sorted(done.files)
    assert [p.name for p in tmp_path.iterdir()] == ["out"]


def test_pages_are_safe_and_complete(tmp_path: Path) -> None:
    nasty = '<script>alert(1)</script>"{x}'
    done = batch.run(
        SCENE, [{"name": nasty}], tmp_path / "o", key=KEY, label="name", pages=True, record=anchor
    )
    (folder,) = (tmp_path / "o" / "check").iterdir()
    page = (folder / "index.html").read_text("utf-8")
    assert "<script>" not in page and "&lt;script&gt;" in page and "{x}" in page
    assert KEY.fingerprint in page and folder.name in page and "0x" + "ab" * 32 in page
    assert (folder / "picture.png").read_bytes() == (tmp_path / "o" / done.files[0]).read_bytes()


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        (b"", "empty"),
        (b"name\n", "no rows"),
        (b"name,name\na,b\n", "same name"),
        (b"name,place\na\n", "row 2: 1 cells"),
        (b"name\n\xff\xfe\n", "UTF-8"),
        (b'name\n"open', "cannot be read"),
        (b"name\n" + b"a\n" * (batch.MAX_ROWS + 1), "at most"),
    ],
)
def test_bad_tables(raw: bytes, why: str) -> None:
    with pytest.raises(batch.BatchError, match=why):
        batch.read_table(raw)


def test_good_table() -> None:
    raw = b'\xef\xbb\xbfname, place\r\n"Doe, Jo",Rome\r\n,\r\nAnn,\r\n'
    assert batch.read_table(raw) == [
        {"name": "Doe, Jo", "place": "Rome"},
        {"name": "Ann", "place": ""},
    ]


def test_command(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ledger: tuple[Ledger, str],  # noqa: F811
) -> None:
    _, url = ledger
    key, spec, table = tmp_path / "key", tmp_path / "c.scene.json", tmp_path / "t.csv"
    KEY.save(key)
    assert main(["new", "sealed-certificate", str(spec)]) == 0
    table.write_text(
        "name,reason,issuer,date,check,email\n"
        + "".join(
            f"Person {i},has completed the course,Example Ltd,1 January 2027,"
            "https://example.com/check/{id},x\n"
            for i in range(3)
        )
    )
    args = ["batch", str(spec), str(table), str(tmp_path / "out"), "--label", "name"]
    assert main([*args, "--seal", str(key), "--pages", "--record", "--relay", url]) == 0
    said = capsys.readouterr().out
    assert "columns not used: email" in said and "together, in block 90" in said
    assert "no layout problems found" in said
    one = str(tmp_path / "out" / "0002-Person-1.png")
    assert main(["verify", one, "--signer", str(key), "--chain", "--rpc", url]) == 0
    assert "Armature since" in capsys.readouterr().out
    assert main(args) == 1
    with pytest.raises(SystemExit):
        main([*args, "--record"])


# Several versions

SIZED: dict[str, Any] = {
    "size": [200, 100],
    "background": "#000000",
    "elements": [
        {"id": "a", "type": "rect", "box": [0, 0, 50, 50], "color": "#FF0000"},
        {"id": "b", "type": "rect", "box": [100, 0, 50, 50], "color": "#00FF00"},
    ],
    "versions": {
        "tall": {"size": [100, 200], "elements": {"a": {"box": [0, 150, 50, 50]}, "b": None}},
        "wide": {"size": [400, 100], "background": "#0000FF"},
    },
}


def test_versions(tmp_path: Path) -> None:
    versions = template.versions(SIZED)
    assert list(versions) == ["", "tall", "wide"]
    tall = render(versions["tall"]).image
    assert tall.size == (100, 200) and tuple(tall.to_numpy()[160, 10]) == (255, 0, 0)
    assert not (tall.to_numpy()[..., 1] > 0).any()
    assert tuple(render(versions["wide"]).image.to_numpy()[90, 390]) == (0, 0, 255)
    with pytest.raises(SceneError, match="several versions"):
        render(SIZED)

    spec, out = tmp_path / "s.json", tmp_path / "x.png"
    spec.write_text(json.dumps(SIZED))
    assert main([str(spec), str(out)]) == 0
    assert {p.name for p in tmp_path.glob("*.png")} == {"x.png", "x-tall.png", "x-wide.png"}
    assert AIImage.open(tmp_path / "x-tall.png").size == (100, 200)
    assert main([str(spec), str(tmp_path / "y.png"), "--only", "tall"]) == 0
    assert {p.name for p in tmp_path.glob("y*")} == {"y-tall.png"}
    assert main([str(spec), str(out), "--only", "huge"]) == 1


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"Bad Name": {"size": [1, 1]}},
        {"../x": {"size": [1, 1]}},
        {"a": {}},
        {"a": {"size": [1, 1], "extra": 1}},
        {"a": {"size": [1, 1], "elements": []}},
        {"a": {"size": [1, 1], "elements": {"zz": None}}},
        {"a": {"size": [1, 1], "elements": {"a": {"type": "text"}}}},
        {f"n{i}": {"size": [1, 1]} for i in range(21)},
    ],
)
def test_bad_versions(bad: Any) -> None:
    with pytest.raises(template.TemplateError):
        template.versions({**SIZED, "versions": bad})
