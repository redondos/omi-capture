<script lang="ts" module>
  const PATHS = {
    mark: 'M2 4h12M2 8h3l1-3 1.5 6L9 6l1 2h4M2 12h12',
    left: 'M10 3 5 8l5 5',
    right: 'm6 3 5 5-5 5',
    search: 'M11.5 7a4.5 4.5 0 1 1-9 0 4.5 4.5 0 0 1 9 0ZM10.5 10.5l3 3',
    warn: 'M8 2.5 14 13H2ZM8 6.5v3M8 11.2v.1',
    info: 'M14 8A6 6 0 1 1 2 8a6 6 0 0 1 12 0ZM8 7.5V11M8 5v.1',
    trash: 'M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.5 8.5h6l.5-8.5M6.8 7v3.5M9.2 7v3.5',
    close: 'm4 4 8 8M12 4l-8 8',
    check: 'm3.5 8.5 3 3 6-7',
    copy: 'M5.5 5.5V3H13v7.5h-2.5M3 5.5h7.5V13H3Z',
    download: 'M8 2.5v7.5M4.5 6.5 8 10l3.5-3.5M3 13h10',
    bookmark: 'M4.5 2.5h7v11L8 10.5l-3.5 3Z',
  } as const;

  export type IconName = keyof typeof PATHS;
</script>

<script lang="ts">
  let { name }: { name: IconName } = $props();
</script>

<svg class="i" viewBox="0 0 16 16" aria-hidden="true"><path d={PATHS[name]} /></svg>
