# Server

The receiving end of omi-capture: one Python image that runs four processes, plus the dashboard
in `../dashboard/`. Everything here is standard-library HTTP and `pyhpke`; the image build runs the
whole test suite and fails on any failure.

| Process | Command | Runs as | Does |
|---|---|---|---|
| ingest | `python /app/ingest.py` (default) | long-running, 1 replica | The phone's upload endpoint: `POST /v2/chunks` and `POST /v2/heartbeat` on port 8080. Opens and checks each sealed chunk, writes it to `inbox/` as Ogg Opus plus a JSON sidecar, answers with a MAC'd ack. Has no read or list route |
| worker | `python /app/worker.py` | long-running, 1 replica | Every `OMI_BATCH_INTERVAL` (30 min) sends new chunks to the speech-to-text service, joins words to speakers, names enrolled voices, and files `audio/`, `transcripts/` and a daily manifest |
| canary | `python /app/canary.py --url ... --token-file ... --pubkey ... --canary-dir ...` | scheduled (e.g. hourly) | Uploads `canary.ogg` (two synthetic voices, 13.6 s) as device `canary` and waits for its transcript: an end-to-end check of ingest, storage, worker and speech-to-text |
| archiver | `python /app/archiver.py archive`, `verify`, `delete` | scheduled (hourly, daily, daily) | Optional. Uploads every chunk and transcript, sealed to a public key whose private half you keep offline, to a Backblaze B2 bucket; `verify` checks the bucket against its records; `delete` removes what you deleted in the dashboard |

`client.py` is a manual test client: it seals and uploads a chunk exactly as the app does.

## Build

```sh
docker build -t <registry>/omi-server:<tag> server/
docker build -t <registry>/omi-dashboard:<tag> dashboard/
```

Build for the cluster's architecture (`--platform linux/amd64` from an Apple Silicon Mac). Both
builds run their test suites and fail on any failure. To deploy on Kubernetes, use the Helm chart in
[`charts/omi-capture/`](../charts/omi-capture/README.md).

## What else you need

| Need | Requirement |
|---|---|
| Speech-to-text | An HTTP endpoint for the worker (`OMI_SPEECH_URL`), see [Speech-to-text](#speech-to-text). The one hard dependency |
| Shared storage | One directory mounted at `/data` by ingest, worker, dashboard and archiver, writable by uid 10001. On Kubernetes: a ReadWriteMany volume (NFS works). Grows by about 14 MB per hour of audio, plus transcripts |
| HTTPS in front | A reverse proxy with TLS for one hostname: `POST /v2/chunks` and `POST /v2/heartbeat` go to ingest `:8080`, every other path to the dashboard `:8080`. Allow 4 MiB request bodies. The phone must reach it from wherever you are; the reference setup puts Cloudflare Access with a service token in front, which the app supports |
| Secrets | See [Secrets](#secrets) |
| Optional | A B2 bucket for the archiver; Prometheus scraping ingest and worker on `:9090/metrics` (the dashboard's status strip reads it through `OMI_PROM_URL`) |

## Speech-to-text

The worker makes two multipart requests per chunk to `OMI_SPEECH_URL`, both with
`model=$OMI_SPEECH_MODEL` and the chunk as an Ogg Opus file:

1. `POST /v1/audio/transcriptions` with `response_format=verbose_json` and
   `timestamp_granularities[]=word` and `segment`: the OpenAI-compatible transcription API, with
   word timestamps.
2. `POST /v1/audio/diarization` with `include_speaker_profiles=true`: speaker turns
   (`segments` with start, end and a speaker index) and one embedding per speaker
   (`speaker_profiles`), as LocalAI serves it.

Both are required. A plain Whisper server (faster-whisper, whisper.cpp, speaches) answers the first
only; without diarization the worker reports the service unavailable and retries until it appears.

The reference setup, measured working, is [LocalAI](https://github.com/mudler/LocalAI) v4.12.1 with
the `parakeet-cpp` backend (`quay.io/go-skynet/local-ai-backends:v4.12.1-gpu-nvidia-cuda-12-parakeet-cpp`)
on an NVIDIA GPU, about 1.8 GB of VRAM while loaded. One model config serves both endpoints:

```yaml
# models/stt.yaml in LocalAI's models directory
name: stt
backend: parakeet-cpp
known_usecases: [transcript, diarization]
options:
  - vad:true                      # without it the backend crashes on audio past ~6 min
  - vad_model:parakeet-cpp/silero-vad-f16.gguf
  - diarization_model:parakeet-cpp/nemotron-3-diarization-q8_0.gguf
  - speaker_model:voice-detect/wespeaker-resnet34-voxceleb.gguf
parameters:
  model: parakeet-cpp/tdt-0.6b-v3-f16.gguf
```

The weights are on Hugging Face: `mudler/parakeet-cpp-gguf` (Parakeet TDT 0.6B v3, Silero VAD,
Sortformer diarization) and `mudler/voice-detect-gguf` (WeSpeaker ResNet34). Set
`VOICEDETECT_DEVICE=cpu` on LocalAI: in v4.12.1 the speaker encoder crashes the backend on CUDA,
and on CPU it takes about 0.3 s per chunk. Parakeet covers 25 European languages and detects the
language itself.

Speaker embeddings are biometric data of everyone recorded. Keep the diarization endpoint
reachable by the worker alone, and keep LocalAI's request logging off.

## Settings

| Variable | Default | Used by |
|---|---|---|
| `OMI_DATA` | `/data` | worker, archiver, dashboard |
| `OMI_INBOX` | `/data/inbox` | ingest |
| `OMI_SECRETS_DIR` | `/etc/omi` | ingest |
| `OMI_PORT`, `OMI_OPS_PORT` | `8080`, `9090` | ingest (API, metrics), worker (metrics) |
| `OMI_SPEECH_URL` | `http://speech:8001` | worker |
| `OMI_SPEECH_MODEL` | `stt` | worker: the model id sent to the speech service |
| `OMI_MODEL_LABEL` | `unknown` | worker: written into each transcript, e.g. `parakeet-tdt-0.6b-v3` |
| `OMI_BATCH_INTERVAL` | `1800` | worker: seconds between batches, so the speech model can unload |
| `OMI_SPEAKER_THRESHOLD` | `0.5` | worker: cosine similarity needed to name a speaker |
| `OMI_RELABEL_BATCH` | `60` | worker: diarizations the relabel backfill makes before it rests |
| `OMI_RELABEL_REST` | `420` | worker: seconds without any speech call before the next relabel batch; keep it above the speech idle unload timeout (below) |
| `OMI_TRANSCRIPT_NOTE` | unset | worker: appended to each transcript's footer, e.g. a known limit of the model for your language |
| `OMI_TZ` | `UTC` | worker, dashboard: the zone that defines a "day" |
| `OMI_ARCHIVE_PUBKEY` | required | archiver: base64 X25519 public key |
| `OMI_B2_BUCKET`, `OMI_B2_SECRETS` | `omi-archive`, `/etc/omi-b2` | archiver |
| `OMI_DASH_ORIGINS`, `OMI_DASH_RP_ID` | `https://omi.example.com`, `omi.example.com` | dashboard: your hostname, for passkeys |
| `OMI_DASH_SECRETS`, `OMI_PROM_URL` | `/etc/omi-dashboard`, unset | dashboard |

### Relabel pacing

Naming a voice makes the worker re-check older transcripts, one diarization each, newest first
(`speakers/relabel.json`; metrics `omi_worker_relabel_total`, `omi_worker_relabel_remaining`,
`omi_worker_relabel_resting`). LocalAI's parakeet-cpp backend (v4.12.1) keeps about 10 MB of
anonymous memory per diarization and returns it only when its idle watchdog unloads the backend
(`LOCALAI_WATCHDOG_IDLE_TIMEOUT`, 5 min in the speech chart). A backfill that never pauses keeps the
backend loaded and its memory growing until the kernel kills it.

So the backfill runs `OMI_RELABEL_BATCH` diarizations, then waits until `OMI_RELABEL_REST` seconds
have passed since the worker's last speech call of any kind; only then does the backend count as
unloaded and the next batch starts. `OMI_RELABEL_REST` must exceed the idle timeout plus the
watchdog's check interval: 420 s against 300 s. The batch size sets the peak: a fresh backend
loads at about 1.3 GiB and reached 2.2 GiB after ~5 min of back-to-back calls, so 60 calls stay
near 2.5 GiB, about 3 GiB with a live batch in the same window. The batch count and the time of
the last call are kept in `relabel.json`, so a restart or a new voice name does not skip a rest.
Live chunks and voice requests are not paced; they run before the backfill on every scan, and
the rest counts from their calls too.

A failed speech call (5xx, a dropped connection, a cut-off response) never marks a transcript as
checked or counts a chunk attempt: the worker backs off (1, 2, 4 ... min, at most
`OMI_BATCH_INTERVAL`) and retries the same work.

## Secrets

Mounted as files.

| Directory | File | Content |
|---|---|---|
| `/etc/omi` (ingest) | `hpke-private-key` | 32 random bytes as hex (`openssl rand -hex 32`). `python ingest.py pubkey` prints the public key the app needs |
| | `device-<id>` | One per device, at least 32 characters (`openssl rand -hex 32`). The app's pairing uses id `iphone`; the canary uses `canary`. It is the HPKE pre-shared key and never travels in a request |
| `/etc/omi-b2` (archiver) | `key-id`, `application-key` | A B2 application key scoped to the bucket, without delete rights; the `delete` job gets its own key that has them |
| `/etc/omi-dashboard` | `session-key` | At least 32 random bytes as hex |
| | `enrollment-token` | Lets you enroll the first passkey |

For the archive key pair, generate it on a machine you trust and keep the private half offline:

```sh
python -c "from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey as K; \
from cryptography.hazmat.primitives import serialization as s; import base64; k=K.generate(); \
print('private', base64.b64encode(k.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())).decode()); \
print('public ', base64.b64encode(k.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)).decode())"
```

## Storage layout

Under `/data`:

| Path | Written by | Holds |
|---|---|---|
| `inbox/<device>/<date>/` | ingest | New chunks (`.ogg` + `.json` sidecar), until the worker files them; `inbox/.heartbeat/` the last heartbeat per device |
| `audio/<date>/`, `transcripts/<date>/` | worker | Filed audio; transcripts as `.json` (words, speakers, bookmarks) and `.md`, plus `_manifest.json` per day |
| `failed/`, `canary/` | worker | Quarantined chunks (refused by the speech service, or failed 3 times); canary results (kept 7 days) |
| `speakers/` | worker | Enrolled voice prints (`registry.json`), written only on your request from the dashboard |
| `control/`, `deletions/`, `dashboard/` | dashboard | Requests to the worker (enroll a voice, transcribe now), deletion tombstones honoured by worker and archiver, sign-in state |
| `archive/` | archiver | Records of what is in the bucket |

## Upload contract v2

What the app and ingest agree on; `wire.py` is the reference implementation.

- `POST /v2/chunks`, header `Omi-Device: <device id>`, body `application/octet-stream`, at most
  4 MiB. No authorization header.
- Body = HPKE `enc` (32 bytes) || ciphertext. HPKE PSK mode, DHKEM(X25519, HKDF-SHA256),
  HKDF-SHA256, ChaCha20-Poly1305, `info` = `omi-ingest/v2`, `aad` = `omi-chunk`, `psk` = the device
  token, `psk_id` = the device id. A body sealed without the token does not open.
- Plaintext = `OMI2` || u32be header length || header JSON || (u16be length || Opus packet)*,
  16 kHz mono, exactly as the pendant sent it. Header:
  `{"v":2,"device_id":"iphone","session_id":"<uuid4>","seq":0,"start_ts":<unix s>,"codec":"opus","source":"live"|"offline","bookmarks":[<unix s>,...]}`.
- `201 {"ack":"<session>/<seq>","result":"stored","mac":"<base64>"}`, or `200` with
  `"result":"duplicate"` for a retry. `mac` is keyed with the HPKE exporter secret
  `export("omi-ack/v2", 32)`, so nobody on the path can forge it; the app deletes a chunk only when
  it verifies. `400` bad chunk, `401` unknown device or wrong token, `413` too large.
- `POST /v2/heartbeat` is sealed the same way under `omi-heartbeat/v2` / `omi-heartbeat`, with
  `{sent_at, capturing, journal_chunks, journal_bytes, battery?, charging?}`.
