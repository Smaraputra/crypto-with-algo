"""The scoring of study SH1: the real pass, both nulls' draws and the two views. SANDBOX, exploration, no claim.

This module is T1's sections 4 and 5 (`studies.t1_time_series`) for one timeframe, the 5-minute bars of the ten signal
coins, with the changes the study brief (`briefs/SH1-short-holds-draft8.md`, sections "Common quantities", "The grid",
"Rules of one cell", "Figures and nulls" and "Built so that a sealed read can reuse it") and brief 57c ask for. It holds
pure functions of arrays and frames in memory: no file is read or written, nothing is logged and no run folder is made.
The study runner, its artifacts and its report (brief 57d), the scan reader (57e) and the timing command (57f) are other
modules.

The tested figure of a line is the mean GROSS log return per bar of the segment, pooled over the coins' bars, flat bars
counted as zero, with no cost and no funding. The costs and the funding enter the figures beside it only. The two nulls
re-run every line on surrogate bars (`draw_figures`, `surrogate_draw`, `run_draws`). Two views decide nothing: "the same
holds on other days" (`pShift`) and "holding by the clock" (`clock_figure`), both computed in the real pass only.

Every function that draws a number takes its seed or its generator as an argument: the study passes the registered
seeds, and this module names none.
"""

from __future__ import annotations

import math
import multiprocessing
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, atlas, sh1_declaration, sh1_null, sh1_signals, surrogates, t1_cells, t1_signals
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS
from sandbox.studies.t1_time_series import daily_of

STEP_MS = INTERVAL_MS["5m"]
SLOTS = DAY_MS // STEP_MS
TIMEFRAME = sh1_declaration.TIMEFRAME
MARKING = "SANDBOX, exploration, no claim"
REGISTERED_NULL = sh1_null.NULL_NAME
SIGN_NULL = "joint-sign-flip"
DRAWS = sh1_declaration.N_NULL_DRAWS
SHIFT_OFFSETS = sh1_declaration.N_SHIFT_OFFSETS
LONG_HOLD_BARS = 48
MAX_WORKERS = 6

KIND_TRIAL = "trial"
KIND_CONTROL = "control"
YEAR_COLUMNS = (
    "year",
    "bars",
    "gross",
    "net",
    "netFunding",
    "longNet",
    "longNetFunding",
    "shortNet",
    "shortNetFunding",
)
VIEW_KEYS = ("pathFigure", "shiftMean", "pShift", "clockFigure", "grossMinusClock", "pathMinusClock")
EXTRA_KEYS = (
    "trades",
    "longTrades",
    "shortTrades",
    "openAtEnd",
    "droppedEntries",
    "meanGrossPerTrade",
    "meanRoundTripCost",
    "meanNetPerTrade",
    "holdMedian",
    "holdP90",
    "holdShareAbove48",
    *(f"exitShare_{kind}" for kind in t1_cells.EXIT_KINDS),
    "longGrossPerBar",
    "shortGrossPerBar",
    "longNetPerBar",
    "shortNetPerBar",
)
FUNDING_EXTRA_KEYS = ("fundingPerBar", "netFundingPerBar")
_RETURN_COLUMNS = ("openTime", "gross", "cost", "longNet", "shortNet")

# CHOICE: the engine's columns with the dtypes of `t1_cells._TRADE_DTYPES` (a private name, so copied and not imported,
# as `studies.t1_time_series` copies it), for the one trade row of the baseline.
_BASELINE_DTYPES = {
    "sign": np.int8,
    "signalIdx": np.int64,
    "entryIdx": np.int64,
    "exitIdx": np.int64,
    "entryPrice": np.float64,
    "exitPrice": np.float64,
    "unit": np.float64,
    "exitKind": object,
    "intrabar": np.bool_,
    "stopLevel": np.float64,
    "targetLevel": np.float64,
    "exitSignalIdx": np.int64,
    "markedOpen": np.bool_,
    "carried": np.bool_,
}

__all__ = [
    "DRAWS",
    "EXTRA_KEYS",
    "FUNDING_EXTRA_KEYS",
    "LONG_HOLD_BARS",
    "MARKING",
    "MAX_WORKERS",
    "REGISTERED_NULL",
    "SHIFT_OFFSETS",
    "SIGN_NULL",
    "SLOTS",
    "STEP_MS",
    "TIMEFRAME",
    "VIEW_KEYS",
    "YEAR_COLUMNS",
    "DrawInput",
    "DrawResult",
    "DrawTask",
    "LineResult",
    "Prepared",
    "ScoringError",
    "booked_funding",
    "clock_figure",
    "draw_figures",
    "draw_stream",
    "draw_tasks",
    "engine_returns",
    "line_extras",
    "mean_draw_trades",
    "path_returns",
    "run_draws",
    "score_baseline",
    "score_line",
    "score_real",
    "shift_figures",
    "shift_offsets",
    "shift_p",
    "surrogate_draw",
    "surrogate_frames",
    "trade_charges",
    "year_rows",
]


class ScoringError(ValueError):
    """A refusal of this module: an input, an id, a count or a worker number that is not of the study.

    # CHOICE: a subclass of ValueError, so that callers and tests can catch either. A `DeclarationError` of
    # `sh1_declaration` met here is re-raised as a `ScoringError`.
    """


def _plain_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _parse_line(line_id: object) -> sh1_declaration.CellParts:
    """The (entry, exit, delay) of a trial line id. The baseline id and anything the declaration refuses is refused."""
    if isinstance(line_id, str) and line_id == sh1_declaration.BASELINE_ID:
        raise ScoringError("the baseline is scored by score_baseline, not as a trial line")
    try:
        return sh1_declaration.parse_cell_id(line_id)  # type: ignore[arg-type]
    except sh1_declaration.DeclarationError as exc:
        raise ScoringError(str(exc)) from exc


def _parse_entry(entry_id: object) -> sh1_declaration.EntryParts:
    try:
        return sh1_declaration.parse_entry(entry_id)  # type: ignore[arg-type]
    except sh1_declaration.DeclarationError as exc:
        raise ScoringError(str(exc)) from exc


# 1. The inputs and the prepared bars


def path_returns(open_: object, close: object) -> np.ndarray:
    """The plain open to open log return of each bar of a coin, and for the last bar its open to its close.

    `ln(open[t + 1] / open[t])` for t below n - 1 and `ln(close[n - 1] / open[n - 1])` for the last bar, which is marked
    at its close as the engine marks a trade open at the end. Across a dropped bar the return is open to open across
    the gap, as the frame index has it.
    """
    o = np.asarray(open_, dtype=np.float64)
    c = np.asarray(close, dtype=np.float64)
    if o.ndim != 1 or c.shape != o.shape or o.size == 0:
        raise ScoringError("open and close must be non-empty 1-D arrays of one length")
    out = np.empty(o.size, dtype=np.float64)
    out[:-1] = np.log(o[1:] / o[:-1])
    out[-1] = np.log(c[-1] / o[-1])
    return out


def _check_bars(symbol: str, frame: object) -> None:
    if not isinstance(frame, pd.DataFrame):
        raise ScoringError(f"{symbol}: the bars must be a DataFrame")
    missing = [name for name in BAR_COLUMNS if name not in frame.columns]
    if missing:
        raise ScoringError(f"{symbol}: the bars are missing the columns {missing}")
    if frame["openTime"].dtype != np.int64:
        raise ScoringError(f"{symbol}: openTime must be of dtype int64, got {frame['openTime'].dtype}")
    if len(frame) < 2:
        raise ScoringError(f"{symbol}: the bars must hold at least 2 rows")
    times = frame["openTime"].to_numpy(dtype=np.int64)
    if (np.diff(times) <= 0).any():
        raise ScoringError(f"{symbol}: openTime must be strictly increasing")
    if (times % STEP_MS != 0).any():
        raise ScoringError(f"{symbol}: every openTime must be a whole multiple of {STEP_MS} ms")
    # Gate 93 (rule A hunt), a second guard behind the loader: no bar may close after the end of exploration.
    # Compared as an open at or before the last open, so that no addition can overflow.
    if (times > EXPLORE_END_MS - STEP_MS).any():
        raise ScoringError(f"{symbol}: a bar closes after the end of exploration")
    # CHOICE: the four prices must be finite and above 0 here, so that a bad frame is a ScoringError of this module and
    # not a ValueError from the unit or the engine. The volume and the taker-buy volume are left to `flow_share`, which
    # leaves a window with a bad value undefined.
    for name in ("open", "high", "low", "close"):
        values = frame[name].to_numpy(dtype=np.float64)
        if not (np.isfinite(values) & (values > 0.0)).all():
            raise ScoringError(f"{symbol}: {name} must be finite and greater than 0")


def _check_settlements(symbol: str, frame: object) -> tuple[np.ndarray, np.ndarray]:
    # CHOICE: only `settleTime` and `rate` are required and read (the third column of `t1_bars.settlements`,
    # `intervalHours`, is not used by the charge of a trade).
    if not isinstance(frame, pd.DataFrame):
        raise ScoringError(f"{symbol}: the settlements must be a DataFrame")
    missing = [name for name in ("settleTime", "rate") if name not in frame.columns]
    if missing:
        raise ScoringError(f"{symbol}: the settlements are missing the columns {missing}")
    if frame["settleTime"].dtype != np.int64:
        raise ScoringError(f"{symbol}: settleTime must be of dtype int64, got {frame['settleTime'].dtype}")
    times = frame["settleTime"].to_numpy(dtype=np.int64)
    if (np.diff(times) <= 0).any():
        raise ScoringError(
            f"{symbol}: settleTime must be strictly increasing (a duplicate settlement hour stops the run)"
        )
    rate = frame["rate"].to_numpy(dtype=np.float64)
    if not np.isfinite(rate).all():
        raise ScoringError(f"{symbol}: every settlement rate must be finite")
    return times, rate


class _CoinArrays:
    """One coin's bars as arrays, its unit `u`, its path returns and, once the calendar is known, its positions."""

    def __init__(self, symbol: str, frame: pd.DataFrame) -> None:
        _check_bars(symbol, frame)
        self.open_time = frame["openTime"].to_numpy(dtype=np.int64)
        self.open = frame["open"].to_numpy(dtype=np.float64)
        self.high = frame["high"].to_numpy(dtype=np.float64)
        self.low = frame["low"].to_numpy(dtype=np.float64)
        self.close = frame["close"].to_numpy(dtype=np.float64)
        self.volume = frame["volume"].to_numpy(dtype=np.float64)
        self.taker_buy = frame["takerBuyVolume"].to_numpy(dtype=np.float64)
        self.unit = t1_signals.unit(self.high, self.low, self.close)
        self.path = path_returns(self.open, self.close)
        self.positions = np.empty(0, dtype=np.int64)


class Prepared:
    """The bars of the ten coins ready to score: arrays, `u`, the common calendar and the entry signals.

    The entry state, with the unit mask, and its fresh triggers are made on first use for a coin and an entry rule and
    are shared by the eleven exits and both delay arms. The taker-buy share and its quantiles are made once per coin and
    k and shared by the entries of that k. `release` drops what a finished entry no longer needs, which bounds the
    memory on the real panel. Nothing here changes the frames it was given. Coins are walked in the order of
    `bars_by_symbol`.

    `settlements_by_symbol` is None or a mapping with the same coins to the frames of `t1_bars.settlements`. `window`,
    `min_defined` and `levels` are the flow quantile settings (the declaration's values, short ones in tests).
    """

    def __init__(
        self,
        bars_by_symbol: Mapping[str, pd.DataFrame],
        costs_by_symbol: Mapping[str, float],
        settlements_by_symbol: Mapping[str, pd.DataFrame] | None = None,
        *,
        window: int = sh1_declaration.FLOW_WINDOW,
        min_defined: int = sh1_declaration.FLOW_MIN_DEFINED,
        levels: Sequence[float] = sh1_declaration.FLOW_LEVELS,
    ) -> None:
        if not isinstance(bars_by_symbol, Mapping) or not bars_by_symbol:
            raise ScoringError("bars_by_symbol must be a non-empty mapping")
        symbols = tuple(bars_by_symbol)
        if not isinstance(costs_by_symbol, Mapping) or set(costs_by_symbol) != set(symbols):
            raise ScoringError("costs_by_symbol must hold exactly the coins of bars_by_symbol")
        for symbol, value in costs_by_symbol.items():
            if (
                isinstance(value, (bool, np.bool_))
                or not isinstance(value, (int, float, np.integer, np.floating))
                or not math.isfinite(value)
                or value < 0.0
            ):
                raise ScoringError(f"{symbol}: the cost of a side must be a finite number of at least 0")
        self.symbols = symbols
        self.costs = {symbol: float(costs_by_symbol[symbol]) for symbol in symbols}
        self.settlements: dict[str, tuple[np.ndarray, np.ndarray]] | None = None
        if settlements_by_symbol is not None:
            if not isinstance(settlements_by_symbol, Mapping) or set(settlements_by_symbol) != set(symbols):
                raise ScoringError("settlements_by_symbol must be None or hold exactly the coins of bars_by_symbol")
            self.settlements = {symbol: _check_settlements(symbol, settlements_by_symbol[symbol]) for symbol in symbols}
        self.arrays = {symbol: _CoinArrays(symbol, bars_by_symbol[symbol]) for symbol in symbols}
        self.window = window
        self.min_defined = min_defined
        self.levels = tuple(float(x) for x in levels)
        self.total_bars = sum(len(a.open_time) for a in self.arrays.values())
        # The common calendar of the views: from the first open of any coin to the last, one position per bar.
        self.calendar_start = min(int(a.open_time[0]) for a in self.arrays.values())
        last_open = max(int(a.open_time[-1]) for a in self.arrays.values())
        self.calendar_length = (last_open - self.calendar_start) // STEP_MS + 1
        for a in self.arrays.values():
            a.positions = surrogates.calendar_positions(a.open_time, self.calendar_start, STEP_MS)
        self._signals: dict[tuple[str, str], tuple[t1_signals.EntryState, np.ndarray, np.ndarray]] = {}
        self._flow: dict[tuple[str, int], tuple[np.ndarray, np.ndarray]] = {}

    def signals(self, symbol: str, entry_id: str) -> tuple[t1_signals.EntryState, np.ndarray, np.ndarray]:
        """The entry state of a coin and an entry rule after the unit mask, and its fresh long and short triggers.

        For a `tb<k>c` or `tb<k>f` id the share b and its quantiles are made once per (coin, k) and kept in the flow
        cache. The four functions of `sh1_signals` are called through the module, so that a test can wrap them.
        """
        key = (symbol, entry_id)
        cached = self._signals.get(key)
        if cached is not None:
            return cached
        if symbol not in self.arrays:
            raise ScoringError(f"unknown coin {symbol!r}")
        parts = _parse_entry(entry_id)
        a = self.arrays[symbol]
        if parts.family == "tb":
            (k,) = parts.params
            pair = self._flow.get((symbol, k))
            if pair is None:
                b = sh1_signals.flow_share(a.open_time, a.volume, a.taker_buy, k, STEP_MS)
                q = sh1_signals.flow_quantiles(b, self.window, self.min_defined, self.levels)
                pair = (b, q)
                self._flow[(symbol, k)] = pair
            raw = sh1_signals.flow_state(entry_id, pair[0], pair[1])
        else:
            raw = sh1_signals.entry_state(entry_id, a.open_time, a.high, a.low, a.close, a.volume, a.taker_buy, STEP_MS)
        state = t1_signals.with_unit(raw, a.unit)
        fresh_long, fresh_short = t1_signals.fresh(state)
        cached = (state, fresh_long, fresh_short)
        self._signals[key] = cached
        return cached

    def release(self, entry_id: str, remaining: Sequence[str]) -> None:
        """Drop the cached signals of an entry for every coin, and every flow pair no remaining `tb` id needs.

        `remaining` holds the entry ids still to be scored after this one. The flow pair of k is dropped when no
        `tb<k>c` or `tb<k>f` id is in `remaining`, so in the declared order the pair of k = 1 lives from `tb1c` to
        `tb1f` and that of k = 12 from `tb12c` to `tb12f`.
        """
        _parse_entry(entry_id)
        if isinstance(remaining, str):
            raise ScoringError("remaining must be a sequence of entry ids")
        needed = set()
        for other in remaining:
            parts = _parse_entry(other)
            if parts.family == "tb":
                needed.add(parts.params[0])
        for key in [key for key in self._signals if key[1] == entry_id]:
            del self._signals[key]
        for key in [key for key in self._flow if key[1] not in needed]:
            del self._flow[key]


# 2. Per bar returns, funding and extras of one line


def engine_returns(run: t1_cells.CellRun, open_time: np.ndarray, cost_of_side: float) -> pd.DataFrame:
    """The per bar gross, cost, long net and short net of one coin's run, in M1's `bar_returns` columns.

    The cost of a side is charged by the engine on the bar of each fill. The split by side is rebuilt from the trades
    and must add up to the engine's cost array.

    # CHOICE: a copy of `studies.t1_time_series._engine_returns` (a private name, so copied and not imported), tied to
    # it bit for bit by a test.
    """
    gross = t1_cells.log_returns(run)
    n = len(gross)
    long_cost = np.zeros(n)
    short_cost = np.zeros(n)
    trades = run.trades
    if len(trades):
        sign = trades["sign"].to_numpy(dtype=np.int64)
        entry = trades["entryIdx"].to_numpy(dtype=np.int64)
        leave = trades["exitIdx"].to_numpy(dtype=np.int64)
        pays_exit = (trades["exitKind"] != t1_cells.KIND_END).to_numpy(dtype=bool)
        for side, array in ((1, long_cost), (-1, short_cost)):
            of_side = sign == side
            np.add.at(array, entry[of_side], cost_of_side)
            np.add.at(array, leave[of_side & pays_exit], cost_of_side)
    if not np.allclose(long_cost + short_cost, run.cost, rtol=1e-12, atol=1e-15):
        raise RuntimeError("the cost of the trades does not add up to the cost array of the engine")
    return pd.DataFrame(
        {
            "openTime": open_time.copy(),
            "gross": gross,
            "cost": run.cost.copy(),
            "longNet": np.where(run.side == 1, gross, 0.0) - long_cost,
            "shortNet": np.where(run.side == -1, gross, 0.0) - short_cost,
        }
    )


def trade_charges(
    trades: pd.DataFrame,
    open_time: np.ndarray,
    settle_time: np.ndarray,
    rate: np.ndarray,
    step: int = STEP_MS,
) -> np.ndarray:
    """The funding charge of each trade of a coin, in the order of its trade frame (a positive charge is paid).

    Every settlement with `entryTime < settleTime <= exitTime` is charged, as `sign * fsum(rate)` (the sign of
    `measures.trade_funding`). `entryTime` is the open of the entry bar and `exitTime` the open of the exit bar, or
    for a trade whose `exitKind` is `end` the close of the last bar (`open_time[exitIdx] + step`). A settlement whose
    time is not a bar of the frame is charged like any other. `measures.trade_funding` and its `covered` flag are not
    used: coverage is judged per coin-day by the scan reader (Amendment 1).

    # CHOICE: a trade that crosses exactly one settlement is charged `sign * rate` at once (the `fsum` of one value is
    # that value), and the `fsum` loop runs only over the trades that cross two or more.
    """
    count = len(trades)
    out = np.zeros(count, dtype=np.float64)
    if count == 0 or len(settle_time) == 0:
        return out
    if len(settle_time) != len(rate):
        raise ScoringError("settle_time and rate must have one length")
    sign = trades["sign"].to_numpy(dtype=np.int64)
    entry_time = open_time[trades["entryIdx"].to_numpy(dtype=np.int64)]
    ended = (trades["exitKind"] == t1_cells.KIND_END).to_numpy(dtype=bool)
    exit_time = open_time[trades["exitIdx"].to_numpy(dtype=np.int64)] + np.where(ended, step, 0)
    first = np.searchsorted(settle_time, entry_time, side="right")
    last = np.searchsorted(settle_time, exit_time, side="right")
    crossed = last - first
    single = np.flatnonzero(crossed == 1)
    out[single] = sign[single] * rate[first[single]]
    for i in np.flatnonzero(crossed > 1).tolist():
        out[i] = sign[i] * math.fsum(rate[first[i] : last[i]].tolist())
    return out


def booked_funding(trades: pd.DataFrame, charges: np.ndarray, n_bars: int) -> tuple[np.ndarray, np.ndarray]:
    """The charges of a coin's trades booked on the bar `exitIdx` of each, long and short apart, one value per bar.

    This booking serves the study's own funding views only. The scan reader (`scan_sh1`, brief 57e1) books each charge
    on the UTC day of its settlement, as `scan.build_series` and `scan_t1` do (Amendment 1). A positive value is a
    charge paid.
    """
    if len(charges) != len(trades):
        raise ScoringError("charges must hold one value per trade")
    if not _plain_int(n_bars) or n_bars < 1:
        raise ScoringError("n_bars must be an integer of at least 1")
    sign = trades["sign"].to_numpy(dtype=np.int64)
    leave = trades["exitIdx"].to_numpy(dtype=np.int64)
    paid = np.asarray(charges, dtype=np.float64)
    if leave.size and (int(leave.min()) < 0 or int(leave.max()) >= n_bars):
        raise ScoringError("an exitIdx lies outside the bars")
    booked = []
    for side in (1, -1):
        of_side = sign == side
        booked.append(np.bincount(leave[of_side], weights=paid[of_side], minlength=n_bars).astype(np.float64))
    return booked[0], booked[1]


def year_rows(
    open_time: np.ndarray,
    gross: np.ndarray,
    cost: np.ndarray,
    long_net: np.ndarray,
    short_net: np.ndarray,
    long_charge: np.ndarray | None = None,
    short_charge: np.ndarray | None = None,
) -> tuple[tuple[Any, ...], ...]:
    """One row per UTC calendar year of the pooled bars: `YEAR_COLUMNS`, each figure a mean per bar of that year.

    Long and short are each over all bars of the year, as T1's `longNet` per bar is, so long plus short is the whole.
    The funding columns are the net columns less the charges booked on the bars of the year, by side, and are None when
    no charge arrays are given. The arrays are the coins' bars concatenated in coin order.
    """
    funded = long_charge is not None and short_charge is not None
    years = open_time.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    net = gross - cost
    rows: list[tuple[Any, ...]] = []
    for year in np.unique(years).tolist():
        inside = years == year
        count = int(inside.sum())
        year_net = float(net[inside].sum()) / count
        year_long = float(long_net[inside].sum()) / count
        year_short = float(short_net[inside].sum()) / count
        if funded:
            paid_long = float(long_charge[inside].sum()) / count  # type: ignore[index]
            paid_short = float(short_charge[inside].sum()) / count  # type: ignore[index]
            funding = (year_net - (paid_long + paid_short), year_long - paid_long, year_short - paid_short)
        else:
            funding = (None, None, None)
        rows.append(
            (
                int(year),
                count,
                float(gross[inside].sum()) / count,
                year_net,
                funding[0],
                year_long,
                funding[1],
                year_short,
                funding[2],
            )
        )
    return tuple(rows)


def _mean(values: np.ndarray) -> float | None:
    return float(values.mean()) if values.size else None


def line_extras(
    trades: Sequence[pd.DataFrame],
    sides: Sequence[np.ndarray],
    returns: Sequence[pd.DataFrame],
    costs: Sequence[float],
    charges: Sequence[np.ndarray] | None,
    bars: int,
    dropped_entries: int,
) -> dict[str, float | None]:
    """The untested figures of one line, pooled over the coins with the trades concatenated in coin order.

    `trades`, `sides`, `returns` and `costs` hold one entry per coin in coin order: the engine's trade frame, its per
    bar side (+1 on every bar for the baseline), the `engine_returns` frame and the cost of a side. `charges` is None
    without settlements, else the per trade charges of each coin. Every value is a finite float or None, and the per
    trade figures are None for a line with no trade. A trade's gross is `sign * ln(exitPrice / entryPrice)`, its net is
    the gross less the cost of its fills (an `end` trade pays its entry only, as the engine charges it), and its hold is
    in frame bars, `exitIdx - entryIdx` plus one for an intrabar exit or an `end` trade, as T1's extras count it.
    """
    if not trades or not (len(trades) == len(sides) == len(returns) == len(costs)):
        raise ScoringError("trades, sides, returns and costs must hold one entry per coin")
    if charges is not None and len(charges) != len(trades):
        raise ScoringError("charges must be None or hold one array per coin")
    if not _plain_int(bars) or bars < 1:
        raise ScoringError("bars must be an integer of at least 1")
    if not _plain_int(dropped_entries) or dropped_entries < 0:
        raise ScoringError("dropped_entries must be an integer of at least 0")
    sign = np.concatenate([t["sign"].to_numpy(dtype=np.int64) for t in trades])
    entry = np.concatenate([t["entryIdx"].to_numpy(dtype=np.int64) for t in trades])
    leave = np.concatenate([t["exitIdx"].to_numpy(dtype=np.int64) for t in trades])
    entry_price = np.concatenate([t["entryPrice"].to_numpy(dtype=np.float64) for t in trades])
    exit_price = np.concatenate([t["exitPrice"].to_numpy(dtype=np.float64) for t in trades])
    kind = np.concatenate([t["exitKind"].to_numpy(dtype=object) for t in trades])
    inside = np.concatenate([t["intrabar"].to_numpy(dtype=bool) for t in trades])
    cost_side = np.concatenate([np.full(len(t), float(c)) for t, c in zip(trades, costs, strict=True)])
    count = int(sign.size)
    ended = kind == t1_cells.KIND_END
    gross_trade = sign * np.log(exit_price / entry_price)
    fills = 1.0 + np.where(ended, 0.0, 1.0)
    net_trade = gross_trade - fills * cost_side
    hold = (leave - entry + (inside | ended).astype(np.int64)).astype(np.float64)

    extra: dict[str, float | None] = {
        "trades": float(count),
        "longTrades": float((sign == 1).sum()),
        "shortTrades": float((sign == -1).sum()),
        "openAtEnd": float(ended.sum()),
        "droppedEntries": float(dropped_entries),
        "meanGrossPerTrade": _mean(gross_trade),
        "meanRoundTripCost": _mean(2.0 * cost_side),
        "meanNetPerTrade": _mean(net_trade),
        "holdMedian": float(np.median(hold)) if count else None,
        "holdP90": float(np.quantile(hold, 0.9)) if count else None,
        "holdShareAbove48": float((hold > LONG_HOLD_BARS).mean()) if count else None,
    }
    for name in t1_cells.EXIT_KINDS:
        extra[f"exitShare_{name}"] = float((kind == name).mean()) if count else None

    side = np.concatenate([np.asarray(s) for s in sides])
    gross_bar = np.concatenate([r["gross"].to_numpy(dtype=np.float64) for r in returns])
    cost_bar = np.concatenate([r["cost"].to_numpy(dtype=np.float64) for r in returns])
    long_bar = np.concatenate([r["longNet"].to_numpy(dtype=np.float64) for r in returns])
    short_bar = np.concatenate([r["shortNet"].to_numpy(dtype=np.float64) for r in returns])
    extra["longGrossPerBar"] = float(gross_bar[side == 1].sum()) / bars
    extra["shortGrossPerBar"] = float(gross_bar[side == -1].sum()) / bars
    extra["longNetPerBar"] = float(long_bar.sum()) / bars
    extra["shortNetPerBar"] = float(short_bar.sum()) / bars
    if charges is not None:
        paid = float(np.concatenate([np.asarray(c, dtype=np.float64) for c in charges]).sum())
        extra["fundingPerBar"] = paid / bars
        extra["netFundingPerBar"] = float((gross_bar - cost_bar).sum()) / bars - paid / bars
    return extra


# 3. The two views, which decide nothing


def shift_offsets(
    calendar_length: int, rng: np.random.Generator, count: int = SHIFT_OFFSETS, slots: int = SLOTS
) -> np.ndarray:
    """The offsets of the shift view, in calendar positions: `count` whole days from 2 to `days - 2`, no repeat.

    `days` is `calendar_length // slots`. The days are drawn without replacement from `arange(2, days - 1)` by one call
    of the given generator and multiplied by `slots`. A calendar too short for `count` days is refused.
    """
    for name, value in (("calendar_length", calendar_length), ("count", count), ("slots", slots)):
        if not _plain_int(value) or value < 1:
            raise ScoringError(f"{name} must be an integer of at least 1")
    if not isinstance(rng, np.random.Generator):
        raise ScoringError("rng must be a numpy.random.Generator")
    days = calendar_length // slots
    if days - 3 < count:
        raise ScoringError(f"a calendar of {days} days is too short for {count} offsets between 2 days and days - 2")
    chosen = rng.choice(np.arange(2, days - 1), size=count, replace=False)
    return (chosen * slots).astype(np.int64)


def shift_figures(
    sides: Sequence[np.ndarray],
    returns: Sequence[np.ndarray],
    positions: Sequence[np.ndarray],
    calendar_length: int,
    bars: int,
    offsets: Sequence[int] | np.ndarray,
) -> np.ndarray:
    """The gross figure of the line with every coin's position path moved by each offset (in calendar positions).

    Per coin, `P` (zeros of the calendar's length, `P[positions] = side`) and `R` (zeros, `R[positions] = return`), and
    for each offset s the coin's `dot(roll(P, s), R)`. The figure of an offset is the sum over the coins in coin order,
    divided by `bars`, the pooled bar count of the tested figure. The moved path wraps at the ends of the calendar, and
    a moved position that lands where the coin has no bar meets `R = 0` and earns nothing. Offset 0 is the unmoved
    path's figure by the same formula. No bit claim is made for this view.
    """
    if not sides or not (len(sides) == len(returns) == len(positions)):
        raise ScoringError("sides, returns and positions must hold one array per coin")
    if not _plain_int(calendar_length) or calendar_length < 1:
        raise ScoringError("calendar_length must be an integer of at least 1")
    if not _plain_int(bars) or bars < 1:
        raise ScoringError("bars must be an integer of at least 1")
    moves = np.asarray(offsets)
    if moves.ndim != 1 or moves.dtype.kind not in "iu":
        raise ScoringError("offsets must be a 1-D array of integers")
    totals = [0.0] * moves.size
    for coin_side, coin_return, coin_place in zip(sides, returns, positions, strict=True):
        side = np.asarray(coin_side, dtype=np.float64)
        ret = np.asarray(coin_return, dtype=np.float64)
        place = np.asarray(coin_place, dtype=np.int64)
        if not (len(side) == len(ret) == len(place)):
            raise ScoringError("a coin's side, return and position arrays must have one length")
        if len(place) and (int(place.min()) < 0 or int(place.max()) >= calendar_length):
            raise ScoringError("a position lies outside the calendar")
        path = np.zeros(calendar_length, dtype=np.float64)
        gain = np.zeros(calendar_length, dtype=np.float64)
        path[place] = side
        gain[place] = ret
        for j, move in enumerate(moves.tolist()):
            totals[j] += float(np.dot(np.roll(path, move), gain))
    return np.array(totals, dtype=np.float64) / bars


def shift_p(path_figure: float, moved: np.ndarray) -> float:
    """`pShift`: `(1 + count(moved >= path_figure)) / (1 + count(moved))`, ties counted as at or above."""
    moved = np.asarray(moved, dtype=np.float64)
    return (1 + int((moved >= path_figure).sum())) / (1 + int(moved.size))


def clock_figure(
    sides: Sequence[np.ndarray],
    returns: Sequence[np.ndarray],
    open_times: Sequence[np.ndarray],
    bars: int,
    *,
    step: int = STEP_MS,
    slots: int = SLOTS,
) -> float:
    """The clock figure of a line: holding by the clock, before costs.

    The slot of a bar is `(open_time // step) % slots`, which is `(openTime % DAY_MS) // STEP_MS` at the defaults. Per
    coin and slot k: `pbar(k)` is the mean of the coin's per bar side over its bars in the slot, `r(k)` the mean of its
    path returns over them and `share(k)` their count over the coin's bar count (a slot with no bar contributes 0). The
    coin's clock figure is the sum over k of `pbar(k) * r(k) * share(k)`, and the pooled figure is the sum over the
    coins of `(coin bars / bars)` times it, as the tested figure is pooled.
    """
    if not sides or not (len(sides) == len(returns) == len(open_times)):
        raise ScoringError("sides, returns and open_times must hold one array per coin")
    if not _plain_int(bars) or bars < 1 or not _plain_int(step) or step < 1 or not _plain_int(slots) or slots < 1:
        raise ScoringError("bars, step and slots must be integers of at least 1")
    total = 0.0
    for side, ret, times in zip(sides, returns, open_times, strict=True):
        n = len(times)
        if not (len(side) == len(ret) == n) or n == 0:
            raise ScoringError("a coin's side, return and time arrays must have one non-zero length")
        slot = (np.asarray(times, dtype=np.int64) // step) % slots
        count = np.bincount(slot, minlength=slots).astype(np.float64)
        side_sum = np.bincount(slot, weights=np.asarray(side, dtype=np.float64), minlength=slots)
        ret_sum = np.bincount(slot, weights=np.asarray(ret, dtype=np.float64), minlength=slots)
        used = count > 0.0
        pbar = side_sum[used] / count[used]
        mean_return = ret_sum[used] / count[used]
        share = count[used] / n
        total += (n / bars) * float(np.sum(pbar * mean_return * share))
    return total


def _views(
    prep: Prepared, sides: Sequence[np.ndarray], figure: float, bars: int, offsets: np.ndarray
) -> dict[str, float]:
    arrays = [prep.arrays[symbol] for symbol in prep.symbols]
    paths = [a.path for a in arrays]
    # CHOICE: the unmoved path and the moved ones come from one call of `shift_figures` (offset 0 first), so that each
    # coin's `P` and `R` are built once. It gives the same values as a call with `[0]` and a call with the offsets.
    figures = shift_figures(
        sides,
        paths,
        [a.positions for a in arrays],
        prep.calendar_length,
        bars,
        np.concatenate((np.zeros(1, dtype=np.int64), offsets)),
    )
    path_figure = float(figures[0])
    moved = figures[1:]
    clock = clock_figure(sides, paths, [a.open_time for a in arrays], bars)
    return {
        "pathFigure": path_figure,
        "shiftMean": float(moved.mean()),
        "pShift": shift_p(path_figure, moved),
        "clockFigure": clock,
        "grossMinusClock": figure - clock,
        "pathMinusClock": path_figure - clock,
    }


# 4. The real pass of a line


@dataclass(frozen=True, eq=False)
class LineResult:
    """The real pass of one line: the tested figure, its parts, the untested extras, the views and the tables behind.

    `figure` is the mean GROSS log return per bar of the segment, pooled over the coins' bars (flat bars counted as
    zero, no cost, no funding). `net` is the same with the cost of every fill, `net_funding` also with the funding
    charges (None without settlements). `years` holds `YEAR_COLUMNS` rows, `extras` finite floats or None, `views` the
    six figures of `VIEW_KEYS`. `daily` is each coin's bars summed by UTC day (`daily_of`), `trades` each coin's trades
    in the engine's columns and `funding` each coin's charge of every trade in the order of its trade frame (an empty
    mapping without settlements).
    """

    record_id: str
    kind: str
    bars: int
    figure: float
    net: float
    net_funding: float | None
    trades_count: int
    years: tuple[tuple[Any, ...], ...]
    extras: dict[str, float | None]
    views: dict[str, float]
    daily: dict[str, pd.DataFrame]
    trades: dict[str, pd.DataFrame]
    funding: dict[str, np.ndarray]


@dataclass(frozen=True, eq=False)
class _CoinPass:
    returns: pd.DataFrame
    trades: pd.DataFrame
    side: np.ndarray


def _check_offsets(offsets: object) -> np.ndarray:
    if not isinstance(offsets, np.ndarray) or offsets.ndim != 1 or offsets.size < 1 or offsets.dtype != np.int64:
        raise ScoringError("offsets must be a non-empty 1-D int64 array (from shift_offsets)")
    return offsets


def _assemble(
    prep: Prepared,
    record_id: str,
    kind: str,
    passes: Sequence[_CoinPass],
    dropped_entries: int,
    offsets: np.ndarray,
) -> LineResult:
    symbols = prep.symbols
    returns = [p.returns for p in passes]
    trades = [p.trades for p in passes]
    sides = [p.side for p in passes]
    pooled = atlas.pooled_per_bar(returns)
    bars = int(pooled["bars"])
    charges: list[np.ndarray] | None = None
    if prep.settlements is not None:
        charges = [
            trade_charges(trades[i], prep.arrays[s].open_time, *prep.settlements[s]) for i, s in enumerate(symbols)
        ]
    costs = [prep.costs[s] for s in symbols]
    extras = line_extras(trades, sides, returns, costs, charges, bars, dropped_entries)
    long_charge = short_charge = None
    if charges is not None:
        booked = [booked_funding(trades[i], charges[i], len(returns[i])) for i in range(len(symbols))]
        long_charge = np.concatenate([b[0] for b in booked])
        short_charge = np.concatenate([b[1] for b in booked])
    years = year_rows(
        np.concatenate([r["openTime"].to_numpy(dtype=np.int64) for r in returns]),
        np.concatenate([r["gross"].to_numpy(dtype=np.float64) for r in returns]),
        np.concatenate([r["cost"].to_numpy(dtype=np.float64) for r in returns]),
        np.concatenate([r["longNet"].to_numpy(dtype=np.float64) for r in returns]),
        np.concatenate([r["shortNet"].to_numpy(dtype=np.float64) for r in returns]),
        long_charge,
        short_charge,
    )
    views = _views(prep, sides, pooled["gross"], bars, offsets)
    return LineResult(
        record_id=record_id,
        kind=kind,
        bars=bars,
        figure=pooled["gross"],
        net=pooled["net"],
        net_funding=extras.get("netFundingPerBar"),
        trades_count=int(sum(len(t) for t in trades)),
        years=years,
        extras=extras,
        views=views,
        daily={s: daily_of(returns[i]) for i, s in enumerate(symbols)},
        trades={s: trades[i] for i, s in enumerate(symbols)},
        funding={} if charges is None else {s: charges[i] for i, s in enumerate(symbols)},
    )


def _run_line(prep: Prepared, parts: sh1_declaration.CellParts) -> list[t1_cells.CellRun]:
    """Every coin's cell of a line on its own bars, through T1's engine unchanged, in coin order."""
    rule = sh1_declaration.exit_rule(parts.exit)
    flip = sh1_declaration.flips(parts.entry)
    runs: list[t1_cells.CellRun] = []
    for symbol in prep.symbols:
        a = prep.arrays[symbol]
        state, fresh_long, fresh_short = prep.signals(symbol, parts.entry)
        runs.append(
            t1_cells.run_cell(
                a.open,
                a.high,
                a.low,
                a.close,
                a.unit,
                state,
                fresh_long,
                fresh_short,
                rule,
                parts.delay,
                prep.costs[symbol],
                flip=flip,
            )
        )
    return runs


def score_line(prep: Prepared, line_id: str, *, offsets: np.ndarray) -> LineResult:
    """The real pass of one trial line: every coin's cell on its own bars, pooled, with the views.

    A line that makes no trade has the figure 0.0 (its bars count as flat). A line id that the declaration refuses, and
    the baseline id, are refused with a `ScoringError`. `offsets` is the int64 array of `shift_offsets`.
    """
    parts = _parse_line(line_id)
    moves = _check_offsets(offsets)
    runs = _run_line(prep, parts)
    passes = [
        _CoinPass(engine_returns(run, prep.arrays[s].open_time, prep.costs[s]), run.trades, run.side)
        for s, run in zip(prep.symbols, runs, strict=True)
    ]
    dropped = sum(run.dropped_entries for run in runs)
    return _assemble(prep, line_id, KIND_TRIAL, passes, dropped, moves)


def score_baseline(prep: Prepared, *, offsets: np.ndarray) -> LineResult:
    """The control `sh1-baseline-5m`: long every coin on every bar of its segment at weight 1.

    One entry cost on the first bar and no exit cost at the end, funding charged. Built directly per coin and not
    through the engine: one trade of the engine's columns from bar 0 to the last bar, marked open at the end, and per
    bar the open to open log return (the last bar from its open to its close). Its position is +1 on every bar.
    """
    moves = _check_offsets(offsets)
    passes: list[_CoinPass] = []
    for symbol in prep.symbols:
        a = prep.arrays[symbol]
        n = len(a.open_time)
        gross = a.path.copy()
        cost = np.zeros(n, dtype=np.float64)
        cost[0] = prep.costs[symbol]
        returns = pd.DataFrame(
            {
                "openTime": a.open_time.copy(),
                "gross": gross,
                "cost": cost,
                "longNet": gross - cost,
                "shortNet": np.zeros(n, dtype=np.float64),
            },
            columns=list(_RETURN_COLUMNS),
        )
        row = {
            "sign": [1],
            "signalIdx": [-1],
            "entryIdx": [0],
            "exitIdx": [n - 1],
            "entryPrice": [float(a.open[0])],
            "exitPrice": [float(a.close[-1])],
            "unit": [math.nan],
            "exitKind": [t1_cells.KIND_END],
            "intrabar": [False],
            "stopLevel": [math.nan],
            "targetLevel": [math.nan],
            "exitSignalIdx": [-1],
            "markedOpen": [True],
            "carried": [False],
        }
        trade = pd.DataFrame(row, columns=list(t1_cells.TRADE_COLUMNS)).astype(_BASELINE_DTYPES)
        passes.append(_CoinPass(returns, trade, np.ones(n, dtype=np.int8)))
    return _assemble(prep, sh1_declaration.BASELINE_ID, KIND_CONTROL, passes, 0, moves)


def _release_points(entries: Sequence[str]) -> dict[int, tuple[str, tuple[str, ...]]]:
    """For the index of the last line of each entry, the entry and the entry ids still to be scored after it."""
    last = {entry: i for i, entry in enumerate(entries)}
    points: dict[int, tuple[str, tuple[str, ...]]] = {}
    for entry, i in last.items():
        points[i] = (entry, tuple(dict.fromkeys(other for other in entries[i + 1 :] if other != entry)))
    return points


def _pair(result: LineResult) -> tuple[str, LineResult]:
    return result.record_id, result


def score_real(
    prep: Prepared, lines: Sequence[str], *, offsets: np.ndarray, baseline: bool = True
) -> Iterator[tuple[str, LineResult]]:
    """The real pass of the lines in the order given, then the baseline, one `(record_id, LineResult)` at a time.

    A generator that keeps no reference to a yielded result, so that the caller (brief 57d) writes and drops each line
    before the next is scored: the results of all lines are never held at once. After the last line of an entry it calls
    `prep.release(entry, remaining)`, with `remaining` the entry ids still to be scored. `offsets` is the int64 array of
    `shift_offsets`, drawn once and the same for every line and the baseline.
    """
    ids = tuple(lines)
    if len(set(ids)) != len(ids):
        raise ScoringError("a line id appears twice")
    entries = [_parse_line(line_id).entry for line_id in ids]
    moves = _check_offsets(offsets)
    points = _release_points(entries)
    for index, line_id in enumerate(ids):
        yield _pair(score_line(prep, line_id, offsets=moves))
        if index in points:
            prep.release(*points[index])
    if baseline:
        yield _pair(score_baseline(prep, offsets=moves))


# 5. The nulls: one draw re-runs every line on surrogate bars

_WORKER_STATE: dict[str, Any] = {}


@dataclass(frozen=True)
class DrawInput:
    """The inputs of a draw: the treated bars of the coins, their cost per side, the trial line ids and the flow
    settings (the declaration's values by default, short ones in tests)."""

    bars: dict[str, pd.DataFrame]
    costs: dict[str, float]
    lines: tuple[str, ...]
    window: int = sh1_declaration.FLOW_WINDOW
    min_defined: int = sh1_declaration.FLOW_MIN_DEFINED
    levels: tuple[float, ...] = sh1_declaration.FLOW_LEVELS


@dataclass(frozen=True)
class DrawTask:
    """One surrogate draw: a null (`REGISTERED_NULL` or `SIGN_NULL`) and the draw number."""

    null: str
    draw: int


@dataclass(frozen=True)
class DrawResult:
    """What one draw gives: the gross tested figure and the trade count of every line, by record id."""

    figures: dict[str, float]
    trades: dict[str, int]


def draw_stream(seed: int, draw: int) -> list[int]:
    """The seed sequence of one draw: `[seed, draw]` (the study passes the seed of the null)."""
    for name, value in (("seed", seed), ("draw", draw)):
        if not _plain_int(value) or value < 0:
            raise ScoringError(f"{name} must be an integer of at least 0")
    return [int(seed), int(draw)]


def surrogate_frames(bars: Mapping[str, pd.DataFrame], null: str, seed: int, draw: int) -> dict[str, pd.DataFrame]:
    """The surrogate bars of one draw of a null, the coins put back in the order of `bars`.

    The registered null is `sh1_null.joint_keep_drift_surrogates` and the sign null is
    `surrogates.joint_sign_surrogates`, both with the default `from_idx` (the whole history, the study's own use). The
    one generator of a draw is made here from `draw_stream(seed, draw)`.
    """
    if null not in (REGISTERED_NULL, SIGN_NULL):
        raise ScoringError(f"unknown null {null!r}, SH1 runs {[REGISTERED_NULL, SIGN_NULL]}")
    rng = np.random.default_rng(draw_stream(seed, draw))
    if null == REGISTERED_NULL:
        frames = sh1_null.joint_keep_drift_surrogates(dict(bars), STEP_MS, rng)
    else:
        frames = surrogates.joint_sign_surrogates(dict(bars), STEP_MS, rng)
    return {symbol: frames[symbol] for symbol in bars}


def draw_figures(
    bars: Mapping[str, pd.DataFrame],
    costs: Mapping[str, float],
    lines: Sequence[str],
    *,
    window: int = sh1_declaration.FLOW_WINDOW,
    min_defined: int = sh1_declaration.FLOW_MIN_DEFINED,
    levels: Sequence[float] = sh1_declaration.FLOW_LEVELS,
) -> dict[str, tuple[float, int]]:
    """Every line's gross tested figure and trade count on the given bars: no daily table, no extras, no view.

    The figure is `sum of the coins' gross log returns / total bars`, the formula of `atlas.pooled_per_bar` for
    `gross`, so on the real bars it equals the real pass bit for bit. The trade count is the sum of the coins' trade
    rows. Entries are released as `score_real` releases them. No settlements are given, so there is no funding.
    """
    prep = Prepared(bars, costs, None, window=window, min_defined=min_defined, levels=levels)
    ids = tuple(lines)
    if len(set(ids)) != len(ids):
        raise ScoringError("a line id appears twice")
    parsed = [_parse_line(line_id) for line_id in ids]
    points = _release_points([p.entry for p in parsed])
    out: dict[str, tuple[float, int]] = {}
    for index, (line_id, parts) in enumerate(zip(ids, parsed, strict=True)):
        runs = _run_line(prep, parts)
        gross = np.concatenate([t1_cells.log_returns(run) for run in runs])
        out[line_id] = (float(gross.sum()) / prep.total_bars, int(sum(len(run.trades) for run in runs)))
        if index in points:
            prep.release(*points[index])
    return out


def surrogate_draw(inputs: DrawInput, registered_seed: int, sign_seed: int, task: DrawTask) -> DrawResult:
    """One draw: the surrogate bars of the task's null, then every line re-run on them (signals, entries and exits).

    The seed is `registered_seed` for `REGISTERED_NULL` and `sign_seed` for `SIGN_NULL`. A line that makes no trade has
    the figure 0.0 as on the real bars, so no draw is left out of a p. A figure that is not finite is a `ScoringError`
    naming the line and the draw.
    """
    if task.null == REGISTERED_NULL:
        seed = registered_seed
    elif task.null == SIGN_NULL:
        seed = sign_seed
    else:
        raise ScoringError(f"unknown null {task.null!r}, SH1 runs {[REGISTERED_NULL, SIGN_NULL]}")
    frames = surrogate_frames(inputs.bars, task.null, seed, task.draw)
    scored = draw_figures(
        frames,
        inputs.costs,
        inputs.lines,
        window=inputs.window,
        min_defined=inputs.min_defined,
        levels=inputs.levels,
    )
    bad = sorted(line_id for line_id, (figure, _) in scored.items() if not math.isfinite(figure))
    if bad:
        raise ScoringError(f"draw {task.draw} of {task.null} gave a figure that is not finite for line {bad[0]}")
    return DrawResult(
        figures={line_id: figure for line_id, (figure, _) in scored.items()},
        trades={line_id: count for line_id, (_, count) in scored.items()},
    )


def _init_worker(inputs: DrawInput, registered_seed: int, sign_seed: int) -> None:
    _WORKER_STATE.update(inputs=inputs, registered_seed=registered_seed, sign_seed=sign_seed)


def _worker_draw(task: DrawTask) -> DrawResult:
    return surrogate_draw(_WORKER_STATE["inputs"], _WORKER_STATE["registered_seed"], _WORKER_STATE["sign_seed"], task)


def draw_tasks(draws: int = DRAWS) -> list[DrawTask]:
    """Every draw of the registered null in draw order, then every draw of the sign null."""
    if not _plain_int(draws) or draws < 1:
        raise ScoringError("draws must be an integer of at least 1")
    return [DrawTask(null, draw) for null in (REGISTERED_NULL, SIGN_NULL) for draw in range(draws)]


def run_draws(
    inputs: DrawInput, registered_seed: int, sign_seed: int, workers: int, draws: int = DRAWS
) -> dict[str, list[DrawResult]]:
    """Every draw of both nulls, split by draw number over `workers` processes, keyed by null in draw order.

    A draw depends on its seed stream and the bars only, so the number of workers changes no figure. One worker runs in
    this process. More use a pool with the `spawn` context, each worker receiving the inputs once when it starts.
    """
    if not _plain_int(workers) or not 1 <= workers <= MAX_WORKERS:
        raise ScoringError(f"workers must be an integer from 1 to {MAX_WORKERS}")
    tasks = draw_tasks(draws)
    if workers == 1:
        results = [surrogate_draw(inputs, registered_seed, sign_seed, task) for task in tasks]
    else:
        # Spawn, not fork: this process may already hold numeric library threads.
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_worker,
            initargs=(inputs, registered_seed, sign_seed),
        ) as pool:
            results = list(pool.map(_worker_draw, tasks))
    out: dict[str, list[DrawResult]] = {REGISTERED_NULL: [], SIGN_NULL: []}
    for task, result in zip(tasks, results, strict=True):
        out[task.null].append(result)
    return out


def mean_draw_trades(results: Sequence[DrawResult], record_id: str) -> float:
    """The mean trade count of one line over the draws of one null."""
    if not results:
        raise ScoringError("results must hold at least one draw")
    return math.fsum(result.trades[record_id] for result in results) / len(results)
