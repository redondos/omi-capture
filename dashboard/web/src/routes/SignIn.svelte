<script lang="ts">
  import Icon from '../components/Icon.svelte';
  import { ApiError, api, describe } from '../lib/api';
  import { duration } from '../lib/format';
  import { session } from '../lib/session.svelte';
  import type { AuthState } from '../lib/types';
  import { createPasskey, passkeyProblem, passkeysSupported } from '../lib/webauthn';

  let { auth }: { auth: AuthState } = $props();

  const SIX_DIGITS = '[0-9]{6}';
  const DEFAULT_LOCK_S = 900;
  const synthetic = import.meta.env.MODE === 'mock';
  const supported = passkeysSupported();

  let busy = $state(false);
  let problem = $state<string | null>(null);

  let codeOpen = $state(false);
  let code = $state('');
  let codeProblem = $state<string | null>(null);
  let codeInput = $state<HTMLInputElement | null>(null);
  let lockedUntilMs = $state(0);
  let nowMs = $state(Date.now());

  let token = $state('');
  let label = $state('');
  let totp = $state<{ secret: string; uri: string } | null>(null);
  let confirmCode = $state('');
  let confirmProblem = $state<string | null>(null);
  let copied = $state<'secret' | 'uri' | null>(null);
  let copyProblem = $state(false);

  const lockedFor = $derived(Math.max(0, Math.ceil((lockedUntilMs - nowMs) / 1000)));
  const locked = $derived(lockedFor > 0);

  $effect(() => {
    if (!locked) return;
    const timer = setInterval(() => (nowMs = Date.now()), 1000);
    return () => clearInterval(timer);
  });

  $effect(() => {
    if (codeOpen) codeInput?.focus();
  });

  async function withPasskey(): Promise<void> {
    busy = true;
    problem = null;
    try {
      await session.passkeySignIn();
      await session.refresh();
    } catch (e) {
      problem = passkeyProblem(e);
    } finally {
      busy = false;
    }
  }

  async function withCode(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    busy = true;
    codeProblem = null;
    try {
      await api.totpLogin(code);
      await session.refresh();
    } catch (err) {
      if (err instanceof ApiError && err.code === 'locked') {
        const wait = err.body.retry_after;
        nowMs = Date.now();
        lockedUntilMs = nowMs + (typeof wait === 'number' ? wait : DEFAULT_LOCK_S) * 1000;
        code = '';
      } else if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
        codeProblem = 'That code was not accepted. Wait for the next one and try again.';
      } else {
        codeProblem = describe(err);
      }
    } finally {
      busy = false;
    }
  }

  async function enroll(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    busy = true;
    problem = null;
    try {
      const options = await api.enrollBegin(token.trim());
      const done = await api.enrollFinish(await createPasskey(options), label.trim() || 'Passkey');
      // The secret is returned once, so the session is only picked up after
      // the owner has had the chance to store and confirm it.
      if (done.totp) totp = done.totp;
      else await session.refresh();
    } catch (err) {
      problem =
        err instanceof ApiError && err.status === 403
          ? 'That enrollment token was not accepted.'
          : passkeyProblem(err);
    } finally {
      busy = false;
    }
  }

  async function confirm(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    busy = true;
    confirmProblem = null;
    try {
      await api.totpConfirm(confirmCode);
      await session.refresh();
    } catch (err) {
      confirmProblem =
        err instanceof ApiError && err.status >= 400 && err.status < 500
          ? 'That code does not match. Wait for the next one and try again.'
          : describe(err);
    } finally {
      busy = false;
    }
  }

  async function copy(what: 'secret' | 'uri'): Promise<void> {
    if (!totp) return;
    try {
      await navigator.clipboard.writeText(totp[what]);
      copied = what;
      copyProblem = false;
    } catch {
      copied = null;
      copyProblem = true;
    }
  }
</script>

<svelte:head><title>Sign in · Omi Capture</title></svelte:head>

<main class="signin">
  <div class="col">
    {#if totp}
      <h1>Authenticator code</h1>
      <p>
        The passkey is created. This secret is shown once: add it to an authenticator app now,
        then enter the current code to switch the fallback on.
      </p>
      <div class="secret">
        <code>{totp.secret.replace(/(.{4})(?=.)/g, '$1 ')}</code>
        <button class="btn" onclick={() => copy('secret')}>
          <Icon name={copied === 'secret' ? 'check' : 'copy'} />{copied === 'secret'
            ? 'Copied'
            : 'Copy secret'}
        </button>
      </div>
      <div class="secret">
        <code class="uri">{totp.uri}</code>
        <button class="btn" onclick={() => copy('uri')}>
          <Icon name={copied === 'uri' ? 'check' : 'copy'} />{copied === 'uri'
            ? 'Copied'
            : 'Copy setup link'}
        </button>
      </div>
      {#if copyProblem}
        <p class="note" role="alert">Copying was blocked. Select the text and copy it by hand.</p>
      {/if}
      <form onsubmit={confirm}>
        <label for="confirm-code">Current code from the app</label>
        <div class="line">
          <input
            id="confirm-code"
            class="field num code"
            inputmode="numeric"
            autocomplete="one-time-code"
            pattern={SIX_DIGITS}
            maxlength="6"
            required
            bind:value={confirmCode}
          />
          <button class="btn primary" disabled={busy || confirmCode.length !== 6}>
            Confirm code
          </button>
        </div>
        {#if confirmProblem}
          <p class="notice bad" role="alert"><Icon name="warn" />{confirmProblem}</p>
        {/if}
      </form>
      <button class="link" onclick={() => session.refresh()}>
        Continue without an authenticator code
      </button>
      <p class="note">
        Without a confirmed code the passkey is the only way in, and the secret is not shown
        again.
      </p>
    {:else if auth.enrollment_open}
      <h1><Icon name="mark" />Set up Omi Capture</h1>
      <p>
        No passkey exists yet. Enter the enrollment token to create the first one on this device.
      </p>
      <form onsubmit={enroll}>
        <label for="enroll-token">Enrollment token</label>
        <input
          id="enroll-token"
          class="field num"
          autocomplete="off"
          autocapitalize="off"
          spellcheck="false"
          required
          bind:value={token}
        />
        <label for="enroll-label">Name for this passkey</label>
        <input
          id="enroll-label"
          class="field"
          placeholder="iPhone"
          maxlength="40"
          autocomplete="off"
          bind:value={label}
        />
        <button class="btn primary tall" disabled={busy || !supported || !token.trim()}>
          {busy ? 'Waiting for passkey…' : 'Create passkey'}
        </button>
      </form>
      {#if !supported}
        <p class="note">This browser has no passkey support, so setup cannot finish here.</p>
      {/if}
      {#if problem}
        <p class="notice bad" role="alert"><Icon name="warn" />{problem}</p>
      {/if}
      {#if synthetic}
        <p class="note">Synthetic sample: the enrollment token is mock-token, the code 123456.</p>
      {/if}
    {:else}
      <h1><Icon name="mark" />Omi Capture</h1>
      <p>Private dashboard. Sign in to see the day sheet and the transcripts.</p>
      <button class="btn primary tall" onclick={withPasskey} disabled={busy || !supported}>
        {busy && !codeOpen ? 'Waiting for passkey…' : 'Sign in with passkey'}
      </button>
      {#if !supported}
        <p class="note">This browser has no passkey support. Use the authenticator code.</p>
      {/if}
      {#if problem}
        <p class="notice bad" role="alert"><Icon name="warn" />{problem}</p>
      {/if}

      {#if !auth.enrolled.totp}
        <p class="note">No authenticator code is set up, so the passkey is the only way in.</p>
      {:else if !codeOpen}
        <button class="link" onclick={() => (codeOpen = true)}>Use authenticator code</button>
      {:else}
        <form onsubmit={withCode}>
          <label for="totp-code">Authenticator code</label>
          <div class="line">
            <input
              id="totp-code"
              class="field num code"
              inputmode="numeric"
              autocomplete="one-time-code"
              pattern={SIX_DIGITS}
              maxlength="6"
              required
              disabled={locked}
              bind:value={code}
              bind:this={codeInput}
            />
            <button class="btn" disabled={busy || locked || code.length !== 6}>Sign in</button>
          </div>
          {#if locked}
            <p class="notice bad" role="alert">
              <Icon name="warn" />Too many wrong codes. The authenticator code is locked for
              {duration(lockedFor)}; the passkey still works.
            </p>
          {:else if codeProblem}
            <p class="notice bad" role="alert"><Icon name="warn" />{codeProblem}</p>
          {/if}
        </form>
        {#if synthetic}
          <p class="note">Synthetic sample: the code is 123456.</p>
        {/if}
      {/if}
    {/if}
  </div>
</main>

<style>
  .signin {
    display: grid;
    place-items: center;
    min-height: 100%;
    padding: var(--s6) var(--s5);
  }

  .col {
    display: grid;
    justify-items: start;
    gap: var(--s4);
    width: min(100%, 23rem);
  }

  h1 {
    display: flex;
    align-items: center;
    gap: var(--s2);
    font-size: var(--t6);
    letter-spacing: -0.02em;
  }

  h1 :global(.i) {
    width: var(--s6);
    height: var(--s6);
    color: var(--pen);
  }

  .col > p {
    font-size: var(--t4);
    line-height: 1.5;
  }

  .col > .note,
  .col > .notice {
    font-size: var(--t3);
    line-height: 1.4;
  }

  .note {
    color: var(--ink-2);
  }

  .tall {
    width: 100%;
    height: var(--ctl-xl);
    font-size: var(--t4);
  }

  .link {
    font-size: var(--t4);
  }

  form {
    display: grid;
    gap: var(--s2);
    width: 100%;
  }

  form label {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  form .field {
    height: var(--ctl-l);
    font-size: var(--t4);
  }

  form .tall {
    margin-top: var(--s2);
  }

  .line {
    display: flex;
    gap: var(--s2);
  }

  .line .btn {
    height: var(--ctl-l);
  }

  .code {
    flex: 1;
    letter-spacing: 0.3em;
  }

  .secret {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--s3);
    width: 100%;
    padding: var(--s3);
    border: 1px solid var(--rule);
    border-radius: var(--r);
    background: var(--paper-raised);
  }

  code {
    min-width: 0;
    font: 500 var(--t4) / 1.4 var(--mono);
    overflow-wrap: anywhere;
    user-select: all;
  }

  .uri {
    color: var(--ink-2);
    font-size: var(--t1);
    font-weight: 400;
  }
</style>
