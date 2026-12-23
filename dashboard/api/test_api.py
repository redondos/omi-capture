from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import logging
import shutil
import struct
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

import loudness
from auth import Auth, AuthConfig, totp_at
from prom import Prom
from server import App, make_handler
from store import Store

TZ = ZoneInfo("America/New_York")
HERE = Path(__file__).parent
LOUD = (HERE / "testdata" / "loud.ogg").read_bytes()
QUIET = (HERE / "testdata" / "quiet.ogg").read_bytes()
DEV = "a1b2c3d4"
SESS = "9f8e7d6c"
NOW = datetime(2026, 12, 1, 21, 0, tzinfo=TZ).timestamp()
ORIGIN = "http://localhost"
TOKEN = "enroll-token-for-tests"


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def local_ts(h: int, m: int, s: int = 0, day: int = 1) -> float:
    return datetime(2026, 12, day, h, m, s, tzinfo=TZ).timestamp()


def stem_for(ts: float, seq: int) -> tuple[str, str]:
    utc = datetime.fromtimestamp(ts, timezone.utc)
    return utc.strftime("%Y-%m-%d"), f"{utc:%H%M%S}_{SESS}_{seq:06d}"


def add_transcribed(data: Path, ts: float, seq: int, ogg: bytes, turns: list[dict],
                    bookmarks: list[float] | None = None, media: dict | None = None) -> str:
    day, stem = stem_for(ts, seq)
    cid = f"{DEV}_{stem}"
    (data / "audio" / day).mkdir(parents=True, exist_ok=True)
    (data / "audio" / day / f"{cid}.ogg").write_bytes(ogg)
    doc = {"version": 1, "id": cid, "device": DEV, "date": day, "start_ts": ts, "audio_seconds": 3.0,
           "ogg_sha256": hashlib.sha256(ogg).hexdigest(), "transcribed_at": ts + 600,
           "model": {"label": "test model"},
           "speakers": [{"index": 0, "name": "Owner", "matched": True, "score": 0.9},
                        {"index": 1, "name": "Speaker 2", "matched": False, "score": 0.2}],
           "turns": turns, "words": [{"text": w} for t in turns for w in t["text"].split()]}
    if bookmarks is not None:
        doc["bookmarks"] = bookmarks
    if media is not None:
        doc["media"] = media
    tdir = data / "transcripts" / day
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / f"{cid}.json").write_text(json.dumps(doc))
    (tdir / f"{cid}.md").write_text("md")
    return f"{day}.{cid}"


def add_waiting(data: Path, ts: float, seq: int, ogg: bytes) -> str:
    day, stem = stem_for(ts, seq)
    d = data / "inbox" / DEV / day
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{stem}.ogg").write_bytes(ogg)
    (d / f"{stem}.json").write_text(json.dumps({"start_ts": ts, "audio_seconds": 3.0, "received_at": ts + 30}))
    return f"{day}.{DEV}_{stem}"


class SoftAuthenticator:
    """A software passkey: P-256, 'none' attestation, user present + verified."""

    def __init__(self, rp_id: str) -> None:
        self.rp_hash = hashlib.sha256(rp_id.encode()).digest()
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = b"\x01" * 16
        self.count = 0
        self.user_handle = b""

    def _client(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": ORIGIN, "crossOrigin": False}).encode()

    def create(self, options: dict) -> dict:
        self.user_handle = unb64u(options["user"]["id"])
        nums = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        auth_data = (self.rp_hash + bytes([0x45]) + struct.pack(">I", 0) + b"\0" * 16
                     + struct.pack(">H", len(self.cred_id)) + self.cred_id + cose)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        cdj = self._client("webauthn.create", options["challenge"])
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(att)},
                "clientExtensionResults": {}}

    def get(self, options: dict) -> dict:
        self.count += 1
        auth_data = self.rp_hash + bytes([0x05]) + struct.pack(">I", self.count)
        cdj = self._client("webauthn.get", options["challenge"])
        sig = self.key.sign(auth_data + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(auth_data),
                             "signature": b64u(sig), "userHandle": b64u(self.user_handle)},
                "clientExtensionResults": {}}


class Client:
    def __init__(self, port: int) -> None:
        self.port = port
        self.cookie: str | None = None

    def req(self, method: str, path: str, body=None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"X-Omi-CSRF": "1", "Host": "localhost", **(headers or {})}
        if self.cookie:
            h["Cookie"] = f"omi_session={self.cookie}"
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read()
        sc = r.getheader("Set-Cookie")
        if sc and sc.startswith("omi_session="):
            val = sc.split(";", 1)[0].split("=", 1)[1]
            self.cookie = val or None
        conn.close()
        ctype = r.getheader("Content-Type") or ""
        return r.status, (json.loads(raw) if ctype.startswith("application/json") else raw), r


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.clock = Clock(NOW)
        self.loud_id = add_transcribed(self.data, local_ts(10, 0), 1, LOUD, [
            {"speaker": 0, "start": 0.2, "end": 1.5, "text": "Fuimos a la PLAYA de Mazatlán ayer"},
            {"speaker": 1, "start": 1.6, "end": 2.8, "text": "the boat leaves at seven"}])
        self.quiet_id = add_transcribed(self.data, local_ts(10, 0, 30), 2, QUIET, [
            {"speaker": 0, "start": 0.1, "end": 1.0, "text": "grocery list"}])
        self.wait_id = add_waiting(self.data, local_ts(20, 30), 3, LOUD)
        self.store = Store(self.data, TZ, clock=self.clock)
        self.auth = Auth(AuthConfig(rp_id="localhost", origins=[ORIGIN], session_key=b"k" * 32,
                                    enrollment_token=TOKEN, state_path=self.data / "dashboard" / "auth.json"),
                         clock=self.clock)
        self.app = App(self.store, self.auth, Prom(None), None, [ORIGIN], secure_cookie=False)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(self.httpd.server_address[1])

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp)

    def enroll(self) -> SoftAuthenticator:
        a = SoftAuthenticator("localhost")
        code, opts, _ = self.c.req("POST", "/api/auth/enroll/begin", {"token": TOKEN})
        self.assertEqual(code, 200, opts)
        code, res, _ = self.c.req("POST", "/api/auth/enroll/finish", {"credential": a.create(opts), "label": "test"})
        self.assertEqual(code, 200, res)
        self.totp_secret = base64.b32decode(res["totp"]["secret"] + "=" * (-len(res["totp"]["secret"]) % 8))
        return a


class TestVoices(Base):
    def requests(self) -> list[dict]:
        root = self.data / "control" / "voice"
        return [json.loads(p.read_text()) for p in sorted(root.glob("*.json"))] if root.is_dir() else []

    def test_enroll_queues_a_request_for_the_worker_and_lists_it(self):
        self.enroll()
        code, body, _ = self.c.req("POST", "/api/voices/enroll",
                                   {"chunk": self.loud_id, "speaker": 1, "name": "  Angelo   O. "})
        self.assertEqual(code, 202, body)
        self.assertRegex(body["request"], r"^[0-9a-f]{32}$")
        day, cid = self.loud_id.split(".")
        [req] = self.requests()
        self.assertEqual({k: req[k] for k in ("op", "date", "chunk", "speaker", "name")},
                         {"op": "enroll", "date": day, "chunk": cid, "speaker": 1, "name": "Angelo O."})
        _, v, _ = self.c.req("GET", "/api/voices")
        self.assertEqual([(p["id"], p["op"]) for p in v["pending"]], [(body["request"], "enroll")])
        self.assertFalse((self.data / "speakers").exists())

    def test_enroll_refuses_bad_targets_without_queueing(self):
        self.enroll()
        cases = [
            ({"chunk": self.loud_id, "speaker": 5, "name": "A"}, 400),
            ({"chunk": self.loud_id, "speaker": "1", "name": "A"}, 400),
            ({"chunk": self.loud_id, "speaker": True, "name": "A"}, 400),
            ({"chunk": self.loud_id, "speaker": 1, "name": "   "}, 400),
            ({"chunk": self.loud_id, "speaker": 1, "name": "x" * 41}, 400),
            ({"chunk": "../../etc/passwd", "speaker": 0, "name": "A"}, 404),
        ]
        for body, want in cases:
            self.assertEqual(self.c.req("POST", "/api/voices/enroll", body)[0], want, body)
        code, body, _ = self.c.req("POST", "/api/voices/enroll", {"chunk": self.wait_id, "speaker": 0, "name": "A"})
        self.assertEqual((code, body["detail"]), (400, "chunk is not transcribed"))
        self.c.req("DELETE", f"/api/chunks/{self.quiet_id}", headers={"X-Omi-Confirm": self.quiet_id})
        self.assertEqual(self.c.req("POST", "/api/voices/enroll",
                                    {"chunk": self.quiet_id, "speaker": 0, "name": "A"})[0], 410)
        self.assertEqual(self.requests(), [])

    def test_correcting_a_recognized_speaker_needs_recent_auth_and_its_current_name(self):
        self.enroll()
        fix = {"chunk": self.loud_id, "speaker": 0, "name": "Angelo", "not": "owner"}
        self.clock.t += 16 * 60
        code, body, _ = self.c.req("POST", "/api/voices/enroll", fix)
        self.assertEqual((code, body["error"]), (403, "reauth"))
        self.clock.t -= 16 * 60
        for bad in ({**fix, "not": "Marta"}, {**fix, "speaker": 1, "not": "Speaker 2"}, {**fix, "name": "OWNER"}):
            self.assertEqual(self.c.req("POST", "/api/voices/enroll", bad)[0], 400, bad)
        self.assertEqual(self.requests(), [])
        self.assertEqual(self.c.req("POST", "/api/voices/enroll", fix)[0], 202)
        [req] = self.requests()
        self.assertEqual((req["op"], req["speaker"], req["name"], req["not"]), ("enroll", 0, "Angelo", "owner"))

    def test_voices_need_a_session_and_remove_needs_recent_auth(self):
        self.assertEqual(self.c.req("GET", "/api/voices")[0], 401)
        self.assertEqual(self.c.req("POST", "/api/voices/enroll",
                                    {"chunk": self.loud_id, "speaker": 1, "name": "A"})[0], 401)
        self.enroll()
        self.clock.t += 16 * 60
        code, body, _ = self.c.req("POST", "/api/voices/remove", {"name": "Angelo"})
        self.assertEqual((code, body["error"]), (403, "reauth"))
        self.clock.t -= 16 * 60
        code, _, _ = self.c.req("POST", "/api/voices/remove", {"name": "Angelo", "chunk": self.loud_id})
        self.assertEqual(code, 202)
        [req] = self.requests()
        self.assertEqual((req["op"], req["name"], req["chunk"]), ("remove", "Angelo", self.loud_id.split(".")[1]))

    def test_listing_shows_names_counts_progress_and_never_embeddings(self):
        self.enroll()
        day, cid = self.loud_id.split(".")
        spk = self.data / "speakers"
        spk.mkdir()
        (spk / "registry.json").write_text(json.dumps({"encoder": "sha256:e", "speakers": [
            {"name": "Angelo", "embeddings": [[0.123456, 0.5], [0.654321, 0.5]],
             "sources": [{"chunk": cid, "date": day, "speaker": 1, "added_at": NOW}, {}]}]}))
        (spk / "relabel.json").write_text(json.dumps({"registry": "r", "checked": ["a", "b"], "total": 5,
                                                     "changed": 1, "failed": 0}))
        res = self.data / "control" / "voice-results"
        res.mkdir(parents=True)
        (res / ("a" * 32 + ".json")).write_text(json.dumps({"op": "enroll", "status": "error",
                                                            "reason": "could not find that voice",
                                                            "finished_at": NOW}))
        code, v, raw = self.c.req("GET", "/api/voices")
        self.assertEqual(code, 200)
        [n] = v["names"]
        self.assertEqual((n["name"], n["prints"], n["sources"][0]["chunk"]), ("Angelo", 2, self.loud_id))
        self.assertEqual((v["relabel"]["checked"], v["relabel"]["total"], v["relabel"]["done"]), (2, 5, False))
        self.assertEqual(v["results"][0]["reason"], "could not find that voice")
        self.assertNotIn("0.123456", json.dumps(v))


class TestLoudness(unittest.TestCase):
    def test_loud_noise_scores_high_and_near_silence_low(self):
        loud, quiet = loudness.envelope(LOUD), loudness.envelope(QUIET)
        self.assertEqual(len(loud), 3)
        self.assertEqual(len(quiet), 3)
        self.assertGreater(min(loud), 0.8)
        self.assertLess(max(quiet), 0.1)

    def test_rejects_non_opus(self):
        with self.assertRaises(loudness.OggError):
            loudness.envelope(b"not an ogg file")


class TestDaySheet(Base):
    def test_trace_places_chunks_in_local_hours_and_blanks_the_rest(self):
        sheet = self.store.day_sheet("2026-12-01")
        self.assertEqual(len(sheet["hours"]), 24)
        h10 = sheet["hours"][10]["trace"]
        self.assertEqual(len(h10), 120)
        self.assertGreater(h10[0], 0.8)
        self.assertLess(h10[1], 0.1)
        self.assertIsNone(h10[2])
        self.assertGreater(sheet["hours"][20]["trace"][60], 0.8)
        self.assertTrue(all(v is None for v in sheet["hours"][21]["trace"]))
        states = {c["id"]: c["state"] for c in sheet["chunks"]}
        self.assertEqual(states, {self.loud_id: "transcribed", self.quiet_id: "transcribed",
                                  self.wait_id: "waiting"})

    def test_chunk_filed_under_next_utc_date_belongs_to_local_day(self):
        self.assertTrue(self.wait_id.startswith("2026-12-02."))
        ids = [c["id"] for c in self.store.day_sheet("2026-12-01")["chunks"]]
        self.assertIn(self.wait_id, ids)
        self.assertNotIn(self.wait_id, [c["id"] for c in self.store.day_sheet("2026-12-02")["chunks"]])

    def test_gaps_cover_unrecorded_stretches_until_now(self):
        gaps = self.store.day_sheet("2026-12-01")["gaps"]
        spans = [(g["start_ts"], g["end_ts"]) for g in gaps]
        self.assertEqual(spans[0], (local_ts(0, 0), local_ts(10, 0)))
        self.assertEqual(spans[1], (local_ts(10, 0, 33), local_ts(20, 30)))
        self.assertEqual(spans[2], (local_ts(20, 30, 3), NOW))

    def test_overview_coverage_and_counts(self):
        ov = self.store.day_overview("2026-12-01")
        self.assertEqual((ov["chunks"], ov["waiting"]), (3, 1))
        self.assertGreater(ov["coverage"][10], 0)
        self.assertEqual(ov["coverage"][9], 0)


class TestApi(Base):
    def test_everything_needs_a_session(self):
        for path in ("/api/status", "/api/day/2026-12-01", f"/api/chunks/{self.loud_id}"):
            code, body, _ = self.c.req("GET", path)
            self.assertEqual((code, body["error"]), (401, "auth"), path)

    def test_enrollment_needs_the_token_and_closes_after_first_passkey(self):
        code, body, _ = self.c.req("POST", "/api/auth/enroll/begin", {"token": "wrong"})
        self.assertEqual((code, body["error"]), (403, "bad_token"))
        self.enroll()
        other = Client(self.c.port)
        code, body, _ = other.req("POST", "/api/auth/enroll/begin", {"token": TOKEN})
        self.assertEqual((code, body["error"]), (401, "auth"))
        _, st, _ = other.req("GET", "/api/auth/state")
        self.assertFalse(st["enrollment_open"])

    def test_passkey_login_round_trip(self):
        a = self.enroll()
        self.c.req("POST", "/api/auth/logout", {})
        self.assertEqual(self.c.req("GET", "/api/status")[0], 401)
        _, opts, _ = self.c.req("POST", "/api/auth/login/begin", {})
        code, body, _ = self.c.req("POST", "/api/auth/login/finish", {"credential": a.get(opts)})
        self.assertEqual(code, 200, body)
        self.assertEqual(self.c.req("GET", "/api/status")[0], 200)

    def test_challenge_is_single_use(self):
        a = self.enroll()
        _, opts, _ = self.c.req("POST", "/api/auth/login/begin", {})
        cred = a.get(opts)
        self.assertEqual(self.c.req("POST", "/api/auth/login/finish", {"credential": cred})[0], 200)
        code, body, _ = Client(self.c.port).req("POST", "/api/auth/login/finish", {"credential": cred})
        self.assertEqual((code, body["error"]), (400, "challenge"))

    def test_totp_needs_confirmation_rejects_replay_and_locks(self):
        self.enroll()
        step = int(NOW // 30)
        code_now = totp_at(self.totp_secret, step)
        other = Client(self.c.port)
        self.assertEqual(other.req("POST", "/api/auth/totp/login", {"code": code_now})[1]["error"], "no_totp")
        self.assertEqual(self.c.req("POST", "/api/auth/totp/confirm", {"code": code_now})[0], 200)
        code, body, _ = other.req("POST", "/api/auth/totp/login", {"code": code_now})
        self.assertEqual((code, body["error"]), (401, "bad_code"))
        self.clock.t += 30
        good = totp_at(self.totp_secret, step + 1)
        self.assertEqual(other.req("POST", "/api/auth/totp/login", {"code": good})[0], 200)
        locked = Client(self.c.port)
        for _ in range(5):
            locked.req("POST", "/api/auth/totp/login", {"code": "000000"})
        self.clock.t += 30
        code, body, _ = locked.req("POST", "/api/auth/totp/login", {"code": totp_at(self.totp_secret, step + 2)})
        self.assertEqual((code, body["error"]), (429, "locked"))

    def test_mutations_need_the_csrf_header(self):
        self.enroll()
        code, body, _ = self.c.req("POST", "/api/transcribe-now", {}, {"X-Omi-CSRF": "0"})
        self.assertEqual((code, body["error"]), (403, "csrf"))
        code, body, _ = self.c.req("POST", "/api/transcribe-now", {}, {"Origin": "https://evil.example"})
        self.assertEqual((code, body["error"]), (403, "origin"))
        self.assertEqual(self.c.req("POST", "/api/transcribe-now", {})[0], 202)
        self.assertTrue((self.data / "control" / "transcribe-now").exists())

    def test_chunk_and_audio_range(self):
        self.enroll()
        code, ch, _ = self.c.req("GET", f"/api/chunks/{self.loud_id}")
        self.assertEqual(code, 200)
        self.assertEqual([t["text"] for t in ch["turns"]][1], "the boat leaves at seven")
        self.assertEqual(len(ch["envelope"]), 3)
        code, raw, r = self.c.req("GET", f"/api/chunks/{self.loud_id}/audio", headers={"Range": "bytes=10-19"})
        self.assertEqual((code, raw, r.getheader("Content-Range")), (206, LOUD[10:20], f"bytes 10-19/{len(LOUD)}"))
        code, raw, _ = self.c.req("GET", f"/api/chunks/{self.wait_id}/audio")
        self.assertEqual((code, raw), (200, LOUD))

    def test_chunk_bookmarks_pass_through_and_are_empty_without_the_key(self):
        self.enroll()
        taps = [-20.0, 0.9, 3.5]  # before the chunk, inside it, past its 3 s of audio
        marked = add_transcribed(self.data, local_ts(11, 0), 4, LOUD, [
            {"speaker": 0, "start": 0.2, "end": 1.5, "text": "remember the ferry time"}], bookmarks=taps)
        for cid, want in ((marked, taps), (self.loud_id, []), (self.wait_id, [])):
            code, ch, _ = self.c.req("GET", f"/api/chunks/{cid}")
            self.assertEqual((code, ch["bookmarks"]), (200, want), cid)

    def test_day_chunks_carry_their_bookmarks_and_an_empty_list_without_them(self):
        self.enroll()
        taps = [-20.0, 0.9, 3.5]  # before the chunk, inside it, past its 3 s of audio
        marked = add_transcribed(self.data, local_ts(11, 0), 4, LOUD, [
            {"speaker": 0, "start": 0.2, "end": 1.5, "text": "remember the ferry time"}], bookmarks=taps)
        code, day, _ = self.c.req("GET", "/api/day/2026-12-01")
        self.assertEqual(code, 200)
        self.assertEqual({c["id"]: c["bookmarks"] for c in day["chunks"]},
                         {marked: taps, self.loud_id: [], self.quiet_id: [], self.wait_id: []})

    def test_chunk_is_media_only_when_the_transcript_says_probable(self):
        self.enroll()
        turns = [{"speaker": 1, "start": 0.2, "end": 1.5, "text": "tonight on the late film"}]
        flagged = add_transcribed(self.data, local_ts(11, 0), 4, LOUD, turns, media={"probable": True})
        ruled_out = add_transcribed(self.data, local_ts(11, 1), 5, LOUD, turns, media={"probable": False})
        for cid, want in ((flagged, True), (ruled_out, False), (self.loud_id, False), (self.wait_id, False)):
            code, ch, _ = self.c.req("GET", f"/api/chunks/{cid}")
            self.assertEqual((code, ch["media"]), (200, want), cid)

    def test_day_chunks_are_media_only_when_the_transcript_says_probable(self):
        self.enroll()
        turns = [{"speaker": 1, "start": 0.2, "end": 1.5, "text": "tonight on the late film"}]
        flagged = add_transcribed(self.data, local_ts(11, 0), 4, LOUD, turns, media={"probable": True})
        ruled_out = add_transcribed(self.data, local_ts(11, 1), 5, LOUD, turns, media={"probable": False})
        code, day, _ = self.c.req("GET", "/api/day/2026-12-01")
        self.assertEqual(code, 200)
        self.assertEqual({c["id"]: c["media"] for c in day["chunks"]},
                         {flagged: True, ruled_out: False, self.loud_id: False, self.quiet_id: False,
                          self.wait_id: False})

    def test_days_follow_the_browser_zone_and_fall_back_to_the_server_zone(self):
        self.enroll()
        madrid = {"X-Omi-TZ": "Europe/Madrid"}
        self.assertEqual(self.c.req("GET", "/api/status", headers=madrid)[1]["tz"], "Europe/Madrid")
        _, dec1, _ = self.c.req("GET", "/api/day/2026-12-01", headers=madrid)
        _, dec2, _ = self.c.req("GET", "/api/day/2026-12-02", headers=madrid)
        self.assertEqual((dec1["tz"], dec1["start_ts"]),
                         ("Europe/Madrid", datetime(2026, 12, 1, tzinfo=ZoneInfo("Europe/Madrid")).timestamp()))
        self.assertGreater(dec1["hours"][16]["trace"][0], 0.8)  # 10:00 in New York
        self.assertEqual([c["id"] for c in dec2["chunks"]], [self.wait_id])  # 20:30 New York, 02:30 next day
        _, days, _ = self.c.req("GET", "/api/days?from=2026-12-01&to=2026-12-02", headers=madrid)
        self.assertEqual([(d["date"], d["chunks"]) for d in days["days"]], [("2026-12-02", 1), ("2026-12-01", 2)])
        # Browsers send ICU's names, which can be tzdata links (Argentina comes as America/Mendoza).
        _, linked, _ = self.c.req("GET", "/api/day/2026-12-01", headers={"X-Omi-TZ": "America/Mendoza"})
        self.assertEqual(linked["tz"], "America/Mendoza")
        for bad in ("../../etc/passwd", "/etc/localtime", "Mars/Olympus_Mons", "x" * 80):
            _, day, _ = self.c.req("GET", "/api/day/2026-12-01", headers={"X-Omi-TZ": bad})
            self.assertEqual((day["tz"], len(day["chunks"])), ("America/New_York", 3), bad)

    def test_search_is_accent_and_case_insensitive_and_offsets_hit_the_match(self):
        self.enroll()
        code, res, _ = self.c.req("GET", "/api/search?q=mazatlan%20AYER")
        self.assertEqual(code, 200)
        hit = res["results"][0]
        a, b = hit["match"]
        self.assertEqual(hit["snippet"][a:b], "Mazatlán ayer")
        self.assertEqual((hit["chunk_id"], hit["speaker"]), (self.loud_id, "Owner"))

    def test_search_pages_end_at_a_day_boundary_so_load_older_misses_nothing(self):
        same_day = add_transcribed(self.data, local_ts(11, 0), 8, LOUD, [
            {"speaker": 0, "start": 0.1, "end": 1.0, "text": "the boat again"}])
        nov30 = datetime(2026, 11, 30, 9, 0, tzinfo=TZ).timestamp()
        older = add_transcribed(self.data, nov30, 9, LOUD, [
            {"speaker": 0, "start": 0.1, "end": 1.0, "text": "a boat on monday"}])
        self.enroll()
        _, first, _ = self.c.req("GET", "/api/search?q=boat&limit=1&before=2026-12-02")
        self.assertEqual({r["chunk_id"] for r in first["results"]}, {self.loud_id, same_day})
        _, second, _ = self.c.req("GET", f"/api/search?q=boat&limit=1&before={first['next_before']}")
        self.assertEqual([r["chunk_id"] for r in second["results"]], [older])

    def test_search_terms_never_reach_the_log(self):
        self.enroll()
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        logging.getLogger("omi-dashboard").addHandler(handler)
        logging.getLogger("omi-dashboard").setLevel(logging.INFO)
        try:
            self.c.req("GET", "/api/search?q=secretword")
        finally:
            logging.getLogger("omi-dashboard").removeHandler(handler)
        self.assertIn("/api/search", buf.getvalue())
        self.assertNotIn("secretword", buf.getvalue())

    def test_delete_needs_confirmation_and_recent_auth_then_is_gone_everywhere(self):
        self.enroll()
        archive = self.data / "archive"
        archive.mkdir()
        day, cid = self.loud_id.split(".")
        (archive / f"{day}.json").write_text(json.dumps({"chunks": {cid: {"ogg": {"fileId": "4_z1"}}}}))
        path = f"/api/chunks/{self.loud_id}"
        self.assertEqual(self.c.req("DELETE", path)[1]["error"], "confirm")
        self.clock.t += 16 * 60
        code, body, _ = self.c.req("DELETE", path, headers={"X-Omi-Confirm": self.loud_id})
        self.assertEqual((code, body["error"]), (403, "reauth"))
        self.clock.t -= 16 * 60
        code, body, _ = self.c.req("DELETE", path, headers={"X-Omi-Confirm": self.loud_id})
        self.assertEqual((code, body["b2"]), (200, "queued"), body)
        self.assertFalse((self.data / "audio" / day / f"{cid}.ogg").exists())
        self.assertFalse((self.data / "transcripts" / day / f"{cid}.json").exists())
        tomb = json.loads((self.data / "deletions" / f"{cid}.json").read_text())
        self.assertTrue(tomb["archived"])
        self.assertEqual(self.c.req("GET", path)[0], 410)
        self.assertEqual(self.c.req("GET", f"{path}/audio")[0], 410)
        _, res, _ = self.c.req("GET", "/api/search?q=mazatlan")
        self.assertEqual(res["results"], [])
        ids = [c["id"] for c in self.c.req("GET", "/api/day/2026-12-01")[1]["chunks"]]
        self.assertNotIn(self.loud_id, ids)

    def test_waiting_chunk_delete_is_not_archived(self):
        self.enroll()
        code, body, _ = self.c.req("DELETE", f"/api/chunks/{self.wait_id}", headers={"X-Omi-Confirm": self.wait_id})
        self.assertEqual((code, body["b2"]), (200, "not_archived"))
        self.assertEqual(list((self.data / "inbox" / DEV).glob("*/*.json")), [])

    def test_status_without_prometheus_says_so(self):
        self.enroll()
        hb = self.data / "inbox" / ".heartbeat"
        hb.mkdir(parents=True)
        (hb / f"{DEV}.json").write_text(json.dumps({"device": DEV, "sent_at": NOW - 60, "capturing": True,
                                                    "journal_chunks": 1, "journal_bytes": 10, "battery": 63,
                                                    "received_at": NOW - 59}))
        code, st, _ = self.c.req("GET", "/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(st["sources"]["prometheus"], "unavailable")
        self.assertEqual(st["device"]["heartbeat"]["battery"], 63)
        self.assertEqual(st["pipeline"]["waiting_chunks"], 1)
        self.assertIsNone(st["pipeline"]["next_batch_at"])
        self.assertEqual(st["delay"]["sample"], 2)

    def test_other_hostnames_redirect_to_the_passkey_origin(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.c.port, timeout=10)
        conn.request("GET", "/day/2026-12-01?x=1", headers={"Host": "omi.example.home"})
        r = conn.getresponse()
        r.read()
        conn.close()
        self.assertEqual((r.status, r.getheader("Location")), (308, f"{ORIGIN}/day/2026-12-01"))

    def test_malformed_ids_and_days(self):
        self.enroll()
        self.assertEqual(self.c.req("GET", "/api/chunks/..%2f..%2fetc")[0], 404)
        self.assertEqual(self.c.req("GET", "/api/day/2026-13-45x")[1]["error"], "no_day")


if __name__ == "__main__":
    unittest.main()
