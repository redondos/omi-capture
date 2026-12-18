import dataclasses
import json
import socket
import tempfile
import threading
import time
import unittest
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import canary
import ingest
import wire
import worker

SILENCE_20MS = b"\xf8\xff\xfe"
ENCODER = "sha256:72040372494eafec299836bc1977cfc13c603cb486674ed59b0f4c03758d29da"


def emb(i):
    v = [0.0] * 256
    v[i] = 1.0
    return v


TRANSCRIPTION = {
    "text": "Good morning. Sure, tomatoes.",
    "segments": [
        {"start": 0.0, "end": 0.8, "text": "Good morning.",
         "words": [{"start": 0.0, "end": 0.32, "text": "Good"}, {"start": 0.32, "end": 0.8, "text": "morning."}]},
        {"start": 1.2, "end": 2.0, "text": "Sure, tomatoes.",
         "words": [{"start": 1.2, "end": 1.5, "text": "Sure,"}, {"start": 1.5, "end": 2.0, "text": "tomatoes."}]},
    ],
}
DIARIZATION = {
    "task": "diarize",
    "num_speakers": 2,
    "segments": [
        {"id": 0, "speaker": "SPEAKER_00", "label": "0", "start": 0.0, "end": 0.9},
        {"id": 1, "speaker": "SPEAKER_01", "label": "1", "start": 1.1, "end": 2.0},
    ],
    "speaker_profiles": {
        "version": 1,
        "encoder": {"identity": ENCODER, "dimension": 256},
        "speakers": [
            {"speaker": 0, "embedding": emb(0), "intervals": [{"start": 0.0, "end": 0.9}]},
            {"speaker": 1, "embedding": emb(1), "intervals": [{"start": 1.1, "end": 2.0}]},
        ],
    },
}


class FakeSpeech:
    def __init__(self):
        self.status = 200
        # Per-request overrides, consumed in order: an HTTP status, or "drop" for a
        # response cut off mid-body (the backend killed while answering).
        self.script = []
        self.requests = []
        self.diarization = DIARIZATION
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.path, body))
                status = outer.script.pop(0) if outer.script else outer.status
                if status == "drop":
                    self.send_response(200)
                    self.send_header("Content-Length", "1000")
                    self.end_headers()
                    self.wfile.write(b"{")
                    return
                if status != 200:
                    self.send_response(status)
                    self.end_headers()
                    return
                payload = {"/v1/audio/transcriptions": TRANSCRIPTION,
                           "/v1/audio/diarization": outer.diarization}[self.path]
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def put_chunk(inbox, device="iphone", session=None, start_ts=None, bookmarks=()):
    chunk = wire.Chunk(
        device_id=device,
        session_id=session or str(uuid.uuid4()),
        seq=0,
        start_ts=start_ts if start_ts is not None else time.time() - 60,
        source="live",
        packets=[SILENCE_20MS] * 100,
        bookmarks=tuple(bookmarks),
    )
    ingest.store(inbox, wire.decode(wire.encode(chunk)), 1234)
    return chunk


class MergeTest(unittest.TestCase):
    def test_word_takes_the_speaker_it_overlaps_most(self):
        turns = [(0.0, 1.0, 0), (0.9, 2.0, 1)]
        self.assertEqual(worker.speaker_for(0.2, 0.95, turns), 0)
        self.assertEqual(worker.speaker_for(0.95, 1.5, turns), 1)

    def test_word_in_a_gap_takes_the_nearest_turn(self):
        turns = [(0.0, 1.0, 0), (3.0, 4.0, 1)]
        self.assertEqual(worker.speaker_for(1.1, 1.2, turns), 0)
        self.assertEqual(worker.speaker_for(2.8, 2.9, turns), 1)
        self.assertIsNone(worker.speaker_for(0.0, 1.0, []))

    def test_turns_group_consecutive_words_of_one_speaker(self):
        words = worker.words_of(TRANSCRIPTION)
        turns = worker.build_turns(words, worker.diar_turns(DIARIZATION))
        self.assertEqual([(t["speaker"], t["text"]) for t in turns], [(0, "Good morning."), (1, "Sure, tomatoes.")])


class SpeakerNameTest(unittest.TestCase):
    def registry(self, encoder=ENCODER):
        return {"encoder": encoder, "speakers": [{"name": "Owner", "embeddings": [emb(1)]}]}

    def test_enrolled_voice_is_named_and_others_numbered(self):
        names = worker.name_speakers(DIARIZATION, self.registry(), 0.5)
        self.assertEqual(names[1][0], "Owner")
        self.assertEqual(names[0][0], "Speaker 1")

    def test_below_threshold_stays_anonymous(self):
        names = worker.name_speakers(DIARIZATION, self.registry(), 1.01)
        self.assertEqual({n for n, _ in names.values()}, {"Speaker 1", "Speaker 2"})

    def test_other_encoder_never_matches(self):
        names = worker.name_speakers(DIARIZATION, self.registry("sha256:other"), 0.5)
        self.assertNotIn("Owner", {n for n, _ in names.values()})

    def test_one_name_goes_to_one_speaker_only(self):
        diar = json.loads(json.dumps(DIARIZATION))
        diar["speaker_profiles"]["speakers"][0]["embedding"] = [0.1] + [0.0] * 255
        diar["speaker_profiles"]["speakers"][1]["embedding"] = [1.0] + [0.0] * 255
        reg = {"speakers": [{"name": "Owner", "embeddings": [emb(0)]}]}
        names = worker.name_speakers(diar, reg, 0.5)
        self.assertEqual(sorted(n for n, _ in names.values()), ["Owner", "Speaker 1"])

    def test_no_registry_names_everyone_by_number(self):
        names = worker.name_speakers(DIARIZATION, None, 0.5)
        self.assertEqual(names, {0: ("Speaker 1", None), 1: ("Speaker 2", None)})


class RenderMdNote(unittest.TestCase):
    DOC = {"start_ts": 1796400000, "device": "iphone", "audio_seconds": 60, "speakers": [],
           "turns": [], "model": {"label": "m"}}

    def footer(self, *note):
        return worker.render_md(self.DOC, ZoneInfo("UTC"), *note).splitlines()[-1]

    def test_footer_without_note(self):
        self.assertEqual(self.footer(), "_Machine transcript (m)._")

    def test_footer_with_note(self):
        self.assertEqual(self.footer("Spanish may appear as English"),
                         "_Machine transcript (m); Spanish may appear as English._")


class WorkerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.inbox = self.data / "inbox"
        self.speech = FakeSpeech()
        self.settings = worker.Settings(
            data=self.data,
            speech_url=self.speech.url,
            model="stt",
            model_label="parakeet-tdt-0.6b-v3 test",
            batch_interval=1800,
            scan_interval=30,
            pause=0,
            threshold=0.5,
            tz=ZoneInfo("America/New_York"),
        )
        self.metrics = worker.Metrics()
        self.worker = worker.Worker(self.settings, self.metrics, worker.SpeechClient(self.settings, self.metrics))

    def tearDown(self):
        self.speech.close()
        self.tmp.cleanup()

    def files(self, sub=""):
        root = self.data / sub if sub else self.data
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


class WorkerTest(WorkerCase):

    def test_batch_files_audio_transcript_and_manifest_and_empties_inbox(self):
        reg = self.data / "speakers" / "registry.json"
        reg.parent.mkdir()
        reg.write_text(json.dumps({"encoder": ENCODER, "speakers": [{"name": "Owner", "embeddings": [emb(0)]}]}))
        chunk = put_chunk(self.inbox)
        audio_in = next(self.inbox.rglob("*.ogg")).read_bytes()

        self.worker.run_once(now=time.time())

        self.assertEqual(list(self.inbox.rglob("*.*")), [])
        day = time.strftime("%Y-%m-%d", time.gmtime(chunk.start_ts))
        [ogg] = (self.data / "audio" / day).glob("iphone_*.ogg")
        self.assertEqual(ogg.read_bytes(), audio_in)
        doc = json.loads((self.data / "transcripts" / day / f"{ogg.stem}.json").read_text())
        self.assertEqual(doc["model"]["label"], "parakeet-tdt-0.6b-v3 test")
        self.assertEqual(doc["model"]["speaker_encoder"], ENCODER)
        self.assertEqual([s["name"] for s in doc["speakers"]], ["Owner", "Speaker 1"])
        self.assertNotIn("embedding", json.dumps(doc))
        md = (self.data / "transcripts" / day / f"{ogg.stem}.md").read_text()
        self.assertIn("**Owner** [", md)
        self.assertIn("**Speaker 1** [", md)
        manifest = json.loads((self.data / "transcripts" / day / "_manifest.json").read_text())
        self.assertEqual(manifest["chunks"][ogg.stem]["ogg_sha256"], doc["ogg_sha256"])
        self.assertEqual(self.metrics.chunks["transcribed"], 1)
        paths = [p for p, _ in self.speech.requests]
        self.assertEqual(paths, ["/v1/audio/transcriptions", "/v1/audio/diarization"])
        self.assertNotIn(b'name="include_text"', self.speech.requests[1][1])

    def tombstone(self, chunk):
        sidecar = next(self.inbox.rglob("*.json"))
        cid = f"{sidecar.parts[-3]}_{sidecar.stem}"
        day = sidecar.parts[-2]
        d = self.data / "deletions"
        d.mkdir(exist_ok=True)
        (d / f"{cid}.json").write_text(json.dumps({"chunk_id": cid, "date": day}))
        return cid, day

    def test_deleted_inbox_chunk_is_purged_and_never_sent_for_transcription(self):
        chunk = put_chunk(self.inbox)
        self.tombstone(chunk)

        self.worker.run_once(now=time.time())

        self.assertEqual(list(self.inbox.rglob("*.*")), [])
        self.assertEqual(self.speech.requests, [])
        self.assertFalse((self.data / "audio").exists())
        self.assertEqual(self.metrics.chunks["deleted"], 1)

    def test_chunk_deleted_while_being_transcribed_is_not_filed(self):
        chunk = put_chunk(self.inbox)
        original = self.worker.speech.diarize

        def delete_then_diarize(audio):
            self.tombstone(chunk)
            return original(audio)

        self.worker.speech.diarize = delete_then_diarize
        self.worker.run_once(now=time.time())

        self.assertEqual(list(self.inbox.rglob("*.*")), [])
        self.assertEqual(list(self.data.glob("transcripts/*/*.json")), [])
        self.assertEqual(list(self.data.glob("audio/*/*.ogg")), [])
        self.assertEqual((self.metrics.chunks["transcribed"], self.metrics.chunks["deleted"]), (0, 1))

    def test_batch_drops_deleted_chunks_from_the_manifest(self):
        put_chunk(self.inbox)
        self.worker.run_once(now=time.time())
        day = next((self.data / "transcripts").iterdir()).name
        manifest = self.data / "transcripts" / day / "_manifest.json"
        [cid] = json.loads(manifest.read_text())["chunks"]
        (self.data / "deletions").mkdir()
        tomb = self.data / "deletions" / f"{cid}.json"
        tomb.write_text(json.dumps({"chunk_id": cid, "date": day}))

        self.worker.run_once(now=time.time() + 3600)

        self.assertEqual(json.loads(manifest.read_text())["chunks"], {})

    def test_transcribe_now_runs_a_batch_early_and_clears_the_trigger(self):
        self.worker.last_batch = time.time()
        put_chunk(self.inbox)
        trigger = self.data / "control" / "transcribe-now"
        trigger.parent.mkdir()
        trigger.write_text("{}")

        self.worker.run_once(now=time.time())

        self.assertEqual(list(self.inbox.rglob("*.json")), [])
        self.assertEqual(self.metrics.chunks["transcribed"], 1)
        self.assertFalse(trigger.exists())

    def test_between_batches_only_canary_chunks_are_taken(self):
        self.worker.last_batch = time.time()
        put_chunk(self.inbox, device="iphone")
        c = put_chunk(self.inbox, device="canary")

        self.worker.run_once(now=time.time())

        self.assertTrue(canary.transcript_path(self.data / "canary", c.session_id, c.start_ts).exists())
        self.assertEqual(len(list((self.inbox / "iphone").rglob("*.json"))), 1)
        self.assertFalse((self.data / "transcripts").exists())
        self.assertEqual(self.metrics.pending_chunks, 1)

    def test_canary_transcript_passes_the_canary_check(self):
        c = put_chunk(self.inbox, device="canary")
        self.worker.run_once(now=time.time())
        doc = json.loads(canary.transcript_path(self.data / "canary", c.session_id, c.start_ts).read_text())
        self.assertEqual(canary.check(doc), ["missing words: garden, weekend, kitchen"])

    def test_speech_outage_leaves_chunk_and_backs_off(self):
        self.speech.status = 503
        put_chunk(self.inbox)
        now = time.time()

        self.worker.run_once(now=now)

        self.assertEqual(len(list(self.inbox.rglob("*.ogg"))), 1)
        self.assertEqual(self.metrics.chunks["speech_error"], 1)
        self.assertGreater(self.worker.retry_after, now)
        self.worker.run_once(now=now + 1)
        self.assertEqual(len(self.speech.requests), 1)

    def test_rejected_chunk_is_quarantined_after_three_tries_never_deleted(self):
        self.speech.status = 400
        put_chunk(self.inbox)
        for i in range(3):
            self.worker.last_batch = 0
            self.worker.run_once(now=time.time() + i)
        self.assertEqual(list(self.inbox.rglob("*.*")), [])
        self.assertEqual(len(list((self.data / "failed").rglob("*.ogg"))), 1)
        self.assertEqual(len(list((self.data / "failed").rglob("*.json"))), 1)
        self.assertEqual((self.metrics.chunks["failed"], self.metrics.chunks["quarantined"]), (2, 1))

    def test_audio_not_matching_its_sidecar_is_never_sent(self):
        put_chunk(self.inbox)
        ogg = next(self.inbox.rglob("*.ogg"))
        ogg.write_bytes(ogg.read_bytes() + b"x")
        self.worker.run_once(now=time.time())
        self.assertEqual(self.speech.requests, [])
        self.assertEqual(self.metrics.chunks["failed"], 1)

    def test_rerun_after_a_crash_before_inbox_cleanup_is_safe(self):
        put_chunk(self.inbox)
        sidecar = next(self.inbox.rglob("*.json"))
        backup = {p: p.read_bytes() for p in sidecar.parent.iterdir()}
        self.worker.run_once(now=time.time())
        for p, b in backup.items():
            p.write_bytes(b)
        self.worker.last_batch = 0
        self.worker.run_once(now=time.time())
        self.assertEqual(self.metrics.chunks["transcribed"], 2)
        self.assertEqual(list(self.inbox.rglob("*.*")), [])

    def test_bookmarks_become_offsets_and_lines_between_turns(self):
        start = float(int(time.time()) - 600)
        # Turns start at 0.0 and 1.2 s; -30 s is a tap made while the microphone slept.
        marks = [start + 1.9, start - 30, start + 0.6]
        chunk = put_chunk(self.inbox, start_ts=start, bookmarks=marks)
        self.worker.run_once(now=time.time())
        [path] = self.data.glob("transcripts/*/iphone_*.json")
        self.assertEqual(json.loads(path.read_text())["bookmarks"], [-30.0, 0.6, 1.9])

        def hms(offset):
            at = datetime.fromtimestamp(chunk.start_ts + offset, tz=UTC)
            return f"{at.astimezone(self.settings.tz):%H:%M:%S}"

        md = path.with_suffix(".md").read_text()
        self.assertEqual([line for line in md.splitlines() if line.startswith("**")], [
            f"**Bookmark** [{hms(-30)}]",
            f"**Speaker 1** [{hms(0)}]: Good morning.",
            f"**Bookmark** [{hms(0.6)}]",
            f"**Speaker 2** [{hms(1.2)}]: Sure, tomatoes.",
            f"**Bookmark** [{hms(1.9)}]",
        ])

    def test_chunk_without_bookmarks_has_no_bookmarks_key(self):
        put_chunk(self.inbox)
        self.assertNotIn("bookmarks", json.loads(next(self.inbox.rglob("*.json")).read_text()))
        self.worker.run_once(now=time.time())
        [path] = self.data.glob("transcripts/*/iphone_*.json")
        self.assertNotIn("bookmarks", json.loads(path.read_text()))
        self.assertNotIn("**Bookmark**", path.with_suffix(".md").read_text())

    def test_metrics_render_counts_only(self):
        put_chunk(self.inbox)
        self.worker.run_once(now=time.time())
        text = self.metrics.render()
        self.assertIn('omi_worker_chunks_total{result="transcribed"} 1', text)
        self.assertIn("omi_worker_pending_chunks 0", text)
        self.assertNotIn("morning", text)


# The same audio diarized again with the speakers numbered the other way round.
SWAPPED = {
    "segments": [
        {"speaker": "SPEAKER_01", "label": "1", "start": 0.0, "end": 0.9},
        {"speaker": "SPEAKER_00", "label": "0", "start": 1.1, "end": 2.0},
    ],
    "speaker_profiles": {
        "encoder": {"identity": ENCODER},
        "speakers": [
            {"speaker": 1, "embedding": emb(0)},
            {"speaker": 0, "embedding": emb(1)},
        ],
    },
}


class MediaTest(WorkerCase):
    """Probably media: only unknown voices, no pause over 2 s, back to back for 10 min."""

    BASE = float(int(time.time()) // 86400 * 86400 - 3 * 3600)

    def file_doc(self, start, seconds=60.0, device="iphone", matched=False, pause_at=None,
                 enrolled=True):
        words, t = [], 0.0
        while t < seconds:
            if pause_at is not None and abs(t - pause_at) < 0.5:
                t += 3.0
            words.append({"start": t, "end": min(t + 0.9, seconds), "text": "la", "speaker": 0})
            t += 1.0
        day = time.strftime("%Y-%m-%d", time.gmtime(start))
        cid = f"{device}_{int(start * 10)}"
        doc = {"version": 1, "id": cid, "device": device, "date": day, "start_ts": start,
               "audio_seconds": seconds, "ogg_sha256": "0" * 64,
               "model": {"label": "test", "enrolled": enrolled,
                         "registry": "r1" if enrolled else "none"},
               "speakers": [{"index": 0, "name": "Owner" if matched else "Speaker 1",
                             "matched": matched}],
               "turns": [{"speaker": 0, "start": 0.0, "end": seconds, "text": "la"}],
               "words": words}
        self.worker.write_transcript(self.data / "transcripts" / day, cid, doc)
        return self.data / "transcripts" / day / f"{cid}.json"

    def run_of(self, n, device="iphone", start=None, **kw):
        start = self.BASE if start is None else start
        return [self.file_doc(start + 60.0 * i, device=device, **kw) for i in range(n)]

    def middle(self, device, **kw):
        """Ten minutes whose sixth chunk is made with **kw."""
        return (self.run_of(5, device=device)
                + [self.file_doc(self.BASE + 300, device=device, **kw)]
                + self.run_of(4, device=device, start=self.BASE + 360))

    def update(self, path, device="iphone"):
        self.worker.update_media(path.parent, device)

    def media(self, paths):
        return [json.loads(p.read_text()).get("media") == {"probable": True} for p in paths]

    def test_ten_minutes_of_unknown_voices_without_a_pause_is_marked_everywhere(self):
        paths = self.run_of(10)
        self.update(paths[-1])
        self.assertEqual(self.media(paths), [True] * 10)
        self.assertIn("> **Probably media**", paths[0].with_suffix(".md").read_text())
        manifest = json.loads((paths[0].parent / "_manifest.json").read_text())
        self.assertTrue(all(e["media"] for e in manifest["chunks"].values()))
        self.assertEqual(self.metrics.media["marked"], 10)
        self.update(paths[-1])
        self.assertEqual(self.metrics.media["marked"], 10, "an unchanged run is not rewritten")

    def test_short_run_known_voice_pause_gap_or_nobody_enrolled_is_not_media(self):
        cases = {
            "nine": lambda d: self.run_of(9, device=d),
            "known": lambda d: self.middle(d, matched=True),
            "pause": lambda d: self.middle(d, pause_at=30),
            "gap": lambda d: self.run_of(5, device=d)
            + self.run_of(5, device=d, start=self.BASE + 305),
            "unenrolled": lambda d: self.run_of(10, device=d, enrolled=False),
        }
        for device, make in cases.items():
            with self.subTest(device):
                paths = make(device)
                self.update(paths[-1], device)
                self.assertEqual(self.media(paths), [False] * len(paths))
                self.assertNotIn("Probably media", paths[0].with_suffix(".md").read_text())

    def test_late_chunk_joining_two_halves_marks_the_whole_run(self):
        left = self.run_of(5)
        right = self.run_of(5, start=self.BASE + 360)
        self.update(left[0])
        self.assertEqual(self.media(left + right), [False] * 10)
        late = self.file_doc(self.BASE + 300)
        self.update(late)
        self.assertEqual(self.media(left + [late] + right), [True] * 11)

    def test_run_across_utc_midnight_is_marked_on_both_days(self):
        paths = self.run_of(10, start=self.BASE + 3 * 3600 - 300)
        self.assertEqual(len({p.parent for p in paths}), 2)
        self.update(paths[-1])
        self.assertEqual(self.media(paths), [True] * 10)

    def test_known_voice_found_later_unmarks_the_run(self):
        paths = self.run_of(10)
        self.update(paths[0])
        doc = json.loads(paths[4].read_text())
        doc["speakers"][0].update(name="Owner", matched=True)
        self.worker.write_transcript(paths[4].parent, paths[4].stem, doc)
        self.update(paths[4])
        self.assertEqual(self.media(paths), [False] * 10)
        self.assertEqual(self.metrics.media["unmarked"], 10)

    def test_manifest_entries_from_before_the_rule_are_filled_in(self):
        paths = self.run_of(10)
        mpath = paths[0].parent / "_manifest.json"
        manifest = json.loads(mpath.read_text())
        for e in manifest["chunks"].values():
            for k in ("device", "start_ts", "media_candidate", "media"):
                del e[k]
        mpath.write_text(json.dumps(manifest))
        self.update(paths[0])
        self.assertEqual(self.media(paths), [True] * 10)

    def test_new_chunk_completing_ten_minutes_marks_the_run_when_filed(self):
        reg = self.data / "speakers" / "registry.json"
        reg.parent.mkdir()
        owner = {"name": "Owner", "embeddings": [emb(9)]}
        reg.write_text(json.dumps({"encoder": ENCODER, "speakers": [owner]}))
        # 9 x 66.5 s = 598.5 s; the 2 s test chunk takes the run past 600 s.
        paths = [self.file_doc(self.BASE + 66.5 * i, seconds=66.5) for i in range(9)]
        self.update(paths[0])
        self.assertEqual(self.media(paths), [False] * 9)
        put_chunk(self.inbox, start_ts=self.BASE + 66.5 * 9)
        self.worker.run_once(now=time.time())
        [new] = [p for p in self.data.glob("transcripts/*/iphone_*.json") if p not in paths]
        self.assertEqual(self.media(paths + [new]), [True] * 10)


class RenameTest(unittest.TestCase):
    WORDS = [{"speaker": 0, "start": 0.0, "end": 0.32}, {"speaker": 0, "start": 0.32, "end": 0.8},
             {"speaker": 1, "start": 1.2, "end": 1.5}, {"speaker": 1, "start": 1.5, "end": 2.0}]
    OLD = [{"index": 0, "name": "Speaker 1", "matched": False}, {"index": 1, "name": "Speaker 2", "matched": False}]

    def test_old_speakers_map_by_time_not_by_number(self):
        self.assertEqual({k: v[0] for k, v in worker.match_old_speakers(self.WORDS, SWAPPED).items()}, {0: 1, 1: 0})

    def test_rename_names_the_old_speaker_whose_voice_matches(self):
        reg = {"encoder": ENCODER, "speakers": [{"name": "Angelo", "embeddings": [emb(1)]}]}
        new = worker.rename(self.OLD, self.WORDS, SWAPPED, reg, 0.5)
        self.assertEqual([(s["index"], s["name"], s["matched"]) for s in new],
                         [(0, "Speaker 1", False), (1, "Angelo", True)])

    def test_names_that_would_break_the_markdown_are_refused(self):
        self.assertEqual(worker.clean_name("  Angelo  Olivera "), "Angelo Olivera")
        self.assertEqual(worker.clean_name("**Ang*elo**"), "Angelo")
        for bad in ("", "Speaker 2", "unknown", "x" * 41, "***"):
            with self.assertRaises(worker.BadChunk):
                worker.clean_name(bad)


class VoiceTest(WorkerCase):
    """Enrollment requests from the dashboard, and relabeling older transcripts."""

    def transcribe(self, n=1):
        for i in range(n):
            put_chunk(self.inbox, start_ts=time.time() - 600 + i)
        self.worker.last_batch = 0
        self.worker.run_once(now=time.time())
        self.worker.last_batch = time.time() + 10**6
        return sorted(p for p in self.data.glob("transcripts/*/*.json") if not p.name.startswith("_"))

    def request(self, **body):
        d = self.data / "control" / "voice"
        d.mkdir(parents=True, exist_ok=True)
        rid = uuid.uuid4().hex
        (d / f"{rid}.json").write_text(json.dumps(body))
        return rid

    def result(self, rid):
        return json.loads((self.data / "control" / "voice-results" / f"{rid}.json").read_text())

    def registry(self):
        return json.loads((self.data / "speakers" / "registry.json").read_text())

    def names(self, path):
        return [s["name"] for s in json.loads(path.read_text())["speakers"]]

    def enroll(self, path, speaker=1, name="Angelo"):
        return self.request(op="enroll", date=path.parent.name, chunk=path.stem, speaker=speaker, name=name)

    def test_enroll_stores_the_picked_voice_and_renames_that_recording_at_once(self):
        [path] = self.transcribe()
        self.assertEqual(self.names(path), ["Speaker 1", "Speaker 2"])
        self.speech.diarization = SWAPPED
        self.speech.requests.clear()
        rid = self.enroll(path)

        self.worker.run_once(now=time.time())

        self.assertEqual(self.result(rid)["status"], "ok")
        self.assertEqual([p for p, _ in self.speech.requests], ["/v1/audio/diarization"])
        [entry] = self.registry()["speakers"]
        self.assertEqual((entry["name"], entry["embeddings"]), ("Angelo", [emb(1)]))
        self.assertEqual(entry["sources"][0]["chunk"], path.stem)
        self.assertEqual(self.names(path), ["Speaker 1", "Angelo"])
        self.assertIn("**Angelo** [", path.with_suffix(".md").read_text())
        manifest = json.loads((path.parent / "_manifest.json").read_text())
        self.assertEqual(manifest["chunks"][path.stem]["transcript_sha256"], worker._sha256(path.read_bytes()))
        self.assertFalse(list((self.data / "control" / "voice").glob("*.json")))

    def test_correcting_a_recognized_speaker_drops_the_prints_that_named_it(self):
        reg = self.data / "speakers" / "registry.json"
        reg.parent.mkdir()
        # One print of Marta is really the other voice (emb 1); the other is hers.
        reg.write_text(json.dumps({"encoder": ENCODER, "speakers": [{"name": "Marta", "embeddings": [emb(1), emb(5)]}]}))
        [path] = self.transcribe()
        self.assertEqual(self.names(path), ["Speaker 1", "Marta"])

        rid = self.request(op="enroll", date=path.parent.name, chunk=path.stem, speaker=1, name="Angelo", **{"not": "marta"})
        self.worker.run_once(now=time.time())

        res = self.result(rid)
        self.assertEqual((res["status"], res["not"], res["dropped"], res["not_prints"]), ("ok", "Marta", 1, 1))
        self.assertEqual({s["name"]: s["embeddings"] for s in self.registry()["speakers"]},
                         {"Marta": [emb(5)], "Angelo": [emb(1)]})
        self.assertEqual(self.names(path), ["Speaker 1", "Angelo"])

    def test_a_correction_that_no_longer_fits_the_transcript_is_refused(self):
        [path] = self.transcribe()
        self.speech.requests.clear()
        ref = {"op": "enroll", "date": path.parent.name, "chunk": path.stem, "speaker": 1}
        rids = [self.request(**ref, name="Angelo", **{"not": "Marta"}),
                self.request(**ref, name="Marta", **{"not": "marta"})]
        self.worker.run_once(now=time.time())
        self.assertEqual([self.result(r)["status"] for r in rids], ["error", "error"])
        self.assertEqual(self.speech.requests, [])
        self.assertFalse((self.data / "speakers" / "registry.json").exists())

    def test_relabel_keeps_the_bookmarks(self):
        start = time.time() - 600
        put_chunk(self.inbox, start_ts=start, bookmarks=[start + 0.6])
        self.worker.run_once(now=time.time())
        [path] = self.data.glob("transcripts/*/iphone_*.json")
        self.speech.diarization = SWAPPED
        self.enroll(path)
        self.worker.run_once(now=time.time())
        self.assertEqual(self.names(path), ["Speaker 1", "Angelo"])
        self.assertEqual(json.loads(path.read_text())["bookmarks"], [0.6])
        md = path.with_suffix(".md").read_text()
        self.assertLess(md.index("**Bookmark** ["), md.index("**Angelo** ["))

    def test_enrolling_the_same_speaker_twice_keeps_one_print(self):
        [path] = self.transcribe()
        self.enroll(path)
        self.worker.run_once(now=time.time())
        rid = self.enroll(path, name="angelo")
        self.worker.run_once(now=time.time())
        self.assertEqual(self.result(rid)["prints"], 1)
        self.assertEqual(len(self.registry()["speakers"][0]["embeddings"]), 1)

    def test_bad_requests_are_answered_with_an_error_and_never_reach_speech(self):
        [path] = self.transcribe()
        # A real transcript + audio planted outside transcripts/: only the id check stops it.
        (self.data / "evil.json").write_bytes(path.read_bytes())
        (self.data / "evil.ogg").write_bytes(next(self.data.glob("audio/*/*.ogg")).read_bytes())
        self.speech.requests.clear()
        rids = [
            self.request(op="enroll", date=path.parent.name, chunk="../../evil", speaker=1, name="A"),
            self.enroll(path, name="Speaker 2"),
            self.enroll(path, speaker=7),
            self.request(op="rename-everyone"),
            self.request(op="remove", name="Nobody"),
        ]
        self.worker.run_once(now=time.time())
        self.assertEqual([self.result(r)["status"] for r in rids], ["error"] * 5)
        self.assertEqual(self.speech.requests, [])
        self.assertFalse((self.data / "speakers" / "registry.json").exists())
        self.assertEqual(self.metrics.voice["rejected"], 5)

    def test_a_voice_the_new_diarization_barely_covers_is_refused(self):
        [path] = self.transcribe()
        self.speech.diarization = {
            "segments": [{"label": "0", "start": 0.0, "end": 1.15}, {"label": "1", "start": 1.15, "end": 1.3}],
            "speaker_profiles": {"encoder": {"identity": ENCODER},
                                 "speakers": [{"speaker": 0, "embedding": emb(0)},
                                              {"speaker": 1, "embedding": emb(1)}]},
        }
        rid = self.enroll(path)
        self.worker.run_once(now=time.time())
        self.assertEqual(self.result(rid)["status"], "error")
        self.assertFalse((self.data / "speakers" / "registry.json").exists())

    def test_a_voice_that_pauses_mid_turn_is_found_again(self):
        [path] = self.transcribe()
        doc = json.loads(path.read_text())
        # Speaker 2 says two words 3.5 s apart: 0.6 s of speech in a 4.1 s turn.
        doc["words"][3].update(start=5.0, end=5.3)
        doc["turns"][1]["end"] = 5.3
        path.write_text(json.dumps(doc))
        self.speech.diarization = {
            "segments": [{"label": "0", "start": 0.0, "end": 0.9}, {"label": "1", "start": 1.1, "end": 1.6},
                         {"label": "1", "start": 4.9, "end": 5.4}],
            "speaker_profiles": DIARIZATION["speaker_profiles"],
        }
        rid = self.enroll(path)
        self.worker.run_once(now=time.time())
        self.assertEqual(self.result(rid)["status"], "ok")
        self.assertEqual(self.names(path), ["Speaker 1", "Angelo"])

    def test_recording_deleted_during_relabel_is_not_rewritten(self):
        first, second = self.transcribe(2)
        before = second.read_bytes()
        reg_path = self.data / "speakers" / "registry.json"
        reg_path.parent.mkdir()
        reg_path.write_text(json.dumps({"encoder": ENCODER, "speakers": [{"name": "Angelo", "embeddings": [emb(1)]}]}))
        original = self.worker.speech.diarize

        def delete_then_diarize(audio):
            (self.data / "deletions").mkdir(exist_ok=True)
            (self.data / "deletions" / f"{second.stem}.json").write_text("{}")
            return original(audio)

        self.worker.speech.diarize = delete_then_diarize
        result = self.worker.relabel_doc(second, worker.load_registry(reg_path), "r1", True)
        self.assertEqual(result, "skipped")
        self.assertEqual(second.read_bytes(), before)

    def test_deleted_recording_cannot_be_enrolled(self):
        [path] = self.transcribe()
        (self.data / "deletions").mkdir()
        (self.data / "deletions" / f"{path.stem}.json").write_text("{}")
        rid = self.enroll(path)
        self.worker.run_once(now=time.time())
        self.assertEqual(self.result(rid)["status"], "error")

    def test_speech_outage_keeps_the_request_for_later(self):
        [path] = self.transcribe()
        self.speech.status = 503
        self.enroll(path)
        self.worker.run_once(now=time.time())
        self.assertEqual(len(list((self.data / "control" / "voice").glob("*.json"))), 1)
        self.assertFalse((self.data / "control" / "voice-results").exists())

    def test_older_recordings_are_relabeled_when_idle_then_left_alone(self):
        first, second = self.transcribe(2)
        self.enroll(first)
        self.worker.run_once(now=time.time())
        self.assertEqual(self.names(first), ["Speaker 1", "Angelo"])

        self.worker.run_once(now=time.time())

        self.assertEqual(self.names(second), ["Speaker 1", "Angelo"])
        state = json.loads((self.data / "speakers" / "relabel.json").read_text())
        self.assertEqual((state["total"], state["changed"], state.get("done")), (2, 1, True))
        self.speech.requests.clear()
        self.worker.run_once(now=time.time())
        self.assertEqual(self.speech.requests, [])

    def test_new_recordings_carry_the_registry_version_and_need_no_relabel(self):
        [first] = self.transcribe()
        self.enroll(first)
        self.worker.run_once(now=time.time())
        self.worker.run_once(now=time.time())
        put_chunk(self.inbox)
        self.worker.last_batch = 0
        self.worker.run_once(now=time.time())
        newest = max(self.data.glob("transcripts/*/iphone_*.json"), key=lambda p: p.stat().st_mtime)
        doc = json.loads(newest.read_text())
        self.assertEqual(doc["model"]["registry"], worker.registry_id(self.data / "speakers" / "registry.json"))
        self.speech.requests.clear()
        self.worker.run_once(now=time.time())
        self.assertEqual(self.speech.requests, [])

    def test_relabel_waits_while_real_chunks_are_queued(self):
        first, second = self.transcribe(2)
        put_chunk(self.inbox)
        self.enroll(first)
        self.speech.requests.clear()
        self.worker.run_once(now=time.time())
        self.assertEqual([p for p, _ in self.speech.requests], ["/v1/audio/diarization"])
        self.assertEqual(self.names(first), ["Speaker 1", "Angelo"])
        self.assertEqual(self.names(second), ["Speaker 1", "Speaker 2"])

    def test_removing_the_voice_turns_names_back_into_numbers(self):
        first, second = self.transcribe(2)
        self.enroll(first)
        self.worker.run_once(now=time.time())
        self.worker.run_once(now=time.time())
        rid = self.request(op="remove", name="ANGELO")
        self.worker.run_once(now=time.time())
        self.worker.run_once(now=time.time())
        self.assertEqual(self.result(rid)["status"], "ok")
        self.assertEqual(self.registry()["speakers"], [])
        self.assertEqual((self.names(first), self.names(second)), (["Speaker 1", "Speaker 2"],) * 2)

    def paced(self, batch):
        """A worker whose speech client reads self.t, so rests need no real sleep."""
        self.t = time.time()
        s = dataclasses.replace(self.settings, relabel_batch=batch, relabel_rest=420)
        self.worker = worker.Worker(s, self.metrics, worker.SpeechClient(s, self.metrics, clock=lambda: self.t))
        self.worker.last_batch = self.t + 10**6

    def scan(self, at):
        self.t = at
        self.speech.requests.clear()
        self.worker.run_once(now=at)
        return [p for p, _ in self.speech.requests]

    def relabel_state(self):
        return json.loads((self.data / "speakers" / "relabel.json").read_text())

    def test_backfill_rests_after_a_batch_while_live_work_goes_on(self):
        docs = self.transcribe(5)
        self.paced(batch=2)
        t0 = self.t
        self.enroll(docs[0])

        self.assertEqual(self.scan(t0), ["/v1/audio/diarization"] * 3)  # enrollment, then a batch of 2
        self.assertEqual(self.relabel_state()["batch_calls"], 2)
        self.assertEqual((self.metrics.relabel_resting, self.metrics.relabel_remaining), (1, 3))
        self.assertIn("omi_worker_relabel_resting 1", self.metrics.render())

        self.assertEqual(self.scan(t0 + 419), [])

        transcribed = self.metrics.chunks["transcribed"]
        put_chunk(self.inbox)
        self.worker.last_batch = 0
        rid = self.enroll(docs[0], speaker=0, name="Bea")
        self.assertEqual(self.scan(t0 + 419), ["/v1/audio/diarization", "/v1/audio/transcriptions",
                                               "/v1/audio/diarization"])
        self.assertEqual(self.result(rid)["status"], "ok")
        self.assertEqual(self.metrics.chunks["transcribed"], transcribed + 1)
        self.assertEqual(self.relabel_state()["batch_calls"], 2)  # the registry changed, the batch did not
        self.worker.last_batch = self.t + 10**6

        self.assertEqual(self.scan(t0 + 419 + 419), [])  # the rest counts from the live calls
        self.assertEqual(self.scan(t0 + 419 + 420), ["/v1/audio/diarization"] * 2)
        self.assertEqual(self.relabel_state()["batch_calls"], 2)
        self.assertEqual(self.scan(t0 + 419 + 420 + 420), ["/v1/audio/diarization"] * 2)
        self.assertEqual(self.scan(t0 + 419 + 420 + 840), [])
        self.assertTrue(self.relabel_state()["done"])
        self.assertEqual((self.metrics.relabel_resting, self.metrics.relabel_remaining), (0, 0))
        self.assertEqual(self.metrics.relabel["failed"], 0)

    def test_a_restarted_worker_keeps_resting_and_resumes_where_it_stopped(self):
        docs = self.transcribe(4)
        self.paced(batch=2)
        t0 = self.t
        self.enroll(docs[0])
        self.scan(t0)
        checked = list(self.relabel_state()["checked"])

        self.paced(batch=2)  # a new process: no memory of the last speech call
        self.assertEqual(self.scan(t0 + 300), [])
        self.assertEqual(self.scan(t0 + 420), ["/v1/audio/diarization"])
        state = self.relabel_state()
        self.assertEqual(state["checked"][:len(checked)], checked)
        self.assertTrue(state["done"])
        self.assertEqual(self.metrics.relabel["changed"] + self.metrics.relabel["unchanged"], 3)

    def test_one_failed_backfill_diarization_is_retried_not_counted(self):
        docs = self.transcribe(3)
        self.enroll(docs[0])
        self.speech.script = [200, 500]  # the enrollment, then the backend dies on the first relabel
        now = time.time()
        self.worker.run_once(now=now)

        path = self.data / "speakers" / "relabel.json"
        state = self.relabel_state() if path.exists() else {"checked": [], "failed": 0}
        self.assertEqual((state["failed"], self.metrics.relabel["failed"]), (0, 0))
        self.assertNotIn(docs[1].stem, state["checked"])
        self.assertNotIn(docs[2].stem, state["checked"])
        self.assertEqual(self.names(docs[1]), ["Speaker 1", "Speaker 2"])
        self.speech.requests.clear()
        self.worker.run_once(now=now + 59)
        self.assertEqual(self.speech.requests, [])  # backing off

        self.worker.run_once(now=now + 61)
        self.assertTrue(self.relabel_state()["done"])
        self.assertEqual((self.names(docs[1]), self.names(docs[2])), (["Speaker 1", "Angelo"],) * 2)
        self.assertEqual(self.metrics.relabel["failed"], 0)

    def test_nothing_enrolled_ever_means_no_relabel_work(self):
        self.transcribe(2)
        self.speech.requests.clear()
        self.worker.run_once(now=time.time())
        self.assertEqual(self.speech.requests, [])
        self.assertFalse((self.data / "speakers").exists())


class TransientSpeechFailureTest(WorkerCase):
    def test_live_chunk_survives_dropped_and_failed_responses_with_backoff(self):
        put_chunk(self.inbox)
        self.speech.script = ["drop", "drop", 200, 502, 500]  # the third scan fails on diarization
        now = time.time()
        for wait in (0, 60, 120, 240):
            now += wait
            self.worker.run_once(now=now)
            self.assertEqual(len(list(self.inbox.rglob("*.ogg"))), 1)
            self.assertEqual(self.worker.attempts, {})
        self.assertEqual(self.metrics.chunks["speech_error"], 4)
        self.assertEqual((self.metrics.chunks["failed"], self.metrics.chunks["quarantined"]), (0, 0))
        self.assertFalse((self.data / "failed").exists())

        self.speech.requests.clear()
        self.worker.run_once(now=now + 479)
        self.assertEqual(self.speech.requests, [])
        self.worker.run_once(now=now + 480)
        self.assertEqual(self.metrics.chunks["transcribed"], 1)
        self.assertEqual(list(self.inbox.rglob("*.*")), [])


class LayoutTest(unittest.TestCase):
    def test_prepare_layout_creates_the_reader_export_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            worker.prepare_layout(data)
            worker.prepare_layout(data)
            self.assertTrue((data / "transcripts").is_dir())
            self.assertTrue((data / worker.CANARY_DEVICE).is_dir())


if __name__ == "__main__":
    unittest.main()
