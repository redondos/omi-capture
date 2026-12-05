const RATE = 8000;
const HEADER = 44;

/** 8-bit mono PCM: a two-tone hum whose volume follows the loudness envelope. */
export function toWav(envelope: number[], seconds: number): Buffer {
  const samples = Math.round(seconds * RATE);
  const wav = Buffer.alloc(HEADER + samples);
  wav.write('RIFF', 0, 'ascii');
  wav.writeUInt32LE(36 + samples, 4);
  wav.write('WAVEfmt ', 8, 'ascii');
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(RATE, 24);
  wav.writeUInt32LE(RATE, 28);
  wav.writeUInt16LE(1, 32);
  wav.writeUInt16LE(8, 34);
  wav.write('data', 36, 'ascii');
  wav.writeUInt32LE(samples, 40);
  for (let i = 0; i < samples; i++) {
    const t = i / RATE;
    const level = envelope[Math.min(envelope.length - 1, Math.floor(t))] ?? 0;
    const tone = 0.6 * Math.sin(2 * Math.PI * 165 * t) + 0.4 * Math.sin(2 * Math.PI * 247 * t + 0.7);
    wav[HEADER + i] = 128 + Math.round(100 * level * tone);
  }
  return wav;
}
