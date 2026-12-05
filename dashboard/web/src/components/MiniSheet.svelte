<script lang="ts">
  let { coverage }: { coverage: number[] } = $props();

  const ROW = 4;

  const hours = $derived(coverage.reduce((sum, c) => sum + c, 0));
</script>

<svg
  class="mini"
  viewBox="0 0 100 {coverage.length * ROW}"
  preserveAspectRatio="none"
  role="img"
  aria-label="{hours.toFixed(1)} of {coverage.length} hours recorded"
>
  {#each coverage as fraction, row (row)}
    {@const y = row * ROW + ROW / 2}
    <line class="track" x1="0" x2="100" y1={y} y2={y} />
    {#if fraction > 0}
      <line class="trace" x1="0" x2={Math.min(1, fraction) * 100} y1={y} y2={y} />
    {/if}
  {/each}
</svg>

<style>
  .mini {
    display: block;
    width: 100%;
    height: var(--mini);
  }

  line {
    vector-effect: non-scaling-stroke;
  }

  .track {
    stroke: var(--rule-soft);
  }

  .trace {
    stroke: var(--ink);
    stroke-width: 1.5;
  }
</style>
