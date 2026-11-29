// @vitest-environment node
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { gzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  FROM_DATE,
  SCHEMA_VERSION,
  SOURCES,
  buildCalendar,
  capturedAtMs,
  decodeBody,
  main,
  nyToUtcMs,
  parseArgs,
  parseBlsArchive,
  parseBlsSchedule,
  parseFomcCalendar,
  serialize,
  summarize,
  type LoadedSource,
  type MacroCalendar,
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

const meeting = (month: string, dateText: string, statement: string | null) =>
  `<div class="row fomc-meeting"><div class="fomc-meeting__month col-xs-5"><strong>${month}</strong></div>\n<div class="fomc-meeting__date col-xs-4">${dateText}</div><div>` +
  (statement
    ? `<a href="/monetarypolicy/files/monetary${statement}a1.pdf">PDF</a> | <a href="/newsevents/pressreleases/monetary${statement}a.htm">HTML</a>`
    : '') +
  '</div></div>';

const fomc = (years: [number, string[]][]) =>
  years
    .map(
      ([y, ms]) =>
        `<div class="panel panel-default"><div class="panel-heading"><h4><a id="${y}9">${y} FOMC Meetings</a></h4></div>${ms.join('\n')}</div>`
    )
    .join('\n');

const src = (id: string, type: SourceType, series: Series | null, ts: string, text: string): LoadedSource => ({
  id,
  type,
  series,
  url: `https://web.archive.org/web/${ts}id_/https://example.test/x`,
  capturedAtMs: capturedAtMs(`https://web.archive.org/web/${ts}id_/https://example.test/x`),
  text,
  sha256: 'h',
  bytes: text.length,
});

describe('SOURCES', () => {
  it('contains 37 pinned unique sources with expected first, last, counts and nfp archive url', () => {
    expect(SOURCES).toHaveLength(37);
    expect(new Set(SOURCES.map((s) => s.id)).size).toBe(37);
    expect(SOURCES[0]).toEqual({
      id: 'bls-cpi-schedule-20191216023559',
      type: 'bls_schedule',
      series: 'CPI',
      url: 'https://web.archive.org/web/20191216023559id_/https://www.bls.gov/schedule/news_release/cpi.htm',
    });
    expect(SOURCES[SOURCES.length - 1]).toEqual({
      id: 'fomc-calendar-20261129003402',
      type: 'fomc_calendar',
      series: null,
      url: 'https://web.archive.org/web/20261129003402id_/https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
    });
    const counts = { bls_schedule: 0, bls_archive: 0, fomc_calendar: 0 };
    for (const s of SOURCES) counts[s.type] += 1;
    expect(counts).toEqual({ bls_schedule: 27, bls_archive: 2, fomc_calendar: 8 });
    const nfpArchive = SOURCES.find((s) => s.id === 'bls-nfp-archive-20261114175948');
    expect(nfpArchive?.url).toBe(
      'https://web.archive.org/web/20261114175948id_/https://www.bls.gov/bls/news-release/empsit.htm'
    );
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
  it('parses FOMC sections, tags, sep flags, month wrap rules and isolated statement links', () => {
    const html = fomc([
      [
        2020,
        [
          meeting('January', '28-29', '20200129'),
          meeting('March', '3 (unscheduled)', '20200303'),
          meeting('March ', '17-18* (cancelled)', null),
          meeting('March', '23 (notation vote)', '20200323'),
          meeting('June', '9-10*', '20200610'),
        ],
      ],
      [
        2024,
        [
          meeting('Jan/Feb', '30-31', '20240131'),
          meeting('Apr/May', '30-1', '20240501'),
          meeting('April/May', '30-1', null),
          meeting('Oct/Nov', '31-1*', null),
        ],
      ],
    ]);

    expect(parseFomcCalendar(html)).toEqual([
      { year: 2020, date: '2020-01-29', tag: 'scheduled', sep: false, statementDate: '2020-01-29' },
      { year: 2020, date: '2020-03-03', tag: 'unscheduled', sep: false, statementDate: '2020-03-03' },
      { year: 2020, date: '2020-03-18', tag: 'cancelled', sep: true, statementDate: null },
      { year: 2020, date: '2020-03-23', tag: 'notation vote', sep: false, statementDate: '2020-03-23' },
      { year: 2020, date: '2020-06-10', tag: 'scheduled', sep: true, statementDate: '2020-06-10' },
      { year: 2024, date: '2024-01-31', tag: 'scheduled', sep: false, statementDate: '2024-01-31' },
      { year: 2024, date: '2024-05-01', tag: 'scheduled', sep: false, statementDate: '2024-05-01' },
      { year: 2024, date: '2024-05-01', tag: 'scheduled', sep: false, statementDate: null },
      { year: 2024, date: '2024-11-01', tag: 'scheduled', sep: true, statementDate: null },
    ]);

    expect(() => parseFomcCalendar(fomc([[2025, [meeting('June', 'TBD', null)]]]))).toThrow();

    const isolated = fomc([[2025, [meeting('January', '28-29', null), meeting('March', '18-19*', '20250319')]]]);
    expect(parseFomcCalendar(isolated)).toEqual([
      { year: 2025, date: '2025-01-29', tag: 'scheduled', sep: false, statementDate: null },
      { year: 2025, date: '2025-03-19', tag: 'scheduled', sep: true, statementDate: '20250319'.replace(/(\d{4})(\d{2})(\d{2})/, '$1-$2-$3') },
    ]);
  });
});

const buildTest8Calendar = () => {
  const schedA = src(
    'cpi-a',
    'bls_schedule',
    'CPI',
    '20241231173152',
    sched([
      ['December 2024', 'Jan. 15, 2025', '08:30 AM'],
      ['September 2025', 'Oct. 15, 2025', '08:30 AM'],
      ['October 2025', 'Nov. 13, 2025', '08:30 AM'],
    ])
  );
  const schedB = src(
    'cpi-b',
    'bls_schedule',
    'CPI',
    '20251020220641',
    sched([
      ['September 2025', 'Oct. 24, 2025', '08:30 AM'],
      ['October 2025', 'Nov. 13, 2025', '08:30 AM'],
      ['November 2025', 'Dec. 10, 2025', '08:30 AM'],
    ])
  );
  const schedC = src(
    'cpi-c',
    'bls_schedule',
    'CPI',
    '20251206065300',
    sched([
      ['September 2025', 'Oct. 24, 2025', '08:30 AM'],
      ['November 2025', 'Dec. 18, 2025', '08:30 AM'],
      ['December 2025', 'Jan. 13, 2026', '08:30 AM'],
    ])
  );
  const cpiArchive = src(
    'cpi-arch',
    'bls_archive',
    'CPI',
    '20251220000000',
    arch('cpi', [
      ['12182025', 'November 2025 Consumer Price Index'],
      ['10242025', 'September 2025 Consumer Price Index'],
      ['01152025', 'December 2024 Consumer Price Index'],
      ['12112019', 'November 2019 Consumer Price Index'],
    ])
  );
  const nfpArchive = src(
    'nfp-arch',
    'bls_archive',
    'NFP',
    '20251220000000',
    arch('empsit', [['01102025', 'December 2024 Employment Situation']])
  );
  return {
    schedA,
    schedB,
    schedC,
    result: buildCalendar([schedA, schedB, schedC, cpiArchive, nfpArchive]),
  };
};

describe('buildCalendar', () => {
  it('resolves BLS released, scheduled, rescheduled and cancelled events', () => {
    const { schedA, schedB, schedC, result } = buildTest8Calendar();
    expect(result.errors).toEqual([]);
    const { calendar } = result;

    expect(calendar.events.map((e) => [e.kind, e.ref, e.date, e.status])).toEqual([
      ['NFP', '2024-12', '2025-01-10', 'released'],
      ['CPI', '2024-12', '2025-01-15', 'released'],
      ['CPI', '2025-09', '2025-10-24', 'released'],
      ['CPI', '2025-11', '2025-12-18', 'released'],
      ['CPI', '2025-12', '2026-01-13', 'scheduled'],
    ]);

    const nfp = calendar.events[0];
    expect(nfp).toMatchObject({
      time: '08:30',
      timeBasis: 'convention',
      firstListedAt: null,
      firstListedSource: null,
      priorDates: [],
      sep: null,
      releaseAtMs: Date.UTC(2025, 0, 10, 13, 30),
      releaseAt: '2025-01-10T13:30:00.000Z',
    });

    const cpiSep = calendar.events[2];
    expect(cpiSep).toMatchObject({
      timeBasis: 'bls_schedule',
      firstListedSource: schedB.id,
      firstListedAt: '2025-10-20T22:06:41.000Z',
      priorDates: ['2025-10-15'],
      releaseAtMs: Date.UTC(2025, 9, 24, 12, 30),
    });

    const cpiNov = calendar.events[3];
    expect(cpiNov).toMatchObject({
      firstListedSource: schedC.id,
      priorDates: ['2025-12-10'],
    });

    const cpiDec24 = calendar.events[1];
    expect(cpiDec24).toMatchObject({
      firstListedSource: schedA.id,
      firstListedAt: '2024-12-31T17:31:52.000Z',
    });

    expect(calendar.cancelled).toEqual([
      {
        kind: 'CPI',
        ref: '2025-10',
        lastListedDate: '2025-11-13',
        firstListedAt: '2024-12-31T17:31:52.000Z',
      },
    ]);

    expect(calendar.sources).toHaveLength(5);
    expect(calendar.sources[0]).toEqual({
      id: schedA.id,
      type: 'bls_schedule',
      series: 'CPI',
      url: schedA.url,
      capturedAt: '2024-12-31T17:31:52.000Z',
      sha256: 'h',
      bytes: schedA.bytes,
    });

    expect(calendar.schema).toBe(1);
    expect(calendar.timezone).toBe('America/New_York');
    expect(calendar.from).toBe('2020-01-01');
    expect(Object.keys(calendar).sort()).toEqual(
      ['schema', 'timezone', 'from', 'sources', 'events', 'cancelled', 'unscheduled'].sort()
    );
  });

  it('resolves FOMC scheduled, released, cancelled and unscheduled items', () => {
    const capX = src(
      'fomc-x',
      'fomc_calendar',
      null,
      '20191215231307',
      fomc([
        [2020, [meeting('January', '28-29', null), meeting('March', '17-18*', null)]],
        [2019, [meeting('December', '10-11*', '20191211')]],
      ])
    );
    const capY = src(
      'fomc-y',
      'fomc_calendar',
      null,
      '20251212042603',
      fomc([
        [
          2020,
          [
            meeting('January', '28-29', '20200129'),
            meeting('March', '3 (unscheduled)', '20200303'),
            meeting('March', '17-18* (cancelled)', null),
            meeting('March', '19 (notation vote)', null),
          ],
        ],
        [2026, [meeting('January', '27-28', null)]],
      ])
    );

    const { calendar, errors } = buildCalendar([capX, capY]);
    expect(errors).toEqual([]);
    expect(
      calendar.events.map((e) => [e.kind, e.ref, e.date, e.time, e.status, e.sep, e.firstListedSource])
    ).toEqual([
      ['FOMC', '2020-01-29', '2020-01-29', '14:00', 'released', false, capX.id],
      ['FOMC', '2026-01-28', '2026-01-28', '14:00', 'scheduled', false, capY.id],
    ]);
    expect(calendar.events[0]).toMatchObject({
      timeBasis: 'convention',
      priorDates: [],
      releaseAtMs: Date.UTC(2020, 0, 29, 19, 0),
    });
    expect(calendar.cancelled).toEqual([
      {
        kind: 'FOMC',
        ref: '2020-03-18',
        lastListedDate: '2020-03-18',
        firstListedAt: '2019-12-15T23:13:07.000Z',
      },
    ]);
    expect(calendar.unscheduled).toEqual([
      { kind: 'FOMC', date: '2020-03-03', tag: 'unscheduled', statementDate: '2020-03-03' },
      { kind: 'FOMC', date: '2020-03-19', tag: 'notation vote', statementDate: null },
    ]);
  });

  it('collects data and parser errors without throwing', () => {
    const emptySched = src('s-empty', 'bls_schedule', 'CPI', '20250101000000', sched([]));
    const twoDates = src(
      's-two',
      'bls_schedule',
      'CPI',
      '20250102000000',
      sched([
        ['July 2025', 'Aug. 12, 2025', '08:30 AM'],
        ['July 2025', 'Aug. 13, 2025', '08:30 AM'],
      ])
    );
    const dupArch = src(
      'a-dup',
      'bls_archive',
      'NFP',
      '20250801000000',
      arch('empsit', [
        ['08012025', 'July 2025 Employment Situation'],
        ['08022025', 'July 2025 Employment Situation'],
      ])
    );
    const fomcMismatch = src(
      'f-bad',
      'fomc_calendar',
      null,
      '20250101000000',
      fomc([[2020, [meeting('January', '28-29', '20200130')]]])
    );
    const badRow = src(
      's-bad',
      'bls_schedule',
      'CPI',
      '20250103000000',
      sched([['July 2025', 'sometime', '08:30 AM']])
    );

    const res = buildCalendar([emptySched, twoDates, dupArch, fomcMismatch, badRow]);
    expect(res.errors).toContain('s-empty: no rows');
    expect(res.errors).toContain('s-two: two dates for 2025-07');
    expect(res.errors).toContain('a-dup: duplicate ref 2025-07');
    expect(res.errors).toContain('CPI: no archive source');
    expect(res.errors).toContain('f-bad: statement 2020-01-30 does not match meeting 2020-01-29');
    expect(res.errors.some((e) => e.startsWith('s-bad:') && e.includes('bad schedule row'))).toBe(true);
  });

  it('orders ties by kind and serializes deterministically', () => {
    const sCpi = src(
      'cpi-s',
      'bls_schedule',
      'CPI',
      '20250101000000',
      sched([['January 2025', 'Jan. 29, 2025', '02:00 PM']])
    );
    const aCpi = src(
      'cpi-a',
      'bls_archive',
      'CPI',
      '20250201000000',
      arch('cpi', [['01292025', 'January 2025 Consumer Price Index']])
    );
    const sFomc = src(
      'fomc-s',
      'fomc_calendar',
      null,
      '20250201000000',
      fomc([[2025, [meeting('January', '28-29', '20250129')]]])
    );

    const build1 = buildCalendar([sCpi, aCpi, sFomc]);
    const build2 = buildCalendar([sCpi, aCpi, sFomc]);
    expect(build1.errors).toEqual([]);
    expect(build1.calendar.events.map((e) => e.kind)).toEqual(['CPI', 'FOMC']);
    const text1 = serialize(build1.calendar);
    const text2 = serialize(build2.calendar);
    expect(text1.endsWith('\n')).toBe(true);
    expect(JSON.parse(text1)).toEqual(build1.calendar);
    expect(text1).toBe(text2);
  });
});

describe('summarize', () => {
  it('formats per-year counts and cancelled/unscheduled totals', () => {
    const { result } = buildTest8Calendar();
    expect(summarize(result.calendar)).toBe(
      '2025 CPI 3 NFP 1 FOMC 0\n2026 CPI 1 NFP 0 FOMC 0\ncancelled 1 unscheduled 0'
    );
  });
});

describe('parseArgs', () => {
  it('parses valid flags and throws usage errors for invalid invocations', () => {
    expect(parseArgs(['--cache', 'c'])).toEqual({
      cache: 'c',
      out: 'scripts/research/macro-calendar.json',
      offline: false,
      check: false,
    });
    expect(parseArgs(['--cache', 'c', '--out', 'o.json', '--offline', '--check'])).toEqual({
      cache: 'c',
      out: 'o.json',
      offline: true,
      check: true,
    });
    for (const bad of [
      [],
      ['--cache'],
      ['--cache', 'c', '--cache', 'd'],
      ['--cache', 'c', '--nope'],
      ['--cache', 'c', '--offline', '--offline'],
    ]) {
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
    while (dirs.length > 0) {
      const d = dirs.pop()!;
      rmSync(d, { recursive: true, force: true });
    }
  });

  const makePayloadForUrl = (url: string): { bytes: Uint8Array; isGzipped: boolean; plain: Uint8Array } => {
    let html: string;
    if (url.includes('/schedule/news_release/')) {
      html = sched([['January 2099', 'Feb. 12, 2099', '08:30 AM']]);
    } else if (url.includes('/bls/news-release/cpi.htm')) {
      html = arch('cpi', [['02122025', 'January 2025 Consumer Price Index']]);
    } else if (url.includes('/bls/news-release/empsit.htm')) {
      html = arch('empsit', [['02072025', 'January 2025 Employment Situation']]);
    } else {
      html = fomc([[2025, [meeting('January', '28-29', '20250129')]]]);
    }
    const plain = Buffer.from(html, 'utf8');
    if (url === SOURCES[0].url) {
      return { bytes: gzipSync(plain), isGzipped: true, plain };
    }
    return { bytes: plain, isGzipped: false, plain };
  };

  it('fetches, caches raw bytes, builds deterministic output, and handles --check, --offline, HTTP 403, errors and bad args', async () => {
    const dir = makeDir();
    const cache = join(dir, 'cache');
    const out = join(dir, 'out.json');

    const gzippedPlain = makePayloadForUrl(SOURCES[0].url).plain;
    const gzippedRaw = makePayloadForUrl(SOURCES[0].url).bytes;

    const fetchSpy = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      const { bytes } = makePayloadForUrl(url);
      return new Response(Buffer.from(bytes), { status: 200 });
    });
    const sleepSpy = vi.fn(async () => {});

    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const code1 = await main(['--cache', cache, '--out', out], fetchSpy as unknown as typeof fetch, sleepSpy);
      expect(code1).toBe(0);
      expect(fetchSpy).toHaveBeenCalledTimes(37);
      expect(fetchSpy.mock.calls.map((c) => c[0])).toEqual(SOURCES.map((s) => s.url));
      expect(sleepSpy).toHaveBeenCalledTimes(37);
      for (const call of sleepSpy.mock.calls) {
        expect(call).toEqual([2000]);
      }

      const cachedFiles = readdirSync(cache);
      expect(cachedFiles).toHaveLength(37);
      expect(cachedFiles.some((f) => f.endsWith('.tmp'))).toBe(false);
      expect(cachedFiles.every((f) => f.endsWith('.bin'))).toBe(true);
      expect(readFileSync(join(cache, `${SOURCES[0].id}.bin`))).toEqual(Buffer.from(gzippedRaw));

      const firstOutBytes = readFileSync(out);
      const parsed = JSON.parse(firstOutBytes.toString('utf8'));
      expect(parsed.sources).toHaveLength(37);
      expect(parsed.sources[0].sha256).toBe(createHash('sha256').update(gzippedPlain).digest('hex'));

      fetchSpy.mockClear();
      sleepSpy.mockClear();
      const code2 = await main(['--cache', cache, '--out', out], fetchSpy as unknown as typeof fetch, sleepSpy);
      expect(code2).toBe(0);
      expect(fetchSpy).toHaveBeenCalledTimes(0);
      expect(readFileSync(out)).toEqual(firstOutBytes);

      expect(await main(['--cache', cache, '--out', out, '--check'], fetchSpy as unknown as typeof fetch, sleepSpy)).toBe(
        0
      );

      writeFileSync(out, Buffer.concat([firstOutBytes, Buffer.from(' ')]));
      const modifiedBytes = readFileSync(out);
      expect(await main(['--cache', cache, '--out', out, '--check'], fetchSpy as unknown as typeof fetch, sleepSpy)).toBe(
        3
      );
      expect(readFileSync(out)).toEqual(modifiedBytes);

      const missingOut = join(dir, 'missing.json');
      expect(
        await main(['--cache', cache, '--out', missingOut, '--check'], fetchSpy as unknown as typeof fetch, sleepSpy)
      ).toBe(3);
      expect(existsSync(missingOut)).toBe(false);

      const emptyCache = join(dir, 'empty-cache');
      mkdirSync(emptyCache);
      expect(
        await main(
          ['--cache', emptyCache, '--out', missingOut, '--offline'],
          fetchSpy as unknown as typeof fetch,
          sleepSpy
        )
      ).toBe(1);
      expect(fetchSpy).toHaveBeenCalledTimes(0);

      const cache403 = join(dir, 'cache-403');
      const out403 = join(dir, 'out-403.json');
      const fetch403 = vi.fn(async () => new Response('forbidden', { status: 403 }));
      expect(await main(['--cache', cache403, '--out', out403], fetch403 as unknown as typeof fetch, sleepSpy)).toBe(1);
      expect(existsSync(out403)).toBe(false);
      expect(existsSync(cache403) ? readdirSync(cache403) : []).toEqual([]);

      const cacheErr = join(dir, 'cache-err');
      const outErr = join(dir, 'out-err.json');
      const fetchEmptyCpi = vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        if (url.includes('/schedule/news_release/cpi.htm')) {
          return new Response(sched([]), { status: 200 });
        }
        return new Response(Buffer.from(makePayloadForUrl(url).bytes), { status: 200 });
      });
      expect(
        await main(['--cache', cacheErr, '--out', outErr], fetchEmptyCpi as unknown as typeof fetch, sleepSpy)
      ).toBe(1);
      expect(existsSync(outErr)).toBe(false);

      expect(await main([], fetchSpy as unknown as typeof fetch, sleepSpy)).toBe(64);
    } finally {
      errSpy.mockRestore();
    }
  });
});


describe('the committed calendar file', () => {
  const file: MacroCalendar = JSON.parse(readFileSync(join(__dirname, 'macro-calendar.json'), 'utf8'));
  const count = (year: string, kind: string): number => file.events.filter((e) => e.kind === kind && e.date.startsWith(year)).length;

  it('lists every pinned source and is sorted', () => {
    expect(file.schema).toBe(SCHEMA_VERSION);
    expect(file.sources.map((s) => s.id)).toEqual(SOURCES.map((s) => s.id));
    expect(file.sources.every((s) => /^[0-9a-f]{64}$/.test(s.sha256) && s.bytes > 10_000)).toBe(true);
    const times = file.events.map((e) => e.releaseAtMs);
    expect([...times].sort((a, b) => a - b)).toEqual(times);
    expect(new Set(file.events.map((e) => e.kind + ' ' + e.ref)).size).toBe(file.events.length);
    expect(file.events[0].date >= FROM_DATE).toBe(true);
  });

  it('has twelve BLS releases and eight FOMC statements a year, with the known exceptions', () => {
    for (const year of ['2020', '2021', '2022', '2023', '2024', '2026', '2027']) {
      expect([year, count(year, 'CPI'), count(year, 'NFP')]).toEqual([year, 12, 12]);
    }
    // 2025: the October CPI and the stand-alone October jobs report were never released (federal shutdown).
    expect([count('2025', 'CPI'), count('2025', 'NFP')]).toEqual([11, 11]);
    for (const year of ['2021', '2022', '2023', '2024', '2025', '2026', '2027']) expect([year, count(year, 'FOMC')]).toEqual([year, 8]);
    // 2020: the March 17 to 18 meeting was cancelled after two unscheduled cuts.
    expect(count('2020', 'FOMC')).toBe(7);
    expect(file.cancelled.map((c) => [c.kind, c.ref, c.lastListedDate])).toEqual([
      ['FOMC', '2020-03-18', '2020-03-18'],
      ['NFP', '2025-10', '2025-11-07'],
      ['CPI', '2025-10', '2025-11-13'],
    ]);
    expect(file.unscheduled.filter((u) => u.tag === 'unscheduled').map((u) => u.date)).toEqual(['2020-03-03', '2020-03-15']);
  });

  it('keeps New York release times and the rescheduled releases', () => {
    for (const e of file.events) {
      expect([e.kind, e.time]).toEqual([e.kind, e.kind === 'FOMC' ? '14:00' : '08:30']);
      expect(e.releaseAtMs).toBe(nyToUtcMs(e.date, e.time));
      expect(e.releaseAt).toBe(new Date(e.releaseAtMs).toISOString());
      expect(['12:30', '13:30', '18:00', '19:00']).toContain(e.releaseAt.slice(11, 16));
    }
    const moved = file.events.filter((e) => e.priorDates.length > 0).map((e) => [e.kind, e.ref, e.date, e.priorDates]);
    expect(moved).toEqual([
      ['CPI', '2025-09', '2025-10-24', ['2025-10-15']],
      ['NFP', '2025-09', '2025-11-20', ['2025-10-03']],
      ['NFP', '2025-11', '2025-12-16', ['2025-12-05']],
      ['CPI', '2025-11', '2025-12-18', ['2025-12-10']],
      ['NFP', '2026-01', '2026-02-11', ['2026-02-06']],
    ]);
    // Every release was listed in a pinned copy before it happened.
    expect(file.events.filter((e) => e.firstListedAt === null || e.firstListedAt > e.releaseAt).map((e) => e.kind + ' ' + e.ref)).toEqual([]);
  });
});
