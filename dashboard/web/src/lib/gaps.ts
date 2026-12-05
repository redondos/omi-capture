import { clock, clockRange } from './format';
import type { Gap, GapCause } from './types';

const CAUSE: Record<GapCause, string> = {
  not_capturing: 'not capturing',
  phone_away: 'phone away',
  unknown: 'no audio',
};

export function gapCause(cause: GapCause): string {
  return CAUSE[cause] ?? CAUSE.unknown;
}

/** "phone away 14:05–14:40", or "phone away since 18:01" for a gap that is still open. */
export function gapLabel(gap: Gap, tz: string, open: boolean): string {
  return open
    ? `${gapCause(gap.cause)} since ${clock(gap.start_ts, tz)}`
    : `${gapCause(gap.cause)} ${clockRange(gap.start_ts, gap.end_ts, tz)}`;
}

/** "No audio 14:05–14:40, phone away" */
export function gapSentence(gap: Gap, tz: string): string {
  const why = gap.cause === 'unknown' ? 'cause unknown' : gapCause(gap.cause);
  return `No audio ${clockRange(gap.start_ts, gap.end_ts, tz)}, ${why}`;
}
