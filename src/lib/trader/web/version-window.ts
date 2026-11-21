/** One engine_start audit row, reduced to what a version window needs. */
export interface EngineStart {
  t: number;
  engineVersion: number;
}

export interface VersionWindow {
  fromMs: number;
  toMs: number;
}

/**
 * The time span of one engine version: from its first start to the first start of a HIGHER version after
 * it, or to `nowMs`. A rollback start of an older version does not end a newer window (rows of the two
 * series are told apart by their own engineVersion field). 'all' spans every version. Null when the
 * version never started, so the page can say "window unknown" instead of guessing.
 */
export function versionWindow(starts: readonly EngineStart[], version: number | 'all', nowMs: number): VersionWindow | null {
  if (version === 'all') return { fromMs: 0, toMs: nowMs };
  const own = starts.filter((s) => s.engineVersion === version);
  if (own.length === 0) return null;
  const fromMs = Math.min(...own.map((s) => s.t));
  const later = starts.filter((s) => s.engineVersion > version && s.t > fromMs).map((s) => s.t);
  return { fromMs, toMs: later.length > 0 ? Math.min(...later) : nowMs };
}
