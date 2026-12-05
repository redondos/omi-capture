<script lang="ts">
  import { ApiError, api, describe, voiceOutcome } from '../lib/api';
  import type { Chunk } from '../lib/types';
  import Icon from './Icon.svelte';

  let { chunk, onchanged }: { chunk: Chunk; onchanged: () => void } = $props();

  let picking = $state<number | null>(null);
  let name = $state('');
  let busy = $state(false);
  let done = $state<string | null>(null);
  let problem = $state<string | null>(null);
  let known = $state<string[]>([]);

  // Known names are offered as suggestions only: the box starts empty, because the voice may be
  // someone new; picking a suggestion adds another sample to that name.
  async function loadKnown(): Promise<void> {
    try {
      known = (await api.voices()).names.map((v) => v.name);
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) known = [];
    }
  }

  function pick(index: number): void {
    picking = index;
    name = '';
    done = null;
    problem = null;
    void loadKnown();
  }

  async function save(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (picking === null) return;
    busy = true;
    problem = null;
    try {
      const { request } = await api.enrollVoice(chunk.id, picking, name.trim());
      const outcome = await voiceOutcome(request);
      if (!outcome) {
        problem =
          'The worker has not answered yet. It may be busy with a batch; Settings > Voices shows when it is done.';
      } else if (outcome.status === 'ok') {
        done = `Saved. This recording now shows ${outcome.name ?? name.trim()}; older recordings are relabeled in the background.`;
        picking = null;
        onchanged();
      } else {
        problem = `The voice was not saved: ${outcome.reason ?? 'unknown reason'}.`;
      }
    } catch (err) {
      problem = describe(err);
    } finally {
      busy = false;
    }
  }
</script>

{#if chunk.speakers?.length}
  <section class="speakers" aria-label="Speakers in this chunk">
    <ul>
      {#each chunk.speakers as s (s.index)}
        <li>
          <span class:stranger={!s.matched}>{s.name}</span>
          {#if s.matched}
            <small>recognized</small>
          {:else}
            <button
              class="link"
              aria-expanded={picking === s.index}
              disabled={busy}
              onclick={() => (picking === s.index ? (picking = null) : pick(s.index))}
            >
              Name this voice
            </button>
          {/if}
        </li>
      {/each}
    </ul>

    {#if picking !== null}
      <form onsubmit={save}>
        <label for="voice-name">Who is this? A new name, or one you already saved</label>
        <div class="line">
          <input
            id="voice-name"
            class="field"
            maxlength="40"
            autocomplete="off"
            list="voice-known"
            required
            bind:value={name}
            disabled={busy}
          />
          <datalist id="voice-known">
            {#each known as k (k)}<option value={k}></option>{/each}
          </datalist>
          <button class="btn" disabled={busy || !name.trim()}>
            {busy ? 'Learning the voice…' : 'Save voice'}
          </button>
        </div>
        <p class="note">
          The worker listens to this recording again to learn the voice. It takes up to a minute,
          longer while a batch is running.
        </p>
      </form>
    {/if}

    {#if done}
      <p class="done" role="status"><Icon name="check" />{done}</p>
    {/if}
    {#if problem}
      <p class="notice bad" role="alert"><Icon name="warn" />{problem}</p>
    {/if}
  </section>
{/if}

<style>
  .speakers {
    display: grid;
    gap: var(--s2);
    margin-top: var(--s3);
  }

  ul {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--s1) var(--s4);
  }

  li {
    display: flex;
    align-items: baseline;
    gap: var(--s2);
    font: 600 var(--t3) / 1.4 var(--sans);
  }

  .stranger {
    color: var(--ink-2);
    font-weight: 500;
  }

  small {
    color: var(--ink-2);
    font: 400 var(--t1) / 1 var(--sans);
  }

  .link {
    min-height: var(--ctl-s, 2rem);
    color: var(--blue);
    font: 500 var(--t2) / 1 var(--sans);
    text-decoration: underline;
    text-underline-offset: 0.2em;
  }

  form {
    display: grid;
    gap: var(--s1);
    max-width: 30rem;
  }

  label,
  .note {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .line {
    display: flex;
    gap: var(--s2);
  }

  .line .field {
    flex: 1;
    min-width: 0;
  }

  .done {
    display: flex;
    align-items: center;
    gap: var(--s1);
  }
</style>
