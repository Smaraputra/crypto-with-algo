/**
 * A check that a collection really has the unique indexes the follower's money rules rest on.
 *
 * One active trade per coin, one recovery per loss, one row per client order id, one number per
 * finished trade and one state row per venue are ALL enforced by unique indexes and by nothing
 * else. On a connection that does not build indexes by itself, or after an index was dropped, the
 * stores would accept two active trades on one coin and two claims of one order. So the follower
 * must not run a single pass before every store's indexes were built AND read back.
 */

export interface RequiredIndex {
  /** The fields of the index, in order, with their direction. */
  key: Record<string, 1 | -1>;
  /** The partial filter the index must have, or undefined when it must have none. */
  partial?: Record<string, unknown>;
}

interface IndexView {
  key?: Record<string, unknown>;
  unique?: boolean;
  partialFilterExpression?: Record<string, unknown>;
}

/** A model, as far as the check needs it. */
export interface IndexedCollection {
  collection: {
    collectionName: string;
    indexes(): Promise<unknown[]>;
  };
}

/** Stable text of a value: the keys of every object in a fixed order. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map((v) => canonical(v)).join(',')}]`;
  }
  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

/**
 * Throws an Error naming the first required index that is missing, is not unique, or has another
 * partial filter. The fields of an index are compared in their order, the keys of a filter in any order.
 */
export async function assertUniqueIndexes(model: IndexedCollection, required: readonly RequiredIndex[]): Promise<void> {
  const name = model.collection.collectionName;
  let found: IndexView[];
  try {
    found = (await model.collection.indexes()) as IndexView[];
  } catch (err) {
    throw new Error(`the indexes of ${name} cannot be read: ${err instanceof Error ? err.message : String(err)}`);
  }
  for (const want of required) {
    const wantKey = JSON.stringify(Object.entries(want.key));
    const wantPartial = want.partial === undefined ? null : canonical(want.partial);
    const ok = found.some((have) => {
      if (have.unique !== true) return false;
      if (JSON.stringify(Object.entries(have.key ?? {})) !== wantKey) return false;
      const havePartial = have.partialFilterExpression === undefined ? null : canonical(have.partialFilterExpression);
      return havePartial === wantPartial;
    });
    if (!ok) {
      throw new Error(`${name} has no unique index ${wantKey}${wantPartial === null ? '' : ` with the filter ${wantPartial}`}`);
    }
  }
}
