import { describe, expect, it } from 'vitest';
import {
  DEFAULT_CLI_CALLER,
  parseTraderArgs,
  TRADER_USAGE,
  type ParsedCli,
} from './cli-core';
import { PAIR_SIGNALS } from './pairs';
import { TRADER_BOOKS } from './types';

describe('parseTraderArgs', () => {
  const fixedNow = Date.UTC(2026, 10, 15, 12, 0, 0); // 1763208000000

  describe('accepted command examples with exact parsed object', () => {
    it('parses status with default caller', () => {
      const parsed = parseTraderArgs(['status'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'status' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses account with required book', () => {
      const parsed = parseTraderArgs(['account', '--book', 'control'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'account', book: 'control' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses positions with all optional flags', () => {
      const parsed = parseTraderArgs(
        ['positions', '--book', 'p1a', '--status', 'open', '--limit', '50'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'positions', book: 'p1a', status: 'open', limit: 50 },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses orders with all optional flags', () => {
      const parsed = parseTraderArgs(
        [
          'orders',
          '--book',
          'manual',
          '--status',
          'resting',
          '--from',
          '2026-11-15',
          '--to',
          '2026-11-16',
          '--limit',
          '10',
        ],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'orders',
          book: 'manual',
          status: 'resting',
          fromMs: Date.UTC(2026, 10, 15),
          toMs: Date.UTC(2026, 10, 16),
          limit: 10,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses fills with all optional flags', () => {
      const parsed = parseTraderArgs(
        ['fills', '--book', 'control', '--from', '1000', '--to', '2000', '--limit', '25'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'fills',
          book: 'control',
          fromMs: 1000,
          toMs: 2000,
          limit: 25,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses funding with all optional flags', () => {
      const parsed = parseTraderArgs(
        ['funding', '--book', 'p1a', '--from', '1000', '--to', '2000', '--limit', '5'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'funding',
          book: 'p1a',
          fromMs: 1000,
          toMs: 2000,
          limit: 5,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses scores with all optional flags', () => {
      const parsed = parseTraderArgs(
        ['scores', '--symbol', 'BTCUSDT', '--from', '1000', '--to', '2000', '--limit', '100'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'scores',
          symbol: 'BTCUSDT',
          fromMs: 1000,
          toMs: 2000,
          limit: 100,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses explain with positional orderId', () => {
      const parsed = parseTraderArgs(['explain', 'ord-42'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'explain', orderId: 'ord-42' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses performance with explicit --to', () => {
      const parsed = parseTraderArgs(
        ['performance', '--book', 'control', '--from', '1000', '--to', '5000'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'performance',
          book: 'control',
          fromMs: 1000,
          toMs: 5000,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses performance resolving missing --to to nowMs', () => {
      const parsed = parseTraderArgs(
        ['performance', '--book', 'control', '--from', '1000'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'performance',
          book: 'control',
          fromMs: 1000,
          toMs: fixedNow,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses audit with all optional flags', () => {
      const parsed = parseTraderArgs(
        ['audit', '--kind', 'cli_call', '--from', '1000', '--to', '2000', '--limit', '30'],
        fixedNow
      );
      expect(parsed).toEqual<ParsedCli>({
        command: {
          name: 'audit',
          kind: 'cli_call',
          fromMs: 1000,
          toMs: 2000,
          limit: 30,
        },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses changes command', () => {
      const parsed = parseTraderArgs(['changes'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'changes' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses evaluate with positional symbol', () => {
      const parsed = parseTraderArgs(['evaluate', 'SOLUSDT'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'evaluate', symbol: 'SOLUSDT' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses pause command', () => {
      const parsed = parseTraderArgs(['pause'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'pause' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses resume command', () => {
      const parsed = parseTraderArgs(['resume'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'resume' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses kill command', () => {
      const parsed = parseTraderArgs(['kill'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'kill' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses unkill command', () => {
      const parsed = parseTraderArgs(['unkill'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'unkill' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('parses flatten command', () => {
      const parsed = parseTraderArgs(['flatten'], fixedNow);
      expect(parsed).toEqual<ParsedCli>({
        command: { name: 'flatten' },
        caller: DEFAULT_CLI_CALLER,
      });
    });

    it('1. demo with no flag parses to { name: "demo" } with default caller; with flags carries fromMs, toMs, limit, caller', () => {
      const defaultParsed = parseTraderArgs(['demo'], fixedNow);
      expect(defaultParsed).toEqual<ParsedCli>({
        command: { name: 'demo' },
        caller: DEFAULT_CLI_CALLER,
      });

      const fullParsed = parseTraderArgs(
        ['demo', '--from', '2026-11-01', '--to', '2026-11-16', '--limit', '20', '--caller', 'owner'],
        fixedNow
      );
      expect(fullParsed).toEqual<ParsedCli>({
        command: {
          name: 'demo',
          fromMs: Date.UTC(2026, 10, 1),
          toMs: Date.UTC(2026, 10, 16),
          limit: 20,
        },
        caller: 'owner',
      });
    });

    it('2. demo-halt and demo-unhalt parse to { name }, accept --caller, and refuse any other flag', () => {
      expect(parseTraderArgs(['demo-halt'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'demo-halt' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['demo-halt', '--caller', 'ops'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'demo-halt' },
        caller: 'ops',
      });
      expect(() => parseTraderArgs(['demo-halt', '--limit', '10'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-halt', 'extra'], fixedNow)).toThrow(RangeError);

      expect(parseTraderArgs(['demo-unhalt'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'demo-unhalt' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['demo-unhalt', '--caller', 'ops'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'demo-unhalt' },
        caller: 'ops',
      });
      expect(() => parseTraderArgs(['demo-unhalt', '--limit', '10'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-unhalt', 'extra'], fixedNow)).toThrow(RangeError);
    });

    it('1. demo-flatten parses to { name: "demo-flatten" } with the default caller, accepts --caller owner, and refuses any other flag and a positional argument with a RangeError', () => {
      expect(parseTraderArgs(['demo-flatten'], fixedNow)).toEqual({
        command: { name: 'demo-flatten' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['demo-flatten', '--caller', 'owner'], fixedNow)).toEqual({
        command: { name: 'demo-flatten' },
        caller: 'owner',
      });
      expect(() => parseTraderArgs(['demo-flatten', '--limit', '10'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-flatten', 'extra'], fixedNow)).toThrow(RangeError);
    });

    it('signals with no flag parses to { name: "signals" }, with --limit 5 --caller owner it carries both. --limit 0, --limit 1001, a --from flag and a positional argument each throw a RangeError', () => {
      const defaultParsed = parseTraderArgs(['signals'], fixedNow);
      expect(defaultParsed).toEqual<ParsedCli>({
        command: { name: 'signals' },
        caller: DEFAULT_CLI_CALLER,
      });

      const fullParsed = parseTraderArgs(['signals', '--limit', '5', '--caller', 'owner'], fixedNow);
      expect(fullParsed).toEqual<ParsedCli>({
        command: { name: 'signals', limit: 5 },
        caller: 'owner',
      });

      expect(() => parseTraderArgs(['signals', '--limit', '0'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals', '--limit', '1001'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals', '--from', '2026-11-01'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals', 'positional'], fixedNow)).toThrow(RangeError);
    });

    it('signals-mute and signals-unmute parse to { name }, accept --caller, refuse any other flag', () => {
      expect(parseTraderArgs(['signals-mute'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'signals-mute' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['signals-mute', '--caller', 'owner'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'signals-mute' },
        caller: 'owner',
      });
      expect(() => parseTraderArgs(['signals-mute', '--limit', '5'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals-mute', 'positional'], fixedNow)).toThrow(RangeError);

      expect(parseTraderArgs(['signals-unmute'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'signals-unmute' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['signals-unmute', '--caller', 'owner'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'signals-unmute' },
        caller: 'owner',
      });
      expect(() => parseTraderArgs(['signals-unmute', '--limit', '5'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals-unmute', 'positional'], fixedNow)).toThrow(RangeError);
    });

    it('3. the four live commands parse, with their venue rule', () => {
      expect(parseTraderArgs(['live'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['live', '--venue', 'demo', '--limit', '5'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live', venue: 'demo', limit: 5 },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['live', '--venue', 'demo', '--trade', 'abc-123'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live', venue: 'demo', tradeId: 'abc-123' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(() => parseTraderArgs(['live', '--trade', 'bad id!'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live-halt', '--trade', 'abc'], fixedNow)).toThrow(RangeError);
      expect(parseTraderArgs(['live-halt'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live-halt' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['live-halt', '--venue', 'live'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live-halt', venue: 'live' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['live-flatten', '--venue', 'demo'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live-flatten', venue: 'demo' },
        caller: DEFAULT_CLI_CALLER,
      });
      expect(parseTraderArgs(['live-unhalt', '--venue', 'live'], fixedNow)).toEqual<ParsedCli>({
        command: { name: 'live-unhalt', venue: 'live' },
        caller: DEFAULT_CLI_CALLER,
      });

      // live-flatten and live-unhalt without --venue throw RangeError
      expect(() => parseTraderArgs(['live-flatten'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live-unhalt'], fixedNow)).toThrow(RangeError);

      // --venue paper on any of the four throws RangeError
      expect(() => parseTraderArgs(['live', '--venue', 'paper'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live-halt', '--venue', 'paper'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live-flatten', '--venue', 'paper'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live-unhalt', '--venue', 'paper'], fixedNow)).toThrow(RangeError);

      // --caller live throws RangeError
      expect(() => parseTraderArgs(['status', '--caller', 'live'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live', '--caller', 'live'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['live-halt', '--caller', 'LIVE'], fixedNow)).toThrow(RangeError);
    });
  });

  describe('date forms and caller', () => {
    it('accepts ISO date string (YYYY-MM-DD) read as UTC', () => {
      const parsed = parseTraderArgs(
        ['orders', '--from', '2026-11-15', '--to', '2026-11-16'],
        fixedNow
      );
      expect(parsed.command).toMatchObject({
        fromMs: Date.UTC(2026, 10, 15, 0, 0, 0),
        toMs: Date.UTC(2026, 10, 16, 0, 0, 0),
      });
    });

    it('accepts ISO date-time string read as UTC', () => {
      const parsed = parseTraderArgs(
        ['orders', '--from', '2026-11-15T08:00:00Z', '--to', '2026-11-15T12:00:00Z'],
        fixedNow
      );
      expect(parsed.command).toMatchObject({
        fromMs: Date.UTC(2026, 10, 15, 8, 0, 0),
        toMs: Date.UTC(2026, 10, 15, 12, 0, 0),
      });
    });

    it('accepts whole number epoch milliseconds', () => {
      const parsed = parseTraderArgs(
        ['orders', '--from', '1700000000000', '--to', '1700000050000'],
        fixedNow
      );
      expect(parsed.command).toMatchObject({
        fromMs: 1700000000000,
        toMs: 1700000050000,
      });
    });

    it('uses DEFAULT_CLI_CALLER when --caller is omitted', () => {
      const parsed = parseTraderArgs(['status'], fixedNow);
      expect(parsed.caller).toBe('cli');
      expect(parsed.caller).toBe(DEFAULT_CLI_CALLER);
    });

    it('accepts valid custom caller', () => {
      const parsed = parseTraderArgs(['status', '--caller', 'session.1:ops-user_99'], fixedNow);
      expect(parsed.caller).toBe('session.1:ops-user_99');
    });
  });

  describe('refusals for each rule', () => {
    it('throws RangeError on empty argv', () => {
      expect(() => parseTraderArgs([], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on unknown command', () => {
      expect(() => parseTraderArgs(['unknown_cmd'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on unknown flag for a command', () => {
      expect(() => parseTraderArgs(['status', '--unknown'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['account', '--book', 'control', '--limit', '10'], fixedNow)).toThrow(
        RangeError
      );
    });

    it('throws RangeError on flag without value', () => {
      expect(() => parseTraderArgs(['status', '--caller'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['account', '--book'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['account', '--book', '--caller', 'ops'], fixedNow)).toThrow(
        RangeError
      );
    });

    it('throws RangeError on repeated flag', () => {
      expect(() =>
        parseTraderArgs(['account', '--book', 'control', '--book', 'p1a'], fixedNow)
      ).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'a', '--caller', 'b'], fixedNow)).toThrow(
        RangeError
      );
    });

    it('throws RangeError on bad book', () => {
      expect(() => parseTraderArgs(['account', '--book', 'bogus'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['positions', '--book', 'invalid'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on a position status given to orders', () => {
      expect(() =>
        parseTraderArgs(['orders', '--status', 'open'], fixedNow)
      ).toThrow(RangeError);
      expect(() =>
        parseTraderArgs(['orders', '--status', 'closed'], fixedNow)
      ).toThrow(RangeError);
    });

    it('throws RangeError on an order status given to positions', () => {
      expect(() =>
        parseTraderArgs(['positions', '--status', 'resting'], fixedNow)
      ).toThrow(RangeError);
      expect(() =>
        parseTraderArgs(['positions', '--status', 'filled'], fixedNow)
      ).toThrow(RangeError);
    });

    it('throws RangeError on lower-case symbol', () => {
      expect(() => parseTraderArgs(['scores', '--symbol', 'btcusdt'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['evaluate', 'btcusdt'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on a 129-character order id', () => {
      const longId = 'a'.repeat(129);
      expect(() => parseTraderArgs(['explain', longId], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on --to not after --from', () => {
      // --to equal to --from
      expect(() =>
        parseTraderArgs(['orders', '--from', '1000', '--to', '1000'], fixedNow)
      ).toThrow(RangeError);
      // --to before --from
      expect(() =>
        parseTraderArgs(['orders', '--from', '2000', '--to', '1000'], fixedNow)
      ).toThrow(RangeError);
    });

    it('throws RangeError on performance without --from', () => {
      expect(() => parseTraderArgs(['performance', '--book', 'control'], fixedNow)).toThrow(
        RangeError
      );
    });

    it('throws RangeError on performance without --book', () => {
      expect(() => parseTraderArgs(['performance', '--from', '1000'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on limit 0 and 1001', () => {
      expect(() => parseTraderArgs(['positions', '--limit', '0'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['positions', '--limit', '1001'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on caller engine in any case', () => {
      expect(() => parseTraderArgs(['status', '--caller', 'engine'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'Engine'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'ENGINE'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on caller api in any case', () => {
      expect(() => parseTraderArgs(['status', '--caller', 'api'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'Api'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'API'], fixedNow)).toThrow(RangeError);
    });

    it('throws RangeError on caller with a space', () => {
      expect(() => parseTraderArgs(['status', '--caller', 'user 1'], fixedNow)).toThrow(RangeError);
    });

    it('1. demo refusals: limit 0, limit 1001, book flag, positional argument, from later than to', () => {
      expect(() => parseTraderArgs(['demo', '--limit', '0'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo', '--limit', '1001'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo', '--book', 'control'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo', 'positional'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo', '--from', '2026-11-16', '--to', '2026-11-01'], fixedNow)).toThrow(RangeError);
    });

    it('3. --caller demo and --caller DEMO throw a RangeError for any command', () => {
      expect(() => parseTraderArgs(['status', '--caller', 'demo'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'Demo'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'DEMO'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo', '--caller', 'demo'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo', '--caller', 'DEMO'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-halt', '--caller', 'demo'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-halt', '--caller', 'DEMO'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-unhalt', '--caller', 'demo'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-unhalt', '--caller', 'DEMO'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-flatten', '--caller', 'demo'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['demo-flatten', '--caller', 'DEMO'], fixedNow)).toThrow(RangeError);
    });

    it('--caller signals and --caller SIGNALS throw a RangeError for any command', () => {
      expect(() => parseTraderArgs(['status', '--caller', 'signals'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'SIGNALS'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['status', '--caller', 'Signals'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals', '--caller', 'signals'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals', '--caller', 'SIGNALS'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals-mute', '--caller', 'signals'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals-mute', '--caller', 'SIGNALS'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals-unmute', '--caller', 'signals'], fixedNow)).toThrow(RangeError);
      expect(() => parseTraderArgs(['signals-unmute', '--caller', 'SIGNALS'], fixedNow)).toThrow(RangeError);
    });
  });

  describe('TRADER_USAGE', () => {
    it('lists every command with its flags, one line each', () => {
      const lines = TRADER_USAGE.trim().split('\n');
      expect(lines).toHaveLength(29);
      for (const line of lines) {
        expect(line.startsWith('trader.ts ')).toBe(true);
      }
    });
  });

  describe('pairs', () => {
    it('parses the signal and an optional span, and refuses an unknown signal or a span that ends first', () => {
      expect(parseTraderArgs(['pairs', '--signal', 't80'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 't80' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 'pc90'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 'pc90' }, caller: 'cli' });
      expect(parseTraderArgs(['account', '--book', 'pc90d'], fixedNow)).toEqual({ command: { name: 'account', book: 'pc90d' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 'mt90'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 'mt90' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 'stf'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 'stf' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 't80x'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 't80x' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 'pc90p'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 'pc90p' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 't80ep'], fixedNow)).toEqual({ command: { name: 'pairs', signal: 't80ep' }, caller: 'cli' });
      expect(parseTraderArgs(['account', '--book', 'stfd'], fixedNow)).toEqual({ command: { name: 'account', book: 'stfd' }, caller: 'cli' });
      expect(parseTraderArgs(['positions', '--book', 'stf'], fixedNow)).toMatchObject({ command: { name: 'positions', book: 'stf' } });
      // The usage names every signal and every book the parser takes.
      expect(TRADER_USAGE).toContain(`pairs --signal <${Object.keys(PAIR_SIGNALS).join('|')}>`);
      expect(TRADER_USAGE).toContain('--book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep>');
      expect(TRADER_USAGE).toContain(`--book <${TRADER_BOOKS.join('|')}>`);
      expect(parseTraderArgs(['account', '--book', 'mt90d'], fixedNow)).toEqual({ command: { name: 'account', book: 'mt90d' }, caller: 'cli' });
      expect(parseTraderArgs(['pairs', '--signal', 't80', '--from', '2026-11-18', '--to', '2026-11-25'], fixedNow).command).toEqual({
        name: 'pairs',
        signal: 't80',
        fromMs: Date.UTC(2026, 10, 18),
        toMs: Date.UTC(2026, 10, 25),
      });
      expect(() => parseTraderArgs(['pairs'], fixedNow)).toThrow('pairs command requires --signal');
      expect(() => parseTraderArgs(['pairs', '--signal', 'p1a'], fixedNow)).toThrow('--signal must be one of t80, pc90, mt90, stf, t80t, t80e, t80x, pc90p, t80ep');
      expect(() => parseTraderArgs(['pairs', '--signal', 'constructor'], fixedNow)).toThrow('--signal must be one of t80, pc90, mt90, stf, t80t, t80e, t80x, pc90p, t80ep');
      expect(() => parseTraderArgs(['pairs', '--signal', 't80', '--from', '2026-11-25', '--to', '2026-11-18'], fixedNow)).toThrow('must be strictly after');
      expect(() => parseTraderArgs(['pairs', '--signal', 't80', '--book', 't80'], fixedNow)).toThrow();
    });

    it('--venue is optional, validated, and leaves the command unchanged without it', () => {
      expect(parseTraderArgs(['pairs', '--signal', 't80x', '--venue', 'demo'], fixedNow).command).toEqual({ name: 'pairs', signal: 't80x', venue: 'demo' });
      expect(parseTraderArgs(['pairs', '--signal', 't80x'], fixedNow).command).toEqual({ name: 'pairs', signal: 't80x' });
      expect(() => parseTraderArgs(['pairs', '--signal', 't80x', '--venue', 'paper'], fixedNow)).toThrow(RangeError);
      expect(TRADER_USAGE).toContain('[--to <time>] [--venue demo|live]');
    });
  });
});
