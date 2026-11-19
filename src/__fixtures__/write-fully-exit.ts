/**
 * Child process for src/lib/write-fully.test.ts: writes `bytes` characters (the last four 'END\n')
 * to stdout with writeFully and then calls process.exit(0) at once, as scripts/ops/trader.ts does.
 * Usage: tsx src/__fixtures__/write-fully-exit.ts <bytes>
 */
import { writeFully } from '../lib/write-fully';

const bytes = Number(process.argv[2]);
const text = `${'x'.repeat(bytes - 4)}END\n`;

writeFully(text)
  .then(() => process.exit(0))
  .catch(() => process.exit(1));
