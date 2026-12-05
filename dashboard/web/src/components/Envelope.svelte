<script lang="ts">
  import { clockSeconds } from '../lib/format';
  import BookmarkDot from './BookmarkDot.svelte';

  let {
    values,
    seconds,
    time,
    start,
    tz,
    bookmarks,
    onbookmark,
  }: {
    values: number[];
    seconds: number;
    time: number;
    /** The chunk's start_ts, for the clock time of a bookmark. */
    start: number;
    tz: string;
    /** Seconds from `start`. */
    bookmarks: number[];
    onbookmark: (at: number) => void;
  } = $props();

  const HEIGHT = 32;

  let width = $state(0);

  const step = $derived(values.length ? width / values.length : 0);
  const bars = $derived(
    values.map((v, i) => {
      const tall = Math.max(1, Math.min(1, Math.max(0, v)) * (HEIGHT - 4));
      return { x: i * step, y: (HEIGHT - tall) / 2, tall, at: ((i + 0.5) / values.length) * seconds };
    }),
  );
  const head = $derived(seconds > 0 ? Math.min(1, time / seconds) * width : 0);
  // A tap filed before or after the audio has no place on the strip; the reader's lines still list it.
  const inside = $derived(seconds > 0 ? bookmarks.filter((at) => at >= 0 && at <= seconds) : []);
  const marks = $derived(inside.map((at) => ({ at, x: (at / seconds) * width })));
</script>

<div class="envelope" class:marked={inside.length > 0} bind:clientWidth={width}>
  <svg {width} height={HEIGHT} aria-hidden="true">
    {#each bars as bar, i (i)}
      <rect
        class:played={bar.at <= time}
        x={bar.x}
        y={bar.y}
        width={Math.max(1, step - 1)}
        height={bar.tall}
      />
    {/each}
    <line x1={head} x2={head} y1="0" y2={HEIGHT} />
  </svg>
  {#if width > 0 && marks.length}
    <div class="lane" style:--strip="{width}px">
      {#each marks as mark, i (i)}
        <BookmarkDot
          x={mark.x}
          before={marks[i - 1]?.x}
          after={marks[i + 1]?.x}
          label="Play from bookmark {clockSeconds(start + mark.at, tz)}"
          onclick={() => onbookmark(mark.at)}
        />
      {/each}
    </div>
  {/if}
</div>

<style>
  .envelope {
    position: relative;
    margin-top: var(--s2);
  }

  /* The dots get a strip of their own under the bars, clear of the playhead. */
  .marked {
    padding-bottom: var(--s3);
  }

  .lane {
    --rise: calc((var(--s3) - var(--dot)) / 2);
    position: absolute;
    inset: auto 0 0;
    height: var(--hit);
    pointer-events: none;
  }

  svg {
    display: block;
  }

  rect {
    fill: var(--ink-3);
  }

  .played {
    fill: var(--ink);
  }

  line {
    stroke: var(--pen);
    stroke-width: 1.5;
  }
</style>
