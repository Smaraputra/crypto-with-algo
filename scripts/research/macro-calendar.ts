/**
 * PURPOSE: builds `scripts/research/macro-calendar.json`, the calendar of United States CPI releases, Employment
 * Situation (NFP) releases and FOMC statements from 2020-01-01. Dates and times only. No price is read and nothing
 * is judged.
 *
 * SOURCES: every source is an Internet Archive copy pinned to its capture second and to the SHA-256 of its body
 * (`macro-calendar-sources.ts`), so a rebuild reads the same bytes or fails. BLS and FRED refuse scripted requests
 * (probed 2026-11-29), the archive copies answer. Four kinds of page:
 *   - the BLS schedule page of a release (what BLS planned, as published on the capture day),
 *   - the BLS list of archived releases (what was released, and on which day),
 *   - the Fed's FOMC calendar page (meetings planned and held, with a link to each statement),
 *   - the Fed's press release page of each statement (its stated release time).
 *
 * WHAT THE FIELDS PROVE
 *   - `events` holds CPI, NFP and the statements of scheduled FOMC meetings: those a schedule or calendar copy
 *     lists, and any BLS release found only in the archive list (none in the committed file).
 *   - `unscheduled` holds the FOMC actions the Fed's page marks as unscheduled or as a notation vote (the two
 *     emergency meetings of March 2020 among them), with the time their press release page states. A study of every
 *     policy statement must read both lists. `statementDate` is set only where the Fed's page labels the link
 *     "Statement", and the time of such an item is read from that statement's own page.
 *   - `status: 'released'` means a pinned page confirms it: the BLS archive list for CPI and NFP, a statement link
 *     for FOMC. `'scheduled'` means no pinned page confirms it yet. That is not the same as "in the future": a
 *     release after the capture of the archive list stays `'scheduled'` until a newer capture is pinned.
 *   - `time` is the scheduled or stated time, as `timeBasis` says. For BLS it is the schedule page's time
 *     (`'bls_schedule'`). Every schedule copy that lists the date must give the same time, or the build fails. A BLS
 *     release that no pinned schedule copy lists on its date gets 08:30 with `'convention'` (none in the committed
 *     file). For a released FOMC statement it is the "For release at" line of its press release page
 *     (`'fed_release_page'`). For an FOMC meeting with no statement yet it is the usual 14:00 New York time
 *     (`'convention'`), which no pinned page states. None of these is an observed publication time.
 *   - `firstListedAt` is the capture time of the earliest pinned SCHEDULE or CALENDAR copy whose release table or
 *     meeting list holds this exact date as planned. The DATE was public by then. It is an upper bound only (see
 *     KNOWN LIMITS). Null, or later than `releaseAt`, means these copies do not show advance notice. The archive
 *     lists and the press release pages are never used as a first listing.
 *   - `priorDates` lists other dates the schedule copies gave for the same BLS release (a moved release).
 *   - `cancelled` holds listed dates that were cancelled, dropped or not released: `'cancelled'` (a copy of the Fed's
 *     page says so, and a later copy that lists the date as planned again fails the build), `'withdrawn'` (an FOMC
 *     date that no copy shows a statement for and the newest copy of that year no longer lists, which can be long
 *     before the date) and `'not_released'` (a BLS release with no link in the pinned archive list a week after its
 *     last listed time. The builder infers it from the missing link. For the two October 2025 releases the list also
 *     says in words that they were not published). `nonDecision` holds scheduled
 *     FOMC meetings the newest copy marks as a strategy meeting and no copy shows a statement for, with the time
 *     the date was first listed and the time the label was first seen.
 *   - A statement link in ANY copy confirms an FOMC release. A later copy that drops the row, the link or adds a
 *     label does not undo it.
 *
 * KNOWN LIMITS
 *   - An early leak is not recorded. BLS reported that part of the April 2024 CPI files were online about 30
 *     minutes before 08:30 on 2024-05-15. That is not verified from a pinned source here.
 *   - Dates the Fed gives in prose are not read. The note "A two-day meeting is scheduled for ..." names the first
 *     meeting of a later year, so the first meeting dates of 2021 to 2025 and of 2027 were public about a year before
 *     their `firstListedAt`, and the first meeting of 2028, named by that note only, has no row.
 *   - Only these three releases. PCE, PPI, GDP, the FOMC minutes and speeches are not in the calendar.
 *
 * THE PINNED PAGES are kept in `scripts/research/macro-calendar-pages/` (one gzip file per source, 1.3 MB in all),
 * so the calendar can be rebuilt and checked without the network, and a unit test does exactly that.
 *
 * Usage:
 *   npx tsx scripts/research/macro-calendar.ts --cache <DIR> [--out <FILE>] [--offline] [--check]
 *   npx tsx scripts/research/macro-calendar.ts --cache scripts/research/macro-calendar-pages --offline --check
 *
 * `--cache` is where page bodies are read from and, when missing and not `--offline`, fetched into. `--check`
 * leaves the calendar file alone (a fetched page is still cached) and exits 3 when the built calendar differs from
 * `--out`.
 */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { gunzipSync } from 'node:zlib';

import { SOURCES, type Series, type SourceDef, type SourceType } from './macro-calendar-sources';

export { SOURCES };
export type { Series, SourceDef, SourceType };

export const SCHEMA_VERSION = 1;
export const TIMEZONE = 'America/New_York';
export const FROM_DATE = '2020-01-01';
export const FOMC_TIME = '14:00';
export const BLS_DEFAULT_TIME = '08:30';
export const FETCH_GAP_MS = 2000;
export const FETCH_TIMEOUT_MS = 60_000;
/** A BLS release still missing from the archive list this long after its last listed time counts as not released. */
export const NOT_RELEASED_AFTER_MS = 7 * 86_400_000;
export const FOMC_STATEMENT_TITLE = 'Federal Reserve issues FOMC statement';
export const STRATEGY_MEETING_LABEL = 'Monetary Policy Strategy Meeting';

export interface LoadedSource extends SourceDef { capturedAtMs: number; text: string; bytes: number }
export interface ScheduleRow { ref: string; date: string; time: string }
export interface ArchiveRow { ref: string; date: string }
export type FomcTag = 'scheduled' | 'unscheduled' | 'notation vote' | 'cancelled';
export interface FomcRow {
  year: number;
  /** The last day of the meeting. */
  date: string;
  tag: FomcTag;
  sep: boolean;
  /** The date of the link the page labels "Statement". */
  statementDate: string | null;
  /** The date of the first monetary press release link of the row, whatever its label. */
  releaseDate: string | null;
  /** The letter of that link's address (`b` in `monetary20200319b.htm`), which names the page. */
  releaseLetter: string | null;
  /** The page marks the meeting as a monetary policy strategy meeting. */
  strategy: boolean;
}
export interface FedRelease { time: string; zone: 'EST' | 'EDT'; title: string }
export type TimeBasis = 'bls_schedule' | 'fed_release_page' | 'convention';
export interface MacroEvent {
  kind: 'CPI' | 'NFP' | 'FOMC';
  /** BLS: the reference month `YYYY-MM`. FOMC: the last day of the meeting `YYYY-MM-DD`. */
  ref: string;
  /** New York calendar date of the release. */
  date: string;
  /** New York wall time `HH:MM`. */
  time: string;
  releaseAt: string;
  releaseAtMs: number;
  status: 'released' | 'scheduled';
  timeBasis: TimeBasis;
  firstListedAt: string | null;
  firstListedSource: string | null;
  /** Other dates the pinned schedule copies listed for the same ref (a moved release). Always [] for FOMC. */
  priorDates: string[];
  /** FOMC only: the meeting carries a Summary of Economic Projections. Null for BLS. */
  sep: boolean | null;
}
export interface CancelledItem {
  kind: 'CPI' | 'NFP' | 'FOMC';
  ref: string;
  lastListedDate: string;
  firstListedAt: string | null;
  reason: 'cancelled' | 'withdrawn' | 'not_released';
}
export interface UnscheduledItem {
  kind: 'FOMC';
  date: string;
  tag: 'unscheduled' | 'notation vote';
  statementDate: string | null;
  releaseDate: string | null;
  title: string | null;
  time: string | null;
  releaseAt: string | null;
  releaseAtMs: number | null;
}
export interface NonDecisionItem {
  kind: 'FOMC';
  date: string;
  label: string;
  /** Capture time of the earliest copy that listed the date as a planned meeting, with or without the label. */
  firstListedAt: string | null;
  /** Capture time of the earliest copy that carried the label. */
  labelFirstSeenAt: string;
}
export interface SourceRecord { id: string; type: SourceType; series: Series | null; url: string; capturedAt: string; sha256: string; bytes: number }
export interface MacroCalendar {
  schema: number;
  timezone: string;
  from: string;
  sources: SourceRecord[];
  events: MacroEvent[];
  unscheduled: UnscheduledItem[];
  cancelled: CancelledItem[];
  nonDecision: NonDecisionItem[];
}

const MONTHS: Record<string, number> = {
  January: 1, February: 2, March: 3, April: 4, May: 5, June: 6,
  July: 7, August: 8, September: 9, October: 10, November: 11, December: 12,
};
const MONTH_ABBREVS: Record<string, number> = {
  Jan: 1, Feb: 2, Mar: 3, Apr: 4, May: 5, Jun: 6, Jul: 7, Aug: 8, Sep: 9, Oct: 10, Nov: 11, Dec: 12,
};
const MONTH_ALT = Object.keys(MONTHS).join('|');
const REF_MONTH_RE = new RegExp(`^(${MONTH_ALT}) (\\d{4})$`);
const ARCHIVE_TEXT_RE = new RegExp(`^(${MONTH_ALT}) (\\d{4})(?: |$)`);
const SCHED_DATE_RE = /^([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})$/;
const SCHED_TIME_RE = /^(\d{1,2}):(\d{2}) (AM|PM)$/;
const FOMC_SECTION_RE = /<a\b[^>]*>\s*(\d{4}) FOMC Meetings\s*<\/a>/g;
const FOMC_HEADING_TEXT_RE = /\b\d{4} FOMC Meetings\b/g;
const FOMC_MEETING_RE = /fomc-meeting__month[^>]*>\s*<strong>([\s\S]*?)<\/strong>/g;
const FOMC_DATE_DIV_RE = /fomc-meeting__date[^>]*>([\s\S]*?)<\/div>/;
const FOMC_DATE_DIV_COUNT_RE = /fomc-meeting__date/g;
const FOMC_MINUTES_DIV_RE = /fomc-meeting__minutes[^>]*>([\s\S]*?)<\/div>/;
const FOMC_DATE_TEXT_RE = /^(\d{1,2})(?:-(\d{1,2}))?(\*)?(?: \((unscheduled|notation vote|cancelled)\))?$/;
/** Any monetary press release page (`monetary20200319b.htm`), not its attachments (`...a1.htm`). */
const FOMC_RELEASE_LINK_RE = /pressreleases\/monetary(\d{4})(\d{2})(\d{2})([a-z])\.htm/;
/** The first monetary link after the label "Statement:", with no other label and at most 400 characters between. */
const FOMC_STATEMENT_LINK_RE = /Statement:((?!Press Release|Implementation Note|Minutes|Statement)[\s\S]){0,400}?pressreleases\/monetary(\d{4})(\d{2})(\d{2})a\.htm/;
const RELEASE_TIME_RE = /<p class="releaseTime">\s*For release at (\d{1,2}):(\d{2}) (a\.m\.|p\.m\.) (EST|EDT)\b/;
const RELEASE_TITLE_RE = /<h3 class="title">([\s\S]*?)<\/h3>/;
const NY_FMT = new Intl.DateTimeFormat('en-US', {
  timeZone: TIMEZONE, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
});

const pad2 = (n: number): string => String(n).padStart(2, '0');
const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);
const errMsg = (err: unknown): string => (err instanceof Error ? err.message : String(err));
const stripComments = (html: string): string => html.replace(/<!--[\s\S]*?-->/g, '');
const cleanHtml = (s: string): string =>
  s.replace(/<[^>]*>/g, ' ').replace(/&nbsp;/gi, ' ').replace(/&amp;/gi, '&').replace(/\s+/g, ' ').trim();
const isValidYmd = (y: number, m: number, d: number): boolean => {
  if (m < 1 || m > 12 || d < 1 || d > 31) return false;
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
};
const to24h = (h12: number, half: 'AM' | 'PM'): number => (half === 'AM' ? (h12 === 12 ? 0 : h12) : h12 === 12 ? 12 : h12 + 12);
const nyWallAsUtcMs = (ms: number): number => {
  const vals: Record<string, number> = {};
  for (const part of NY_FMT.formatToParts(new Date(ms))) if (part.type !== 'literal') vals[part.type] = Number(part.value);
  return Date.UTC(vals.year, vals.month - 1, vals.day, vals.hour, vals.minute);
};

/** The 14 digit UTC capture time after `/web/` in an archive address, as epoch ms. */
export function capturedAtMs(url: string): number {
  const m = /\/web\/(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})/.exec(url);
  if (!m) throw new Error('no capture time in ' + url);
  const [y, mo, d, h, mi, sec] = m.slice(1).map(Number);
  if (!isValidYmd(y, mo, d) || h > 23 || mi > 59 || sec > 59) throw new Error('bad capture time in ' + url);
  return Date.UTC(y, mo - 1, d, h, mi, sec);
}

/** Gunzips when needed. The digest and the length are of the decoded bytes, the text has no leading BOM. */
export function decodeBody(raw: Uint8Array): { text: string; sha256: string; bytes: number } {
  const decoded = raw.length >= 2 && raw[0] === 0x1f && raw[1] === 0x8b ? gunzipSync(raw) : raw;
  const sha256 = createHash('sha256').update(decoded).digest('hex');
  const text = Buffer.from(decoded.buffer, decoded.byteOffset, decoded.byteLength).toString('utf8').replace(/^\uFEFF/, '');
  return { text, sha256, bytes: decoded.byteLength };
}

/** New York wall clock (`YYYY-MM-DD`, `HH:MM`) to UTC epoch ms. The repeated hour of the autumn change gives its first pass. */
export function nyToUtcMs(date: string, time: string): number {
  const dm = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  const tm = /^(\d{2}):(\d{2})$/.exec(time);
  if (!dm || !tm) throw new Error(`malformed NY timestamp: ${date} ${time}`);
  const [y, m, d, hh, mm] = [Number(dm[1]), Number(dm[2]), Number(dm[3]), Number(tm[1]), Number(tm[2])];
  if (!isValidYmd(y, m, d) || hh > 23 || mm > 59) throw new Error(`malformed NY timestamp: ${date} ${time}`);
  const targetUtc = Date.UTC(y, m - 1, d, hh, mm);
  let guess = targetUtc;
  for (let pass = 0; pass < 2; pass++) guess += targetUtc - nyWallAsUtcMs(guess);
  // A wall time the clock change skips (02:30 on the spring day) has no instant.
  if (nyWallAsUtcMs(guess) !== targetUtc) throw new Error(`no such New York time: ${date} ${time}`);
  return guess;
}

/** The New York zone label in force at a UTC instant. */
export function nyZone(ms: number): 'EST' | 'EDT' {
  const minute = Math.floor(ms / 60_000) * 60_000;
  return nyWallAsUtcMs(minute) - minute === -4 * 3_600_000 ? 'EDT' : 'EST';
}

/** The rows of a BLS release schedule page. A reference month listed twice with another date or time throws. */
export function parseBlsSchedule(html: string): ScheduleRow[] {
  const stripped = stripComments(html);
  const rows: ScheduleRow[] = [];
  const byRef = new Map<string, ScheduleRow>();
  const rowRe = /<tr\b[^>]*>([\s\S]*?)<\/tr>/gi;
  for (let rm: RegExpExecArray | null; (rm = rowRe.exec(stripped)) !== null; ) {
    const cells: string[] = [];
    const cellRe = /<t[dh]\b[^>]*>([\s\S]*?)<\/t[dh]>/gi;
    for (let cm: RegExpExecArray | null; (cm = cellRe.exec(rm[1])) !== null; ) cells.push(cleanHtml(cm[1]));
    const refMatch = cells.length > 0 ? REF_MONTH_RE.exec(cells[0]) : null;
    if (!refMatch) continue;
    if (cells.length !== 3) throw new Error('bad schedule row: ' + cells.join(' | '));
    const dm = SCHED_DATE_RE.exec(cells[1]);
    const tm = SCHED_TIME_RE.exec(cells[2]);
    const rMonth = dm ? MONTH_ABBREVS[dm[1]] : undefined;
    const [rYear, rDay, h12, min] = [dm ? Number(dm[3]) : 0, dm ? Number(dm[2]) : 0, tm ? Number(tm[1]) : 0, tm ? Number(tm[2]) : 60];
    if (!dm || !tm || !rMonth || !isValidYmd(rYear, rMonth, rDay) || h12 < 1 || h12 > 12 || min > 59) {
      throw new Error('bad schedule row: ' + cells.join(' | '));
    }
    const row: ScheduleRow = {
      ref: `${refMatch[2]}-${pad2(MONTHS[refMatch[1]])}`,
      date: `${rYear}-${pad2(rMonth)}-${pad2(rDay)}`,
      time: `${pad2(to24h(h12, tm[3] as 'AM' | 'PM'))}:${pad2(min)}`,
    };
    // Throws for a wall time the spring clock change skips, so the source is reported and not read.
    nyToUtcMs(row.date, row.time);
    const prev = byRef.get(row.ref);
    if (prev) {
      if (prev.date !== row.date || prev.time !== row.time) throw new Error('two entries for ' + row.ref);
      continue;
    }
    byRef.set(row.ref, row);
    rows.push(row);
  }
  return rows;
}

/** The releases a BLS archive list links to. Every link of `slug` must be read or the page is refused. */
export function parseBlsArchive(html: string, slug: 'cpi' | 'empsit'): ArchiveRow[] {
  const stripped = stripComments(html);
  const linkRe = new RegExp(`archives/${slug}_(\\d{2})(\\d{2})(\\d{4})\\.htm["'][^>]*>([\\s\\S]*?)</a>`, 'g');
  const hrefCount = (stripped.match(new RegExp(`archives/${slug}_\\d{8}\\.htm`, 'g')) ?? []).length;
  const rows: ArchiveRow[] = [];
  let matched = 0;
  for (let m: RegExpExecArray | null; (m = linkRe.exec(stripped)) !== null; ) {
    matched += 1;
    const date = `${m[3]}-${m[1]}-${m[2]}`;
    if (!isValidYmd(Number(m[3]), Number(m[1]), Number(m[2]))) throw new Error('bad archive link: ' + date);
    const text = cleanHtml(m[4]);
    const tm = ARCHIVE_TEXT_RE.exec(text);
    if (tm) rows.push({ ref: `${tm[2]}-${pad2(MONTHS[tm[1]])}`, date });
    else if (date >= FROM_DATE) throw new Error('bad archive link: ' + date + ' ' + text);
  }
  if (matched !== hrefCount) throw new Error(`archive links: ${hrefCount} found, ${matched} read`);
  return rows;
}

/** The meeting rows of every year section of the Fed's FOMC calendar page. */
export function parseFomcCalendar(html: string): FomcRow[] {
  const stripped = stripComments(html).replace(/&nbsp;|\u00a0/gi, ' ');
  const sections: Array<{ year: number; start: number; bodyStart: number }> = [];
  FOMC_SECTION_RE.lastIndex = 0;
  for (let sm: RegExpExecArray | null; (sm = FOMC_SECTION_RE.exec(stripped)) !== null; ) {
    sections.push({ year: Number(sm[1]), start: sm.index, bodyStart: sm.index + sm[0].length });
  }
  const headings = (stripped.match(FOMC_HEADING_TEXT_RE) ?? []).length;
  if (headings !== sections.length) throw new Error(`fomc headings: ${headings} found, ${sections.length} read`);
  const rows: FomcRow[] = [];
  for (let i = 0; i < sections.length; i++) {
    const sec = sections[i];
    const body = stripped.slice(sec.bodyStart, i + 1 < sections.length ? sections[i + 1].start : stripped.length);
    const meetings: Array<{ month: string; start: number; bodyStart: number }> = [];
    FOMC_MEETING_RE.lastIndex = 0;
    for (let mm: RegExpExecArray | null; (mm = FOMC_MEETING_RE.exec(body)) !== null; ) {
      meetings.push({ month: cleanHtml(mm[1]), start: mm.index, bodyStart: mm.index + mm[0].length });
    }
    const dateDivs = (body.match(FOMC_DATE_DIV_COUNT_RE) ?? []).length;
    if (dateDivs !== meetings.length) throw new Error(`fomc meetings of ${sec.year}: ${dateDivs} found, ${meetings.length} read`);
    if (meetings.length === 0) throw new Error(`fomc meetings of ${sec.year}: none`);
    for (let j = 0; j < meetings.length; j++) {
      const mt = meetings[j];
      const block = body.slice(mt.bodyStart, j + 1 < meetings.length ? meetings[j + 1].start : body.length);
      const dm = FOMC_DATE_DIV_RE.exec(block);
      const dateText = dm ? cleanHtml(dm[1]) : '';
      const pm = FOMC_DATE_TEXT_RE.exec(dateText);
      const mParts = mt.month.split('/').map((p) => MONTH_ABBREVS[p.trim().slice(0, 3)]);
      if (!dm || !pm || (mParts.length !== 1 && mParts.length !== 2) || mParts.some((v) => v === undefined)) {
        throw new Error('bad fomc date: ' + sec.year + ' ' + mt.month + ' ' + dateText);
      }
      const [d1, d2] = [Number(pm[1]), pm[2] !== undefined ? Number(pm[2]) : null];
      const lastDay = d2 ?? d1;
      // A two month meeting ends in the month after it starts. A turn of the year is not read.
      if (mParts.length === 2 && mParts[1] !== mParts[0] + 1) throw new Error('bad fomc date: ' + sec.year + ' ' + mt.month + ' ' + dateText);
      const lastMonth = mParts.length === 2 && d2 !== null && d2 < d1 ? mParts[1] : mParts[0];
      if (!isValidYmd(sec.year, lastMonth, lastDay)) throw new Error('bad fomc date: ' + sec.year + ' ' + mt.month + ' ' + dateText);
      const tag = (pm[4] as FomcTag | undefined) ?? 'scheduled';
      const st = FOMC_STATEMENT_LINK_RE.exec(block);
      const rel = FOMC_RELEASE_LINK_RE.exec(block);
      const statementDate = st ? `${st[2]}-${st[3]}-${st[4]}` : null;
      const minutes = FOMC_MINUTES_DIV_RE.exec(block);
      const note = minutes ? cleanHtml(minutes[1]) : '';
      const date = `${sec.year}-${pad2(lastMonth)}-${pad2(lastDay)}`;
      // A planned meeting with no statement yet may carry a note. Only the known one is accepted. Years before
      // FROM_DATE use an older layout and are not read into the calendar, so they are not checked.
      if (date >= FROM_DATE && tag === 'scheduled' && statementDate === null && note !== '' && note !== STRATEGY_MEETING_LABEL) {
        throw new Error('unknown fomc note: ' + sec.year + ' ' + mt.month + ' ' + dateText + ': ' + note);
      }
      rows.push({
        year: sec.year,
        date,
        tag,
        sep: pm[3] === '*',
        statementDate,
        releaseDate: rel ? `${rel[1]}-${rel[2]}-${rel[3]}` : null,
        releaseLetter: rel ? rel[4] : null,
        strategy: tag === 'scheduled' && statementDate === null && note === STRATEGY_MEETING_LABEL,
      });
    }
  }
  return rows;
}

/** The stated release time and the title of a Fed press release page. */
export function parseFedRelease(html: string): FedRelease {
  const stripped = stripComments(html);
  const tm = RELEASE_TIME_RE.exec(stripped);
  const title = RELEASE_TITLE_RE.exec(stripped);
  if (!tm || !title) throw new Error('no release time or title');
  const [h12, min] = [Number(tm[1]), Number(tm[2])];
  if (h12 < 1 || h12 > 12 || min > 59) throw new Error('bad release time');
  return { time: `${pad2(to24h(h12, tm[3] === 'a.m.' ? 'AM' : 'PM'))}:${pad2(min)}`, zone: tm[4] as 'EST' | 'EDT', title: cleanHtml(title[1]) };
}

const isoOf = (src: LoadedSource | null): string | null => (src ? new Date(src.capturedAtMs).toISOString() : null);
type EventDraft = Omit<MacroEvent, 'releaseAt' | 'releaseAtMs'>;

const buildBlsSeries = (
  series: Series,
  schedCaps: Array<{ src: LoadedSource; rows: ScheduleRow[] }>,
  archCaps: Array<{ src: LoadedSource; rows: ArchiveRow[] }>,
  errors: string[],
  events: EventDraft[],
  cancelled: CancelledItem[]
): void => {
  if (schedCaps.length > 0 && archCaps.length === 0) errors.push(`${series}: no archive source`);
  const archiveByRef = new Map<string, ArchiveRow>();
  let archiveCapturedAtMs: number | null = null;
  for (const arch of archCaps) {
    archiveCapturedAtMs = arch.src.capturedAtMs;
    for (const r of arch.rows) {
      const prev = archiveByRef.get(r.ref);
      if (prev && prev.date !== r.date) errors.push(`${arch.src.id}: two dates for ${r.ref}`);
      else archiveByRef.set(r.ref, r);
    }
  }
  const allRefs = new Set<string>(archiveByRef.keys());
  for (const cap of schedCaps) for (const r of cap.rows) allRefs.add(r.ref);

  const checkTimes = (ref: string, date: string): void => {
    const times = new Set<string>();
    for (const cap of schedCaps) for (const r of cap.rows) if (r.ref === ref && r.date === date) times.add(r.time);
    if (times.size > 1) errors.push(`${series}: two times for ${ref} on ${date}`);
  };

  for (const ref of allRefs) {
    const earliestWith = (d: string): LoadedSource | null => schedCaps.find((c) => c.rows.some((r) => r.ref === ref && r.date === d))?.src ?? null;
    const archRow = archiveByRef.get(ref);
    let date: string;
    let time = BLS_DEFAULT_TIME;
    let timeBasis: TimeBasis = 'convention';
    let status: 'released' | 'scheduled';
    if (archRow) {
      date = archRow.date;
      status = 'released';
      for (let i = schedCaps.length - 1; i >= 0; i--) {
        const match = schedCaps[i].rows.find((r) => r.ref === ref && r.date === date);
        if (match) { time = match.time; timeBasis = 'bls_schedule'; break; }
      }
    } else {
      let latestRow: ScheduleRow | null = null;
      for (let i = schedCaps.length - 1; i >= 0 && !latestRow; i--) latestRow = schedCaps[i].rows.find((r) => r.ref === ref) ?? null;
      if (!latestRow) continue;
      // Missing from the archive list well after it was due: not released. Shortly before or after: still open.
      if (archiveCapturedAtMs !== null && nyToUtcMs(latestRow.date, latestRow.time) + NOT_RELEASED_AFTER_MS <= archiveCapturedAtMs) {
        checkTimes(ref, latestRow.date);
        cancelled.push({ kind: series, ref, lastListedDate: latestRow.date, firstListedAt: isoOf(earliestWith(latestRow.date)), reason: 'not_released' });
        continue;
      }
      date = latestRow.date; time = latestRow.time; timeBasis = 'bls_schedule'; status = 'scheduled';
    }
    checkTimes(ref, date);
    const earliest = earliestWith(date);
    const prior = new Set<string>();
    for (const cap of schedCaps) for (const r of cap.rows) if (r.ref === ref && r.date !== date) prior.add(r.date);
    events.push({
      kind: series, ref, date, time, status, timeBasis,
      firstListedAt: isoOf(earliest), firstListedSource: earliest?.id ?? null, priorDates: Array.from(prior).sort(cmpStr), sep: null,
    });
  }
};

const buildFomcSeries = (
  fomcCaps: Array<{ src: LoadedSource; byYear: Map<number, FomcRow[]> }>,
  releases: Map<string, { src: LoadedSource; page: FedRelease }>,
  errors: string[],
  events: EventDraft[],
  cancelled: CancelledItem[],
  unscheduled: UnscheduledItem[],
  nonDecision: NonDecisionItem[]
): void => {
  const usedReleases = new Set<string>();
  /**
   * The pinned press release page of `date` with the address letter the calendar row links, checked against the zone
   * in force that day. `ms` is null when that day has no such New York time.
   */
  const releaseOf = (date: string, letter: string): { time: string; title: string; ms: number | null } | null => {
    const rel = releases.get(date);
    if (!rel || !rel.src.url.endsWith(`/pressreleases/monetary${date.replace(/-/g, '')}${letter}.htm`)) return null;
    usedReleases.add(date);
    let ms: number | null = null;
    try {
      ms = nyToUtcMs(date, rel.page.time);
      if (nyZone(ms) !== rel.page.zone) errors.push(`${rel.src.id}: the page says ${rel.page.zone}, the date is in ${nyZone(ms)}`);
    } catch (err) { errors.push(`${rel.src.id}: ${errMsg(err)}`); }
    return { time: rel.page.time, title: rel.page.title, ms };
  };
  const years = new Set<number>();
  for (const cap of fomcCaps) for (const y of cap.byYear.keys()) years.add(y);
  for (const year of years) {
    const withYear = fomcCaps.filter((c) => c.byYear.has(year));
    const record = withYear[withYear.length - 1];
    // Every sighting of every date, oldest copy first. A copy that lists a date twice is refused.
    const sightings = new Map<string, Array<{ src: LoadedSource; row: FomcRow }>>();
    for (const c of withYear) {
      const inCopy = new Set<string>();
      for (const row of c.byYear.get(year)!) {
        if (inCopy.has(row.date)) { errors.push(`${c.src.id}: two rows for ${row.date}`); continue; }
        inCopy.add(row.date);
        const list = sightings.get(row.date) ?? [];
        list.push({ src: c.src, row });
        sightings.set(row.date, list);
      }
    }
    for (const [date, seen] of sightings) {
      if (date < FROM_DATE) continue;
      const latest = seen[seen.length - 1];
      const inRecord = latest.src === record.src;
      const planned = seen.find((x) => x.row.tag === 'scheduled' && !x.row.strategy)?.src ?? null;
      const lastOf = (pick: (r: FomcRow) => string | null): string | null => {
        for (let i = seen.length - 1; i >= 0; i--) { const v = pick(seen[i].row); if (v !== null) return v; }
        return null;
      };
      const statementDate = lastOf((r) => r.statementDate);
      for (const x of seen) {
        if (x.row.statementDate !== null && x.row.statementDate !== statementDate) errors.push(`${x.src.id}: two statement dates for ${date}`);
      }
      if (latest.row.tag === 'unscheduled' || latest.row.tag === 'notation vote') {
        const releaseDate = lastOf((r) => r.releaseDate);
        // The time is that of the labelled statement when there is one, else of the row's press release.
        const pageDate = statementDate ?? releaseDate;
        // A statement link is always the `a` page.
        const letter = statementDate !== null ? 'a' : lastOf((r) => r.releaseLetter);
        const rel = pageDate !== null && letter !== null ? releaseOf(pageDate, letter) : null;
        if (pageDate !== null && rel === null) errors.push(`${latest.src.id}: no release page pinned for ${pageDate}`);
        if (statementDate !== null && rel !== null && rel.title !== FOMC_STATEMENT_TITLE) {
          errors.push(`${latest.src.id}: the release page of ${statementDate} is not an FOMC statement`);
        }
        unscheduled.push({
          kind: 'FOMC', date, tag: latest.row.tag, statementDate, releaseDate,
          title: rel?.title ?? null, time: rel?.time ?? null,
          releaseAt: rel && rel.ms !== null ? new Date(rel.ms).toISOString() : null, releaseAtMs: rel?.ms ?? null,
        });
      } else if (statementDate !== null) {
        // A statement link in any copy confirms the release. A later copy that lost the row or the link does not undo it.
        if (statementDate !== date) errors.push(`${latest.src.id}: statement ${statementDate} does not match meeting ${date}`);
        if (seen.some((x) => x.row.tag === 'cancelled')) errors.push(`${latest.src.id}: ${date} is listed both as cancelled and with a statement`);
        let time = FOMC_TIME;
        let timeBasis: TimeBasis = 'convention';
        const rel = releaseOf(statementDate, 'a');
        if (rel === null) errors.push(`${latest.src.id}: no release page pinned for ${statementDate}`);
        else if (rel.title !== FOMC_STATEMENT_TITLE) errors.push(`${latest.src.id}: the release page of ${statementDate} is not an FOMC statement`);
        else if (rel.ms !== null) { time = rel.time; timeBasis = 'fed_release_page'; }
        events.push({
          kind: 'FOMC', ref: date, date, time, status: 'released', timeBasis,
          firstListedAt: isoOf(planned), firstListedSource: planned?.id ?? null, priorDates: [], sep: latest.row.sep,
        });
      } else if (seen.some((x) => x.row.tag === 'cancelled')) {
        // A copy that lists the date as planned again contradicts the cancellation. It is not resolved here.
        const again = seen.slice(seen.findIndex((x) => x.row.tag === 'cancelled')).find((x) => x.row.tag === 'scheduled');
        if (again) errors.push(`${again.src.id}: ${date} is listed as planned after a copy listed it as cancelled`);
        cancelled.push({ kind: 'FOMC', ref: date, lastListedDate: date, firstListedAt: isoOf(planned), reason: 'cancelled' });
      } else if (!inRecord) {
        // Planned in an older copy, and the newest copy of that year no longer lists it at all.
        cancelled.push({ kind: 'FOMC', ref: date, lastListedDate: date, firstListedAt: isoOf(planned), reason: 'withdrawn' });
      } else if (latest.row.strategy) {
        const listed = seen.find((x) => x.row.tag === 'scheduled')?.src ?? null;
        const labelled = seen.find((x) => x.row.strategy)!.src;
        nonDecision.push({
          kind: 'FOMC', date, label: STRATEGY_MEETING_LABEL, firstListedAt: isoOf(listed), labelFirstSeenAt: new Date(labelled.capturedAtMs).toISOString(),
        });
      } else {
        events.push({
          kind: 'FOMC', ref: date, date, time: FOMC_TIME, status: 'scheduled', timeBasis: 'convention',
          firstListedAt: isoOf(planned), firstListedSource: planned?.id ?? null, priorDates: [], sep: latest.row.sep,
        });
      }
    }
  }
  for (const [date, rel] of releases) if (!usedReleases.has(date)) errors.push(`${rel.src.id}: no calendar row takes its time from it`);
};

/** Reads every loaded source and reconciles what was planned with what was released. Never throws for a data problem. */
export function buildCalendar(sources: LoadedSource[]): { calendar: MacroCalendar; errors: string[] } {
  const errors: string[] = [];
  const blsSched: Record<Series, Array<{ src: LoadedSource; rows: ScheduleRow[] }>> = { CPI: [], NFP: [] };
  const blsArch: Record<Series, Array<{ src: LoadedSource; rows: ArchiveRow[] }>> = { CPI: [], NFP: [] };
  const fomcCaps: Array<{ src: LoadedSource; byYear: Map<number, FomcRow[]> }> = [];
  const releases = new Map<string, { src: LoadedSource; page: FedRelease }>();

  for (const s of sources) {
    try {
      if (s.type === 'bls_schedule' && s.series) {
        const rows = parseBlsSchedule(s.text);
        if (rows.length === 0) errors.push(`${s.id}: no rows`); else blsSched[s.series].push({ src: s, rows });
      } else if (s.type === 'bls_archive' && s.series) {
        const rows = parseBlsArchive(s.text, s.series === 'CPI' ? 'cpi' : 'empsit');
        if (rows.length === 0) errors.push(`${s.id}: no rows`); else blsArch[s.series].push({ src: s, rows });
      } else if (s.type === 'fomc_calendar') {
        const rows = parseFomcCalendar(s.text);
        if (rows.length === 0) errors.push(`${s.id}: no rows`);
        else {
          const byYear = new Map<number, FomcRow[]>();
          for (const r of rows) { const list = byYear.get(r.year) ?? []; list.push(r); byYear.set(r.year, list); }
          fomcCaps.push({ src: s, byYear });
        }
      } else if (s.type === 'fomc_release') {
        if (s.date === null) errors.push(`${s.id}: no date`);
        else if (releases.has(s.date)) errors.push(`${s.id}: a second release page for ${s.date}`);
        else releases.set(s.date, { src: s, page: parseFedRelease(s.text) });
      }
    } catch (err) { errors.push(`${s.id}: ${errMsg(err)}`); }
  }

  const drafts: EventDraft[] = [];
  const rawCancelled: CancelledItem[] = [];
  const rawUnscheduled: UnscheduledItem[] = [];
  const nonDecision: NonDecisionItem[] = [];
  for (const series of ['CPI', 'NFP'] as const) {
    blsSched[series].sort((a, b) => a.src.capturedAtMs - b.src.capturedAtMs);
    blsArch[series].sort((a, b) => a.src.capturedAtMs - b.src.capturedAtMs);
    buildBlsSeries(series, blsSched[series], blsArch[series], errors, drafts, rawCancelled);
  }
  fomcCaps.sort((a, b) => a.src.capturedAtMs - b.src.capturedAtMs);
  buildFomcSeries(fomcCaps, releases, errors, drafts, rawCancelled, rawUnscheduled, nonDecision);

  const events = drafts
    .filter((e) => e.date >= FROM_DATE)
    .map((e): MacroEvent => {
      const ms = nyToUtcMs(e.date, e.time);
      return {
        kind: e.kind, ref: e.ref, date: e.date, time: e.time, releaseAt: new Date(ms).toISOString(), releaseAtMs: ms,
        status: e.status, timeBasis: e.timeBasis, firstListedAt: e.firstListedAt, firstListedSource: e.firstListedSource,
        priorDates: e.priorDates, sep: e.sep,
      };
    })
    .sort((a, b) => a.releaseAtMs - b.releaseAtMs || cmpStr(a.kind, b.kind));
  const cancelled = rawCancelled
    .filter((c) => c.lastListedDate >= FROM_DATE)
    .sort((a, b) => cmpStr(a.lastListedDate, b.lastListedDate) || cmpStr(a.kind, b.kind));
  const unscheduled = rawUnscheduled.sort((a, b) => cmpStr(a.date, b.date));
  nonDecision.sort((a, b) => cmpStr(a.date, b.date));

  return {
    calendar: {
      schema: SCHEMA_VERSION, timezone: TIMEZONE, from: FROM_DATE,
      sources: sources.map((s) => ({
        id: s.id, type: s.type, series: s.series, url: s.url,
        capturedAt: new Date(s.capturedAtMs).toISOString(), sha256: s.sha256, bytes: s.bytes,
      })),
      events, unscheduled, cancelled, nonDecision,
    },
    errors,
  };
}

/** The calendar as JSON text. It holds no build time, so the same sources always give the same bytes. */
export const serialize = (calendar: MacroCalendar): string => JSON.stringify(calendar, null, 2) + '\n';

/** One line of counts per year, then the sizes of the other lists. */
export function summarize(calendar: MacroCalendar): string {
  const byYear = new Map<string, { CPI: number; NFP: number; FOMC: number }>();
  for (const ev of calendar.events) {
    const year = ev.date.slice(0, 4);
    const c = byYear.get(year) ?? { CPI: 0, NFP: 0, FOMC: 0 };
    c[ev.kind] += 1;
    byYear.set(year, c);
  }
  const lines = Array.from(byYear.keys()).sort(cmpStr).map((y) => {
    const c = byYear.get(y)!;
    return `${y} CPI ${c.CPI} NFP ${c.NFP} FOMC ${c.FOMC}`;
  });
  return [...lines, `cancelled ${calendar.cancelled.length} unscheduled ${calendar.unscheduled.length} nonDecision ${calendar.nonDecision.length}`].join('\n');
}

/** Throws an Error whose message starts with `usage:` on a bad command line. */
export function parseArgs(argv: string[]): { cache: string; out: string; offline: boolean; check: boolean } {
  let cache: string | undefined;
  let out: string | undefined;
  let offline = false;
  let check = false;
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--cache' || arg === '--out') {
      if ((arg === '--cache' ? cache : out) !== undefined) throw new Error(`usage: duplicate flag ${arg}`);
      if (i + 1 >= argv.length) throw new Error(`usage: missing value for ${arg}`);
      if (arg === '--cache') cache = argv[++i];
      else out = argv[++i];
    } else if (arg === '--offline' || arg === '--check') {
      if (arg === '--offline' ? offline : check) throw new Error(`usage: duplicate flag ${arg}`);
      if (arg === '--offline') offline = true;
      else check = true;
    } else throw new Error(`usage: unknown argument ${arg}`);
  }
  if (!cache) throw new Error('usage: --cache <DIR> is required');
  return { cache, out: out ?? 'scripts/research/macro-calendar.json', offline, check };
}

/**
 * Loads every source from the cache folder, fetching what is missing. A redirect is refused (the address names one
 * capture second, another copy must never stand in for it), and so is a body whose digest is not the pinned one.
 */
export async function loadSources(
  cacheDir: string,
  opts: { offline: boolean; fetchImpl: typeof fetch; sleep: (ms: number) => Promise<void>; sources?: readonly SourceDef[] }
): Promise<LoadedSource[]> {
  const loaded: LoadedSource[] = [];
  for (const def of opts.sources ?? SOURCES) {
    const cachePath = join(cacheDir, `${def.id}.bin`);
    let raw: Uint8Array;
    let fetched = false;
    if (existsSync(cachePath)) raw = readFileSync(cachePath);
    else if (opts.offline) throw new Error('missing in cache: ' + def.id);
    else {
      const res = await opts.fetchImpl(def.url, { signal: AbortSignal.timeout(FETCH_TIMEOUT_MS), redirect: 'error' });
      await opts.sleep(FETCH_GAP_MS);
      if (res.status !== 200) throw new Error('fetch ' + def.id + ': HTTP ' + res.status);
      raw = new Uint8Array(await res.arrayBuffer());
      fetched = true;
    }
    const body = decodeBody(raw);
    if (body.sha256 !== def.sha256) throw new Error(`sha256 mismatch for ${def.id}: got ${body.sha256}`);
    if (fetched) {
      mkdirSync(cacheDir, { recursive: true });
      const tmpPath = `${cachePath}.${process.pid}.tmp`;
      writeFileSync(tmpPath, raw);
      renameSync(tmpPath, cachePath);
    }
    loaded.push({ ...def, capturedAtMs: capturedAtMs(def.url), text: body.text, bytes: body.bytes });
  }
  return loaded;
}

/** Exit codes: 0 ok, 1 a source or build error, 3 `--check` found a difference, 64 bad command line. */
export async function main(
  argv: string[] = process.argv.slice(2),
  fetchImpl: typeof fetch = fetch,
  sleep: (ms: number) => Promise<void> = (ms) => new Promise<void>((r) => setTimeout(r, ms)),
  sourceDefs: readonly SourceDef[] = SOURCES
): Promise<number> {
  let args: ReturnType<typeof parseArgs>;
  try { args = parseArgs(argv); } catch (err) { console.error(errMsg(err)); return 64; }
  let sources: LoadedSource[];
  try { sources = await loadSources(args.cache, { offline: args.offline, fetchImpl, sleep, sources: sourceDefs }); }
  catch (err) { console.error('macro-calendar: ' + errMsg(err)); return 1; }
  const { calendar, errors } = buildCalendar(sources);
  if (errors.length > 0) { for (const err of errors) console.error('macro-calendar: ' + err); return 1; }
  console.error(summarize(calendar));
  const text = serialize(calendar);
  if (args.check) {
    let existing: string | null = null;
    try { existing = readFileSync(args.out, 'utf8'); } catch { existing = null; }
    if (existing === text) return 0;
    console.error(`macro-calendar: ${args.out} differs from the sources`);
    return 3;
  }
  mkdirSync(dirname(args.out), { recursive: true });
  writeFileSync(`${args.out}.tmp`, text, 'utf8');
  renameSync(`${args.out}.tmp`, args.out);
  console.error(`macro-calendar: wrote ${args.out} (${calendar.events.length} events)`);
  return 0;
}

if (require.main === module) {
  main().then((code) => { process.exitCode = code; }).catch((error) => { console.error(error); process.exitCode = 1; });
}
