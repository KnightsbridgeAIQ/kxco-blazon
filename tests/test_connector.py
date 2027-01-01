from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kxco_blazon import AIImage, connector, seal
from kxco_blazon.connector import CURRENT, META, Connector, serve

MODERN = {META + "protocolVersion": CURRENT, META + "clientCapabilities": {}}
SCENE: dict[str, Any] = {
    "size": [300, 150],
    "background": "#FFFFFF",
    "elements": [
        {"type": "text", "text": "Hi", "box": [20, 20, 260, 100], "size": 60, "color": "#14181F"}
    ],
}


def ask(link: Connector, method: str, **params: Any) -> dict[str, Any]:
    reply = link.answer({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert isinstance(reply, dict) and reply["jsonrpc"] == "2.0" and reply["id"] == 1
    return reply


def call(link: Connector, tool: str, **given: Any) -> tuple[bool, str, list[AIImage]]:
    result = ask(link, "tools/call", name=tool, arguments=given)["result"]
    words = "\n".join(c["text"] for c in result["content"] if c["type"] == "text")
    seen = [base64.b64decode(c["data"]) for c in result["content"] if c["type"] == "image"]
    return not result["isError"], words, [AIImage.from_bytes(s) for s in seen]


def files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_older_clients_agree_on_a_version(tmp_path: Path) -> None:
    link = Connector(tmp_path)
    for asked, given in (("2025-06-18", "2025-06-18"), ("2031-01-01", "2025-11-25"), (None, "2025-11-25")):
        result = ask(link, "initialize", protocolVersion=asked, capabilities={})["result"]
        assert result["protocolVersion"] == given
        assert "resultType" not in result and result["capabilities"] == {"tools": {}}
    assert ask(link, "ping")["result"] == {}
    assert link.answer({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert set(ask(link, "tools/list")["result"]) == {"tools"}


def test_newer_clients_name_their_version_each_time(tmp_path: Path) -> None:
    link = Connector(tmp_path)
    found = ask(link, "server/discover", _meta=MODERN)["result"]
    assert found["resultType"] == "complete" and CURRENT in found["supportedVersions"]
    assert {"ttlMs", "cacheScope"} <= found.keys()
    listed = ask(link, "tools/list", _meta=MODERN)["result"]
    assert {"ttlMs", "cacheScope", "resultType", "tools"} <= listed.keys()
    assert ask(link, "ping", _meta=MODERN)["error"]["code"] == -32601
    other = {**MODERN, META + "protocolVersion": "1900-01-01"}
    refused = ask(link, "tools/list", _meta=other)["error"]
    assert refused["code"] == -32022 and CURRENT in refused["data"]["supported"]
    assert ask(link, "server/discover")["error"]["code"] == -32602
    only = {META + "protocolVersion": CURRENT}
    assert ask(link, "tools/list", _meta=only)["error"]["code"] == -32602


def test_draws_saves_and_shows(tmp_path: Path) -> None:
    link = Connector(tmp_path)
    good, words, (seen,) = call(link, "draw", name="My card", scene=SCENE)
    assert good and "no layout problems found" in words
    assert files(tmp_path) == ["My card.png", "My card.scene.json"]
    assert (seen.to_numpy() == AIImage.open(tmp_path / "My card.png").to_numpy()).all()
    assert json.loads((tmp_path / "My card.scene.json").read_text("utf-8")) == SCENE
    # Its own picture can be drawn again; the preview of a large one is smaller.
    good, _, (seen,) = call(link, "draw", name="My card", scene={**SCENE, "size": [3000, 1500]})
    assert good and seen.size == (1400, 700)
    assert AIImage.open(tmp_path / "My card.png").size == (3000, 1500)


def test_files_that_were_there_are_kept(tmp_path: Path) -> None:
    (tmp_path / "a.png").write_bytes(b"precious")
    link = Connector(tmp_path)
    good, words, _ = call(link, "draw", name="a", scene=SCENE)
    assert not good and "already there: a.png" in words
    assert (tmp_path / "a.png").read_bytes() == b"precious" and files(tmp_path) == ["a.png"]
    assert call(link, "draw", name="a", scene=SCENE, replace=True)[0]


@pytest.mark.parametrize("name", ["", "../a", "a/b", "a\\b", "C:a", ".a", "a.png", "nul", "a\n", "x" * 81])
def test_names_stay_in_the_folder(tmp_path: Path, name: str) -> None:
    inner = tmp_path / "in"
    inner.mkdir()
    assert not call(Connector(inner), "draw", name=name, scene=SCENE)[0]
    assert files(tmp_path) == ["in"] and files(inner) == []


@pytest.mark.parametrize("path", ["../secret.png", "/etc/passwd", "//host/share/a.png", "C:\\a.png", "", ".", "a\0"])
def test_only_its_folder_is_read(tmp_path: Path, path: str) -> None:
    inner = tmp_path / "in"
    inner.mkdir()
    (tmp_path / "secret.png").write_bytes(AIImage.new(5, 5).to_bytes())
    link = Connector(inner)
    good, words, _ = call(link, "verify", picture=path)
    assert not good and "unsealed" not in words
    image = {"type": "image", "path": path or "x", "box": [0, 0, 9, 9]}
    assert not call(link, "draw", name="a", scene={**SCENE, "elements": [image]})[0]
    assert files(inner) == []


def test_templates_versions_and_pdf(tmp_path: Path) -> None:
    link = Connector(tmp_path)
    assert "announcement (" in call(link, "template")[1]
    scene = json.loads(call(link, "template", name="announcement")[1])
    blanks = {k: "Sample" for k, v in scene["fields"].items() if "default" not in v}
    assert not call(link, "draw", name="n", scene=scene)[0]
    good, _, seen = call(link, "draw", name="n", scene=scene, values=blanks)
    assert good and len(seen) == 1 + len(scene["versions"])
    assert call(link, "draw", name="p", scene=SCENE, format="pdf", width="90mm")[0]
    assert (tmp_path / "p.pdf").read_bytes().startswith(b"%PDF")
    assert not call(link, "draw", name="q", scene=SCENE, width="90mm")[0]
    listed = call(link, "files")[1].split("\n")
    assert "p.pdf" in listed and "n.scene.json" in listed


def test_seals_with_the_owners_key(tmp_path: Path) -> None:
    key = seal.Key.generate()
    link = Connector(tmp_path, key=key)
    for kind in ("png", "pdf"):
        good, words, _ = call(link, "draw", name=kind, scene=SCENE, format=kind)
        assert good and key.kid in words
        good, words, _ = call(link, "verify", picture=f"{kind}.{kind}")
        assert good and "status: genuine" in words and "expected signer" in words
    assert "WRONG SIGNER" in call(link, "verify", picture="png.png", signer="0" * 64)[1]
    assert "Signer not checked" in call(Connector(tmp_path), "verify", picture="png.png")[1]


@pytest.mark.parametrize(
    "given",
    [{}, {"name": "a"}, {"name": 1, "scene": {}}, {"name": "a", "scene": []}, {"name": "a", "scene": SCENE, "x": 1}]
    + [{"name": "a", "scene": SCENE, "format": "exe"}, {"name": "a", "scene": SCENE, "values": {"b": 1}}]
    + [{"name": "a", "scene": {**SCENE, "size": [1e9, 1]}}, {"name": "a", "scene": {"fields": []}}],
)
def test_wrong_arguments_are_explained(tmp_path: Path, given: Any) -> None:
    result = ask(Connector(tmp_path), "tools/call", name="draw", arguments=given)["result"]
    assert result["isError"] and result["content"][0]["text"].startswith("error: ")
    assert files(tmp_path) == []


def test_broken_messages_do_not_end_the_conversation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connector, "MAX_LINE", 20_000)
    ping = b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n'
    sent = [b"nonsense\n", b"[" * 15_000 + b"\n", b"x" * 50_000 + b"\n", b"\xff\xfe\n", b"\n", b"[]\n", b"3\n"]
    sent += [b'{"jsonrpc":"2.0","id":null,"method":"ping"}\n', b'{"jsonrpc":"2.0","id":8,"method":5}\n']
    sent += [b'{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":[]}}\n']
    out = io.BytesIO()
    serve(Connector(tmp_path), io.BytesIO(ping.join([*sent, b""])), out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert sum(r.get("result") == {} for r in replies) == len(sent)
    assert sorted({r["error"]["code"] for r in replies if "error" in r}) == [-32700, -32602, -32600]


def test_as_an_app_starts_it(tmp_path: Path) -> None:
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "guide"}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "draw", "arguments": {"name": "a", "scene": SCENE}},
        },
    ]
    done = subprocess.run(
        [sys.executable, "-m", "kxco_blazon", "connect", str(tmp_path)],
        input="".join(json.dumps(m) + "\n" for m in lines).encode(),
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 0 and b"\r" not in done.stdout
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert "Brand kits" in replies[1]["result"]["content"][0]["text"]
    assert (tmp_path / "a.png").exists()
    missing = [sys.executable, "-m", "kxco_blazon", "connect", str(tmp_path / "no")]
    assert subprocess.run(missing, capture_output=True, timeout=60).returncode == 1
