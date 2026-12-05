// A tap made in silence is filed under the next chunk and one made just after the last packet
// lies past the audio (LiveSession.pendingBookmarks, gapTolerance): play from the nearest audio.
// A tap in the 2 s after the last packet still belongs to this chunk, but seeking to its end would
// play nothing: play the last few seconds, which is what the tap was about.
const TAIL_SECONDS = 3;

export function bookmarkSeek(at: number, audioSeconds: number): number {
  return Math.max(0, Math.min(at, audioSeconds - TAIL_SECONDS));
}
