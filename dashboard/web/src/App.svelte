<script lang="ts">
  import { onMount } from 'svelte';
  import Shell from './Shell.svelte';
  import { session } from './lib/session.svelte';
  import SignIn from './routes/SignIn.svelte';

  onMount(() => {
    void session.refresh();
  });
</script>

{#if session.phase === 'in'}
  <Shell />
{:else if session.phase === 'out' && session.auth}
  <SignIn auth={session.auth} />
{:else if session.phase === 'unreachable'}
  <main class="boot">
    <h1>Omi Capture</h1>
    <p role="alert">{session.problem}</p>
    <button class="btn" onclick={() => session.refresh()}>Try again</button>
  </main>
{:else}
  <main class="boot" aria-busy="true"><p class="muted">Loading…</p></main>
{/if}

<style>
  .boot {
    display: grid;
    place-content: center;
    justify-items: start;
    gap: var(--s3);
    height: 100%;
    padding: var(--s5);
  }
</style>
