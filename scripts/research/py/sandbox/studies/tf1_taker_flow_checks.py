"""Study TF1: the two taker flow checks on stored XS2 results. SANDBOX, exploration, no claim.

One fixed weekly rule, the equal-weight average of the five delay-0 cells `xs2-tbi-L<L>-mom-H7-U30-q5-d0` (L of 1, 3,
7, 14 and 30), is judged on the stored books of one XS2 run of record: the five best coins are removed (literally and
cross-fitted), the cost is charged on the net trade of the five books in one account, and Bitcoin, Ether and the three
stale-score twin books are shown beside. The words of the study brief (`tf1/TF1-taker-flow-checks-draft4.md`) and of
build brief 63a govern. No new book is run and no score is computed.

The yardstick of an even spread (p_even) takes e, the earning per unit of weight of all coins together, over the coins
with a positive sum of absolute weight on J, so that the even book keeps the rule's total exactly (confirmed by the
research lead). A coin without weight keeps its x. The report and `tf1.json` state how many such coins have an x that
is not zero and what it sums to.

The data are the run's `daily.parquet`, `weights.parquet` and `funding.parquet`, and the `um-1d` panel of the XS2 run
under the classes file, for the daily return and the last-bar flag only. `um-funding` is opened by XS2's loader, which
needs it to build the panel, and no figure of TF1 reads it: the funding of TF1 is the stored funding of the books.
History ends before 2025-01-01.

`sandbox.runner` runs the study. The synthetic command measures how often the lines fire on made-up books, reads no
file of any run or pull and writes into a folder of its own:

    python -m sandbox.studies.tf1_taker_flow_checks --synthetic --books 1000 --out FOLDER

The modules `sandbox.k1_components`, `sandbox.scan` and `sandbox.studies.xs2_flow_activity` are imported inside the
functions that use them.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4.stats import per_period_sharpe
from sandbox import EXPLORE_END_MS, book, runlog
from sandbox import xs2_declaration as decl
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year

# 1. Constants

STUDY_ID = "tf1_taker_flow_checks"
LOOKBACKS = (1, 3, 7, 14, 30)
CELLS = tuple(decl.XS2Cell("tbi", length, "mom", 7, 30, "q5", 0) for length in LOOKBACKS)
CELL_IDS = tuple(decl.line_id(cell) for cell in CELLS)

XS2_RUN_ID = "20261207T201235Z-eb1e978f"
XS2_HASHES = {
    "daily.parquet": "1e60dbea542f0faad17b93233719b986fd6f961316c59c6d1b0799c677bab958",
    "weights.parquet": "4f05d6b7bfce51eefd3f76448bc38e1df8d30d3f900588317507068fea9de7b1",
    "funding.parquet": "af63115bc7357e886b949d3859df2c9999385d056396e626d96e0a0f666b033a",
}
# The fingerprints of the XS2 run of record, as K1's declaration of record holds them.
DATASET_HASHES = {
    "um-1d": "0f922c45de697f90ed644cd119bd34a9c2a77faf2f7404608341bf86e3431b8f",
    "um-funding": "36964f15bcf21d38f17f9361ab17adf83b4b52824ba87869b9a47ec171aa41af",
    "x1-classes": "99bc64f1ec0148080ab1e91a7045d0c1b1340ff4bb4b6f43d6c8b0c7cbf993f8",
}
DATASET_KINDS = {"um-1d": "sums", "um-funding": "sums", "x1-classes": "file"}
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "datasets")

BOOT_SEED = 20270311
SYNTH_SEED = 20270312
DRAWS = 5_000
MEAN_BLOCK = 10.0
YEAR_DAYS = 365
BEST = 5

TESTED_ENDS = 0.50
TESTED_HOLDS = 1.00
KEEP_SHARE = 0.5
P_EVEN_MIN = 0.05

TOL_REBUILD = 1e-9
TOL_TURNOVER = 1e-9
TOL_RATE = 1e-12
TOL_COST = 1e-12
TOL_IDLE = 1e-12

QUOTED_SHARPE = 1.29
QUOTED_TOL = 0.05

ENDS = "ENDS"
HOLDS_UP = "HOLDS UP"
IN_BETWEEN = "IN BETWEEN"

RECORD_IDS = (
    "tf1-rule-netted",
    "tf1-without-best-five",
    "tf1-cross-fitted",
    "tf1-without-btc-eth",
    "tf1-twin-1",
    "tf1-twin-2",
    "tf1-twin-3",
)
TWINS = 3
BTC, ETH = "BTCUSDT", "ETHUSDT"
SEGMENT_LABEL = "book"
UNIVERSE = "top-30-by-quote-volume"
INPUT = "volume-taker-flow"
HORIZON = "1d"  # XS2 labels every line, the 7-day holds included, with this horizon
SPAN = (1_577_836_800_000, EXPLORE_END_MS)  # 2020-01-01 to 2025-01-01
ARTIFACT = "tf1.json"
NOTES = (
    "The kind is control because no p value is declared (the runner demands one of a trial). The record is charged "
    "like a trial, and it is still a finding of the study."
)
COST_TEXT = (
    "XS2's stored cost rate of the coin-day (C1 as amended) on the net trade of the five books in one account, funding "
    "as stored"
)
TWIN_COST_TEXT = "no cost (stale-score twin books), funding as stored"
HEADER_LINES = (
    f"{runlog.MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)
LIMITS = (
    "The removals and p_even read the net contribution and not the tested series.",
    "The literal removal does not rebuild the weights: the rest is not dollar neutral, nor the rule on fewer coins.",
    "No line tests the spread over time.",
    "HOLDS UP proves no edge.",
)
E_READING = (
    "e is taken over the coins with a positive sum of absolute weight on J, so that the even book keeps the rule's "
    "total exactly. A coin without weight keeps its x."
)

SYNTH_DAYS = 1_570
SYNTH_FIRST_DAY = "2020-09-14"
SYNTH_COINS = 30
SYNTH_SHARPE = 1.3
# CHOICE: the daily standard deviation of the made-up book. Every measured rate is free of this scale.
SYNTH_BOOK_SD = 0.01
SYNTH_EPISODE_START = "2022-02-01"
SYNTH_EPISODE_DAYS = 30
SYNTH_QUARTER = ("2022-01-01", "2022-04-01")  # first day and the day after the last
TRUTHS = ("even", "five-half", "five-all", "one-episode", "one-quarter")
FIVE_TRUTHS = ("five-half", "five-all")
SYNTH_INDEX_KEY = 99
MIN_BOOKS = 100
SYNTH_JSON = "tf1-synthetic.json"
SYNTH_MD = "tf1-synthetic.md"
RATE_NAMES = (
    ("crossEnds", "cross-fitted ends"),
    ("crossEndsForced", "cross-fitted ends, true five forced out"),
    ("pEvenBelow", "p_even below 0.05"),
    ("neitherFires", "neither fires"),
    ("literalNotAboveZero", "literal mean zero or below"),
    ("allThreePass", "all three pass"),
)

__all__ = [
    "BOOT_SEED",
    "CELLS",
    "CELL_IDS",
    "DATASET_HASHES",
    "RECORD_IDS",
    "STUDY_ID",
    "SYNTH_SEED",
    "XS2_HASHES",
    "XS2_RUN_ID",
    "CellBooks",
    "ConfigError",
    "Figures",
    "NotReadable",
    "analyse",
    "best_five",
    "causal_cases",
    "check_cost",
    "check_idle",
    "check_rate",
    "check_rebuild",
    "check_turnover",
    "contributions",
    "cross_fitted_removal",
    "even_book",
    "literal_removal",
    "load_inputs",
    "main",
    "netted",
    "outcome",
    "p_even",
    "parse_config",
    "plan",
    "run",
    "run_synthetic",
    "synthetic_means",
]


class NotReadable(ValueError):
    """A failed check or an unreadable input: the outcome is NOT READABLE. The message shows no value of the data."""


class ConfigError(ValueError):
    """A config or a dataset that the study refuses."""


# 2. Pure functions


def _finite_returns(R: np.ndarray) -> np.ndarray:
    return np.where(np.isfinite(R), R, 0.0)


def netted(W: np.ndarray, R: np.ndarray, last_bar: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """`(open_trade, close_trade)`, absolute sizes of shape (T, N), of one account that holds the weights `W`.

    At the open of d the account trades from the arriving notional `W(d-1) (1 + R(d-1))` (zero after a last bar and on
    the first row) to `W(d)`. On a last bar, except on the last day of the panel, it also sells `W(d) (1 + R(d))` at
    the close. The two trades are not netted against each other.
    """
    growth = 1.0 + _finite_returns(R)
    arriving = np.zeros_like(W)
    arriving[1:] = np.where(last_bar[:-1], 0.0, W[:-1] * growth[:-1])
    open_trade = np.abs(W - arriving)
    close_trade = np.where(last_bar, np.abs(W * growth), 0.0)
    close_trade[-1] = 0.0
    return open_trade, close_trade


def _within(a: np.ndarray, b: np.ndarray, tol: float) -> bool:
    # Written as "all at or below" so that a NaN fails.
    return bool(np.all(np.abs(a - b) <= tol))


def check_rebuild(
    cell_id: str,
    W: np.ndarray,
    R: np.ndarray,
    cost_coin: np.ndarray,
    funding_coin: np.ndarray,
    gross: np.ndarray,
    cost: np.ndarray,
    funding: np.ndarray,
) -> None:
    """Check 1 on the days of one cell's series: the coin figures add up to the stored daily totals."""
    for what, rebuilt, stored in (
        ("gross", (W * _finite_returns(R)).sum(axis=1), gross),
        ("cost", cost_coin.sum(axis=1), cost),
        ("funding", funding_coin.sum(axis=1), funding),
    ):
        if not _within(rebuilt, stored, TOL_REBUILD):
            raise NotReadable(f"NOT READABLE: check 1, the coin {what} of cell {cell_id} does not add up to its total")


def check_turnover(
    cell_id: str, W: np.ndarray, R: np.ndarray, last_bar: np.ndarray, traded: np.ndarray, start: int
) -> None:
    """Check 2: on every day of the series without a missing-bar exit the netted turnover of the cell's own weights is
    its stored turnover. The arrays span the whole panel. The last day of the panel is no exit."""
    open_trade, close_trade = netted(W, R, last_bar)
    exit_day = (last_bar & (W != 0.0)).any(axis=1)
    exit_day[-1] = False
    judged = ~exit_day
    judged[:start] = False
    rebuilt = (open_trade + close_trade).sum(axis=1)
    if not _within(rebuilt[judged], traded.sum(axis=1)[judged], TOL_TURNOVER):
        raise NotReadable(f"NOT READABLE: check 2, the netted turnover of cell {cell_id} differs from its stored one")


def _first_coin(bad: np.ndarray, symbols: Sequence[str]) -> str:
    return symbols[int(np.nonzero(bad.any(axis=0))[0][0])]


def check_rate(traded: np.ndarray, cost: np.ndarray, symbols: Sequence[str]) -> np.ndarray:
    """Check 3 and the cost rate per coin-day. `traded` and `cost` are (C, T, N), one layer per cell.

    The rate is cost over traded in every cell that trades the coin-day, and they must agree. It is zero where no cell
    trades.
    """
    trades = traded > 0.0
    # CHOICE: a cost on a coin-day without turnover has no rate and fails this check.
    loose = (~trades & (cost != 0.0)).any(axis=0)
    if loose.any():
        raise NotReadable(f"NOT READABLE: check 3, a cost without turnover on coin {_first_coin(loose, symbols)}")
    ratio = np.where(trades, cost / np.where(trades, traded, 1.0), 0.0)
    high = np.where(trades, ratio, -np.inf).max(axis=0)
    low = np.where(trades, ratio, np.inf).min(axis=0)
    any_trade = trades.any(axis=0)
    with np.errstate(invalid="ignore"):
        bad = any_trade & ~(high - low <= TOL_RATE)
    if bad.any():
        raise NotReadable(
            f"NOT READABLE: check 3, the cost rate of coin {_first_coin(bad, symbols)} differs between the cells"
        )
    return np.where(any_trade, high, 0.0)


def check_idle(
    open_trade: np.ndarray, close_trade: np.ndarray, traded: np.ndarray, symbols: Sequence[str]
) -> tuple[np.ndarray, np.ndarray]:
    """The idle check: on a coin-day on which no cell has stored turnover the net trade is below `TOL_IDLE`. Returns
    the two trades with those coin-days set to zero."""
    idle = ~(traded != 0.0).any(axis=0)
    bad = idle & ~(open_trade + close_trade < TOL_IDLE)
    if bad.any():
        raise NotReadable(
            f"NOT READABLE: idle check, a net trade of coin {_first_coin(bad, symbols)} on a day no cell trades it"
        )
    return np.where(idle, 0.0, open_trade), np.where(idle, 0.0, close_trade)


def check_cost(netted_cost: np.ndarray, charged_cost: np.ndarray, symbols: Sequence[str]) -> None:
    """Check 4: on every coin-day the netted cost is at most the mean stored cost of the cells."""
    bad = ~(netted_cost <= charged_cost + TOL_COST)
    if bad.any():
        raise NotReadable(
            f"NOT READABLE: check 4, the netted cost of coin {_first_coin(bad, symbols)} is above the charged cost"
        )


def contributions(
    W_mean: np.ndarray,
    R: np.ndarray,
    rate: np.ndarray,
    open_trade: np.ndarray,
    close_trade: np.ndarray,
    funding_mean: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """`(x, netted_cost)` per coin-day: x is the mean weight times R, less the netted cost, less the mean funding."""
    netted_cost = (open_trade + close_trade) * rate
    return W_mean * _finite_returns(R) - netted_cost - funding_mean, netted_cost


def best_five(x: np.ndarray) -> np.ndarray:
    """The columns of the five largest column sums, ties to the lower index (the symbol first in the alphabet)."""
    return np.argsort(-x.sum(axis=0), kind="stable")[:BEST]


def _without(x: np.ndarray, coins: np.ndarray) -> np.ndarray:
    out = x.copy()
    out[:, coins] = 0.0
    return out


def literal_removal(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The daily series with the x of the best five over all rows set to zero, and those five columns."""
    coins = best_five(x)
    return _without(x, coins).sum(axis=1), coins


def _quarter_labels(days: np.ndarray) -> np.ndarray:
    """One integer per calendar quarter (UTC) of each day, increasing with time."""
    months = np.asarray(days, dtype=np.int64).astype("datetime64[ms]").astype("datetime64[M]").astype(np.int64)
    return months // 3


def _odd_quarters(days: np.ndarray) -> np.ndarray:
    """True on the days of the quarters numbered 1, 3, 5 and on. A quarter that is cut short counts."""
    _, inverse = np.unique(_quarter_labels(days), return_inverse=True)
    return inverse % 2 == 0


def _cross_fitted_matrix(x: np.ndarray, odd: np.ndarray, from_odd: np.ndarray, from_even: np.ndarray) -> np.ndarray:
    """`x` with the coins chosen on the odd quarters set to zero in the even ones, and the reverse."""
    out = x.copy()
    out[np.ix_(~odd, from_odd)] = 0.0
    out[np.ix_(odd, from_even)] = 0.0
    return out


def cross_fitted_removal(x: np.ndarray, days: np.ndarray) -> tuple[np.ndarray, tuple[np.ndarray, np.ndarray]]:
    """The daily series after the cross-fitted removal, and the coins removed.

    The best five of the odd quarters are removed in the even quarters and the reverse. The second value is
    `(from_odd, from_even)`: the columns chosen on the odd quarters and those chosen on the even ones.
    """
    odd = _odd_quarters(days)
    if odd.all():
        raise NotReadable("NOT READABLE: fewer than two calendar quarters, the cross-fitted removal has no figure")
    from_odd, from_even = best_five(x[odd]), best_five(x[~odd])
    return _cross_fitted_matrix(x, odd, from_odd, from_even).sum(axis=1), (from_odd, from_even)


def even_book(x: np.ndarray, abs_weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """`(even, e_i, e)`: the book with the same total in which every coin with weight earns e per unit held.

    `e_i` is a coin's sum of x over its sum of absolute weight (NaN for a coin without weight).
    """
    totals = x.sum(axis=0)
    held = abs_weight.sum(axis=0)
    with_weight = held > 0.0
    if not with_weight.any():
        raise NotReadable("NOT READABLE: no coin holds a weight, the even book does not exist")
    e_i = np.where(with_weight, totals / np.where(with_weight, held, 1.0), np.nan)
    # CHOICE: e is taken over the coins with weight, so that the even book keeps the total exactly, as the study brief
    # states. A coin without weight keeps its x.
    e = float(totals[with_weight].sum() / held[with_weight].sum())
    shift = np.where(with_weight, e_i - e, 0.0)
    return x - shift[None, :] * abs_weight, e_i, e


def _draw_counts(indices: np.ndarray, t_len: int) -> np.ndarray:
    """How often each day is in each draw, shape (B, T)."""
    out = np.empty((indices.shape[0], t_len), dtype=np.float64)
    for b in range(indices.shape[0]):
        out[b] = np.bincount(indices[b], minlength=t_len)
    return out


def _top_sum(sums: np.ndarray) -> np.ndarray:
    return np.sort(sums, axis=-1)[..., -BEST:].sum(axis=-1)


def _p_from_counts(x: np.ndarray, abs_weight: np.ndarray, counts: np.ndarray) -> float:
    even = even_book(x, abs_weight)[0]
    observed = float(_top_sum(x.sum(axis=0)))
    at_or_above = int((_top_sum(counts @ even) >= observed).sum())
    return (1 + at_or_above) / (1 + counts.shape[0])


def p_even(x: np.ndarray, abs_weight: np.ndarray, indices: np.ndarray) -> float:
    """The share of resampled even books whose own best five total at least the best five of x, with one added to both
    counts. `indices` is (draws, T), the same days for all coins."""
    if indices.ndim != 2 or indices.shape[1] != x.shape[0]:
        raise ValueError("indices must have shape (draws, days of x)")
    return _p_from_counts(x, abs_weight, _draw_counts(indices, x.shape[0]))


def outcome(
    mean_net: float, mean_cross: float, tested_sharpe: float, p_even: float, mean_literal: float
) -> tuple[str, list[str]]:
    """`(verdict, lines)`: the ENDS lines that fired, or, when none did, the HOLDS UP lines that failed."""
    figures = (mean_net, mean_cross, tested_sharpe, p_even, mean_literal)
    if not all(math.isfinite(value) for value in figures):
        raise NotReadable("NOT READABLE: a figure of the outcome lines is not finite")
    ends = [
        name
        for name, fired in (
            ("net-not-above-zero", mean_net <= 0.0),
            ("cross-fitted-below-half", mean_cross < KEEP_SHARE * mean_net),
            ("tested-below-0.50", tested_sharpe < TESTED_ENDS),
        )
        if fired
    ]
    if ends:
        return ENDS, ends
    failed = [
        name
        for name, held in (
            ("p-even-below-0.05", p_even >= P_EVEN_MIN),
            ("literal-not-above-zero", mean_literal > 0.0),
            ("tested-below-1.00", tested_sharpe >= TESTED_HOLDS),
        )
        if not held
    ]
    return (IN_BETWEEN, failed) if failed else (HOLDS_UP, [])


# 3. Reading


@dataclass(frozen=True, eq=False)
class CellBooks:
    """The stored figures of one cell. `daily` holds arrays from `start` to the last day of the panel, the matrices
    have the panel's shape."""

    cell_id: str
    start: int
    daily: Mapping[str, np.ndarray]
    W: np.ndarray
    traded: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    twin_W: tuple[np.ndarray, ...]
    twin_funding: tuple[np.ndarray, ...]


_DAILY_COLUMNS = ("day", "gross", "cost", "funding", "net", "testedNet")


def _refuse_sealed(days: np.ndarray, where: str) -> None:
    if len(days) and not bool(np.all(days < EXPLORE_END_MS)):
        raise NotReadable(f"NOT READABLE: {where} holds a day at or after 2025-01-01")


def _finite_columns(columns: Mapping[str, np.ndarray], names: Sequence[str], where: str) -> None:
    for name in names:
        if not np.isfinite(np.asarray(columns[name], dtype=np.float64)).all():
            raise NotReadable(f"NOT READABLE: {where}, column {name} holds a null or a value that is not finite")


def _daily_columns(
    file: pq.ParquetFile, group: int, panel: book.Panel, where: str
) -> tuple[int, dict[str, np.ndarray]]:
    table = file.read_row_group(group, columns=list(_DAILY_COLUMNS))
    columns = {name: table.column(name).to_numpy() for name in _DAILY_COLUMNS}
    _finite_columns(columns, _DAILY_COLUMNS, where)
    days = np.asarray(columns.pop("day"), dtype=np.int64)
    _refuse_sealed(days, where)
    t_len = len(panel.days)
    start = int((days[0] - panel.days[0]) // book.DAY_MS) if len(days) else t_len
    if not 0 <= start < t_len or not np.array_equal(days, panel.days[start:]):
        raise NotReadable(f"NOT READABLE: {where} does not run day by day to the last day of the panel")
    return start, {name: np.asarray(value, dtype=np.float64) for name, value in columns.items()}


def load_inputs(run_dir: Path, panel: book.Panel) -> tuple[CellBooks, ...]:
    """The five cells of the bound run, read from its three files. Every refusal is a `NotReadable`."""
    from sandbox.studies import xs2_flow_activity as xs2

    _refuse_sealed(panel.days, "the panel")
    grid = xs2._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    try:
        files = {}
        for name, schema in (
            (xs2.DAILY_FILE, xs2.BOOK_DAILY_SCHEMA),
            (xs2.WEIGHTS_FILE, xs2.BOOK_WEIGHTS_SCHEMA),
            (xs2.FUNDING_FILE, xs2.BOOK_FUNDING_SCHEMA),
        ):
            files[name] = pq.ParquetFile(Path(run_dir) / name)
            xs2._check_schema(files[name], schema, name)
        daily_file, w_file, f_file = files[xs2.DAILY_FILE], files[xs2.WEIGHTS_FILE], files[xs2.FUNDING_FILE]
        d_groups = xs2._unique_groups(daily_file, ("cell",), xs2.DAILY_FILE)
        w_groups = xs2._unique_groups(w_file, ("cell", "book"), xs2.WEIGHTS_FILE)
        f_groups = xs2._unique_groups(f_file, ("cell", "book"), xs2.FUNDING_FILE)

        def dense(file: pq.ParquetFile, group: int | None, names: tuple[str, ...], where: str) -> dict[str, Any]:
            columns = xs2._group_columns(file, group, ("day", "symbol", *names))
            if columns is not None:
                _finite_columns(columns, ("day", *names), where)
                _refuse_sealed(np.asarray(columns["day"]), where)
            return xs2._dense(grid, columns, names, where)

        out = []
        for cell, cell_id in zip(CELLS, CELL_IDS, strict=True):
            own, *twins = xs2.expected_books(cell)
            if (cell_id,) not in d_groups:
                raise NotReadable(f"NOT READABLE: {xs2.DAILY_FILE} holds no rows of cell {cell_id}")
            start, daily = _daily_columns(daily_file, d_groups[(cell_id,)], panel, f"{xs2.DAILY_FILE} of {cell_id}")
            if (cell_id, own) not in w_groups or (cell_id, own) not in f_groups:
                raise NotReadable(f"NOT READABLE: the own book of cell {cell_id} is missing")
            # CHOICE: a twin without a weight group is refused too (a series starts only once every twin has invested).
            # A twin without a funding group paid no funding and reads as zero.
            if any((cell_id, name) not in w_groups for name in twins):
                raise NotReadable(f"NOT READABLE: a twin book of cell {cell_id} is missing")
            w = dense(w_file, w_groups[(cell_id, own)], ("weight", "traded", "cost"), f"weights of {cell_id} {own}")
            f = dense(f_file, f_groups[(cell_id, own)], ("funding",), f"funding of {cell_id} {own}")
            twin_w = tuple(
                dense(w_file, w_groups[(cell_id, name)], ("weight",), f"weights of {cell_id} {name}")["weight"]
                for name in twins
            )
            twin_f = tuple(
                dense(f_file, f_groups.get((cell_id, name)), ("funding",), f"funding of {cell_id} {name}")["funding"]
                for name in twins
            )
            out.append(
                CellBooks(
                    cell_id=cell_id,
                    start=start,
                    daily=daily,
                    W=w["weight"],
                    traded=w["traded"],
                    cost=w["cost"],
                    funding=f["funding"],
                    twin_W=twin_w,
                    twin_funding=twin_f,
                )
            )
    except xs2.ArtifactError as exc:
        raise NotReadable(f"NOT READABLE: {exc}") from exc
    except (OSError, pa.ArrowException) as exc:
        raise NotReadable(f"NOT READABLE: a stored file cannot be read ({type(exc).__name__})") from exc
    return tuple(out)


# 4. The figures


@dataclass(frozen=True, eq=False)
class Figures:
    """What `analyse` computed, all on J."""

    first: int  # the panel index of the first day of J
    x: np.ndarray  # (J, N)
    netted_cost: np.ndarray  # (J, N)
    tested: np.ndarray  # (J,)
    series: Mapping[str, tuple[np.ndarray, np.ndarray]]  # per record id the daily gross and net
    report: Mapping[str, Any]  # the figures of the report and of `tf1.json`


def _annual(values: np.ndarray) -> float:
    return float(np.mean(values) * YEAR_DAYS)


def _sharpe(values: np.ndarray) -> float:
    return float(per_period_sharpe(values) * math.sqrt(YEAR_DAYS))


def _share(part: float, total: float) -> float | None:
    return part / total if total > 0.0 else None


def _day_text(ms: int) -> str:
    return str(np.datetime64(int(ms), "ms").astype("datetime64[D]"))


def _years_of(days: np.ndarray) -> np.ndarray:
    return days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970


def _line(key: str, text: str, value: float, limit: float, state: str) -> dict[str, Any]:
    return {"line": key, "text": text, "value": value, "limit": limit, "state": state}


def _time_figures(days: np.ndarray, net: np.ndarray) -> dict[str, Any]:
    """Line 1 by calendar year, the share of its best calendar quarter and item 4 of clause C1."""
    from sandbox import scan

    total = float(net.sum())
    years = _years_of(days)
    labels = _quarter_labels(days)
    quarters = np.unique(labels)
    sums = [float(net[labels == q].sum()) for q in quarters]
    best = int(np.argmax(sums))
    label = int(quarters[best])
    item = scan.item_4(days, net)
    return {
        "byYear": [
            {"year": int(y), "days": int((years == y).sum()), "net": float(net[years == y].sum())}
            for y in np.unique(years)
        ],
        "bestQuarter": {"quarter": f"{1970 + label // 4}Q{label % 4 + 1}", "share": _share(sums[best], total)},
        "item4": {
            "holds": item.outcome == "pass",
            "yearsHeld": item.figure["yearsHeld"],
            "yearsAgreeing": item.figure["yearsAgreeing"],
            "yearsNeeded": item.figure["yearsNeeded"],
        },
    }


def analyse(
    cells: Sequence[CellBooks], days: np.ndarray, symbols: Sequence[str], R: np.ndarray, last_bar: np.ndarray
) -> Figures:
    """Run the checks in the order of the study brief, then compute every figure. A failed check raises before any
    figure exists."""
    for cell in cells:
        s = cell.start
        check_rebuild(
            cell.cell_id,
            cell.W[s:],
            R[s:],
            cell.cost[s:],
            cell.funding[s:],
            cell.daily["gross"],
            cell.daily["cost"],
            cell.daily["funding"],
        )
    for cell in cells:
        check_turnover(cell.cell_id, cell.W, R, last_bar, cell.traded, cell.start)

    first = max(cell.start for cell in cells)
    for name in (BTC, ETH):
        if name not in symbols:
            raise NotReadable(f"NOT READABLE: the panel holds no coin {name}")
    j_days = days[first:]
    traded = np.stack([cell.traded[first:] for cell in cells])
    cost_coin = np.stack([cell.cost[first:] for cell in cells])
    rate = check_rate(traded, cost_coin, symbols)

    W_full = np.mean([cell.W for cell in cells], axis=0)
    open_trade, close_trade = netted(W_full, R, last_bar)
    open_trade, close_trade = check_idle(open_trade[first:], close_trade[first:], traded, symbols)
    W_mean = W_full[first:]
    r_j = _finite_returns(R[first:])
    funding_mean = np.mean([cell.funding[first:] for cell in cells], axis=0)
    x, netted_cost = contributions(W_mean, r_j, rate, open_trade, close_trade, funding_mean)
    check_cost(netted_cost, cost_coin.mean(axis=0), symbols)

    def on_j(column: str) -> np.ndarray:
        return np.mean([cell.daily[column][first - cell.start :] for cell in cells], axis=0)

    gross = W_mean * r_j
    net = x.sum(axis=1)
    charged_cost = on_j("cost")
    netted_daily = netted_cost.sum(axis=1)
    tested = on_j("testedNet") + charged_cost - netted_daily

    literal, best = literal_removal(x)
    cross, (from_odd, from_even) = cross_fitted_removal(x, j_days)
    # The gross loses the coins that the net loses, quarter by quarter.
    cross_gross = _cross_fitted_matrix(gross, _odd_quarters(j_days), from_odd, from_even).sum(axis=1)
    btc_eth = np.array([symbols.index(BTC), symbols.index(ETH)])
    series: dict[str, tuple[np.ndarray, np.ndarray]] = {
        RECORD_IDS[0]: (gross.sum(axis=1), net),
        RECORD_IDS[1]: (_without(gross, best).sum(axis=1), literal),
        RECORD_IDS[2]: (cross_gross, cross),
        RECORD_IDS[3]: (_without(gross, btc_eth).sum(axis=1), _without(x, btc_eth).sum(axis=1)),
    }
    for j in range(TWINS):
        twin_gross = np.mean([cell.twin_W[j][first:] for cell in cells], axis=0) * r_j
        twin_x = twin_gross - np.mean([cell.twin_funding[j][first:] for cell in cells], axis=0)
        twin_net, twin_best = literal_removal(twin_x)
        series[RECORD_IDS[4 + j]] = (_without(twin_gross, twin_best).sum(axis=1), twin_net)

    abs_weight = np.abs(W_mean)
    indices = book.bootstrap_indices(len(j_days), DRAWS, np.random.default_rng(BOOT_SEED), mean_block=MEAN_BLOCK)
    share_even = p_even(x, abs_weight, indices)
    tested_sharpe = _sharpe(tested)
    verdict, fired = outcome(float(net.mean()), float(cross.mean()), tested_sharpe, share_even, float(literal.mean()))

    def ends_row(key: str, text: str, value: float, limit: float) -> dict[str, Any]:
        return _line(key, text, value, limit, "fired" if verdict == ENDS and key in fired else "not fired")

    def holds_row(key: str, text: str, value: float, limit: float, met: bool) -> dict[str, Any]:
        return _line(key, text, value, limit, "met" if met else "failed")

    lines = [
        ends_row("net-not-above-zero", "ENDS: annual mean net is zero or below", _annual(net), 0.0),
        ends_row(
            "cross-fitted-below-half",
            "ENDS: annual mean net after the cross-fitted removal is below half of the rule's",
            _annual(cross),
            KEEP_SHARE * _annual(net),
        ),
        ends_row("tested-below-0.50", "ENDS: tested Sharpe is below 0.50", tested_sharpe, TESTED_ENDS),
        holds_row(
            "p-even-below-0.05",
            "HOLDS UP: p_even is 0.05 or more",
            share_even,
            P_EVEN_MIN,
            share_even >= P_EVEN_MIN,
        ),
        holds_row(
            "literal-not-above-zero",
            "HOLDS UP: annual mean net after the literal removal is above zero",
            _annual(literal),
            0.0,
            bool(literal.mean() > 0.0),
        ),
        holds_row(
            "tested-below-1.00",
            "HOLDS UP: tested Sharpe is 1.00 or more",
            tested_sharpe,
            TESTED_HOLDS,
            tested_sharpe >= TESTED_HOLDS,
        ),
    ]

    totals = x.sum(axis=0)
    total = float(totals.sum())

    def coin_row(columns: Sequence[int]) -> dict[str, Any]:
        part = float(totals[list(columns)].sum())
        return {"sum": part, "share": _share(part, total)}

    # The coins that the even book leaves as they are although they earned or paid something on J.
    loose = (abs_weight.sum(axis=0) <= 0.0) & (x != 0.0).any(axis=0)

    records = {
        key: {"annualMeanNet": _annual(value[1]), "annualNetSharpe": _sharpe(value[1])} for key, value in series.items()
    }
    records[RECORD_IDS[0]]["testedSharpe"] = tested_sharpe
    charged_year, netted_year = _annual(charged_cost), _annual(netted_daily)
    charged_sharpe = _sharpe(on_j("net"))
    report: dict[str, Any] = {
        "mark": runlog.MARK,
        "study": STUDY_ID,
        "xs2Run": XS2_RUN_ID,
        "outcome": verdict,
        "outcomeLines": fired,
        "lines": lines,
        "evenBook": {
            "reading": E_READING,
            "coinsWithoutWeightWithX": int(loose.sum()),
            "sumOfTheirX": float(totals[loose].sum()),
        },
        "records": records,
        "cost": {
            "chargedPerYear": charged_year,
            "nettedPerYear": netted_year,
            "savingPercent": 100.0 * (charged_year - netted_year) / charged_year if charged_year > 0.0 else None,
        },
        "bestFive": {
            "coins": [{"symbol": symbols[int(i)], **coin_row([int(i)])} for i in best],
            **coin_row([int(i) for i in best]),
        },
        "crossFitted": {
            "removedInEvenQuarters": [symbols[int(i)] for i in from_odd],
            "removedInOddQuarters": [symbols[int(i)] for i in from_even],
        },
        "btcEth": {
            BTC: coin_row([int(btc_eth[0])]),
            ETH: coin_row([int(btc_eth[1])]),
            "both": coin_row([int(i) for i in btc_eth]),
        },
        **_time_figures(j_days, net),
        "chargedRule": {
            "annualNetSharpe": charged_sharpe,
            "quoted": QUOTED_SHARPE,
            "differs": abs(charged_sharpe - QUOTED_SHARPE) > QUOTED_TOL,
        },
        "span": {"first": _day_text(j_days[0]), "last": _day_text(j_days[-1]), "days": len(j_days)},
    }
    return Figures(first=first, x=x, netted_cost=netted_cost, tested=tested, series=series, report=report)


# 5. The report


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.6g}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(":---" for _ in headers) + " |"]
    out.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(out)


def _even_text(even: Mapping[str, Any]) -> str:
    count = even["coinsWithoutWeightWithX"]
    head = (
        f"p_even: {even['reading']} Coins without weight on J whose x is not zero: {count}, and their x sums to "
        f"{_fmt(even['sumOfTheirX'])}."
    )
    if count == 0:
        head += " With no such coin, both readings of e give the same figure."
    return head


def _sections(report: Mapping[str, Any]) -> list[str]:
    records = report["records"]
    cost, best, quarter, item = report["cost"], report["bestFive"], report["bestQuarter"], report["item4"]
    charged, span, removed = report["chargedRule"], report["span"], report["crossFitted"]
    outcome_rows = [[r["text"], _fmt(r["value"]), _fmt(r["limit"]), r["state"]] for r in report["lines"]]
    record_rows = [
        [key, _fmt(row["annualMeanNet"]), _fmt(row["annualNetSharpe"]), _fmt(row.get("testedSharpe"))]
        for key, row in records.items()
    ]
    coin_rows = [[c["symbol"], _fmt(c["sum"]), _fmt(c["share"])] for c in best["coins"]]
    coin_rows.append(["all five", _fmt(best["sum"]), _fmt(best["share"])])
    cross_text = (
        f"Cross-fitted: removed in the even quarters {', '.join(removed['removedInEvenQuarters'])}. "
        f"Removed in the odd quarters {', '.join(removed['removedInOddQuarters'])}."
    )
    note = (
        "The difference from the quoted figure is above 0.05. It changes nothing."
        if charged["differs"]
        else "Within 0.05 of the quoted figure."
    )
    cost_row = [_fmt(cost["chargedPerYear"]), _fmt(cost["nettedPerYear"]), _fmt(cost["savingPercent"])]
    part_rows = [[key, _fmt(row["sum"]), _fmt(row["share"])] for key, row in report["btcEth"].items()]
    year_rows = [[str(y["year"]), str(y["days"]), _fmt(y["net"])] for y in report["byYear"]]
    return [
        "\n\n".join(
            [
                f"## Outcome: {report['outcome']}",
                _table(["Line", "Figure", "Limit", "State"], outcome_rows),
                _even_text(report["evenBook"]),
            ]
        ),
        "\n".join(["## Limits", "", *(f"- {text}" for text in LIMITS)]),
        "## Lines\n\n" + _table(["Record", "Annual mean net", "Annual net Sharpe", "Tested Sharpe"], record_rows),
        "## Cost\n\n" + _table(["Charged per year", "Netted per year", "Saving in percent"], [cost_row]),
        "## Best five\n\n" + _table(["Coin", "Sum", "Share of the total"], coin_rows) + "\n\n" + cross_text,
        "## Bitcoin and Ether\n\n" + _table(["Coin", "Sum", "Share of the total"], part_rows),
        "## Over time\n\n"
        + _table(["Year", "Days", "Net"], year_rows)
        + f"\n\nBest calendar quarter: {quarter['quarter']}, share of the total {_fmt(quarter['share'])}.\n"
        + f"Item 4 of clause C1 would hold: {'yes' if item['holds'] else 'no'} "
        + f"({item['yearsAgreeing']} of {item['yearsHeld']} counted years agree, {item['yearsNeeded']} needed).",
        "## Charged cost\n\n"
        + f"Annual net Sharpe at charged cost: {_fmt(charged['annualNetSharpe'])}, quoted {charged['quoted']}. {note}",
        f"## Span J\n\nFirst day {span['first']}, last day {span['last']}, {span['days']} days.",
    ]


def _results(figures: Figures, days: np.ndarray) -> list[Result]:
    years = _years_of(days[figures.first :])
    out = []
    for position, record_id in enumerate(RECORD_IDS):
        gross, net = figures.series[record_id]
        rows = []
        for year in np.unique(years):
            of_year = years == year
            # Only line 1 is split by year. No other split was declared.
            rows.append(
                Year(
                    year=int(year),
                    n=int(of_year.sum()),
                    gross=float(gross[of_year].sum()) if position == 0 else None,
                    net=float(net[of_year].sum()) if position == 0 else None,
                )
            )
        segment = Segment(label=SEGMENT_LABEL, years=tuple(rows), gross=float(gross.sum()), net=float(net.sum()))
        cost = TWIN_COST_TEXT if position >= len(RECORD_IDS) - TWINS else COST_TEXT
        out.append(Result(record_id=record_id, cost=cost, segments=(segment,), notes=NOTES))
    return out


# 6. The study for the runner


def parse_config(config: object) -> None:
    """Refuse any config but the two flags (true), the bootstrap seed and exactly the three datasets."""
    if not isinstance(config, dict):
        raise ConfigError("config must be a dict")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(str(key) for key in config if key not in CONFIG_KEYS)
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true")
    seed = config["seed"]
    if not isinstance(seed, int) or isinstance(seed, bool) or seed != BOOT_SEED:
        raise ConfigError(f"config['seed'] must be the bootstrap seed {BOOT_SEED}")
    datasets = config["datasets"]
    if not (
        isinstance(datasets, list)
        and len(datasets) == len(DATASET_KINDS)
        and all(isinstance(d, dict) and isinstance(d.get("id"), str) for d in datasets)
        and {d["id"]: d.get("kind") for d in datasets} == DATASET_KINDS
    ):
        raise ConfigError(f"config['datasets'] must hold exactly the datasets {DATASET_KINDS}, each once")


def _bound_run(context: Context) -> Path:
    """The folder of the XS2 run of record, bound to the run log of the out root and to the recorded hashes."""
    from sandbox import k1_components

    bound = k1_components.bind_run(context.run_dir.parents[2], "xs2", XS2_RUN_ID)
    k1_components.check_hashes(bound, XS2_HASHES)
    return bound.run_dir


def plan(context: Context) -> list[Planned]:
    """The seven records, after every refusal that needs no figure: config, fingerprints, run and artifact hashes. No
    stored column is read here."""
    parse_config(context.config)
    found = {entry["id"]: entry["sha256"] for entry in context.datasets}
    for dataset_id, digest in DATASET_HASHES.items():
        if found.get(dataset_id) != digest:
            raise ConfigError(f"the fingerprint of dataset {dataset_id} differs from the one of the XS2 run")
    _bound_run(context)
    return [
        Planned(
            record_id=record_id,
            kind="control",
            universe=UNIVERSE,
            span=SPAN,
            input=INPUT,
            horizon=HORIZON,
            target="control",
            configurations=1,
        )
        for record_id in RECORD_IDS
    ]


# The look-ahead case

_CAUSAL_DAYS = 40
_CAUSAL_DAY0 = 19_358  # 2023-01-01 as a day number since 1970-01-01
_CAUSAL_CELLS = 2
_CAUSAL_COINS = 3


def _causal_frame() -> pd.DataFrame:
    """A deterministic frame of 40 days: `dayTime` and, for two cells and three coins, a weight and a return."""
    rows = np.arange(_CAUSAL_DAYS, dtype=np.float64)
    columns: dict[str, np.ndarray] = {"dayTime": (_CAUSAL_DAY0 + np.arange(_CAUSAL_DAYS)) * book.DAY_MS}
    for c in range(_CAUSAL_CELLS):
        for i in range(_CAUSAL_COINS):
            columns[f"weight_{c}_{i}"] = 0.1 * np.sin(0.7 * rows + c + 2 * i)
            columns[f"return_{c}_{i}"] = 0.02 * np.cos(0.3 * rows + 3 * c + i)
    return pd.DataFrame(columns)


def _causal_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The open trade of the mean weight per coin. The return of day d is read for day d + 1 only, through `netted`."""

    def mean_of(prefix: str) -> np.ndarray:
        layers = [
            np.column_stack([frame[f"{prefix}_{c}_{i}"].to_numpy(np.float64) for i in range(_CAUSAL_COINS)])
            for c in range(_CAUSAL_CELLS)
        ]
        return np.mean(layers, axis=0)

    W_mean = mean_of("weight")
    # CHOICE: a coin has one return series, so the two cells' return columns are averaged into it.
    R = mean_of("return")
    open_trade = netted(W_mean, R, np.zeros(W_mean.shape, dtype=bool))[0]
    return pd.DataFrame({f"open_{i}": open_trade[:, i] for i in range(_CAUSAL_COINS)}, index=frame.index)


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """One case: the netted open trade at day d reads no row after d. It does not exercise the stored files or the
    last-bar flag (which by its definition reads the next day's bar)."""
    return [CausalCase("tf1-causal-netted", _causal_build, _causal_frame())]


def run(context: Context, planned: Sequence[Planned]) -> StudyOutput:
    """The checks, then the figures, then `tf1.json`. A `NotReadable` leaves this function, so the runner logs seven
    failed records, which are charged, and no figure."""
    from sandbox.studies import xs2_flow_activity as xs2

    parse_config(context.config)
    if [item.record_id for item in planned] != list(RECORD_IDS):
        raise ConfigError("the planned records differ from the records of TF1")
    xs2_dir = _bound_run(context)
    panel = xs2.load_flow(context.paths).panel
    R, last_bar = book.daily_returns(panel)
    cells = load_inputs(xs2_dir, panel)
    figures = analyse(cells, panel.days, list(panel.symbols), R, last_bar)
    results = _results(figures, panel.days)
    sections = _sections(figures.report)
    text = json.dumps(figures.report, indent=2, allow_nan=False)
    context.run_dir.mkdir(parents=True, exist_ok=True)
    with open(context.run_dir / ARTIFACT, "x", encoding="utf-8") as handle:
        handle.write(text + "\n")
    return StudyOutput(results=results, sections=sections, artifacts=[ARTIFACT], header=list(HEADER_LINES))


# 7. The synthetic command


def _day_number(text: str) -> int:
    return int(np.datetime64(text, "D").astype(np.int64))


def _synthetic_days() -> np.ndarray:
    return (_day_number(SYNTH_FIRST_DAY) + np.arange(SYNTH_DAYS, dtype=np.int64)) * book.DAY_MS


def synthetic_means(truth: str) -> np.ndarray:
    """The true daily mean per coin-day (1,570 by 30) of a truth of the study brief.

    # CHOICE: "true net annual Sharpe 1.3" is read as the mean over all days of the true daily profit over the standard
    # deviation of the noise. The variation of the true mean over time (the two episodes) is not counted in that
    # deviation.
    """
    mu = SYNTH_SHARPE / math.sqrt(YEAR_DAYS) * SYNTH_BOOK_SD
    total = mu * SYNTH_DAYS
    out = np.zeros((SYNTH_DAYS, SYNTH_COINS))
    first_day = _day_number(SYNTH_FIRST_DAY)
    if truth == "even":
        out[:] = mu / SYNTH_COINS
    elif truth == "five-half":
        out[:, :BEST] = mu / 2 / BEST
        out[:, BEST:] = mu / 2 / (SYNTH_COINS - BEST)
    elif truth == "five-all":
        out[:, :BEST] = mu / BEST
    elif truth == "one-episode":
        out[:, 1:] = mu / 2 / (SYNTH_COINS - 1)
        begin = _day_number(SYNTH_EPISODE_START) - first_day
        out[begin : begin + SYNTH_EPISODE_DAYS, 0] = total / 2 / SYNTH_EPISODE_DAYS
    elif truth == "one-quarter":
        begin, end = (_day_number(text) - first_day for text in SYNTH_QUARTER)
        out[begin:end, :10] = total / ((end - begin) * 10)
    else:
        raise ValueError(f"unknown truth {truth!r}")
    return out


def _synthetic_rates(books: int) -> dict[str, dict[str, dict[str, float] | None]]:
    days = _synthetic_days()
    abs_weight = np.full((SYNTH_DAYS, SYNTH_COINS), 1.0 / SYNTH_COINS)
    rng = np.random.default_rng([SYNTH_SEED, SYNTH_INDEX_KEY])
    indices = book.bootstrap_indices_fast(SYNTH_DAYS, DRAWS, rng, mean_block=MEAN_BLOCK)
    counts = _draw_counts(indices, SYNTH_DAYS)
    noise_sd = SYNTH_BOOK_SD / math.sqrt(SYNTH_COINS)
    out: dict[str, dict[str, dict[str, float] | None]] = {}
    for truth_index, truth in enumerate(TRUTHS):
        means = synthetic_means(truth)
        hits = dict.fromkeys((name for name, _ in RATE_NAMES), 0)
        for number in range(books):
            book_rng = np.random.default_rng([SYNTH_SEED, truth_index, number])
            x = means + book_rng.normal(0.0, noise_sd, means.shape)
            mean_net = float(x.sum(axis=1).mean())
            cross_ends = float(cross_fitted_removal(x, days)[0].mean()) < KEEP_SHARE * mean_net
            forced = float(x[:, BEST:].sum(axis=1).mean()) < KEEP_SHARE * mean_net
            below = _p_from_counts(x, abs_weight, counts) < P_EVEN_MIN
            literal = float(literal_removal(x)[0].mean()) <= 0.0
            hits["crossEnds"] += cross_ends
            hits["crossEndsForced"] += forced
            hits["pEvenBelow"] += below
            hits["neitherFires"] += not cross_ends and not below
            hits["literalNotAboveZero"] += literal
            hits["allThreePass"] += not cross_ends and not below and not literal
        rows: dict[str, dict[str, float] | None] = {}
        for name, _ in RATE_NAMES:
            if name == "crossEndsForced" and truth not in FIVE_TRUTHS:
                rows[name] = None
                continue
            rate = hits[name] / books
            rows[name] = {"rate": rate, "se": math.sqrt(rate * (1.0 - rate) / books)}
        out[truth] = rows
    return out


def run_synthetic(books: int, out: Path) -> str:
    """Measure the lines on made-up books, write `tf1-synthetic.json` and `tf1-synthetic.md`, return the table."""
    if books < MIN_BOOKS:
        raise ValueError(f"--books must be at least {MIN_BOOKS}")
    out = Path(out)
    for name in (SYNTH_JSON, SYNTH_MD):
        if (out / name).exists():
            raise ValueError(f"{name} exists already in the output folder")
    out.mkdir(parents=True, exist_ok=True)
    rates = _synthetic_rates(books)

    def cell(row: dict[str, float] | None) -> str:
        return "n/a" if row is None else f"{row['rate']:.3f} ({row['se']:.3f})"

    rows = [[truth, *(cell(rates[truth][name]) for name, _ in RATE_NAMES)] for truth in TRUTHS]
    table = "\n".join(
        [
            f"{runlog.MARK}. Made-up books, {books} per truth, {DRAWS} draws. Rate (standard error).",
            "",
            _table(["Truth", *(label for _, label in RATE_NAMES)], rows),
        ]
    )
    payload = {"mark": runlog.MARK, "books": books, "draws": DRAWS, "seed": SYNTH_SEED, "truths": rates}
    with open(out / SYNTH_JSON, "x", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    with open(out / SYNTH_MD, "x", encoding="utf-8") as handle:
        handle.write(table + "\n")
    return table


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.tf1_taker_flow_checks")
    parser.add_argument("--synthetic", action="store_true", required=True)
    parser.add_argument("--books", type=int, required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        print(run_synthetic(args.books, Path(args.out)))
    except (OSError, ValueError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
