import { z } from 'zod';

/** Limits on what one account can store. */
export const MAX_PORTFOLIOS_PER_USER = 20;
export const MAX_HOLDINGS_PER_PORTFOLIO = 200;
export const MAX_TRANSACTIONS_PER_PORTFOLIO = 2_000;
export const MAX_NOTE_LENGTH = 500;

/** The trade fields that both transaction routes accept. */
export const transactionFields = {
  type: z.enum(['buy', 'sell']),
  quantity: z.number().positive(),
  price: z.number().nonnegative(),
  date: z
    .string()
    .max(40)
    .refine((value) => !Number.isNaN(Date.parse(value)), 'Invalid date')
    .optional(),
  notes: z.string().max(MAX_NOTE_LENGTH, `Note is limited to ${MAX_NOTE_LENGTH} characters`).optional(),
  fee: z.number().nonnegative().optional(),
};

/** Why another transaction does not fit, or null when it does. */
export function transactionLimitError(
  holdings: ReadonlyArray<{ transactions: readonly unknown[] }>
): string | null {
  const stored = holdings.reduce((sum, holding) => sum + holding.transactions.length, 0);
  return stored >= MAX_TRANSACTIONS_PER_PORTFOLIO
    ? `Maximum of ${MAX_TRANSACTIONS_PER_PORTFOLIO} transactions per portfolio`
    : null;
}
