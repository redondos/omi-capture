<script lang="ts">
  import { ApiError, api, describe, voiceOutcome } from '../lib/api';
  import { plural } from '../lib/format';
  import { session } from '../lib/session.svelte';
  import type { Chunk, VoiceResult } from '../lib/types';
  import { passkeyProblem } from '../lib/webauthn';
  import Icon from './Icon.svelte';

  let { chunk, onchanged }: { chunk: Chunk; onchanged: () => void } = $props();

  let picking = $state<number | null>(null);
  /** The name a recognized speaker was wrongly given, while correcting it. */
  let wrong = $state<string | null>(null);
  let name = $state('');
  const sameAsWrong = $derived(
    wrong !== null && name.trim().toLowerCase() === wrong.toLowerCase(),
  );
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

  function pick(index: number, wrongName: string | null = null): void {
    picking = index;
    wrong = wrongName;
    name = '';
    done = null;
    problem = null;
    void loadKnown();
  }

  function saved(outcome: VoiceResult): string {
    const shown = `Saved. This recording now shows ${outcome.name ?? name.trim()}`;
    const removed =
      outcome.not && outcome.dropped
        ? `; ${plural(outcome.dropped, 'sample')} of ${outcome.not} that matched this voice ${outcome.dropped === 1 ? 'was' : 'were'} removed`
        : '';
    return `${shown}${removed}. Older recordings are relabeled in the background.`;
  }

  // A correction removes prints of the wrong name, so the server wants a
  // sign-in from the last 15 minutes, like Forget in Settings.
  async function save(e: SubmitEvent, afterPasskey = false): Promise<void> {
    e.preventDefault();
    if (picking === null) return;
    busy = true;
    problem = null;
    try {
      const { request } = await api.enrollVoice(chunk.id, picking, name.trim(), wrong ?? undefined);
      const outcome = await voiceOutcome(request);
      if (!outcome) {
        problem =
          'The worker has not answered yet. It may be busy with a batch; Settings > Voices shows when it is done.';
      } else if (outcome.status === 'ok') {
        done = saved(outcome);
        picking = null;
        wrong = null;
        onchanged();
      } else {
        problem = `The voice was not saved: ${outcome.reason ?? 'unknown reason'}.`;
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === 'reauth' && !afterPasskey) {
        try {
          await session.passkeySignIn();
        } catch (passkeyErr) {
          problem = passkeyProblem(passkeyErr);
          busy = false;
          return;
        }
        return save(e, true);
      }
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
            <button
              class="not"
              aria-label={`Not ${s.name}? Say who it is`}
              title={`Not ${s.name}?`}
              aria-expanded={picking === s.index}
              disabled={busy}
              onclick={() => (picking === s.index ? (picking = null) : pick(s.index, s.name))}
            >
              <Icon name="close" />
            </button>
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
        <label for="voice-name">
          {wrong
            ? `Not ${wrong}. Who is it? A new name, or one you already saved`
            : 'Who is this? A new name, or one you already saved'}
        </label>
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
            {#each known.filter((k) => k !== wrong) as k (k)}<option value={k}></option>{/each}
          </datalist>
          <button class="btn" disabled={busy || !name.trim() || sameAsWrong}>
            {busy ? 'Learning the voice…' : 'Save voice'}
          </button>
        </div>
        <p class="note">
          The worker listens to this recording again to learn the voice. It takes up to a minute,
          longer while a batch is running.
          {#if wrong}
            Samples of {wrong} that sound like this voice are removed, so they stop naming it
            {wrong}; older recordings are re-checked.
          {/if}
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

  .not {
    display: inline-grid;
    place-items: center;
    align-self: center;
    width: var(--ctl-s, 2rem);
    height: var(--ctl-s, 2rem);
    /* Full-size tap target that does not push the line of names down. */
    margin: -0.5rem 0 -0.5rem calc(var(--s2) * -0.5);
    border-radius: 50%;
    color: var(--ink-2);
  }

  .not:hover,
  .not[aria-expanded='true'] {
    color: var(--ink);
    background: var(--hover);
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
