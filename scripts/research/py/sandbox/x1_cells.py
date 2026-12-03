"""The cell engine of study X1: one scored line, the controls, the sign draws and the causal wrapper.

SANDBOX, exploration, no claim. This module scores ONE line of the declared grid (`x1_declaration`) on a point-in-time
daily panel (`x1_universe`) and nothing else: it reads no file, no pull and no network, and it prints nothing. The
registered calibration (`calibrate_x1`) certified `book.py`, `costs.py` and `synth.py` as they stand, so this module
only CALLS them. It re-implements no statistic, no book rule, no bootstrap and no signal.

The words of the study brief (`briefs/X1-cross-section.md`, draft 6: "The book", "Figures and nulls", the
clarifications) and of build brief 28b1 govern. The study module that plugs this into the runner (config, plan, run,
artifacts, report, timing) is brief 28b2.

The two views of the spec that need every cell (the family-wise share of sign draws and the monthly label
permutation, brief 28c) are built in the study module. This module hands them what they need: `CellResult.sign_t` and
`map_prepared`.

Segment totals are simple sums of daily simple returns on capital 1. Nothing is compounded.
"""

from __future__ import annotations

import contextlib
import math
import multiprocessing
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

from r4.stats import p_value
from sandbox import book, causality, costs, synth
from sandbox.x1_declaration import (
    BASELINE_FLAT_ID,
    FEE,
    NULL_MEAN_BLOCK,
    NULL_RESAMPLES,
    SIGN_DRAWS,
    TAIL_BPS,
    VIEW_TAIL_BPS,
    control_ids,
)
from sandbox.x1_universe import UniverseData

STATUS_OK = "ok"
STATUS_NO_FIGURE = "no-figure"
WORKERS_ENV = "X1_WORKERS"
MAX_WORKERS = 6
# Rows between the day whose figure is reported and the row that reports it. The smallest lag that passes
# `causality.check_causal` is 1, see `build_cell_case`. It is a constant only so that a test can inject the look-ahead.
REPORT_LAG = 1
# Not one of the registered seeds (the scan 20261202, the calibration 20261203, E2's 20261204 and 20261205, X1's
# module seed 20261206 and sign seed 20261207).
CAUSAL_SEED = 424_242
# The smallest length of at least 420 days for which one of the cut rows of `causality.check_causal` (50, 75 and 90
# percent) is the first day of a UTC month of the frame: 426 days cut at row 213, which is 2020-08-01. The altered
# tail then starts on a month's first day, so a rank that reads the volume of the day after its decision changes.
CAUSAL_DAYS = 426
CAUSAL_COINS = 14
CAUSAL_WIDE_COINS = 40
# The synthetic panel holds 18 coins alive for the whole frame, so a frame of 40 coins needs ragged ones.
CAUSAL_WIDE_PARTIAL = 24
CAUSAL_PARTIAL = 2
# Absent bars inside lives, from day 300 on: earlier gaps keep the residual signal from scoring enough coins.
CAUSAL_GAPS = 8
CAUSAL_GAP_FROM = 300
# The signals of a scored line: a placebo is a calibration device and has no place in the grid.
SCORED_SIGNALS = ("ret", "res", "high")
# The hold of the beyond-rank-50 view: the last tier of the cost table.
RANK_TIER_END = costs.SLIPPAGE_TIERS[-1][0]

THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")

_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_CONTROL_RE = re.compile(r"x1-ew-H([1-9][0-9]*)-U([1-9][0-9]*)")

__all__ = [
    "CAUSAL_SEED",
    "MAX_WORKERS",
    "REPORT_LAG",
    "STATUS_NO_FIGURE",
    "STATUS_OK",
    "WORKERS_ENV",
    "CellResult",
    "ControlResult",
    "Prepared",
    "YearFigure",
    "build_cell_case",
    "causal_cases",
    "causal_frame",
    "map_prepared",
    "prepare",
    "prepare_panel",
    "score_all",
    "score_cell",
    "score_control",
    "sign_matrix",
    "worker_count",
]


# 1. Prepared


@dataclass(frozen=True, eq=False)
class Prepared:
    """What every line of one run shares, computed once: the panel and the arrays derived from it.

    `R` and `last_bar` are `book.daily_returns`, `rank` is `book.decision_ranks`, `cost50`, `cost25` and `cost10` are
    `book.cost_of_side` at the study's tail and at the two view tails, `rate_open` and `rate_intraday` are
    `book.funding_arrays`, `residuals` is `book.residual_returns` (computed once and handed to every `res` signal).
    `scores` is the lazy cache of `score`, keyed `(kind, L, S)`. A worker holds its own copy of the cache. The cache
    only stores what `book.signal` returns, so no result depends on what it holds.
    """

    panel: book.Panel
    R: np.ndarray
    last_bar: np.ndarray
    rank: np.ndarray
    cost50: np.ndarray
    cost25: np.ndarray
    cost10: np.ndarray
    rate_open: np.ndarray
    rate_intraday: np.ndarray
    residuals: np.ndarray
    scores: dict[tuple[str, int, int], np.ndarray] = field(default_factory=dict)

    @property
    def first_day(self) -> int:
        """The first day of the panel, in milliseconds since the epoch."""
        return int(self.panel.days[0])

    @property
    def last_day(self) -> int:
        """The last day of the panel, in milliseconds since the epoch."""
        return int(self.panel.days[-1])

    def score(self, kind: str, L: int, S: int) -> np.ndarray:
        """The `mom` score of a signal, computed on first use and kept."""
        if kind not in SCORED_SIGNALS:
            raise ValueError(f"signal must be one of {SCORED_SIGNALS}, got {kind!r}")
        key = (kind, int(L), int(S))
        cached = self.scores.get(key)
        if cached is None:
            cached = book.signal(self.panel, kind, int(L), int(S), residuals=self.residuals if kind == "res" else None)
            self.scores[key] = cached
        return cached


def prepare_panel(panel: book.Panel, funding: Mapping[str, pd.DataFrame]) -> Prepared:
    """`Prepared` from a panel and one funding frame (`time`, `rate`) per symbol."""
    R, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    rate_open, rate_intraday = book.funding_arrays(panel, funding)
    return Prepared(
        panel=panel,
        R=R,
        last_bar=last_bar,
        rank=rank,
        cost50=book.cost_of_side(panel, rank, fee=FEE, tail_bps=TAIL_BPS),
        cost25=book.cost_of_side(panel, rank, fee=FEE, tail_bps=VIEW_TAIL_BPS[1]),
        cost10=book.cost_of_side(panel, rank, fee=FEE, tail_bps=VIEW_TAIL_BPS[0]),
        rate_open=rate_open,
        rate_intraday=rate_intraday,
        residuals=book.residual_returns(panel),
    )


def prepare(universe: UniverseData) -> Prepared:
    """`Prepared` from a loaded universe: its `book.Panel` and its funding frames, as they are."""
    return prepare_panel(universe.panel, universe.funding)


# 2. Results


class YearFigure(NamedTuple):
    """One calendar year (UTC) of a series: its days, the sum of its gross and the sum of its net."""

    year: int
    n: int
    gross: float
    net: float


@dataclass(frozen=True, eq=False)
class CellResult:
    """What `score_cell` returns. Every field after `status` and `n_days` is None when `status` is `no-figure`.

    `p` is the registered null (`studentized-block-bootstrap`) and `p_sign` the second null (`book-sign-flip`).
    `null_draws` holds the bootstrap statistics with every NaN replaced by the largest float, which keeps
    `r4.stats.p_value(observed, null_draws)` equal to `p`. `start` is the index of the series' first day in the panel.
    `years` has one row per calendar year of the series. The rolling 365-day window of the study brief is derived from
    the returned daily `net` in the study module (brief 28b2). The views decide nothing: `raw_t` is the t of the
    cell's own net, `twin_raw_t` the t of each twin book's gross less funding, `net_tail25` and `net_tail10` the net
    sum at a slippage tail of 25 and of 10 bps, `turnover` the mean traded notional a day, `mean_held` the mean
    number of coins held, `share_beyond_50` the share of the gross from coins beyond rank 50 or unranked at the
    decision before the day, `long_gross` and `short_gross` the gross of the positive and the negative weights,
    `net_ex_funding_sum` the net sum without funding and `exits` the number of missing-bar exits on the series' days.
    `sign_t` holds the statistics of the sign draws that gave `p_sign` (float64, NaN where a draw gave no figure). It is
    kept for a delay-0 line with a figure only (None for a delay-1 line), for the family-wise view of the study module.
    """

    cell_id: str
    cell: book.Cell
    status: str
    n_days: int
    start: int | None = None
    days: np.ndarray | None = None
    gross: np.ndarray | None = None
    cost: np.ndarray | None = None
    funding: np.ndarray | None = None
    net_ex_funding: np.ndarray | None = None
    net: np.ndarray | None = None
    tested_gross: np.ndarray | None = None
    tested_funding: np.ndarray | None = None
    tested_net: np.ndarray | None = None
    held_per_day: np.ndarray | None = None
    observed: float | None = None
    p: float | None = None
    p_sign: float | None = None
    null_draws: np.ndarray | None = None
    gross_sum: float | None = None
    net_sum: float | None = None
    years: tuple[YearFigure, ...] | None = None
    raw_t: float | None = None
    twin_raw_t: tuple[float | None, ...] | None = None
    net_tail25: float | None = None
    net_tail10: float | None = None
    turnover: float | None = None
    mean_held: float | None = None
    share_beyond_50: float | None = None
    long_gross: float | None = None
    short_gross: float | None = None
    net_ex_funding_sum: float | None = None
    exits: int | None = None
    sign_t: np.ndarray | None = None


@dataclass(frozen=True, eq=False)
class ControlResult:
    """What `score_control` returns: the raw figures of a control. No tested series, no twin and no p."""

    control_id: str
    status: str
    n_days: int
    start: int | None = None
    days: np.ndarray | None = None
    gross: np.ndarray | None = None
    cost: np.ndarray | None = None
    funding: np.ndarray | None = None
    net_ex_funding: np.ndarray | None = None
    net: np.ndarray | None = None
    held_per_day: np.ndarray | None = None
    gross_sum: float | None = None
    net_sum: float | None = None
    years: tuple[YearFigure, ...] | None = None
    raw_t: float | None = None


def _none_if_nan(x: float) -> float | None:
    value = float(x)
    return None if np.isnan(value) else value


def _share(part: float, whole: float) -> float | None:
    """`part / whole`, None when `whole` is zero or either number is not finite."""
    if whole == 0.0 or not np.isfinite(part) or not np.isfinite(whole):
        return None
    return float(part / whole)


def _year_figures(days: np.ndarray, gross: np.ndarray, net: np.ndarray) -> tuple[YearFigure, ...]:
    """Per calendar year (UTC) of `days`: the number of days and the sums of gross and net."""
    years = days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    out: list[YearFigure] = []
    for year in np.unique(years):
        pick = years == year
        out.append(YearFigure(int(year), int(pick.sum()), float(gross[pick].sum()), float(net[pick].sum())))
    return tuple(out)


# 3. One cell


def _cell_books(prep: Prepared, cell: book.Cell) -> tuple[np.ndarray, book.Book, tuple[book.Book, ...]]:
    """The `mom` score of the cell's signal, the cell's book and its twin books, as `book.twin_books` builds them."""
    score = prep.score(cell.signal, cell.L, cell.S)
    cell_book, twins = book.twin_books(
        prep.panel,
        prep.R,
        prep.last_bar,
        score,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        cell=cell,
    )
    return score, cell_book, twins


def _cost_series_at(prep: Prepared, score: np.ndarray, cell: book.Cell, cost: np.ndarray, start: int) -> np.ndarray:
    """The cell's daily cost from `start` on, with another cost array.

    # CHOICE: the cell's book is rebuilt with `book.run_book` on the cell's restricted score and the other cost array,
    # and its `cost` is read. `Book.traded` cannot give this: a rebuild trade pays the cost of the decision day
    # (`delay` days before the fill) and a missing-bar exit pays the cost of the day before the exit, and `traded`
    # sums both, so for a delay of 1 it is not enough. The cost is the same for `mom` and `rev`, so no mirror is built.
    """
    fresh = book.restrict(score, book.stale_lags(cell))
    rebuilt = book.run_book(
        prep.panel,
        prep.R,
        prep.last_bar,
        fresh,
        prep.rank,
        cost,
        prep.rate_open,
        prep.rate_intraday,
        H=cell.H,
        U=cell.U,
        weights=cell.weights,
        delay=cell.delay,
    )
    return rebuilt.cost[start:]


def _no_figure_cell(cell: book.Cell, n_days: int) -> CellResult:
    # CHOICE: a line with no figure carries no array and no view either (the arrays of a series shorter than 30 days
    # are not reported), only its identity, its status and the length of its series.
    return CellResult(cell_id=book.cell_id(cell), cell=cell, status=STATUS_NO_FIGURE, n_days=n_days)


def score_cell(
    prep: Prepared,
    cell: book.Cell,
    *,
    module_seed: int,
    sign_signs: np.ndarray,
    sign_blocks: np.ndarray,
    draws: int = NULL_RESAMPLES,
    start: int | None = None,
) -> CellResult:
    """Score one line: the cell's series, the two nulls, the figures and the views.

    `sign_signs` and `sign_blocks` are the two results of `sign_matrix` (the signs shared by every cell and the block
    index of every day of the panel, rebased to the matrix). `draws` is the number of bootstrap resamples.

    A cell with no invested day, a series shorter than `book.MIN_STAT_DAYS` or a constant tested series gets status
    `no-figure` and every statistic None, never an exception. The delay of the cell is its own: the delay-1 line is
    a separate call. Segment totals are simple sums of the daily series (nothing is compounded).

    `start` is the index of the first day of the series, passed to `book.build_series`. `None` lets the book choose
    (the latest first invested day of the cell and its twins). `score_all` gives a delay-1 line the start of the delay-0
    line of the same cell (study brief, point 8: the delay arm and the baseline use the same days).

    The result of a delay-0 line keeps its sign-draw statistics (`sign_t`) for the family-wise view of the study module.
    """
    if not isinstance(draws, int) or isinstance(draws, bool) or draws < 1:
        raise ValueError("draws must be a positive integer")
    if len(sign_blocks) != len(prep.panel.days):
        raise ValueError("sign_blocks must hold one block index per day of the panel")
    score, cell_book, twins = _cell_books(prep, cell)
    series = book.build_series(cell_book, twins, start=start)
    n_days = len(series.gross)
    if n_days < book.MIN_STAT_DAYS:
        return _no_figure_cell(cell, n_days)
    tested_net = series.tested_net
    tested_gross = series.tested_gross
    tested_funding = series.tested_funding
    assert tested_net is not None and tested_gross is not None and tested_funding is not None
    observed = book.t_stat(tested_net)
    if np.isnan(observed):
        return _no_figure_cell(cell, n_days)

    # The registered null: the slow stationary bootstrap, the one the study brief names.
    rng = book.cell_rng(module_seed, book.cell_id(cell))
    indices = book.bootstrap_indices(n_days, draws, rng, mean_block=NULL_MEAN_BLOCK)
    null = book.t_stat_rows((tested_net - tested_net.mean())[indices])
    p = book.bootstrap_p(tested_net, indices)[0]
    # CHOICE: a NaN statistic counts as at or above the observed one in `book.bootstrap_p`. The runner refuses
    # non-finite draws, so the NaN becomes the largest float, which `p_value` also counts as at or above.
    null_draws = np.where(np.isnan(null), np.finfo(np.float64).max, null).astype(np.float64)
    # CHOICE: the sign draws are computed once, here, with the formula of `book.sign_flip_p` (which returns only its p
    # and cannot be edited), and `p_sign` is read from them by the same rule (`p_value`, a NaN statistic counts as at or
    # above the observed one). A test pins that `book.sign_flip_p` gives the same p.
    blocks = sign_blocks[series.start :]
    if sign_signs.ndim != 2:
        raise ValueError("sign_signs must be 2-D")
    if len(blocks) and (blocks.min() < 0 or blocks.max() >= sign_signs.shape[1]):
        raise ValueError("a block index lies outside the signs matrix")
    sign_observed = book.t_stat(tested_gross - series.cost - tested_funding)
    sign_t = book.t_stat_rows(
        sign_signs[:, blocks] * tested_gross[None, :] - series.cost[None, :] - tested_funding[None, :]
    )
    p_sign = (
        math.nan
        if np.isnan(sign_observed)
        else p_value(float(sign_observed), np.where(np.isnan(sign_t), np.inf, sign_t))
    )

    start = series.start
    days = prep.panel.days[start:]
    gross_sum = float(series.gross.sum())
    net_sum = float(series.net.sum())

    # Views.
    twin_raw_t = tuple(_none_if_nan(book.t_stat(tw.gross[start:] - tw.funding[start:])) for tw in twins)
    net_tail = tuple(
        float((series.gross - _cost_series_at(prep, score, cell, cost, start) - series.funding).sum())
        for cost in (prep.cost25, prep.cost10)
    )
    weights = cell_book.W[start:]
    contribution = weights * np.where(np.isfinite(prep.R), prep.R, 0.0)[start:]
    # CHOICE: the rank of a day's holding is the rank read at the decision before that day's open (the row the cost of
    # an exit uses), so the first row has none. A missing rank counts as beyond rank 50, as the cost table treats it.
    rank_before = np.vstack([np.full((1, prep.rank.shape[1]), np.nan), prep.rank[:-1]])[start:]
    beyond = ~(rank_before <= RANK_TIER_END)
    # CHOICE: the exits are counted on the days of the series, like every other figure of the cell.
    exits = int(cell_book.exits[start:].sum())
    return CellResult(
        cell_id=book.cell_id(cell),
        cell=cell,
        status=STATUS_OK,
        n_days=n_days,
        start=start,
        days=days,
        gross=series.gross,
        cost=series.cost,
        funding=series.funding,
        net_ex_funding=series.net_ex_funding,
        net=series.net,
        tested_gross=tested_gross,
        tested_funding=tested_funding,
        tested_net=tested_net,
        held_per_day=series.held_per_day,
        observed=float(observed),
        p=_none_if_nan(p),
        p_sign=_none_if_nan(p_sign),
        null_draws=null_draws,
        gross_sum=gross_sum,
        net_sum=net_sum,
        years=_year_figures(days, series.gross, series.net),
        raw_t=_none_if_nan(book.t_stat(series.net)),
        twin_raw_t=twin_raw_t,
        net_tail25=net_tail[0],
        net_tail10=net_tail[1],
        turnover=float(cell_book.traded[start:].sum(axis=1).mean()),
        mean_held=float(series.held_per_day.mean()),
        share_beyond_50=_share(float(np.where(beyond, contribution, 0.0).sum()), gross_sum),
        long_gross=float(np.where(weights > 0.0, contribution, 0.0).sum()),
        short_gross=float(np.where(weights < 0.0, contribution, 0.0).sum()),
        net_ex_funding_sum=float(series.net_ex_funding.sum()),
        exits=exits,
        sign_t=sign_t if cell.delay == 0 else None,
    )


# 4. Controls


def _control_book(prep: Prepared, H: int, U: int) -> book.Book:
    """The equal-weight long of the coins with rank at most U and a bar on the decision day, rebuilt every H days."""
    ignored = np.full(prep.panel.open.shape, np.nan, dtype=np.float64)
    return book.run_book(
        prep.panel,
        prep.R,
        prep.last_bar,
        ignored,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        H=H,
        U=U,
        weights="ew",
        delay=0,
    )


def score_control(prep: Prepared, control_id: str) -> ControlResult:
    """Score one control line: `x1-ew-H<H>-U<U>` (nine) or `x1-baseline-flat`.

    The equal-weight controls run `book.run_book(weights="ew", delay=0)` on the same panel, rank, cost and funding
    arrays, with no twin (so no tested series and no p) and the raw t only. The flat baseline is a series of zeros over
    the panel's span, with no t. A control with fewer than `book.MIN_STAT_DAYS` days gets `no-figure`.
    """
    if control_id not in control_ids():
        raise ValueError(f"unknown control {control_id!r}")
    if control_id == BASELINE_FLAT_ID:
        n = len(prep.panel.days)
        zeros = np.zeros(n, dtype=np.float64)
        return ControlResult(
            control_id=control_id,
            status=STATUS_OK,
            n_days=n,
            start=0,
            days=prep.panel.days,
            gross=zeros,
            cost=zeros.copy(),
            funding=zeros.copy(),
            net_ex_funding=zeros.copy(),
            net=zeros.copy(),
            held_per_day=np.zeros(n, dtype=np.int64),
            gross_sum=0.0,
            net_sum=0.0,
            years=_year_figures(prep.panel.days, zeros, zeros),
            raw_t=None,
        )
    match = _CONTROL_RE.fullmatch(control_id)
    assert match is not None
    series = book.build_series(_control_book(prep, int(match.group(1)), int(match.group(2))), ())
    n_days = len(series.gross)
    if n_days < book.MIN_STAT_DAYS:
        return ControlResult(control_id=control_id, status=STATUS_NO_FIGURE, n_days=n_days)
    days = prep.panel.days[series.start :]
    return ControlResult(
        control_id=control_id,
        status=STATUS_OK,
        n_days=n_days,
        start=series.start,
        days=days,
        gross=series.gross,
        cost=series.cost,
        funding=series.funding,
        net_ex_funding=series.net_ex_funding,
        net=series.net,
        held_per_day=series.held_per_day,
        gross_sum=float(series.gross.sum()),
        net_sum=float(series.net.sum()),
        years=_year_figures(days, series.gross, series.net),
        raw_t=_none_if_nan(book.t_stat(series.net)),
    )


# 5. Sign draws, the whole run, the workers


def sign_matrix(panel_days: np.ndarray, sign_seed: int, draws: int = SIGN_DRAWS) -> tuple[np.ndarray, np.ndarray]:
    """One draw of block signs shared by every cell: `(signs, blocks)`.

    `signs` is (draws, number of blocks the panel's days touch) of +1 and -1. `blocks` holds one entry per panel day:
    `book.sign_blocks` rebased to the first block, so `blocks[series.start:]` indexes the columns of `signs`.

    # CHOICE: the generator call is the one `calibrate_x1.compute_combo` uses (`random < 0.5` gives -1), on a generator
    # seeded by `[sign_seed]` alone.
    """
    if not isinstance(draws, int) or isinstance(draws, bool) or draws < 1:
        raise ValueError("draws must be a positive integer")
    all_blocks = book.sign_blocks(panel_days)
    first = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first + 1
    rng = np.random.default_rng([sign_seed])
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
    return signs, all_blocks - first


def worker_count() -> int:
    """The number of worker processes: the environment variable `X1_WORKERS` (a positive integer without a sign or
    leading zero, at most 6), default 1. Anything else is a ValueError. No result depends on it."""
    raw = os.environ.get(WORKERS_ENV)
    if raw is None:
        return 1
    if not _WORKERS_RE.fullmatch(raw):
        raise ValueError(f"{WORKERS_ENV} must be a positive integer, got {raw!r}")
    count = int(raw)
    if count > MAX_WORKERS:
        raise ValueError(f"{WORKERS_ENV} must be at most {MAX_WORKERS}, got {count}")
    return count


_WORKER: dict[str, Any] = {}

# A task is one or two lines scored in order by one process: (index in the input, line or control id) pairs. A delay-1
# line that follows its delay-0 line in a task is scored from the day the delay-0 line starts.
Task = tuple[tuple[int, book.Cell | str], ...]


def _run_task(
    prep: Prepared,
    task: Task,
    signs: np.ndarray,
    blocks: np.ndarray,
    module_seed: int,
    draws: int,
) -> list[tuple[int, CellResult | ControlResult]]:
    out: list[tuple[int, CellResult | ControlResult]] = []
    for position, (index, item) in enumerate(task):
        if isinstance(item, str):
            out.append((index, score_control(prep, item)))
            continue
        start: int | None = None
        if position > 0 and item.delay == 1:
            earlier = out[-1][1]
            if isinstance(earlier, CellResult) and earlier.status == STATUS_OK:
                start = earlier.start
        out.append(
            (
                index,
                score_cell(
                    prep, item, module_seed=module_seed, sign_signs=signs, sign_blocks=blocks, draws=draws, start=start
                ),
            )
        )
    return out


def _single_thread_environment() -> None:
    for name in THREAD_VARS:
        os.environ[name] = "1"


def _init_worker(prep: Prepared, signs: np.ndarray, blocks: np.ndarray, module_seed: int, draws: int) -> None:
    _single_thread_environment()
    _WORKER.update(prep=prep, signs=signs, blocks=blocks, module_seed=module_seed, draws=draws)


def _worker_task(task: Task) -> list[tuple[int, CellResult | ControlResult]]:
    return _run_task(
        _WORKER["prep"], task, _WORKER["signs"], _WORKER["blocks"], _WORKER["module_seed"], _WORKER["draws"]
    )


@contextlib.contextmanager
def _threads_pinned() -> Iterator[None]:
    """Set the three thread variables to 1 in this process for the life of a pool, so that the spawned workers read
    them when their numeric libraries load (the initializer sets them too, but a worker imports numpy first)."""
    saved = {name: os.environ.get(name) for name in THREAD_VARS}
    _single_thread_environment()
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _worker_prep(prep: Prepared) -> Prepared:
    """`prep` with an empty score cache: the parent's cache is never sent to a worker."""
    return replace(prep, scores={})


def _plan_tasks(lines: Sequence[book.Cell], controls: Sequence[str]) -> list[Task]:
    """The tasks of a run, ordered by `(signal, L, S)` of their first line (controls last), then by input position.

    Each delay-1 line whose delay-0 line of the same cell is also in `lines` forms one task with it, the delay-0 line
    first. Any other line is a task of its own.
    """
    partner: dict[int, int] = {}
    claimed: set[int] = set()
    first_of: dict[str, list[int]] = {}
    for i, cell in enumerate(lines):
        if cell.delay == 0:
            first_of.setdefault(book.cell_id(cell), []).append(i)
    for i, cell in enumerate(lines):
        if cell.delay != 1:
            continue
        for j in first_of.get(book.cell_id(replace(cell, delay=0)), []):
            if j not in claimed:
                partner[i] = j
                claimed.add(j)
                break
    tasks: list[Task] = []
    for i, cell in enumerate(lines):
        if i in claimed:
            continue
        if i in partner:
            tasks.append(((partner[i], lines[partner[i]]), (i, cell)))
        else:
            tasks.append(((i, cell),))

    def key(task: Task) -> tuple[str, int, int, int]:
        index, cell = task[0]
        assert not isinstance(cell, str)
        return (cell.signal, cell.L, cell.S, index)

    ordered = sorted(tasks, key=key)
    ordered.extend(((len(lines) + k, name),) for k, name in enumerate(controls))
    return ordered


def score_all(
    prep: Prepared,
    lines: Sequence[book.Cell],
    controls: Sequence[str],
    *,
    module_seed: int,
    sign_seed: int,
    workers: int,
    draws: int = NULL_RESAMPLES,
    sign_draws: int = SIGN_DRAWS,
) -> list[CellResult | ControlResult]:
    """Score every line, then every control, and return the results in that order.

    A delay-1 line is scored from the first day of the delay-0 line of the same cell (point 8 of the study brief: the
    delay arm and the baseline use the same days), so the two lines are one task and the delay-0 line goes first. When
    that line has no figure, or is not among `lines`, the delay-1 line starts on its own day.

    One worker runs in this process. More workers run in a spawned pool that receives a copy of `prep` with an empty
    score cache and the sign matrix once, through the initializer, with the numeric libraries set to one thread, and
    reads no file. The tasks run in order of `(signal, L, S)` so that a worker's score cache is reused (controls
    last), and each result goes back to the position of its line, so no result depends on the number of workers.
    """
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be an integer from 1 to {MAX_WORKERS}")
    signs, blocks = sign_matrix(prep.panel.days, sign_seed, sign_draws)
    tasks = _plan_tasks(lines, controls)
    total = len(lines) + len(controls)
    results: list[CellResult | ControlResult | None] = [None] * total
    if workers == 1 or len(tasks) <= 1:
        done = [pair for task in tasks for pair in _run_task(prep, task, signs, blocks, module_seed, draws)]
    else:
        # CHOICE: spawn, as `studies/m1_atlas.py` does (this process may hold numeric library threads), and a chunk of
        # consecutive tasks per worker so that a run of cells with one score is scored by one worker.
        chunk = max(1, -(-len(tasks) // (workers * 4)))
        with (
            _threads_pinned(),
            ProcessPoolExecutor(
                max_workers=workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_worker,
                initargs=(_worker_prep(prep), signs, blocks, module_seed, draws),
            ) as pool,
        ):
            done = [pair for chunk_done in pool.map(_worker_task, tasks, chunksize=chunk) for pair in chunk_done]
    for index, result in done:
        results[index] = result
    assert all(r is not None for r in results)
    return [r for r in results if r is not None]


_MAP_WORKER: dict[str, Any] = {}


def _init_map_worker(prep: Prepared) -> None:
    _single_thread_environment()
    _MAP_WORKER.update(prep=prep)


def _map_task(call: tuple[Any, Any]) -> Any:
    function, task = call
    return function(_MAP_WORKER["prep"], task)


def map_prepared(prep: Prepared, function: Any, tasks: Sequence[Any], workers: int) -> list[Any]:
    """`[function(prep, task) for task in tasks]`, in the order of `tasks`, on `workers` processes.

    `function` must be defined at the top level of a module (it is sent by name to a spawned worker). One worker runs in
    this process. More workers run in a spawned pool that receives a copy of `prep` with an empty score cache once,
    through the initializer, with the numeric libraries set to one thread, as `score_all` does. Consecutive tasks go to
    one worker, so a run of tasks on one score reuses its cache. The result of a task must not depend on which process
    runs it, so the list is the same for any number of workers.
    """
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be an integer from 1 to {MAX_WORKERS}")
    if workers == 1 or len(tasks) <= 1:
        return [function(prep, task) for task in tasks]
    chunk = max(1, -(-len(tasks) // (workers * 4)))
    with (
        _threads_pinned(),
        ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_map_worker,
            initargs=(_worker_prep(prep),),
        ) as pool,
    ):
        return list(pool.map(_map_task, [(function, task) for task in tasks], chunksize=chunk))


# 6. The causal wrapper

_PRICE_FIELDS = ("open", "high", "low", "close")
_VOLUME_FIELDS = ("volume", "quoteVolume")
_FUNDING_HOURS_MS = 8 * 3_600_000
# The settlements of 08:00 and 16:00 carry these offsets in the frame's funding frames (the 00:00 settlement stays
# exact), so that the hour rounding of `book.funding_arrays` runs.
_FUNDING_OFFSETS_MS = (123, 456)


def causal_frame(
    n_days: int = CAUSAL_DAYS,
    n_coins: int = CAUSAL_COINS,
    seed: int = CAUSAL_SEED,
    n_partial: int = CAUSAL_PARTIAL,
    n_gaps: int = CAUSAL_GAPS,
    gap_from: int = CAUSAL_GAP_FROM,
) -> pd.DataFrame:
    """A wide frame of synthetic daily bars for the look-ahead check, one row per day (index 0 to n_days - 1).

    Column `dayTime` (ms, never altered by the check) and, for coin i, `open_i`, `high_i`, `low_i`, `close_i`,
    `volume_i`, `quoteVolume_i`, `funding_i` (the settlements of 08:00 and 16:00 of the day, summed, which
    `_panel_and_funding` splits in two halves at 08:00:00.123 and 16:00:00.456) and `fundingOpen_i` (the settlement of
    00:00, exact), which is zero or a rate. The coins are the BTC column of a panel of
    `synth.make_panel` (kind `independent`, shape `explore`) and others of it, some of which start or end inside
    the frame, and a few bars inside lives are absent, so that the missing-bar rules run. A missing bar holds NaN in its
    six fields and zero funding.

    # CHOICE: the settlement of 00:00 gets its own column `fundingOpen_i`, so that both funding arrays of
    # `book.funding_arrays` are exercised. The brief names one funding column per coin.
    """
    if n_days < 100 or n_coins < 12:
        raise ValueError("the frame needs at least 100 days and 12 coins")
    rng = np.random.default_rng(seed)
    panel = synth.make_panel(rng, "independent", "explore").panel
    if n_days > len(panel.days):
        raise ValueError("n_days exceeds the synthetic panel")
    count = np.isfinite(panel.open[:n_days]).sum(axis=0)
    full = [j for j in range(1, len(panel.symbols)) if count[j] == n_days]
    part = [j for j in range(1, len(panel.symbols)) if 120 <= count[j] < n_days - 20]
    n_part = n_partial
    chosen = [
        0,
        *rng.choice(full, size=n_coins - 1 - n_part, replace=False).tolist(),
        *rng.choice(part, size=n_part, replace=False).tolist(),
    ]
    columns: dict[str, np.ndarray] = {"dayTime": panel.days[:n_days].copy()}
    fields = (
        ("open", panel.open),
        ("high", panel.high),
        ("low", panel.low),
        ("close", panel.close),
        ("volume", panel.volume),
        ("quoteVolume", panel.quote_volume),
    )
    gaps = np.zeros((n_days, n_coins), dtype=bool)
    for _ in range(n_gaps):
        gaps[int(rng.integers(gap_from, n_days - 5)), int(rng.integers(1, n_coins))] = True
    for i, j in enumerate(chosen):
        present = np.isfinite(panel.open[:n_days, j]) & ~gaps[:, i]
        for name, arr in fields:
            columns[f"{name}_{i}"] = np.where(present, arr[:n_days, j], np.nan)
        settled = rng.normal(0.0001, 0.0003, size=(n_days, 3))
        columns[f"fundingOpen_{i}"] = np.where(present, settled[:, 0], 0.0)
        columns[f"funding_{i}"] = np.where(present, settled[:, 1] + settled[:, 2], 0.0)
    return pd.DataFrame(columns)


def _frame_coins(frame: pd.DataFrame) -> int:
    n = 0
    while f"open_{n}" in frame.columns:
        n += 1
    if n == 0:
        raise ValueError("the frame holds no coin column open_0")
    return n


def _panel_and_funding(frame: pd.DataFrame) -> tuple[book.Panel, dict[str, pd.DataFrame]]:
    """The `book.Panel` and the funding frames of a wide frame of `causal_frame`'s columns.

    # CHOICE: a coin-day whose six fields are not all finite, whose price is not positive or whose volume is negative
    # is a missing bar (NaN in all six fields), not a price clipped to 1e-9: the check alters later rows into such
    # values.
    """
    n = _frame_coins(frame)
    days = np.asarray(frame["dayTime"], dtype=np.int64)
    symbols = synth.symbol_names(n)
    shape = (len(days), n)
    raw = {
        name: np.column_stack([np.asarray(frame[f"{name}_{i}"], dtype=np.float64) for i in range(n)])
        for name in (*_PRICE_FIELDS, *_VOLUME_FIELDS)
    }
    valid = np.ones(shape, dtype=bool)
    for name in _PRICE_FIELDS:
        with np.errstate(invalid="ignore"):
            valid &= np.isfinite(raw[name]) & (raw[name] > 0.0)
    for name in _VOLUME_FIELDS:
        with np.errstate(invalid="ignore"):
            valid &= np.isfinite(raw[name]) & (raw[name] >= 0.0)

    def keep(name: str) -> np.ndarray:
        return np.where(valid, raw[name], np.nan)

    panel = book.Panel(
        days=days,
        symbols=symbols,
        open=keep("open"),
        high=keep("high"),
        low=keep("low"),
        close=keep("close"),
        volume=keep("volume"),
        quote_volume=keep("quoteVolume"),
    )
    funding: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(symbols):
        opening = np.nan_to_num(
            np.asarray(frame[f"fundingOpen_{i}"], dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0
        )
        later = np.nan_to_num(np.asarray(frame[f"funding_{i}"], dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
        funding[symbol] = pd.DataFrame(
            {
                "time": np.concatenate(
                    [
                        days,
                        days + _FUNDING_HOURS_MS + _FUNDING_OFFSETS_MS[0],
                        days + 2 * _FUNDING_HOURS_MS + _FUNDING_OFFSETS_MS[1],
                    ]
                ),
                "rate": np.concatenate([opening, later / 2.0, later / 2.0]),
            }
        )
    return panel, funding


def _reported(x: np.ndarray) -> np.ndarray:
    """A daily figure on the row that reports it: the figure of day d on row d + `REPORT_LAG`, NaN before."""
    out = np.full(len(x), np.nan, dtype=np.float64)
    out[REPORT_LAG:] = np.asarray(x, dtype=np.float64)[: len(x) - REPORT_LAG]
    return out


def build_cell_case(frame: pd.DataFrame, cell: book.Cell) -> pd.DataFrame:
    """One row per day with what the cell's book knows at that day, for `causality.check_causal`.

    The panel and the funding frames come from the wide frame, and the rows run the same functions as `score_cell`
    (`prepare_panel`, `Prepared.score`, `book.twin_books`, `book.build_series`, here with `start=0` so that every day
    has a row). Columns: `score_<i>` (the cell's signal at the close of the day, none for an equal-weight cell),
    `target_<i>` (the weights decided at the close of the day, mirrored for `rev`, before the fill-day bar check),
    `rank_<i>` (the volume rank read at that decision, which sets the universe and the cost) and
    `gross`, `cost`, `funding`, `net`, `exits` and `tested_net` (not for an equal-weight cell), which are daily
    figures of the book.

    The figure of day d needs the open of day d + 1 (the return of a held coin is open to open, and whether the coin
    still has a bar, which sets its missing-bar exit and its cost, is read at that open). The first row that holds
    everything it needs is the row of day d + 1, so the daily figures are reported with a lag of one row
    (`REPORT_LAG`, NaN on row 0). The scores and the target weights need only the close of their own day and have no
    lag. With no lag the last row of a truncated frame holds the close-to-open return of a day that the full frame
    prices open to open, and the check fails: one is the smallest lag that passes.
    """
    panel, funding = _panel_and_funding(frame)
    prep = prepare_panel(panel, funding)
    n = len(panel.symbols)
    bar = book.has_bar(panel)
    out: dict[str, np.ndarray] = {}
    if cell.weights == "ew":
        cell_book = _control_book(prep, cell.H, cell.U)
        twins: tuple[book.Book, ...] = ()
        target = book.target_weights(np.full(panel.open.shape, np.nan), prep.rank, bar, U=cell.U, weights=cell.weights)
    else:
        score, cell_book, twins = _cell_books(prep, cell)
        fresh = book.restrict(score, book.stale_lags(cell))
        target = book.target_weights(fresh, prep.rank, bar, U=cell.U, weights=cell.weights)
        if cell.direction == "rev":
            target = -target
        for i in range(n):
            out[f"score_{i}"] = score[:, i]
    for i in range(n):
        out[f"target_{i}"] = target[:, i]
        out[f"rank_{i}"] = prep.rank[:, i]
    series = book.build_series(cell_book, twins, start=0)
    out["gross"] = _reported(series.gross)
    out["cost"] = _reported(series.cost)
    out["funding"] = _reported(series.funding)
    out["net"] = _reported(series.net)
    out["exits"] = _reported(cell_book.exits.astype(np.float64))
    if series.tested_net is not None:
        out["tested_net"] = _reported(series.tested_net)
    return pd.DataFrame(out, index=pd.RangeIndex(len(frame)))


def causal_cases() -> list[causality.CausalCase]:
    """Eight look-ahead cases: on one `causal_frame` of 14 coins each of the three signals, `rev`, H = 7 with `rk`,
    delay 1 and an equal-weight control, and on a frame of 40 coins one case where U = 30 binds. The cells are small
    (L 3 or 14, S 0 or 1, H 1 or 7, U 30).

    Two limits, stated once. The check alters the rows from each of three cuts on and compares the earlier rows, so a
    dependence on a row that no cut separates from the rows it feeds is not seen. And the altered rows turn prices
    non-positive and so into missing bars, which is not the regime of real bars: a look-ahead that only real bars
    trigger is not exercised.
    """
    frame = causal_frame()
    wide = causal_frame(n_coins=CAUSAL_WIDE_COINS, n_partial=CAUSAL_WIDE_PARTIAL)
    cells = (
        ("x1-causal-ret-mom", book.Cell("ret", 3, 0, "mom", 1, 30, "q5", 0)),
        ("x1-causal-res-mom", book.Cell("res", 3, 1, "mom", 1, 30, "q5", 0)),
        ("x1-causal-high-mom", book.Cell("high", 14, 0, "mom", 1, 30, "q5", 0)),
        ("x1-causal-ret-rev", book.Cell("ret", 14, 1, "rev", 1, 30, "q5", 0)),
        ("x1-causal-ret-h7-rk", book.Cell("ret", 3, 0, "mom", 7, 30, "rk", 0)),
        ("x1-causal-ret-delay1", book.Cell("ret", 3, 1, "mom", 1, 30, "q5", 1)),
        ("x1-causal-ew-h7", book.Cell("ret", 1, 0, "mom", 7, 30, "ew", 0)),
    )
    cases = [
        causality.CausalCase(name, lambda f, c=cell: build_cell_case(f, c), frame)  # type: ignore[misc]
        for name, cell in cells
    ]
    binding = book.Cell("ret", 3, 0, "mom", 1, 30, "q5", 0)
    cases.append(
        causality.CausalCase("x1-causal-ret-u30-of-40", lambda f, c=binding: build_cell_case(f, c), wide)  # type: ignore[misc]
    )
    return cases
