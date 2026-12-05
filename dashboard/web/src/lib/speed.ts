export const SPEED_STEPS = [0.5, 1, 2, 4] as const;
export type Speed = (typeof SPEED_STEPS)[number];

const KEY = 'omi-speed';

export function savedSpeed(): Speed {
  const n = Number(localStorage.getItem(KEY));
  return (SPEED_STEPS as readonly number[]).includes(n) ? (n as Speed) : 1;
}

export function saveSpeed(s: Speed): void {
  localStorage.setItem(KEY, String(s));
}

export function applySpeed(el: HTMLMediaElement, s: Speed): void {
  el.defaultPlaybackRate = s;
  el.playbackRate = s;
}
