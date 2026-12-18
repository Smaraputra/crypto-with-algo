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
 * The time spans in which one engine version ran: each start of the version that follows a start of another
 * version (or is the first start) opens a segment, which ends at the next start of any OTHER version, or at
 * `nowMs`. A restart of the same version continues its segment. After a rollback and a return the version has
 * two segments and the rollback's span belongs to neither, so pairs counted by time are never mixed across
 * versions. 'all' is one span from 0 to now. An empty list when the version never started.
 */
export function versionSegments(starts: readonly EngineStart[], version: number | 'all', nowMs: number): VersionWindow[] {
  if (version === 'all') return [{ fromMs: 0, toMs: nowMs }];
  const sorted = [...starts].sort((a, b) => a.t - b.t);
  const segments: VersionWindow[] = [];
  let openFrom: number | null = null;
  for (const s of sorted) {
    if (s.engineVersion === version) {
      if (openFrom === null) openFrom = s.t;
    } else if (openFrom !== null) {
      segments.push({ fromMs: openFrom, toMs: s.t });
      openFrom = null;
    }
  }
  if (openFrom !== null) segments.push({ fromMs: openFrom, toMs: nowMs });
  return segments;
}

/** The overall span of a version (its first start to the end of its last segment), or null when it never started. */
export function versionWindow(starts: readonly EngineStart[], version: number | 'all', nowMs: number): VersionWindow | null {
  const segments = versionSegments(starts, version, nowMs);
  if (segments.length === 0) return null;
  return { fromMs: segments[0].fromMs, toMs: segments[segments.length - 1].toMs };
}
