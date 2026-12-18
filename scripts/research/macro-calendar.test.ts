// @vitest-environment node
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { gzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  SCHEMA_VERSION,
  SOURCES,
  buildCalendar,
  capturedAtMs,
  decodeBody,
  loadSources,
  main,
  nyToUtcMs,
  parseArgs,
  parseBlsArchive,
  parseBlsSchedule,
  parseFedRelease,
  parseFomcCalendar,
  nyZone,
  serialize,
  summarize,
  type LoadedSource,
  type MacroCalendar,
  type MacroEvent,
  type SourceDef,
  type Series,
  type SourceType,
} from './macro-calendar';

const sched = (rows: [string, string, string][]) =>
  '<table class="release-list"><thead><tr><th>Reference Month</th><th>Release Date</th><th>Release Time</th></tr></thead><tbody>' +
  rows
    .map(
      ([a, b, c], i) =>
        `<tr class="release-list-${i % 2 ? 'odd' : 'even'}-row">\n<td>${a}</td>\n<td>${b}</td>\n<td>${c}</td>\n</tr>`
    )
    .join('\n') +
  '</tbody></table>';

const arch = (slug: string, rows: [string, string][]) =>
  '<ul>' +
  rows
    .map(
      ([mmddyyyy, text]) =>
        `<li><a href="/news.release/archives/${slug}_${mmddyyyy}.htm">${text}</a> (<a aria-label="x PDF" href="/news.release/archives/${slug}_${mmddyyyy}.pdf">PDF</a>)</li>`
    )
    .join('') +
  '</ul>';

const meeting = (month: string, dateText: string, statement: string | null, opts: { label?: 'Statement' | 'Press Release'; note?: string } = {}) =>
  `<div class="row fomc-meeting"><div class="fomc-meeting__month col-xs-5"><strong>${month}</strong></div>\n<div class="fomc-meeting__date col-xs-4">${dateText}</div><div>` +
  (statement === null
    ? ''
    : (opts.label ?? 'Statement') === 'Statement'
      ? `<strong>Statement:</strong><br><a href="/monetarypolicy/files/monetary${statement}a1.pdf">PDF</a> | <a href="/newsevents/pressreleases/monetary${statement}a.htm">HTML</a><br><a href="/newsevents/pressreleases/monetary${statement}a1.htm">Implementation Note</a>`
      : `<a href="/newsevents/pressreleases/monetary${statement}a.htm">Press Release</a>`) +
  `</div><div class="col-xs-12 fomc-meeting__minutes">${opts.note ? `<p>${opts.note}</p>` : ''}</div></div>`;

const release = (time: string, zone: string, title: string) =>
  `<div class="heading"><p class="article__time">x</p>\n<h3 class="title">${title}</h3>\n<p class="releaseTime">For release at ${time} ${zone} <ul class="list-unstyled"></ul></div>`;

const fomc = (years: [number, string[]][]) =>
  years
    .map(
      ([y, ms]) =>
        `<div class="panel panel-default"><div class="panel-heading"><h4><a id="${y}9">${y} FOMC Meetings</a></h4></div>${ms.join('\n')}</div>`
    )
    .join('\n');

const src = (id: string, type: SourceType, series: Series | null, ts: string, text: string, date: string | null = null): LoadedSource => ({
  id,
  type,
  series,
  date,
  url: `https://web.archive.org/web/${ts}id_/https://example.test/x`,
  capturedAtMs: capturedAtMs(`https://web.archive.org/web/${ts}id_/https://example.test/x`),
  text,
  sha256: 'h',
  bytes: text.length,
});
const rel = (id: string, date: string, text: string, letter = 'a'): LoadedSource => ({
  ...src(id, 'fomc_release', null, '20261101000000', text, date),
  url: `https://web.archive.org/web/20261101000000id_/https://www.federalreserve.gov/newsevents/pressreleases/monetary${date.replace(/-/g, '')}${letter}.htm`,
});

describe('SOURCES', () => {
  it('pins 98 unique sources, each with a capture second and a digest', () => {
    expect(SOURCES).toHaveLength(98);
    expect(new Set(SOURCES.map((s) => s.id)).size).toBe(98);
    expect(new Set(SOURCES.map((s) => s.url)).size).toBe(98);
    expect(SOURCES[0]).toEqual({
      id: 'bls-cpi-schedule-20191216023559',
      type: 'bls_schedule',
      series: 'CPI',
      url: 'https://web.archive.org/web/20191216023559id_/https://www.bls.gov/schedule/news_release/cpi.htm',
      sha256: '66e0d3dcf81ad96aab70c4656c61406e6d3d5ad5bc897c55107b89acda26f5e9',
      date: null,
    });
    const counts: Record<string, number> = {};
    for (const s of SOURCES) counts[s.type] = (counts[s.type] ?? 0) + 1;
    expect(counts).toEqual({ bls_schedule: 27, bls_archive: 2, fomc_calendar: 8, fomc_release: 61 });
    expect(SOURCES.find((s) => s.id === 'bls-nfp-archive-20261114175948')?.url).toBe(
      'https://web.archive.org/web/20261114175948id_/https://www.bls.gov/bls/news-release/empsit.htm'
    );
    for (const s of SOURCES) {
      expect([s.id, /^[0-9a-f]{64}$/.test(s.sha256), /\/web\/\d{14}id_\/https:\/\/www\.(bls|federalreserve)\.gov\//.test(s.url)]).toEqual([s.id, true, true]);
      expect([s.id, s.id.endsWith(String(s.url.match(/\/web\/(\d{14})/)?.[1]))]).toEqual([s.id, true]);
      if (s.type === 'fomc_release') {
        expect(s.url).toMatch(new RegExp(`/newsevents/pressreleases/monetary${String(s.date).replace(/-/g, '')}[a-z]\\.htm$`));
        expect(s.id.startsWith(`fomc-release-${String(s.date).replace(/-/g, '')}`)).toBe(true);
      } else expect(s.date).toBeNull();
    }
  });
});

describe('capturedAtMs', () => {
  it('parses 14-digit capture timestamps and throws when absent', () => {
    expect(capturedAtMs('https://web.archive.org/web/20241231173152id_/https://www.bls.gov/x')).toBe(
      Date.UTC(2024, 11, 31, 17, 31, 52)
    );
    expect(() => capturedAtMs('https://www.bls.gov/x')).toThrow();
  });
});

describe('decodeBody', () => {
  it('strips leading BOM, gunzips when gzip magic bytes are present, and hashes decoded bytes', () => {
    const bomBytes = Buffer.from('\uFEFFabc');
    expect(decodeBody(bomBytes)).toEqual({
      text: 'abc',
      bytes: 6,
      sha256: createHash('sha256').update(bomBytes).digest('hex'),
    });

    const plain = Buffer.from('hello');
    const gz = gzipSync(plain);
    expect(decodeBody(gz)).toEqual({
      text: 'hello',
      bytes: 5,
      sha256: createHash('sha256').update(plain).digest('hex'),
    });
  });
});

describe('nyToUtcMs', () => {
  it('converts New York wall clock across EST and EDT and rejects malformed inputs', () => {
    expect(nyToUtcMs('2025-01-15', '08:30')).toBe(Date.UTC(2025, 0, 15, 13, 30));
    expect(nyToUtcMs('2025-03-12', '08:30')).toBe(Date.UTC(2025, 2, 12, 12, 30));
    expect(nyToUtcMs('2025-11-20', '08:30')).toBe(Date.UTC(2025, 10, 20, 13, 30));
    expect(nyToUtcMs('2020-03-18', '14:00')).toBe(Date.UTC(2020, 2, 18, 18, 0));
    expect(nyToUtcMs('2026-12-09', '14:00')).toBe(Date.UTC(2026, 11, 9, 19, 0));

    expect(() => nyToUtcMs('2025-13-01', '08:30')).toThrow();
    expect(() => nyToUtcMs('2025-01-15', '8.30')).toThrow();
    expect(() => nyToUtcMs('x', '08:30')).toThrow();
  });
});

describe('parseBlsSchedule', () => {
  it('parses schedule rows, strips comments, ignores non-month rows and throws on malformed counting rows', () => {
    const html = sched([
      ['December 2024', 'Jan. 15, 2025', '08:30 AM'],
      ['February 2025', 'Mar. 12, 2025', '08:30 AM'],
      ['April 2025', 'May 13, 2025', '01:00 PM'],
      ['May 2025', 'Jun. 11, 2025', '12:00 AM'],
      ['June 2025', 'Jul. 15, 2025', '12:30 PM'],
    ]);
    expect(parseBlsSchedule(html)).toEqual([
      { ref: '2024-12', date: '2025-01-15', time: '08:30' },
      { ref: '2025-02', date: '2025-03-12', time: '08:30' },
      { ref: '2025-04', date: '2025-05-13', time: '13:00' },
      { ref: '2025-05', date: '2025-06-11', time: '00:00' },
      { ref: '2025-06', date: '2025-07-15', time: '12:30' },
    ]);

    expect(parseBlsSchedule('<!-- ' + sched([['July 2025', 'Aug. 12, 2025', '08:30 AM']]) + ' -->')).toEqual([]);
    expect(parseBlsSchedule(sched([['Total', 'Aug. 12, 2025', '08:30 AM']]))).toEqual([]);

    expect(() => parseBlsSchedule(sched([['July 2025', 'sometime', '08:30 AM']]))).toThrow();
    expect(() => parseBlsSchedule(sched([['July 2025', 'Aug. 12, 2025', 'morning']]))).toThrow();
    expect(() => parseBlsSchedule(sched([['July 2025', 'Xyz. 12, 2025', '08:30 AM']]))).toThrow();
  });
});

describe('parseBlsArchive', () => {
  it('parses archive links for the given slug, skips bad pre-2020 links and ignores comments', () => {
    const html = arch('cpi', [
      ['10242025', 'September 2025 Consumer Price Index'],
      ['01142020', 'December 2019 CPI'],
      ['12112019', 'weird text'],
    ]);
    expect(parseBlsArchive(html, 'cpi')).toEqual([
      { ref: '2025-09', date: '2025-10-24' },
      { ref: '2019-12', date: '2020-01-14' },
    ]);

    expect(() => parseBlsArchive(arch('cpi', [['02132026', 'weird']]), 'cpi')).toThrow();

    const commented =
      '<!-- ' +
      arch('empsit', [['12042026', 'November 2026 Employment Situation']]) +
      ' -->' +
      arch('empsit', [['11062026', 'October 2026 Employment Situation']]);
    expect(parseBlsArchive(commented, 'empsit')).toEqual([{ ref: '2026-10', date: '2026-11-06' }]);
    expect(parseBlsArchive(commented, 'cpi')).toEqual([]);

    expect(() => parseBlsArchive(arch('cpi', [['06102025', 'Maybe 2025 x']]), 'cpi')).toThrow();
    expect(parseBlsArchive(arch('cpi', [['06102025', 'May 2025']]), 'cpi')).toEqual([
      { ref: '2025-05', date: '2025-06-10' },
    ]);
  });
});

describe('parseFomcCalendar', () => {
  const row = (year: number, date: string, tag: string, sep: boolean, statementDate: string | null, releaseDate: string | null = statementDate, strategy = false) =>
    ({ year, date, tag, sep, statementDate, releaseDate, releaseLetter: releaseDate === null ? null : 'a', strategy });

  it('parses sections, tags, sep flags, month wrap rules and labelled links', () => {
    const html = fomc([
      [2020, [
        meeting('January', '28-29', '20200129'),
        meeting('March', '3 (unscheduled)', '20200303'),
        meeting('March ', '17-18* (cancelled)', null),
        meeting('March', '23 (notation vote)', '20200323'),
        meeting('March', '31 (notation vote)', '20200331', { label: 'Press Release' }),
        meeting('June', '9-10*', '20200610'),
      ]],
      [2024, [
        meeting('Jan/Feb', '30-31', '20240131'),
        meeting('Apr/May', '30-1', '20240501'),
        meeting('April/May', '30-1', null),
        meeting('Oct/Nov', '31-1*', null, { note: 'Monetary Policy Strategy Meeting' }),
      ]],
    ]);
    expect(parseFomcCalendar(html)).toEqual([
      row(2020, '2020-01-29', 'scheduled', false, '2020-01-29'),
      row(2020, '2020-03-03', 'unscheduled', false, '2020-03-03'),
      row(2020, '2020-03-18', 'cancelled', true, null),
      row(2020, '2020-03-23', 'notation vote', false, '2020-03-23'),
      // A link the page does not label "Statement" is a press release, not a statement.
      row(2020, '2020-03-31', 'notation vote', false, null, '2020-03-31'),
      row(2020, '2020-06-10', 'scheduled', true, '2020-06-10'),
      row(2024, '2024-01-31', 'scheduled', false, '2024-01-31'),
      row(2024, '2024-05-01', 'scheduled', false, '2024-05-01'),
      row(2024, '2024-05-01', 'scheduled', false, null),
      row(2024, '2024-11-01', 'scheduled', true, null, null, true),
    ]);
  });

  it('reads a press release link with another address letter, but not an attachment', () => {
    const b = meeting('March', '19 (notation vote)', '20200319', { label: 'Press Release' }).replace('monetary20200319a.htm', 'monetary20200319b.htm');
    const attachment = meeting('March', '20 (notation vote)', null).replace('<div>', '<div><a href="/newsevents/pressreleases/monetary20200320a1.htm">Note</a>');
    expect(parseFomcCalendar(fomc([[2020, [b, attachment]]])).map((r) => [r.date, r.statementDate, r.releaseDate, r.releaseLetter])).toEqual([
      ['2020-03-19', null, '2020-03-19', 'b'],
      ['2020-03-20', null, null, null],
    ]);
  });

  it('keeps a statement link with the meeting it belongs to', () => {
    const isolated = fomc([[2025, [meeting('January', '28-29', null), meeting('March', '18-19*', '20250319')]]]);
    expect(parseFomcCalendar(isolated).map((r) => [r.date, r.statementDate])).toEqual([['2025-01-29', null], ['2025-03-19', '2025-03-19']]);
  });

  it('refuses a page it cannot read in full', () => {
    expect(() => parseFomcCalendar(fomc([[2025, [meeting('June', 'TBD', null)]]]))).toThrow(/bad fomc date/);
    expect(() => parseFomcCalendar(fomc([[2025, [meeting('June', '17-18', null, { note: 'Something new' })]]]))).toThrow(/unknown fomc note: 2025 June 17-18: Something new/);
    // The same note on a meeting before FROM_DATE (an older layout) is not checked.
    expect(parseFomcCalendar(fomc([[2015, [meeting('June', '16-17', null, { note: 'Minutes: PDF' })]]]))).toHaveLength(1);
    // A meeting whose month is not in <strong> would be skipped: the page is refused instead.
    const bold = fomc([[2025, [meeting('January', '28-29', null), meeting('March', '18-19', null).replace(/<strong>March<\/strong>/, '<b>March</b>')]]]);
    expect(() => parseFomcCalendar(bold)).toThrow('fomc meetings of 2025: 2 found, 1 read');
    // A year heading that is not a link would merge its meetings into the year before.
    const plainHeading = fomc([[2025, [meeting('January', '28-29', null)]]]) + '<h4>2026 FOMC Meetings</h4>' + meeting('January', '27-28', null);
    expect(() => parseFomcCalendar(plainHeading)).toThrow('fomc headings: 2 found, 1 read');
  });

  it('reads a year heading with other attributes', () => {
    const html = fomc([[2026, [meeting('June', '16-17*', null)]]]).replace('<a id="20269">', '<a id="20269" class="year">');
    expect(parseFomcCalendar(html).map((r) => [r.year, r.date])).toEqual([[2026, '2026-06-17']]);
  });
});

describe('parseFedRelease and nyZone', () => {
  it('reads the stated time, zone and title', () => {
    expect(parseFedRelease(release('2:00 p.m.', 'EDT', 'Federal Reserve issues FOMC statement'))).toEqual({ time: '14:00', zone: 'EDT', title: 'Federal Reserve issues FOMC statement' });
    expect(parseFedRelease(release('10:00 a.m.', 'EST', 'A  title\n here'))).toEqual({ time: '10:00', zone: 'EST', title: 'A title here' });
    expect(parseFedRelease(release('12:15 p.m.', 'EST', 't')).time).toBe('12:15');
    expect(parseFedRelease(release('12:15 a.m.', 'EST', 't')).time).toBe('00:15');
    expect(() => parseFedRelease('<h3 class="title">t</h3>')).toThrow('no release time or title');
    expect(() => parseFedRelease(release('2:00 p.m.', 'CET', 't'))).toThrow('no release time or title');
    expect(() => parseFedRelease(release('13:00 p.m.', 'EST', 't'))).toThrow('bad release time');
    expect(() => parseFedRelease('<!-- ' + release('2:00 p.m.', 'EST', 't') + ' -->')).toThrow();
  });

  it('names the New York clock in force', () => {
    expect(nyZone(Date.UTC(2025, 0, 29, 19, 0))).toBe('EST');
    expect(nyZone(Date.UTC(2025, 5, 18, 18, 0))).toBe('EDT');
    // The clock went forward at 07:00 UTC on 2025-03-09 and back at 06:00 UTC on 2025-11-02.
    expect([nyZone(Date.UTC(2025, 2, 9, 6, 59)), nyZone(Date.UTC(2025, 2, 9, 7, 0))]).toEqual(['EST', 'EDT']);
    expect([nyZone(Date.UTC(2025, 10, 2, 5, 59)), nyZone(Date.UTC(2025, 10, 2, 6, 0))]).toEqual(['EDT', 'EST']);
  });
});

describe('boundary inputs', () => {
  it('refuses times and dates that do not exist', () => {
    // 02:30 on the spring day does not exist in New York. 01:30 on the autumn day happens twice: the first is returned.
    expect(() => nyToUtcMs('2025-03-09', '02:30')).toThrow('no such New York time: 2025-03-09 02:30');
    expect(nyToUtcMs('2025-03-09', '03:00')).toBe(Date.UTC(2025, 2, 9, 7, 0));
    expect(nyToUtcMs('2025-11-02', '01:30')).toBe(Date.UTC(2025, 10, 2, 5, 30));
    expect(() => capturedAtMs('https://web.archive.org/web/20250230120000id_/x')).toThrow('bad capture time');
    expect(() => capturedAtMs('https://web.archive.org/web/20250228250000id_/x')).toThrow('bad capture time');
    expect(() => parseFomcCalendar(fomc([[2025, [meeting('Dec/Jan', '31-1', null)]]]))).toThrow(/bad fomc date/);
    expect(() => parseFomcCalendar(fomc([[2025, [meeting('Jan/Mar', '31-1', null)]]]))).toThrow(/bad fomc date/);
  });

  it('refuses Fed page variants that would move or drop a meeting', () => {
    // A heading written with a non-breaking space is still a heading.
    const nbsp = fomc([[2025, [meeting('January', '28-29', null)]], [2026, [meeting('January', '27-28', null)]]]).replace('2026 FOMC Meetings', '2026&nbsp;FOMC Meetings');
    expect(parseFomcCalendar(nbsp).map((r) => r.date)).toEqual(['2025-01-29', '2026-01-28']);
    expect(() => parseFomcCalendar(fomc([[2025, [meeting('January', '28-29', null)]], [2026, []]]))).toThrow('fomc meetings of 2026: none');
    // "Statement:" with only a PDF, then a press release link under its own label, is not a statement link.
    const pdfOnly = meeting('March', '31 (notation vote)', '20200331', { label: 'Press Release' }).replace('<a href="/newsevents', '<strong>Statement:</strong> <a href="/x.pdf">PDF</a> Press Release: <a href="/newsevents');
    expect(parseFomcCalendar(fomc([[2020, [pdfOnly]]])).map((r) => [r.statementDate, r.releaseDate])).toEqual([[null, '2020-03-31']]);
  });
});

describe('BLS page variants', () => {
  it('refuses a schedule row with another number of cells and an archive link in other quotes', () => {
    const four = '<table><tr><td>January 2025</td><td>Feb. 12, 2025</td><td>08:30 AM</td><td>Revised</td></tr></table>';
    expect(() => parseBlsSchedule(four)).toThrow('bad schedule row: January 2025 | Feb. 12, 2025 | 08:30 AM | Revised');
    const single = "<a href='/news.release/archives/cpi_02122025.htm'>January 2025 CPI</a>" + arch('cpi', [['03122025', 'February 2025 CPI']]);
    expect(parseBlsArchive(single, 'cpi')).toEqual([{ ref: '2025-01', date: '2025-02-12' }, { ref: '2025-02', date: '2025-03-12' }]);
    expect(() => parseBlsArchive('<a href=/news.release/archives/cpi_02122025.htm>January 2025 CPI</a>', 'cpi')).toThrow('archive links: 1 found, 0 read');
  });

  it('reads a schedule whose first cell is a row header and refuses conflicting rows', () => {
    const th = '<table><tr><th scope="row">January 2025</th><td>Feb. 12, 2025</td><td>08:30 AM</td></tr></table>';
    expect(parseBlsSchedule(th)).toEqual([{ ref: '2025-01', date: '2025-02-12', time: '08:30' }]);
    const same = sched([['July 2025', 'Aug. 12, 2025', '08:30 AM'], ['July 2025', 'Aug. 12, 2025', '08:30 AM']]);
    expect(parseBlsSchedule(same)).toHaveLength(1);
    expect(() => parseBlsSchedule(sched([['July 2025', 'Aug. 12, 2025', '08:30 AM'], ['July 2025', 'Aug. 12, 2025', '10:00 AM']]))).toThrow('two entries for 2025-07');
    expect(() => parseBlsSchedule(sched([['July 2025', 'Aug. 12, 2025', '08:30 AM'], ['July 2025', 'Aug. 13, 2025', '08:30 AM']]))).toThrow('two entries for 2025-07');
  });

  it('reads an archive link with markup inside it and refuses a link it cannot read', () => {
    const span = '<a href="/news.release/archives/cpi_02122025.htm"><span>January 2025 CPI</span></a>';
    expect(parseBlsArchive(span, 'cpi')).toEqual([{ ref: '2025-01', date: '2025-02-12' }]);
    expect(() => parseBlsArchive('<a href="/news.release/archives/cpi_02122025.htm">January 2025 CPI', 'cpi')).toThrow('archive links: 1 found, 0 read');
    expect(() => parseBlsArchive(arch('cpi', [['13402025', 'January 2025 CPI']]), 'cpi')).toThrow('bad archive link: 2025-13-40');
  });
});

const cal = (id: string, ts: string, years: [number, string[]][]): LoadedSource => src(id, 'fomc_calendar', null, ts, fomc(years));
const STATEMENT = 'Federal Reserve issues FOMC statement';

const buildBlsCalendar = () => {
  const schedA = src('cpi-a', 'bls_schedule', 'CPI', '20241231173152', sched([
    ['December 2024', 'Jan. 15, 2025', '08:30 AM'],
    ['September 2025', 'Oct. 15, 2025', '08:30 AM'],
    ['October 2025', 'Nov. 13, 2025', '08:30 AM'],
  ]));
  const schedB = src('cpi-b', 'bls_schedule', 'CPI', '20251020220641', sched([
    ['September 2025', 'Oct. 24, 2025', '08:30 AM'],
    ['October 2025', 'Nov. 13, 2025', '08:30 AM'],
    ['November 2025', 'Dec. 10, 2025', '08:30 AM'],
  ]));
  const schedC = src('cpi-c', 'bls_schedule', 'CPI', '20251206065300', sched([
    ['September 2025', 'Oct. 24, 2025', '08:30 AM'],
    ['November 2025', 'Dec. 18, 2025', '08:30 AM'],
    ['December 2025', 'Jan. 13, 2026', '08:30 AM'],
  ]));
  const cpiArchive = src('cpi-arch', 'bls_archive', 'CPI', '20251220000000', arch('cpi', [
    ['12182025', 'November 2025 Consumer Price Index'],
    ['10242025', 'September 2025 Consumer Price Index'],
    ['01152025', 'December 2024 Consumer Price Index'],
    ['12112019', 'November 2019 Consumer Price Index'],
  ]));
  const nfpArchive = src('nfp-arch', 'bls_archive', 'NFP', '20251220000000', arch('empsit', [['01102025', 'December 2024 Employment Situation']]));
  return { schedA, schedB, schedC, result: buildCalendar([schedA, schedB, schedC, cpiArchive, nfpArchive]) };
};

describe('buildCalendar', () => {
  it('resolves BLS released, scheduled, moved and unreleased items', () => {
    const { schedA, schedB, schedC, result } = buildBlsCalendar();
    expect(result.errors).toEqual([]);
    const { calendar } = result;

    expect(calendar.events.map((e) => [e.kind, e.ref, e.date, e.status])).toEqual([
      ['NFP', '2024-12', '2025-01-10', 'released'],
      ['CPI', '2024-12', '2025-01-15', 'released'],
      ['CPI', '2025-09', '2025-10-24', 'released'],
      ['CPI', '2025-11', '2025-12-18', 'released'],
      ['CPI', '2025-12', '2026-01-13', 'scheduled'],
    ]);
    expect(calendar.events[0]).toEqual({
      kind: 'NFP', ref: '2024-12', date: '2025-01-10', time: '08:30', releaseAt: '2025-01-10T13:30:00.000Z',
      releaseAtMs: Date.UTC(2025, 0, 10, 13, 30), status: 'released', timeBasis: 'convention',
      firstListedAt: null, firstListedSource: null, priorDates: [], sep: null,
    });
    expect(calendar.events[2]).toMatchObject({
      timeBasis: 'bls_schedule', firstListedSource: schedB.id, firstListedAt: '2025-10-20T22:06:41.000Z',
      priorDates: ['2025-10-15'], releaseAtMs: Date.UTC(2025, 9, 24, 12, 30),
    });
    expect(calendar.events[3]).toMatchObject({ firstListedSource: schedC.id, priorDates: ['2025-12-10'] });
    expect(calendar.events[1]).toMatchObject({ firstListedSource: schedA.id, firstListedAt: '2024-12-31T17:31:52.000Z' });
    expect(calendar.cancelled).toEqual([
      { kind: 'CPI', ref: '2025-10', lastListedDate: '2025-11-13', firstListedAt: '2024-12-31T17:31:52.000Z', reason: 'not_released' },
    ]);
    expect(calendar.sources).toHaveLength(5);
    expect(calendar.sources[0]).toEqual({
      id: schedA.id, type: 'bls_schedule', series: 'CPI', url: schedA.url, capturedAt: '2024-12-31T17:31:52.000Z', sha256: 'h', bytes: schedA.bytes,
    });
    expect(Object.keys(calendar)).toEqual(['schema', 'timezone', 'from', 'sources', 'events', 'unscheduled', 'cancelled', 'nonDecision']);
    expect([calendar.schema, calendar.timezone, calendar.from]).toEqual([1, 'America/New_York', '2020-01-01']);
  });

  it('keeps a BLS release open until the archive list is a week past its time', () => {
    const schedule = (ts: string) => src('s', 'bls_schedule', 'CPI', ts, sched([
      ['December 2024', 'Jan. 15, 2025', '08:30 AM'],
      ['January 2025', 'Feb. 12, 2025', '08:30 AM'],
    ]));
    const archive = (ts: string) => src('a', 'bls_archive', 'CPI', ts, arch('cpi', [['01152025', 'December 2024 Consumer Price Index']]));
    const statusOfJanuary = (archiveTs: string): unknown => {
      const { calendar, errors } = buildCalendar([schedule('20250101000000'), archive(archiveTs)]);
      expect(errors).toEqual([]);
      const event = calendar.events.find((e) => e.ref === '2025-01');
      return event ? event.status : calendar.cancelled.map((c) => [c.ref, c.reason]);
    };
    // Captured hours before the release (still 11 February in New York), then on the day, then six days later.
    expect(statusOfJanuary('20250212030000')).toBe('scheduled');
    expect(statusOfJanuary('20250212200000')).toBe('scheduled');
    // The release time is 13:30:00 UTC on 12 February, so the week ends at 13:30:00 UTC on 19 February.
    expect(statusOfJanuary('20250219132959')).toBe('scheduled');
    expect(statusOfJanuary('20250219133000')).toEqual([['2025-01', 'not_released']]);
  });

  it('resolves FOMC statements, their times and the other lists', () => {
    const capX = cal('fomc-x', '20191215231307', [
      [2020, [meeting('January', '28-29', null), meeting('March', '17-18*', null)]],
      [2019, [meeting('December', '10-11*', '20191211')]],
    ]);
    const capY = cal('fomc-y', '20251212042603', [
      [2020, [
        meeting('January', '28-29', '20200129'),
        meeting('March', '3 (unscheduled)', '20200303'),
        meeting('March', '17-18* (cancelled)', null),
        meeting('March', '19 (notation vote)', null),
        meeting('March', '31 (notation vote)', '20200331', { label: 'Press Release' }),
      ]],
      [2026, [meeting('January', '27-28', null)]],
      [2027, [meeting('October', '26-27', null), meeting('December', '7-8*', null)]],
    ]);
    const capZ = cal('fomc-z', '20261129003402', [
      [2026, [meeting('January', '27-28', '20260128')]],
      [2027, [meeting('October', '26-27', null, { note: 'Monetary Policy Strategy Meeting' }), meeting('November', '16-17', null)]],
    ]);
    const pages = [
      rel('r-1', '2020-01-29', release('2:00 p.m.', 'EST', STATEMENT)),
      rel('r-2', '2020-03-03', release('10:00 a.m.', 'EST', STATEMENT)),
      rel('r-3', '2020-03-31', release('8:30 a.m.', 'EDT', 'Federal Reserve announces a facility')),
      rel('r-4', '2026-01-28', release('2:00 p.m.', 'EST', STATEMENT)),
    ];
    const { calendar, errors } = buildCalendar([capX, capY, capZ, ...pages]);
    expect(errors).toEqual([]);
    expect(calendar.events.map((e) => [e.ref, e.time, e.status, e.timeBasis, e.sep, e.firstListedSource])).toEqual([
      ['2020-01-29', '14:00', 'released', 'fed_release_page', false, 'fomc-x'],
      ['2026-01-28', '14:00', 'released', 'fed_release_page', false, 'fomc-y'],
      ['2027-11-17', '14:00', 'scheduled', 'convention', false, 'fomc-z'],
    ]);
    expect(calendar.events[0]).toMatchObject({ kind: 'FOMC', date: '2020-01-29', releaseAt: '2020-01-29T19:00:00.000Z', priorDates: [] });
    expect(calendar.cancelled).toEqual([
      { kind: 'FOMC', ref: '2020-03-18', lastListedDate: '2020-03-18', firstListedAt: '2019-12-15T23:13:07.000Z', reason: 'cancelled' },
      { kind: 'FOMC', ref: '2027-12-08', lastListedDate: '2027-12-08', firstListedAt: '2025-12-12T04:26:03.000Z', reason: 'withdrawn' },
    ]);
    // Listed as an ordinary meeting in the 2025 copy, labelled in the 2026 copy.
    expect(calendar.nonDecision).toEqual([
      { kind: 'FOMC', date: '2027-10-27', label: 'Monetary Policy Strategy Meeting', firstListedAt: '2025-12-12T04:26:03.000Z', labelFirstSeenAt: '2026-11-29T00:34:02.000Z' },
    ]);
    expect(calendar.unscheduled).toEqual([
      {
        kind: 'FOMC', date: '2020-03-03', tag: 'unscheduled', statementDate: '2020-03-03', releaseDate: '2020-03-03',
        title: STATEMENT, time: '10:00', releaseAt: '2020-03-03T15:00:00.000Z', releaseAtMs: Date.UTC(2020, 2, 3, 15, 0),
      },
      { kind: 'FOMC', date: '2020-03-19', tag: 'notation vote', statementDate: null, releaseDate: null, title: null, time: null, releaseAt: null, releaseAtMs: null },
      {
        kind: 'FOMC', date: '2020-03-31', tag: 'notation vote', statementDate: null, releaseDate: '2020-03-31',
        title: 'Federal Reserve announces a facility', time: '08:30', releaseAt: '2020-03-31T12:30:00.000Z', releaseAtMs: Date.UTC(2020, 2, 31, 12, 30),
      },
    ]);
  });

  it('takes the statement time from the release page, also when it is not 14:00', () => {
    const { calendar, errors } = buildCalendar([
      cal('c', '20250201000000', [[2025, [meeting('January', '28-29', '20250129')]]]),
      rel('r', '2025-01-29', release('2:30 p.m.', 'EST', STATEMENT)),
    ]);
    expect(errors).toEqual([]);
    expect(calendar.events[0]).toMatchObject({ time: '14:30', releaseAt: '2025-01-29T19:30:00.000Z', timeBasis: 'fed_release_page' });
  });

  it('keeps a release confirmed when a newer copy lost the statement link', () => {
    const { calendar, errors } = buildCalendar([
      cal('old', '20250201000000', [[2025, [meeting('January', '28-29', '20250129')]]]),
      cal('new', '20250301000000', [[2025, [meeting('January', '28-29', null)]]]),
      rel('r', '2025-01-29', release('2:00 p.m.', 'EST', STATEMENT)),
    ]);
    expect(errors).toEqual([]);
    expect(calendar.events.map((e) => [e.ref, e.status, e.firstListedSource])).toEqual([['2025-01-29', 'released', 'old']]);
  });

  it('keeps a statement that a newer copy no longer lists at all, or relabels', () => {
    const page = rel('r', '2025-01-29', release('2:00 p.m.', 'EST', STATEMENT));
    const dropped = buildCalendar([
      cal('feb', '20250201000000', [[2025, [meeting('January', '28-29', '20250129'), meeting('March', '18-19*', null)]]]),
      cal('apr', '20250401000000', [[2025, [meeting('March', '18-19*', null)]]]),
      page,
    ]);
    expect(dropped.errors).toEqual([]);
    expect(dropped.calendar.events.map((e) => [e.ref, e.status])).toEqual([['2025-01-29', 'released'], ['2025-03-19', 'scheduled']]);
    expect(dropped.calendar.cancelled).toEqual([]);
    const relabelled = buildCalendar([
      cal('feb', '20250201000000', [[2025, [meeting('January', '28-29', '20250129')]]]),
      cal('apr', '20250401000000', [[2025, [meeting('January', '28-29', null, { note: 'Monetary Policy Strategy Meeting' })]]]),
      page,
    ]);
    expect(relabelled.errors).toEqual([]);
    expect([relabelled.calendar.events.map((e) => e.status), relabelled.calendar.nonDecision]).toEqual([['released'], []]);
  });

  it('dates a strategy meeting and a cancellation from the first copy that showed them', () => {
    const strategy = (ts: string, id: string) => cal(id, ts, [[2027, [meeting('October', '26-27', null, { note: 'Monetary Policy Strategy Meeting' })]]]);
    const twice = buildCalendar([strategy('20261101000000', 'first'), strategy('20261201000000', 'second')]);
    expect(twice.calendar.nonDecision).toEqual([
      { kind: 'FOMC', date: '2027-10-27', label: 'Monetary Policy Strategy Meeting', firstListedAt: '2026-11-01T00:00:00.000Z', labelFirstSeenAt: '2026-11-01T00:00:00.000Z' },
    ]);
    // A date only ever seen as cancelled was never seen as planned.
    const onlyCancelled = buildCalendar([cal('c', '20250101000000', [[2025, [meeting('March', '18-19 (cancelled)', null)]]])]);
    expect(onlyCancelled.calendar.cancelled).toEqual([{ kind: 'FOMC', ref: '2025-03-19', lastListedDate: '2025-03-19', firstListedAt: null, reason: 'cancelled' }]);
    // Cancelled in one copy and dropped by the next is still a cancellation.
    const thenDropped = buildCalendar([
      cal('a', '20250101000000', [[2025, [meeting('March', '18-19', null), meeting('June', '17-18', null)]]]),
      cal('b', '20250201000000', [[2025, [meeting('March', '18-19 (cancelled)', null), meeting('June', '17-18', null)]]]),
      cal('c', '20250301000000', [[2025, [meeting('June', '17-18', null)]]]),
    ]);
    expect(thenDropped.calendar.cancelled).toEqual([{ kind: 'FOMC', ref: '2025-03-19', lastListedDate: '2025-03-19', firstListedAt: '2025-01-01T00:00:00.000Z', reason: 'cancelled' }]);
  });

  it('reads an unscheduled statement time from the labelled statement page, not from another link', () => {
    const row = meeting('January', '29 (unscheduled)', '20250129').replace('<strong>Statement:', '<a href="/newsevents/pressreleases/monetary20250128a.htm">Background</a> <strong>Statement:');
    const sources = [
      cal('c', '20250201000000', [[2025, [row]]]),
      rel('r28', '2025-01-28', release('9:00 a.m.', 'EST', STATEMENT)),
      rel('r29', '2025-01-29', release('4:00 p.m.', 'EST', STATEMENT)),
    ];
    const { calendar, errors } = buildCalendar(sources);
    expect(calendar.unscheduled).toEqual([{
      kind: 'FOMC', date: '2025-01-29', tag: 'unscheduled', statementDate: '2025-01-29', releaseDate: '2025-01-28',
      title: STATEMENT, time: '16:00', releaseAt: '2025-01-29T21:00:00.000Z', releaseAtMs: Date.UTC(2025, 0, 29, 21, 0),
    }]);
    expect(errors).toEqual(['r28: no calendar row takes its time from it']);
  });

  it('takes a time only from the release page the calendar row links to', () => {
    const row = meeting('March', '19 (notation vote)', '20200319', { label: 'Press Release' }).replace('monetary20200319a.htm', 'monetary20200319b.htm');
    const build = (letter: string) => buildCalendar([
      cal('c', '20200401000000', [[2020, [row]]]),
      rel('r', '2020-03-19', release('9:00 a.m.', 'EDT', 'Federal Reserve Board announces a rule'), letter),
    ]);
    const other = build('a');
    expect(other.errors).toEqual(['c: no release page pinned for 2020-03-19', 'r: no calendar row takes its time from it']);
    expect(other.calendar.unscheduled.map((u) => u.releaseAt)).toEqual([null]);
    const linked = build('b');
    expect(linked.errors).toEqual([]);
    expect(linked.calendar.unscheduled.map((u) => u.releaseAt)).toEqual(['2020-03-19T13:00:00.000Z']);
  });

  it('checks the schedule times of a release that was never published too', () => {
    const { calendar, errors } = buildCalendar([
      src('s1', 'bls_schedule', 'CPI', '20250101000000', sched([['October 2025', 'Nov. 13, 2025', '09:30 AM']])),
      src('s2', 'bls_schedule', 'CPI', '20251021000000', sched([['October 2025', 'Nov. 13, 2025', '08:30 AM']])),
      src('a', 'bls_archive', 'CPI', '20251120140000', arch('cpi', [['10242025', 'September 2025 Consumer Price Index']])),
    ]);
    expect(calendar.cancelled.map((c) => [c.ref, c.reason])).toEqual([['2025-10', 'not_released']]);
    expect(errors).toEqual(['CPI: two times for 2025-10 on 2025-11-13']);
  });

  it('refuses a meeting listed as planned again after a copy cancelled it', () => {
    const { errors } = buildCalendar([
      cal('a', '20250101000000', [[2027, [meeting('December', '7-8', null)]]]),
      cal('b', '20250201000000', [[2027, [meeting('December', '7-8 (cancelled)', null)]]]),
      cal('c', '20250301000000', [[2027, [meeting('December', '7-8', null)]]]),
    ]);
    expect(errors).toEqual(['c: 2027-12-08 is listed as planned after a copy listed it as cancelled']);
  });

  it('reports a schedule time the clock change skips instead of throwing', () => {
    const build = () => buildCalendar([
      src('s', 'bls_schedule', 'CPI', '20250101000000', sched([['February 2025', 'Mar. 9, 2025', '02:30 AM']])),
      src('a', 'bls_archive', 'CPI', '20250401000000', arch('cpi', [['02122025', 'January 2025 Consumer Price Index']])),
    ]);
    expect(build).not.toThrow();
    expect(build().errors).toContain('s: no such New York time: 2025-03-09 02:30');
  });

  it('reports a release page time the clock change skips instead of throwing', () => {
    const page = rel('r', '2025-03-09', release('2:30 a.m.', 'EST', STATEMENT));
    const unscheduled = () => buildCalendar([cal('c', '20250401000000', [[2025, [meeting('March', '9 (unscheduled)', '20250309')]]]), page]);
    expect(unscheduled).not.toThrow();
    expect(unscheduled().errors).toEqual(['r: no such New York time: 2025-03-09 02:30']);
    expect(unscheduled().calendar.unscheduled.map((u) => [u.time, u.releaseAt, u.releaseAtMs])).toEqual([['02:30', null, null]]);
    const held = () => buildCalendar([cal('c', '20250401000000', [[2025, [meeting('March', '8-9', '20250309')]]]), page]);
    expect(held).not.toThrow();
    expect(held().errors).toEqual(['r: no such New York time: 2025-03-09 02:30']);
    expect(held().calendar.events.map((e) => [e.time, e.timeBasis])).toEqual([['14:00', 'convention']]);
  });

  it('refuses contradictions between copies', () => {
    const errorsOf = (...sources: LoadedSource[]): string[] => buildCalendar(sources).errors;
    // The same release date at two times in two schedule copies.
    expect(errorsOf(
      src('s1', 'bls_schedule', 'CPI', '20250101000000', sched([['January 2025', 'Feb. 12, 2025', '08:30 AM']])),
      src('s2', 'bls_schedule', 'CPI', '20250214000000', sched([['January 2025', 'Feb. 12, 2025', '10:00 AM']])),
      src('a', 'bls_archive', 'CPI', '20250301000000', arch('cpi', [['02122025', 'January 2025 Consumer Price Index']]))
    )).toEqual(['CPI: two times for 2025-01 on 2025-02-12']);
    // An older copy that lists a date twice.
    expect(errorsOf(
      cal('old', '20250101000000', [[2025, [meeting('January', '28-29 (cancelled)', null), meeting('January', '28-29', null)]]]),
      cal('new', '20250201000000', [[2025, [meeting('January', '28-29', null)]]])
    )).toEqual(['old: two rows for 2025-01-29', 'new: 2025-01-29 is listed as planned after a copy listed it as cancelled']);
    // Cancelled in one copy, a statement in another.
    expect(errorsOf(
      cal('old', '20250101000000', [[2025, [meeting('January', '28-29 (cancelled)', null)]]]),
      cal('new', '20250201000000', [[2025, [meeting('January', '28-29', '20250129')]]]),
      rel('r', '2025-01-29', release('2:00 p.m.', 'EST', STATEMENT))
    )).toEqual(['new: 2025-01-29 is listed both as cancelled and with a statement']);
  });

  it('collects data and parser errors without throwing', () => {
    const errorsOf = (...sources: LoadedSource[]): string[] => buildCalendar(sources).errors;
    expect(errorsOf(src('s-empty', 'bls_schedule', 'CPI', '20250101000000', sched([])))).toContain('s-empty: no rows');
    expect(errorsOf(src('s-only', 'bls_schedule', 'CPI', '20250101000000', sched([['July 2025', 'Aug. 12, 2025', '08:30 AM']])))).toEqual(['CPI: no archive source']);
    const twoDates = sched([['July 2025', 'Aug. 12, 2025', '08:30 AM'], ['July 2025', 'Aug. 13, 2025', '08:30 AM']]);
    expect(errorsOf(src('s-two', 'bls_schedule', 'CPI', '20250102000000', twoDates))).toContain('s-two: two entries for 2025-07');
    const twoTimes = sched([['July 2025', 'Aug. 12, 2025', '08:30 AM'], ['July 2025', 'Aug. 12, 2025', '10:00 AM']]);
    expect(errorsOf(src('s-time', 'bls_schedule', 'CPI', '20250102000000', twoTimes))).toContain('s-time: two entries for 2025-07');
    const dupArch = arch('empsit', [['08012025', 'July 2025 Employment Situation'], ['08022025', 'July 2025 Employment Situation']]);
    expect(errorsOf(src('a-dup', 'bls_archive', 'NFP', '20250801000000', dupArch))).toContain('a-dup: two dates for 2025-07');
    expect(errorsOf(src('s-bad', 'bls_schedule', 'CPI', '20250103000000', sched([['July 2025', 'sometime', '08:30 AM']])))[0]).toMatch(/^s-bad: bad schedule row/);

    const jan = (statement: string | null) => cal('f', '20250201000000', [[2025, [meeting('January', '28-29', statement)]]]);
    expect(errorsOf(jan('20250130'), rel('r', '2025-01-30', release('2:00 p.m.', 'EST', STATEMENT)))).toContain(
      'f: statement 2025-01-30 does not match meeting 2025-01-29'
    );
    expect(errorsOf(jan('20250129'))).toEqual(['f: no release page pinned for 2025-01-29']);
    expect(errorsOf(jan('20250129'), rel('r', '2025-01-29', release('2:00 p.m.', 'EST', 'Something else')))).toEqual([
      'f: the release page of 2025-01-29 is not an FOMC statement',
    ]);
    expect(errorsOf(jan('20250129'), rel('r', '2025-01-29', release('2:00 p.m.', 'EDT', STATEMENT)))).toEqual([
      'r: the page says EDT, the date is in EST',
    ]);
    expect(errorsOf(jan('20250129'), rel('r', '2025-01-29', release('2:00 p.m.', 'EST', STATEMENT)), rel('r2', '2025-03-19', release('2:00 p.m.', 'EDT', STATEMENT)))).toEqual([
      'r2: no calendar row takes its time from it',
    ]);
    expect(errorsOf(jan(null), rel('r', '2025-01-29', '<p>nothing</p>'))).toContain('r: no release time or title');
    const twice = cal('f2', '20250201000000', [[2025, [meeting('January', '28-29', null), meeting('January', '28-29', null)]]]);
    expect(errorsOf(twice)).toEqual(['f2: two rows for 2025-01-29']);
    expect(buildCalendar([twice]).calendar.events).toHaveLength(1);
    const unscheduledNoPage = cal('f3', '20250201000000', [[2025, [meeting('March', '3 (unscheduled)', '20250303')]]]);
    expect(errorsOf(unscheduledNoPage)).toEqual(['f3: no release page pinned for 2025-03-03']);
  });

  it('orders ties by kind and serializes deterministically', () => {
    const sources = [
      src('cpi-s', 'bls_schedule', 'CPI', '20250101000000', sched([['January 2025', 'Jan. 29, 2025', '02:00 PM']])),
      src('cpi-a', 'bls_archive', 'CPI', '20250201000000', arch('cpi', [['01292025', 'January 2025 Consumer Price Index']])),
      cal('fomc-s', '20250201000000', [[2025, [meeting('January', '28-29', '20250129')]]]),
      rel('r', '2025-01-29', release('2:00 p.m.', 'EST', STATEMENT)),
    ];
    const build1 = buildCalendar(sources);
    expect(build1.errors).toEqual([]);
    expect(build1.calendar.events.map((e) => [e.kind, e.releaseAt])).toEqual([
      ['CPI', '2025-01-29T19:00:00.000Z'],
      ['FOMC', '2025-01-29T19:00:00.000Z'],
    ]);
    const text1 = serialize(build1.calendar);
    expect(text1.endsWith('\n')).toBe(true);
    expect(JSON.parse(text1)).toEqual(build1.calendar);
    expect(text1).toBe(serialize(buildCalendar(sources).calendar));
  });
});

describe('summarize', () => {
  it('formats per-year counts and the sizes of the other lists', () => {
    expect(summarize(buildBlsCalendar().result.calendar)).toBe(
      '2025 CPI 3 NFP 1 FOMC 0\n2026 CPI 1 NFP 0 FOMC 0\ncancelled 1 unscheduled 0 nonDecision 0'
    );
  });
});

describe('parseArgs', () => {
  it('parses valid flags and throws usage errors for invalid invocations', () => {
    expect(parseArgs(['--cache', 'c'])).toEqual({ cache: 'c', out: 'scripts/research/macro-calendar.json', offline: false, check: false });
    expect(parseArgs(['--cache', 'c', '--out', 'o.json', '--offline', '--check'])).toEqual({ cache: 'c', out: 'o.json', offline: true, check: true });
    for (const bad of [[], ['--cache'], ['--cache', 'c', '--cache', 'd'], ['--cache', 'c', '--nope'], ['--cache', 'c', '--offline', '--offline']]) {
      expect(() => parseArgs(bad)).toThrow(/^usage:/);
    }
  });
});

describe('loadSources and main', () => {
  const dirs: string[] = [];
  const makeDir = () => {
    const d = mkdtempSync(join(tmpdir(), 'macro-cal-test-'));
    dirs.push(d);
    return d;
  };
  afterEach(() => {
    while (dirs.length > 0) rmSync(dirs.pop()!, { recursive: true, force: true });
  });

  const pages: Record<string, { type: SourceType; series: Series | null; date: string | null; html: string; gzip?: boolean }> = {
    'cpi-s': { type: 'bls_schedule', series: 'CPI', date: null, html: sched([['January 2099', 'Feb. 12, 2099', '08:30 AM']]), gzip: true },
    'cpi-a': { type: 'bls_archive', series: 'CPI', date: null, html: arch('cpi', [['02122025', 'January 2025 Consumer Price Index']]) },
    'fomc-c': { type: 'fomc_calendar', series: null, date: null, html: fomc([[2025, [meeting('January', '28-29', '20250129')]]]) },
    'fomc-r': { type: 'fomc_release', series: null, date: '2025-01-29', html: release('2:00 p.m.', 'EST', STATEMENT) },
  };
  const sha = (text: string): string => createHash('sha256').update(Buffer.from(text, 'utf8')).digest('hex');
  const defs: SourceDef[] = Object.entries(pages).map(([id, p], i) => ({
    id, type: p.type, series: p.series, date: p.date, sha256: sha(p.html),
    url: `https://web.archive.org/web/2025030100000${i}id_/https://example.test/${p.type === 'fomc_release' ? 'pressreleases/monetary20250129a.htm' : id}`,
  }));
  const bodyOf = (id: string): Buffer => (pages[id].gzip ? gzipSync(Buffer.from(pages[id].html, 'utf8')) : Buffer.from(pages[id].html, 'utf8'));
  const fetchPages = (override: Record<string, Response> = {}) =>
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      void init;
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      const def = defs.find((d) => d.url === url)!;
      return override[def.id] ?? new Response(new Uint8Array(bodyOf(def.id)), { status: 200 });
    });
  const asFetch = (f: ReturnType<typeof fetchPages>): typeof fetch => f as unknown as typeof fetch;

  it('fetches once, pins the bytes, and handles --check, --offline and failures', async () => {
    const dir = makeDir();
    const cache = join(dir, 'cache');
    const out = join(dir, 'out.json');
    const fetchSpy = fetchPages();
    const sleepSpy = vi.fn(async () => {});
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    try {
      expect(await main(['--cache', cache, '--out', out], asFetch(fetchSpy), sleepSpy, defs)).toBe(0);
      expect(fetchSpy.mock.calls.map((c) => c[0])).toEqual(defs.map((d) => d.url));
      // A redirect must fail the request: another capture must never stand in for the pinned one.
      expect(fetchSpy.mock.calls.every((c) => c[1]?.redirect === 'error')).toBe(true);
      expect(sleepSpy.mock.calls).toEqual(defs.map(() => [2000]));
      expect(readdirSync(cache).sort()).toEqual(defs.map((d) => `${d.id}.bin`).sort());
      expect(readFileSync(join(cache, 'cpi-s.bin'))).toEqual(bodyOf('cpi-s'));

      const firstOut = readFileSync(out);
      const parsed: MacroCalendar = JSON.parse(firstOut.toString('utf8'));
      expect(parsed.sources.map((s) => [s.id, s.sha256])).toEqual(defs.map((d) => [d.id, d.sha256]));
      expect(parsed.events.map((e) => [e.kind, e.date, e.status])).toEqual([
        ['FOMC', '2025-01-29', 'released'],
        ['CPI', '2025-02-12', 'released'],
        ['CPI', '2099-02-12', 'scheduled'],
      ]);

      fetchSpy.mockClear();
      expect(await main(['--cache', cache, '--out', out], asFetch(fetchSpy), sleepSpy, defs)).toBe(0);
      expect(fetchSpy).toHaveBeenCalledTimes(0);
      expect(readFileSync(out)).toEqual(firstOut);
      expect(await main(['--cache', cache, '--out', out, '--check'], asFetch(fetchSpy), sleepSpy, defs)).toBe(0);

      writeFileSync(out, Buffer.concat([firstOut, Buffer.from(' ')]));
      const modified = readFileSync(out);
      expect(await main(['--cache', cache, '--out', out, '--check'], asFetch(fetchSpy), sleepSpy, defs)).toBe(3);
      expect(readFileSync(out)).toEqual(modified);
      const missingOut = join(dir, 'missing.json');
      expect(await main(['--cache', cache, '--out', missingOut, '--check'], asFetch(fetchSpy), sleepSpy, defs)).toBe(3);
      expect(existsSync(missingOut)).toBe(false);

      const emptyCache = join(dir, 'empty-cache');
      mkdirSync(emptyCache);
      expect(await main(['--cache', emptyCache, '--out', missingOut, '--offline'], asFetch(fetchSpy), sleepSpy, defs)).toBe(1);
      expect(fetchSpy).toHaveBeenCalledTimes(0);
      expect(await main([], asFetch(fetchSpy), sleepSpy, defs)).toBe(64);
      expect(errSpy.mock.calls.flat().join('\n')).toContain('missing in cache: cpi-s');
    } finally {
      errSpy.mockRestore();
    }
  });

  it('refuses a body with another digest, a bad status and a redirect, and caches none of them', async () => {
    const dir = makeDir();
    const out = join(dir, 'out.json');
    const sleepSpy = vi.fn(async () => {});
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const cacheOf = (name: string): string[] => (existsSync(join(dir, name)) ? readdirSync(join(dir, name)) : []);
    try {
      const other = fetchPages({ 'cpi-a': new Response(arch('cpi', [['03122025', 'February 2025 Consumer Price Index']]), { status: 200 }) });
      expect(await main(['--cache', join(dir, 'c1'), '--out', out], asFetch(other), sleepSpy, defs)).toBe(1);
      expect(cacheOf('c1')).toEqual(['cpi-s.bin']);
      expect(errSpy.mock.calls.flat().join('\n')).toMatch(/sha256 mismatch for cpi-a: got [0-9a-f]{64}/);

      const forbidden = fetchPages({ 'cpi-s': new Response('forbidden', { status: 403 }) });
      expect(await main(['--cache', join(dir, 'c2'), '--out', out], asFetch(forbidden), sleepSpy, defs)).toBe(1);
      expect(cacheOf('c2')).toEqual([]);

      const redirected = vi.fn(async () => { throw new TypeError('fetch failed: redirect mode is set to error'); });
      expect(await main(['--cache', join(dir, 'c3'), '--out', out], redirected as unknown as typeof fetch, sleepSpy, defs)).toBe(1);
      expect(cacheOf('c3')).toEqual([]);

      // A cached file that was changed on disk is refused as well.
      const cache = join(dir, 'c4');
      expect(await main(['--cache', cache, '--out', out], asFetch(fetchPages()), sleepSpy, defs)).toBe(0);
      writeFileSync(join(cache, 'fomc-c.bin'), fomc([[2025, [meeting('January', '28-29', null)]]]));
      const outAfter = join(dir, 'after.json');
      expect(await main(['--cache', cache, '--out', outAfter, '--offline'], asFetch(fetchPages()), sleepSpy, defs)).toBe(1);
      expect(existsSync(outAfter)).toBe(false);

      // A build error writes no calendar. The page itself passed its digest, so it stays in the cache.
      const badDefs = defs.map((d) => (d.id === 'fomc-r' ? { ...d, sha256: sha('<p>nothing</p>') } : d));
      const noTime = fetchPages({ 'fomc-r': new Response('<p>nothing</p>', { status: 200 }) });
      const outBad = join(dir, 'bad.json');
      expect(await main(['--cache', join(dir, 'c5'), '--out', outBad], asFetch(noTime), sleepSpy, badDefs)).toBe(1);
      expect(existsSync(outBad)).toBe(false);
    } finally {
      errSpy.mockRestore();
    }
  });
});

describe('the committed calendar file', () => {
  const fileText = readFileSync(join(__dirname, 'macro-calendar.json'), 'utf8');
  const file: MacroCalendar = JSON.parse(fileText);
  const count = (year: string, kind: string): number => file.events.filter((e) => e.kind === kind && e.date.startsWith(year)).length;
  const find = (kind: string, ref: string): MacroEvent => file.events.find((e) => e.kind === kind && e.ref === ref)!;

  it('lists every pinned source with its digest and is sorted', () => {
    expect(file.schema).toBe(SCHEMA_VERSION);
    expect(file.sources.map((s) => [s.id, s.url, s.sha256])).toEqual(SOURCES.map((s) => [s.id, s.url, s.sha256]));
    expect(file.sources.every((s) => s.bytes > 10_000 && s.capturedAt === new Date(capturedAtMs(s.url)).toISOString())).toBe(true);
    const times = file.events.map((e) => e.releaseAtMs);
    expect([...times].sort((a, b) => a - b)).toEqual(times);
    expect(new Set(file.events.map((e) => e.kind + ' ' + e.ref)).size).toBe(file.events.length);
    expect([file.events.length, file.events[0].date, file.events[file.events.length - 1].date]).toEqual([252, '2020-01-10', '2027-12-10']);
    // A pin of the whole file. A rebuild that changes anything in it must change this line on purpose.
    expect(createHash('sha256').update(fileText).digest('hex')).toBe('b8e466d2c394d2675ab86648b6939dcf597bb86a6da140afceb1458710be00e2');
  });

  it('is what the builder makes of the pinned pages kept in the repository', async () => {
    const neverFetch = vi.fn(async () => { throw new Error('no network in this test'); });
    const loaded = await loadSources(join(__dirname, 'macro-calendar-pages'), { offline: true, fetchImpl: neverFetch as unknown as typeof fetch, sleep: async () => {} });
    expect(loaded).toHaveLength(SOURCES.length);
    const { calendar, errors } = buildCalendar(loaded);
    expect(errors).toEqual([]);
    expect(serialize(calendar)).toBe(fileText);
    expect(neverFetch).not.toHaveBeenCalled();
  });

  it('has twelve BLS releases and eight FOMC statements a year, with the known exceptions', () => {
    for (const year of ['2020', '2021', '2022', '2023', '2024', '2026', '2027']) expect([year, count(year, 'CPI'), count(year, 'NFP')]).toEqual([year, 12, 12]);
    // 2025: the October CPI and the stand-alone October jobs report were never released (federal shutdown).
    expect([count('2025', 'CPI'), count('2025', 'NFP')]).toEqual([11, 11]);
    for (const year of ['2021', '2022', '2023', '2024', '2025', '2026']) expect([year, count(year, 'FOMC')]).toEqual([year, 8]);
    // 2020: the March 17 to 18 meeting was cancelled. 2027: one of the eight meetings is a strategy meeting.
    expect([count('2020', 'FOMC'), count('2027', 'FOMC')]).toEqual([7, 7]);
    expect(file.cancelled.map((c) => [c.kind, c.ref, c.lastListedDate, c.reason])).toEqual([
      ['FOMC', '2020-03-18', '2020-03-18', 'cancelled'],
      ['NFP', '2025-10', '2025-11-07', 'not_released'],
      ['CPI', '2025-10', '2025-11-13', 'not_released'],
      ['FOMC', '2027-12-08', '2027-12-08', 'withdrawn'],
    ]);
    const tally: Record<string, number> = {};
    for (const e of file.events) tally[`${e.kind} ${e.status} ${e.timeBasis}`] = (tally[`${e.kind} ${e.status} ${e.timeBasis}`] ?? 0) + 1;
    expect(tally).toEqual({
      'CPI released bls_schedule': 81, 'CPI scheduled bls_schedule': 14, 'NFP released bls_schedule': 82, 'NFP scheduled bls_schedule': 13,
      'FOMC released fed_release_page': 54, 'FOMC scheduled convention': 8,
    });
  });

  it('holds these rows exactly (dates, UTC times across both clock changes, first listing)', () => {
    expect(find('CPI', '2019-12')).toEqual({
      kind: 'CPI', ref: '2019-12', date: '2020-01-14', time: '08:30', releaseAt: '2020-01-14T13:30:00.000Z', releaseAtMs: 1579008600000,
      status: 'released', timeBasis: 'bls_schedule', firstListedAt: '2019-12-16T02:35:59.000Z', firstListedSource: 'bls-cpi-schedule-20191216023559',
      priorDates: [], sep: null,
    });
    expect(find('CPI', '2024-03')).toMatchObject({
      date: '2024-04-10', releaseAt: '2024-04-10T12:30:00.000Z', releaseAtMs: 1712752200000, status: 'released',
      firstListedAt: '2024-01-04T23:18:20.000Z', firstListedSource: 'bls-cpi-schedule-20240104231820',
    });
    expect(find('NFP', '2021-12')).toMatchObject({ date: '2022-01-07', releaseAt: '2022-01-07T13:30:00.000Z', firstListedSource: 'bls-nfp-schedule-20211202191023' });
    expect(find('NFP', '2025-09')).toMatchObject({
      date: '2025-11-20', releaseAt: '2025-11-20T13:30:00.000Z', status: 'released', priorDates: ['2025-10-03'],
      firstListedAt: '2025-11-18T19:10:21.000Z', firstListedSource: 'bls-nfp-schedule-20251118191021',
    });
    expect(find('CPI', '2026-10')).toMatchObject({ date: '2026-11-10', releaseAt: '2026-11-10T13:30:00.000Z', status: 'scheduled' });
    expect(find('FOMC', '2020-01-29')).toEqual({
      kind: 'FOMC', ref: '2020-01-29', date: '2020-01-29', time: '14:00', releaseAt: '2020-01-29T19:00:00.000Z', releaseAtMs: 1580324400000,
      status: 'released', timeBasis: 'fed_release_page', firstListedAt: '2019-12-15T23:13:07.000Z', firstListedSource: 'fomc-calendar-20191215231307',
      priorDates: [], sep: false,
    });
    expect(find('FOMC', '2024-06-12')).toMatchObject({ releaseAt: '2024-06-12T18:00:00.000Z', sep: true, firstListedSource: 'fomc-calendar-20231214224617' });
    expect(find('FOMC', '2026-12-09')).toMatchObject({ releaseAt: '2026-12-09T19:00:00.000Z', status: 'scheduled', timeBasis: 'convention', sep: true });
    expect(find('FOMC', '2027-11-17')).toMatchObject({ status: 'scheduled', firstListedAt: '2026-11-29T00:34:02.000Z' });
    expect(file.events.some((e) => e.kind === 'FOMC' && e.date === '2027-10-27')).toBe(false);
  });

  it('keeps the moved releases and the unscheduled statements with their times', () => {
    const moved = file.events.filter((e) => e.priorDates.length > 0).map((e) => [e.kind, e.ref, e.date, e.priorDates]);
    expect(moved).toEqual([
      ['CPI', '2025-09', '2025-10-24', ['2025-10-15']],
      ['NFP', '2025-09', '2025-11-20', ['2025-10-03']],
      ['NFP', '2025-11', '2025-12-16', ['2025-12-05']],
      ['CPI', '2025-11', '2025-12-18', ['2025-12-10']],
      ['NFP', '2026-01', '2026-02-11', ['2026-02-06']],
    ]);
    expect(file.unscheduled.map((u) => [u.date, u.tag, u.statementDate, u.releaseAt])).toEqual([
      ['2020-03-03', 'unscheduled', '2020-03-03', '2020-03-03T15:00:00.000Z'],
      ['2020-03-15', 'unscheduled', '2020-03-15', '2020-03-15T21:00:00.000Z'],
      ['2020-03-19', 'notation vote', null, '2020-03-19T13:00:00.000Z'],
      ['2020-03-23', 'notation vote', '2020-03-23', '2020-03-23T12:00:00.000Z'],
      ['2020-03-31', 'notation vote', null, '2020-03-31T12:30:00.000Z'],
      ['2020-08-27', 'notation vote', null, '2020-08-27T13:10:00.000Z'],
      ['2025-08-22', 'notation vote', null, '2025-08-22T14:00:00.000Z'],
    ]);
    expect(file.unscheduled.filter((u) => u.statementDate !== null)).toEqual([
      {
        kind: 'FOMC', date: '2020-03-03', tag: 'unscheduled', statementDate: '2020-03-03', releaseDate: '2020-03-03',
        title: 'Federal Reserve issues FOMC statement', time: '10:00', releaseAt: '2020-03-03T15:00:00.000Z', releaseAtMs: 1583247600000,
      },
      {
        kind: 'FOMC', date: '2020-03-15', tag: 'unscheduled', statementDate: '2020-03-15', releaseDate: '2020-03-15',
        title: 'Federal Reserve issues FOMC statement', time: '17:00', releaseAt: '2020-03-15T21:00:00.000Z', releaseAtMs: 1584306000000,
      },
      {
        kind: 'FOMC', date: '2020-03-23', tag: 'notation vote', statementDate: '2020-03-23', releaseDate: '2020-03-23',
        title: 'Federal Reserve issues FOMC statement', time: '08:00', releaseAt: '2020-03-23T12:00:00.000Z', releaseAtMs: 1584964800000,
      },
    ]);
    expect(file.cancelled.map((c) => c.firstListedAt)).toEqual([
      '2019-12-15T23:13:07.000Z', '2024-12-31T17:31:55.000Z', '2024-12-31T17:31:52.000Z', '2025-12-12T04:26:03.000Z',
    ]);
    expect(file.nonDecision).toEqual([
      { kind: 'FOMC', date: '2027-10-27', label: 'Monetary Policy Strategy Meeting', firstListedAt: '2025-12-12T04:26:03.000Z', labelFirstSeenAt: '2026-11-29T00:34:02.000Z' },
    ]);
  });

  it('names a first listing page that lists that very date', async () => {
    const loaded = await loadSources(join(__dirname, 'macro-calendar-pages'), { offline: true, fetchImpl: fetch, sleep: async () => {} });
    const listed = new Map<string, Set<string>>();
    for (const s of loaded) {
      if (s.type === 'bls_schedule') listed.set(s.id, new Set(parseBlsSchedule(s.text).map((r) => `${r.ref} ${r.date}`)));
      if (s.type === 'fomc_calendar') listed.set(s.id, new Set(parseFomcCalendar(s.text).filter((r) => r.tag === 'scheduled').map((r) => `${r.date} ${r.date}`)));
    }
    const unsupported = file.events.filter((e) => !listed.get(e.firstListedSource!)?.has(`${e.ref} ${e.date}`));
    expect(unsupported.map((e) => [e.kind, e.ref, e.date, e.firstListedSource])).toEqual([]);
  });

  it('ties every first listing to a pinned schedule or calendar copy captured before the release', () => {
    /** The nth Sunday of a month, as UTC midnight. United States summer time runs from the 2nd of March to the 1st of November. */
    const sunday = (year: number, month: number, nth: number): number =>
      Date.UTC(year, month - 1, 1 + ((7 - new Date(Date.UTC(year, month - 1, 1)).getUTCDay()) % 7) + 7 * (nth - 1));
    const byId = new Map(file.sources.map((s) => [s.id, s]));
    for (const e of file.events) {
      const source = byId.get(e.firstListedSource ?? '');
      expect([e.kind, e.ref, source?.type, source?.series]).toEqual(
        e.kind === 'FOMC' ? [e.kind, e.ref, 'fomc_calendar', null] : [e.kind, e.ref, 'bls_schedule', e.kind]
      );
      expect([e.ref, e.firstListedAt]).toEqual([e.ref, source!.capturedAt]);
      expect([e.ref, Date.parse(e.firstListedAt!) < e.releaseAtMs]).toEqual([e.ref, true]);
      expect([e.ref, e.releaseAt]).toEqual([e.ref, new Date(e.releaseAtMs).toISOString()]);
      // 08:30 or 14:00 in New York is one UTC time, set by the clock in force that day. No release falls on a Sunday.
      const year = Number(e.date.slice(0, 4));
      const day = Date.parse(`${e.date}T00:00:00Z`);
      const summer = day >= sunday(year, 3, 2) && day < sunday(year, 11, 1);
      const utc = e.kind === 'FOMC' ? (summer ? '18:00' : '19:00') : summer ? '12:30' : '13:30';
      expect([e.ref, e.releaseAt.slice(0, 16)]).toEqual([e.ref, `${e.date}T${utc}`]);
    }
  });
});
