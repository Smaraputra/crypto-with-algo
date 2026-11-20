export interface V9Reading {
  name: string;
  direction: 'bullish' | 'bearish' | 'neutral';
  strength: number;
}

export interface V9Component {
  category: string;
  signals: readonly V9Reading[];
}

export const V9_OSCILLATOR_NAMES = ['RSI', 'StochRSI', 'Williams %R'] as const;
export const V9_BAND_NAMES = ['Bollinger'] as const;

/** interval -> the only tradingStyle that yields a v9 score */
export const V9_STYLE_FOR_INTERVAL: Readonly<Record<string, string>> = Object.freeze({
  '5m': 'scalping',
  '15m': 'day_trading',
  '1h': 'day_trading',
  '4h': 'swing_trading',
});

export const V9_FAMILY_WEIGHTS: Readonly<Record<string, { oscillators: number; bands: number }>> = Object.freeze({
  scalping: Object.freeze({ oscillators: 0.34, bands: 0.1275 }),
  day_trading: Object.freeze({ oscillators: 0.255, bands: 0.085 }),
  swing_trading: Object.freeze({ oscillators: 0.18, bands: 0.09 }),
});

function computeFamilyScore(readings: readonly V9Reading[]): { score: number; count: number } {
  let directionalSum = 0;
  let directionalCount = 0;
  let validCount = 0;

  for (const r of readings) {
    if (typeof r.strength !== 'number' || !Number.isFinite(r.strength) || r.strength < 0 || r.strength > 100) {
      continue;
    }
    validCount++;
    if (r.direction === 'bullish') {
      directionalSum += r.strength;
      directionalCount++;
    } else if (r.direction === 'bearish') {
      directionalSum -= r.strength;
      directionalCount++;
    }
  }

  const score = directionalCount > 0 ? directionalSum / directionalCount : 0;
  return { score, count: validCount };
}

export function v9Direction(
  components: readonly V9Component[],
  tradingStyle: string,
  interval: string
): number | null {
  if (V9_STYLE_FOR_INTERVAL[interval] !== tradingStyle) {
    return null;
  }

  const weights = V9_FAMILY_WEIGHTS[tradingStyle];
  if (!weights) {
    return null;
  }

  let momentumSignals: readonly V9Reading[] = [];
  let volatilitySignals: readonly V9Reading[] = [];

  for (const c of components) {
    if (c.category === 'momentum') {
      momentumSignals = c.signals;
    } else if (c.category === 'volatility') {
      volatilitySignals = c.signals;
    }
  }

  const oscSet = new Set<string>(V9_OSCILLATOR_NAMES);
  const bandSet = new Set<string>(V9_BAND_NAMES);

  const oscReadings = momentumSignals.filter((s) => oscSet.has(s.name));
  const bandReadings = volatilitySignals.filter((s) => bandSet.has(s.name));

  const oscResult = computeFamilyScore(oscReadings);
  const bandResult = computeFamilyScore(bandReadings);

  const oscPresent = oscResult.count > 0;
  const bandPresent = bandResult.count > 0;

  if (!oscPresent && !bandPresent) {
    return null;
  }

  let finalScore: number;
  if (oscPresent && bandPresent) {
    const totalWeight = weights.oscillators + weights.bands;
    finalScore = (weights.oscillators * oscResult.score + weights.bands * bandResult.score) / totalWeight;
  } else if (oscPresent) {
    finalScore = oscResult.score;
  } else {
    finalScore = bandResult.score;
  }

  // Clamp to [-100, 100] without rounding
  if (finalScore > 100) return 100;
  if (finalScore < -100) return -100;
  return finalScore;
}
