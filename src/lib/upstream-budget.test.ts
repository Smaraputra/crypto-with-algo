// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { mockEval } = vi.hoisted(() => ({ mockEval: vi.fn() }));
vi.mock('./redis', () => ({ ioRedisClient: { eval: mockEval } }));

import { createUpstreamBudget } from './upstream-budget';
import { UpstreamBusyError } from './upstream-busy-error';

const USED_UP = [0, 0, Date.now() + 1_000];

beforeEach(() => {
  mockEval.mockReset();
});

describe('createUpstreamBudget', () => {
  it('calls Binance while the budget lasts', async () => {
    mockEval.mockResolvedValue([1, 99, 0]);
    await expect(createUpstreamBudget('t', 5)(async () => 'data')).resolves.toBe('data');
  });

  it('does not call Binance once the budget is used up', async () => {
    mockEval.mockResolvedValue(USED_UP);
    const fetcher = vi.fn();
    await expect(createUpstreamBudget('t', 5)(fetcher)).rejects.toBeInstanceOf(UpstreamBusyError);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('counts every visitor together and every budget apart', async () => {
    mockEval.mockResolvedValue([1, 99, 0]);
    const first = createUpstreamBudget('first', 5);
    await first(async () => 1);
    await first(async () => 2);
    await createUpstreamBudget('second', 5)(async () => 3);
    const keys = mockEval.mock.calls.map((call) => call[2]);
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it('still answers the admin when other accounts have used it up', async () => {
    mockEval.mockResolvedValue(USED_UP);
    const run = createUpstreamBudget('t', 5);
    await expect(run(async () => 'data', { isAdmin: true })).resolves.toBe('data');
  });

  it('answers when the limiter itself is down', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockEval.mockRejectedValue(new Error('redis down'));
    await expect(createUpstreamBudget('t', 5)(async () => 'data')).resolves.toBe('data');
  });
});
