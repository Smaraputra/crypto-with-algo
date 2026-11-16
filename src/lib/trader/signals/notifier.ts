import type { OHLCV } from '@/types/market';
import type {
  TraderOrderRecord,
  TraderPositionRecord,
  TraderScoreRecord,
} from '@/lib/trader/types';
import type { TraderDemoOrderRecord } from '@/lib/trader/demo/types';
import {
  EMPTY_SIGNAL_TOUCHES,
  SIGNAL_MODES,
  type SignalClose,
  type SignalConfig,
  type SignalMode,
  type SignalPostStatus,
  type SignalReasons,
  type SignalSide,
  type SignalTouches,
  type TraderSignalPostRecord,
  type TraderSignalRecord,
} from './types';
import { computeSignalLevels } from './levels';
import { classifyLateness, fillGapBps, grossMovePct, signalSide } from './plan';
import { applyTouches } from './touches';
import { summariseSignals } from './record';
import {
  formatCloseMessage,
  formatDemoEntryMessage,
  formatLegendMessage,
  formatSignalMessage,
  formatTouchMessage,
} from './format';
import { isTelegramRefusal } from './telegram';

export const SIGNAL_BAR_INTERVAL = '4h';
export const SIGNAL_BAR_MS = 14_400_000;
export const TRACK_PAGE = 99;
export const MAX_TRACK_PAGES_PER_TICK = 5;
export const RESENT_LINE = 'Resent: the first send timed out, this may be a duplicate.';
export const CREDENTIALS_RETRY_MS = 300_000;

const INSTANCE_ID_PATTERN = /^[A-Za-z0-9-]{8,64}$/;

/** What the notifier needs from Telegram. TelegramClient satisfies it. */
export interface SignalSender {
  sendMessage(args: { text: string; replyToMessageId?: number; silent?: boolean }): Promise<{ messageId: number }>;
  pinMessage(messageId: number, options?: { silent?: boolean }): Promise<void>;
}

export interface NotifierStore {
  /** Positions of SIGNAL_BOOK entered at or after fromMs, open or closed. */
  listPaperPositions(q: { fromMs: number }): Promise<TraderPositionRecord[]>;
  getPaperPosition(positionId: string): Promise<TraderPositionRecord | null>;
  /** The entry or the exit order of a position, or null. */
  findPaperOrder(q: { positionId: string; symbol: string; role: 'entry' | 'exit' }): Promise<TraderOrderRecord | null>;
  getScore(key: { symbol: string; interval: string; barT: number; engineVersion: number }): Promise<TraderScoreRecord | null>;
  /** The demo follower's row of a paper order, or null. */
  getDemoOrder(paperOrderId: string): Promise<TraderDemoOrderRecord | null>;
  // The signal store, under the same names and signatures as in './store':
  insertSignal: typeof import('./store').insertSignal;
  getSignalsByPositionIds: typeof import('./store').getSignalsByPositionIds;
  listUnfinishedSignals: typeof import('./store').listUnfinishedSignals;
  listClosedSignals: typeof import('./store').listClosedSignals;
  setSignalLevels: typeof import('./store').setSignalLevels;
  setSignalReasons: typeof import('./store').setSignalReasons;
  recordSignalTouches: typeof import('./store').recordSignalTouches;
  setSignalDemoFill: typeof import('./store').setSignalDemoFill;
  closeSignal: typeof import('./store').closeSignal;
  finishSignal: typeof import('./store').finishSignal;
  insertSignalPost: typeof import('./store').insertSignalPost;
  getSignalPost: typeof import('./store').getSignalPost;
  listDueSignalPosts: typeof import('./store').listDueSignalPosts;
  claimSignalPost: typeof import('./store').claimSignalPost;
  recordSignalPostSent: typeof import('./store').recordSignalPostSent;
  recordSignalPostOutcome: typeof import('./store').recordSignalPostOutcome;
  releaseStaleSignalPosts: typeof import('./store').releaseStaleSignalPosts;
  skipSignalPost: typeof import('./store').skipSignalPost;
  getSignalState: typeof import('./store').getSignalState;
  signalHeartbeat: typeof import('./store').signalHeartbeat;
  ensureSignalSince: typeof import('./store').ensureSignalSince;
  setSignalLegendMessageId: typeof import('./store').setSignalLegendMessageId;
  recordSignalSendOk: typeof import('./store').recordSignalSendOk;
  recordSignalError: typeof import('./store').recordSignalError;
}

export interface NotifierDeps {
  store: NotifierStore;
  /** Perpetual klines, oldest first, the forming bar last when present (fetchPerpKlinesOhlcv). */
  fetchBars: (symbol: string, interval: string, limit: number, startTime?: number, endTime?: number) => Promise<OHLCV[]>;
  /** Null in a dry run. */
  sender: SignalSender | null;
  /** The reasons of one signal. Never throws (buildSignalReasons). */
  reasons: (args: {
    symbol: string;
    side: SignalSide;
    signalBarT: number;
    now: number;
    engineReason: string | null;
    stored: Pick<TraderScoreRecord, 'score' | 'components'> | null;
  }) => Promise<SignalReasons>;
  /** Matches /^[A-Za-z0-9-]{8,64}$/. */
  instanceId: string;
  log: (event: string, data?: Record<string, unknown>) => void;
}

export class SignalNotifier {
  readonly #config: SignalConfig;
  readonly #deps: NotifierDeps;
  #mode: SignalMode;
  #sinceT: number | null = null;
  #lastHeartbeatAt: number | null = null;
  #lastPollAt: number | null = null;
  #lastSendAt: number | null = null;
  readonly #lastTrackAt = new Map<string, number>();
  readonly #skippedPositions = new Set<string>();

  constructor(config: SignalConfig, deps: NotifierDeps) {
    if (typeof deps?.instanceId !== 'string' || !INSTANCE_ID_PATTERN.test(deps.instanceId)) {
      throw new RangeError('instanceId must match /^[A-Za-z0-9-]{8,64}$/');
    }

    const configKeys: Array<keyof SignalConfig> = [
      'pollEveryMs',
      'lookbackMs',
      'lateAfterMs',
      'skipAfterMs',
      'levelBars',
      'levelsRetryForMs',
      'demoFillWaitMs',
      'trackEveryMs',
      'sendGapMs',
      'unknownRetryMs',
      'claimStaleMs',
      'heartbeatEveryMs',
      'maxMessageChars',
    ];

    for (const key of configKeys) {
      const val = config[key];
      if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) {
        throw new RangeError(`config.${key} must be a finite number above 0`);
      }
    }

    this.#config = { ...config };
    this.#deps = deps;
    this.#mode = deps.sender === null ? 'dry_run' : 'live';
  }

  setMode(mode: SignalMode): void {
    if (!SIGNAL_MODES.includes(mode)) {
      throw new RangeError(`mode must be one of ${SIGNAL_MODES.join(', ')}`);
    }
    if (mode === 'live' && this.#deps.sender === null) {
      throw new RangeError('Cannot set mode to live with null sender');
    }
    this.#mode = mode;
  }

  getMode(): SignalMode {
    return this.#mode;
  }

  async #getFollowUpStatus(positionId: string): Promise<SignalPostStatus> {
    if (this.getMode() === 'dry_run') {
      return 'dry';
    }
    const parent = await this.#deps.store.getSignalPost(`${positionId}:signal`);
    if (!parent || parent.status === 'dry' || parent.status === 'skipped_old' || parent.status === 'failed') {
      return 'skipped_old';
    }
    return 'pending';
  }

  async tick(now: number): Promise<void> {
    if (typeof now !== 'number' || !Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }

    // Step 1, heartbeat
    if (
      (this.#lastHeartbeatAt === null || now - this.#lastHeartbeatAt >= this.#config.heartbeatEveryMs) &&
      this.getMode() !== 'bad_credentials'
    ) {
      await this.#deps.store.signalHeartbeat({
        instanceId: this.#deps.instanceId,
        now,
        mode: this.getMode(),
      });
      this.#lastHeartbeatAt = now;
    }

    // Step 2, state
    const state = await this.#deps.store.getSignalState();
    if (this.#sinceT === null) {
      this.#sinceT = await this.#deps.store.ensureSignalSince({ now });
    }
    const sinceT = this.#sinceT;

    // Step 3, new positions
    if (this.#lastPollAt === null || now - this.#lastPollAt >= this.#config.pollEveryMs) {
      this.#lastPollAt = now;
      const positions = await this.#deps.store.listPaperPositions({
        fromMs: Math.max(sinceT, now - this.#config.lookbackMs),
      });
      positions.sort((a, b) => a.entryT - b.entryT);

      const existingSet = new Set<string>();
      for (let i = 0; i < positions.length; i += 1000) {
        const chunkIds = positions.slice(i, i + 1000).map((p) => p.positionId);
        if (chunkIds.length > 0) {
          const existingSignals = await this.#deps.store.getSignalsByPositionIds(chunkIds);
          for (const s of existingSignals) {
            existingSet.add(s.positionId);
          }
        }
      }

      for (const position of positions) {
        if (existingSet.has(position.positionId) || position.entryT < sinceT) {
          continue;
        }

        const side = signalSide(position.side);
        if (side === null || !Number.isFinite(position.entryPrice) || position.entryPrice <= 0) {
          if (!this.#skippedPositions.has(position.positionId)) {
            this.#skippedPositions.add(position.positionId);
            this.#deps.log('signal_skip', { positionId: position.positionId });
          }
          continue;
        }

        const order = await this.#deps.store.findPaperOrder({
          positionId: position.positionId,
          symbol: position.symbol,
          role: 'entry',
        });
        const signalBarT =
          order?.signalBarT ??
          Math.floor(position.entryT / SIGNAL_BAR_MS) * SIGNAL_BAR_MS - SIGNAL_BAR_MS;
        const engineReason = order?.reason ?? null;

        const score = await this.#deps.store.getScore({
          symbol: position.symbol,
          interval: SIGNAL_BAR_INTERVAL,
          barT: signalBarT,
          engineVersion: position.engineVersion,
        });

        const rec: TraderSignalRecord = {
          positionId: position.positionId,
          book: position.book,
          ruleId: position.ruleId,
          engineVersion: position.engineVersion,
          symbol: position.symbol,
          side,
          signalBarT,
          entryT: position.entryT,
          entryPrice: position.entryPrice,
          score: score?.score ?? null,
          engineReason,
          timeStopAt: position.exitPlan?.timeStopAt ?? null,
          levels: null,
          reasons: null,
          firstSeenAt: now,
          postable: classifyLateness(now - position.entryT, this.#config),
          trackedUntil: position.entryT,
          touches: { ...EMPTY_SIGNAL_TOUCHES, ambiguous: [] },
          closed: null,
          demo: { entryAvg: null, exitAvg: null },
          finished: false,
          createdAt: now,
          updatedAt: now,
        };

        const inserted = await this.#deps.store.insertSignal(rec);
        if (!inserted) {
          continue;
        }
        existingSet.add(rec.positionId);
      }
    }

    // Step 4, each unfinished signal
    const unfinishedSignals = await this.#deps.store.listUnfinishedSignals();
    unfinishedSignals.sort((a, b) => a.entryT - b.entryT);

    for (const signal of unfinishedSignals) {
      const currentSignal: TraderSignalRecord = {
        ...signal,
        touches: { ...signal.touches, ambiguous: [...signal.touches.ambiguous] },
        demo: { ...signal.demo },
        closed: signal.closed ? { ...signal.closed } : null,
      };

      // 4a, levels
      if (currentSignal.levels === null && now - currentSignal.firstSeenAt <= this.#config.levelsRetryForMs) {
        let raw: OHLCV[] | null = null;
        try {
          raw = await this.#deps.fetchBars(
            currentSignal.symbol,
            '4h',
            this.#config.levelBars + 2,
            undefined,
            currentSignal.signalBarT + SIGNAL_BAR_MS - 1
          );
        } catch (err) {
          this.#deps.log('signal_levels_retry', {
            positionId: currentSignal.positionId,
            error: err instanceof Error ? err.message : String(err),
          });
          raw = null;
        }

        if (raw !== null) {
          const closed = raw.filter((b) => b.timestamp <= currentSignal.signalBarT);
          if (closed.length === 0) {
            this.#deps.log('signal_levels_retry', { positionId: currentSignal.positionId });
          } else {
            const levels = computeSignalLevels({
              symbol: currentSignal.symbol,
              side: currentSignal.side,
              entryPrice: currentSignal.entryPrice,
              bars: closed,
            });
            if (levels !== null) {
              const written = await this.#deps.store.setSignalLevels({
                positionId: currentSignal.positionId,
                levels,
                now,
              });
              if (written) {
                currentSignal.levels = levels;
                currentSignal.updatedAt = now;
              }
            }
          }
        }
      }
      const levelsSettled =
        currentSignal.levels !== null ||
        now - currentSignal.firstSeenAt > this.#config.levelsRetryForMs;

      // 4b, reasons
      if (currentSignal.reasons === null) {
        const scoreRow = await this.#deps.store.getScore({
          symbol: currentSignal.symbol,
          interval: SIGNAL_BAR_INTERVAL,
          barT: currentSignal.signalBarT,
          engineVersion: currentSignal.engineVersion,
        });
        const reasons = await this.#deps.reasons({
          symbol: currentSignal.symbol,
          side: currentSignal.side,
          signalBarT: currentSignal.signalBarT,
          now,
          engineReason: currentSignal.engineReason,
          stored: scoreRow ? { score: scoreRow.score, components: scoreRow.components } : null,
        });
        const written = await this.#deps.store.setSignalReasons({
          positionId: currentSignal.positionId,
          reasons,
          now,
        });
        if (written) {
          currentSignal.reasons = reasons;
          currentSignal.updatedAt = now;
        }
      }

      // 4c, the signal post
      if (levelsSettled && currentSignal.reasons !== null) {
        const existingPost = await this.#deps.store.getSignalPost(`${currentSignal.positionId}:signal`);
        if (existingPost === null) {
          let postStatus: SignalPostStatus;
          if (currentSignal.postable === 'skipped_old') {
            postStatus = 'skipped_old';
          } else if (this.getMode() === 'dry_run') {
            postStatus = 'dry';
          } else {
            postStatus = 'pending';
          }
          const text = formatSignalMessage({
            signal: currentSignal,
            lateMinutes: Math.round((currentSignal.firstSeenAt - currentSignal.entryT) / 60_000),
            maxChars: this.#config.maxMessageChars,
          });
          const postRec: TraderSignalPostRecord = {
            postKey: `${currentSignal.positionId}:signal`,
            positionId: currentSignal.positionId,
            kind: 'signal',
            text,
            replyToKey: null,
            status: postStatus,
            notBefore: now,
            claimedBy: null,
            claimedAt: null,
            attempts: 0,
            messageId: null,
            sentAt: null,
            lastError: null,
            createdAt: now,
            updatedAt: now,
          };
          await this.#deps.store.insertSignalPost(postRec);
        }
      }

      // 4d, the demo entry fill
      if (
        currentSignal.demo.entryAvg === null &&
        now - currentSignal.firstSeenAt <= this.#config.demoFillWaitMs
      ) {
        const entryOrder = await this.#deps.store.findPaperOrder({
          positionId: currentSignal.positionId,
          symbol: currentSignal.symbol,
          role: 'entry',
        });
        if (entryOrder !== null) {
          const demoRow = await this.#deps.store.getDemoOrder(entryOrder.orderId);
          if (
            demoRow &&
            (demoRow.status === 'filled' || demoRow.status === 'partial') &&
            typeof demoRow.avgPrice === 'number' &&
            Number.isFinite(demoRow.avgPrice) &&
            demoRow.avgPrice > 0
          ) {
            const written = await this.#deps.store.setSignalDemoFill({
              positionId: currentSignal.positionId,
              which: 'entryAvg',
              price: demoRow.avgPrice,
              now,
            });
            if (written) {
              currentSignal.demo.entryAvg = demoRow.avgPrice;
              currentSignal.updatedAt = now;
              const followUpStatus = await this.#getFollowUpStatus(currentSignal.positionId);
              const gapBps = fillGapBps(
                currentSignal.side === 'long' ? 'buy' : 'sell',
                currentSignal.entryPrice,
                demoRow.avgPrice
              );
              const demoPost: TraderSignalPostRecord = {
                postKey: `${currentSignal.positionId}:demo_entry`,
                positionId: currentSignal.positionId,
                kind: 'demo_entry',
                text: formatDemoEntryMessage({
                  signal: currentSignal,
                  demoAvg: demoRow.avgPrice,
                  gapBps,
                }),
                replyToKey: `${currentSignal.positionId}:signal`,
                status: followUpStatus,
                notBefore: now,
                claimedBy: null,
                claimedAt: null,
                attempts: 0,
                messageId: null,
                sentAt: null,
                lastError: null,
                createdAt: now,
                updatedAt: now,
              };
              await this.#deps.store.insertSignalPost(demoPost);
            }
          }
        }
      }

      // 4e, the position
      const position = await this.#deps.store.getPaperPosition(currentSignal.positionId);
      const isClosed = Boolean(
        position &&
          position.status === 'closed' &&
          typeof position.exitT === 'number' &&
          Number.isFinite(position.exitT) &&
          typeof position.exitPrice === 'number' &&
          Number.isFinite(position.exitPrice) &&
          position.exitPrice > 0
      );

      // 4f, touches
      // False when the bars could not be read, or when a tick's pages ran out before the bars did
      // (a long catch-up): the close waits for the rest.
      let trackReachedEnd = true;
      if (
        currentSignal.levels !== null &&
        (isClosed ||
          !this.#lastTrackAt.has(currentSignal.positionId) ||
          now - this.#lastTrackAt.get(currentSignal.positionId)! >= this.#config.trackEveryMs)
      ) {
        this.#lastTrackAt.set(currentSignal.positionId, now);
        trackReachedEnd = false;
        for (let page = 0; page < MAX_TRACK_PAGES_PER_TICK; page++) {
          let rawBars: OHLCV[];
          try {
            rawBars = await this.#deps.fetchBars(
              currentSignal.symbol,
              '1m',
              TRACK_PAGE,
              currentSignal.trackedUntil
            );
          } catch (err) {
            this.#deps.log('signal_track_error', {
              positionId: currentSignal.positionId,
              error: err instanceof Error ? err.message : String(err),
            });
            break;
          }

          const kept = rawBars.filter((b) => {
            const closeTime = b.timestamp + 60_000;
            if (closeTime > now) return false;
            if (
              isClosed &&
              position?.exitT !== null &&
              position?.exitT !== undefined &&
              closeTime > position.exitT
            ) {
              return false;
            }
            return true;
          });

          const r = applyTouches({
            side: currentSignal.side,
            levels: currentSignal.levels,
            touches: currentSignal.touches,
            bars: kept,
            fromMs: currentSignal.trackedUntil,
          });

          let advanced = false;
          if (r.trackedUntil !== null && r.trackedUntil > currentSignal.trackedUntil) {
            advanced = true;
            await this.#deps.store.recordSignalTouches({
              positionId: currentSignal.positionId,
              touches: r.touches,
              trackedUntil: r.trackedUntil,
              now,
            });
            currentSignal.touches = r.touches;
            currentSignal.trackedUntil = r.trackedUntil;
            currentSignal.updatedAt = now;

            if (r.newlyTouched.length > 0) {
              let earliestTouchTime = Infinity;
              for (const k of r.newlyTouched) {
                const t = r.touches[`${k}T` as keyof SignalTouches] as number | null;
                if (t !== null && t < earliestTouchTime) {
                  earliestTouchTime = t;
                }
              }
              const at = Number.isFinite(earliestTouchTime) ? earliestTouchTime : r.trackedUntil;
              const postStatus = await this.#getFollowUpStatus(currentSignal.positionId);
              const touchPost: TraderSignalPostRecord = {
                postKey: `${currentSignal.positionId}:touch:${r.trackedUntil}`,
                positionId: currentSignal.positionId,
                kind: 'touch',
                text: formatTouchMessage({
                  signal: currentSignal,
                  newlyTouched: r.newlyTouched,
                  touches: r.touches,
                  at,
                }),
                replyToKey: `${currentSignal.positionId}:signal`,
                status: postStatus,
                notBefore: now,
                claimedBy: null,
                claimedAt: null,
                attempts: 0,
                messageId: null,
                sentAt: null,
                lastError: null,
                createdAt: now,
                updatedAt: now,
              };
              await this.#deps.store.insertSignalPost(touchPost);
            }
          }

          // The end of what can be judged now: a short page, a bar past `now` or past the exit, or nothing new.
          if (rawBars.length < TRACK_PAGE || kept.length < rawBars.length || !advanced) {
            trackReachedEnd = true;
            break;
          }
        }
      }

      // 4g, the close
      if (isClosed && trackReachedEnd) {
        const exitT = position!.exitT!;
        const exitPrice = position!.exitPrice!;

        // The demo follower sends its exit some seconds after the paper exit. A signal whose entry
        // it followed waits for that fill, for demoFillWaitMs after the exit at most.
        let demoExitAvg: number | null = null;
        const exitOrder = await this.#deps.store.findPaperOrder({
          positionId: currentSignal.positionId,
          symbol: currentSignal.symbol,
          role: 'exit',
        });
        if (exitOrder !== null) {
          const demoExitRow = await this.#deps.store.getDemoOrder(exitOrder.orderId);
          if (
            demoExitRow &&
            (demoExitRow.status === 'filled' || demoExitRow.status === 'partial') &&
            typeof demoExitRow.avgPrice === 'number' &&
            Number.isFinite(demoExitRow.avgPrice) &&
            demoExitRow.avgPrice > 0
          ) {
            demoExitAvg = demoExitRow.avgPrice;
          }
        }
        if (
          currentSignal.demo.entryAvg !== null &&
          demoExitAvg === null &&
          now - exitT <= this.#config.demoFillWaitMs
        ) {
          continue;
        }

        const exitReason = position!.exitReason ?? null;
        const realisedPnl =
          typeof position!.realisedPnl === 'number' && Number.isFinite(position!.realisedPnl)
            ? position!.realisedPnl
            : 0;
        const gross = grossMovePct(currentSignal.side, currentSignal.entryPrice, exitPrice);
        const grossPct = gross ?? 0;
        const closedRec: SignalClose = {
          exitT,
          exitPrice,
          exitReason,
          realisedPnl,
          grossPct,
        };
        await this.#deps.store.closeSignal({
          positionId: currentSignal.positionId,
          closed: closedRec,
          now,
        });
        currentSignal.closed = closedRec;
        currentSignal.updatedAt = now;

        if (demoExitAvg !== null) {
          const writtenExitAvg = await this.#deps.store.setSignalDemoFill({
            positionId: currentSignal.positionId,
            which: 'exitAvg',
            price: demoExitAvg,
            now,
          });
          if (writtenExitAvg) {
            currentSignal.demo.exitAvg = demoExitAvg;
            currentSignal.updatedAt = now;
          }
        }

        const closedSignals = await this.#deps.store.listClosedSignals();
        const record = summariseSignals(closedSignals);
        const postStatus = await this.#getFollowUpStatus(currentSignal.positionId);
        const closePost: TraderSignalPostRecord = {
          postKey: `${currentSignal.positionId}:close`,
          positionId: currentSignal.positionId,
          kind: 'close',
          text: formatCloseMessage({ signal: currentSignal, record }),
          replyToKey: `${currentSignal.positionId}:signal`,
          status: postStatus,
          notBefore: now,
          claimedBy: null,
          claimedAt: null,
          attempts: 0,
          messageId: null,
          sentAt: null,
          lastError: null,
          createdAt: now,
          updatedAt: now,
        };
        await this.#deps.store.insertSignalPost(closePost);
        await this.#deps.store.finishSignal({ positionId: currentSignal.positionId, now });
        currentSignal.finished = true;
        this.#lastTrackAt.delete(currentSignal.positionId);
      }
    }

    // Step 5, the legend
    if (this.getMode() === 'live' && state.legendMessageId === null) {
      const existingLegend = await this.#deps.store.getSignalPost('legend:v1');
      if (existingLegend === null) {
        const legendPost: TraderSignalPostRecord = {
          postKey: 'legend:v1',
          positionId: null,
          kind: 'legend',
          text: formatLegendMessage(),
          replyToKey: null,
          status: 'pending',
          notBefore: now,
          claimedBy: null,
          claimedAt: null,
          attempts: 0,
          messageId: null,
          sentAt: null,
          lastError: null,
          createdAt: now,
          updatedAt: now,
        };
        await this.#deps.store.insertSignalPost(legendPost);
      }
    }

    // Step 6, send
    if (
      this.getMode() === 'live' &&
      this.#deps.sender !== null &&
      !state.muted &&
      (this.#lastSendAt === null || now - this.#lastSendAt >= this.#config.sendGapMs)
    ) {
      await this.#deps.store.releaseStaleSignalPosts({
        now,
        claimStaleMs: this.#config.claimStaleMs,
        retryAfterMs: this.#config.unknownRetryMs,
      });

      const due = await this.#deps.store.listDueSignalPosts({ now, limit: 10 });
      for (const post of due) {
        if (now - post.createdAt > this.#config.skipAfterMs) {
          await this.#deps.store.skipSignalPost({ postKey: post.postKey, now });
          continue;
        }

        let replyToMessageId: number | undefined;
        if (post.replyToKey !== null) {
          const parent = await this.#deps.store.getSignalPost(post.replyToKey);
          if (parent && parent.status === 'sent' && parent.messageId !== null) {
            replyToMessageId = parent.messageId;
          } else if (
            parent &&
            (parent.status === 'pending' || parent.status === 'sending' || parent.status === 'unknown')
          ) {
            // Skip this post for this tick (it waits)
            continue;
          } else {
            await this.#deps.store.skipSignalPost({ postKey: post.postKey, now });
            continue;
          }
        }

        if (post.status === 'unknown' && post.attempts >= 2) {
          const claimed = await this.#deps.store.claimSignalPost({
            postKey: post.postKey,
            owner: this.#deps.instanceId,
            now,
          });
          if (claimed) {
            await this.#deps.store.recordSignalPostOutcome({
              postKey: post.postKey,
              owner: this.#deps.instanceId,
              now,
              status: 'failed',
              lastError: 'the outcome of two sends is not known',
            });
          }
          continue;
        }

        const wasUnknown = post.status === 'unknown';
        const claimed = await this.#deps.store.claimSignalPost({
          postKey: post.postKey,
          owner: this.#deps.instanceId,
          now,
        });
        if (!claimed) {
          continue;
        }

        let text = claimed.text;
        if (wasUnknown) {
          const suffix = `\n\n${RESENT_LINE}`;
          if (text.length + suffix.length > this.#config.maxMessageChars) {
            text = text.slice(0, this.#config.maxMessageChars - suffix.length) + suffix;
          } else {
            text = text + suffix;
          }
        }

        this.#lastSendAt = now;
        // Only the send itself is inside the try: an error of the store after it must reject the
        // tick, and must never be read as a send of unknown outcome.
        let result: { messageId: number } | null = null;
        let sendError: unknown = null;
        try {
          result = await this.#deps.sender.sendMessage({
            text,
            ...(replyToMessageId !== undefined ? { replyToMessageId } : {}),
          });
        } catch (err) {
          sendError = err ?? new Error('sendMessage rejected without a reason');
        }

        if (result !== null) {
          await this.#deps.store.recordSignalPostSent({
            postKey: claimed.postKey,
            owner: this.#deps.instanceId,
            messageId: result.messageId,
            now,
          });
          await this.#deps.store.recordSignalSendOk({ now });
          this.#deps.log('signal_sent', { postKey: claimed.postKey, kind: claimed.kind });

          if (claimed.kind === 'legend') {
            try {
              await this.#deps.sender.pinMessage(result.messageId);
            } catch (err) {
              this.#deps.log('signal_pin_failed', {
                messageId: result.messageId,
                error: err instanceof Error ? err.message : String(err),
              });
            }
            await this.#deps.store.setSignalLegendMessageId({
              messageId: result.messageId,
              now,
            });
          }
        } else if (isTelegramRefusal(sendError)) {
          const err = sendError;
          const badCredentials = err.status === 401 || err.status === 403 || err.status === 404;
          if (wasUnknown) {
            // The first send of this post may have arrived, so a later try could not be told from a
            // third message. A resend that Telegram refuses, for any reason, ends the post.
            await this.#deps.store.recordSignalPostOutcome({
              postKey: claimed.postKey,
              owner: this.#deps.instanceId,
              now,
              status: 'failed',
              lastError: `the first send may have arrived, the resend was refused: ${err.message}`,
            });
          } else if (err.retryAfterSec !== null) {
            await this.#deps.store.recordSignalPostOutcome({
              postKey: claimed.postKey,
              owner: this.#deps.instanceId,
              now,
              status: 'pending',
              notBefore: now + err.retryAfterSec * 1000 + 1000,
              lastError: err.message,
            });
          } else if (badCredentials) {
            await this.#deps.store.recordSignalPostOutcome({
              postKey: claimed.postKey,
              owner: this.#deps.instanceId,
              now,
              status: 'pending',
              notBefore: now + CREDENTIALS_RETRY_MS,
              lastError: err.message,
            });
          } else {
            await this.#deps.store.recordSignalPostOutcome({
              postKey: claimed.postKey,
              owner: this.#deps.instanceId,
              now,
              status: 'failed',
              lastError: err.message,
            });
          }
          if (err.retryAfterSec === null) {
            await this.#deps.store.recordSignalError({ error: err.message, now });
          }
          if (err.retryAfterSec === null && badCredentials) {
            this.setMode('bad_credentials');
            this.#deps.log('signal_bad_credentials', {
              status: err.status,
              error: err.message,
            });
          }
        } else {
          const errMessage = sendError instanceof Error ? sendError.message : String(sendError);
          // One send whose outcome is not known is tried once more, marked. A second one ends the post.
          const mayRetry = !wasUnknown && claimed.attempts < 2;
          await this.#deps.store.recordSignalPostOutcome({
            postKey: claimed.postKey,
            owner: this.#deps.instanceId,
            now,
            status: mayRetry ? 'unknown' : 'failed',
            ...(mayRetry ? { notBefore: now + this.#config.unknownRetryMs } : {}),
            lastError: errMessage,
          });
          this.#deps.log('signal_unknown', {
            postKey: claimed.postKey,
            attempts: claimed.attempts,
            error: errMessage,
          });
        }

        break;
      }
    }
  }
}
