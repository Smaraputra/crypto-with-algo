'use client';

import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import { PageHeader, Panel, SegmentedControl, StateNotice, type SegmentedControlOption } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import { cn } from '@/lib/utils';
import type { ExitCategory } from '@/lib/trader/pairs';
import type { TraderBook } from '@/lib/trader/types';
import type { PairDiff, RuleSettingRow, VersionCell, VersionsData } from '@/lib/trader/web/views';
import { CompareDotPlot } from './CompareDotPlot';
import { directionClass, formatDuration, formatPct, formatUsdt } from './format';
import { bookTag } from './labels';
import { PairRail } from './PairRail';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { CONTROL_GROUP, PAIR_GROUP } from './VersionMap';

export interface TraderCompareScreenProps {
  initialData: VersionsData;
  /** The version ?version= named, or the current one when the URL gave none. */
  initialVersion: number;
}

const BOOK_ORDER: TraderBook[] = [...CONTROL_GROUP, ...PAIR_GROUP];

const GROUP_LABELS: Record<RuleSettingRow['group'], string> = {
  signal: 'Signal',
  exit: 'Exit',
  order: 'Order',
  weights: 'Price composite weights',
};

const DAY_MS = 86_400_000;

/** Total entries of a cell's entriesPerDay over the span from its first to its last day inclusive. */
function entriesPerDayText(cell: VersionCell): string {
  const days = cell.entriesPerDay;
  if (days.length === 0) return 'n/a';
  const total = days.reduce((s, d) => s + d.long + d.short, 0);
  const spanDays = Math.round((days[days.length - 1].day - days[0].day) / DAY_MS) + 1;
  return (total / Math.max(spanDays, 1)).toFixed(1);
}

/* The exit mix: three named categories each get a solid, every other category is hatched. */
const EXIT_STYLES: { category: ExitCategory; label: string; swatch: string }[] = [
  { category: 'time_stop', label: 'Time stop', swatch: 'bg-foreground' },
  { category: 'stop', label: 'Stop', swatch: 'bg-ink-2' },
  { category: 'information', label: 'Information exit', swatch: 'bg-muted-foreground' },
];
// Key order is the bar's segment order. No control word appears as a quoted string in a web file (route.test 9),
// so the operator-close category is named by its key only and labelled in plain words.
const EXIT_LABELS: Record<ExitCategory, string> = {
  time_stop: 'time stop',
  stop: 'stop',
  information: 'information exit',
  trail: 'trailing stop',
  liquidation: 'liquidation',
  flatten: 'operator close',
  target: 'take profit',
  other: 'other',
};
const EXIT_ORDER = Object.keys(EXIT_LABELS) as ExitCategory[];

/** The 100% stacked bar of how a book's trades ended, each segment titled; hatched for the rest categories. */
function ExitsBar({ exits, book }: { exits: Partial<Record<ExitCategory, number>>; book: TraderBook }) {
  const total = EXIT_ORDER.reduce((s, k) => s + (exits[k] ?? 0), 0);
  if (total === 0) return <span className="text-muted-foreground">n/a</span>;
  const srText = EXIT_ORDER.filter((k) => (exits[k] ?? 0) > 0)
    .map((k) => `${EXIT_LABELS[k]} ${exits[k]}`)
    .join(', ');
  return (
    <div className="flex h-3 rounded-[4px] overflow-hidden w-full min-w-[120px]" role="img" aria-label={`${bookTag(book)}: ${srText}`}>
      {EXIT_ORDER.map((k) => {
        const count = exits[k] ?? 0;
        if (count === 0) return null;
        const named = EXIT_STYLES.find((s) => s.category === k);
        return (
          <span
            key={k}
            title={`${EXIT_LABELS[k]}: ${count}`}
            className={named ? named.swatch : 'cell-absent'}
            style={{ width: `${(count / total) * 100}%` }}
          />
        );
      })}
      <span className="sr-only">{srText}</span>
    </div>
  );
}

/** Panel a: every book a column, every setting a row; a twin's differing value is bold, an equal one muted. */
export function RuleSettingsMatrix({ settings }: { settings: VersionsData['ruleSettings'] }) {
  const groups: RuleSettingRow['group'][] = ['signal', 'exit', 'order', 'weights'];
  return (
    <>
      <p className="text-[13px] text-muted-foreground mb-3">
        Settings of engine version {settings.engineVersion} (current). Earlier versions are described in the
        engine change list.
      </p>
      <div className="overflow-x-auto rounded-[14px] border border-line bg-card">
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">Rule settings of every book, books as columns</caption>
          <thead>
            <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
              <th scope="col" className="sticky left-0 bg-card py-2 px-2 text-left">Setting</th>
              {BOOK_ORDER.map((b) => (
                <th key={b} scope="col" className="py-2 px-2 text-left">{bookTag(b)}</th>
              ))}
            </tr>
          </thead>
          {groups.map((group) => {
            const rows = settings.rows.filter((r) => r.group === group);
            if (rows.length === 0) return null;
            return (
              <tbody key={group} className="divide-y divide-line border-t border-line">
                <tr>
                  <th scope="rowgroup" colSpan={BOOK_ORDER.length + 1} className="py-2 px-2 text-left">
                    <span className="text-[13px] font-semibold text-muted-foreground">{GROUP_LABELS[group]}</span>
                  </th>
                </tr>
                {rows.map((row) => (
                  <tr key={row.key}>
                    <th scope="row" className="sticky left-0 bg-card py-2 px-2 text-left text-[14px] font-semibold text-foreground">
                      {row.label}
                    </th>
                    {BOOK_ORDER.map((book) => {
                      const v = row.values[book];
                      if (v === undefined) {
                        return <td key={book} className="py-2 px-2 text-[13px] text-muted-foreground">n/a</td>;
                      }
                      const twin = settings.twins[book];
                      const tone =
                        twin === undefined
                          ? 'text-foreground'
                          : row.values[twin]?.full === v.full
                            ? 'text-muted-foreground'
                            : 'font-semibold text-foreground';
                      return (
                        <td key={book} className={cn('py-2 px-2 text-[13px]', tone)} title={v.full}>
                          {v.short}
                          <span className="sr-only"> ({v.full})</span>
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            );
          })}
        </table>
      </div>
      <p className="text-[13px] text-muted-foreground mt-3">
        Where a book has a twin, a setting that differs from the twin is bold; an identical one is muted.
      </p>
    </>
  );
}

/** Panel c: per-book statistics of one version. Withheld rows keep only counts. */
export function OtherStatsTable({ cells }: { cells: VersionCell[] }) {
  const byBook = new Map(cells.map((c) => [c.book, c]));
  const rows = BOOK_ORDER.filter((b) => byBook.has(b));
  return (
    <div className="overflow-x-auto rounded-[14px] border border-line bg-card">
      <table className="w-full text-left border-collapse">
        <caption className="sr-only">Per-book statistics for the selected version</caption>
        <thead>
          <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
            <th scope="col" className="py-3.5 px-4">Book</th>
            <th scope="col" className="py-3.5 px-4 text-right">Closed</th>
            <th scope="col" className="py-3.5 px-4">Hit rate</th>
            <th scope="col" className="py-3.5 px-4 text-right">Average hold</th>
            <th scope="col" className="py-3.5 px-4 text-right">Fees a trade</th>
            <th scope="col" className="py-3.5 px-4 text-right">Entries a day</th>
            <th scope="col" className="py-3.5 px-4">How trades ended</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line text-[14px]">
          {rows.map((book) => {
            const cell = byBook.get(book) as VersionCell;
            // No stats without a withheld mark means no closed trades with a result: that is n/a, not withheld.
            const withheldText = cell.withheld === 'p1a-rule' ? 'never shown' : cell.withheld !== undefined ? 'withheld' : 'n/a';
            const stats = cell.stats;
            return (
              <tr key={book} className="hover:bg-muted/40 transition-colors">
                <th scope="row" className="py-3.5 px-4 font-semibold text-foreground text-left">{bookTag(book)}</th>
                <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">{cell.closed}</td>
                {stats !== undefined ? (
                  <>
                    <td className="py-3.5 px-4">
                      {stats.hitRate !== null ? (
                        <div className="flex items-center gap-2">
                          <span className="font-sans tabular-nums text-foreground">{(stats.hitRate * 100).toFixed(1)}%</span>
                          <span className="h-1.5 w-10 rounded-full bg-muted inline-block" aria-hidden="true">
                            <span className="block h-full rounded-full bg-ink-2" style={{ width: `${stats.hitRate * 100}%` }} />
                          </span>
                        </div>
                      ) : (
                        <span className="text-muted-foreground">n/a</span>
                      )}
                    </td>
                    <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                      {stats.avgHoldMs !== null ? formatDuration(stats.avgHoldMs) : <span className="text-muted-foreground">n/a</span>}
                    </td>
                    <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                      {stats.feesPerTrade !== null ? formatUsdt(stats.feesPerTrade) : <span className="text-muted-foreground">n/a</span>}
                    </td>
                    <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">{entriesPerDayText(cell)}</td>
                    <td className="py-3.5 px-4">
                      <ExitsBar exits={stats.exits} book={book} />
                    </td>
                  </>
                ) : (
                  <>
                    <td className="py-3.5 px-4 text-muted-foreground">{withheldText}</td>
                    <td className="py-3.5 px-4 text-right text-muted-foreground">{withheldText}</td>
                    <td className="py-3.5 px-4 text-right text-muted-foreground">{withheldText}</td>
                    <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">{entriesPerDayText(cell)}</td>
                    <td className="py-3.5 px-4 text-muted-foreground">{withheldText}</td>
                  </>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Panel d: the dynamic-minus-static mean diff of every pair of the selected version. */
export function PairDiffsTable({ diffs }: { diffs: PairDiff[] }) {
  return (
    <>
      <div className="overflow-x-auto rounded-[14px] border border-line bg-card">
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">Dynamic minus static difference per closed pair for the selected version</caption>
          <thead>
            <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
              <th scope="col" className="py-3.5 px-4">Pair</th>
              <th scope="col" className="py-3.5 px-4">Closed pairs</th>
              <th scope="col" className="py-3.5 px-4 text-right">Difference a trade</th>
              <th scope="col" className="py-3.5 px-4">Notes</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line text-[14px]">
            {diffs.map((d) => (
              <tr key={d.signal} className="hover:bg-muted/40 transition-colors">
                <th scope="row" className="py-3.5 px-4 font-semibold text-foreground text-left">
                  {bookTag(d.dynamicBook)} minus {bookTag(d.staticBook)}
                </th>
                <td className="py-3.5 px-4">
                  <div className="w-[120px]">
                    <PairRail
                      closed={d.closedPairs}
                      min={d.min}
                      label={`${bookTag(d.dynamicBook)} minus ${bookTag(d.staticBook)}`}
                    />
                  </div>
                </td>
                <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                  {d.diff !== undefined ? (
                    <div className="flex flex-col items-end">
                      <span className={cn('font-medium', directionClass(d.diff.mean))}>
                        {/* The pair report's diff is a fraction of entry notional (as on the book page): x100 for percent. */}
                        {formatPct(d.diff.mean * 100, { signed: true })}
                      </span>
                      {d.diff.interval !== null ? (
                        <span className="text-[12px] text-muted-foreground">
                          95%: {formatPct(d.diff.interval[0] * 100, { signed: true })} to {formatPct(d.diff.interval[1] * 100, { signed: true })}
                        </span>
                      ) : null}
                    </div>
                  ) : (
                    <span className="text-muted-foreground">withheld</span>
                  )}
                </td>
                <td className="py-3.5 px-4 text-muted-foreground text-[13px]">
                  {d.closedPairs < d.min ? `appears at ${d.min} pairs` : ''}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-[13px] text-muted-foreground mt-3">
        A pair&apos;s difference is shown once 100 pairs have closed in the version.
      </p>
    </>
  );
}

export function TraderCompareScreen({ initialData, initialVersion }: TraderCompareScreenProps) {
  const router = useRouter();
  const [version, setVersion] = useState<number>(initialVersion);

  const query = useTraderView<VersionsData>(
    'versions',
    {},
    initialData,
    { staleTime: 60_000, refetchInterval: 300_000 }
  );
  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader title="Compare books" description="Settings and results of every book side by side. Read only." />
        <TraderNav current="compare" />
        {query.isError ? (
          <StateNotice
            kind="error"
            title="The compare data did not load."
            description={query.error?.message}
            action={
              <Button
                type="button"
                variant="outline"
                onClick={() => query.refetch()}
                className="min-h-[44px] px-4 rounded-[12px] font-semibold"
              >
                Try again
              </Button>
            }
          />
        ) : (
          <StateNotice kind="loading" title="Loading the compare data..." />
        )}
      </div>
    );
  }

  const versionOptions: SegmentedControlOption[] = data.versions.map((v) => ({
    value: String(v),
    label: `v${v}`,
  }));
  const handleVersionChange = (next: string) => {
    const v = Number(next);
    setVersion(v);
    router.replace(`/trader/compare?version=${v}`, { scroll: false });
  };

  const versionCells = data.cells.filter((c) => c.version === version);
  const versionDiffs = data.pairDiffs.filter((d) => d.version === version);

  return (
    <div className="space-y-6">
      <PageHeader title="Compare books" description="Settings and results of every book side by side. Read only." />
      <TraderNav current="compare" />

      <div className="max-w-full overflow-x-auto">
        <SegmentedControl
          options={versionOptions}
          value={String(version)}
          onChange={handleVersionChange}
          legend="Engine version"
        />
      </div>

      <div className="space-y-6">
        <Panel title="Rule settings" level={2}>
          <RuleSettingsMatrix settings={data.ruleSettings} />
        </Panel>

        <Panel title="Mean result a trade" level={2}>
          <CompareDotPlot data={data} version={version} />
        </Panel>

        <Panel title="Other statistics" level={2}>
          {/* The legend sits in the body, not the Panel's shrink-0 action slot, so it wraps on a phone. */}
          <p className="mb-3 text-[13px] text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1">
            How trades ended:
            {EXIT_STYLES.map((s) => (
              <span key={s.category} className="inline-flex items-center gap-1.5">
                <span className={cn('inline-block w-3 h-3 rounded-[2px]', s.swatch)} aria-hidden="true" />
                {s.label}
              </span>
            ))}
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block w-3 h-3 rounded-[2px] cell-absent" aria-hidden="true" />
              Take profit and other
            </span>
          </p>
          <OtherStatsTable cells={versionCells} />
        </Panel>

        <Panel title="Dynamic minus static, per pair" level={2}>
          {versionDiffs.length === 0 ? (
            <StateNotice kind="empty" title="No pairs have rows in this version." />
          ) : (
            <PairDiffsTable diffs={versionDiffs} />
          )}
        </Panel>
      </div>

      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />
      {data.truncatedBooks.length > 0 ? (
        <p className="text-[13px] text-muted-foreground">
          Some books reached the 1,000 row read limit, so their counts may be low.
        </p>
      ) : null}
    </div>
  );
}
