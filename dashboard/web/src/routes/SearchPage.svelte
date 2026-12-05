<script lang="ts">
  import { untrack } from 'svelte';
  import Icon from '../components/Icon.svelte';
  import { ApiError, api, describe } from '../lib/api';
  import { clockSeconds, dateLong, localDate, localHour, plural } from '../lib/format';
  import { live } from '../lib/live.svelte';
  import { dayHref, go, searchHref } from '../lib/router.svelte';
  import type { SearchResult } from '../lib/types';

  let { q }: { q: string } = $props();

  const MIN_CHARS = 2;

  let draft = $state('');
  let results = $state<SearchResult[]>([]);
  let nextBefore = $state<string | null>(null);
  let searched = $state<string | null>(null);
  let busy = $state(false);
  let problem = $state<string | null>(null);
  let input = $state<HTMLInputElement | null>(null);
  let request = 0;

  const tz = $derived(live.tz);
  const groups = $derived.by(() => {
    const byDay: { date: string; items: SearchResult[] }[] = [];
    for (const r of results) {
      const date = localDate(r.start_ts + r.turn_start, tz);
      const last = byDay.at(-1);
      if (last?.date === date) last.items.push(r);
      else byDay.push({ date, items: [r] });
    }
    return byDay;
  });

  async function run(query: string, before: string | null): Promise<void> {
    const mine = ++request;
    busy = true;
    problem = null;
    try {
      const page = await api.search(query, before);
      if (mine !== request) return;
      results = before ? [...results, ...page.results] : page.results;
      nextBefore = page.next_before;
      searched = query;
    } catch (e) {
      if (mine !== request || (e instanceof ApiError && e.status === 401)) return;
      problem = describe(e);
    } finally {
      if (mine === request) busy = false;
    }
  }

  $effect(() => {
    const query = q.trim();
    draft = q;
    untrack(() => {
      if (query.length >= MIN_CHARS) {
        void run(query, null);
      } else {
        request++;
        results = [];
        nextBefore = null;
        searched = null;
        problem = null;
        busy = false;
        input?.focus();
      }
    });
  });

  function submit(e: SubmitEvent): void {
    e.preventDefault();
    go(searchHref(draft.trim()));
  }

  function hrefOf(r: SearchResult): string {
    const date = localDate(r.start_ts, tz);
    return dayHref(date === live.today ? null : date, {
      hour: localHour(r.start_ts, tz),
      chunk: r.chunk_id,
      t: r.turn_start,
    });
  }

  function parts(r: SearchResult): [string, string, string] {
    const [from, to] = r.match;
    if (!(from >= 0 && to > from && to <= r.snippet.length)) return [r.snippet, '', ''];
    return [r.snippet.slice(0, from), r.snippet.slice(from, to), r.snippet.slice(to)];
  }
</script>

<div class="page">
  <header>
    <h1>Search</h1>
    <p>Finds text inside transcript turns, ignoring case and accents. Newest first.</p>
  </header>

  <form role="search" onsubmit={submit}>
    <label class="sr-only" for="search-q">Search transcripts</label>
    <input
      id="search-q"
      class="field"
      type="search"
      placeholder="Search transcripts"
      minlength={MIN_CHARS}
      autocomplete="off"
      spellcheck="false"
      bind:value={draft}
      bind:this={input}
    />
    <button class="btn primary" disabled={busy || draft.trim().length < MIN_CHARS}>
      <Icon name="search" />Search
    </button>
  </form>

  {#if problem}
    <p class="notice bad" role="alert"><Icon name="warn" />{problem}</p>
  {/if}

  {#if searched !== null}
    <p class="summary" role="status">
      {plural(results.length, 'match', 'matches')} for “{searched}”{#if nextBefore}, searched back
        to {dateLong(nextBefore)}{/if}.
    </p>

    {#each groups as group (group.date)}
      <section>
        <h2>{dateLong(group.date)}</h2>
        <ul>
          {#each group.items as r, i (i)}
            {@const [before, hit, after] = parts(r)}
            <li>
              <a href={hrefOf(r)}>
                <time>{clockSeconds(r.start_ts + r.turn_start, tz)}</time>
                <b>{r.speaker}</b>
                <span>{before}<mark>{hit}</mark>{after}</span>
              </a>
            </li>
          {/each}
        </ul>
      </section>
    {/each}

    {#if nextBefore}
      <button class="btn older" disabled={busy} onclick={() => run(searched ?? '', nextBefore)}>
        {busy ? 'Searching…' : 'Load older'}
      </button>
    {/if}
  {:else if busy}
    <p class="summary muted" aria-busy="true">Searching…</p>
  {:else}
    <p class="summary muted">Type at least {MIN_CHARS} characters, then press Enter.</p>
  {/if}
</div>

<style>
  form {
    display: flex;
    gap: var(--s2);
    max-width: 36rem;
  }

  .field {
    flex: 1;
  }

  .summary {
    margin-top: var(--s4);
    color: var(--ink-2);
  }

  .notice {
    max-width: 36rem;
    margin-top: var(--s3);
  }

  section {
    max-width: 52rem;
    margin-top: var(--s6);
  }

  h2 {
    padding-bottom: var(--s2);
    border-bottom: 1px solid var(--rule);
    font-size: var(--t3);
    letter-spacing: 0;
  }

  a {
    display: grid;
    grid-template-columns: 4.75rem 6.5rem minmax(0, 1fr);
    align-items: baseline;
    gap: var(--s3);
    padding: var(--s2);
    border-bottom: 1px solid var(--rule-soft);
  }

  a:hover {
    background: var(--hover);
  }

  a time {
    color: var(--ink-2);
    font-size: var(--t2);
  }

  a b {
    overflow: hidden;
    font-weight: 600;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  a span {
    font-size: var(--t4);
    line-height: 1.5;
  }

  mark {
    padding: 0 var(--hair);
    border-radius: var(--r-xs);
    background: color-mix(in srgb, var(--blue) 26%, transparent);
    color: inherit;
    font-weight: 600;
  }

  .older {
    margin-top: var(--s5);
  }

  @media (max-width: 720px) {
    a {
      grid-template-columns: auto minmax(0, 1fr);
      gap: 0 var(--s2);
    }

    a span {
      grid-column: 1 / -1;
    }
  }
</style>
