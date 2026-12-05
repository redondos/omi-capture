<script lang="ts">
  import { onMount } from 'svelte';
  import StatusStrip from './components/StatusStrip.svelte';
  import TopBar from './components/TopBar.svelte';
  import { dateLong } from './lib/format';
  import { live } from './lib/live.svelte';
  import { router } from './lib/router.svelte';
  import DayPage from './routes/DayPage.svelte';
  import DaysPage from './routes/DaysPage.svelte';
  import SearchPage from './routes/SearchPage.svelte';
  import SettingsPage from './routes/SettingsPage.svelte';
  import StoragePage from './routes/StoragePage.svelte';

  const route = $derived(router.route);
  const title = $derived.by(() => {
    switch (route.name) {
      case 'day':
        return route.date && route.date !== live.today ? dateLong(route.date) : 'Today';
      case 'days':
        return 'Days';
      case 'search':
        return route.q ? `Search: ${route.q}` : 'Search';
      case 'storage':
        return 'Storage';
      case 'settings':
        return 'Settings';
      default:
        return 'Not found';
    }
  });

  onMount(() => {
    live.start();
    return () => live.stop();
  });
</script>

<svelte:head><title>{title} · Omi Capture</title></svelte:head>

<div class="shell">
  <TopBar {route} />
  {#if live.status}
    <StatusStrip status={live.status} />
    <main>
      {#if route.name === 'day'}
        <DayPage {route} />
      {:else if route.name === 'days'}
        <DaysPage />
      {:else if route.name === 'search'}
        <SearchPage q={route.q} />
      {:else if route.name === 'storage'}
        <StoragePage status={live.status} />
      {:else if route.name === 'settings'}
        <SettingsPage />
      {:else}
        <div class="page">
          <header><h1>No such page</h1></header>
          <a class="link" href="#/today">Go to today</a>
        </div>
      {/if}
    </main>
  {:else}
    <main class="wait" aria-busy={!live.problem}>
      {#if live.problem}
        <p role="alert">{live.problem}</p>
        <button class="btn" onclick={() => live.refresh()}>Try again</button>
      {:else}
        <p class="muted">Loading status…</p>
      {/if}
    </main>
  {/if}
</div>

<style>
  .shell {
    display: flex;
    flex-direction: column;
    height: 100dvh;
  }

  main {
    flex: 1;
    min-height: 0;
    overflow: auto;
  }

  .wait {
    display: grid;
    place-content: center;
    justify-items: start;
    gap: var(--s3);
    padding: var(--s5);
  }
</style>
