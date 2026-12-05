<script lang="ts">
  import { clock, clockSeconds, dateShort, mmss, plural } from '../lib/format';
  import { gapSentence } from '../lib/gaps';
  import type { Chunk, Day, DayChunk, DeleteResult } from '../lib/types';
  import ChunkView from './ChunkView.svelte';
  import DeleteDialog from './DeleteDialog.svelte';
  import Icon from './Icon.svelte';

  let {
    day,
    hour,
    maxHour,
    chunkId,
    seek,
    play,
    open,
    onhour,
    onchunk,
    onclose,
    ondeleted,
    onplayed,
  }: {
    day: Day;
    hour: number;
    maxHour: number;
    chunkId: string | null;
    seek: number | null;
    play: number | null;
    /** On a phone the reader covers the day only while this is true. */
    open: boolean;
    onhour: (hour: number) => void;
    onchunk: (id: string) => void;
    onclose: () => void;
    ondeleted: (result: DeleteResult) => void;
    onplayed: () => void;
  } = $props();

  const PHONE = '(max-width: 720px)';

  let hideSilent = $state(true);
  let deleting = $state<Chunk | null>(null);
  let list = $state<HTMLElement | null>(null);
  let closeButton = $state<HTMLButtonElement | null>(null);

  const tz = $derived(day.tz);
  const start = $derived(
    day.hours.find((h) => h.hour === hour)?.start_ts ?? day.start_ts + hour * 3600,
  );
  const chunks = $derived(
    day.chunks.filter((c) => c.start_ts >= start && c.start_ts < start + 3600),
  );
  const silent = $derived(chunks.filter(isSilent).length);
  const shown = $derived(
    hideSilent ? chunks.filter((c) => !isSilent(c) || c.id === chunkId) : chunks,
  );
  const gaps = $derived(day.gaps.filter((g) => g.start_ts < start + 3600 && g.end_ts > start));

  function isSilent(c: DayChunk): boolean {
    return c.state === 'transcribed' && !c.words;
  }

  $effect(() => {
    if (chunkId) list?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest' });
  });

  $effect(() => {
    if (open && window.matchMedia(PHONE).matches) closeButton?.focus();
  });

  function onkeydown(e: KeyboardEvent): void {
    if (e.key === 'Escape' && open && !deleting && window.matchMedia(PHONE).matches) onclose();
  }
</script>

<svelte:window {onkeydown} />

<aside class="reader" class:open aria-label="Selected hour">
  <header>
    <div class="title">
      <h2><time>{clock(start, tz)}–{clock(start + 3600, tz)}</time></h2>
      <p>
        {dateShort(day.date)}, {plural(chunks.length, 'chunk')}{#if silent}, {silent} silent{/if}
      </p>
    </div>
    <button
      class="btn icon"
      aria-label="Previous hour"
      disabled={hour <= 0}
      onclick={() => onhour(hour - 1)}
    >
      <Icon name="left" />
    </button>
    <button
      class="btn icon"
      aria-label="Next hour"
      disabled={hour >= maxHour}
      onclick={() => onhour(hour + 1)}
    >
      <Icon name="right" />
    </button>
    <button class="btn icon close" aria-label="Back to the sheet" bind:this={closeButton} onclick={onclose}>
      <Icon name="close" />
    </button>
  </header>

  {#each gaps as gap (gap.start_ts)}
    <p class="gapnote"><Icon name="warn" />{gapSentence(gap, tz)}</p>
  {/each}

  <div class="tools">
    <h3>Chunks</h3>
    {#if silent}
      <label><input type="checkbox" bind:checked={hideSilent} />Hide {silent} silent</label>
    {/if}
  </div>

  {#if shown.length}
    <div class="cols" aria-hidden="true">
      <span>Start</span><span>Length</span><span>Speakers</span><span class="r">Words</span><span
        >State</span
      >
    </div>
    <ul class="list" class:short={chunkId !== null} bind:this={list}>
      {#each shown as c (c.id)}
        <li>
          <button
            class="chunk"
            aria-current={c.id === chunkId ? 'true' : undefined}
            onclick={() => onchunk(c.id)}
          >
            <time>{clockSeconds(c.start_ts, tz)}</time>
            <span class="num">{mmss(c.audio_seconds)}</span>
            <span class="who">
              {#if c.speakers?.length}
                {#each c.speakers as s, i (i)}{i ? ', ' : ''}<span class:stranger={!s.matched}
                    >{s.name}</span
                  >{/each}
              {:else if c.state === 'transcribed'}
                <span class="stranger">no speech</span>
              {/if}
            </span>
            <span class="num r">{c.words ?? ''}</span>
            <span class="state {c.state}">
              {#if c.state === 'failed'}<Icon name="warn" />{/if}{c.state}
            </span>
          </button>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="none">
      {chunks.length
        ? `All ${chunks.length} chunks in this hour are silent.`
        : 'No chunks in this hour.'}
    </p>
  {/if}

  {#if chunkId}
    {#key chunkId}
      <ChunkView
        id={chunkId}
        {tz}
        {seek}
        {play}
        ondelete={(chunk) => (deleting = chunk)}
        {onplayed}
      />
    {/key}
  {:else if shown.length}
    <p class="none">Select a chunk to read or play it.</p>
  {/if}

  <DeleteDialog chunk={deleting} {tz} onclose={() => (deleting = null)} {ondeleted} />
</aside>

<style>
  .reader {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    padding: 0 var(--s6);
    overflow-y: auto;
    overscroll-behavior: contain;
    border-left: 1px solid var(--rule);
    background: var(--paper-raised);
  }

  header {
    position: sticky;
    top: 0;
    z-index: 2;
    display: flex;
    align-items: center;
    gap: var(--s2);
    padding: var(--s3) 0;
    background: var(--paper-raised);
  }

  .title {
    min-width: 0;
    margin-right: auto;
  }

  .title p {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .close {
    display: none;
  }

  .gapnote {
    display: flex;
    align-items: center;
    gap: var(--s2);
    padding-bottom: var(--s2);
    color: var(--amber-ink);
    font-size: var(--t2);
  }

  .tools {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-height: var(--ctl);
  }

  .tools label {
    display: flex;
    align-items: center;
    gap: var(--s2);
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .cols,
  .chunk {
    display: grid;
    grid-template-columns: 4.75rem 2.75rem minmax(0, 1fr) 2.75rem 5.25rem;
    align-items: center;
    gap: var(--s2);
    padding: 0 var(--s2);
  }

  .cols {
    flex: none;
    height: var(--s6);
    border-bottom: 1px solid var(--rule);
    color: var(--ink-2);
    font: 500 var(--t1) / 1 var(--sans);
  }

  .list {
    flex: none;
  }

  .list.short {
    max-height: calc(7 * var(--ctl));
    overflow-y: auto;
    overscroll-behavior: contain;
    border-bottom: 1px solid var(--rule);
  }

  .chunk {
    width: 100%;
    height: var(--ctl);
    border-bottom: 1px solid var(--rule-soft);
    font-size: var(--t2);
  }

  .chunk:hover {
    background: var(--hover);
  }

  .chunk[aria-current] {
    background: var(--sel);
    font-weight: 500;
  }

  .chunk:focus-visible {
    outline-offset: calc(-1 * var(--s0));
  }

  .r {
    text-align: right;
  }

  .who {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .stranger,
  .state {
    color: var(--ink-2);
  }

  .state {
    display: inline-flex;
    align-items: center;
    gap: var(--s1);
  }

  .state.waiting {
    color: var(--pen-ink);
  }

  .state.failed {
    color: var(--amber-ink);
  }

  .list:not(.short) {
    margin-bottom: var(--s4);
  }

  .none {
    padding: var(--s4) 0;
    color: var(--ink-2);
  }

  @media (max-width: 720px) {
    .reader {
      position: fixed;
      inset: 0;
      z-index: 30;
      padding: 0 var(--s4);
      border-left: 0;
      visibility: hidden;
      opacity: 0;
      transform: translateY(var(--s7));
      transition:
        transform var(--slow) var(--ease-out),
        opacity var(--fast),
        visibility 0s linear var(--slow);
    }

    .reader.open {
      visibility: visible;
      opacity: 1;
      transform: none;
      transition:
        transform var(--slow) var(--ease-out),
        opacity var(--fast);
    }

    .close {
      display: inline-flex;
    }

    .cols,
    .chunk {
      grid-template-columns: 4.75rem 2.5rem minmax(0, 1fr) 2.5rem 3.5rem;
    }

    .state.transcribed {
      visibility: hidden;
    }
  }
</style>
