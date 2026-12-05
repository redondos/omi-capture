<script lang="ts">
  import { ApiError, api, describe } from '../lib/api';
  import { clockSeconds, dateLong, duration, localDate } from '../lib/format';
  import { session } from '../lib/session.svelte';
  import type { DeleteResult } from '../lib/types';
  import { passkeyProblem } from '../lib/webauthn';
  import Icon from './Icon.svelte';

  interface Target {
    id: string;
    start_ts: number;
    audio_seconds: number;
  }

  let {
    chunk,
    tz,
    onclose,
    ondeleted,
  }: {
    chunk: Target | null;
    tz: string;
    onclose: () => void;
    ondeleted: (result: DeleteResult) => void;
  } = $props();

  let dialog = $state<HTMLDialogElement | null>(null);
  let phase = $state<'confirm' | 'deleting' | 'passkey' | 'done'>('confirm');
  let passkeyNeeded = $state(false);
  let problem = $state<string | null>(null);
  let result = $state<DeleteResult | null>(null);

  const busy = $derived(phase === 'deleting' || phase === 'passkey');

  $effect(() => {
    if (!dialog) return;
    if (chunk && !dialog.open) {
      phase = 'confirm';
      passkeyNeeded = false;
      problem = null;
      result = null;
      dialog.showModal();
    } else if (!chunk && dialog.open) {
      dialog.close();
    }
  });

  async function remove(afterPasskey: boolean): Promise<void> {
    if (!chunk) return;
    phase = 'deleting';
    problem = null;
    try {
      result = await api.deleteChunk(chunk.id);
      phase = 'done';
      ondeleted(result);
    } catch (e) {
      const code = e instanceof ApiError ? e.code : null;
      if (code === 'reauth' && !afterPasskey) {
        await confirmWithPasskey();
        return;
      }
      phase = 'confirm';
      if (code === 'reauth') problem = 'The server still asks for a fresh sign-in. Try the passkey again.';
      else if (code === 'deleted') problem = 'This chunk was already deleted.';
      else problem = describe(e);
    }
  }

  // The server refuses a delete more than 15 minutes after the last sign-in.
  async function confirmWithPasskey(): Promise<void> {
    phase = 'passkey';
    passkeyNeeded = true;
    problem = null;
    try {
      await session.passkeySignIn();
    } catch (e) {
      phase = 'confirm';
      problem = passkeyProblem(e);
      return;
    }
    passkeyNeeded = false;
    await remove(true);
  }
</script>

<dialog
  bind:this={dialog}
  aria-labelledby="delete-title"
  oncancel={(e) => {
    if (busy) e.preventDefault();
  }}
  onclose={onclose}
>
  {#if chunk && result}
    <div class="content">
      <h2 id="delete-title">Chunk deleted</h2>
      <dl>
        <dt>NAS</dt>
        <dd>
          {result.nas}
          {#if result.removed.length}
            <ul>
              {#each result.removed as path (path)}<li class="num">{path}</li>{/each}
            </ul>
          {/if}
        </dd>
        <dt>B2 archive</dt>
        <dd>
          {#if result.b2 === 'queued'}
            queued: the archived copies are deleted by the next B2 job run
          {:else}
            not archived: there was no archived copy to delete
          {/if}
        </dd>
        <dt>Snapshots</dt>
        <dd>{result.snapshots_note}</dd>
      </dl>
      <div class="actions">
        <button class="btn primary" onclick={() => dialog?.close()}>Done</button>
      </div>
    </div>
  {:else if chunk}
    <div class="content">
      <h2 id="delete-title">Delete this chunk?</h2>
      <p class="what">
        <time>{clockSeconds(chunk.start_ts, tz)}</time>, {dateLong(localDate(chunk.start_ts, tz))},
        {duration(chunk.audio_seconds)}
      </p>
      <ul class="facts">
        <li>
          It is removed from the NAS now: the audio, the transcript and any inbox or failed copy.
        </li>
        <li>The archived B2 copy is deleted by the next B2 job.</li>
        <li>NAS snapshots keep a copy until they expire.</li>
      </ul>
      {#if phase === 'passkey'}
        <p class="muted" role="status">
          Deleting needs a sign-in from the last 15 minutes. Confirm with your passkey.
        </p>
      {/if}
      {#if problem}
        <p class="notice bad" role="alert"><Icon name="warn" />{problem}</p>
      {/if}
      <div class="actions">
        <button class="btn" onclick={() => dialog?.close()} disabled={busy}>Cancel</button>
        <button
          class="btn danger-fill"
          onclick={() => (passkeyNeeded ? confirmWithPasskey() : remove(false))}
          disabled={busy}
        >
          {#if phase === 'deleting'}
            Deleting…
          {:else if phase === 'passkey'}
            Waiting for passkey…
          {:else if passkeyNeeded}
            Confirm with passkey and delete
          {:else}
            <Icon name="trash" />Delete chunk
          {/if}
        </button>
      </div>
    </div>
  {/if}
</dialog>

<style>
  .content {
    display: grid;
    gap: var(--s4);
    padding: var(--s5) var(--s6);
  }

  .what {
    color: var(--ink-2);
  }

  .facts {
    display: grid;
    gap: var(--s2);
    padding-left: var(--s5);
    list-style: disc;
  }

  dl {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: var(--s2) var(--s4);
    margin: 0;
  }

  dt {
    color: var(--ink-2);
  }

  dd ul {
    margin-top: var(--s1);
    color: var(--ink-2);
    font-size: var(--t1);
    overflow-wrap: anywhere;
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: var(--s2);
  }
</style>
