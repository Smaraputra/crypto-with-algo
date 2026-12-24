import type {
  SignalDirectionExitWords,
  SignalExitWords,
  SignalLevelKey,
  SignalRule,
  SignalSide,
  SignalTouches,
  TraderSignalRecord,
} from './types';
import { SIGNAL_RULES, isDirectionExit } from './types';
import { formatSignalPrice } from './levels';
import { pairLabel } from './plan';
import type { SignalRecord } from './record';
import { PROTECTIVE_STOP_REASON, TAKE_PROFIT_REASON, TIME_STOP_REASON, TRAILING_STOP_REASON } from '@/lib/trader/rules';
import { DIRECTION_EXIT_PREFIX } from '@/lib/trader/rules-flip';
import type { LiveTradeFigures } from '@/lib/trader/live/figures';
import { LIVE_CLOSE_CAUSE_WORDS } from '@/lib/trader/live/figures';
import { LIVE_BOOKS } from '@/lib/trader/live/types';
import type { LiveCloseCause, LiveEndReason, LiveVenue } from '@/lib/trader/live/types';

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

/** The real distance from the entry price to a level's own price, in percent with two decimals, unsigned. */
function distancePct(levelPrice: number, entryPrice: number): string {
  return (Math.abs(levelPrice / entryPrice - 1) * 100).toFixed(2);
}

/** Percent text of a level: the real distance from the entry, with the sign of its kind. */
function levelPct(sign: '+' | '-', levelPrice: number, entryPrice: number): string {
  return `${sign}${distancePct(levelPrice, entryPrice)}%`;
}

/**
 * What follows the entry price of a managed signal: how the entry filled. For a market fallback the
 * words after the first '; ' of the first stored reason line say why the limit order did not fill.
 */
function entryKindSuffix(
  managed: TraderSignalRecord['managed'] | undefined,
  firstReason: string | undefined
): string {
  switch (managed?.entryKind) {
    case 'limit':
      return ' (limit fill)';
    case 'fallback': {
      const semi = firstReason === undefined ? -1 : firstReason.indexOf('; ');
      const words = semi === -1 || firstReason === undefined ? '' : firstReason.slice(semi + 2);
      if (words.startsWith('market after the limit was rejected')) {
        return ' (market, limit rejected)';
      }
      const rested = /^market after the limit rested (\d+) min unfilled/.exec(words);
      if (rested) {
        return ` (market, limit unfilled after ${rested[1]} min)`;
      }
      return ' (market, limit did not fill)';
    }
    case 'reentry':
      return ' (market re-entry)';
    default:
      return '';
  }
}

/** The real stop of a managed signal, with its distance from the entry (always a minus sign). */
function realStopLine(
  signal: Pick<TraderSignalRecord, 'symbol' | 'entryPrice' | 'managed'>
): string {
  const stop = signal.managed?.stopPrice ?? null;
  if (stop === null) {
    return '🛑 Stop: not set';
  }
  return `🛑 Stop: ${formatSignalPrice(signal.symbol, stop)} (${levelPct('-', stop, signal.entryPrice)})`;
}

/** The real take-profit of a signal whose book has one (engine version 9), or null. */
function targetOf(signal: Partial<Pick<TraderSignalRecord, 'managed'>>): number | null {
  const target = signal.managed?.targetPrice;
  return typeof target === 'number' ? target : null;
}

/**
 * Marks a level that is shown but not traded (owner 2026-12-24): a touch of it closes nothing. A real stop
 * and a real take-profit have their own lines and never carry it.
 */
const NOT_TRADED = ' (not traded)';

/** The line that names the rule: in every signal, and first in every reply. */
function ruleLine(rule: Pick<SignalRule, 'tag'>): string {
  return `RULE: ${rule.tag}`;
}

/** 60 is '60th', 41 '41st', 12 '12th'. */
function ordinal(n: number): string {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 13) {
    return `${n}th`;
  }
  const suffix = n % 10 === 1 ? 'st' : n % 10 === 2 ? 'nd' : n % 10 === 3 ? 'rd' : 'th';
  return `${n}${suffix}`;
}

/** The exit line. A managed rule's line states its own information exit: the reading it watches and the percentile of its side. */
function exitLine(
  rule: Pick<SignalRule, 'managed' | 'exit'>,
  side: SignalSide,
  timeStopAt: number | null
): string {
  if (!rule.managed) {
    if (timeStopAt !== null) {
      return `⏰ Exit: ${formatUtc(timeStopAt)} (time stop)`;
    }
    return '⏰ Exit: time stop not set';
  }
  const exit = rule.exit;
  if (exit === null) {
    // A managed rule without an information exit leaves at its time limit (or its stop).
    return timeStopAt !== null ? `⏰ Exit: by ${formatUtc(timeStopAt)} at the latest` : '⏰ Exit: time limit not set';
  }
  const trigger = isDirectionExit(exit)
    ? `at a 4h close when ${exit.direction} turns ${side === 'long' ? 'down' : 'up'}`
    : side === 'long'
      ? `at a 4h close when the ${exit.reading} falls below its ${ordinal(exit.upperPct)} percentile or to 0`
      : `at a 4h close when the ${exit.reading} rises above its ${ordinal(exit.lowerPct)} percentile or to 0`;
  const limit =
    timeStopAt !== null
      ? `, by ${formatUtc(timeStopAt)} at the latest`
      : ', time limit not set';
  return `⏰ Exit: ${trigger}${limit}`;
}

export function formatSignalMessage(input: {
  signal: Pick<
    TraderSignalRecord,
    'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
  >;
  /** The rule that made the entry: its tag, its description, whether its book is managed (a real stop, limit fills) and its information exit. */
  rule: Pick<SignalRule, 'tag' | 'description' | 'managed' | 'exit'>;
  /** Minutes since the entry, used only when postable is 'late'. */
  lateMinutes: number;
  maxChars: number;
}): string {
  const { signal, rule, lateMinutes, maxChars } = input;
  const direction = signal.side === 'long' ? 'Long' : 'Short';
  const managed = rule.managed;

  function buildWithReasons(lines: string[]): string {
    const parts: string[] = [];
    if (signal.postable === 'late') {
      parts.push(`⏳ LATE: entry was ${lateMinutes} min ago`);
      parts.push('');
    }
    parts.push('🔔 SIGNAL');
    parts.push('');
    parts.push(ruleLine(rule));
    parts.push(`DESCRIPTION: ${rule.description}`);
    parts.push(`PAIR: ${pairLabel(signal.symbol)}`);
    parts.push(`DIRECTION: ${signal.side === 'long' ? '🟢' : '🔴'} ${direction}`);
    parts.push(
      `Entry Price: ${formatSignalPrice(signal.symbol, signal.entryPrice)}${managed ? entryKindSuffix(signal.managed, signal.reasons?.lines?.[0]) : ''}`
    );
    if (managed) {
      parts.push(realStopLine(signal));
    }

    const target = targetOf(signal);
    if (target !== null) {
      // A real take-profit replaces the overlay TP1 and TP2.
      parts.push(`🎯 Target: ${formatSignalPrice(signal.symbol, target)} (${levelPct('+', target, signal.entryPrice)})`);
    } else if (signal.levels !== null) {
      const entry = signal.entryPrice;
      parts.push(
        `🎯 TP1${NOT_TRADED}: ${formatSignalPrice(signal.symbol, signal.levels.tp1)} (${levelPct('+', signal.levels.tp1, entry)})`
      );
      parts.push(
        `🎯 TP2${NOT_TRADED}: ${formatSignalPrice(signal.symbol, signal.levels.tp2)} (${levelPct('+', signal.levels.tp2, entry)})`
      );
      if (!managed) {
        parts.push(
          `🛑 SL1${NOT_TRADED}: ${formatSignalPrice(signal.symbol, signal.levels.sl1)} (${levelPct('-', signal.levels.sl1, entry)})`
        );
        const floorSuffix = signal.levels.flooredOrCapped ? ' (floor)' : '';
        parts.push(
          `🛑 SL2${NOT_TRADED}: ${formatSignalPrice(signal.symbol, signal.levels.sl2)} (${levelPct('-', signal.levels.sl2, entry)})${floorSuffix}`
        );
      }
    } else {
      parts.push('Levels: unavailable (the bars could not be read)');
    }

    parts.push(exitLine(rule, signal.side, signal.timeStopAt));

    parts.push('');
    parts.push('Reason');
    for (const r of lines) {
      parts.push(`- ${r}`);
    }

    return parts.join('\n');
  }

  const rawReasons =
    signal.reasons?.lines && signal.reasons.lines.length > 0
      ? [...signal.reasons.lines]
      : ['(no reason recorded)'];

  // Only a managed book's engine reason carries the entry kind after '; ', and its Entry Price line already says it.
  const semiIdx = managed ? rawReasons[0].indexOf('; ') : -1;
  if (semiIdx !== -1) {
    rawReasons[0] = rawReasons[0].slice(0, semiIdx);
  }

  const currentReasons = [...rawReasons];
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
  signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'levels' | 'timeStopAt'>;
  rule: Pick<SignalRule, 'tag' | 'managed'>;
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
      const entry = signal.entryPrice;
      if (key === 'tp1') {
        price = signal.levels.tp1;
        pct = levelPct('+', price, entry);
      } else if (key === 'tp2') {
        price = signal.levels.tp2;
        pct = levelPct('+', price, entry);
      } else if (key === 'sl1') {
        price = signal.levels.sl1;
        pct = levelPct('-', price, entry);
      } else if (key === 'sl2') {
        price = signal.levels.sl2;
        pct = levelPct('-', price, entry);
      }
      // Each level carries its own time: one message can report levels touched in different minutes.
      const ownTime = touches[`${key}T`];
      lines.push(
        `${key.startsWith('tp') ? '🎯' : '🛑'} ${upper} touched: ${formatSignalPrice(signal.symbol, price)} (${pct}) at ${formatUtc(ownTime ?? at)}`
      );
    }
  }

  const hasAmbiguous = newlyTouched.some((k) => touches.ambiguous.includes(k));
  if (hasAmbiguous) {
    lines.push('TP and SL touched in the same minute, order unknown.');
  }

  // Only levels that are not traded get a reply: a managed book posts no stop touch, a take-profit book no TP touch.
  if (signal.timeStopAt !== null) {
    lines.push(`Not traded, still open, ${rule.managed ? 'time limit' : 'exits'} ${formatUtc(signal.timeStopAt)}`);
  } else {
    lines.push('Not traded, still open');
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
  const price = formatSignalPrice(signal.symbol, demoAvg);

  let fillLine: string;
  if (gapBps === null) {
    fillLine = `🧪 Demo fill: ${price}`;
  } else {
    const rounded = Number(gapBps.toFixed(1));
    if (rounded === 0) {
      fillLine = `🧪 Demo fill: ${price}, same as paper`;
    } else if (rounded < 0) {
      fillLine = `🧪 Demo fill: ${price}, ${Math.abs(gapBps).toFixed(1)} bps better than paper`;
    } else {
      fillLine = `🧪 Demo fill: ${price}, ${gapBps.toFixed(1)} bps worse than paper`;
    }
  }

  return [
    ruleLine(rule),
    `${pairLabel(signal.symbol)} ${direction}, entry ${formatSignalPrice(signal.symbol, signal.entryPrice)}`,
    fillLine,
  ].join('\n');
}

/** The icon of every line that carries the leveraged follower's real figures. Never in the legend. */
const FOLLOWER_ICON = '⚡';

function venueWord(venue: LiveVenue): string {
  return venue === 'live' ? 'Live' : 'Demo';
}

/** A figure with two decimals, or n/a. Never a 0 for a missing value. */
function fixed2(value: number | null): string {
  return value === null ? 'n/a' : value.toFixed(2);
}

/** A price of the signal's pair, or n/a. */
function priceOrNa(symbol: string, price: number | null): string {
  return price === null ? 'n/a' : formatSignalPrice(symbol, price);
}

/** A percent of margin with one decimal. A value that rounds to zero carries no sign. */
function marginPct(value: number | null): string {
  return value === null ? 'n/a' : `${signed(value, 1)}%`;
}

/** 23 is '23', 12.5 is '12.5'. */
function leverageText(leverage: number | null): string {
  return leverage === null ? 'n/a' : String(Number(leverage.toFixed(2)));
}

const FOLLOWER_END_WORDS: Record<LiveEndReason, string> = {
  disabled: 'follower in a dry run',
  stale: 'the entry was too old',
  not_followed: 'the rule is not followed',
  no_stop: 'no stop to size on',
  closed_before_entry: 'the paper position closed first',
  coin_held: 'coin already held',
  over_coin_limit: 'coin limit reached',
  over_daily_cap: 'daily entry cap reached',
  venue_not_flat: 'venue not flat on the coin',
  no_filter: 'no venue filter for the coin',
  not_trading: 'coin not trading',
  no_bracket: 'no leverage bracket',
  no_quote: 'no quote',
  bad_input: 'bad input',
  through_stop: 'price already through the stop',
  stop_too_wide: 'stop too wide',
  no_balance: 'no balance',
  over_bracket: 'size above the leverage bracket',
  below_min_qty: 'below the minimum quantity',
  below_min_notional: 'below the minimum order',
  halted: 'follower halted',
  leverage_refused: 'leverage refused',
  entry_refused: 'entry refused',
  entry_not_placed: 'entry not placed',
  entry_no_fill: 'entry not filled',
};

/** The reply that reports the leveraged follower's real leverage, margin, stop and liquidation. Every number comes from the figures. */
export function formatFollowerEntryMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side'>;
  rule: Pick<SignalRule, 'tag'>;
  venue: LiveVenue;
  figures: LiveTradeFigures;
}): string {
  const { signal, rule, venue, figures } = input;
  const direction = signal.side === 'long' ? 'Long' : 'Short';
  const margin =
    figures.margin === null
      ? 'margin n/a'
      : `margin ${fixed2(figures.margin)} USDT (${figures.marginBasis === 'entry' ? 'at entry' : 'sized'})`;
  const stop =
    figures.stopPrice === null
      ? 'stop n/a'
      : `stop ${formatSignalPrice(signal.symbol, figures.stopPrice)}${
          figures.stopPctOfMargin === null ? '' : ` = ${marginPct(figures.stopPctOfMargin)} of margin before costs`
        }`;
  return [
    ruleLine(rule),
    `${pairLabel(signal.symbol)} ${direction}`,
    `${FOLLOWER_ICON} ${venueWord(venue)} ${leverageText(figures.leverage)}x, ${margin}, notional ${fixed2(figures.notional)} USDT`,
    `Entry ${priceOrNa(signal.symbol, figures.entryPrice)}, ${stop}`,
    `Liquidation ${priceOrNa(signal.symbol, figures.liquidationPrice)}`,
  ].join('\n');
}

/** The reply that says the follower did not take the trade, and why in plain words. */
export function formatFollowerSkipMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side'>;
  rule: Pick<SignalRule, 'tag'>;
  venue: LiveVenue;
  endReason: string;
}): string {
  const { signal, rule, venue, endReason } = input;
  const direction = signal.side === 'long' ? 'Long' : 'Short';
  const words =
    (FOLLOWER_END_WORDS as Record<string, string | undefined>)[endReason] ?? endReason.replace(/_/g, ' ');
  return [
    ruleLine(rule),
    `${pairLabel(signal.symbol)} ${direction}`,
    `${FOLLOWER_ICON} ${venueWord(venue)}: not followed (${words})`,
  ].join('\n');
}

/** The reply that reports how the follower's trade closed and what it made, as a result and as a % of margin. */
export function formatFollowerCloseMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side'>;
  rule: Pick<SignalRule, 'tag'>;
  venue: LiveVenue;
  trade: { closeCause: LiveCloseCause | null };
  figures: LiveTradeFigures;
}): string {
  const { signal, rule, venue, trade, figures } = input;
  const direction = signal.side === 'long' ? 'Long' : 'Short';
  const cause = trade.closeCause === null ? '' : `: ${LIVE_CLOSE_CAUSE_WORDS[trade.closeCause] ?? trade.closeCause.replace(/_/g, ' ')}`;
  let result = 'net n/a';
  if (figures.netUsdt !== null) {
    result = `net ${formatSignedUsdt(figures.netUsdt)} (${
      figures.netPctOfMargin === null ? 'margin n/a' : `${marginPct(figures.netPctOfMargin)} of margin`
    })${figures.fundingMissing ? ' (funding missing)' : ''}`;
  }
  return [
    ruleLine(rule),
    `${pairLabel(signal.symbol)} ${direction}`,
    `${FOLLOWER_ICON} ${venueWord(venue)} closed${cause}`,
    `Exit ${priceOrNa(signal.symbol, figures.exitPrice)}, ${result}`,
  ].join('\n');
}

const FELL_BACK_PATTERN = /^reading fell back: (-?\d+(?:\.\d+)?) ([<>]) (-?\d+(?:st|nd|rd|th)) pct (-?\d+(?:\.\d+)?)$/;
const CROSSED_ZERO_PATTERN = /^reading crossed zero: (-?\d+(?:\.\d+)?)$/;
const DIRECTION_TURNED_PATTERN = new RegExp(`^${DIRECTION_EXIT_PREFIX}: (\\S+) (up|down)$`);

/** The stored exit reason of a closed signal in plain words. A reason this code does not know is printed unchanged. */
function exitReasonWords(raw: string | null | undefined, rule: Pick<SignalRule, 'managed' | 'exit'>): string {
  if (raw === null || raw === undefined || raw === '') {
    return 'not recorded';
  }
  if (raw === TIME_STOP_REASON) {
    return rule.managed ? 'time limit reached' : 'time stop reached';
  }
  if (raw === PROTECTIVE_STOP_REASON) {
    return 'stop hit';
  }
  if (raw === TAKE_PROFIT_REASON) {
    return 'take-profit hit';
  }
  if (raw === TRAILING_STOP_REASON) {
    return 'trailing stop hit';
  }
  const name = rule.exit !== null && !isDirectionExit(rule.exit) ? rule.exit.reading : 'reading';
  const fell = FELL_BACK_PATTERN.exec(raw);
  if (fell) {
    return fell[2] === '>'
      ? `${name} ${fell[1]} rose above its ${fell[3]} percentile ${fell[4]}`
      : `${name} ${fell[1]} fell below its ${fell[3]} percentile ${fell[4]}`;
  }
  const crossed = CROSSED_ZERO_PATTERN.exec(raw);
  if (crossed) {
    return `${name} crossed 0 (${crossed[1]})`;
  }
  const turned = DIRECTION_TURNED_PATTERN.exec(raw);
  if (turned) {
    return `${turned[1]} turned ${turned[2]}`;
  }
  return raw;
}

export function formatCloseMessage(input: {
  signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'levels' | 'touches' | 'closed' | 'demo'> & Partial<Pick<TraderSignalRecord, 'managed'>>;
  rule: Pick<SignalRule, 'tag' | 'managed' | 'exit'>;
  /** The running record of the closed signals of this rule only. */
  record: SignalRecord;
}): string {
  const { signal, rule, record } = input;
  const lines: string[] = [ruleLine(rule)];

  const direction = signal.side === 'long' ? 'Long' : 'Short';
  lines.push(`${pairLabel(signal.symbol)} ${direction}, entry ${formatSignalPrice(signal.symbol, signal.entryPrice)}`);

  const exitPrice = signal.closed?.exitPrice ?? 0;
  const exitT = signal.closed?.exitT ?? 0;
  const exitKind = rule.managed ? signal.closed?.exitKind ?? null : null;
  const exitKindSuffix = exitKind === 'limit' ? ' (limit fill)' : exitKind === 'market' ? ' (market)' : '';
  const grossPct = signal.closed?.grossPct ?? null;
  const realisedPnl = signal.closed?.realisedPnl ?? null;
  // An unmeasured result reads "n/a" and takes the neutral icon: it is never shown as a flat 0.
  const roundedPnl = realisedPnl === null ? null : Number(realisedPnl.toFixed(2));
  const icon = roundedPnl === null ? '➖' : roundedPnl > 0 ? '✅' : roundedPnl < 0 ? '❌' : '➖';
  lines.push(`${icon} CLOSED at ${formatSignalPrice(signal.symbol, exitPrice)} on ${formatUtc(exitT)}${exitKindSuffix}`);
  lines.push(`Exit reason: ${exitReasonWords(signal.closed?.exitReason, rule)}`);

  lines.push(
    `Result: ${grossPct === null ? 'n/a' : formatPct(grossPct)} before costs, ${realisedPnl === null ? 'n/a' : formatSignedUsdt(realisedPnl)} net of fees and funding`
  );

  if (signal.demo.exitAvg !== null && Number.isFinite(signal.demo.exitAvg) && signal.demo.exitAvg > 0) {
    lines.push(`🧪 Demo exit: ${formatSignalPrice(signal.symbol, signal.demo.exitAvg)}`);
  }

  // A take-profit book never showed TP1, TP2, SL1 or SL2, so there is no touched-level line for it.
  const showLevels = targetOf(signal) === null;
  const touchedList: Array<{ key: SignalLevelKey; time: number; label: string }> = [];
  const t = signal.touches;
  if (t.tp1T !== null) touchedList.push({ key: 'tp1', time: t.tp1T, label: 'TP1' });
  if (t.tp2T !== null) touchedList.push({ key: 'tp2', time: t.tp2T, label: 'TP2' });
  // A managed book has a real stop in place of SL1 and SL2, so only its targets are listed.
  if (!rule.managed) {
    if (t.sl1T !== null) touchedList.push({ key: 'sl1', time: t.sl1T, label: 'SL1' });
    if (t.sl2T !== null) touchedList.push({ key: 'sl2', time: t.sl2T, label: 'SL2' });
  }

  if (showLevels) {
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
  }

  const meanText = record.meanGrossPct !== null ? formatPct(record.meanGrossPct) : 'n/a';
  if (rule.managed) {
    lines.push(`📊 Record: ${record.closed} closed, mean ${meanText} before costs.`);
  } else {
    lines.push(
      `📊 Record: ${record.closed} closed, mean ${meanText} before costs. First touch TP1 ${record.firstTarget}, SL1 ${record.firstStop}, neither ${record.firstNeither}.`
    );
  }

  return lines.join('\n');
}

/** 'A', 'A and B', 'A, B and C'. */
function listOf(items: readonly string[]): string {
  if (items.length <= 1) {
    return items.join('');
  }
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

/** The words a take-profit rule's description carries (describeTailRule), and the clause that holds them. */
const TAKE_PROFIT_WORDS = /real take-profit at the stop's distance/;
const TAKE_PROFIT_CLAUSE = ", real take-profit at the stop's distance";

const NUMBER_WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven'];

/**
 * The legend, built from the rules that post: one line per rule (its tag and description), one
 * paragraph for the managed rules (their entry, stop and exit, with each rule's own exit
 * percentiles), then the levels and the replies.
 */
export function formatLegendMessage(rules: readonly SignalRule[] = SIGNAL_RULES): string {
  const count = NUMBER_WORDS[rules.length] ?? String(rules.length);
  // A take-profit rule (engine version 9) is its twin plus a real target. When the twin is in the list, the
  // legend says so in one short line and leaves the rule out of the shared paragraphs below, which hold
  // for the twin: the legend must stay inside one Telegram message (4,096 characters).
  const twinOf = (r: SignalRule): SignalRule | null => {
    if (!TAKE_PROFIT_WORDS.test(r.description)) {
      return null;
    }
    const base = r.description.replace(TAKE_PROFIT_CLAUSE, '').replace(/\.$/, '. TP is not traded.');
    return rules.find((o) => o !== r && o.description === base) ?? null;
  };
  const twins = new Map<SignalRule, SignalRule>();
  for (const r of rules) {
    const twin = twinOf(r);
    if (twin !== null) {
      twins.set(r, twin);
    }
  }
  const lines = [
    'LEGEND',
    '',
    `Each SIGNAL is an entry by one of ${count} paper rules on a Binance USDT-M perpetual, named in its RULE line.`,
    ...rules.filter((r) => !twins.has(r)).map((r) => `${r.tag}: ${r.description}`),
  ];
  const dynamic = rules.filter((r) => r.managed && !twins.has(r));
  if (dynamic.length > 0) {
    const withExit = dynamic.filter((r): r is SignalRule & { exit: SignalExitWords } => r.exit !== null && !isDirectionExit(r.exit));
    const withTurn = dynamic.filter((r): r is SignalRule & { exit: SignalDirectionExitWords } => r.exit !== null && isDirectionExit(r.exit));
    // Rules that share their exit percentiles are named together.
    const byPercentiles = new Map<string, { tags: string[]; upperPct: number; lowerPct: number }>();
    for (const r of withExit) {
      const key = `${r.exit.upperPct}/${r.exit.lowerPct}`;
      const group = byPercentiles.get(key) ?? { tags: [], upperPct: r.exit.upperPct, lowerPct: r.exit.lowerPct };
      group.tags.push(r.tag);
      byPercentiles.set(key, group);
    }
    const percentiles = [...byPercentiles.values()]
      .map((g, i) =>
        i === 0
          ? `${listOf(g.tags)} the ${ordinal(g.upperPct)} for a Long and the ${ordinal(g.lowerPct)} for a Short`
          : `${listOf(g.tags)} the ${ordinal(g.upperPct)} and the ${ordinal(g.lowerPct)}`
      )
      .join(', ');
    // 'It exits' or 'Each exits' while every dynamic rule leaves the same way. Beside a rule that
    // leaves another way, the rules of each way are named.
    const all = dynamic.length === 1 ? 'It exits' : 'Each exits';
    const order = 'within 24 hours, by a limit at the touch (market after 15 minutes)';
    const readingWords = `back inside its exit percentile (${percentiles}) or has crossed 0`;
    const turnNames = listOf([...new Set(withTurn.map((r) => r.exit.direction))]);
    let exits = '';
    if (withExit.length > 0 && withTurn.length > 0) {
      // Rules of both ways: the order of leaving is said once, and the percentile groups name their own rules.
      exits = ` Exit at a 4h close, ${order}: rules that rank a reading leave when it is ${readingWords}, ${listOf(withTurn.map((r) => r.tag))} when ${turnNames} has turned against the position.`;
    } else if (withExit.length > 0) {
      exits = ` ${all} at a 4h close where the reading it ranks is ${readingWords}, ${order}.`;
    } else if (withTurn.length > 0) {
      exits = ` ${all} at a 4h close where ${turnNames} has turned against the position, ${order}.`;
    }
    lines.push(
      `${dynamic.length === 1 ? dynamic[0].tag : 'The dynamic rules'} in detail: a post-only limit entry at the bar's close or the touch (the better price), then market if the limit is rejected or unfilled after 15 minutes. The real stop is 2u from the fill (0.5% to 25%) and closes at market.${exits}`
    );
    // Engine version 8: the stop that trails, and the first signal of an episode.
    const trailing = dynamic.filter((r) => /real stop that trails/.test(r.description));
    if (trailing.length > 0) {
      lines.push(
        `${listOf(trailing.map((r) => r.tag))} ${trailing.length === 1 ? 'trails its' : 'trail their'} stop: from 2u in favour it follows the best price 2u behind, only ever tightened.`
      );
    }
  }
  const takeProfit = rules.filter((r) => TAKE_PROFIT_WORDS.test(r.description));
  if (takeProfit.length > 0) {
    const bases = takeProfit.map((r) => twins.get(r)).filter((t): t is SignalRule => t !== undefined);
    const plural = takeProfit.length > 1;
    // Twins are named once here, with the rule each one adds a take-profit to.
    const tags = listOf(takeProfit.map((r) => r.tag));
    lines.push(
      bases.length === takeProfit.length
        ? `${tags} ${plural ? 'are' : 'is'} ${listOf(bases.map((t) => t.tag))} with a take-profit at the stop's distance from the fill, closed at market.`
        : `${tags} ${plural ? 'close' : 'closes'} the whole position at market when the price reaches the take-profit, at the stop's distance from the fill.`
    );
  }
  const firstOnly = rules.filter((r) => !twins.has(r) && /Only the first signal of an episode is taken\./.test(r.description));
  if (firstOnly.length > 0) {
    lines.push(
      `${listOf(firstOnly.map((r) => r.tag))} ${firstOnly.length === 1 ? 'takes' : 'take'} a signal only after the reading was back inside its 60th or 40th percentile (or across 0).`
    );
  }
  const noStop = rules.filter((r) => !r.managed).map((r) => r.tag);
  lines.push(
    `Levels: u is the coin's median 4h true range over the last 1000 bars. TP1 2u, TP2 4u, SL1 1u, SL2 2u. TP1 and TP2 are not traded${noStop.length > 0 ? `, nor are SL1 and SL2 of ${listOf(noStop)}` : ''}.${dynamic.length > 0 ? ' The stop of a dynamic rule is its SL2.' : ''}`
  );
  lines.push('Each rule holds at most one position per coin. Different rules can hold the same coin, also in opposite directions.');
  const mirrored = rules.filter((r) => r.mirrored).map((r) => r.tag);
  lines.push(
    mirrored.length === 0
      ? 'Entry Price is the paper fill.'
      : `Entry Price is the paper fill. Only ${listOf(mirrored)} ${mirrored.length === 1 ? 'is' : 'are'} repeated on the first demo account.`
  );
  lines.push("Replies report the levels touched and the close, with the rule's running record.");
  // The follower's lines exist only for the rules it follows, so a legend without such a rule has no sentence about them.
  const followed = rules.filter((r) => LIVE_BOOKS.includes(r.book)).map((r) => r.tag);
  if (followed.length > 0) {
    lines.push(
      `Lines with a lightning bolt come from the follower's own demo account (${followed.join(', ')}): leverage, margin, liquidation and result as a % of margin.`
    );
  }
  return lines.join('\n');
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
    `TEST, not a signal (${formatUtc(nowMs)})`,
    '',
    signalText,
  ].join('\n');
}
