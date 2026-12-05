<script lang="ts">
  import { api, describe } from '../lib/api';
  import { ago, clock, duration, plural, roughly, until } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import type { Status } from '../lib/types';
  import Icon from './Icon.svelte';
  import Sparkline from './Sparkline.svelte';

  let { status }: { status: Status } = $props();

  const STALE_AFTER_S = 30 * 60;
  const SILENT_AFTER_S = 2 * 3600;

  const metrics = $derived(status.sources.prometheus === 'ok');
  const beat = $derived(status.device?.heartbeat ?? null);
  const age = $derived(beat ? Math.max(0, live.now - beat.received_at) : 0);
  const stale = $derived(beat !== null && beat.capturing && age > STALE_AFTER_S);
  const silent = $derived(stale && age > SILENT_AFTER_S);
  const series = $derived(status.device?.battery_24h ?? []);
  const pipeline = $derived(status.pipeline);
  const critical = $derived(status.alerts.some((a) => a.severity === 'critical'));

  let requesting = $state(false);
  let requestProblem = $state<string | null>(null);
  let alertsOpen = $state(false);
  let alertsCell = $state<HTMLElement | null>(null);

  async function transcribeNow(): Promise<void> {
    requesting = true;
    requestProblem = null;
    try {
      await api.transcribeNow();
      await live.refresh();
    } catch (e) {
      requestProblem = describe(e);
    } finally {
      requesting = false;
    }
  }

  function batteryLabel(): string {
    const values = series.map(([, percent]) => percent);
    return `Battery over the last 24 hours: lowest ${Math.min(...values)}%, highest ${Math.max(...values)}%, now ${values.at(-1)}%`;
  }

  function dismissAlerts(e: MouseEvent): void {
    if (alertsOpen && !alertsCell?.contains(e.target as Node)) alertsOpen = false;
  }
</script>

<svelte:window
  onclick={dismissAlerts}
  onkeydown={(e) => {
    if (e.key === 'Escape') alertsOpen = false;
  }}
/>

<section class="strip" aria-label="Capture health">
  <ul class="cells">
    <li class="pendant">
      <small>Pendant</small>
      <div class="v">
        {#if !beat}
          <b>No heartbeat yet</b>
        {:else if stale}
          <b>Unknown</b>
          <span>last seen {beat.battery === null ? 'not connected' : 'connected'}</span>
        {:else if beat.battery === null}
          <b>Not connected</b>
        {:else}
          <b>Connected</b>
          <span>{beat.capturing ? 'capturing' : 'not capturing'}</span>
        {/if}
      </div>
    </li>

    <li class="heartbeat" class:warn={stale && !silent} class:bad={silent}>
      <small><span class="wide">Phone heartbeat</span><span class="narrow">Heartbeat</span></small>
      <div class="v">
        {#if !beat}
          <b>None received</b>
        {:else if stale}
          <b><Icon name="warn" />{silent ? 'Silent' : 'Stale'}</b>
          <span>{ago(age)}</span>
        {:else}
          <b>{ago(age)}</b>
          {#if !beat.capturing}<span>not capturing</span>{/if}
        {/if}
      </div>
    </li>

    <li class="battery">
      <small>Battery<span class="wide">, last 24 h</span></small>
      <div class="v">
        <b>{beat && beat.battery !== null ? `${beat.battery}%` : 'No reading'}</b>
        {#if series.length > 1}
          <Sparkline
            points={series}
            from={status.now - 86_400}
            to={status.now}
            label={batteryLabel()}
          />
        {:else if !metrics}
          <span>metrics unavailable</span>
        {/if}
      </div>
    </li>

    <li class="waiting">
      <small>Waiting</small>
      <div class="v">
        <b>{plural(pipeline.waiting_chunks, 'chunk')}</b>
        {#if pipeline.waiting_chunks > 0 && pipeline.oldest_waiting_s}
          <span class="wide">oldest {roughly(pipeline.oldest_waiting_s)}</span>
        {/if}
        {#if pipeline.failed_chunks > 0}
          <a class="chip" href="#/storage"><Icon name="warn" />{pipeline.failed_chunks} failed</a>
        {/if}
      </div>
    </li>

    <li class="batch">
      <small>Next batch</small>
      <div class="v">
        {#if pipeline.transcribe_now_pending}
          <b>Requested</b>
          <span>starts within about a minute</span>
        {:else if !metrics || pipeline.next_batch_at === null}
          <b>Metrics unavailable</b>
        {:else}
          <b>{until(pipeline.next_batch_at - live.now)}</b>
          <span><time>{clock(pipeline.next_batch_at, status.tz)}</time></span>
        {/if}
      </div>
      <button
        class="btn primary"
        onclick={transcribeNow}
        disabled={requesting || pipeline.transcribe_now_pending}
      >
        {pipeline.transcribe_now_pending ? 'Pending' : 'Transcribe now'}
      </button>
      {#if requestProblem}<p class="problem bad-text" role="alert">{requestProblem}</p>{/if}
    </li>

    <li class="alerts" bind:this={alertsCell}>
      <small>Alerts</small>
      <div class="v">
        {#if !metrics}
          <b>Metrics unavailable</b>
          <span>alerts not known</span>
        {:else if status.alerts.length === 0}
          <b>None</b>
        {:else}
          <button
            class="chip"
            class:bad={critical}
            aria-expanded={alertsOpen}
            aria-controls="alerts-panel"
            onclick={() => (alertsOpen = !alertsOpen)}
          >
            <Icon name="warn" />{plural(status.alerts.length, 'alert')}
          </button>
        {/if}
      </div>
      {#if alertsOpen}
        <ul class="panel" id="alerts-panel" aria-label="Active alerts">
          {#each status.alerts as alert (alert.name + alert.since)}
            <li>
              <b class="num">{alert.name}</b>
              <span class="severity">{alert.severity}</span>
              <p>{alert.summary}</p>
              <small>
                since <time>{clock(alert.since, status.tz)}</time>, {duration(
                  live.now - alert.since,
                )}
              </small>
            </li>
          {/each}
        </ul>
      {/if}
    </li>
  </ul>
</section>

<style>
  .strip {
    flex: none;
    border-bottom: 1px solid var(--rule);
    background: var(--paper-band);
  }

  .cells {
    display: flex;
    min-height: var(--strip);
  }

  .cells > li {
    display: grid;
    align-content: center;
    gap: var(--hair);
    min-width: 0;
    padding: var(--s2) var(--s4);
    border-right: 1px solid var(--rule);
    white-space: nowrap;
  }

  .cells > li:first-child {
    padding-left: var(--s5);
  }

  .cells > li:last-child {
    position: relative;
    flex: 1;
    justify-content: start;
    border-right: 0;
  }

  small {
    color: var(--ink-2);
    font-size: var(--t1);
  }

  .v {
    display: flex;
    align-items: center;
    gap: var(--s2);
    min-height: var(--s5);
  }

  b {
    display: inline-flex;
    align-items: center;
    gap: var(--s1);
    font-weight: 600;
  }

  .v span {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .warn {
    background: var(--amber-wash);
  }

  .warn :is(small, b, .v span) {
    color: var(--amber-ink);
  }

  .bad {
    background: var(--pen-wash);
  }

  .bad :is(small, b, .v span) {
    color: var(--pen-ink);
  }

  .cells > .batch {
    grid-template-columns: auto auto;
    column-gap: var(--s3);
  }

  .batch .btn {
    grid-area: 1 / 2 / 3 / 3;
    align-self: center;
  }

  .problem {
    grid-column: 1 / -1;
    font-size: var(--t1);
    white-space: normal;
  }

  button.chip {
    cursor: pointer;
  }

  .narrow {
    display: none;
  }

  .panel {
    position: absolute;
    top: calc(100% + var(--s1));
    left: var(--s4);
    z-index: 20;
    display: grid;
    gap: var(--s3);
    width: min(24rem, calc(100vw - 2 * var(--s3)));
    padding: var(--s3) var(--s4);
    border: 1px solid var(--rule-strong);
    border-radius: var(--r);
    background: var(--paper-raised);
    white-space: normal;
  }

  .panel li {
    display: grid;
    grid-template-columns: 1fr auto;
    gap: var(--s0) var(--s3);
  }

  .panel p,
  .panel small {
    grid-column: 1 / -1;
  }

  .severity {
    color: var(--amber-ink);
    font-size: var(--t2);
  }

  @media (max-width: 720px) {
    .cells {
      display: grid;
      grid-template-columns: repeat(8, minmax(0, 1fr));
      grid-template-areas:
        'pendant pendant heartbeat heartbeat battery battery alerts alerts'
        'waiting waiting waiting batch batch batch batch batch';
      min-height: 0;
    }

    .cells > li,
    .cells > li:first-child {
      align-content: start;
      padding: var(--s1) var(--s2);
      border-bottom: 1px solid var(--rule);
      white-space: normal;
    }

    .wide {
      display: none;
    }

    .narrow {
      display: inline;
    }

    .cells > li:first-child,
    .cells > .waiting {
      padding-left: var(--s3);
    }

    .pendant {
      grid-area: pendant;
    }

    .heartbeat {
      grid-area: heartbeat;
    }

    .battery {
      grid-area: battery;
    }

    .cells > .alerts {
      grid-area: alerts;
      position: static;
      border-right: 0;
    }

    .waiting {
      grid-area: waiting;
      border-bottom: 0;
    }

    .cells > .batch {
      grid-area: batch;
      border-right: 0;
      border-bottom: 0;
    }

    .cells > .waiting,
    .cells > .batch {
      align-content: center;
      border-bottom: 0;
    }

    .v {
      flex-wrap: wrap;
      gap: 0 var(--s1);
    }

    .strip {
      position: relative;
    }

    .panel {
      top: 100%;
      left: var(--s3);
      right: var(--s3);
      width: auto;
    }
  }
</style>
