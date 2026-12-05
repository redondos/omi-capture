import type { Day } from './types';

export type TraceKind = 'ink' | 'media' | 'pen' | 'fail';

export interface TraceRun {
  kind: TraceKind;
  points: string;
}

const NONE = 0;
// Probably media ranks under other transcribed audio: a bucket it shares with speech stays ink.
const MEDIA = 1;
const TRANSCRIBED = 2;
const WAITING = 3;
const FAILED = 4;
const KIND: TraceKind[] = ['ink', 'media', 'ink', 'pen', 'fail'];

/** The chunk state behind every trace bucket of the day, 24 rows of 3600 / bucket_s. */
export function bucketStates(day: Day): Uint8Array {
  const perHour = Math.round(3600 / day.bucket_s);
  const states = new Uint8Array(day.hours.length * perHour).fill(NONE);
  for (const chunk of day.chunks) {
    let code = TRANSCRIBED;
    if (chunk.state === 'waiting') code = WAITING;
    else if (chunk.state === 'failed') code = FAILED;
    else if (chunk.media) code = MEDIA;
    const end = chunk.start_ts + chunk.audio_seconds;
    for (let h = 0; h < day.hours.length; h++) {
      const hourStart = day.hours[h].start_ts;
      if (end <= hourStart || chunk.start_ts >= hourStart + 3600) continue;
      const from = Math.max(0, Math.floor((chunk.start_ts - hourStart) / day.bucket_s));
      const to = Math.min(perHour, Math.ceil((end - hourStart) / day.bucket_s - 1e-6));
      for (let i = from; i < to; i++) {
        if (code > states[h * perHour + i]) states[h * perHour + i] = code;
      }
    }
  }
  return states;
}

// Stable pseudo-random 0..1 per sample, so a row draws the same on every render.
function wobble(row: number, sample: number): number {
  let h = Math.imul(row + 1, 0x9e3779b1) ^ Math.imul(sample + 1, 0x85ebca6b);
  h = Math.imul(h ^ (h >>> 15), 0x2c1b3c6d);
  return ((h ^ (h >>> 13)) >>> 0) / 4_294_967_296;
}

/**
 * Turns one hour of loudness buckets into pen runs. A bucket's loudness sets
 * how far the pen swings either side of the baseline, so the outline of a run
 * is the loudness and a zero stays a flat line. Null buckets lift the pen, and
 * a run also ends where the chunk state changes so each state gets its own ink.
 */
export function traceRuns(
  trace: (number | null)[],
  states: Uint8Array,
  row: number,
  width: number,
  baseline: number,
  swing: number,
  samplesPerBucket: number,
): TraceRun[] {
  const n = trace.length;
  const bucket = width / n;
  const offset = row * n;
  const runs: TraceRun[] = [];
  let i = 0;
  while (i < n) {
    if (trace[i] === null) {
      i++;
      continue;
    }
    const state = states[offset + i];
    let j = i;
    while (j < n && trace[j] !== null && states[offset + j] === state) j++;

    const points = [`${(i * bucket).toFixed(1)},${baseline}`];
    for (let b = i; b < j; b++) {
      const loudness = Math.min(1, Math.max(0, trace[b] ?? 0));
      for (let k = 0; k < samplesPerBucket; k++) {
        const sample = b * samplesPerBucket + k;
        const side = sample % 2 ? -1 : 1;
        const y = baseline + side * swing * loudness * (0.4 + 0.6 * wobble(row, sample));
        const x = (b + (k + 0.5) / samplesPerBucket) * bucket;
        points.push(`${x.toFixed(1)},${y.toFixed(1)}`);
      }
    }
    points.push(`${(j * bucket).toFixed(1)},${baseline}`);
    runs.push({ kind: KIND[state], points: points.join(' ') });
    i = j;
  }
  return runs;
}
