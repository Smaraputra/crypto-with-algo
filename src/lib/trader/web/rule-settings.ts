/**
 * The settings matrix of the versions view: every rule book's current config as short and full texts, read
 * from the rule objects themselves (CONTROL_RULE, BOOK_RULES and the engine version 8/9 rules). Pure: it is
 * the code config, labelled by the caller "engine version <ENGINE_VERSION> (current)"; earlier versions'
 * settings are not reconstructed. Rule settings carry no results, so they are shown for every book.
 */
import { intervalToMs } from '@/lib/intervals';
import { PAIR_SIGNALS } from '@/lib/trader/pairs';
import { CONTROL_RULE } from '@/lib/trader/rules';
import { FLIP_DIRECTION, STF_RULE, STFD_RULE } from '@/lib/trader/rules-flip';
import {
  MT90_RULE,
  MT90D_RULE,
  P1A_RULE,
  PC90_RULE,
  PC90D_RULE,
  PC90P_RULE,
  T80_RULE,
  T80D_RULE,
  T80E_RULE,
  T80EP_RULE,
  T80T_RULE,
  T80X_RULE,
  TAIL_READING_LABELS,
  type BookRuleConfig,
  type TailRuleConfig,
} from '@/lib/trader/rules-tail';
import { TRADER_BOOKS, type TraderBook } from '@/lib/trader/types';
import { ENGINE_VERSION } from '@/lib/trader/version';
import type { RuleSettingRow } from './views';

interface SettingValue {
  short: string;
  full: string;
}

const NA: SettingValue = { short: 'n/a', full: 'n/a' };
const NONE: SettingValue = { short: 'none', full: 'none' };

/** Every book's rule config: BOOK_RULES (which ends at engine version 6) plus the v8/v9 rule objects and the control. */
export const RULE_CONFIGS: readonly BookRuleConfig[] = [
  CONTROL_RULE,
  P1A_RULE,
  T80_RULE,
  T80D_RULE,
  PC90_RULE,
  PC90D_RULE,
  MT90_RULE,
  MT90D_RULE,
  STF_RULE,
  STFD_RULE,
  T80T_RULE,
  T80E_RULE,
  T80X_RULE,
  PC90P_RULE,
  T80EP_RULE,
];

const MATRIX_BOOKS = TRADER_BOOKS.filter((b) => b !== 'manual');

/** The twin each cell is compared with: static <-> dynamic of the four base pairs; for the v8/v9 pairs the twin of t80t, t80e and t80x is t80d, of pc90p is pc90d, of t80ep is t80e. */
function twinsOf(): Partial<Record<TraderBook, TraderBook>> {
  const twins: Partial<Record<TraderBook, TraderBook>> = {};
  for (const pair of Object.values(PAIR_SIGNALS)) {
    if (twins[pair.staticBook] === undefined) twins[pair.staticBook] = pair.dynamicBook;
    if (twins[pair.dynamicBook] === undefined) twins[pair.dynamicBook] = pair.staticBook;
  }
  return twins;
}

function barHours(interval: string): number {
  return intervalToMs(interval) / 3_600_000;
}

function hoursLabel(hours: number): string {
  return Number.isInteger(hours) ? `${hours} h` : `${hours.toFixed(1)} h`;
}

function toOrdinal(n: number): string {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${n}th`;
  switch (n % 10) {
    case 1:
      return `${n}st`;
    case 2:
      return `${n}nd`;
    case 3:
      return `${n}rd`;
    default:
      return `${n}th`;
  }
}

function pctile(q: number): string {
  return toOrdinal(Math.round(q * 100));
}

function tailDays(rule: TailRuleConfig): number {
  return (rule.lookbackBars * barHours(rule.interval)) / 24;
}

function signalValue(rule: BookRuleConfig): SettingValue {
  if (rule.kind === 'threshold') {
    return {
      short: `v8 +-${rule.threshold}`,
      full: `v8 composite score of the closed ${rule.interval} bar above +${rule.threshold} (Long) or below -${rule.threshold} (Short)`,
    };
  }
  if (rule.kind === 'flip') {
    return {
      short: `${FLIP_DIRECTION.name} (${FLIP_DIRECTION.period}, ${FLIP_DIRECTION.multiplier})`,
      full: `${FLIP_DIRECTION.name} (${FLIP_DIRECTION.period}, ${FLIP_DIRECTION.multiplier}) direction of the closed ${rule.interval} bar turns, the v8 trend reading on its side`,
    };
  }
  const label = TAIL_READING_LABELS[rule.reading];
  return {
    short: `${label} tail`,
    full: `${label} of the closed ${rule.interval} bar in the tail of the coin's own readings`,
  };
}

function valueOf(rule: BookRuleConfig | undefined, key: string): SettingValue {
  if (rule === undefined) return NA;
  switch (key) {
    case 'signal':
      return signalValue(rule);
    case 'reading':
      return rule.kind === 'tail' ? { short: TAIL_READING_LABELS[rule.reading], full: TAIL_READING_LABELS[rule.reading] } : NA;
    case 'lookback':
      return rule.kind === 'tail'
        ? { short: `${rule.lookbackBars.toLocaleString('en-US')}`, full: `the ${rule.lookbackBars} bars before the signal bar (${tailDays(rule)} days)` }
        : NA;
    case 'percentiles':
      return rule.kind === 'tail'
        ? {
            short: `${pctile(rule.upperQ)} / ${pctile(rule.lowerQ)}`,
            full: `long above its ${pctile(rule.upperQ)} percentile and above 0, short below its ${pctile(rule.lowerQ)} and below 0`,
          }
        : NA;
    case 'min-readings':
      return rule.kind === 'tail' ? { short: `${rule.minReadings}`, full: `${rule.minReadings} stored readings in the window` } : NA;
    case 'gate':
      if (rule.kind !== 'tail') return NA;
      return rule.gate !== undefined
        ? {
            short: `${TAIL_READING_LABELS[rule.gate.reading]} vs median`,
            full: `${TAIL_READING_LABELS[rule.gate.reading]} above (Long) or below (Short) its ${tailDays(rule)}-day median`,
          }
        : NONE;
    case 'episode':
      if (rule.kind !== 'tail') return NA;
      return rule.episode !== undefined
        ? {
            short: `re-arm ${rule.episode.rearmShift}, ${rule.episode.maxBars}b`,
            full: `only the first signal of an episode (re-arm shift ${rule.episode.rearmShift}, at most ${rule.episode.maxBars} bars back)`,
          }
        : NONE;
    case 'hold': {
      const managed = rule.kind !== 'threshold' ? rule.managed : undefined;
      const h = barHours(rule.interval);
      if (managed?.maxHoldBars !== undefined) {
        const hours = managed.maxHoldBars * h;
        return { short: hoursLabel(hours), full: `at most ${managed.maxHoldBars} bars (${hoursLabel(hours)}) after the signal bar closed` };
      }
      const hours = rule.holdBars * h;
      return { short: hoursLabel(hours), full: `the position closes ${rule.holdBars} bars (${hoursLabel(hours)}) after the entry bar opened` };
    }
    case 'stop': {
      const managed = rule.kind !== 'threshold' ? rule.managed : undefined;
      return managed?.stopUnits !== undefined
        ? { short: `${managed.stopUnits} x median TR`, full: `${managed.stopUnits} median true ranges of the last 1,000 closed ${rule.interval} perp bars (floor 0.5%, cap 25%)` }
        : NONE;
    }
    case 'trail': {
      const managed = rule.kind !== 'threshold' ? rule.managed : undefined;
      return managed?.trail !== undefined
        ? {
            short: `${managed.trail.distanceUnits}u from ${managed.trail.activateUnits}u`,
            full: `trails ${managed.trail.distanceUnits} units behind the best exit-side price once ${managed.trail.activateUnits} units in favour`,
          }
        : NONE;
    }
    case 'target': {
      const managed = rule.kind !== 'threshold' ? rule.managed : undefined;
      return managed?.target !== undefined
        ? { short: `at ${managed.target.units}u`, full: `the stop's distance (${managed.target.units} units) on the profit side, closed at market` }
        : NONE;
    }
    case 'info-exit': {
      if (rule.kind === 'threshold') return NONE;
      const managed = rule.managed;
      if (managed?.exit === 'direction') {
        return { short: 'direction', full: `the ${FLIP_DIRECTION.name} direction turns against the position` };
      }
      if (rule.kind === 'tail' && managed?.exitShift !== undefined) {
        const upper = pctile(rule.upperQ - managed.exitShift);
        const lower = pctile(rule.lowerQ + managed.exitShift);
        return {
          short: `${upper} / ${lower}`,
          full: `the reading back inside its ${upper} (Long) or ${lower} (Short) percentile of the window, or crossing 0`,
        };
      }
      return NONE;
    }
    case 'entry-order': {
      const managed = rule.kind !== 'threshold' ? rule.managed : undefined;
      if (managed !== undefined) {
        const restMin = managed.restMs / 60_000;
        return { short: `post-only, ${restMin}m`, full: `post-only limit at the signal bar close, rests ${restMin} minutes, then a market order` };
      }
      return { short: 'market', full: 'market entry after the close' };
    }
    case 'size':
      return { short: `${rule.sizeFraction * 100}%`, full: `${rule.sizeFraction} of equity posted as margin per position` };
    case 'leverage':
      // Leverage is not a rule field: every book runs 1x isolated margin (the engine refuses any other).
      return { short: '1x', full: '1x isolated margin (the engine accepts no other leverage)' };
    case 'weights':
      if (rule.kind === 'threshold') {
        return { short: `+-${rule.threshold}`, full: `v8 score threshold +-${rule.threshold}` };
      }
      return rule.kind === 'tail' && rule.reading === 'price4'
        ? { short: '3/7 2/7 1/7 1/7', full: '3/7 trend, 2/7 momentum, 1/7 volume, 1/7 volatility' }
        : { short: 'not used', full: 'not used' };
    default:
      return NA;
  }
}

const ROW_DEFS: ReadonlyArray<{ group: RuleSettingRow['group']; key: string; label: string }> = [
  { group: 'signal', key: 'signal', label: 'Entry signal' },
  { group: 'signal', key: 'reading', label: 'Reading ranked' },
  { group: 'signal', key: 'lookback', label: 'Lookback bars' },
  { group: 'signal', key: 'percentiles', label: 'Entry percentiles' },
  { group: 'signal', key: 'min-readings', label: 'Minimum readings' },
  { group: 'signal', key: 'gate', label: 'Second-reading gate' },
  { group: 'signal', key: 'episode', label: 'Episode filter' },
  { group: 'exit', key: 'hold', label: 'Hold time' },
  { group: 'exit', key: 'stop', label: 'Protective stop' },
  { group: 'exit', key: 'trail', label: 'Trailing stop' },
  { group: 'exit', key: 'target', label: 'Take profit' },
  { group: 'exit', key: 'info-exit', label: 'Information exit' },
  { group: 'order', key: 'entry-order', label: 'Entry order' },
  { group: 'order', key: 'size', label: 'Size fraction of equity' },
  { group: 'order', key: 'leverage', label: 'Leverage' },
  { group: 'weights', key: 'weights', label: 'Price composite weights' },
];

/** The settings rows and the twins map of the versions view, from the current code config. Pure. */
export function ruleSettings(): { engineVersion: number; twins: Partial<Record<TraderBook, TraderBook>>; rows: RuleSettingRow[] } {
  const configByBook = new Map<TraderBook, BookRuleConfig>();
  for (const rule of RULE_CONFIGS) configByBook.set(rule.book, rule);
  const rows: RuleSettingRow[] = ROW_DEFS.map((def) => ({
    ...def,
    values: Object.fromEntries(MATRIX_BOOKS.map((book) => [book, valueOf(configByBook.get(book), def.key)])),
  }));
  return { engineVersion: ENGINE_VERSION, twins: twinsOf(), rows };
}
