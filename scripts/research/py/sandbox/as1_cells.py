"""The book part of the cell engine of study AS1: one scored book line, the nine controls and the run. SANDBOX,
exploration, no claim.

The specification is the study brief `briefs/AS1-activity-states-draft7.md` ("The grid", "Candidates, twin books and the
carrier", "Costs, funding, pass wording", "Engine parts") and build brief 62e. An AS1 line is X1's book with the AS1
score matrix: `score_book_cell` does what `x1_cells.score_cell` does (the same series builder `book.twin_books` and
`book.build_series`, the same two nulls, the same views, the same no-figure rules) with these differences only: the
score matrix is `as1_features.signal_matrix`, the cell handed to the book is the carrier of `as1_declaration.carrier`
(a `book.Cell` of signal `res`), and the identity of the line, and so the key of its random generator, is
`as1_declaration.line_id`. It is `xs2_cells.py` with the AS1 score matrices and one change that matters: the carrier is
`res`, not `placebo`.

The carrier guard (gate 290, question 4): `x1_cells.Prepared.score` and `book.signal` CAN compute a `res` score, so
nothing here may ever compute or use the score of the carrier. The carrier sets the stale lags only (the 60 days of
`book.stale_lags` for `res`). This module hands no carrier to any `x1_cells` function that takes a `book.Cell`: the only
functions of `x1_cells` it calls are `prepare_panel`, `score_control` and `sign_matrix`, and it never calls
`book.signal` or `book.residual_returns`. It never computes a score: it is handed the matrices. The residual matrix that
`x1_cells.prepare_panel` computes is held and never read.

The module reads no file, no pull and no network, and prints nothing. It re-implements no statistic, no book rule, no
bootstrap and no signal. Where X1's logic sits in an underscore helper of `x1_cells.py` the helper is copied here with a
`# CHOICE:` and tied to the original by a test (`tests/test_sandbox_as1_cells.py`). The module holds no seed and no seed
default: `module_seed` and `sign_seed` are required keyword arguments, and the study module passes
`as1_declaration.MODULE_SEED` and `as1_declaration.SIGN_SEED`.

Segment totals are simple sums of daily simple returns on capital 1. Nothing is compounded.

`CellResult.cell` is the carrier (a `book.Cell` of signal `res`), not the AS1 line. An `avol` line, an `ats` line and a
`vret` line with equal other fields have the same carrier, so an artifact writer must read `CellResult.cell_id` (the AS1
line id) and never `cell`. Every key of this module is the line id of `as1_declaration.line_id`, never the carrier or
its id.

Memory: a run holds every matrix of `as1_features.scores_from_activity` at its defaults, which is 13 pairs of a signal
and a lookback (5 + 5 + 3), `N_MATRICES` = 13. Each worker holds all 13: 13 x 1,827 days x 390 coins x 8 bytes =
74,103,120 bytes for a panel of 1,827 days by 390 coins. The residual matrix that `x1_cells.prepare_panel` holds is one
more such array and is not counted.
"""

from __future__ import annotations

import contextlib
import math
import multiprocessing
import os
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from r4.stats import p_value
from sandbox import EXPLORE_END_MS, book, x1_cells
from sandbox import as1_declaration as decl
from sandbox.as1_features import ActivityScores, signal_matrix
from sandbox.x1_cells import (
    MAX_WORKERS,
    STATUS_NO_FIGURE,
    STATUS_OK,
    THREAD_VARS,
    CellResult,
    ControlResult,
    Prepared,
    YearFigure,
)

# The nine controls: the eight equal-weight ids and the flat baseline, in the order of `as1_declaration.control_ids()`.
CONTROL_IDS = decl.control_ids()
# CHOICE: AS1 has 13 (signal, L) matrices (5 + 5 + 3), not `len(decl.SIGNALS) * len(decl.LOOKBACKS)` as XS2's formula
# would give, because `vret` has three lookbacks and `as1_declaration` has no `LOOKBACKS`. The number of matrices a run
# holds and ships to every worker.
N_MATRICES = sum(len(lookbacks) for lookbacks in decl.LOOKBACKS_BY_SIGNAL.values())

_EQW_PREFIX = "as1-eqw-"
_X1_EQW_FORM = "x1-ew-H{H}-U{U}"

__all__ = [
    "CONTROL_IDS",
    "N_MATRICES",
    "AS1Prepared",
    "Task",
    "check_shared_constants",
    "plan_tasks",
    "prepare_as1",
    "score_all",
    "score_book_cell",
    "score_control",
]


# 1. Prepared


def check_shared_constants() -> None:
    """Refuse a run when X1's cost, tail or null constants (which `x1_cells.prepare_panel` and the two nulls read) are
    not the constants of AS1's declaration. A ValueError names the first that differs."""
    pairs = (
        ("FEE", x1_cells.FEE, decl.FEE),
        ("TAIL_BPS", x1_cells.TAIL_BPS, decl.TAIL_BPS),
        ("VIEW_TAIL_BPS", tuple(x1_cells.VIEW_TAIL_BPS), tuple(decl.VIEW_TAIL_BPS)),
        ("NULL_MEAN_BLOCK", x1_cells.NULL_MEAN_BLOCK, decl.NULL_MEAN_BLOCK),
        ("NULL_RESAMPLES", x1_cells.NULL_RESAMPLES, decl.NULL_RESAMPLES),
        ("SIGN_DRAWS", x1_cells.SIGN_DRAWS, decl.SIGN_DRAWS),
    )
    for name, theirs, ours in pairs:
        if theirs != ours:
            raise ValueError(f"x1_cells.{name} is {theirs!r} but the AS1 declaration says {ours!r}")


@dataclass(frozen=True, eq=False)
class AS1Prepared:
    """What every line of one run shares: X1's `Prepared` (panel, returns, ranks, costs at the declared fee and tails,
    funding arrays) and the AS1 score matrices.

    The score cache of `base` is never used here (a score is read from `scores`), and a worker receives `scores` once.
    """

    base: Prepared
    scores: ActivityScores

    @property
    def panel(self) -> book.Panel:
        """The panel of the run."""
        return self.base.panel

    def __reduce__(self) -> tuple[Any, tuple[Any, ...]]:
        # CHOICE: `as1_features.ActivityScores` holds its matrices in a `MappingProxyType`, which cannot be pickled,
        # and a spawn worker receives `AS1Prepared` through its initializer. The state sent is the plain dict of the
        # matrices and the proxy is rebuilt on the other side (`as1_features.py` stays as it is). `ActivityScores` has
        # no second field, so nothing else is sent. As `xs2_cells.XS2Prepared.__reduce__`.
        return (_rebuild_prepared, (self.base, dict(self.scores.matrices)))


def _rebuild_prepared(base: Prepared, matrices: dict[tuple[str, int], np.ndarray]) -> AS1Prepared:
    return AS1Prepared(base=base, scores=ActivityScores(MappingProxyType(matrices)))


def _check_same_panel(panel: book.Panel, scores_panel: book.Panel) -> None:
    """Refuse a `scores_panel` whose symbols or days are not those of `panel`, naming the first difference."""
    if panel.symbols != scores_panel.symbols:
        if len(panel.symbols) != len(scores_panel.symbols):
            detail = f"{len(scores_panel.symbols)} symbols against {len(panel.symbols)}"
        else:
            at = next(i for i, (a, b) in enumerate(zip(panel.symbols, scores_panel.symbols, strict=True)) if a != b)
            detail = f"column {at} is {scores_panel.symbols[at]!r} against {panel.symbols[at]!r}"
        raise ValueError(f"the scores were built on another panel: the symbols differ ({detail})")
    if not np.array_equal(panel.days, scores_panel.days):
        if len(panel.days) != len(scores_panel.days):
            detail = f"{len(scores_panel.days)} days against {len(panel.days)}"
        else:
            at = int(np.flatnonzero(panel.days != scores_panel.days)[0])
            detail = f"row {at} is {int(scores_panel.days[at])} against {int(panel.days[at])}"
        raise ValueError(f"the scores were built on another panel: the days differ ({detail})")


def prepare_as1(
    panel: book.Panel, funding: Mapping[str, pd.DataFrame], scores: ActivityScores, *, scores_panel: book.Panel
) -> AS1Prepared:
    """`AS1Prepared` from a panel, one funding frame (`time`, `rate`) per symbol and the AS1 scores.

    `scores_panel` is the panel the scores were built on (the panel given to `as1_features.scores_from_activity`). An
    `ActivityScores` holds only its matrices, neither days nor symbols, so the caller names the panel and it is compared
    with `panel`.

    Refused with a ValueError: a `scores_panel` whose symbols or days differ from the panel's (the message names the
    difference), a panel whose last day is at or after 2025-01-01 (the sealed span is not read), a score matrix whose
    shape is not the panel's or whose dtype is not float64, and X1 constants that differ from the declaration's
    (`check_shared_constants`). Every `(signal, L)` pair the scores hold is accepted, declared or not (the calibration
    computes corner lookbacks): which lines may be scored is decided by `AS1Cell`, not here.

    `x1_cells.prepare_panel` also computes the residual matrix of the panel (it needs a `BTCUSDT` column). No AS1 line
    reads it.

    # CHOICE: `ActivityScores` carries no panel (`as1_features.py` stays as it is), so the panel the scores were built
    # on is a required keyword, as `xs2_cells.prepare_xs2` does.
    """
    if int(panel.days[-1]) >= EXPLORE_END_MS:
        raise ValueError("the panel reaches 2025-01-01 or later: the sealed span is not read")
    _check_same_panel(panel, scores_panel)
    check_shared_constants()
    shape = panel.open.shape
    for key, matrix in scores.matrices.items():
        if not isinstance(matrix, np.ndarray) or matrix.dtype != np.float64 or matrix.shape != shape:
            raise ValueError(f"the score {key} must be a float64 array of shape {shape}")
    return AS1Prepared(base=x1_cells.prepare_panel(panel, funding), scores=scores)


# 2. One cell


def _none_if_nan(x: float) -> float | None:
    # CHOICE: copy of `x1_cells._none_if_nan` (an underscore name is not imported). A test pins it.
    value = float(x)
    return None if np.isnan(value) else value


def _share(part: float, whole: float) -> float | None:
    """`part / whole`, None when `whole` is zero or either number is not finite.

    # CHOICE: copy of `x1_cells._share`. A test pins it.
    """
    if whole == 0.0 or not np.isfinite(part) or not np.isfinite(whole):
        return None
    return float(part / whole)


def _year_figures(days: np.ndarray, gross: np.ndarray, net: np.ndarray) -> tuple[YearFigure, ...]:
    """Per calendar year (UTC) of `days`: the number of days and the sums of gross and net.

    # CHOICE: copy of `x1_cells._year_figures`. A test pins it.
    """
    years = days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    out: list[YearFigure] = []
    for year in np.unique(years):
        pick = years == year
        out.append(YearFigure(int(year), int(pick.sum()), float(gross[pick].sum()), float(net[pick].sum())))
    return tuple(out)


def _cell_books(
    base: Prepared, score: np.ndarray, carrier: book.Cell
) -> tuple[np.ndarray, book.Book, tuple[book.Book, ...]]:
    """The score, the cell's book and its twin books, as `book.twin_books` builds them for the carrier cell.

    # CHOICE: copy of `x1_cells._cell_books`, which reads the score from `Prepared.score` (a `ret`, `res` or `high`
    # signal). Here the score is the AS1 matrix, so it is handed in, and `Prepared.score` is never called. The carrier
    # is a `res` cell whose own score is never computed: `book.twin_books` reads the cell only through its stale lags,
    # H, U, weights, delay and direction. A test pins the result against X1's.
    """
    cell_book, twins = book.twin_books(
        base.panel,
        base.R,
        base.last_bar,
        score,
        base.rank,
        base.cost50,
        base.rate_open,
        base.rate_intraday,
        cell=carrier,
    )
    return score, cell_book, twins


def _cost_series_at(base: Prepared, score: np.ndarray, carrier: book.Cell, cost: np.ndarray, start: int) -> np.ndarray:
    """The cell's daily cost from `start` on, with another cost array.

    # CHOICE: copy of `x1_cells._cost_series_at` with the carrier as the cell. The cell's book is rebuilt with
    # `book.run_book` on the cell's restricted score and the other cost array, and its `cost` is read (the cost is the
    # same for `mom` and `rev`, so no mirror is built). A test pins it against X1's.
    """
    fresh = book.restrict(score, book.stale_lags(carrier))
    rebuilt = book.run_book(
        base.panel,
        base.R,
        base.last_bar,
        fresh,
        base.rank,
        cost,
        base.rate_open,
        base.rate_intraday,
        H=carrier.H,
        U=carrier.U,
        weights=carrier.weights,
        delay=carrier.delay,
    )
    return rebuilt.cost[start:]


def _no_figure_cell(cell_id: str, carrier: book.Cell, n_days: int) -> CellResult:
    # CHOICE: as X1's `_no_figure_cell` (which takes the cell and derives its id): a line with no figure carries no
    # array and no view, only its identity (the AS1 line id and the carrier), its status and the length of its series.
    return CellResult(cell_id=cell_id, cell=carrier, status=STATUS_NO_FIGURE, n_days=n_days)


def score_book_cell(
    prep: AS1Prepared,
    cell: decl.AS1Cell,
    *,
    module_seed: int,
    sign_signs: np.ndarray,
    sign_blocks: np.ndarray,
    draws: int = decl.NULL_RESAMPLES,
    start: int | None = None,
) -> CellResult:
    """Score one AS1 line: the cell's series, the two nulls, the figures and the views.

    It is `x1_cells.score_cell` with the AS1 score matrix. The `cell` field of the result is the CARRIER `book.Cell`
    (signal `res`, S = 0) that the book ran with, and the AS1 identity of the line is `cell_id`
    (`as1_declaration.line_id`, the `as1-<signal>-L<L>-<direction>-H<H>-U<U>-<weights>-d<delay>` form). An `avol`, an
    `ats` and a `vret` line with equal other fields have the same carrier, so an artifact writer must read the id and
    not `cell`. The key of the cell's generator is `book.cell_rng(module_seed, cell_id)`. The callers pass `MODULE_SEED`
    and `SIGN_SEED` of `as1_declaration`.

    `sign_signs` and `sign_blocks` are the two results of `x1_cells.sign_matrix`. `draws` is the number of bootstrap
    resamples. A line with no invested day, a series shorter than `book.MIN_STAT_DAYS`, a constant tested series or an
    all-NaN score gets status `no-figure` and every statistic None, never an exception. A line whose `(signal, L)`
    matrix was not computed raises the ValueError of `as1_features.signal_matrix`. `start` is the index of the first day
    of the series (`score_all` gives a delay-1 line the start of the delay-0 line of the same cell).
    """
    if not isinstance(draws, int) or isinstance(draws, bool) or draws < 1:
        raise ValueError("draws must be a positive integer")
    base = prep.base
    if len(sign_blocks) != len(base.panel.days):
        raise ValueError("sign_blocks must hold one block index per day of the panel")
    cell_id = decl.line_id(cell)
    carrier = decl.carrier(cell)
    score, cell_book, twins = _cell_books(base, signal_matrix(prep.scores, cell.signal, cell.L), carrier)
    series = book.build_series(cell_book, twins, start=start)
    n_days = len(series.gross)
    if n_days < book.MIN_STAT_DAYS:
        return _no_figure_cell(cell_id, carrier, n_days)
    tested_net = series.tested_net
    tested_gross = series.tested_gross
    tested_funding = series.tested_funding
    assert tested_net is not None and tested_gross is not None and tested_funding is not None
    observed = book.t_stat(tested_net)
    if np.isnan(observed):
        return _no_figure_cell(cell_id, carrier, n_days)

    # The registered null: the slow stationary bootstrap, as X1 runs it, on the generator of the AS1 line id.
    rng = book.cell_rng(module_seed, cell_id)
    indices = book.bootstrap_indices(n_days, draws, rng, mean_block=decl.NULL_MEAN_BLOCK)
    null = book.t_stat_rows((tested_net - tested_net.mean())[indices])
    p = book.bootstrap_p(tested_net, indices)[0]
    # CHOICE: as X1: a NaN statistic becomes the largest float, which `p_value` also counts as at or above.
    null_draws = np.where(np.isnan(null), np.finfo(np.float64).max, null).astype(np.float64)
    # CHOICE: as X1: the sign draws are computed here with the formula of `book.sign_flip_p`, and `p_sign` is read from
    # them by `p_value` (a NaN statistic counts as at or above the observed one).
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

    first = series.start
    days = base.panel.days[first:]
    gross_sum = float(series.gross.sum())
    net_sum = float(series.net.sum())

    # Views.
    twin_raw_t = tuple(_none_if_nan(book.t_stat(tw.gross[first:] - tw.funding[first:])) for tw in twins)
    net_tail = tuple(
        float((series.gross - _cost_series_at(base, score, carrier, cost, first) - series.funding).sum())
        for cost in (base.cost25, base.cost10)
    )
    weights = cell_book.W[first:]
    contribution = weights * np.where(np.isfinite(base.R), base.R, 0.0)[first:]
    # CHOICE: as X1: the rank of a day's holding is the rank read at the decision before that day's open, so the first
    # row has none, and a missing rank counts as beyond rank 50.
    rank_before = np.vstack([np.full((1, base.rank.shape[1]), np.nan), base.rank[:-1]])[first:]
    beyond = ~(rank_before <= x1_cells.RANK_TIER_END)
    exits = int(cell_book.exits[first:].sum())
    return CellResult(
        cell_id=cell_id,
        cell=carrier,
        status=STATUS_OK,
        n_days=n_days,
        start=first,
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
        turnover=float(cell_book.traded[first:].sum(axis=1).mean()),
        mean_held=float(series.held_per_day.mean()),
        share_beyond_50=_share(float(np.where(beyond, contribution, 0.0).sum()), gross_sum),
        long_gross=float(np.where(weights > 0.0, contribution, 0.0).sum()),
        short_gross=float(np.where(weights < 0.0, contribution, 0.0).sum()),
        net_ex_funding_sum=float(series.net_ex_funding.sum()),
        exits=exits,
        sign_t=sign_t if cell.delay == 0 else None,
    )


# 3. Controls


def score_control(prep: AS1Prepared, control_id: str) -> ControlResult:
    """Score one control: `as1-eqw-H<H>-U<U>` (eight) or `as1-baseline-flat`.

    # CHOICE: the control is not copied from `x1_cells._control_book`: X1's public `score_control` already runs the
    # equal-weight long of the coins with rank at most U on the same panel, rank, cost and funding arrays, rebuilt every
    # H days, and the flat baseline, so the AS1 id is mapped to X1's (`as1-eqw-H7-U30` to `x1-ew-H7-U30`,
    # `as1-baseline-flat` to `x1-baseline-flat`) and the result carries the AS1 id. X1 has the combination H = 1 with
    # U = 100 and AS1 does not, so `as1-eqw-H1-U100` is refused here. The function takes no `book.Cell`.
    """
    if control_id not in CONTROL_IDS:
        raise ValueError(f"unknown control {control_id!r}")
    if control_id == decl.BASELINE_FLAT_ID:
        mapped = x1_cells.BASELINE_FLAT_ID
    else:
        suffix = control_id[len(_EQW_PREFIX) :]
        H_part, U_part = suffix.split("-")
        mapped = _X1_EQW_FORM.format(H=int(H_part[1:]), U=int(U_part[1:]))
    return replace(x1_cells.score_control(prep.base, mapped), control_id=control_id)


# 4. The whole run, the workers

# A task is one or two lines scored in order by one process: (index in the input, line or control id) pairs. A delay-1
# line that follows its delay-0 line in a task is scored from the day the delay-0 line starts.
Task = tuple[tuple[int, decl.AS1Cell | str], ...]

_WORKER: dict[str, Any] = {}


def _run_task(
    prep: AS1Prepared,
    task: Task,
    signs: np.ndarray,
    blocks: np.ndarray,
    module_seed: int,
    draws: int,
) -> list[tuple[int, CellResult | ControlResult]]:
    # CHOICE: copy of `x1_cells._run_task` with the AS1 scorers.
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
                score_book_cell(
                    prep, item, module_seed=module_seed, sign_signs=signs, sign_blocks=blocks, draws=draws, start=start
                ),
            )
        )
    return out


def _single_thread_environment() -> None:
    # CHOICE: copy of `x1_cells._single_thread_environment`.
    for name in THREAD_VARS:
        os.environ[name] = "1"


def _init_worker(prep: AS1Prepared, signs: np.ndarray, blocks: np.ndarray, module_seed: int, draws: int) -> None:
    # CHOICE: copy of `x1_cells._init_worker` for `AS1Prepared`.
    _single_thread_environment()
    _WORKER.update(prep=prep, signs=signs, blocks=blocks, module_seed=module_seed, draws=draws)


def _worker_task(task: Task) -> list[tuple[int, CellResult | ControlResult]]:
    # CHOICE: copy of `x1_cells._worker_task`.
    return _run_task(
        _WORKER["prep"], task, _WORKER["signs"], _WORKER["blocks"], _WORKER["module_seed"], _WORKER["draws"]
    )


@contextlib.contextmanager
def _threads_pinned() -> Iterator[None]:
    """Set the three thread variables to 1 in this process for the life of a pool, so that the spawned workers read
    them when their numeric libraries load (the initializer sets them too, but a worker imports numpy first).

    # CHOICE: copy of `x1_cells._threads_pinned`.
    """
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


def _worker_prep(prep: AS1Prepared) -> AS1Prepared:
    """`prep` with an empty score cache in `base`: the parent's cache is never sent to a worker.

    # CHOICE: copy of `x1_cells._worker_prep` for `AS1Prepared`.
    """
    return replace(prep, base=replace(prep.base, scores={}))


def plan_tasks(lines: Sequence[decl.AS1Cell], controls: Sequence[str]) -> list[Task]:
    """The tasks of a run, ordered by `(signal, L)` of their first line (controls last), then by input position.

    Each delay-1 line whose delay-0 line of the same cell is also in `lines` forms one task with it, the delay-0 line
    first. The pairing is by AS1 line id, so an `avol`, an `ats` and a `vret` line (which have the same carrier) never
    pair. Any other line is a task of its own. A control is a task of its own, indexed after the lines.

    # CHOICE: copy of `x1_cells._plan_tasks` with the AS1 line id (never the carrier's id) and the order `(signal, L)`
    # by the string order of the signal name (`ats`, `avol`, `vret`), as XS2's is. The score matrices are all in memory,
    # so the order only keeps one score matrix in use for a run of lines and no result depends on it.
    """
    partner: dict[int, int] = {}
    claimed: set[int] = set()
    first_of: dict[str, list[int]] = {}
    for i, cell in enumerate(lines):
        if cell.delay == 0:
            first_of.setdefault(decl.line_id(cell), []).append(i)
    for i, cell in enumerate(lines):
        if cell.delay != 1:
            continue
        for j in first_of.get(decl.line_id(replace(cell, delay=0)), []):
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

    def key(task: Task) -> tuple[str, int, int]:
        index, cell = task[0]
        assert not isinstance(cell, str)
        return (cell.signal, cell.L, index)

    ordered = sorted(tasks, key=key)
    ordered.extend(((len(lines) + k, name),) for k, name in enumerate(controls))
    return ordered


def score_all(
    prep: AS1Prepared,
    lines: Sequence[decl.AS1Cell],
    controls: Sequence[str],
    *,
    module_seed: int,
    sign_seed: int,
    workers: int,
    draws: int = decl.NULL_RESAMPLES,
    sign_draws: int = decl.SIGN_DRAWS,
) -> list[CellResult | ControlResult]:
    """Score every line, then every control, and return the results in that order.

    A delay-1 line is scored from the first day of the delay-0 line of the same cell (the delay arm and the baseline
    use the same days), so the two lines are one task and the delay-0 line goes first. When that line has no figure, or
    is not among `lines`, the delay-1 line starts on its own day.

    One worker runs in this process. More workers run in a spawned pool that receives `prep` once, through the
    initializer (with an empty score cache in `base`), with the numeric libraries set to one thread, and reads no file.
    Each result goes back to the position of its line, so no result depends on the number of workers.

    Refused with a ValueError before any worker starts and before the sign matrix is drawn: a worker count that is not
    an integer from 1 to `MAX_WORKERS` (a bool is not one), a line that is not an `AS1Cell`, a line whose `(signal, L)`
    matrix was not computed (so a declaration that kept fewer signals than the scores fails at once and not in a
    worker), and a control that is not in `CONTROL_IDS`. The module of `x1_cells` is asked for the sign matrix through
    its attribute, so that a test that replaces it sees every call.
    """
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be an integer from 1 to {MAX_WORKERS}")
    for position, line in enumerate(lines):
        if not isinstance(line, decl.AS1Cell):
            raise ValueError(f"lines[{position}] is a {type(line).__name__}, not an AS1Cell")
        if (line.signal, line.L) not in prep.scores.matrices:
            raise ValueError(f"lines[{position}] {decl.line_id(line)}: its score matrix was not computed")
    for name in controls:
        if name not in CONTROL_IDS:
            raise ValueError(f"unknown control {name!r}")
    signs, blocks = x1_cells.sign_matrix(prep.base.panel.days, sign_seed, sign_draws)
    tasks = plan_tasks(lines, controls)
    total = len(lines) + len(controls)
    results: list[CellResult | ControlResult | None] = [None] * total
    if workers == 1 or len(tasks) <= 1:
        done = [pair for task in tasks for pair in _run_task(prep, task, signs, blocks, module_seed, draws)]
    else:
        # CHOICE: spawn, a chunk of consecutive tasks per worker, as X1's `score_all`.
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
