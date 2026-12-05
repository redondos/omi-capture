#!/usr/bin/env python3
"""Build a SYNTHETIC omi data tree for local dashboard development.

Same layout as the NAS share (the deployment repo's docs/services/omi.md, "Storage
layout"), filled with invented content only: generated noise bursts as audio
and bland made-up sentences as transcripts. It never reads real data.

    python dashboard/dev/make_synthetic.py /tmp/omi-synth [--days 5]

Needs ffmpeg with libopus on PATH (audio templates are encoded once and
reused). Deterministic for a given --seed and "now".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")
DEVICE = "a1b2c3d4"
SESSION = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
CHUNK_S = 60.0
BOOKMARK_EVERY = 25
# An invented evening film, local time. Its chunks are what omi-worker marks as probably media
# (dashboard/API.md, "Day sheet"): a run of back-to-back chunks, at least 10 minutes long, in which
# every speaker is unknown.
MEDIA_FROM, MEDIA_TO = (19, 20), (20, 35)
MEDIA_MIN_S = 600.0

SENTENCES = [
    "we still need to pick the dates for the dive trip",
    "the boat leaves at seven so we should be there by six thirty",
    "can you add oat milk and lemons to the grocery list",
    "rehearsal moved to thursday at the usual studio",
    "the second track needs a longer intro",
    "I think the bakery on the corner closes early on sundays",
    "remind me to call about the car service",
    "the weather looks fine for the weekend",
    "let's keep the set under forty minutes",
    "did the package arrive yesterday or today",
    "we could try the new taco place near the park",
    "the meeting notes are in the shared folder",
    "I left the charger in the other bag",
    "the plants need water before we leave",
]
MEDIA_SENTENCES = [
    "previously the crew had lost contact with the northern station",
    "the storm front reaches the coast by early evening",
    "after the break we return to the quarter final",
    "nobody had opened that door in thirty years",
    "the committee will vote on the proposal next week",
    "stay with us for the full results at the top of the hour",
    "she told him the letter never arrived",
    "the river rose two metres overnight according to the service",
]
WINDOWS = [((8, 10), (9, 30)), ((11, 0), (14, 5)), ((14, 40), (16, 20)), ((18, 30), (21, 0))]
TEMPLATES = {
    # name: ffmpeg aevalsrc expression (mono 16 kHz): syllable-rate bursts of
    # noise at different levels; "hush" is recorded near-silence.
    "talk": "0.35*(random(0)*2-1)*gt(sin(2*PI*3.1*t)+0.3*sin(2*PI*0.21*t),0.1)",
    "talk2": "0.22*(random(0)*2-1)*gt(sin(2*PI*2.4*t)+0.6*sin(2*PI*0.13*t),0.25)",
    "quiet": "0.05*(random(0)*2-1)*gt(sin(2*PI*1.7*t),0.4)",
    "hush": "0.002*(random(0)*2-1)",
}


def encode_templates(work: Path) -> dict[str, bytes]:
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg not found")
    out = {}
    for name, expr in TEMPLATES.items():
        dst = work / f"{name}.ogg"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
             f"aevalsrc=exprs='{expr}':s=16000:d={CHUNK_S}", "-ac", "1", "-c:a", "libopus",
             "-b:a", "24k", str(dst)],
            check=True,
        )
        out[name] = dst.read_bytes()
    return out


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write_json(path: Path, obj) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, indent=1).encode()
    path.write_bytes(data)
    return data


def transcript(rng: random.Random, chunk_id: str, start_ts: float, ogg_sha: str, day: str,
               seq: int, transcribed_at: float, quiet: bool, media: bool) -> dict:
    two = rng.random() < 0.55
    speakers = [{"index": 0, "name": "Owner", "matched": True, "score": 0.81}]
    if two:
        speakers.append({"index": 1, "name": "Speaker 2", "matched": False, "score": 0.31})
    if media:
        # Voices from a screen: nobody the system knows, talking until the chunk is full.
        speakers = [{"index": i, "name": f"Speaker {i + 1}", "matched": False, "score": 0.3} for i in (0, 1)]
    t, words, turns = rng.uniform(0.5, 3.0), [], []
    n_sent = 99 if media else 1 if quiet else rng.randint(3, 7)
    for _ in range(n_sent):
        if t > CHUNK_S - 5:
            break
        spk = rng.choice([s["index"] for s in speakers])
        sent = rng.choice(MEDIA_SENTENCES if media else SENTENCES)
        t0 = t
        for w in sent.split():
            d = rng.uniform(0.18, 0.42)
            words.append({"text": w, "start": round(t, 2), "end": round(t + d, 2), "speaker": spk})
            t += d + rng.uniform(0.02, 0.12)
        if turns and turns[-1]["speaker"] == spk:
            turns[-1]["text"] += " " + sent
            turns[-1]["end"] = round(t, 2)
        else:
            turns.append({"speaker": spk, "start": round(t0, 2), "end": round(t, 2), "text": sent})
        t += rng.uniform(0.3, 1.5) if media else rng.uniform(0.6, 4.0)
    doc = {
        "version": 1, "id": chunk_id, "device": DEVICE, "date": day,
        "session_id": SESSION, "seq": seq, "source": "pendant",
        "start_ts": start_ts, "audio_seconds": CHUNK_S, "ogg_sha256": ogg_sha,
        "transcribed_at": transcribed_at,
        "model": {"label": "Parakeet TDT 0.6B v3 (synthetic)", "id": "stt", "service": "synthetic",
                  "speaker_encoder": "synthetic", "speaker_threshold": 0.6, "enrolled": True},
        "speakers": speakers, "turns": turns, "words": words,
    }
    if media:
        doc["media"] = {"probable": True}
    # Taps on the pendant, as seconds from the chunk start (README, "Bookmarks"). The app files a tap
    # made in silence under the next chunk and one made just after the last packet under the chunk
    # that ended (LiveSession.pendingBookmarks and gapTolerance), so offsets also fall outside the audio.
    # Most marked chunks carry one tap. The cycle also holds one before the audio, one past it and two
    # close together: the cases the day sheet and the reader's waveform have to place.
    if turns and seq % BOOKMARK_EVERY == 0:
        first = round(turns[0]["start"] + 1.0, 2)
        late = round(turns[-1]["start"] - 0.4, 2) if len(turns) > 1 else round(first + 30.0, 2)
        shapes = [[first], [-12.5, late], [first], [late, CHUNK_S + 1.2], [first],
                  [first, round(first + 2.5, 2)]]
        doc["bookmarks"] = shapes[seq // BOOKMARK_EVERY % len(shapes)]
    return doc


def render_md(doc: dict) -> str:
    names = {s["index"]: s["name"] for s in doc["speakers"]}
    lines = [f"# {doc['id']}", ""]
    for turn in doc["turns"]:
        at = datetime.fromtimestamp(doc["start_ts"] + turn["start"], TZ).strftime("%H:%M:%S")
        lines.append(f"**{names.get(turn['speaker'], 'Unknown')}** [{at}]: {turn['text']}")
    lines += ["", f"_Machine transcript ({doc['model']['label']}); Spanish may appear as English._", ""]
    return "\n".join(lines)


def media_chunks(starts: list[float], untranscribed: set[float]) -> set[float]:
    """The chunk starts to mark as probably media: transcribed chunks inside the film that follow
    one another for MEDIA_MIN_S or longer. A shorter stretch stays unmarked, as the worker leaves it."""
    marked: set[float] = set()
    run: list[float] = []

    def close() -> None:
        if len(run) * CHUNK_S >= MEDIA_MIN_S:
            marked.update(run)
        run.clear()

    for st in starts:
        local = datetime.fromtimestamp(st, TZ)
        if st in untranscribed or not MEDIA_FROM <= (local.hour, local.minute) < MEDIA_TO:
            close()
            continue
        if run and st - run[-1] != CHUNK_S:
            close()
        run.append(st)
    close()
    return marked


def build(root: Path, days: int, now: float, seed: int) -> dict:
    rng = random.Random(seed)
    data = root / "data"
    if data.exists():
        shutil.rmtree(data)
    with tempfile.TemporaryDirectory() as tmp:
        audio_t = encode_templates(Path(tmp))
    today = datetime.fromtimestamp(now, TZ).date()
    starts: list[float] = []
    for back in range(days - 1, -1, -1):
        d = today - timedelta(days=back)
        for (h0, m0), (h1, m1) in WINDOWS:
            if back >= 2 and rng.random() < 0.4:
                continue
            t = datetime(d.year, d.month, d.day, h0, m0, tzinfo=TZ).timestamp()
            end = datetime(d.year, d.month, d.day, h1, m1, tzinfo=TZ).timestamp()
            while t + CHUNK_S <= min(end, now - 90):
                starts.append(t)
                t += CHUNK_S
    t = max(starts[-1] + CHUNK_S if starts else now - 3600, now - 40 * 60)
    while t + CHUNK_S <= now - 30:
        starts.append(t)
        t += CHUNK_S
    starts = sorted(set(starts))

    manifests: dict[str, dict] = {}
    archive: dict[str, dict] = {}
    waiting = set(starts[-5:])
    failed = {starts[len(starts) // 2]}
    media = media_chunks(starts, waiting | failed)
    counts = {"transcribed": 0, "waiting": 0, "failed": 0, "media": len(media)}
    for seq, st in enumerate(starts):
        utc = datetime.fromtimestamp(st, timezone.utc)
        day = utc.strftime("%Y-%m-%d")
        stem = f"{utc:%H%M%S}_{SESSION[:8]}_{seq:06d}"
        chunk_id = f"{DEVICE}_{stem}"
        kind = rng.choices(["talk", "talk2", "quiet", "hush"], [5, 4, 2, 1])[0]
        if st in media:
            kind = "talk"  # a screen keeps talking: the same steady sound for the whole run
        ogg = audio_t[kind]
        meta = {"device_id": DEVICE, "session_id": SESSION, "seq": seq, "start_ts": st,
                "source": "pendant", "received_at": st + CHUNK_S + rng.uniform(2, 40),
                "body_bytes": len(ogg) + 120, "packets": 3000, "audio_seconds": CHUNK_S,
                "ogg_sha256": sha256(ogg)}
        if st in waiting or st in failed:
            area = "inbox" if st in waiting else "failed"
            d = data / area / DEVICE / day
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{stem}.ogg").write_bytes(ogg)
            write_json(d / f"{stem}.json", meta)
            counts["waiting" if st in waiting else "failed"] += 1
            continue
        tat = st + CHUNK_S + rng.uniform(300, 1800)
        doc = transcript(rng, chunk_id, st, sha256(ogg), day, seq, tat, kind in ("quiet", "hush"), st in media)
        (data / "audio" / day).mkdir(parents=True, exist_ok=True)
        (data / "audio" / day / f"{chunk_id}.ogg").write_bytes(ogg)
        tdir = data / "transcripts" / day
        doc_bytes = write_json(tdir / f"{chunk_id}.json", doc)
        (tdir / f"{chunk_id}.md").write_text(render_md(doc))
        manifests.setdefault(day, {"version": 1, "chunks": {}})["chunks"][chunk_id] = {
            "ogg_sha256": doc["ogg_sha256"], "audio_seconds": CHUNK_S,
            "transcript_sha256": sha256(doc_bytes), "words": len(doc["words"]),
            "speakers": len(doc["speakers"]), "model": doc["model"]["label"]}
        if st < now - 3 * 3600:
            fid = lambda: "4_z" + rng.randbytes(12).hex()  # noqa: E731
            archive.setdefault(day, {"chunks": {}})["chunks"][chunk_id] = {
                "device": DEVICE,
                "ogg": {"name": f"{DEVICE}/{day}/{rng.randbytes(16).hex()}.ogg.hpke",
                        "plain_sha256": doc["ogg_sha256"], "fileId": fid(), "uploaded_at": tat + 600},
                "transcripts": [{"name": f"{DEVICE}/{day}/{rng.randbytes(16).hex()}.json.hpke",
                                 "plain_sha256": sha256(doc_bytes), "fileId": fid(),
                                 "uploaded_at": tat + 600}]}
        counts["transcribed"] += 1
    for day, m in manifests.items():
        write_json(data / "transcripts" / day / "_manifest.json", m)
    for day, a in archive.items():
        write_json(data / "archive" / f"{day}.json", a)
    write_json(data / "inbox" / ".heartbeat" / f"{DEVICE}.json", {
        "device": DEVICE, "sent_at": now - 120, "capturing": True, "journal_chunks": 2,
        "journal_bytes": 412000, "battery": 63, "received_at": now - 118})
    return {"root": str(data), "chunks": len(starts), **counts}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", type=Path)
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--now", type=float, default=None)
    a = ap.parse_args()
    print(json.dumps(build(a.root, a.days, a.now or time.time(), a.seed)))


if __name__ == "__main__":
    main()
