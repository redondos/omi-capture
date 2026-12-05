<script lang="ts">
  import Icon from '../components/Icon.svelte';
  import { ApiError, api, describe, voiceOutcome } from '../lib/api';
  import { dateLong, localDate, plural } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import { session } from '../lib/session.svelte';
  import { type ThemePref, theme } from '../lib/theme.svelte';
  import type { Passkey, Voices } from '../lib/types';
  import { createPasskey, passkeyProblem, passkeysSupported } from '../lib/webauthn';

  const THEMES: [ThemePref, string][] = [
    ['system', 'System'],
    ['light', 'Light'],
    ['dark', 'Dark'],
  ];
  const supported = passkeysSupported();

  let passkeys = $state<Passkey[] | null>(null);
  let listProblem = $state<string | null>(null);
  let label = $state('');
  let adding = $state(false);
  let added = $state<string | null>(null);
  let addProblem = $state<string | null>(null);
  let signingOut = $state(false);
  let signOutProblem = $state<string | null>(null);

  async function loadPasskeys(): Promise<void> {
    try {
      passkeys = (await api.passkeys()).passkeys;
      listProblem = null;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      listProblem = describe(e);
    }
  }

  void loadPasskeys();

  let voices = $state<Voices | null>(null);
  let voicesProblem = $state<string | null>(null);
  let removing = $state<string | null>(null);
  let removeProblem = $state<string | null>(null);

  async function loadVoices(): Promise<void> {
    try {
      voices = await api.voices();
      voicesProblem = null;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      voicesProblem = describe(e);
    }
  }

  void loadVoices();

  // The server wants a sign-in from the last 15 minutes before forgetting a voice.
  async function removeVoice(name: string, afterPasskey = false): Promise<void> {
    removing = name;
    removeProblem = null;
    try {
      const { request } = await api.removeVoice(name);
      const outcome = await voiceOutcome(request);
      if (!outcome) removeProblem = 'The worker has not answered yet; reload this page later.';
      else if (outcome.status !== 'ok') removeProblem = outcome.reason ?? 'The voice was not removed.';
    } catch (e) {
      if (e instanceof ApiError && e.code === 'reauth' && !afterPasskey) {
        try {
          await session.passkeySignIn();
        } catch (err) {
          removeProblem = passkeyProblem(err);
          removing = null;
          return;
        }
        return removeVoice(name, true);
      }
      removeProblem = describe(e);
    }
    removing = null;
    await loadVoices();
  }

  async function addPasskey(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    const name = label.trim() || 'Passkey';
    adding = true;
    added = null;
    addProblem = null;
    try {
      const options = await api.enrollBegin();
      await api.enrollFinish(await createPasskey(options), name);
      added = name;
      label = '';
      await Promise.all([loadPasskeys(), session.refresh()]);
    } catch (err) {
      addProblem = passkeyProblem(err);
    } finally {
      adding = false;
    }
  }

  async function signOut(): Promise<void> {
    signingOut = true;
    signOutProblem = null;
    try {
      await session.signOut();
    } catch (e) {
      signOutProblem = describe(e);
      signingOut = false;
    }
  }
</script>

<div class="page">
  <header><h1>Settings</h1></header>

  <section>
    <h2 id="theme-title">Theme</h2>
    <div class="themes" role="radiogroup" aria-labelledby="theme-title">
      {#each THEMES as [value, text] (value)}
        <label>
          <input
            type="radio"
            name="theme"
            {value}
            checked={theme.pref === value}
            onchange={() => theme.set(value)}
          />{text}
        </label>
      {/each}
    </div>
    <p class="note">
      System follows this device's light or dark setting.
      {theme.remembered
        ? 'The choice is remembered on this device.'
        : 'This browser refused to store the choice, so it lasts until the page is closed.'}
    </p>
  </section>

  <section>
    <h2>Passkeys</h2>
    {#if passkeys?.length}
      <ul class="keys">
        {#each passkeys as key, i (i)}
          <li>
            <b>{key.label}</b>
            <span>added {dateLong(localDate(key.created_at, live.tz))}</span>
          </li>
        {/each}
      </ul>
    {:else if passkeys}
      <p class="note">No passkeys are listed.</p>
    {:else if listProblem}
      <p class="note">
        The passkey list could not be loaded: {listProblem}
        {plural(session.auth?.enrolled.passkeys ?? 0, 'passkey')} enrolled.
      </p>
    {:else}
      <p class="note" aria-busy="true">Loading passkeys…</p>
    {/if}

    <form onsubmit={addPasskey}>
      <label for="passkey-label">Add a passkey on this device</label>
      <div class="line">
        <input
          id="passkey-label"
          class="field"
          placeholder="Name, for example iPhone"
          maxlength="40"
          autocomplete="off"
          bind:value={label}
        />
        <button class="btn" disabled={adding || !supported}>
          {adding ? 'Waiting for passkey…' : 'Add passkey'}
        </button>
      </div>
    </form>
    {#if !supported}
      <p class="note">This browser has no passkey support.</p>
    {/if}
    {#if added}
      <p class="done" role="status"><Icon name="check" />Added “{added}”.</p>
    {/if}
    {#if addProblem}
      <p class="notice bad" role="alert"><Icon name="warn" />{addProblem}</p>
    {/if}
    <p class="note">
      Authenticator code: {session.auth?.enrolled.totp ? 'active' : 'not confirmed'}.
    </p>
  </section>

  <section>
    <h2>Voices</h2>
    {#if voices?.names.length}
      <ul class="keys">
        {#each voices.names as v (v.name)}
          <li>
            <b>{v.name}</b>
            <span>{plural(v.prints, 'voice sample')}</span>
            <button class="btn" disabled={removing !== null} onclick={() => removeVoice(v.name)}>
              {removing === v.name ? 'Removing…' : 'Forget'}
            </button>
          </li>
        {/each}
      </ul>
    {:else if voices}
      <p class="note">
        No voice is known yet, so everyone shows as Speaker 1, 2… Open a recording where you talk
        and choose Name this voice next to your speaker.
      </p>
    {:else if voicesProblem}
      <p class="note">The voices could not be loaded: {voicesProblem}</p>
    {:else}
      <p class="note" aria-busy="true">Loading voices…</p>
    {/if}
    {#if voices?.relabel && voices.relabel.total}
      <p class="note" role="status">
        {#if voices.relabel.done}
          Older recordings re-checked: {voices.relabel.changed} renamed of {voices.relabel.total}.
        {:else}
          Re-checking older recordings while the worker is idle: {voices.relabel.checked} of
          {voices.relabel.total} so far, {voices.relabel.changed} renamed.
        {/if}
      </p>
    {/if}
    {#if voices?.pending.length}
      <p class="note">{plural(voices.pending.length, 'request')} waiting for the worker.</p>
    {/if}
    {#if removeProblem}
      <p class="notice bad" role="alert"><Icon name="warn" />{removeProblem}</p>
    {/if}
    <p class="note">
      More samples from different places make recognition steadier. Forget removes every sample of
      that name, and older recordings turn back into Speaker numbers.
    </p>
  </section>

  <section>
    <h2>Session</h2>
    <p class="note">A session lasts 12 hours and slides for up to 7 days.</p>
    <button class="btn" onclick={signOut} disabled={signingOut}>Sign out</button>
    {#if signOutProblem}
      <p class="notice bad" role="alert"><Icon name="warn" />{signOutProblem}</p>
    {/if}
  </section>
</div>

<style>
  section {
    display: grid;
    justify-items: start;
    gap: var(--s3);
    max-width: 34rem;
    padding: var(--s5) 0;
    border-top: 1px solid var(--rule);
  }

  h2 {
    font-size: var(--t4);
    letter-spacing: 0;
  }

  .note {
    color: var(--ink-2);
  }

  .themes {
    display: inline-flex;
    border: 1px solid var(--rule-strong);
    border-radius: var(--r);
    background: var(--paper-raised);
  }

  .themes label {
    display: flex;
    align-items: center;
    height: var(--ctl);
    padding: 0 var(--s4);
    font: 500 var(--t2) / 1 var(--sans);
    cursor: pointer;
  }

  .themes label + label {
    border-left: 1px solid var(--rule-strong);
  }

  .themes label:first-child {
    border-radius: calc(var(--r) - 1px) 0 0 calc(var(--r) - 1px);
  }

  .themes label:last-child {
    border-radius: 0 calc(var(--r) - 1px) calc(var(--r) - 1px) 0;
  }

  .themes label:has(:checked) {
    background: var(--blue);
    color: var(--on-accent);
  }

  .themes label:has(:focus-visible) {
    outline: var(--mark) solid var(--ink);
    outline-offset: var(--s0);
  }

  .themes input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }

  .keys {
    display: grid;
    width: 100%;
  }

  .keys li {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--s4);
    padding: var(--s2) 0;
    border-bottom: 1px solid var(--rule-soft);
  }

  .keys b {
    font-weight: 600;
  }

  .keys span {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  form {
    display: grid;
    gap: var(--s1);
    width: 100%;
  }

  form label {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  .line {
    display: flex;
    gap: var(--s2);
  }

  .line .field {
    flex: 1;
  }

  .done {
    display: flex;
    align-items: center;
    gap: var(--s1);
  }
</style>
