"""Per bar returns of rule trades and the descriptive tables of study M1. SANDBOX, exploration, no claim.

Pure functions on frames already in memory. Bars are numbered from 0 within one symbol, and every table takes
the episodes of ONE timeframe (and one segment): the caller never mixes them.

A definition column is a definition with its parameter, such as D2_20 (D3 has the single column D3_0).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from itertools import combinations

import numpy as np
import pandas as pd

from sandbox.bars import DAY_MS, INTERVAL_MS
from sandbox.episodes import D1_K, D2_N, D4_N, D5_W, all_episodes

DEFINITION_COLUMNS = (
    *(f"D1_{k}" for k in D1_K),
    *(f"D2_{n}" for n in D2_N),
    "D3_0",
    *(f"D4_{n}" for n in D4_N),
    *(f"D5_{w}" for w in D5_W),
)
YEAR_MS = 365.25 * DAY_MS
LATENESS_LEG = "D1_4"
LATENESS_SIGNALS = ("confirm", "D2_20", "D2_55", "D4_20", "D4_50", *(f"D5_{w}" for w in D5_W))
SHAPE_FEATURES = ("count", "durP50", "durP90", "durP99", "sizeP50", "sizeP90", "sizeP99")

_QUARTILES = (25, 50, 75)
_TAIL_PERCENTILES = (50, 90, 99)
_QUARTILE_COLUMNS = tuple(f"{name}P{q}" for name in ("bars", "sizeLog", "sizeAtr") for q in _QUARTILES)
_TABLE1_COLUMNS = (
    "timeframe",
    "definition",
    "symbol",
    "episodes",
    "perYear",
    *_QUARTILE_COLUMNS,
    "shareUp",
    "shareDown",
    "shareNeither",
)
_TABLE2_COLUMNS = ("definition", "group", "value", "episodes", *_QUARTILE_COLUMNS)
_OVERLAP_COLUMNS = ("definitionA", "definitionB", "barsBoth", "barsEither", "jaccard")
_SUMMARY_COLUMNS = ("signal", "legs", "missed", "medianDelayBars", "medianShareAhead")
_BAND_KEYS = ("symbol", "definition", "feature")
_BAND_COLUMNS = (*_BAND_KEYS, "real", "surrogateMedian", "low", "high", "ratio", "outside", "distance", "draws")

Masks = tuple[np.ndarray, np.ndarray]


def _require_columns(frame: pd.DataFrame, required: tuple[str, ...], name: str) -> None:
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {missing}")


def _interval_ms(interval: str) -> int:
    if interval not in INTERVAL_MS:
        raise ValueError(f"Unknown interval: {interval}")
    return INTERVAL_MS[interval]


def _percentiles(values: np.ndarray, percentiles: tuple[int, ...]) -> list[float]:
    """Linear percentiles of the finite values, NaN when there are none."""
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return [math.nan] * len(percentiles)
    return [float(v) for v in np.percentile(finite, percentiles)]


def _definition_keys(episodes: pd.DataFrame) -> np.ndarray:
    """The definition column of every episode row."""
    _require_columns(episodes, ("definition", "parameter"), "episodes")
    keys = [
        f"{definition}_{parameter}"
        for definition, parameter in zip(episodes["definition"].tolist(), episodes["parameter"].tolist(), strict=True)
    ]
    unknown = sorted(set(keys) - set(DEFINITION_COLUMNS))
    if unknown:
        raise ValueError(f"unknown definition columns: {unknown}")
    return np.array(keys, dtype=object)


# Per bar returns (clarification 21).


def bar_returns(trades: pd.DataFrame, bars: pd.DataFrame, cost_per_side: float) -> pd.DataFrame:
    """Gross, cost and net log return of every bar, from the trades `measures.rule_trades` built on these bars.

    A trade holds from the open of its entry bar to the open of its exit bar, and a marked trade to the close of
    the last bar. The cost of a side is charged on the entry bar and again on the exit bar.
    """
    if isinstance(cost_per_side, (bool, np.bool_)) or not isinstance(
        cost_per_side, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"cost_per_side must be a number, got {type(cost_per_side).__name__}")
    if not math.isfinite(cost_per_side) or cost_per_side < 0.0:
        raise ValueError(f"cost_per_side must be finite and >= 0, got {cost_per_side}")
    _require_columns(trades, ("sign", "entryIdx", "exitIdx", "markedOpen"), "trades")
    _require_columns(bars, ("openTime", "open", "close"), "bars")

    n = len(bars)
    open_time = bars["openTime"].to_numpy(dtype=np.int64)
    opens = bars["open"].to_numpy(dtype=np.float64)
    closes = bars["close"].to_numpy(dtype=np.float64)
    for name, prices in (("open", opens), ("close", closes)):
        if not (np.isfinite(prices) & (prices > 0.0)).all():
            raise ValueError(f"bars.{name} must be finite and greater than 0")

    sign = trades["sign"].to_numpy(dtype=np.int64)
    entry = trades["entryIdx"].to_numpy(dtype=np.int64)
    leave = trades["exitIdx"].to_numpy(dtype=np.int64)
    marked = trades["markedOpen"].to_numpy(dtype=bool)
    if not np.isin(sign, (-1, 1)).all():
        raise ValueError("trades.sign must be +1 or -1")
    if ((entry < 0) | (leave < entry) | (leave >= n)).any():
        raise ValueError(f"trades must satisfy 0 <= entryIdx <= exitIdx <= {n - 1}")
    if (leave[marked] != n - 1).any():
        raise ValueError("a marked trade must exit on the last bar: these trades belong to other bars")

    open_to_open = np.log(opens[1:] / opens[:-1])
    gross: dict[int, np.ndarray] = {}
    cost: dict[int, np.ndarray] = {}
    for side in (1, -1):
        of_side = sign == side
        change = np.zeros(n, dtype=np.int64)
        np.add.at(change, entry[of_side], 1)
        np.add.at(change, leave[of_side], -1)
        holding = np.cumsum(change)[:-1]

        side_gross = np.zeros(n, dtype=np.float64)
        side_gross[:-1] = np.where(holding != 0, side * holding * open_to_open, 0.0)
        at_close = leave[of_side & marked]
        np.add.at(side_gross, at_close, side * np.log(closes[at_close] / opens[at_close]))

        side_cost = np.zeros(n, dtype=np.float64)
        np.add.at(side_cost, entry[of_side], float(cost_per_side))
        np.add.at(side_cost, leave[of_side], float(cost_per_side))
        gross[side] = side_gross
        cost[side] = side_cost

    return pd.DataFrame(
        {
            "openTime": open_time.copy(),
            "gross": gross[1] + gross[-1],
            "cost": cost[1] + cost[-1],
            "longNet": gross[1] - cost[1],
            "shortNet": gross[-1] - cost[-1],
        }
    )


def pooled_per_bar(frames: list[pd.DataFrame]) -> dict:
    """Mean per bar figures over the `bar_returns` frames of several symbols, in all and by UTC year."""
    total = sum(len(frame) for frame in frames)
    if total == 0:
        raise ValueError("pooled_per_bar needs at least one bar")
    for frame in frames:
        _require_columns(frame, ("openTime", "gross", "cost", "longNet", "shortNet"), "frame")

    open_time = np.concatenate([frame["openTime"].to_numpy(dtype=np.int64) for frame in frames])
    columns = {
        name: np.concatenate([frame[name].to_numpy(dtype=np.float64) for frame in frames])
        for name in ("gross", "cost", "longNet", "shortNet")
    }
    gross = columns["gross"]
    net = gross - columns["cost"]
    years = open_time.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970

    by_year: list[tuple[int, int, float, float]] = []
    for year in np.unique(years).tolist():
        inside = years == year
        count = int(inside.sum())
        by_year.append((year, count, float(gross[inside].sum()) / count, float(net[inside].sum()) / count))

    return {
        "bars": total,
        "gross": float(gross.sum()) / total,
        "net": float(net.sum()) / total,
        "longNet": float(columns["longNet"].sum()) / total,
        "shortNet": float(columns["shortNet"].sum()) / total,
        "years": by_year,
    }


# Catalogue and Tables 1 to 3.


def catalogue(bars_by_symbol: dict[str, pd.DataFrame], interval: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """All episodes of every symbol, and the D5 count of bars without a threshold per symbol and parameter."""
    step = _interval_ms(interval)
    if not bars_by_symbol:
        raise ValueError("bars_by_symbol must not be empty")

    frames: list[pd.DataFrame] = []
    missing_rows: list[tuple[str, str, int, int]] = []
    for symbol in sorted(bars_by_symbol):
        episodes, missing = all_episodes(bars_by_symbol[symbol], step)
        for position, (column, value) in enumerate((("symbol", symbol), ("timeframe", interval))):
            episodes.insert(position, column, pd.Series([value] * len(episodes), index=episodes.index, dtype="str"))
        frames.append(episodes)
        missing_rows.extend((symbol, interval, parameter, count) for parameter, count in sorted(missing.items()))

    without_threshold = pd.DataFrame(missing_rows, columns=["symbol", "timeframe", "parameter", "barsWithoutThreshold"])
    return pd.concat(frames, ignore_index=True), without_threshold


def _covered(starts: np.ndarray, ends: np.ndarray, n_bars: int) -> np.ndarray:
    """Bars inside at least one of the inclusive ranges."""
    change = np.zeros(n_bars + 1, dtype=np.int64)
    np.add.at(change, starts, 1)
    np.add.at(change, ends + 1, -1)
    return np.cumsum(change[:-1]) > 0


def state_masks(episodes_of_one_symbol: pd.DataFrame, n_bars: int) -> dict[str, Masks]:
    """Up and down bars of every definition column. Unfinished episodes count, and up and down may overlap."""
    episodes = episodes_of_one_symbol
    _require_columns(episodes, ("sign", "startIdx", "endIdx"), "episodes")
    if "symbol" in episodes.columns and episodes["symbol"].nunique() > 1:
        raise ValueError("state_masks takes the episodes of one symbol")
    keys = _definition_keys(episodes)
    signs = episodes["sign"].to_numpy(dtype=np.int64)
    starts = episodes["startIdx"].to_numpy(dtype=np.int64)
    ends = episodes["endIdx"].to_numpy(dtype=np.int64)
    if ((starts < 0) | (ends < starts) | (ends >= n_bars)).any():
        raise ValueError(f"episodes must satisfy 0 <= startIdx <= endIdx <= {n_bars - 1}")

    out: dict[str, Masks] = {}
    for definition in DEFINITION_COLUMNS:
        of_definition = keys == definition
        up = of_definition & (signs > 0)
        down = of_definition & (signs < 0)
        out[definition] = (_covered(starts[up], ends[up], n_bars), _covered(starts[down], ends[down], n_bars))
    return out


def _masks_by_symbol(episodes: pd.DataFrame, bar_counts: dict[str, int]) -> dict[str, dict[str, Masks]]:
    """State masks of every symbol in bar_counts, in sorted order."""
    _require_columns(episodes, ("symbol",), "episodes")
    unknown = sorted(set(episodes["symbol"].tolist()) - set(bar_counts))
    if unknown:
        raise ValueError(f"bar_counts is missing symbols: {unknown}")
    return {
        symbol: state_masks(episodes[episodes["symbol"] == symbol], bar_counts[symbol]) for symbol in sorted(bar_counts)
    }


def _quartile_columns(episodes: pd.DataFrame) -> dict[str, float]:
    """Quartiles of duration and of size in the episode's own direction, over complete episodes only."""
    done = episodes[episodes["complete"].to_numpy(dtype=bool)]
    sign = done["sign"].to_numpy(dtype=np.float64)
    # episodes.py stores sizeLog = ln(close_end / close_base) and sizeAtr = (close_end - close_base) / atr as
    # the raw price move, not multiplied by sign. The move in the episode's own direction is therefore
    # sign * size, and it is negative for a state that lost.
    values = (
        done["bars"].to_numpy(dtype=np.float64),
        sign * done["sizeLog"].to_numpy(dtype=np.float64),
        sign * done["sizeAtr"].to_numpy(dtype=np.float64),
    )
    figures = [figure for column in values for figure in _percentiles(column, _QUARTILES)]
    return dict(zip(_QUARTILE_COLUMNS, figures, strict=True))


def table1(episodes: pd.DataFrame, bar_counts: dict[str, int], interval: str) -> pd.DataFrame:
    """Table 1 of one timeframe: per definition column, pooled over symbols (ALL) and per symbol."""
    step = _interval_ms(interval)
    masks = _masks_by_symbol(episodes, bar_counts)
    keys = _definition_keys(episodes)
    symbol_of = episodes["symbol"].to_numpy(dtype=object)

    rows: list[dict[str, object]] = []
    for definition in DEFINITION_COLUMNS:
        of_definition = keys == definition
        for label in ("ALL", *masks):
            members = list(masks) if label == "ALL" else [label]
            selected = episodes[of_definition if label == "ALL" else of_definition & (symbol_of == label)]
            n_bars = sum(bar_counts[member] for member in members)
            up = down = neither = 0
            for member in members:
                up_mask, down_mask = masks[member][definition]
                up += int(up_mask.sum())
                down += int(down_mask.sum())
                neither += int((~(up_mask | down_mask)).sum())
            years = n_bars * step / YEAR_MS
            rows.append(
                {
                    "timeframe": interval,
                    "definition": definition,
                    "symbol": label,
                    "episodes": len(selected),
                    "perYear": len(selected) / years if years > 0 else math.nan,
                    **_quartile_columns(selected),
                    "shareUp": up / n_bars if n_bars > 0 else math.nan,
                    "shareDown": down / n_bars if n_bars > 0 else math.nan,
                    "shareNeither": neither / n_bars if n_bars > 0 else math.nan,
                }
            )
    return pd.DataFrame(rows, columns=list(_TABLE1_COLUMNS))


def table2(episodes: pd.DataFrame, vol_tercile: np.ndarray) -> pd.DataFrame:
    """Table 2: counts, durations and sizes by year and, separately, by volatility tercile (-1 unknown)."""
    _require_columns(episodes, ("sign", "complete", "bars", "sizeLog", "sizeAtr", "year"), "episodes")
    tercile = np.asarray(vol_tercile, dtype=np.float64)
    if tercile.shape != (len(episodes),):
        raise ValueError("vol_tercile must hold one value per episode row")
    tercile = np.where(np.isnan(tercile), -1.0, tercile)
    if not np.isin(tercile, (-1.0, 1.0, 2.0, 3.0)).all():
        raise ValueError("vol_tercile values must be 1, 2, 3, -1 or NaN")
    keys = _definition_keys(episodes)
    groups = (
        ("year", episodes["year"].to_numpy(dtype=np.int64)),
        ("volTercile", tercile.astype(np.int64)),
    )

    rows: list[dict[str, object]] = []
    for group, values in groups:
        for definition in DEFINITION_COLUMNS:
            of_definition = keys == definition
            for value in np.unique(values[of_definition]).tolist():
                selected = episodes[of_definition & (values == value)]
                rows.append(
                    {
                        "definition": definition,
                        "group": group,
                        "value": value,
                        "episodes": len(selected),
                        **_quartile_columns(selected),
                    }
                )
    return pd.DataFrame(rows, columns=list(_TABLE2_COLUMNS))


def table2_full(
    episodes: pd.DataFrame,
    vol_tercile: np.ndarray,
    bar_groups: dict[str, dict[str, np.ndarray]],
    interval: str,
) -> pd.DataFrame:
    """Table 2 as Table 1 split by year and by volatility tercile, pooled over the symbols of `bar_groups`.

    `bar_groups` holds, per symbol, one `year` and one `volTercile` value (-1 unknown) for every bar. A group
    with bars and no episode keeps its row, with a count of 0.
    """
    step = _interval_ms(interval)
    bar_counts = {symbol: len(groups["year"]) for symbol, groups in bar_groups.items()}
    masks = _masks_by_symbol(episodes, bar_counts)

    rows: list[dict[str, object]] = []
    for group in ("year", "volTercile"):
        values = sorted({value for groups in bar_groups.values() for value in groups[group].tolist()})
        for definition in DEFINITION_COLUMNS:
            for value in values:
                total = up = down = neither = 0
                for symbol, groups in bar_groups.items():
                    inside = groups[group] == value
                    up_mask, down_mask = masks[symbol][definition]
                    total += int(inside.sum())
                    up += int((up_mask & inside).sum())
                    down += int((down_mask & inside).sum())
                    neither += int((inside & ~(up_mask | down_mask)).sum())
                rows.append(
                    {
                        "definition": definition,
                        "group": group,
                        "value": value,
                        "exposureBars": total,
                        "shareUp": up / total,
                        "shareDown": down / total,
                        "shareNeither": neither / total,
                    }
                )
    keys = {"definition": "str", "group": "str", "value": "int64"}
    exposure = pd.DataFrame(rows).astype(keys)
    # The key types are set on both sides: a table without a single episode would otherwise hold objects.
    counted = table2(episodes, vol_tercile).astype(keys)
    out = exposure.merge(counted, on=list(keys), how="left", validate="one_to_one")
    out["episodes"] = out["episodes"].fillna(0).astype(np.int64)
    out["perYear"] = out["episodes"] / (out["exposureBars"] * step / YEAR_MS)
    leading = ["definition", "group", "value", "exposureBars", "episodes", "perYear"]
    return out[[*leading, "shareUp", "shareDown", "shareNeither", *_QUARTILE_COLUMNS]]


def _overlap_counts(masks_a: Masks, masks_b: Masks) -> tuple[int, int]:
    """Bars where both definitions hold the same side, and bars where either holds any side."""
    up_a, down_a = masks_a
    up_b, down_b = masks_b
    same = (up_a & up_b) | (down_a & down_b)
    either = up_a | down_a | up_b | down_b
    return int(same.sum()), int(either.sum())


def jaccard(masks_a: Masks, masks_b: Masks) -> float:
    """Same side bars over bars where either definition is up or down, NaN when there are none."""
    same, either = _overlap_counts(masks_a, masks_b)
    return same / either if either else math.nan


def table3_overlap(episodes: pd.DataFrame, bar_counts: dict[str, int]) -> pd.DataFrame:
    """Jaccard overlap of every pair of definition columns, numerators and denominators summed over symbols."""
    masks = _masks_by_symbol(episodes, bar_counts)
    rows: list[tuple[str, str, int, int, float]] = []
    for first, second in combinations(DEFINITION_COLUMNS, 2):
        same = either = 0
        for of_symbol in masks.values():
            symbol_same, symbol_either = _overlap_counts(of_symbol[first], of_symbol[second])
            same += symbol_same
            either += symbol_either
        rows.append((first, second, same, either, same / either if either else math.nan))
    return pd.DataFrame(rows, columns=list(_OVERLAP_COLUMNS))


def table3_lateness(episodes: pd.DataFrame, bars_by_symbol: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """How late each signal arrives inside every complete D1 leg with k = 4, and how much was still ahead.

    A signal counts when it has the leg's sign and is known on a bar from the pivot to the end of the leg. The
    leg's own confirmation always counts: it can come after the extreme that later ends the leg, and nothing of
    the leg is ahead then (share 0). Both figures use the leg's end, a label, so neither is a tradable result.
    """
    _require_columns(episodes, ("symbol", "sign", "startIdx", "knownIdx", "endIdx", "complete"), "episodes")
    keys = _definition_keys(episodes)
    symbol_of = episodes["symbol"].to_numpy(dtype=object)
    signs = episodes["sign"].to_numpy(dtype=np.int64)
    starts = episodes["startIdx"].to_numpy(dtype=np.int64)
    known = episodes["knownIdx"].to_numpy(dtype=np.int64)
    ends = episodes["endIdx"].to_numpy(dtype=np.int64)
    is_leg = (keys == LATENESS_LEG) & episodes["complete"].to_numpy(dtype=bool)

    symbols_out: list[str] = []
    starts_out: list[int] = []
    ends_out: list[int] = []
    signs_out: list[int] = []
    signals_out: list[str] = []
    delays_out: list[float] = []
    shares_out: list[float] = []

    for symbol in sorted(set(symbol_of[is_leg].tolist())):
        if symbol not in bars_by_symbol:
            raise ValueError(f"bars_by_symbol is missing symbol {symbol}")
        close = bars_by_symbol[symbol]["close"].to_numpy(dtype=np.float64)
        of_symbol = symbol_of == symbol
        signal_bars = {
            (signal, side): np.sort(known[of_symbol & (keys == signal) & (signs == side)])
            for signal in LATENESS_SIGNALS[1:]
            for side in (1, -1)
        }
        legs = np.flatnonzero(is_leg & of_symbol)
        for row in legs[np.argsort(starts[legs], kind="mergesort")].tolist():
            sign, start, end = int(signs[row]), int(starts[row]), int(ends[row])
            if start < 0 or end < start or end >= len(close):
                raise ValueError(f"{symbol}: a leg lies outside its bars")
            leg_size = sign * math.log(close[end] / close[start])
            for signal in LATENESS_SIGNALS:
                seen = None
                if signal == "confirm":
                    seen = int(known[row])
                    if not 0 <= seen < len(close):
                        raise ValueError(f"{symbol}: a leg's confirmation lies outside its bars")
                else:
                    candidates = signal_bars[(signal, sign)]
                    first = int(np.searchsorted(candidates, start, side="left"))
                    if first < len(candidates) and candidates[first] <= end:
                        seen = int(candidates[first])
                delay = share = math.nan
                if seen is not None:
                    delay = float(seen - start)
                    if leg_size != 0.0:
                        share = sign * math.log(close[end] / close[seen]) / leg_size if seen <= end else 0.0
                symbols_out.append(symbol)
                starts_out.append(start)
                ends_out.append(end)
                signs_out.append(sign)
                signals_out.append(signal)
                delays_out.append(delay)
                shares_out.append(share)

    return pd.DataFrame(
        {
            "symbol": pd.Series(symbols_out, dtype="str"),
            "legStartIdx": np.array(starts_out, dtype=np.int64),
            "legEndIdx": np.array(ends_out, dtype=np.int64),
            "sign": np.array(signs_out, dtype=np.int64),
            "signal": pd.Series(signals_out, dtype="str"),
            "delayBars": np.array(delays_out, dtype=np.float64),
            "shareAhead": np.array(shares_out, dtype=np.float64),
        }
    )


def lateness_summary(frame: pd.DataFrame) -> pd.DataFrame:
    """Per signal: legs, missed legs, and the median delay and share ahead of the legs that have them."""
    _require_columns(frame, ("signal", "delayBars", "shareAhead"), "frame")
    rows: list[tuple[str, int, int, float, float]] = []
    for signal in LATENESS_SIGNALS:
        selected = frame[frame["signal"] == signal]
        if len(selected) == 0:
            continue
        delays = selected["delayBars"].to_numpy(dtype=np.float64)
        shares = selected["shareAhead"].to_numpy(dtype=np.float64)
        median_delay = _percentiles(delays, (50,))[0]
        median_share = _percentiles(shares, (50,))[0]
        rows.append((signal, len(selected), int(np.isnan(delays).sum()), median_delay, median_share))
    return pd.DataFrame(rows, columns=list(_SUMMARY_COLUMNS))


# Table 4 pieces: real against surrogate.


def shape_stats(episodes: pd.DataFrame, symbols_expected: Sequence[str] | None = None) -> pd.DataFrame:
    """Episode count and tail percentiles of duration and size, per symbol and definition column.

    Every symbol in `symbols_expected` (default: every symbol that has an episode) gets every definition column,
    so that a count of zero is a value, also for a series that produced no episode at all.
    """
    _require_columns(episodes, ("symbol", "sign", "complete", "bars", "sizeLog"), "episodes")
    keys = _definition_keys(episodes)
    symbols = episodes["symbol"].tolist()
    complete = episodes["complete"].to_numpy(dtype=bool)
    durations = episodes["bars"].to_numpy(dtype=np.float64)
    # Size in the episode's own direction, see _quartile_columns.
    sizes = episodes["sign"].to_numpy(dtype=np.float64) * episodes["sizeLog"].to_numpy(dtype=np.float64)

    positions: defaultdict[tuple[str, str], list[int]] = defaultdict(list)
    for row, key in enumerate(zip(symbols, keys.tolist(), strict=True)):
        positions[key].append(row)

    rows: list[tuple[str, str, str, float]] = []
    for symbol in sorted(set(symbols) | set(symbols_expected or ())):
        for definition in DEFINITION_COLUMNS:
            members = np.array(positions.get((symbol, definition), []), dtype=np.int64)
            done = members[complete[members]]
            figures = (
                float(len(members)),
                *_percentiles(durations[done], _TAIL_PERCENTILES),
                *_percentiles(sizes[done], _TAIL_PERCENTILES),
            )
            rows.extend(
                (symbol, definition, feature, figure) for feature, figure in zip(SHAPE_FEATURES, figures, strict=True)
            )
    return pd.DataFrame(rows, columns=[*_BAND_KEYS, "value"])


def _values_by_key(frame: pd.DataFrame, name: str) -> dict[tuple[str, str, str], float]:
    _require_columns(frame, (*_BAND_KEYS, "value"), name)
    keys = list(zip(*(frame[column].tolist() for column in _BAND_KEYS), strict=True))
    if len(set(keys)) != len(keys):
        raise ValueError(f"{name} repeats a (symbol, definition, feature) row")
    return dict(zip(keys, frame["value"].tolist(), strict=True))


def against_band(real: pd.DataFrame, draws: list[pd.DataFrame]) -> pd.DataFrame:
    """Set each real `shape_stats` row against the 5th to 95th percentile of the same row over the draws."""
    if not draws:
        raise ValueError("draws must not be empty")
    observed = _values_by_key(real, "real")
    values = np.full((len(observed), len(draws)), np.nan, dtype=np.float64)
    for column, draw in enumerate(draws):
        of_draw = _values_by_key(draw, "draw")
        values[:, column] = [of_draw.get(key, math.nan) for key in observed]

    rows: list[tuple[object, ...]] = []
    for (key, value), surrogate in zip(observed.items(), values, strict=True):
        finite = surrogate[np.isfinite(surrogate)]
        low, median, high = _percentiles(finite, (5, 50, 95))
        ratio = value / median if math.isfinite(median) and median != 0.0 else math.nan
        outside = False
        # NaN, not 0, where there is nothing to compare: such a row is not known to be inside.
        distance = math.nan
        if math.isfinite(value) and math.isfinite(low) and math.isfinite(high):
            outside = bool(value < low or value > high)
            if not outside:
                distance = 0.0
            elif high == low:
                distance = math.inf
            else:
                distance = (value - high if value > high else low - value) / (high - low)
        rows.append((*key, value, median, low, high, ratio, outside, distance, int(finite.size)))
    return pd.DataFrame(rows, columns=list(_BAND_COLUMNS))


def outside_share_consistent(
    n_outside: int,
    n_rows: int,
    expected: float = 0.10,
    alpha: float = 0.01,
) -> tuple[bool, float]:
    """Two sided exact binomial test of the rows outside the band: (p > alpha, p)."""
    if n_rows <= 0:
        raise ValueError(f"n_rows must be positive, got {n_rows}")
    if not 0 <= n_outside <= n_rows:
        raise ValueError(f"n_outside must be in 0 .. {n_rows}, got {n_outside}")
    if not 0.0 < expected < 1.0:
        raise ValueError(f"expected must be in (0, 1), got {expected}")
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha must be in (0, 1), got {alpha}")

    log_in = math.log(expected)
    log_out = math.log1p(-expected)
    # In logs, because the binomial coefficient of a few thousand rows does not fit in a float.
    log_probabilities = [
        math.log(math.comb(n_rows, k)) + k * log_in + (n_rows - k) * log_out for k in range(n_rows + 1)
    ]
    limit = log_probabilities[n_outside] + math.log1p(1e-7)
    p = min(1.0, math.fsum(math.exp(value) for value in log_probabilities if value <= limit))
    return p > alpha, p
