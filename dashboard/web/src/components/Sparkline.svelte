<script lang="ts">
  let {
    points,
    from,
    to,
    label,
  }: { points: [number, number][]; from: number; to: number; label: string } = $props();

  const W = 84;
  const H = 20;
  const PAD = 2.5;

  const x = (t: number) => ((t - from) / (to - from)) * (W - PAD) || 0;
  const y = (percent: number) => PAD + (1 - percent / 100) * (H - 2 * PAD);

  const path = $derived(
    points.map(([t, v], i) => `${i ? 'L' : 'M'}${x(t).toFixed(1)} ${y(v).toFixed(1)}`).join(''),
  );
  const last = $derived(points.at(-1));
</script>

<svg class="spark" viewBox="0 0 {W} {H}" role="img" aria-label={label}>
  <path d={path} />
  {#if last}<circle cx={x(last[0])} cy={y(last[1])} r="2" />{/if}
</svg>

<style>
  .spark {
    flex: none;
    width: var(--spark);
    height: var(--s5);
    overflow: visible;
    fill: none;
    stroke: var(--ink);
    stroke-width: 1.25;
    stroke-linejoin: round;
  }

  circle {
    fill: var(--ink);
    stroke: none;
  }
</style>
