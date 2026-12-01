// @vitest-environment node
import { describe, expect, it } from 'vitest';

import {
  SOURCES,
  formatCsvRow,
  monthlyUnits,
  parseUtcDate,
  publicationTime,
  type Span,
  type StoredResponse,
} from './pinned-pull-sources';

function spanFrom(from: string, to: string): Span {
  const fromMs = parseUtcDate(from);
  const toMs = parseUtcDate(to);
  if (fromMs === null || toMs === null) throw new Error(`Bad test date: ${from}..${to}`);
  return { fromMs, toMsExclusive: toMs + 86_400_000 };
}

function cftcUrl(code: string, from: string, to: string): string {
  const params = new URLSearchParams({
    $where: `cftc_contract_market_code='${code}' AND report_date_as_yyyy_mm_dd between '${from}T00:00:00.000' and '${to}T23:59:59.999'`,
  });
  return `https://publicreporting.cftc.gov/resource/gpe5-46if.json?${params.toString()}`;
}

function makeStored(url: string, body: unknown, status = 200, receivedAt = 1010): StoredResponse {
  return {
    url,
    requestedAt: 1000,
    receivedAt,
    status,
    body: typeof body === 'string' ? body : JSON.stringify(body),
  };
}

describe('units', () => {
  it('lists monthly units across month/year boundaries and mid-month spans', () => {
    const midSpan = spanFrom('2025-11-15', '2026-02-10');
    expect(monthlyUnits(midSpan)).toEqual(['2025-11', '2025-12', '2026-01', '2026-02']);

    const exactEndSpan = spanFrom('2026-01-01', '2026-01-31');
    expect(SOURCES.dvol.units('BTC', exactEndSpan)).toEqual(['2026-01']);
    expect(SOURCES.candles.units('coinbase-BTC-USD', exactEndSpan)).toEqual(['2026-01']);

    const crossBoundary = spanFrom('2026-01-31', '2026-02-01');
    expect(SOURCES.dvol.units('ETH', crossBoundary)).toEqual(['2026-01', '2026-02']);

    expect(SOURCES.cftc.units('cme-bitcoin', midSpan)).toEqual(['all']);
    expect(SOURCES.wiki.units('BTC', midSpan)).toEqual(['all']);
  });
});

describe('dvol source', () => {
  it('follows continuation, validates rows, dedupes, drops out-of-window, and formats exact CSV', async () => {
    const span = spanFrom('2026-01-15', '2026-01-16');
    const t0 = Date.UTC(2026, 0, 15, 0, 0, 0);
    const t1 = Date.UTC(2026, 0, 15, 1, 0, 0);
    const t2 = Date.UTC(2026, 0, 16, 23, 0, 0);
    const outBefore = Date.UTC(2026, 0, 14, 23, 0, 0);
    const outAfter = Date.UTC(2026, 0, 17, 0, 0, 0);

    const requestedUrls: string[] = [];
    const get = async (url: string): Promise<StoredResponse> => {
      requestedUrls.push(url);
      if (requestedUrls.length === 1) {
        return makeStored(url, {
          result: {
            data: [
              [t2, 50, 52, 49, 51],
              [outAfter, 99, 99, 99, 99],
            ],
            continuation: t1,
          },
        });
      }
      return makeStored(
        url,
        {
          result: {
            data: [
              [outBefore, 10, 10, 10, 10],
              [t0, 45, 46, 44, 45.5],
              [t1, 45.5, 47, 45, 46],
              [t2, 50, 52, 49, 51], // identical duplicate across pages, received at another time
            ],
            continuation: null,
          },
        },
        200,
        2000
      );
    };

    const resps = await SOURCES.dvol.fetchUnit('BTC', '2026-01', span, get);
    expect(resps).toHaveLength(2);
    expect(requestedUrls[0]).toBe(
      `https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp=${span.fromMs}&end_timestamp=${span.toMsExclusive - 1}&resolution=3600`
    );
    expect(requestedUrls[1]).toBe(
      `https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp=${span.fromMs}&end_timestamp=${t1}&resolution=3600`
    );

    const parsed = SOURCES.dvol.rows('BTC', '2026-01', span, resps);
    expect(parsed.problems).toEqual([]);
    expect(parsed.columns).toEqual(['ts', 'iso', 'open', 'high', 'low', 'close', 'known_at', 'fetched_at']);
    expect(parsed.keys).toEqual([t0, t1, t2]);

    const csv = [formatCsvRow(parsed.columns), ...parsed.rows.map(formatCsvRow)].join('');
    expect(csv).toBe(
      [
        'ts,iso,open,high,low,close,known_at,fetched_at',
        // known_at is the end of the hour, fetched_at the receipt of the response the row came from (the first one for a duplicate).
        `${t0},2026-01-15T00:00:00.000Z,45,46,44,45.5,2026-01-15T01:00:00.000Z,1970-01-01T00:00:02.000Z`,
        `${t1},2026-01-15T01:00:00.000Z,45.5,47,45,46,2026-01-15T02:00:00.000Z,1970-01-01T00:00:02.000Z`,
        `${t2},2026-01-16T23:00:00.000Z,50,52,49,51,2026-01-17T00:00:00.000Z,1970-01-01T00:00:01.010Z`,
        '',
      ].join('\n')
    );
  });

  it('rejects non-decreasing continuation, bad row, and empty month', async () => {
    const span = spanFrom('2026-01-01', '2026-01-02');
    const endTs = span.toMsExclusive - 1;

    await expect(
      SOURCES.dvol.fetchUnit('BTC', '2026-01', span, async (url) =>
        makeStored(url, {
          result: {
            data: [[span.fromMs, 50, 50, 50, 50]],
            continuation: endTs,
          },
        })
      )
    ).rejects.toThrow(/continuation/i);

    await expect(
      SOURCES.dvol.fetchUnit('BTC', '2026-01', span, async (url) =>
        makeStored(url, {
          result: {
            data: [[span.fromMs, 50, 'bad', 50, 50]],
            continuation: null,
          },
        })
      )
    ).rejects.toThrow();

    await expect(
      SOURCES.dvol.fetchUnit('BTC', '2026-01', span, async (url) =>
        makeStored(url, {
          result: {
            data: [],
            continuation: null,
          },
        })
      )
    ).rejects.toThrow(/empty|no row/i);

    await expect(
      SOURCES.dvol.fetchUnit('BTC', '2026-01', span, async (url) =>
        makeStored(url, { result: { data: [[span.fromMs, 50, 50, 50, 50]] } })
      )
    ).rejects.toThrow(/missing continuation/);

    const foreign = await SOURCES.dvol.fetchUnit('ETH', '2026-01', span, async (url) =>
      makeStored(url, { result: { data: [[span.fromMs, 50, 50, 50, 50]], continuation: null } })
    );
    expect(SOURCES.dvol.rows('ETH', '2026-01', span, foreign).problems).toEqual([]);
    expect(SOURCES.dvol.rows('BTC', '2026-01', span, foreign).problems[0]).toMatch(/another request/);
  });
});

describe('candles source', () => {
  it('requests exact Coinbase URLs for first two chunks and last short chunk, and reorders columns', async () => {
    const span = spanFrom('2026-01-01', '2026-01-01');
    const urls: string[] = [];
    const get = async (url: string): Promise<StoredResponse> => {
      urls.push(url);
      if (urls.length === 1) {
        // [timeSeconds, low, high, open, close, volume]
        return makeStored(url, [[span.fromMs / 1000, 90, 110, 95, 105, 12.5]]);
      }
      return makeStored(url, []);
    };

    const resps = await SOURCES.candles.fetchUnit('coinbase-BTC-USD', '2026-01', span, get);
    // 1440 minutes / 300 = 5 chunks: [0..299], [300..599], [600..899], [900..1199], [1200..1439]
    expect(urls).toHaveLength(5);
    expect(urls[0]).toBe(
      'https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60&start=2026-01-01T00%3A00%3A00.000Z&end=2026-01-01T04%3A59%3A00.000Z'
    );
    expect(urls[1]).toBe(
      'https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60&start=2026-01-01T05%3A00%3A00.000Z&end=2026-01-01T09%3A59%3A00.000Z'
    );
    expect(urls[4]).toBe(
      'https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60&start=2026-01-01T20%3A00%3A00.000Z&end=2026-01-01T23%3A59%3A00.000Z'
    );

    const parsed = SOURCES.candles.rows('coinbase-BTC-USD', '2026-01', span, resps);
    expect(parsed.problems).toEqual([]);
    expect(parsed.columns).toEqual([
      'ts',
      'iso',
      'open',
      'high',
      'low',
      'close',
      'volume',
      'quote_volume',
      'known_at',
      'fetched_at',
    ]);
    expect(parsed.rows).toEqual([
      [
        String(span.fromMs),
        '2026-01-01T00:00:00.000Z',
        '95',
        '110',
        '90',
        '105',
        '12.5',
        '',
        '2026-01-01T00:01:00.000Z',
        '1970-01-01T00:00:01.010Z',
      ],
    ]);
  });

  it('pages Upbit backwards with exclusive to and stops at window start', async () => {
    const span = spanFrom('2026-06-30', '2026-06-30');
    const urls: string[] = [];
    const get = async (url: string): Promise<StoredResponse> => {
      urls.push(url);
      if (urls.length === 1) {
        return makeStored(url, [
          {
            market: 'KRW-BTC',
            candle_date_time_utc: '2026-06-30T23:59:00',
            opening_price: 100,
            high_price: 102,
            low_price: 99,
            trade_price: 101,
            candle_acc_trade_volume: 1.5,
            candle_acc_trade_price: 151.5,
          },
          {
            market: 'KRW-BTC',
            candle_date_time_utc: '2026-06-30T12:00:00',
            opening_price: 98,
            high_price: 100,
            low_price: 97,
            trade_price: 99,
            candle_acc_trade_volume: 2.0,
            candle_acc_trade_price: 198,
          },
        ]);
      }
      return makeStored(url, [
        {
          market: 'KRW-BTC',
          candle_date_time_utc: '2026-06-30T00:00:00',
          opening_price: 95,
          high_price: 96,
          low_price: 94,
          trade_price: 95.5,
          candle_acc_trade_volume: 0.5,
          candle_acc_trade_price: 47.75,
        },
        {
          market: 'KRW-BTC',
          candle_date_time_utc: '2026-06-29T23:59:00',
          opening_price: 90,
          high_price: 91,
          low_price: 89,
          trade_price: 90,
          candle_acc_trade_volume: 0.1,
          candle_acc_trade_price: 9,
        },
      ]);
    };

    const resps = await SOURCES.candles.fetchUnit('upbit-KRW-BTC', '2026-06', span, get);
    expect(urls).toHaveLength(2);
    expect(new URL(urls[0]).searchParams.get('to')).toBe('2026-07-01T00:00:00.000Z');
    expect(new URL(urls[1]).searchParams.get('to')).toBe('2026-06-30T12:00:00.000Z');

    const parsed = SOURCES.candles.rows('upbit-KRW-BTC', '2026-06', span, resps);
    expect(parsed.problems).toEqual([]);
    expect(parsed.rows).toHaveLength(3);
    expect(parsed.rows[0]).toEqual([
      String(Date.UTC(2026, 5, 30, 0, 0, 0)),
      '2026-06-30T00:00:00.000Z',
      '95',
      '96',
      '94',
      '95.5',
      '0.5',
      '47.75',
      '2026-06-30T00:01:00.000Z',
      '1970-01-01T00:00:01.010Z',
    ]);
    expect(parsed.rows[2][7]).toBe('151.5');
  });

  it('rejects stuck Upbit to and wrong market', async () => {
    const span = spanFrom('2026-06-30', '2026-06-30');

    let calls = 0;
    await expect(
      SOURCES.candles.fetchUnit('upbit-KRW-BTC', '2026-06', span, async (url) => {
        calls++;
        return makeStored(url, [
          {
            market: 'KRW-BTC',
            candle_date_time_utc: '2026-06-30T12:00:00',
            opening_price: 100,
            high_price: 100,
            low_price: 100,
            trade_price: 100,
            candle_acc_trade_volume: 1,
            candle_acc_trade_price: 100,
          },
        ]);
      })
    ).rejects.toThrow(/strictly smaller|stuck/i);
    expect(calls).toBe(2);

    await expect(
      SOURCES.candles.fetchUnit('upbit-KRW-BTC', '2026-06', span, async (url) =>
        makeStored(url, [
          {
            market: 'KRW-ETH',
            candle_date_time_utc: '2026-06-30T12:00:00',
            opening_price: 100,
            high_price: 100,
            low_price: 100,
            trade_price: 100,
            candle_acc_trade_volume: 1,
            candle_acc_trade_price: 100,
          },
        ])
      )
    ).rejects.toThrow(/market/i);
  });

  it('refuses an empty Upbit page before the window start, and rows of another request', async () => {
    const span = spanFrom('2026-06-30', '2026-06-30');
    const candle = {
      market: 'KRW-BTC',
      candle_date_time_utc: '2026-06-30T12:00:00',
      opening_price: 1,
      high_price: 1,
      low_price: 1,
      trade_price: 1,
      candle_acc_trade_volume: 1,
      candle_acc_trade_price: 1,
    };
    let calls = 0;
    await expect(
      SOURCES.candles.fetchUnit('upbit-KRW-BTC', '2026-06', span, async (url) => makeStored(url, ++calls === 1 ? [candle] : []))
    ).rejects.toThrow(/empty page before the window start/);

    const coinbase = await SOURCES.candles.fetchUnit('coinbase-BTC-USD', '2026-06', span, async (url) =>
      makeStored(url, [[span.fromMs / 1000, 1, 1, 1, 1, 1]])
    );
    expect(SOURCES.candles.rows('coinbase-BTC-USD', '2026-06', span, coinbase).problems).toEqual([]);
    expect(SOURCES.candles.rows('coinbase-ETH-USD', '2026-06', span, coinbase).problems[0]).toMatch(/another request/);
    const otherDay = spanFrom('2026-06-29', '2026-06-29');
    expect(SOURCES.candles.rows('coinbase-BTC-USD', '2026-06', otherDay, coinbase).problems[0]).toMatch(/another request/);
  });
});

describe('cftc source and publicationTime', () => {
  it('computes all required publicationTime cases', () => {
    expect(publicationTime('2026-06-30', '2026-07-06T19:30:52.611Z')).toEqual({
      publishedAt: '2026-07-06T19:30:52.611Z',
      source: 'portal-created-at',
    });
    expect(publicationTime('2022-08-30', '2022-09-13T10:00:00.000Z')).toEqual({
      publishedAt: '2022-09-09T19:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2022-09-02T19:30:00.000Z',
    });
    // The 2022-09-06 report was loaded with the bulk load a week later. The next one is the first live row.
    expect(publicationTime('2022-09-06', '2022-09-13T14:16:00.000Z')).toEqual({
      publishedAt: '2022-09-16T19:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2022-09-09T19:30:00.000Z',
    });
    expect(publicationTime('2022-09-13', '2022-09-16T19:30:04.084Z')).toEqual({
      publishedAt: '2022-09-16T19:30:04.084Z',
      source: 'portal-created-at',
    });
    expect(publicationTime('2020-06-30', undefined)).toEqual({
      publishedAt: '2020-07-13T19:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2020-07-06T19:30:00.000Z',
    });
    expect(publicationTime('2020-06-16', undefined)).toEqual({
      publishedAt: '2020-06-26T19:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2020-06-19T19:30:00.000Z',
    });
    expect(publicationTime('2019-11-05', undefined)).toEqual({
      publishedAt: '2019-11-15T20:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2019-11-08T20:30:00.000Z',
    });
    expect(publicationTime('2020-11-10', undefined)).toEqual({
      publishedAt: '2020-11-23T20:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2020-11-16T20:30:00.000Z',
    });
    expect(publicationTime('2021-12-28', undefined)).toEqual({
      publishedAt: '2022-01-10T20:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2022-01-03T20:30:00.000Z',
    });
    // Daylight time began on 2021-03-14.
    expect(publicationTime('2021-03-02', undefined)).toEqual({
      publishedAt: '2021-03-12T20:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2021-03-05T20:30:00.000Z',
    });
    expect(publicationTime('2021-03-16', undefined)).toEqual({
      publishedAt: '2021-03-26T19:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2021-03-19T19:30:00.000Z',
    });
    // The government closed on Wednesday 2018-12-05, so the release moved to Monday.
    expect(publicationTime('2018-12-04', undefined)).toEqual({
      publishedAt: '2018-12-17T20:30:00.000Z',
      source: 'computed-schedule-plus-7d',
      scheduledReleaseAt: '2018-12-10T20:30:00.000Z',
    });
    expect(publicationTime('2026-03-03', undefined)).toEqual({ publishedAt: null, source: 'unknown-no-load-time' });
    // A load before the scheduled release (Friday 2026-07-03 was a holiday) is not believed.
    expect(publicationTime('2026-06-30', '2026-07-02T10:00:00.000Z')).toEqual({
      publishedAt: '2026-07-06T19:30:00.000Z',
      source: 'portal-created-at',
    });
    expect(publicationTime('2019-01-08', undefined)).toEqual({
      publishedAt: null,
      source: 'unknown-shutdown',
    });
    expect(publicationTime('2023-02-07', '2023-04-01T00:00:00.000Z')).toEqual({
      publishedAt: '2023-04-01T00:00:00.000Z',
      source: 'portal-created-at',
    });
    // Over 80 days after the report: the load time was reset, and the schedule must not stand in.
    expect(publicationTime('2023-02-07', '2023-06-01T00:00:00.000Z')).toEqual({
      publishedAt: null,
      source: 'unknown-no-load-time',
    });
  });

  it('dates stored values by a later change of the row, and keeps the first publication', () => {
    const span = spanFrom('2022-09-06', '2022-10-04');
    const row = (report: string, created: string, updated: string) => ({
      ':created_at': created,
      ':updated_at': updated,
      cftc_contract_market_code: '133741',
      market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
      report_date_as_yyyy_mm_dd: `${report}T00:00:00.000`,
    });
    const parsed = SOURCES.cftc.rows('cme-bitcoin', 'all', span, [
      makeStored(cftcUrl('133741', '2022-09-06', '2022-10-04'), [
        // Bulk loaded, then changed months later.
        row('2022-09-06', '2022-09-13T14:16:00.000Z', '2023-01-05T10:00:00.000Z'),
        row('2022-09-13', '2022-09-16T19:30:00.000Z', '2022-09-16T19:30:00.000Z'),
        row('2022-09-20', '2022-09-23T19:30:00.000Z', '2022-09-24T10:00:00.000Z'),
        row('2022-09-27', '2022-09-30T19:30:00.000Z', '2022-09-30T19:31:00.000Z'),
        row('2022-10-04', '2022-10-07T19:30:04.000Z', '2022-10-14T20:51:02.000Z'),
      ]),
    ]);
    expect(parsed.problems).toEqual([]);
    expect(parsed.rows.map((r) => r.slice(0, 5))).toEqual([
      // A computed time is never in published_at as if measured: the schedule plus 7 days stands there.
      ['2022-09-06', '2023-01-05T10:00:00.000Z', 'portal-revised', '2022-09-16T19:30:00.000Z', '2022-09-09T19:30:00.000Z'],
      ['2022-09-13', '2022-09-16T19:30:00.000Z', 'portal-created-at', '2022-09-16T19:30:00.000Z', ''],
      ['2022-09-20', '2022-09-24T10:00:00.000Z', 'portal-revised', '2022-09-23T19:30:00.000Z', ''],
      ['2022-09-27', '2022-09-30T19:30:00.000Z', 'portal-created-at', '2022-09-30T19:30:00.000Z', ''],
      ['2022-10-04', '2022-10-14T20:51:02.000Z', 'portal-revised', '2022-10-07T19:30:04.000Z', ''],
    ]);
  });

  it('dates a row by its revision whenever it came more than 10 minutes after the load, not only after a day', () => {
    const span = spanFrom('2023-01-03', '2023-01-03');
    const published = (created: string, updated: string) => {
      const parsed = SOURCES.cftc.rows('cme-bitcoin', 'all', span, [
        makeStored(cftcUrl('133741', '2023-01-03', '2023-01-03'), [
          {
            ':created_at': created,
            ':updated_at': updated,
            cftc_contract_market_code: '133741',
            market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
            report_date_as_yyyy_mm_dd: '2023-01-03T00:00:00.000',
            open_interest_all: '999',
          },
        ]),
      ]);
      expect(parsed.problems).toEqual([]);
      const [r] = parsed.rows;
      return { publishedAt: r[1], source: r[2], first: r[3] };
    };
    // The review's case: values of 999 existed only from the update, 23 hours after the load.
    expect(published('2023-01-06T20:30:00.000Z', '2023-01-07T19:30:00.000Z')).toEqual({
      publishedAt: '2023-01-07T19:30:00.000Z',
      source: 'portal-revised',
      first: '2023-01-06T20:30:00.000Z',
    });
    // Loaded before the scheduled release (Friday 20:30Z), changed after it, both inside one day.
    expect(published('2023-01-06T10:00:00.000Z', '2023-01-06T23:00:00.000Z')).toEqual({
      publishedAt: '2023-01-06T23:00:00.000Z',
      source: 'portal-revised',
      first: '2023-01-06T20:30:00.000Z',
    });
    // Loaded and changed before the release: the values were public from the release on.
    expect(published('2023-01-05T10:00:00.000Z', '2023-01-06T10:00:00.000Z')).toEqual({
      publishedAt: '2023-01-06T20:30:00.000Z',
      source: 'portal-created-at',
      first: '2023-01-06T20:30:00.000Z',
    });
    // Inside the tolerance of 10 minutes (the portal's own load bookkeeping) the load time stands.
    for (const gapMin of [0, 9, 10]) {
      const updated = new Date(Date.parse('2023-01-06T20:30:00.000Z') + gapMin * 60_000).toISOString();
      expect(published('2023-01-06T20:30:00.000Z', updated).source, `${gapMin} minutes`).toBe('portal-created-at');
    }
    const eleven = new Date(Date.parse('2023-01-06T20:30:00.000Z') + 11 * 60_000).toISOString();
    expect(published('2023-01-06T20:30:00.000Z', eleven).source).toBe('portal-revised');
  });

  it('reads a portal time only with an explicit Z or offset, otherwise it is unknown', () => {
    // No zone: the host's local time would decide, so the time is not believed.
    expect(publicationTime('2026-06-30', '2026-07-06T19:30:52.611')).toEqual({
      publishedAt: null,
      source: 'unknown-no-load-time',
    });
    expect(publicationTime('2026-06-30', '2026-07-06T15:30:52.611-04:00')).toEqual({
      publishedAt: '2026-07-06T15:30:52.611-04:00',
      source: 'portal-created-at',
    });
    const span = spanFrom('2023-01-03', '2023-01-03');
    const sources = (created: string, updated: string) => {
      const [r] = SOURCES.cftc.rows('cme-bitcoin', 'all', span, [
        makeStored(cftcUrl('133741', '2023-01-03', '2023-01-03'), [
          {
            ':created_at': created,
            ':updated_at': updated,
            cftc_contract_market_code: '133741',
            market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
            report_date_as_yyyy_mm_dd: '2023-01-03T00:00:00.000',
          },
        ]),
      ]).rows;
      return r.slice(1, 3);
    };
    // A revision time without a zone is not used to date the row.
    expect(sources('2023-01-06T20:30:00.000Z', '2023-01-09T19:30:00.000')).toEqual([
      '2023-01-06T20:30:00.000Z',
      'portal-created-at',
    ]);
    expect(sources('2023-01-06T20:30:00.000', '2023-01-09T19:30:00.000Z')).toEqual(['', 'unknown-no-load-time']);
  });

  it('refuses a weekly report with a late start, a hole or an early end', () => {
    const span = spanFrom('2026-06-01', '2026-06-30');
    const problems = (...dates: string[]) =>
      SOURCES.cftc.rows('cme-bitcoin', 'all', span, [
        makeStored(
          cftcUrl('133741', '2026-06-01', '2026-06-30'),
          dates.map((d) => ({
            cftc_contract_market_code: '133741',
            market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
            report_date_as_yyyy_mm_dd: `${d}T00:00:00.000`,
          }))
        ),
      ]).problems;
    expect(problems('2026-06-02', '2026-06-09', '2026-06-15', '2026-06-23', '2026-06-30')).toEqual([]);
    expect(problems('2026-06-30')).toEqual(['first report 2026-06-30 is late']);
    expect(problems('2026-06-02', '2026-06-09', '2026-06-23', '2026-06-30')).toEqual([
      'reports missing between 2026-06-09 and 2026-06-23',
    ]);
    expect(problems('2026-06-02', '2026-06-09')).toEqual(['last report 2026-06-09 is early']);
  });

  it('requests exact CFTC URL, orders columns, quotes commas, and rejects bad exchange or 5000 rows', async () => {
    const span = spanFrom('2026-06-01', '2026-06-30');
    let capturedUrl = '';
    const resps = await SOURCES.cftc.fetchUnit('cme-bitcoin', 'all', span, async (url) => {
      capturedUrl = url;
      return makeStored(url, [
        {
          ':id': 'row-1',
          ':created_at': '2026-07-06T19:30:52.611Z',
          ':updated_at': '2026-07-06T19:31:00.000Z',
          cftc_contract_market_code: '133741',
          market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
          report_date_as_yyyy_mm_dd: '2026-06-30T00:00:00.000',
          open_interest_all: '25000',
          zeta_field: 'last',
        },
      ]);
    });

    const expectedParams = new URLSearchParams({
      $select: '*,:id,:created_at,:updated_at',
      $where:
        "cftc_contract_market_code='133741' AND report_date_as_yyyy_mm_dd between '2026-06-01T00:00:00.000' and '2026-06-30T23:59:59.999'",
      $order: 'report_date_as_yyyy_mm_dd',
      $limit: '5000',
    });
    expect(capturedUrl).toBe(`https://publicreporting.cftc.gov/resource/gpe5-46if.json?${expectedParams.toString()}`);

    const parsed = SOURCES.cftc.rows('cme-bitcoin', 'all', span, resps);
    expect(parsed.columns).toEqual([
      'report_date',
      'published_at',
      'published_source',
      'first_published_at',
      'scheduled_release_at',
      'portal_created_at',
      'portal_updated_at',
      'cftc_contract_market_code',
      'market_and_exchange_names',
      'open_interest_all',
      'zeta_field',
    ]);

    // Check CSV quoting when a name/field contains a comma
    const quotedResp = makeStored(capturedUrl, [
      {
        ':id': 'row-1',
        ':created_at': '2026-07-06T19:30:52.611Z',
        ':updated_at': '2026-07-06T19:31:00.000Z',
        cftc_contract_market_code: '133741',
        market_and_exchange_names: 'BITCOIN, FUTURES - CME',
        report_date_as_yyyy_mm_dd: '2026-06-30T00:00:00.000',
      },
    ]);
    const quotedParsed = SOURCES.cftc.rows('cme-bitcoin', 'all', span, [quotedResp]);
    expect(formatCsvRow(quotedParsed.rows[0])).toContain('"BITCOIN, FUTURES - CME"');

    // Wrong exchange name fails
    await expect(
      SOURCES.cftc.fetchUnit('cme-bitcoin', 'all', span, async (url) =>
        makeStored(url, [
          {
            cftc_contract_market_code: '133741',
            market_and_exchange_names: 'WRONG NAME',
            report_date_as_yyyy_mm_dd: '2026-06-30T00:00:00.000',
          },
        ])
      )
    ).rejects.toThrow();

    // 5000 rows fails
    const fiveThousand = Array.from({ length: 5000 }, (_, i) => ({
      cftc_contract_market_code: '133741',
      market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
      report_date_as_yyyy_mm_dd: `2026-06-${String((i % 28) + 1).padStart(2, '0')}T00:00:00.000`,
    }));
    await expect(
      SOURCES.cftc.fetchUnit('cme-bitcoin', 'all', span, async (url) => makeStored(url, fiveThousand))
    ).rejects.toThrow(/5000/);
  });
});

describe('wiki source', () => {
  it('fetches redirects, accepts 404, encodes slash, and rejects moved canonical or plain text rate limit', async () => {
    const span = spanFrom('2026-06-01', '2026-06-02');
    const calls: Array<{ url: string; accept404?: boolean }> = [];

    const resps = await SOURCES.wiki.fetchUnit('BTC', 'all', span, async (url, accept404) => {
      calls.push({ url, accept404 });
      if (url.includes('en.wikipedia.org/w/api.php')) {
        return makeStored(url, {
          batchcomplete: true,
          query: {
            pages: [
              {
                pageid: 1,
                ns: 0,
                title: 'Bitcoin',
                redirects: [{ title: 'XBT/BTC' }, { title: 'Bitcoins' }],
              },
            ],
          },
        });
      }
      if (url.includes('XBT%2FBTC')) {
        return makeStored(url, 'Not found', 404);
      }
      if (url.includes('Bitcoins')) {
        return makeStored(url, {
          items: [{ timestamp: '2026060100', views: 50 }],
        });
      }
      return makeStored(url, {
        items: [
          { timestamp: '2026060100', views: 1000 },
          { timestamp: '2026060200', views: 1200 },
        ],
      });
    });

    expect(calls).toHaveLength(4);
    // The article itself must answer, a redirect may have no views at all.
    expect(calls.slice(1).map((c) => c.accept404)).toEqual([false, true, true]);
    expect(calls[1].url).toBe(
      'https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/Bitcoin/daily/2026060100/2026060200'
    );
    expect(calls[2].url).toBe(
      'https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/Bitcoins/daily/2026060100/2026060200'
    );
    expect(calls[3].url).toBe(
      'https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/XBT%2FBTC/daily/2026060100/2026060200'
    );

    const parsed = SOURCES.wiki.rows('BTC', 'all', span, resps);
    expect(parsed.problems).toEqual([]);
    expect(parsed.columns).toEqual(['title', 'canonical', 'date', 'ts', 'views', 'known_at', 'fetched_at']);
    // known_at is the end of the day plus 6 hours, fetched_at the receipt of the response of that title.
    expect(parsed.rows).toEqual([
      ['Bitcoin', '1', '2026-06-01', String(Date.UTC(2026, 5, 1)), '1000', '2026-06-02T06:00:00.000Z', '1970-01-01T00:00:01.010Z'],
      ['Bitcoin', '1', '2026-06-02', String(Date.UTC(2026, 5, 2)), '1200', '2026-06-03T06:00:00.000Z', '1970-01-01T00:00:01.010Z'],
      ['Bitcoins', '0', '2026-06-01', String(Date.UTC(2026, 5, 1)), '50', '2026-06-02T06:00:00.000Z', '1970-01-01T00:00:01.010Z'],
    ]);

    // Moved canonical fails
    await expect(
      SOURCES.wiki.fetchUnit('BTC', 'all', span, async (url) =>
        makeStored(url, {
          query: {
            pages: [{ pageid: 1, ns: 0, title: 'Bitcoin (cryptocurrency)' }],
          },
        })
      )
    ).rejects.toThrow(/moved|canonical/i);

    // Plain-text rate limit fails
    await expect(
      SOURCES.wiki.fetchUnit('BTC', 'all', span, async (url) => makeStored(url, 'Rate limit exceeded'))
    ).rejects.toThrow();

    // Response with continue field fails
    await expect(
      SOURCES.wiki.fetchUnit('BTC', 'all', span, async (url) =>
        makeStored(url, {
          continue: { rdcontinue: '123' },
          query: { pages: [{ pageid: 1, ns: 0, title: 'Bitcoin' }] },
        })
      )
    ).rejects.toThrow(/continue/i);

    // All 404 (no title has any row) fails
    await expect(
      SOURCES.wiki.fetchUnit('BTC', 'all', span, async (url) => {
        if (url.includes('en.wikipedia.org/w/api.php')) {
          return makeStored(url, {
            query: { pages: [{ pageid: 1, ns: 0, title: 'Bitcoin' }] },
          });
        }
        return makeStored(url, 'Not found', 404);
      })
    ).rejects.toThrow(/no views for the article/i);
  });

  it('needs the article to reach the last day with hardly a hole', async () => {
    const span = spanFrom('2026-01-01', '2026-06-30');
    const query = { query: { pages: [{ pageid: 1, ns: 0, title: 'Bitcoin' }] } };
    const days = Array.from({ length: 181 }, (_, i) => new Date(span.fromMs + i * 86_400_000).toISOString().slice(0, 10));
    const run = (kept: string[]) =>
      SOURCES.wiki.fetchUnit('BTC', 'all', span, async (url) =>
        makeStored(
          url,
          url.includes('w/api.php') ? query : { items: kept.map((d) => ({ timestamp: `${d.replace(/-/g, '')}00`, views: 1 })) }
        )
      );
    await expect(run(days.slice(0, -1))).rejects.toThrow(/no views for 2026-06-30 yet/);
    await expect(run(days.filter((_, i) => i < 50 || i >= 53))).rejects.toThrow(/lacks 3 of 181 days/);
    // An article younger than the span starts late, which is not a hole.
    const young = await run(days.slice(100));
    expect(SOURCES.wiki.rows('BTC', 'all', span, young).problems).toEqual([]);
    // The stored answers are judged again at every rebuild.
    const holed = [young[0], { ...young[1], body: JSON.stringify({ items: [{ timestamp: '2026063000', views: 1 }, { timestamp: '2026010100', views: 1 }] }) }];
    expect(SOURCES.wiki.rows('BTC', 'all', span, holed).problems[0]).toMatch(/lacks 179 of 181 days/);
    const gone = [young[0], { ...young[1], status: 404, body: 'x' }];
    expect(SOURCES.wiki.rows('BTC', 'all', span, gone).problems[0]).toMatch(/no views for the article/);
  });

  it('flags conflicting duplicate rows in cftc', () => {
    const span = spanFrom('2026-06-30', '2026-06-30');
    const parsed = SOURCES.cftc.rows('cme-bitcoin', 'all', span, [
      makeStored(cftcUrl('133741', '2026-06-30', '2026-06-30'), [
        {
          cftc_contract_market_code: '133741',
          market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
          report_date_as_yyyy_mm_dd: '2026-06-30T00:00:00.000',
          open_interest_all: '100',
        },
        {
          cftc_contract_market_code: '133741',
          market_and_exchange_names: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE',
          report_date_as_yyyy_mm_dd: '2026-06-30T00:00:00.000',
          open_interest_all: '200',
        },
      ]),
    ]);
    expect(parsed.problems).toHaveLength(1);
  });
});
