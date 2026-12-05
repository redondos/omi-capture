"""omi-ingest: write-only upload endpoint for Omi pendant audio chunks.

API port (OMI_PORT, 8080): only `POST /v2/chunks` and `POST /v2/heartbeat`;
everything else is 404.
Ops port (OMI_OPS_PORT, 9090): `GET /healthz`, `GET /metrics`; not routed by
the Ingress. There is deliberately no read or list route: the service can add
files to the inbox and nothing else.

`python ingest.py pubkey` prints the base64 HPKE public key for the app.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import oggopus
import wire

MAX_BODY = 4 * 1024 * 1024
MAX_HEARTBEAT_BODY = 4096
HEARTBEAT_RESULTS = ("accepted", "ignored_older", "unauthorized", "invalid", "too_large", "error")
SECRETS_DIR = Path(os.environ.get("OMI_SECRETS_DIR", "/etc/omi"))
INBOX = Path(os.environ.get("OMI_INBOX", "/data/inbox"))

log = logging.getLogger("omi-ingest")


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.chunks: dict[str, int] = {}
        self.bytes_total = 0
        self.audio_seconds_total = 0.0
        self.last_chunk: dict[str, float] = {}
        self.heartbeats: dict[str, int] = {}
        self.devices: dict[str, dict] = {}
        self.bookmarks = {"stored": 0, "dropped": 0}

    def heartbeat(self, result: str, device: str = "", record: dict | None = None) -> None:
        with self._lock:
            self.heartbeats[result] = self.heartbeats.get(result, 0) + 1
            if record is not None:
                self.devices[device] = record

    def device_state(self, device: str, record: dict) -> None:
        with self._lock:
            self.devices[device] = record

    def chunk_bookmarks(self, stored: int, dropped: int) -> None:
        with self._lock:
            self.bookmarks["stored"] += stored
            self.bookmarks["dropped"] += dropped

    def chunk(self, result: str, device: str = "", body_bytes: int = 0, audio_s: float = 0.0) -> None:
        with self._lock:
            self.chunks[result] = self.chunks.get(result, 0) + 1
            if result == "stored":
                self.bytes_total += body_bytes
                self.audio_seconds_total += audio_s
                self.last_chunk[device] = time.time()

    def render(self) -> str:
        with self._lock:
            lines = [
                "# HELP omi_ingest_chunks_total Upload attempts by result.",
                "# TYPE omi_ingest_chunks_total counter",
            ]
            for result in ("stored", "duplicate", "unauthorized", "invalid", "too_large", "error"):
                lines.append(f'omi_ingest_chunks_total{{result="{result}"}} {self.chunks.get(result, 0)}')
            lines += [
                "# HELP omi_ingest_bytes_total Encrypted bytes of stored chunks.",
                "# TYPE omi_ingest_bytes_total counter",
                f"omi_ingest_bytes_total {self.bytes_total}",
                "# HELP omi_ingest_audio_seconds_total Audio duration of stored chunks.",
                "# TYPE omi_ingest_audio_seconds_total counter",
                f"omi_ingest_audio_seconds_total {self.audio_seconds_total:.3f}",
                "# HELP omi_ingest_last_chunk_timestamp_seconds Unix time of the last stored chunk.",
                "# TYPE omi_ingest_last_chunk_timestamp_seconds gauge",
            ]
            for device, ts in sorted(self.last_chunk.items()):
                lines.append(f'omi_ingest_last_chunk_timestamp_seconds{{device="{device}"}} {ts:.3f}')
            lines += [
                "# HELP omi_ingest_bookmarks_total Pendant bookmarks of stored chunks, "
                "kept or dropped as invalid.",
                "# TYPE omi_ingest_bookmarks_total counter",
            ]
            for result, n in self.bookmarks.items():
                lines.append(f'omi_ingest_bookmarks_total{{result="{result}"}} {n}')
            lines += [
                "# HELP omi_ingest_heartbeats_total Heartbeat requests by result.",
                "# TYPE omi_ingest_heartbeats_total counter",
            ]
            for result in HEARTBEAT_RESULTS:
                n = self.heartbeats.get(result, 0)
                lines.append(f'omi_ingest_heartbeats_total{{result="{result}"}} {n}')
            gauges = (
                ("omi_ingest_heartbeat_sent_timestamp_seconds",
                 "sent_at (phone clock) of the newest accepted heartbeat.",
                 lambda r: f"{r['sent_at']:.3f}"),
                ("omi_ingest_heartbeat_capturing",
                 "1 if the newest heartbeat said the app was capturing.",
                 lambda r: str(int(r["capturing"]))),
                ("omi_ingest_device_journal_chunks",
                 "Chunks waiting in the app's local journal, per the newest heartbeat.",
                 lambda r: str(r["journal_chunks"])),
                ("omi_ingest_device_journal_bytes",
                 "Bytes waiting in the app's local journal, per the newest heartbeat.",
                 lambda r: str(r["journal_bytes"])),
            )
            for name, help_text, value in gauges:
                lines += [f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
                for device, rec in sorted(self.devices.items()):
                    lines.append(f'{name}{{device="{device}"}} {value(rec)}')
            # Only devices whose newest heartbeat carried a reading: no series
            # when the pendant was not connected, so a stale value never lingers.
            name = "omi_ingest_pendant_battery_percent"
            lines += [
                f"# HELP {name} Pendant battery level (percent), per the newest heartbeat.",
                f"# TYPE {name} gauge",
            ]
            for device, rec in sorted(self.devices.items()):
                if rec.get("battery") is not None:
                    lines.append(f'{name}{{device="{device}"}} {rec["battery"]}')
            # Same rule: no series unless the newest heartbeat said. While 1, the
            # battery gauge is frozen by firmware 3.0.19, not a live reading.
            name = "omi_ingest_pendant_charging"
            lines += [
                f"# HELP {name} 1 if the newest heartbeat said the pendant is on its charger.",
                f"# TYPE {name} gauge",
            ]
            for device, rec in sorted(self.devices.items()):
                if rec.get("charging") is not None:
                    lines.append(f'{name}{{device="{device}"}} {int(rec["charging"])}')
            return "\n".join(lines) + "\n"


class Config:
    def __init__(self, secrets_dir: Path, inbox: Path) -> None:
        self.inbox = inbox
        self.key = wire.private_key(_read_hex(secrets_dir / "hpke-private-key", 32))
        self.tokens: dict[str, bytes] = {}
        for f in sorted(secrets_dir.glob("device-*")):
            device = f.name.removeprefix("device-")
            token = f.read_bytes().strip()
            if len(token) < 32:
                raise SystemExit(f"device token for {device} is shorter than 32 bytes")
            self.tokens[device] = token
        if not self.tokens:
            raise SystemExit(f"no device-* token files in {secrets_dir}")
        self.heartbeats = HeartbeatStore(inbox / ".heartbeat", self.tokens)


class HeartbeatStore:
    """Newest heartbeat per device, as inbox/.heartbeat/<device>.json.

    It lives in the inbox because that is the one directory this pod can write
    (a new subPath would be created root-owned by the kubelet). The worker and
    the archiver only take inbox/<device>/<date>/*.json, one level deeper, and
    no device id can start with a dot. Loaded at startup, so a restart keeps
    the state OmiDeviceSilent reads.
    """

    def __init__(self, root: Path, devices) -> None:
        self.root = root
        self._lock = threading.Lock()
        self.latest: dict[str, dict] = {}
        for device in devices:
            rec = self._load(device)
            if rec is not None:
                self.latest[device] = rec

    def _path(self, device: str) -> Path:
        return self.root / f"{device}.json"

    def _load(self, device: str) -> dict | None:
        try:
            rec = json.loads(self._path(device).read_text())
            rec["battery"] = rec.get("battery")  # records written by 0.5.0 have no key
            rec["charging"] = rec.get("charging")  # nor by 0.5.1-0.7.0
            hb = wire.Heartbeat(
                rec["sent_at"], rec["capturing"], rec["journal_chunks"], rec["journal_bytes"],
                rec["battery"], rec["charging"],
            )
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("heartbeat state unreadable device=%s: %s", device, type(exc).__name__)
            return None
        if (not isinstance(hb.sent_at, (int, float)) or not isinstance(hb.capturing, bool)
                or not wire.valid_battery(hb.battery) or not wire.valid_charging(hb.charging)):
            log.warning("heartbeat state unreadable device=%s: bad fields", device)
            return None
        return rec

    def apply(self, device: str, hb: wire.Heartbeat, now: float) -> dict | None:
        """Store hb if it is newer than the stored one; return the record, or None if not newer.

        OSError if it cannot be persisted; the in-memory state is then unchanged.
        """
        with self._lock:
            stored = self.latest.get(device)
            if stored is not None and hb.sent_at <= stored["sent_at"]:
                return None
            rec = {
                "device": device,
                "sent_at": hb.sent_at,
                "capturing": hb.capturing,
                "journal_chunks": hb.journal_chunks,
                "journal_bytes": hb.journal_bytes,
                "battery": hb.battery,
                "charging": hb.charging,
                "received_at": now,
            }
            self.root.mkdir(exist_ok=True)
            path = self._path(device)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_text(json.dumps(rec))
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
            self.latest[device] = rec
            return rec


def _read_hex(path: Path, length: int) -> bytes:
    raw = bytes.fromhex(path.read_text().strip())
    if len(raw) != length:
        raise SystemExit(f"{path.name} must be {length} bytes of hex")
    return raw


def chunk_paths(inbox: Path, chunk: wire.Chunk) -> tuple[Path, Path]:
    started = datetime.fromtimestamp(chunk.start_ts, tz=timezone.utc)
    stem = f"{started:%H%M%S}_{chunk.session_id[:8]}_{chunk.seq:06d}"
    day = inbox / chunk.device_id / f"{started:%Y-%m-%d}"
    return day / f"{stem}.ogg", day / f"{stem}.json"


def store(inbox: Path, chunk: wire.Chunk, body_len: int) -> tuple[str, float]:
    """Write <stem>.ogg, then <stem>.json; the sidecar marks the chunk complete.

    Hard links make each step atomic and first-writer-wins, so a retried upload
    of the same (device, session, seq) is a no-op that still gets its ack.
    """
    ogg_path, meta_path = chunk_paths(inbox, chunk)
    if meta_path.exists():
        return "duplicate", 0.0
    ogg, samples = oggopus.mux(chunk.packets)
    audio_s = samples / 48000
    meta = {
        **chunk.header(),
        "received_at": time.time(),
        "body_bytes": body_len,
        "packets": len(chunk.packets),
        "audio_seconds": round(audio_s, 3),
        "ogg_sha256": hashlib.sha256(ogg).hexdigest(),
    }
    ogg_path.parent.mkdir(parents=True, exist_ok=True)
    for path, data in ((ogg_path, ogg), (meta_path, json.dumps(meta, indent=1).encode())):
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        try:
            os.link(tmp, path)
        except FileExistsError:
            if path == meta_path:
                return "duplicate", 0.0
        finally:
            tmp.unlink()
    return "stored", audio_s


def make_api_handler(cfg: Config, metrics: Metrics) -> type[BaseHTTPRequestHandler]:
    for device, rec in cfg.heartbeats.latest.items():
        metrics.device_state(device, rec)

    class Api(BaseHTTPRequestHandler):
        server_version = "omi-ingest"
        sys_version = ""

        def log_message(self, fmt: str, *args) -> None:
            return

        def _reply(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _not_found(self) -> None:
            self._reply(404, {"error": "not found"})

        do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = _not_found

        def do_POST(self) -> None:
            if self.path == "/v2/chunks":
                return self._chunk()
            if self.path == "/v2/heartbeat":
                return self._heartbeat()
            return self._not_found()

        def _heartbeat(self) -> None:
            device = self.headers.get("Omi-Device", "")
            token = cfg.tokens.get(device)
            if token is None:
                metrics.heartbeat("unauthorized")
                return self._reply(401, {"error": "unauthorized"})
            try:
                length = int(self.headers.get("Content-Length", ""))
                if length < 0:
                    raise ValueError(length)
            except ValueError:
                metrics.heartbeat("invalid")
                return self._reply(411, {"error": "content-length required"})
            if length > MAX_HEARTBEAT_BODY:
                metrics.heartbeat("too_large")
                return self._reply(413, {"error": "heartbeat too large"})
            body = self.rfile.read(length)
            try:
                plaintext, _ = wire.open_sealed(
                    body, cfg.key, device, token, info=wire.HEARTBEAT_INFO, aad=wire.HEARTBEAT_AAD
                )
            except wire.WireError:
                metrics.heartbeat("unauthorized")
                log.info("heartbeat unauthorized device=%s bytes=%d reason=decryption failed",
                         device, len(body))
                return self._reply(401, {"error": "unauthorized"})
            try:
                hb = wire.decode_heartbeat(plaintext)
            except wire.WireError as exc:
                metrics.heartbeat("invalid")
                log.info("heartbeat invalid device=%s reason=%s", device, exc)
                return self._reply(400, {"error": str(exc)})
            try:
                rec = cfg.heartbeats.apply(device, hb, time.time())
            except OSError:
                metrics.heartbeat("error")
                log.exception("heartbeat store failed device=%s", device)
                return self._reply(503, {"error": "storage unavailable"})
            if rec is None:
                metrics.heartbeat("ignored_older")
                log.info("heartbeat ignored_older device=%s", device)
            else:
                metrics.heartbeat("accepted", device, rec)
                log.info("heartbeat accepted device=%s capturing=%s journal_chunks=%d battery=%s "
                         "charging=%s", device, hb.capturing, hb.journal_chunks,
                         "none" if hb.battery is None else hb.battery,
                         "none" if hb.charging is None else hb.charging)
            self.send_response(204)
            self.end_headers()

        def _chunk(self) -> None:
            device = self.headers.get("Omi-Device", "")
            token = cfg.tokens.get(device)
            if token is None:
                metrics.chunk("unauthorized")
                return self._reply(401, {"error": "unauthorized"})
            try:
                length = int(self.headers.get("Content-Length", ""))
                if length < 0:  # read(-1) would read to EOF and park the thread
                    raise ValueError(length)
            except ValueError:
                metrics.chunk("invalid", device)
                return self._reply(411, {"error": "content-length required"})
            if length > MAX_BODY:
                metrics.chunk("too_large", device)
                return self._reply(413, {"error": "chunk too large"})
            body = self.rfile.read(length)
            try:
                plaintext, ack_key = wire.open_sealed(body, cfg.key, device, token)
            except wire.WireError:
                metrics.chunk("unauthorized", device)
                log.info("unauthorized device=%s bytes=%d reason=decryption failed", device, len(body))
                return self._reply(401, {"error": "unauthorized"})
            try:
                chunk = wire.decode(plaintext)
                if chunk.device_id != device:
                    raise wire.WireError("device_id does not match Omi-Device")
                result, audio_s = store(cfg.inbox, chunk, len(body))
            except (wire.WireError, ValueError) as exc:
                metrics.chunk("invalid", device)
                log.info("invalid device=%s bytes=%d reason=%s", device, len(body), exc)
                return self._reply(400, {"error": str(exc)})
            except OSError:
                metrics.chunk("error", device)
                log.exception("store failed device=%s", device)
                return self._reply(503, {"error": "storage unavailable"})
            metrics.chunk(result, device, len(body), audio_s)
            if result == "stored":  # a retried upload is not counted twice
                metrics.chunk_bookmarks(len(chunk.bookmarks), chunk.bookmarks_dropped)
            log.info("%s device=%s bytes=%d audio_s=%.1f bookmarks=%d", result, device, len(body),
                     audio_s, len(chunk.bookmarks))
            ack = f"{chunk.session_id}/{chunk.seq}"
            self._reply(201 if result == "stored" else 200,
                        {"ack": ack, "result": result, "mac": wire.ack_mac(ack_key, ack, result)})

    return Api


def make_ops_handler(metrics: Metrics, inbox: Path) -> type[BaseHTTPRequestHandler]:
    class Ops(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/metrics":
                body, ctype, code = metrics.render().encode(), "text/plain; version=0.0.4", 200
            elif self.path == "/healthz":
                ok = inbox.is_dir() and os.access(inbox, os.W_OK)
                body, ctype, code = (b"ok\n" if ok else b"inbox not writable\n"), "text/plain", 200 if ok else 503
            else:
                body, ctype, code = b"not found\n", "text/plain", 404
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Ops


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.argv[1:] == ["pubkey"]:
        raw = _read_hex(SECRETS_DIR / "hpke-private-key", 32)
        print(base64.b64encode(wire.public_bytes_of(raw)).decode())
        return
    cfg = Config(SECRETS_DIR, INBOX)
    INBOX.mkdir(parents=True, exist_ok=True)
    metrics = Metrics()
    api = ThreadingHTTPServer(("", int(os.environ.get("OMI_PORT", "8080"))), make_api_handler(cfg, metrics))
    ops = ThreadingHTTPServer(("", int(os.environ.get("OMI_OPS_PORT", "9090"))), make_ops_handler(metrics, INBOX))
    threading.Thread(target=ops.serve_forever, daemon=True).start()
    log.info("listening devices=%d inbox=%s", len(cfg.tokens), INBOX)
    api.serve_forever()


if __name__ == "__main__":
    main()
