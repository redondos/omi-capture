"""omi-worker: transcribe Omi pendant chunks with a speech-to-text service.

Reads complete chunks (an .ogg plus its .json sidecar, written by omi-ingest)
from inbox/<device>/<date>/ and, per chunk:

  1. POST /v1/audio/transcriptions (verbose_json, word timestamps)
  2. POST /v1/audio/diarization (no text, with speaker profiles)
  3. gives each word the diarized speaker it overlaps most, and names a
     speaker after an enrolled voice when the cosine similarity of their
     embeddings clears OMI_SPEAKER_THRESHOLD
  4. files audio/<date>/<id>.ogg, transcripts/<date>/<id>.{json,md} and the
     day's _manifest.json, then removes the chunk from the inbox

Voice prints (speakers/registry.json) are written by this program alone, on
the owner's requests from the dashboard (control/voice/<id>.json): "enroll"
re-diarizes a filed chunk and stores the embedding of the speaker the owner
picked (with "not", the name that speaker was wrongly given loses its prints
that match the voice); "remove" drops a name or one of its prints. When the registry
changes, idle scans re-run diarization on older transcripts and rewrite
those whose names change (relabel; progress in speakers/relabel.json).

OMI_SPEECH_URL must serve both endpoints (server/README.md, "Speech-to-text").
Speaker profiles are biometric: expose that service to this worker alone.
Diarization's own include_text mode drops turns past ~30 s, which is why the
text comes from a separate transcription call.

Real chunks are drained every OMI_BATCH_INTERVAL seconds, so the shared
speech model can unload between batches; chunks from the canary device are taken
at once and filed under canary/. Per-speaker embeddings are biometric data of
everyone recorded: they are compared in memory and never stored or logged,
except the prints the owner enrolls on purpose (registry.json, never archived).
Logs and /metrics carry counts and durations only.

Ops port (OMI_OPS_PORT, 9090): GET /healthz, GET /metrics.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

CANARY_DEVICE = "canary"
CANARY_KEEP_DAYS = 7
MAX_ATTEMPTS = 3
REQUEST_TIMEOUT = 600
MAX_PRINTS_PER_NAME = 20
# "Probably media" (owner, 2026-12-04): back-to-back chunks in which only unknown
# voices talk with no pause over MEDIA_GAP_S, for MEDIA_RUN_S or more: TV, a film,
# a podcast. Digests leave them out; the dashboard and the .md say so.
MEDIA_GAP_S = 2.0
MEDIA_RUN_S = 600.0
RELABEL_PER_SCAN = 5
VOICE_RESULTS_KEEP = 7 * 86400
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
CHUNK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")

log = logging.getLogger("omi-worker")


class SpeechUnavailable(Exception):
    pass


class BadChunk(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    data: Path
    speech_url: str
    model: str
    model_label: str
    batch_interval: float
    scan_interval: float
    pause: float
    threshold: float
    tz: ZoneInfo
    # Appended to the transcript footer, e.g. a known limit of the model for the speaker's language.
    transcript_note: str = ""
    # Relabel backfill pacing. LocalAI's parakeet-cpp backend (v4.12.1) keeps ~10 MB per
    # diarization and frees it only when its idle watchdog unloads the backend, after
    # LOCALAI_WATCHDOG_IDLE_TIMEOUT (5 min in the speech chart) with no request. So after
    # relabel_batch diarizations the backfill waits until relabel_rest seconds have passed
    # without any speech call from this worker; relabel_rest must exceed that timeout.
    relabel_batch: int = 60
    relabel_rest: float = 420.0

    @classmethod
    def from_env(cls) -> Settings:
        e = os.environ.get
        return cls(
            data=Path(e("OMI_DATA", "/data")),
            speech_url=e("OMI_SPEECH_URL", "http://speech:8001").rstrip("/"),
            model=e("OMI_SPEECH_MODEL", "stt"),
            model_label=e("OMI_MODEL_LABEL", "unknown"),
            batch_interval=float(e("OMI_BATCH_INTERVAL", "1800")),
            scan_interval=float(e("OMI_SCAN_INTERVAL", "30")),
            pause=float(e("OMI_PAUSE", "2")),
            threshold=float(e("OMI_SPEAKER_THRESHOLD", "0.5")),
            tz=ZoneInfo(e("OMI_TZ", "UTC")),
            transcript_note=e("OMI_TRANSCRIPT_NOTE", "").strip(),
            relabel_batch=max(1, int(e("OMI_RELABEL_BATCH", "60"))),
            relabel_rest=float(e("OMI_RELABEL_REST", "420")),
        )


class Metrics:
    RESULTS = ("transcribed", "speech_error", "failed", "quarantined", "deleted")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.chunks = {r: 0 for r in self.RESULTS}
        self.audio_seconds_total = 0.0
        self.request_seconds: dict[str, list[float]] = {}
        self.speakers = {"matched": 0, "unmatched": 0}
        self.voice = {"enrolled": 0, "removed": 0, "rejected": 0}
        self.relabel = {"changed": 0, "unchanged": 0, "failed": 0}
        self.relabel_remaining = 0
        self.relabel_resting = 0
        self.media = {"marked": 0, "unmarked": 0}
        self.pending_chunks = 0
        self.pending_audio_seconds = 0.0
        self.oldest_pending_age = 0.0
        self.last_batch = 0.0

    def chunk(self, result: str, audio_s: float = 0.0) -> None:
        with self._lock:
            self.chunks[result] += 1
            if result == "transcribed":
                self.audio_seconds_total += audio_s

    def request(self, endpoint: str, seconds: float) -> None:
        with self._lock:
            s = self.request_seconds.setdefault(endpoint, [0.0, 0])
            s[0] += seconds
            s[1] += 1

    def speaker_counts(self, matched: int, unmatched: int) -> None:
        with self._lock:
            self.speakers["matched"] += matched
            self.speakers["unmatched"] += unmatched

    def bump(self, group: dict[str, int], key: str) -> None:
        with self._lock:
            group[key] += 1

    def pending(self, chunks: int, audio_s: float, oldest_age: float) -> None:
        with self._lock:
            self.pending_chunks, self.pending_audio_seconds, self.oldest_pending_age = chunks, audio_s, oldest_age

    def render(self) -> str:
        with self._lock:
            out = [
                "# HELP omi_worker_chunks_total Chunk processing attempts by result.",
                "# TYPE omi_worker_chunks_total counter",
            ]
            out += [f'omi_worker_chunks_total{{result="{r}"}} {n}' for r, n in self.chunks.items()]
            out += [
                "# HELP omi_worker_audio_seconds_total Audio duration of transcribed chunks.",
                "# TYPE omi_worker_audio_seconds_total counter",
                f"omi_worker_audio_seconds_total {self.audio_seconds_total:.3f}",
                "# HELP omi_worker_speech_request_seconds Time spent in speech API calls.",
                "# TYPE omi_worker_speech_request_seconds summary",
            ]
            for ep, (total, count) in sorted(self.request_seconds.items()):
                out.append(f'omi_worker_speech_request_seconds_sum{{endpoint="{ep}"}} {total:.3f}')
                out.append(f'omi_worker_speech_request_seconds_count{{endpoint="{ep}"}} {count}')
            out += [
                "# HELP omi_worker_speakers_total Diarized speakers, by whether they matched an enrolled voice.",
                "# TYPE omi_worker_speakers_total counter",
            ]
            out += [f'omi_worker_speakers_total{{result="{k}"}} {v}' for k, v in self.speakers.items()]
            out += [
                "# HELP omi_worker_voice_requests_total Owner voice-print requests, by outcome.",
                "# TYPE omi_worker_voice_requests_total counter",
            ]
            out += [f'omi_worker_voice_requests_total{{result="{k}"}} {v}' for k, v in self.voice.items()]
            out += [
                "# HELP omi_worker_relabel_total Older transcripts re-checked after a registry change.",
                "# TYPE omi_worker_relabel_total counter",
            ]
            out += [f'omi_worker_relabel_total{{result="{k}"}} {v}' for k, v in self.relabel.items()]
            out += [
                "# HELP omi_worker_relabel_remaining Older transcripts the relabel backfill has yet to check.",
                "# TYPE omi_worker_relabel_remaining gauge",
                f"omi_worker_relabel_remaining {self.relabel_remaining}",
                "# HELP omi_worker_relabel_resting 1 while the backfill pauses so the speech backend can unload.",
                "# TYPE omi_worker_relabel_resting gauge",
                f"omi_worker_relabel_resting {self.relabel_resting}",
            ]
            out += [
                "# HELP omi_worker_media_marks_total Transcripts (un)marked as probably media.",
                "# TYPE omi_worker_media_marks_total counter",
            ]
            out += [f'omi_worker_media_marks_total{{result="{k}"}} {v}'
                    for k, v in self.media.items()]
            out += [
                "# HELP omi_worker_pending_chunks Real (non-canary) chunks waiting in the inbox.",
                "# TYPE omi_worker_pending_chunks gauge",
                f"omi_worker_pending_chunks {self.pending_chunks}",
                "# HELP omi_worker_pending_audio_seconds Audio duration waiting in the inbox.",
                "# TYPE omi_worker_pending_audio_seconds gauge",
                f"omi_worker_pending_audio_seconds {self.pending_audio_seconds:.3f}",
                "# HELP omi_worker_oldest_pending_age_seconds Age of the oldest waiting chunk (0 when none).",
                "# TYPE omi_worker_oldest_pending_age_seconds gauge",
                f"omi_worker_oldest_pending_age_seconds {self.oldest_pending_age:.3f}",
                "# HELP omi_worker_last_batch_timestamp_seconds Unix time the last full batch finished.",
                "# TYPE omi_worker_last_batch_timestamp_seconds gauge",
                f"omi_worker_last_batch_timestamp_seconds {self.last_batch:.3f}",
            ]
            return "\n".join(out) + "\n"


def multipart(fields: dict[str, str | list[str]], file_name: str, file_bytes: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        for v in value if isinstance(value, list) else [value]:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{v}\r\n'.encode()
            )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
        "Content-Type: audio/ogg\r\n\r\n".encode()
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class SpeechClient:
    def __init__(self, settings: Settings, metrics: Metrics, clock=time.time) -> None:
        self.s = settings
        self.metrics = metrics
        self.clock = clock
        # When the last call to the speech service ended; the relabel rest counts from it.
        self.last_call = 0.0

    def _post(self, endpoint: str, fields: dict, audio: bytes) -> dict:
        body, ctype = multipart({"model": self.s.model, **fields}, "chunk.ogg", audio)
        req = urllib.request.Request(f"{self.s.speech_url}{endpoint}", data=body, method="POST")
        req.add_header("Content-Type", ctype)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as err:
            if 400 <= err.code < 500 and err.code not in (404, 408, 429):
                raise BadChunk(f"{endpoint} answered {err.code}") from err
            raise SpeechUnavailable(f"{endpoint} answered {err.code}") from err
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            raise SpeechUnavailable(f"{endpoint}: {err}") from err
        except http.client.HTTPException as err:
            # IncompleteRead, BadStatusLine: the backend died mid-response (an OOM kill).
            raise SpeechUnavailable(f"{endpoint}: {type(err).__name__}") from err
        except json.JSONDecodeError as err:
            raise SpeechUnavailable(f"{endpoint}: response is not JSON") from err
        finally:
            self.metrics.request(endpoint.rsplit("/", 1)[-1], time.monotonic() - started)
            self.last_call = self.clock()
        return payload

    def transcribe(self, audio: bytes) -> dict:
        return self._post(
            "/v1/audio/transcriptions",
            {"response_format": "verbose_json", "timestamp_granularities[]": ["word", "segment"]},
            audio,
        )

    def diarize(self, audio: bytes) -> dict:
        return self._post("/v1/audio/diarization", {"include_speaker_profiles": "true"}, audio)


def words_of(transcription: dict) -> list[dict]:
    words = transcription.get("words")
    if not words:
        words = [w for seg in transcription.get("segments") or [] for w in seg.get("words") or []]
    return [
        {"start": float(w["start"]), "end": float(w["end"]), "text": str(w["text"]).strip()}
        for w in words
        if str(w.get("text", "")).strip()
    ]


def diar_turns(diarization: dict) -> list[tuple[float, float, int]]:
    turns = []
    for seg in diarization.get("segments") or []:
        label = seg.get("label")
        if label is None:
            label = str(seg.get("speaker", "")).rsplit("_", 1)[-1]
        turns.append((float(seg["start"]), float(seg["end"]), int(label)))
    return sorted(turns)


def speaker_for(start: float, end: float, turns: list[tuple[float, float, int]]) -> int | None:
    if not turns:
        return None
    best, best_overlap = None, 0.0
    for t0, t1, spk in turns:
        overlap = min(end, t1) - max(start, t0)
        if overlap > best_overlap:
            best, best_overlap = spk, overlap
    if best is not None:
        return best
    mid = (start + end) / 2
    return min(turns, key=lambda t: min(abs(mid - t[0]), abs(mid - t[1])))[2]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def load_registry(path: Path) -> dict | None:
    """Enrolled voices: {"encoder": "sha256:...", "speakers": [{"name", "embeddings": [[...]]}]}."""
    try:
        reg = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if not isinstance(reg.get("speakers"), list):
        raise ValueError(f"{path.name}: no speakers list")
    return reg


def registry_id(path: Path) -> str | None:
    """Version of the registry file: transcripts record it, relabel compares it."""
    try:
        return _sha256(path.read_bytes())[:16]
    except FileNotFoundError:
        return None


def overlap(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    return sum(max(0.0, min(a1, b1) - max(a0, b0)) for a0, a1 in a for b0, b1 in b)


def match_old_speakers(words: list[dict], diarization: dict) -> dict[int, tuple[int, float]]:
    """Map each transcript speaker index to the speaker of a fresh diarization
    of the same audio that overlaps its words most: (new index, share of its
    spoken time covered). Words, not turns: a turn runs from its first word to
    its last, so its pauses would count as time the voice was not found.
    A re-run need not number speakers the same way."""
    spans: dict[int, list[tuple[float, float]]] = {}
    for w in words:
        if w.get("speaker") is not None:
            spans.setdefault(w["speaker"], []).append((float(w["start"]), float(w["end"])))
    new: dict[int, list[tuple[float, float]]] = {}
    for t0, t1, spk in diar_turns(diarization):
        new.setdefault(spk, []).append((t0, t1))
    out: dict[int, tuple[int, float]] = {}
    for old, s in spans.items():
        total = sum(e - b for b, e in s)
        scored = [(overlap(s, n), spk) for spk, n in new.items()]
        if total > 0 and scored:
            best, spk = max(scored)
            if best > 0:
                out[old] = (spk, best / total)
    return out


def rename(old_speakers: list[dict], words: list[dict], diarization: dict, registry: dict | None,
           threshold: float) -> list[dict]:
    """Speakers of a filed transcript renamed from a fresh diarization; turns
    and words stay as they are. A name goes to one old speaker at most."""
    fresh = name_speakers(diarization, registry, threshold)
    mapped = match_old_speakers(words, diarization)
    claims: dict[str, tuple[float, int, float | None]] = {}
    for old, (spk, share) in mapped.items():
        name, score = fresh.get(spk, ("", None))
        if name and not name.startswith("Speaker ") and share > claims.get(name, (-1.0,))[0]:
            claims[name] = (share, old, score)
    named = {old: (name, score) for name, (_, old, score) in claims.items()}
    out, n = [], 0
    for s in sorted(old_speakers, key=lambda s: s["index"]):
        if s["index"] in named:
            name, score = named[s["index"]]
            out.append({"index": s["index"], "name": name, "matched": True,
                        "score": None if score is None else round(score, 3)})
        else:
            n += 1
            spk = mapped.get(s["index"], (None,))[0]
            score = fresh.get(spk, ("", None))[1] if spk is not None else None
            out.append({"index": s["index"], "name": f"Speaker {n}", "matched": False,
                        "score": None if score is None else round(score, 3)})
    return out


def prints_of(entry: dict) -> list[tuple[list[float], dict]]:
    """(embedding, source) pairs of a registry name; old entries have no sources."""
    return list(zip(entry["embeddings"], entry.get("sources") or [{}] * len(entry["embeddings"]), strict=True))


def clean_name(name: object) -> str:
    """A display name safe for the Markdown transcript: one line, no markup."""
    text = re.sub(r"[\x00-\x1f\x7f*_`\[\]<>#\\]", "", str(name or "")).strip()
    text = re.sub(r"\s+", " ", text)
    if not text or len(text) > 40 or re.fullmatch(r"(?i)speaker \d+|unknown", text):
        raise BadChunk("name must be 1-40 characters and not 'Speaker N'")
    return text


def name_speakers(diarization: dict, registry: dict | None, threshold: float) -> dict[int, tuple[str, float | None]]:
    """Map diarized speaker index -> (name, best score). Each enrolled name goes
    to at most one speaker per chunk: the one that scores highest."""
    profiles = diarization.get("speaker_profiles") or {}
    speakers = profiles.get("speakers") or []
    encoder = (profiles.get("encoder") or {}).get("identity")
    scores: dict[int, tuple[str, float]] = {}
    if registry and (registry.get("encoder") in (None, encoder)):
        for prof in speakers:
            emb = prof.get("embedding")
            if not emb:
                continue
            for enrolled in registry["speakers"]:
                s = max((cosine(emb, e) for e in enrolled.get("embeddings") or []), default=-1.0)
                if s > scores.get(prof["speaker"], ("", -1.0))[1]:
                    scores[prof["speaker"]] = (enrolled["name"], s)
    names: dict[int, tuple[str, float | None]] = {}
    taken: set[str] = set()
    for spk, (name, s) in sorted(scores.items(), key=lambda kv: -kv[1][1]):
        if s >= threshold and name not in taken:
            names[spk] = (name, s)
            taken.add(name)
    order = sorted({t[2] for t in diar_turns(diarization)} | {p["speaker"] for p in speakers})
    n = 0
    for spk in order:
        if spk not in names:
            n += 1
            names[spk] = (f"Speaker {n}", scores[spk][1] if spk in scores else None)
    return names


def build_turns(words: list[dict], turns: list[tuple[float, float, int]]) -> list[dict]:
    out: list[dict] = []
    for w in words:
        spk = speaker_for(w["start"], w["end"], turns)
        w["speaker"] = spk
        if out and out[-1]["speaker"] == spk:
            out[-1]["end"] = w["end"]
            out[-1]["text"] += " " + w["text"]
        else:
            out.append({"speaker": spk, "start": w["start"], "end": w["end"], "text": w["text"]})
    return out


def media_candidate(doc: dict) -> bool:
    """One chunk could be part of a media run: someone is enrolled (otherwise
    every voice is unknown, the owner's too), no speaker matched, and speech
    runs edge to edge with no pause over MEDIA_GAP_S."""
    model = doc.get("model") or {}
    if not model.get("enrolled") and model.get("registry") in (None, "none"):
        return False
    speakers = doc.get("speakers") or []
    if not speakers or any(s.get("matched") for s in speakers):
        return False
    cursor = 0.0
    for w in sorted(doc.get("words") or [], key=lambda w: w["start"]):
        if w["start"] - cursor > MEDIA_GAP_S:
            return False
        cursor = max(cursor, w["end"])
    return cursor > 0 and float(doc.get("audio_seconds", 0)) - cursor <= MEDIA_GAP_S


def media_runs(rows: list[tuple[float, float, bool, str]]) -> set[str]:
    """rows: (start_ts, audio_seconds, candidate, key) of one device. Keys of
    the chunks in runs of back-to-back candidates lasting MEDIA_RUN_S or more."""
    flagged: set[str] = set()
    run: list[tuple[float, float, bool, str]] = []
    for row in sorted(rows) + [(math.inf, 0.0, False, "")]:
        start, seconds, candidate, _ = row
        if run and (not candidate or start - (run[-1][0] + run[-1][1]) > MEDIA_GAP_S):
            if sum(r[1] for r in run) >= MEDIA_RUN_S:
                flagged.update(r[3] for r in run)
            run = []
        if candidate:
            run.append(row)
    return flagged


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def render_md(doc: dict, tz: ZoneInfo, note: str = "") -> str:
    start = datetime.fromtimestamp(doc["start_ts"], tz=timezone.utc).astimezone(tz)
    names = {s["index"]: s["name"] for s in doc["speakers"]}
    lines = [f"# {start:%Y-%m-%d %H:%M:%S %Z} ({doc['device']}, {doc['audio_seconds']:.0f} s)", ""]
    if (doc.get("media") or {}).get("probable"):
        lines += ["> **Probably media**: only unknown voices, with no pause over 2 s,"
                  " for 10 minutes or more."
                  " Likely TV, a film or a podcast playing nearby, not people talking.", ""]

    def at(offset: float) -> str:
        moment = datetime.fromtimestamp(doc["start_ts"] + offset, tz=timezone.utc)
        return f"{moment.astimezone(tz):%H:%M:%S}"

    # Offsets may be negative: a tap made while the microphone slept rides on the next chunk.
    marks = sorted(doc.get("bookmarks") or [])
    for t in doc["turns"]:
        while marks and marks[0] < t["start"]:
            lines.append(f"**Bookmark** [{at(marks.pop(0))}]")
        who = names.get(t["speaker"], "Unknown")
        lines.append(f"**{who}** [{at(t['start'])}]: {t['text']}")
    lines += [f"**Bookmark** [{at(m)}]" for m in marks]
    note = f"; {note}" if note else ""
    lines += ["", f"_Machine transcript ({doc['model']['label']}){note}._", ""]
    return "\n".join(lines)


class Worker:
    def __init__(self, settings: Settings, metrics: Metrics, speech: SpeechClient) -> None:
        self.s = settings
        self.metrics = metrics
        self.speech = speech
        self.inbox = settings.data / "inbox"
        self.attempts: dict[Path, int] = {}
        self.speech_failures = 0
        self.last_batch = 0.0
        self.retry_after = 0.0

    def complete_chunks(self) -> list[Path]:
        if not self.inbox.is_dir():
            return []
        return sorted(p for p in self.inbox.glob("*/*/*.json") if not p.name.startswith("."))

    def update_pending(self, sidecars: list[Path]) -> None:
        now, n, audio, oldest = time.time(), 0, 0.0, 0.0
        for p in sidecars:
            if p.parts[-3] == CANARY_DEVICE:
                continue
            try:
                meta = json.loads(p.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            n += 1
            audio += float(meta.get("audio_seconds", 0))
            oldest = max(oldest, now - float(meta.get("received_at", now)))
        self.metrics.pending(n, audio, oldest)

    def process(self, sidecar: Path) -> None:
        device, day, stem = sidecar.parts[-3], sidecar.parts[-2], sidecar.stem
        ogg_path = sidecar.with_suffix(".ogg")
        meta = json.loads(sidecar.read_text())
        audio = ogg_path.read_bytes()
        if _sha256(audio) != meta.get("ogg_sha256"):
            raise BadChunk("ogg does not match its sidecar sha256")

        transcription = self.speech.transcribe(audio)
        diarization = self.speech.diarize(audio)

        turns = diar_turns(diarization)
        words = words_of(transcription)
        registry = load_registry(self.registry_path)
        reg_id = registry_id(self.registry_path) or "none"
        names = name_speakers(diarization, registry, self.s.threshold)
        merged = build_turns(words, turns)
        speakers = [
            {
                "index": spk,
                "name": name,
                "matched": not name.startswith("Speaker "),
                "score": None if score is None else round(score, 3),
            }
            for spk, (name, score) in sorted(names.items())
        ]
        chunk_id = f"{device}_{stem}"
        doc = {
            "version": 1,
            "id": chunk_id,
            "device": device,
            "date": day,
            "session_id": meta.get("session_id"),
            "seq": meta.get("seq"),
            "source": meta.get("source"),
            "start_ts": float(meta["start_ts"]),
            "audio_seconds": float(meta.get("audio_seconds", 0)),
            "ogg_sha256": meta["ogg_sha256"],
            "transcribed_at": time.time(),
            "model": {
                "label": self.s.model_label,
                "id": self.s.model,
                "service": self.s.speech_url,
                "speaker_encoder": ((diarization.get("speaker_profiles") or {}).get("encoder") or {}).get("identity"),
                "speaker_threshold": self.s.threshold,
                "enrolled": bool(registry),
                "registry": reg_id,
            },
            "speakers": speakers,
            "turns": merged,
            "words": words,
        }
        if meta.get("bookmarks"):
            doc["bookmarks"] = sorted(round(t - doc["start_ts"], 3) for t in meta["bookmarks"])
        root = self.s.data / CANARY_DEVICE if device == CANARY_DEVICE else self.s.data
        if not self.file(root, day, chunk_id, ogg_path, sidecar, doc):
            return
        if device != CANARY_DEVICE:
            self.update_media(root / "transcripts" / day, device)
        matched = sum(1 for s in speakers if s["matched"])
        self.metrics.speaker_counts(matched, len(speakers) - matched)
        self.metrics.chunk("transcribed", doc["audio_seconds"])
        log.info(
            "transcribed device=%s audio_s=%.1f words=%d speakers=%d matched=%d",
            device, doc["audio_seconds"], len(words), len(speakers), matched,
        )

    def file(self, root: Path, day: str, chunk_id: str, ogg_path: Path, sidecar: Path,
             doc: dict) -> bool:
        """Audio first (a hard link, so it is never copied or lost), then the
        transcript, the manifest, and last the inbox entry. A crash anywhere
        leaves the chunk in the inbox, and re-running it is safe."""
        if chunk_id in deleted_ids(self.s.data):
            sidecar.unlink(missing_ok=True)
            ogg_path.unlink(missing_ok=True)
            self.metrics.chunk("deleted")
            return False
        audio_dst = root / "audio" / day / f"{chunk_id}.ogg"
        audio_dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(ogg_path, audio_dst)
        except FileExistsError:
            if _sha256(audio_dst.read_bytes()) != doc["ogg_sha256"]:
                raise BadChunk(f"different audio already filed as {chunk_id}") from None
        self.write_transcript(root / "transcripts" / day, chunk_id, doc)
        sidecar.unlink()
        ogg_path.unlink()
        return True

    def write_transcript(self, tdir: Path, chunk_id: str, doc: dict) -> None:
        doc_bytes = json.dumps(doc, ensure_ascii=False, indent=1).encode()
        _write_atomic(tdir / f"{chunk_id}.json", doc_bytes)
        _write_atomic(tdir / f"{chunk_id}.md", render_md(doc, self.s.tz, self.s.transcript_note).encode())
        manifest_path = tdir / "_manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text())
        except FileNotFoundError:
            manifest = {"version": 1, "chunks": {}}
        manifest["chunks"][chunk_id] = {
            "ogg_sha256": doc["ogg_sha256"],
            "audio_seconds": doc["audio_seconds"],
            "transcript_sha256": _sha256(doc_bytes),
            "words": len(doc["words"]),
            "speakers": len(doc["speakers"]),
            "model": doc["model"]["label"],
            "device": doc["device"],
            "start_ts": doc["start_ts"],
            "media_candidate": media_candidate(doc),
            "media": bool((doc.get("media") or {}).get("probable")),
        }
        _write_atomic(manifest_path, json.dumps(manifest, indent=1, sort_keys=True).encode())

    def update_media(self, tdir: Path, device: str) -> None:
        """Mark or unmark "probably media" on this device's chunks in this UTC day
        and its neighbours (a run may cross midnight). Chunks arrive out of order
        (pendant storage drains late), so a run can grow in either direction.
        Manifest entries from before this rule are filled in from their JSON."""
        try:
            day = date.fromisoformat(tdir.name)
        except ValueError:
            return
        rows: list[tuple[float, float, bool, str]] = []
        marked: dict[str, tuple[Path, bool]] = {}
        for d in (tdir.parent / (day + timedelta(days=n)).isoformat() for n in (-1, 0, 1)):
            path = d / "_manifest.json"
            try:
                manifest = json.loads(path.read_text())
            except (FileNotFoundError, ValueError):
                continue
            dirty = False
            for cid, entry in manifest.get("chunks", {}).items():
                if "media_candidate" not in entry:
                    try:
                        doc = json.loads((d / f"{cid}.json").read_text())
                    except (OSError, ValueError):
                        continue
                    entry.update(device=doc.get("device"), start_ts=float(doc.get("start_ts", 0)),
                                 media_candidate=media_candidate(doc),
                                 media=bool((doc.get("media") or {}).get("probable")))
                    dirty = True
                if entry.get("device") == device:
                    key = f"{d.name}/{cid}"
                    rows.append((float(entry["start_ts"]), float(entry.get("audio_seconds", 0)),
                                 bool(entry["media_candidate"]), key))
                    marked[key] = (d, bool(entry.get("media")))
            if dirty:
                _write_atomic(path, json.dumps(manifest, indent=1, sort_keys=True).encode())
        flagged = media_runs(rows)
        deleted = deleted_ids(self.s.data)
        for key, (d, was) in marked.items():
            cid = key.split("/", 1)[1]
            if (key in flagged) == was or cid in deleted:
                continue
            doc = json.loads((d / f"{cid}.json").read_text())
            if key in flagged:
                doc["media"] = {"probable": True}
            else:
                doc.pop("media", None)
            self.write_transcript(d, cid, doc)
            self.metrics.bump(self.metrics.media, "marked" if key in flagged else "unmarked")

    @property
    def registry_path(self) -> Path:
        return self.s.data / "speakers" / "registry.json"

    def voice_requests(self) -> list[Path]:
        root = self.s.data / "control" / "voice"
        return sorted(p for p in root.glob("*.json") if REQUEST_ID.fullmatch(p.stem)) if root.is_dir() else []

    def handle_voice(self, now: float) -> None:
        """Owner voice-print requests, before any batch: someone is waiting.
        A speech outage leaves the request for the next scan."""
        for req in self.voice_requests():
            body: dict = {}
            try:
                body = json.loads(req.read_text())
                op = body.get("op")
                if op == "enroll":
                    extra = self.enroll(body)
                elif op == "remove":
                    extra = self.remove_voice(body)
                else:
                    raise BadChunk("unknown request")
            except (BadChunk, ValueError, KeyError, TypeError) as exc:
                self.metrics.bump(self.metrics.voice, "rejected")
                self.finish_voice(req, body, "error", str(exc)[:200])
                log.warning("voice request rejected: %s", type(exc).__name__)
                continue
            self.metrics.bump(self.metrics.voice, "enrolled" if op == "enroll" else "removed")
            self.finish_voice(req, body, "ok", "", **extra)
            log.info("voice request done op=%s", op)
        results = self.s.data / "control" / "voice-results"
        for p in results.glob("*.json") if results.is_dir() else []:
            if now - p.stat().st_mtime > VOICE_RESULTS_KEEP:
                p.unlink(missing_ok=True)

    def finish_voice(self, req: Path, body: dict, status: str, reason: str, **extra) -> None:
        result = {"op": body.get("op") if isinstance(body, dict) else None, "status": status,
                  "reason": reason, "finished_at": time.time(), **extra}
        _write_atomic(self.s.data / "control" / "voice-results" / req.name, json.dumps(result).encode())
        req.unlink(missing_ok=True)

    def filed(self, body: dict) -> tuple[str, str, Path, dict]:
        day, cid = str(body.get("date", "")), str(body.get("chunk", ""))
        if not DAY.fullmatch(day) or not CHUNK_ID.fullmatch(cid) or ".." in cid:
            raise BadChunk("bad chunk reference")
        if cid in deleted_ids(self.s.data):
            raise BadChunk("that recording was deleted")
        path = self.s.data / "transcripts" / day / f"{cid}.json"
        try:
            return day, cid, path, json.loads(path.read_text())
        except FileNotFoundError:
            raise BadChunk("that recording is not transcribed") from None

    def read_audio(self, day: str, cid: str, doc: dict) -> bytes:
        try:
            audio = (self.s.data / "audio" / day / f"{cid}.ogg").read_bytes()
        except FileNotFoundError:
            raise BadChunk("audio of that recording is missing") from None
        if _sha256(audio) != doc.get("ogg_sha256"):
            raise BadChunk("audio does not match its transcript")
        return audio

    def enroll(self, body: dict) -> dict:
        """Store the voice print of one speaker of a filed chunk under a name.
        With "not" (the owner's correction of a recognized speaker), the wrong
        name first loses every print that matches this voice at the threshold:
        those are the prints that named it, and they would keep doing so."""
        name = clean_name(body.get("name"))
        idx = int(body["speaker"])
        day, cid, path, doc = self.filed(body)
        wrong = clean_name(body["not"]) if body.get("not") is not None else None
        if wrong is not None:
            if wrong.casefold() == name.casefold():
                raise BadChunk("the right name is the same as the wrong one")
            current = next((s for s in doc.get("speakers") or [] if s.get("index") == idx), {})
            if not current.get("matched") or str(current.get("name", "")).casefold() != wrong.casefold():
                raise BadChunk(f"that speaker is no longer named {wrong}")
        turns = [t for t in doc.get("turns") or [] if t.get("speaker") == idx]
        if not turns:
            raise BadChunk("that speaker says nothing in this recording")
        diarization = self.speech.diarize(self.read_audio(day, cid, doc))
        found = match_old_speakers(doc.get("words") or [], diarization).get(idx)
        if not found or found[1] < 0.5:
            raise BadChunk("could not find that voice again in the audio")
        profiles = diarization.get("speaker_profiles") or {}
        encoder = (profiles.get("encoder") or {}).get("identity")
        emb = next((p.get("embedding") for p in profiles.get("speakers") or []
                    if p.get("speaker") == found[0]), None)
        if not emb or not encoder:
            raise BadChunk("the speech service returned no voice print")
        reg = load_registry(self.registry_path)
        reset = bool(reg) and reg.get("encoder") not in (None, encoder)
        if not reg or reset:
            reg = {"version": 1, "encoder": encoder, "speakers": []}
        reg["encoder"] = encoder
        corrected: dict = {}
        bad = next((s for s in reg["speakers"] if wrong and s["name"].casefold() == wrong.casefold()), None)
        if bad is not None:
            kept = [(e, s) for e, s in prints_of(bad) if cosine(emb, e) < self.s.threshold]
            corrected = {"not": bad["name"], "dropped": len(bad["embeddings"]) - len(kept), "not_prints": len(kept)}
            bad["embeddings"], bad["sources"] = [e for e, _ in kept], [s for _, s in kept]
            if not kept:
                reg["speakers"].remove(bad)
        entry = next((s for s in reg["speakers"] if s["name"].casefold() == name.casefold()), None)
        if entry is None:
            entry = {"name": name, "embeddings": [], "sources": []}
            reg["speakers"].append(entry)
        prints = [(e, s) for e, s in prints_of(entry) if (s.get("chunk"), s.get("speaker")) != (cid, idx)]
        prints.append((emb, {"chunk": cid, "date": day, "speaker": idx, "added_at": time.time()}))
        prints = prints[-MAX_PRINTS_PER_NAME:]
        entry["name"] = name
        entry["embeddings"] = [e for e, _ in prints]
        entry["sources"] = [s for _, s in prints]
        _write_atomic(self.registry_path, json.dumps(reg).encode())
        registry = load_registry(self.registry_path)
        self.relabel_doc(path, registry, registry_id(self.registry_path) or "none", True, diarization)
        return {"name": name, "prints": len(prints), "encoder_reset": reset, **corrected}

    def remove_voice(self, body: dict) -> dict:
        """Drop a name, or only the print taken from one chunk."""
        reg = load_registry(self.registry_path)
        want = str(body.get("name", "")).casefold()
        entry = next((s for s in (reg or {}).get("speakers", []) if s["name"].casefold() == want), None)
        if reg is None or entry is None:
            raise BadChunk("no voice by that name")
        chunk = body.get("chunk")
        if chunk:
            kept = [(e, s) for e, s in prints_of(entry) if s.get("chunk") != chunk]
            if len(kept) == len(entry["embeddings"]):
                raise BadChunk("no print from that recording")
            entry["embeddings"], entry["sources"] = [e for e, _ in kept], [s for _, s in kept]
        if not chunk or not entry["embeddings"]:
            reg["speakers"].remove(entry)
        _write_atomic(self.registry_path, json.dumps(reg).encode())
        return {"name": entry["name"], "prints": len(entry["embeddings"]) if entry in reg["speakers"] else 0}

    def relabel_pass(self, now: float) -> None:
        """After a registry change, re-check older transcripts, newest first,
        a few diarizations per idle scan, in batches of relabel_batch calls
        with a rest of relabel_rest seconds without speech calls between them
        (Settings). Progress and pacing: speakers/relabel.json."""
        state_path = self.s.data / "speakers" / "relabel.json"
        rid = registry_id(self.registry_path) or "none"
        try:
            state = json.loads(state_path.read_text())
        except FileNotFoundError:
            if rid == "none":
                return
            state = {}
        except ValueError:
            state = {}
        if state.get("registry") != rid:
            # A new registry restarts the backfill, not the batch: the backend has not unloaded.
            pacing = {k: state[k] for k in ("batch_calls", "last_call") if k in state}
            state = {"registry": rid, "checked": [], "changed": 0, "failed": 0, "started_at": now, **pacing}
        if state.get("done"):
            self.metrics.relabel_remaining = self.metrics.relabel_resting = 0
            return
        gone = deleted_ids(self.s.data)
        checked = set(state["checked"])
        docs = sorted((p for p in self.s.data.glob("transcripts/*/*.json")
                       if not p.name.startswith(("_", ".")) and p.stem not in gone and p.stem not in checked),
                      key=lambda p: (p.parent.name, p.name), reverse=True)
        state["total"] = len(checked) + len(docs)
        self.metrics.relabel_remaining = len(docs)
        # Any speech call, live ones included, keeps the backend loaded; a restart keeps last_call.
        state.setdefault("batch_calls", 0)
        if now - max(state.get("last_call", 0.0), self.speech.last_call) >= self.s.relabel_rest:
            state["batch_calls"] = 0
        full = state["batch_calls"] >= self.s.relabel_batch
        self.metrics.relabel_resting = int(full and bool(docs))
        if full:
            return
        registry = load_registry(self.registry_path)
        has_prints = bool(registry and any(s.get("embeddings") for s in registry["speakers"]))
        calls = 0
        for p in docs:
            if calls >= RELABEL_PER_SCAN or state["batch_calls"] >= self.s.relabel_batch:
                break
            try:
                result = self.relabel_doc(p, registry, rid, has_prints)
            except (BadChunk, ValueError, KeyError, OSError):
                result = "failed"
            if result != "skipped":
                calls += 1
                state["batch_calls"] += 1
                self.metrics.bump(self.metrics.relabel, result)
            if result in ("changed", "failed"):
                state[result] += 1
            state["checked"].append(p.stem)
            state["last_call"] = max(state.get("last_call", 0.0), self.speech.last_call)
            state["updated_at"] = time.time()
            _write_atomic(state_path, json.dumps(state).encode())
            self.metrics.relabel_remaining -= 1
            if result != "skipped" and calls < RELABEL_PER_SCAN and state["batch_calls"] < self.s.relabel_batch:
                time.sleep(self.s.pause)
        if len(state["checked"]) >= state["total"]:
            state.update(done=True, finished_at=time.time())
            _write_atomic(state_path, json.dumps(state).encode())
            self.metrics.relabel_remaining = 0
        elif state["batch_calls"] >= self.s.relabel_batch:
            self.metrics.relabel_resting = 1
            log.info("relabel batch of %d done, resting %ds so the speech backend can unload",
                     state["batch_calls"], self.s.relabel_rest)

    def relabel_doc(self, path: Path, registry: dict | None, rid: str, has_prints: bool,
                    diarization: dict | None = None) -> str:
        """Rename the speakers of one filed transcript; rewrite it only if a
        name changes. 'skipped' = nothing could change, no speech call made."""
        doc = json.loads(path.read_text())
        speakers = doc.get("speakers") or []
        if diarization is None:
            if doc.get("model", {}).get("registry") == rid or not speakers:
                return "skipped"
            matched = any(s.get("matched") for s in speakers)
            if not matched and not (has_prints and any(not s.get("matched") for s in speakers)):
                return "skipped"
            diarization = self.speech.diarize(self.read_audio(path.parent.name, path.stem, doc))
        new = rename(speakers, doc.get("words") or [], diarization, registry, self.s.threshold)
        if [(s["name"], s["matched"]) for s in new] == [(s.get("name"), bool(s.get("matched"))) for s in speakers]:
            return "unchanged"
        if path.stem in deleted_ids(self.s.data):
            return "skipped"
        doc["speakers"] = new
        doc.setdefault("model", {}).update(registry=rid, relabeled_at=time.time())
        self.write_transcript(path.parent, path.stem, doc)
        self.update_media(path.parent, doc.get("device", ""))
        return "changed"

    def speech_down(self, now: float, exc: Exception) -> None:
        self.metrics.chunk("speech_error")
        log.warning("speech unavailable, retrying later: %s", exc)
        self.retry_after = now + min(self.s.batch_interval, 60 * 2 ** min(self.speech_failures, 5))
        self.speech_failures += 1

    def quarantine(self, sidecar: Path) -> None:
        """Move a chunk that keeps failing out of the inbox. Never deletes it."""
        dst = self.s.data / "failed" / sidecar.parts[-3] / sidecar.parts[-2]
        dst.mkdir(parents=True, exist_ok=True)
        for src in (sidecar.with_suffix(".ogg"), sidecar):
            if src.exists():
                os.replace(src, dst / src.name)

    def run_once(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        sidecars = self.purge_deleted(self.complete_chunks())
        self.update_pending(sidecars)
        if now < self.retry_after:
            return
        try:
            self.handle_voice(now)
        except SpeechUnavailable as exc:
            self.speech_down(now, exc)
            return
        trigger = self.s.data / "control" / "transcribe-now"
        batch_due = now - self.last_batch >= self.s.batch_interval or trigger.exists()
        todo = [p for p in sidecars if batch_due or p.parts[-3] == CANARY_DEVICE]
        for i, sidecar in enumerate(todo):
            try:
                self.process(sidecar)
                self.attempts.pop(sidecar, None)
            except SpeechUnavailable as exc:
                self.speech_down(now, exc)
                return
            except (BadChunk, ValueError, KeyError, OSError) as exc:
                n = self.attempts[sidecar] = self.attempts.get(sidecar, 0) + 1
                if n >= MAX_ATTEMPTS:
                    self.quarantine(sidecar)
                    self.attempts.pop(sidecar, None)
                    self.metrics.chunk("quarantined")
                    log.error("quarantined device=%s after %d attempts: %s", sidecar.parts[-3], n, type(exc).__name__)
                else:
                    self.metrics.chunk("failed")
                    log.warning("failed device=%s attempt=%d: %s", sidecar.parts[-3], n, exc)
            self.speech_failures = 0
            if i < len(todo) - 1:
                time.sleep(self.s.pause)
        if batch_due:
            self.last_batch = now
            self.metrics.last_batch = now
            self.prune_canary(now)
            self.prune_manifests()
            trigger.unlink(missing_ok=True)
        left = self.complete_chunks()
        self.update_pending(left)
        if not trigger.exists() and not [p for p in left if p.parts[-3] != CANARY_DEVICE]:
            try:
                self.relabel_pass(now)
            except SpeechUnavailable as exc:
                self.speech_down(now, exc)

    def purge_deleted(self, sidecars: list[Path]) -> list[Path]:
        """Drop inbox chunks the owner deleted in the dashboard; never transcribe them."""
        gone = deleted_ids(self.s.data)
        keep = []
        for sidecar in sidecars:
            if f"{sidecar.parts[-3]}_{sidecar.stem}" in gone:
                sidecar.unlink(missing_ok=True)
                sidecar.with_suffix(".ogg").unlink(missing_ok=True)
                self.metrics.chunk("deleted")
            else:
                keep.append(sidecar)
        return keep

    def prune_manifests(self) -> None:
        """Remove deleted chunks from the day manifests this worker owns."""
        root = self.s.data / "deletions"
        by_day: dict[str, set[str]] = {}
        for tomb in root.glob("*.json") if root.is_dir() else []:
            try:
                by_day.setdefault(json.loads(tomb.read_text())["date"], set()).add(tomb.stem)
            except (OSError, ValueError, KeyError):
                continue
        for day, ids in by_day.items():
            path = self.s.data / "transcripts" / day / "_manifest.json"
            try:
                manifest = json.loads(path.read_text())
            except (FileNotFoundError, ValueError):
                continue
            if ids & manifest.get("chunks", {}).keys():
                for cid in ids:
                    manifest["chunks"].pop(cid, None)
                _write_atomic(path, json.dumps(manifest, indent=1, sort_keys=True).encode())

    def prune_canary(self, now: float) -> None:
        """Synthetic canary output only: drop day directories older than a week."""
        root = self.s.data / CANARY_DEVICE
        for kind in ("audio", "transcripts"):
            for day_dir in (root / kind).glob("????-??-??"):
                try:
                    age = now - datetime.strptime(day_dir.name, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
                except ValueError:
                    continue
                if age > (CANARY_KEEP_DAYS + 1) * 86400:
                    shutil.rmtree(day_dir)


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


def deleted_ids(data: Path) -> set[str]:
    """Chunk ids with a dashboard tombstone, data/deletions/<chunk id>.json."""
    root = data / "deletions"
    return {p.stem for p in root.glob("*.json")} if root.is_dir() else set()


def prepare_layout(data: Path) -> None:
    """Directories that must exist before the first chunk. transcripts/ may be
    mounted read-only by other consumers, and an NFS mount of a missing path
    keeps such a pod from starting."""
    (data / CANARY_DEVICE).mkdir(exist_ok=True)
    (data / "transcripts").mkdir(exist_ok=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    metrics = Metrics()
    worker = Worker(settings, metrics, SpeechClient(settings, metrics))
    prepare_layout(settings.data)
    ops = ThreadingHTTPServer(("", int(os.environ.get("OMI_OPS_PORT", "9090"))), make_ops_handler(metrics, worker.inbox))
    threading.Thread(target=ops.serve_forever, daemon=True).start()
    log.info("started batch_interval=%ds speech=%s", settings.batch_interval, settings.speech_url)
    while True:
        try:
            worker.run_once()
        except Exception:
            log.exception("scan failed")
        time.sleep(settings.scan_interval)


if __name__ == "__main__":
    main()
