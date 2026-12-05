import type {
  Chunk,
  ChunkSpeaker,
  ChunkState,
  Day,
  DayChunk,
  DayHour,
  DaySummary,
  DeleteResult,
  Gap,
  GapCause,
  SearchResponse,
  SearchResult,
  Status,
  Turn,
} from '../src/lib/types';
import { toWav } from './wav.ts';

const TZ = 'America/New_York';
// New York moves between UTC-5 and UTC-4 for daylight saving time, and the mock's history spans
// the 1 Nov 2026 change, so the offset is looked up for each instant.
const TZ_PARTS = new Intl.DateTimeFormat('en-US', {
  timeZone: TZ,
  hourCycle: 'h23',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
});
function utcOffsetAt(ts: number): number {
  const whole = Math.floor(ts);
  const p = Object.fromEntries(TZ_PARTS.formatToParts(new Date(whole * 1000)).map((x) => [x.type, x.value]));
  return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) / 1000 - whole;
}
// The mock clock starts here on every server start: Wed 2 Dec 2026, 18:48 local (UTC-5).
const BASE_NOW = Date.UTC(2026, 11, 2, 23, 48, 0) / 1000;

const DAY_S = 86_400;
const CHUNK_S = 60;
const BUCKET_S = 30;
const BATCH_EVERY_S = 1800;
const BATCH_PHASE_S = (BASE_NOW - 290) % BATCH_EVERY_S;
const ARCHIVE_RUNS_AT_S = 3 * 3600 + 10 * 60;
const HISTORY_DAYS = 44;
const STALE_FOR_S = 47 * 60;
const CHUNK_BYTES = 240_000;
const DEVICE = 'a1b2c3d4';
const CAPTURE_SESSION = '9f8e7d6c';
const NO_SCRIPT = -1;

const dayNumberAt = (ts: number) => Math.floor((ts + utcOffsetAt(ts)) / DAY_S);
const dayStart = (day: number) => day * DAY_S - utcOffsetAt(day * DAY_S - utcOffsetAt(day * DAY_S));
const dateOf = (day: number) => new Date(day * DAY_S * 1000).toISOString().slice(0, 10);
const round = (v: number, digits: number) => Math.round(v * 10 ** digits) / 10 ** digits;
const sinceBatch = (ts: number) =>
  (((ts - BATCH_PHASE_S) % BATCH_EVERY_S) + BATCH_EVERY_S) % BATCH_EVERY_S;

const BASE_DAY = dayNumberAt(BASE_NOW);
const EMPTY_DAY = BASE_DAY - 6;

function dayNumber(date: string): number {
  const [y, m, d] = date.split('-').map(Number);
  return Math.round(Date.UTC(y, m - 1, d) / 1000 / DAY_S);
}

export function isDate(s: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(s) && dateOf(dayNumber(s)) === s;
}

function rnd(a: number, b = 0, c = 0): number {
  let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b);
  h ^= Math.imul(b + 0x7f4a7c15, 0xc2b2ae35);
  h ^= Math.imul(c + 0x165667b1, 0x27d4eb2f);
  h = Math.imul(h ^ (h >>> 15), 0x2c1b3c6d);
  h = Math.imul(h ^ (h >>> 12), 0x297a2d39);
  return ((h ^ (h >>> 15)) >>> 0) / 4_294_967_296;
}

interface Script {
  cast: { name: string; matched: boolean }[];
  lines: [speaker: number, text: string][];
}

const YOU = { name: 'You', matched: true };
const MARTA = { name: 'Marta', matched: true };
const SPEAKER_1 = { name: 'Speaker 1', matched: false };
const SPEAKER_2 = { name: 'Speaker 2', matched: false };
const SPEAKER_3 = { name: 'Speaker 3', matched: false };

const DIVE_TRIP = 0;
const GROCERIES = 1;
const BAND = 2;
const BIKE = 3;
const LIBRARY = 4;
const PLANTS = 5;
const RECIPE = 6;
const WEATHER = 7;
const TRAIN = 8;
const PRINTER = 9;
const PODCAST = 10;

const SCRIPTS: Script[] = [
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'Did you look at the dive trip dates yet?'],
      [1, 'I did. The boat has space on the fourteenth and on the twenty-first.'],
      [0, 'The fourteenth is better for me, the twenty-first clashes with rehearsal.'],
      [1, 'Then the fourteenth. Two dives in the morning and back by three.'],
      [0, 'Do we bring our own regulators or do they rent them?'],
      [1, 'They rent everything except the mask, so bring your own mask.'],
      [0, 'Fine. I will check that my logbook is still in the bag.'],
      [1, 'The deposit is due on Friday. I can pay it and you send me your half.'],
      [0, 'Sounds good. What time does the boat leave?'],
      [1, 'Seven thirty from the pier, so we should be there at seven.'],
      [0, 'I will set two alarms.'],
      [1, 'The water should be around twenty-six degrees, a short wetsuit is enough.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'Can you read me the grocery list?'],
      [1, 'Tomatoes, onions, two limes, rice and a bag of black beans.'],
      [0, 'Do we still have olive oil?'],
      [1, 'Half a bottle. Add it anyway.'],
      [0, 'Coffee is almost out too.'],
      [1, 'Coffee, then. And oat milk if they have the blue carton.'],
      [0, 'Bread from the bakery or from the supermarket?'],
      [1, 'The bakery, the loaf with seeds.'],
      [0, 'Anything for the weekend?'],
      [1, 'Tortillas, avocados and something sweet.'],
      [0, 'I am at the checkout in ten minutes, last call.'],
      [1, 'Paper towels. That is the whole grocery list.'],
    ],
  },
  {
    cast: [YOU, MARTA, SPEAKER_3],
    lines: [
      [1, 'Let us start band rehearsal with the second song, from the bridge.'],
      [0, 'Count us in, I always come in late there.'],
      [1, 'One, two, three, four.'],
      [2, 'The bass is too loud in the chorus, can you turn it down a little?'],
      [0, 'Better. Again from the top.'],
      [2, 'I keep forgetting the change before the last verse.'],
      [1, 'It is four bars, then the stop, then everyone comes in.'],
      [0, 'Can we try it slower once?'],
      [1, 'Slower once, then at full speed.'],
      [2, 'That was the best take so far.'],
      [1, 'Break for five minutes, then the new one.'],
      [0, 'Who has the set list for Saturday?'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'The rear brake on the bike is rubbing again.'],
      [1, 'Bring it by on Thursday, it is probably the cable.'],
      [0, 'Can you also look at the chain? It skips in the low gears.'],
      [1, 'It may need a new cassette. I will measure the chain first.'],
      [0, 'How long would that take?'],
      [1, 'An hour if I have the part, two days if I have to order it.'],
      [0, 'I need the bike for the weekend ride.'],
      [1, 'Then leave it on Thursday morning and pick it up on Friday.'],
      [0, 'Is the front tire still fine?'],
      [1, 'It has a few more months. Keep it at four bar.'],
      [0, 'I will bring the old pump too, the gauge is stuck.'],
      [1, 'Sure. Thursday at nine, then.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'The library books are due on Monday.'],
      [1, 'Two of them can be renewed online.'],
      [0, 'The big atlas cannot, someone reserved it.'],
      [1, 'Then I will return the atlas on Saturday.'],
      [0, 'Did you finish the one about lighthouses?'],
      [1, 'Almost. Thirty pages left.'],
      [0, 'The library closes at two on Saturdays.'],
      [1, 'I will go in the morning, right after the market.'],
      [0, 'Can you pick up my reservation while you are there?'],
      [1, 'What is the title?'],
      [0, 'The bread book, it is under my card number.'],
      [1, 'Fine. Leave the card on the shelf by the door.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'The plant by the window needs a bigger pot.'],
      [1, 'The fern too, the roots are coming out at the bottom.'],
      [0, 'There is a bag of soil on the balcony.'],
      [1, 'It is half empty. I will buy another one.'],
      [0, 'How often do you water the big one?'],
      [1, 'Once a week, a little more when it is hot.'],
      [0, 'The leaves at the bottom are turning yellow.'],
      [1, 'That is too much water. Let it dry for a few days.'],
      [0, 'Should we move it away from the heater?'],
      [1, 'Yes, next to the bookshelf it gets enough light.'],
      [0, 'I will repot both on Sunday.'],
      [1, 'Put newspaper on the floor first.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'How long does the rice need?'],
      [1, 'Eighteen minutes with the lid on, then five more off the heat.'],
      [0, 'And the beans?'],
      [1, 'They are already cooked, just warm them with the onion.'],
      [0, 'Do we have any cilantro left?'],
      [1, 'A little. It is in the door of the fridge.'],
      [0, 'I will toast the tortillas while the rice rests.'],
      [1, 'Use the flat pan, not the one with the loose handle.'],
      [0, 'How much salt?'],
      [1, 'One teaspoon for the rice. Taste the beans first.'],
      [0, 'The limes are on the counter.'],
      [1, 'Then it is ready in ten minutes.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'They say rain on Saturday afternoon.'],
      [1, 'Then we should walk in the morning.'],
      [0, 'Sunday looks clear, twenty-four degrees.'],
      [1, 'Sunday is better for the long route.'],
      [0, 'Is it windy by the lake?'],
      [1, 'A little in the afternoon. Bring a jacket.'],
      [0, 'What about the picnic?'],
      [1, 'Sunday at one, under the trees by the east gate.'],
      [0, 'I will bring the blanket and the thermos.'],
      [1, 'I will make sandwiches on Saturday night.'],
      [0, 'If it rains on Sunday too, we go to the museum.'],
      [1, 'Deal. I will check the forecast again on Friday.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2, SPEAKER_3],
    lines: [
      [0, 'The early train leaves at six forty.'],
      [1, 'That gets us there before nine.'],
      [2, 'Is there a later one? Six forty is rough.'],
      [0, 'Seven fifty, but then we arrive after ten.'],
      [1, 'The meeting starts at ten thirty, so seven fifty still works.'],
      [2, 'Seven fifty, please.'],
      [0, 'I will book three seats in the quiet car.'],
      [1, 'Window seats if they have them.'],
      [0, 'The return is at five fifteen or at six thirty.'],
      [2, 'Five fifteen. I have to be home by eight.'],
      [1, 'Do we need to print the tickets?'],
      [0, 'No, the code on the phone is enough.'],
    ],
  },
  {
    cast: [YOU, SPEAKER_2],
    lines: [
      [0, 'The printer is out of black ink again.'],
      [1, 'There is a spare cartridge in the second drawer.'],
      [0, 'That one is for the old printer.'],
      [1, 'Then order two, they are cheaper as a pair.'],
      [0, 'It also jams on the thick paper.'],
      [1, 'Use the rear tray for thick paper.'],
      [0, 'I only need to print the forms for Monday.'],
      [1, 'Print them at the copy shop, it is on the way.'],
      [0, 'How many pages?'],
      [1, 'Twelve, double sided.'],
      [0, 'I will send the file to myself tonight.'],
      [1, 'Remind me to cancel the ink subscription too.'],
    ],
  },
  {
    cast: [SPEAKER_1, SPEAKER_2],
    lines: [
      [0, 'Welcome back to the show. Today we are talking about night trains.'],
      [1, 'Thanks for having me. I have been riding them for twenty years.'],
      [0, 'Let us start with the route everybody asks about.'],
      [1, 'The coastal line. It leaves at ten and arrives just after sunrise.'],
      [0, 'What changed when they brought the sleeper cars back?'],
      [1, 'People stopped flying the short hops, at least on weekends.'],
      [0, 'A listener wrote in to ask about the dining car.'],
      [1, 'It is small, but the soup is better than it has any right to be.'],
      [0, 'We will take a short break and come back with the timetable.'],
      [1, 'And after that, the three stations worth getting off at.'],
      [0, 'You are listening to the long way round.'],
      [1, 'Stay with us.'],
    ],
  },
];

interface Block {
  from: number;
  to: number;
  /** Loudness while someone speaks (or of the noise, without a script). */
  level: number;
  /** Share of the block's minutes that are active. */
  density: number;
  script: number;
  /** Loudness between turns; music keeps it high. */
  floor?: number;
  /** What the worker marks as probably media: every minute is full of talk by unknown voices. */
  media?: boolean;
}

interface PlanGap {
  from: number;
  to: number;
  cause: GapCause;
}

interface Plan {
  blocks: Block[];
  gaps: PlanGap[];
  failed: number[];
  empty: boolean;
}

const hm = (h: number, m = 0) => h * 60 + m;
const EMPTY_PLAN: Plan = { blocks: [], gaps: [], failed: [], empty: true };

function baseDayPlan(): Plan {
  return {
    empty: false,
    failed: [hm(15, 42)],
    gaps: [
      { from: hm(1, 30), to: hm(5, 45), cause: 'not_capturing' },
      { from: hm(10, 31), to: hm(10, 38), cause: 'unknown' },
      { from: hm(14, 5), to: hm(14, 40), cause: 'phone_away' },
    ],
    blocks: [
      { from: hm(0), to: hm(0, 18), level: 0.45, density: 0.6, script: LIBRARY },
      { from: hm(6, 40), to: hm(7, 10), level: 0.16, density: 0.35, script: NO_SCRIPT },
      { from: hm(7, 10), to: hm(7, 50), level: 0.62, density: 0.8, script: RECIPE },
      { from: hm(7, 50), to: hm(8, 20), level: 0.12, density: 0.25, script: NO_SCRIPT },
      { from: hm(8, 20), to: hm(8, 52), level: 0.24, density: 0.95, script: NO_SCRIPT },
      { from: hm(9), to: hm(9, 50), level: 0.8, density: 0.9, script: TRAIN },
      { from: hm(10), to: hm(10, 31), level: 0.5, density: 0.5, script: PLANTS },
      { from: hm(11), to: hm(11, 45), level: 0.7, density: 0.85, script: DIVE_TRIP },
      { from: hm(11, 45), to: hm(11, 50), level: 0.1, density: 0.2, script: NO_SCRIPT },
      {
        from: hm(11, 50),
        to: hm(12, 25),
        level: 0.5,
        density: 1,
        script: PODCAST,
        floor: 0.3,
        media: true,
      },
      { from: hm(12, 25), to: hm(12, 30), level: 0.1, density: 0.2, script: NO_SCRIPT },
      { from: hm(12, 30), to: hm(14, 5), level: 0.85, density: 0.9, script: WEATHER, floor: 0.22 },
      { from: hm(14, 40), to: hm(15, 20), level: 0.62, density: 0.8, script: GROCERIES },
      { from: hm(15, 20), to: hm(16), level: 0.1, density: 0.2, script: NO_SCRIPT },
      { from: hm(16), to: hm(17, 10), level: 0.98, density: 0.97, script: BAND, floor: 0.7 },
      { from: hm(17, 10), to: hm(18), level: 0.55, density: 0.7, script: BIKE },
      { from: hm(18), to: hm(24), level: 0.68, density: 0.8, script: PRINTER },
    ],
  };
}

function generatedPlan(day: number): Plan {
  const r = (k: number) => rnd(day, k, 91);
  const blocks: Block[] = [];
  const gaps: PlanGap[] = [];
  const wake = hm(6, 20) + Math.floor(r(1) * 70);
  if (r(2) < 0.45) {
    gaps.push({
      from: hm(1) + Math.floor(r(3) * 50),
      to: wake - 30 - Math.floor(r(4) * 40),
      cause: 'not_capturing',
    });
  }
  if (r(5) < 0.35) {
    const from = hm(9) + Math.floor(r(6) * 600);
    gaps.push({ from, to: from + 8 + Math.floor(r(7) * 40), cause: 'phone_away' });
  }
  if (r(8) < 0.2) {
    const from = hm(8) + Math.floor(r(9) * 700);
    gaps.push({ from, to: from + 5 + Math.floor(r(10) * 12), cause: 'unknown' });
  }
  let t = wake;
  for (let k = 20; t < hm(22, 30); k += 8) {
    const quiet = 10 + Math.floor(r(k) * 55);
    blocks.push({
      from: t,
      to: t + quiet,
      level: 0.08 + r(k + 1) * 0.16,
      density: 0.15 + r(k + 2) * 0.3,
      script: NO_SCRIPT,
    });
    t += quiet;
    const talk = 18 + Math.floor(r(k + 3) * 80);
    const script = Math.floor(r(k + 4) * SCRIPTS.length);
    blocks.push({
      from: t,
      to: Math.min(hm(24), t + talk),
      level: 0.45 + r(k + 5) * 0.5,
      density: 0.6 + r(k + 6) * 0.35,
      script,
      floor: script === BAND ? 0.7 : undefined,
    });
    t += talk;
  }
  return { blocks, gaps, failed: [], empty: false };
}

const plans = new Map<number, Plan>();

function planFor(day: number): Plan {
  let plan = plans.get(day);
  if (!plan) {
    if (day < BASE_DAY - HISTORY_DAYS || day === EMPTY_DAY) plan = EMPTY_PLAN;
    else plan = day === BASE_DAY ? baseDayPlan() : generatedPlan(day);
    plans.set(day, plan);
  }
  return plan;
}

interface Minute {
  turns: Turn[];
  cast: ChunkSpeaker[];
  words: number;
  /** One loudness value per second. */
  envelope: number[];
  bookmarks: number[];
  media: boolean;
}

const minutes = new Map<number, Minute>();

// Taps on the pendant, as seconds from the chunk start (../API.md, "Chunk"). One minute in 25 is
// marked, mostly with one tap. A tap can be filed from the silence before a chunk or made just
// after its last packet, so the cycle also holds an offset before the audio, one past it, and two
// taps close together.
function bookmarksFor(m: number, turns: Turn[]): number[] {
  if (m % 25 !== 7) return [];
  const first = turns.length ? round(turns[0].start + 1, 1) : 20;
  const late = turns.length > 1 ? round(turns[turns.length - 1].start - 0.4, 1) : first + 30;
  const shapes = [
    [first],
    [-12.5, late],
    [first],
    [late, CHUNK_S + 1.2],
    [first],
    [first, round(first + 2.5, 1)],
  ];
  return shapes[Math.floor(m / 25) % shapes.length];
}

function minuteContent(day: number, m: number): Minute {
  const key = day * 1440 + m;
  const cached = minutes.get(key);
  if (cached) return cached;

  const block = planFor(day).blocks.find((b) => m >= b.from && m < b.to) ?? null;
  const active = block !== null && rnd(day, m, 1) < block.density;
  const envelope = new Array<number>(CHUNK_S).fill(0);
  const turns: Turn[] = [];
  let cast: ChunkSpeaker[] = [];

  if (block && active && block.script !== NO_SCRIPT) {
    const script = SCRIPTS[block.script];
    const wanted = block.media ? Infinity : 5 + Math.floor(rnd(day, m, 3) * 5);
    let line = (m - block.from) * 9;
    let t = 0.6 + rnd(day, m, 2) * 1.8;
    for (let i = 0; i < wanted; i++, line++) {
      const [speaker, text] = script.lines[line % script.lines.length];
      const length = text.split(' ').length * 0.36 + 0.5;
      if (t + length > CHUNK_S - 1) break;
      turns.push({ speaker, start: round(t, 1), end: round(t + length, 1), text });
      t += length + 0.3 + rnd(day, m, 10 + i) * 0.9;
    }
    cast = script.cast
      .map((s, index) => ({ index, ...s }))
      .filter((s) => turns.some((u) => u.speaker === s.index));
    const floor = block.floor ?? 0.02;
    for (let s = 0; s < CHUNK_S; s++) {
      const speaking = turns.some((u) => s + 0.5 >= u.start && s + 0.5 < u.end);
      const wobble = rnd(day, m, 100 + s);
      envelope[s] = round(
        speaking ? block.level * (0.72 + 0.28 * wobble) : floor * (0.8 + 0.4 * wobble) + 0.02,
        3,
      );
    }
  } else if (block && active) {
    for (let s = 0; s < CHUNK_S; s++) {
      envelope[s] = round(block.level * (0.7 + 0.3 * rnd(day, m, 100 + s)), 3);
    }
  } else if (rnd(day, m, 4) < (block ? 0.3 : 0.05)) {
    const from = Math.floor(rnd(day, m, 5) * 50);
    const length = 2 + Math.floor(rnd(day, m, 6) * 4);
    const peak = 0.06 + rnd(day, m, 7) * 0.16;
    for (let s = from; s < from + length; s++) {
      envelope[s] = round(peak * (0.6 + 0.4 * rnd(day, m, 100 + s)), 3);
    }
  }

  const content: Minute = {
    turns,
    cast,
    envelope,
    bookmarks: bookmarksFor(m, turns),
    media: block?.media ?? false,
    words: turns.reduce((n, u) => n + u.text.split(' ').length, 0),
  };
  minutes.set(key, content);
  return content;
}

function rms(values: number[], from: number, to: number): number {
  let squares = 0;
  for (let i = from; i < to; i++) squares += values[i] ** 2;
  return round(Math.sqrt(squares / (to - from)), 3);
}

function chunkId(startTs: number, sequence: number): string {
  const iso = new Date(startTs * 1000).toISOString();
  const time = iso.slice(11, 19).replace(/:/g, '');
  return `${iso.slice(0, 10)}.${DEVICE}_${time}_${CAPTURE_SESSION}_${String(sequence).padStart(6, '0')}`;
}

const CHUNK_ID = new RegExp(
  `^(\\d{4})-(\\d{2})-(\\d{2})\\.${DEVICE}_(\\d{2})(\\d{2})(\\d{2})_${CAPTURE_SESSION}_\\d{6}$`,
);

function dayOfChunkId(id: string): number | null {
  const m = CHUNK_ID.exec(id);
  if (!m) return null;
  const [y, mo, d, h, mi, s] = m.slice(1).map(Number);
  return dayNumberAt(Date.UTC(y, mo - 1, d, h, mi, s) / 1000);
}

function lastArchiveRun(now: number): number {
  const today = dayStart(dayNumberAt(now)) + ARCHIVE_RUNS_AT_S;
  return today <= now ? today : today - DAY_S;
}

function batteryAt(ts: number): number {
  const DRAIN_PER_H = 2.85;
  const FULL_FROM = 5.75;
  const CHARGE_FROM = 1.5;
  const CHARGE_TO = 3 + 10 / 60;
  const hour = ((((ts + utcOffsetAt(ts)) % DAY_S) + DAY_S) % DAY_S) / 3600;
  if (hour >= FULL_FROM) return 100 - (hour - FULL_FROM) * DRAIN_PER_H;
  if (hour < CHARGE_FROM) return 100 - (24 - FULL_FROM + hour) * DRAIN_PER_H;
  if (hour >= CHARGE_TO) return 100;
  const low = 100 - (24 - FULL_FROM + CHARGE_FROM) * DRAIN_PER_H;
  return low + ((hour - CHARGE_FROM) / (CHARGE_TO - CHARGE_FROM)) * (100 - low);
}

const fold = (text: string) =>
  text
    .normalize('NFD')
    .replace(/\p{M}/gu, '')
    .toLowerCase();

export interface View {
  now: number;
  /** Nothing is recorded after this; earlier than `now` in the stale scenario. */
  until: number;
}

interface MockChunk {
  id: string;
  minute: number;
  start: number;
  state: ChunkState;
  content: Minute;
}

export class World {
  readonly #startedAt = Date.now();
  readonly #deleted = new Set<string>();
  readonly #manualBatches: number[] = [];
  #pendingB2 = 0;

  now(): number {
    return BASE_NOW + (Date.now() - this.#startedAt) / 1000;
  }

  view(stale: boolean): View {
    const now = this.now();
    return { now, until: stale ? Math.floor((now - STALE_FOR_S) / 60) * 60 : now };
  }

  #lastBatch(now: number): number {
    return Math.max(now - sinceBatch(now), ...this.#manualBatches.filter((t) => t <= now));
  }

  #chunksOf(day: number, view: View): MockChunk[] {
    const plan = planFor(day);
    if (plan.empty) return [];
    const start = dayStart(day);
    const batch = this.#lastBatch(view.now);
    const chunks: MockChunk[] = [];
    for (let m = 0; m < 1440; m++) {
      const ts = start + m * 60;
      if (ts + CHUNK_S > view.until) break;
      if (plan.gaps.some((g) => m >= g.from && m < g.to)) continue;
      const id = chunkId(ts, m);
      if (this.#deleted.has(id)) continue;
      const state: ChunkState = plan.failed.includes(m)
        ? 'failed'
        : ts + CHUNK_S <= batch
          ? 'transcribed'
          : 'waiting';
      chunks.push({ id, minute: m, start: ts, state, content: minuteContent(day, m) });
    }
    return chunks;
  }

  #gaps(day: number, view: View): Gap[] {
    const start = dayStart(day);
    const gaps: Gap[] = planFor(day).gaps.map((g) => ({
      start_ts: start + g.from * 60,
      end_ts: Math.min(start + g.to * 60, view.until),
      cause: g.cause,
    }));
    if (view.until < view.now && dayNumberAt(view.until) === day) {
      gaps.push({
        start_ts: view.until,
        end_ts: Math.min(view.now, start + DAY_S),
        cause: 'phone_away',
      });
    }
    return gaps
      .filter((g) => g.end_ts - g.start_ts >= 300)
      .sort((a, b) => a.start_ts - b.start_ts);
  }

  day(date: string, view: View): Day {
    const day = dayNumber(date);
    const start = dayStart(day);
    const hours: DayHour[] = Array.from({ length: 24 }, (_, hour) => ({
      hour,
      start_ts: start + hour * 3600,
      trace: new Array<number | null>(3600 / BUCKET_S).fill(null),
    }));
    const chunks: DayChunk[] = [];
    const totals = { chunks: 0, audio_seconds: 0, words: 0, waiting: 0 };
    for (const c of this.#chunksOf(day, view)) {
      const trace = hours[Math.floor(c.minute / 60)].trace;
      const at = (c.minute % 60) * 2;
      trace[at] = rms(c.content.envelope, 0, 30);
      trace[at + 1] = rms(c.content.envelope, 30, 60);
      const done = c.state === 'transcribed';
      chunks.push({
        id: c.id,
        start_ts: c.start,
        audio_seconds: CHUNK_S,
        state: c.state,
        words: done ? c.content.words : null,
        speakers: done ? c.content.cast.map(({ name, matched }) => ({ name, matched })) : null,
        bookmarks: done ? c.content.bookmarks : [],
        media: done && c.content.media,
      });
      totals.chunks++;
      totals.audio_seconds += CHUNK_S;
      if (done) totals.words += c.content.words;
      if (c.state === 'waiting') totals.waiting++;
    }
    return {
      date,
      tz: TZ,
      start_ts: start,
      end_ts: start + DAY_S,
      now: view.now,
      bucket_s: BUCKET_S,
      hours,
      chunks,
      gaps: this.#gaps(day, view),
      totals,
    };
  }

  /** null when the range is reversed or longer than 62 days. */
  days(from: string, to: string, view: View): DaySummary[] | null {
    const first = dayNumber(from);
    const last = dayNumber(to);
    if (last < first || last - first + 1 > 62) return null;
    const days: DaySummary[] = [];
    for (let day = last; day >= first; day--) {
      const s: DaySummary = {
        date: dateOf(day),
        chunks: 0,
        audio_seconds: 0,
        words: 0,
        waiting: 0,
        failed: 0,
        coverage: new Array<number>(24).fill(0),
      };
      for (const c of this.#chunksOf(day, view)) {
        s.chunks++;
        s.audio_seconds += CHUNK_S;
        s.coverage[Math.floor(c.minute / 60)] += 1 / 60;
        if (c.state === 'transcribed') s.words += c.content.words;
        else if (c.state === 'waiting') s.waiting++;
        else s.failed++;
      }
      s.coverage = s.coverage.map((v) => round(v, 3));
      days.push(s);
    }
    return days;
  }

  chunk(id: string, view: View): Chunk | 'deleted' | null {
    if (this.#deleted.has(id)) return 'deleted';
    const day = dayOfChunkId(id);
    const found = day === null ? undefined : this.#chunksOf(day, view).find((c) => c.id === id);
    if (day === null || !found) return null;
    const done = found.state === 'transcribed';
    const end = found.start + CHUNK_S;
    const nextBatch = end + ((BATCH_EVERY_S - sinceBatch(end)) % BATCH_EVERY_S);
    const manual = this.#manualBatches.filter((t) => t >= end && t <= view.now);
    return {
      id,
      date: dateOf(day),
      start_ts: found.start,
      audio_seconds: CHUNK_S,
      state: found.state,
      transcribed_at: done ? Math.min(nextBatch, ...manual) + 40 : null,
      model: done ? { label: 'Parakeet TDT 0.6B v3' } : null,
      speakers: done ? found.content.cast : null,
      turns: done ? found.content.turns : null,
      bookmarks: done ? found.content.bookmarks : [],
      media: done && found.content.media,
      envelope: found.content.envelope,
      archived: end <= lastArchiveRun(view.now),
    };
  }

  audio(id: string, view: View): Buffer | null {
    const chunk = this.chunk(id, view);
    return chunk === null || chunk === 'deleted' ? null : toWav(chunk.envelope, chunk.audio_seconds);
  }

  remove(id: string, view: View): DeleteResult | 'deleted' | null {
    const chunk = this.chunk(id, view);
    if (chunk === null || chunk === 'deleted') return chunk;
    this.#deleted.add(id);
    if (chunk.archived) this.#pendingB2++;
    const utcDate = id.slice(0, 10);
    const name = id.slice(11);
    return {
      id,
      nas: 'deleted',
      removed:
        chunk.state === 'transcribed'
          ? [
              `audio/${utcDate}/${name}.ogg`,
              `transcripts/${utcDate}/${name}.json`,
              `transcripts/${utcDate}/${name}.md`,
            ]
          : [`${chunk.state === 'waiting' ? 'inbox' : 'failed'}/${name}.ogg`],
      b2: chunk.archived ? 'queued' : 'not_archived',
      snapshots_note: 'NAS snapshots keep a copy until they expire.',
    };
  }

  /** The mock worker picks the request up 20 s later and runs a batch at once. */
  transcribeNow(): number {
    const now = this.now();
    this.#manualBatches.push(now + 20);
    return now;
  }

  status(view: View, opts: { stale: boolean; prometheus: boolean }): Status {
    const { now } = view;
    const today = this.#chunksOf(dayNumberAt(now), view);
    const waiting = today.filter((c) => c.state === 'waiting');
    const heardAt = opts.stale ? view.until : now - 117;
    const archiveRun = lastArchiveRun(now);
    const battery: [number, number][] = [];
    if (opts.prometheus) {
      for (let t = now - DAY_S; t <= now; t += 300) {
        battery.push([Math.round(t), Math.round(batteryAt(t))]);
      }
    }
    return {
      now,
      tz: TZ,
      device: {
        id: DEVICE,
        heartbeat: {
          sent_at: heardAt - 1,
          received_at: heardAt,
          capturing: true,
          journal_chunks: 2,
          journal_bytes: 412_000,
          battery: Math.round(batteryAt(heardAt)),
        },
        battery_24h: battery,
      },
      pipeline: {
        waiting_chunks: waiting.length,
        waiting_audio_s: waiting.length * CHUNK_S,
        oldest_waiting_s: waiting.length ? Math.round(now - waiting[0].start) : 0,
        failed_chunks: today.filter((c) => c.state === 'failed').length,
        last_batch_at: opts.prometheus ? this.#lastBatch(now) : null,
        next_batch_at: opts.prometheus ? now + BATCH_EVERY_S - sinceBatch(now) : null,
        transcribe_now_pending: this.#manualBatches.some((t) => t > now),
      },
      delay: {
        median_s: 1020,
        p90_s: 1790,
        sample: today.filter((c) => c.state === 'transcribed').length,
      },
      storage: {
        audio_bytes: 4_100_000_000 - this.#deleted.size * CHUNK_BYTES,
        transcripts_bytes: 52_000_000,
        inbox_bytes: waiting.length * CHUNK_BYTES,
        archive: {
          last_run_at: opts.prometheus ? archiveRun : null,
          last_verify_at: opts.prometheus ? archiveRun + 140 : null,
          verify_ok: opts.prometheus ? true : null,
          pending_objects: opts.prometheus ? 0 : null,
        },
      },
      deletions: { pending_b2: this.#pendingB2 },
      alerts:
        opts.stale && opts.prometheus
          ? [
              {
                name: 'OmiDeviceSilent',
                severity: 'warning',
                summary: 'No heartbeat from the phone for more than 30 minutes.',
                since: view.until + 1800,
              },
            ]
          : [],
      sources: { prometheus: opts.prometheus ? 'ok' : 'unavailable' },
    };
  }

  #matches(day: number, needle: string, view: View): SearchResult[] {
    const hits: SearchResult[] = [];
    const chunks = this.#chunksOf(day, view);
    for (let i = chunks.length - 1; i >= 0; i--) {
      const c = chunks[i];
      if (c.state !== 'transcribed') continue;
      for (let t = c.content.turns.length - 1; t >= 0; t--) {
        const turn = c.content.turns[t];
        const at = fold(turn.text).indexOf(needle);
        if (at < 0) continue;
        const from = Math.max(0, at - 32);
        const to = Math.min(turn.text.length, at + needle.length + 40);
        const lead = from > 0 ? '…' : '';
        const matchStart = lead.length + at - from;
        hits.push({
          chunk_id: c.id,
          date: dateOf(day),
          start_ts: c.start,
          turn_start: turn.start,
          speaker: c.content.cast.find((s) => s.index === turn.speaker)?.name ?? 'Speaker',
          snippet: lead + turn.text.slice(from, to) + (to < turn.text.length ? '…' : ''),
          match: [matchStart, matchStart + needle.length],
        });
      }
    }
    return hits;
  }

  search(q: string, before: string | null, limit: number, view: View): SearchResponse {
    const needle = fold(q);
    const today = dayNumberAt(view.now);
    const oldest = BASE_DAY - HISTORY_DAYS;
    const results: SearchResult[] = [];
    let day = Math.min(before ? dayNumber(before) - 1 : today, today);
    let scanned = 0;
    // A page ends at a day boundary, so the last day may push it past the limit.
    for (; day >= oldest && scanned < 60 && results.length < limit; scanned++, day--) {
      results.push(...this.#matches(day, needle, view));
    }
    const more = day >= oldest;
    return {
      results,
      next_before: more ? dateOf(day + 1) : null,
      truncated: more && results.length >= limit,
    };
  }
}
