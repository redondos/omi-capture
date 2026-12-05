import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import archiver
import ingest
import oggopus
import wire
import worker

SILENCE_20MS = b"\xf8\xff\xfe"
PRIV = bytes(range(1, 33))
PUB = wire.public_bytes_of(PRIV)
TOKEN = b"a" * 64
CANARY_TOKEN = b"c" * 64


def seal(chunk, device=None, token=TOKEN):
    return wire.seal(wire.encode(chunk), PUB, device or chunk.device_id, token)


def heartbeat(sent_at=None, capturing=True, journal_chunks=3, journal_bytes=4096, **extra):
    return {"sent_at": time.time() - 5 if sent_at is None else sent_at, "capturing": capturing,
            "journal_chunks": journal_chunks, "journal_bytes": journal_bytes, **extra}


def seal_heartbeat(payload, device="iphone", token=TOKEN):
    plaintext = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    body, _ = wire.seal(plaintext, PUB, device, token,
                        info=wire.HEARTBEAT_INFO, aad=wire.HEARTBEAT_AAD)
    return body


def with_header(chunk, **fields):
    """Plaintext of chunk with header fields encode() would never write."""
    h = json.dumps({**chunk.header(), **fields}).encode()
    packets = b"".join(struct.pack(">H", len(p)) + p for p in chunk.packets)
    return wire.MAGIC + struct.pack(">I", len(h)) + h + packets


def make_chunk(device="iphone", seq=0, session=None, packets=None, start_ts=None):
    return wire.Chunk(
        device_id=device,
        session_id=session or str(uuid.uuid4()),
        seq=seq,
        start_ts=start_ts if start_ts is not None else time.time() - 60,
        source="live",
        packets=packets or [SILENCE_20MS] * 50,
    )


class WireTest(unittest.TestCase):
    def test_roundtrip(self):
        chunk = make_chunk()
        body, sender_key = seal(chunk)
        plaintext, recipient_key = wire.open_sealed(body, wire.private_key(PRIV), "iphone", TOKEN)
        self.assertEqual(wire.decode(plaintext), chunk)
        self.assertEqual(sender_key, recipient_key)

    def test_body_without_the_token_is_rejected(self):
        body, _ = seal(make_chunk(), token=b"x" * 64)
        with self.assertRaises(wire.WireError):
            wire.open_sealed(body, wire.private_key(PRIV), "iphone", TOKEN)

    def test_token_is_bound_to_its_device_id(self):
        body, _ = seal(make_chunk(), device="canary", token=TOKEN)
        with self.assertRaises(wire.WireError):
            wire.open_sealed(body, wire.private_key(PRIV), "iphone", TOKEN)

    def test_tampered_ciphertext_is_rejected(self):
        body, _ = seal(make_chunk())
        body = bytearray(body)
        body[-1] ^= 1
        with self.assertRaises(wire.WireError):
            wire.open_sealed(bytes(body), wire.private_key(PRIV), "iphone", TOKEN)

    def test_wrong_recipient_key_is_rejected(self):
        body, _ = seal(make_chunk())
        with self.assertRaises(wire.WireError):
            wire.open_sealed(body, wire.private_key(bytes(32 * [9])), "iphone", TOKEN)

    def test_ack_verification(self):
        chunk = make_chunk(seq=7)
        _, key = seal(chunk)
        _, other_key = seal(chunk)
        ack = f"{chunk.session_id}/7"
        genuine = {"ack": ack, "result": "stored", "mac": wire.ack_mac(key, ack, "stored")}
        self.assertEqual(wire.verify_ack(key, genuine, chunk.session_id, 7), "stored")
        forged = [
            {"ack": ack, "result": "stored"},
            {**genuine, "mac": wire.ack_mac(other_key, ack, "stored")},
            {**genuine, "result": "duplicate"},
            {**genuine, "ack": f"{chunk.session_id}/8"},
            {"ack": ack, "result": "error", "mac": wire.ack_mac(key, ack, "error")},
        ]
        for payload in forged:
            with self.assertRaises(wire.WireError):
                wire.verify_ack(key, payload, chunk.session_id, 7)
        with self.assertRaises(wire.WireError):
            wire.verify_ack(other_key, genuine, chunk.session_id, 7)

    def test_invalid_plaintexts_are_rejected(self):
        good = make_chunk()
        bad_variants = [
            b"NOPE" + wire.encode(good)[4:],
            wire.encode(make_chunk(session="../../etc")),
            wire.encode(make_chunk(device="../x")),
            wire.encode(make_chunk(start_ts=time.time() + 3 * 86400)),
            wire.encode(make_chunk(start_ts=100.0)),
            wire.encode(good) + b"\x00\x00",
            wire.encode(good) + b"\x00\x09ab",
        ]
        for pt in bad_variants:
            with self.assertRaises(wire.WireError):
                wire.decode(pt)

    def test_bookmarks_are_sorted_rounded_and_absent_when_empty(self):
        chunk = make_chunk(start_ts=1767225600.0)
        self.assertNotIn("bookmarks", chunk.header())
        self.assertEqual(wire.decode(wire.encode(chunk)).bookmarks, ())
        marks = [1767225630.12345, 1767225610, 1767222000.5]
        got = wire.decode(with_header(chunk, bookmarks=marks))
        self.assertEqual((got.bookmarks, got.bookmarks_dropped),
                         ((1767222000.5, 1767225610.0, 1767225630.123), 0))
        self.assertEqual(got.header()["bookmarks"], list(got.bookmarks))

    def test_invalid_bookmarks_are_dropped_and_counted_never_the_chunk(self):
        start = 1767225600.0
        chunk = make_chunk(start_ts=start)
        cases = [
            ("x", (), 1),
            ({"t": start}, (), 1),
            (None, (), 1),
            ([True, "x", None, [start], float("nan"), float("inf")], (), 6),
            ([start - 3601, start + 601, start + 30], (start + 30,), 2),
            ([start + i for i in range(150)], tuple(start + i for i in range(100)), 50),
        ]
        for value, kept, dropped in cases:
            got = wire.decode(with_header(chunk, bookmarks=value))
            self.assertEqual((got.bookmarks, got.bookmarks_dropped), (kept, dropped),
                             msg=repr(value)[:40])
            self.assertEqual(got.packets, chunk.packets)

    def test_heartbeat_roundtrip_ignores_unknown_keys(self):
        now = time.time()
        payload = heartbeat(sent_at=now, capturing=False, journal_chunks=0, journal_bytes=0,
                            app="1.0")
        plaintext, _ = wire.open_sealed(seal_heartbeat(payload), wire.private_key(PRIV), "iphone",
                                        TOKEN, info=wire.HEARTBEAT_INFO, aad=wire.HEARTBEAT_AAD)
        self.assertEqual(wire.decode_heartbeat(plaintext, now=now),
                         wire.Heartbeat(now, False, 0, 0))

    def test_heartbeat_and_chunk_are_domain_separated(self):
        hb_body = seal_heartbeat(heartbeat())
        with self.assertRaises(wire.WireError):
            wire.open_sealed(hb_body, wire.private_key(PRIV), "iphone", TOKEN)
        chunk_body, _ = seal(make_chunk())
        with self.assertRaises(wire.WireError):
            wire.open_sealed(chunk_body, wire.private_key(PRIV), "iphone", TOKEN,
                             info=wire.HEARTBEAT_INFO, aad=wire.HEARTBEAT_AAD)

    def test_invalid_heartbeats_are_rejected(self):
        now = time.time()
        bad = [
            b"not json", b"\xff\xfe", b"[1, 2]",
            json.dumps(heartbeat(sent_at=now - 24 * 3600 - 1)).encode(),
            json.dumps(heartbeat(sent_at=now + 301)).encode(),
            json.dumps(heartbeat(sent_at="now")).encode(),
            json.dumps(heartbeat(sent_at=True)).encode(),
            b'{"sent_at": NaN, "capturing": true, "journal_chunks": 0, "journal_bytes": 0}',
            json.dumps(heartbeat(capturing=1)).encode(),
            json.dumps(heartbeat(journal_chunks=-1)).encode(),
            json.dumps(heartbeat(journal_bytes=1.5)).encode(),
            json.dumps(heartbeat(journal_chunks=False)).encode(),
            json.dumps({"sent_at": now, "capturing": True}).encode(),
        ]
        for pt in bad:
            with self.assertRaises(wire.WireError, msg=pt):
                wire.decode_heartbeat(pt, now=now)
        for edge in (now - 24 * 3600, now + 300):
            wire.decode_heartbeat(json.dumps(heartbeat(sent_at=edge)).encode(), now=now)

    def test_heartbeat_battery_is_optional_int_percent(self):
        now = time.time()

        def battery_of(payload):
            return wire.decode_heartbeat(json.dumps(payload).encode(), now=now).battery

        self.assertIsNone(battery_of(heartbeat(sent_at=now)))
        self.assertIsNone(battery_of(heartbeat(sent_at=now, battery=None)))
        for ok in (0, 15, 100):
            self.assertEqual(battery_of(heartbeat(sent_at=now, battery=ok)), ok)
        for bad in (101, -1, 50.5, 50.0, True, False, "50", [50], {"pct": 50}):
            with self.assertRaises(wire.WireError, msg=repr(bad)) as cm:
                battery_of(heartbeat(sent_at=now, battery=bad))
            self.assertEqual(str(cm.exception), "bad battery")


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        secrets = root / "secrets"
        secrets.mkdir()
        (secrets / "hpke-private-key").write_text(PRIV.hex() + "\n")
        (secrets / "device-iphone").write_bytes(TOKEN)
        (secrets / "device-canary").write_bytes(CANARY_TOKEN + b"\n")
        self.secrets = secrets
        self.inbox = root / "inbox"
        self.inbox.mkdir()
        self.start()

    def start(self):
        """(Re)start the service on the same secrets and inbox, as a pod restart would."""
        self.metrics = ingest.Metrics()
        cfg = ingest.Config(self.secrets, self.inbox)
        self.api = ThreadingHTTPServer(("127.0.0.1", 0), ingest.make_api_handler(cfg, self.metrics))
        self.ops = ThreadingHTTPServer(("127.0.0.1", 0), ingest.make_ops_handler(self.metrics, self.inbox))
        for srv in (self.api, self.ops):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.api.server_address[1]}"

    def stop(self):
        for srv in (self.api, self.ops):
            srv.shutdown()
            srv.server_close()

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def post(self, body, device="iphone", path="/v2/chunks", method="POST"):
        req = urllib.request.Request(self.url + path, data=body, method=method)
        req.add_header("Omi-Device", device)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read()
                return resp.status, json.loads(data) if data else None
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def beat(self, payload, **kw):
        device = kw.get("device", "iphone")
        return self.post(seal_heartbeat(payload, **kw), device=device, path="/v2/heartbeat")

    def hb_state(self):
        return json.loads((self.inbox / ".heartbeat" / "iphone.json").read_text())

    def test_store_then_duplicate(self):
        chunk = make_chunk(seq=4)
        body, key = seal(chunk)
        status, payload = self.post(body)
        self.assertEqual(status, 201)
        self.assertEqual(wire.verify_ack(key, payload, chunk.session_id, 4), "stored")
        status, payload = self.post(body)
        self.assertEqual(status, 200)
        self.assertEqual(wire.verify_ack(key, payload, chunk.session_id, 4), "duplicate")
        oggs = list(self.inbox.rglob("*.ogg"))
        metas = list(self.inbox.rglob("*.json"))
        self.assertEqual(len(oggs), 1)
        self.assertEqual(len(metas), 1)
        self.assertEqual(oggs[0].parent.parent.name, "iphone")
        self.assertEqual(oggopus.demux(oggs[0].read_bytes())[1], chunk.packets)
        meta = json.loads(metas[0].read_text())
        self.assertEqual(meta["seq"], 4)
        self.assertEqual(meta["audio_seconds"], 1.0)
        self.assertEqual([p.name for p in self.inbox.rglob(".*.tmp")], [])
        self.assertIn('omi_ingest_chunks_total{result="stored"} 1', self.metrics.render())
        self.assertIn('omi_ingest_chunks_total{result="duplicate"} 1', self.metrics.render())

    BOOKMARKS = 'omi_ingest_bookmarks_total{result="%s"} %d'

    def sidecar(self, chunk):
        return json.loads(ingest.chunk_paths(self.inbox, chunk)[1].read_text())

    def test_bookmarks_reach_the_sidecar_and_are_counted_once(self):
        chunk = make_chunk(start_ts=time.time() - 60)
        marks = [chunk.start_ts + 12.5, chunk.start_ts + 40.25]
        body, _ = wire.seal(with_header(chunk, bookmarks=marks), PUB, "iphone", TOKEN)
        self.assertEqual(self.post(body)[0], 201)
        self.assertEqual(self.post(body)[0], 200)
        self.assertEqual(self.sidecar(chunk)["bookmarks"], [round(t, 3) for t in marks])
        self.assertIn(self.BOOKMARKS % ("stored", 2), self.metrics.render())
        plain = make_chunk(seq=1)
        self.assertEqual(self.post(seal(plain)[0])[0], 201)
        self.assertNotIn("bookmarks", self.sidecar(plain))

    def test_chunk_with_invalid_bookmarks_is_still_stored(self):
        values = ["x", [True], [1.0], {"t": 1}, [time.time() - 60 + i for i in range(150)]]
        for seq, value in enumerate(values):
            chunk = make_chunk(seq=seq)
            body, key = wire.seal(with_header(chunk, bookmarks=value), PUB, "iphone", TOKEN)
            status, payload = self.post(body)
            self.assertEqual(status, 201, msg=repr(value)[:40])
            self.assertEqual(wire.verify_ack(key, payload, chunk.session_id, seq), "stored")
            self.assertEqual(len(self.sidecar(chunk).get("bookmarks", [])), 100 if seq == 4 else 0)
        text = self.metrics.render()
        self.assertIn('omi_ingest_chunks_total{result="stored"} 5', text)
        self.assertIn(self.BOOKMARKS % ("stored", 100), text)
        self.assertIn(self.BOOKMARKS % ("dropped", 1 + 1 + 1 + 1 + 50), text)

    def test_rejections(self):
        body, _ = seal(make_chunk())
        self.assertEqual(self.post(body, device="nobody")[0], 401)
        self.assertEqual(self.post(body, device="canary")[0], 401)
        self.assertEqual(self.post(b"x" * 100)[0], 401)
        self.assertEqual(self.post(body, path="/v1/chunks")[0], 404)
        self.assertEqual(self.post(None, method="GET")[0], 404)
        self.assertEqual(self.post(body, path="/v2/chunks/../x")[0], 404)
        mislabelled, _ = seal(make_chunk(device="iphone"), device="canary", token=CANARY_TOKEN)
        self.assertEqual(self.post(mislabelled, device="canary")[0], 400)
        self.assertEqual(list(self.inbox.rglob("*")), [])
        self.assertIn('omi_ingest_chunks_total{result="unauthorized"} 3', self.metrics.render())

    def test_injection_without_the_token_is_not_stored(self):
        forged, _ = seal(make_chunk(), token=b"guessed" * 8)
        status, payload = self.post(forged)
        self.assertEqual((status, payload), (401, {"error": "unauthorized"}))
        self.assertEqual(list(self.inbox.rglob("*")), [])

    def test_oversized_body_is_refused_before_reading(self):
        with socket.create_connection(self.api.server_address, timeout=10) as s:
            s.sendall(
                b"POST /v2/chunks HTTP/1.1\r\nHost: x\r\n"
                + f"Omi-Device: iphone\r\nContent-Length: {ingest.MAX_BODY + 1}\r\n\r\n".encode()
            )
            self.assertIn(b" 413 ", s.recv(4096))

    def test_negative_length_is_refused_without_reading_to_eof(self):
        # read(-1) would park the handler until the client closes;
        # the connection stays open here, so a regression times out the recv.
        with socket.create_connection(self.api.server_address, timeout=10) as s:
            s.sendall(
                b"POST /v2/chunks HTTP/1.1\r\nHost: x\r\n"
                b"Omi-Device: iphone\r\nContent-Length: -1\r\n\r\n"
            )
            self.assertIn(b" 411 ", s.recv(4096))

    def test_ops_endpoints(self):
        port = self.ops.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=10) as resp:
            self.assertEqual(resp.status, 200)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=10) as resp:
            self.assertIn(b"omi_ingest_chunks_total", resp.read())

    def test_heartbeat_accepted_persisted_and_exported(self):
        sent = time.time() - 10
        payload = heartbeat(sent_at=sent, journal_chunks=7, journal_bytes=123456)
        self.assertEqual(self.beat(payload), (204, None))
        state = self.hb_state()
        fields = ("sent_at", "capturing", "journal_chunks", "journal_bytes")
        self.assertEqual(tuple(state[k] for k in fields), (sent, True, 7, 123456))
        self.assertGreaterEqual(state["received_at"], sent)
        self.assertEqual([p.name for p in self.inbox.rglob("*.tmp")], [])
        text = self.metrics.render()
        sent_line = f'omi_ingest_heartbeat_sent_timestamp_seconds{{device="iphone"}} {sent:.3f}'
        self.assertIn(sent_line, text)
        self.assertIn('omi_ingest_heartbeat_capturing{device="iphone"} 1', text)
        self.assertIn('omi_ingest_device_journal_chunks{device="iphone"} 7', text)
        self.assertIn('omi_ingest_device_journal_bytes{device="iphone"} 123456', text)
        self.assertIn('omi_ingest_heartbeats_total{result="accepted"} 1', text)

    def test_older_heartbeat_is_ignored(self):
        now = time.time()
        self.assertEqual(self.beat(heartbeat(sent_at=now - 60, capturing=False))[0], 204)
        self.assertEqual(self.beat(heartbeat(sent_at=now - 600, capturing=True)), (204, None))
        self.assertEqual(self.beat(heartbeat(sent_at=now - 60, capturing=True)), (204, None))
        state = self.hb_state()
        self.assertEqual((state["sent_at"], state["capturing"]), (now - 60, False))
        text = self.metrics.render()
        self.assertIn('omi_ingest_heartbeat_capturing{device="iphone"} 0', text)
        self.assertIn('omi_ingest_heartbeats_total{result="ignored_older"} 2', text)
        self.assertIn('omi_ingest_heartbeats_total{result="accepted"} 1', text)

    def test_heartbeat_outside_window_or_malformed_is_400(self):
        now = time.time()
        self.assertEqual(self.beat(heartbeat(sent_at=now - 25 * 3600))[0], 400)
        self.assertEqual(self.beat(heartbeat(sent_at=now + 600))[0], 400)
        self.assertEqual(self.beat(b"{nope")[0], 400)
        self.assertEqual(self.beat(heartbeat(capturing="yes"))[0], 400)
        self.assertFalse((self.inbox / ".heartbeat").exists())
        self.assertIn('omi_ingest_heartbeats_total{result="invalid"} 4', self.metrics.render())
        self.assertNotIn("omi_ingest_heartbeat_capturing{", self.metrics.render())

    def test_heartbeat_wrong_token_or_device_is_401(self):
        self.assertEqual(self.beat(heartbeat(), token=b"x" * 64), (401, {"error": "unauthorized"}))
        body = seal_heartbeat(heartbeat())
        self.assertEqual(self.post(body, device="nobody", path="/v2/heartbeat")[0], 401)
        self.assertEqual(self.post(body, device="canary", path="/v2/heartbeat")[0], 401)
        self.assertEqual(self.post(b"", path="/v2/heartbeat")[0], 401)
        self.assertEqual(self.post(None, path="/v2/heartbeat", method="GET")[0], 404)
        self.assertFalse((self.inbox / ".heartbeat").exists())
        self.assertIn('omi_ingest_heartbeats_total{result="unauthorized"} 4', self.metrics.render())

    def test_chunk_and_heartbeat_bodies_do_not_cross(self):
        chunk_body, _ = seal(make_chunk())
        self.assertEqual(self.post(chunk_body, path="/v2/heartbeat")[0], 401)
        self.assertEqual(self.post(seal_heartbeat(heartbeat()), path="/v2/chunks")[0], 401)
        self.assertEqual(list(self.inbox.rglob("*")), [])

    def test_oversized_heartbeat_is_refused_before_reading(self):
        with socket.create_connection(self.api.server_address, timeout=10) as s:
            s.sendall(
                b"POST /v2/heartbeat HTTP/1.1\r\nHost: x\r\n"
                + b"Omi-Device: iphone\r\n"
                + f"Content-Length: {ingest.MAX_HEARTBEAT_BODY + 1}\r\n\r\n".encode()
            )
            self.assertIn(b" 413 ", s.recv(4096))
        self.assertIn('omi_ingest_heartbeats_total{result="too_large"} 1', self.metrics.render())

    def test_heartbeat_state_survives_restart(self):
        sent = time.time() - 3600
        self.assertEqual(self.beat(heartbeat(sent_at=sent, journal_chunks=2))[0], 204)
        self.stop()
        self.start()
        text = self.metrics.render()
        sent_line = f'omi_ingest_heartbeat_sent_timestamp_seconds{{device="iphone"}} {sent:.3f}'
        self.assertIn(sent_line, text)
        self.assertIn('omi_ingest_heartbeat_capturing{device="iphone"} 1', text)
        self.assertIn('omi_ingest_device_journal_chunks{device="iphone"} 2', text)
        self.assertEqual(self.beat(heartbeat(sent_at=sent - 1))[0], 204)
        ignored = 'omi_ingest_heartbeats_total{result="ignored_older"} 1'
        self.assertIn(ignored, self.metrics.render())

    def test_unreadable_heartbeat_state_does_not_stop_startup(self):
        (self.inbox / ".heartbeat").mkdir()
        (self.inbox / ".heartbeat" / "iphone.json").write_text("{broken")
        self.stop()
        self.start()
        self.assertNotIn("omi_ingest_heartbeat_capturing{", self.metrics.render())
        self.assertEqual(self.beat(heartbeat())[0], 204)
        self.assertTrue(self.hb_state()["capturing"])

    def test_heartbeat_state_is_not_content_for_worker_or_archiver(self):
        self.assertEqual(self.beat(heartbeat())[0], 204)
        chunk = make_chunk()
        self.assertEqual(self.post(seal(chunk)[0])[0], 201)
        sidecars = worker.Worker.complete_chunks(SimpleNamespace(inbox=self.inbox))
        self.assertEqual([p.parts[-3] for p in sidecars], ["iphone"])
        found = list(archiver.candidates(self.inbox.parent))
        self.assertEqual([(c[2], c[5]) for c in found], [("iphone", "raw")])
        self.assertTrue(all(".heartbeat" not in c[4].parts for c in found))

    BATTERY = 'omi_ingest_pendant_battery_percent{device="iphone"}'

    def test_heartbeat_battery_accepted_persisted_and_exported(self):
        self.assertEqual(self.beat(heartbeat(battery=42)), (204, None))
        self.assertEqual(self.hb_state()["battery"], 42)
        self.assertIn(f"{self.BATTERY} 42", self.metrics.render())
        self.stop()
        self.start()
        self.assertIn(f"{self.BATTERY} 42", self.metrics.render())

    def test_heartbeat_without_battery_has_no_gauge_series(self):
        now = time.time()
        self.assertEqual(self.beat(heartbeat(sent_at=now - 60)), (204, None))
        state = self.hb_state()
        self.assertIn("battery", state)
        self.assertIsNone(state["battery"])
        self.assertNotIn(self.BATTERY, self.metrics.render())
        self.assertEqual(self.beat(heartbeat(sent_at=now - 30, battery=None)), (204, None))
        self.assertIsNone(self.hb_state()["battery"])
        self.assertNotIn(self.BATTERY, self.metrics.render())
        self.assertIn('omi_ingest_heartbeats_total{result="accepted"} 2', self.metrics.render())

    def test_invalid_battery_is_400(self):
        for bad in (101, -1, 50.5, True, "50"):
            self.assertEqual(self.beat(heartbeat(battery=bad)), (400, {"error": "bad battery"}))
        self.assertFalse((self.inbox / ".heartbeat").exists())
        self.assertIn('omi_ingest_heartbeats_total{result="invalid"} 5', self.metrics.render())
        self.assertNotIn(self.BATTERY, self.metrics.render())

    CHARGING = 'omi_ingest_pendant_charging{device="iphone"}'

    def test_heartbeat_charging_accepted_persisted_and_exported(self):
        now = time.time()
        beat = heartbeat(sent_at=now - 60, battery=74, charging=True)
        self.assertEqual(self.beat(beat), (204, None))
        self.assertIs(self.hb_state()["charging"], True)
        self.assertIn(f"{self.CHARGING} 1", self.metrics.render())
        self.stop()
        self.start()
        self.assertIn(f"{self.CHARGING} 1", self.metrics.render())
        self.assertEqual(self.beat(heartbeat(sent_at=now - 30, battery=73, charging=False))[0], 204)
        self.assertIn(f"{self.CHARGING} 0", self.metrics.render())
        self.assertEqual(self.beat(heartbeat(sent_at=now - 10))[0], 204)
        self.assertIsNone(self.hb_state()["charging"])
        self.assertNotIn(self.CHARGING, self.metrics.render())

    def test_invalid_charging_is_400(self):
        for bad in (1, 0, "true", 0.0):
            self.assertEqual(self.beat(heartbeat(charging=bad)), (400, {"error": "bad charging"}))
        self.assertFalse((self.inbox / ".heartbeat").exists())
        self.assertNotIn(self.CHARGING, self.metrics.render())

    def test_state_from_before_charging_still_loads(self):
        now = time.time()
        self.assertEqual(self.beat(heartbeat(sent_at=now - 60, battery=50))[0], 204)
        self.stop()
        path = self.inbox / ".heartbeat" / "iphone.json"
        rec = json.loads(path.read_text())
        del rec["charging"]
        path.write_text(json.dumps(rec))
        self.start()
        self.assertIn(f"{self.BATTERY} 50", self.metrics.render())
        self.assertNotIn(self.CHARGING, self.metrics.render())

    def test_battery_gauge_disappears_after_heartbeat_without_battery(self):
        now = time.time()
        self.assertEqual(self.beat(heartbeat(sent_at=now - 60, battery=30))[0], 204)
        self.assertIn(f"{self.BATTERY} 30", self.metrics.render())
        self.assertEqual(self.beat(heartbeat(sent_at=now - 30))[0], 204)
        self.assertNotIn(self.BATTERY, self.metrics.render())
        self.assertIsNone(self.hb_state()["battery"])
        self.stop()
        self.start()
        self.assertNotIn(self.BATTERY, self.metrics.render())

    def test_ignored_older_heartbeat_does_not_change_battery(self):
        now = time.time()
        self.assertEqual(self.beat(heartbeat(sent_at=now - 60, battery=40))[0], 204)
        self.assertEqual(self.beat(heartbeat(sent_at=now - 600, battery=90)), (204, None))
        self.assertEqual(self.beat(heartbeat(sent_at=now - 600)), (204, None))
        self.assertEqual(self.hb_state()["battery"], 40)
        text = self.metrics.render()
        self.assertIn(f"{self.BATTERY} 40", text)
        self.assertIn('omi_ingest_heartbeats_total{result="ignored_older"} 2', text)

    def test_record_without_battery_from_0_5_0_still_loads(self):
        sent = time.time() - 3600
        (self.inbox / ".heartbeat").mkdir()
        (self.inbox / ".heartbeat" / "iphone.json").write_text(json.dumps({
            "device": "iphone", "sent_at": sent, "capturing": True,
            "journal_chunks": 2, "journal_bytes": 10, "received_at": sent + 1,
        }))
        self.stop()
        self.start()
        text = self.metrics.render()
        self.assertIn('omi_ingest_heartbeat_capturing{device="iphone"} 1', text)
        self.assertIn(f'omi_ingest_heartbeat_sent_timestamp_seconds{{device="iphone"}} {sent:.3f}',
                      text)
        self.assertNotIn(self.BATTERY, text)
        self.assertEqual(self.beat(heartbeat(sent_at=sent - 1, battery=5))[0], 204)
        self.assertNotIn(self.BATTERY, self.metrics.render())
        self.assertEqual(self.beat(heartbeat(sent_at=sent + 1, battery=5))[0], 204)
        self.assertIn(f"{self.BATTERY} 5", self.metrics.render())

    def test_short_device_token_refuses_to_start(self):
        secrets = Path(self.tmp.name) / "secrets"
        (secrets / "device-weak").write_text("short")
        with self.assertRaises(SystemExit):
            ingest.Config(secrets, self.inbox)
        os.unlink(secrets / "device-weak")


if __name__ == "__main__":
    unittest.main()
