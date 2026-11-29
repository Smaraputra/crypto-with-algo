/**
 * PURPOSE: builds `scripts/research/macro-calendar.json`, the calendar of CPI, Employment Situation (NFP)
 * and FOMC statement times from 2020-01-01. Dates only, no price, nothing judged.
 *
 * SOURCES: every source is an Internet Archive copy pinned to its capture second, so a rebuild reads
 * the same bytes. BLS and FRED refuse scripted requests (probed 2026-11-29), the archive copies answer.
 *
 * WHAT THE FIELDS PROVE: `status: 'released'` means the BLS archive list or a Fed statement link
 * confirms the date. `'scheduled'` means no source confirms it yet, which is not the same as "in the
 * future". `firstListedAt` is the capture time of the earliest pinned copy that lists this exact date,
 * so the date was public by then. It is an upper bound: the date was usually published earlier.
 * `firstListedAt` null or later than `releaseAt` means these sources do not show advance notice. `time`
 * for FOMC is the Fed's standing 14:00 New York statement time (`timeBasis: 'convention'`), not read from
 * a page.
 *
 * Usage:
 *   npx tsx scripts/research/macro-calendar.ts --cache <DIR> [--out <FILE>] [--offline] [--check]
 */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { gunzipSync } from 'node:zlib';

export const SCHEMA_VERSION = 1;
export const TIMEZONE = 'America/New_York';
export const FROM_DATE = '2020-01-01';
export const FOMC_TIME = '14:00';
export const BLS_DEFAULT_TIME = '08:30';
export const FETCH_GAP_MS = 2000;
export const FETCH_TIMEOUT_MS = 60_000;

export type Series = 'CPI' | 'NFP';
export type SourceType = 'bls_schedule' | 'bls_archive' | 'fomc_calendar';
export interface SourceDef { id: string; type: SourceType; series: Series | null; url: string }
export interface LoadedSource extends SourceDef { capturedAtMs: number; text: string; sha256: string; bytes: number }
export interface ScheduleRow { ref: string; date: string; time: string }
export interface ArchiveRow { ref: string; date: string }
export type FomcTag = 'scheduled' | 'unscheduled' | 'notation vote' | 'cancelled';
export interface FomcRow { year: number; date: string; tag: FomcTag; sep: boolean; statementDate: string | null }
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
  timeBasis: 'bls_schedule' | 'convention';
  firstListedAt: string | null;
  firstListedSource: string | null;
  /** Other dates the pinned copies listed for the same ref (a rescheduled release). Always [] for FOMC. */
  priorDates: string[];
  /** FOMC only: the meeting carries a Summary of Economic Projections. Null for BLS. */
  sep: boolean | null;
}
export interface CancelledItem { kind: 'CPI' | 'NFP' | 'FOMC'; ref: string; lastListedDate: string; firstListedAt: string | null }
export interface UnscheduledItem { kind: 'FOMC'; date: string; tag: 'unscheduled' | 'notation vote'; statementDate: string | null }
export interface SourceRecord { id: string; type: SourceType; series: Series | null; url: string; capturedAt: string; sha256: string; bytes: number }
export interface MacroCalendar {
  schema: number; timezone: string; from: string; sources: SourceRecord[];
  events: MacroEvent[]; cancelled: CancelledItem[]; unscheduled: UnscheduledItem[];
}

const makeSources = (prefix: string, type: SourceType, series: Series | null, pageUrl: string, tsList: readonly string[]): SourceDef[] =>
  tsList.map((ts) => ({ id: `${prefix}-${ts}`, type, series, url: `https://web.archive.org/web/${ts}id_/${pageUrl}` }));

export const SOURCES: readonly SourceDef[] = [
  ...makeSources('bls-cpi-schedule', 'bls_schedule', 'CPI', 'https://www.bls.gov/schedule/news_release/cpi.htm', [
    '20191216023559', '20201223200317', '20220108094312', '20230104040906', '20240104231820', '20241231173152',
    '20251020220641', '20251113143722', '20251206065300', '20260207070202', '20260305210123', '20260731041423',
    '20261124115522',
  ]),
  ...makeSources('bls-nfp-schedule', 'bls_schedule', 'NFP', 'https://www.bls.gov/schedule/news_release/empsit.htm', [
    '20191216030043', '20201210210550', '20211202191023', '20230101123540', '20240104231820', '20241231173155',
    '20251118191021', '20251123023725', '20260104120716', '20260130204053', '20260207205057', '20260306155637',
    '20260731041428', '20261115120556',
  ]),
  ...makeSources('bls-cpi-archive', 'bls_archive', 'CPI', 'https://www.bls.gov/bls/news-release/cpi.htm', ['20261103104645']),
  ...makeSources('bls-nfp-archive', 'bls_archive', 'NFP', 'https://www.bls.gov/bls/news-release/empsit.htm', ['20261114175948']),
  ...makeSources('fomc-calendar', 'fomc_calendar', null, 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm', [
    '20191215231307', '20201214202453', '20211215181537', '20221215000229',
    '20231214224617', '20241215165539', '20251212042603', '20261129003402',
  ]),
];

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
const FOMC_SECTION_RE = /<a id="\d+">(\d{4}) FOMC Meetings<\/a>/g;
const FOMC_MEETING_RE = /fomc-meeting__month[^>]*>\s*<strong>(.*?)<\/strong>/g;
const FOMC_DATE_DIV_RE = /fomc-meeting__date[^>]*>([\s\S]*?)<\/div>/;
const FOMC_DATE_TEXT_RE = /^(\d{1,2})(?:-(\d{1,2}))?(\*)?(?: \((unscheduled|notation vote|cancelled)\))?$/;
const FOMC_STATEMENT_RE = /pressreleases\/monetary(\d{4})(\d{2})(\d{2})a\.htm/;
const NY_FMT = new Intl.DateTimeFormat('en-US', {
  timeZone: TIMEZONE, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
});

const pad2 = (n: number): string => String(n).padStart(2, '0');
const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);
const errMsg = (err: unknown): string => (err instanceof Error ? err.message : String(err));
const cleanHtml = (s: string): string =>
  s.replace(/<[^>]*>/g, '').replace(/&nbsp;/gi, ' ').replace(/&amp;/gi, '&').replace(/\s+/g, ' ').trim();
const isValidYmd = (y: number, m: number, d: number): boolean => {
  if (m < 1 || m > 12 || d < 1 || d > 31) return false;
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
};

/** Parse the 14-digit UTC capture timestamp following `/web/` in a Wayback URL. */
export function capturedAtMs(url: string): number {
  const m = /\/web\/(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})/.exec(url);
  if (!m) throw new Error('no capture time in ' + url);
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6]));
}

/** Gunzip if needed, compute SHA-256 over decoded bytes, and decode UTF-8 without a leading BOM. */
export function decodeBody(raw: Uint8Array): { text: string; sha256: string; bytes: number } {
  const decoded = raw.length >= 2 && raw[0] === 0x1f && raw[1] === 0x8b ? gunzipSync(raw) : raw;
  const sha256 = createHash('sha256').update(decoded).digest('hex');
  const text = Buffer.from(decoded.buffer, decoded.byteOffset, decoded.byteLength).toString('utf8').replace(/^\uFEFF/, '');
  return { text, sha256, bytes: decoded.byteLength };
}

/** Convert New York wall-clock date (`YYYY-MM-DD`) and time (`HH:MM`) to UTC epoch ms via two-pass correction. */
export function nyToUtcMs(date: string, time: string): number {
  const dm = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  const tm = /^(\d{2}):(\d{2})$/.exec(time);
  if (!dm || !tm) throw new Error(`malformed NY timestamp: ${date} ${time}`);
  const [y, m, d, hh, mm] = [Number(dm[1]), Number(dm[2]), Number(dm[3]), Number(tm[1]), Number(tm[2])];
  if (!isValidYmd(y, m, d) || hh > 23 || mm > 59) throw new Error(`malformed NY timestamp: ${date} ${time}`);
  const targetUtc = Date.UTC(y, m - 1, d, hh, mm);
  let guess = targetUtc;
  for (let pass = 0; pass < 2; pass++) {
    const vals: Record<string, number> = {};
    for (const part of NY_FMT.formatToParts(new Date(guess))) {
      if (part.type !== 'literal') vals[part.type] = Number(part.value);
    }
    guess += targetUtc - Date.UTC(vals.year, vals.month - 1, vals.day, vals.hour, vals.minute);
  }
  return guess;
}

/** Extract scheduled release rows from a BLS release schedule HTML page. */
export function parseBlsSchedule(html: string): ScheduleRow[] {
  const stripped = html.replace(/<!--[\s\S]*?-->/g, '');
  const rows: ScheduleRow[] = [];
  const rowRe = /<tr\b[^>]*>([\s\S]*?)<\/tr>/gi;
  for (let rm: RegExpExecArray | null; (rm = rowRe.exec(stripped)) !== null; ) {
    const cells: string[] = [];
    const cellRe = /<td\b[^>]*>([\s\S]*?)<\/td>/gi;
    for (let cm: RegExpExecArray | null; (cm = cellRe.exec(rm[1])) !== null; ) cells.push(cleanHtml(cm[1]));
    if (cells.length !== 3) continue;
    const refMatch = REF_MONTH_RE.exec(cells[0]);
    if (!refMatch) continue;
    const dm = SCHED_DATE_RE.exec(cells[1]);
    const tm = SCHED_TIME_RE.exec(cells[2]);
    const rMonth = dm ? MONTH_ABBREVS[dm[1]] : undefined;
    const [rYear, rDay, h12, min] = [dm ? Number(dm[3]) : 0, dm ? Number(dm[2]) : 0, tm ? Number(tm[1]) : 0, tm ? Number(tm[2]) : 60];
    if (!dm || !tm || !rMonth || !isValidYmd(rYear, rMonth, rDay) || h12 < 1 || h12 > 12 || min > 59) {
      throw new Error('bad schedule row: ' + cells.join(' | '));
    }
    const h24 = tm[3] === 'AM' ? (h12 === 12 ? 0 : h12) : h12 === 12 ? 12 : h12 + 12;
    rows.push({ ref: `${refMatch[2]}-${pad2(MONTHS[refMatch[1]])}`, date: `${rYear}-${pad2(rMonth)}-${pad2(rDay)}`, time: `${pad2(h24)}:${pad2(min)}` });
  }
  return rows;
}

/** Extract published release links for `slug` from a BLS archive listing HTML page. */
export function parseBlsArchive(html: string, slug: 'cpi' | 'empsit'): ArchiveRow[] {
  const stripped = html.replace(/<!--[\s\S]*?-->/g, '');
  const linkRe = new RegExp(`archives/${slug}_(\\d{2})(\\d{2})(\\d{4})\\.htm"[^>]*>([^<]*)</a>`, 'g');
  const rows: ArchiveRow[] = [];
  for (let m: RegExpExecArray | null; (m = linkRe.exec(stripped)) !== null; ) {
    const date = `${m[3]}-${m[1]}-${m[2]}`;
    const text = m[4].replace(/\s+/g, ' ').trim();
    const tm = ARCHIVE_TEXT_RE.exec(text);
    if (tm) rows.push({ ref: `${tm[2]}-${pad2(MONTHS[tm[1]])}`, date });
    else if (date >= FROM_DATE) throw new Error('bad archive link: ' + date + ' ' + text);
  }
  return rows;
}

/** Extract meeting rows across all year sections of a Federal Reserve FOMC calendar HTML page. */
export function parseFomcCalendar(html: string): FomcRow[] {
  const stripped = html.replace(/<!--[\s\S]*?-->/g, '');
  const sections: Array<{ year: number; start: number; bodyStart: number }> = [];
  FOMC_SECTION_RE.lastIndex = 0;
  for (let sm: RegExpExecArray | null; (sm = FOMC_SECTION_RE.exec(stripped)) !== null; ) {
    sections.push({ year: Number(sm[1]), start: sm.index, bodyStart: sm.index + sm[0].length });
  }
  const rows: FomcRow[] = [];
  for (let i = 0; i < sections.length; i++) {
    const sec = sections[i];
    const body = stripped.slice(sec.bodyStart, i + 1 < sections.length ? sections[i + 1].start : stripped.length);
    const meetings: Array<{ month: string; start: number; bodyStart: number }> = [];
    FOMC_MEETING_RE.lastIndex = 0;
    for (let mm: RegExpExecArray | null; (mm = FOMC_MEETING_RE.exec(body)) !== null; ) {
      meetings.push({ month: cleanHtml(mm[1]), start: mm.index, bodyStart: mm.index + mm[0].length });
    }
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
      const lastMonth = mParts.length === 2 && d2 !== null && d2 < d1 ? mParts[1] : mParts[0];
      if (!isValidYmd(sec.year, lastMonth, lastDay)) throw new Error('bad fomc date: ' + sec.year + ' ' + mt.month + ' ' + dateText);
      const st = FOMC_STATEMENT_RE.exec(block);
      rows.push({
        year: sec.year,
        date: `${sec.year}-${pad2(lastMonth)}-${pad2(lastDay)}`,
        tag: (pm[4] as FomcTag | undefined) ?? 'scheduled',
        sep: pm[3] === '*',
        statementDate: st ? `${st[1]}-${st[2]}-${st[3]}` : null,
      });
    }
  }
  return rows;
}

const isoOf = (src: LoadedSource | null): string | null => (src ? new Date(src.capturedAtMs).toISOString() : null);

const buildBlsSeries = (
  series: Series,
  schedCaps: Array<{ src: LoadedSource; rows: ScheduleRow[] }>,
  archCaps: Array<{ src: LoadedSource; rows: ArchiveRow[] }>,
  errors: string[],
  events: MacroEvent[],
  cancelled: CancelledItem[]
): void => {
  if (schedCaps.length > 0 && archCaps.length === 0) errors.push(`${series}: no archive source`);
  for (const cap of schedCaps) {
    const seen = new Map<string, string>();
    for (const r of cap.rows) {
      const prev = seen.get(r.ref);
      if (prev !== undefined && prev !== r.date) errors.push(`${cap.src.id}: two dates for ${r.ref}`);
      else if (prev === undefined) seen.set(r.ref, r.date);
    }
  }
  const archiveByRef = new Map<string, ArchiveRow>();
  let archiveUtcDate: string | null = null;
  for (const arch of archCaps) {
    archiveUtcDate = new Date(arch.src.capturedAtMs).toISOString().slice(0, 10);
    for (const r of arch.rows) {
      if (archiveByRef.has(r.ref)) errors.push(`${arch.src.id}: duplicate ref ${r.ref}`);
      else archiveByRef.set(r.ref, r);
    }
  }
  const allRefs = new Set<string>(archiveByRef.keys());
  for (const cap of schedCaps) for (const r of cap.rows) allRefs.add(r.ref);

  for (const ref of allRefs) {
    const earliestWith = (d: string): LoadedSource | null => schedCaps.find((c) => c.rows.some((r) => r.ref === ref && r.date === d))?.src ?? null;
    const priorFor = (d: string): string[] => {
      const set = new Set<string>();
      for (const cap of schedCaps) for (const r of cap.rows) if (r.ref === ref && r.date !== d) set.add(r.date);
      return Array.from(set).sort(cmpStr);
    };
    const archRow = archiveByRef.get(ref);
    let date: string;
    let time = BLS_DEFAULT_TIME;
    let timeBasis: 'bls_schedule' | 'convention' = 'convention';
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
      if (archiveUtcDate !== null && latestRow.date <= archiveUtcDate) {
        cancelled.push({ kind: series, ref, lastListedDate: latestRow.date, firstListedAt: isoOf(earliestWith(latestRow.date)) });
        continue;
      }
      date = latestRow.date; time = latestRow.time; timeBasis = 'bls_schedule'; status = 'scheduled';
    }
    const earliest = earliestWith(date);
    events.push({
      kind: series, ref, date, time, releaseAt: '', releaseAtMs: 0, status, timeBasis,
      firstListedAt: isoOf(earliest), firstListedSource: earliest?.id ?? null, priorDates: priorFor(date), sep: null,
    });
  }
};

const buildFomcSeries = (
  fomcCaps: Array<{ src: LoadedSource; byYear: Map<number, FomcRow[]> }>,
  errors: string[],
  events: MacroEvent[],
  cancelled: CancelledItem[],
  unscheduled: UnscheduledItem[]
): void => {
  const years = new Set<number>();
  for (const cap of fomcCaps) for (const y of cap.byYear.keys()) years.add(y);
  for (const year of years) {
    let recordCap: { src: LoadedSource; rows: FomcRow[] } | null = null;
    for (let i = fomcCaps.length - 1; i >= 0; i--) {
      const yRows = fomcCaps[i].byYear.get(year);
      if (yRows) { recordCap = { src: fomcCaps[i].src, rows: yRows }; break; }
    }
    if (!recordCap) continue;
    for (const r of recordCap.rows) {
      const earliestSrc =
        fomcCaps.find((c) => c.byYear.get(year)?.some((x) => x.date === r.date && (x.tag === 'scheduled' || x.tag === 'cancelled')))?.src ?? null;
      if (r.tag === 'scheduled') {
        if (r.statementDate !== null && r.statementDate !== r.date) {
          errors.push(`${recordCap.src.id}: statement ${r.statementDate} does not match meeting ${r.date}`);
        }
        events.push({
          kind: 'FOMC', ref: r.date, date: r.date, time: FOMC_TIME, releaseAt: '', releaseAtMs: 0,
          status: r.statementDate ? 'released' : 'scheduled', timeBasis: 'convention',
          firstListedAt: isoOf(earliestSrc), firstListedSource: earliestSrc?.id ?? null, priorDates: [], sep: r.sep,
        });
      } else if (r.tag === 'cancelled') {
        cancelled.push({ kind: 'FOMC', ref: r.date, lastListedDate: r.date, firstListedAt: isoOf(earliestSrc) });
      } else {
        unscheduled.push({ kind: 'FOMC', date: r.date, tag: r.tag, statementDate: r.statementDate });
      }
    }
  }
};

/** Parse all loaded sources and reconcile scheduled, released, cancelled and unscheduled entries. */
export function buildCalendar(sources: LoadedSource[]): { calendar: MacroCalendar; errors: string[] } {
  const errors: string[] = [];
  const blsSched: Record<Series, Array<{ src: LoadedSource; rows: ScheduleRow[] }>> = { CPI: [], NFP: [] };
  const blsArch: Record<Series, Array<{ src: LoadedSource; rows: ArchiveRow[] }>> = { CPI: [], NFP: [] };
  const fomcCaps: Array<{ src: LoadedSource; byYear: Map<number, FomcRow[]> }> = [];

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
      }
    } catch (err) { errors.push(`${s.id}: ${errMsg(err)}`); }
  }

  const rawEvents: MacroEvent[] = [];
  const rawCancelled: CancelledItem[] = [];
  const rawUnscheduled: UnscheduledItem[] = [];
  for (const series of ['CPI', 'NFP'] as const) {
    blsSched[series].sort((a, b) => a.src.capturedAtMs - b.src.capturedAtMs);
    blsArch[series].sort((a, b) => a.src.capturedAtMs - b.src.capturedAtMs);
    buildBlsSeries(series, blsSched[series], blsArch[series], errors, rawEvents, rawCancelled);
  }
  fomcCaps.sort((a, b) => a.src.capturedAtMs - b.src.capturedAtMs);
  buildFomcSeries(fomcCaps, errors, rawEvents, rawCancelled, rawUnscheduled);

  const events = rawEvents
    .filter((e) => e.date >= FROM_DATE)
    .map((e) => { const ms = nyToUtcMs(e.date, e.time); return { ...e, releaseAtMs: ms, releaseAt: new Date(ms).toISOString() }; })
    .sort((a, b) => a.releaseAtMs - b.releaseAtMs || cmpStr(a.kind, b.kind));
  const cancelled = rawCancelled
    .filter((c) => c.lastListedDate >= FROM_DATE)
    .sort((a, b) => cmpStr(a.lastListedDate, b.lastListedDate) || cmpStr(a.kind, b.kind));
  const unscheduled = rawUnscheduled.filter((u) => u.date >= FROM_DATE).sort((a, b) => cmpStr(a.date, b.date));

  return {
    calendar: {
      schema: SCHEMA_VERSION, timezone: TIMEZONE, from: FROM_DATE,
      sources: sources.map((s) => ({
        id: s.id, type: s.type, series: s.series, url: s.url,
        capturedAt: new Date(s.capturedAtMs).toISOString(), sha256: s.sha256, bytes: s.bytes,
      })),
      events, cancelled, unscheduled,
    },
    errors,
  };
}

/** Format a MacroCalendar deterministically as pretty-printed JSON with a trailing newline. */
export const serialize = (calendar: MacroCalendar): string => JSON.stringify(calendar, null, 2) + '\n';

/** Produce a compact per-year event count summary and cancelled/unscheduled totals. */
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
  return [...lines, `cancelled ${calendar.cancelled.length} unscheduled ${calendar.unscheduled.length}`].join('\n');
}

/** Parse CLI arguments, throwing an Error prefixed with `usage:` on invalid input. */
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

/** Load every source from the local cache or fetch and cache missing entries in order. */
export async function loadSources(
  cacheDir: string,
  opts: { offline: boolean; fetchImpl: typeof fetch; sleep: (ms: number) => Promise<void> }
): Promise<LoadedSource[]> {
  const loaded: LoadedSource[] = [];
  for (const def of SOURCES) {
    const cachePath = join(cacheDir, `${def.id}.bin`);
    let raw: Uint8Array;
    if (existsSync(cachePath)) raw = readFileSync(cachePath);
    else if (opts.offline) throw new Error('missing in cache: ' + def.id);
    else {
      const res = await opts.fetchImpl(def.url, { signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) });
      if (res.status !== 200) throw new Error('fetch ' + def.id + ': HTTP ' + res.status);
      raw = new Uint8Array(await res.arrayBuffer());
      mkdirSync(cacheDir, { recursive: true });
      writeFileSync(`${cachePath}.tmp`, raw);
      renameSync(`${cachePath}.tmp`, cachePath);
      await opts.sleep(FETCH_GAP_MS);
    }
    loaded.push({ ...def, capturedAtMs: capturedAtMs(def.url), ...decodeBody(raw) });
  }
  return loaded;
}

/** CLI entry point returning exit codes 0 (ok), 1 (load/build error), 3 (--check mismatch), or 64 (usage). */
export async function main(
  argv: string[] = process.argv.slice(2),
  fetchImpl: typeof fetch = fetch,
  sleep: (ms: number) => Promise<void> = (ms) => new Promise<void>((r) => setTimeout(r, ms))
): Promise<number> {
  let args: ReturnType<typeof parseArgs>;
  try { args = parseArgs(argv); } catch (err) { console.error(errMsg(err)); return 64; }
  let sources: LoadedSource[];
  try { sources = await loadSources(args.cache, { offline: args.offline, fetchImpl, sleep }); }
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
