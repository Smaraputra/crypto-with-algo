"""Study DR1: a depth-ranked long-short book on ten perps, 2023 and 2024. SANDBOX, exploration, no claim.

This module joins the parts of DR1 that exist and adds the outcome of a cell, the run-log records, the report and the
fixed statement. The bars and the funding come through `sandbox.t1_bars`, the depth readings through `sandbox.depth`,
the book through `sandbox.dr1_book`, the funding gaps of Amendment 1 through `sandbox.scan.funding_gaps` and the
interval of the mean through `r4.stats`. It computes no signal and no position of its own. The words of the study brief
DR1 (draft 5) and of build brief 41d govern, and a ruling of that brief is named where it applies.

The runner runs the study, and no config key sets a date, a seed or a count:

    python -m sandbox.runner --study sandbox.studies.dr1_depth_rank --config CONFIG.json --out OUT

Four cells are scored, two bands of the depth imbalance at two bar sizes. A cell has one daily series of the book's net
return and one of its net return with the drift of each coin taken out. The interval of the mean of each series comes
from the stationary block bootstrap of `r4.stats.bootstrap_ci` and decides the outcome of the cell.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from r4 import costs as r4_costs
from r4 import stats as r4_stats
from sandbox import depth, dr1_book, pulls, t1_bars
from sandbox.bars import INTERVAL_MS
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.scan import Gap, funding_gaps

STUDY_ID = "dr1-depth-rank"
COINS = (
    "ADAUSDT",
    "AVAXUSDT",
    "BNBUSDT",
    "BTCUSDT",
    "DOGEUSDT",
    "DOTUSDT",
    "ETHUSDT",
    "LINKUSDT",
    "SOLUSDT",
    "XRPUSDT",
)
CELLS = (("dr1-b1-1h", 1, "1h"), ("dr1-b5-1h", 5, "1h"), ("dr1-b1-4h", 1, "4h"), ("dr1-b5-4h", 5, "4h"))
TIMEFRAMES = ("1h", "4h")
FIRST_OPEN_MS = 1_672_531_200_000  # 2023-01-01 00:00 UTC
END_MS = 1_735_603_200_000  # 2024-12-31 00:00 UTC, the close of the last bar. EXPLORE_END_MS less one day
DATASET_IDS = ("um-1h", "um-funding", "research-p3c", "um-bookdepth")
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "datasets")
BOOT_SEED = 20270231
RESAMPLES = 10_000
MEAN_BLOCK = 20.0
ALPHA = 0.0125
MAX_UNCOVERED_SHARE = 0.01
MIN_DAYS = 600
MAX_HELD_SHARE = 0.05
NULL_NAME = "stationary-bootstrap-recentred"
SEGMENT_LABEL = "book"

DAY_MS = dr1_book.DAY_MS
HOUR_MS = 3_600_000

OUTCOME_NOT_READABLE = "NOT READABLE"
OUTCOME_PASS = "PASS"
OUTCOME_AGAINST = "AGAINST"
OUTCOME_UNRESOLVED = "UNRESOLVED"
OUTCOME_CODE = {OUTCOME_NOT_READABLE: 0, OUTCOME_PASS: 1, OUTCOME_AGAINST: 2, OUTCOME_UNRESOLVED: 3}

FIGURE_NAMES = (
    "grossMean",
    "costMean",
    "fundingMean",
    "netMean",
    "netFreeMean",
    "tradedPerDay",
    "barsBetweenTrades",
    "longMean",
    "shortMean",
    "absNetWeight",
    "net2023",
    "net2024",
    "sharpe",
    "days",
    "heldBars",
    "noReading",
)

COST_TEXT = (
    "taker fee 5 bps a side plus the coin's r4 slippage on the weight traded, funding from every settlement of the "
    "pull on the weight held before any fill"
)
P_NOTE = (
    "The p of this record is the one-sided bootstrap p of a zero mean daily net, from the same resamples as the "
    "interval, recentred at zero. It restates the interval, is not a timing null, is not in DR1's outcome table and "
    "decides nothing."
)
NO_POSITION_NOTE = "NOT READABLE: the book never held a position"
HEADER_LINE = "SANDBOX, exploration, no claim. DR1: four charged cells, read first and alone by the research lead."

POWER_TABLE = "\n".join(
    [
        "| True annual Sharpe of the book after costs | Chance of PASS | At a long-run variance factor of 1.3 |",
        "| ---: | ---: | ---: |",
        "| 0.5 | 4% | 3% |",
        "| 1.0 | 14% | 10% |",
        "| 1.5 | 35% | 26% |",
        "| 2.0 | 63% | 49% |",
        "| 3.0 | 96% | 89% |",
    ]
)

FIGURE_HEADER = "Side figures of the four cells (they decide nothing):"
LISTING_HEADER = "Depth listing and reader counts per coin:"
BARS_HEADER = "Bars per coin:"
POWER_HEADER = "Power of the outcome rule, as DR1 states it:"
BARS_NOTE = (
    "The drift constant of a coin is the sum of its bar returns over the bars they span (ruling 4b), so a position "
    "without a bar counts in the divisor. A fill waits when a coin has no bar at its open, and whether a bar is flat "
    "or torn is known only at its close."
)
BARS_COLUMNS = ("timeframe", "symbol", "grid", "bars", "torn", "without", "spanned", "droppedFlatWholeFrame")

__all__ = [
    "ALPHA",
    "BOOT_SEED",
    "CELLS",
    "COINS",
    "DATASET_IDS",
    "END_MS",
    "FIRST_OPEN_MS",
    "CellResult",
    "CellSeries",
    "CoinMarket",
    "Coverage",
    "DepthStop",
    "Market",
    "Panel",
    "Scored",
    "bar_counts",
    "build_book",
    "build_panel",
    "build_readings",
    "causal_cases",
    "cell_outcome",
    "cell_series",
    "coverage",
    "daily_fold",
    "load_market",
    "parse_config",
    "plan",
    "run",
    "run_cell",
    "score_series",
    "side_figures",
    "statement",
    "to_result",
]


class DepthStop(ValueError):
    """The depth files stop the study before any bar is read or any return is computed."""


# 1. Config and plan


def parse_config(config: object) -> None:
    """Refuse every config that is not the one registered run.

    The keys are exactly `CONFIG_KEYS`. Both flags are `False`. The seed is `BOOT_SEED` (the runner passes the config
    seed to the look-ahead checker, so the registered run draws on DR1's own seed and on no other, RULING 1 of build
    brief 41d). The datasets hold exactly the ids of `DATASET_IDS`, each once. A kind or a path is not judged here.
    """
    if not isinstance(config, dict):
        raise ValueError(f"config must be a dict, got {type(config).__name__}")
    unknown = sorted(str(key) for key in config if key not in CONFIG_KEYS)
    missing = [key for key in CONFIG_KEYS if key not in config]
    if unknown or missing:
        raise ValueError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not False:
            raise ValueError(f"config[{flag!r}] must be false")
    seed = config["seed"]
    if type(seed) is not int or seed != BOOT_SEED:
        raise ValueError(f"config['seed'] must be the bootstrap seed {BOOT_SEED}")
    datasets = config["datasets"]
    ids = (
        [entry.get("id") if isinstance(entry, dict) else None for entry in datasets]
        if isinstance(datasets, list)
        else []
    )
    if len(ids) != len(DATASET_IDS) or set(ids) != set(DATASET_IDS):
        raise ValueError(f"config['datasets'] must hold exactly the ids {list(DATASET_IDS)}, each once")


def plan(context: Context) -> list[Planned]:
    """The four trial records in `CELLS` order. Reads no file."""
    parse_config(context.config)
    return [
        Planned(
            record_id=cell_id,
            kind="trial",
            universe="signal-10",
            span=(FIRST_OPEN_MS, END_MS),
            input="order-book-quotes",
            horizon="1h" if timeframe == "1h" else "4h-8h",
            target="relative-rank",
            configurations=1,
        )
        for cell_id, _band, timeframe in CELLS
    ]


# 2. The market, read from files


@dataclass(frozen=True, eq=False)
class CoinMarket:
    """One coin: its treated bars by timeframe, its funding rows, its depth slots and the depth reader's report."""

    bars: dict[str, t1_bars.CoinBars]
    funding: pd.DataFrame
    slots: depth.CoinSlots
    report: dict


@dataclass(frozen=True, eq=False)
class Market:
    """The ten coins in `COINS` order and the depth listing that was shown before any bar was read."""

    coins: dict[str, CoinMarket]
    listing: dict[str, dict]


def _open_expected(directory: Path, expected: str) -> pulls.Pull:
    """Open a pulled folder and check that it holds the dataset the config id says.

    # CHOICE: a copy of `t1_time_series._open_expected` (the brief says to copy it and not to import a study).
    """
    pull = pulls.open_pull(directory)
    if pull.dataset != expected:
        raise ValueError(f"the folder {directory} holds the dataset {pull.dataset!r}, the config says {expected!r}")
    return pull


def load_market(paths: Mapping[str, Path]) -> Market:
    """Read the depth first, stop on its counts, and only then read the bars and the funding. Reads files.

    A coin of the ten with no depth file at all stops the study too (RULING 2 of build brief 41d), because DR1 expects
    all ten and the listing of the pull has shown them before the run.
    """
    pull = depth.open_depth_pull(paths["um-bookdepth"])
    listed = depth.listing(pull, COINS)
    absent = [symbol for symbol in COINS if listed[symbol]["files"] == 0]
    if absent:
        raise DepthStop(", ".join(f"{symbol}: no depth file" for symbol in absent))
    loaded = {symbol: depth.load_coin(pull, symbol) for symbol in COINS}
    stops = depth.stop_reasons({symbol: loaded[symbol].report for symbol in COINS})
    if stops:
        raise DepthStop(", ".join(stops))

    hourly = _open_expected(Path(paths["um-1h"]), "um-1h")
    funding = _open_expected(Path(paths["um-funding"]), "um-funding")
    export = Path(paths["research-p3c"])
    coins: dict[str, CoinMarket] = {}
    for symbol in COINS:
        coins[symbol] = CoinMarket(
            bars={timeframe: t1_bars.load_coin_bars(hourly, export, symbol, timeframe) for timeframe in TIMEFRAMES},
            funding=t1_bars.load_funding_rows(funding, symbol),
            slots=loaded[symbol].slots,
            report=loaded[symbol].report,
        )
    return Market(coins=coins, listing=listed)


# 3. The panel of one timeframe (pure)


@dataclass(frozen=True, eq=False)
class Panel:
    """The bars of the coins on one regular grid. `opens` and `closes` are (T, N) with NaN where a coin has no bar.

    `bad_bars` counts per coin the bars that `t1_bars.bad_range_mask` marks (treated as missing, RULING 3 of build
    brief 41d). `missing` counts per coin the grid instants with no bar in the frame, a marked bar not included.
    """

    symbols: tuple[str, ...]
    length_ms: int
    first_open_ms: int
    end_ms: int
    open_ms: np.ndarray
    opens: np.ndarray
    closes: np.ndarray
    bad_bars: dict[str, int]
    missing: dict[str, int]


def build_panel(
    frames: Mapping[str, pd.DataFrame],
    length_ms: int,
    first_open_ms: int = FIRST_OPEN_MS,
    end_ms: int = END_MS,
) -> Panel:
    """The grid from `first_open_ms` in steps of `length_ms` to `end_ms - length_ms` and the bars on it.

    A bar is kept when `first_open_ms <= openTime` and `openTime + length_ms <= end_ms`. A kept bar whose open is not on
    the grid, or that shares its open with another, raises ValueError.
    """
    if isinstance(length_ms, bool) or not isinstance(length_ms, int | np.integer) or length_ms <= 0:
        raise ValueError("length_ms must be a positive integer")
    span = int(end_ms) - int(first_open_ms)
    if span <= 0 or span % int(length_ms) != 0:
        raise ValueError("the span must be a positive whole number of bars")
    symbols = tuple(frames)
    if not symbols:
        raise ValueError("frames is empty")
    step = int(length_ms)
    n_bars = span // step
    open_ms = int(first_open_ms) + np.arange(n_bars, dtype=np.int64) * step
    opens = np.full((n_bars, len(symbols)), np.nan, dtype=np.float64)
    closes = np.full((n_bars, len(symbols)), np.nan, dtype=np.float64)
    bad_bars: dict[str, int] = {}
    missing: dict[str, int] = {}
    for column, symbol in enumerate(symbols):
        frame = frames[symbol]
        times = frame["openTime"].to_numpy(dtype=np.int64)
        keep = (times >= first_open_ms) & (times + step <= end_ms)
        kept = frame.loc[keep]
        kept_times = times[keep]
        offset = kept_times - int(first_open_ms)
        if np.any(offset % step != 0):
            raise ValueError(f"{symbol}: a bar opens off the grid")
        position = offset // step
        if np.unique(position).size != position.size:
            raise ValueError(f"{symbol}: two bars share an open time")
        bad = t1_bars.bad_range_mask(kept)
        good = ~bad
        opens[position[good], column] = kept["open"].to_numpy(dtype=np.float64)[good]
        closes[position[good], column] = kept["close"].to_numpy(dtype=np.float64)[good]
        bad_bars[symbol] = int(bad.sum())
        missing[symbol] = int(n_bars - position.size)
    return Panel(
        symbols=symbols,
        length_ms=step,
        first_open_ms=int(first_open_ms),
        end_ms=int(end_ms),
        open_ms=open_ms,
        opens=opens,
        closes=closes,
        bad_bars=bad_bars,
        missing=missing,
    )


# 4. Coverage by funding data (Amendment 1)


@dataclass(frozen=True, eq=False)
class Coverage:
    """Held coin-days and the ones that a funding gap meets, as sorted unique day starts in ms per coin.

    `gaps` is the gap list of each coin (`scan.funding_gaps` over the coin's whole funding frame).
    """

    held: dict[str, np.ndarray]
    uncovered: dict[str, np.ndarray]
    gaps: dict[str, list[Gap]]

    @property
    def held_count(self) -> int:
        return int(sum(days.size for days in self.held.values()))

    @property
    def uncovered_count(self) -> int:
        return int(sum(days.size for days in self.uncovered.values()))

    @property
    def share(self) -> float:
        held = self.held_count
        return self.uncovered_count / held if held else 0.0


def coverage(panel: Panel, weights: np.ndarray, funding_by_coin: Mapping[str, pd.DataFrame]) -> Coverage:
    """Uncovered coin-days, the rule of `scan._gap_days` applied to this book (Amendment 1 and RULING 4).

    A coin's bar is held when its entry in `weights` is not 0.0. A held bar covers the time from its open (exclusive)
    to the open of the coin's next bar in the panel (inclusive), or to its own close for the coin's last bar, so that
    the bars a coin waits through are covered. A held coin-day is uncovered when a held bar of that coin and day covers
    a time that meets a gap: `max(open + 1, gap.first) <= min(cover_end, gap.last)`.
    """
    if weights.shape != panel.opens.shape:
        raise ValueError("weights do not match the panel")
    held: dict[str, np.ndarray] = {}
    uncovered: dict[str, np.ndarray] = {}
    gaps: dict[str, list[Gap]] = {}
    empty = np.empty(0, dtype=np.int64)
    for column, symbol in enumerate(panel.symbols):
        present = np.flatnonzero(np.isfinite(panel.opens[:, column]))
        if present.size == 0:
            held[symbol], uncovered[symbol], gaps[symbol] = empty, empty, []
            continue
        bar_open = panel.open_ms[present]
        cover_end = np.empty_like(bar_open)
        cover_end[:-1] = bar_open[1:]
        cover_end[-1] = bar_open[-1] + panel.length_ms
        coin_gaps = funding_gaps(funding_by_coin[symbol], int(bar_open[0]), int(bar_open[-1]) + panel.length_ms)
        is_held = weights[present, column] != 0.0
        hit = np.zeros(bar_open.size, dtype=bool)
        for gap in coin_gaps:
            hit |= is_held & (np.maximum(bar_open + 1, gap.first) <= np.minimum(cover_end, gap.last))
        held[symbol] = np.unique(bar_open[is_held] // DAY_MS * DAY_MS)
        uncovered[symbol] = np.unique(bar_open[hit] // DAY_MS * DAY_MS)
        gaps[symbol] = coin_gaps
    return Coverage(held=held, uncovered=uncovered, gaps=gaps)


# 5. The interval and its draws

# The index sequences of the stationary bootstrap, by (series length, resamples). Built once on one generator from
# `BOOT_SEED`, in the order `r4.stats.bootstrap_ci` draws them for the same length and seed.
_INDEX_CACHE: dict[tuple[int, int], np.ndarray] = {}


@dataclass(frozen=True, eq=False)
class Scored:
    """The mean of a daily series, its two-sided interval and the unsorted draws of the mean in draw order."""

    point: float
    low: float
    high: float
    draws: np.ndarray


def _indices(n: int, resamples: int) -> np.ndarray:
    key = (n, resamples)
    cached = _INDEX_CACHE.get(key)
    if cached is None:
        rng = np.random.default_rng(BOOT_SEED)
        cached = np.empty((resamples, n), dtype=np.int64)
        for i in range(resamples):
            cached[i] = r4_stats.stationary_bootstrap_indices(n, MEAN_BLOCK, rng)
        _INDEX_CACHE[key] = cached
    return cached


def _mean_statistic(values: np.ndarray) -> float:
    return float(np.mean(values))


def score_series(series: Sequence[float] | np.ndarray, *, resamples: int = RESAMPLES, verify_r4: bool = True) -> Scored:
    """The mean of a series and the interval of `r4.stats.bootstrap_ci` (statistic the mean, `MEAN_BLOCK`, `ALPHA`).

    The index sequences are cached per length. With `verify_r4` the function also calls `bootstrap_ci` and raises
    RuntimeError unless its three numbers equal the cached path's exactly, so the registered run reports the interval
    that `r4.stats.bootstrap_ci` returns.
    """
    arr = np.asarray(series, dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError("series must be one-dimensional")
    if isinstance(resamples, bool) or not isinstance(resamples, int | np.integer) or resamples < 1:
        raise ValueError("resamples must be a positive integer")
    n = int(arr.size)
    if n == 0:
        return Scored(point=math.nan, low=math.nan, high=math.nan, draws=np.empty(0, dtype=np.float64))
    idx = _indices(n, int(resamples))
    draws = np.empty(int(resamples), dtype=np.float64)
    for i in range(int(resamples)):
        draws[i] = _mean_statistic(arr[idx[i]])
    point = float(np.mean(arr))
    ordered = np.sort(draws)
    low = r4_stats._percentile(ordered, ALPHA / 2.0)
    high = r4_stats._percentile(ordered, 1.0 - ALPHA / 2.0)
    if verify_r4:
        reference = r4_stats.bootstrap_ci(arr, _mean_statistic, int(resamples), MEAN_BLOCK, BOOT_SEED, alpha=ALPHA)
        if reference != (point, low, high):
            raise RuntimeError("the cached interval differs from r4.stats.bootstrap_ci")
    return Scored(point=point, low=low, high=high, draws=draws)


# 6. The outcome (pure)


def cell_outcome(uncovered_share: float, days: int, held_share: float, net: Scored, net_free: Scored) -> str:
    """The outcome of one cell, NOT READABLE checked first. A bound of exactly 0.0 is neither above nor below zero."""
    if uncovered_share > MAX_UNCOVERED_SHARE or days < MIN_DAYS or held_share > MAX_HELD_SHARE:
        return OUTCOME_NOT_READABLE
    if net.low > 0.0 and net_free.low > 0.0:
        return OUTCOME_PASS
    if net.high < 0.0:
        return OUTCOME_AGAINST
    return OUTCOME_UNRESOLVED


# 7. One cell (pure)


@dataclass(frozen=True, eq=False)
class CellSeries:
    """Items 1 to 4 of a cell: the readings (T, N), the book's per-bar figures and its daily series."""

    readings: np.ndarray
    book: dr1_book.BookResult
    daily: dr1_book.DailySeries


@dataclass(frozen=True, eq=False)
class CellResult:
    """A scored cell. `figures` holds the side figures by the names of `FIGURE_NAMES`."""

    cell_id: str
    series: CellSeries
    net: Scored
    net_free: Scored
    coverage: Coverage
    uncovered_share: float
    held_share: float
    outcome: str
    figures: dict[str, float | None]


def cell_series(
    band: int,
    panel: Panel,
    slots_by_coin: Mapping[str, depth.CoinSlots],
    funding_by_coin: Mapping[str, pd.DataFrame],
    length_ms: int,
) -> CellSeries:
    """The readings, the book and the daily series of one cell. No switch turns a cost off."""
    if int(length_ms) != panel.length_ms:
        raise ValueError("length_ms does not match the panel")
    symbols = panel.symbols
    readings = np.column_stack(
        [depth.readings(slots_by_coin[symbol], band, panel.open_ms, int(length_ms)) for symbol in symbols]
    )
    funding: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for symbol in symbols:
        rows = t1_bars.settlements(funding_by_coin[symbol])
        instants = rows["settleTime"].to_numpy(dtype=np.int64)
        keep = (instants >= panel.first_open_ms) & (instants <= panel.end_ms)
        funding[symbol] = (instants[keep], rows["rate"].to_numpy(dtype=np.float64)[keep])
    slippage = [r4_costs.coin_slippage_bps(symbol) for symbol in symbols]
    book = dr1_book.run_book(
        panel.open_ms, panel.opens, panel.closes, readings, symbols, slippage, funding, int(length_ms)
    )
    daily = dr1_book.daily_series(panel.open_ms, book)
    return CellSeries(readings=readings, book=book, daily=daily)


def daily_fold(open_ms: np.ndarray, daily: dr1_book.DailySeries, values: np.ndarray) -> np.ndarray:
    """Per-bar values summed on the UTC day of each bar's open, over the days of `daily` (earlier bars are left out)."""
    n_days = int(daily.days.size)
    if n_days == 0:
        return np.empty(0, dtype=np.float64)
    day_of_bar = np.asarray(open_ms, dtype=np.int64) // DAY_MS - int(daily.days[0])
    keep = day_of_bar >= 0
    return np.bincount(day_of_bar[keep], weights=values[keep], minlength=n_days).astype(np.float64)


def _years_of(days: np.ndarray) -> np.ndarray:
    return days.astype("datetime64[D]").astype("datetime64[Y]").astype(np.int64) + 1970


def _finite_or_none(value: object) -> float | None:
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if math.isfinite(number) else None


def side_figures(panel: Panel, series: CellSeries, held_bars: int) -> dict[str, float | None]:
    """The figures printed beside the outcome, per day over the days of the series unless said. They decide nothing.

    A series with no day has every figure None except the counts `days`, `heldBars` and `noReading`.
    """
    daily, book = series.daily, series.book
    n_days = int(daily.days.size)
    figures: dict[str, float | None] = {name: None for name in FIGURE_NAMES}
    figures["days"] = float(n_days)
    figures["heldBars"] = float(held_bars)
    figures["noReading"] = float(np.isnan(series.readings[:-1]).sum())
    if n_days == 0:
        return figures

    figures["grossMean"] = float(np.mean(daily.gross))
    figures["costMean"] = float(np.mean(daily.cost))
    figures["fundingMean"] = float(np.mean(daily.funding))
    figures["netMean"] = float(np.mean(daily.net))
    figures["netFreeMean"] = float(np.mean(daily.net_free))

    first_day = int(daily.days[0])
    on_series = np.asarray(panel.open_ms, dtype=np.int64) // DAY_MS >= first_day
    figures["tradedPerDay"] = float(np.sum(book.traded[on_series])) / n_days
    rebalances = np.flatnonzero(book.rebalanced)
    if rebalances.size >= 2:
        figures["barsBetweenTrades"] = float(np.mean(np.diff(rebalances)))
    figures["longMean"] = float(np.mean(daily_fold(panel.open_ms, daily, book.long)))
    figures["shortMean"] = float(np.mean(daily_fold(panel.open_ms, daily, book.short)))
    first_held = int(np.argmax(np.any(book.weights != 0.0, axis=1)))
    figures["absNetWeight"] = float(np.mean(np.abs(book.weights[first_held:].sum(axis=1))))
    years = _years_of(daily.days)
    for year in (2023, 2024):
        in_year = years == year
        if in_year.any():
            figures[f"net{year}"] = float(np.mean(daily.net[in_year]))
    if n_days >= 2:
        deviation = float(np.std(daily.net, ddof=1))
        if deviation != 0.0:
            figures["sharpe"] = float(np.mean(daily.net)) / deviation * math.sqrt(365.0)
    return {name: _finite_or_none(value) for name, value in figures.items()}


def run_cell(
    cell_id: str,
    band: int,
    panel: Panel,
    slots_by_coin: Mapping[str, depth.CoinSlots],
    funding_by_coin: Mapping[str, pd.DataFrame],
    length_ms: int,
    *,
    verify_r4: bool = True,
    resamples: int = RESAMPLES,
) -> CellResult:
    """One cell from the series to the outcome (items 5 to 9 of build brief 41d on top of `cell_series`)."""
    built = cell_series(band, panel, slots_by_coin, funding_by_coin, length_ms)
    covered = coverage(panel, built.book.weights, funding_by_coin)
    decisions = int(panel.open_ms.size) - 1
    held_bars = int(np.count_nonzero(built.book.ranked[1:] < dr1_book.MIN_RANKED))
    held_share = held_bars / decisions
    net = score_series(built.daily.net, resamples=resamples, verify_r4=verify_r4)
    net_free = score_series(built.daily.net_free, resamples=resamples, verify_r4=verify_r4)
    outcome = cell_outcome(covered.share, int(built.daily.days.size), held_share, net, net_free)
    return CellResult(
        cell_id=cell_id,
        series=built,
        net=net,
        net_free=net_free,
        coverage=covered,
        uncovered_share=covered.share,
        held_share=held_share,
        outcome=outcome,
        figures=side_figures(panel, built, held_bars),
    )


# 8. The run-log result of a cell


def _extra(cell: CellResult) -> dict[str, float | None]:
    extra: dict[str, float | None] = dict(cell.figures)
    extra["netLow"] = _finite_or_none(cell.net.low)
    extra["netHigh"] = _finite_or_none(cell.net.high)
    extra["netFreeLow"] = _finite_or_none(cell.net_free.low)
    extra["netFreeHigh"] = _finite_or_none(cell.net_free.high)
    extra["uncoveredShare"] = _finite_or_none(cell.uncovered_share)
    extra["heldShare"] = _finite_or_none(cell.held_share)
    extra["outcome"] = float(OUTCOME_CODE[cell.outcome])
    return extra


def to_result(cell: CellResult) -> Result:
    """The runner's `Result` of one cell: one segment `book`.

    The tested null is the interval's own resamples recentred at zero (RULING 6 of build brief 41d). The `p` the runner
    derives from them restates the interval and decides nothing, and the notes say so.
    """
    daily = cell.series.daily
    extra = _extra(cell)
    if daily.days.size == 0:
        segment = Segment(label=SEGMENT_LABEL, extra=extra)
        return Result(record_id=cell.cell_id, cost=COST_TEXT, segments=(segment,), notes=NO_POSITION_NOTE)
    years = _years_of(daily.days)
    year_rows = tuple(
        Year(
            year=int(year),
            n=int((years == year).sum()),
            gross=float(np.sum(daily.gross[years == year])),
            net=float(np.sum(daily.net[years == year])),
        )
        for year in np.unique(years)
    )
    segment = Segment(
        label=SEGMENT_LABEL,
        years=year_rows,
        gross=float(np.sum(daily.gross)),
        net=float(np.sum(daily.net)),
        observed=float(cell.net.point),
        null_draws=cell.net.draws - cell.net.point,
        null_name=NULL_NAME,
        extra=extra,
    )
    return Result(record_id=cell.cell_id, cost=COST_TEXT, segments=(segment,), notes=f"{cell.outcome}. {P_NOTE}")


# 9. Statement and report


def statement(outcomes: Mapping[str, str]) -> str:
    """The fixed statement of DR1, the first form that applies. A NOT READABLE cell is counted in neither x nor y."""
    ids = [cell_id for cell_id, _band, _timeframe in CELLS]
    if set(outcomes) != set(ids) or any(value not in OUTCOME_CODE for value in outcomes.values()):
        raise ValueError(f"outcomes must map exactly {ids} to one of {list(OUTCOME_CODE)}")
    counts = {name: sum(1 for value in outcomes.values() if value == name) for name in OUTCOME_CODE}
    if counts[OUTCOME_PASS] >= 1:
        return (
            f"On 2023 and 2024 a depth-ranked book earned above zero after taker costs in {counts[OUTCOME_PASS]} of 4 "
            "versions. This re-reads data the relation was found on and proves no edge. These four cells cannot be "
            "nominated, now or after any change of the rule: two years of data stand against three required, and a "
            "rule change applies only to modules not yet run. Whether a new depth module should be proposed is a "
            "separate question for you, and it would need its own answer on clause C11."
        )
    if counts[OUTCOME_AGAINST] == len(ids):
        return (
            "On 2023 and 2024 the depth-ranked book lost after taker costs in all four versions. The lead is recorded "
            "as tested and negative under taker execution."
        )
    return (
        "On 2023 and 2024 the depth-ranked book after taker costs was against in "
        f"{counts[OUTCOME_AGAINST]} of 4 versions and unresolved in {counts[OUTCOME_UNRESOLVED]} "
        f"({counts[OUTCOME_NOT_READABLE]} not readable). The lead is recorded as tested once. Two years were too short "
        "to tell a modest edge from none."
    )


def _fmt(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "n/a"
    return f"{value:.7f}"


def _fmt_count(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "n/a"
    return f"{value:,.0f}"


def _table(headers: Sequence[str], align: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(align) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def _daily_csv(cell: CellResult) -> str:
    daily = cell.series.daily
    lines = ["day,gross,free,cost,funding,net,netFree"]
    if daily.days.size:
        iso = np.datetime_as_string(daily.days.astype("datetime64[D]"))
        for i in range(daily.days.size):
            values = (daily.gross[i], daily.free[i], daily.cost[i], daily.funding[i], daily.net[i], daily.net_free[i])
            lines.append(f"{iso[i]}," + ",".join(repr(float(value)) for value in values))
    return "\n".join(lines) + "\n"


def _scored_json(scored: Scored) -> dict[str, float | None]:
    return {
        "mean": _finite_or_none(scored.point),
        "low": _finite_or_none(scored.low),
        "high": _finite_or_none(scored.high),
    }


def _cell_json(cell: CellResult) -> dict[str, Any]:
    return {
        "outcome": cell.outcome,
        "net": _scored_json(cell.net),
        "netFree": _scored_json(cell.net_free),
        "uncoveredShare": _finite_or_none(cell.uncovered_share),
        "heldCoinDays": cell.coverage.held_count,
        "uncoveredCoinDays": cell.coverage.uncovered_count,
        "heldShare": _finite_or_none(cell.held_share),
        "figures": dict(cell.figures),
    }


def _figure_section(cells: Mapping[str, CellResult]) -> str:
    ids = [cell_id for cell_id, _band, _timeframe in CELLS]
    counts = {"days", "heldBars", "noReading"}
    rows: list[list[str]] = [["outcome", *(cells[i].outcome for i in ids)]]
    rows.append(["net mean low", *(_fmt(cells[i].net.low) for i in ids)])
    rows.append(["net mean high", *(_fmt(cells[i].net.high) for i in ids)])
    rows.append(["net free mean low", *(_fmt(cells[i].net_free.low) for i in ids)])
    rows.append(["net free mean high", *(_fmt(cells[i].net_free.high) for i in ids)])
    rows.append(["uncovered share of held coin-days", *(_fmt(cells[i].uncovered_share) for i in ids)])
    rows.append(["share of bars held for want of 5 readings", *(_fmt(cells[i].held_share) for i in ids)])
    for name in FIGURE_NAMES:
        render = _fmt_count if name in counts else _fmt
        rows.append([name, *(render(cells[i].figures[name]) for i in ids)])
    return "\n".join(
        [
            FIGURE_HEADER,
            "",
            _table(["Figure", *ids], [":---", *["---:"] * 4], rows),
        ]
    )


def _listing_section(market: Market) -> str:
    headers = [
        "Coin",
        "files",
        "first day",
        "last day",
        "missing days",
        "rows",
        "after end rows",
        "sealed rows",
        "out of day rows",
        "bad rows",
        "cross file snapshots",
        "duplicate snapshots",
        "snapshots",
        "slots",
        "slots without band 1",
        "slots without band 5",
    ]
    rows: list[list[str]] = []
    missing_lines: list[str] = []
    for symbol in COINS:
        listed, report = market.listing[symbol], market.coins[symbol].report
        rows.append(
            [
                symbol,
                str(listed["files"]),
                str(listed["firstDay"] or "n/a"),
                str(listed["lastDay"] or "n/a"),
                str(len(listed["missingDays"])),
                str(report["rows"]),
                str(report["afterEndRows"]),
                str(report["sealedRows"]),
                str(report["outOfDayRows"]),
                str(report["badRows"]),
                str(report["crossFileSnapshots"]),
                str(report["duplicateSnapshots"]),
                str(report["snapshots"]),
                str(report["slots"]),
                str(report["slotsWithoutBand1"]),
                str(report["slotsWithoutBand5"]),
            ]
        )
        if listed["missingDays"]:
            missing_lines.append(f"{symbol} missing: {', '.join(listed['missingDays'])}")
    align = [":---", *["---:"] * (len(headers) - 1)]
    parts = [LISTING_HEADER, "", _table(headers, align, rows)]
    if missing_lines:
        parts.extend(["", *missing_lines])
    return "\n".join(parts)


def bar_counts(panel: Panel, timeframe: str, dropped_flat: Mapping[str, int]) -> list[dict[str, Any]]:
    """One record per coin of the panel, in the panel's order (`COINS` order in the run), with the bars it had.

    `grid` is the number of grid positions, `bars` the positions where the coin has a bar (a bar that `bad_range_mask`
    marks is no bar, `torn` counts them, as `build_panel` does), `without` is `grid - bars`, and `spanned` the bars that
    the coin's returns span, the divisor of its drift constant: the last position with a bar less the first, plus one,
    0 for a coin with no bar. `droppedFlatWholeFrame` is the loader's count over its whole frame, not only this span.
    No figure of a return is in a record.
    """
    grid = int(panel.open_ms.size)
    records: list[dict[str, Any]] = []
    for column, symbol in enumerate(panel.symbols):
        present = np.flatnonzero(np.isfinite(panel.opens[:, column]))
        bars = int(present.size)
        records.append(
            {
                "timeframe": timeframe,
                "symbol": symbol,
                "grid": grid,
                "bars": bars,
                "torn": int(panel.bad_bars[symbol]),
                "without": grid - bars,
                "spanned": int(present[-1] - present[0]) + 1 if bars else 0,
                "droppedFlatWholeFrame": int(dropped_flat[symbol]),
            }
        )
    return records


def _all_bar_counts(panels: Mapping[str, Panel], market: Market) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for timeframe in TIMEFRAMES:
        dropped = {symbol: market.coins[symbol].bars[timeframe].dropped_flat for symbol in COINS}
        records.extend(bar_counts(panels[timeframe], timeframe, dropped))
    return records


def _bars_section(records: Sequence[Mapping[str, Any]]) -> str:
    align = [":---", ":---", *["---:"] * (len(BARS_COLUMNS) - 2)]
    rows = [[str(record[name]) for name in BARS_COLUMNS] for record in records]
    return "\n".join([BARS_HEADER, "", _table(BARS_COLUMNS, align, rows), "", BARS_NOTE])


def _result_json(cells: Mapping[str, CellResult], panels: Mapping[str, Panel], market: Market) -> dict[str, Any]:
    gaps: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for timeframe in TIMEFRAMES:
        first_id = next(cell_id for cell_id, _band, tf in CELLS if tf == timeframe)
        gaps[timeframe] = {
            symbol: [{"kind": gap.kind, "first": int(gap.first), "last": int(gap.last)} for gap in coin_gaps]
            for symbol, coin_gaps in cells[first_id].coverage.gaps.items()
        }
    return {
        "study": STUDY_ID,
        "cells": {cell_id: _cell_json(cells[cell_id]) for cell_id, _band, _tf in CELLS},
        "panels": {
            timeframe: {
                "bars": int(panels[timeframe].open_ms.size),
                "badBars": dict(panels[timeframe].bad_bars),
                "missing": dict(panels[timeframe].missing),
            }
            for timeframe in TIMEFRAMES
        },
        "listing": market.listing,
        "readerReports": {symbol: market.coins[symbol].report for symbol in COINS},
        "gaps": gaps,
        "bars": _all_bar_counts(panels, market),
    }


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Load the market, score the four cells, write the artifacts, and return the results, header and sections."""
    parse_config(context.config)
    ids = [cell_id for cell_id, _band, _timeframe in CELLS]
    if [item.record_id for item in planned] != ids:
        raise ValueError(f"planned records must be {ids} in this order")
    market = load_market(context.paths)
    cells: dict[str, CellResult] = {}
    panels: dict[str, Panel] = {}
    slots = {symbol: market.coins[symbol].slots for symbol in COINS}
    funding = {symbol: market.coins[symbol].funding for symbol in COINS}
    for timeframe in TIMEFRAMES:
        length = INTERVAL_MS[timeframe]
        panel = build_panel({symbol: market.coins[symbol].bars[timeframe].frame for symbol in COINS}, length)
        panels[timeframe] = panel
        for cell_id, band, cell_timeframe in CELLS:
            if cell_timeframe == timeframe:
                cells[cell_id] = run_cell(cell_id, band, panel, slots, funding, length, resamples=RESAMPLES)

    run_dir = Path(context.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[str] = []
    for cell_id in ids:
        name = f"dr1-daily-{cell_id}.csv"
        (run_dir / name).write_text(_daily_csv(cells[cell_id]), encoding="utf-8")
        artifacts.append(name)
    (run_dir / "dr1-result.json").write_text(
        json.dumps(_result_json(cells, panels, market), indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    artifacts.append("dr1-result.json")

    text = statement({cell_id: cells[cell_id].outcome for cell_id in ids})
    header = [HEADER_LINE, text]
    for cell_id in ids:
        cell = cells[cell_id]
        header.append(
            f"{cell_id}: {cell.outcome}. Mean of net {_fmt(cell.net.point)} per day, interval "
            f"[{_fmt(cell.net.low)}, {_fmt(cell.net.high)}]. Mean of net free {_fmt(cell.net_free.point)} per day, "
            f"interval [{_fmt(cell.net_free.low)}, {_fmt(cell.net_free.high)}]."
        )
    sections = [
        _figure_section(cells),
        _listing_section(market),
        _bars_section(_all_bar_counts(panels, market)),
        f"{POWER_HEADER}\n\n{POWER_TABLE}",
    ]
    return StudyOutput(
        results=[to_result(cells[cell_id]) for cell_id in ids], sections=sections, artifacts=artifacts, header=header
    )


# 10. Look-ahead cases

READING_ROWS = 864
BOOK_ROWS = 400
BOOK_COINS = 6


def build_readings(frame: pd.DataFrame, shift_ms: int = 0) -> pd.DataFrame:
    """For every row with slot start s, the readings of both bands of the 1h bar that closes at s + 5 minutes.

    The slots are the rows with `present` True. The bar opens at `s + 300_000 - 3_600_000`, so a reading may use the
    slots up to and including s and nothing later. `shift_ms` moves the open and exists for the leaking variant of the
    tests only.
    """
    present = frame["present"].to_numpy(dtype=bool)
    time = frame["time"].to_numpy(dtype=np.int64)
    n_slots = int(present.sum())
    ones = np.ones(n_slots, dtype=np.int64)
    coin = depth.CoinSlots(
        start=time[present],
        snapshots=ones,
        value={
            1: frame["value1"].to_numpy(dtype=np.float64)[present],
            5: frame["value5"].to_numpy(dtype=np.float64)[present],
        },
        kept={1: ones, 5: ones},
    )
    open_ms = time + depth.SLOT_MS - HOUR_MS + int(shift_ms)
    return pd.DataFrame(
        {
            "reading1": depth.readings(coin, 1, open_ms, HOUR_MS),
            "reading5": depth.readings(coin, 5, open_ms, HOUR_MS),
        },
        index=frame.index,
    )


def build_book(frame: pd.DataFrame, lead_rows: int = 0) -> pd.DataFrame:
    """The weights, `traded`, `cost`, `ranked` and `rebalanced` of the book on the rows of `frame`.

    These depend on opens up to the row and on closes and readings before it. `gross`, `free`, `long`, `short` and `m`
    use later prices by design and are not returned. `lead_rows` moves the readings up by that many rows and exists
    for the leaking variants of the tests only.
    """
    coins = range(BOOK_COINS)
    opens = np.column_stack([frame[f"open_{i}"].to_numpy(dtype=np.float64) for i in coins])
    closes = np.column_stack([frame[f"close_{i}"].to_numpy(dtype=np.float64) for i in coins])
    readings = np.column_stack([frame[f"reading_{i}"].to_numpy(dtype=np.float64) for i in coins])
    if lead_rows:
        readings = np.vstack([readings[lead_rows:], np.full((lead_rows, BOOK_COINS), np.nan)])
    result = dr1_book.run_book(
        frame["time"].to_numpy(dtype=np.int64),
        opens,
        closes,
        readings,
        [f"C{i}" for i in coins],
        [2.0] * BOOK_COINS,
        {},
        HOUR_MS,
    )
    columns: dict[str, np.ndarray] = {f"weight_{i}": result.weights[:, i] for i in coins}
    columns.update(traded=result.traded, cost=result.cost, ranked=result.ranked, rebalanced=result.rebalanced)
    return pd.DataFrame(columns, index=frame.index)


def _reading_frame() -> pd.DataFrame:
    rng = np.random.default_rng(41900)
    value1 = rng.uniform(-1.0, 1.0, READING_ROWS)
    value5 = rng.uniform(-1.0, 1.0, READING_ROWS)
    present = rng.random(READING_ROWS) < 0.9
    time = FIRST_OPEN_MS + np.arange(READING_ROWS, dtype=np.int64) * depth.SLOT_MS
    return pd.DataFrame({"time": time, "value1": value1, "value5": value5, "present": present})


def _book_frame() -> pd.DataFrame:
    rng = np.random.default_rng(41901)
    columns: dict[str, np.ndarray] = {"time": FIRST_OPEN_MS + np.arange(BOOK_ROWS, dtype=np.int64) * HOUR_MS}
    for i in range(BOOK_COINS):
        walk = np.clip(100.0 + np.cumsum(rng.normal(0.0, 1.0, BOOK_ROWS)), 60.0, 160.0)
        close = walk * (1.0 + rng.uniform(-0.01, 0.01, BOOK_ROWS))
        reading = rng.uniform(-1.0, 1.0, BOOK_ROWS)
        reading[rng.random(BOOK_ROWS) < 0.1] = np.nan
        columns[f"open_{i}"] = walk
        columns[f"close_{i}"] = close
        columns[f"reading_{i}"] = reading
    return pd.DataFrame(columns)


def causal_cases(context: Context) -> list[CausalCase]:
    """Two cases on synthetic frames, no file is read: the reading of a bar and the book's decisions."""
    return [
        CausalCase(name="dr1-reading", build=build_readings, frame=_reading_frame()),
        CausalCase(name="dr1-book", build=build_book, frame=_book_frame()),
    ]
