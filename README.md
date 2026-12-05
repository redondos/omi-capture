# omi-capture

**Your Omi pendant, without Omi's cloud.** An iOS app that pulls audio from an
[Omi](https://www.omi.me) pendant over Bluetooth, keeps it in a journal on the phone, and uploads it,
end-to-end encrypted, to a server you run. There it is transcribed, archived, and browsable in a
private web dashboard.

The official Omi app does not work without Omi's cloud. This one talks to the pendant directly, and
your audio goes nowhere but your own server.

- **Live and offline audio.** Streams what the pendant hears, and copies what it recorded on its own
  storage while the phone was away (firmware 3.0.19).
- **Runs unattended.** Captures with the phone locked; when iOS ends the app, iOS relaunches it for
  the pendant. A force-quit, which iOS will not undo, posts a warning.
- **Never loses audio to a bad network.** A chunk leaves the phone only after the server proves it
  stored it, with an acknowledgement that nobody else can forge. Until then it waits and retries.
- **Encrypted past the TLS edge.** Chunks are sealed with HPKE to the server's key. A CDN or reverse
  proxy in between can neither read them nor inject fake ones.
- **Bookmarks.** Tap the pendant once to mark a moment; the transcript and the dashboard show it.

<p align="center">
  <img src="dashboard/web/screenshots/today-chunk-1440x900-dark.png" width="100%" alt="Today: the day's helicorder and a chunk's transcript, dark">
</p>
<p align="center">
  <img src="dashboard/web/screenshots/days-1440x900-light.png" width="62%" alt="Days: the last 30 days, light">
  <img src="dashboard/web/screenshots/today-sheet-390x844-dark.png" width="17%" alt="Today on a phone, dark">
  <img src="dashboard/web/screenshots/search-390x844-light.png" width="17%" alt="Search on a phone, light">
</p>
<p align="center">
  <img src="App/screenshots/status-capturing-light.png" width="24%" alt="The iOS app capturing from the pendant, light">
  <img src="App/screenshots/status-upload-dark.png" width="24%" alt="The iOS app's upload and journal status, dark">
</p>

Every screenshot uses invented data. The dashboard shows a day as a helicorder, one line per hour,
with the selected recording's transcript and player beside it (`bun run dev:mock`, note the
"synthetic sample" badge). The app's status screen is shown capturing, and further down, its upload
and journal state.

## How it works

```mermaid
flowchart TB
  pendant(["Omi pendant"]) -- "Bluetooth LE: Opus audio" --> app["iOS app<br/>60 s chunks on the phone"]
  app -- "HTTPS: HPKE-sealed chunks" --> proxy
  browser(["You, in a browser"]) -- "passkey" --> proxy

  subgraph server ["Your server"]
    proxy["HTTPS reverse proxy"]
    proxy -- "/v2/chunks, /v2/heartbeat" --> ingest["ingest"]
    proxy -- "all other paths" --> dashboard["dashboard"]
    ingest --> storage[("shared storage")]
    dashboard <--> storage
    worker["worker"] <--> storage
    storage --> archiver["archiver"]
  end

  worker -- "transcribe, diarize" --> stt["speech-to-text<br/>LocalAI + Parakeet"]
  archiver -- "encrypted copy" --> bucket[("Backblaze B2")]
```

1. **Pendant to phone.** The app connects over Bluetooth Low Energy, sets the pendant's clock, and
   writes the Opus packets it streams into 60-second chunk files. It also copies recordings the
   pendant made while out of range.
2. **Phone to server.** Each chunk is sealed with HPKE (X25519, ChaCha20-Poly1305) to the server's
   public key, using a per-device secret as the pre-shared key, so only this phone can produce valid
   chunks. The secret itself is never sent. The server answers with an acknowledgement MAC'd under
   the same session, and only then does the phone delete the chunk. Uploads use a background
   `URLSession`, so they finish while the app is suspended. A heartbeat every few minutes lets the
   server alert when the phone goes quiet.
3. **On the server.** An **ingest** service verifies and stores chunks and heartbeats. A
   **transcription worker** turns new audio into timestamped transcripts with speaker labels,
   through a separate speech-to-text service. An **archiver** keeps a verified off-site copy. The
   **dashboard** (Svelte web app plus a small Python API, signed in with a passkey) reads the same
   storage to show each day's recordings, play them, search transcripts and delete what you choose.

The reference deployment runs the server side on a single-node Kubernetes cluster, behind
Cloudflare Access for the phone's off-LAN uploads, with NFS storage and Prometheus alerts.

**What is in this repository:** the iOS app (`App/`, `Sources/OmiCaptureKit/`), the server
(`server/`: ingest, worker, canary, archiver, one image), the dashboard (`dashboard/`) and a Helm
chart that deploys both on Kubernetes (`charts/omi-capture/`).

## Run your own server

[`server/README.md`](server/README.md) has the details: build commands, settings, secrets, the
storage layout and the upload contract; [`charts/omi-capture/`](charts/omi-capture/README.md)
deploys it on Kubernetes. Besides the two images from this repository you need:

- **A speech-to-text service** the worker can reach at `OMI_SPEECH_URL`, serving both the
  OpenAI-compatible `POST /v1/audio/transcriptions` (with word timestamps) and LocalAI's
  `POST /v1/audio/diarization` (speaker turns and embeddings). A Whisper-only server is not
  enough: diarization is required. The tested setup is LocalAI v4.12.1 with the `parakeet-cpp`
  backend, Parakeet TDT 0.6B v3, Sortformer diarization and a WeSpeaker encoder, on an NVIDIA GPU
  with about 2 GB of VRAM; the model config is in the server README.
- **Shared storage** mounted at `/data` by every server process (on Kubernetes a ReadWriteMany
  volume, e.g. NFS).
- **One HTTPS hostname** that the phone can reach from anywhere, routing `/v2/chunks` and
  `/v2/heartbeat` to ingest and everything else to the dashboard.
- Optionally, a Backblaze B2 bucket for the encrypted off-site archive, and Prometheus for metrics
  and alerts.

In the app, pair with the server by pasting one JSON object: the server URL, its public key, the
device token, and the Cloudflare Access token if you use one (see [Pairing](#pairing)).

## Status

| Milestone | State |
|---|---|
| M1: BLE connect, clock write, live audio to a local journal | built and unit-tested; connects and sets the clock on the owner's pendant (2026-12-02); live audio not yet seen in the journal |
| M2: copy what the pendant recorded while the phone was away | firmware 3.0.19 only; verified on the owner's pendant 2026-12-02 (one recording, 9.7 s, decodes as audio) |
| M3: encrypted chunk upload with acks | built and unit-tested; paired with the live server on 2026-12-02; uploads verified both on the home network and over cellular through Cloudflare Access |
| M4: state restoration, heartbeat, force-quit warning | built and unit-tested 2026-12-02. Restoration verified on the owner's phone (process killed, iOS relaunched it, capture and uploads resumed); uploads go through a background `URLSession`. The heartbeat's server side (`server/ingest.py`) is live since 2026-12-02, and the phone's heartbeats are accepted. The app also reads the pendant's battery and sends it in the heartbeat |
| M5: speaker enrollment recording | not started |

The owner's pendant ran firmware **3.0.19** on 2026-11-20, read over Bluetooth. M1 fits it: it has
the time service, reports codec 21 and frames audio the same way as later versions. The plan wrote
M2 for the ring-buffer commands, which arrived in 3.0.20. On 3.0.19 the pendant's stored audio is a
list of files, and command `0x12`, which later versions read as "advance the ring", deletes a file
there. M2 is therefore written for 3.0.19's file commands and sends storage commands to no other
firmware revision.

Incident, mitigated 2026-12-02: [recordings on the pendant that its firmware deleted](docs/operations/incident-2026-11-20-untimed-recordings.md).
The pendant's clock had never been written, so it deleted at each start what it had recorded.

## What M1 does

- **Connect.** Scan for pendants, choose one once. From then on iOS connects whenever the pendant is
  in range; the request has no timeout. The pendant accepts a single connection, so the official Omi
  app must not be running on any phone nearby.
- **Clock.** On every connect the app writes the phone's time to the pendant (`19B10031`) and reads
  the pendant's clock back (`19B10032`). The pendant stamps what it records offline with this clock.
  Firmware before 3.0.17 has no time service; the app then shows that the clock cannot be set.
- **Live audio.** Once the codec characteristic says Opus, the app subscribes to the audio
  characteristic and writes every Opus packet to the journal.
- **Background.** The app declares the `bluetooth-central` background mode, so capture goes on while
  the phone is locked. After iOS ends it, iOS launches it again for the pendant (M4); after a
  force-quit it stays off until opened.

- **Storage.** Capture stops when the phone has less than 2 GB free, and the app lets go of the
  pendant so that it records to its own storage. Capture starts again once more than 2.5 GB is free.
  Nothing wakes the app while it waits, so it notices the room when it is next opened. No audio is
  deleted to make room.

Nothing removes journal files except a verified upload ack (M3): until the phone is paired, the
journal grows by about 14 MB per hour of audio, up to the storage limit above.

## What M2 does

Only for firmware **3.0.19**. The app sends storage commands to no other firmware revision and says
so on its screen, because the same command bytes mean other things elsewhere.

- **When.** Once live audio flows. A connected pendant stores nothing, and until the app has
  subscribed to live audio it throws away what it hears, so the app subscribes first.
- **What.** The app asks the pendant for its list of recordings and copies them oldest first. A
  recording's bytes go to a file on the phone as they arrive (`journal/offline/`). A transfer that
  was cut off resumes at the next connection, where the phone's copy ends.
- **Who deletes.** On this firmware the pendant deletes a recording by itself as soon as it has
  sent the last byte; the phone cannot confirm first. If the connection drops in that instant, the
  notifications still in flight are lost: up to 20 of 440 bytes, about 2 s of audio at the end of
  that recording. The exception is the recording the pendant is still writing into: the pendant
  keeps it, and the app deletes it once every byte is on the phone's disk.
- **Into the journal.** A recording is turned into chunks only when the pendant no longer lists it.
  Until then its bytes wait in `journal/offline/`, so no audio is copied twice.
- **Times.** The pendant keeps one time per recording, taken from its own clock when it started the
  recording. A chunk's `start_ts` is that time plus the audio before it. The pendant leaves silence
  out, so audio late in a recording can be later than its chunk says, by up to the 30 minutes after
  which the pendant starts a new recording.
- **The pendant's clock.** It has no battery-backed clock. After each power-on it carries on from
  the last time the app wrote, so what it records before the app connects again is dated too early.
  A pendant whose clock was never written marks its recordings as untimed. The app leaves those on
  the pendant and counts them; the pendant deletes them the next time it starts. A recording dated
  before 2025 or more than a day ahead, which the server would refuse, is left there as well.
- **Limits.** The storage rule above holds copying as well. If the pendant stops answering in the
  middle of a transfer, nothing retries until the next connection.

## What M3 does

Upload contract v2 (`server/README.md`, "Upload contract v2").

- **Which.** Every complete chunk in the journal, oldest file first, one at a time, as soon as the
  phone is paired. A newly sealed chunk or bringing the app to the front starts the next round.
- **How.** The file's bytes are sealed with HPKE PSK mode to the server's public key, with the device
  token as the pre-shared key, and posted to `<url>/v2/chunks` with `Omi-Device` (taken from the
  chunk's own header) and the Cloudflare Access service token headers. The device token never
  travels. Redirects are not followed, so a Cloudflare Access refusal cannot look like success.
- **Delete only on a verified ack.** The chunk is deleted only when the answer names exactly this
  session and sequence number, says `stored` or `duplicate`, and its MAC verifies under the HPKE
  exporter secret. Anything else keeps it.
- **Failures.** `400` and `413` move the chunk to `journal/rejected/`, kept and counted on screen;
  the next chunk goes on. `401` stops uploads until the phone is paired again. Everything else
  (network down, `5xx`, a redirect, a reply that does not verify) waits and tries again: 30 s,
  doubling up to 15 min.
- **In the background (M4).** Requests go through a background `URLSession`, so iOS finishes them
  while the app is suspended or after it was ended, and waits for a network. Each request's ack
  key is kept in `journal/acks/` until its answer is checked; an answer that arrives in a later run
  of the app is checked with that key, exactly like a direct one. The next chunk still starts only
  while the app runs. Background sessions follow redirects; a Cloudflare Access login page is not a
  verified ack, so the chunk is kept.

## What M4 does

- **Relaunch.** The Bluetooth central has a restore identifier, and the engine starts with the
  process rather than with a window. When iOS ends the app in the background, it keeps the
  pendant's connection and launches the app again for the pendant's next event; the app takes the
  connection over without reconnecting. Tested 2026-12-02 by killing the process on the owner's
  phone: iOS relaunched it within 20 s, live capture resumed, and a chunk was uploaded.
- **Force-quit.** iOS does not relaunch an app the owner swiped away. If that happens while a
  pendant is chosen, the app posts a notification ("Capture stopped") as it ends; this needs the
  notification permission it asks for at first launch. The Pendant section says not to swipe it
  away.
- **Interruption.** While audio streams, the app records the time every second. A launch that
  finds that mark knows the previous run ended mid-capture and shows when capture stopped, and the
  gap once audio returns.
- **Heartbeat.** At launch, when capture starts or stops, and every 5 min while it runs, the app
  posts `{sent_at, capturing, journal_chunks, journal_bytes}` to `<url>/v2/heartbeat`, sealed like
  a chunk but under its own HPKE labels (`omi-heartbeat/v2`, `omi-heartbeat`). The server raises
  `OmiDeviceSilent` when the last heartbeat said capturing and is over 30 min old (an alert
  rule on `omi_ingest_heartbeat_*`). Turning the pendant off sends `capturing: false`, so that stays quiet.
- **Battery.** The app reads the pendant's standard Battery Level characteristic (`180F`/`2A19`),
  which firmware 3.0.19 notifies every 5 s while connected, and shows it in the Pendant section.
  Each heartbeat carries it as `"battery": <0-100>`; the key is left out while no pendant is
  connected. The firmware powers itself off below 3.5 V. Omi rates the pendant at 10-14 h of
  continuous use. The server stores it and exports
  `omi_ingest_pendant_battery_percent`; the reference setup raises `OmiPendantBatteryLow` below 15%
  while capturing.
- **Charging.** The app also reads the firmware's charging status (settings service `19B10010`,
  characteristic `19B10013`, one byte, notify). On the charger 3.0.19 stops updating the battery level
  (`battery_get_percentage` fails above 4200 mV), so the app shows "Charging" instead of the frozen
  percentage and sends `"charging": true|false` in the heartbeat (left out with no reading). omi-ingest
  0.7.1 exports `omi_ingest_pendant_charging` and keeps the battery alert quiet while charging.
- **Bookmarks.** A single tap on the pendant marks the moment. Firmware 3.0.19 notifies button events
  on `23BA7924`/`23BA7925` (`button.c`: two little-endian int32, event 1 = single tap, sent about
  300 ms after the press, only to a connected app). The app subscribes (it never reads: a read repeats
  the last event), puts the tap's time in the live chunk's header as `"bookmarks": [<unix s>]`, and
  shows `Last bookmark`. The transcript `.md` gets a `**Bookmark** [hh:mm:ss]` line and the dashboard
  reader a marker that plays from there. Taps made while the phone is away are lost. Double tap and
  long press are not used (see `TODO.md`).

### Pairing

The app needs the server's public key, the device token for `iphone` and the Cloudflare Access
service token (`server/README.md`, "Secrets"). The owner runs this on his Mac;
the token goes to the clipboard and is never printed. Universal Clipboard carries it to the phone,
where `Pair with the server` > `Paste from clipboard` > `Save` stores it in the Keychain
(this device only, readable after first unlock).

```sh
pub=$(kubectl -n omi exec deploy/omi-ingest -- python /app/ingest.py pubkey)
read -rs "cfid?Access client id: "; echo; read -rs "cfsecret?Access client secret: "; echo   # zsh
kubectl -n omi get secret omi-ingest -o go-template='{{index .data "device-iphone" | base64decode}}' |
  jq -Rsc --arg pk "$pub" --arg id "$cfid" --arg s "$cfsecret" \
    '{url: "https://omi.example.com", public_key: $pk, device_token: ., access_client_id: $id, access_client_secret: $s}' |
  pbcopy
unset cfid cfsecret
```

After pairing, the `Upload` section should show `Up to date` and a growing `Uploaded since launch`.
`The server does not accept this phone's pairing` means a wrong token or an old public key.
`Refused before reaching the server` means the Cloudflare Access token is missing or wrong.

## Journal

`Application Support/journal/` in the app's container, excluded from device backups.

- One file per chunk: `<session id>_<seq, 6 digits>.chunk`. A chunk still being written has an
  extra suffix: `.part` for live audio, `.copying` for audio from the pendant's storage.
- A file's bytes are the plaintext of upload contract v2:
  `OMI2 | u32be header length | header JSON | (u16be length | Opus packet)*`. Uploading a chunk only
  has to seal the file. Each file names its contract version, so after a contract change the
  uploader can tell which files need a new header.
- A session is one connection's stretch of live audio, or one recording from the pendant's storage;
  `seq` counts its chunks from 0. The header's `source` says which: `live` or `offline`.
- A live chunk's header may carry `bookmarks` (tap times). Taps made while the chunk is open wait in
  `<chunk>.part.bookmarks` and go into the header when it is sealed, so a crash keeps them; a tap made
  in silence, with no chunk open, goes into the next chunk.
- A chunk ends at 60 s of audio, when no audio has arrived for more than 2 s (the pendant's
  microphone sleeps during silence, and a mute stops the stream), or when the connection ends. A
  chunk can therefore be shorter than the contract's 30 to 60 s.
- `start_ts` is the phone's clock when the first packet of a stretch arrived. A chunk that follows
  another without a break starts exactly where that one ended.
- At launch, a `.part` file left by a process that died is sealed with its whole packets, or removed
  when it has none. A `.copying` file is removed: its audio is still in `journal/offline/` and is
  copied again.
- A packet that the ingest service would refuse (it validates the Opus TOC byte) is left out and
  counted, because one such packet would cost the whole chunk at upload.
- A chunk is deleted only after a verified upload ack. One the server refused moves to
  `journal/rejected/` and stays there.

## Layout

```
Package.swift               OmiCaptureKit: all capture logic. Builds for iOS; its tests run on macOS.
Sources/OmiCaptureKit/
Tests/OmiCaptureKitTests/
App/OmiCapture.xcodeproj    The iOS app: one SwiftUI status screen on top of the kit.
App/Sources/
App/Info.plist              Only the background mode; the other keys are build settings.
server/                     The receiving end: ingest, worker, canary, archiver (one image).
dashboard/                  The web dashboard: Svelte app and Python API (one image).
```

## Build and test

Needs Xcode 26. When `xcode-select -p` points at the Command Line Tools, set `DEVELOPER_DIR` as below.

```sh
export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
swift test
xcodebuild -project App/OmiCapture.xcodeproj -scheme OmiCapture \
  -destination 'generic/platform=iOS' CODE_SIGNING_ALLOWED=NO build
```

To run on an iPhone, open `App/OmiCapture.xcodeproj` in Xcode, pick the phone and run. Signing is
automatic. Put your team and bundle id in `App/Local.xcconfig` (gitignored; `App/Signing.xcconfig`
explains the two keys). Without it the project builds unsigned as `com.example.omi-capture`. The simulator has no Bluetooth and shows that instead of a pendant.

As of 2026-11-20 the owner's team is a free developer team. iOS then allows three such apps on a phone, and
each stops launching 7 days after it was built, so daily use needs a paid Apple Developer membership.
The same steps from the command line:

```sh
xcodebuild -project App/OmiCapture.xcodeproj -scheme OmiCapture -showdestinations   # the phone's id
xcodebuild -project App/OmiCapture.xcodeproj -scheme OmiCapture -destination 'id=<phone id>' \
  -allowProvisioningUpdates build
xcrun devicectl list devices                                                        # its identifier
xcrun devicectl device install app --device <identifier> <path to OmiCapture.app>
```

## First run against a pendant

1. Quit the official Omi app on every phone nearby.
2. Scan, then choose the pendant.
3. Expected: status `Capturing`, the firmware revision, `Clock: Set (pendant +0 s against the phone)`,
   and a `Recorded` time that advances while there is sound.
4. `Chunks sealed` goes up after each minute of audio and after each pause.
5. On firmware 3.0.19 a section `Pendant storage` appears: `Copying` while recordings come
   over, then `Nothing left to copy`. `Arrived incomplete` must stay absent; if it shows, the
   pendant sent fewer bytes than it listed, and the firmware notes in this README are wrong
   somewhere. Watch `Lost notifications` under `Live audio` while a copy runs: live audio and the
   copy share the connection.

## Dashboard

`dashboard/` is the owner's private web page for the pipeline (design: `PRODUCT.md` and
`.impeccable/surfaces/dashboard-index-html.md`, "Helicorder Day"). `dashboard/API.md` is the
contract between its two halves:

- `dashboard/web`: Svelte 5 + Vite + TypeScript. Light theme on drum paper, dark theme on smoked
  paper, following the system with an override in Settings. `bun run dev:mock` serves it with
  synthetic data only.
- `dashboard/api`: Python 3.12 stdlib server plus `webauthn`. Reads the NAS share layout
  (`server/README.md`), decodes Opus with libopus for the loudness trace, serves
  audio with Range, searches transcripts, and deletes by tombstone. Owner-only sign-in: passkey
  with a TOTP fallback.

```sh
cd dashboard/api
uv venv -p 3.12 .venv && uv pip install -p .venv/bin/python -r requirements.txt
.venv/bin/python -m unittest test_api                     # 20 tests, needs libopus
.venv/bin/python ../dev/make_synthetic.py /tmp/omi-synth  # invented data, needs ffmpeg
```

`docker build dashboard/` builds the image (it runs svelte-check, the web build and the API
tests); the Helm chart deploys it next to the server.

## Sources for the protocol

- Omi firmware (MIT), `BasedHardware/omi`, `omi/firmware/omi/src/lib/core/transport.c`: the GATT
  layout, the framing of audio notifications (`push_to_gatt`) and the time service. `config.h` has
  the codec id. Checked against the tags `Omi_CV1_v3.0.21`, `Omi_CV1_v3.0.24` and `main`.
- The same repository at tag `Omi_CV1_v3.0.19`, for M2: `src/lib/core/storage.c` (the storage
  commands and the delete after a full read), `src/lib/core/transport.c` (`write_to_storage`, the
  440-byte blocks), `src/sd_card.c` (file names, the 30-minute rotation, what is removed at start)
  and `src/rtc.c` (the clock). Read from source; not yet observed on the pendant.
- Hearloom (`wynn-dev/hearloom`, AGPL-3.0) is the design this app follows. None of its source is
  copied here.
