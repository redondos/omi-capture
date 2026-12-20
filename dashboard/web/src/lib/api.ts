// Typed client for dashboard/API.md. Same origin, JSON, session cookie.

import type {
  AuthState,
  Chunk,
  Day,
  Days,
  DeleteResult,
  EnrollResult,
  Passkey,
  SearchResponse,
  Status,
  VoiceResult,
  Voices,
} from './types';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    /** The API's `error` code, or `network` / `http_<status>` when it sent none. */
    readonly code: string,
    readonly detail: string | null,
    readonly body: Record<string, unknown> = {},
  ) {
    super(detail ?? code);
    this.name = 'ApiError';
  }
}

/** Words for an error the UI has no specific message for. */
export function describe(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === 'network') return 'The dashboard API did not answer.';
    return e.detail ?? `The API answered ${e.status} (${e.code}).`;
  }
  return e instanceof Error ? e.message : String(e);
}

// The browser's IANA zone. The API cuts local days in it and echoes it as
// `tz`, which every clock time and date is formatted in (format.ts).
const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

let onSignedOut: () => void = () => {};

/** Called when any endpoint outside /api/auth answers 401. */
export function setSignedOutHandler(fn: () => void): void {
  onSignedOut = fn;
}

async function request<T>(
  method: 'GET' | 'POST' | 'DELETE',
  path: string,
  opts: { body?: unknown; headers?: Record<string, string> } = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...opts.headers };
  if (browserZone) headers['X-Omi-TZ'] = browserZone;
  // Every mutating request carries the CSRF header.
  if (method !== 'GET') headers['X-Omi-CSRF'] = '1';
  let body: string | undefined;
  if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.body);
  }

  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers,
      body,
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch {
    throw new ApiError(0, 'network', null);
  }

  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const obj = (data !== null && typeof data === 'object' ? data : {}) as Record<string, unknown>;
    if (res.status === 401 && !path.startsWith('/auth/')) onSignedOut();
    throw new ApiError(
      res.status,
      typeof obj.error === 'string' ? obj.error : `http_${res.status}`,
      typeof obj.detail === 'string' ? obj.detail : null,
      obj,
    );
  }
  return data as T;
}

const chunkPath = (id: string) => `/chunks/${encodeURIComponent(id)}`;

/** Poll until omi-worker answers a voice request; null if it takes longer than `limitMs`. */
export async function voiceOutcome(id: string, limitMs = 5 * 60_000): Promise<VoiceResult | null> {
  const until = Date.now() + limitMs;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, 3000));
    const found = (await api.voices()).results.find((r) => r.id === id);
    if (found) return found;
  }
  return null;
}

export const api = {
  status: () => request<Status>('GET', '/status'),
  day: (date: string) => request<Day>('GET', `/day/${date}`),
  days: (from: string, to: string) => request<Days>('GET', `/days?from=${from}&to=${to}`),
  chunk: (id: string) => request<Chunk>('GET', chunkPath(id)),
  audioUrl: (id: string) => `/api${chunkPath(id)}/audio`,
  search: (q: string, before: string | null, limit = 50) => {
    const params = new URLSearchParams({ q, limit: String(limit) });
    if (before) params.set('before', before);
    return request<SearchResponse>('GET', `/search?${params}`);
  },
  /** Only call after the confirmation dialog: the id doubles as the confirmation. */
  deleteChunk: (id: string) =>
    request<DeleteResult>('DELETE', chunkPath(id), { headers: { 'X-Omi-Confirm': id } }),
  transcribeNow: () => request<{ requested_at: number }>('POST', '/transcribe-now'),
  voices: () => request<Voices>('GET', '/voices'),
  /** With `not` (correcting a recognized speaker) it needs a sign-in from the last 15 minutes. */
  enrollVoice: (chunk: string, speaker: number, name: string, not?: string) =>
    request<{ request: string }>('POST', '/voices/enroll', { body: { chunk, speaker, name, not } }),
  /** Needs a sign-in from the last 15 minutes, like delete. */
  removeVoice: (name: string) =>
    request<{ request: string }>('POST', '/voices/remove', { body: { name } }),

  authState: () => request<AuthState>('GET', '/auth/state'),
  /** With a token on first run; with only the session to add another passkey. */
  enrollBegin: (token?: string) =>
    request<unknown>('POST', '/auth/enroll/begin', { body: token ? { token } : {} }),
  enrollFinish: (credential: unknown, label: string) =>
    request<EnrollResult>('POST', '/auth/enroll/finish', { body: { credential, label } }),
  totpConfirm: (code: string) =>
    request<{ ok: boolean }>('POST', '/auth/totp/confirm', { body: { code } }),
  loginBegin: () => request<unknown>('POST', '/auth/login/begin'),
  loginFinish: (credential: unknown) =>
    request<{ ok: boolean }>('POST', '/auth/login/finish', { body: { credential } }),
  totpLogin: (code: string) =>
    request<{ ok: boolean }>('POST', '/auth/totp/login', { body: { code } }),
  logout: () => request<{ ok: boolean }>('POST', '/auth/logout'),
  passkeys: () => request<{ passkeys: Passkey[] }>('GET', '/passkeys'),
};
