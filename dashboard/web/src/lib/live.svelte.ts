import { ApiError, api, describe } from './api';
import { localDate } from './format';
import type { Status } from './types';

const POLL_MS = 30_000;

class Live {
  status = $state<Status | null>(null);
  problem = $state<string | null>(null);
  /** The server's clock, advanced locally between polls. */
  now = $state(Date.now() / 1000);
  tz = $derived(this.status?.tz ?? 'UTC');
  today = $derived(localDate(this.now, this.tz));

  #serverAhead = 0;
  #poll: ReturnType<typeof setInterval> | undefined;
  #tick: ReturnType<typeof setInterval> | undefined;

  async refresh(): Promise<void> {
    try {
      const status = await api.status();
      this.#serverAhead = status.now - Date.now() / 1000;
      this.status = status;
      this.now = status.now;
      this.problem = null;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      this.problem = describe(e);
    }
  }

  start(): void {
    void this.refresh();
    this.#poll = setInterval(() => {
      if (!document.hidden) void this.refresh();
    }, POLL_MS);
    this.#tick = setInterval(() => {
      this.now = Date.now() / 1000 + this.#serverAhead;
    }, 1000);
    document.addEventListener('visibilitychange', this.#onVisibility);
  }

  stop(): void {
    clearInterval(this.#poll);
    clearInterval(this.#tick);
    document.removeEventListener('visibilitychange', this.#onVisibility);
    this.status = null;
  }

  #onVisibility = (): void => {
    if (!document.hidden) void this.refresh();
  };
}

export const live = new Live();
