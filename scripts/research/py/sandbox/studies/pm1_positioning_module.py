"""Study PM1: a diagnostic of 13 lines, a banded 4h fade of the all-accounts long/short ratio on ten perps.
SANDBOX, exploration, no claim.

PM1 is PZ1's study with three things PZ1 never applied: the delay arm of clause C1 item 3, the program's registered null
(a joint block shuffle of the bars with the book re-run on every draw) and its sign null, and holding as a baseline. The
market, the z and the book are PZ1's and DR2's, imported and not copied. The words of the module brief PM1 (draft 15,
"Data", "The cells", "Rules of one cell", "Figures and nulls") and of build brief 61a (draft 4) govern, and a ruling of
that brief is named where it applies.

The owner chose on 2026-12-16 to run the all-accounts half as a diagnostic. So 13 lines are scored: the six cells (three
z windows, two bands) at delay 0, their six delay arms and the baseline. No top-trader cell is built. Nothing here is
nominated and no scan reads it. The runner runs the study, and no config key sets a date, a seed or a count:

    python -m sandbox.runner --study sandbox.studies.pm1_positioning_module --config CONFIG.json --out OUT

The tested figure of a line is the mean net log return per coin-bar in sleeve units, pooled over the ten coins'
bars, with no funding. The real pass and every draw score it the same way. A draw reorders the price bars and keeps the
readings and so the z on their real calendar, then re-runs the book on the reordered bars. The environment
variable PM1_WORKERS (default 1, at most 6) sets the number of worker processes that draw the nulls. The config has no
key for it and it changes no result. `DRAWS` and `SIGN_DRAWS` are module constants that only a test replaces.

Departure from the module brief's view list (build brief 61a, R18): PZ1's interval view, the mean daily net with its
bootstrap interval, is not printed. That interval draws on PZ1's registered seed, which is not drawn on outside PZ1's
registered run, and the module brief names no seed for it. PM1 prints PZ1's point figures only. An interval on the spare
seed would need a module brief draft that names it.

Every metrics row is read through `pz1.load_market`, which reads the metrics only through the package's guarded
reader, so no file of a sealed period or a locked file is opened here. This module reads no file.
"""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import re
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import costs as r4_costs
from r4 import stats as r4_stats
from sandbox import dr1_book, dr2_book, pz1_reading, surrogates, t1_bars
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2
from sandbox.studies import pz1_positioning_fade_banded as pz1

STUDY_ID = "pm1-positioning-module"
TIMEFRAME = "4h"
LENGTH_MS = pz1.LENGTH_MS
DATASET_IDS = pz1.DATASET_IDS
CONFIG_KEYS = pz1.CONFIG_KEYS
WINDOWS = (180, 360, 720)
BANDS = (0.25, 0.5)
DELAYS = (0, 1)
BAND_CODES = {0.25: "b25", 0.5: "b50"}
BASELINE_ID = "pm1-baseline-4h"
MODULE_SEED = 20270291  # the registered null, draw d from [MODULE_SEED, d]
SIGN_SEED = 20270292  # the sign null
CASE_SEED = 20270293  # the frames of the look-ahead cases
DRAWS = 200
SIGN_DRAWS = 200
NULL_NAME = "joint-block-shuffle"
SIGN_NULL_NAME = "joint-sign-flip"
SEGMENT_LABEL = "book"
BLOCK_LEN = surrogates.BLOCK_BARS["4h"]
WORKERS_ENV = "PM1_WORKERS"
MAX_WORKERS = 6
HEADER_LINE = (
    "SANDBOX, exploration, no claim. PM1: a diagnostic of 13 lines that never nominates, read first and alone by the "
    "research lead."
)
R18_LINE = "PZ1's interval view is not printed: it would draw on PZ1's registered seed, see build brief 61a R18"
NOTE = (
    "Diagnostic of the all-accounts half of PM1, never nominated and read by no scan. The p of this record is the "
    "runner's one-sided p against the joint block shuffle, pSign is the one against the joint sign flip."
)
RESULT_FILE = "pm1-result.json"
POSITIONS_FILE = "positions.parquet"
POSITIONS_SCHEMA = pa.schema(
    [("recordId", pa.string()), ("openTime", pa.int64()), ("symbol", pa.string()), ("weight", pa.float64())]
)

VIEWS_HEADER = "Views of the 13 lines, per coin-bar in sleeve units (they decide nothing):"
SKIPPED_HEADER = "Share of blocks the joint block shuffle skipped per coin, over its draws:"
MISALIGNED_HEADER = "Coins with a skipped share above 0, and the other coins that have a return where they have none:"
MISALIGNED_NOTE = (
    "A coin listed here has bars at positions where its surrogate skips a block. After a skip its later surrogate bars "
    "sit one block earlier than the other coins' bars, so co-movement inside a block holds only for coins with the "
    "same gaps. This is a necessary condition read from the real panel and not from a draw."
)

VIEW_ROWS = (
    "figure",
    "gross",
    "cost",
    "long",
    "short",
    "figureWithFunding",
    "pBlock",
    "pSign",
    "fills",
    "drawFillsMean",
    "noZShare",
    "meanDailyNet",
    "meanDailyNetFree",
)
COUNT_ROWS = ("fills", "coinBars")
SHARE_ROWS = ("pBlock", "pSign", "noZShare")

_WORKERS_RE = re.compile(r"[1-9][0-9]*")

__all__ = [
    "BASELINE_ID",
    "CASE_SEED",
    "DATASET_IDS",
    "LENGTH_MS",
    "MODULE_SEED",
    "SIGN_SEED",
    "STUDY_ID",
    "BaselineFigure",
    "DrawInputs",
    "DrawResult",
    "DrawTask",
    "LineFigure",
    "LineSpec",
    "RealLine",
    "baseline_figure",
    "causal_cases",
    "coin_costs",
    "delay_z",
    "draw_frames",
    "draw_stream",
    "funding_view",
    "line_figure",
    "line_ids",
    "line_specs",
    "misaligning_coins",
    "parse_config",
    "plan",
    "real_line",
    "run",
    "run_draws",
    "surrogate_draw",
    "surrogate_panel",
    "worker_count",
]


# 1. Lines, config and plan


@dataclass(frozen=True)
class LineSpec:
    """One trial line: its record id, the z window in own bars, the trading band and the delay arm (0 or 1)."""

    line_id: str
    window: int
    band: float
    delay: int


def line_specs() -> tuple[LineSpec, ...]:
    """The twelve trial lines in the order of R3: for each window, for each band, delay 0 and then delay 1."""
    specs: list[LineSpec] = []
    for window in WINDOWS:
        for band in BANDS:
            for delay in DELAYS:
                line_id = f"pm1-acct-w{window}-{BAND_CODES[band]}-{TIMEFRAME}-d{delay}"
                specs.append(LineSpec(line_id=line_id, window=window, band=band, delay=delay))
    return tuple(specs)


def line_ids() -> list[str]:
    """The thirteen record ids: the twelve trial lines in order, then the baseline."""
    return [spec.line_id for spec in line_specs()] + [BASELINE_ID]


def worker_count() -> int:
    """The number of worker processes: the environment variable `PM1_WORKERS` (a positive integer without a sign or
    leading zero, at most `MAX_WORKERS`), default 1. Anything else is a ValueError. No result depends on it."""
    raw = os.environ.get(WORKERS_ENV)
    if raw is None:
        return 1
    if not _WORKERS_RE.fullmatch(raw):
        raise ValueError(f"{WORKERS_ENV} must be a positive integer, got {raw!r}")
    count = int(raw)
    if count > MAX_WORKERS:
        raise ValueError(f"{WORKERS_ENV} must be at most {MAX_WORKERS}, got {count}")
    return count


def parse_config(config: object) -> None:
    """Refuse every config that is not the one registered run.

    The keys are exactly `CONFIG_KEYS`. Both flags are `False`. The seed is `MODULE_SEED` (the runner passes the config
    seed to the look-ahead checker, so the registered run draws on PM1's own seed and on no other). The datasets hold
    exactly the ids of `DATASET_IDS`, each once. A kind or a path is not judged here. A bad `PM1_WORKERS` is refused
    here too, so that nothing is charged for a run that would stop later.

    # CHOICE: PZ1's function written again with this module's seed, because PZ1's checks PZ1's own seed (R4).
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
    if type(seed) is not int or seed != MODULE_SEED:
        raise ValueError(f"config['seed'] must be the module seed {MODULE_SEED}")
    datasets = config["datasets"]
    ids = (
        [entry.get("id") if isinstance(entry, dict) else None for entry in datasets]
        if isinstance(datasets, list)
        else []
    )
    if len(ids) != len(DATASET_IDS) or set(ids) != set(DATASET_IDS):
        raise ValueError(f"config['datasets'] must hold exactly the ids {list(DATASET_IDS)}, each once")
    worker_count()


def plan(context: Context) -> list[Planned]:
    """The thirteen records in the order of `line_ids`: twelve trials and the control. Reads no file.

    The span is read from `pz1_reading` at call time.
    """
    parse_config(context.config)
    span = (pz1_reading.FIRST_OPEN_MS, pz1_reading.END_MS)
    planned = [
        Planned(
            record_id=spec.line_id,
            kind="trial",
            universe="signal-10",
            span=span,
            input="open-interest-positioning",
            horizon="4h-8h",
            target="direction",
            configurations=1,
        )
        for spec in line_specs()
    ]
    planned.append(
        Planned(
            record_id=BASELINE_ID,
            kind="control",
            universe="signal-10",
            span=span,
            input="open-interest-positioning",
            horizon="4h-8h",
            target="control",
            configurations=1,
        )
    )
    return planned


# 2. The delay arm (R7)


def delay_z(z: np.ndarray, has: np.ndarray) -> np.ndarray:
    """The z one grid row later: row 0 is NaN, and for t >= 1 `out[t, i] = z[t - 1, i]` when `has[t - 1, i]`, else NaN.

    `has` is where the coin has a bar. `dr2_book.run_book` decides at index t from `out[t - 2]` and only when bars
    t - 1 and t - 2 exist, so a delay-1 decision at the close of bar t - 1 uses the z of bar t - 3, and none is taken
    when bar t - 3 is missing. `run_book` is not edited.
    """
    values = np.asarray(z, dtype=np.float64)
    mask = np.asarray(has, dtype=bool)
    if values.ndim != 2:
        raise ValueError("z must be two-dimensional")
    if mask.shape != values.shape:
        raise ValueError(f"has has shape {mask.shape}, expected {values.shape}")
    out = np.full(values.shape, np.nan, dtype=np.float64)
    if values.shape[0] > 1:
        out[1:] = np.where(mask[:-1], values[:-1], np.nan)
    return out


# 3. The tested figure of a line (R9, R10)


@dataclass(frozen=True)
class LineFigure:
    """The tested figure of a line and its parts, all per coin-bar in sleeve units.

    `by_year` holds `(year, coin_bars, gross, net)` per UTC calendar year of the span, in year order, as means per
    coin-bar of that year.
    """

    figure: float
    gross: float
    cost: float
    coin_bars: int
    fills: int
    long: float
    short: float
    by_year: tuple[tuple[int, int, float, float], ...]


def _coin_walk(
    panel: dr1.Panel, book: dr2_book.BookResult, slippage_bps: Sequence[float]
) -> tuple[np.ndarray, np.ndarray]:
    """The cost of each coin-bar and the exposure held before the fill, both (T, N) in sleeve units.

    For each coin, in the order of its own bars, `q` is 0 before the first. At a bar where `book.fills` is True the
    exposure held is `q * open`, the amount moved is `abs(weight - held)` and the cost is
    `moved * (fee + slippage) / 1e4` over the sleeve. After every bar `q = weight / open`. The row sums times
    the sleeve must equal `book.cost` of each bar within `math.isclose(rel_tol=1e-9, abs_tol=1e-15)`, else RuntimeError
    names the bar index.

    # CHOICE: each coin's walk is written with numpy arrays over its own bars (the shifted `q` is the `q` of the bar
    # before), not with a Python loop over bars. The arithmetic of each element is the same as the loop of R10, and a
    # test compares the two on a book with gaps.
    """
    opens = np.asarray(panel.opens, dtype=np.float64)
    weights = np.asarray(book.weights, dtype=np.float64)
    fills = np.asarray(book.fills, dtype=bool)
    if weights.shape != opens.shape or fills.shape != opens.shape:
        raise ValueError("the book does not match the panel")
    if np.asarray(book.cost).shape != (opens.shape[0],):
        raise ValueError("the book's cost does not match the panel")
    slip = np.asarray(slippage_bps, dtype=np.float64)
    if slip.shape != (opens.shape[1],):
        raise ValueError(f"slippage_bps has shape {slip.shape}, expected {(opens.shape[1],)}")
    cost = np.zeros(opens.shape, dtype=np.float64)
    held = np.zeros(opens.shape, dtype=np.float64)
    for i in range(opens.shape[1]):
        own = np.flatnonzero(np.isfinite(opens[:, i]))
        if own.size == 0:
            continue
        price = opens[own, i]
        weight = weights[own, i]
        q_after = weight / price
        q_before = np.concatenate((np.zeros(1, dtype=np.float64), q_after[:-1]))
        before = q_before * price
        moved = np.abs(weight - before)
        paid = moved * (dr2_book.FEE_BPS + slip[i]) / 1e4 / dr2_book.SLEEVE
        cost[own, i] = np.where(fills[own, i], paid, 0.0)
        held[own, i] = before / dr2_book.SLEEVE
    expected = np.asarray(book.cost, dtype=np.float64)
    for t in np.flatnonzero(np.any(cost != 0.0, axis=1) | (expected != 0.0)).tolist():
        total = math.fsum(cost[t].tolist()) * dr2_book.SLEEVE
        if not math.isclose(total, float(expected[t]), rel_tol=1e-9, abs_tol=1e-15):
            raise RuntimeError(f"bar index {t}: the cost of its coin-bars does not equal the book's cost")
    return cost, held


def coin_costs(panel: dr1.Panel, book: dr2_book.BookResult, slippage_bps: Sequence[float]) -> np.ndarray:
    """The cost of each coin-bar in sleeve units, shape (T, N), recomputed from the book's weights and fills (R10)."""
    return _coin_walk(panel, book, slippage_bps)[0]


def line_figure(panel: dr1.Panel, book: dr2_book.BookResult, slippage_bps: Sequence[float]) -> LineFigure:
    """The tested figure of one book on one panel (R9): the mean of `w * r - c` over the coin-bars.

    A coin-bar is a (t, i) where the coin has a bar. `r` is the log of one plus the bar's return, open to next
    available open, the coin's last bar open to close, exactly the return the book books. `w` is the weight in sleeve
    units and `c` the cost in sleeve units. A flat coin-bar counts as zero in the sum and one in the count. No funding.
    A figure that is not finite, or a panel with no coin-bar, is a ValueError.

    # CHOICE: a cost paid on a bar whose weight is zero after the fill (a close to flat) is counted in the side of the
    # weight held before the fill, so that `long + short` equals `figure` up to rounding in every case.
    """
    has = np.isfinite(panel.opens)
    coin_bars = int(has.sum())
    if coin_bars == 0:
        raise ValueError("the panel holds no coin-bar")
    ret, _span, _m = dr1_book._bar_returns(panel.opens, panel.closes, has)
    log_ret = np.zeros(ret.shape, dtype=np.float64)
    log_ret[has] = np.log1p(ret[has])
    cost, held = _coin_walk(panel, book, slippage_bps)
    weight = (np.asarray(book.weights, dtype=np.float64) / dr2_book.SLEEVE)[has]
    gross_terms = weight * log_ret[has]
    cost_terms = cost[has]
    net_terms = gross_terms - cost_terms
    side = np.where(weight != 0.0, np.sign(weight), np.sign(held[has]))

    figure = math.fsum(net_terms.tolist()) / coin_bars
    gross = math.fsum(gross_terms.tolist()) / coin_bars
    cost_mean = math.fsum(cost_terms.tolist()) / coin_bars
    long = math.fsum(net_terms[side > 0.0].tolist()) / coin_bars
    short = math.fsum(net_terms[side < 0.0].tolist()) / coin_bars
    year_of = dr1._years_of(np.asarray(panel.open_ms, dtype=np.int64) // dr1.DAY_MS)[np.nonzero(has)[0]]
    by_year: list[tuple[int, int, float, float]] = []
    for year in np.unique(year_of).tolist():
        in_year = year_of == year
        n = int(in_year.sum())
        by_year.append(
            (
                int(year),
                n,
                math.fsum(gross_terms[in_year].tolist()) / n,
                math.fsum(net_terms[in_year].tolist()) / n,
            )
        )
    for value in (figure, gross, cost_mean, long, short):
        if not math.isfinite(value):
            raise ValueError("the figure of a line is not finite")
    return LineFigure(
        figure=figure,
        gross=gross,
        cost=cost_mean,
        coin_bars=coin_bars,
        fills=int(np.asarray(book.fills).sum()),
        long=long,
        short=short,
        by_year=tuple(by_year),
    )


def funding_view(book: dr2_book.BookResult, coin_bars: int) -> float:
    """The funding charges of the book per coin-bar in sleeve units: positive when the book paid.

    A charge is rate times contracts times price, positive for a long under a positive rate (`dr2_book.run_book`).
    """
    if coin_bars <= 0:
        raise ValueError("coin_bars must be positive")
    return math.fsum(charge for _settle, _coin, charge in book.funding) / dr2_book.SLEEVE / coin_bars


# 4. The baseline (R11)


@dataclass(frozen=True)
class BaselineFigure:
    """Holding: one sleeve unit on every coin-bar, the entry cost paid once on each coin's first coin-bar.

    `gross` is the mean of `r` per coin-bar, `entry_cost` the entry costs per coin-bar, `figure` their difference and
    `funding` the funding view per coin-bar. `by_year` is as in `LineFigure`, the entry cost of a coin in the year of
    its first coin-bar.
    """

    figure: float
    gross: float
    entry_cost: float
    funding: float
    coin_bars: int
    by_year: tuple[tuple[int, int, float, float], ...]


def baseline_figure(
    panel: dr1.Panel,
    funding_by_coin: Mapping[str, pd.DataFrame],
    slippage_bps: Sequence[float],
    end_ms: int,
) -> BaselineFigure:
    """The baseline on the real panel. No exit cost and no other cost: the rebalance to 1 / 10 is free.

    The funding view is the sum over coins of the rates of the coin's settlements `s` with the open of its first
    coin-bar `< s < end_ms`, a long paying a positive rate, divided by the coin-bars. A settlement at the first open is
    not charged, because the container charges a settlement on the weight held before any fill at that instant.

    # CHOICE: `end_ms` is an argument (the run passes `pz1_reading.END_MS` read at call time), so that a hand panel can
    # carry its own end.
    """
    has = np.isfinite(panel.opens)
    coin_bars = int(has.sum())
    if coin_bars == 0:
        raise ValueError("the panel holds no coin-bar")
    slip = np.asarray(slippage_bps, dtype=np.float64)
    if slip.shape != (has.shape[1],):
        raise ValueError(f"slippage_bps has shape {slip.shape}, expected {(has.shape[1],)}")
    ret, _span, _m = dr1_book._bar_returns(panel.opens, panel.closes, has)
    log_ret = np.zeros(ret.shape, dtype=np.float64)
    log_ret[has] = np.log1p(ret[has])
    entry = np.zeros(has.shape, dtype=np.float64)
    settled = dr2._funding_arrays(panel, funding_by_coin)
    rates: list[float] = []
    for i, symbol in enumerate(panel.symbols):
        own = np.flatnonzero(has[:, i])
        if own.size == 0:
            continue
        first = int(own[0])
        entry[first, i] = (dr2_book.FEE_BPS + float(slip[i])) / 1e4
        instants, coin_rates = settled[symbol]
        keep = (instants > int(panel.open_ms[first])) & (instants < int(end_ms))
        rates.extend(coin_rates[keep].tolist())
    r_terms = log_ret[has]
    entry_terms = entry[has]
    figure = (math.fsum(r_terms.tolist()) - math.fsum(entry_terms.tolist())) / coin_bars
    gross = math.fsum(r_terms.tolist()) / coin_bars
    entry_mean = math.fsum(entry_terms.tolist()) / coin_bars
    funding = math.fsum(rates) / coin_bars
    year_of = dr1._years_of(np.asarray(panel.open_ms, dtype=np.int64) // dr1.DAY_MS)[np.nonzero(has)[0]]
    by_year: list[tuple[int, int, float, float]] = []
    for year in np.unique(year_of).tolist():
        in_year = year_of == year
        n = int(in_year.sum())
        paid = math.fsum(r_terms[in_year].tolist())
        by_year.append((int(year), n, paid / n, (paid - math.fsum(entry_terms[in_year].tolist())) / n))
    for value in (figure, gross, entry_mean, funding):
        if not math.isfinite(value):
            raise ValueError("the figure of the baseline is not finite")
    return BaselineFigure(
        figure=figure,
        gross=gross,
        entry_cost=entry_mean,
        funding=funding,
        coin_bars=coin_bars,
        by_year=tuple(by_year),
    )


# 5. The real pass of a trial line (R8)


@dataclass(frozen=True, eq=False)
class RealLine:
    """The real pass of one trial line: DR2's series, the tested figure and the views read off the book."""

    line_id: str
    series: dr2.CellSeries
    figure: LineFigure
    funding: float
    no_z_share: float
    mean_daily_net: float | None
    mean_daily_net_free: float | None


def real_line(
    line_id: str,
    z_line: np.ndarray,
    band: float,
    panel: dr1.Panel,
    funding_by_coin: Mapping[str, pd.DataFrame],
    slippage_bps: Sequence[float],
) -> RealLine:
    """One trial line on the real panel: `dr2.cell_series` unchanged, then the tested figure of its book.

    # CHOICE: the book and the daily series come from `dr2.cell_series`, not from `pz1.run_cell`, whose interval draws
    # on PZ1's seed (R8).
    """
    series = dr2.cell_series(z_line, band, panel, funding_by_coin)
    figure = line_figure(panel, series.book, slippage_bps)
    has = np.isfinite(panel.opens)
    no_z = int((np.asarray(series.book.no_z, dtype=bool) & has).sum())
    daily = series.daily
    has_days = int(daily.days.size) > 0
    return RealLine(
        line_id=line_id,
        series=series,
        figure=figure,
        funding=funding_view(series.book, figure.coin_bars),
        no_z_share=no_z / figure.coin_bars,
        mean_daily_net=float(np.mean(daily.net)) if has_days else None,
        mean_daily_net_free=float(np.mean(daily.net_free)) if has_days else None,
    )


# 6. The surrogate frames and one draw (R12 to R14)


def draw_frames(market: pz1.Market) -> dict[str, pd.DataFrame]:
    """The frames the draws shuffle, by symbol in `dr1.COINS` order.

    Each coin's bars cut to the rows with `FIRST_OPEN_MS <= openTime` and `openTime + LENGTH_MS <= END_MS` (both read
    from `pz1_reading` at call time), with every row that `t1_bars.bad_range_mask` marks dropped. So the frames are
    exactly the bars the real pass scores: a panel built from them has the real panel's opens and closes.
    """
    out: dict[str, pd.DataFrame] = {}
    for symbol in dr1.COINS:
        frame = market.bars[symbol].frame
        times = frame["openTime"].to_numpy(dtype=np.int64)
        keep = (times >= pz1_reading.FIRST_OPEN_MS) & (times + LENGTH_MS <= pz1_reading.END_MS)
        cut = frame.loc[keep]
        out[symbol] = cut.loc[~t1_bars.bad_range_mask(cut)].reset_index(drop=True)
    return out


def draw_stream(seed: int, draw: int) -> list[int]:
    """The seed sequence of one draw: `[seed, draw]`. The block shuffle uses the module seed and the sign flip the
    sign seed, so the two streams never meet."""
    return [seed, draw]


@dataclass(frozen=True)
class DrawTask:
    """One draw: the name of the null, whether it is the block shuffle (else the sign flip) and the draw number.

    # CHOICE: the flag `block` is in the task, so that the draw function reads no module constant to tell the two nulls
    # apart.
    """

    null: str
    block: bool
    draw: int


@dataclass(frozen=True, eq=False)
class DrawInputs:
    """What every draw needs and no draw changes: the frames to shuffle, the REAL z of each trial line and its band,
    and the slippage by coin of the panel's symbols."""

    frames: dict[str, pd.DataFrame]
    z_by_line: dict[str, np.ndarray]
    bands: dict[str, float]
    slippage: tuple[float, ...]


@dataclass(frozen=True)
class DrawResult:
    """What one draw gives: the tested figure and the fill count of every trial line by record id, and for a block
    shuffle the share of blocks each coin skipped (empty for a sign draw, which skips none)."""

    figures: dict[str, float]
    fills: dict[str, int]
    skipped: dict[str, float]


def surrogate_panel(
    frames: Mapping[str, pd.DataFrame],
    task: DrawTask,
    *,
    seed: int,
    sign_seed: int,
    first_open_ms: int,
    end_ms: int,
    length_ms: int,
    block_len: int,
    real_open_ms: np.ndarray,
    symbols: Sequence[str],
) -> tuple[dr1.Panel, dict[str, float]]:
    """The panel of one draw and, for a block shuffle, the share of blocks each coin skipped.

    Every value it needs is an argument and no module constant is read, so a spawn worker, which does not see a
    patched constant, draws what the parent asked. The block shuffle draws on `draw_stream(seed, d)` and the sign flip
    on `draw_stream(sign_seed, d)`, both with the default `from_idx` and `with_source`. The panel is rebuilt in the
    order of `symbols` and must have the real grid.

    A coin that skipped a block comes out with fewer bars, and its surrogate bar k keeps the open time of the coin's
    real bar k. So the panel holds the surrogate bars at the real open times of the coin's first n bars and no bar at
    the open times of its last bars. Those coin-bars are not coin-bars of the draw (R14).
    """
    if task.block:
        rng = np.random.default_rng(draw_stream(seed, task.draw))
        drawn, usage = surrogates.joint_surrogates(dict(frames), length_ms, block_len, rng)
        skipped = {symbol: 1.0 - used.blocks_used / used.blocks_total for symbol, used in usage.items()}
    else:
        rng = np.random.default_rng(draw_stream(sign_seed, task.draw))
        drawn = surrogates.joint_sign_surrogates(dict(frames), length_ms, rng)
        skipped = {}
    ordered = {symbol: drawn[symbol] for symbol in symbols}
    panel = dr1.build_panel(ordered, length_ms, first_open_ms, end_ms)
    if not np.array_equal(panel.open_ms, real_open_ms):
        raise RuntimeError("the grid of a draw is not the real grid")
    return panel, skipped


def surrogate_draw(
    inputs: DrawInputs,
    task: DrawTask,
    *,
    seed: int,
    sign_seed: int,
    first_open_ms: int,
    end_ms: int,
    length_ms: int,
    block_len: int,
    real_open_ms: np.ndarray,
    symbols: Sequence[str],
) -> DrawResult:
    """One draw: the surrogate panel, then the book of every trial line re-run on it with the REAL z of the line.

    The z is never recomputed on a draw, the readings stay on their real calendar. There is no funding, because the
    tested figure has none. A line that makes no trade on a draw has the figure 0.0, as on the real bars, and a figure
    that is not finite is an error (`line_figure`).

    # CHOICE: the real z of a line is passed to the book as it is, where the draw panel has no bar the book takes no
    # decision and holds no position, and a coin-bar of the real panel that the draw lacks is out of the count.
    """
    panel, skipped = surrogate_panel(
        inputs.frames,
        task,
        seed=seed,
        sign_seed=sign_seed,
        first_open_ms=first_open_ms,
        end_ms=end_ms,
        length_ms=length_ms,
        block_len=block_len,
        real_open_ms=real_open_ms,
        symbols=symbols,
    )
    figures: dict[str, float] = {}
    fills: dict[str, int] = {}
    for line_id, z_line in inputs.z_by_line.items():
        book = dr2_book.run_book(
            panel.open_ms,
            panel.opens,
            panel.closes,
            z_line,
            panel.symbols,
            inputs.slippage,
            {},
            length_ms,
            inputs.bands[line_id],
        )
        scored = line_figure(panel, book, inputs.slippage)
        figures[line_id] = scored.figure
        fills[line_id] = scored.fills
    return DrawResult(figures=figures, fills=fills, skipped=skipped)


# 7. The draws on one process or several (R15)

_WORKER_STATE: dict[str, Any] = {}


def _init_worker(inputs: DrawInputs, values: Mapping[str, Any]) -> None:
    _WORKER_STATE.update(inputs=inputs, values=dict(values))


def _worker_draw(task: DrawTask) -> DrawResult:
    return surrogate_draw(_WORKER_STATE["inputs"], task, **_WORKER_STATE["values"])


def draw_tasks() -> list[DrawTask]:
    """Every draw in the order of R15: the block null draws 0 to `DRAWS - 1`, then the sign null draws 0 to
    `SIGN_DRAWS - 1`."""
    return [DrawTask(NULL_NAME, True, draw) for draw in range(DRAWS)] + [
        DrawTask(SIGN_NULL_NAME, False, draw) for draw in range(SIGN_DRAWS)
    ]


def run_draws(inputs: DrawInputs, panel: dr1.Panel, workers: int) -> dict[str, list[DrawResult]]:
    """Every draw of both nulls, split by task over `workers` processes. The result is keyed by the null name and
    holds the draws in draw order.

    The seeds, the length of a bar, the block length and the real panel's span are read here, in the parent, at call
    time and handed to the draws, so a worker needs no module constant. A draw depends on its seed stream and the bars
    only, so the number of workers changes no figure.
    """
    values: dict[str, Any] = {
        "seed": MODULE_SEED,
        "sign_seed": SIGN_SEED,
        "first_open_ms": panel.first_open_ms,
        "end_ms": panel.end_ms,
        "length_ms": LENGTH_MS,
        "block_len": BLOCK_LEN,
        "real_open_ms": panel.open_ms,
        "symbols": panel.symbols,
    }
    tasks = draw_tasks()
    if workers == 1:
        results = [surrogate_draw(inputs, task, **values) for task in tasks]
    else:
        # Spawn, not fork: this process may already hold numeric library threads. Each worker receives the inputs
        # once, when it starts, and reads no file.
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_worker,
            initargs=(inputs, values),
        ) as pool:
            results = list(pool.map(_worker_draw, tasks))
    out: dict[str, list[DrawResult]] = {NULL_NAME: [], SIGN_NULL_NAME: []}
    for task, result in zip(tasks, results, strict=True):
        out[task.null].append(result)
    return out


def skipped_summary(draws: Sequence[DrawResult], symbols: Sequence[str]) -> dict[str, tuple[float, float]]:
    """Per coin the mean and the largest share of blocks the block shuffle skipped over its draws."""
    summary: dict[str, tuple[float, float]] = {}
    for symbol in symbols:
        shares = [draw.skipped[symbol] for draw in draws]
        summary[symbol] = (math.fsum(shares) / len(shares), max(shares))
    return summary


def misaligning_coins(has: np.ndarray, symbols: Sequence[str], skipping: Sequence[str]) -> dict[str, list[str]]:
    """For each coin that skips blocks, the other coins that have a return where it has none (R14).

    A coin has a return at position t when it has bars at t - 1 and at t. The list of a coin holds, in `symbols` order,
    every other coin with a return at some position where the coin has none. It is read from the real panel's `has`.
    A coin whose positions without a return are a subset of another coin's never skips a block that coin uses, so the
    list is a necessary condition for a misaligning skip and not the exact one.
    """
    mask = np.asarray(has, dtype=bool)
    returns = mask[1:] & mask[:-1]
    column = {symbol: i for i, symbol in enumerate(symbols)}
    out: dict[str, list[str]] = {}
    for symbol in skipping:
        none = ~returns[:, column[symbol]]
        out[symbol] = [other for other in symbols if other != symbol and bool(np.any(returns[none, column[other]]))]
    return out


# 8. The results (R16)


def _opt(value: float | None) -> float | None:
    return None if value is None else dr1._finite_or_none(value)


def _years(rows: Sequence[tuple[int, int, float, float]]) -> tuple[Year, ...]:
    return tuple(Year(year=year, n=n, gross=gross, net=net) for year, n, gross, net in rows)


def line_views(
    real: RealLine, block_figures: Sequence[float], sign_figures: Sequence[float], draw_fills: Sequence[int]
) -> dict[str, float | None]:
    """The views of one trial line: the real pass figures, both p values and the counts. None where not finite."""
    scored = real.figure
    views: dict[str, float | None] = {
        "figure": scored.figure,
        "gross": scored.gross,
        "cost": scored.cost,
        "long": scored.long,
        "short": scored.short,
        "figureWithFunding": scored.figure - real.funding,
        "pBlock": float(r4_stats.p_value(scored.figure, block_figures)),
        "pSign": float(r4_stats.p_value(scored.figure, sign_figures)),
        "fills": float(scored.fills),
        "drawFillsMean": math.fsum(draw_fills) / len(draw_fills),
        "noZShare": real.no_z_share,
        "meanDailyNet": real.mean_daily_net,
        "meanDailyNetFree": real.mean_daily_net_free,
        "coinBars": float(scored.coin_bars),
    }
    for year, _n, _gross, net in scored.by_year:
        views[f"net{year}"] = net
    return {name: _opt(value) for name, value in views.items()}


def line_result(real: RealLine, views: Mapping[str, float | None], block_figures: Sequence[float]) -> Result:
    """The runner's `Result` of a trial line: one segment `book` with the block null's draws.

    The extras are the views of R16: `pSign`, `figureWithFunding`, `long`, `short`, `cost`, `fills`, `drawFillsMean`,
    `noZShare`, `meanDailyNet` and `meanDailyNetFree`. The p against the block null is the runner's.
    """
    scored = real.figure
    extra = {
        name: views[name]
        for name in (
            "pSign",
            "figureWithFunding",
            "long",
            "short",
            "cost",
            "fills",
            "drawFillsMean",
            "noZShare",
            "meanDailyNet",
            "meanDailyNetFree",
        )
    }
    segment = Segment(
        label=SEGMENT_LABEL,
        years=_years(scored.by_year),
        gross=scored.gross,
        net=scored.figure,
        observed=scored.figure,
        null_draws=np.asarray(block_figures, dtype=np.float64),
        null_name=NULL_NAME,
        extra=extra,
    )
    return Result(record_id=real.line_id, cost=dr2.COST_TEXT, segments=(segment,), notes=NOTE)


def baseline_views(base: BaselineFigure) -> dict[str, float | None]:
    """The views of the baseline beside the lines. It has no draws and so no p."""
    views: dict[str, float | None] = {
        "figure": base.figure,
        "gross": base.gross,
        "cost": base.entry_cost,
        "figureWithFunding": base.figure - base.funding,
        "coinBars": float(base.coin_bars),
    }
    for year, _n, _gross, net in base.by_year:
        views[f"net{year}"] = net
    return {name: _opt(value) for name, value in views.items()}


def baseline_result(base: BaselineFigure) -> Result:
    """The runner's `Result` of the baseline: one segment `book` with `observed` None, as a control without draws.

    # CHOICE: the extras are `entryCost` and `funding` as the brief names them, and `figureWithFunding` is added so
    # that the baseline is beside every line in the view that has costs and funding.
    """
    segment = Segment(
        label=SEGMENT_LABEL,
        years=_years(base.by_year),
        gross=base.gross,
        net=base.figure,
        observed=None,
        extra={
            "entryCost": dr1._finite_or_none(base.entry_cost),
            "funding": dr1._finite_or_none(base.funding),
            "figureWithFunding": dr1._finite_or_none(base.figure - base.funding),
        },
    )
    return Result(record_id=BASELINE_ID, cost=dr2.COST_TEXT, segments=(segment,), notes=NOTE)


# 9. The artifacts and the report (R17)


def _sci(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "n/a"
    return f"{value:.4e}"


def _views_section(columns: Sequence[str], views: Mapping[str, Mapping[str, float | None]]) -> str:
    """The views table: a row per view and a column per line, the baseline last. A view a line lacks reads n/a."""
    row_names = [*VIEW_ROWS, "coinBars", *(f"net{year}" for year in pz1.FIGURE_YEARS)]
    rows: list[list[str]] = []
    for name in row_names:
        if name in COUNT_ROWS:
            render = dr1._fmt_count
        elif name in SHARE_ROWS:
            render = dr1._fmt
        elif name == "drawFillsMean":
            render = _fixed
        else:
            render = _sci
        rows.append([name, *(render(views[column].get(name)) for column in columns)])
    return "\n".join([VIEWS_HEADER, "", dr1._table(["View", *columns], [":---", *["---:"] * len(columns)], rows)])


def _fixed(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "n/a"
    return f"{value:.2f}"


def _skipped_section(
    symbols: Sequence[str], summary: Mapping[str, tuple[float, float]], listed: Mapping[str, Sequence[str]]
) -> str:
    rows = [[symbol, dr1._fmt(summary[symbol][0]), dr1._fmt(summary[symbol][1])] for symbol in symbols]
    table = dr1._table(["Coin", "mean skipped share", "largest skipped share"], [":---", "---:", "---:"], rows)
    lines = [SKIPPED_HEADER, "", table, "", MISALIGNED_HEADER, ""]
    if listed:
        lines.extend(f"- {symbol}: {', '.join(others) if others else NONE_TEXT}" for symbol, others in listed.items())
    else:
        lines.append(f"- {NONE_TEXT}")
    lines.extend(["", MISALIGNED_NOTE])
    return "\n".join(lines)


NONE_TEXT = "none"


def _positions_table(panel: dr1.Panel, weights_by_id: Mapping[str, np.ndarray]) -> pa.Table:
    """One row per (line id, coin-bar) of the real pass: `recordId`, `openTime`, `symbol` and `weight` in sleeve units.

    The rows of a line run over the grid in order and over the coins in `panel.symbols` order within a bar.
    """
    has = np.isfinite(panel.opens)
    rows, columns = np.nonzero(has)
    open_time = np.asarray(panel.open_ms, dtype=np.int64)[rows]
    symbol = np.array(panel.symbols, dtype=object)[columns].tolist()
    parts = [
        pa.Table.from_pydict(
            {
                "recordId": [line_id] * int(rows.size),
                "openTime": open_time,
                "symbol": symbol,
                "weight": np.asarray(weight, dtype=np.float64)[has],
            },
            schema=POSITIONS_SCHEMA,
        )
        for line_id, weight in weights_by_id.items()
    ]
    return pa.concat_tables(parts)


def _by_year_json(rows: Sequence[tuple[int, int, float, float]]) -> list[dict[str, Any]]:
    return [{"year": year, "n": n, "gross": gross, "net": net} for year, n, gross, net in rows]


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Load the market, score the twelve lines, the baseline and both nulls, write the artifacts and return the
    results, the header and the sections. Nothing is written outside `context.run_dir`."""
    parse_config(context.config)
    ids = line_ids()
    if [item.record_id for item in planned] != ids:
        raise ValueError(f"planned records must be {ids} in this order")
    market = pz1.load_market(context.paths)
    panel = market.panel
    has = np.isfinite(panel.opens)
    slippage = tuple(r4_costs.coin_slippage_bps(symbol) for symbol in panel.symbols)

    specs = line_specs()
    z_real = {window: pz1.window_z(window, panel, market.readings) for window in WINDOWS}
    z_delayed = {window: delay_z(z, has) for window, z in z_real.items()}
    z_by_line = {spec.line_id: (z_real if spec.delay == 0 else z_delayed)[spec.window] for spec in specs}
    bands = {spec.line_id: spec.band for spec in specs}
    reals = {
        spec.line_id: real_line(spec.line_id, z_by_line[spec.line_id], spec.band, panel, market.funding, slippage)
        for spec in specs
    }
    base = baseline_figure(panel, market.funding, slippage, pz1_reading.END_MS)

    frames = draw_frames(market)
    if tuple(frames) != tuple(panel.symbols):
        raise RuntimeError("the frames of the draws are not in the order of the real panel")
    check = dr1.build_panel(frames, LENGTH_MS, pz1_reading.FIRST_OPEN_MS, pz1_reading.END_MS)
    if not (
        np.array_equal(check.opens, panel.opens, equal_nan=True)
        and np.array_equal(check.closes, panel.closes, equal_nan=True)
    ):
        raise RuntimeError("the frames the draws shuffle are not the bars the real pass scores")
    inputs = DrawInputs(frames=frames, z_by_line=z_by_line, bands=bands, slippage=slippage)
    outcomes = run_draws(inputs, panel, worker_count())
    block_draws = outcomes[NULL_NAME]
    sign_draws = outcomes[SIGN_NULL_NAME]

    views: dict[str, dict[str, float | None]] = {}
    results: list[Result] = []
    block_by_line: dict[str, list[float]] = {}
    sign_by_line: dict[str, list[float]] = {}
    for spec in specs:
        line_id = spec.line_id
        block_by_line[line_id] = [draw.figures[line_id] for draw in block_draws]
        sign_by_line[line_id] = [draw.figures[line_id] for draw in sign_draws]
        views[line_id] = line_views(
            reals[line_id], block_by_line[line_id], sign_by_line[line_id], [draw.fills[line_id] for draw in block_draws]
        )
        results.append(line_result(reals[line_id], views[line_id], block_by_line[line_id]))
    views[BASELINE_ID] = baseline_views(base)
    results.append(baseline_result(base))

    summary = skipped_summary(block_draws, panel.symbols)
    skipping = [symbol for symbol in panel.symbols if summary[symbol][0] > 0.0]
    listed = misaligning_coins(has, panel.symbols, skipping)
    dropped = {symbol: coin.dropped_flat for symbol, coin in market.bars.items()}
    bar_records = dr1.bar_counts(panel, TIMEFRAME, dropped)

    run_dir = Path(context.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "study": STUDY_ID,
        "lines": {
            spec.line_id: {
                "figure": reals[spec.line_id].figure.figure,
                "gross": reals[spec.line_id].figure.gross,
                "cost": reals[spec.line_id].figure.cost,
                "long": reals[spec.line_id].figure.long,
                "short": reals[spec.line_id].figure.short,
                "fills": reals[spec.line_id].figure.fills,
                "coinBars": reals[spec.line_id].figure.coin_bars,
                "blockFigures": block_by_line[spec.line_id],
                "signFigures": sign_by_line[spec.line_id],
                "pBlock": views[spec.line_id]["pBlock"],
                "pSign": views[spec.line_id]["pSign"],
                "byYear": _by_year_json(reals[spec.line_id].figure.by_year),
                "views": views[spec.line_id],
            }
            for spec in specs
        },
        "baseline": {
            "figure": base.figure,
            "gross": base.gross,
            "entryCost": base.entry_cost,
            "funding": base.funding,
            "coinBars": base.coin_bars,
            "byYear": _by_year_json(base.by_year),
            "views": views[BASELINE_ID],
        },
        "skippedShare": {symbol: {"mean": summary[symbol][0], "max": summary[symbol][1]} for symbol in panel.symbols},
        "misalignment": {symbol: list(others) for symbol, others in listed.items()},
        "panel": {
            "bars": int(panel.open_ms.size),
            "badBars": dict(panel.bad_bars),
            "missing": dict(panel.missing),
        },
        "bars": bar_records,
        "metrics": {"lockedEntriesRemoved": int(market.locked_removed), "perCoin": market.metrics},
    }
    (run_dir / RESULT_FILE).write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    weights_by_id = {spec.line_id: reals[spec.line_id].series.book.weights / dr2_book.SLEEVE for spec in specs}
    weights_by_id[BASELINE_ID] = np.ones(panel.opens.shape, dtype=np.float64)
    pq.write_table(_positions_table(panel, weights_by_id), run_dir / POSITIONS_FILE)

    header = [HEADER_LINE, R18_LINE]
    for spec in specs:
        scored = reals[spec.line_id].figure
        header.append(
            f"{spec.line_id}: figure {_sci(scored.figure)}, gross {_sci(scored.gross)}, cost {_sci(scored.cost)}, "
            f"fills {scored.fills}, pSign {dr1._fmt(views[spec.line_id]['pSign'])}."
        )
    sections = [
        _views_section(ids, views),
        _skipped_section(panel.symbols, summary, listed),
        dr1._bars_section(bar_records),
        pz1._metrics_section(market.metrics),
    ]
    return StudyOutput(results=results, sections=sections, artifacts=[RESULT_FILE, POSITIONS_FILE], header=header)


# 10. Look-ahead cases (R19)

READING_ROWS = 864
Z_ROWS = 700
BOOK_ROWS = 400
BOOK_COINS = 6
READING_ZEROS = 8
MISSING_BAR_SHARE = 0.05


def _case_frame(k: int) -> pd.DataFrame:
    """The frame of look-ahead case k (0 reading, 1 z, 2 book) from `np.random.default_rng([CASE_SEED, k])`.

    The module constant is read at call time. No file is read. The frames are built the way PZ1's three are built.

    # CHOICE: the reading and z frames have PZ1's shape (864 rows of 5-minute readings with NaN and zeros, 700 bars with
    # NaN readings and about 5 percent missing bars). The book frame has PZ1's shape (six coins, 400 bars, a clipped
    # random walk, a z with about 10 percent NaN) and in addition about 5 percent missing bars per coin, NaN in `open_i`
    # and `close_i` of the same rows, with the z left finite there, so that the `has` path of `delay_z` is in the check.
    """
    rng = np.random.default_rng([CASE_SEED, k])
    if k == 0:
        value = rng.uniform(0.5, 2.0, READING_ROWS)
        value[rng.random(READING_ROWS) < 0.1] = np.nan
        value[rng.choice(READING_ROWS, size=READING_ZEROS, replace=False)] = 0.0
        time = pz1_reading.FIRST_OPEN_MS + pz1_reading.ROW_STEP_MS * (1 + np.arange(READING_ROWS, dtype=np.int64))
        return pd.DataFrame({"time": time, "value": value})
    if k == 1:
        reading = rng.uniform(0.5, 2.0, Z_ROWS)
        reading[rng.random(Z_ROWS) < 0.1] = np.nan
        bar = rng.random(Z_ROWS) >= 0.05
        time = pz1_reading.FIRST_OPEN_MS + np.arange(Z_ROWS, dtype=np.int64) * LENGTH_MS
        return pd.DataFrame({"time": time, "reading": reading, "bar": bar})
    if k == 2:
        columns: dict[str, np.ndarray] = {
            "time": pz1_reading.FIRST_OPEN_MS + np.arange(BOOK_ROWS, dtype=np.int64) * LENGTH_MS
        }
        for i in range(BOOK_COINS):
            walk = np.clip(100.0 + np.cumsum(rng.normal(0.0, 1.0, BOOK_ROWS)), 60.0, 160.0)
            close = walk * (1.0 + rng.uniform(-0.01, 0.01, BOOK_ROWS))
            z = rng.normal(0.0, 1.0, BOOK_ROWS)
            z[rng.random(BOOK_ROWS) < 0.1] = np.nan
            missing = rng.random(BOOK_ROWS) < MISSING_BAR_SHARE
            walk[missing] = np.nan
            close[missing] = np.nan
            columns[f"open_{i}"] = walk
            columns[f"close_{i}"] = close
            columns[f"z_{i}"] = z
        return pd.DataFrame(columns)
    raise ValueError(f"there is no look-ahead case {k}")


def _delayed_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """The book case's frame with each `z_i` replaced by `delay_z` of it, `has` taken from the coin's `open_i`."""
    out = frame.copy()
    for i in range(BOOK_COINS):
        has = np.isfinite(frame[f"open_{i}"].to_numpy(dtype=np.float64))
        z = frame[f"z_{i}"].to_numpy(dtype=np.float64)
        out[f"z_{i}"] = delay_z(z[:, None], has[:, None])[:, 0]
    return out


def causal_cases(context: Context) -> list[CausalCase]:
    """Three cases on synthetic frames, no file is read: the reading of a bar, its z and the delay-1 book's decisions.

    The delay is applied inside the case's build callable, so the checker tests `delay_z` itself.
    """
    return [
        CausalCase(name="pm1-reading", build=pz1.build_readings, frame=_case_frame(0)),
        CausalCase(name="pm1-z", build=pz1.build_z, frame=_case_frame(1)),
        CausalCase(name="pm1-book-d1", build=lambda frame: dr2.build_book(_delayed_frame(frame)), frame=_case_frame(2)),
    ]
