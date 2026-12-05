<script lang="ts">
  // A bookmark on a strip of time: a small dot inside the box that takes its clicks. It goes in a
  // positioned lane that is --strip wide and fills the lane's height; --rise lifts the dot off the
  // lane's lower edge. `x`, `before` and `after` are px along the strip. The box ends halfway to a
  // neighbouring dot, so two bookmarks close together each keep their own.
  let {
    x,
    before,
    after,
    label,
    tabindex = 0,
    onclick,
    onkeydown,
    onfocus,
  }: {
    x: number;
    before: number | undefined;
    after: number | undefined;
    label: string;
    tabindex?: number;
    onclick: () => void;
    onkeydown?: (e: KeyboardEvent) => void;
    onfocus?: () => void;
  } = $props();
</script>

<button
  {tabindex}
  {onclick}
  {onkeydown}
  {onfocus}
  aria-label={label}
  title={label}
  style:--x="{x}px"
  style:--from={before === undefined ? '0px' : `${(before + x) / 2}px`}
  style:--to={after === undefined ? 'var(--strip)' : `${(x + after) / 2}px`}
></button>

<style>
  button {
    /* The dot stays whole at either end of the strip. */
    --at: clamp(var(--dot) / 2, var(--x), var(--strip) - var(--dot) / 2);
    --left: max(var(--from), var(--at) - var(--hit) / 2);
    position: absolute;
    top: 0;
    bottom: 0;
    left: var(--left);
    width: calc(min(var(--to), var(--at) + var(--hit) / 2) - var(--left));
    pointer-events: auto;
  }

  button::after {
    position: absolute;
    bottom: var(--rise);
    left: calc(var(--at) - var(--left) - var(--dot) / 2);
    width: var(--dot);
    height: var(--dot);
    border-radius: 50%;
    background: var(--blue);
    /* A ring of the ground keeps the dot apart from a trace, a mark or another dot under it. */
    box-shadow: 0 0 0 var(--s0) var(--ground, var(--paper));
    content: '';
  }

  button:hover::after {
    box-shadow:
      0 0 0 var(--s0) var(--ground, var(--paper)),
      0 0 0 calc(var(--s0) + var(--s1)) var(--sel);
  }

  button:active::after {
    background: color-mix(in srgb, var(--ink) 16%, var(--blue));
  }

  /* The ring goes round the dot, not round the box. */
  button:focus-visible {
    outline: none;
  }

  button:focus-visible::after {
    outline: var(--mark) solid var(--blue);
    outline-offset: var(--hair);
  }
</style>
