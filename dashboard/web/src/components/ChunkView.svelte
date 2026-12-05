<script lang="ts">
  import { tick, untrack } from 'svelte';
  import { ApiError, api, describe } from '../lib/api';
  import { bookmarkSeek } from '../lib/bookmarks';
  import { BOOST_STEPS, type Boost, applyBoost, saveBoost, savedBoost } from '../lib/boost';
  import { SPEED_STEPS, type Speed, applySpeed, saveSpeed, savedSpeed } from '../lib/speed';
  import { cutClip, PAD, save } from '../lib/clip';
  import { clock, clockSeconds, duration, localDate, mmss } from '../lib/format';
  import type { Chunk, Turn } from '../lib/types';
  import Envelope from './Envelope.svelte';
  import Icon from './Icon.svelte';
  import SpeakerNames from './SpeakerNames.svelte';

  let {
    id,
    tz,
    seek,
    play,
    ondelete,
    onplayed,
  }: {
    id: string;
    tz: string;
    seek: number | null;
    /** Seconds to start playing from once the audio is ready: a bookmark picked on the day sheet. */
    play: number | null;
    ondelete: (chunk: Chunk) => void;
    onplayed: () => void;
  } = $props();

  let chunk = $state<Chunk | null>(null);
  let problem = $state<string | null>(null);
  let deleted = $state(false);
  let ready = $state(false);
  let time = $state(0);
  let turns = $state<HTMLElement | null>(null);
  let player = $state<HTMLAudioElement | null>(null);
  let boost = $state<Boost>(savedBoost());

  let speed = $state<Speed>(savedSpeed());

  function setBoost(b: Boost): void {
    boost = b;
    saveBoost(b);
    if (player) applyBoost(player, b);
  }

  function setSpeed(s: Speed): void {
    speed = s;
    saveSpeed(s);
    if (player) applySpeed(player, s);
  }

  let selecting = $state(false);
  let pick = $state<{ a: number; b: number } | null>(null);
  let cutting = $state(false);
  let clipProblem = $state<string | null>(null);

  const range = $derived(pick ? { lo: Math.min(pick.a, pick.b), hi: Math.max(pick.a, pick.b) } : null);

  function choose(i: number): void {
    if (pick && pick.a === pick.b && i !== pick.a) pick = { a: pick.a, b: i };
    else pick = { a: i, b: i };
  }

  function playFrom(t: number, opened = false): void {
    time = t;
    if (!player) return;
    player.currentTime = t;
    player.play().catch((e: unknown) => {
      // A newer load or pause interrupting play() is expected. So is a browser that refuses to
      // start audio for a chunk a click on the sheet opened a moment ago (`opened`): the player
      // then waits at `t`. Anything else is shown.
      const name = e instanceof DOMException ? e.name : null;
      const expected = name === 'AbortError' || (opened && name === 'NotAllowedError');
      if (!expected) clipProblem = describe(e);
    });
  }

  function playBookmark(at: number): void {
    if (chunk) playFrom(bookmarkSeek(at, chunk.audio_seconds));
  }

  function stopSelecting(): void {
    selecting = false;
    pick = null;
  }

  async function download(lo: number, hi: number): Promise<void> {
    if (!chunk?.turns) return;
    const first = chunk.turns[lo];
    const last = chunk.turns[hi];
    const at = chunk.start_ts + first.start;
    const who = lo === hi ? `_${speaker(first.speaker).name}` : '';
    const name = `${localDate(at, tz)}_${clockSeconds(at, tz).replaceAll(':', '-')}${who}`
      .replace(/[^\w.-]+/g, '-');
    cutting = true;
    clipProblem = null;
    try {
      save(await cutClip(api.audioUrl(chunk.id), first.start, last.end), `${name}.wav`);
      if (selecting) stopSelecting();
    } catch (e) {
      clipProblem = `The clip could not be cut: ${describe(e)}`;
    } finally {
      cutting = false;
    }
  }

  const activeTurn = $derived(
    chunk?.turns?.findIndex((t) => time >= t.start && time < t.end) ?? -1,
  );
  const strangers = $derived(chunk?.speakers?.filter((s) => !s.matched) ?? []);

  type Line = { at: number; turn: Turn; index: number } | { at: number; turn: null };

  // Spoken lines and bookmarks in the order they happened; a bookmark goes first when a line
  // starts at the same instant.
  const lines = $derived.by((): Line[] => {
    if (!chunk?.turns) return [];
    const marks: Line[] = chunk.bookmarks.map((at) => ({ at, turn: null }));
    const spoken: Line[] = chunk.turns.map((turn, index) => ({ at: turn.start, turn, index }));
    return [...marks, ...spoken].sort((a, b) => a.at - b.at);
  });

  async function load(): Promise<void> {
    try {
      chunk = await api.chunk(id);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      deleted = e instanceof ApiError && e.code === 'deleted';
      if (deleted) problem = 'This chunk was deleted.';
      else if (e instanceof ApiError && e.code === 'no_chunk') problem = 'There is no such chunk.';
      else problem = describe(e);
    }
  }

  void load();

  function speaker(index: number): { name: string; matched: boolean } {
    return (
      chunk?.speakers?.find((s) => s.index === index) ?? {
        name: `Speaker ${index + 1}`,
        matched: false,
      }
    );
  }

  $effect(() => {
    if (seek === null || !ready) return;
    time = seek;
    void tick().then(() => {
      turns?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'center' });
    });
  });

  // Asked once: the request is handed back as soon as playback starts, so nothing replays it.
  $effect(() => {
    if (play === null || !ready) return;
    const at = play;
    untrack(() => {
      playFrom(at, true);
      onplayed();
    });
  });
</script>

<article class="chunkview" aria-busy={!chunk && !problem}>
  {#if problem}
    <p class="notice" class:bad={!deleted} role="alert"><Icon name="info" />{problem}</p>
  {:else if !chunk}
    <p class="muted">Loading the chunk…</p>
  {:else}
    <header>
      <h3>Chunk <time>{clockSeconds(chunk.start_ts, tz)}</time></h3>
      <p class="meta">
        {duration(chunk.audio_seconds)},
        {#if chunk.state === 'transcribed'}
          transcribed{#if chunk.transcribed_at !== null}
            {' '}at <time>{clock(chunk.transcribed_at, tz)}</time>{/if}{#if chunk.model}
            {' '}by {chunk.model.label}{/if},
        {:else if chunk.state === 'waiting'}
          waiting for a batch,
        {:else}
          transcription failed,
        {/if}
        {chunk.archived ? 'archived to B2' : 'not archived yet'}
      </p>
      {#if chunk.media}
        <p class="media">
          <i class="hatch"></i>
          <span>
            <b>Probably media.</b> Only unknown voices, talking without a break for 10+ minutes:
            likely TV, a film or a podcast.
          </span>
        </p>
      {/if}
    </header>

    <audio
      controls
      preload="metadata"
      src={api.audioUrl(chunk.id)}
      bind:this={player}
      bind:currentTime={time}
      onloadedmetadata={() => {
        ready = true;
        if (player) applySpeed(player, speed);
      }}
      onplay={() => player && applyBoost(player, boost)}
    ></audio>
    <div class="controls">
      <div class="group" role="group" aria-labelledby="speed-label">
        <span id="speed-label">Speed</span>
        {#each SPEED_STEPS as s (s)}
          <button class="step" aria-pressed={speed === s} onclick={() => setSpeed(s)}>
            {s}×
          </button>
        {/each}
      </div>
      <div class="group" role="group" aria-labelledby="boost-label">
        <span id="boost-label">Boost</span>
        {#each BOOST_STEPS as b (b)}
          <button class="step" aria-pressed={boost === b} onclick={() => setBoost(b)}>
            {b === 1 ? 'Off' : `${b}×`}
          </button>
        {/each}
      </div>
    </div>
    <Envelope
      values={chunk.envelope}
      seconds={chunk.audio_seconds}
      {time}
      start={chunk.start_ts}
      {tz}
      bookmarks={chunk.bookmarks}
      onbookmark={playBookmark}
    />
    {#if chunk.state === 'transcribed'}
      <SpeakerNames {chunk} onchanged={() => void load()} />
    {/if}

    <div class="body">
      <div class="transcript">
        {#if chunk.state === 'waiting'}
          <p class="muted">
            Not transcribed yet: it waits for the next batch. The audio can already be played.
          </p>
        {:else if chunk.state === 'failed'}
          <p class="warn-text">
            Transcription failed and the audio is quarantined on the NAS. It can still be played
            or deleted.
          </p>
        {:else}
          {#if chunk.turns?.length}
            <div class="clipbar">
              {#if !selecting}
                <button class="step" onclick={() => (selecting = true)}>
                  <Icon name="download" />Clip several lines
                </button>
              {:else}
                <span class="hint" aria-live="polite">
                  {#if !range}
                    Tap the first line of the clip.
                  {:else if range.lo === range.hi}
                    Tap the last line, or download this one.
                  {:else}
                    {range.hi - range.lo + 1} lines
                  {/if}
                  {#if range}
                    · {mmss(chunk.turns[range.hi].end - chunk.turns[range.lo].start + 2 * PAD)}
                  {/if}
                </span>
                <button
                  class="step primary"
                  disabled={!range || cutting}
                  onclick={() => range && void download(range.lo, range.hi)}
                >
                  <Icon name="download" />{cutting ? 'Cutting…' : 'Download clip'}
                </button>
                <button class="step" onclick={stopSelecting}>Cancel</button>
              {/if}
            </div>
          {:else}
            <p class="muted">No speech was transcribed in this chunk.</p>
          {/if}
          {#if clipProblem}
            <p class="notice bad" role="alert"><Icon name="info" />{clipProblem}</p>
          {/if}
          {#if lines.length}
            <ol class="turns" class:selecting bind:this={turns}>
              {#each lines as line, n (n)}
                {#if line.turn}
                  {@const turn = line.turn}
                  {@const i = line.index}
                  {@const who = speaker(turn.speaker)}
                  {@const picked = range !== null && i >= range.lo && i <= range.hi}
                  <li>
                    <button
                      class="turn"
                      class:picked
                      aria-current={i === activeTurn ? 'true' : undefined}
                      aria-pressed={selecting ? picked : undefined}
                      onclick={() => (selecting ? choose(i) : playFrom(turn.start))}
                    >
                      <span class="who" class:stranger={!who.matched}>{who.name}</span>
                      <time>{clockSeconds(chunk.start_ts + turn.start, tz)}</time>
                      <span class="text">{turn.text}</span>
                    </button>
                    {#if !selecting}
                      <button
                        class="clip"
                        aria-label={`Download the audio of this line (${who.name}, ${clockSeconds(chunk.start_ts + turn.start, tz)})`}
                        title="Download this line's audio"
                        disabled={cutting}
                        onclick={() => void download(i, i)}
                      >
                        <Icon name="download" />
                      </button>
                    {/if}
                  </li>
                {:else}
                  <li>
                    <button class="bookmark" onclick={() => playBookmark(line.at)}>
                      <Icon name="bookmark" />Bookmark
                      <time>{clockSeconds(chunk.start_ts + line.at, tz)}</time>
                    </button>
                  </li>
                {/if}
              {/each}
            </ol>
          {/if}
        {/if}
      </div>

      <aside class="margin" aria-label="Notes on this transcript">
        <p>
          <b>Machine transcript - may be wrong.</b> Words can be misheard, speakers swapped, and Spanish
          may come out as English.
        </p>
        {#if strangers.length}
          <p>
            {strangers.map((s) => s.name).join(', ')}: a voice that matched nobody the system
            knows. Use Name this voice above to say who it is.
          </p>
        {/if}
        <div>
          <h4>Flags</h4>
          <p>Not available yet.</p>
        </div>
      </aside>
    </div>

    <footer>
      <button class="btn danger" onclick={() => chunk && ondelete(chunk)}>
        <Icon name="trash" />Delete chunk
      </button>
      <p>Removes it from the NAS now and queues the archived copy.</p>
    </footer>
  {/if}
</article>

<style>
  .chunkview {
    --ground: var(--paper-raised);
    container-type: inline-size;
    margin-top: var(--s5);
    padding-top: var(--s4);
    border-top: 1px solid var(--rule);
  }

  header {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--s1) var(--s3);
    margin-bottom: var(--s3);
  }

  .meta {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  /* The key of the sheet's hatched stretch, then what it means. */
  .media {
    display: flex;
    flex-basis: 100%;
    gap: var(--s2);
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .media i {
    flex: none;
    width: var(--s6);
    height: var(--s3);
    margin-top: var(--s0);
  }

  .media b {
    color: var(--ink);
    font-weight: 600;
  }

  audio {
    display: block;
    width: 100%;
    height: var(--ctl-l);
  }

  .controls {
    display: flex;
    flex-wrap: wrap;
    gap: var(--s2) var(--s5);
    margin-top: var(--s2);
  }

  .group {
    display: flex;
    align-items: center;
    gap: var(--s1);
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .group span {
    min-width: 3.25rem;
    margin-right: var(--s1);
  }

  .step {
    min-width: 2.75rem;
    min-height: var(--ctl-s, 2rem);
    padding: 0 var(--s2);
    border: 1px solid var(--rule);
    border-radius: var(--r-s);
    color: var(--ink);
    font: 500 var(--t2) / 1 var(--sans);
    font-variant-numeric: tabular-nums;
  }

  .step[aria-pressed='true'] {
    border-color: var(--blue);
    background: var(--sel);
    font-weight: 600;
  }

  .body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 8.5rem;
    gap: var(--s5);
    margin-top: var(--s4);
  }

  .turns {
    display: grid;
    gap: var(--s1);
  }

  .turns li {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: start;
  }

  .clipbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--s2);
    margin-bottom: var(--s3);
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .clipbar .step {
    display: inline-flex;
    align-items: center;
    gap: var(--s1);
  }

  .clipbar .primary {
    border-color: var(--blue);
    background: var(--sel);
    font-weight: 600;
  }

  .clipbar .step:disabled {
    opacity: 0.5;
  }

  .hint {
    flex-basis: 100%;
  }

  .clip {
    display: grid;
    place-items: center;
    width: var(--ctl-l);
    height: var(--ctl-l);
    border-radius: var(--r-s);
    color: var(--ink-2);
  }

  .clip:hover {
    background: var(--hover);
    color: var(--ink);
  }

  @media (hover: hover) {
    .clip {
      opacity: 0;
    }

    .turns li:hover .clip,
    .clip:focus-visible {
      opacity: 1;
    }
  }

  .selecting .turn {
    outline: 1px dashed var(--rule);
    outline-offset: -1px;
  }

  .turn.picked {
    outline: 1px solid var(--blue);
    background: var(--sel);
  }

  .turn {
    display: grid;
    grid-template-columns: auto 1fr;
    align-items: baseline;
    column-gap: var(--s2);
    width: 100%;
    padding: var(--s1) var(--s2);
    border-radius: var(--r-s);
    user-select: text;
  }

  .turn:hover {
    background: var(--hover);
  }

  .turn[aria-current] {
    background: var(--sel);
  }

  .who {
    font: 600 var(--t3) / 1.4 var(--sans);
  }

  .stranger {
    color: var(--ink-2);
    font-weight: 500;
  }

  .turn time {
    color: var(--ink-2);
    font-size: var(--t1);
  }

  .text {
    grid-column: 1 / -1;
    font-size: var(--t4);
    line-height: 1.5;
  }

  .bookmark {
    display: flex;
    align-items: center;
    gap: var(--s2);
    width: 100%;
    min-height: var(--ctl);
    padding: 0 var(--s2);
    border-radius: var(--r-s);
    color: var(--ink-2);
    font-size: var(--t2);
    font-weight: 500;
  }

  /* The rule carries the mark across the column, so it is found without colour. */
  .bookmark::after {
    flex: 1;
    height: var(--hair);
    background: var(--rule);
    content: '';
  }

  /* The glyph is inset in its box: pulling the box out lines its ink up with the speaker names. */
  .bookmark :global(.i) {
    margin: 0 calc(-1 * var(--s1));
  }

  .bookmark:hover {
    background: var(--hover);
    color: var(--ink);
  }

  .bookmark time {
    font-size: var(--t1);
  }

  .muted + .turns {
    margin-top: var(--s3);
  }

  .margin {
    display: grid;
    align-self: start;
    gap: var(--s3);
    padding-left: var(--s3);
    border-left: 1px solid var(--rule);
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .margin b,
  h4 {
    color: var(--ink);
    font-weight: 600;
  }

  h4 {
    margin: 0;
    font-size: var(--t2);
  }

  footer {
    position: sticky;
    bottom: 0;
    display: flex;
    align-items: center;
    gap: var(--s4);
    margin-top: var(--s5);
    padding: var(--s3) 0 var(--s4);
    border-top: 1px solid var(--rule);
    background: var(--paper-raised);
  }

  footer p {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  @container (max-width: 26rem) {
    .body {
      grid-template-columns: minmax(0, 1fr);
      gap: var(--s4);
    }

    .margin {
      display: contents;
    }

    .margin > :first-child {
      order: -1;
      padding-bottom: var(--s3);
      border-bottom: 1px solid var(--rule);
    }
  }
</style>
