"""The single-coin part of study C1m: states, trades, the series, the two nulls and the baseline. SANDBOX,
exploration, no claim.

The specification is the study brief `briefs/C1m-carry-positioning-draft5.md` ("The grid" (single-coin cells), "Funding
as an input and as a cost", "Single-coin cells, universe and the series", "Pass wording", "What the scan reads", engine
part 6) and build brief 31c2. A single-coin cell is a state rule on one coin's own signal: the coin is long, short or
flat on each day by where the signal stands against the coin's own previous 365 values. The trades are the M1 trades
(`measures.rule_trades`, `net_of_cost`, `trade_funding`, `atlas.bar_returns`), so the two frames a line returns have the
columns and dtypes of M1's `daily.parquet` and `trades.parquet` and the scan's M1 series builder reads them.

Panel days and bar rows. A coin's bars are the rows of the panel on which the coin has a bar (`book.has_bar`), in day
order. A day with no bar is flat whatever the signal says, so a run of one sign never spans one. `rule_trades` works on
rows: the state of day d is known at the open of day d + 1, so a trade is entered at the open of the row after the first
day of its run and left at the open of the row after the EXIT SIGNAL, the first day that is not in the run's sign (M1
clarification 12 and M1's episodes: the exit signal is the first bar out of the state). On a coin with a missing day the
fill is the next bar that exists, as M1 fills on its own rows. The held position of a bar is the position from its open
to the next row's open, so the position held over day d depends on the states of days before d only.

The nulls keep every position that the real inputs gave, each on its real bar, and change only the bars' returns
(`surrogates.joint_surrogates` and `joint_sign_surrogates`, M1's seeds). The states are computed once, from the real
signal, and never from a surrogate bar. The module reads no file, no pull and no network, and prints nothing. The study
module, the writers of the two parquet files, the scan builder and the calibration are later briefs.

The single-coin series has no start day (M1's rule, forced by `scan._check_daily`, which needs every bar day of the
rebuilt coin): for the five metrics signals about half of the days are zero before the first state. The nulls are
unaffected (the real figure and the draws share the zeros), and items 2 and 4 of the scan read a diluted series, which
is conservative. The scan's builder of these lines must load the bars with the panel's missing-bar rule (a bar with zero
volume and open = high = low = close is a missing day, `book.panel_from_frames`), because `entryIdx` and `exitIdx` of
`trades.parquet` are rows of the coin's present days.

Segment totals are simple sums of daily simple returns of the rule's series (the sum over the coins of 1 / N times the
coin's net simple return that day, N the number of coins of the panel, a coin with no position or no bar contributing
zero). Nothing is compounded. The tested figure is the mean net LOG return per bar of the segment without funding.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from r4.stats import p_value
from sandbox import EXPLORE_END_MS, book
from sandbox import c1m_declaration as decl
from sandbox import costs as sandbox_costs
from sandbox.atlas import bar_returns
from sandbox.bars import BAR_COLUMNS, DAY_MS
from sandbox.c1m_features import Scores, signal_matrix
from sandbox.measures import HOUR_MS, TRADE_COLUMNS, baseline_episodes, net_of_cost, rule_trades, trade_funding
from sandbox.surrogates import BLOCK_BARS, joint_sign_surrogates, joint_surrogates

ERA = "perp"
TIMEFRAME = "1d"
NULL_NAME = "joint-block-shuffle"
SIGN_NULL_NAME = "joint-sign-flip"
NULLS = (NULL_NAME, SIGN_NULL_NAME)
# CHOICE: copies of the constants of `studies/m1_atlas.py` (the production file may not import from `sandbox.studies`):
# `ERA_CODES["perp"]`, `TIMEFRAME_CODES["1d"]` and `SIGN_SEED_TAG`. The stream of a draw is
# `[module seed, ERA_CODE, TIMEFRAME_CODE, draw]`, and a sign draw appends `SIGN_SEED_TAG`. A test ties each to M1's.
ERA_CODE = 0
TIMEFRAME_CODE = 2
SIGN_SEED_TAG = 1
# The spec asks for at least 200 draws. The default is 200. A smaller number is allowed so that a test can run few.
DRAWS = 200

FUNDING_COLUMNS = ("time", "rate", "intervalHours")
RECORD_COLUMNS = ("recordId", "era", "timeframe", "symbol")
DAILY_COLUMNS = (*RECORD_COLUMNS, "day", "bars", "gross", "cost", "net", "longNet", "shortNet")
FUNDING_RESULT_COLUMNS = ("fundingPaid", "covered", "atIntervalChange")
TRADES_COLUMNS = (*RECORD_COLUMNS, *TRADE_COLUMNS, "net", *FUNDING_RESULT_COLUMNS)
_DAILY_SUMS = ("gross", "cost", "longNet", "shortNet")

__all__ = [
    "DAILY_COLUMNS",
    "DRAWS",
    "NULLS",
    "NULL_NAME",
    "SIGN_NULL_NAME",
    "TRADES_COLUMNS",
    "DaySeries",
    "PositionBook",
    "Segment",
    "SingleLine",
    "SingleResult",
    "baseline_line",
    "episodes_from_states",
    "figures_on_bars",
    "line_from_states",
    "percentile_bands",
    "position_book",
    "prepare_segment",
    "real_line",
    "score_single_cells",
    "single_states",
    "states_from_bands",
    "surrogate_frames",
]

DrawFunction = Callable[["PositionBook", Mapping[str, pd.DataFrame]], np.ndarray]


# 1. The segment: the coins' bars, their funding and their cost


def _cost(symbol: str) -> float:
    """The cost of one side of a coin, as M1 gets it.

    # CHOICE: copy of `studies/m1_atlas._cost` (an underscore name of another module is not imported, and the
    # production file never imports from `sandbox.studies`): the taker fee plus the coin's own slippage of
    # `sandbox/costs.py`. A test pins it for the ten signal coins.
    """
    return sandbox_costs.cost_per_side(symbol, None, fee=sandbox_costs.BINANCE_FUTURES_TAKER_FEE, tail_bps=None)


@dataclass(frozen=True, eq=False)
class Segment:
    """The real inputs of a call: the panel's coins as bar frames, each coin's funding and cost per side."""

    panel: book.Panel
    symbols: tuple[str, ...]
    frames: dict[str, pd.DataFrame]
    row_of_day: dict[str, np.ndarray]
    funding: dict[str, pd.DataFrame | None]
    costs: dict[str, float]


def _check_panel(panel: book.Panel, shape_of: np.ndarray | None = None) -> None:
    if not isinstance(panel, book.Panel):
        raise ValueError("panel must be a book.Panel")
    if int(panel.days[-1]) >= EXPLORE_END_MS:
        raise ValueError("the panel reaches 2025-01-01 or later: the sealed span is not read")
    if shape_of is not None and shape_of.shape != panel.open.shape:
        raise ValueError(f"the signal must have the panel's shape {panel.open.shape}, got {shape_of.shape}")


def _check_scores_panel(panel: book.Panel, scores_panel: book.Panel) -> None:
    """Refuse a `scores_panel` whose symbols, days or shape differ from the panel's, naming the first difference.

    `Scores` carries no panel, so the caller names the panel the scores were built on (`DailyInputs.panel` of the
    `scores_from_daily` call) and it must be the panel of the call.
    """
    if not isinstance(scores_panel, book.Panel):
        raise ValueError("scores_panel must be a book.Panel")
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
    if scores_panel.open.shape != panel.open.shape:
        raise ValueError(
            f"the scores were built on another panel: the shape is {scores_panel.open.shape} against {panel.open.shape}"
        )


def prepare_segment(
    panel: book.Panel,
    funding: Mapping[str, pd.DataFrame | None],
    costs: Mapping[str, float] | None = None,
) -> Segment:
    """The segment of a call from a panel of the signal coins, one funding frame per symbol and the cost per side.

    The funding frames hold `time`, `rate` and `intervalHours` (`measures.trade_funding` refuses another shape). A
    symbol with no entry or a None entry has unknown funding: its trades are not covered. `costs` defaults to M1's
    cost of each symbol (`costs.cost_per_side` with no rank, so a symbol outside the table of `r4/costs.py` is
    refused). A ValueError is raised for a panel whose last day is at or after 2025-01-01 (the sealed span is not
    read), for a funding frame holding a row that rounds to the hour at or after `EXPLORE_END_MS` (a settlement of the
    sealed span would be charged to a trade marked open at the last close), for a coin with fewer than two bars and for
    a bar with a price that is not finite and above zero.
    """
    _check_panel(panel)
    for symbol, frame in funding.items():
        if (
            frame is not None
            and "time" in frame.columns
            and len(frame)
            and int(frame["time"].max()) + HOUR_MS // 2 >= EXPLORE_END_MS
        ):
            # the settlement charge rounds a stamp to the hour (see `_settlement_charges`), so a stamp in the last half
            # hour before the end would be charged on a day of the sealed span
            raise ValueError(f"{symbol}: the funding frame holds a row dated at or after 2025-01-01 (the sealed span)")
    frames: dict[str, pd.DataFrame] = {}
    rows: dict[str, np.ndarray] = {}
    for j, symbol in enumerate(panel.symbols):
        present = np.isfinite(panel.open[:, j])
        if int(present.sum()) < 2:
            raise ValueError(f"{symbol}: a coin needs at least 2 bars")
        fields = {name: getattr(panel, name)[present, j] for name in ("open", "high", "low", "close")}
        for name, values in fields.items():
            if not (np.isfinite(values) & (values > 0.0)).all():
                raise ValueError(f"{symbol}: {name} must be finite and greater than 0 on every bar")
        nan_column = np.full(int(present.sum()), np.nan, dtype=np.float64)
        frames[symbol] = pd.DataFrame(
            {
                "openTime": panel.days[present].astype(np.int64),
                **fields,
                "volume": panel.volume[present, j],
                "quoteVolume": panel.quote_volume[present, j],
                "trades": nan_column,
                "takerBuyVolume": nan_column.copy(),
            }
        )[list(BAR_COLUMNS)]
        row_of_day = np.full(len(panel.days), -1, dtype=np.int64)
        row_of_day[present] = np.arange(int(present.sum()), dtype=np.int64)
        rows[symbol] = row_of_day
    cost_of = {symbol: _cost(symbol) for symbol in panel.symbols} if costs is None else dict(costs)
    missing = [symbol for symbol in panel.symbols if symbol not in cost_of]
    if missing:
        raise ValueError(f"no cost for {missing}")
    return Segment(
        panel=panel,
        symbols=panel.symbols,
        frames=frames,
        row_of_day=rows,
        funding={symbol: funding.get(symbol) for symbol in panel.symbols},
        costs={symbol: float(cost_of[symbol]) for symbol in panel.symbols},
    )


# 2. States


def percentile_bands(signal: np.ndarray, q: int) -> tuple[np.ndarray, np.ndarray]:
    """The q-th and the (100 - q)-th percentile of each coin's previous values of the signal, day by day.

    For day t the window is the up to `PERCENTILE_WINDOW` (365) daily values of days t - 365 to t - 1, never day t. It
    needs at least `PERCENTILE_MIN_FINITE` (250) finite values among them, else both thresholds are NaN. The percentile
    is `numpy.percentile` with linear interpolation of the finite values of the window.

    # CHOICE: near the start of the panel the window holds fewer than 365 days (there are no earlier days), and it
    # still qualifies with 250 finite values among the days it has. A value that is not finite (NaN or an infinity) is
    # a missing value.
    """
    window = decl.PERCENTILE_WINDOW
    need = decl.PERCENTILE_MIN_FINITE
    values = np.asarray(signal, dtype=np.float64)
    if values.ndim != 2:
        raise ValueError("signal must be a 2-D (days, coins) array")
    t_len, n_coins = values.shape
    high = np.full(values.shape, np.nan, dtype=np.float64)
    low = np.full(values.shape, np.nan, dtype=np.float64)
    finite = np.isfinite(values)
    clean = np.where(finite, values, np.nan)
    prefix = np.vstack([np.zeros((1, n_coins), dtype=np.int64), np.cumsum(finite, axis=0, dtype=np.int64)])
    days = np.arange(t_len)
    levels = [float(q), float(100 - q)]
    for j in range(n_coins):
        padded = np.concatenate([np.full(window, np.nan, dtype=np.float64), clean[:, j]])
        windows = sliding_window_view(padded, window)[:t_len]
        count = prefix[days, j] - prefix[np.maximum(days - window, 0), j]
        eligible = count >= need
        full = eligible & (count == window)
        rows = np.flatnonzero(full)
        if rows.size:
            both = np.percentile(windows[rows], levels, axis=1)
            high[rows, j] = both[0]
            low[rows, j] = both[1]
        for t in np.flatnonzero(eligible & ~full).tolist():
            held = windows[t]
            both = np.percentile(held[np.isfinite(held)], levels)
            high[t, j] = both[0]
            low[t, j] = both[1]
    return high, low


def states_from_bands(
    signal: np.ndarray, has_bar: np.ndarray, high: np.ndarray, low: np.ndarray, direction: str
) -> np.ndarray:
    """The int8 states (+1, -1, 0) of a signal against its bands.

    HIGH is the signal at or above the high threshold and LOW at or below the low one. A day with both true, a missing
    signal, a missing threshold or no bar is flat. `follow` is long when HIGH and short when LOW, `fade` the mirror.
    """
    if direction not in decl.SINGLE_DIRECTIONS:
        raise ValueError(f"direction must be one of {decl.SINGLE_DIRECTIONS}")
    valid = has_bar & np.isfinite(signal) & np.isfinite(high) & np.isfinite(low)
    is_high = valid & (signal >= high)
    is_low = valid & (signal <= low)
    states = np.where(is_high & ~is_low, 1, np.where(is_low & ~is_high, -1, 0)).astype(np.int8)
    return states if direction == "follow" else (-states).astype(np.int8)


def single_states(
    scores: Scores, panel: book.Panel, cell: decl.C1mSingleCell, *, scores_panel: book.Panel
) -> np.ndarray:
    """The int8 states (days x coins of the panel, +1, -1 or 0) of one single-coin cell, from the real signal only.

    The coin's signal series is `c1m_features.signal_matrix(scores, cell.signal, cell.L)`. The delay does not change a
    state. `scores_panel` is the panel the scores were built on and must have the symbols, days and shape of `panel`
    (a ValueError names the first difference).
    """
    _check_scores_panel(panel, scores_panel)
    signal = signal_matrix(scores, cell.signal, cell.L)
    _check_panel(panel, signal)
    high, low = percentile_bands(signal, cell.q)
    return states_from_bands(signal, book.has_bar(panel), high, low, cell.direction)


# 3. Episodes, trades and the series of one line


def episodes_from_states(states: np.ndarray, row_of_day: np.ndarray) -> tuple[pd.DataFrame, int]:
    """The episodes frame `measures.rule_trades` needs from one coin's states over the panel's days, and a count.

    An episode is a maximal run of one sign over consecutive days. `row_of_day` maps each panel day to the coin's bar
    row, -1 where it has no bar, and a day with no bar is flat, so a run never spans one. `knownIdx` is the row of the
    run's first day (the state of a day is known at the open of the next, so the trade is entered at the open of the
    row after it). The EXIT SIGNAL is the first day after the run, the first day that is not in the run's sign (a flat
    day, a day of the other sign or a day with no bar), and `rule_trades` leaves at the open of the row after `endIdx`:
    - the day after the run has a bar: `endIdx` is its row, so the exit is the open of the day after the exit signal
      day (M1 clarification 12, as `episodes._d2_core` and `measures.baseline_episodes`), `complete` True;
    - the day after the run has no bar: `endIdx` is the row of the run's last day, so the exit is the next bar that
      exists, the first existing open at or after the open of the day after the exit signal day, `complete` True;
    - the run reaches the panel's last day: the exit signal is not seen, `complete` False (`endIdx` is the last day's
      row) and `rule_trades` marks the trade open at the last close;
    - the exit signal day is the panel's last day: `complete` True, as M1 does for an episode that ends on the last bar,
      and `rule_trades` marks the trade open at the last close because the fill would be beyond the data.

    # CHOICE: when the day after the run has no bar, the exit is the next bar that exists (`endIdx` is the row of the
    # run's last day), the first existing open at or after the open of the day after the exit signal day.
    # CHOICE: an exit signal on the panel's last day is `complete` True (M1's `_d2_core` appends a closed episode when
    # the exit is first seen on the last bar), and `rule_trades` marks the trade open at the last close.
    # CHOICE: a complete run whose entry row and exit row coincide (a one-day run followed by a day with no bar: entered
    # and left at the same open) has zero exposure and is not an episode, so it pays no cost. The second value returned
    # is the number of such runs.
    """
    s = np.asarray(states, dtype=np.int64).copy()
    rows = np.asarray(row_of_day, dtype=np.int64)
    if s.shape != rows.shape or s.ndim != 1:
        raise ValueError("states and row_of_day must be 1-D arrays of the same length")
    s[rows < 0] = 0
    before = np.concatenate(([0], s[:-1]))
    after = np.concatenate((s[1:], [0]))
    starts = np.flatnonzero((s != 0) & (before != s))
    ends = np.flatnonzero((s != 0) & (after != s))
    at_end = ends == len(s) - 1
    exit_day = np.minimum(ends + 1, len(s) - 1)
    exit_has_bar = ~at_end & (rows[exit_day] >= 0)
    end_row = np.where(exit_has_bar, rows[exit_day], rows[ends]).astype(np.int64)
    known_row = rows[starts].astype(np.int64)
    complete = ~at_end
    zero_exposure = complete & (end_row == known_row)
    keep = ~zero_exposure
    frame = pd.DataFrame(
        {
            "sign": s[starts][keep].astype(np.int64),
            "knownIdx": known_row[keep],
            "endIdx": end_row[keep],
            "complete": complete[keep],
        }
    )
    return frame, int(zero_exposure.sum())


def _holding(n: int, trades: pd.DataFrame) -> np.ndarray:
    """The position held from each row's open to the next row's open: +1, -1 or 0, as `atlas.bar_returns` holds it.

    A trade holds from its entry row up to the row before its exit row. A trade marked open at the end holds its last
    row too, and `bar_returns` closes it at that row's close.
    """
    sign = trades["sign"].to_numpy(dtype=np.int64)
    entry = trades["entryIdx"].to_numpy(dtype=np.int64)
    leave = trades["exitIdx"].to_numpy(dtype=np.int64)
    marked = trades["markedOpen"].to_numpy(dtype=bool)
    change = np.zeros(n, dtype=np.int64)
    np.add.at(change, entry, sign)
    np.add.at(change, leave, -sign)
    held = np.zeros(n, dtype=np.int64)
    held[:-1] = np.cumsum(change)[:-1]
    held[-1] = int(sign[marked].sum())
    return held


def _daily_of(returns: pd.DataFrame) -> pd.DataFrame:
    """One coin's per bar returns summed by the UTC day of the bar's open time, in day order.

    # CHOICE: copy of `studies/m1_atlas._daily_of`. A test pins it.
    """
    open_time = returns["openTime"].to_numpy(dtype=np.int64)
    day = open_time // DAY_MS * DAY_MS
    starts = np.flatnonzero(np.concatenate(([True], day[1:] != day[:-1]))) if len(day) else np.empty(0, np.int64)
    sums = {name: np.add.reduceat(returns[name].to_numpy(dtype=np.float64), starts) for name in _DAILY_SUMS}
    return pd.DataFrame(
        {
            "day": day[starts],
            "bars": np.diff(np.append(starts, len(day))).astype(np.int32),
            "gross": sums["gross"],
            "cost": sums["cost"],
            "net": sums["gross"] - sums["cost"],
            "longNet": sums["longNet"],
            "shortNet": sums["shortNet"],
        }
    )


def _settlement_charges(trades: pd.DataFrame, funding: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """The settlement time (rounded to the hour) and the charge of every settlement of every trade, in trade order.

    A trade takes the settlements in (entryTime, exitTime] and each costs the trade's sign times the rate, whatever the
    trade's `covered` flag (Amendment 1, A1.1).

    # CHOICE: copy of `scan.settlement_charges` (this file may not import the scan, which imports the studies). A test
    # pins it.
    """
    entry = trades["entryTime"].to_numpy(dtype=np.int64)
    leave = trades["exitTime"].to_numpy(dtype=np.int64)
    sign = trades["sign"].to_numpy(dtype=np.int64)
    rounded = ((funding["time"].to_numpy(dtype=np.int64) + HOUR_MS // 2) // HOUR_MS) * HOUR_MS
    order = np.argsort(rounded, kind="mergesort")
    times = rounded[order]
    rates = funding["rate"].to_numpy(dtype=np.float64)[order]
    first = np.searchsorted(times, entry, side="right")
    stop = np.searchsorted(times, leave, side="right")
    settled: list[int] = []
    amounts: list[float] = []
    for k in range(len(trades)):
        for j in range(int(first[k]), int(stop[k])):
            settled.append(int(times[j]))
            amounts.append(float(sign[k]) * float(rates[j]))
    return np.array(settled, dtype=np.int64), np.array(amounts, dtype=np.float64)


def _sum_by_day(day: np.ndarray, *columns: np.ndarray) -> tuple[np.ndarray, list[np.ndarray]]:
    """Sums of columns over each run of equal days, in bar order (the bars increase in time, so a day is one run)."""
    if len(day) == 0:
        return np.empty(0, np.int64), [np.empty(0, np.float64) for _ in columns]
    starts = np.flatnonzero(np.concatenate(([True], day[1:] != day[:-1])))
    return day[starts], [np.add.reduceat(column, starts) for column in columns]


def _open_to_open(frame: pd.DataFrame) -> np.ndarray:
    """The log return of each row from its open to the next row's open, and for the last row from its open to its close
    (the return that `bar_returns` charges a trade marked open at the end of the data)."""
    opens = frame["open"].to_numpy(dtype=np.float64)
    closes = frame["close"].to_numpy(dtype=np.float64)
    r = np.empty(len(frame), dtype=np.float64)
    r[:-1] = np.log(opens[1:] / opens[:-1])
    r[-1] = np.log(closes[-1] / opens[-1])
    return r


@dataclass(frozen=True, eq=False)
class DaySeries:
    """The rule's series over the days of a segment, each value the sum over the coins of 1 / N times the coin's figure.

    `net` is gross less cost less funding, `net_ex_funding` gross less cost, and `net_free` the net with each coin's own
    mean simple return per bar taken out of its held days (the drift-free series of rule C1).
    """

    days: np.ndarray
    gross: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    net: np.ndarray
    net_ex_funding: np.ndarray
    net_free: np.ndarray


def _coin_part(
    frame: pd.DataFrame,
    position: np.ndarray,
    trades: pd.DataFrame,
    side_cost: np.ndarray,
    funding: pd.DataFrame | None,
) -> dict[str, np.ndarray]:
    """One coin's figures by UTC day: the days with a bar or with a settlement, and the sums on each."""
    simple = np.expm1(_open_to_open(frame))
    drift = float(np.mean(simple))
    day = frame["openTime"].to_numpy(dtype=np.int64) // DAY_MS * DAY_MS
    days, (gross, cost, free) = _sum_by_day(day, position * simple, side_cost, position * (simple - drift))
    if funding is not None and len(funding) and len(trades):
        settled, amounts = _settlement_charges(trades, funding)
    else:
        settled, amounts = np.empty(0, np.int64), np.empty(0, np.float64)
    paid_days, inverse = np.unique(settled // DAY_MS * DAY_MS, return_inverse=True)
    paid = np.bincount(inverse, weights=amounts, minlength=len(paid_days)).astype(np.float64)
    coin_days = np.union1d(days, paid_days)
    out = {name: np.zeros(len(coin_days), dtype=np.float64) for name in ("gross", "cost", "funding", "free")}
    at = np.searchsorted(coin_days, days)
    out["gross"][at] += gross
    out["cost"][at] += cost
    out["free"][at] += free
    out["funding"][np.searchsorted(coin_days, paid_days)] += paid
    out["days"] = coin_days
    return out


def _day_series(parts: Sequence[dict[str, np.ndarray]], n_coins: int) -> DaySeries:
    days = np.unique(np.concatenate([part["days"] for part in parts]))
    total = {name: np.zeros(len(days), dtype=np.float64) for name in ("gross", "cost", "funding", "free")}
    for part in parts:
        at = np.searchsorted(days, part["days"])
        for name, values in total.items():
            values[at] += part[name] / n_coins
    return DaySeries(
        days=days,
        gross=total["gross"],
        cost=total["cost"],
        funding=total["funding"],
        net=total["gross"] - total["cost"] - total["funding"],
        net_ex_funding=total["gross"] - total["cost"],
        net_free=total["free"] - total["cost"] - total["funding"],
    )


def _mean(values: np.ndarray) -> float | None:
    return float(values.mean()) if values.size else None


@dataclass(frozen=True, eq=False)
class SingleLine:
    """One charged line scored on the real inputs: its positions, trades, series and the two frames of M1's files.

    `positions` and `side_cost` are the per coin arrays (one value per bar row) that the nulls reuse: the position held
    from the bar's open and the cost charged at the fills of the bar. `daily` and `trades_frame` hold the columns and
    dtypes of M1's `daily.parquet` and `trades.parquet` (`DAILY_COLUMNS`, `TRADES_COLUMNS`), the per coin parts in
    symbol order. The figures are over the whole segment: `gross`, `cost`, `funding`, `net` and `net_ex_funding` are the
    sums of `series`, `funding_paid_per_trade` is the mean `fundingPaid` of the covered trades and
    `mean_net_per_trade` the mean of gross less two costs over all trades (None where there is no trade).
    `zero_exposure` counts the runs that were not made trades because the entry and the exit fall on the same open.
    """

    line_id: str
    delay: int
    cell: decl.C1mSingleCell | None
    symbols: tuple[str, ...]
    positions: dict[str, np.ndarray]
    side_cost: dict[str, np.ndarray]
    trades: dict[str, pd.DataFrame]
    settled: dict[str, pd.DataFrame]
    series: DaySeries
    daily: pd.DataFrame
    trades_frame: pd.DataFrame
    n_trades: int
    open_at_end: int
    zero_exposure: int
    covered: int
    uncovered: int
    uncovered_at_change: int
    gross: float
    cost: float
    funding: float
    net: float
    net_ex_funding: float
    funding_paid_per_trade: float | None
    mean_net_per_trade: float | None


def _typed_columns(frame: pd.DataFrame, record_id: str, symbol: str) -> pd.DataFrame:
    count = len(frame)
    labels = {"recordId": record_id, "era": ERA, "timeframe": TIMEFRAME, "symbol": symbol}
    head = pd.DataFrame({name: pd.Series([value] * count, dtype="str") for name, value in labels.items()})
    return pd.concat([head, frame.reset_index(drop=True)], axis=1)


def _empty_trades_frame() -> pd.DataFrame:
    kinds: dict[str, str] = {name: "str" for name in RECORD_COLUMNS}
    kinds.update({"sign": "int64", "signalIdx": "int64", "exitSignalIdx": "int64", "entryIdx": "int64"})
    kinds.update({"exitIdx": "int64", "entryTime": "int64", "exitTime": "int64", "entryPrice": "float64"})
    kinds.update({"exitPrice": "float64", "gross": "float64", "markedOpen": "bool", "year": "int64"})
    kinds.update({"net": "float64", "fundingPaid": "float64", "covered": "bool", "atIntervalChange": "bool"})
    return pd.DataFrame({name: pd.Series([], dtype=kind) for name, kind in kinds.items()})[list(TRADES_COLUMNS)]


def line_from_states(
    segment: Segment,
    line_id: str,
    states: np.ndarray,
    delay: int,
    cell: decl.C1mSingleCell | None = None,
) -> SingleLine:
    """Score one line on the real inputs from its states (days x coins of the panel, +1, -1, 0).

    Per coin: the episodes of the states, `rule_trades` with `mark_open_at_end=True` and the delay, `net_of_cost` at the
    coin's cost per side and `trade_funding` on the coin's funding frame (a coin whose funding is None has unknown
    funding: `fundingPaid` NaN and `covered` False for every trade). No exit rule, stop or target.
    """
    if not isinstance(states, np.ndarray) or states.shape != segment.panel.open.shape:
        raise ValueError(f"states must be an array of the panel's shape {segment.panel.open.shape}")
    built = {
        symbol: episodes_from_states(states[:, j], segment.row_of_day[symbol])
        for j, symbol in enumerate(segment.symbols)
    }
    episodes = {symbol: frame for symbol, (frame, _) in built.items()}
    return _line_from_episodes(segment, line_id, episodes, delay, cell, sum(count for _, count in built.values()))


def _line_from_episodes(
    segment: Segment,
    line_id: str,
    episodes: Mapping[str, pd.DataFrame],
    delay: int,
    cell: decl.C1mSingleCell | None,
    zero_exposure: int = 0,
) -> SingleLine:
    parts: list[dict[str, np.ndarray]] = []
    daily_parts: list[pd.DataFrame] = []
    trade_parts: list[pd.DataFrame] = []
    positions: dict[str, np.ndarray] = {}
    side_costs: dict[str, np.ndarray] = {}
    trades_of: dict[str, pd.DataFrame] = {}
    settled_of: dict[str, pd.DataFrame] = {}
    for symbol in segment.symbols:
        frame = segment.frames[symbol]
        cost = segment.costs[symbol]
        trades, _ = rule_trades(episodes[symbol], frame, DAY_MS, delay=delay, mark_open_at_end=True)
        settled = trade_funding(trades, segment.funding[symbol])
        returns = bar_returns(trades, frame, cost)
        position = _holding(len(frame), trades)
        side_cost = returns["cost"].to_numpy(dtype=np.float64)
        positions[symbol] = position
        side_costs[symbol] = side_cost
        trades_of[symbol] = trades
        settled_of[symbol] = settled
        parts.append(_coin_part(frame, position, trades, side_cost, segment.funding[symbol]))
        daily_parts.append(_typed_columns(_daily_of(returns), line_id, symbol))
        order = np.argsort(trades["entryTime"].to_numpy(dtype=np.int64), kind="stable")
        ordered = trades.iloc[order].reset_index(drop=True)
        funded = settled.iloc[order].reset_index(drop=True)
        body = pd.concat([ordered, pd.DataFrame({"net": net_of_cost(ordered, cost)}), funded], axis=1)
        trade_parts.append(_typed_columns(body, line_id, symbol))

    series = _day_series(parts, len(segment.symbols))
    non_empty = [part for part in trade_parts if len(part)]
    trades_frame = pd.concat(non_empty, ignore_index=True) if non_empty else _empty_trades_frame()
    nets = np.concatenate([net_of_cost(trades_of[s], segment.costs[s]) for s in segment.symbols])
    paid = np.concatenate([settled_of[s]["fundingPaid"].to_numpy(dtype=np.float64) for s in segment.symbols])
    covered = np.concatenate([settled_of[s]["covered"].to_numpy(dtype=bool) for s in segment.symbols])
    changed = np.concatenate([settled_of[s]["atIntervalChange"].to_numpy(dtype=bool) for s in segment.symbols])
    return SingleLine(
        line_id=line_id,
        delay=delay,
        cell=cell,
        symbols=segment.symbols,
        positions=positions,
        side_cost=side_costs,
        trades=trades_of,
        settled=settled_of,
        series=series,
        daily=pd.concat(daily_parts, ignore_index=True),
        trades_frame=trades_frame,
        n_trades=int(nets.size),
        open_at_end=int(sum(int(t["markedOpen"].sum()) for t in trades_of.values())),
        zero_exposure=zero_exposure,
        covered=int(covered.sum()),
        uncovered=int((~covered).sum()),
        uncovered_at_change=int((~covered & changed).sum()),
        gross=float(series.gross.sum()),
        cost=float(series.cost.sum()),
        funding=float(series.funding.sum()),
        net=float(series.net.sum()),
        net_ex_funding=float(series.net_ex_funding.sum()),
        funding_paid_per_trade=_mean(paid[covered]),
        mean_net_per_trade=_mean(nets),
    )


def real_line(
    segment: Segment,
    scores: Scores,
    cell: decl.C1mSingleCell,
    *,
    scores_panel: book.Panel,
    _states: np.ndarray | None = None,
) -> SingleLine:
    """One charged single-coin line on the real inputs. `_states` is for `score_single_cells`, which shares bands.

    `scores_panel` is the panel the scores were built on, checked against the segment's panel as in `single_states`.
    """
    _check_scores_panel(segment.panel, scores_panel)
    states = single_states(scores, segment.panel, cell, scores_panel=scores_panel) if _states is None else _states
    return line_from_states(segment, decl.line_id(cell), states, cell.delay, cell)


def baseline_line(segment: Segment) -> SingleLine:
    """The control `c1m1-baseline` at delay 0: each coin holds the sign of its expanding-window mean return.

    The episodes are M1's (`measures.baseline_episodes`, on the coin's own bar rows) and the trades, the series and the
    two frames are built as for a cell. It has no state matrix and no nulls: it is a control.
    """
    episodes = {symbol: baseline_episodes(segment.frames[symbol]) for symbol in segment.symbols}
    return _line_from_episodes(segment, decl.SINGLE_BASELINE_ID, episodes, 0, None)


# 4. The nulls: fixed positions on surrogate bars


@dataclass(frozen=True, eq=False)
class PositionBook:
    """The real positions and fill costs of a set of lines, by coin: arrays of shape (lines, bar rows).

    A surrogate draw reads these arrays and never recomputes a position from a surrogate bar. `cost_cumulative` holds
    the running sum of `cost` along the rows with a leading zero column.
    """

    symbols: tuple[str, ...]
    rows: dict[str, int]
    positions: dict[str, np.ndarray]
    cost: dict[str, np.ndarray]
    cost_cumulative: dict[str, np.ndarray]


def position_book(lines: Sequence[SingleLine]) -> PositionBook:
    """The position book of lines scored on the same segment, in the order of `lines`."""
    if not lines:
        raise ValueError("lines must not be empty")
    symbols = lines[0].symbols
    positions = {s: np.vstack([line.positions[s] for line in lines]).astype(np.float64) for s in symbols}
    cost = {s: np.vstack([line.side_cost[s] for line in lines]) for s in symbols}
    cumulative = {s: np.concatenate([np.zeros((len(lines), 1)), np.cumsum(cost[s], axis=1)], axis=1) for s in symbols}
    return PositionBook(
        symbols=symbols,
        rows={s: positions[s].shape[1] for s in symbols},
        positions=positions,
        cost=cost,
        cost_cumulative=cumulative,
    )


def figures_on_bars(positions: PositionBook, bars: Mapping[str, pd.DataFrame]) -> np.ndarray:
    """The tested figure of every line of `positions` on a set of bars: the mean net log return per bar of the segment.

    Without funding, flat bars counted as zero, the cost charged at the fixed positions' fills, pooled over the coins'
    bars. The surrogate bar in row k of a coin carries the real position and the real fill cost of row k, so row k of a
    surrogate has the open time of real row k (`surrogates` keep the first rows' open times). A row of the real series
    with no surrogate bar (a shorter surrogate) contributes zero, position and cost.

    # CHOICE: the gross of row k is the position times the log return from the surrogate's open k to its open k + 1. The
    # last row of a surrogate that is as long as the real series is charged from its open to its close, which is what
    # `bar_returns` charges a trade marked open at the end. The last row of a shorter surrogate has no following bar,
    # so its position contributes zero. The mean divides by the number of surrogate bars, as `pooled_per_bar` does for
    # M1's draws.
    """
    n_lines = next(iter(positions.positions.values())).shape[0]
    net = np.zeros(n_lines, dtype=np.float64)
    total_rows = 0
    for symbol in positions.symbols:
        frame = bars[symbol]
        n_real = positions.rows[symbol]
        n_s = len(frame)
        if n_s < 1 or n_s > n_real:
            raise ValueError(f"{symbol}: a surrogate has {n_s} bars, the real series {n_real}")
        r = _open_to_open(frame)
        held = positions.positions[symbol][:, :n_s]
        # A sum along each row (pairwise, one line at a time), not a matrix product: the figure of a line must not
        # change with the number of lines that are scored beside it.
        gross = (held * r[None, :]).sum(axis=1)
        if n_s < n_real:
            gross = gross - held[:, n_s - 1] * r[n_s - 1]
        net += gross - positions.cost_cumulative[symbol][:, n_s]
        total_rows += n_s
    return net / total_rows


def surrogate_frames(
    frames: Mapping[str, pd.DataFrame], null: str, draw: int, module_seed: int = decl.MODULE_SEED
) -> dict[str, pd.DataFrame]:
    """One draw of one null: the surrogate bars of every coin, as M1 draws them for the perp era at 1d.

    The block shuffle uses `default_rng([module_seed, ERA_CODE, TIMEFRAME_CODE, draw])` and `BLOCK_BARS["1d"]`, the sign
    draw the same stream with `SIGN_SEED_TAG` appended. The draw depends on the bars, the seed and the draw number only.
    """
    stream = [module_seed, ERA_CODE, TIMEFRAME_CODE, draw]
    step = DAY_MS
    if null == NULL_NAME:
        rng = np.random.default_rng(stream)
        surrogate, _ = joint_surrogates(dict(frames), step, BLOCK_BARS[TIMEFRAME], rng)
        return surrogate
    if null == SIGN_NULL_NAME:
        rng = np.random.default_rng([*stream, SIGN_SEED_TAG])
        return joint_sign_surrogates(dict(frames), step, rng)
    raise ValueError(f"unknown null {null!r}, C1m runs {list(NULLS)}")


@dataclass(frozen=True, eq=False)
class SingleResult:
    """A scored single-coin cell: its real line, the tested figure and the p-value against each null.

    `observed` is the mean net log return per bar of the segment without funding. `p` is against the block shuffle and
    `p_sign` against the sign flip, `r4.stats.p_value` of `observed` and the draws, one-sided, larger is better.
    """

    line: SingleLine
    observed: float
    p: float
    p_sign: float
    null_draws: np.ndarray
    sign_draws: np.ndarray


def score_single_cells(
    segment: Segment,
    scores: Scores,
    cells: Sequence[decl.C1mSingleCell],
    *,
    scores_panel: book.Panel,
    draws: int = DRAWS,
    module_seed: int = decl.MODULE_SEED,
    draw_fn: DrawFunction = figures_on_bars,
) -> list[SingleResult]:
    """Score many single-coin cells at once: the real lines, then the same surrogate draws for every cell.

    The surrogate set of each draw and null is made once and shared by every cell of the call, so the result of a cell
    does not depend on which other cells are in the call or on their order. The positions come from the real signals
    (`single_states`) and are reused unchanged in every draw. `draw_fn(position_book, bars)` returns one figure per line
    and is called on the real bars for `observed` and on each surrogate set: a test passes a recording wrapper to check
    that the same positions are read each time. A delay-1 line is scored on the same bars as its delay-0 line: a
    single-coin series has no start day (every bar of every coin counts, a flat bar as zero), so both arms already cover
    the same days. `scores_panel` is the panel the scores were built on and must have the symbols, days and shape of the
    segment's panel (a ValueError names the first difference).
    """
    if isinstance(draws, bool) or not isinstance(draws, int) or draws < 1:
        raise ValueError("draws must be a positive integer")
    if not cells:
        raise ValueError("cells must not be empty")
    ids = [decl.line_id(cell) for cell in cells]
    if len(set(ids)) != len(ids):
        raise ValueError("a cell appears twice in a call")
    panel = segment.panel
    _check_scores_panel(panel, scores_panel)
    has_bar = book.has_bar(panel)
    bands: dict[tuple[str, int, int], tuple[np.ndarray, np.ndarray]] = {}
    lines: list[SingleLine] = []
    for cell in cells:
        signal = signal_matrix(scores, cell.signal, cell.L)
        _check_panel(panel, signal)
        key = (cell.signal, cell.L, cell.q)
        if key not in bands:
            bands[key] = percentile_bands(signal, cell.q)
        states = states_from_bands(signal, has_bar, *bands[key], cell.direction)
        lines.append(real_line(segment, scores, cell, scores_panel=scores_panel, _states=states))

    positions = position_book(lines)
    observed = np.asarray(draw_fn(positions, segment.frames), dtype=np.float64)
    figures: dict[str, np.ndarray] = {}
    for null in NULLS:
        matrix = np.empty((draws, len(lines)), dtype=np.float64)
        for draw in range(draws):
            matrix[draw] = draw_fn(positions, surrogate_frames(segment.frames, null, draw, module_seed))
        figures[null] = matrix
    return [
        SingleResult(
            line=line,
            observed=float(observed[i]),
            p=p_value(float(observed[i]), figures[NULL_NAME][:, i]),
            p_sign=p_value(float(observed[i]), figures[SIGN_NULL_NAME][:, i]),
            null_draws=figures[NULL_NAME][:, i].copy(),
            sign_draws=figures[SIGN_NULL_NAME][:, i].copy(),
        )
        for i, line in enumerate(lines)
    ]
