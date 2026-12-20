// Formatting helpers. Clock times and calendar days use the `tz` the API
// echoes: the browser's own zone, sent as X-Omi-TZ (api.ts), or the server's
// OMI_TZ when the API does not know it. Days and times always agree.

const formatters = new Map<string, Intl.DateTimeFormat>();

function formatter(key: string, tz: string, opts: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const id = `${key}|${tz}`;
  let f = formatters.get(id);
  if (!f) {
    f = new Intl.DateTimeFormat('en-GB', { timeZone: tz, ...opts });
    formatters.set(id, f);
  }
  return f;
}

/** "18:48" */
export function clock(ts: number, tz: string): string {
  return formatter('hm', tz, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(
    ts * 1000,
  );
}

/** "18:48:05" */
export function clockSeconds(ts: number, tz: string): string {
  return formatter('hms', tz, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).format(ts * 1000);
}

/** "14:05–14:40" */
export function clockRange(from: number, to: number, tz: string): string {
  return `${clock(from, tz)}–${clock(to, tz)}`;
}

export function localDate(ts: number, tz: string): string {
  const parts = formatter('ymd', tz, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(ts * 1000);
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? '';
  return `${part('year')}-${part('month')}-${part('day')}`;
}

export function localHour(ts: number, tz: string): number {
  const parts = formatter('h', tz, { hour: '2-digit', hourCycle: 'h23' }).formatToParts(ts * 1000);
  return Number(parts.find((p) => p.type === 'hour')?.value ?? 0);
}

// Calendar-day strings are handled as UTC noon so no zone can shift them.
function dateOf(date: string): Date {
  const [y, m, d] = date.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d, 12));
}

export function isDate(s: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
  const d = dateOf(s);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
}

export function addDays(date: string, n: number): string {
  const d = dateOf(date);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** Whole days from `b` to `a` (positive when `a` is later). */
export function dayDiff(a: string, b: string): number {
  return Math.round((dateOf(a).getTime() - dateOf(b).getTime()) / 86_400_000);
}

/** "Wed 2 Dec 2026" */
export function dateLong(date: string): string {
  return formatter('long', 'UTC', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  })
    .format(dateOf(date))
    .replace(',', '');
}

/** "Wed 2 Dec" */
export function dateShort(date: string): string {
  return formatter('short', 'UTC', { weekday: 'short', day: 'numeric', month: 'short' })
    .format(dateOf(date))
    .replace(',', '');
}

/** "42 s", "5 min 20 s", "17 min", "3 h 34 min", "2 d 4 h" */
export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 600) {
    const rest = s % 60;
    return rest ? `${Math.floor(s / 60)} min ${rest} s` : `${s / 60} min`;
  }
  return roughly(s);
}

// Minute precision and coarser, for ages and countdowns.
export function roughly(seconds: number): string {
  const m = Math.max(1, Math.round(seconds / 60));
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
  return h % 24 ? `${Math.floor(h / 24)} d ${h % 24} h` : `${h / 24} d`;
}

/** "just now", "2 min ago", "3 h 12 min ago" */
export function ago(seconds: number): string {
  return seconds < 45 ? 'just now' : `${roughly(seconds)} ago`;
}

/** "due now", "in 40 s", "in 12 min" */
export function until(seconds: number): string {
  if (seconds <= 0) return 'due now';
  if (seconds < 60) return `in ${Math.ceil(seconds)} s`;
  return `in ${roughly(seconds)}`;
}

/** Audio position or length: "0:42", "1:00", "12:05" */
export function mmss(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** Decimal units, as storage vendors count: "4.1 GB", "52 MB" */
export function bytes(n: number): string {
  const units = ['B', 'kB', 'MB', 'GB', 'TB'];
  let v = Math.max(0, n);
  let i = 0;
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000;
    i++;
  }
  const text =
    i === 0 || v >= 100 ? String(Math.round(v)) : v.toFixed(v < 10 ? 2 : 1).replace(/\.?0+$/, '');
  return `${text} ${units[i]}`;
}

const counter = new Intl.NumberFormat('en-US');

export function count(n: number): string {
  return counter.format(n);
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${count(n)} ${n === 1 ? one : many}`;
}
