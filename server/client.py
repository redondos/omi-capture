"""Reference sender for upload contract v2: smoke tests and the canary.

  client.py --url URL --token-file F --pubkey B64 --device D [--ogg in.ogg] [--seconds N]

Sends the Opus packets of an Ogg Opus file, or N seconds of Opus silence,
as one chunk. Prints the HTTP status and response, exits non-zero unless the
server acked the chunk with an ack whose mac verifies.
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
from pathlib import Path

import oggopus
import wire

SILENCE_20MS = b"\xf8\xff\xfe"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--token-file", required=True, type=Path)
    ap.add_argument("--pubkey", required=True)
    ap.add_argument("--device", required=True)
    ap.add_argument("--ogg", type=Path)
    ap.add_argument("--seconds", type=int, default=5)
    ap.add_argument("--session")
    ap.add_argument("--seq", type=int, default=0)
    args = ap.parse_args()

    packets = oggopus.demux(args.ogg.read_bytes())[1] if args.ogg else [SILENCE_20MS] * (args.seconds * 50)
    chunk = wire.Chunk(
        device_id=args.device,
        session_id=args.session or str(uuid.uuid4()),
        seq=args.seq,
        start_ts=time.time(),
        source="live",
        packets=packets,
    )
    token = args.token_file.read_text().strip().encode()
    body, ack_key = wire.seal(wire.encode(chunk), base64.b64decode(args.pubkey), args.device, token)
    req = urllib.request.Request(args.url.rstrip("/") + "/v2/chunks", data=body, method="POST")
    req.add_header("Omi-Device", args.device)
    req.add_header("Content-Type", "application/octet-stream")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, payload = resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        status, payload = err.code, json.loads(err.read() or b"{}")
    print(status, json.dumps(payload))
    if status not in (200, 201):
        return 1
    try:
        wire.verify_ack(ack_key, payload, chunk.session_id, chunk.seq)
    except wire.WireError as exc:
        print(f"ack rejected: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
