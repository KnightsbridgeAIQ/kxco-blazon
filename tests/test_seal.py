from __future__ import annotations

import hashlib
import io
import json
import struct
import threading
import zlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kxco_blazon import AIImage, _core, chain, seal
from kxco_blazon.__main__ import main
from kxco_blazon.scene import SceneError, render

VECTORS = Path(__file__).parent / "vectors"
KEY = seal.Key.generate()


def picture(fmt: Any = "png", **kw: Any) -> bytes:
    return AIImage.gradient(120, 80, (10, 20, 30), (200, 180, 90)).to_bytes(fmt, **kw)


def flip(data: bytes, at: int) -> bytes:
    return data[:at] + bytes([data[at] ^ 1]) + data[at + 1 :]


def test_seal_round_trip() -> None:
    data = picture()
    made = seal.seal(data, KEY, title="Opening night")
    inside = seal.wrap(data, made)
    found = seal.verify(inside, trusted=[KEY.fingerprint])
    assert found.ok and found.status == "genuine" and found.payload["title"] == "Opening night"
    assert seal.unwrap(inside) == (data, made)
    assert seal.wrap(inside, made) == inside
    np.testing.assert_array_equal(
        AIImage.from_bytes(inside).to_numpy(), AIImage.from_bytes(data).to_numpy()
    )


@pytest.mark.parametrize("fmt", ["jpeg", "webp"])
def test_other_formats_use_a_seal_file(fmt: str) -> None:
    data = picture(fmt)
    made = seal.seal(data, KEY)
    assert seal.verify(data, made).status == "genuine"
    assert seal.verify(data).status == "unsealed"
    with pytest.raises(seal.SealError, match="only a PNG"):
        seal.wrap(data, made)


def test_saving_again_is_told_from_changing() -> None:
    from PIL import Image

    data = picture()
    made = seal.seal(data, KEY)
    out = io.BytesIO()
    Image.open(io.BytesIO(seal.wrap(data, made))).convert("RGBA").save(out, "PNG", optimize=True)
    assert seal.verify(out.getvalue()).status == "unsealed"
    assert seal.verify(out.getvalue(), made).status == "resaved"
    arr = AIImage.from_bytes(data).to_numpy()
    arr[5, 5, 0] ^= 1
    assert seal.verify(AIImage.from_numpy(arr).to_bytes(), made).status == "changed"


def test_every_changed_byte_is_noticed() -> None:
    inside = seal.wrap(picture(), seal.seal(picture(), KEY))
    for at in range(0, len(inside), 7):
        try:
            found = seal.verify(flip(inside, at), trusted=[KEY.fingerprint])
        except seal.SealError:
            continue
        assert found.status != "genuine", at


def test_added_bytes_are_noticed() -> None:
    data = picture()
    made = seal.seal(data, KEY)
    extra = b"tEXtComment\0hi"
    chunk = struct.pack(">I", len(extra) - 4) + extra + struct.pack(">I", zlib.crc32(extra))
    assert seal.verify(seal.wrap(data + b"more", made)).status == "changed"
    noted = data[:33] + chunk + data[33:]
    assert seal.verify(seal.wrap(noted, made)).status == "resaved"
    one = seal.wrap(data, made)
    body = seal.CHUNK + b"{}"
    second = struct.pack(">I", 2) + body + struct.pack(">I", zlib.crc32(body))
    with pytest.raises(seal.SealError, match="more than one"):
        seal.verify(one[:33] + second + one[33:])


def test_no_signed_field_can_change() -> None:
    data = picture()
    made = seal.seal(data, KEY, record=lambda _: {"txHash": "0x" + "ab" * 32, "blockNumber": 7})
    env = made["envelope"]
    assert seal.verify(data, made).status == "genuine"
    for change in (
        {"issuedAt": "2020-01-01T00:00:00.000Z"},
        {"alg": "ML-DSA-65"},
        {"kid": "0" * 16},
        {"chainId": 1},
        {"chainId": True},
        {"anchor": {**env["anchor"], "blockNumber": 8}},
        {"anchor": {**env["anchor"], "txHash": "0x" + "cd" * 32}},
        {"anchor": None},
        {"anchor": "x"},
        {"verifyModeHint": "signature"},
        {"issuedAt": env["issuedAt"] + "\n"},
        {"issuedAt": 5},
        {"sig": env["sig"][:-8]},
    ):
        assert seal.verify(data, {**made, "envelope": {**env, **change}}).status == "forged"
    other = seal.Key.generate()
    swapped = {**made, "publicKey": seal._b64(other.public)}
    assert seal.verify(data, swapped).status == "forged"


def test_a_stranger_can_seal_but_not_as_you() -> None:
    data = picture()
    found = seal.verify(data, seal.seal(data, seal.Key.generate()), trusted=[KEY.fingerprint])
    assert found.status == "genuine" and found.trusted is False and not found.ok
    assert not seal.verify(data, seal.seal(data, KEY)).ok  # nobody named
    assert not seal.verify(data, seal.seal(data, KEY), trusted=[]).ok


@pytest.mark.parametrize(
    "broken",
    [
        {},
        {"envelope": []},
        {"envelope": {"kxco-attest": "3"}},
        {"envelope": {"kxco-attest": "2", "payload": "*", "sig": ""}, "publicKey": ""},
    ],
)
def test_broken_seals_are_refused(broken: Any) -> None:
    with pytest.raises(seal.SealError):
        seal.verify(picture(), broken)
    for raw in (b"[1]", b"{", b"[" * 100_000, b" " * (seal.MAX_SEAL + 1)):
        with pytest.raises(seal.SealError):
            seal.read(raw)
    for cut in (4, 20, 60):
        with pytest.raises(seal.SealError, match="damaged"):
            seal.unwrap(picture()[:-cut] + (b"\0" * 3))


def test_signed_by_the_javascript_tools() -> None:
    """An envelope made by kxco-pq-attest 2.3.3 checks here, for both key sizes."""
    for name in ("attest-87.json", "attest-65.json"):
        vector = json.loads((VECTORS / name).read_text("utf-8"))
        opened = seal.open_envelope(vector)
        assert opened and json.loads(opened[1]) == {"hello": "Blazon", "n": 1}
        vector["envelope"]["payload"] = seal._b64(b"{}")
        assert seal.open_envelope(vector) is None


def test_ledger_message_matches_the_javascript_client() -> None:
    """Byte for byte what kxco-pq-chain 2.5.0 signs."""
    vector = json.loads((VECTORS / "chain-message.json").read_text("utf-8"))
    for case in vector["cases"]:

        class Known:
            kid, alg = case["kid"], case["alg"]

        made = chain.authorising_message(
            vector["contract"], Known(), case["nonce"], vector["hash"], case["purpose"]  # type: ignore[arg-type]
        )
        assert made.hex() == case["message"]


def test_keys_are_kept_safely(tmp_path: Path) -> None:
    KEY.save(tmp_path / "k")
    again = seal.Key.load(tmp_path / "k")
    assert again.public == KEY.public and again.alg == "ML-DSA-87"
    assert (tmp_path / "k" / "kid.txt").read_text().strip() == KEY.kid == KEY.fingerprint[:16]
    with pytest.raises(seal.SealError, match="already holds"):
        seal.Key.generate().save(tmp_path / "k")
    import os

    if os.name == "posix":
        assert (tmp_path / "k" / "secret-key.hex").stat().st_mode & 0o077 == 0
    assert KEY._secret.hex()[:20] not in repr(KEY)
    (tmp_path / "k" / "public-key.hex").write_text(seal.Key.generate().public.hex())
    with pytest.raises(seal.SealError, match="belong together"):
        seal.Key.load(tmp_path / "k")
    (tmp_path / "k" / "secret-key.hex").write_text("abcd")
    with pytest.raises(ValueError, match="secret key"):
        seal.Key.load(tmp_path / "k")


def test_short_key_ids_do_not_name_a_signer() -> None:
    with pytest.raises(seal.SealError, match="not enough"):
        seal.trusted_key(KEY.kid)
    assert seal.trusted_key(KEY.fingerprint.upper()) == KEY.fingerprint


# The ledger, played by a local server.


class Ledger:
    def __init__(self) -> None:
        self.nonce = 4
        self.contract = "0x" + "d0" * 20
        self.fail: list[str] = []
        self.txs: dict[str, str] = {}
        self.auth: list[str | None] = []
        self.chain = chain.CHAIN_ID
        self.override: dict[str, Any] = {}

    def get(self, path: str) -> dict[str, Any]:
        if path.endswith("/params"):
            sets = ["ML-DSA-65", "ML-DSA-87"]
            return {"ok": True, "verifyingRelay": self.contract, "algorithms": sets} | {
                "chainId": self.chain
            }
        return {"ok": True, "nonce": self.nonce}

    def write(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.fail:
            return 409, {"ok": False, "code": self.fail.pop(), "error": "refused"}
        digest = body["payload"]["payloadHash"][2:]
        public = bytes.fromhex(body["publicKeyHex"])

        class Sender:
            kid, alg = body["institutionKid"], body["alg"]

        message = chain.authorising_message(
            self.contract, Sender(), self.nonce, digest, body["payload"]["purpose"]  # type: ignore[arg-type]
        )
        if not _core.mldsa_verify(public, message, bytes.fromhex(body["signature"])):
            return 403, {"ok": False, "code": "REJECTED", "error": "bad signature"}
        self.nonce += 1
        tx = "0x" + hashlib.sha256(digest.encode()).hexdigest()
        self.txs[tx] = "0x017a69d6" + "11" * 32 + digest + "22" * 32
        return 200, {"ok": True, "txHash": tx, "blockNumber": 90, "chainId": self.chain} | self.override

    def ask(self, method: str, params: list[Any]) -> Any:
        if method == "eth_chainId":
            return hex(self.chain)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(1_798_804_800)}
        if params[0] not in self.txs:
            return None
        if method == "eth_getTransactionByHash":
            return {"input": self.txs[params[0]], "to": self.contract}
        return {"status": "0x1", "blockNumber": hex(90)}


@pytest.fixture
def ledger() -> Iterator[tuple[Ledger, str]]:
    state = Ledger()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status: int, value: Any) -> None:
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path.startswith("/away"):
                self.send_response(302)
                self.send_header("Location", "/intents/v2/params")
                self.end_headers()
                return
            self.reply(200, state.get(self.path))

        def do_POST(self) -> None:
            state.auth.append(self.headers.get("Authorization"))
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "method" in body:
                self.reply(200, {"result": state.ask(body["method"], body["params"])})
            else:
                self.reply(*state.write(body))

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield state, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_record_and_look_up(ledger: tuple[Ledger, str]) -> None:
    state, url = ledger
    data = picture()
    made = seal.seal(data, KEY, record=chain.Chain(KEY, "lic", relay=url).record)
    assert state.auth == ["Bearer lic"]
    found = seal.verify(data, made)
    assert found.status == "genuine" and found.anchor and found.payload_hash
    record = chain.look_up(found.anchor, found.payload_hash, rpc=url)
    assert record.block == 90 and record.time.year == 2027
    for anchor, digest, why in (
        (found.anchor, "00" * 32, "not about this"),
        ({**found.anchor, "blockNumber": 91}, found.payload_hash, "another block"),
        ({**found.anchor, "txHash": "0x" + "00" * 32}, found.payload_hash, "no such record"),
        ({**found.anchor, "txHash": "0x12"}, found.payload_hash, "no usable"),
    ):
        with pytest.raises(chain.ChainError, match=why):
            chain.look_up(anchor, digest, rpc=url)
    state.chain = 1
    with pytest.raises(chain.ChainError, match="not on Armature"):
        chain.look_up(found.anchor, found.payload_hash, rpc=url)
    with pytest.raises(chain.ChainError, match="does not write to Armature"):
        chain.Chain(KEY, None, relay=url).record("00" * 32)


def test_recording_retries_once_and_only_when_safe(ledger: tuple[Ledger, str]) -> None:
    state, url = ledger
    writer = chain.Chain(KEY, None, relay=url)
    state.fail = ["BAD_NONCE"]
    assert writer.record("ab" * 32)["blockNumber"] == 90
    state.fail = ["BAD_NONCE", "BAD_NONCE"]
    with pytest.raises(chain.ChainError, match="refused"):
        writer.record("ab" * 32)
    state.fail = ["LICENCE_EXHAUSTED"]
    with pytest.raises(chain.ChainError) as e:
        writer.record("ab" * 32)
    assert e.value.code == "LICENCE_EXHAUSTED"
    for override in ({"chainId": 5}, {"txHash": "0x1"}, {"blockNumber": "9"}):
        state.override = override
        with pytest.raises(chain.ChainError):
            writer.record("ab" * 32)


def test_the_licence_stays_with_the_relay(ledger: tuple[Ledger, str]) -> None:
    _, url = ledger
    with pytest.raises(chain.ChainError):
        chain._call(f"{url}/away", licence="secret")
    for bad in ("http://relay.example", "file:///etc/passwd", "relay", ""):
        with pytest.raises(chain.ChainError, match="https"):
            chain.Chain(KEY, "x", relay=bad)
    with pytest.raises(chain.ChainError, match="licence"):
        chain.Chain(KEY, None)
    with pytest.raises(chain.ChainError, match="cannot reach"):
        chain._call("http://127.0.0.1:1/")


# Visible marks


def mark(**over: Any) -> dict[str, Any]:
    url = "https://example.com/check/{id}"
    return {"type": "seal", "box": [20, 20, 460, 200], "url": url, **over}


def canvas(*elements: Any) -> dict[str, Any]:
    return {"size": [600, 400], "background": "#FFFFFF", "elements": list(elements)}


def test_qr_code_is_drawn_exactly() -> None:
    el = {"type": "qr", "box": [10, 20, 300, 300], "text": "https://kxco.ai"}
    out = render(canvas(el))
    assert out.warnings == []
    side, modules = _core.qr_modules("https://kxco.ai")
    scale = 300 // (side + 8)
    off = (300 - (side + 8) * scale) / 2
    xs = [round(10 + off) + scale * (4 + i) + scale // 2 for i in range(side)]
    ys = [round(20 + off) + scale * (4 + i) + scale // 2 for i in range(side)]
    got = out.image.to_numpy()[np.ix_(ys, xs)][..., 0] == 0
    np.testing.assert_array_equal(got, np.frombuffer(modules, np.uint8).reshape(side, side) == 1)


def test_qr_problems_are_reported() -> None:
    qr = {"type": "qr", "box": [10, 20, 300, 300], "text": "https://kxco.ai"}
    for change, why in (
        ({"box": [0, 0, 60, 60]}, "too fine"),
        ({"color": "#FFFFFF", "background": "#000000"}, "dark 'color'"),
        ({"box": [400, 200, 300, 300]}, "runs off"),
    ):
        assert any(why in w for w in render(canvas({**qr, **change})).warnings), why
    cover = {"type": "rect", "box": [100, 100, 60, 60], "color": "#FF0000"}
    assert any("covered by" in w for w in render(canvas(qr, cover)).warnings)
    for change, why in (
        ({"box": [0, 0, 20, 20]}, "too small"),
        ({"text": ""}, "empty"),
        ({"text": "x" * 5000}, "too much text"),
        ({"color": "#00000080"}, "solid"),
    ):
        with pytest.raises(SceneError, match=why):
            render(canvas({**qr, **change}))


def test_seal_mark_needs_a_seal() -> None:
    with pytest.raises(SceneError, match="--seal"):
        render(canvas(mark()))
    for url in ("https://example.com/", "http://example.com/{id}"):
        with pytest.raises(SceneError, match="https address"):
            render(canvas(mark(url=url)), seal_id="0123456789abcdef")
    out = render(canvas(mark()), seal_id="0123456789abcdef")
    assert out.warnings == []
    assert any("01234567 89abcdef" in line for line in out.layout)


def test_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ledger: tuple[Ledger, str]
) -> None:
    _, url = ledger
    key, out = tmp_path / "key", tmp_path / "p.png"
    (tmp_path / "s.json").write_text(json.dumps(canvas(mark())))
    assert main(["keygen", str(key)]) == 0
    assert main(["keygen", str(key)]) == 1
    assert main([str(tmp_path / "s.json"), str(out)]) == 1
    assert not out.exists()
    args = [str(tmp_path / "s.json"), str(out), "--seal", str(key), "--title", "T"]
    assert main([*args, "--record", "--relay", url]) == 0
    capsys.readouterr()
    shown = json.loads((tmp_path / "p.png.seal.json").read_text())
    assert seal.unwrap(out.read_bytes())[1] == shown

    assert main(["verify", str(out)]) == 3
    shown_text = capsys.readouterr().out
    assert "SIGNER NOT CHECKED" in shown_text and "GENUINE" not in shown_text
    assert main(["verify", str(out), "--signer", str(key), "--chain", "--rpc", url]) == 0
    assert "on Armature since 2027-01-01" in capsys.readouterr().out
    assert main(["verify", str(out), "--signer", "ab" * 32]) == 1
    shown_text = capsys.readouterr().out
    assert "WRONG SIGNER" in shown_text and "GENUINE" not in shown_text

    # The seal file takes over when saving again has dropped the one inside.
    AIImage.open(out).save(out, metadata={"Comment": "x"})
    assert main(["verify", str(out), "--signer", str(key)]) == 0
    assert "saved again" in capsys.readouterr().out
    out.write_bytes(picture())
    assert main(["verify", str(out), "--signer", str(key)]) == 1

    photo = tmp_path / "x.jpg"
    photo.write_bytes(picture("jpeg"))
    assert main(["verify", str(photo)]) == 1
    assert main(["seal", str(photo), "--key", str(key)]) == 0
    assert main(["verify", str(photo), "--signer", str(key)]) == 0
    assert main(["verify", str(photo), "--signer", str(key), "--chain"]) == 1


def test_nothing_is_written_when_recording_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KXCO_LICENCE_KEY", raising=False)
    KEY.save(tmp_path / "k")
    (tmp_path / "s.json").write_text(json.dumps(canvas()))
    args = [str(tmp_path / "s.json"), str(tmp_path / "p.png"), "--seal", str(tmp_path / "k")]
    assert main([*args, "--record"]) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["k", "s.json"]
