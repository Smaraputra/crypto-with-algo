"""
Timing of study AS1: a synthetic panel, a sample of lines and the size of the artifacts. SANDBOX, exploration, no claim.

The command times a sample of the AS1 lines on made-up data of the real panel's shape and projects the size of the four
artifacts (`daily.parquet`, `weights.parquet`, `funding.parquet` and `features.parquet`) to the real span of 1,827 days
and to 3,000 days, against the limit of 40 GB. It prints seconds and bytes and no figure of any cell. It reads no pull
and no file of real data, runs no registered study, writes no log and leaves no file behind: the four files are written
under `--out` (an empty folder or one that does not exist), measured and deleted.

    python -m sandbox.as1_timing --timing --out DIR [--lines N] [--days D] [--coins C]

Exit 0 when the projection on the real span is within the limit, 1 when it is over, 2 for a bad argument or a failed
run. The number of worker processes is the environment variable `AS1_WORKERS` of the study (default 1, at most 6).

Every draw comes from `as1_declaration.STUDY_TIMING_SEED`, read once by `timing_seed`, through the keyed streams of
`timing_streams`. The declared module and sign seeds of the registered run are never read here.

The code is the AS1 counterpart of the XS2 timing section (`xs2_flow_activity.py`, section 10), kept in a module of its
own so that no committed file and no assertion of the study tests changes. Build part 62f3.
"""

from __future__ import annotations

import argparse
import contextlib
import resource
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from sandbox import EXPLORE_END_MS, book
from sandbox import as1_artifacts as art
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.studies import as1_activity_states as study
from sandbox.x1_cells import STATUS_OK, CellResult, ControlResult
from sandbox.x1_universe import UniverseData

# CHOICE: the constants below that carry a value of XS2 (itself a copy of X1's) are copies, each tied to XS2's by a
# test. `SIZE_LIMIT_BYTES` is X1's limit of 40 GB in `x1_cross_section.py`, the only size limit written for this
# family. The real panel, 2020-01-01 to 2024-12-31 inclusive, holds 1,827 days and the limit is judged on it, and the
# study brief's "about 3,000 days" is projected too, as a second figure. The timing panel starts on day 17,167 since
# 1970-01-01, which is 2017-01-01, and its default of 2,900 days ends on 2024-12-09, before the end of exploration. 400
# coins is the real panel's coin count scale, as in X1 and XS2.
SIZE_LIMIT_BYTES = 40 * 10**9
REAL_DAYS = 1_827
PROJECTED_DAYS = (REAL_DAYS, 3_000)
TIMING_START_DAY = 17_167
TIMING_DAYS = 2_900
TIMING_COINS = 400
DAY_MS = book.DAY_MS
HOUR_MS = 3_600_000
# CHOICE: the longest panel the command accepts, so that its last day is 2024-12-31 (day 20,088) and no day is on or
# after 2025-01-01. XS2 computes the same bound inside its `run_timing`. Here it is one constant that `run_timing`,
# `timing_panel` and the tests share.
TIMING_MAX_DAYS = EXPLORE_END_MS // DAY_MS - TIMING_START_DAY
# CHOICE: the shortest panel and the fewest coins and lines the command accepts, as XS2's. The ten signal coins are
# always in the panel, so 11 coins is the least that leaves a coin outside them, 40 days is the least on which a one-day
# book can hold, and the fewest lines are one delay pair.
TIMING_MIN_DAYS = 40
TIMING_MIN_COINS = len(book.COIN_SLIPPAGE_BPS) + 1
TIMING_MIN_LINES = 2
# CHOICE: the lookbacks that size the artifacts: the shortest turns the book over fastest and the longest is the other
# end, as XS2's `SIZE_SAMPLE_LOOKBACKS` of 1 and 30. They are taken per signal here, because `vret` has no lookback 1:
# the shortest of each signal first, then the longest of each. A `rev` book has the rows of its `mom` book (a test of
# build brief 32e2 for XS2), so only `mom` is sampled. The lookbacks between the two and `rev` are estimated and not
# measured.
SIZE_SAMPLE_PAIRS = (
    *((name, min(decl.LOOKBACKS_BY_SIGNAL[name])) for name in decl.SIGNALS),
    *((name, max(decl.LOOKBACKS_BY_SIGNAL[name])) for name in decl.SIGNALS),
)
SIGNAL_COINS = tuple(sorted(book.COIN_SLIPPAGE_BPS))
# CHOICE: the median quote value of one trade, the spread of the per-coin trade size and the spread of its day to day
# change are stand-ins, as the share of taker-buy volume of XS2's `timing_flow` is. They are timing only and have no
# source. The median is a hundredth of the median quote volume of a coin-day of `timing_panel` (about 1), so a coin-day
# has about a hundred trades and the count moves with the draws. The day to day change keeps the quote value of a trade
# from being the same on every day of a coin, so the `ats` scores are neither the quote volume nor a constant.
TRADE_SIZE_QUOTE = 0.01
TRADE_SIZE_LOG_SD = 0.5
TRADE_SIZE_DAY_SD = 0.3
NOT_TIMED = (
    "the readers of the um-1d and um-funding pulls with the classes file (feat.open_market), the rebuild of the "
    "declaration (code_digest included), read_preflight and check_preflight, check_starts, to_result and "
    "runner.validate_results, the report tables, and the runner's own steps (dataset fingerprints, the look-ahead "
    "check of causal_cases, the sha256 of the four artifacts, the log)"
)

BookKind = tuple[str, int, int, int]  # (weights, H, U, delay)
GroupKind = tuple[str, int, int]  # (weights, H, U)


# CHOICE: copy of XS2's `_peak_memory_mb`, itself a copy of X1's (an underscore name is not imported). A test ties it to
# XS2's on a faked `getrusage`.
def _peak_memory_mb() -> tuple[float, float]:
    """The peak resident memory of this process and of its largest finished child, in MB."""
    # Linux reports kilobytes, macOS bytes.
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return (
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale,
        resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale,
    )


# 1. The seed and its streams


def timing_seed() -> int:
    """The one seed of the timing run: `as1_declaration.STUDY_TIMING_SEED`, read at the call and not at import.

    Refused with a ValueError when it is not a plain int or is a reserved seed. This is the only place of the module
    that reads an attribute named like a seed. The declared module and sign seeds of the registered run are never read.
    """
    value = decl.STUDY_TIMING_SEED
    if isinstance(value, bool) or not isinstance(value, int) or decl.seed_is_reserved(value):
        raise ValueError("the timing seed must be a plain int that is not a reserved seed")
    return value


def timing_streams(seed: int) -> tuple[np.random.Generator, np.random.Generator]:
    """The panel stream and the trades stream of a timing run, keyed `[seed, 1]` and `[seed, 2]`.

    This is the only function of the module that builds a generator. The keyed pairs keep both streams apart from the
    sign stream `default_rng([seed])` of the engine and from the module streams `default_rng([seed, h])`, where h is a
    hash of a line id.
    """
    return np.random.default_rng([seed, 1]), np.random.default_rng([seed, 2])


# 2. The synthetic panel, the trades array and the market


# CHOICE: copy of XS2's `timing_panel` (itself C1m's), with two changes. The generator is the argument `rng` and the
# line that built it from a seed is gone, so that the panel draws from the stream `timing_streams` gives it, and a panel
# whose last day would be on or after 2025-01-01 is refused. With `np.random.default_rng(S)` passed in, the draws are
# XS2's `timing_panel(n, d, seed=S)` in the same order, and a test ties the two. X1's `timing_panel` is not used,
# because its only whole-life coin is BTC, so it cannot hold the ten signal coins as columns.
def timing_panel(
    n_coins: int, n_days: int, rng: np.random.Generator, start_day: int = TIMING_START_DAY
) -> tuple[book.Panel, dict[str, pd.DataFrame]]:
    """A synthetic panel of the real panel's shape and one funding frame per coin (`time`, `rate`, `intervalHours`).

    The coins are the ten signal coins, which live the whole panel (as the real ones do), and `n_coins - 10` others
    named `S0001USDT` and on, with ragged listing dates: a listing day drawn uniformly over the first four fifths of the
    panel, and a third of them ending after a life of 150 days or more. The symbols are ascending. The first day is
    `start_day`. Daily log returns are independent with a standard deviation of 0.03. Funding is three settlements a
    day, with small rates. Timing only: nothing here is a market.
    """
    if n_coins < TIMING_MIN_COINS:
        raise ValueError(f"the panel needs at least {TIMING_MIN_COINS} coins: the ten signal coins and one other")
    if start_day + n_days > EXPLORE_END_MS // DAY_MS:
        raise ValueError("the timing panel would reach the sealed span")
    others = tuple(f"S{i:04d}USDT" for i in range(1, n_coins - len(SIGNAL_COINS) + 1))
    symbols = tuple(sorted((*SIGNAL_COINS, *others)))
    is_signal = np.array([s in SIGNAL_COINS for s in symbols])
    z = rng.standard_normal((n_days, n_coins)) * 0.03
    close = np.exp(np.cumsum(z, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    first = rng.integers(0, max(1, int(0.8 * n_days)), n_coins)
    last = np.full(n_coins, n_days)
    ends = rng.random(n_coins) < 0.33
    life = rng.integers(min(150, n_days // 2), n_days, n_coins)
    first[is_signal] = 0
    ends[is_signal] = False
    last[ends] = np.minimum(first[ends] + life[ends], n_days)
    day = np.arange(n_days)[:, None]
    present = (day >= first[None, :]) & (day < last[None, :])

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(present, a, np.nan)

    panel = book.Panel(
        days=(start_day + np.arange(n_days, dtype=np.int64)) * DAY_MS,
        symbols=symbols,
        open=keep(opens),
        high=keep(top),
        low=keep(bottom),
        close=keep(close),
        volume=keep(quote / close),
        quote_volume=keep(quote),
    )
    times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * HOUR_MS).ravel()
    funding = {
        symbol: pd.DataFrame(
            {
                "time": times,
                "rate": rng.normal(0.00005, 0.0002, len(times)),
                "intervalHours": np.full(len(times), 8.0),
            }
        )
        for symbol in panel.symbols
    }
    return panel, funding


# CHOICE: the counterpart of XS2's `timing_flow`, which draws a taker-buy share of the volume. AS1 reads the daily trade
# count, so this draws a whole count of at least 1 on every day with a bar. Every coin-day with a bar is then usable for
# all three signals (a finite quote volume above 0 and a trade count above 0), which a real panel is not: it has
# unusable days and masked months. So the synthetic scores are denser than real ones and the byte sample is expected to
# be the larger one. As XS2's `timing_flow` says, this is expected and not proven for the bytes.
def timing_trades(panel: book.Panel, rng: np.random.Generator) -> np.ndarray:
    """The daily trade count of a timing panel: float64 of the panel's shape, NaN where the panel has no bar and a whole
    number of at least 1 where it has one. Timing only: nothing here is a market.

    Two draws: the first sets a per-coin trade size around `TRADE_SIZE_QUOTE`, the second a factor of each coin-day
    around 1 (`TRADE_SIZE_DAY_SD`). The count of a coin-day is the quote volume divided by the product, rounded down,
    plus one.
    """
    size = np.exp(rng.normal(np.log(TRADE_SIZE_QUOTE), TRADE_SIZE_LOG_SD, panel.open.shape[1]))
    daily = np.exp(TRADE_SIZE_DAY_SD * rng.standard_normal(panel.open.shape))
    return np.where(book.has_bar(panel), np.floor(panel.quote_volume / (size[None, :] * daily)) + 1.0, np.nan)


# CHOICE: this is the one place outside the study's `build_market` that constructs an `AS1Market`, as XS2's
# `timing_market` is for an `XS2Market`. `build_market` needs a declaration and refuses a panel whose last day plus one
# day passes the end of exploration, and the timing has no declaration (the made-up panel is checked by `timing_panel`
# instead). `masked_months` is an empty tuple of months for each signal, so a synthetic panel has no masked month. The
# first month of each window is the panel's first month, 2017-01, and no part of the timing reads it.
def timing_market(
    panel: book.Panel, funding: Mapping[str, pd.DataFrame], rng: np.random.Generator
) -> tuple[study.AS1Market, float, float]:
    """The market of a timing panel, and the seconds of its trades array and of its scores.

    The universe is a stand-in with no classes and no reader counters (`score_part`, `book_prepared` and the writers
    read its panel and its funding only). The scores are `feat.scores_from_activity` on the whole panel, as
    `build_market` calls it, with every signal and the declared lookbacks.
    """
    started = time.perf_counter()
    trades = timing_trades(panel, rng)
    trades_seconds = time.perf_counter() - started
    universe = UniverseData(
        panel=panel,
        funding=funding,
        coins={},
        missing_bars=(),
        no_rows_count=0,
        unclassified_sealed_only=0,
        reader_totals={},
        classes_sha256="0" * 64,
        exchange_info_sha256="0" * 64,
    )
    activity = feat.ActivityMarket(universe, trades)
    started = time.perf_counter()
    scores = feat.scores_from_activity(panel, trades, masked_months={s: () for s in decl.SIGNALS}, signals=decl.SIGNALS)
    scores_seconds = time.perf_counter() - started
    market = study.AS1Market(
        activity=activity, scores=scores, kept=decl.SIGNALS, windows={s: ("2017-01", ()) for s in decl.SIGNALS}
    )
    return market, trades_seconds, scores_seconds


# 3. The grid, the sample and the counts


# CHOICE: copy of XS2's `grid_groups` on the AS1 declaration.
def grid_groups() -> tuple[GroupKind, ...]:
    """The groups `(weights, H, U)` of the grid, in order: eight, the combination U = 100 with H = 1 being excluded."""
    return tuple(sorted({(c.weights, c.H, c.U) for c in decl.expand_cells()}))


# CHOICE: the counterpart of XS2's `size_sample_cells`, with the pairs of a signal and a lookback in place of XS2's
# lookbacks, because `vret` has no lookback 1.
def size_sample_cells() -> tuple[decl.AS1Cell, ...]:
    """The lines that size the artifacts, each at delay 0 followed by its delay-1 partner, in the order that makes any
    prefix cover the most kinds: by pair of signal and lookback (the shortest first), then group, the groups varying
    fastest.

    Every group `(weights, H, U)` x each of the six pairs of `SIZE_SAMPLE_PAIRS` x `mom` x both delays, 8 x 6 x 2 = 96
    lines, so the first 16 lines hold every group. Every line is a line of the grid.
    """
    return tuple(
        decl.AS1Cell(name, length, "mom", hold, universe, weights, delay)
        for name, length in SIZE_SAMPLE_PAIRS
        for weights, hold, universe in grid_groups()
        for delay in decl.DELAYS
    )


# CHOICE: copy of XS2's `timing_sample`.
def timing_sample(n_lines: int) -> tuple[decl.AS1Cell, ...]:
    """The first `n_lines` lines of the sizing sample, delay pairs together. An odd `n_lines` is rounded down to a whole
    pair and more than the sample holds is cut to it.

    Raises ValueError when `n_lines` is below `TIMING_MIN_LINES` (one delay pair).
    """
    if n_lines < TIMING_MIN_LINES:
        raise ValueError(f"--lines must be at least {TIMING_MIN_LINES}: one delay pair")
    return size_sample_cells()[: n_lines - n_lines % 2]


# CHOICE: copy of XS2's `GridCounts`.
@dataclass(frozen=True)
class GridCounts:
    """What the grid holds, to scale a sample to the whole run.

    - `book_lines`: lines per `(weights, H, U, delay)`.
    - `book_twins`: twin books per `(weights, H, U)` over the delay-0 lines (a delay-1 line has none).
    - `daily_lines`: lines and controls with rows in `daily.parquet` (every trial line, the equal-weight controls and
      the flat baseline).
    """

    book_lines: Mapping[BookKind, int]
    book_twins: Mapping[GroupKind, int]
    daily_lines: int


# CHOICE: copy of XS2's `grid_counts` on the AS1 declaration and the AS1 writer's `expected_books`.
def grid_counts() -> GridCounts:
    """The `GridCounts` of the declaration (`decl.trial_lines` and `decl.control_ids`)."""
    book_lines: dict[BookKind, int] = {}
    book_twins: dict[GroupKind, int] = {}
    for line in decl.trial_lines():
        key = (line.weights, line.H, line.U, line.delay)
        book_lines[key] = book_lines.get(key, 0) + 1
        group = (line.weights, line.H, line.U)
        book_twins[group] = book_twins.get(group, 0) + len(art.expected_books(line)) - 1
    return GridCounts(book_lines, book_twins, len(decl.trial_lines()) + len(decl.control_ids()))


# CHOICE: copy of XS2's `BookSample`, `FileRates` and `Projection`, field for field.
@dataclass(frozen=True)
class BookSample:
    """The compressed bytes written for one book line with a figure: its own book and its twins, in each of the two
    files, and the days of its series. `n_twins` is 0 for a delay-1 line."""

    line_id: str
    group: GroupKind
    delay: int
    n_twins: int
    days: int
    own_weights: int
    own_funding: int
    twin_weights: int
    twin_funding: int


@dataclass(frozen=True)
class FileRates:
    """The rates of the files that depend on the shape of the run and not on a kind of line, measured on the sample:
    `daily.parquet` bytes per line-day (all lines and controls), `features.parquet` bytes per coin-day and the number
    of coins of the timing panel."""

    daily_per_line_day: float
    features_per_coin_day: float
    coins: int


@dataclass(frozen=True)
class Projection:
    """The projected bytes of each of the four files for the whole run on some days, their total, the lines that show
    the arithmetic and the kinds that had no sample (estimated with the largest figure of the same delay: not a
    bound)."""

    days: int
    files: Mapping[str, int]
    total: int
    lines: tuple[str, ...]
    missing: tuple[str, ...]


# 4. The size of what the writer wrote


# CHOICE: copy of the writer's `_is_written_cell` in `as1_artifacts` (an underscore name is not imported), as XS2 copies
# the writer helpers of its own. A test ties it to the original on an OK result, a result that is not OK and a control.
def _is_written_cell(result: CellResult | ControlResult) -> bool:
    """A line with a figure, of either delay, has its books in `weights.parquet` and `funding.parquet`."""
    return isinstance(result, CellResult) and result.status == STATUS_OK


# CHOICE: copy of the writer's `_group_keys` in `as1_artifacts`, tied to it by a test as `_is_written_cell` is. It
# raises the same error as the original and the original is also the model of XS2's reader of the written files.
def _group_keys(file: pq.ParquetFile, names: Sequence[str]) -> list[tuple[str, ...]]:
    """The values of the key columns of every row group of a file written here (each group holds one value of each)."""
    meta = file.metadata
    columns = [file.schema_arrow.get_field_index(name) for name in names]
    out: list[tuple[str, ...]] = []
    for g in range(meta.num_row_groups):
        key: list[str] = []
        for column in columns:
            stats = meta.row_group(g).column(column).statistics
            if stats is None or stats.min != stats.max:
                raise art.ArtifactError("a row group must hold exactly one value of each key column")
            key.append(stats.min)
        out.append(tuple(key))
    return out


# CHOICE: copy of XS2's `_group_sizes`.
def _group_sizes(path: Path, names: Sequence[str]) -> dict[tuple[str, ...], tuple[int, int]]:
    """Key of each row group of a file written here to its rows and compressed bytes (groups of one key are added)."""
    file = pq.ParquetFile(path)
    meta = file.metadata
    out: dict[tuple[str, ...], tuple[int, int]] = {}
    for g, key in enumerate(_group_keys(file, names)):
        rg = meta.row_group(g)
        size = sum(rg.column(c).total_compressed_size for c in range(rg.num_columns))
        rows, have = out.get(key, (0, 0))
        out[key] = (rows + rg.num_rows, have + size)
    return out


# CHOICE: copy of XS2's `book_samples`, with the names of the AS1 writer. The loop variable is `line`, because the name
# `cell` is the carrier's in this family.
def book_samples(
    cells: Sequence[decl.AS1Cell],
    scored: Sequence[CellResult | ControlResult],
    weights_path: Path,
    funding_path: Path,
) -> list[BookSample]:
    """One `BookSample` per line with a figure, from the two files the writer wrote (own book `cell`, twins
    `twin-<lag>`). `scored` starts with the results of `cells`, in order."""
    weights = _group_sizes(weights_path, (art.BOOK_CELL, "book"))
    funding = _group_sizes(funding_path, (art.BOOK_CELL, "book"))
    out: list[BookSample] = []
    for line, result in zip(cells, scored, strict=False):
        if not _is_written_cell(result):
            continue
        line_id = decl.line_id(line)
        twins = art.expected_books(line)[1:]
        out.append(
            BookSample(
                line_id=line_id,
                group=(line.weights, line.H, line.U),
                delay=line.delay,
                n_twins=len(twins),
                days=len(result.days),  # type: ignore[arg-type]
                own_weights=weights.get((line_id, art.BOOK_CELL), (0, 0))[1],
                own_funding=funding.get((line_id, art.BOOK_CELL), (0, 0))[1],
                twin_weights=sum(weights.get((line_id, name), (0, 0))[1] for name in twins),
                twin_funding=sum(funding.get((line_id, name), (0, 0))[1] for name in twins),
            )
        )
    return out


# CHOICE: copy of XS2's `_largest`.
def _largest(values: Mapping[Any, float], key: Any, fallback: Sequence[float]) -> tuple[float, bool]:
    """`values[key]` when there is one, else the largest of `fallback` (and False for "had a sample")."""
    if key in values:
        return values[key], True
    if not fallback:
        raise ValueError("no sample of the kind and none of the same delay to estimate it from")
    return max(fallback), False


# CHOICE: copy of XS2's `project_bytes`, with the file names of the AS1 writer. The text of every line it returns is
# XS2's.
def project_bytes(
    book_sample: Sequence[BookSample],
    counts: GridCounts,
    rates: FileRates,
    *,
    days: int,
) -> Projection:
    """The projected size in bytes of each of the four files of the whole run on `days` days, and the lines that show
    the arithmetic. The sample with the MOST bytes per day of its kind sets the figure, not a mean.

    - `weights.parquet` and `funding.parquet`: for each kind `(weights, H, U, delay)` the largest own-book bytes per
      line-day among the samples of the kind times the lines of the kind in the grid times `days`, plus, for each group,
      the largest twin bytes per twin-book-day among its delay-0 samples times the twin books of the group in the grid
      times `days`.
    - `daily.parquet`: `rates.daily_per_line_day` x `counts.daily_lines` x `days`.
    - `features.parquet`: `rates.features_per_coin_day` x the coins of the timing panel x `days`.

    This is an ESTIMATE and not a bound for the lookbacks between the shortest and the longest of each signal and for
    `rev`, which the sample does not hold and which are assumed not larger than the sampled ones (the fastest turnover
    is at the shortest lookback, and a `rev` book writes the rows of its `mom` book). A kind with no sample is
    estimated with the largest figure of the same delay (the largest of all twin figures for a group) and named in
    `Projection.missing`. A run with no sample at all, or with no delay-0 book line, is refused with a ValueError.
    """
    if not book_sample:
        raise ValueError("no book line of the sample has a figure: use more days or more lines")
    missing: list[str] = []
    text: list[str] = []
    own: dict[str, dict[BookKind, float]] = {"w": {}, "f": {}}
    twin: dict[str, dict[GroupKind, float]] = {"w": {}, "f": {}}
    for s in book_sample:
        key: BookKind = (*s.group, s.delay)
        for part, bytes_ in (("w", s.own_weights), ("f", s.own_funding)):
            own[part][key] = max(own[part].get(key, 0.0), bytes_ / s.days)
        if s.delay == 0 and s.n_twins:
            for part, bytes_ in (("w", s.twin_weights), ("f", s.twin_funding)):
                twin[part][s.group] = max(twin[part].get(s.group, 0.0), bytes_ / (s.n_twins * s.days))
    files = {name: 0.0 for name in art.ARTIFACT_FILES}
    for part, name in (("w", art.WEIGHTS_FILE), ("f", art.FUNDING_FILE)):
        for kind in sorted(counts.book_lines):
            fallback = [v for k, v in own[part].items() if k[3] == kind[3]]
            rate, sampled = _largest(own[part], kind, fallback)
            if not sampled and f"book {kind}" not in missing:
                missing.append(f"book {kind}")
            files[name] += rate * counts.book_lines[kind] * days
        for group in sorted(counts.book_twins):
            rate, sampled = _largest(twin[part], group, list(twin[part].values()))
            if not sampled and f"twin {group}" not in missing:
                missing.append(f"twin {group}")
            files[name] += rate * counts.book_twins[group] * days
        text.append(
            f"{name}: {sum(counts.book_lines.values())} book lines and {sum(counts.book_twins.values())} twin books, "
            f"{days} days = {files[name] / 1e9:.3f} GB"
        )
    files[art.DAILY_FILE] = rates.daily_per_line_day * counts.daily_lines * days
    text.append(
        f"{art.DAILY_FILE}: {rates.daily_per_line_day:.1f} bytes per line-day x {counts.daily_lines} lines x {days} "
        f"days = {files[art.DAILY_FILE] / 1e9:.3f} GB"
    )
    files[art.FEATURES_FILE] = rates.features_per_coin_day * rates.coins * days
    text.append(
        f"{art.FEATURES_FILE}: {rates.features_per_coin_day:.1f} bytes per coin-day x {rates.coins} coins x {days} "
        f"days = {files[art.FEATURES_FILE] / 1e9:.3f} GB"
    )
    rounded = {name: int(round(value)) for name, value in files.items()}
    return Projection(days, rounded, sum(rounded.values()), tuple(text), tuple(missing))


# CHOICE: copy of XS2's `projection_is_estimate`.
def projection_is_estimate(missing_kinds: int, n_coins: int) -> bool:
    """Whether the size projection of a timing run is an estimate and not a bound.

    It is one when a kind of line had no sample, or when the panel has fewer coins than the real one (`TIMING_COINS`):
    such a panel holds smaller books (a universe of 100 cannot fill) and fewer feature rows, which the missing-kind
    count does not see.
    """
    return missing_kinds > 0 or n_coins < TIMING_COINS


# 5. The run


# CHOICE: copy of the study's `_sigterm_raises`, itself a copy of X1's `x1_cross_section._sigterm_raises` as XS2 copies
# it (an underscore name is not imported). It raises the study's own `Terminated`. A test sends the same signal through
# both copies and compares what they raise and what they restore.
@contextlib.contextmanager
def _sigterm_raises() -> Iterator[None]:
    """Turn a SIGTERM into an exception (`Terminated`) for the life of the block, so that a terminated run unwinds. The
    old handler is restored on the way out. Outside the main thread signals cannot be set, and the block runs with them
    as they are."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum: int, frame: Any) -> None:
        raise study.Terminated(study.TERMINATE_CODE)

    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


# CHOICE: the counterpart of XS2's `run_timing`, with the substitutions of the AS1 timing brief. The seeds come from
# `timing_seed` and `timing_streams`, the market from `timing_market`, and the writer takes the funding frames, the
# scores and the panel one by one. XS2 time limit of its sampled funding check is not copied: the stride here is fixed
# at 1, so the check has no knob to advise on, and the report is the printed line of its seconds.
def run_timing(out: Path, n_lines: int, n_days: int, n_coins: int, workers: int, write: Callable[[str], None]) -> int:
    """Time a sample of lines on a synthetic panel and project the size of the four artifacts. No figure of a cell.

    The folder `out` must be empty or absent. The sample is scored through `study.score_part` (the function the study's
    run calls, on the market `timing_market` builds, with the one timing seed for the module and the sign draws and the
    study's own numbers of draws), its artifacts are written into `out` by `art.write_artifacts` and measured, and the
    four files are deleted before the command returns, a SIGTERM included. The prints: the seconds of the trades array
    and of the scores, the book scoring and its scale to the whole run, the artifacts (prepared, written and checked),
    the funding check scaled to the whole run, the whole run's artifact seconds and hours, the peak memory, and the
    projection of every file on the real span and on 3,000 days. The last line is `PROJECTED_TOTAL_BYTES <n>` (the real
    span).

    Not timed, and so not in any figure: the list in `NOT_TIMED`.

    Returns 1 when the projection on the real span exceeds `SIZE_LIMIT_BYTES`, else 0. No limit is put on the hours.

    The whole-run book scoring is the seconds a line, with the controls and the prepared panel charged to the lines,
    times the lines of the whole run. That charges the nine controls and the one prepared panel `416 / n` times, so the
    figure is above the real one and never below it. The artifact seconds of the whole run are the prepare seconds once
    (the run prepares the panel once more, whatever the number of lines), the book write seconds scaled by the lines
    with a figure, the funding check scaled by the lines it rebuilt, and the features write and check, which depend on
    the panel and not on the lines. The whole-run hours also hold the seconds of the scores of the whole panel, which
    the run computes once.
    """
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    if not TIMING_MIN_DAYS <= n_days <= TIMING_MAX_DAYS:
        raise ValueError(
            f"--days must be from {TIMING_MIN_DAYS} to {TIMING_MAX_DAYS}: the panel starts on 2017-01-01 and stays "
            "before 2025-01-01"
        )
    if n_coins < TIMING_MIN_COINS:
        raise ValueError(f"--coins must be at least {TIMING_MIN_COINS}: the ten signal coins and one other")
    cells = timing_sample(n_lines)
    seed = timing_seed()
    panel_rng, trades_rng = timing_streams(seed)
    control_list = list(study.controls())
    panel, funding = timing_panel(n_coins, n_days, panel_rng)
    market, trades_seconds, scores_seconds = timing_market(panel, funding, trades_rng)

    started = time.perf_counter()
    scored = study.score_part(
        market,
        cells,
        control_list,
        module_seed=seed,
        sign_seed=seed,
        workers=workers,
        draws=study.NULL_RESAMPLES,
        sign_draws=study.SIGN_DRAWS,
    )
    book_seconds = time.perf_counter() - started

    # The study's run builds the prepared object a second time before it writes the artifacts, after `score_part` has
    # built its own inside the scoring: the run pays both, so the timing counts both.
    started = time.perf_counter()
    prep = study.book_prepared(market)
    prepare_seconds = time.perf_counter() - started
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    # A SIGTERM while the four files exist must unwind through the `finally` below, as in the study's run: the timing
    # run leaves no file behind.
    with _sigterm_raises():
        try:
            report = art.write_artifacts(
                prep, market.universe.funding, market.scores, market.panel, cells, control_list, scored, out, keep=True
            )
            artifacts_seconds = time.perf_counter() - started
            book_sample = book_samples(cells, scored, out / art.WEIGHTS_FILE, out / art.FUNDING_FILE)
            sizes = {name: (out / name).stat().st_size for name in art.ARTIFACT_FILES}
            rows = {**report.book.rows, **report.features.rows}
        finally:
            art.remove_artifacts(out)
    own_peak, children_peak = _peak_memory_mb()

    whole_lines = len(decl.trial_lines())
    with_figure = sum(1 for r in scored[: len(cells)] if r.status == STATUS_OK)
    write(
        f"timing panel: {n_coins} coins, {n_days} days (synthetic), {len(cells)} lines ({with_figure} with a figure), "
        f"{len(control_list)} controls, {workers} worker(s)"
    )
    write(
        f"coverage: {len({s.group for s in book_sample})} of {len(grid_groups())} groups (weights, H, U) with a "
        f"figure, {len({c.signal for c in cells})} of {len(decl.SIGNALS)} signals, lookbacks "
        f"{sorted({c.L for c in cells})}, delays {sorted({c.delay for c in cells})}"
    )
    write(f"trades array: {trades_seconds:.1f} s")
    write(f"scores of the whole panel: {scores_seconds:.1f} s (the readers of the pulls are not run)")
    per_line = book_seconds / max(len(cells), 1)
    whole_book_seconds = per_line * whole_lines
    write(
        f"book scoring: {book_seconds:.1f} s for {len(cells)} lines and {len(control_list)} controls on {workers} "
        f"worker(s), {per_line:.2f} s a line with the controls and the prepared panel charged to the lines (the whole "
        f"run of {whole_lines} lines and {len(control_list)} controls at this rate on the same workers: "
        f"{whole_book_seconds / 3600:.2f} hours)"
    )
    write(
        "preflight and starts: not timed (the stand-in universe has no preflight file and no per-coin reader records)"
    )
    parts = (report.book, report.features)
    write(
        f"artifacts: prepare {prepare_seconds:.1f} s, write {sum(r.write_seconds for r in parts):.1f} s, "
        f"check {sum(r.check_seconds for r in parts):.1f} s, {artifacts_seconds:.1f} s in all"
    )
    check = report.book.check
    per_cell_check = report.book.check_seconds / max(check.cells_rebuilt, 1)
    whole_check = per_cell_check * whole_lines
    write(
        f"book check, funding re-derived from the settlements for {check.funding_cells_checked} of "
        f"{check.cells_rebuilt} lines (stride {check.funding_stride}): {per_cell_check:.2f} s a line, "
        f"{whole_check:.0f} s for the whole run at this rate"
    )
    whole_artifacts = (
        prepare_seconds
        + report.book.write_seconds / max(with_figure, 1) * whole_lines
        + whole_check
        + report.features.write_seconds
        + report.features.check_seconds
    )
    write(f"artifacts of the whole run at this rate: {whole_artifacts:.0f} s")
    write(
        f"whole run at this rate: {(scores_seconds + whole_book_seconds + whole_artifacts) / 3600:.2f} hours (scores, "
        f"book scoring, prepare, artifacts, not timed: {NOT_TIMED})"
    )
    write(f"peak memory: {own_peak:.0f} MB in this process, {children_peak:.0f} MB in the largest worker process")
    write(f"lines scored: {len(cells)}")

    counts = grid_counts()
    delay_zero = [s for s in book_sample if s.delay == 0]
    write(
        f"book own-book rows: {len(book_sample)} lines with a figure, {sum(s.own_weights for s in book_sample)} bytes "
        f"of weights and {sum(s.own_funding for s in book_sample)} bytes of funding"
    )
    write(
        f"book twin rows: {sum(s.n_twins for s in book_sample)} twin books of {len(delay_zero)} delay-0 lines, "
        f"{sum(s.twin_weights for s in book_sample)} bytes of weights and "
        f"{sum(s.twin_funding for s in book_sample)} bytes of funding"
    )
    rates = FileRates(
        daily_per_line_day=sizes[art.DAILY_FILE] / max(rows[art.DAILY_FILE], 1),
        features_per_coin_day=sizes[art.FEATURES_FILE] / max(rows[art.FEATURES_FILE], 1),
        coins=n_coins,
    )
    totals: dict[int, Projection] = {}
    for days in PROJECTED_DAYS:
        projection = project_bytes(book_sample, counts, rates, days=days)
        totals[days] = projection
        write(f"artifact size projection on {days} days ({len(decl.expand_cells())} cells with their delay arms):")
        for line in projection.lines:
            write(f"  {line}")
        for name in art.ARTIFACT_FILES:
            write(f"  projected bytes of {name}: {projection.files[name]}")
        write(f"  total on {days} days: {projection.total / 1e9:.3f} GB (limit {SIZE_LIMIT_BYTES / 1e9:.0f} GB)")
        if projection.missing:
            shown = ", ".join(projection.missing[:4])
            write(
                f"  NOT SAMPLED: {len(projection.missing)} kinds (first: {shown}), estimated with the largest figure "
                "of the same delay"
            )
    write(
        "projection basis: the largest bytes per day of the sampled lines of each kind (the shortest and the longest "
        "lookback of each signal, mom only), the lookbacks between them and rev are estimated from them"
    )
    real = totals[REAL_DAYS]
    incomplete = projection_is_estimate(len(real.missing), n_coins)
    over = real.total > SIZE_LIMIT_BYTES
    verdict = "OVER" if over else "UNDER"
    write(
        f"projection on {REAL_DAYS} days is {verdict} the limit of {SIZE_LIMIT_BYTES} bytes "
        f"({real.total / SIZE_LIMIT_BYTES:.1%} of it)"
        + (
            f": the sample is incomplete or the panel has fewer than {TIMING_COINS} coins, so this is an estimate and "
            "not a bound"
            if incomplete
            else ""
        )
    )
    if over:
        write(f"STOP: the projection on {REAL_DAYS} days exceeds {SIZE_LIMIT_BYTES / 1e9:.0f} GB")
    write(f"PROJECTED_TOTAL_BYTES {real.total}")
    return 1 if over else 0


# 6. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.as1_timing")
    parser.add_argument("--timing", action="store_true", required=True)
    parser.add_argument("--out")
    parser.add_argument("--lines", type=int, default=len(size_sample_cells()))
    parser.add_argument("--days", type=int, default=TIMING_DAYS)
    parser.add_argument("--coins", type=int, default=TIMING_COINS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--timing --out DIR [--lines N] [--days D] [--coins C]`. It runs no registered study and writes no log.

    Exit 2 for a bad argument (`--timing` without `--out`, a bad number of lines, days or coins, a folder that is not
    empty, a worker count that the study refuses), 1 when the size projection on the real span exceeds 40 GB, else 0.
    The message of a refusal is printed after `bad input:`: the command reads no real data, only made-up numbers and the
    operator's own arguments.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.out:
        parser.error("--timing needs --out")
    try:
        return run_timing(Path(args.out), args.lines, args.days, args.coins, study.worker_count(), print)
    except (OSError, ValueError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox import as1_timing

    raise SystemExit(as1_timing.main())
