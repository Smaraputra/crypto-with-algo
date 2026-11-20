import economicReleasesJson from '@/content/economic-releases.json';

export type ReleaseEvent = 'FOMC' | 'CPI' | 'EMPLOYMENT';

export interface EconomicRelease {
  event: ReleaseEvent;
  atMs: number;
  source: string;
}

export const RELEASE_WINDOW_MS = 3_600_000;

const VALID_EVENTS = new Set<ReleaseEvent>(['FOMC', 'CPI', 'EMPLOYMENT']);

export function validateReleases(raw: unknown): readonly EconomicRelease[] {
  if (!Array.isArray(raw)) {
    throw new Error('Economic releases must be an array');
  }

  let prevAtMs = -Infinity;
  const validated: EconomicRelease[] = [];

  for (let i = 0; i < raw.length; i++) {
    const item = raw[i];
    if (!item || typeof item !== 'object') {
      throw new Error(`Release at index ${i} is not an object`);
    }
    const { event, atMs, source } = item as Record<string, unknown>;

    if (typeof event !== 'string' || !VALID_EVENTS.has(event as ReleaseEvent)) {
      throw new Error(`Unknown event at index ${i}: ${String(event)}`);
    }

    if (typeof atMs !== 'number' || !Number.isInteger(atMs)) {
      throw new Error(`Non-integer atMs at index ${i}: ${String(atMs)}`);
    }

    if (atMs <= prevAtMs) {
      throw new Error(
        `Unsorted releases at index ${i}: current atMs (${atMs}) is not strictly greater than previous (${prevAtMs})`
      );
    }

    if (typeof source !== 'string' || source.trim() === '') {
      throw new Error(`Invalid source at index ${i}`);
    }

    prevAtMs = atMs;
    validated.push(
      Object.freeze({
        event: event as ReleaseEvent,
        atMs,
        source,
      })
    );
  }

  return Object.freeze(validated);
}

export const ECONOMIC_RELEASES: readonly EconomicRelease[] =
  validateReleases(economicReleasesJson);

export function releaseWindowAt(
  nowMs: number,
  releases: readonly EconomicRelease[] = ECONOMIC_RELEASES
): { event: ReleaseEvent; atMs: number } | null {
  if (!Number.isFinite(nowMs)) {
    return null;
  }

  let best: EconomicRelease | null = null;
  let bestDiff = Infinity;

  for (const rel of releases) {
    const diff = Math.abs(nowMs - rel.atMs);
    if (diff <= RELEASE_WINDOW_MS) {
      if (diff < bestDiff) {
        bestDiff = diff;
        best = rel;
      } else if (diff === bestDiff) {
        if (best && rel.atMs < best.atMs) {
          best = rel;
        }
      }
    }
  }

  if (!best) {
    return null;
  }

  return {
    event: best.event,
    atMs: best.atMs,
  };
}
