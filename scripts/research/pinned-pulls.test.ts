// @vitest-environment node
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it } from 'vitest';

import { PinnedPullHttpClient, main, type PinnedPullDeps } from './pinned-pulls';

const tempDirs: string[] = [];

function makeTempDir(): string {
  const dir = mkdtempSync(join(tmpdir(), 'pinned-pulls-test-'));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()!;
    rmSync(dir, { recursive: true, force: true });
  }
});

function sha256Hex(buf: Buffer | string): string {
  return createHash('sha256').update(buf).digest('hex');
}

describe('PinnedPullHttpClient', () => {
  it('retries 429 with retry-after (capped at 300s) and 500 twice then 200, fails 403 at once, fails after 6 retries, and enforces min gap', async () => {
    const waits: number[] = [];
    let clock = 1000;
    const sleep = async (ms: number) => {
      waits.push(ms);
      clock += ms;
    };

    // 429 with retry-after=10 then 200, plus 500 twice then 200, plus min gap
    let callIdx = 0;
    const seenHeaders: Array<string | null> = [];
    const fetch1: typeof fetch = async (_input, init) => {
      const h = new Headers(init?.headers);
      seenHeaders.push(h.get('user-agent'));
      callIdx++;
      if (callIdx === 1) {
        return new Response('rate limited', { status: 429, headers: { 'retry-after': '10' } });
      }
      if (callIdx === 2) {
        return new Response('ok1', { status: 200 });
      }
      if (callIdx === 3 || callIdx === 4) {
        return new Response('err', { status: 500 });
      }
      return new Response('ok2', { status: 200 });
    };

    const client = new PinnedPullHttpClient(200, {
      fetchFn: fetch1,
      now: () => clock,
      sleep,
    });

    const r1 = await client.get('https://example.com/1');
    expect(r1.status).toBe(200);
    expect(r1.body).toBe('ok1');
    expect(seenHeaders[0]).toBe('research-pull/1.0');

    // Second request starts immediately at clock -> should sleep 200ms min gap, then 500 twice waits 2000, 4000
    const r2 = await client.get('https://example.com/2');
    expect(r2.status).toBe(200);
    expect(r2.body).toBe('ok2');
    expect(waits).toEqual([10_000, 200, 2_000, 4_000]);

    // 403 fails immediately with no retry
    const waits403: number[] = [];
    let calls403 = 0;
    const client403 = new PinnedPullHttpClient(200, {
      fetchFn: async () => {
        calls403++;
        return new Response('forbidden', { status: 403 });
      },
      now: () => 0,
      sleep: async (ms) => {
        waits403.push(ms);
      },
    });
    await expect(client403.get('https://example.com/403')).rejects.toThrow(/403/);
    expect(calls403).toBe(1);
    expect(waits403).toEqual([]);

    // 6 retries then fail, with retry-after capped at 300 on first retry
    const waits6: number[] = [];
    let calls6 = 0;
    const client6 = new PinnedPullHttpClient(200, {
      fetchFn: async () => {
        calls6++;
        if (calls6 === 1) {
          return new Response('busy', { status: 429, headers: { 'retry-after': '999' } });
        }
        return new Response('down', { status: 503 });
      },
      now: () => 0,
      sleep: async (ms) => {
        waits6.push(ms);
      },
    });
    await expect(client6.get('https://example.com/fail')).rejects.toThrow(/503/);
    expect(calls6).toBe(7); // 1 initial + 6 retries
    expect(waits6).toEqual([300_000, 4_000, 8_000, 16_000, 32_000, 64_000]);

    // Thrown error retries then succeeds
    const waitsErr: number[] = [];
    let callsErr = 0;
    const clientErr = new PinnedPullHttpClient(150, {
      fetchFn: async () => {
        callsErr++;
        if (callsErr === 1) throw new Error('ECONNRESET');
        return new Response('recovered', { status: 200 });
      },
      now: () => 0,
      sleep: async (ms) => {
        waitsErr.push(ms);
      },
    });
    const resErr = await clientErr.get('https://example.com/err');
    expect(resErr.body).toBe('recovered');
    expect(waitsErr).toEqual([2_000]);
  });
});

describe('CLI validation', () => {
  it('exits 64 on bad arguments, dates, ranges, repeated/unknown flags', async () => {
    const dir = makeTempDir();
    const deps: PinnedPullDeps = {
      now: () => Date.UTC(2026, 11, 1), // 2026-12-01
      sleep: async () => {},
      log: () => {},
    };

    expect(await main(['unknown', '--dir', dir], deps)).toBe(64);
    expect(await main(['fetch', 'badsource', '--dir', dir], deps)).toBe(64);
    expect(await main(['fetch', 'dvol', '--dir', dir, '--from', '2026-02-30', '--to', '2026-03-01'], deps)).toBe(64);
    expect(await main(['fetch', 'dvol', '--dir', dir, '--from', '2026-03-05', '--to', '2026-03-01'], deps)).toBe(64);
    expect(await main(['fetch', 'dvol', '--dir', dir, '--from', '2026-11-30', '--to', '2026-12-01'], deps)).toBe(64);
    expect(await main(['fetch', 'dvol', '--dir', dir, '--unknown', '1'], deps)).toBe(64);
    expect(await main(['fetch', 'dvol', '--dir', dir, '--dir', dir], deps)).toBe(64);
    expect(await main(['fetch', 'dvol', '--dir'], deps)).toBe(64);
  });
});

describe('fetch, resume, verify, and rebuild lifecycle', () => {
  it('removes what an interrupted run left behind, also under the same process id, and never lists it', async () => {
    const dir = join(makeTempDir(), 'dvol-pull');
    mkdirSync(join(dir, 'raw', 'BTC'), { recursive: true });
    mkdirSync(join(dir, 'rows'), { recursive: true });
    const leftovers = [
      `pull.json.${process.pid}.tmp`,
      join('raw', 'BTC', `2026-01.jsonl.gz.${process.pid}.tmp`),
      join('raw', 'BTC', '2026-01.jsonl.gz.99999.tmp'),
      join('rows', 'BTC.csv.99999.tmp'),
    ];
    for (const rel of leftovers) writeFileSync(join(dir, rel), 'half');

    const deps: PinnedPullDeps = {
      fetchFn: async () =>
        new Response(JSON.stringify({ result: { data: [[Date.UTC(2026, 0, 1), 50, 52, 49, 51]], continuation: null } }), {
          status: 200,
        }),
      now: () => Date.UTC(2026, 11, 1),
      sleep: async () => {},
      log: () => {},
    };
    const args = ['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-01', '--max-gap-steps', '24'];
    expect(await main(args, deps)).toBe(0);
    for (const rel of leftovers) expect(existsSync(join(dir, rel)), rel).toBe(false);
    expect(readFileSync(join(dir, 'SHA256SUMS'), 'utf8')).not.toContain('.tmp');
    expect(await main(['rebuild', '--dir', dir], deps)).toBe(0);
  });

  it('writes layout and SHA256SUMS, resumes failed unit, verifies tampering/missing/extra, and rebuilds offline', async () => {
    const baseDir = makeTempDir();
    const dir = join(baseDir, 'dvol-pull');
    const logs: string[] = [];

    const tBtc = Date.UTC(2026, 0, 1, 0, 0, 0);
    const tEth = Date.UTC(2026, 0, 1, 0, 0, 0);

    let failEth = true;
    const fetchedUrlsRun1: string[] = [];
    const fetchRun1: typeof fetch = async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      fetchedUrlsRun1.push(url);
      if (url.includes('currency=ETH') && failEth) {
        return new Response('bad request', { status: 400 });
      }
      const ts = url.includes('currency=BTC') ? tBtc : tEth;
      return new Response(
        JSON.stringify({
          result: {
            data: [[ts, 50, 52, 49, 51]],
            continuation: null,
          },
        }),
        { status: 200 }
      );
    };

    const deps1: PinnedPullDeps = {
      fetchFn: fetchRun1,
      now: () => Date.UTC(2026, 11, 1),
      sleep: async () => {},
      log: (m) => logs.push(m),
    };

    // Run 1: ETH fails -> exit 2, BTC raw written, no SHA256SUMS, no rows. One row of 24 is allowed here.
    const code1 = await main(
      ['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-01', '--max-gap-steps', '24'],
      deps1
    );
    expect(code1).toBe(2);
    expect(existsSync(join(dir, 'raw', 'BTC', '2026-01.jsonl.gz'))).toBe(true);
    expect(existsSync(join(dir, 'raw', 'ETH', '2026-01.jsonl.gz'))).toBe(false);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
    expect(existsSync(join(dir, 'rows', 'BTC.csv'))).toBe(false);

    // Changed span against existing pull.json gives 64
    expect(
      await main(['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-02'], deps1)
    ).toBe(64);

    // Run 2: ETH succeeds, BTC is resumed (not re-fetched!)
    failEth = false;
    const fetchedUrlsRun2: string[] = [];
    const deps2: PinnedPullDeps = {
      fetchFn: async (input, init) => {
        const url = typeof input === 'string' ? input : input.toString();
        fetchedUrlsRun2.push(url);
        return fetchRun1(input, init);
      },
      now: () => Date.UTC(2026, 11, 1),
      sleep: async () => {},
      log: (m) => logs.push(m),
    };
    const code2 = await main(
      ['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-01'],
      deps2
    );
    expect(code2).toBe(0);
    expect(fetchedUrlsRun2).toHaveLength(1);
    expect(fetchedUrlsRun2[0]).toContain('currency=ETH');
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(true);
    expect(existsSync(join(dir, 'rows', 'BTC.csv'))).toBe(true);
    expect(existsSync(join(dir, 'rows', 'ETH.csv'))).toBe(true);

    // Check raw file is gzipped StoredResponse
    const btcRawLines = gunzipSync(readFileSync(join(dir, 'raw', 'BTC', '2026-01.jsonl.gz')))
      .toString('utf8')
      .trim()
      .split('\n');
    expect(btcRawLines).toHaveLength(1);
    expect(JSON.parse(btcRawLines[0]).status).toBe(200);

    // Verify passes
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(0);

    // Rebuild passes with a fetchFn that throws
    const rebuildLogs: string[] = [];
    const codeRebuild = await main(['rebuild', '--dir', dir], {
      fetchFn: () => {
        throw new Error('network forbidden');
      },
      log: (m) => rebuildLogs.push(m),
    });
    expect(codeRebuild).toBe(0);
    expect(rebuildLogs).toContain('series BTC: 1 rows, identical');
    expect(rebuildLogs).toContain('series ETH: 1 rows, identical');

    // Verify catches extra file (leftover .tmp)
    const tmpExtra = join(dir, 'raw', 'BTC', '2026-01.jsonl.gz.999.tmp');
    writeFileSync(tmpExtra, 'leftover');
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(1);
    unlinkSync(tmpExtra);

    // Verify catches changed byte in rows/BTC.csv
    const btcCsvPath = join(dir, 'rows', 'BTC.csv');
    const origCsv = readFileSync(btcCsvPath, 'utf8');
    writeFileSync(btcCsvPath, origCsv.replace('51', '52'));
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(1);

    // Update SHA256SUMS for edited CSV -> verify passes, rebuild reports DIFFERENT and exits 1
    const shaPath = join(dir, 'SHA256SUMS');
    const origSha = readFileSync(shaPath, 'utf8');
    const newBtcCsvHash = sha256Hex(readFileSync(btcCsvPath));
    const oldBtcCsvHash = sha256Hex(origCsv);
    writeFileSync(shaPath, origSha.replace(oldBtcCsvHash, newBtcCsvHash));
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(0);

    const diffLogs: string[] = [];
    expect(await main(['rebuild', '--dir', dir], { log: (m) => diffLogs.push(m) })).toBe(1);
    expect(diffLogs).toContain('series BTC: 1 rows, DIFFERENT');

    // Restore CSV & SHA256SUMS
    writeFileSync(btcCsvPath, origCsv);
    writeFileSync(shaPath, origSha);
    expect(await main(['rebuild', '--dir', dir], { log: () => {} })).toBe(0);

    // Verify catches missing file
    const ethRawPath = join(dir, 'raw', 'ETH', '2026-01.jsonl.gz');
    const origEthRaw = readFileSync(ethRawPath);
    unlinkSync(ethRawPath);
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(1);

    // Rebuild fails when unit file is removed together with its SHA256SUMS line
    const filteredSha = origSha
      .split('\n')
      .filter((l) => !l.endsWith('  raw/ETH/2026-01.jsonl.gz'))
      .join('\n');
    writeFileSync(shaPath, filteredSha);
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(0);
    expect(await main(['rebuild', '--dir', dir], { log: () => {} })).toBe(1);

    // Restore so cleanup is tidy
    writeFileSync(ethRawPath, origEthRaw);
  });

  it('refuses a pull with a long hole, without hashes, until the limit is raised on purpose', async () => {
    const dir = join(makeTempDir(), 'thin-pull');
    const logs: string[] = [];
    let requests = 0;
    const deps: PinnedPullDeps = {
      fetchFn: async () => {
        requests++;
        // The hashes of an earlier state are gone before anything is fetched.
        expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
        return new Response(
          JSON.stringify({ result: { data: [[Date.UTC(2026, 0, 1), 50, 52, 49, 51]], continuation: null } }),
          { status: 200 }
        );
      },
      now: () => Date.UTC(2026, 11, 1),
      sleep: async () => {},
      log: (m) => logs.push(m),
    };
    const args = ['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-01'];

    expect(await main(args, deps)).toBe(1);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
    expect(logs.some((l) => l.startsWith('BTC 2026-01: 23 steps absent in a row from 2026-01-01T01:00:00.000Z'))).toBe(true);

    // One step short of the hole still refuses, its own length passes. Nothing is fetched again.
    expect(await main([...args, '--max-gap-steps', '22'], deps)).toBe(1);
    expect(await main([...args, '--max-gap-steps', '23'], deps)).toBe(0);
    expect(requests).toBe(2);
    expect(logs).toContain('max gap steps changed from 12 to 22');
    expect(await main(['rebuild', '--dir', dir], deps)).toBe(0);

    // A unit fetched again must not stand behind the old hashes while it runs.
    unlinkSync(join(dir, 'raw', 'ETH', '2026-01.jsonl.gz'));
    expect(await main(args, deps)).toBe(0);

    for (const bad of ['1.5', '-1', 'x', ' ', '100001']) {
      expect(await main([...args, '--max-gap-steps', bad], deps), bad).toBe(64);
    }
    unlinkSync(join(dir, 'pull.json'));
    expect(await main(args, deps)).toBe(64);
  });

  it('reports missing steps on fetch, exits 1 on missing SHA256SUMS, and exits 1 with no SHA256SUMS on row problems', async () => {
    const baseDir = makeTempDir();
    const missingDir = join(baseDir, 'empty-dir');
    expect(await main(['verify', '--dir', missingDir], { log: () => {} })).toBe(1);

    // Fetch with 1 missing hourly step (00:00 and 02:00 -> 1 missing step)
    const gapDir = join(baseDir, 'gap-pull');
    const t0 = Date.UTC(2026, 0, 1, 0, 0, 0);
    const t2 = Date.UTC(2026, 0, 1, 2, 0, 0);
    const gapLogs: string[] = [];
    const codeGap = await main(
      ['fetch', 'dvol', '--dir', gapDir, '--from', '2026-01-01', '--to', '2026-01-01', '--max-gap-steps', '24'],
      {
        fetchFn: async () =>
          new Response(
            JSON.stringify({
              result: {
                data: [
                  [t0, 50, 51, 49, 50],
                  [t2, 52, 53, 51, 52],
                ],
                continuation: null,
              },
            }),
            { status: 200 }
          ),
        now: () => Date.UTC(2026, 11, 1),
        sleep: async () => {},
        log: (m) => gapLogs.push(m),
      }
    );
    expect(codeGap).toBe(0);
    expect(gapLogs).toContain(
      // Hours absent at the edges of the day count too.
      'series BTC: 2 rows, 2026-01-01T00:00:00.000Z to 2026-01-01T02:00:00.000Z, 22 missing steps'
    );

    // Conflicting duplicate rows cause exit 1 and no SHA256SUMS
    const badRowsDir = join(baseDir, 'bad-rows-pull');
    const codeBad = await main(
      ['fetch', 'dvol', '--dir', badRowsDir, '--from', '2026-01-01', '--to', '2026-01-01', '--max-gap-steps', '24'],
      {
        fetchFn: async () =>
          new Response(
            JSON.stringify({
              result: {
                data: [
                  [t0, 50, 51, 49, 50],
                  [t0, 60, 61, 59, 60],
                ],
                continuation: null,
              },
            }),
            { status: 200 }
          ),
        now: () => Date.UTC(2026, 11, 1),
        sleep: async () => {},
        log: () => {},
      }
    );
    expect(codeBad).toBe(1);
    expect(existsSync(join(badRowsDir, 'SHA256SUMS'))).toBe(false);
  });
});

describe('holes that cross a month boundary', () => {
  const HOUR = 3_600_000;
  const MIN = 60_000;
  const deps = (fetchFn: typeof fetch, logs: string[]): PinnedPullDeps => ({
    fetchFn,
    now: () => Date.UTC(2026, 11, 1),
    sleep: async () => {},
    log: (m) => logs.push(m),
  });

  it('measures two 11 hour DVOL holes on either side of a month end as one 22 hour hole', async () => {
    const dir = join(makeTempDir(), 'dvol-hole');
    const logs: string[] = [];
    const holeFrom = Date.UTC(2024, 0, 31, 13);
    const holeTo = Date.UTC(2024, 1, 1, 11);
    const fetchFn: typeof fetch = async (input) => {
      const u = new URL(typeof input === 'string' ? input : input.toString());
      const start = Number(u.searchParams.get('start_timestamp'));
      const end = Number(u.searchParams.get('end_timestamp'));
      const data: number[][] = [];
      for (let t = start; t <= end; t += HOUR) {
        if (t >= holeFrom && t < holeTo) continue;
        data.push([t, 50, 52, 49, 51]);
      }
      return new Response(JSON.stringify({ result: { data, continuation: null } }), { status: 200 });
    };
    const args = ['fetch', 'dvol', '--dir', dir, '--from', '2024-01-31', '--to', '2024-02-01'];

    expect(await main(args, deps(fetchFn, logs))).toBe(1);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
    expect(logs.some((l) => /^BTC 2024-02: 22 steps absent in a row from 2024-01-31T13:00:00\.000Z/.test(l))).toBe(true);

    // Each half alone is inside the limit of 12, so the same data passes once the limit is raised on purpose.
    expect(await main([...args, '--max-gap-steps', '22'], deps(fetchFn, logs))).toBe(0);
    expect(await main(['rebuild', '--dir', dir], deps(fetchFn, logs))).toBe(0);
  });

  it('measures a 400 minute candle hole split 200 and 200 across two months as one hole', async () => {
    const dir = join(makeTempDir(), 'candles-hole');
    const logs: string[] = [];
    const holeFrom = Date.UTC(2024, 0, 31, 20, 40);
    const holeTo = Date.UTC(2024, 1, 1, 3, 20);
    const present = (symbol: string, t: number) => !(symbol === 'BTC-USD' && t >= holeFrom && t < holeTo);
    const fetchFn: typeof fetch = async (input) => {
      const u = new URL(typeof input === 'string' ? input : input.toString());
      if (u.hostname === 'api.exchange.coinbase.com') {
        const symbol = u.pathname.split('/')[2];
        const start = Date.parse(u.searchParams.get('start') as string);
        const end = Date.parse(u.searchParams.get('end') as string);
        const out: number[][] = [];
        for (let t = start; t <= end; t += MIN) {
          if (present(symbol, t)) out.push([t / 1000, 1, 3, 2, 2.5, 7]);
        }
        return new Response(JSON.stringify(out), { status: 200 });
      }
      const market = u.searchParams.get('market') as string;
      const to = Date.parse(u.searchParams.get('to') as string);
      const out: Record<string, unknown>[] = [];
      for (let t = to - MIN; out.length < 200; t -= MIN) {
        out.push({
          market,
          candle_date_time_utc: new Date(t).toISOString().slice(0, 19),
          opening_price: 2,
          high_price: 3,
          low_price: 1,
          trade_price: 2.5,
          candle_acc_trade_volume: 7,
          candle_acc_trade_price: 17.5,
        });
      }
      return new Response(JSON.stringify(out), { status: 200 });
    };
    const args = ['fetch', 'candles', '--dir', dir, '--from', '2024-01-31', '--to', '2024-02-01'];

    expect(await main(args, deps(fetchFn, logs))).toBe(1);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
    expect(
      logs.some((l) => /^coinbase-BTC-USD 2024-02: 400 steps absent in a row from 2024-01-31T20:40:00\.000Z/.test(l))
    ).toBe(true);
    // No other series has a hole.
    expect(logs.filter((l) => /steps absent in a row/.test(l))).toHaveLength(1);
  }, 60_000);
});

describe('resume and verify guards', () => {
  const deps = (): PinnedPullDeps => ({
    fetchFn: async () =>
      new Response(JSON.stringify({ result: { data: [[Date.UTC(2026, 0, 1), 50, 52, 49, 51]], continuation: null } }), {
        status: 200,
      }),
    now: () => Date.UTC(2026, 11, 1),
    sleep: async () => {},
    log: () => {},
  });

  it('refuses a resume under another code revision, and accepts the same one', async () => {
    const dir = join(makeTempDir(), 'rev-pull');
    const args = ['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-01', '--max-gap-steps', '24'];
    const logs: string[] = [];
    const previous = process.env.RECORDER_REV;
    try {
      process.env.RECORDER_REV = 'aaaa1111';
      let failEth = true;
      const failing: PinnedPullDeps = {
        ...deps(),
        fetchFn: async (input) => {
          const url = typeof input === 'string' ? input : input.toString();
          if (url.includes('currency=ETH') && failEth) return new Response('bad', { status: 400 });
          return new Response(
            JSON.stringify({ result: { data: [[Date.UTC(2026, 0, 1), 50, 52, 49, 51]], continuation: null } }),
            { status: 200 }
          );
        },
        log: (m) => logs.push(m),
      };
      expect(await main(args, failing)).toBe(2);
      expect(JSON.parse(readFileSync(join(dir, 'pull.json'), 'utf8')).rev).toBe('aaaa1111');
      failEth = false;

      process.env.RECORDER_REV = 'bbbb2222';
      expect(await main(args, failing)).toBe(64);
      expect(logs.some((l) => /revision/.test(l) && l.includes('aaaa1111') && l.includes('bbbb2222'))).toBe(true);
      expect(existsSync(join(dir, 'raw', 'ETH', '2026-01.jsonl.gz'))).toBe(false);

      delete process.env.RECORDER_REV;
      expect(await main(args, failing)).toBe(64);

      process.env.RECORDER_REV = 'aaaa1111';
      expect(await main(args, failing)).toBe(0);
    } finally {
      if (previous === undefined) delete process.env.RECORDER_REV;
      else process.env.RECORDER_REV = previous;
    }
  });

  it('reports every file of the folder that SHA256SUMS does not list, except SHA256SUMS itself', async () => {
    const dir = join(makeTempDir(), 'stray-pull');
    const args = ['fetch', 'dvol', '--dir', dir, '--from', '2026-01-01', '--to', '2026-01-01', '--max-gap-steps', '24'];
    expect(await main(args, deps())).toBe(0);
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(0);

    for (const rel of [`pull.json.${process.pid}.tmp`, 'notes.txt', join('other', 'x.csv'), join('raw', 'extra.txt')]) {
      const full = join(dir, rel);
      mkdirSync(join(full, '..'), { recursive: true });
      writeFileSync(full, 'stray');
      const logs: string[] = [];
      expect(await main(['verify', '--dir', dir], { log: (m) => logs.push(m) }), rel).toBe(1);
      expect(logs.some((l) => l.includes('unlisted file') && l.includes(rel.split('\\').join('/'))), rel).toBe(true);
      unlinkSync(full);
    }
    expect(await main(['verify', '--dir', dir], { log: () => {} })).toBe(0);
  });
});
