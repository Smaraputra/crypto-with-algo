import { describe, expect, it } from 'vitest';
import { parseTraderArgs } from './cli-core';
import {
  ApiCommandError,
  CONTROL_COMMAND_NAMES,
  parseApiCommand,
  READ_COMMANDS,
} from './api-core';

describe('api-core', () => {
  const fixedNow = 1763208000000;

  it('1. Every name in READ_COMMANDS with minimum valid query and GET returns command with that name; every name in CONTROL_COMMAND_NAMES with POST returns { name }', () => {
    // Minimum queries for READ_COMMANDS:
    const minQueries: Record<(typeof READ_COMMANDS)[number], string> = {
      status: '',
      account: 'book=control',
      positions: '',
      orders: '',
      fills: '',
      funding: '',
      scores: '',
      explain: 'orderId=ord-1',
      performance: 'book=control&from=1763000000000',
      audit: '',
      changes: '',
      evaluate: 'symbol=BTCUSDT',
      demo: '',
      signals: '',
      pairs: 'signal=t80',
      live: '',
    };

    for (const name of READ_COMMANDS) {
      const q = new URLSearchParams(minQueries[name]);
      const cmd = parseApiCommand(name, 'GET', q, fixedNow);
      expect(cmd.name).toBe(name);
    }

    const minControlQueries: Partial<Record<(typeof CONTROL_COMMAND_NAMES)[number], string>> = {
      'live-flatten': 'venue=demo',
    };

    for (const name of CONTROL_COMMAND_NAMES) {
      const q = new URLSearchParams(minControlQueries[name] ?? '');
      const cmd = parseApiCommand(name, 'POST', q, fixedNow);
      if (name === 'live-flatten') {
        expect(cmd).toEqual({ name: 'live-flatten', venue: 'demo' });
      } else {
        expect(cmd).toEqual({ name });
      }
    }
  });

  it('2. CONTROL_COMMAND_NAMES equals pause, resume, kill, flatten, demo-halt, demo-flatten, signals-mute and READ_COMMANDS includes demo and signals; unkill and signals-unmute are CLI only', () => {
    expect([...CONTROL_COMMAND_NAMES]).toEqual([
      'pause',
      'resume',
      'kill',
      'flatten',
      'demo-halt',
      'demo-flatten',
      'signals-mute',
      'live-halt',
      'live-flatten',
    ]);
    expect([...CONTROL_COMMAND_NAMES][CONTROL_COMMAND_NAMES.length - 1]).toBe('live-flatten');
    expect((CONTROL_COMMAND_NAMES as readonly string[]).includes('signals-unmute')).toBe(false);
    expect((CONTROL_COMMAND_NAMES as readonly string[]).includes('live-unhalt')).toBe(false);
    expect((READ_COMMANDS as readonly string[]).includes('signals')).toBe(true);
    expect((READ_COMMANDS as readonly string[]).includes('signals-unmute')).toBe(false);
    expect((READ_COMMANDS as readonly string[]).includes('demo')).toBe(true);
    expect((READ_COMMANDS as readonly string[]).includes('live')).toBe(true);
    expect((READ_COMMANDS as readonly string[]).includes('unkill')).toBe(false);
    expect((READ_COMMANDS as readonly string[]).includes('live-unhalt')).toBe(false);
    for (const method of ['POST', 'GET'] as const) {
      for (const query of ['', 'caller=owner']) {
        try {
          parseApiCommand('unkill', method, new URLSearchParams(query), fixedNow);
          expect.unreachable('Expected unkill to throw 404');
        } catch (err) {
          expect(err).toBeInstanceOf(ApiCommandError);
          const apiErr = err as ApiCommandError;
          expect(apiErr.status).toBe(404);
          expect(apiErr.message).toBe('Unknown command');
          expect(apiErr.issues).toEqual([]);
          expect(apiErr.allow).toBeNull();
        }
      }
    }
  });

  it('3. POST demo-flatten returns { name: "demo-flatten" }, GET is 405 with allow POST, POST demo-flatten?x=1 is a 400', () => {
    expect(parseApiCommand('demo-flatten', 'POST', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'demo-flatten',
    });

    try {
      parseApiCommand('demo-flatten', 'GET', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected GET demo-flatten to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('POST');
    }

    try {
      parseApiCommand('demo-flatten', 'POST', new URLSearchParams('x=1'), fixedNow);
      expect.unreachable('Expected POST demo-flatten?x=1 to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toEqual([{ param: '(unknown)', message: 'unknown parameter' }]);
    }
  });

  it('4. GET live, POST live-halt and POST live-flatten parse, and live-unhalt does not exist over HTTP', () => {
    // The three parse to the command objects (with and without venue where it is optional)
    expect(parseApiCommand('live', 'GET', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'live',
    });
    expect(parseApiCommand('live', 'GET', new URLSearchParams('venue=demo&limit=5'), fixedNow)).toEqual({
      name: 'live',
      venue: 'demo',
      limit: 5,
    });
    expect(parseApiCommand('live', 'GET', new URLSearchParams('venue=demo&trade=abc-123'), fixedNow)).toEqual({
      name: 'live',
      venue: 'demo',
      tradeId: 'abc-123',
    });
    expect(() => parseApiCommand('live', 'GET', new URLSearchParams('trade=bad%20id'), fixedNow)).toThrow(ApiCommandError);
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80x&venue=live'), fixedNow)).toEqual({
      name: 'pairs',
      signal: 't80x',
      venue: 'live',
    });
    expect(() => parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80x&venue=paper'), fixedNow)).toThrow(ApiCommandError);
    expect(parseApiCommand('live-halt', 'POST', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'live-halt',
    });
    expect(parseApiCommand('live-halt', 'POST', new URLSearchParams('venue=live'), fixedNow)).toEqual({
      name: 'live-halt',
      venue: 'live',
    });
    expect(parseApiCommand('live-flatten', 'POST', new URLSearchParams('venue=demo'), fixedNow)).toEqual({
      name: 'live-flatten',
      venue: 'demo',
    });

    // POST live-flatten without venue is 400
    try {
      parseApiCommand('live-flatten', 'POST', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected POST live-flatten without venue to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toContainEqual({ param: 'venue', message: 'required' });
    }

    // POST live-flatten with venue=paper is 400
    try {
      parseApiCommand('live-flatten', 'POST', new URLSearchParams('venue=paper'), fixedNow);
      expect.unreachable('Expected POST live-flatten with venue=paper to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toContainEqual({ param: 'venue', message: 'must be one of demo, live' });
    }

    // POST live-unhalt and GET live-unhalt are 404
    for (const method of ['POST', 'GET'] as const) {
      try {
        parseApiCommand('live-unhalt', method, new URLSearchParams('venue=demo'), fixedNow);
        expect.unreachable(`Expected ${method} live-unhalt to throw 404`);
      } catch (err) {
        expect(err).toBeInstanceOf(ApiCommandError);
        const apiErr = err as ApiCommandError;
        expect(apiErr.status).toBe(404);
        expect(apiErr.message).toBe('Unknown command');
      }
    }

    // GET live-halt and POST live are refused the way a demo control sent with the wrong method is
    try {
      parseApiCommand('live-halt', 'GET', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected GET live-halt to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('POST');
    }

    try {
      parseApiCommand('live', 'POST', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected POST live to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('GET');
    }
  });

  it('2b. Parity: for orders (all 5 params), scores, performance (with and without to), explain and evaluate, returns command deeply equal to parseTraderArgs', () => {
    // orders (all 5 parameters)
    const ordersCli = parseTraderArgs(
      ['orders', '--book', 'control', '--status', 'filled', '--from', '2025-11-10', '--to', '2025-11-12', '--limit', '50'],
      fixedNow
    ).command;
    const ordersApi = parseApiCommand(
      'orders',
      'GET',
      new URLSearchParams('book=control&status=filled&from=2025-11-10&to=2025-11-12&limit=50'),
      fixedNow
    );
    expect(ordersApi).toEqual(ordersCli);

    // scores
    const scoresCli = parseTraderArgs(
      ['scores', '--symbol', 'BTCUSDT', '--from', '2025-11-10', '--to', '2025-11-12', '--limit', '25'],
      fixedNow
    ).command;
    const scoresApi = parseApiCommand(
      'scores',
      'GET',
      new URLSearchParams('symbol=BTCUSDT&from=2025-11-10&to=2025-11-12&limit=25'),
      fixedNow
    );
    expect(scoresApi).toEqual(scoresCli);

    // performance with to
    const perfWithToCli = parseTraderArgs(
      ['performance', '--book', 'p1a', '--from', '2025-11-10', '--to', '2025-11-12'],
      fixedNow
    ).command;
    const perfWithToApi = parseApiCommand(
      'performance',
      'GET',
      new URLSearchParams('book=p1a&from=2025-11-10&to=2025-11-12'),
      fixedNow
    );
    expect(perfWithToApi).toEqual(perfWithToCli);

    // performance without to (resolves to nowMs)
    const perfWithoutToCli = parseTraderArgs(
      ['performance', '--book', 'manual', '--from', '2025-11-10'],
      fixedNow
    ).command;
    const perfWithoutToApi = parseApiCommand(
      'performance',
      'GET',
      new URLSearchParams('book=manual&from=2025-11-10'),
      fixedNow
    );
    expect(perfWithoutToApi).toEqual(perfWithoutToCli);

    // explain
    const explainCli = parseTraderArgs(['explain', 'ord-12345'], fixedNow).command;
    const explainApi = parseApiCommand(
      'explain',
      'GET',
      new URLSearchParams('orderId=ord-12345'),
      fixedNow
    );
    expect(explainApi).toEqual(explainCli);

    // evaluate
    const evalCli = parseTraderArgs(['evaluate', 'ETHUSDT'], fixedNow).command;
    const evalApi = parseApiCommand(
      'evaluate',
      'GET',
      new URLSearchParams('symbol=ETHUSDT'),
      fixedNow
    );
    expect(evalApi).toEqual(evalCli);
  });

  it('5. GET demo parity with cli-core, empty query, POST 405, and unknown parameter', () => {
    const demoCli = parseTraderArgs(
      ['demo', '--from', '2026-11-01', '--to', '2026-11-16', '--limit', '20'],
      fixedNow
    ).command;
    const demoApi = parseApiCommand(
      'demo',
      'GET',
      new URLSearchParams('from=2026-11-01&to=2026-11-16&limit=20'),
      fixedNow
    );
    expect(demoApi).toEqual(demoCli);

    expect(parseApiCommand('demo', 'GET', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'demo',
    });

    try {
      parseApiCommand('demo', 'POST', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected POST demo to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('GET');
    }

    try {
      parseApiCommand('demo', 'GET', new URLSearchParams('book=control'), fixedNow);
      expect.unreachable('Expected demo?book=control to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toEqual([{ param: '(unknown)', message: 'unknown parameter' }]);
    }
  });

  it('5b. GET signals?limit=5 returns a command deeply equal to what parseTraderArgs returns for signals --limit 5. GET signals returns { name: "signals" }. POST signals is a 405 with allow GET. GET signals?from=2026-11-01 is a 400', () => {
    const signalsCli = parseTraderArgs(['signals', '--limit', '5'], fixedNow).command;
    const signalsApi = parseApiCommand('signals', 'GET', new URLSearchParams('limit=5'), fixedNow);
    expect(signalsApi).toEqual(signalsCli);

    expect(parseApiCommand('signals', 'GET', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'signals',
    });

    try {
      parseApiCommand('signals', 'POST', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected POST signals to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('GET');
    }

    try {
      parseApiCommand('signals', 'GET', new URLSearchParams('from=2026-11-01'), fixedNow);
      expect.unreachable('Expected GET signals?from=2026-11-01 to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toEqual([{ param: '(unknown)', message: 'unknown parameter' }]);
    }
  });

  it('6. POST demo-halt returns { name: "demo-halt" }, GET is 405 with allow POST, query is 400', () => {
    expect(parseApiCommand('demo-halt', 'POST', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'demo-halt',
    });

    try {
      parseApiCommand('demo-halt', 'GET', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected GET demo-halt to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('POST');
    }

    try {
      parseApiCommand('demo-halt', 'POST', new URLSearchParams('x=1'), fixedNow);
      expect.unreachable('Expected POST demo-halt?x=1 to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toEqual([{ param: '(unknown)', message: 'unknown parameter' }]);
    }
  });

  it('6b. POST signals-mute returns { name: "signals-mute" }. GET signals-mute is a 405 with allow POST. POST signals-mute?x=1 is a 400', () => {
    expect(parseApiCommand('signals-mute', 'POST', new URLSearchParams(''), fixedNow)).toEqual({
      name: 'signals-mute',
    });

    try {
      parseApiCommand('signals-mute', 'GET', new URLSearchParams(''), fixedNow);
      expect.unreachable('Expected GET signals-mute to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.allow).toBe('POST');
    }

    try {
      parseApiCommand('signals-mute', 'POST', new URLSearchParams('x=1'), fixedNow);
      expect.unreachable('Expected POST signals-mute?x=1 to throw 400');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toEqual([{ param: '(unknown)', message: 'unknown parameter' }]);
    }
  });

  it('4. signals-unmute, demo-unhalt and unkill are a 404 Unknown command over POST and GET', () => {
    for (const cmd of ['signals-unmute', 'demo-unhalt', 'unkill', 'live-unhalt'] as const) {
      for (const method of ['POST', 'GET'] as const) {
        for (const query of ['', 'caller=owner']) {
          try {
            parseApiCommand(cmd, method, new URLSearchParams(query), fixedNow);
            expect.unreachable(`Expected ${cmd} to throw 404`);
          } catch (err) {
            expect(err).toBeInstanceOf(ApiCommandError);
            const apiErr = err as ApiCommandError;
            expect(apiErr.status).toBe(404);
            expect(apiErr.message).toBe('Unknown command');
            expect(apiErr.issues).toEqual([]);
            expect(apiErr.allow).toBeNull();
          }
        }
      }
    }
  });

  it('3b. 404 on unknown commands: nope, constructor, __proto__, toString, empty string, Status, status/x', () => {
    const invalidNames = ['nope', 'constructor', '__proto__', 'toString', '', 'Status', 'status/x'];
    for (const name of invalidNames) {
      try {
        parseApiCommand(name, 'GET', new URLSearchParams(), fixedNow);
        expect.unreachable(`Expected ${name} to throw 404`);
      } catch (err) {
        expect(err).toBeInstanceOf(ApiCommandError);
        const apiErr = err as ApiCommandError;
        expect(apiErr.status).toBe(404);
        expect(apiErr.message).toBe('Unknown command');
        expect(apiErr.issues).toEqual([]);
      }
    }
  });

  it('4b. 405 on method mismatch; 404 check wins over method check', () => {
    // status with POST -> 405 with allow GET
    try {
      parseApiCommand('status', 'POST', new URLSearchParams(), fixedNow);
      expect.unreachable('Expected status POST to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.message).toBe('Method not allowed');
      expect(apiErr.allow).toBe('GET');
    }

    // kill with GET -> 405 with allow POST
    try {
      parseApiCommand('kill', 'GET', new URLSearchParams(), fixedNow);
      expect.unreachable('Expected kill GET to throw 405');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(405);
      expect(apiErr.message).toBe('Method not allowed');
      expect(apiErr.allow).toBe('POST');
    }

    // nope with POST -> 404
    try {
      parseApiCommand('nope', 'POST', new URLSearchParams(), fixedNow);
      expect.unreachable('Expected nope POST to throw 404');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(404);
      expect(apiErr.message).toBe('Unknown command');
    }
  });

  it('5b. 400 with exact issues for invalid requests', () => {
    const cases: Array<{
      name: string;
      method: 'GET' | 'POST';
      query: string;
      expectedIssue: { param: string; message: string };
    }> = [
      {
        name: 'account',
        method: 'GET',
        query: '',
        expectedIssue: { param: 'book', message: 'required' },
      },
      {
        name: 'positions',
        method: 'GET',
        query: 'book=x',
        expectedIssue: { param: 'book', message: 'must be one of p1a, control, manual, t80, t80d, pc90, pc90d, mt90, mt90d, stf, stfd, t80t, t80e, t80x, pc90p, t80ep' },
      },
      {
        name: 'positions',
        method: 'GET',
        query: 'limit=0',
        expectedIssue: { param: 'limit', message: 'must be a whole number from 1 to 1000' },
      },
      {
        name: 'positions',
        method: 'GET',
        query: 'limit=1001',
        expectedIssue: { param: 'limit', message: 'must be a whole number from 1 to 1000' },
      },
      {
        name: 'positions',
        method: 'GET',
        query: 'limit=1e2',
        expectedIssue: { param: 'limit', message: 'must be a whole number from 1 to 1000' },
      },
      {
        name: 'positions',
        method: 'GET',
        query: 'limit=10000',
        expectedIssue: { param: 'limit', message: 'must be a whole number from 1 to 1000' },
      },
      {
        name: 'orders',
        method: 'GET',
        query: 'status=open',
        expectedIssue: {
          param: 'status',
          message: 'must be one of resting, filled, cancelled, expired, rejected',
        },
      },
      {
        name: 'scores',
        method: 'GET',
        query: 'symbol=btcusdt',
        expectedIssue: { param: 'symbol', message: 'must match /^[A-Z0-9]{2,30}$/' },
      },
      {
        name: 'audit',
        method: 'GET',
        query: 'kind=Bad-Kind',
        expectedIssue: { param: 'kind', message: 'must match /^[a-z0-9_]{1,64}$/' },
      },
      {
        name: 'explain',
        method: 'GET',
        query: 'orderId=a b',
        expectedIssue: { param: 'orderId', message: 'must match /^[A-Za-z0-9._:-]{1,128}$/' },
      },
      {
        name: 'explain',
        method: 'GET',
        query: `orderId=${'a'.repeat(129)}`,
        expectedIssue: { param: 'orderId', message: 'must match /^[A-Za-z0-9._:-]{1,128}$/' },
      },
      {
        name: 'performance',
        method: 'GET',
        query: 'book=control&from=2026-12-02&to=2026-12-01',
        expectedIssue: { param: 'to', message: 'must be strictly after from' },
      },
      {
        name: 'orders',
        method: 'GET',
        query: 'from=yesterday',
        expectedIssue: {
          param: 'from',
          message: 'must be a valid timestamp (ms, YYYY-MM-DD, or ISO date-time)',
        },
      },
      {
        name: 'status',
        method: 'GET',
        query: 'x=1',
        expectedIssue: { param: '(unknown)', message: 'unknown parameter' },
      },
      {
        name: 'positions',
        method: 'GET',
        query: 'book=control&book=manual',
        expectedIssue: { param: 'book', message: 'repeated parameter' },
      },
      {
        name: 'kill',
        method: 'POST',
        query: 'force=1',
        expectedIssue: { param: '(unknown)', message: 'unknown parameter' },
      },
    ];

    for (const c of cases) {
      try {
        parseApiCommand(c.name, c.method, new URLSearchParams(c.query), fixedNow);
        expect.unreachable(`Expected ${c.name}?${c.query} to throw 400`);
      } catch (err) {
        expect(err).toBeInstanceOf(ApiCommandError);
        const apiErr = err as ApiCommandError;
        expect(apiErr.status).toBe(400);
        expect(apiErr.message).toBe('Invalid request');
        expect(apiErr.issues).toContainEqual(c.expectedIssue);
      }
    }
  });

  it('6b. No echo: JSON.stringify of the issues does not contain bad values or unknown param names', () => {
    const badCases: Array<{
      name: string;
      method: 'GET' | 'POST';
      query: string;
      forbiddenText: string;
    }> = [
      { name: 'scores', method: 'GET', query: 'symbol=btcusdt', forbiddenText: 'btcusdt' },
      { name: 'audit', method: 'GET', query: 'kind=Bad-Kind', forbiddenText: 'Bad-Kind' },
      { name: 'orders', method: 'GET', query: 'from=yesterday', forbiddenText: 'yesterday' },
      { name: 'explain', method: 'GET', query: 'orderId=a b', forbiddenText: 'a b' },
      { name: 'status', method: 'GET', query: 'x_custom_param=1', forbiddenText: 'x_custom_param' },
      { name: 'kill', method: 'POST', query: 'force=1', forbiddenText: 'force' },
    ];

    for (const c of badCases) {
      try {
        parseApiCommand(c.name, c.method, new URLSearchParams(c.query), fixedNow);
        expect.unreachable(`Expected ${c.name}?${c.query} to throw`);
      } catch (err) {
        const apiErr = err as ApiCommandError;
        const serialized = JSON.stringify(apiErr.issues);
        expect(serialized).not.toContain(c.forbiddenText);
      }
    }
  });

  it('7b. Two bad parameters give two issues', () => {
    // positions with invalid book and invalid limit
    try {
      parseApiCommand('positions', 'GET', new URLSearchParams('book=bad&limit=9999'), fixedNow);
      expect.unreachable('Expected 2 issues');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toHaveLength(2);
      expect(apiErr.issues).toContainEqual({
        param: 'book',
        message: 'must be one of p1a, control, manual, t80, t80d, pc90, pc90d, mt90, mt90d, stf, stfd, t80t, t80e, t80x, pc90p, t80ep',
      });
      expect(apiErr.issues).toContainEqual({
        param: 'limit',
        message: 'must be a whole number from 1 to 1000',
      });
    }
  });

  it('9. required parameters, the from == to boundary and a parameter of another command', () => {
    const cases: Array<{
      name: string;
      method: 'GET' | 'POST';
      query: string;
      expected: Array<{ param: string; message: string }>;
    }> = [
      { name: 'evaluate', method: 'GET', query: '', expected: [{ param: 'symbol', message: 'required' }] },
      { name: 'explain', method: 'GET', query: '', expected: [{ param: 'orderId', message: 'required' }] },
      { name: 'performance', method: 'GET', query: 'from=1', expected: [{ param: 'book', message: 'required' }] },
      { name: 'performance', method: 'GET', query: 'book=control', expected: [{ param: 'from', message: 'required' }] },
      {
        name: 'performance',
        method: 'GET',
        query: 'book=control&from=1000&to=1000',
        expected: [{ param: 'to', message: 'must be strictly after from' }],
      },
      {
        name: 'orders',
        method: 'GET',
        query: 'from=1000&to=1000',
        expected: [{ param: 'to', message: 'must be strictly after from' }],
      },
      { name: 'status', method: 'GET', query: 'book=control', expected: [{ param: '(unknown)', message: 'unknown parameter' }] },
      { name: 'evaluate', method: 'GET', query: 'symbol=SOLUSDT&caller=engine', expected: [{ param: '(unknown)', message: 'unknown parameter' }] },
      { name: 'pause', method: 'POST', query: 'caller=engine', expected: [{ param: '(unknown)', message: 'unknown parameter' }] },
    ];
    for (const c of cases) {
      try {
        parseApiCommand(c.name, c.method, new URLSearchParams(c.query), fixedNow);
        expect.unreachable(`expected a 400 for ${c.name}?${c.query}`);
      } catch (err) {
        expect(err).toBeInstanceOf(ApiCommandError);
        const apiErr = err as ApiCommandError;
        expect(apiErr.status).toBe(400);
        expect(apiErr.issues).toEqual(c.expected);
      }
    }
    // One millisecond apart is accepted.
    expect(
      parseApiCommand('orders', 'GET', new URLSearchParams('from=1000&to=1001'), fixedNow)
    ).toEqual({ name: 'orders', fromMs: 1000, toMs: 1001 });
  });

  it('10. evaluate over HTTP takes only the coins the engine trades', () => {
    expect(
      parseApiCommand('evaluate', 'GET', new URLSearchParams('symbol=SOLUSDT'), fixedNow)
    ).toEqual({ name: 'evaluate', symbol: 'SOLUSDT' });
    try {
      parseApiCommand('evaluate', 'GET', new URLSearchParams('symbol=PEPEUSDT'), fixedNow);
      expect.unreachable('expected a 400 for a coin outside the engine universe');
    } catch (err) {
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toHaveLength(1);
      expect(apiErr.issues[0].param).toBe('symbol');
      expect(apiErr.issues[0].message).toContain('BTCUSDT');
      expect(JSON.stringify(apiErr.issues)).not.toContain('PEPEUSDT');
    }
    // The scores list is a database read and keeps the plain symbol rule.
    expect(
      parseApiCommand('scores', 'GET', new URLSearchParams('symbol=PEPEUSDT'), fixedNow)
    ).toEqual({ name: 'scores', symbol: 'PEPEUSDT' });
  });

  it('8. book[$ne]=x is an unknown parameter resulting in 400', () => {
    try {
      parseApiCommand('positions', 'GET', new URLSearchParams('book[$ne]=x'), fixedNow);
      expect.unreachable('Expected unknown parameter issue');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiCommandError);
      const apiErr = err as ApiCommandError;
      expect(apiErr.status).toBe(400);
      expect(apiErr.issues).toEqual([{ param: '(unknown)', message: 'unknown parameter' }]);
      expect(JSON.stringify(apiErr.issues)).not.toContain('book[$ne]');
    }
  });

  it('pairs: the signal is required and must be a known one, from and to are optional', () => {
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80'), fixedNow)).toEqual({ name: 'pairs', signal: 't80' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=pc90'), fixedNow)).toEqual({ name: 'pairs', signal: 'pc90' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=mt90'), fixedNow)).toEqual({ name: 'pairs', signal: 'mt90' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=stf'), fixedNow)).toEqual({ name: 'pairs', signal: 'stf' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80t'), fixedNow)).toEqual({ name: 'pairs', signal: 't80t' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80e'), fixedNow)).toEqual({ name: 'pairs', signal: 't80e' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80x'), fixedNow)).toEqual({ name: 'pairs', signal: 't80x' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=pc90p'), fixedNow)).toEqual({ name: 'pairs', signal: 'pc90p' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80ep'), fixedNow)).toEqual({ name: 'pairs', signal: 't80ep' });
    expect(parseApiCommand('pairs', 'GET', new URLSearchParams('signal=t80&from=2026-11-18&to=2026-11-25'), fixedNow)).toEqual({
      name: 'pairs',
      signal: 't80',
      fromMs: Date.UTC(2026, 10, 18),
      toMs: Date.UTC(2026, 10, 25),
    });
    const refused = (query: string) => {
      try {
        parseApiCommand('pairs', 'GET', new URLSearchParams(query), fixedNow);
        return null;
      } catch (err) {
        return (err as { issues: unknown }).issues;
      }
    };
    expect(refused('')).toEqual([{ param: 'signal', message: 'required' }]);
    expect(refused('signal=p1a')).toEqual([{ param: 'signal', message: 'must be one of t80, pc90, mt90, stf, t80t, t80e, t80x, pc90p, t80ep' }]);
    expect(refused('signal=toString')).toEqual([{ param: 'signal', message: 'must be one of t80, pc90, mt90, stf, t80t, t80e, t80x, pc90p, t80ep' }]);
    expect(() => parseApiCommand('pairs', 'POST', new URLSearchParams('signal=t80'), fixedNow)).toThrow('Method not allowed');
  });
});
