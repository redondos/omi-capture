<script lang="ts">
  import { untrack } from 'svelte';
  import MiniSheet from '../components/MiniSheet.svelte';
  import { ApiError, api, describe } from '../lib/api';
  import { addDays, count, dateShort, duration, plural } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import { dayHref } from '../lib/router.svelte';
  import type { DaySummary } from '../lib/types';

  const SPAN = 30;

  let days = $state<DaySummary[] | null>(null);
  let problem = $state<string | null>(null);

  const to = $derived(live.today);
  const from = $derived(addDays(to, 1 - SPAN));

  async function load(first: string, last: string): Promise<void> {
    problem = null;
    try {
      days = (await api.days(first, last)).days;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      problem = describe(e);
    }
  }

  $effect(() => {
    const [first, last] = [from, to];
    untrack(() => void load(first, last));
  });
</script>

<div class="page">
  <header>
    <h1>Days</h1>
    <p>
      Last {SPAN} days, {dateShort(from)} to {dateShort(to)}. Each sheet has one line per hour; its
      length is the share of that hour with a recording.
    </p>
  </header>

  {#if days}
    <ol class="grid">
      {#each days as d (d.date)}
        <li>
          <a href={dayHref(d.date === to ? null : d.date)}>
            <h2>{dateShort(d.date)}{#if d.date === to}<span>today</span>{/if}</h2>
            <MiniSheet coverage={d.coverage} />
            {#if d.chunks === 0}
              <p>No recordings</p>
            {:else}
              <p>{plural(d.chunks, 'chunk')}, {duration(d.audio_seconds)}</p>
              <p>{count(d.words)} words</p>
              {#if d.waiting || d.failed}
                <p class="open">
                  {#if d.waiting}<span>{d.waiting} waiting</span>{/if}
                  {#if d.failed}<span class="warn-text">{d.failed} failed</span>{/if}
                </p>
              {/if}
            {/if}
          </a>
        </li>
      {/each}
    </ol>
  {:else if problem}
    <p role="alert">{problem}</p>
    <button class="btn" onclick={() => load(from, to)}>Try again</button>
  {:else}
    <p class="muted" aria-busy="true">Loading the last {SPAN} days…</p>
  {/if}
</div>

<style>
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(9.5rem, 1fr));
    gap: var(--s6) var(--s5);
  }

  a {
    display: grid;
    gap: var(--s1);
    padding: var(--s2);
    margin: calc(-1 * var(--s2));
    border-radius: var(--r);
  }

  a:hover {
    background: var(--hover);
  }

  h2 {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    font-size: var(--t3);
    letter-spacing: 0;
  }

  h2 span,
  p {
    color: var(--ink-2);
    font-size: var(--t2);
    font-weight: 400;
  }

  .open {
    display: flex;
    gap: var(--s2);
  }

  a :global(.mini) {
    margin: var(--s1) 0;
    border-block: 1px solid var(--rule);
    background: var(--paper);
  }

  .page > .btn {
    margin-top: var(--s3);
  }

  @media (max-width: 720px) {
    .grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: var(--s5) var(--s4);
    }
  }
</style>
