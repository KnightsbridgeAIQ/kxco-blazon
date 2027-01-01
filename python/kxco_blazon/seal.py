"""Seals: a post-quantum signature over a finished picture.

A seal says which key vouched for a picture and that not one byte has changed
since. It is a ``kxco-pq-attest`` version 2 envelope (ML-DSA, FIPS 204), so the
other KXCO tools can check its signature too. Everything here works offline;
:mod:`kxco_blazon.chain` adds the record on Armature.

A seal does not say who designed a picture or who owns it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import struct
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from . import AIImage, __version__, _core

__all__ = ["Key", "SealError", "Verdict", "new_id", "read", "seal", "unwrap", "verify", "wrap"]

KIND = "kxco-blazon-seal/1"
BATCH = "kxco-blazon-batch/1"
CHAIN_ID = 1111111
SETS = {2592: "ML-DSA-87", 1952: "ML-DSA-65"}
#: Ancillary, private, and not to be copied by a program that edits the picture.
CHUNK = b"kxSL"
PNG = b"\x89PNG\r\n\x1a\n"
MAX_SEAL = 1 << 20
MAX_PIXELS = 1 << 26


class SealError(ValueError):
    """The picture cannot be sealed, or the seal cannot be read."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: Any) -> bytes:
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise SealError("the seal is damaged")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except binascii.Error:
        raise SealError("the seal is damaged") from None


class Key:
    """A signing key, kept in a folder laid out as ``kxco-pq keygen`` does."""

    def __init__(self, secret: bytes) -> None:
        self._secret = secret
        self.public = _core.mldsa_public_key(secret)

    @classmethod
    def generate(cls) -> Key:
        """A new ML-DSA-87 key."""
        return cls(_core.mldsa_keygen()[0])

    @classmethod
    def load(cls, folder: str | Path) -> Key:
        folder = Path(folder)
        key = cls(_hex_file(folder / "secret-key.hex"))
        public = folder / "public-key.hex"
        if public.exists() and _hex_file(public) != key.public:
            raise SealError(f"{folder}: the secret and public keys do not belong together")
        return key

    def save(self, folder: str | Path) -> None:
        """Write the key to a new folder. An existing key is never replaced."""
        folder = Path(folder)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            handle = os.open(folder / "secret-key.hex", flags, 0o600)
        except FileExistsError:
            raise SealError(f"{folder} already holds a key; choose another folder") from None
        with os.fdopen(handle, "w", encoding="ascii") as f:
            f.write(self._secret.hex() + "\n")
        (folder / "public-key.hex").write_text(self.public.hex() + "\n", encoding="ascii")
        (folder / "kid.txt").write_text(self.kid + "\n", encoding="ascii")

    @property
    def alg(self) -> str:
        return SETS[len(self.public)]

    @property
    def fingerprint(self) -> str:
        """SHA-256 of the public key: what to publish so others can check seals."""
        return hashlib.sha256(self.public).hexdigest()

    @property
    def kid(self) -> str:
        """The short key id used across the KXCO tools."""
        return self.fingerprint[:16]

    def sign(self, message: bytes) -> bytes:
        return _core.mldsa_sign(self._secret, message)

    def __repr__(self) -> str:
        return f"<blazon.Key {self.alg} {self.kid}>"


def _hex_file(path: Path) -> bytes:
    try:
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    except ValueError:
        raise SealError(f"{path}: not a key file") from None


def trusted_key(value: str | Path) -> str:
    """The fingerprint meant by a public key file, a key folder or a fingerprint."""
    if re.fullmatch(r"[0-9a-fA-F]{64}", str(value)):
        return str(value).lower()
    path = Path(value)
    if path.is_dir():
        path /= "public-key.hex"
    if not path.exists():
        raise SealError(
            f"{str(value)[:80]!r} is not a public key file or a 64-character fingerprint; "
            "the short key id is not enough to identify a signer"
        )
    public = _hex_file(path)
    if len(public) not in SETS:
        raise SealError(f"{path}: not an ML-DSA public key")
    return hashlib.sha256(public).hexdigest()


def new_id() -> str:
    """A random name for one seal, for the visible mark and its web address."""
    return secrets.token_hex(8)


# PNG files


def _split(data: bytes) -> tuple[bytes, list[bytes], int]:
    """A PNG without its seals, the seals, and where its last chunk starts."""
    bare, seals, at = [PNG], [], 8
    length = 8
    while at < len(data):
        head = data[at : at + 8]
        if len(head) < 8:
            raise SealError("the PNG file is damaged")
        size, kind = struct.unpack(">I4s", head)
        end = at + 12 + size
        if end > len(data):
            raise SealError("the PNG file is damaged")
        if kind == CHUNK:
            if zlib.crc32(data[at + 4 : end - 4]) != struct.unpack(">I", data[end - 4 : end])[0]:
                raise SealError("the seal is damaged")
            seals.append(data[at + 8 : end - 4])
        else:
            bare.append(data[at:end])
            if kind == b"IEND":
                # Anything after the end still counts as part of the file.
                bare.append(data[end:])
                return b"".join(bare), seals, length
            length += end - at
        at = end
    raise SealError("the PNG file is damaged")


def unwrap(data: bytes) -> tuple[bytes, dict[str, Any] | None]:
    """A picture as it was before sealing, and the seal inside it, if any."""
    if not data.startswith(PNG):
        return data, None
    bare, seals, _ = _split(data)
    if len(seals) > 1:
        raise SealError("the picture holds more than one seal")
    return bare, read(seals[0]) if seals else None


def wrap(data: bytes, seal: Mapping[str, Any]) -> bytes:
    """Put a seal inside a PNG. Programs that do not know it ignore it."""
    if not data.startswith(PNG):
        raise SealError("only a PNG can carry its seal; keep the seal file with other formats")
    bare, _, at = _split(data)
    body = CHUNK + json.dumps(seal, separators=(",", ":")).encode()
    chunk = struct.pack(">I", len(body) - 4) + body + struct.pack(">I", zlib.crc32(body))
    return bare[:at] + chunk + bare[at:]


def read(raw: bytes | str) -> dict[str, Any]:
    """Parse a seal file."""
    if len(raw) > MAX_SEAL:
        raise SealError("the seal is too large to be one")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise SealError("the seal is damaged") from None
    if not isinstance(value, dict):
        raise SealError("the seal is damaged")
    return value


# Files that look the same everywhere. Pixels are compared as our own decoder reads
# them, so a file may only count as a copy if it holds nothing that could make another
# program show something else: no animation, colour information, rotation or leftovers.
# These are lists of what is allowed. Whatever they do not name is refused.

#: The keywords the PNG specification lists. Others can hold EXIF, XMP or a colour
#: profile, and some programs act on those.
TEXT = {
    *(b"Title", b"Author", b"Description", b"Copyright", b"Creation Time"),
    *(b"Software", b"Disclaimer", b"Warning", b"Source", b"Comment"),
}
_NOTE = rb"(?:tEXt|zTXt|iTXt|tIME)*"
_PNG_ORDER = re.compile(
    rb"IHDR" + _NOTE + rb"(?:PLTE)?" + _NOTE + rb"(?:tRNS)?" + _NOTE + rb"(?:IDAT)+" + _NOTE + rb"IEND"
)


def _plain(data: bytes) -> bool:
    """Whether every program shows this file the way our decoder reads it."""
    # PDF readers also open a file that has a PDF inside, such as in a note.
    if b"%PDF-" in data:
        return False
    try:
        check = {"png": _plain_png, "jpeg": _plain_jpeg, "webp": _plain_webp}.get(_format(data))
        return check is not None and check(data)
    except (IndexError, ValueError, struct.error):
        return False  # cut short


def _plain_png(data: bytes) -> bool:
    order, at, depth, colour, palette = b"", 8, 0, 0, 0
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at : at + 8])
        body, end = data[at + 8 : at + 8 + size], at + 12 + size
        if zlib.crc32(data[at + 4 : end - 4]) != struct.unpack(">I", data[end - 4 : end])[0]:
            return False
        order += kind
        if kind == b"IHDR":
            depth, colour = body[8], body[9]
            # Programs differ in how they bring 16 bits down to 8.
            if depth > 8:
                return False
        elif kind == b"PLTE":
            palette = size // 3
        elif kind == b"tRNS":
            # A faulty one is ignored by some programs and used by others.
            if colour == 3:
                good = 1 <= size <= palette
            else:
                good = size == {0: 2, 2: 6}.get(colour) and all(
                    v < 1 << depth for (v,) in struct.iter_unpack(">H", body)
                )
            if not good:
                return False
        elif kind in (b"tEXt", b"zTXt", b"iTXt") and body.split(b"\0")[0] not in TEXT:
            return False
        at = end
    return _PNG_ORDER.fullmatch(order) is not None


def _plain_webp(data: bytes) -> bool:
    if struct.unpack("<I", data[4:8])[0] != len(data) - 8:
        return False
    kinds, at, flags = b"", 12, 0
    while at < len(data):
        kind, size = struct.unpack("<4sI", data[at : at + 8])
        if kind == b"VP8X":
            flags = data[at + 8]
        kinds += kind
        at += 8 + size + (size & 1)
    # The long form is only needed for transparency (0x10) in a lossy picture.
    short = kinds in (b"VP8L", b"VP8 ")
    return at == len(data) and (short or (kinds == b"VP8XALPHVP8 " and flags == 0x10))


def _plain_jpeg(data: bytes) -> bool:
    # JFIF settles how the colours are stored. Square dots, and no thumbnail.
    if data[2:11] != b"\xff\xe0\0\x10JFIF\0" or data[14:16] != data[16:18] or any(data[18:20]):
        return False
    at, parts, restart = 20, 0, False
    left: dict[tuple[int, int], int] = {}  # bits still to come for each coefficient
    while data[at] == 0xFF:
        kind = data[at + 1]
        if kind == 0xD9:
            whole = len(left) == 64 * parts > 0 and not any(left.values())
            return whole and at + 2 == len(data)
        end = at + 2 + struct.unpack(">H", data[at + 2 : at + 4])[0]
        body = data[at + 4 : end]
        if kind in (0xC0, 0xC1, 0xC2) and not parts:
            parts = body[5]
            if body[0] != 8 or parts not in (1, 3) or list(body[6::3]) != list(range(1, parts + 1)):
                return False
        elif kind == 0xDA and parts:
            # No part may be sent twice: programs differ in which one they keep.
            names, (first, final, bits) = body[1:-3:2], body[-3:]
            high, low = bits >> 4, bits & 15
            for spot in ((name, n) for name in names for n in range(first, final + 1)):
                if left.get(spot, 0) != high or (spot in left) != (high > 0) or 0 < high != low + 1:
                    return False
                left[spot] = low
            marker = re.compile(rb"\xff[^\0\xd0-\xd7]" if restart else rb"\xff[^\0]").search(data, end)
            if marker is None:
                return False
            end = marker.start()
        elif kind == 0xDD and not left:
            restart = any(body)
        elif not (kind in (0xC4, 0xFE) or (kind == 0xDB and not left)):
            return False  # tables and comments are all that may be left
        at = end
    return False


# Sealing


def _format(data: bytes) -> str:
    if data.startswith(PNG):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    raise SealError("not a PNG, JPEG, WebP, PDF or GIF file")


def _pixels(data: bytes) -> tuple[int, int, str]:
    """Size and a hash of what is seen, which survives saving without loss."""
    if data[8:16] == b"WEBPVP8L" and len(data) > 24:
        # A WebP can say it has no transparency and have some. Browsers show it.
        data = data[:24] + bytes([data[24] | 0x10]) + data[25:]
    image = AIImage.from_bytes(data, max_pixels=MAX_PIXELS)
    arr = image.to_numpy(copy=False)
    digest = hashlib.sha256(f"kxco-pixels/1 {image.width}x{image.height}\n".encode())
    for row in range(0, image.height, 256):
        part = arr[row : row + 256]
        rgba = part if image.channels == 4 else _opaque(part)
        digest.update(rgba.tobytes())
    return image.width, image.height, digest.hexdigest()


def _opaque(part: Any) -> Any:
    import numpy as np

    return np.dstack([part, np.full(part.shape[:2], 255, np.uint8)])


def _message(envelope: Mapping[str, Any]) -> bytes:
    """The exact bytes a version 2 envelope signs."""
    anchor = envelope.get("anchor") or {}
    parts = [
        "kxco-attest-v2",
        envelope["payload"],
        envelope["alg"],
        envelope["kid"],
        envelope["issuedAt"],
        envelope.get("chainId"),
        anchor.get("txHash"),
        anchor.get("blockNumber"),
        envelope.get("verifyModeHint"),
    ]
    return "\n".join("" if p is None else str(p) for p in parts).encode()


#: Records a SHA-256 and returns where: ``{"txHash": ..., "blockNumber": ...}``.
Record = Callable[[str], Mapping[str, Any]]


def attest(payload: Mapping[str, Any], key: Key, record: Record | None = None) -> dict[str, Any]:
    """Sign ``payload`` as a ``kxco-pq-attest`` version 2 envelope."""
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    # Recorded first, so that the signature covers the record as well.
    anchor = record(hashlib.sha256(raw).hexdigest()) if record else None
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    envelope: dict[str, Any] = {
        "kxco-attest": "2",
        "payload": _b64(raw),
        "alg": key.alg,
        "kid": key.kid,
        "issuedAt": now.replace("+00:00", "Z"),
        "verifyModeHint": "anchored" if anchor else "signature",
    }
    if anchor:
        envelope["chainId"] = CHAIN_ID
        envelope["anchor"] = {
            "txHash": anchor["txHash"],
            "blockNumber": anchor["blockNumber"],
        }
    envelope["sig"] = _b64(key.sign(_message(envelope)))
    return envelope


def seal(
    data: bytes,
    key: Key,
    *,
    title: str | None = None,
    seal_id: str | None = None,
    record: Record | None = None,
) -> dict[str, Any]:
    """Seal a finished PNG, JPEG, WebP, PDF or GIF file, given as bytes.

    ``title`` is signed and public. ``record`` also puts the seal's hash on a
    public ledger, see :meth:`kxco_blazon.chain.Chain.record`. Store the result
    next to the picture, and inside it with :func:`wrap` if it is a PNG.

    Only this very file will pass if it holds an animation, a colour profile, EXIF
    data or anything else that can change how it is shown.
    """
    bare, _ = unwrap(data)
    kind = _format(bare)
    image: dict[str, Any] = {"format": kind, "sha256": hashlib.sha256(bare).hexdigest()}
    if kind not in ("pdf", "gif"):  # those are judged as whole files only
        image["width"], image["height"], pixels = _pixels(bare)
        if _plain(bare):
            # Otherwise a copy without, say, the colour profile would pass for the original.
            image["pixels"] = pixels
    if title is not None and (len(title) > 200 or not title.isprintable()):
        raise SealError("'title' is one line of up to 200 characters")
    payload = {
        "type": KIND,
        "id": seal_id or new_id(),
        **({"title": title} if title else {}),
        "image": image,
        "software": f"kxco-blazon {__version__}",
    }
    return {"envelope": attest(payload, key, record), "publicKey": _b64(key.public)}


# Checking


def join(left: bytes, right: bytes) -> bytes:
    """Parent of two nodes in a batch's tree."""
    return hashlib.sha256(b"\1" + left + right).digest()


def _open_batch(
    wrapper: Mapping[str, Any], payload_hash: bytes
) -> tuple[dict[str, Any], str] | None:
    """The record a batch shares, if this seal really belongs to the batch."""
    batch = wrapper["batch"]
    path = batch.get("path") if isinstance(batch, dict) else None
    if not isinstance(path, list) or len(path) > 64:
        return None
    opened = open_envelope({"envelope": batch.get("envelope"), "publicKey": wrapper["publicKey"]})
    if opened is None:
        return None
    payload = read(opened[1])
    node = hashlib.sha256(b"\0" + payload_hash).digest()
    for step in path:
        if not isinstance(step, str) or not re.fullmatch(r"[LR][0-9a-f]{64}", step):
            return None
        other = bytes.fromhex(step[1:])
        node = join(other, node) if step[0] == "L" else join(node, other)
    if payload.get("type") != BATCH or payload.get("root") != node.hex():
        return None
    return opened[0].get("anchor") or {}, hashlib.sha256(opened[1]).hexdigest()


Status = Literal["genuine", "resaved", "changed", "forged", "unsealed"]


@dataclass
class Verdict:
    """What a seal proves about a picture.

    ``genuine``: the very file that was sealed. ``resaved``: another file with the
    same pixels and nothing in it that could make a viewer show something else.
    ``changed``: neither of those. ``forged``: the signature is wrong. ``unsealed``:
    there is no seal.
    """

    status: Status
    #: Whether the signer is one you said you trust. ``None`` if you did not say.
    #: Anyone can seal anything with a key of their own, so this matters.
    trusted: bool | None = None
    #: SHA-256 of the signer's public key.
    fingerprint: str | None = None
    #: When the signer's own clock said it was.
    claimed_time: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    #: The ledger record the seal names: ``txHash`` and ``blockNumber``. Naming
    #: one proves nothing until it is looked up.
    anchor: dict[str, Any] | None = None
    #: What the ledger should hold.
    payload_hash: str | None = None

    @property
    def ok(self) -> bool:
        """The right picture, from a signer you trust."""
        return self.status in ("genuine", "resaved") and self.trusted is True


def open_envelope(wrapper: Mapping[str, Any]) -> tuple[dict[str, Any], bytes, bytes] | None:
    """Check a signature. Gives the envelope, payload and public key, or ``None``."""
    env = wrapper.get("envelope")
    if not isinstance(env, dict) or env.get("kxco-attest") != "2":
        raise SealError("the seal is damaged or of a newer kind")
    public, sig, raw = (_unb64(v) for v in (wrapper.get("publicKey"), env.get("sig"), env.get("payload")))
    anchor = env.get("anchor")
    lines = [env.get("alg"), env.get("kid"), env.get("issuedAt"), env.get("verifyModeHint")]
    whole = [env.get("chainId")]
    if anchor is not None:
        if not isinstance(anchor, dict):
            return None
        lines.append(anchor.get("txHash"))
        whole.append(anchor.get("blockNumber"))
    # The signed message is one field a line, so none may hold a line break.
    if not all(isinstance(v, str) and v.isascii() and v.isprintable() for v in lines):
        return None
    if not all(v is None or type(v) is int for v in whole):
        return None
    if (
        env["alg"] != SETS.get(len(public))
        or env["kid"] != hashlib.sha256(public).hexdigest()[:16]
        or not _core.mldsa_verify(public, _message(env), sig)
    ):
        return None
    return env, raw, public


def verify(
    data: bytes,
    seal: Mapping[str, Any] | None = None,
    *,
    trusted: Iterable[str] | None = None,
) -> Verdict:
    """Check a picture against its seal, or the one inside it if none is given.

    ``trusted`` lists the fingerprints of signers you accept.
    """
    bare, inside = unwrap(data)
    wrapper = seal if seal is not None else inside
    if wrapper is None:
        return Verdict("unsealed")
    opened = open_envelope(wrapper)
    if opened is None:
        return Verdict("forged")
    env, raw, public = opened
    payload = read(raw)
    image = payload.get("image")
    if payload.get("type") != KIND or not isinstance(image, dict):
        raise SealError("signed, but not the seal of a picture")
    anchor, recorded = env.get("anchor"), hashlib.sha256(raw).hexdigest()
    if wrapper.get("batch") is not None:
        shared = _open_batch(wrapper, hashlib.sha256(raw).digest())
        if shared is None:
            return Verdict("forged")
        anchor, recorded = shared
    fingerprint = hashlib.sha256(public).hexdigest()
    verdict = Verdict(
        "changed",
        None if trusted is None else fingerprint in {t.lower() for t in trusted},
        fingerprint,
        env["issuedAt"],
        payload,
        anchor or None,
        recorded,
    )
    if inside is not None and not data.startswith(bare[: _split(data)[2]]):
        pass  # the seal was moved: among the image data, it makes programs stop drawing
    elif hashlib.sha256(bare).hexdigest() == image.get("sha256"):
        verdict.status = "genuine"
    else:
        try:
            if _plain(bare) and _pixels(bare)[2] == image.get("pixels"):
                verdict.status = "resaved"
        except ValueError:
            pass  # not readable as a picture any more, so certainly changed
    return verdict
