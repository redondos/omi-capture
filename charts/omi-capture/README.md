# omi-capture Helm chart

Deploys the server side of omi-capture on Kubernetes: the upload endpoint (`ingest`), the
transcription `worker`, the `dashboard`, and optionally the off-site `archive` jobs and the
end-to-end `canary`. What each process does is in [`server/README.md`](../../server/README.md).

```sh
helm install omi charts/omi-capture -n omi -f my-values.yaml
```

Objects are named after the release: with release `omi` you get `omi-ingest`, `omi-worker`,
`omi-dashboard`, `omi-archiver`, `omi-archive-verify`, `omi-archive-delete` and `omi-canary`.

## Before you install

1. **Images.** None are published. Build and push both to a registry your cluster can pull from,
   then set `image.server` and `image.dashboard`:
   ```sh
   docker build --platform linux/amd64 -t registry.example.com/omi-capture-server:0.10.0 server/
   docker build --platform linux/amd64 -t registry.example.com/omi-capture-dashboard:0.10.0 dashboard/
   ```
2. **Speech-to-text.** Set `worker.speechUrl` to a service that answers both
   `/v1/audio/transcriptions` and `/v1/audio/diarization`
   ([server/README.md, "Speech-to-text"](../../server/README.md#speech-to-text)).
3. **Secrets.** Create them in the release namespace; the chart only references them by name
   ([server/README.md, "Secrets"](../../server/README.md#secrets)):
   `omi-ingest` (HPKE key, one token per device, plus `device-canary` for the canary),
   `omi-dashboard` (session key, enrollment token), and for the archive `omi-archive-b2`
   (write-only B2 key) and `omi-archive-b2-delete` (delete-only key).
4. **Storage.** Every process mounts one ReadWriteMany volume at `/data`, writable by uid 10001.
   Set `persistence.existingClaim`, or let the chart create `<release>-data`
   (`persistence.storageClass`, `persistence.size`); a chart-created claim is kept on uninstall.
5. **Hostname.** `ingress.hosts` lists the hostnames; the first one is also the dashboard's passkey
   origin unless you set `dashboard.origins` and `dashboard.rpId`. The default annotations are for
   ingress-nginx; put TLS in `ingress.tls` or terminate it in front.

## Main values

| Key | Default | Meaning |
|---|---|---|
| `image.server`, `image.dashboard` | `omi-capture-server`, `omi-capture-dashboard`, tag = appVersion | Your built images |
| `timezone` | `UTC` | IANA zone that defines a day for transcripts and the dashboard |
| `persistence.existingClaim` | empty | Use your own claim instead of creating one |
| `worker.speechUrl` | `http://speech:8001` | Speech-to-text service |
| `worker.modelLabel` | `unknown` | Written into every transcript |
| `worker.transcriptNote` | empty | Appended to each transcript's footer |
| `worker.batchInterval` | `1800` | Seconds between inbox drains |
| `worker.relabelBatch` | `60` | Relabel diarizations before the backfill rests |
| `worker.relabelRest` | `420` | Seconds without speech calls between relabel batches; above the speech idle unload timeout |
| `dashboard.prometheusUrl` | empty | Status, battery history and alerts in the dashboard |
| `ingress.enabled`, `ingress.className`, `ingress.hosts`, `ingress.tls` | on, empty, `omi.example.com`, none | Routes `/v2/chunks` and `/v2/heartbeat` to ingest and the rest to the dashboard |
| `archive.enabled`, `archive.bucket`, `archive.publicKey` | off | B2 archive; `publicKey` is the owner's X25519 key (base64) |
| `archive.delete.suspend` | `true` | Unsuspend once `omi-archive-b2-delete` exists |
| `canary.enabled`, `canary.ingestPublicKey`, `canary.url` | off, -, ingest Service | Hourly synthetic upload checked through to its transcript |
| `metrics.podMonitor.enabled`, `metrics.prometheusRule.enabled` | off | Prometheus Operator scrape config and generic alerts |
| `commonAnnotations` | `{}` | Added to every object, e.g. GitOps sync options |

Everything else, including resources, probes' targets and security contexts, is in
[`values.yaml`](values.yaml). [`ci/all-on-values.yaml`](ci/all-on-values.yaml) turns every
component on, with placeholder keys.

## After install

Pair the phone: the server URL, the ingest public key
(`kubectl -n omi exec deploy/omi-ingest -- python /app/ingest.py pubkey`) and the device token
([Pairing](../../README.md#pairing)). Then open the dashboard on the same hostname and enroll a
passkey with the enrollment token.

Nothing in the chart restricts network traffic. Allow ingest and the dashboard from your ingress
controller, the worker to the speech service, the archive jobs to B2 over HTTPS, the canary to
wherever `canary.url` points, and Prometheus to port 9090 of ingest and the worker; deny the rest.
