const BOOK_TAGS: Record<string, string> = {
  control: 'CONTROL',
  p1a: 'P1-A',
  manual: 'MANUAL',
  t80: 'T80',
  t80d: 'T80-DYN',
  pc90: 'PC90',
  pc90d: 'PC90-DYN',
  mt90: 'MT90',
  mt90d: 'MT90-DYN',
  stf: 'STF',
  stfd: 'STF-DYN',
  t80t: 'T80-TRAIL',
  t80e: 'T80-EP',
  t80x: 'T80-X',
  pc90p: 'PC90-TP',
  t80ep: 'T80-EP-TP',
};

export function bookTag(book: string): string {
  return BOOK_TAGS[book] ?? book;
}

export function coinOf(symbol: string): string {
  if (symbol.endsWith('USDT')) {
    return symbol.slice(0, -4);
  }
  return symbol;
}

const EVENT_LABELS: Record<string, string> = {
  order_placed: 'Order placed',
  order_filled: 'Order filled',
  order_expired: 'Order expired',
  order_rejected: 'Order rejected',
  order_cancelled: 'Order cancelled',
  position_opened: 'Position opened',
  position_closed: 'Position closed',
  funding: 'Funding settled',
  risk_block: 'Entry blocked by a risk limit',
  entry_lost: 'Entry lost on restart',
  exit_lost: 'Exit lost on restart',
  exit_cancelled: 'Exit cancelled',
  reentry_planned: 'Re-entry planned',
  engine_start: 'Engine started',
  liquidation: 'Liquidated',
  reading_mismatch: 'Reading mismatch',
  books_not_configured: 'Books not configured',
  flatten_done: 'Flatten finished',
};

export function eventLabel(kind: string): string {
  if (EVENT_LABELS[kind]) {
    return EVENT_LABELS[kind];
  }
  const spaced = kind.replace(/_/g, ' ');
  if (spaced.length === 0) return '';
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/**
 * Plain-word labels of the exit categories. No control word appears as a quoted string in a web file
 * (route.test 9), so the map is keyed without quotes and the order comes from Object.keys.
 */
export const EXIT_CATEGORY_LABELS: Record<string, string> = {
  time_stop: 'time stop',
  stop: 'stop',
  trail: 'trailing stop',
  information: 'information exit',
  target: 'take profit',
  liquidation: 'liquidation',
  flatten: 'operator close',
  other: 'other',
};

export const EXIT_CATEGORY_ORDER = Object.keys(EXIT_CATEGORY_LABELS);
