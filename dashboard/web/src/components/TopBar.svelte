<script lang="ts">
  import { clock } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import type { Route } from '../lib/router.svelte';
  import Icon from './Icon.svelte';

  let { route }: { route: Route } = $props();

  const LINKS = [
    ['today', '#/today', 'Today'],
    ['days', '#/days', 'Days'],
    ['search', '#/search', 'Search'],
    ['storage', '#/storage', 'Storage'],
    ['settings', '#/settings', 'Settings'],
  ] as const;

  const synthetic = import.meta.env.MODE === 'mock';
  const current = $derived(
    route.name !== 'day'
      ? route.name
      : route.date === null || route.date === live.today
        ? 'today'
        : 'days',
  );
</script>

<header class="top">
  <a class="brand" href="#/today" aria-label="Omi Capture, today">
    <Icon name="mark" /><span>Omi Capture</span>
  </a>
  <nav aria-label="Main">
    {#each LINKS as [id, href, label] (id)}
      <a {href} aria-current={current === id ? 'page' : undefined}>{label}</a>
    {/each}
  </nav>
  <div class="end">
    {#if synthetic}<span class="tag"><span class="wide">synthetic&nbsp;</span>sample</span>{/if}
    {#if live.status}
      <span class="clock wide"><time>{clock(live.now, live.tz)}</time> {live.tz}</span>
    {/if}
  </div>
</header>

<style>
  .top {
    display: flex;
    align-items: center;
    gap: var(--s5);
    flex: none;
    height: var(--top);
    padding: 0 var(--s5);
    background: var(--bar);
    color: var(--on-bar-2);
    font-size: var(--t2);
  }

  .top :global(:focus-visible) {
    outline-color: var(--on-bar);
  }

  .brand {
    display: flex;
    align-items: center;
    gap: var(--s2);
    color: var(--on-bar);
    font: 700 var(--t4) / 1 var(--sans);
  }

  nav {
    display: flex;
    align-self: stretch;
    font-size: var(--t3);
  }

  nav a {
    display: flex;
    align-items: center;
    padding: 0 var(--s3);
    border-block: var(--mark) solid transparent;
  }

  nav a:hover {
    color: var(--on-bar);
  }

  nav a[aria-current] {
    border-bottom-color: var(--on-bar);
    color: var(--on-bar);
    font-weight: 500;
  }

  .end {
    display: flex;
    align-items: center;
    gap: var(--s4);
    margin-left: auto;
    white-space: nowrap;
  }

  .tag {
    display: inline-flex;
    align-items: center;
    height: var(--s5);
    padding: 0 var(--s2);
    border: 1px solid var(--on-bar-2);
    border-radius: var(--r-s);
    font-size: var(--t1);
  }

  .clock time {
    color: var(--on-bar);
  }

  @media (max-width: 720px) {
    .top {
      gap: var(--s1);
      padding: 0 var(--s3);
    }

    .brand span,
    .wide {
      display: none;
    }

    nav a {
      padding: 0 var(--s2);
    }
  }
</style>
