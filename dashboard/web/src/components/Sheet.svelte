<script lang="ts">
  import { bookmarkSeek } from '../lib/bookmarks';
  import { clock, clockRange, dateLong, plural } from '../lib/format';
  import { gapCause, gapLabel, gapSentence } from '../lib/gaps';
  import { bucketStates, traceRuns } from '../lib/trace';
  import type { Day } from '../lib/types';
  import BookmarkDot from './BookmarkDot.svelte';

  interface Stretch {
    start_ts: number;
    audio_seconds: number;
  }

  interface GapMark {
    key: string;
    row: number;
    left: number;
    width: number;
    opens: boolean;
    closes: boolean;
    label: string | null;
  }

  interface Span {
    start_ts: number;
    end_ts: number;
  }

  interface MediaMark {
    key: string;
    left: number;
    width: number;
    name: string;
  }

  interface Bookmark {
    ts: number;
    row: number;
    x: number;
    /** What picking it opens: the chunk's own hour, the chunk, and where its audio starts. */
    hour: number;
    chunk: string;
    seek: number;
    label: string;
  }

  let {
    day,
    now,
    capturing,
    hour,
    chunk,
    onselect,
    onbookmark,
  }: {
    day: Day;
    now: number;
    capturing: boolean;
    hour: number | null;
    chunk: Stretch | null;
    onselect: (hour: number, chunkId: string | null) => void;
    onbookmark: (hour: number, chunkId: string, seek: number) => void;
  } = $props();

  const ROWS = 24;
  const MIN_ROW_PX = 20;
  const MAX_ROW_PX = 34;
  const PEN_STEP_PX = 2.2;
  const LABEL_CHAR_PX = 6.2;
  const LABEL_PAD_PX = 16;
  const MINUTES = [0, 10, 20, 30, 40, 50];
  // The width of a bookmark's dot (the --dot token): closer than this, two dots overlap.
  const DOT_PX = 6;

  let room = $state(0);
  let width = $state(0);
  let plot = $state<HTMLElement | null>(null);
  let rows = $state<HTMLElement | null>(null);
  let dots = $state<HTMLElement | null>(null);
  let focused = $state<number | null>(null);
  let focusedDot = $state<number | null>(null);

  const tz = $derived(day.tz);
  const rowPx = $derived(Math.max(MIN_ROW_PX, Math.min(MAX_ROW_PX, Math.floor(room / ROWS))));
  const height = $derived(ROWS * rowPx);
  const states = $derived(bucketStates(day));
  const lastStarted = $derived(
    now >= day.end_ts ? ROWS - 1 : day.hours.findLastIndex((h) => h.start_ts <= now),
  );
  const selectedRow = $derived(hour === null ? -1 : day.hours.findIndex((h) => h.hour === hour));
  const tabRow = $derived(focused ?? (selectedRow >= 0 ? selectedRow : Math.max(0, lastStarted)));
  const blank = $derived(
    day.chunks.length === 0 && day.hours.every((h) => h.trace.every((v) => v === null)),
  );

  const baseline = (row: number) => row * rowPx + Math.floor(rowPx / 2) + 0.5;
  const rowAt = (ts: number) =>
    day.hours.findIndex((h) => ts >= h.start_ts && ts < h.start_ts + 3600);

  const verticals = $derived(MINUTES.concat(60).map((m) => Math.round((m / 60) * width) + 0.5));
  const horizontals = $derived(Array.from({ length: ROWS + 1 }, (_, row) => row * rowPx + 0.5));

  const counts = $derived.by(() => {
    const perRow = new Array<number>(ROWS).fill(0);
    for (const c of day.chunks) {
      const row = rowAt(c.start_ts);
      if (row >= 0) perRow[row]++;
    }
    return perRow;
  });

  const traces = $derived.by(() => {
    if (width === 0) return [];
    const perHour = Math.round(3600 / day.bucket_s);
    const samples = Math.max(1, Math.min(4, Math.round(width / perHour / PEN_STEP_PX)));
    return day.hours.map((h, row) =>
      traceRuns(h.trace, states, row, width, baseline(row), rowPx * 0.56, samples),
    );
  });

  const gapMarks = $derived.by(() => {
    const marks: GapMark[] = [];
    if (width === 0) return marks;
    const fits = (mark: GapMark, text: string) =>
      mark.width >= text.length * LABEL_CHAR_PX + LABEL_PAD_PX;
    day.gaps.forEach((gap, g) => {
      const parts: GapMark[] = [];
      const open = day.now < day.end_ts && gap.end_ts >= day.now - 90;
      day.hours.forEach((h, row) => {
        const from = Math.max(gap.start_ts, h.start_ts);
        const to = Math.min(gap.end_ts, h.start_ts + 3600);
        if (to <= from) return;
        parts.push({
          key: `${g}-${row}`,
          row,
          left: ((from - h.start_ts) / 3600) * width,
          width: ((to - from) / 3600) * width,
          opens: from === gap.start_ts,
          closes: to === gap.end_ts && !open,
          label: null,
        });
      });
      const full = gapLabel(gap, tz, open);
      const roomy = parts.find((p) => fits(p, full));
      if (roomy) {
        roomy.label = full;
      } else {
        const widest = parts.reduce<GapMark | null>(
          (best, p) => (best === null || p.width > best.width ? p : best),
          null,
        );
        if (widest && fits(widest, gapCause(gap.cause))) widest.label = gapCause(gap.cause);
      }
      marks.push(...parts);
    });
    return marks;
  });

  // The stretches omi-worker marked as probably media. Flagged chunks that follow one another are
  // one run: a chunk that is not flagged ends it, and so does a break in the audio, unless it is
  // shorter than a trace bucket and so too short to draw.
  const mediaRuns = $derived.by(() => {
    const runs: Span[] = [];
    let run: Span | null = null;
    for (const c of day.chunks) {
      if (!c.media) {
        run = null;
        continue;
      }
      const end = c.start_ts + c.audio_seconds;
      if (run && c.start_ts - run.end_ts < day.bucket_s) {
        run.end_ts = Math.max(run.end_ts, end);
      } else {
        run = { start_ts: c.start_ts, end_ts: end };
        runs.push(run);
      }
    }
    return runs;
  });

  const mediaName = (run: Span) => `Probably media ${clockRange(run.start_ts, run.end_ts, tz)}`;

  // For every row, the part of each media run that falls in its hour.
  const mediaMarks = $derived.by(() => {
    const perRow: MediaMark[][] = day.hours.map(() => []);
    if (width === 0) return perRow;
    mediaRuns.forEach((run, r) => {
      day.hours.forEach((h, row) => {
        const from = Math.max(run.start_ts, h.start_ts);
        const to = Math.min(run.end_ts, h.start_ts + 3600);
        if (to <= from) return;
        perRow[row].push({
          key: `${r}-${row}`,
          left: ((from - h.start_ts) / 3600) * width,
          width: ((to - from) / 3600) * width,
          name: mediaName(run),
        });
      });
    });
    return perRow;
  });

  const pick = $derived.by(() => {
    const selected = chunk;
    if (!selected || width === 0) return null;
    const row = rowAt(selected.start_ts);
    if (row < 0) return null;
    const left = ((selected.start_ts - day.hours[row].start_ts) / 3600) * width;
    const span = (selected.audio_seconds / 3600) * width;
    return { row, left, width: Math.max(3, Math.min(width - left, span)) };
  });

  const pen = $derived.by(() => {
    if (now < day.start_ts || now >= day.end_ts || lastStarted < 0 || width === 0) return null;
    const x = ((now - day.hours[lastStarted].start_ts) / 3600) * width;
    return { x, y: baseline(lastStarted), row: lastStarted };
  });

  const lastChunkEnd = $derived(
    day.chunks.reduce((latest, c) => Math.max(latest, c.start_ts + c.audio_seconds), 0),
  );

  // The day's bookmarks in time order. A tap can be filed before or after its chunk's audio: it is
  // drawn at its own time, and left out when that is another day or an hour that has not started.
  const bookmarks = $derived.by(() => {
    const found: Bookmark[] = [];
    if (width === 0) return found;
    for (const c of day.chunks) {
      const home = rowAt(c.start_ts);
      if (home < 0) continue;
      for (const at of c.bookmarks) {
        const ts = c.start_ts + at;
        const row = rowAt(ts);
        if (row < 0 || row > lastStarted) continue;
        found.push({
          ts,
          row,
          x: ((ts - day.hours[row].start_ts) / 3600) * width,
          hour: day.hours[home].hour,
          chunk: c.id,
          seek: bookmarkSeek(at, c.audio_seconds),
          label: `Bookmark ${clock(ts, tz)}, open and play`,
        });
      }
    }
    found.sort((a, b) => a.ts - b.ts);
    // Bookmarks too close to draw apart share one dot, the earliest's; the reader lists each.
    const shown: Bookmark[] = [];
    for (const mark of found) {
      const last = shown.at(-1);
      if (!last || last.row !== mark.row || mark.x - last.x >= DOT_PX) shown.push(mark);
    }
    return shown;
  });
  const tabDot = $derived(Math.min(focusedDot ?? 0, bookmarks.length - 1));

  function rowName(row: number): string {
    const h = day.hours[row];
    const parts = [clock(h.start_ts, tz), plural(counts[row], 'chunk')];
    for (const gap of day.gaps) {
      if (gap.start_ts < h.start_ts + 3600 && gap.end_ts > h.start_ts) {
        parts.push(gapSentence(gap, tz));
      }
    }
    for (const run of mediaRuns) {
      if (run.start_ts < h.start_ts + 3600 && run.end_ts > h.start_ts) parts.push(mediaName(run));
    }
    return parts.join(', ');
  }

  function choose(e: MouseEvent, row: number): void {
    const h = day.hours[row];
    focused = row;
    let chunkId: string | null = null;
    // detail is 0 when the click came from the keyboard, which has no position.
    if (e.detail > 0 && plot) {
      const box = plot.getBoundingClientRect();
      const along = (e.clientX - box.left) / box.width;
      if (along >= 0 && along < 1) {
        const ts = h.start_ts + along * 3600;
        const hit = day.chunks.find((c) => ts >= c.start_ts && ts < c.start_ts + c.audio_seconds);
        chunkId = hit?.id ?? null;
      }
    }
    onselect(h.hour, chunkId);
  }

  function move(e: KeyboardEvent, row: number): void {
    let next: number;
    if (e.key === 'ArrowDown') next = Math.min(lastStarted, row + 1);
    else if (e.key === 'ArrowUp') next = Math.max(0, row - 1);
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = lastStarted;
    else return;
    e.preventDefault();
    focused = next;
    rows?.querySelector<HTMLElement>(`[data-row="${next}"]`)?.focus();
  }

  function step(e: KeyboardEvent, n: number): void {
    let next: number;
    if (e.key === 'ArrowRight') next = Math.min(bookmarks.length - 1, n + 1);
    else if (e.key === 'ArrowLeft') next = Math.max(0, n - 1);
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = bookmarks.length - 1;
    else return;
    e.preventDefault();
    focusedDot = next;
    dots?.querySelectorAll('button')[next]?.focus();
  }
</script>

<div class="sheet" style:--row="{rowPx}px">
  <div class="axis" aria-hidden="true">
    <span>hour</span>
    <ol>
      {#each MINUTES as m (m)}<li>:{String(m).padStart(2, '0')}</li>{/each}
    </ol>
    <span class="count">chunks</span>
  </div>

  <div class="room" bind:clientHeight={room}>
    <div class="paper">
      <div
        class="rows"
        role="listbox"
        aria-label="Hours of {dateLong(day.date)}"
        bind:this={rows}
      >
        {#each day.hours as h, row (h.hour)}
          {#if row > lastStarted}
            <div class="row off" role="option" aria-selected="false" aria-disabled="true">
              <time>{clock(h.start_ts, tz)}</time>
            </div>
          {:else}
            <button
              class="row"
              role="option"
              aria-selected={row === selectedRow}
              aria-label={rowName(row)}
              tabindex={row === tabRow ? 0 : -1}
              data-row={row}
              onclick={(e) => choose(e, row)}
              onkeydown={(e) => move(e, row)}
            >
              <time>{clock(h.start_ts, tz)}</time>
              {#each mediaMarks[row] as mark (mark.key)}
                <span
                  class="shade hatch"
                  title={mark.name}
                  style:left="calc(var(--pad) + var(--lab) + {mark.left}px)"
                  style:width="{mark.width}px"
                ></span>
              {/each}
              <span class="count">{counts[row] || ''}</span>
            </button>
          {/if}
        {/each}
      </div>

      <div class="plot" bind:this={plot} bind:clientWidth={width} aria-hidden="true">
        <svg {width} {height}>
          {#each horizontals as y (y)}<line class="rule" x1="0" x2={width} y1={y} y2={y} />{/each}
          {#each verticals as x, i (i)}<line class="tick" x1={x} x2={x} y1="0" y2={height} />{/each}
          {#each gapMarks as mark (mark.key)}
            {@const top = mark.row * rowPx + rowPx * 0.25}
            {@const bottom = mark.row * rowPx + rowPx * 0.75}
            {#if mark.opens}
              <line class="edge" x1={mark.left} x2={mark.left} y1={top} y2={bottom} />
            {/if}
            {#if mark.closes}
              {@const end = mark.left + mark.width}
              <line class="edge" x1={end} x2={end} y1={top} y2={bottom} />
            {/if}
          {/each}
          {#each traces as runs, row (row)}
            {#each runs as run, i (i)}<polyline class={run.kind} points={run.points} />{/each}
          {/each}
          {#if pen}
            <circle class="ring" class:live={capturing} cx={pen.x} cy={pen.y} r="3" />
            <circle class="nib" cx={pen.x} cy={pen.y} r="3" />
          {/if}
        </svg>

        {#each gapMarks as mark (mark.key)}
          {#if mark.label}
            <span
              class="gap"
              style:top="{mark.row * rowPx}px"
              style:left="{mark.left}px"
              style:width="{mark.width}px"
            >
              <span>{mark.label}</span>
            </span>
          {/if}
        {/each}

        {#if pick}
          <i
            class="pick"
            style:top="{(pick.row + 1) * rowPx - 3}px"
            style:left="{pick.left}px"
            style:width="{pick.width}px"
          ></i>
        {/if}

        {#if pen && lastChunkEnd > 0 && pen.x < width * 0.72}
          <em class="last" style:top="{pen.row * rowPx}px" style:left="{pen.x + 12}px">
            last chunk {clock(lastChunkEnd, tz)}
          </em>
        {/if}
      </div>

      {#if bookmarks.length}
        <div
          class="marks"
          role="toolbar"
          aria-label="Bookmarks"
          style:--strip="{width}px"
          bind:this={dots}
        >
          {#each bookmarks as mark, n (n)}
            {@const before = bookmarks[n - 1]}
            {@const after = bookmarks[n + 1]}
            <div class="lane" style:top="{mark.row * rowPx}px">
              <BookmarkDot
                x={mark.x}
                before={before?.row === mark.row ? before.x : undefined}
                after={after?.row === mark.row ? after.x : undefined}
                label={mark.label}
                tabindex={n === tabDot ? 0 : -1}
                onclick={() => onbookmark(mark.hour, mark.chunk, mark.seek)}
                onkeydown={(e) => step(e, n)}
                onfocus={() => (focusedDot = n)}
              />
            </div>
          {/each}
        </div>
      {/if}

      {#if blank}<p class="blank">Nothing was recorded on this day.</p>{/if}
    </div>
  </div>
</div>

<style>
  .sheet {
    --lab: var(--sheet-label);
    --cnt: var(--sheet-count);
    --pad: var(--s5);
    display: flex;
    flex: 1;
    flex-direction: column;
    min-height: 0;
  }

  .axis,
  .row {
    display: grid;
    grid-template-columns: var(--lab) minmax(0, 1fr) var(--cnt);
    align-items: center;
    padding: 0 var(--pad);
  }

  .axis {
    flex: none;
    align-items: end;
    height: var(--s5);
    padding-bottom: var(--s1);
    color: var(--ink-2);
    font: 400 var(--t1) / 1 var(--mono);
  }

  .axis ol {
    display: grid;
    grid-template-columns: repeat(6, 1fr);
  }

  .axis li {
    padding-left: var(--s1);
  }

  .count {
    grid-column: 3;
    justify-self: end;
    color: var(--ink-2);
  }

  .room {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  .paper {
    position: relative;
  }

  .row {
    position: relative;
    width: 100%;
    height: var(--row);
    font: 400 var(--t1) / 1 var(--mono);
  }

  /* A stretch that is probably media: hatched in the row, under the trace the plot draws over it. */
  .shade {
    position: absolute;
    top: 0;
    bottom: 0;
  }

  button.row:hover {
    background: var(--hover);
  }

  .row[aria-selected='true'] {
    background: var(--sel);
  }

  .row[aria-selected='true'] time {
    font-weight: 600;
  }

  .row:focus-visible {
    outline-offset: calc(-1 * var(--s0));
  }

  .off time {
    color: var(--ink-2);
  }

  .plot,
  .marks {
    position: absolute;
    inset: 0 calc(var(--pad) + var(--cnt)) 0 calc(var(--pad) + var(--lab));
    pointer-events: none;
  }

  /* A dot's box is its row, and no shorter than the smallest pointer target. */
  .lane {
    --tall: max(var(--row), var(--s6));
    /* The dot rests on the line of the selection mark, in the lower half of the row. */
    --rise: calc((var(--tall) - var(--row)) / 2 + var(--mark) + var(--hair));
    position: absolute;
    right: 0;
    left: 0;
    height: var(--tall);
    margin-top: calc((var(--row) - var(--tall)) / 2);
  }

  svg {
    display: block;
    overflow: visible;
  }

  .rule {
    stroke: var(--rule-soft);
  }

  .tick {
    stroke: var(--rule);
  }

  .edge {
    stroke: var(--amber);
  }

  polyline {
    fill: none;
    stroke-width: 1;
    stroke-linejoin: round;
    stroke-linecap: round;
  }

  .ink {
    stroke: var(--ink);
  }

  .media {
    stroke: var(--ink-mute);
  }

  .pen {
    stroke: var(--pen);
  }

  .fail {
    stroke: var(--amber);
    stroke-dasharray: 3 2;
  }

  .nib {
    fill: var(--pen);
  }

  .ring {
    fill: none;
    stroke: var(--pen);
    opacity: 0;
    transform-box: fill-box;
    transform-origin: center;
  }

  .ring.live {
    animation: pen 2.4s var(--ease-out) infinite;
  }

  @keyframes pen {
    from {
      opacity: 0.7;
      transform: scale(1);
    }

    to {
      opacity: 0;
      transform: scale(3.4);
    }
  }

  .gap {
    position: absolute;
    display: flex;
    align-items: center;
    justify-content: center;
    height: var(--row);
    color: var(--amber-ink);
    font: 500 var(--t1) / 1 var(--sans);
    white-space: nowrap;
  }

  .gap span {
    padding: var(--s0) var(--s1);
    border-radius: var(--r-s);
    background: var(--paper);
  }

  /* Over the dots: the ring of a bookmark would otherwise cut the mark of its own chunk. */
  .pick {
    position: absolute;
    z-index: 1;
    height: var(--mark);
    background: var(--blue);
  }

  .last {
    position: absolute;
    color: var(--ink-2);
    font: normal 400 var(--t1) / var(--row) var(--sans);
    white-space: nowrap;
  }

  .blank {
    position: absolute;
    inset: 0;
    display: grid;
    place-items: center;
    color: var(--ink-2);
    pointer-events: none;
  }

  @media (max-width: 720px) {
    .sheet {
      --pad: var(--s3);
    }

    .count {
      display: none;
    }
  }
</style>
