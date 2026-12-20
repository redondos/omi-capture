"""Read-mostly access to the omi share (server/README.md, "Storage layout").

The dashboard writes only four things on the share: deletions/<chunk id>.json
(tombstones the worker and the B2 delete job honour), control/transcribe-now,
control/voice/<id>.json (voice-print requests; omi-worker alone writes
speakers/registry.json), and its own dashboard/ directory (envelope cache,
auth state). It never returns voice embeddings, only names and counts.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import loudness

CANARY = "canary"
BUCKET_S = 30
GAP_MIN_S = 300
API_ID = re.compile(r"^(\d{4}-\d{2}-\d{2})\.([0-9A-Za-z-]+)_(\d{6})_([0-9a-f]{8})_(\d{6})$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class NotFound(Exception):
    pass


class Gone(Exception):
    pass


@dataclass(frozen=True)
class ChunkRef:
    day: str
    device: str
    stem: str

    @property
    def chunk_id(self) -> str:
        return f"{self.device}_{self.stem}"

    @property
    def api_id(self) -> str:
        return f"{self.day}.{self.chunk_id}"

    @property
    def start_ts(self) -> float:
        hms = self.stem[:6]
        return datetime.strptime(f"{self.day} {hms}", "%Y-%m-%d %H%M%S").replace(tzinfo=timezone.utc).timestamp()

    @classmethod
    def parse(cls, api_id: str) -> ChunkRef:
        m = API_ID.match(api_id)
        if not m:
            raise NotFound(api_id)
        day, device, hms, sess, seq = m.groups()
        return cls(day, device, f"{hms}_{sess}_{seq}")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


class Store:
    def __init__(self, data: Path, tz: ZoneInfo, clock=time.time) -> None:
        self.data = data
        self.tz = tz
        self.clock = clock
        self.cache_dir = data / "dashboard" / "envelopes"
        self._docs: dict[Path, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def _paths(self, ref: ChunkRef) -> dict[str, Path]:
        d = self.data
        return {
            "transcript": d / "transcripts" / ref.day / f"{ref.chunk_id}.json",
            "transcript_md": d / "transcripts" / ref.day / f"{ref.chunk_id}.md",
            "audio": d / "audio" / ref.day / f"{ref.chunk_id}.ogg",
            "inbox_ogg": d / "inbox" / ref.device / ref.day / f"{ref.stem}.ogg",
            "inbox_json": d / "inbox" / ref.device / ref.day / f"{ref.stem}.json",
            "failed_ogg": d / "failed" / ref.device / ref.day / f"{ref.stem}.ogg",
            "failed_json": d / "failed" / ref.device / ref.day / f"{ref.stem}.json",
            "envelope": self.cache_dir / ref.day / f"{ref.chunk_id}.json",
        }

    def tombstone_path(self, ref: ChunkRef) -> Path:
        return self.data / "deletions" / f"{ref.chunk_id}.json"

    def is_deleted(self, ref: ChunkRef) -> bool:
        return self.tombstone_path(ref).exists()

    def _doc(self, path: Path) -> dict | None:
        try:
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            return None
        with self._lock:
            hit = self._docs.get(path)
            if hit and hit[0] == mtime:
                return hit[1]
        try:
            doc = json.loads(path.read_bytes())
        except (OSError, json.JSONDecodeError):
            return None
        with self._lock:
            self._docs[path] = (mtime, doc)
        return doc

    def state_of(self, ref: ChunkRef) -> tuple[str, Path, Path] | None:
        p = self._paths(ref)
        if p["transcript"].exists():
            return "transcribed", p["audio"], p["transcript"]
        if p["inbox_json"].exists():
            return "waiting", p["inbox_ogg"], p["inbox_json"]
        if p["failed_json"].exists():
            return "failed", p["failed_ogg"], p["failed_json"]
        return None

    def refs_for_utc_day(self, day: str) -> list[tuple[ChunkRef, str]]:
        out: list[tuple[ChunkRef, str]] = []
        tdir = self.data / "transcripts" / day
        if tdir.is_dir():
            for f in tdir.iterdir():
                if f.suffix == ".json" and not f.name.startswith(("_", ".")):
                    device, _, stem = f.stem.partition("_")
                    out.append((ChunkRef(day, device, stem), "transcribed"))
        for area, state in (("inbox", "waiting"), ("failed", "failed")):
            root = self.data / area
            if not root.is_dir():
                continue
            for dev in root.iterdir():
                if dev.name.startswith(".") or dev.name == CANARY:
                    continue
                ddir = dev / day
                if ddir.is_dir():
                    for f in ddir.iterdir():
                        if f.suffix == ".json" and not f.name.startswith("."):
                            out.append((ChunkRef(day, dev.name, f.stem), state))
        seen: dict[str, tuple[ChunkRef, str]] = {}
        for ref, state in out:
            if not self.is_deleted(ref):
                seen.setdefault(ref.chunk_id, (ref, state))
        return list(seen.values())

    # A local day is a calendar day in `tz`: the viewer's browser zone when the
    # request names one (X-Omi-TZ, API.md), else the server's OMI_TZ.
    def local_bounds(self, local_day: str, tz: ZoneInfo | None = None) -> tuple[float, float]:
        if not DAY.match(local_day):
            raise NotFound(local_day)
        tz = tz or self.tz
        d = date.fromisoformat(local_day)
        start = datetime(d.year, d.month, d.day, tzinfo=tz)
        end = start + timedelta(days=1)
        return start.timestamp(), datetime(end.year, end.month, end.day, tzinfo=tz).timestamp()

    def refs_for_local_day(self, local_day: str, tz: ZoneInfo | None = None) -> list[tuple[ChunkRef, str]]:
        start, end = self.local_bounds(local_day, tz)
        days = {datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t in (start, end - 1)}
        refs = [r for d in sorted(days) for r in self.refs_for_utc_day(d)]
        return sorted((r for r in refs if start <= r[0].start_ts < end), key=lambda r: r[0].start_ts)

    def summary(self, ref: ChunkRef, state: str) -> dict:
        p = self._paths(ref)
        if state == "transcribed":
            doc = self._doc(p["transcript"]) or {}
            return {
                "id": ref.api_id, "start_ts": float(doc.get("start_ts", ref.start_ts)),
                "audio_seconds": float(doc.get("audio_seconds", 60.0)), "state": state,
                "words": len(doc.get("words") or []),
                "speakers": [{"name": s.get("name"), "matched": bool(s.get("matched"))}
                             for s in doc.get("speakers") or []],
                "bookmarks": doc.get("bookmarks") or [],
                "media": (doc.get("media") or {}).get("probable") is True,
                "transcribed_at": doc.get("transcribed_at"),
            }
        meta = self._doc(p["inbox_json" if state == "waiting" else "failed_json"]) or {}
        return {"id": ref.api_id, "start_ts": float(meta.get("start_ts", ref.start_ts)),
                "audio_seconds": float(meta.get("audio_seconds", 60.0)), "state": state,
                "words": None, "speakers": None, "bookmarks": [], "media": False, "transcribed_at": None}

    def envelope(self, ref: ChunkRef, audio: Path) -> list[float]:
        cache = self._paths(ref)["envelope"]
        try:
            st = audio.stat()
        except FileNotFoundError:
            return []
        key = f"{st.st_size}:{int(st.st_mtime)}"
        try:
            cached = json.loads(cache.read_bytes())
            if cached.get("key") == key:
                return cached["env"]
        except (OSError, json.JSONDecodeError, KeyError):
            pass
        try:
            env = loudness.envelope(audio.read_bytes())
        except (OSError, ValueError):
            return []
        _atomic_write(cache, json.dumps({"key": key, "env": env}).encode())
        return env

    def day_sheet(self, local_day: str, gap_cause=None, tz: ZoneInfo | None = None) -> dict:
        tz = tz or self.tz
        start, end = self.local_bounds(local_day, tz)
        now = self.clock()
        per_hour = 3600 // BUCKET_S
        trace: list[float | None] = [None] * (24 * per_hour)
        chunks, intervals = [], []
        refs = self.refs_for_local_day(local_day, tz)
        envs = self.envelopes([ref for ref, _ in refs])
        for (ref, state), env in zip(refs, envs):
            s = self.summary(ref, state)
            for i, v in enumerate(env or [0.0] * int(s["audio_seconds"])):
                b = int((s["start_ts"] + i - start) // BUCKET_S)
                if 0 <= b < len(trace):
                    trace[b] = v if trace[b] is None else max(trace[b], v)
            intervals.append((s["start_ts"], s["start_ts"] + s["audio_seconds"]))
            s.pop("transcribed_at")
            chunks.append(s)
        hours = []
        for h in range(24):
            seg = trace[h * per_hour:(h + 1) * per_hour]
            h_start = start + h * 3600
            seg = [None if h_start + i * BUCKET_S >= now else v for i, v in enumerate(seg)]
            hours.append({"hour": h, "start_ts": h_start, "trace": seg})
        gaps = []
        cursor, horizon = start, min(end, now)
        for a, b in sorted(intervals) + [(horizon, horizon)]:
            if a - cursor >= GAP_MIN_S and cursor < horizon:
                g_end = min(a, horizon)
                gaps.append({"start_ts": cursor, "end_ts": g_end,
                             "cause": gap_cause(cursor, g_end) if gap_cause else "unknown"})
            cursor = max(cursor, b)
        return {
            "date": local_day, "tz": str(tz), "start_ts": start, "end_ts": end, "now": now,
            "bucket_s": BUCKET_S, "hours": hours, "chunks": chunks, "gaps": gaps,
            "totals": {"chunks": len(chunks),
                       "audio_seconds": round(sum(c["audio_seconds"] for c in chunks), 3),
                       "words": sum(c["words"] or 0 for c in chunks),
                       "waiting": sum(1 for c in chunks if c["state"] == "waiting")},
        }

    def day_overview(self, local_day: str, tz: ZoneInfo | None = None) -> dict:
        start, _ = self.local_bounds(local_day, tz)
        cover = [0.0] * 24
        n, audio, words, waiting, failed = 0, 0.0, 0, 0, 0
        manifests: dict[str, dict] = {}
        for ref, state in self.refs_for_local_day(local_day, tz):
            n += 1
            waiting += state == "waiting"
            failed += state == "failed"
            secs = 60.0
            if state == "transcribed":
                if ref.day not in manifests:
                    manifests[ref.day] = (self._doc(self.data / "transcripts" / ref.day / "_manifest.json")
                                          or {}).get("chunks", {})
                m = manifests[ref.day].get(ref.chunk_id, {})
                secs = float(m.get("audio_seconds", 60.0))
                words += int(m.get("words", 0))
            audio += secs
            t, stop = ref.start_ts, ref.start_ts + secs
            while t < stop:
                h = int((t - start) // 3600)
                if not 0 <= h < 24:
                    break
                step = min(stop, start + (h + 1) * 3600) - t
                cover[h] += step / 3600
                t += step
        return {"date": local_day, "chunks": n, "audio_seconds": round(audio, 3), "words": words,
                "waiting": waiting, "failed": failed, "coverage": [round(min(c, 1.0), 3) for c in cover]}

    def chunk(self, api_id: str) -> dict:
        ref = ChunkRef.parse(api_id)
        if self.is_deleted(ref):
            raise Gone(api_id)
        st = self.state_of(ref)
        if st is None:
            raise NotFound(api_id)
        state, audio, meta_path = st
        doc = self._doc(meta_path) or {}
        out = {"id": ref.api_id, "date": ref.day, "start_ts": float(doc.get("start_ts", ref.start_ts)),
               "audio_seconds": float(doc.get("audio_seconds", 60.0)), "state": state,
               "transcribed_at": None, "model": None, "speakers": None, "turns": None, "bookmarks": [],
               "media": False, "envelope": self.envelope(ref, audio), "archived": self.archived(ref)}
        if state == "transcribed":
            out.update(transcribed_at=doc.get("transcribed_at"),
                       model={"label": (doc.get("model") or {}).get("label")},
                       speakers=[{"index": s.get("index"), "name": s.get("name"),
                                  "matched": bool(s.get("matched"))} for s in doc.get("speakers") or []],
                       turns=doc.get("turns") or [],
                       bookmarks=doc.get("bookmarks") or [],
                       media=(doc.get("media") or {}).get("probable") is True)
        return out

    def audio_path(self, api_id: str) -> Path:
        ref = ChunkRef.parse(api_id)
        if self.is_deleted(ref):
            raise Gone(api_id)
        st = self.state_of(ref)
        if st is None or not st[1].exists():
            raise NotFound(api_id)
        return st[1]

    def archived(self, ref: ChunkRef) -> bool:
        rec = ((self._doc(self.data / "archive" / f"{ref.day}.json") or {}).get("chunks") or {}).get(ref.chunk_id)
        if not rec:
            return False
        objs = [rec.get("ogg"), rec.get("meta"), *(rec.get("transcripts") or [])]
        return any(o and "fileId" in o for o in objs)

    def delete(self, api_id: str) -> dict:
        ref = ChunkRef.parse(api_id)
        if self.is_deleted(ref):
            raise Gone(api_id)
        if self.state_of(ref) is None:
            raise NotFound(api_id)
        archived = self.archived(ref)
        paths = self._paths(ref)
        removed = [str(p.relative_to(self.data)) for k, p in paths.items() if k != "envelope" and p.exists()]
        tomb = {"version": 1, "chunk_id": ref.chunk_id, "date": ref.day, "device": ref.device,
                "requested_at": self.clock(), "archived": archived, "removed": removed}
        _atomic_write(self.tombstone_path(ref), json.dumps(tomb, indent=1).encode())
        for p in paths.values():
            p.unlink(missing_ok=True)
        with self._lock:
            for k in ("transcript", "inbox_json", "failed_json"):
                self._docs.pop(paths[k], None)
        return {"id": ref.api_id, "nas": "deleted", "removed": removed,
                "b2": "queued" if archived else "not_archived",
                "snapshots_note": "NAS snapshots keep a copy until they expire."}

    def request_transcribe_now(self) -> float:
        at = self.clock()
        _atomic_write(self.data / "control" / "transcribe-now", json.dumps({"requested_at": at}).encode())
        return at

    def transcribe_now_pending(self) -> bool:
        return (self.data / "control" / "transcribe-now").exists()

    def _voice_request(self, op: str, **fields) -> str:
        rid = secrets.token_hex(16)
        body = {"op": op, "requested_at": self.clock(), **fields}
        _atomic_write(self.data / "control" / "voice" / f"{rid}.json", json.dumps(body).encode())
        return rid

    @staticmethod
    def _voice_name(name: object) -> str:
        text = " ".join(str(name or "").split())
        if not 1 <= len(text) <= 40:
            raise ValueError("name must be 1-40 characters")
        return text

    def enroll_voice(self, api_id: str, speaker: int, name: object, wrong: object = None) -> str:
        """Queue 'this speaker of this chunk is <name>' for omi-worker; with
        `wrong`, 'and not <wrong>', the name it was recognized as."""
        ref = ChunkRef.parse(api_id)
        if self.is_deleted(ref):
            raise Gone(api_id)
        st = self.state_of(ref)
        if st is None:
            raise NotFound(api_id)
        if st[0] != "transcribed":
            raise ValueError("chunk is not transcribed")
        doc = self._doc(st[2]) or {}
        current = next((s for s in doc.get("speakers") or [] if s.get("index") == speaker), None)
        if current is None:
            raise ValueError("no such speaker in this chunk")
        fields = {"name": self._voice_name(name)}
        if wrong is not None:
            fields["not"] = self._voice_name(wrong)
            if not current.get("matched") or str(current.get("name", "")).casefold() != fields["not"].casefold():
                raise ValueError("that speaker is not recognized under that name")
            if fields["not"].casefold() == fields["name"].casefold():
                raise ValueError("the right name is the same as the wrong one")
        return self._voice_request("enroll", date=ref.day, chunk=ref.chunk_id, speaker=speaker, **fields)

    def remove_voice(self, name: object, chunk: str | None = None) -> str:
        """Queue dropping a name, or only its print from one chunk."""
        fields: dict = {"name": self._voice_name(name)}
        if chunk:
            fields["chunk"] = ChunkRef.parse(chunk).chunk_id
        return self._voice_request("remove", **fields)

    def voices(self) -> dict:
        """Enrolled names with print counts and sources, queued and recent
        requests, and relabel progress. No embeddings."""
        reg = self._doc(self.data / "speakers" / "registry.json") or {}
        names = []
        for s in reg.get("speakers") or []:
            sources = [src for src in s.get("sources") or [] if src.get("chunk") and src.get("date")]
            names.append({"name": s.get("name"), "prints": len(s.get("embeddings") or []),
                          "sources": [{"chunk": f"{src['date']}.{src['chunk']}", "speaker": src.get("speaker"),
                                       "added_at": src.get("added_at")} for src in sources]})
        pending = []
        root = self.data / "control" / "voice"
        for p in sorted(root.glob("*.json")) if root.is_dir() else []:
            body = self._doc(p) or {}
            pending.append({"id": p.stem, "op": body.get("op"), "name": body.get("name"),
                            "requested_at": body.get("requested_at")})
        results = []
        root = self.data / "control" / "voice-results"
        for p in root.glob("*.json") if root.is_dir() else []:
            body = self._doc(p) or {}
            results.append({"id": p.stem, "op": body.get("op"), "status": body.get("status"),
                            "reason": body.get("reason") or None, "name": body.get("name"),
                            "prints": body.get("prints"), "not": body.get("not"),
                            "dropped": body.get("dropped"), "finished_at": body.get("finished_at")})
        results.sort(key=lambda r: r["finished_at"] or 0, reverse=True)
        state = self._doc(self.data / "speakers" / "relabel.json")
        relabel = None
        if state:
            relabel = {"total": state.get("total"), "checked": len(state.get("checked") or []),
                       "changed": state.get("changed", 0), "failed": state.get("failed", 0),
                       "done": bool(state.get("done")), "started_at": state.get("started_at"),
                       "finished_at": state.get("finished_at")}
        return {"names": names, "pending": pending, "results": results[:20], "relabel": relabel}

    def search(self, q: str, before: str | None, limit: int = 50, max_days: int = 60,
               tz: ZoneInfo | None = None) -> dict:
        needle = fold(q.strip())
        if len(needle) < 2:
            raise ValueError("query too short")
        tz = tz or self.tz
        today = datetime.fromtimestamp(self.clock(), tz).date()
        cursor = date.fromisoformat(before) if before and DAY.match(before) else today + timedelta(days=1)
        results: list[dict] = []
        oldest = self._oldest_day()
        scanned = 0
        while scanned < max_days and len(results) < limit:
            cursor -= timedelta(days=1)
            if oldest is None or cursor < oldest:
                cursor = None
                break
            scanned += 1
            for ref, state in reversed(self.refs_for_local_day(cursor.isoformat(), tz)):
                if state != "transcribed":
                    continue
                doc = self._doc(self._paths(ref)["transcript"]) or {}
                names = {s.get("index"): s.get("name") for s in doc.get("speakers") or []}
                for turn in doc.get("turns") or []:
                    text = turn.get("text") or ""
                    pos = fold(text).find(needle)
                    if pos < 0:
                        continue
                    a, b = max(0, pos - 60), min(len(text), pos + len(needle) + 60)
                    prefix = "…" if a else ""
                    results.append({
                        "chunk_id": ref.api_id, "date": cursor.isoformat(),
                        "start_ts": float(doc.get("start_ts", ref.start_ts)),
                        "turn_start": float(turn.get("start", 0.0)),
                        "speaker": names.get(turn.get("speaker"), "Unknown"),
                        "snippet": prefix + text[a:b] + ("…" if b < len(text) else ""),
                        "match": [len(prefix) + pos - a, len(prefix) + pos - a + len(needle)],
                    })
        truncated = len(results) >= limit
        return {"results": results, "next_before": cursor.isoformat() if cursor else None,
                "truncated": truncated}

    def _oldest_day(self) -> date | None:
        days = []
        for area in ("transcripts", "audio"):
            root = self.data / area
            if root.is_dir():
                days += [p.name for p in root.iterdir() if DAY.match(p.name)]
        for area in ("inbox", "failed"):
            root = self.data / area
            if root.is_dir():
                for dev in root.iterdir():
                    if dev.is_dir() and not dev.name.startswith("."):
                        days += [p.name for p in dev.iterdir() if DAY.match(p.name)]
        return date.fromisoformat(min(days)) - timedelta(days=1) if days else None

    def latest_heartbeat(self) -> dict | None:
        root = self.data / "inbox" / ".heartbeat"
        best = None
        if root.is_dir():
            for f in root.glob("*.json"):
                rec = self._doc(f)
                if rec and (best is None or rec.get("received_at", 0) > best.get("received_at", 0)):
                    best = rec
        return best

    def pipeline(self) -> dict:
        now = self.clock()
        waiting, audio, oldest, failed = 0, 0.0, 0.0, 0
        for area in ("inbox", "failed"):
            root = self.data / area
            if not root.is_dir():
                continue
            for sidecar in root.glob("*/*/*.json"):
                if sidecar.parts[-3].startswith(".") or sidecar.parts[-3] == CANARY or sidecar.name.startswith("."):
                    continue
                if area == "failed":
                    failed += 1
                    continue
                meta = self._doc(sidecar) or {}
                waiting += 1
                audio += float(meta.get("audio_seconds", 0))
                oldest = max(oldest, now - float(meta.get("received_at", now)))
        return {"waiting_chunks": waiting, "waiting_audio_s": round(audio, 3),
                "oldest_waiting_s": round(oldest, 1), "failed_chunks": failed,
                "transcribe_now_pending": self.transcribe_now_pending()}

    def delay(self, window_s: float = 86400) -> dict:
        now = self.clock()
        vals = []
        for back in (1, 0):
            d = datetime.fromtimestamp(now - back * 86400, timezone.utc).strftime("%Y-%m-%d")
            for ref, state in self.refs_for_utc_day(d):
                if state != "transcribed":
                    continue
                doc = self._doc(self._paths(ref)["transcript"]) or {}
                t = doc.get("transcribed_at")
                if t and now - t <= window_s:
                    vals.append(t - (float(doc.get("start_ts", 0)) + float(doc.get("audio_seconds", 0))))
        vals.sort()
        if not vals:
            return {"median_s": None, "p90_s": None, "sample": 0}
        return {"median_s": round(vals[len(vals) // 2], 1),
                "p90_s": round(vals[min(len(vals) - 1, int(len(vals) * 0.9))], 1), "sample": len(vals)}

    def pending_archive_objects(self, days: int = 3) -> int:
        n = 0
        root = self.data / "archive"
        for f in sorted(root.glob("????-??-??.json"))[-days:] if root.is_dir() else []:
            for rec in ((self._doc(f) or {}).get("chunks") or {}).values():
                objs = [rec.get("ogg"), rec.get("meta"), *(rec.get("transcripts") or [])]
                n += sum(1 for o in objs if o and "fileId" not in o)
        return n

    def pending_b2_deletions(self) -> int:
        root = self.data / "deletions"
        if not root.is_dir():
            return 0
        n = 0
        for f in root.glob("*.json"):
            t = self._doc(f) or {}
            n += bool(t.get("archived")) and not t.get("b2_deleted_at")
        return n

    def envelopes(self, refs: list[ChunkRef]) -> list[list[float]]:
        """Envelopes in order; uncached ones decode in parallel (libopus runs without the GIL)."""
        def one(ref: ChunkRef) -> list[float]:
            st = self.state_of(ref)
            return self.envelope(ref, st[1]) if st else []
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(one, refs))

    def warm(self, local_day: str) -> int:
        return len(self.envelopes([ref for ref, _ in self.refs_for_local_day(local_day)]))


def dir_bytes(path: Path) -> int:
    total = 0
    stack = [path]
    while stack:
        p = stack.pop()
        try:
            with os.scandir(p) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(Path(e.path))
                    elif e.is_file(follow_symlinks=False):
                        total += e.stat(follow_symlinks=False).st_size
        except FileNotFoundError:
            continue
    return total
