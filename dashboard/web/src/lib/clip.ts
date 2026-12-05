// Cuts a stretch of a chunk's audio in the browser and saves it as a WAV.
// The chunk is decoded once (resampled to 16 kHz mono, the pendant's own rate)
// and kept for the open chunk, so further clips from it are instant.

const RATE = 16000;
/** Seconds added on each side so the first and last words are not clipped. */
export const PAD = 0.3;

let cached: { url: string; buffer: Promise<AudioBuffer> } | null = null;

function decode(url: string): Promise<AudioBuffer> {
  if (cached?.url === url) return cached.buffer;
  const buffer = fetch(url, { credentials: 'same-origin' })
    .then((res) => {
      if (!res.ok) throw new Error(`The audio request answered ${res.status}.`);
      return res.arrayBuffer();
    })
    .then((data) => new OfflineAudioContext(1, 1, RATE).decodeAudioData(data));
  cached = { url, buffer };
  buffer.catch(() => {
    if (cached?.buffer === buffer) cached = null;
  });
  return buffer;
}

function wav(buf: AudioBuffer, from: number, to: number): Blob {
  const rate = buf.sampleRate;
  const first = Math.max(0, Math.floor(from * rate));
  const last = Math.min(buf.length, Math.ceil(to * rate));
  const n = Math.max(0, last - first);
  const channels = Array.from({ length: buf.numberOfChannels }, (_, c) => buf.getChannelData(c));
  const out = new DataView(new ArrayBuffer(44 + n * 2));
  const ascii = (at: number, s: string) => {
    for (let k = 0; k < s.length; k++) out.setUint8(at + k, s.charCodeAt(k));
  };
  ascii(0, 'RIFF');
  out.setUint32(4, 36 + n * 2, true);
  ascii(8, 'WAVEfmt ');
  out.setUint32(16, 16, true);
  out.setUint16(20, 1, true);
  out.setUint16(22, 1, true);
  out.setUint32(24, rate, true);
  out.setUint32(28, rate * 2, true);
  out.setUint16(32, 2, true);
  out.setUint16(34, 16, true);
  ascii(36, 'data');
  out.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    let s = 0;
    for (const ch of channels) s += ch[first + i];
    s = Math.max(-1, Math.min(1, s / channels.length));
    out.setInt16(44 + i * 2, Math.round(s * 0x7fff), true);
  }
  return new Blob([out.buffer], { type: 'audio/wav' });
}

export async function cutClip(url: string, start: number, end: number): Promise<Blob> {
  return wav(await decode(url), start - PAD, end + PAD);
}

export function save(blob: Blob, name: string): void {
  const href = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = href;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(href), 60_000);
}
