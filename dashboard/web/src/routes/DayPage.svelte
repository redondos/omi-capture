<script lang="ts">
  import { untrack } from 'svelte';
  import Icon from '../components/Icon.svelte';
  import Reader from '../components/Reader.svelte';
  import Sheet from '../components/Sheet.svelte';
  import { ApiError, api, describe } from '../lib/api';
  import {
    addDays,
    count,
    dateLong,
    dayDiff,
    duration,
    isDate,
    localHour,
    plural,
  } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import { type Route, dayHref, go } from '../lib/router.svelte';
  import type { Day } from '../lib/types';

  let { route }: { route: Extract<Route, { name: 'day' }> } = $props();

  const REFRESH_MS = 60_000;
  const FRESH_HEARTBEAT_S = 30 * 60;
  const WIDE = '(min-width: 721px)';

  let day = $state<Day | null>(null);
  let problem = $state<string | null>(null);
  let wide = $state(window.matchMedia(WIDE).matches);
  // A bookmark picked on the sheet: the chunk to start playing once the reader has it, and from
  // where. It stays out of the route, so a reload or Back restores the position without sound.
  let cue = $state<{ chunk: string; at: number } | null>(null);
  let request = 0;

  const date = $derived(route.date ?? live.today);
  const ahead = $derived(dayDiff(date, live.today));
  const isToday = $derived(ahead === 0);
  const lastChunk = $derived(day?.chunks.at(-1) ?? null);
  // A wide screen always has a reader beside the sheet, so it falls back to the
  // latest hour with chunks; a phone opens the reader only on an explicit pick.
  const hour = $derived(
    route.hour ?? (wide && day && lastChunk ? localHour(lastChunk.start_ts, day.tz) : null),
  );
  const chunk = $derived(day?.chunks.find((c) => c.id === route.chunk) ?? null);
  const failed = $derived(day?.chunks.some((c) => c.state === 'failed') ?? false);
  const media = $derived(day?.chunks.some((c) => c.media) ?? false);
  const gapSeconds = $derived(
    day?.gaps.reduce((sum, g) => sum + (g.end_ts - g.start_ts), 0) ?? 0,
  );
  const capturing = $derived.by(() => {
    const beat = live.status?.device?.heartbeat;
    return !!beat && beat.capturing && live.now - beat.received_at < FRESH_HEARTBEAT_S;
  });

  async function load(target: string, quiet: boolean): Promise<void> {
    const mine = ++request;
    if (!quiet) {
      day = null;
      problem = null;
    }
    try {
      const loaded = await api.day(target);
      if (mine !== request) return;
      day = loaded;
      problem = null;
    } catch (e) {
      if (mine !== request || quiet || (e instanceof ApiError && e.status === 401)) return;
      problem = e instanceof ApiError && e.code === 'no_day' ? 'That date is not valid.' : describe(e);
    }
  }

  $effect(() => {
    const target = date;
    const refreshes = target === live.today;
    untrack(() => void load(target, false));
    if (!refreshes) return;
    const timer = setInterval(() => {
      if (!document.hidden) void load(target, true);
    }, REFRESH_MS);
    return () => clearInterval(timer);
  });

  $effect(() => {
    const media = window.matchMedia(WIDE);
    const update = () => (wide = media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  });

  function hrefFor(target: string): string {
    return dayHref(target === live.today ? null : target);
  }

  function select(h: number, chunkId: string | null, t: number | null = null): void {
    cue = null;
    go(dayHref(route.date, { hour: h, chunk: chunkId, t }), { replace: route.hour !== null });
  }

  function playBookmark(h: number, chunkId: string, at: number): void {
    select(h, chunkId, at);
    cue = { chunk: chunkId, at };
  }

  function pickDate(e: Event): void {
    const value = (e.currentTarget as HTMLInputElement).value;
    if (isDate(value)) go(hrefFor(value));
  }

  function afterDelete(): void {
    go(dayHref(route.date, { hour }), { replace: true });
    void load(date, true);
  }
</script>

<div class="day">
  <section class="pane" aria-label="Day sheet">
    <header class="bar">
      <a class="btn icon" href={hrefFor(addDays(date, -1))} aria-label="Previous day">
        <Icon name="left" />
      </a>
      <h1>
        {#if isToday}
          Today <span>{dateLong(date)}</span>
        {:else}
          {dateLong(date)}
          <span>
            {ahead > 0 ? 'not yet' : ahead === -1 ? 'yesterday' : `${-ahead} days ago`}
          </span>
        {/if}
      </h1>
      {#if ahead >= 0}
        <button class="btn icon" aria-label="Next day" disabled><Icon name="right" /></button>
      {:else}
        <a class="btn icon" href={hrefFor(addDays(date, 1))} aria-label="Next day">
          <Icon name="right" />
        </a>
      {/if}
      <input
        class="field num"
        type="date"
        value={date}
        max={live.today}
        aria-label="Go to date"
        onchange={pickDate}
      />
      <ul class="legend" class:two={media} aria-label="Legend">
        <li>
          <svg viewBox="0 0 24 12"><path d="M0 6.5l2-4 2 7 2-6 2 5 2-4 2 3 2-2 2 1h8" /></svg
          >Transcribed
        </li>
        {#if media}
          <li>
            <svg class="hatch" viewBox="0 0 24 12">
              <path class="media" d="M0 6.5l2-4 2 7 2-6 2 5 2-6 2 7 2-5 2 4 2-5 2 6 2-6 2 3" />
            </svg>Probably media
          </li>
        {/if}
        <li>
          <svg viewBox="0 0 24 12">
            <path class="pen" d="M0 6.5l2-4 2 7 2-6 2 5 2-4 2 3 2-2 2 1h8" />
          </svg>Waiting
        </li>
        <li><svg viewBox="0 0 24 12"><path class="edge" d="M6.5 2v8M17.5 2v8" /></svg>No audio</li>
        {#if failed}
          <li><svg viewBox="0 0 24 12"><path class="fail" d="M0 6.5h24" /></svg>Failed</li>
        {/if}
        <li><svg viewBox="0 0 24 12"><path d="M0 6.5h24" /></svg>Silence</li>
      </ul>
    </header>

    {#if day}
      <Sheet
        {day}
        now={live.now}
        {capturing}
        {hour}
        {chunk}
        onselect={select}
        onbookmark={playBookmark}
      />
      <footer class="foot">
        {#if day.totals.chunks === 0}
          <span>No recordings on this day</span>
        {:else}
          <span>
            {plural(day.totals.chunks, 'chunk')}, {duration(day.totals.audio_seconds)} recorded,
            {count(day.totals.words)} words{#if day.totals.waiting}, {day.totals.waiting} waiting{/if}
          </span>
          <span>
            {day.gaps.length
              ? `${plural(day.gaps.length, 'gap')}, ${duration(gapSeconds)} without audio`
              : 'no gaps'}
          </span>
        {/if}
      </footer>
    {:else if problem}
      <div class="state">
        <p role="alert">{problem}</p>
        <button class="btn" onclick={() => load(date, false)}>Try again</button>
      </div>
    {:else}
      <div class="state" aria-busy="true"><p class="muted">Loading the sheet…</p></div>
    {/if}
  </section>

  {#if day && hour !== null}
    <Reader
      {day}
      {hour}
      maxHour={isToday ? localHour(live.now, day.tz) : 23}
      chunkId={route.chunk}
      seek={route.t}
      play={cue?.chunk === route.chunk ? cue.at : null}
      open={route.hour !== null}
      onhour={(h) => select(h, null)}
      onchunk={(id) => select(hour, id)}
      onclose={() => go(dayHref(route.date), { replace: true })}
      ondeleted={afterDelete}
      onplayed={() => (cue = null)}
    />
  {:else}
    <aside class="idle" aria-label="Selected hour">
      {#if day}<p class="muted">Select an hour on the sheet to list its chunks.</p>{/if}
    </aside>
  {/if}
</div>

<style>
  .day {
    display: grid;
    grid-template-columns: minmax(0, 1fr) clamp(26rem, 38vw, 35rem);
    height: 100%;
  }

  .pane {
    container-type: inline-size;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }

  .bar {
    display: flex;
    flex: none;
    align-items: center;
    gap: var(--s2);
    height: var(--daybar);
    padding: 0 var(--s5);
  }

  h1 {
    margin: 0 var(--s2);
    white-space: nowrap;
  }

  h1 span {
    margin-left: var(--s1);
    color: var(--ink-2);
    font-size: var(--t3);
    font-weight: 400;
    letter-spacing: 0;
  }

  .bar .field {
    flex: none;
  }

  /* One line only: entries that do not fit wrap out of sight instead of being cut. */
  .legend {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 0 var(--s4);
    height: var(--s5);
    min-width: 0;
    overflow: hidden;
    color: var(--ink-2);
    font-size: var(--t2);
    white-space: nowrap;
  }

  /* A day with a media stretch has one entry more, and a second line to hold it. */
  .legend.two {
    height: auto;
    max-height: calc(2 * var(--s5));
  }

  .legend li {
    display: flex;
    align-items: center;
    gap: var(--s2);
    height: var(--s5);
  }

  .legend svg {
    width: var(--s6);
    height: var(--s3);
    fill: none;
    stroke: var(--ink);
    stroke-linejoin: round;
  }

  .legend .media {
    stroke: var(--ink-mute);
  }

  .legend .pen {
    stroke: var(--pen);
  }

  .legend .edge {
    stroke: var(--amber);
  }

  .legend .fail {
    stroke: var(--amber);
    stroke-dasharray: 3 2;
  }

  .foot {
    display: flex;
    flex: none;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 0 var(--s4);
    padding: var(--s2) var(--s5);
    border-top: 1px solid var(--rule);
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .state {
    display: grid;
    flex: 1;
    place-content: center;
    justify-items: start;
    gap: var(--s3);
    padding: var(--s5);
  }

  .idle {
    padding: var(--s5) var(--s6);
    border-left: 1px solid var(--rule);
    background: var(--paper-raised);
  }

  @container (max-width: 52rem) {
    .legend {
      display: none;
    }
  }

  @media (max-width: 720px) {
    .day {
      grid-template-columns: minmax(0, 1fr);
    }

    .bar {
      padding: 0 var(--s3);
    }

    .foot {
      padding: var(--s1) var(--s3);
    }

    .idle {
      display: none;
    }
  }
</style>
