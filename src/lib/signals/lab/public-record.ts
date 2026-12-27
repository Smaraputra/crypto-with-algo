import { LabScore } from '@/lib/models/lab-score';
import { LabSignal } from '@/lib/models/lab-signal';
import { RvBook, RV_BOOK_NAME } from '@/lib/models/rv-book';
import { RV_V1 } from '@/lib/signals/cross-sectional/engine';
import {
  LAB_HYPOTHESES_V1,
  LAB_HYPOTHESES_V2,
  LAB_HYPOTHESES_V3,
  LAB_HYPOTHESES_V4,
  LAB_V2_THRESHOLD,
  LAB_V3_THRESHOLD,
  LAB_V4_THRESHOLD,
  type LabCandidateId,
  type LabHypothesis,
  type LabTimeframeAny,
  type LabVersion,
} from '@/lib/signals/lab/candidates';
import { eValue, initialEState, LAB_THRESHOLD, type EProcessState } from '@/lib/signals/lab/e-process';
import { addMonthsUtc, labStatus, type LabStatus } from '@/lib/signals/lab/view';

/**
 * What the lab record page shows to anyone, signed in or not.
 *
 * The admin-only /api/signals/lab* routes also return the ideas' current coins,
 * sides, weights and open trades. None of that belongs on an open page, so every
 * query here names the fields it reads and those fields are never loaded.
 * Figures leave at the precision the page prints, because an exact one can give
 * away what it was computed from.
 */
export interface PublicLabHypothesis {
  id: string;
  candidate: LabCandidateId;
  timeframe: LabTimeframeAny;
  version: LabVersion;
  status: LabStatus;
  /** ISO time of the first graded bar, null before one exists. */
  underTestSince: string | null;
  /** underTestSince plus 24 months, null before. */
  testEndsAt: string | null;
  gradedBars: number;
  betBars: number;
  e: number;
  threshold: number;
  latestBar: { barClose: string } | null;
}

/**
 * The paper book's result since its start, in whole percent. Its exact equity
 * follows the prices of the few coins it holds, so two readings of it and public
 * prices would be enough to work out the current positions.
 */
export interface PublicRejectedRule {
  takerPercent: number;
  makerPercent: number;
}

export interface PublicLabRecord {
  hypotheses: PublicLabHypothesis[];
  /** The rejected rv-v1 rule's paper book, null while it has none. */
  rejectedRule: PublicRejectedRule | null;
}

const LAB_GROUPS: ReadonlyArray<{ hypotheses: readonly LabHypothesis[]; threshold: number }> = [
  { hypotheses: LAB_HYPOTHESES_V1, threshold: LAB_THRESHOLD },
  { hypotheses: LAB_HYPOTHESES_V2, threshold: LAB_V2_THRESHOLD },
  { hypotheses: LAB_HYPOTHESES_V3, threshold: LAB_V3_THRESHOLD },
  { hypotheses: LAB_HYPOTHESES_V4, threshold: LAB_V4_THRESHOLD },
];

const iso = (ms: number) => new Date(ms).toISOString();
const oneDecimal = (value: number) => Math.round(value * 10) / 10;
/** Adding 0 turns a rounded -0 into 0. */
const resultPercent = (equity: number) => Math.round((equity / RV_V1.startingEquity - 1) * 100) + 0;

async function hypothesisRecord(
  hyp: LabHypothesis,
  threshold: number,
  now: number
): Promise<PublicLabHypothesis> {
  const key = { version: hyp.version, hypothesis: hyp.id };
  const [latest, first, gradedBars, latestSignal] = await Promise.all([
    LabScore.findOne(key, { _id: 0, state: 1 })
      .sort({ barClose: -1 })
      .lean<{ state: EProcessState } | null>(),
    LabScore.findOne(key, { _id: 0, barClose: 1 })
      .sort({ barClose: 1 })
      .lean<{ barClose: number } | null>(),
    LabScore.countDocuments(key),
    LabSignal.findOne(key, { _id: 0, barClose: 1 })
      .sort({ barClose: -1 })
      .lean<{ barClose: number } | null>(),
  ]);

  const state = latest?.state ?? initialEState();
  const firstGradedAt = first?.barClose ?? null;

  return {
    id: hyp.id,
    candidate: hyp.candidate,
    timeframe: hyp.timeframe,
    version: hyp.version,
    status: labStatus({ firstGradedAt, crossedAt: state.crossedAt, now }),
    underTestSince: firstGradedAt !== null ? iso(firstGradedAt) : null,
    testEndsAt: firstGradedAt !== null ? iso(addMonthsUtc(firstGradedAt, 24)) : null,
    gradedBars,
    betBars: state.n,
    e: oneDecimal(eValue(state)),
    threshold,
    latestBar: latestSignal ? { barClose: iso(latestSignal.barClose) } : null,
  };
}

export async function publicLabRecord(now = Date.now()): Promise<PublicLabRecord> {
  const [hypotheses, book] = await Promise.all([
    Promise.all(
      LAB_GROUPS.flatMap(({ hypotheses: group, threshold }) =>
        group.map((hyp) => hypothesisRecord(hyp, threshold, now))
      )
    ),
    RvBook.findOne({ bookName: RV_BOOK_NAME }, { _id: 0, equity: 1 }).lean<{
      equity: { taker: number; maker: number };
    } | null>(),
  ]);

  return {
    hypotheses,
    rejectedRule: book
      ? {
          takerPercent: resultPercent(book.equity.taker),
          makerPercent: resultPercent(book.equity.maker),
        }
      : null,
  };
}
