"""Upload contract v2 (server/README.md, "Upload contract v2").

Request body = HPKE enc (32 bytes) || HPKE ciphertext.
HPKE PSK mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, ChaCha20-Poly1305,
info = INFO, aad = AAD, psk = the device token, psk_id = the device id
(iOS CryptoKit: HPKE.Ciphersuite.Curve25519_SHA256_ChachaPoly with presharedKey).
Only a sender holding the token can produce a body the server opens.

Plaintext = b"OMI2" || u32be(len(header)) || header JSON || packets,
packets = (u16be(len(packet)) || packet)*, each packet one Opus packet exactly
as the pendant sent it.

Header = {"v": 2, "device_id", "session_id", "seq", "start_ts": <unix s>,
"codec": "opus", "source": "live"|"offline", "bookmarks": [<unix s>, ...], optional}.
"bookmarks" are the moments the owner single-tapped the pendant during a live
chunk (firmware 3.0.19 button.c, event 1 on characteristic 23BA7925), or
before it while the microphone slept and no chunk was open. A bad
bookmarks value never costs the chunk: entries that are not finite numbers
within [start_ts - BOOKMARK_BEFORE, start_ts + BOOKMARK_AFTER] are dropped
and counted, and so is everything past MAX_BOOKMARKS.

Ack = HMAC-SHA256(key = HPKE export(ACK_LABEL, 32), ACK_LABEL || "\n" || ack || "\n" ||
result), base64. The exporter secret depends on this request's enc and on the
token, so nobody on the path can produce a valid ack for any request.

Heartbeat (server/README.md, "Upload contract v2"): same suite, keys and PSK,
but info = HEARTBEAT_INFO and aad = HEARTBEAT_AAD, so a chunk body never opens
as a heartbeat or the other way round. Plaintext = UTF-8 JSON object
{"sent_at": <unix s>, "capturing": <bool>, "journal_chunks": <int>,
"journal_bytes": <int>, "battery": <int 0..100, optional>,
"charging": <bool, optional>}; unknown keys are ignored.
"battery" is the pendant's BLE Battery Level in percent; absent or null means
the app had no reading (pendant not connected). "charging" is the pendant's
charging status (firmware settings characteristic 19B10013); while true the
battery level is frozen by firmware 3.0.19, so it is not a live reading.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import struct
import time
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from pyhpke import AEADId, CipherSuite, KDFId, KEMId, KEMKey

MAGIC = b"OMI2"
INFO = b"omi-ingest/v2"
AAD = b"omi-chunk"
ACK_LABEL = b"omi-ack/v2"
HEARTBEAT_INFO = b"omi-heartbeat/v2"
HEARTBEAT_AAD = b"omi-heartbeat"
HEARTBEAT_MAX_AGE = 24 * 3600  # iOS may deliver a queued heartbeat late
HEARTBEAT_MAX_SKEW = 300  # phone clock ahead of the server
ENC_LEN = 32
MAX_HEADER = 4096
MAX_PACKETS = 100_000
EARLIEST_TS = 1735689600  # 2025-01-01T00:00:00Z
MAX_BOOKMARKS = 100
# The pendant's microphone sleeps in silence, so a tap made while no live chunk
# is open rides on the next one, whose audio can start well after the tap.
BOOKMARK_BEFORE = 3600
BOOKMARK_AFTER = 600

SUITE = CipherSuite.new(
    KEMId.DHKEM_X25519_HKDF_SHA256, KDFId.HKDF_SHA256, AEADId.CHACHA20_POLY1305
)

_DEVICE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_SESSION_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class WireError(ValueError):
    pass


@dataclass(frozen=True)
class Chunk:
    device_id: str
    session_id: str
    seq: int
    start_ts: float
    source: str
    packets: list[bytes]
    bookmarks: tuple[float, ...] = ()
    bookmarks_dropped: int = 0

    def header(self) -> dict:
        h = {
            "v": 2,
            "device_id": self.device_id,
            "session_id": self.session_id,
            "seq": self.seq,
            "start_ts": self.start_ts,
            "codec": "opus",
            "source": self.source,
        }
        # Absent when empty, so a chunk without bookmarks keeps the sidecar it had before them.
        if self.bookmarks:
            h["bookmarks"] = list(self.bookmarks)
        return h


@dataclass(frozen=True)
class Heartbeat:
    sent_at: float
    capturing: bool
    journal_chunks: int
    journal_bytes: int
    battery: int | None = None
    charging: bool | None = None


def private_key(raw: bytes) -> KEMKey:
    return KEMKey.from_pyca_cryptography_key(X25519PrivateKey.from_private_bytes(raw))


def public_key(raw: bytes) -> KEMKey:
    return KEMKey.from_pyca_cryptography_key(X25519PublicKey.from_public_bytes(raw))


def public_bytes_of(private_raw: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(private_raw).public_key().public_bytes_raw()


def encode(chunk: Chunk) -> bytes:
    header = json.dumps(chunk.header(), separators=(",", ":")).encode()
    body = [MAGIC, struct.pack(">I", len(header)), header]
    for p in chunk.packets:
        body.append(struct.pack(">H", len(p)))
        body.append(p)
    return b"".join(body)


def seal(
    plaintext: bytes, recipient_public_raw: bytes, device_id: str, token: bytes,
    info: bytes = INFO, aad: bytes = AAD,
) -> tuple[bytes, bytes]:
    """Return (request body, ack key)."""
    enc, sender = SUITE.create_sender_context(
        public_key(recipient_public_raw), info=info, psk=token, psk_id=device_id.encode()
    )
    return enc + sender.seal(plaintext, aad=aad), sender.export(ACK_LABEL, 32)


def open_sealed(
    body: bytes, key: KEMKey, device_id: str, token: bytes,
    info: bytes = INFO, aad: bytes = AAD,
) -> tuple[bytes, bytes]:
    """Return (plaintext, ack key); WireError if the body was not sealed with this token."""
    if len(body) <= ENC_LEN:
        raise WireError("body too short")
    try:
        recipient = SUITE.create_recipient_context(
            body[:ENC_LEN], key, info=info, psk=token, psk_id=device_id.encode()
        )
        return recipient.open(body[ENC_LEN:], aad=aad), recipient.export(ACK_LABEL, 32)
    except Exception as exc:  # pyhpke raises several types for bad enc / tag / psk
        raise WireError("decryption failed") from exc


def ack_mac(ack_key: bytes, ack: str, result: str) -> str:
    msg = ACK_LABEL + b"\n" + ack.encode() + b"\n" + result.encode()
    return base64.b64encode(hmac.new(ack_key, msg, hashlib.sha256).digest()).decode()


def verify_ack(ack_key: bytes, payload: dict, session_id: str, seq: int) -> str:
    """Return the result of a genuine ack for this chunk; WireError otherwise."""
    ack, result, mac = payload.get("ack"), payload.get("result"), payload.get("mac")
    if ack != f"{session_id}/{seq}" or result not in ("stored", "duplicate"):
        raise WireError("ack does not name this chunk")
    if not isinstance(mac, str) or not hmac.compare_digest(mac, ack_mac(ack_key, ack, result)):
        raise WireError("ack mac does not verify")
    return result


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def valid_battery(value) -> bool:
    """None (no reading) or an int percent in 0..100; bool and float are refused."""
    return value is None or (_count(value) and value <= 100)


def valid_charging(value) -> bool:
    """None (no reading) or a JSON boolean; 0 and 1 are refused."""
    return value is None or isinstance(value, bool)


def decode_heartbeat(plaintext: bytes, now: float | None = None) -> Heartbeat:
    try:
        h = json.loads(plaintext.decode("utf-8"))
    except ValueError as exc:  # UnicodeDecodeError is a ValueError
        raise WireError("heartbeat is not json") from exc
    if not isinstance(h, dict):
        raise WireError("heartbeat is not a json object")
    sent_at, capturing = h.get("sent_at"), h.get("capturing")
    chunks, nbytes = h.get("journal_chunks"), h.get("journal_bytes")
    if isinstance(sent_at, bool) or not isinstance(sent_at, (int, float)):
        raise WireError("bad sent_at")
    if not math.isfinite(sent_at):
        raise WireError("bad sent_at")
    now = time.time() if now is None else now
    if not now - HEARTBEAT_MAX_AGE <= sent_at <= now + HEARTBEAT_MAX_SKEW:
        raise WireError("sent_at outside the accepted window")
    if not isinstance(capturing, bool):
        raise WireError("bad capturing")
    if not _count(chunks):
        raise WireError("bad journal_chunks")
    if not _count(nbytes):
        raise WireError("bad journal_bytes")
    battery = h.get("battery")
    if not valid_battery(battery):
        raise WireError("bad battery")
    charging = h.get("charging")
    if not valid_charging(charging):
        raise WireError("bad charging")
    return Heartbeat(float(sent_at), capturing, chunks, nbytes, battery, charging)


def _bookmarks(h: dict, start_ts: float) -> tuple[tuple[float, ...], int]:
    """(kept bookmarks, dropped count) of a header; never raises."""
    if "bookmarks" not in h:
        return (), 0
    value = h["bookmarks"]
    if not isinstance(value, list):
        return (), 1
    kept = sorted(
        round(float(t), 3) for t in value
        if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)
        and start_ts - BOOKMARK_BEFORE <= t <= start_ts + BOOKMARK_AFTER
    )[:MAX_BOOKMARKS]
    return tuple(kept), len(value) - len(kept)


def decode(plaintext: bytes, now: float | None = None) -> Chunk:
    if plaintext[:4] != MAGIC:
        raise WireError("bad magic")
    if len(plaintext) < 8:
        raise WireError("truncated header length")
    (hlen,) = struct.unpack_from(">I", plaintext, 4)
    if hlen > MAX_HEADER or 8 + hlen > len(plaintext):
        raise WireError("bad header length")
    try:
        h = json.loads(plaintext[8 : 8 + hlen])
    except ValueError as exc:
        raise WireError("header is not json") from exc
    if not isinstance(h, dict) or h.get("v") != 2 or h.get("codec") != "opus":
        raise WireError("unsupported header version or codec")
    device, session, seq = h.get("device_id"), h.get("session_id"), h.get("seq")
    start_ts, source = h.get("start_ts"), h.get("source")
    if not isinstance(device, str) or not _DEVICE_RE.match(device):
        raise WireError("bad device_id")
    if not isinstance(session, str) or not _SESSION_RE.match(session):
        raise WireError("bad session_id")
    if not isinstance(seq, int) or isinstance(seq, bool) or not 0 <= seq < 10_000_000:
        raise WireError("bad seq")
    now = time.time() if now is None else now
    if not isinstance(start_ts, (int, float)) or not EARLIEST_TS <= start_ts <= now + 86400:
        raise WireError("bad start_ts")
    if source not in ("live", "offline"):
        raise WireError("bad source")
    packets = []
    pos = 8 + hlen
    while pos < len(plaintext):
        if pos + 2 > len(plaintext):
            raise WireError("truncated packet length")
        (plen,) = struct.unpack_from(">H", plaintext, pos)
        pos += 2
        if plen == 0 or pos + plen > len(plaintext):
            raise WireError("bad packet length")
        packets.append(plaintext[pos : pos + plen])
        pos += plen
        if len(packets) > MAX_PACKETS:
            raise WireError("too many packets")
    if not packets:
        raise WireError("no packets")
    bookmarks, dropped = _bookmarks(h, float(start_ts))
    return Chunk(device, session, seq, float(start_ts), source, packets, bookmarks, dropped)
