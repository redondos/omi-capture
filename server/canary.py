"""End-to-end canary: ingress-nginx -> omi-ingest -> omi-worker -> transcript.

  canary.py --url URL --token-file F --pubkey B64 --canary-dir /canary [--timeout S]

Sends canary.ogg (two synthetic Kokoro voices, 13.6 s) as one chunk from
device `canary`, then waits for omi-worker to file its transcript under
canary/transcripts/ and checks it has at least two speakers and the expected
words. The audio is synthetic, so this is the one omi transcript an operator
may read. Exit 0 on success, 1 on any failure; the log line says which step.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

import oggopus
import wire

DEVICE = "canary"
EXPECTED_WORDS = ("garden", "weekend", "tomatoes", "kitchen")
MIN_SPEAKERS = 2


def transcript_path(canary_dir: Path, session_id: str, start_ts: float) -> Path:
    started = datetime.fromtimestamp(start_ts, tz=timezone.utc)
    stem = f"{started:%H%M%S}_{session_id[:8]}_{0:06d}"
    return canary_dir / "transcripts" / f"{started:%Y-%m-%d}" / f"{DEVICE}_{stem}.json"


def check(doc: dict) -> list[str]:
    problems = []
    speakers = {t["speaker"] for t in doc.get("turns", [])}
    if len(speakers) < MIN_SPEAKERS:
        problems.append(f"{len(speakers)} speaker(s), want >= {MIN_SPEAKERS}")
    text = " ".join(t["text"] for t in doc.get("turns", [])).lower()
    missing = [w for w in EXPECTED_WORDS if w not in text]
    if missing:
        problems.append(f"missing words: {', '.join(missing)}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--token-file", required=True, type=Path)
    ap.add_argument("--pubkey", required=True)
    ap.add_argument("--canary-dir", required=True, type=Path)
    ap.add_argument("--ogg", type=Path, default=Path(__file__).with_name("canary.ogg"))
    ap.add_argument("--timeout", type=float, default=600)
    args = ap.parse_args()

    chunk = wire.Chunk(
        device_id=DEVICE,
        session_id=str(uuid.uuid4()),
        seq=0,
        start_ts=time.time(),
        source="live",
        packets=oggopus.demux(args.ogg.read_bytes())[1],
    )
    token = args.token_file.read_text().strip().encode()
    body, ack_key = wire.seal(wire.encode(chunk), base64.b64decode(args.pubkey), DEVICE, token)
    req = urllib.request.Request(args.url.rstrip("/") + "/v2/chunks", data=body, method="POST")
    req.add_header("Omi-Device", DEVICE)
    req.add_header("Content-Type", "application/octet-stream")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, ack = resp.status, json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError) as err:
        print(f"FAIL upload: {err}")
        return 1
    try:
        if status != 201 or wire.verify_ack(ack_key, ack, chunk.session_id, 0) != "stored":
            raise wire.WireError(f"status={status}")
    except wire.WireError as exc:
        print(f"FAIL upload: {exc} ack={ack}")
        return 1
    print(f"uploaded status={status}")

    path = transcript_path(args.canary_dir, chunk.session_id, chunk.start_ts)
    started = time.monotonic()
    while not path.exists():
        if time.monotonic() - started > args.timeout:
            print(f"FAIL transcript: none after {args.timeout:.0f} s (worker or speech pod)")
            return 1
        time.sleep(5)
    doc = json.loads(path.read_text())
    problems = check(doc)
    if problems:
        print(f"FAIL transcript: {'; '.join(problems)}")
        return 1
    print(f"OK speakers={len(doc['speakers'])} words={len(doc['words'])} after {time.monotonic() - started:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
