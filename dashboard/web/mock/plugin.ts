import type { IncomingMessage, ServerResponse } from 'node:http';
import type { Plugin } from 'vite';
import type { AuthState, Passkey } from '../src/lib/types';
import { World, isDate } from './data.ts';

// Chosen with ?scenario=<name> on the page URL (read from the Referer of each
// API request) or directly on an /api URL.
const SCENARIOS = ['default', 'stale', 'noprom', 'signedout', 'firstrun', 'reauth'] as const;
type Scenario = (typeof SCENARIOS)[number];

const TOTP_CODE = '123456';
const ENROLLMENT_TOKEN = 'mock-token';
const TOTP_SECRET = 'JBSWY3DPEHPK3PXP';
const LOCK_AFTER_FAILURES = 5;
const LOCK_WINDOW_S = 900;
const REAUTH_WINDOW_S = 900;
const CHALLENGE = Buffer.from('omi-mock-challenge-not-a-secret!').toString('base64url');

function scenarioOf(req: IncomingMessage, url: URL): Scenario {
  let name = url.searchParams.get('scenario');
  if (name === null && req.headers.referer && URL.canParse(req.headers.referer)) {
    name = new URL(req.headers.referer).searchParams.get('scenario');
  }
  return SCENARIOS.find((s) => s === name) ?? 'default';
}

async function readJson(req: IncomingMessage): Promise<Record<string, unknown>> {
  const parts: Buffer[] = [];
  for await (const part of req) parts.push(part as Buffer);
  if (parts.length === 0) return {};
  const value: unknown = JSON.parse(Buffer.concat(parts).toString('utf8'));
  return value !== null && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

function sendAudio(req: IncomingMessage, res: ServerResponse, wav: Buffer): void {
  const headers = {
    'Content-Type': 'audio/wav',
    'Accept-Ranges': 'bytes',
    'Cache-Control': 'private, no-store',
  };
  const range = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? '');
  if (!range || (range[1] === '' && range[2] === '')) {
    res.writeHead(200, { ...headers, 'Content-Length': String(wav.length) });
    res.end(wav);
    return;
  }
  const last = wav.length - 1;
  const start = range[1] === '' ? Math.max(0, wav.length - Number(range[2])) : Number(range[1]);
  const end = range[1] === '' || range[2] === '' ? last : Math.min(Number(range[2]), last);
  if (start > end) {
    res.writeHead(416, { ...headers, 'Content-Range': `bytes */${wav.length}` });
    res.end();
    return;
  }
  res.writeHead(206, {
    ...headers,
    'Content-Range': `bytes ${start}-${end}/${wav.length}`,
    'Content-Length': String(end - start + 1),
  });
  res.end(wav.subarray(start, end + 1));
}

export function mockApi(): Plugin {
  const world = new World();
  const passkeys: Passkey[] = [
    { label: 'iPhone', created_at: world.now() - 20 * 86_400 },
    { label: 'MacBook', created_at: world.now() - 19 * 86_400 },
  ];
  let firstRunDone = false;
  let totpConfirmed = false;
  let totpFailures: number[] = [];
  let totpLockedUntil = 0;
  let passkeyUsedAt = Number.NEGATIVE_INFINITY;

  async function handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const url = new URL(req.url ?? '/', 'http://mock');
    const method = req.method ?? 'GET';
    const scenario = scenarioOf(req, url);
    const cookie = /(?:^|;\s*)omi_session=([^;]+)/.exec(req.headers.cookie ?? '')?.[1];
    const startsSignedOut = scenario === 'signedout' || scenario === 'firstrun';
    const signedIn = startsSignedOut ? cookie === 'mock' : cookie !== 'out';
    const now = world.now();

    const send = (status: number, body: unknown, headers: Record<string, string> = {}): void => {
      res.writeHead(status, {
        'Content-Type': 'application/json',
        'Cache-Control': 'no-store',
        ...headers,
      });
      res.end(JSON.stringify(body));
    };
    const session = (value: 'mock' | 'out') => ({
      'Set-Cookie': `omi_session=${value}; Path=/; HttpOnly; SameSite=Strict`,
    });

    if (method !== 'GET' && req.headers['x-omi-csrf'] !== '1') {
      return send(403, { error: 'csrf', detail: 'Mutating requests need the X-Omi-CSRF header.' });
    }

    const seg = url.pathname.split('/').filter(Boolean).map(decodeURIComponent);

    if (seg[0] === 'auth') {
      const host = (req.headers.host ?? 'localhost').split(':')[0];
      const enrollmentOpen = scenario === 'firstrun' && !firstRunDone;
      switch (`${method} ${seg.slice(1).join('/')}`) {
        case 'GET state': {
          const state: AuthState = {
            session: signedIn,
            enrolled: {
              passkeys: enrollmentOpen ? 0 : passkeys.length,
              totp: scenario === 'firstrun' ? totpConfirmed : true,
            },
            enrollment_open: enrollmentOpen,
          };
          return send(200, state);
        }
        case 'POST enroll/begin': {
          const body = await readJson(req);
          if (enrollmentOpen && body.token !== ENROLLMENT_TOKEN) {
            return send(403, {
              error: 'bad_token',
              detail: 'That enrollment token is not valid.',
            });
          }
          if (!enrollmentOpen && !signedIn) return send(401, { error: 'auth' });
          return send(200, {
            rp: { name: 'Omi Capture (mock)', id: host },
            user: {
              id: Buffer.from('owner').toString('base64url'),
              name: 'owner',
              displayName: 'Owner',
            },
            challenge: CHALLENGE,
            pubKeyCredParams: [
              { type: 'public-key', alg: -7 },
              { type: 'public-key', alg: -257 },
            ],
            timeout: 60_000,
            attestation: 'none',
            authenticatorSelection: { residentKey: 'preferred', userVerification: 'preferred' },
            excludeCredentials: [],
          });
        }
        case 'POST enroll/finish': {
          const body = await readJson(req);
          if (body.credential === null || typeof body.credential !== 'object') {
            return send(400, { error: 'bad_credential', detail: 'No credential was sent.' });
          }
          passkeys.push({
            label: typeof body.label === 'string' && body.label ? body.label : 'Passkey',
            created_at: now,
          });
          const first = enrollmentOpen;
          firstRunDone = firstRunDone || first;
          passkeyUsedAt = now;
          return send(
            200,
            {
              ok: true,
              totp: first
                ? {
                    secret: TOTP_SECRET,
                    uri: `otpauth://totp/Omi%20Capture:owner?secret=${TOTP_SECRET}&issuer=Omi%20Capture`,
                  }
                : null,
            },
            session('mock'),
          );
        }
        case 'POST totp/confirm': {
          const body = await readJson(req);
          if (!signedIn) return send(401, { error: 'auth' });
          if (body.code !== TOTP_CODE) {
            return send(400, { error: 'bad_code', detail: 'That code does not match.' });
          }
          totpConfirmed = true;
          return send(200, { ok: true });
        }
        case 'POST login/begin':
          return send(200, {
            challenge: CHALLENGE,
            rpId: host,
            timeout: 60_000,
            userVerification: 'preferred',
            allowCredentials: [],
          });
        case 'POST login/finish': {
          const body = await readJson(req);
          if (body.credential === null || typeof body.credential !== 'object') {
            return send(400, { error: 'bad_credential', detail: 'No credential was sent.' });
          }
          passkeyUsedAt = now;
          return send(200, { ok: true }, session('mock'));
        }
        case 'POST totp/login': {
          const body = await readJson(req);
          if (now < totpLockedUntil) {
            return send(429, { error: 'locked', retry_after: Math.ceil(totpLockedUntil - now) });
          }
          if (body.code === TOTP_CODE) {
            totpFailures = [];
            return send(200, { ok: true }, session('mock'));
          }
          totpFailures = [...totpFailures.filter((t) => now - t < LOCK_WINDOW_S), now];
          if (totpFailures.length >= LOCK_AFTER_FAILURES) {
            totpFailures = [];
            totpLockedUntil = now + LOCK_WINDOW_S;
            return send(429, { error: 'locked', retry_after: LOCK_WINDOW_S });
          }
          return send(401, { error: 'bad_code', detail: 'That code is not valid.' });
        }
        case 'POST logout':
          return send(200, { ok: true }, session('out'));
        default:
          return send(404, { error: 'not_found' });
      }
    }

    if (!signedIn) return send(401, { error: 'auth' });
    const view = world.view(scenario === 'stale');

    if (method === 'GET' && seg.length === 1 && seg[0] === 'status') {
      return send(
        200,
        world.status(view, { stale: scenario === 'stale', prometheus: scenario !== 'noprom' }),
      );
    }
    if (method === 'GET' && seg.length === 2 && seg[0] === 'day') {
      return isDate(seg[1]) ? send(200, world.day(seg[1], view)) : send(404, { error: 'no_day' });
    }
    if (method === 'GET' && seg.length === 1 && seg[0] === 'days') {
      const from = url.searchParams.get('from') ?? '';
      const to = url.searchParams.get('to') ?? '';
      const days = isDate(from) && isDate(to) ? world.days(from, to, view) : null;
      return days
        ? send(200, { days })
        : send(400, { error: 'bad_range', detail: 'from and to must be dates at most 62 days apart.' });
    }
    if (method === 'GET' && seg.length === 3 && seg[0] === 'chunks' && seg[2] === 'audio') {
      const wav = world.audio(seg[1], view);
      return wav ? sendAudio(req, res, wav) : send(404, { error: 'no_chunk' });
    }
    if (seg.length === 2 && seg[0] === 'chunks' && (method === 'GET' || method === 'DELETE')) {
      const id = seg[1];
      if (method === 'DELETE') {
        if (req.headers['x-omi-confirm'] !== id) {
          return send(400, { error: 'confirm', detail: 'X-Omi-Confirm must equal the chunk id.' });
        }
        if (scenario === 'reauth' && now - passkeyUsedAt > REAUTH_WINDOW_S) {
          return send(403, { error: 'reauth' });
        }
      }
      const result = method === 'GET' ? world.chunk(id, view) : world.remove(id, view);
      if (result === null) return send(404, { error: 'no_chunk' });
      if (result === 'deleted') return send(410, { error: 'deleted' });
      return send(200, result);
    }
    if (method === 'GET' && seg.length === 1 && seg[0] === 'search') {
      const q = url.searchParams.get('q') ?? '';
      const before = url.searchParams.get('before');
      const limit = Number(url.searchParams.get('limit') ?? 50);
      if (q.length < 2 || (before !== null && !isDate(before)) || !(limit >= 1)) {
        return send(400, { error: 'bad_query', detail: 'q needs at least 2 characters.' });
      }
      return send(200, world.search(q, before, Math.min(limit, 200), view));
    }
    if (method === 'POST' && seg.length === 1 && seg[0] === 'transcribe-now') {
      return send(202, { requested_at: world.transcribeNow() });
    }
    if (method === 'GET' && seg.length === 1 && seg[0] === 'passkeys') {
      return send(200, { passkeys });
    }
    return send(404, { error: 'not_found' });
  }

  const middleware = (req: IncomingMessage, res: ServerResponse): void => {
    handle(req, res).catch((e: unknown) => {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: 'mock', detail: String(e) }));
    });
  };

  return {
    name: 'omi-mock-api',
    configureServer(server) {
      server.middlewares.use('/api', middleware);
    },
    configurePreviewServer(server) {
      server.middlewares.use('/api', middleware);
    },
  };
}
