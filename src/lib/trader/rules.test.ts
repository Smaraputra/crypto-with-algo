import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  CONTROL_RULE,
  controlEntries,
  controlExits,
  type RuleOpenPosition,
  type RuleScore,
} from './rules';

describe('trader rules: control rule', () => {
  const barT = Date.UTC(2026, 10, 16, 0);
  const barMs = 14_400_000;
  const barClose = barT + barMs;

  it('has expected CONTROL_RULE default configuration values', () => {
    expect(CONTROL_RULE.kind).toBe('threshold');
    expect(CONTROL_RULE.threshold).toBe(28);
    expect(CONTROL_RULE.holdBars).toBe(4);
    expect(CONTROL_RULE.sizeFraction).toBe(0.1);
    expect(CONTROL_RULE.interval).toBe('4h');
    expect(CONTROL_RULE.book).toBe('control');
    expect(CONTROL_RULE.ruleId).toBe('control-v8-perp-4h');
  });

  it('evaluates 6 coins evaluated 60s after close with nothing open', () => {
    const scores: RuleScore[] = [
      { symbol: 'BTCUSDT', barT, score: 31.2 },
      { symbol: 'ETHUSDT', barT, score: -40 },
      { symbol: 'SOLUSDT', barT, score: 28 },
      { symbol: 'BNBUSDT', barT, score: -28 },
      { symbol: 'ADAUSDT', barT, score: 12 },
      { symbol: 'DOGEUSDT', barT, score: null },
    ];

    const decision = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 60_000,
      scores,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision.intents).toHaveLength(2);

    const [longIntent, shortIntent] = decision.intents;
    expect(longIntent).toEqual({
      kind: 'enter',
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: barT,
      score: 31.2,
      timeStopAt: barT + 5 * barMs,
      reason: 'v8 composite on perp 4h bars 31.20 above +28',
    });

    expect(shortIntent).toEqual({
      kind: 'enter',
      ruleId: 'control-v8-perp-4h',
      symbol: 'ETHUSDT',
      side: 'short',
      orderType: 'market',
      signalBarT: barT,
      score: -40,
      timeStopAt: barT + 5 * barMs,
      reason: 'v8 composite on perp 4h bars -40.00 below -28',
    });

    expect(decision.skips).toHaveLength(4);
    const insideThresholdSkips = decision.skips.filter(
      (s) => s.reason === 'inside_threshold'
    );
    const noScoreSkips = decision.skips.filter((s) => s.reason === 'no_score');
    expect(insideThresholdSkips).toHaveLength(3);
    expect(noScoreSkips).toHaveLength(1);
  });

  it('skips position_open when a coin has an open position (no reversal)', () => {
    const scores: RuleScore[] = [{ symbol: 'BTCUSDT', barT, score: -50 }];
    const open: RuleOpenPosition[] = [
      {
        positionId: 'pos-1',
        symbol: 'BTCUSDT',
        side: 'long',
        timeStopAt: barT + 5 * barMs,
        exitPending: false,
      },
    ];

    const decision = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 60_000,
      scores,
      open,
      pendingEntrySymbols: [],
    });

    expect(decision.intents).toHaveLength(0);
    expect(decision.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'position_open', score: -50 },
    ]);
  });

  it('skips entry_pending when coin is in pendingEntrySymbols', () => {
    const scores: RuleScore[] = [{ symbol: 'BTCUSDT', barT, score: 50 }];

    const decision = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 60_000,
      scores,
      open: [],
      pendingEntrySymbols: ['BTCUSDT'],
    });

    expect(decision.intents).toHaveLength(0);
    expect(decision.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'entry_pending', score: 50 },
    ]);
  });

  it('skips wrong_bar when barT of the row differs from args.barT', () => {
    const scores: RuleScore[] = [
      { symbol: 'BTCUSDT', barT: barT - barMs, score: 50 },
    ];

    const decision = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 60_000,
      scores,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision.intents).toHaveLength(0);
    expect(decision.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'wrong_bar', score: 50 },
    ]);
  });

  it('judges duplicate symbols once (first row wins)', () => {
    const scores: RuleScore[] = [
      { symbol: 'BTCUSDT', barT, score: 50 },
      { symbol: 'BTCUSDT', barT, score: -50 },
    ];

    const decision = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 60_000,
      scores,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision.intents).toHaveLength(1);
    expect(decision.intents[0].side).toBe('long');
    expect(decision.skips).toHaveLength(0);
  });

  it('handles late evaluation timing boundary conditions', () => {
    const scores: RuleScore[] = [{ symbol: 'BTCUSDT', barT, score: 50 }];

    // Evaluated 601 s after close: no intents, every row late
    const decisionLate = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 601_000,
      scores,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(decisionLate.intents).toHaveLength(0);
    expect(decisionLate.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'late', score: 50 },
    ]);

    // Evaluated exactly 600 s after close: intents are produced
    const decisionExact = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose + 600_000,
      scores,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(decisionExact.intents).toHaveLength(1);
    expect(decisionExact.skips).toHaveLength(0);

    // Evaluated 1 ms before the close: every row late
    const decisionEarly = controlEntries({
      config: CONTROL_RULE,
      barT,
      now: barClose - 1,
      scores,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(decisionEarly.intents).toHaveLength(0);
    expect(decisionEarly.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'late', score: 50 },
    ]);
  });

  it('throws RangeError on invalid now or threshold', () => {
    expect(() =>
      controlEntries({
        config: CONTROL_RULE,
        barT,
        now: Number.NaN,
        scores: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      controlEntries({
        config: { ...CONTROL_RULE, threshold: 0 },
        barT,
        now: barClose + 1000,
        scores: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);
  });

  describe('controlExits', () => {
    it('throws RangeError when now is not finite', () => {
      expect(() =>
        controlExits({
          config: CONTROL_RULE,
          now: Number.NaN,
          open: [],
        })
      ).toThrow(RangeError);
    });

    it('generates exit intents for reached time stop with no exit pending', () => {
      const now = barClose + 1000;
      const positions: RuleOpenPosition[] = [
        {
          positionId: 'pos-reached',
          symbol: 'BTCUSDT',
          side: 'long',
          timeStopAt: now,
          exitPending: false,
        },
        {
          positionId: 'pos-future',
          symbol: 'ETHUSDT',
          side: 'short',
          timeStopAt: now + 1,
          exitPending: false,
        },
        {
          positionId: 'pos-no-stop',
          symbol: 'SOLUSDT',
          side: 'long',
          timeStopAt: null,
          exitPending: false,
        },
        {
          positionId: 'pos-pending',
          symbol: 'BNBUSDT',
          side: 'long',
          timeStopAt: now - 1000,
          exitPending: true,
        },
      ];

      const exits = controlExits({
        config: CONTROL_RULE,
        now,
        open: positions,
      });

      expect(exits).toHaveLength(1);
      expect(exits[0]).toEqual({
        kind: 'exit',
        ruleId: 'control-v8-perp-4h',
        symbol: 'BTCUSDT',
        positionId: 'pos-reached',
        orderType: 'market',
        reason: 'time stop reached',
      });
      expect(exits[0].orderType).toBe('market');
    });
  });

  describe('source check', () => {
    it('does not contain buildOperatorFlatten and does not import from ./risk', () => {
      const srcPath = path.resolve(process.cwd(), 'src/lib/trader/rules.ts');
      const src = fs.readFileSync(srcPath, 'utf8');

      expect(src).not.toContain('buildOperatorFlatten');
      expect(src).not.toContain('./risk');
      expect(src).not.toMatch(/from\s+['"].*\/risk['"]/);
    });
  });
});
