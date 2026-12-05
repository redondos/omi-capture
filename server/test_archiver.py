from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

import archiver
import wire


class FakeB2:
    def __init__(self) -> None:
        self.files: list[dict] = []
        self.fail_after: int | None = None

    def upload(self, name: str, data: bytes) -> dict:
        if self.fail_after is not None and len(self.files) >= self.fail_after:
            raise archiver.B2Error("upload: 503 service_unavailable")
        sha1 = hashlib.sha1(data).hexdigest()
        fid = f"4_z{len(self.files):04d}"
        self.files.append({"fileName": name, "fileId": fid, "action": "upload",
                           "contentSha1": sha1, "contentLength": len(data), "data": data})
        return {"fileId": fid, "sha1": sha1, "size": len(data)}

    def versions(self, prefix: str = ""):
        return [f for f in self.files if f["fileName"].startswith(prefix)]

    def delete_version(self, name: str, file_id: str) -> None:
        self.files = [f for f in self.files
                      if not (f["fileName"] == name and f["fileId"] == file_id)]


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.priv = X25519PrivateKey.generate()
        pub = self.priv.public_key().public_bytes_raw()
        self.s = archiver.Settings(self.data, pub, self.data / "secrets", "omi-archive",
                                   grace=3 * 3600, pending_grace=3600)
        self.b2 = FakeB2()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def open_obj(self, f: dict) -> bytes:
        body = f["data"]
        r = wire.SUITE.create_recipient_context(
            body[:32], wire.private_key(self.priv.private_bytes_raw()), info=archiver.INFO)
        return r.open(body[32:], aad=archiver.AAD)

    def inbox_chunk(self, device="iphone", day="2026-11-20", stem="101500_abcdef12_000001",
                    area="inbox", audio=b"OggS fake audio") -> tuple[Path, Path]:
        d = self.data / area / device / day
        d.mkdir(parents=True, exist_ok=True)
        ogg, side = d / f"{stem}.ogg", d / f"{stem}.json"
        ogg.write_bytes(audio)
        side.write_text(json.dumps({"device_id": device, "ogg_sha256": sha(audio)}))
        return ogg, side

    def transcribe(self, ogg: Path, side: Path, words: int = 1) -> Path:
        device, day, stem = side.parts[-3], side.parts[-2], side.stem
        cid = f"{device}_{stem}"
        adir, tdir = self.data / "audio" / day, self.data / "transcripts" / day
        adir.mkdir(parents=True, exist_ok=True)
        tdir.mkdir(parents=True, exist_ok=True)
        os.link(ogg, adir / f"{cid}.ogg")
        doc = {"id": cid, "device": device, "ogg_sha256": sha(ogg.read_bytes()),
               "words": ["w"] * words}
        tj = tdir / f"{cid}.json"
        tj.write_text(json.dumps(doc))
        (tdir / "_manifest.json").write_text("{}")
        side.unlink()
        ogg.unlink()
        return tj

    def run_archiver(self) -> archiver.Archiver:
        a = archiver.Archiver(self.s, self.b2)
        a.rc = a.run()
        return a

    def records(self, day="2026-11-20") -> dict:
        return json.loads((self.data / "archive" / f"{day}.json").read_text())["chunks"]


class ArchiveTest(Base):
    def test_inbox_chunk_uploads_sealed_audio_and_sidecar(self) -> None:
        ogg, side = self.inbox_chunk()
        a = self.run_archiver()
        self.assertEqual(a.rc, 0)
        rec = self.records()["iphone_101500_abcdef12_000001"]
        by_name = {f["fileName"]: f for f in self.b2.files}
        self.assertEqual(self.open_obj(by_name[rec["ogg"]["name"]]), ogg.read_bytes())
        self.assertEqual(self.open_obj(by_name[rec["meta"]["name"]]), side.read_bytes())
        self.assertRegex(rec["ogg"]["name"], r"^iphone/2026-11-20/[0-9a-f]{32}\.ogg\.hpke$")
        self.assertNotIn(b"OggS", by_name[rec["ogg"]["name"]]["data"])
        self.assertEqual(rec["ogg"]["fileId"], by_name[rec["ogg"]["name"]]["fileId"])

    def test_rerun_uploads_nothing(self) -> None:
        self.inbox_chunk()
        self.run_archiver()
        self.run_archiver()
        self.assertEqual(len(self.b2.files), 2)

    def test_transcript_archived_once_and_again_when_changed(self) -> None:
        ogg, side = self.inbox_chunk()
        self.run_archiver()
        tj = self.transcribe(ogg, side)
        self.run_archiver()
        self.assertEqual(len(self.b2.files), 3)
        doc = json.loads(tj.read_text())
        doc["words"].append("again")
        tj.write_text(json.dumps(doc))
        self.run_archiver()
        rec = self.records()["iphone_101500_abcdef12_000001"]
        self.assertEqual(len(rec["transcripts"]), 2)
        self.assertEqual(len(self.b2.files), 4)
        self.assertEqual(len({f["fileName"] for f in self.b2.files}), 4)

    def test_chunk_transcribed_before_first_archive_run(self) -> None:
        ogg, side = self.inbox_chunk()
        audio = ogg.read_bytes()
        self.transcribe(ogg, side)
        self.run_archiver()
        rec = self.records()["iphone_101500_abcdef12_000001"]
        self.assertEqual(set(rec), {"device", "ogg", "transcripts"})
        name = rec["ogg"]["name"]
        self.assertEqual(self.open_obj(next(f for f in self.b2.files if f["fileName"] == name)),
                         audio)

    def test_failed_chunks_archived_canary_skipped(self) -> None:
        self.inbox_chunk(area="failed", stem="090000_00000000_000002")
        self.inbox_chunk(device="canary", stem="090000_11111111_000000")
        self.run_archiver()
        self.assertEqual(list(self.records()), ["iphone_090000_00000000_000002"])

    def test_sha_mismatch_not_archived(self) -> None:
        ogg, _ = self.inbox_chunk()
        ogg.write_bytes(b"truncated")
        a = self.run_archiver()
        self.assertEqual(self.b2.files, [])
        self.assertEqual(a.counts["skipped_sha_mismatch"], 1)

    def test_b2_failure_stops_run_and_next_run_recovers(self) -> None:
        self.inbox_chunk(stem="100000_aaaaaaaa_000001")
        self.inbox_chunk(stem="100500_aaaaaaaa_000002")
        self.b2.fail_after = 1
        a = self.run_archiver()
        self.assertEqual(a.rc, 1)
        self.assertEqual(len(self.b2.files), 1)
        self.b2.fail_after = None
        a = self.run_archiver()
        self.assertEqual(a.rc, 0)
        self.assertEqual(a.counts["pending_dropped"], 1)
        self.assertEqual(len(self.b2.files), 4)
        self.assertEqual(sum(archiver.verify(self.s, self.b2).values()), 0)

    def test_pending_record_adopts_upload_that_landed(self) -> None:
        self.inbox_chunk()
        self.run_archiver()
        recs = json.loads((self.data / "archive" / "2026-11-20.json").read_text())
        rec = recs["chunks"]["iphone_101500_abcdef12_000001"]
        for k in ("fileId", "sha1", "size", "uploaded_at"):
            del rec["meta"][k]
        (self.data / "archive" / "2026-11-20.json").write_text(json.dumps(recs))
        a = self.run_archiver()
        self.assertEqual(a.counts["pending_adopted"], 1)
        self.assertEqual(len(self.b2.files), 2)
        self.assertEqual(sum(archiver.verify(self.s, self.b2).values()), 0)


class VerifyTest(Base):
    def setUp(self) -> None:
        super().setUp()
        ogg, side = self.inbox_chunk()
        self.run_archiver()
        self.tj = self.transcribe(ogg, side)
        self.run_archiver()

    def later(self) -> float:
        return time.time() + 4 * 3600

    def test_clean_archive_passes_and_selftest_ignored(self) -> None:
        self.b2.files.append({"fileName": "_selftest/x/hide.txt", "fileId": "s", "action": "hide",
                              "contentSha1": "", "contentLength": 0})
        self.assertEqual(sum(archiver.verify(self.s, self.b2, self.later()).values()), 0)

    def test_hide_marker_and_second_version_fail(self) -> None:
        name = self.b2.files[0]["fileName"]
        self.b2.files.append({"fileName": name, "fileId": "h", "action": "hide",
                              "contentSha1": "", "contentLength": 0})
        p = archiver.verify(self.s, self.b2)
        self.assertEqual(p["hide_or_extra_version"], 1)

    def test_changed_or_missing_object_fails(self) -> None:
        self.b2.files[0]["contentSha1"] = "0" * 40
        del self.b2.files[1]
        p = archiver.verify(self.s, self.b2)
        self.assertEqual(p["missing_or_changed_object"], 2)

    def test_unrecorded_object_fails(self) -> None:
        self.b2.upload("iphone/2026-11-20/deadbeef.ogg.hpke", b"x")
        self.assertEqual(archiver.verify(self.s, self.b2)["unrecorded_object"], 1)

    def test_old_unarchived_chunk_and_transcript_fail(self) -> None:
        self.inbox_chunk(stem="120000_bbbbbbbb_000001")
        doc = json.loads(self.tj.read_text())
        doc["words"] = []
        self.tj.write_text(json.dumps(doc))
        self.assertEqual(sum(archiver.verify(self.s, self.b2).values()), 0)
        p = archiver.verify(self.s, self.b2, self.later())
        self.assertEqual(p["unarchived_audio"], 1)
        self.assertEqual(p["unarchived_transcript"], 1)


class DeletionTest(Base):
    def setUp(self) -> None:
        super().setUp()
        self.keep = self.transcribe(*self.inbox_chunk(stem="090000_aaaaaaaa_000001"))
        ogg, side = self.inbox_chunk()
        self.run_archiver()
        self.tj = self.transcribe(ogg, side)
        self.run_archiver()
        self.cid = self.tj.stem
        self.requested = time.time()

    def tombstone(self, **extra) -> Path:
        d = self.data / "deletions"
        d.mkdir(exist_ok=True)
        p = d / f"{self.cid}.json"
        p.write_text(json.dumps({"chunk_id": self.cid, "date": "2026-11-20", "archived": True,
                                 "requested_at": self.requested, **extra}))
        return p

    def names_of(self, cid: str) -> set[str]:
        return {o["name"] for o in archiver.objects_of(self.records()[cid])}

    def test_waits_then_deletes_every_version_of_the_chunk_only(self) -> None:
        tomb = self.tombstone()
        mine, other = self.names_of(self.cid), self.names_of(self.keep.stem)
        early = archiver.delete_archived(self.s, self.b2, self.requested + 60)
        self.assertEqual(early["waiting"], 1)
        self.assertTrue(mine <= {f["fileName"] for f in self.b2.files})

        c = archiver.delete_archived(self.s, self.b2, self.requested + 3 * 3600)

        left = {f["fileName"] for f in self.b2.files}
        self.assertEqual(left & mine, set())
        self.assertEqual(left, other)
        self.assertEqual(c["versions_deleted"], len(mine))
        self.assertIn("b2_deleted_at", json.loads(tomb.read_text()))
        self.assertEqual(sum(archiver.verify(self.s, self.b2, time.time() + 4 * 3600).values()), 0)

    def test_verify_reports_an_overdue_deletion(self) -> None:
        self.tombstone()
        p = archiver.verify(self.s, self.b2, self.requested + 27 * 3600)
        self.assertEqual(p["deletion_overdue"], 1)
        self.assertEqual(p["missing_or_changed_object"], 0)

    def test_archiver_never_uploads_a_deleted_chunk(self) -> None:
        ogg, side = self.inbox_chunk(stem="130000_cccccccc_000001")
        cid = f"iphone_{side.stem}"
        (self.data / "deletions").mkdir(exist_ok=True)
        (self.data / "deletions" / f"{cid}.json").write_text(json.dumps({"chunk_id": cid}))
        a = self.run_archiver()
        self.assertNotIn(cid, self.records())
        self.assertEqual(a.counts["skipped_deleted"], 1)


class Response(io.BytesIO):
    def __init__(self, status: int, payload: dict) -> None:
        super().__init__(json.dumps(payload).encode())
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code: int, payload: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps(payload).encode()))


def auth_payload(caps: list[str]) -> dict:
    return {"accountId": "a", "authorizationToken": "tok",
            "apiInfo": {"storageApi": {"apiUrl": "https://api", "capabilities": caps,
                                       "allowed": {"buckets": [{"id": "b1",
                                                                "name": "omi-archive"}]}}}}


class B2ClientTest(unittest.TestCase):
    def client(self, script: list):
        calls: list[str] = []

        def opener(req, timeout):
            calls.append(req.full_url)
            step = script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step

        return archiver.B2("id", "key", "omi-archive", opener=opener, sleep=lambda s: None), calls

    def test_refuses_key_with_read_or_delete(self) -> None:
        b2, _ = self.client([Response(200, auth_payload(["listFiles", "writeFiles",
                                                         "deleteFiles"]))])
        with self.assertRaisesRegex(archiver.B2Error, "deleteFiles"):
            b2.authorize()

    def test_delete_key_needs_delete_and_refuses_write_or_read(self) -> None:
        for caps, msg in ((['listFiles', 'deleteFiles', 'writeFiles'], 'writeFiles'),
                          (['listFiles', 'deleteFiles', 'readFiles'], 'readFiles'),
                          (['listFiles'], 'lacks deleteFiles')):
            b2, _ = self.client([Response(200, auth_payload(caps))])
            b2.deleter = True
            with self.assertRaisesRegex(archiver.B2Error, msg):
                b2.authorize()
        caps = ['listBuckets', 'listFiles', 'deleteFiles']
        b2, _ = self.client([Response(200, auth_payload(caps))])
        b2.deleter = True
        b2.authorize()
        self.assertEqual(b2.bucket_id, 'b1')

    def test_upload_retries_503_then_succeeds(self) -> None:
        data = b"sealed"
        sha1 = hashlib.sha1(data).hexdigest()
        url = {"uploadUrl": "https://pod/up", "authorizationToken": "ut"}
        b2, calls = self.client([
            Response(200, auth_payload(["listBuckets", "listFiles", "writeFiles"])),
            Response(200, url), http_error(503, {"code": "service_unavailable"}),
            Response(200, url), Response(200, {"fileId": "f1", "contentSha1": sha1}),
        ])
        b2.authorize()
        self.assertEqual(b2.upload("iphone/d/x.ogg.hpke", data),
                         {"fileId": "f1", "sha1": sha1, "size": len(data)})
        self.assertEqual(calls.count("https://pod/up"), 2)

    def test_expired_token_reauthorizes(self) -> None:
        ok = auth_payload(["listBuckets", "listFiles", "writeFiles"])
        b2, _ = self.client([
            Response(200, ok), http_error(401, {"code": "expired_auth_token"}),
            Response(200, ok), Response(200, {"files": [{"fileName": "n"}]}),
        ])
        b2.authorize()
        self.assertEqual([f["fileName"] for f in b2.versions()], ["n"])

    def test_upload_does_not_retry_400(self) -> None:
        url = {"uploadUrl": "https://pod/up", "authorizationToken": "ut"}
        b2, _ = self.client([
            Response(200, auth_payload(["listFiles", "writeFiles"])),
            Response(200, url), http_error(400, {"code": "bad_request"}),
        ])
        b2.authorize()
        with self.assertRaisesRegex(archiver.B2Error, "400"):
            b2.upload("n", b"x")


if __name__ == "__main__":
    unittest.main()
