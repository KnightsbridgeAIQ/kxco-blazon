"""Recording seals on Armature, KXCO's public ledger, and looking them up.

Only a SHA-256 is recorded, never the picture. Recording needs a registered key
and a relay licence from KXCO; looking a record up needs neither.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from . import _core
from .seal import CHAIN_ID, Key

__all__ = ["RELAY", "RPC", "Chain", "ChainError", "Found", "look_up"]

RELAY = "https://relay.kxco.ai"
RPC = "https://api.purse.kxco.ai/rpc/armature"
MAX_REPLY = 4 << 20


class ChainError(OSError):
    """The ledger could not be reached, refused, or holds no such record."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the licence key to another server."""

    def redirect_request(self, *_: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _check_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if not parts.hostname or not (parts.scheme == "https" or (local and parts.scheme == "http")):
        raise ChainError(f"{url!r} is not an https address")
    return url.rstrip("/")


def _call(url: str, body: Any = None, licence: str | None = None, timeout: float = 30) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "kxco-blazon"}
    if licence:
        headers["Authorization"] = f"Bearer {licence}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers)
    host = urllib.parse.urlsplit(url).hostname
    try:
        with _opener.open(request, timeout=timeout) as reply:
            raw, status = reply.read(MAX_REPLY), reply.status
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read(MAX_REPLY)
        except (OSError, http.client.HTTPException):
            raw = b""
    except (OSError, http.client.HTTPException) as e:
        raise ChainError(f"cannot reach {host}: {getattr(e, 'reason', e)}", "UNREACHABLE") from None
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise ChainError(f"{host} gave an unreadable answer ({status})")
    if status != 200 or value.get("ok") is False:
        error, code = value.get("error"), value.get("code")
        reason = error if isinstance(error, str) else f"error {status}"
        raise ChainError(f"{host}: {reason[:300]}", code if isinstance(code, str) else None)
    return value


# The message the ledger checks: ABI-encoded, as the relay contract rebuilds it.


def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def _tag(name: str) -> bytes:
    return _core.keccak256(name.encode())


def _string(text: str) -> bytes:
    raw = text.encode()
    return _word(len(raw)) + raw + b"\0" * (-len(raw) % 32)


def authorising_message(
    contract: str, key: Key, nonce: int, payload_hash: str, purpose: str, chain_id: int = CHAIN_ID
) -> bytes:
    """What a key signs to record ``payload_hash`` (operation ``anchorAttestation``)."""
    parts = [
        bytes.fromhex(contract[2:]).rjust(32, b"\0"),
        _word(chain_id),
        _tag("anchorAttestation"),
        bytes.fromhex(key.kid).ljust(32, b"\0"),
        _word(nonce),
    ]
    if key.alg == "ML-DSA-87":
        parts.append(_tag("ML-DSA-87"))
    parts += [bytes.fromhex(payload_hash), _word(64), _string(purpose)]
    return b"".join(parts)


class Chain:
    """Writes records through a KXCO relay, signed with ``key``."""

    def __init__(
        self, key: Key, licence: str | None, *, relay: str = RELAY, timeout: float = 60
    ) -> None:
        self.key, self.relay, self.timeout = key, _check_url(relay), timeout
        self._licence = licence
        if not licence and relay.startswith("https:"):
            raise ChainError("recording needs a relay licence key from KXCO (KXCO_LICENCE_KEY)")

    def record(self, payload_hash: str, purpose: str = "blazon-seal") -> dict[str, Any]:
        """Record a SHA-256. Gives the transaction hash and block number."""
        try:
            return self._record(payload_hash, purpose)
        except ChainError as e:
            # Both are refusals before anything is written: the relay moved to a new
            # contract, or another writer used the same number. Once, never in a loop.
            if e.code not in ("BAD_NONCE", "BAD_SIGNATURE"):
                raise
        return self._record(payload_hash, purpose)

    def _record(self, payload_hash: str, purpose: str) -> dict[str, Any]:
        key = self.key
        about = _call(f"{self.relay}/intents/v2/params", timeout=self.timeout)
        contract = about.get("verifyingRelay")
        if not isinstance(contract, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", contract):
            raise ChainError("the relay named no contract to sign for")
        if about.get("chainId") != CHAIN_ID:
            raise ChainError("the relay does not write to Armature")
        sets = about.get("algorithms")
        if key.alg not in (sets if isinstance(sets, list) else ["ML-DSA-65"]):
            raise ChainError(f"the relay does not take {key.alg} keys")
        nonce = _call(
            f"{self.relay}/intents/v2/nonce/{key.kid}", licence=self._licence, timeout=self.timeout
        ).get("nonce")
        if type(nonce) is not int or not 0 <= nonce < 1 << 64:
            raise ChainError("the relay gave no usable nonce")
        message = authorising_message(contract, key, nonce, payload_hash, purpose)
        body = {
            "operation": "anchorAttestation",
            "institutionKid": key.kid,
            "publicKeyHex": key.public.hex(),
            "signature": key.sign(message).hex(),
            "nonce": nonce,
            "payload": {"payloadHash": "0x" + payload_hash, "purpose": purpose},
        }
        if key.alg == "ML-DSA-87":
            body["alg"] = key.alg
        try:
            done = _call(f"{self.relay}/intents/v2", body, self._licence, self.timeout)
        except ChainError as e:
            if e.code in (None, "UNREACHABLE"):
                raise ChainError(f"{e}; the record may or may not have been written") from None
            raise
        tx, block = done.get("txHash"), done.get("blockNumber")
        if done.get("chainId") != CHAIN_ID:
            raise ChainError("the relay did not confirm that the record is on Armature")
        if not isinstance(tx, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", tx):
            raise ChainError("the relay gave no usable transaction hash")
        if type(block) is not int or block < 0:
            raise ChainError("the relay gave no usable block number")
        return {"txHash": tx, "blockNumber": block}


@dataclass
class Found:
    """A record on the ledger. The picture existed by ``time``."""

    block: int
    time: datetime
    contract: str


def look_up(
    anchor: dict[str, Any], payload_hash: str, *, rpc: str = RPC, timeout: float = 20
) -> Found:
    """Fetch the record a seal names and check that it holds ``payload_hash``.

    Raises :class:`ChainError` if it does not. The answer is as honest as the
    server asked: run your own Armature node and pass it as ``rpc`` to rely on
    nobody.
    """
    rpc = _check_url(rpc)

    def ask(method: str, *params: Any) -> Any:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        reply = _call(rpc, body, timeout=timeout)
        if "result" not in reply:
            raise ChainError("the ledger refused the question")
        return reply["result"]

    tx = anchor.get("txHash")
    if not isinstance(tx, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", tx):
        raise ChainError("the seal names no usable record")
    try:
        if int(ask("eth_chainId"), 16) != CHAIN_ID:
            raise ChainError("that server is not on Armature")
        sent, receipt = ask("eth_getTransactionByHash", tx), ask("eth_getTransactionReceipt", tx)
        if not sent or not receipt:
            raise ChainError("the ledger holds no such record", "NOT_FOUND")
        block = int(receipt["blockNumber"], 16)
        # Arguments are 32-byte words after a 4-byte selector.
        words = bytes.fromhex(sent["input"][10:])
        wanted = bytes.fromhex(payload_hash)
        held = any(words[i : i + 32] == wanted for i in range(0, len(words), 32))
        if int(receipt["status"], 16) != 1 or not held:
            raise ChainError("the record is not about this picture", "MISMATCH")
        if block != anchor.get("blockNumber"):
            raise ChainError("the record is in another block than the seal says", "MISMATCH")
        time = int(ask("eth_getBlockByNumber", hex(block), False)["timestamp"], 16)
        return Found(block, datetime.fromtimestamp(time, timezone.utc), str(sent["to"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ChainError("the ledger gave an unreadable answer") from None
