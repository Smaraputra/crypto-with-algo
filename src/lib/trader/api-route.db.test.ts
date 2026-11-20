// @vitest-environment node
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { NextRequest } from 'next/server';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderPosition } from '@/lib/models/trader-position';
import { TraderScore } from '@/lib/models/trader-score';
import { TraderState } from '@/lib/models/trader-state';
import { ensureDemoIndexes, getDemoState } from '@/lib/trader/demo/store';
import { ensureSignalIndexes, getSignalState } from '@/lib/trader/signals/store';
import type { PerpScoreOutcome } from './perp-score';
import { createTraderHandler } from './api-route';
import {
  ensureTraderIndexes,
  getEngineState,
  initAccount,
  insertPosition,
  listAudit,
} from './store';
import { TRADER_BOOKS } from './types';

let mongoServer: MongoMemoryServer;

const SECRET = '0123456789012345678901234567890123456789';
const CRON_SECRET = 'abcdefabcdefabcdefabcdefabcdefabcdefabcd';

const NOW = 1_794_772_800_000;
const deps = {
  now: () => NOW,
  fetchTop: vi.fn(async () => ({ bid: 100, ask: 100.1 })),
  scoreBars: vi.fn(),
};
const GET = createTraderHandler('GET', { deps, connect: async () => undefined });
const POST = createTraderHandler('POST', { deps, connect: async () => undefined });

async function call(
  handler: ReturnType<typeof createTraderHandler>,
  method: 'GET' | 'POST',
  command: string,
  query = '',
  headers: Record<string, string> = {}
) {
  const url = 'http://localhost/api/trader/' + command + (query ? '?' + query : '');
  const req = new NextRequest(url, {
    method,
    headers: { authorization: 'Bearer ' + SECRET, ...headers },
  });
  const res = await handler(req, { params: Promise.resolve({ command }) });
  const body = await res.json();
  const text = JSON.stringify(body);
  return { status: res.status, body, text };
}

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
}, 30_000);

afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
});

beforeEach(async () => {
  vi.stubEnv('TRADER_API_SECRET', SECRET);
  vi.stubEnv('CRON_SECRET', CRON_SECRET);
  await mongoose.connection.db?.dropDatabase();
  await ensureTraderIndexes();
  await ensureDemoIndexes();
  await ensureSignalIndexes();
  deps.fetchTop.mockReset();
  deps.fetchTop.mockImplementation(async () => ({ bid: 100, ask: 100.1 }));
  deps.scoreBars.mockReset();
});

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('createTraderHandler real database integration', () => {
  it('1. GET status on an empty database: 200, state flags false, books present, one api_call audit row', async () => {
    const { status, body } = await call(GET, 'GET', 'status');

    expect(status).toBe(200);
    expect(body.data.state.killed).toBe(false);
    expect(body.data.state.paused).toBe(false);
    expect(body.data.books).toHaveLength(TRADER_BOOKS.length);
    const bookNames = body.data.books.map((b: { book: string }) => b.book);
    for (const book of TRADER_BOOKS) {
      expect(bookNames).toContain(book);
    }

    const audit = await listAudit();
    expect(audit).toHaveLength(1);
    expect(audit[0].kind).toBe('api_call');
    expect(audit[0].caller).toBe('api');
    expect(audit[0].detail).toEqual({ command: 'status', args: {} });
  });

  it('2. POST kill with header x-trader-caller: owner-phone: 200, state killed, two audit rows', async () => {
    const { status, body } = await call(POST, 'POST', 'kill', '', {
      'x-trader-caller': 'owner-phone',
    });

    expect(status).toBe(200);
    expect(body.data.killed).toBe(true);

    const state = await getEngineState();
    expect(state.killed).toBe(true);
    expect(state.changedBy).toBe('owner-phone');
    expect(state.changedAt).toBe(NOW);

    const audit = await listAudit();
    expect(audit).toHaveLength(2);
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('api_call');
    expect(kinds).toContain('kill');
    const killRow = audit.find((a) => a.kind === 'kill');
    expect(killRow?.detail).toEqual({
      command: 'kill',
      args: {},
      via: 'api',
    });

    const flattenRes = await call(POST, 'POST', 'flatten');
    expect(flattenRes.status).toBe(200);
    expect(flattenRes.body.data.paused).toBe(true);
    expect(flattenRes.body.data.flattenRequestedAt).toBe(NOW);
    expect(flattenRes.body.data.killed).toBe(true);
  });

  it('3. unkill is not an HTTP command: after a kill, POST and GET unkill answer 404 like an unknown name, the state stays killed and no row is written', async () => {
    const killRes = await call(POST, 'POST', 'kill', '', {
      'x-trader-caller': 'owner-phone',
    });
    expect(killRes.status).toBe(200);
    expect(killRes.body.data.killed).toBe(true);
    const rowsAfterKill = (await listAudit()).length;

    const unknown = await call(POST, 'POST', 'no-such-command');
    expect(unknown.status).toBe(404);

    for (const [handler, method, query] of [
      [POST, 'POST', ''],
      [GET, 'GET', ''],
      [POST, 'POST', 'force=1'],
    ] as const) {
      const res = await call(handler, method, 'unkill', query, { 'x-trader-caller': 'someone-else' });
      expect(res.status).toBe(404);
      expect(res.body).toEqual(unknown.body);
    }

    const state = await getEngineState();
    expect(state.killed).toBe(true);
    expect(state.changedBy).toBe('owner-phone');
    expect(await listAudit({ kind: 'unkill' })).toHaveLength(0);
    expect((await listAudit()).length).toBe(rowsAfterKill);
  });

  it('3b. No HTTP control clears a kill: after a kill, POST pause, resume and flatten each answer 200 and leave killed true', async () => {
    const killRes = await call(POST, 'POST', 'kill');
    expect(killRes.body.data.killed).toBe(true);

    for (const name of ['pause', 'resume', 'flatten', 'kill'] as const) {
      const res = await call(POST, 'POST', name);
      expect(res.status).toBe(200);
      expect(res.body.data.killed).toBe(true);
      expect((await getEngineState()).killed).toBe(true);
    }
  });

  it('4. GET kill changes nothing: 405, the stored state is not killed, no audit row exists', async () => {
    const { status } = await call(GET, 'GET', 'kill');

    expect(status).toBe(405);
    const state = await getEngineState();
    expect(state.killed).toBe(false);
    const audit = await listAudit();
    expect(audit).toHaveLength(0);
  });

  it('5. Without the header: 401, no audit row and no state row', async () => {
    const { status } = await call(GET, 'GET', 'status', '', { authorization: '' });

    expect(status).toBe(401);
    const audit = await listAudit();
    expect(audit).toHaveLength(0);
    expect(await TraderState.countDocuments()).toBe(0);
  });

  it('6. GET positions?book=control&status=open after seeding control and manual open positions: 200 and only control returned', async () => {
    await insertPosition({
      positionId: 'pos-control',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: NOW - 10_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });
    await insertPosition({
      positionId: 'pos-manual',
      book: 'manual',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'ETHUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: NOW - 5_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });

    const { status, body } = await call(GET, 'GET', 'positions', 'book=control&status=open');

    expect(status).toBe(200);
    expect(body.data).toHaveLength(1);
    expect(body.data[0].positionId).toBe('pos-control');
    expect(body.data[0].book).toBe('control');
  });

  it('7. GET account?book=control after initAccount and seeded open position: 200, view ok, fetchTop called', async () => {
    await initAccount({
      book: 'control',
      startBalance: 1000,
      leverage: 1,
      dayKey: '2026-11-15',
      equityAtDayStart: 1000,
      dayLowEquity: 1000,
      updatedAt: NOW,
    });
    await insertPosition({
      positionId: 'pos-control-open',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: NOW - 1_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0.01,
      realisedPnl: null,
    });

    const { status, body } = await call(GET, 'GET', 'account', 'book=control');

    expect(status).toBe(200);
    expect(body.data.view.ok).toBe(true);
    expect(deps.fetchTop).toHaveBeenCalledWith('BTCUSDT');
  });

  it('8. GET explain?orderId=does-not-exist: 404 Order not found, and one api_call audit row exists', async () => {
    const { status, body } = await call(GET, 'GET', 'explain', 'orderId=does-not-exist');

    expect(status).toBe(404);
    expect(body).toEqual({ error: 'Order not found' });

    const audit = await listAudit();
    expect(audit).toHaveLength(1);
    expect(audit[0].kind).toBe('api_call');
  });

  it('9. GET audit?kind=api_call&limit=2 after three GET status calls: 200, returns 2 rows', async () => {
    await call(GET, 'GET', 'status');
    await call(GET, 'GET', 'status');
    await call(GET, 'GET', 'status');

    const { status, body } = await call(GET, 'GET', 'audit', 'kind=api_call&limit=2');

    expect(status).toBe(200);
    expect(body.data).toHaveLength(2);

    const auditAfter = await listAudit();
    expect(auditAfter).toHaveLength(4);
  });

  it('10. GET positions?book[$ne]=x: 400, body text does not contain $ne, no audit row', async () => {
    const { status, body, text } = await call(GET, 'GET', 'positions', 'book[$ne]=x');

    expect(status).toBe(400);
    expect(text).not.toContain('$ne');
    expect(JSON.stringify(body)).not.toContain('$ne');
    expect(body.error).toBe('Invalid request');

    const audit = await listAudit();
    expect(audit).toHaveLength(0);
  });

  it('11. GET evaluate?symbol=SOLUSDT with scored outcome: 200, one long entry intent, no order/position/score written', async () => {
    const barMs = 14_400_000;
    const barT = Math.floor(NOW / barMs) * barMs - barMs;
    const outcome: PerpScoreOutcome = {
      status: 'scored',
      symbol: 'SOLUSDT',
      interval: '4h',
      barT,
      score: 31,
      tier: 'tier_1',
      confidence: 0.8,
      components: [],
      inputs: {
        candles: 10,
        htfCandles: 5,
        hasFutures: true,
        hasSentiment: false,
        hasHtf: false,
      },
    };
    deps.scoreBars.mockResolvedValueOnce([outcome]);

    const { status, body } = await call(GET, 'GET', 'evaluate', 'symbol=SOLUSDT');

    expect(status).toBe(200);
    expect(body.data.decision.intents).toHaveLength(1);
    expect(body.data.decision.intents[0].symbol).toBe('SOLUSDT');
    expect(body.data.decision.intents[0].side).toBe('long');

    expect(await TraderOrder.countDocuments()).toBe(0);
    expect(await TraderPosition.countDocuments()).toBe(0);
    expect(await TraderScore.countDocuments()).toBe(0);
  });

  it('15. GET demo answers 200 with data.state.halted false; POST demo-halt answers 200 and state is halted; POST/GET demo-unhalt answer 404, state stays halted, no row written', async () => {
    const demoGetRes = await call(GET, 'GET', 'demo');
    expect(demoGetRes.status).toBe(200);
    expect(demoGetRes.body.data.state.halted).toBe(false);

    const haltRes = await call(POST, 'POST', 'demo-halt');
    expect(haltRes.status).toBe(200);
    const demoStateAfterHalt = await getDemoState();
    expect(demoStateAfterHalt.halted).toBe(true);

    const unknown = await call(POST, 'POST', 'no-such-command');
    expect(unknown.status).toBe(404);

    const rowsBeforeUnhalt = (await listAudit()).length;

    for (const [handler, method] of [
      [POST, 'POST'],
      [GET, 'GET'],
    ] as const) {
      const res = await call(handler, method, 'demo-unhalt');
      expect(res.status).toBe(404);
      expect(res.body).toEqual(unknown.body);
    }

    const stateStillHalted = await getDemoState();
    expect(stateStillHalted.halted).toBe(true);
    expect((await listAudit()).length).toBe(rowsBeforeUnhalt);
  });

  it('12. POST demo-flatten answers 200, the stored demo state is halted with a pending request. GET demo-flatten answers 405. POST demo-unhalt afterwards still answers 404 and the state stays halted', async () => {
    const postRes = await call(POST, 'POST', 'demo-flatten');
    expect(postRes.status).toBe(200);

    const stateAfterFlatten = await getDemoState();
    expect(stateAfterFlatten.halted).toBe(true);
    expect(stateAfterFlatten.haltReason).toBe('flatten');
    expect(stateAfterFlatten.flattenRequestedAt).toBe(NOW);
    expect(stateAfterFlatten.flattenRequestedBy).toBe('api');
    expect(stateAfterFlatten.flattenHandledAt).toBeNull();
    expect(stateAfterFlatten.flattenResult).toBeNull();

    const getRes = await call(GET, 'GET', 'demo-flatten');
    expect(getRes.status).toBe(405);

    const unknown = await call(POST, 'POST', 'no-such-command');
    expect(unknown.status).toBe(404);

    const unhaltRes = await call(POST, 'POST', 'demo-unhalt');
    expect(unhaltRes.status).toBe(404);
    expect(unhaltRes.body).toEqual(unknown.body);

    const stateStillHalted = await getDemoState();
    expect(stateStillHalted.halted).toBe(true);
    expect(stateStillHalted.flattenRequestedAt).toBe(NOW);
    expect(stateStillHalted.flattenHandledAt).toBeNull();
  });

  it('15. GET signals answers 200 with data.state.muted false. POST signals-mute answers 200 and the stored state is muted. POST signals-unmute and GET signals-unmute answer 404 with the same body as an unknown command, and the state stays muted', async () => {
    const signalsGetRes = await call(GET, 'GET', 'signals');
    expect(signalsGetRes.status).toBe(200);
    expect(signalsGetRes.body.data.state.muted).toBe(false);

    const muteRes = await call(POST, 'POST', 'signals-mute');
    expect(muteRes.status).toBe(200);
    const signalStateAfterMute = await getSignalState();
    expect(signalStateAfterMute.muted).toBe(true);

    const unknown = await call(POST, 'POST', 'no-such-command');
    expect(unknown.status).toBe(404);

    const rowsBeforeUnmute = (await listAudit()).length;
    for (const [handler, method] of [
      [POST, 'POST'],
      [GET, 'GET'],
    ] as const) {
      const res = await call(handler, method, 'signals-unmute');
      expect(res.status).toBe(404);
      expect(res.body).toEqual(unknown.body);
    }
    expect(await listAudit({ kind: 'signals_unmute' })).toHaveLength(0);
    expect((await listAudit()).length).toBe(rowsBeforeUnmute);

    const stateStillMuted = await getSignalState();
    expect(stateStillMuted.muted).toBe(true);
  });

  it('15b. Once muted, no HTTP command of the interface clears the mute: a second signals-mute, the signals read, and every other control leave it muted', async () => {
    expect((await call(POST, 'POST', 'signals-mute')).status).toBe(200);
    expect((await getSignalState()).muted).toBe(true);

    const second = await call(POST, 'POST', 'signals-mute');
    expect(second.status).toBe(200);
    expect((await getSignalState()).muted).toBe(true);

    const read = await call(GET, 'GET', 'signals');
    expect(read.status).toBe(200);
    expect(read.body.data.state.muted).toBe(true);
    expect((await getSignalState()).muted).toBe(true);

    for (const control of ['pause', 'resume', 'kill', 'flatten', 'demo-halt', 'demo-flatten']) {
      const res = await call(POST, 'POST', control);
      expect(res.status).toBe(200);
      expect((await getSignalState()).muted).toBe(true);
    }
  });
});
