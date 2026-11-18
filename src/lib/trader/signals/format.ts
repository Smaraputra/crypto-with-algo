import type {
  SignalLevelKey,
  SignalRule,
  SignalTouches,
  TraderSignalRecord,
} from './types';
import { SIGNAL_RULES } from './types';
import { formatSignalPrice } from './levels';
import { pairLabel } from './plan';
import type { SignalRecord } from './record';

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

function formatUtc(ms: number): string {
  const d = new Date(ms);
  const yyyy = d.getUTCFullYear();
  const mm = pad2(d.getUTCMonth() + 1);
  const dd = pad2(d.getUTCDate());
  const hh = pad2(d.getUTCHours());
  const min = pad2(d.getUTCMinutes());
  return `${yyyy}-${mm}-${dd} ${hh}:${min} UTC`;
}

function formatUtcTime(ms: number): string {
  const d = new Date(ms);
  const hh = pad2(d.getUTCHours());
  const min = pad2(d.getUTCMinutes());
  return `${hh}:${min}`;
}

/** A signed figure. A value that rounds to zero carries no sign. */
function signed(value: number, digits: number): string {
  const text = value.toFixed(digits);
  if (Number(text) === 0) {
    return (0).toFixed(digits);
  }
  return value > 0 ? `+${text}` : text;
}

function formatPct(fraction: number): string {
  return `${signed(fraction * 100, 2)}%`;
}

function formatSignedUsdt(amount: number): string {
  return `${signed(amount, 2)} USDT`;
}

/** What follows the entry price of a managed signal: how the entry filled. */
function entryKindSuffix(managed: TraderSignalRecord['managed'] | undefined): string {
  switch (managed?.entryKind) {
    case 'limit':
      return ' (limit fill)';
    case 'fallback':
      return ' (market after the limit did not fill)';
    case 'reentry':
      return ' (market after the earlier position closed)';
    default:
      return '';
  }
}

/** The real stop of a managed signal, with its distance from the entry (below it for a long, above it for a short). */
function realStopLine(
  signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'managed'>
): string {
  const stop = signal.managed?.stopPrice ?? null;
  if (stop === null) {
    return 'Stop (real): not set';
  }
  const pct = (Math.abs(stop / signal.entryPrice - 1) * 100).toFixed(2);
  const sign = signal.side === 'long' ? '-' : '+';
  return `Stop (real): ${formatSignalPrice(signal.symbol, stop)} (${sign}${pct}%)`;
}

/** The line that names the rule: in every signal, and first in every reply. */
function ruleLine(rule: Pick<SignalRule, 'tag'>): string {
  return `RULE: ${rule.tag}`;
}

export function formatSignalMessage(input: {
  signal: Pick<
    TraderSignalRecord,
    'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
  >;
  /** The rule that made the entry: its tag, its status line and whether its book is managed (a real stop, limit fills). */
  rule: Pick<SignalRule, 'tag' | 'statusLine' | 'managed'>;
  /** Minutes since the entry, used only when postable is 'late'. */
  lateMinutes: number;
  maxChars: number;
}): string {
  const { signal, rule, lateMinutes, maxChars } = input;
  const direction = signal.side === 'long' ? 'Long' : 'Short';

  function buildWithReasons(lines: string[]): string {
    const parts: string[] = [];
    if (signal.postable === 'late') {
      parts.push(`LATE: entry was ${lateMinutes} min ago`);
      parts.push('');
    }
    parts.push('SIGNAL');
    parts.push('');
    parts.push(ruleLine(rule));
    parts.push(`PAIR: ${pairLabel(signal.symbol)}`);
    parts.push(`DIRECTION: ${direction}`);
    const managed = rule.managed;
    parts.push(
      `Entry Price: ${formatSignalPrice(signal.symbol, signal.entryPrice)}${managed ? entryKindSuffix(signal.managed) : ''}`
    );
    if (managed) {
      parts.push(realStopLine(signal));
    }

    if (signal.levels !== null) {
      const overlay = managed ? ' (overlay)' : '';
      parts.push(
        `TP1: ${formatSignalPrice(signal.symbol, signal.levels.tp1)} (+${(signal.levels.tp1Pct * 100).toFixed(2)}%)${overlay}`
      );
      parts.push(
        `TP2: ${formatSignalPrice(signal.symbol, signal.levels.tp2)} (+${(signal.levels.tp2Pct * 100).toFixed(2)}%)${overlay}`
      );
      if (!managed) {
        parts.push(
          `SL1: ${formatSignalPrice(signal.symbol, signal.levels.sl1)} (-${(signal.levels.sl1Pct * 100).toFixed(2)}%)`
        );
        const floorSuffix = signal.levels.flooredOrCapped ? ' (floor)' : '';
        parts.push(
          `SL2: ${formatSignalPrice(signal.symbol, signal.levels.sl2)} (-${(signal.levels.sl2Pct * 100).toFixed(2)}%)${floorSuffix}`
        );
      }
    } else {
      parts.push('Levels: unavailable (the bars could not be read)');
    }

    parts.push('');
    parts.push('Reason');
    for (const r of lines) {
      parts.push(`- ${r}`);
    }

    parts.push('');
    if (managed) {
      parts.push(
        signal.side === 'long'
          ? 'Exit: at a 4h close with the trend reading below its 60th percentile or at or below 0'
          : 'Exit: at a 4h close with the trend reading above its 40th percentile or at or above 0'
      );
      parts.push(
        signal.timeStopAt !== null
          ? `Time limit: ${formatUtc(signal.timeStopAt)} (the exit starts here at the latest)`
          : 'Time limit: not set'
      );
    } else if (signal.timeStopAt !== null) {
      parts.push(`Time stop: ${formatUtc(signal.timeStopAt)} (the paper trade exits here)`);
    } else {
      parts.push('Time stop: not set');
    }
    parts.push(rule.statusLine);

    return parts.join('\n');
  }

  const initialReasons =
    signal.reasons?.lines && signal.reasons.lines.length > 0
      ? [...signal.reasons.lines]
      : ['(no reason recorded)'];

  const currentReasons = [...initialReasons];
  let msg = buildWithReasons(currentReasons);
  if (msg.length <= maxChars) {
    return msg;
  }

  while (currentReasons.length > 1) {
    currentReasons.pop();
    msg = buildWithReasons(currentReasons);
    if (msg.length <= maxChars) {
      return msg;
    }
  }

  const firstReason = currentReasons[0];
  let low = 0;
  let high = firstReason.length;
  let bestReason = '';
  while (low <= high) {
    const mid = Math.floor((low + high) / 2);
    const candidateReason = firstReason.slice(0, mid) + '...';
    const candidateMsg = buildWithReasons([candidateReason]);
    if (candidateMsg.length <= maxChars) {
      bestReason = candidateReason;
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }

  return buildWithReasons([bestReason]);
}

export function formatTouchMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'levels'>;
  rule: Pick<SignalRule, 'tag'>;
  newlyTouched: readonly SignalLevelKey[];
  touches: SignalTouches;
  /** Close time of the bar that touched. Used for a level whose own time is missing from `touches`. */
  at: number;
}): string {
  const { signal, rule, newlyTouched, touches, at } = input;
  const lines: string[] = [ruleLine(rule)];

  const direction = signal.side === 'long' ? 'Long' : 'Short';
  lines.push(`${pairLabel(signal.symbol)} ${direction}, entry ${formatSignalPrice(signal.symbol, signal.entryPrice)}`);

  const stops = newlyTouched.filter((k) => k.startsWith('sl'));
  const targets = newlyTouched.filter((k) => k.startsWith('tp'));
  const ordered = [...stops, ...targets];

  for (const key of ordered) {
    const upper = key.toUpperCase();
    if (signal.levels !== null) {
      let price = 0;
      let pct = '';
      if (key === 'tp1') {
        price = signal.levels.tp1;
        pct = `+${(signal.levels.tp1Pct * 100).toFixed(2)}%`;
      } else if (key === 'tp2') {
        price = signal.levels.tp2;
        pct = `+${(signal.levels.tp2Pct * 100).toFixed(2)}%`;
      } else if (key === 'sl1') {
        price = signal.levels.sl1;
        pct = `-${(signal.levels.sl1Pct * 100).toFixed(2)}%`;
      } else if (key === 'sl2') {
        price = signal.levels.sl2;
        pct = `-${(signal.levels.sl2Pct * 100).toFixed(2)}%`;
      }
      // Each level carries its own time: one message can report levels touched in different minutes.
      const ownTime = touches[`${key}T`];
      lines.push(
        `${upper} touched: ${formatSignalPrice(signal.symbol, price)} (${pct}) at ${formatUtc(ownTime ?? at)}`
      );
    }
  }

  const hasAmbiguous = newlyTouched.some((k) => touches.ambiguous.includes(k));
  if (hasAmbiguous) {
    lines.push('A target and a stop were touched inside one minute bar. Their order is not known, the stop is counted first.');
  }

  const hasTarget = newlyTouched.some((k) => k.startsWith('tp'));
  const hasStop = newlyTouched.some((k) => k.startsWith('sl'));
  if (hasTarget && hasStop) {
    lines.push('Overlay levels. The paper trade has no target and no stop and is still open.');
  } else if (hasTarget) {
    lines.push('Overlay level. The paper trade has no target and is still open.');
  } else {
    lines.push('Overlay level. The paper trade has no stop and is still open.');
  }

  return lines.join('\n');
}

export function formatDemoEntryMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice'>;
  rule: Pick<SignalRule, 'tag'>;
  demoAvg: number;
  gapBps: number | null;
}): string {
  const { signal, rule, demoAvg, gapBps } = input;
  const direction = signal.side === 'long' ? 'Long' : 'Short';
  const gapPart = gapBps !== null ? `gap ${signed(gapBps, 1)} bps` : 'gap n/a';

  return [
    ruleLine(rule),
    `${pairLabel(signal.symbol)} ${direction}, entry ${formatSignalPrice(signal.symbol, signal.entryPrice)}`,
    `Demo venue fill: ${formatSignalPrice(signal.symbol, demoAvg)} (paper ${formatSignalPrice(signal.symbol, signal.entryPrice)}, ${gapPart})`,
  ].join('\n');
}

export function formatCloseMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'levels' | 'touches' | 'closed' | 'demo'>;
  rule: Pick<SignalRule, 'tag' | 'managed'>;
  /** The running record of the closed signals of this rule only. */
  record: SignalRecord;
}): string {
  const { signal, rule, record } = input;
  const lines: string[] = [ruleLine(rule)];

  const direction = signal.side === 'long' ? 'Long' : 'Short';
  lines.push(`${pairLabel(signal.symbol)} ${direction}, entry ${formatSignalPrice(signal.symbol, signal.entryPrice)}`);

  const exitPrice = signal.closed?.exitPrice ?? 0;
  const exitT = signal.closed?.exitT ?? 0;
  const exitReason = signal.closed?.exitReason || 'no reason recorded';
  const exitKind = rule.managed ? signal.closed?.exitKind ?? null : null;
  const exitKindSuffix = exitKind === 'limit' ? ' (limit fill)' : exitKind === 'market' ? ' (market)' : '';
  lines.push(`CLOSED at ${formatSignalPrice(signal.symbol, exitPrice)} on ${formatUtc(exitT)} (${exitReason})${exitKindSuffix}`);

  const grossPct = signal.closed?.grossPct ?? 0;
  const realisedPnl = signal.closed?.realisedPnl ?? 0;
  lines.push(`Paper result: ${formatPct(grossPct)} before costs, ${formatSignedUsdt(realisedPnl)} after fees and funding`);

  if (signal.demo.exitAvg !== null && Number.isFinite(signal.demo.exitAvg) && signal.demo.exitAvg > 0) {
    lines.push(`Demo venue exit: ${formatSignalPrice(signal.symbol, signal.demo.exitAvg)}`);
  }

  const touchedList: Array<{ key: SignalLevelKey; time: number; label: string }> = [];
  const t = signal.touches;
  if (t.tp1T !== null) touchedList.push({ key: 'tp1', time: t.tp1T, label: 'TP1' });
  if (t.tp2T !== null) touchedList.push({ key: 'tp2', time: t.tp2T, label: 'TP2' });
  // A managed book has a real stop in place of SL1 and SL2, so only its targets are listed.
  if (!rule.managed) {
    if (t.sl1T !== null) touchedList.push({ key: 'sl1', time: t.sl1T, label: 'SL1' });
    if (t.sl2T !== null) touchedList.push({ key: 'sl2', time: t.sl2T, label: 'SL2' });
  }

  if (touchedList.length === 0) {
    lines.push('Levels touched: none');
  } else {
    const keyOrder: Record<SignalLevelKey, number> = { sl1: 0, sl2: 1, tp1: 2, tp2: 3 };
    touchedList.sort((a, b) => {
      if (a.time !== b.time) return a.time - b.time;
      return keyOrder[a.key] - keyOrder[b.key];
    });

    const formattedTouched = touchedList.map((item) => {
      // A managed book lists only its targets, so the order against an overlay stop means nothing there.
      const isAmbiguous = !rule.managed && t.ambiguous.includes(item.key);
      const unknownSuffix = isAmbiguous ? ' (order unknown)' : '';
      return `${item.label} ${formatUtcTime(item.time)}${unknownSuffix}`;
    });

    lines.push(`Levels touched: ${formattedTouched.join(', ')}`);
  }

  const meanText = record.meanGrossPct !== null ? formatPct(record.meanGrossPct) : 'n/a';
  if (rule.managed) {
    lines.push(`Record (${rule.tag}): ${record.closed} closed. Mean paper result ${meanText} before costs.`);
  } else {
    lines.push(
      `Record (${rule.tag}): ${record.closed} closed. First touch TP1 ${record.firstTarget}, SL1 ${record.firstStop}, neither ${record.firstNeither}. Touched TP1 ${record.touched.tp1}, TP2 ${record.touched.tp2}, SL1 ${record.touched.sl1}, SL2 ${record.touched.sl2}. Mean paper result ${meanText} before costs.`
    );
  }
  lines.push('Descriptive record. It validates nothing, and a touch count is not a result.');

  return lines.join('\n');
}

export function formatLegendMessage(): string {
  return [
    'LEGEND',
    '',
    'Every SIGNAL is an entry one of three paper rules just made on a USDT perpetual. Its RULE line says which.',
    'CONTROL: the v8 score of the closed 4h bar was above +28 (Long) or below -28 (Short).',
    "P1-A: the v8 trend reading of the closed 4h bar was above the coin's own 90th percentile of the last 180 days and above 0 (Long), or below its 10th percentile and below 0 (Short).",
    "P1-A failed its pre-registered test: +2.2 bps of equity a day on history, t 0.70, not distinguishable from zero, and negative once hedged. It runs by the owner's override. CONTROL lost in every view of the same test.",
    "T80-DYN: the v8 trend reading of the closed 4h bar was above the coin's own 80th percentile of the last 180 days and above 0 (Long), or below its 20th and below 0 (Short). It loosens the cutoffs of P1-A, has no test behind it and validates nothing. It enters by a post-only limit at the bar's close or the touch, whichever is the better price, and goes to market when the limit is rejected or has not filled in 15 minutes. Its stop is real, 2u from the fill (at least 0.5%, at most 25%), and closes at market. It exits at a 4h close where the reading is back inside its 60th (Long) or 40th (Short) percentile or has crossed 0, and after about 24 hours at the latest, by a limit at the touch that goes to market after 15 minutes. A twin trades the same signal with market orders, no stop and a 16 hour exit in its own book and does not post.",
    'Each rule holds one position per coin at most, in its own paper book. Several rules can hold the same coin, also in opposite directions.',
    'Entry Price is the paper fill.',
    "u is the coin's median 4h true range over the last 1000 bars.",
    'SL1 = 1u (tight stop), SL2 = 2u (hard stop), TP1 = 2u, TP2 = 4u.',
    'The levels are an overlay. CONTROL and P1-A have no target or stop of their own and each exits at its time stop, about 16 hours after the entry. T80-DYN shows TP1 and TP2 as an overlay and its real stop in place of SL1 and SL2.',
    'Only CONTROL is repeated on the demo venue, so only its signals get a demo fill line.',
    'Replies under a signal report each level touched (for T80-DYN only TP1 and TP2) and how the paper trade closed. A record counts the closed signals of its own rule.',
    'No rule here is validated. This channel is a record, not advice.',
  ].join('\n');
}

export function formatTestMessage(nowMs: number): string {
  const sampleSignal: Pick<
    TraderSignalRecord,
    'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
  > = {
    symbol: 'XRPUSDT',
    side: 'long',
    entryPrice: 0.9712,
    entryT: nowMs,
    timeStopAt: nowMs + 16 * 3_600_000,
    levels: {
      unitPct: 0.01,
      sl1Pct: 0.01,
      sl2Pct: 0.02,
      tp1Pct: 0.02,
      tp2Pct: 0.04,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.0001,
      tp1: 0.9906,
      tp2: 1.01,
      sl1: 0.9615,
      sl2: 0.9518,
    },
    reasons: {
      lines: [
        'v8 composite on perp 4h bars 31.20 above +28',
        'Trend +44.0: Price above SMA50 & SMA200, golden cross',
      ],
      source: 'recomputed',
      parityOk: true,
      dScore: 0,
    },
    postable: 'normal',
    managed: null,
  };

  const signalText = formatSignalMessage({
    signal: sampleSignal,
    rule: SIGNAL_RULES[0],
    lateMinutes: 0,
    maxChars: 4096,
  });

  return [
    'TEST, NOT A SIGNAL',
    `Sent by an operator at ${formatUtc(nowMs)} to check the channel.`,
    '',
    signalText,
  ].join('\n');
}
