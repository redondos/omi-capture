<script lang="ts">
  import Icon from '../components/Icon.svelte';
  import { ago, bytes, clock, dateShort, duration, localDate, plural } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import type { Status } from '../lib/types';

  let { status }: { status: Status } = $props();

  const tz = $derived(status.tz);
  const metrics = $derived(status.sources.prometheus === 'ok');
  const nas = $derived(status.storage);
  const archive = $derived(status.storage.archive);
  const delay = $derived(status.delay);
  const pipeline = $derived(status.pipeline);
  const total = $derived(nas.audio_bytes + nas.transcripts_bytes + nas.inbox_bytes);
  const verified = $derived(metrics ? archive.verify_ok : null);

  function when(ts: number | null): string {
    if (ts === null) return 'unknown';
    const date = localDate(ts, tz);
    const day = date === live.today ? 'today' : dateShort(date);
    return `${day} ${clock(ts, tz)}, ${ago(live.now - ts)}`;
  }
</script>

<div class="page">
  <header>
    <h1>Storage</h1>
    <p>What sits on the NAS, how fresh the B2 archive is, and how the pipeline keeps up.</p>
  </header>

  {#if !metrics}
    <p class="notice">
      <Icon name="warn" />Metrics unavailable: Prometheus did not answer, so archive times, batch
      times and alerts are not known right now.
    </p>
  {/if}

  <div class="ledger">
    <section>
      <h2>NAS</h2>
      <dl>
        <div><dt>Audio</dt><dd>{bytes(nas.audio_bytes)}</dd></div>
        <div><dt>Transcripts</dt><dd>{bytes(nas.transcripts_bytes)}</dd></div>
        <div><dt>Inbox, waiting for a batch</dt><dd>{bytes(nas.inbox_bytes)}</dd></div>
        <div class="total"><dt>Total</dt><dd>{bytes(total)}</dd></div>
      </dl>
    </section>

    <section>
      <h2>B2 archive</h2>
      <dl>
        <div><dt>Last run</dt><dd>{when(archive.last_run_at)}</dd></div>
        <div><dt>Last verify</dt><dd>{when(archive.last_verify_at)}</dd></div>
        <div>
          <dt>Verify result</dt>
          {#if verified === null}
            <dd>unknown</dd>
          {:else if verified}
            <dd><Icon name="check" />passed</dd>
          {:else}
            <dd class="bad-text"><Icon name="warn" />failed</dd>
          {/if}
        </div>
        <div>
          <dt>Pending objects</dt>
          <dd>{archive.pending_objects ?? 'unknown'}</dd>
        </div>
      </dl>
    </section>

    <section>
      <h2>Deletions</h2>
      <dl>
        <div>
          <dt>Archived copies waiting for the next B2 job</dt>
          <dd>{status.deletions.pending_b2}</dd>
        </div>
      </dl>
    </section>

    <section>
      <h2>Speak-to-transcript delay, last 24 h</h2>
      <dl>
        <div>
          <dt>Median</dt>
          <dd>{delay.median_s === null ? 'no sample' : duration(delay.median_s)}</dd>
        </div>
        <div>
          <dt>90th percentile</dt>
          <dd>{delay.p90_s === null ? 'no sample' : duration(delay.p90_s)}</dd>
        </div>
        <div><dt>Sample</dt><dd>{plural(delay.sample, 'chunk')}</dd></div>
      </dl>
    </section>

    <section>
      <h2>Pipeline</h2>
      <dl>
        <div>
          <dt>Failed chunks</dt>
          {#if pipeline.failed_chunks > 0}
            <dd class="warn-text">
              <Icon name="warn" />{pipeline.failed_chunks}, quarantined on the NAS
            </dd>
          {:else}
            <dd>0</dd>
          {/if}
        </div>
        <div>
          <dt>Waiting chunks</dt>
          <dd>
            {pipeline.waiting_chunks}{#if pipeline.waiting_chunks > 0}, {duration(
                pipeline.waiting_audio_s,
              )} of audio{/if}
          </dd>
        </div>
      </dl>
    </section>
  </div>
</div>

<style>
  .notice {
    max-width: 44rem;
    margin-bottom: var(--s5);
  }

  .ledger {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(19rem, 1fr));
    gap: var(--s7) var(--s8);
  }

  h2 {
    padding-bottom: var(--s2);
    border-bottom: 1px solid var(--ink);
    font-size: var(--t3);
    letter-spacing: 0;
  }

  dl {
    margin: 0;
  }

  dl div {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--s4);
    padding: var(--s2) 0;
    border-bottom: 1px solid var(--rule-soft);
  }

  dt {
    color: var(--ink-2);
  }

  dd {
    display: inline-flex;
    align-items: center;
    gap: var(--s1);
    text-align: right;
  }

  .total :is(dt, dd) {
    color: var(--ink);
    font-weight: 600;
  }
</style>
