// Playback boost for faint chunks: the <audio> element routed through Web Audio,
// gain then a limiter so loud passages are squashed instead of clipping. The file
// on the server is never changed.
//
// One AudioContext for the page: Safari caps how many can exist. An element can be
// wrapped by createMediaElementSource only once, so the graph is kept per element.

export const BOOST_STEPS = [1, 2, 4, 8] as const;
export type Boost = (typeof BOOST_STEPS)[number];

const KEY = 'omi-boost';

let ctx: AudioContext | null = null;
const gains = new WeakMap<HTMLMediaElement, GainNode>();

export function savedBoost(): Boost {
  const n = Number(localStorage.getItem(KEY));
  return (BOOST_STEPS as readonly number[]).includes(n) ? (n as Boost) : 1;
}

export function saveBoost(b: Boost): void {
  localStorage.setItem(KEY, String(b));
}

// Must run from a user gesture (a click or the element's play event) the first
// time, or the context starts suspended.
export function applyBoost(el: HTMLMediaElement, boost: Boost): void {
  let gain = gains.get(el);
  if (!gain) {
    if (boost === 1) return; // never routed: the plain element is the most robust path
    // iOS routes Web Audio through the ringer, so the mute switch would silence it;
    // "playback" makes it behave like the plain <audio> element (Safari 16.4+).
    const session = (navigator as Navigator & { audioSession?: { type: string } }).audioSession;
    if (session) session.type = 'playback';
    ctx ??= new AudioContext();
    gain = ctx.createGain();
    const limiter = ctx.createDynamicsCompressor();
    limiter.threshold.value = -3;
    limiter.knee.value = 0;
    limiter.ratio.value = 20;
    limiter.attack.value = 0.002;
    limiter.release.value = 0.2;
    ctx.createMediaElementSource(el).connect(gain).connect(limiter).connect(ctx.destination);
    gains.set(el, gain);
  }
  gain.gain.value = boost;
  if (ctx?.state === 'suspended') void ctx.resume();
}
