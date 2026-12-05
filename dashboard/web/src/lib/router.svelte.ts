// Hash routes: #/today, #/day/YYYY-MM-DD, #/days, #/search?q=, #/storage,
// #/settings. A day route carries its selection as hash query parameters
// (?hour=14&chunk=<id>&t=12.4), so Back closes the reader on a phone and a
// search result can link straight to a turn.

import { isDate } from './format';

export interface DaySelection {
  hour: number | null;
  chunk: string | null;
  /** Seconds into the chunk to seek to. */
  t: number | null;
}

export type Route =
  | ({ name: 'day'; /** null = today */ date: string | null } & DaySelection)
  | { name: 'days' }
  | { name: 'search'; q: string }
  | { name: 'storage' }
  | { name: 'settings' }
  | { name: 'unknown'; path: string };

export function parse(hash: string): Route {
  const raw = hash.replace(/^#/, '') || '/today';
  const cut = raw.indexOf('?');
  const path = cut < 0 ? raw : raw.slice(0, cut);
  const params = new URLSearchParams(cut < 0 ? '' : raw.slice(cut + 1));
  const seg = path.split('/').filter(Boolean);

  const selection = (): DaySelection => {
    const h = params.get('hour');
    const t = params.get('t');
    return {
      hour: h !== null && /^\d{1,2}$/.test(h) && Number(h) < 24 ? Number(h) : null,
      chunk: params.get('chunk') || null,
      t: t !== null && t !== '' && Number.isFinite(Number(t)) ? Math.max(0, Number(t)) : null,
    };
  };

  if (seg.length === 1) {
    switch (seg[0]) {
      case 'today':
        return { name: 'day', date: null, ...selection() };
      case 'days':
        return { name: 'days' };
      case 'search':
        return { name: 'search', q: params.get('q') ?? '' };
      case 'storage':
        return { name: 'storage' };
      case 'settings':
        return { name: 'settings' };
    }
  }
  if (seg.length === 2 && seg[0] === 'day' && isDate(seg[1])) {
    return { name: 'day', date: seg[1], ...selection() };
  }
  return { name: 'unknown', path };
}

export function dayHref(date: string | null, sel: Partial<DaySelection> = {}): string {
  const params = new URLSearchParams();
  if (sel.hour != null) params.set('hour', String(sel.hour));
  if (sel.chunk) params.set('chunk', sel.chunk);
  if (sel.t != null) params.set('t', String(sel.t));
  const query = params.toString();
  return (date ? `#/day/${date}` : '#/today') + (query ? `?${query}` : '');
}

export function searchHref(q: string): string {
  return q ? `#/search?q=${encodeURIComponent(q)}` : '#/search';
}

class Router {
  route = $state<Route>(parse(location.hash));

  constructor() {
    window.addEventListener('hashchange', () => {
      this.route = parse(location.hash);
    });
  }
}

export const router = new Router();

/** Navigate. `replace` swaps the current history entry instead of adding one. */
export function go(hash: string, opts: { replace?: boolean } = {}): void {
  if (location.hash === hash) return;
  if (opts.replace) {
    // replaceState fires no hashchange, so the route is updated by hand.
    history.replaceState(history.state, '', hash);
    router.route = parse(hash);
  } else {
    location.hash = hash;
  }
}
