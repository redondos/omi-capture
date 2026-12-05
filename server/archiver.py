"""omi B2 archive: archiver and verifier (server/README.md, "Archive").

  python archiver.py archive   upload what is not archived yet (hourly CronJob)
  python archiver.py verify    compare the bucket with the records (daily CronJob)

archive: every complete chunk on the omi share gets its Ogg audio uploaded,
plus its sidecar while it waits in inbox/ or failed/, and every transcript
JSON once it exists (a changed transcript is uploaded again under a new name,
never over the old object). Canary chunks are skipped.

Object = HPKE enc (32 bytes) || ciphertext, base mode, DHKEM(X25519,
HKDF-SHA256), HKDF-SHA256, ChaCha20-Poly1305, info = omi-archive/v1, empty
aad, sealed to the owner's archive public key: the cluster can write the
archive but never read it. Name = <device>/<YYYY-MM-DD>/<random>.<ogg|json>.hpke.

Records: archive/<YYYY-MM-DD>.json, written only by this program. An object
is recorded by name before its upload and completed with B2's fileId and
SHA-1 after, so a crash in between is resolved on the next run instead of
leaving an unrecorded object behind.

verify: lists every file version in the bucket (except _selftest/) and fails
on a recorded object that is missing or changed, a hide marker or second
version under any name, an object with no record, or a chunk or transcript
older than the grace period that has no archived copy. No private key needed.

Logs carry counts only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import wire

log = logging.getLogger("omi-archiver")

INFO = b"omi-archive/v1"
AAD = b""
CANARY_DEVICE = "canary"
SELFTEST_PREFIX = "_selftest/"
AUTH_URL = "https://api.backblazeb2.com/b2api/v4/b2_authorize_account"
FORBIDDEN_CAPS = {"readFiles", "deleteFiles"}
DELETE_FORBIDDEN_CAPS = {"readFiles", "writeFiles"}


class B2Error(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    data: Path
    pubkey: bytes
    secrets_dir: Path
    bucket: str
    grace: float
    pending_grace: float
    delete_delay: float = 2 * 3600
    delete_overdue: float = 26 * 3600

    @classmethod
    def from_env(cls) -> Settings:
        e = os.environ.get
        pub = base64.b64decode(e("OMI_ARCHIVE_PUBKEY", ""), validate=True)
        if len(pub) != 32:
            raise SystemExit("OMI_ARCHIVE_PUBKEY must be a base64 32-byte X25519 public key")
        return cls(
            data=Path(e("OMI_DATA", "/data")),
            pubkey=pub,
            secrets_dir=Path(e("OMI_B2_SECRETS", "/etc/omi-b2")),
            bucket=e("OMI_B2_BUCKET", "omi-archive"),
            grace=float(e("OMI_ARCHIVE_GRACE", str(3 * 3600))),
            pending_grace=float(e("OMI_ARCHIVE_PENDING_GRACE", "3600")),
            delete_delay=float(e("OMI_ARCHIVE_DELETE_DELAY", str(2 * 3600))),
        )


def seal(plaintext: bytes, pub_raw: bytes) -> bytes:
    enc, sender = wire.SUITE.create_sender_context(wire.public_key(pub_raw), info=INFO)
    return enc + sender.seal(plaintext, aad=AAD)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class B2:
    def __init__(self, key_id: str, key: str, bucket: str, opener=urllib.request.urlopen,
                 sleep=time.sleep, auth_url: str = AUTH_URL, deleter: bool = False) -> None:
        self.key_id, self.key, self.bucket = key_id, key, bucket
        self.deleter = deleter
        self.opener, self.sleep, self.auth_url = opener, sleep, auth_url
        self.api = self.token = self.bucket_id = ""

    def _req(self, url: str, body: bytes | None = None, headers: dict | None = None,
             method: str = "POST") -> tuple[int, dict]:
        req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
        try:
            with self.opener(req, timeout=300) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except ValueError:
                return exc.code, {}
        except (urllib.error.URLError, OSError) as exc:
            return 0, {"code": type(exc).__name__}

    def authorize(self) -> None:
        basic = base64.b64encode(f"{self.key_id}:{self.key}".encode()).decode()
        status, j = self._req(self.auth_url, headers={"Authorization": f"Basic {basic}"},
                              method="GET")
        if status != 200:
            raise B2Error(f"authorize: {status} {j.get('code')}")
        api = j["apiInfo"]["storageApi"]
        allowed = api.get("allowed") or {}
        caps = set(api.get("capabilities") or allowed.get("capabilities") or [])
        forbidden = DELETE_FORBIDDEN_CAPS if self.deleter else FORBIDDEN_CAPS
        if caps & forbidden:
            role = "delete" if self.deleter else "archive"
            raise B2Error(f"key holds {sorted(caps & forbidden)}; the {role} key must not")
        if self.deleter and "deleteFiles" not in caps:
            raise B2Error("delete key lacks deleteFiles")
        match = [b for b in allowed.get("buckets") or [] if b.get("name") == self.bucket]
        if not match:
            raise B2Error("key is not scoped to the archive bucket")
        self.api, self.token, self.bucket_id = api["apiUrl"], j["authorizationToken"], match[0]["id"]

    def call(self, name: str, payload: dict) -> dict:
        for attempt in range(2):
            status, j = self._req(f"{self.api}/b2api/v4/{name}", json.dumps(payload).encode(),
                                  {"Authorization": self.token})
            if status == 401 and attempt == 0 and j.get("code") in ("expired_auth_token",
                                                                    "bad_auth_token"):
                self.authorize()
                continue
            if status != 200:
                raise B2Error(f"{name}: {status} {j.get('code')}")
            return j
        raise B2Error(f"{name}: authorization keeps expiring")

    def upload(self, name: str, data: bytes) -> dict:
        sha1 = hashlib.sha1(data).hexdigest()
        last = ""
        for attempt in range(5):
            u = self.call("b2_get_upload_url", {"bucketId": self.bucket_id})
            status, j = self._req(u["uploadUrl"], data, {
                "Authorization": u["authorizationToken"],
                "X-Bz-File-Name": urllib.parse.quote(name, safe="/"),
                "Content-Type": "application/octet-stream",
                "X-Bz-Content-Sha1": sha1,
            })
            if status == 200:
                if j.get("contentSha1") != sha1:
                    raise B2Error("upload: B2 stored a different SHA-1")
                return {"fileId": j["fileId"], "sha1": sha1, "size": len(data)}
            last = f"{status} {j.get('code')}"
            if status not in (0, 401, 408, 429) and status < 500:
                break
            self.sleep(min(2**attempt, 30))
        raise B2Error(f"upload: {last}")

    def delete_version(self, name: str, file_id: str) -> None:
        self.call("b2_delete_file_version", {"fileName": name, "fileId": file_id})

    def versions(self, prefix: str = ""):
        start: dict = {}
        while True:
            j = self.call("b2_list_file_versions", {"bucketId": self.bucket_id, "prefix": prefix,
                                                    "maxFileCount": 1000, **start})
            yield from j.get("files", [])
            if not j.get("nextFileName"):
                return
            start = {"startFileName": j["nextFileName"], "startFileId": j["nextFileId"]}


class Records:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.days: dict[str, dict] = {}

    def day(self, day: str) -> dict:
        if day not in self.days:
            try:
                self.days[day] = json.loads((self.root / f"{day}.json").read_text())
            except FileNotFoundError:
                self.days[day] = {"version": 1, "chunks": {}}
        return self.days[day]

    def save(self, day: str) -> None:
        doc = json.dumps(self.days[day], indent=1, sort_keys=True).encode()
        _write_atomic(self.root / f"{day}.json", doc)

    def all_days(self) -> list[str]:
        return sorted(p.stem for p in self.root.glob("????-??-??.json"))


def tombstones(data: Path) -> dict[str, dict]:
    """Dashboard deletions, data/deletions/<chunk id>.json, by chunk id."""
    out = {}
    root = data / "deletions"
    for p in sorted(root.glob("*.json")) if root.is_dir() else []:
        try:
            out[p.stem] = json.loads(p.read_text())
        except (OSError, ValueError):
            out[p.stem] = {}
    return out


def objects_of(rec: dict) -> list[dict]:
    objs = [rec[k] for k in ("ogg", "meta") if k in rec]
    return objs + rec.get("transcripts", [])


def candidates(data: Path):
    """(day, chunk_id, device, ogg path, json path, kind) for every complete chunk."""
    for area in ("inbox", "failed"):
        for sidecar in sorted(data.glob(f"{area}/*/*/*.json")):
            device, day = sidecar.parts[-3], sidecar.parts[-2]
            if sidecar.name.startswith(".") or device == CANARY_DEVICE:
                continue
            yield day, f"{device}_{sidecar.stem}", device, sidecar.with_suffix(".ogg"), sidecar, "raw"
    for tj in sorted(data.glob("transcripts/*/*.json")):
        if tj.name.startswith(("_", ".")):
            continue
        day = tj.parent.name
        device = tj.stem.split("_", 1)[0]
        yield day, tj.stem, device, data / "audio" / day / f"{tj.stem}.ogg", tj, "transcript"


class Archiver:
    def __init__(self, settings: Settings, b2) -> None:
        self.s, self.b2 = settings, b2
        self.records = Records(settings.data / "archive")
        self.counts: Counter = Counter()

    def put(self, day: str, chunk_id: str, device: str, slot: str, plaintext: bytes) -> None:
        rec = self.records.day(day)["chunks"].setdefault(chunk_id, {"device": device})
        ext = "ogg" if slot == "ogg" else "json"
        obj = {"name": f"{device}/{day}/{secrets.token_hex(16)}.{ext}.hpke",
               "plain_sha256": _sha256(plaintext), "created_at": time.time()}
        if slot == "transcript":
            rec.setdefault("transcripts", []).append(obj)
        else:
            rec[slot] = obj
        self.records.save(day)
        obj.update(self.b2.upload(obj["name"], seal(plaintext, self.s.pubkey)))
        obj["uploaded_at"] = time.time()
        self.records.save(day)
        self.counts[f"uploaded_{slot}"] += 1

    def resolve_pending(self) -> None:
        """Finish records whose upload outcome is unknown (crash or B2 error)."""
        for day in self.records.all_days():
            doc, changed = self.records.day(day), False
            for rec in doc["chunks"].values():
                for slot in ("ogg", "meta", "transcripts"):
                    objs = rec.get(slot, []) if slot == "transcripts" else [rec.get(slot)]
                    for obj in [o for o in objs if o and "fileId" not in o]:
                        found = [v for v in self.b2.versions(obj["name"])
                                 if v["fileName"] == obj["name"] and v["action"] == "upload"]
                        if len(found) == 1:
                            v = found[0]
                            obj.update(fileId=v["fileId"], sha1=v["contentSha1"],
                                       size=v["contentLength"], uploaded_at=time.time())
                            self.counts["pending_adopted"] += 1
                        elif not found:
                            if slot == "transcripts":
                                rec["transcripts"].remove(obj)
                            else:
                                del rec[slot]
                            self.counts["pending_dropped"] += 1
                        else:
                            continue  # two uploads under one name: verify reports it
                        changed = True
            if changed:
                self.records.save(day)

    def archive_one(self, day, chunk_id, device, ogg_path, json_path, kind) -> None:
        rec = self.records.day(day)["chunks"].get(chunk_id, {})
        doc_bytes = json_path.read_bytes()
        doc = json.loads(doc_bytes)
        if "ogg" not in rec:
            audio = ogg_path.read_bytes()
            if _sha256(audio) != doc.get("ogg_sha256"):
                self.counts["skipped_sha_mismatch"] += 1
                return
            self.put(day, chunk_id, device, "ogg", audio)
            rec = self.records.day(day)["chunks"][chunk_id]
        if kind == "raw":
            if "meta" not in rec:
                self.put(day, chunk_id, device, "meta", doc_bytes)
        elif _sha256(doc_bytes) not in {t["plain_sha256"] for t in rec.get("transcripts", [])}:
            self.put(day, chunk_id, device, "transcript", doc_bytes)

    def run(self) -> int:
        self.resolve_pending()
        gone = tombstones(self.s.data)
        for c in candidates(self.s.data):
            if c[1] in gone:
                self.counts["skipped_deleted"] += 1
                continue
            try:
                self.archive_one(*c)
            except FileNotFoundError:
                self.counts["moved_during_scan"] += 1
            except json.JSONDecodeError:
                self.counts["skipped_bad_json"] += 1
            except B2Error as exc:
                log.error("B2 failed, stopping this run: %s", exc)
                self.counts["b2_error"] += 1
                break
        log.info("archive run %s", " ".join(f"{k}={v}" for k, v in sorted(self.counts.items())))
        return 1 if self.counts["b2_error"] else 0


def verify(settings: Settings, b2, now: float | None = None) -> Counter:
    now = time.time() if now is None else now
    records = Records(settings.data / "archive")
    problems: Counter = Counter()
    stats: Counter = Counter()
    recorded: dict[str, dict] = {}
    pending: set[str] = set()
    archived: dict[str, dict] = {}
    gone = tombstones(settings.data)
    excused: set[str] = set()
    for cid, tomb in gone.items():
        if tomb.get("archived") and not tomb.get("b2_deleted_at") \
                and now - tomb.get("requested_at", now) > settings.delete_overdue:
            problems["deletion_overdue"] += 1
    for day in records.all_days():
        for chunk_id, rec in records.day(day)["chunks"].items():
            archived[chunk_id] = rec
            if chunk_id in gone:
                excused.update(o["name"] for o in objects_of(rec))
                continue
            for obj in objects_of(rec):
                if "fileId" in obj:
                    recorded[obj["name"]] = obj
                else:
                    pending.add(obj["name"])
                    if now - obj.get("created_at", 0) > settings.pending_grace:
                        problems["stale_pending_record"] += 1
    seen: dict[str, list[dict]] = {}
    for v in b2.versions():
        if not v["fileName"].startswith(SELFTEST_PREFIX):
            seen.setdefault(v["fileName"], []).append(v)
    stats["bucket_names"] = len(seen)
    stats["recorded_objects"] = len(recorded)
    for name, vs in seen.items():
        if len(vs) > 1 or any(v["action"] != "upload" for v in vs):
            problems["hide_or_extra_version"] += 1
        if name not in recorded and name not in pending and name not in excused:
            problems["unrecorded_object"] += 1
    for name, obj in recorded.items():
        ok = any(v["action"] == "upload" and v["fileId"] == obj["fileId"]
                 and v["contentSha1"] == obj["sha1"] and v["contentLength"] == obj["size"]
                 for v in seen.get(name, []))
        if not ok:
            problems["missing_or_changed_object"] += 1
    for day, chunk_id, _device, ogg_path, json_path, kind in candidates(settings.data):
        if chunk_id in gone:
            continue
        try:
            old = now - json_path.stat().st_mtime > settings.grace
            if not old:
                continue
            rec = archived.get(chunk_id, {})
            if "fileId" not in rec.get("ogg", {}):
                problems["unarchived_audio"] += 1
            if kind == "transcript":
                sha = _sha256(json_path.read_bytes())
                if not any(t.get("plain_sha256") == sha and "fileId" in t
                           for t in rec.get("transcripts", [])):
                    problems["unarchived_transcript"] += 1
        except FileNotFoundError:
            continue
    log.info("verify %s problems=%d %s", " ".join(f"{k}={v}" for k, v in sorted(stats.items())),
             sum(problems.values()), " ".join(f"{k}={v}" for k, v in sorted(problems.items())))
    return problems


def delete_archived(settings: Settings, b2, now: float | None = None) -> Counter:
    """Delete every B2 version of chunks the owner deleted in the dashboard.

    Waits delete_delay after the request so an archiver run that was already
    uploading the chunk has recorded it. Marks the tombstone done only when
    every version is gone; a failure leaves it for the next run, and the
    verifier reports deletion_overdue after a day.
    """
    now = time.time() if now is None else now
    records = Records(settings.data / "archive")
    counts: Counter = Counter()
    for cid, tomb in tombstones(settings.data).items():
        if not tomb.get("archived") or tomb.get("b2_deleted_at"):
            continue
        if now - tomb.get("requested_at", now) < settings.delete_delay:
            counts["waiting"] += 1
            continue
        rec = records.day(tomb["date"])["chunks"].get(cid, {}) if tomb.get("date") else {}
        deleted = 0
        for obj in objects_of(rec):
            for v in b2.versions(obj["name"]):
                if v["fileName"] == obj["name"]:
                    b2.delete_version(v["fileName"], v["fileId"])
                    deleted += 1
        tomb.update(b2_deleted_at=time.time(), b2_deleted_versions=deleted)
        _write_atomic(settings.data / "deletions" / f"{cid}.json",
                      json.dumps(tomb, indent=1).encode())
        counts["chunks_deleted"] += 1
        counts["versions_deleted"] += deleted
    log.info("delete %s", " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing")
    return counts


def make_b2(settings: Settings, deleter: bool = False) -> B2:
    def read(name: str) -> str:
        return (settings.secrets_dir / name).read_text().strip()

    b2 = B2(read("key-id"), read("application-key"), settings.bucket, deleter=deleter)
    b2.authorize()
    return b2


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["archive", "verify", "delete"])
    args = p.parse_args()
    settings = Settings.from_env()
    b2 = make_b2(settings, deleter=args.command == "delete")
    if args.command == "archive":
        sys.exit(Archiver(settings, b2).run())
    if args.command == "delete":
        try:
            delete_archived(settings, b2)
        except B2Error as exc:
            log.error("B2 failed, stopping this run: %s", exc)
            sys.exit(1)
        sys.exit(0)
    sys.exit(1 if verify(settings, b2) else 0)


if __name__ == "__main__":
    main()
