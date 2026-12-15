// Shapes of the dashboard API, field for field from dashboard/API.md.
// Timestamps are Unix seconds. Chunk ids are opaque strings: never parse them.

export interface Heartbeat {
  sent_at: number;
  received_at: number;
  capturing: boolean;
  journal_chunks: number;
  journal_bytes: number;
  /** null when the pendant was not connected. */
  battery: number | null;
}

export interface Device {
  id: string;
  heartbeat: Heartbeat;
  /** [timestamp, percent] pairs; [] when Prometheus is unavailable. */
  battery_24h: [number, number][];
}

export interface Pipeline {
  waiting_chunks: number;
  waiting_audio_s: number;
  oldest_waiting_s: number | null;
  failed_chunks: number;
  last_batch_at: number | null;
  next_batch_at: number | null;
  transcribe_now_pending: boolean;
}

export interface Delay {
  median_s: number | null;
  p90_s: number | null;
  sample: number;
}

export interface Archive {
  last_run_at: number | null;
  last_verify_at: number | null;
  verify_ok: boolean | null;
  pending_objects: number | null;
}

export interface StorageInfo {
  audio_bytes: number;
  transcripts_bytes: number;
  inbox_bytes: number;
  archive: Archive;
}

export interface Alert {
  name: string;
  severity: string;
  summary: string;
  since: number;
}

export interface Status {
  now: number;
  tz: string;
  /** null when no heartbeat was ever stored. */
  device: Device | null;
  pipeline: Pipeline;
  delay: Delay;
  storage: StorageInfo;
  deletions: { pending_b2: number };
  alerts: Alert[];
  sources: { prometheus: 'ok' | 'unavailable' };
}

export type ChunkState = 'transcribed' | 'waiting' | 'failed';
export type GapCause = 'not_capturing' | 'phone_away' | 'unknown';

export interface DayHour {
  hour: number;
  start_ts: number;
  /** 3600 / bucket_s values: null = nothing recorded, 0 = silence, 0..1 = loudness. */
  trace: (number | null)[];
}

export interface DayChunk {
  id: string;
  start_ts: number;
  audio_seconds: number;
  state: ChunkState;
  /** null unless transcribed. */
  words: number | null;
  /** null unless transcribed. */
  speakers: { name: string; matched: boolean }[] | null;
  /** The same offsets as Chunk.bookmarks: seconds from start_ts, possibly outside the audio. */
  bookmarks: number[];
  /** The same flag as Chunk.media. */
  media: boolean;
}

export interface Gap {
  start_ts: number;
  end_ts: number;
  cause: GapCause;
}

export interface Day {
  date: string;
  tz: string;
  start_ts: number;
  end_ts: number;
  now: number;
  bucket_s: number;
  hours: DayHour[];
  chunks: DayChunk[];
  gaps: Gap[];
  totals: { chunks: number; audio_seconds: number; words: number; waiting: number };
}

export interface DaySummary {
  date: string;
  chunks: number;
  audio_seconds: number;
  words: number;
  waiting: number;
  failed: number;
  /** 24 values: fraction of each hour with recording. */
  coverage: number[];
}

export interface Days {
  days: DaySummary[];
}

export interface ChunkSpeaker {
  index: number;
  name: string;
  matched: boolean;
}

export interface VoiceName {
  name: string;
  prints: number;
  /** Recordings the prints came from; `chunk` is a chunk id. */
  sources: { chunk: string; speaker: number | null; added_at: number | null }[];
}

export interface VoiceResult {
  id: string;
  op: 'enroll' | 'remove' | null;
  status: 'ok' | 'error' | null;
  reason: string | null;
  name: string | null;
  prints: number | null;
  /** After a correction: the wrong name, and how many of its prints matched the voice and went. */
  not: string | null;
  dropped: number | null;
  finished_at: number | null;
}

export interface Voices {
  names: VoiceName[];
  /** Requests omi-worker has not picked up yet. */
  pending: { id: string; op: string | null; name: string | null; requested_at: number | null }[];
  results: VoiceResult[];
  /** Re-checking older transcripts after the voice prints changed. */
  relabel: {
    total: number | null;
    checked: number;
    changed: number;
    failed: number;
    done: boolean;
    started_at: number | null;
    finished_at: number | null;
  } | null;
}

export interface Turn {
  /** Refers to ChunkSpeaker.index. */
  speaker: number;
  /** Seconds from the chunk's start_ts. */
  start: number;
  end: number;
  text: string;
}

export interface Chunk {
  id: string;
  date: string;
  start_ts: number;
  audio_seconds: number;
  state: ChunkState;
  transcribed_at: number | null;
  model: { label: string } | null;
  speakers: ChunkSpeaker[] | null;
  turns: Turn[] | null;
  /**
   * Seconds from start_ts where the owner single-tapped the pendant, ascending; [] when none.
   * An offset can be negative (a tap made in silence is filed under the next chunk) or past
   * audio_seconds (a tap just after the last packet).
   */
  bookmarks: number[];
  /**
   * True when omi-worker marked the chunk as probably media (TV, a film, a podcast): part of a
   * run of back-to-back chunks, 10 minutes or longer, with only unknown speakers and no pause
   * over 2 s. False for every other chunk, waiting and failed ones included.
   */
  media: boolean;
  /** One loudness value per second of audio, same scale as the day trace. */
  envelope: number[];
  archived: boolean;
}

export interface SearchResult {
  chunk_id: string;
  date: string;
  start_ts: number;
  turn_start: number;
  speaker: string;
  snippet: string;
  /** [start, end) into snippet. */
  match: [number, number];
}

export interface SearchResponse {
  results: SearchResult[];
  next_before: string | null;
  truncated: boolean;
}

export interface DeleteResult {
  id: string;
  nas: string;
  removed: string[];
  b2: 'queued' | 'not_archived';
  snapshots_note: string;
}

export interface AuthState {
  session: boolean;
  enrolled: { passkeys: number; totp: boolean };
  enrollment_open: boolean;
}

export interface EnrollResult {
  ok: boolean;
  /** Returned once, at first enrollment. */
  totp: { secret: string; uri: string } | null;
}

export interface Passkey {
  label: string;
  created_at: number;
}
