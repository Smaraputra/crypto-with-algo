"""Study PZ1: a banded per-coin fade of the 4h account long/short ratio on ten perps. SANDBOX, exploration, no claim.

The span runs from the bar that opens 2021-12-01 to the bar that opens 2024-12-30 20:00 UTC. PZ1 is DR2's study with
another reading: the same ten coins, the same bars, the same funding, the same book, the same two daily series, the
same intervals and the same outcome table. What differs is the reading (the account ratio of the metrics pull, through
`sandbox.pz1_reading`, in place of depth), the span, three z windows in place of one, six cells, the level of a cell,
the seed, the per-year figures, the statement forms and the power table. So this module imports the seed-free
functions of DR1 and DR2 and writes only what differs (build brief 58b, ruling R1). The words of the study brief PZ1
(draft 5) and of build brief 58b (draft 3) govern, and a ruling of that brief is named where it applies.

The runner runs the study, and no config key sets a date, a seed or a count:

    python -m sandbox.runner --study sandbox.studies.pz1_positioning_fade_banded --config CONFIG.json --out OUT

Six cells are scored, three windows of the z and two trading bands, all at 4h. A cell has one daily series of the book's
net return and one of its net return with the drift of each coin taken out. The interval of the mean of each series
comes from the stationary block bootstrap of `r4.stats.bootstrap_ci` and decides the outcome of the cell. The interval
and its draws are written here and use PZ1's own seed, never the scorer, cache or seed of DR1 or DR2.

Every metrics row is read through `sandbox.studies.c1m_carry_positioning.read_metrics_frames`, called through the module
at call time, so no file of a sealed period or a locked file is opened.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import sandbox
from r4 import stats as r4_stats
from sandbox import dr2_book, pulls, pz1_reading, t1_bars
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.studies import c1m_carry_positioning
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2

STUDY_ID = "pz1-positioning-fade-banded"
CELLS = (
    ("pz1-w180-b25", 180, 0.25),
    ("pz1-w180-b50", 180, 0.5),
    ("pz1-w360-b25", 360, 0.25),
    ("pz1-w360-b50", 360, 0.5),
    ("pz1-w720-b25", 720, 0.25),
    ("pz1-w720-b50", 720, 0.5),
)  # (cell id, z window in own bars, trading band)
TIMEFRAME = "4h"
LENGTH_MS = pz1_reading.LENGTH_MS
DATASET_IDS = ("um-1h", "um-funding", "research-p3c", "um-metrics")
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "datasets")
BOOT_SEED = 20270271
RESAMPLES = dr2.RESAMPLES  # 10,000
MEAN_BLOCK = dr2.MEAN_BLOCK  # 20.0
ALPHA = 0.05 / 6  # two-sided, the family of six at 0.05
Z_MIN_SAMPLES = dr2_book.Z_MIN_SAMPLES  # 30
NULL_NAME = dr2.NULL_NAME
SEGMENT_LABEL = dr2.SEGMENT_LABEL
COST_TEXT = dr2.COST_TEXT
HEADER_LINE = "SANDBOX, exploration, no claim. PZ1: six charged cells, read first and alone by the research lead."
NO_POSITION_NOTE = "NOT READABLE: the book never held a position"
NONE_TEXT = "none"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

FIGURE_NAMES = (
    "grossMean",
    "costMean",
    "fundingMean",
    "netMean",
    "netFreeMean",
    "tradedPerDay",
    "tradesPerDay",
    "barsBetweenTrades",
    "longMean",
    "shortMean",
    "netWeight",
    "absNetWeight",
    "net2021",
    "net2022",
    "net2023",
    "net2024",
    "sharpe",
    "days",
    "coinBars",
    "noZ",
)
COUNT_FIGURES = ("days", "coinBars", "noZ")
FIGURE_YEARS = (2021, 2022, 2023, 2024)

P_NOTE = (
    "The p of this record is the one-sided bootstrap p of a zero mean daily net, from the same resamples as the "
    "interval, recentred at zero. It restates the interval, is not a timing null, is not in PZ1's outcome table and "
    "decides nothing."
)

POWER_TABLE = "\n".join(
    [
        "| True annual Sharpe of the book after costs | Chance of PASS | At a factor of 1.3 |",
        "| ---: | ---: | ---: |",
        "| 0.0 | 0.4% | 0.4% |",
        "| 0.5 | 4% | 3% |",
        "| 1.0 | 19% | 14% |",
        "| 1.5 | 50% | 37% |",
        "| 2.0 | 81% | 67% |",
        "| 3.0 | 99.6% | 98% |",
    ]
)

FIGURE_HEADER = "Side figures of the six cells (they decide nothing):"
METRICS_HEADER = "Metrics readings per coin (counts only, the reading of brief 58a):"
POWER_HEADER = "Power of the outcome rule, as PZ1 states it:"

# The counts that `sandbox.pulls` sets on a metrics frame, under the names of the report.
METRICS_ATTRS = (
    ("sealed_rows", "sealedRows"),
    ("sealed_files", "sealedFiles"),
    ("after_end_rows", "afterEndRows"),
    ("duplicate_rows", "duplicateRows"),
)
BAR_TIME_KEYS = ("firstBarWithReading", "lastBarWithReading")
METRICS_TIME_KEYS = ("firstTime", "lastTime", *BAR_TIME_KEYS)
METRICS_COLUMNS = (
    "rows",
    "firstTime",
    "lastTime",
    *pz1_reading.COUNT_KEYS,
    *(key for _name, key in METRICS_ATTRS),
)

__all__ = [
    "ALPHA",
    "BOOT_SEED",
    "CELLS",
    "DATASET_IDS",
    "FIGURE_NAMES",
    "LENGTH_MS",
    "CellResult",
    "Market",
    "build_readings",
    "build_z",
    "causal_cases",
    "load_market",
    "parse_config",
    "plan",
    "run",
    "run_cell",
    "score_series",
    "side_figures",
    "statement",
    "to_result",
    "window_z",
]


# 1. Config and plan


def parse_config(config: object) -> None:
    """Refuse every config that is not the one registered run.

    The keys are exactly `CONFIG_KEYS`. Both flags are `False`. The seed is `BOOT_SEED` (the runner passes the config
    seed to the look-ahead checker, so the registered run draws on PZ1's own seed and on no other). The datasets hold
    exactly the ids of `DATASET_IDS`, each once. A kind or a path is not judged here.

    # CHOICE: DR2's function written again with this module's constants, because DR2's checks DR2's own seed (R3).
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
    """The six trial records in `CELLS` order. Reads no file. The span is read from `pz1_reading` at call time."""
    parse_config(context.config)
    return [
        Planned(
            record_id=cell_id,
            kind="trial",
            universe="signal-10",
            span=(pz1_reading.FIRST_OPEN_MS, pz1_reading.END_MS),
            input="open-interest-positioning",
            horizon="4h-8h",
            target="direction",
            configurations=1,
        )
        for cell_id, _window, _band in CELLS
    ]


# 2. The market, read from files


def _utc(time_ms: int | None) -> str:
    """UTC text of a time in ms given as a Python int, or "none" for anything else (a missing time).

    # CHOICE: the form of `checks.pz1_readings._utc`, written again here so that the report is the count's, key for key.
    """
    if not isinstance(time_ms, int):
        return NONE_TEXT
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=time_ms)).strftime(TIME_FORMAT)


@dataclass(frozen=True, eq=False)
class Market:
    """The bars and the funding of the coins, the panel, the readings (T, N) and the report of the metrics per coin.

    `readings` is float64, NaN for no reading, its columns in `dr1.COINS` order. `locked_removed` is the number of
    locked metrics entries that `read_metrics_frames` took out of the file list.
    """

    bars: dict[str, t1_bars.CoinBars]
    funding: dict[str, pd.DataFrame]
    panel: dr1.Panel
    readings: np.ndarray
    metrics: dict[str, dict[str, Any]]
    locked_removed: int


def _refuse_late_periods(pull: pulls.Pull, dataset: str) -> None:
    """Refuse a pull whose manifest lists, for a coin of `dr1.COINS`, a period that starts at or after the end of the
    sandbox's history. A period that lies wholly from the end of exploration to that end is dropped by name by the
    readers, so a later period would not be dropped and a reader would open its file. The message holds no path and no
    period.

    # CHOICE: the function of `checks.pz1_readings` written again here, raising ValueError in place of RefusedInput.
    """
    for symbol in dr1.COINS:
        for period, _key in pull.files.get(symbol, ()):
            if pulls._period_start_ms(period) >= sandbox.HISTORY_END_MS:
                raise ValueError(f"{dataset}: the manifest lists a period at or after the end of the sandbox's history")


def _metrics_report(frame: pd.DataFrame, open_ms: np.ndarray, length_ms: int) -> dict[str, Any]:
    """The report of one coin's metrics frame, every key of the count's metrics block in the count's form.

    `rows`, `firstTime` and `lastTime` (UTC text, or "none" for an empty frame), the four counts that `sandbox.pulls`
    sets on the frame, then the keys of `pz1_reading.frame_counts` with the two bar keys written as the UTC open time
    of that bar, or "none".
    """
    times = frame["time"].to_numpy(dtype=np.int64)
    report: dict[str, Any] = {
        "rows": int(times.size),
        "firstTime": _utc(int(times[0])) if times.size else NONE_TEXT,
        "lastTime": _utc(int(times[-1])) if times.size else NONE_TEXT,
    }
    for name, key in METRICS_ATTRS:
        report[key] = int(frame.attrs.get(name, 0))
    counts = pz1_reading.frame_counts(frame, open_ms, length_ms)
    for key, value in counts.items():
        report[key] = _utc(int(open_ms[value]) if value >= 0 else None) if key in BAR_TIME_KEYS else value
    return report


def load_market(paths: Mapping[str, Path]) -> Market:
    """Open the three pulls, refuse a late period, read the bars and the funding, then the metrics. Reads files.

    The coins are `dr1.COINS` read at call time. The metrics frames come from `read_metrics_frames` once, and each
    coin's frame is taken exactly once, so one coin's rows are in memory at a time.
    """
    hourly = dr1._open_expected(Path(paths["um-1h"]), "um-1h")
    funding_pull = dr1._open_expected(Path(paths["um-funding"]), "um-funding")
    metrics_pull = dr1._open_expected(Path(paths["um-metrics"]), "um-metrics")
    export = Path(paths["research-p3c"])
    for pull, dataset in ((hourly, "um-1h"), (funding_pull, "um-funding"), (metrics_pull, "um-metrics")):
        _refuse_late_periods(pull, dataset)

    coins = tuple(dr1.COINS)
    bars = {symbol: t1_bars.load_coin_bars(hourly, export, symbol, TIMEFRAME) for symbol in coins}
    funding = {symbol: t1_bars.load_funding_rows(funding_pull, symbol) for symbol in coins}
    panel = dr1.build_panel(
        {symbol: bars[symbol].frame for symbol in coins}, LENGTH_MS, pz1_reading.FIRST_OPEN_MS, pz1_reading.END_MS
    )
    if not np.array_equal(panel.open_ms, pz1_reading.grid()):
        raise ValueError("the panel's grid is not the grid of the reading")

    frames, removed = c1m_carry_positioning.read_metrics_frames(metrics_pull)
    readings = np.full((int(panel.open_ms.size), len(coins)), np.nan, dtype=np.float64)
    metrics: dict[str, dict[str, Any]] = {}
    for column, symbol in enumerate(coins):
        frame = frames[symbol]
        late = frame["time"].to_numpy(dtype=np.int64) >= sandbox.EXPLORE_END_MS
        if bool(late.any()):
            raise ValueError(f"{symbol}: a metrics row at or after the end of exploration")
        readings[:, column] = pz1_reading.frame_readings(frame, panel.open_ms, panel.length_ms)
        metrics[symbol] = _metrics_report(frame, panel.open_ms, panel.length_ms)
        del frame
    return Market(
        bars=bars, funding=funding, panel=panel, readings=readings, metrics=metrics, locked_removed=int(removed)
    )


# 3. The z of one window (pure)


def window_z(window: int, panel: dr1.Panel, readings: np.ndarray) -> np.ndarray:
    """The z of every coin-bar for one window, shape (T, N). Computed once per window and used by both bands.

    A bar with no reading has no z (`dr2_book.trailing_z`), so the coin makes no decision at the next close and keeps
    what it holds.
    """
    return dr2_book.trailing_z(readings, np.isfinite(panel.opens), window=window, min_samples=Z_MIN_SAMPLES)


# 4. The interval and its draws

# The index sequences of the stationary bootstrap, by (series length, resamples). Built once on one generator from
# `BOOT_SEED`, in the order `r4.stats.bootstrap_ci` draws them for the same length and seed.
_INDEX_CACHE: dict[tuple[int, int], np.ndarray] = {}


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


def score_series(
    series: Sequence[float] | np.ndarray, *, resamples: int = RESAMPLES, verify_r4: bool = True
) -> dr1.Scored:
    """The mean of a series and the interval of `r4.stats.bootstrap_ci` (statistic the mean, `MEAN_BLOCK`, `ALPHA`).

    The index sequences are cached per length and drawn from the module's `BOOT_SEED`, read at call time. With
    `verify_r4` the function also calls `bootstrap_ci` and raises RuntimeError unless its three numbers equal the
    cached path's exactly, so the registered run reports the interval that `r4.stats.bootstrap_ci` returns.

    # CHOICE: DR2's function written again here with this module's seed, cache and constants (R7).
    """
    arr = np.asarray(series, dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError("series must be one-dimensional")
    if isinstance(resamples, bool) or not isinstance(resamples, int | np.integer) or resamples < 1:
        raise ValueError("resamples must be a positive integer")
    n = int(arr.size)
    if n == 0:
        return dr1.Scored(point=math.nan, low=math.nan, high=math.nan, draws=np.empty(0, dtype=np.float64))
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
    return dr1.Scored(point=point, low=low, high=high, draws=draws)


# 5. The side figures


def side_figures(panel: dr1.Panel, series: dr2.CellSeries, coin_bars: int, no_z: int) -> dict[str, float | None]:
    """The figures printed beside the outcome, per day over the days of the series unless said. They decide nothing.

    A series with no day has every figure None except the counts `days`, `coinBars` and `noZ`. The year figures are the
    means of `net` over the days of each calendar year of `FIGURE_YEARS`, None for a year with no day in the series.

    # CHOICE: DR2's function with the years 2021 to 2024 (R8). The counts of coin-bars come in as arguments, so that
    # one function (`dr2.coin_bar_counts`) decides them.
    """
    daily, book = series.daily, series.book
    n_days = int(daily.days.size)
    figures: dict[str, float | None] = {name: None for name in FIGURE_NAMES}
    figures["days"] = float(n_days)
    figures["coinBars"] = float(coin_bars)
    figures["noZ"] = float(no_z)
    if n_days == 0:
        return figures

    figures["grossMean"] = float(np.mean(daily.gross))
    figures["costMean"] = float(np.mean(daily.cost))
    figures["fundingMean"] = float(np.mean(daily.funding))
    figures["netMean"] = float(np.mean(daily.net))
    figures["netFreeMean"] = float(np.mean(daily.net_free))

    first_day = int(daily.days[0])
    on_series = np.asarray(panel.open_ms, dtype=np.int64) // dr1.DAY_MS >= first_day
    figures["tradedPerDay"] = float(np.sum(book.traded[on_series])) / n_days
    figures["tradesPerDay"] = float(np.count_nonzero(book.fills[on_series])) / n_days
    gaps = [np.diff(np.flatnonzero(book.fills[:, i])) for i in range(book.fills.shape[1])]
    gaps = [gap for gap in gaps if gap.size]
    if gaps:
        figures["barsBetweenTrades"] = float(np.mean(np.concatenate(gaps)))
    figures["longMean"] = float(np.mean(dr1.daily_fold(panel.open_ms, daily, book.long)))
    figures["shortMean"] = float(np.mean(dr1.daily_fold(panel.open_ms, daily, book.short)))
    held = np.any(book.weights != 0.0, axis=1)
    if held.any():
        net_row = book.weights[int(np.argmax(held)) :].sum(axis=1)
        figures["netWeight"] = float(np.mean(net_row))
        figures["absNetWeight"] = float(np.mean(np.abs(net_row)))
    years = dr1._years_of(daily.days)
    for year in FIGURE_YEARS:
        in_year = years == year
        if in_year.any():
            figures[f"net{year}"] = float(np.mean(daily.net[in_year]))
    if n_days >= 2:
        deviation = float(np.std(daily.net, ddof=1))
        if deviation != 0.0:
            figures["sharpe"] = float(np.mean(daily.net)) / deviation * math.sqrt(365.0)
    return {name: dr1._finite_or_none(value) for name, value in figures.items()}


# 6. One scored cell


@dataclass(frozen=True, eq=False)
class CellResult:
    """A scored cell. `figures` holds the side figures by the names of `FIGURE_NAMES`."""

    cell_id: str
    series: dr2.CellSeries
    net: dr1.Scored
    net_free: dr1.Scored
    coverage: dr1.Coverage
    uncovered_share: float
    coin_bars: int
    no_z: int
    no_z_share: float
    outcome: str
    figures: dict[str, float | None]


def run_cell(
    cell_id: str,
    z: np.ndarray,
    band: float,
    panel: dr1.Panel,
    funding_by_coin: Mapping[str, pd.DataFrame],
    *,
    verify_r4: bool = True,
    resamples: int = RESAMPLES,
) -> CellResult:
    """One cell from the book to the outcome. The book, the coverage and the counts are DR2's and DR1's functions.

    # CHOICE: DR2's `run_cell` written again with this module's `score_series`, `side_figures` and `CellResult` (R6).
    """
    built = dr2.cell_series(z, band, panel, funding_by_coin)
    covered = dr1.coverage(panel, built.book.weights, funding_by_coin)
    coin_bars, no_z, no_z_share = dr2.coin_bar_counts(panel, built.book, built.daily)
    net = score_series(built.daily.net, resamples=resamples, verify_r4=verify_r4)
    net_free = score_series(built.daily.net_free, resamples=resamples, verify_r4=verify_r4)
    outcome = dr1.cell_outcome(covered.share, int(built.daily.days.size), no_z_share, net, net_free)
    return CellResult(
        cell_id=cell_id,
        series=built,
        net=net,
        net_free=net_free,
        coverage=covered,
        uncovered_share=covered.share,
        coin_bars=coin_bars,
        no_z=no_z,
        no_z_share=no_z_share,
        outcome=outcome,
        figures=side_figures(panel, built, coin_bars, no_z),
    )


# 7. The run-log result of a cell


def _extra(cell: CellResult) -> dict[str, float | None]:
    extra: dict[str, float | None] = dict(cell.figures)
    extra["netLow"] = dr1._finite_or_none(cell.net.low)
    extra["netHigh"] = dr1._finite_or_none(cell.net.high)
    extra["netFreeLow"] = dr1._finite_or_none(cell.net_free.low)
    extra["netFreeHigh"] = dr1._finite_or_none(cell.net_free.high)
    extra["uncoveredShare"] = dr1._finite_or_none(cell.uncovered_share)
    extra["noZShare"] = dr1._finite_or_none(cell.no_z_share)
    extra["outcome"] = float(dr1.OUTCOME_CODE[cell.outcome])
    return extra


def to_result(cell: CellResult) -> Result:
    """The runner's `Result` of one cell: one segment `book`.

    The tested null is the interval's own resamples recentred at zero. The `p` the runner derives from them restates
    the interval and decides nothing, and the notes say so.
    """
    daily = cell.series.daily
    extra = _extra(cell)
    if daily.days.size == 0:
        segment = Segment(label=SEGMENT_LABEL, extra=extra)
        return Result(record_id=cell.cell_id, cost=COST_TEXT, segments=(segment,), notes=NO_POSITION_NOTE)
    years = dr1._years_of(daily.days)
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


# 8. Statement and report


def statement(outcomes: Mapping[str, str]) -> str:
    """The fixed statement of PZ1, the first form that applies. A NOT READABLE cell is counted in w only."""
    ids = [cell_id for cell_id, _window, _band in CELLS]
    if set(outcomes) != set(ids) or any(value not in dr1.OUTCOME_CODE for value in outcomes.values()):
        raise ValueError(f"outcomes must map exactly {ids} to one of {list(dr1.OUTCOME_CODE)}")
    counts = {name: sum(1 for value in outcomes.values() if value == name) for name in dr1.OUTCOME_CODE}
    if counts[dr1.OUTCOME_PASS] >= 1:
        return (
            "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio earned above "
            f"zero after taker costs in {counts[dr1.OUTCOME_PASS]} of 6 versions. This is past performance on history "
            "the September program may also have read, and it proves no edge. These cells cannot be nominated under "
            "the signed rule: the study writes no delay arm and no baseline (clause C1 items 3 and 6), it is not a "
            "module and no scan reads it, and the C11 exception covers this diagnostic only. The lead proposes no "
            "change that would alter this. Whether a positioning module should be proposed is a separate question "
            "for you, and it would need its own answer on clause C11."
        )
    if counts[dr1.OUTCOME_AGAINST] == len(ids):
        return (
            "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio lost after "
            "taker costs in all six versions. The positioning lead is recorded as tested and negative under taker "
            "execution in the versions run (this scale, these three z windows, these two bands)."
        )
    if counts[dr1.OUTCOME_NOT_READABLE] == len(ids):
        return (
            "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio could not be "
            "read in any of its six versions (the data checks of the outcome table failed). Nothing is recorded "
            "about the lead from this study."
        )
    return (
        "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio after taker costs "
        f"was against in {counts[dr1.OUTCOME_AGAINST]} of 6 versions, unresolved in {counts[dr1.OUTCOME_UNRESOLVED]} "
        f"and not readable in {counts[dr1.OUTCOME_NOT_READABLE]}. The lead is recorded as tested once in this form. "
        "Where a cell is unresolved, the span was too short to tell a modest edge from none."
    )


def _daily_csv(cell: CellResult) -> str:
    daily = cell.series.daily
    lines = ["day,gross,free,cost,funding,net,netFree"]
    if daily.days.size:
        iso = np.datetime_as_string(daily.days.astype("datetime64[D]"))
        for i in range(daily.days.size):
            values = (daily.gross[i], daily.free[i], daily.cost[i], daily.funding[i], daily.net[i], daily.net_free[i])
            lines.append(f"{iso[i]}," + ",".join(repr(float(value)) for value in values))
    return "\n".join(lines) + "\n"


def _scored_json(scored: dr1.Scored) -> dict[str, float | None]:
    return {
        "mean": dr1._finite_or_none(scored.point),
        "low": dr1._finite_or_none(scored.low),
        "high": dr1._finite_or_none(scored.high),
    }


def _cell_json(cell: CellResult) -> dict[str, Any]:
    return {
        "outcome": cell.outcome,
        "net": _scored_json(cell.net),
        "netFree": _scored_json(cell.net_free),
        "uncoveredShare": dr1._finite_or_none(cell.uncovered_share),
        "heldCoinDays": cell.coverage.held_count,
        "uncoveredCoinDays": cell.coverage.uncovered_count,
        "coinBars": cell.coin_bars,
        "noZ": cell.no_z,
        "noZShare": dr1._finite_or_none(cell.no_z_share),
        "figures": dict(cell.figures),
    }


def _figure_section(cells: Mapping[str, CellResult]) -> str:
    ids = [cell_id for cell_id, _window, _band in CELLS]
    rows: list[list[str]] = [["outcome", *(cells[i].outcome for i in ids)]]
    rows.append(["net mean low", *(dr1._fmt(cells[i].net.low) for i in ids)])
    rows.append(["net mean high", *(dr1._fmt(cells[i].net.high) for i in ids)])
    rows.append(["net free mean low", *(dr1._fmt(cells[i].net_free.low) for i in ids)])
    rows.append(["net free mean high", *(dr1._fmt(cells[i].net_free.high) for i in ids)])
    rows.append(["uncovered share of held coin-days", *(dr1._fmt(cells[i].uncovered_share) for i in ids)])
    rows.append(["share of coin-bars without a z", *(dr1._fmt(cells[i].no_z_share) for i in ids)])
    for name in FIGURE_NAMES:
        render = dr1._fmt_count if name in COUNT_FIGURES else dr1._fmt
        rows.append([name, *(render(cells[i].figures[name]) for i in ids)])
    return "\n".join([FIGURE_HEADER, "", dr1._table(["Figure", *ids], [":---", *["---:"] * len(ids)], rows)])


def _metrics_section(metrics: Mapping[str, Mapping[str, Any]]) -> str:
    """One row per coin: the report of R4. The four time keys are written as the report holds them."""
    align = [":---", *(":---" if name in METRICS_TIME_KEYS else "---:" for name in METRICS_COLUMNS)]
    rows = [
        [
            symbol,
            *(
                str(report[name]) if name in METRICS_TIME_KEYS else dr1._fmt_count(report[name])
                for name in METRICS_COLUMNS
            ),
        ]
        for symbol, report in metrics.items()
    ]
    return "\n".join([METRICS_HEADER, "", dr1._table(["Coin", *METRICS_COLUMNS], align, rows)])


def _result_json(cells: Mapping[str, CellResult], market: Market, text: str) -> dict[str, Any]:
    first_cell = cells[CELLS[0][0]]
    panel = market.panel
    dropped = {symbol: coin.dropped_flat for symbol, coin in market.bars.items()}
    return {
        "study": STUDY_ID,
        "statement": text,
        "cells": {cell_id: _cell_json(cells[cell_id]) for cell_id, _window, _band in CELLS},
        "panel": {
            "bars": int(panel.open_ms.size),
            "badBars": dict(panel.bad_bars),
            "missing": dict(panel.missing),
        },
        "metrics": {"lockedEntriesRemoved": int(market.locked_removed), "perCoin": market.metrics},
        "gaps": {
            symbol: [{"kind": gap.kind, "first": int(gap.first), "last": int(gap.last)} for gap in coin_gaps]
            for symbol, coin_gaps in first_cell.coverage.gaps.items()
        },
        "bars": dr1.bar_counts(panel, TIMEFRAME, dropped),
    }


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Load the market, score the six cells, write the artifacts, and return the results, header and sections."""
    parse_config(context.config)
    ids = [cell_id for cell_id, _window, _band in CELLS]
    if [item.record_id for item in planned] != ids:
        raise ValueError(f"planned records must be {ids} in this order")
    market = load_market(context.paths)
    panel = market.panel
    z_by_window = {
        window: window_z(window, panel, market.readings) for window in sorted({window for _id, window, _b in CELLS})
    }
    cells: dict[str, CellResult] = {}
    for cell_id, window, band in CELLS:
        cells[cell_id] = run_cell(
            cell_id, z_by_window[window], band, panel, market.funding, verify_r4=True, resamples=RESAMPLES
        )

    run_dir = Path(context.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[str] = []
    for cell_id in ids:
        name = f"pz1-daily-{cell_id}.csv"
        (run_dir / name).write_text(_daily_csv(cells[cell_id]), encoding="utf-8")
        artifacts.append(name)
    text = statement({cell_id: cells[cell_id].outcome for cell_id in ids})
    (run_dir / "pz1-result.json").write_text(
        json.dumps(_result_json(cells, market, text), indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    artifacts.append("pz1-result.json")

    header = [HEADER_LINE, text]
    for cell_id in ids:
        cell = cells[cell_id]
        header.append(
            f"{cell_id}: {cell.outcome}. Mean of net {dr1._fmt(cell.net.point)} per day, interval "
            f"[{dr1._fmt(cell.net.low)}, {dr1._fmt(cell.net.high)}]. Mean of net free "
            f"{dr1._fmt(cell.net_free.point)} per day, interval "
            f"[{dr1._fmt(cell.net_free.low)}, {dr1._fmt(cell.net_free.high)}]."
        )
    dropped = {symbol: coin.dropped_flat for symbol, coin in market.bars.items()}
    sections = [
        _figure_section(cells),
        _metrics_section(market.metrics),
        dr1._bars_section(dr1.bar_counts(panel, TIMEFRAME, dropped)),
        f"{POWER_HEADER}\n\n{POWER_TABLE}",
    ]
    return StudyOutput(
        results=[to_result(cells[cell_id]) for cell_id in ids], sections=sections, artifacts=artifacts, header=header
    )


# 9. Look-ahead cases

READING_ROWS = 864
Z_ROWS = 700
BOOK_ROWS = 400
BOOK_COINS = 6
READING_ZEROS = 8
CASE_Z_WINDOW = 180


def build_readings(frame: pd.DataFrame, shift_ms: int = 0) -> pd.DataFrame:
    """For every row with time s, the reading of the 4h interval that closes at s. Columns `time` and `reading`.

    The reading is `pz1_reading.bar_readings` on the frame's `time` and `value`, for the bar that opens at
    `s - LENGTH_MS + shift_ms`: the last row with a time after that open and at or before `s + shift_ms`, if its
    value is finite and above zero. So a reading may use the rows up to and including s and nothing later. `shift_ms`
    moves the open and exists for the leaking variant of the tests only.
    """
    time = frame["time"].to_numpy(dtype=np.int64)
    values = frame["value"].to_numpy(dtype=np.float64)
    open_ms = time - LENGTH_MS + int(shift_ms)
    reading = pz1_reading.bar_readings(time, values, open_ms, LENGTH_MS)
    return pd.DataFrame({"time": time, "reading": reading}, index=frame.index)


def build_z(frame: pd.DataFrame, lead_rows: int = 0) -> pd.DataFrame:
    """The column `z` of `dr2_book.trailing_z` (window 180, at least `Z_MIN_SAMPLES`) on the one coin of `frame`.

    `lead_rows` moves the readings up by that many rows and exists for the leaking variant of the tests only.
    """
    values = frame["reading"].to_numpy(dtype=np.float64)
    has = frame["bar"].to_numpy(dtype=bool)
    if lead_rows:
        values = np.concatenate([values[lead_rows:], np.full(lead_rows, np.nan)])
    z = dr2_book.trailing_z(values[:, None], has[:, None], window=CASE_Z_WINDOW, min_samples=Z_MIN_SAMPLES)
    return pd.DataFrame({"z": z[:, 0]}, index=frame.index)


def _reading_frame() -> pd.DataFrame:
    rng = np.random.default_rng(46900)
    value = rng.uniform(0.5, 2.0, READING_ROWS)
    value[rng.random(READING_ROWS) < 0.1] = np.nan
    value[rng.choice(READING_ROWS, size=READING_ZEROS, replace=False)] = 0.0
    time = pz1_reading.FIRST_OPEN_MS + pz1_reading.ROW_STEP_MS * (1 + np.arange(READING_ROWS, dtype=np.int64))
    return pd.DataFrame({"time": time, "value": value})


def _z_frame() -> pd.DataFrame:
    rng = np.random.default_rng(46901)
    reading = rng.uniform(0.5, 2.0, Z_ROWS)
    reading[rng.random(Z_ROWS) < 0.1] = np.nan
    bar = rng.random(Z_ROWS) >= 0.05
    time = pz1_reading.FIRST_OPEN_MS + np.arange(Z_ROWS, dtype=np.int64) * LENGTH_MS
    return pd.DataFrame({"time": time, "reading": reading, "bar": bar})


def _book_frame() -> pd.DataFrame:
    """DR2's frame of the book case, with the time starting at the first bar of PZ1's span."""
    rng = np.random.default_rng(46902)
    columns: dict[str, np.ndarray] = {
        "time": pz1_reading.FIRST_OPEN_MS + np.arange(BOOK_ROWS, dtype=np.int64) * LENGTH_MS
    }
    for i in range(BOOK_COINS):
        walk = np.clip(100.0 + np.cumsum(rng.normal(0.0, 1.0, BOOK_ROWS)), 60.0, 160.0)
        close = walk * (1.0 + rng.uniform(-0.01, 0.01, BOOK_ROWS))
        z = rng.normal(0.0, 1.0, BOOK_ROWS)
        z[rng.random(BOOK_ROWS) < 0.1] = np.nan
        columns[f"open_{i}"] = walk
        columns[f"close_{i}"] = close
        columns[f"z_{i}"] = z
    return pd.DataFrame(columns)


def causal_cases(context: Context) -> list[CausalCase]:
    """Three cases on synthetic frames, no file is read: the reading of a bar, its z and the book's decisions."""
    return [
        CausalCase(name="pz1-reading", build=build_readings, frame=_reading_frame()),
        CausalCase(name="pz1-z", build=build_z, frame=_z_frame()),
        CausalCase(name="pz1-book", build=dr2.build_book, frame=_book_frame()),
    ]
