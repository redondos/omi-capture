# Omi dashboard API contract (v1)

The Svelte app (`dashboard/web`) and the Python API (`dashboard/api`) both
follow this file. JSON over HTTPS, same origin, under `/api`. Timestamps are
Unix seconds (float). Local days are in the viewer's time zone: the app sends
the browser's IANA zone on every request as `X-Omi-TZ: Europe/Madrid`, and the
API cuts days in it and echoes it as `tz`. Without the header, or with one the
API does not know, it uses its own `OMI_TZ` (`America/New_York` below). The
app formats every clock time and date in the echoed `tz`. The NAS stores by
UTC date, the API converts.

Every endpoint except `/api/auth/*` needs a session cookie (`omi_session`,
HttpOnly, Secure, SameSite=Strict). Without it: `401 {"error":"auth"}` and the
app shows the sign-in screen. Errors are `{"error": "<code>", "detail": "..."}`.
Mutating requests need the header `X-Omi-CSRF: 1` (SameSite + custom header).

Chunk ids are opaque to the app: `<UTC date>.<worker chunk id>`, e.g.
`2026-12-01.a1b2c3d4_140512_9f8e7d6c_000123` (URL-safe as is).

## Status: `GET /api/status`

```json
{
  "now": 1796223434.0,
  "tz": "America/New_York",
  "device": {
    "id": "a1b2c3d4",
    "heartbeat": {"sent_at": 0, "received_at": 0, "capturing": true,
                  "journal_chunks": 2, "journal_bytes": 412000, "battery": 63},
    "battery_24h": [[1796140000, 81], [1796140300, 80]]
  },
  "pipeline": {
    "waiting_chunks": 5, "waiting_audio_s": 300.0, "oldest_waiting_s": 1080.0,
    "failed_chunks": 0, "last_batch_at": 1796222000.0, "next_batch_at": 1796223800.0,
    "transcribe_now_pending": false
  },
  "delay": {"median_s": 1020.0, "p90_s": 1790.0, "sample": 214},
  "storage": {
    "audio_bytes": 4100000000, "transcripts_bytes": 52000000, "inbox_bytes": 1200000,
    "archive": {"last_run_at": 0, "last_verify_at": 0, "verify_ok": true, "pending_objects": 0}
  },
  "deletions": {"pending_b2": 0},
  "alerts": [{"name": "OmiDeviceSilent", "severity": "warning", "summary": "...", "since": 0}],
  "sources": {"prometheus": "ok"}
}
```

- `device` is `null` when no heartbeat was ever stored; `heartbeat.battery` is
  `null` when the pendant was not connected. `battery_24h` may be `[]`.
- `sources.prometheus` is `"unavailable"` when Prometheus did not answer; then
  `battery_24h`, `alerts`, `last_batch_at`, `next_batch_at`, `archive.*`
  timestamps are `null`/`[]`. The UI says so rather than showing "all clear".
- `delay`: speak-to-transcript, `transcribed_at - (start_ts + audio_seconds)`,
  over chunks transcribed in the last 24 h. `median_s` is `null` with `sample: 0`.

## Day sheet: `GET /api/day/{YYYY-MM-DD}`

```json
{
  "date": "2026-12-01", "tz": "America/New_York",
  "start_ts": 0, "end_ts": 0, "now": 0,
  "bucket_s": 30,
  "hours": [{"hour": 0, "start_ts": 0, "trace": [null, 0.0, 0.42]}],
  "chunks": [{"id": "a1b2c3d4_140512_9f8e7d6c_000123", "start_ts": 0, "audio_seconds": 60.0,
              "state": "transcribed", "words": 112,
              "speakers": [{"name": "Speaker 1", "matched": false}],
              "bookmarks": [12.4], "media": false}],
  "gaps": [{"start_ts": 0, "end_ts": 0, "cause": "phone_away"}],
  "totals": {"chunks": 214, "audio_seconds": 12840.0, "words": 18200, "waiting": 5}
}
```

- `hours` always has 24 entries; each `trace` has `3600 / bucket_s` = 120
  values. `null` = nothing recorded in that bucket (blank paper); a number
  0..1 = loudness (RMS, log-scaled, 1 = loud speech); 0 = recorded silence
  (flat line). Buckets after `now` are `null`.
- `state`: `transcribed` | `waiting` (in the inbox, not yet transcribed) |
  `failed` (quarantined). `words`/`speakers` are `null` unless transcribed.
- `chunks[].bookmarks`: the chunk's bookmarks, the same values as in the chunk
  response below: seconds from the chunk's `start_ts`, ascending, `[]` when
  there are none and for `waiting`/`failed` chunks. An offset can be negative
  or greater than `audio_seconds`; the sheet marks each at `start_ts + offset`
  and leaves out one that falls outside the day.
- `chunks[].media`: `true` when omi-worker marked the chunk as probably media
  (TV, a film, a podcast) with `"media": {"probable": true}` in its transcript:
  the chunk is part of a run of back-to-back chunks, at least 10 minutes long,
  in which every speaker is unknown and no pause is longer than 2 s. `false`
  for every other chunk, `waiting` and `failed` ones included.
- `gaps`: stretches of 5 min or more with no recording inside the day so far.
  `cause`: `not_capturing` (the app said it was not capturing),
  `phone_away` (no heartbeat reached the server), `unknown`.
- `404 {"error":"no_day"}` for malformed dates; a valid date with no data
  returns empty `chunks` and all-null traces.

## Days: `GET /api/days?from=YYYY-MM-DD&to=YYYY-MM-DD`

At most 62 days. Newest first.

```json
{"days": [{"date": "2026-12-01", "chunks": 214, "audio_seconds": 12840.0, "words": 18200,
           "waiting": 5, "failed": 0, "coverage": [0.0, 0.0, 0.5, 1.0]}]}
```

`coverage`: 24 values, fraction of each hour with recording (for mini sheets).

## Chunk: `GET /api/chunks/{id}`

```json
{
  "id": "...", "date": "2026-12-01", "start_ts": 0, "audio_seconds": 60.0,
  "state": "transcribed", "transcribed_at": 0, "model": {"label": "Parakeet TDT 0.6B v3"},
  "speakers": [{"index": 0, "name": "Speaker 1", "matched": false}],
  "turns": [{"speaker": 0, "start": 0.0, "end": 4.2, "text": "..."}],
  "bookmarks": [12.4],
  "media": false,
  "envelope": [0.1, 0.4],
  "archived": true
}
```

- `turns[].start/end` are seconds from `start_ts`. `envelope`: one loudness
  value per second of audio (same scale as `trace`).
- `bookmarks`: moments the owner marked with a single tap on the pendant, as
  seconds from `start_ts`, ascending. `[]` when the chunk has none. An offset
  can be negative (a tap made in silence is filed under the next chunk) or
  greater than `audio_seconds` (a tap just after the last packet); the reader
  shows it at `start_ts + offset` and plays from the nearest audio.
- `media`: the same flag as `chunks[].media` on the day sheet: `true` only for
  a chunk omi-worker marked as probably media.
- For `waiting`/`failed` chunks `turns`, `speakers`, `model`, `transcribed_at`
  are `null`, `bookmarks` is `[]` and `media` is `false`; `envelope` is still
  present.
- `404 {"error":"no_chunk"}`; `410 {"error":"deleted"}` after deletion.

## Audio: `GET /api/chunks/{id}/audio`

`audio/ogg` (Opus). Supports `Range` (206). `Cache-Control: private, no-store`.

## Search: `GET /api/search?q=...&limit=50&before=YYYY-MM-DD`

Case- and accent-insensitive substring match over turn text, newest first,
starting the day before `before` (default: tomorrow). Scans at most 60 days
per call; `next_before` continues the scan. A page always ends at a day
boundary, so it may hold more than `limit` results (the rest of that day).

```json
{"results": [{"chunk_id": "...", "date": "2026-12-01", "start_ts": 0,
              "turn_start": 12.4, "speaker": "Speaker 1",
              "snippet": "...the dive trip dates...", "match": [4, 18]}],
 "next_before": "2026-10-02", "truncated": false}
```

`match` is `[start, end)` into `snippet`. `q` shorter than 2 chars: `400`.

## Delete: `DELETE /api/chunks/{id}`

Header `X-Omi-Confirm: <id>` must equal the id (the UI sends it after the
confirmation dialog). Removes the audio, transcript `.json`/`.md` and any
inbox/failed copy from the NAS now, and records a tombstone so the worker
never transcribes it and the B2 delete job removes the archived copies.

```json
{"id": "...", "nas": "deleted", "removed": ["audio/2026-12-01/....ogg"],
 "b2": "queued", "snapshots_note": "NAS snapshots keep a copy until they expire."}
```

`b2`: `queued` (archived copies will be deleted by the next B2 job run) or
`not_archived`.

## Transcribe now: `POST /api/transcribe-now`

`202 {"requested_at": 0}`. The worker picks it up within its scan interval
(about a minute) and runs a batch at once. `pipeline.transcribe_now_pending`
stays true until it does.

## Voices: `GET /api/voices`, `POST /api/voices/enroll`, `POST /api/voices/remove`

Voice prints are learned and stored by omi-worker; the dashboard only queues
requests (`control/voice/<id>.json`) and reads the answers. Responses never
carry embeddings.

- `GET /api/voices` -> `{names: [{name, prints, sources: [{chunk, speaker, added_at}]}],
  pending: [{id, op, name, requested_at}], results: [{id, op, status: "ok"|"error",
  reason, name, prints, not, dropped, finished_at}] (newest 20), relabel: {total, checked, changed,
  failed, done, started_at, finished_at} | null}`.
- `POST /api/voices/enroll` `{chunk: <id>, speaker: <int index>, name: <1-40 chars>}`
  -> 202 `{request: <32 hex>}`. 400 when the chunk is not transcribed, the speaker
  index is not in it, `speaker` is not an integer, or the name is empty or too long;
  404 unknown chunk; 410 deleted chunk. Poll `GET /api/voices` until `results`
  holds the request id.
  With `not: <name>` it corrects a recognized speaker (the X next to the name in
  the reader): `not` must be the name that speaker carries now, with `matched`
  true, and differ from `name`, else 400. omi-worker then drops every print of
  `not` that matches this voice at the speaker threshold (the prints that named
  it), removing the name when none is left, before it stores the print under
  `name`. The result carries `not` and `dropped` (prints removed). Like remove,
  a correction needs a sign-in from the last 15 minutes (`403 reauth`).
- `POST /api/voices/remove` `{name[, chunk]}` -> 202 `{request}`. Needs a sign-in
  from the last 15 minutes (`403 reauth`), like delete.

## Auth: `/api/auth/*`

- `GET /api/auth/state` -> `{"session": false, "enrolled": {"passkeys": 1, "totp": true}, "enrollment_open": false}`.
  `enrollment_open` is true only while no passkey exists (first run).
- `POST /api/auth/enroll/begin` `{"token": "..."}` (or an active session to add
  another passkey) -> WebAuthn `PublicKeyCredentialCreationOptions` JSON
  (base64url fields, as `PublicKeyCredential.parseCreationOptionsFromJSON` takes).
- `POST /api/auth/enroll/finish` `{"credential": <toJSON()>, "label": "iPhone"}`
  -> `{"ok": true, "totp": {"secret": "BASE32", "uri": "otpauth://..."} | null}`
  and a session cookie. `totp` is returned once, at first enrollment, and is
  active only after `POST /api/auth/totp/confirm {"code": "123456"}`.
- `POST /api/auth/login/begin` -> `PublicKeyCredentialRequestOptions` JSON.
- `POST /api/auth/login/finish` `{"credential": <toJSON()>}` -> `{"ok": true}` + cookie.
- `POST /api/auth/totp/login` `{"code": "123456"}` -> `{"ok": true}` + cookie.
  5 failures in 15 min locks TOTP for 15 min: `429 {"error":"locked","retry_after":900}`.
- `POST /api/auth/logout` -> `{"ok": true}`.
- `GET /api/passkeys` (session) -> `{"passkeys": [{"label": "iPhone", "created_at": 0}]}`.

Sessions last 12 h, sliding up to 7 days. Deleting needs a sign-in within the
last 15 min, else `403 {"error":"reauth"}`; the UI then asks for the passkey
again and retries.
