"""CM1, the run: Parts A, B, B2 and D of the quote and trade measurement. SANDBOX, exploration, no claim.

The command opens the five pulls, runs every symbol-day of the quote pull and every spot day of the ten signal
coins, keeps what CM1 says is kept, and writes the tables and the statement in CM1's fixed form. It scores no rule,
computes no return, states no count of trials and counts nothing toward N. Build briefs 42f (draft 2) and 42g govern.

    python -m sandbox.checks.cm1_costs --pulls DIR --out DIR [--workers N] [--resume]

Every statistic comes from `sandbox.cm1_stats`. This file selects, merges value counts, counts and writes. A quote
file or a trade file is read only through `sandbox.quotes.read_quote_day` and `sandbox.taker_orders.read_trades`,
which gate the file first. Nothing of the measurement is printed: stdout holds the paths of the files written and
stderr holds counts and seconds.

Exit codes: 0 done. 2 bad input or a failed precheck. 3 a sealed stop (a file the gate did not open, or sealed rows
inside a file). 4 a file that could not be read, or any other error.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from sandbox import cm1_stats, costs, pulls, quotes, runner, taker_orders

SCHEMA = "cm1-costs-1"
REVISION_FILE = runner.REVISION_FILE

QUOTE_PULL = quotes.QUOTES
FUTURES_PULL = quotes.FUTURES_TRADES
SPOT_PULL = quotes.SPOT_TRADES
DAILY_PULL = "um-1d"
HOURLY_PULL = "um-1h"
STATE_SYMBOL = "BTCUSDT"  # CM1: the hour states and the stressed days come from the bars of this symbol

SET_NAMES = ("calm", "stressed", "stressedCalendar")
STATEMENT_SETS = ("calm", "stressed")
GROUP_KEYS = ("100", "1000", "10000")
STATEMENT_GROUP = 1  # the 1,000 USD group
LEVEL_KEYS = tuple(f"p{level}" for level in cm1_stats.LEVELS)
STATE_KEYS = ("inForce", "noQuote", "crossed", "stale")
STATE_TEXTS = ("in force", "without a quote", "bid at or above ask", "older than 300 s")
LEFT_OUT_KEYS = ("noQuote", "crossed", "stale")
UNRANKED = "unranked"
BEYOND_TIERS = "50 (clause C1)"
TOO_FEW_TEXT = "too few"
NOT_USABLE_TEXT = "not usable"

QUOTE_COUNTS = ("quoteRows", "quoteOutOfDayRows", "quoteBadRows", "quoteLateRows")
TRADE_COUNTS = ("tradeRows", "tradeOutOfDayRows", "tradeBadRows", "tradeUnorderedRows", "tradeIdGaps")
ORDER_COUNTS = ("cuts", "broken")
COUNT_NAMES = QUOTE_COUNTS + TRADE_COUNTS + ORDER_COUNTS
SPOT_COUNT_NAMES = TRADE_COUNTS + ORDER_COUNTS

OUTPUT_NAMES = (
    "setup.json",
    "hours.csv",
    "ranks.csv",
    "check.json",
    "tables.json",
    "counts.json",
    "hourly.csv",
    "tables.md",
    "statement.md",
)

EXIT_BAD_INPUT = 2
EXIT_SEALED = 3
EXIT_UNREADABLE = 4

SANDBOX_LINE = "SANDBOX, exploration, no claim."
NOTE_PART_A = (
    "Part A is a time-weighted spread, the spread at a random moment. It is not the spread at the moments takers "
    "trade. B2 measures that."
)
NOTE_BIAS = (
    "Traders size their orders to the book, so the cost of orders that were sent understates what an order of fixed "
    "size would pay at a random moment. Orders sent within one millisecond whose prices do not repeat cannot be told "
    "apart and are read as one, which moves small orders into larger groups. Part B and B2 are therefore a lower "
    "bound for the sizing effect only, not a strict bound. Part A's room share says how often a walk would have been "
    "needed at all."
)
NOTE_HOURLY = "Its quantiles describe how the typical cost of an hour varies, not the cost of a single order."
NOTE_PART_D = (
    "The check does not cover the difference in tick size between spot and futures. The check bounds the absolute "
    "error only, for coins whose half-spread is below 1 basis point, and the spot figure is the half-spread at "
    "moments of opposite-side trade pairs, not at a random moment."
)
NOTE_STRESSED = (
    "The stressed figures over-weight the most extreme days and likely read high for a typical stressed hour."
)
SENTENCE = (
    "The cost is measured from orders that were sent. That tends to understate what an order of fixed size would pay "
    "at a random moment, but it is not a strict bound. A figure below a charged tier does not show that the tier was "
    "too high."
)
STATEMENT_LAST_LINE = "The full tables are in tables.md."

_COMPACT_AT = 16
_PROGRESS_EVERY = 100
OTHER_ORDERS = "otherOrders"  # the orders in no size group over all 24 hours, kept beside the reader counts

ValueCounts = cm1_stats.ValueCounts


class BadInput(Exception):
    """A usage or input error found in stage 1, reported as `bad input:` with exit 2."""


# ---------------------------------------------------------------------------------------------------------------------
# Small pure functions
# ---------------------------------------------------------------------------------------------------------------------


def _day_text(ms: int) -> str:
    """The `YYYY-MM-DD` day that starts at a time in ms."""
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%d")


def _share(part: int, whole: int) -> float:
    """A share of two counts, NaN for an empty whole."""
    return math.nan if whole == 0 else part / whole


def _plain(value: float) -> str:
    """A charged figure in basis points as the shortest text: 2.0 reads 2."""
    return f"{value:g}"


def _clean(value: Any) -> Any:
    """Plain Python values for JSON: sorted-key friendly, NaN and infinity as `None`."""
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


def _json_text(document: Mapping[str, Any]) -> str:
    return json.dumps(_clean(document), sort_keys=True, indent=2, allow_nan=False) + "\n"


def _write_text(path: Path, text: str) -> None:
    """Write a text file under a temporary name and rename it when complete."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(text.encode("utf-8"))
    os.replace(temporary, path)


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


# ---------------------------------------------------------------------------------------------------------------------
# The stored form of a symbol-day
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class PairHours:
    """Part D's check data of one futures symbol-day, per hour of the first order of each pair."""

    estimate_counts: tuple[ValueCounts, ...]  # 24 pairs, thousandths of a basis point
    true_counts: tuple[ValueCounts, ...]  # 24 pairs, the half-spread of the quote before the first order
    left_out: np.ndarray  # int64 (24, 3), pairs left out by the state of that quote: no quote, crossed, stale


@dataclass(frozen=True, eq=False)
class DayRecord:
    """Everything stored for one futures symbol-day."""

    part_a: cm1_stats.PartAHours
    part_b: cm1_stats.PartBHours
    pairs: PairHours | None
    counts: dict[str, int]


@dataclass(frozen=True, eq=False)
class SpotRecord:
    """Everything stored for one spot symbol-day of a signal coin."""

    part_b: cm1_stats.PartBHours
    estimates: tuple[ValueCounts, ...] | None
    counts: dict[str, int]


def _pack(prefix: str, parts: Sequence[ValueCounts]) -> dict[str, np.ndarray]:
    """A list of value-count pairs as three arrays: all values, all counts and the offset of each pair."""
    offsets = np.zeros(len(parts) + 1, dtype=np.int64)
    for index, part in enumerate(parts):
        offsets[index + 1] = offsets[index] + part[0].shape[0]
    values = [part[0] for part in parts] or [np.zeros(0, dtype=np.int64)]
    counts = [part[1] for part in parts] or [np.zeros(0, dtype=np.int64)]
    return {
        f"{prefix}_values": np.concatenate(values).astype(np.int64),
        f"{prefix}_counts": np.concatenate(counts).astype(np.int64),
        f"{prefix}_offsets": offsets,
    }


def _unpack(arrays: Mapping[str, np.ndarray], prefix: str) -> tuple[ValueCounts, ...]:
    values = arrays[f"{prefix}_values"]
    counts = arrays[f"{prefix}_counts"]
    offsets = arrays[f"{prefix}_offsets"]
    return tuple(
        (values[offsets[i] : offsets[i + 1]].copy(), counts[offsets[i] : offsets[i + 1]].copy())
        for i in range(offsets.shape[0] - 1)
    )


def _flat(grid: Sequence[Sequence[ValueCounts]]) -> list[ValueCounts]:
    return [cell for row in grid for cell in row]


def _grid(flat: Sequence[ValueCounts]) -> tuple[tuple[ValueCounts, ...], ...]:
    width = cm1_stats.GROUPS
    return tuple(tuple(flat[hour * width + group] for group in range(width)) for hour in range(cm1_stats.HOURS))


def _counts_array(counts: Mapping[str, int], names: Sequence[str]) -> np.ndarray:
    return np.array([counts[name] for name in names], dtype=np.int64)


def _counts_dict(array: np.ndarray, names: Sequence[str]) -> dict[str, int]:
    return {name: int(value) for name, value in zip(names, array, strict=True)}


def _part_a_arrays(part_a: cm1_stats.PartAHours) -> dict[str, np.ndarray]:
    return {
        "a_state": part_a.state_counts,
        "a_room": part_a.room_counts,
        "a_median": part_a.spread_median,
        **_pack("a_spread", part_a.spread_counts),
    }


def _part_a_from(arrays: Mapping[str, np.ndarray]) -> cm1_stats.PartAHours:
    return cm1_stats.PartAHours(
        state_counts=arrays["a_state"],
        room_counts=arrays["a_room"],
        spread_counts=_unpack(arrays, "a_spread"),
        spread_median=arrays["a_median"],
    )


def _part_b_arrays(part_b: cm1_stats.PartBHours) -> dict[str, np.ndarray]:
    return {
        "b_orders": part_b.orders,
        "b_other": part_b.other_orders,
        "b_walked": part_b.walked,
        "b_state": part_b.quote_state_counts,
        "b_median": part_b.walk_median,
        **_pack("b_notional", _flat(part_b.notional_counts)),
        **_pack("b_walk", _flat(part_b.walk_counts)),
        **_pack("b_cost", _flat(part_b.cost_counts)),
    }


def _part_b_from(arrays: Mapping[str, np.ndarray]) -> cm1_stats.PartBHours:
    return cm1_stats.PartBHours(
        orders=arrays["b_orders"],
        other_orders=arrays["b_other"],
        walked=arrays["b_walked"],
        notional_counts=_grid(_unpack(arrays, "b_notional")),
        walk_counts=_grid(_unpack(arrays, "b_walk")),
        walk_median=arrays["b_median"],
        quote_state_counts=arrays["b_state"],
        cost_counts=_grid(_unpack(arrays, "b_cost")),
    )


def day_arrays(record: DayRecord) -> dict[str, np.ndarray]:
    """The arrays that `numpy.savez_compressed` stores for a futures symbol-day."""
    arrays = {
        **_part_a_arrays(record.part_a),
        **_part_b_arrays(record.part_b),
        "counts": _counts_array(record.counts, COUNT_NAMES),
    }
    if record.pairs is not None:
        arrays.update(_pack("d_estimate", record.pairs.estimate_counts))
        arrays.update(_pack("d_true", record.pairs.true_counts))
        arrays["d_left"] = record.pairs.left_out
    return arrays


def spot_arrays(record: SpotRecord) -> dict[str, np.ndarray]:
    """The arrays that `numpy.savez_compressed` stores for a spot symbol-day."""
    arrays = {**_part_b_arrays(record.part_b), "counts": _counts_array(record.counts, SPOT_COUNT_NAMES)}
    if record.estimates is not None:
        arrays.update(_pack("s_estimate", record.estimates))
    return arrays


def _write_npz(path: Path, arrays: Mapping[str, np.ndarray]) -> None:
    """Store arrays under a temporary name and rename the file when complete, so a partial file is never taken."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        np.savez_compressed(handle, **arrays)
    os.replace(temporary, path)


def _read_arrays(path: str | Path) -> dict[str, np.ndarray]:
    with np.load(path, allow_pickle=False) as data:
        return {name: data[name] for name in data.files}


def load_day(path: str | Path) -> DayRecord:
    """Read a stored futures symbol-day back into the objects it was written from."""
    arrays = _read_arrays(path)
    pairs = None
    if "d_left" in arrays:
        pairs = PairHours(
            estimate_counts=_unpack(arrays, "d_estimate"),
            true_counts=_unpack(arrays, "d_true"),
            left_out=arrays["d_left"],
        )
    return DayRecord(
        part_a=_part_a_from(arrays),
        part_b=_part_b_from(arrays),
        pairs=pairs,
        counts=_counts_dict(arrays["counts"], COUNT_NAMES),
    )


def load_spot(path: str | Path) -> SpotRecord:
    """Read a stored spot symbol-day back into the objects it was written from."""
    arrays = _read_arrays(path)
    estimates = _unpack(arrays, "s_estimate") if "s_estimate_offsets" in arrays else None
    return SpotRecord(
        part_b=_part_b_from(arrays),
        estimates=estimates,
        counts=_counts_dict(arrays["counts"], SPOT_COUNT_NAMES),
    )


# ---------------------------------------------------------------------------------------------------------------------
# Stage 2 and stage 4: one symbol-day each
# ---------------------------------------------------------------------------------------------------------------------


def _hour_of(time_ms: np.ndarray, day_start: int) -> np.ndarray:
    return (time_ms - day_start) // cm1_stats.HOUR_MS


def _pair_hours(day_quotes: quotes.QuoteDay, orders: taker_orders.Orders, day_start: int) -> PairHours:
    """Part D's check data: the estimate and the true half-spread of the quote before the first order of each pair."""
    index, estimate = cm1_stats.pair_estimates(orders.time, orders.side, orders.first_price)
    first_time = orders.time[index]
    bid = day_quotes.q_bid[index]
    ask = day_quotes.q_ask[index]
    state = quotes.quote_state(day_quotes.q_time[index], bid, ask, first_time)
    hour = _hour_of(first_time, day_start)
    left_out = np.zeros((cm1_stats.HOURS, len(LEFT_OUT_KEYS)), dtype=np.int64)
    estimate_parts: list[ValueCounts] = []
    true_parts: list[ValueCounts] = []
    for h in range(cm1_stats.HOURS):
        here = hour == h
        for code in range(1, cm1_stats.STATE_CODES):
            left_out[h, code - 1] = int(np.count_nonzero(here & (state == code)))
        kept = here & (state == 0)
        estimate_parts.append(cm1_stats.count_values(cm1_stats.thousandths(estimate[kept])))
        true_parts.append(
            cm1_stats.count_values(cm1_stats.thousandths(cm1_stats.half_spread_bps(bid[kept], ask[kept])))
        )
    return PairHours(
        estimate_counts=tuple(estimate_parts),
        true_counts=tuple(true_parts),
        left_out=left_out,
    )


def build_day(
    day_quotes: quotes.QuoteDay, rows: taker_orders.TradeRows, orders: taker_orders.Orders, is_coin: bool
) -> DayRecord:
    """Parts A, B and B2 of one futures symbol-day, and Part D's check data for a signal coin."""
    day_start = quotes.day_start_ms(day_quotes.day)
    part_a = cm1_stats.part_a_hours(
        day_quotes.sec_time,
        day_quotes.sec_bid,
        day_quotes.sec_bid_qty,
        day_quotes.sec_ask,
        day_quotes.sec_ask_qty,
        quotes.second_times(day_quotes.day),
    )
    part_b = cm1_stats.part_b_hours(
        orders.time,
        orders.side,
        orders.fills,
        orders.notional,
        orders.first_price,
        orders.vwap,
        day_quotes.q_time,
        day_quotes.q_bid,
        day_quotes.q_ask,
        day_start,
    )
    counts = {
        "quoteRows": day_quotes.rows,
        "quoteOutOfDayRows": day_quotes.out_of_day_rows,
        "quoteBadRows": day_quotes.bad_rows,
        "quoteLateRows": day_quotes.late_rows,
        "tradeRows": rows.rows,
        "tradeOutOfDayRows": rows.out_of_day_rows,
        "tradeBadRows": rows.bad_rows,
        "tradeUnorderedRows": rows.unordered_rows,
        "tradeIdGaps": rows.id_gaps,
        "cuts": orders.cuts,
        "broken": orders.broken,
    }
    pairs = _pair_hours(day_quotes, orders, day_start) if is_coin else None
    return DayRecord(part_a=part_a, part_b=part_b, pairs=pairs, counts=counts)


def build_spot(rows: taker_orders.TradeRows, orders: taker_orders.Orders, usable: bool) -> SpotRecord:
    """The spot walk by size group of one spot symbol-day, and the pair estimates when the coin's check passed.

    No quote exists for spot, so the quote arguments hold the marker of no quote and nothing of B2 is kept.
    """
    day_start = quotes.day_start_ms(rows.day)
    size = orders.time.shape[0]
    part_b = cm1_stats.part_b_hours(
        orders.time,
        orders.side,
        orders.fills,
        orders.notional,
        orders.first_price,
        orders.vwap,
        np.full(size, -1, dtype=np.int64),
        np.full(size, np.nan),
        np.full(size, np.nan),
        day_start,
    )
    estimates = None
    if usable:
        index, estimate = cm1_stats.pair_estimates(orders.time, orders.side, orders.first_price)
        hour = _hour_of(orders.time[index], day_start)
        estimates = tuple(
            cm1_stats.count_values(cm1_stats.thousandths(estimate[hour == h])) for h in range(cm1_stats.HOURS)
        )
    counts = {
        "tradeRows": rows.rows,
        "tradeOutOfDayRows": rows.out_of_day_rows,
        "tradeBadRows": rows.bad_rows,
        "tradeUnorderedRows": rows.unordered_rows,
        "tradeIdGaps": rows.id_gaps,
        "cuts": orders.cuts,
        "broken": orders.broken,
    }
    return SpotRecord(part_b=part_b, estimates=estimates, counts=counts)


def _result(status: str, key: str, error: str) -> dict[str, Any]:
    return {"status": status, "key": key, "error": error}


def _futures_task(task: dict[str, Any]) -> dict[str, Any]:
    """One futures symbol-day. A sealed stop or any other error is returned, never raised."""
    quote_file: quotes.SampleFile = task["quote"]
    trade_file: quotes.SampleFile = task["trade"]
    current = trade_file.key
    try:
        rows = taker_orders.read_trades(trade_file)
        if not rows.opened:
            return _result("sealed", current, "")
        orders = taker_orders.taker_orders(rows)
        current = quote_file.key
        day_quotes = quotes.read_quote_day(quote_file, orders.time)
        if not day_quotes.opened:
            return _result("sealed", current, "")
        record = build_day(day_quotes, rows, orders, bool(task["coin"]))
        _write_npz(Path(task["path"]), day_arrays(record))
    except quotes.SealedRowsError:
        return _result("sealed", current, "SealedRowsError")
    except Exception as exc:
        return _result("error", current, type(exc).__name__)
    return _result("ok", quote_file.key, "")


def _spot_task(task: dict[str, Any]) -> dict[str, Any]:
    """One spot symbol-day of a signal coin. A sealed stop or any other error is returned, never raised."""
    spot_file: quotes.SampleFile = task["file"]
    try:
        rows = taker_orders.read_trades(spot_file)
        if not rows.opened:
            return _result("sealed", spot_file.key, "")
        orders = taker_orders.taker_orders(rows)
        record = build_spot(rows, orders, bool(task["usable"]))
        _write_npz(Path(task["path"]), spot_arrays(record))
    except quotes.SealedRowsError:
        return _result("sealed", spot_file.key, "SealedRowsError")
    except Exception as exc:
        return _result("error", spot_file.key, type(exc).__name__)
    return _result("ok", spot_file.key, "")


# ---------------------------------------------------------------------------------------------------------------------
# Stage 1: setup, before any quote or trade file is opened
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Setup:
    """What stage 1 found, and the texts of the three files it writes."""

    days: tuple[str, ...]
    symbol_days: tuple[tuple[str, str], ...]  # (day, symbol), ascending
    quote_files: dict[tuple[str, str], quotes.SampleFile]
    trade_files: dict[tuple[str, str], quotes.SampleFile]
    spot_files: dict[tuple[str, str], quotes.SampleFile]  # (day, coin)
    coins: tuple[str, ...]
    texts: dict[str, str]


def _symbol_days(pull: quotes.SamplePull) -> dict[tuple[str, str], quotes.SampleFile]:
    return {(file.day, symbol): file for symbol, files in pull.files.items() for file in files}


def _check_symbol_days(
    quote_files: Mapping[tuple[str, str], quotes.SampleFile], trade_files: Mapping[tuple[str, str], quotes.SampleFile]
) -> None:
    if not quote_files:
        raise BadInput("the quote pull holds no file")
    for _day, symbol in sorted(quote_files):
        if not symbol.endswith("USDT"):
            raise BadInput(f"the quote symbol {symbol} does not end in USDT")
    only_quote = sorted(set(quote_files) - set(trade_files))
    if only_quote:
        day, symbol = only_quote[0]
        raise BadInput(f"{symbol} {day} has a quote file and no futures trade file")
    only_trade = sorted(set(trade_files) - set(quote_files))
    if only_trade:
        day, symbol = only_trade[0]
        raise BadInput(f"{symbol} {day} has a futures trade file and no quote file")


def _window_ms() -> tuple[int, int]:
    first = quotes.day_start_ms(cm1_stats.WINDOW_FIRST_DAY)
    return first, quotes.day_start_ms(cm1_stats.WINDOW_LAST_DAY) + cm1_stats.DAY_MS


def _rank_rows(
    daily: pulls.Pull, days: Sequence[str], quote_keys: set[tuple[str, str]]
) -> list[tuple[str, str, int | None, str, int]]:
    """(symbol, day, rank, bucket, quote file) for every symbol of the daily pull and every day in force."""
    ranks = costs.monthly_volume_ranks(pulls.daily_panel(daily))
    starts = np.array([quotes.day_start_ms(day) for day in days], dtype=np.int64)
    rows: list[tuple[str, str, int | None, str, int]] = []
    for symbol in sorted(daily.files):
        found = costs.rank_at(ranks, symbol, starts)
        for day, value in zip(days, found, strict=True):
            index = cm1_stats.bucket_of(float(value))
            rank = None if index is None else int(value)
            bucket = UNRANKED if index is None else cm1_stats.BUCKET_NAMES[index]
            rows.append((symbol, day, rank, bucket, int((day, symbol) in quote_keys)))
    rows.sort(key=lambda row: (row[1], row[0]))
    return rows


def _build_setup(args: argparse.Namespace) -> tuple[Setup, str]:
    """Stage 1: the setup and the commit. A refusal is a `BadInput` or an error of reading a pull (see `main`)."""
    if args.workers < 1:
        raise BadInput("--workers must be at least 1")
    out = Path(args.out)
    if out.exists():
        if not out.is_dir():
            raise BadInput("--out is not a folder")
        if not args.resume and any(out.iterdir()):
            raise BadInput("--out is not empty and --resume was not given")
    try:
        commit = runner.read_commit(REVISION_FILE)
    except runner.RunnerError as exc:
        raise BadInput(str(exc)) from exc

    root = Path(args.pulls)
    quote_pull = quotes.open_sample_pull(root / QUOTE_PULL, QUOTE_PULL)
    futures_pull = quotes.open_sample_pull(root / FUTURES_PULL, FUTURES_PULL)
    spot_pull = quotes.open_sample_pull(root / SPOT_PULL, SPOT_PULL)
    daily_pull = pulls.open_pull(root / DAILY_PULL)
    hourly_pull = pulls.open_pull(root / HOURLY_PULL)
    if daily_pull.dataset != DAILY_PULL or hourly_pull.dataset != HOURLY_PULL:
        raise BadInput("the daily and hourly pull folders do not hold um-1d and um-1h")
    days = quote_pull.days
    if futures_pull.days != days or spot_pull.days != days:
        raise BadInput("the three sample pulls do not hold the same days")
    dropped = next((d for d in range(quotes.MAX_DROPPED + 1) if quotes.sample_days(d) == days), None)
    if dropped is None:
        raise BadInput("the sample days are not those of any plan")

    quote_files = _symbol_days(quote_pull)
    trade_files = _symbol_days(futures_pull)
    _check_symbol_days(quote_files, trade_files)
    symbol_days = tuple(sorted(quote_files))

    first_ms, end_ms = _window_ms()
    hour_bars = pulls.load_bars(hourly_pull, STATE_SYMBOL)
    threshold, ranges, flags = cm1_stats.stressed_hours(
        hour_bars["openTime"].to_numpy(),
        hour_bars["open"].to_numpy(),
        hour_bars["high"].to_numpy(),
        hour_bars["low"].to_numpy(),
        first_ms,
        end_ms,
    )
    day_bars = pulls.load_bars(daily_pull, STATE_SYMBOL)
    widest = cm1_stats.widest_days(
        day_bars["openTime"].to_numpy(),
        day_bars["open"].to_numpy(),
        day_bars["high"].to_numpy(),
        day_bars["low"].to_numpy(),
        first_ms,
        end_ms,
        cm1_stats.STRESSED_DAY_COUNT,
    )
    widest_text = [_day_text(ms) for ms, _ in widest]
    if widest_text != list(quotes.STRESSED_DAYS):
        raise BadInput(f"the five widest days of {STATE_SYMBOL} are {widest_text}, not {list(quotes.STRESSED_DAYS)}")

    rank_rows = _rank_rows(daily_pull, days, set(quote_files))
    ranked_keys = {(day, symbol) for symbol, day, rank, _bucket, _quote in rank_rows if rank is not None}
    coverage: dict[str, dict[str, dict[str, int]]] = {
        day: {name: {"ranked": 0, "withQuoteFile": 0} for name in cm1_stats.BUCKET_NAMES} for day in days
    }
    for _symbol, day, rank, bucket, has_quote in rank_rows:
        if rank is not None:
            coverage[day][bucket]["ranked"] += 1
            coverage[day][bucket]["withQuoteFile"] += has_quote

    coins = tuple(sorted(costs.COIN_SLIPPAGE_BPS))
    if set(spot_pull.files) != set(coins):
        raise BadInput(f"the spot pull holds {sorted(spot_pull.files)}, not the ten signal coins {list(coins)}")
    spot_files = _symbol_days(spot_pull)
    for coin in coins:
        if tuple(file.day for file in spot_pull.files[coin]) != days:
            raise BadInput(f"the spot pull does not hold {coin} on every day in force")

    stressed_by_day = {}
    for day in days:
        start = (quotes.day_start_ms(day) - first_ms) // cm1_stats.HOUR_MS
        stressed_by_day[day] = int(flags[start : start + cm1_stats.HOURS].sum())
    # The sha256 of each pull's manifest, so that a resume against a changed pull no longer matches setup.json.
    manifests = {
        pull_id: quotes.file_sha256(root / pull_id / "manifest.jsonl")
        for pull_id in (QUOTE_PULL, FUTURES_PULL, SPOT_PULL, DAILY_PULL, HOURLY_PULL)
    }
    document = {
        "schema": SCHEMA,
        "commit": commit,
        "manifests": manifests,
        "days": list(days),
        "calendarDays": [day for day in days if day in quotes.CALENDAR_DAYS],
        "droppedStressed": dropped,
        "stressThreshold": threshold,
        "stressedHours": int(flags.sum()),
        "stressedHoursByDay": stressed_by_day,
        "widestDays": [{"day": _day_text(ms), "range": value} for ms, value in widest],
        "symbolDays": len(symbol_days),
        "coverage": coverage,
        "quoteSymbolDaysWithoutRank": len(set(quote_files) - ranked_keys),
        "signalCoins": list(coins),
    }
    hours_lines = ["openMs,range,stressed"]
    for index, (value, flag) in enumerate(zip(ranges, flags, strict=True)):
        hours_lines.append(f"{first_ms + index * cm1_stats.HOUR_MS},{float(value)!r},{int(flag)}")
    rank_lines = ["symbol,day,rank,bucket,quoteFile"]
    for symbol, day, rank, bucket, has_quote in rank_rows:
        rank_lines.append(f"{symbol},{day},{'' if rank is None else rank},{bucket},{has_quote}")
    texts = {
        "setup.json": _json_text(document),
        "hours.csv": "\n".join(hours_lines) + "\n",
        "ranks.csv": "\n".join(rank_lines) + "\n",
    }
    setup = Setup(
        days=days,
        symbol_days=symbol_days,
        quote_files=quote_files,
        trade_files=trade_files,
        spot_files=spot_files,
        coins=coins,
        texts=texts,
    )
    return setup, commit


def _write_setup(setup: Setup, out: Path) -> None:
    """Write the three files of stage 1. A `setup.json` of an earlier run must be the same, byte for byte."""
    stored = out / "setup.json"
    if stored.exists() and stored.read_text(encoding="utf-8") != setup.texts["setup.json"]:
        raise BadInput("setup.json of the earlier run differs from this run's, so the run cannot be resumed")
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, text in setup.texts.items():
        _write_text(out / name, text)


# ---------------------------------------------------------------------------------------------------------------------
# Running the tasks of a stage
# ---------------------------------------------------------------------------------------------------------------------


def _progress(stage: str, done: int, total: int, started: float) -> None:
    print(f"stage {stage}: {done} of {total} files, {time.monotonic() - started:.0f} s", file=sys.stderr)


def _run_stage(
    stage: str,
    function: Callable[[dict[str, Any]], dict[str, Any]],
    tasks: Sequence[dict[str, Any]],
    workers: int,
    started: float,
) -> list[dict[str, Any]]:
    """Run the tasks whose output does not exist yet. Returns the failures: after the first one no task starts.

    A task that failed is not counted as done. A worker process that dies is a failure of its own.
    """
    total = len(tasks)
    todo = [task for task in tasks if not Path(task["path"]).exists()]
    done = total - len(todo)
    failures: list[dict[str, Any]] = []
    if workers == 1:
        for task in todo:
            result = function(task)
            if result["status"] != "ok":
                failures.append(result)
                break
            done += 1
            if done % _PROGRESS_EVERY == 0:
                _progress(stage, done, total, started)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            queue = iter(todo)
            running: set[Future[dict[str, Any]]] = set()
            stopped = False
            while True:
                while not stopped and len(running) < workers:
                    task = next(queue, None)
                    if task is None:
                        break
                    running.add(pool.submit(function, task))
                if not running:
                    break
                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = _result("error", "a worker process", type(exc).__name__)
                    if result["status"] != "ok":
                        failures.append(result)
                        stopped = True
                        continue
                    done += 1
                    if done % _PROGRESS_EVERY == 0:
                        _progress(stage, done, total, started)
    _progress(stage, done, total, started)
    return failures


def _stop(failures: Sequence[dict[str, Any]]) -> int:
    """Report the first failure, sealed stops before other errors, and return the exit code."""
    ordered = sorted(failures, key=lambda item: (item["status"] != "sealed", item["key"]))
    first = ordered[0]
    if first["status"] == "sealed":
        print(f"sealed stop: {first['key']}", file=sys.stderr)
        return EXIT_SEALED
    print(f"error: {first['key']}: {first['error']}", file=sys.stderr)
    return EXIT_UNREADABLE


# ---------------------------------------------------------------------------------------------------------------------
# Stage 3: Part D's check, before any spot file is opened
# ---------------------------------------------------------------------------------------------------------------------


def _stage_check(out: Path, setup: Setup, started: float) -> dict[str, dict[str, Any]]:
    check: dict[str, dict[str, Any]] = {}
    for coin in setup.coins:
        estimates: list[ValueCounts] = []
        truths: list[ValueCounts] = []
        left_out = np.zeros(len(LEFT_OUT_KEYS), dtype=np.int64)
        for day, symbol in setup.symbol_days:
            if symbol != coin:
                continue
            pairs = load_day(out / "days" / day / f"{symbol}.npz").pairs
            if pairs is None:
                raise ValueError(f"{symbol} {day} holds no pair data")
            estimates.extend(pairs.estimate_counts)
            truths.extend(pairs.true_counts)
            left_out += pairs.left_out.sum(axis=0)
        result = cm1_stats.check_coin(cm1_stats.merge_counts(estimates), cm1_stats.merge_counts(truths))
        check[coin] = {
            "pairs": result.pairs,
            "leftOut": {key: int(left_out[i]) for i, key in enumerate(LEFT_OUT_KEYS)},
            "estimateMedian": result.estimate_median,
            "trueMedian": result.true_median,
            "tolerance": result.tolerance,
            "usable": bool(result.usable),
        }
    _write_text(out / "check.json", _json_text(check))
    print(f"stage check: done, {time.monotonic() - started:.0f} s", file=sys.stderr)
    return check


# ---------------------------------------------------------------------------------------------------------------------
# Stage 5: accumulating the stored files
# ---------------------------------------------------------------------------------------------------------------------


class _Pool:
    """Value counts merged from many parts, compacted now and then so that memory stays small."""

    def __init__(self) -> None:
        self.parts: list[ValueCounts] = []

    def add(self, counts: ValueCounts) -> None:
        if counts[0].shape[0] == 0:
            return
        self.parts.append(counts)
        if len(self.parts) >= _COMPACT_AT:
            self.parts = [cm1_stats.merge_counts(self.parts)]

    def merged(self) -> ValueCounts:
        return cm1_stats.merge_counts(self.parts)


@dataclass
class _GroupView:
    """One size group of one symbol-day inside one hour set."""

    orders: int
    walked: int
    state: np.ndarray
    notional: ValueCounts
    walk: ValueCounts
    cost: ValueCounts
    sums: list[float]
    no_order: int
    no_second: int


@dataclass
class _View:
    """One futures symbol-day inside one hour set, merged over the hours of the set."""

    state: np.ndarray
    room: np.ndarray
    spread: ValueCounts
    other: int
    groups: list[_GroupView]


def _view(record: DayRecord, mask: np.ndarray) -> _View | None:
    """The record over the hours of a set, or `None` when none of the day's hours lies in the set."""
    hours = np.flatnonzero(mask)
    if hours.shape[0] == 0:
        return None
    part_a, part_b = record.part_a, record.part_b
    listed = hours.tolist()
    groups: list[_GroupView] = []
    for g in range(cm1_stats.GROUPS):
        sums: list[float] = []
        no_order = no_second = 0
        for h in listed:
            walk = float(part_b.walk_median[h, g])
            spread = float(part_a.spread_median[h])
            if math.isnan(walk):
                no_order += 1
            elif math.isnan(spread):
                no_second += 1
            else:
                sums.append(spread + walk)
        groups.append(
            _GroupView(
                orders=int(part_b.orders[hours, g].sum()),
                walked=int(part_b.walked[hours, g].sum()),
                state=part_b.quote_state_counts[hours, g, :].sum(axis=0),
                notional=cm1_stats.merge_counts(part_b.notional_counts[h][g] for h in listed),
                walk=cm1_stats.merge_counts(part_b.walk_counts[h][g] for h in listed),
                cost=cm1_stats.merge_counts(part_b.cost_counts[h][g] for h in listed),
                sums=sums,
                no_order=no_order,
                no_second=no_second,
            )
        )
    return _View(
        state=part_a.state_counts[hours].sum(axis=0),
        room=part_a.room_counts[hours].sum(axis=0),
        spread=cm1_stats.merge_counts(part_a.spread_counts[h] for h in listed),
        other=int(part_b.other_orders[hours].sum()),
        groups=groups,
    )


class _GroupAcc:
    """One size group of one row group and hour set."""

    def __init__(self) -> None:
        self.orders = 0
        self.walked = 0
        self.state = np.zeros(cm1_stats.STATE_CODES, dtype=np.int64)
        self.notional = _Pool()
        self.walk = _Pool()
        self.cost = _Pool()
        self.sym_cost: dict[str, _Pool] = {}
        self.sums: list[float] = []
        self.no_order = 0
        self.no_second = 0


class _CellAcc:
    """One row group and hour set. A counts-only cell keeps symbols, symbol-days, seconds and orders."""

    def __init__(self, counts_only: bool) -> None:
        self.counts_only = counts_only
        self.symbols: set[str] = set()
        self.symbol_days = 0
        self.state = np.zeros(cm1_stats.STATE_CODES, dtype=np.int64)
        self.room = np.zeros(len(cm1_stats.SIZES_USD), dtype=np.int64)
        self.spread = _Pool()
        self.sym_spread: dict[str, _Pool] = {}
        self.other = 0
        self.groups = [_GroupAcc() for _ in range(cm1_stats.GROUPS)]

    def add(self, symbol: str, view: _View) -> None:
        self.symbols.add(symbol)
        self.symbol_days += 1
        self.state += view.state
        self.other += view.other
        for acc, group in zip(self.groups, view.groups, strict=True):
            acc.orders += group.orders
            acc.state += group.state
            if self.counts_only:
                continue
            acc.walked += group.walked
            acc.notional.add(group.notional)
            acc.walk.add(group.walk)
            acc.cost.add(group.cost)
            if group.cost[0].shape[0]:
                acc.sym_cost.setdefault(symbol, _Pool()).add(group.cost)
            acc.sums.extend(group.sums)
            acc.no_order += group.no_order
            acc.no_second += group.no_second
        if self.counts_only:
            return
        self.room += view.room
        self.spread.add(view.spread)
        if view.spread[0].shape[0]:
            self.sym_spread.setdefault(symbol, _Pool()).add(view.spread)


class _SpotAcc:
    """Part D of one signal coin and hour set."""

    def __init__(self) -> None:
        self.pairs = 0
        self.estimate = _Pool()
        self.orders = [0] * cm1_stats.GROUPS
        self.walked = [0] * cm1_stats.GROUPS
        self.notional = [_Pool() for _ in range(cm1_stats.GROUPS)]
        self.walk = [_Pool() for _ in range(cm1_stats.GROUPS)]


def _read_hour_flags(path: Path) -> np.ndarray:
    lines = path.read_text(encoding="utf-8").splitlines()[1:]
    flags = np.array([line.rsplit(",", 1)[1] == "1" for line in lines], dtype=np.bool_)
    if flags.shape[0] != cm1_stats.WINDOW_HOURS:
        raise ValueError(f"hours.csv holds {flags.shape[0]} hours, not {cm1_stats.WINDOW_HOURS}")
    return flags


def _read_buckets(path: Path) -> dict[tuple[str, str], str]:
    buckets: dict[tuple[str, str], str] = {}
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        symbol, day, _rank, bucket, _quote = line.split(",")
        buckets[(day, symbol)] = bucket
    return buckets


def _day_masks(flags: np.ndarray, days: Sequence[str]) -> tuple[dict[str, dict[str, np.ndarray]], int]:
    """The hours of each hour set on each day, and the calm hours of the stressed days that enter no set."""
    first_ms, _end = _window_ms()
    masks: dict[str, dict[str, np.ndarray]] = {}
    calm_of_stressed_days = 0
    for day in days:
        start = (quotes.day_start_ms(day) - first_ms) // cm1_stats.HOUR_MS
        stressed = flags[start : start + cm1_stats.HOURS]
        none = np.zeros(cm1_stats.HOURS, dtype=np.bool_)
        if day in quotes.CALENDAR_DAYS:
            masks[day] = {"calm": ~stressed, "stressed": stressed, "stressedCalendar": stressed}
        else:
            masks[day] = {"calm": none, "stressed": stressed, "stressedCalendar": none}
            calm_of_stressed_days += int((~stressed).sum())
    return masks, calm_of_stressed_days


def _levels(parts: Sequence[ValueCounts]) -> dict[str, float]:
    quantiles = cm1_stats.pooled_quantiles(parts)
    return {f"p{level}": quantiles[level] for level in cm1_stats.LEVELS}


def _counts_doc(counts: ValueCounts) -> dict[str, list[int]]:
    return {"values": counts[0].tolist(), "counts": counts[1].tolist()}


def _states(state: np.ndarray) -> dict[str, int]:
    return {key: int(state[i]) for i, key in enumerate(STATE_KEYS)}


def _median_of(pools: Mapping[str, _Pool]) -> float:
    medians = np.array(
        [cm1_stats.quantile_of_counts(*pool.merged(), 50) for _symbol, pool in sorted(pools.items())],
        dtype=np.float64,
    )
    return cm1_stats.median_of_medians(medians)


def _csv_number(value: float) -> str:
    return "" if math.isnan(float(value)) else f"{float(value):.3f}"


def _row_keys(coins: Sequence[str]) -> tuple[str, ...]:
    return (
        *(f"rank:{name}" for name in cm1_stats.BUCKET_NAMES),
        *(f"coin:{coin}" for coin in coins),
        UNRANKED,
    )


def _cell_tables(cell: _CellAcc) -> tuple[dict[str, Any], ...]:
    """The Part A, Part B, B2 and hourly tables of one row group and hour set, and the counts behind them."""
    seconds = _states(cell.state)
    if cell.counts_only:
        part_a = {"symbols": len(cell.symbols), "symbolDays": cell.symbol_days, "seconds": seconds}
        part_b = {
            "orders": sum(group.orders for group in cell.groups) + cell.other,
            "otherOrders": cell.other,
        }
        b2 = {"orders": _states(sum(group.state for group in cell.groups))}
        return part_a, part_b, b2, {}, {}
    spread = cell.spread.merged()
    part_a = {
        "symbols": len(cell.symbols),
        "symbolDays": cell.symbol_days,
        "seconds": seconds,
        "halfSpread": _levels([spread]),
        "medianOfMedians": _median_of(cell.sym_spread),
        "room": {key: _share(int(cell.room[j]), int(cell.state[0])) for j, key in enumerate(GROUP_KEYS)},
    }
    counts: dict[str, Any] = {"partA": {"halfSpread": _counts_doc(spread)}, "partB": {}, "b2": {}}
    part_b: dict[str, Any] = {"otherOrders": cell.other}
    b2: dict[str, Any] = {}
    hourly: dict[str, Any] = {}
    for key, group in zip(GROUP_KEYS, cell.groups, strict=True):
        notional = group.notional.merged()
        walk = group.walk.merged()
        cost = group.cost.merged()
        part_b[key] = {
            "orders": group.orders,
            "medianNotionalUsd": cm1_stats.median_notional_usd(*notional),
            "shareWalked": _share(group.walked, group.orders),
            "walk": _levels([walk]),
        }
        symbols = len(group.sym_cost)
        b2[key] = {
            "orders": _states(group.state),
            "cost": _levels([cost]),
            "symbols": symbols,
            "medianOfMedians": _median_of(group.sym_cost),
            "tooFew": bool(cm1_stats.too_few(symbols, int(group.state[0]))),
        }
        sums = np.array(group.sums, dtype=np.float64)
        left_out = group.no_order + group.no_second
        hourly[key] = {
            "entered": int(sums.shape[0]),
            "noOrder": group.no_order,
            "noSecondInForce": group.no_second,
            "shareLeftOut": _share(left_out, int(sums.shape[0]) + left_out),
            "sum": {f"p{level}": cm1_stats.quantile_linear(sums, level) for level in cm1_stats.LEVELS},
        }
        counts["partB"][key] = {"notionalCents": _counts_doc(notional), "walk": _counts_doc(walk)}
        counts["b2"][key] = {"cost": _counts_doc(cost)}
    return part_a, part_b, b2, hourly, counts


def _spot_tables(acc: _SpotAcc, usable: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """Part D of one signal coin and hour set, and the counts behind it."""
    spot_walk: dict[str, Any] = {}
    counts: dict[str, Any] = {"spotWalk": {}}
    for j, key in enumerate(GROUP_KEYS):
        notional = acc.notional[j].merged()
        walk = acc.walk[j].merged()
        spot_walk[key] = {
            "orders": acc.orders[j],
            "medianNotionalUsd": cm1_stats.median_notional_usd(*notional),
            "shareWalked": _share(acc.walked[j], acc.orders[j]),
            "walk": _levels([walk]),
        }
        counts["spotWalk"][key] = {"notionalCents": _counts_doc(notional), "walk": _counts_doc(walk)}
    estimate = acc.estimate.merged()
    table = {
        "pairs": acc.pairs if usable else None,
        "usable": usable,
        "estimate": _levels([estimate]) if usable else None,
        "spotWalk": spot_walk,
    }
    if usable:
        counts["estimate"] = _counts_doc(estimate)
    return table, counts


def _count_leaves(
    tables: dict[str, Any],
    cells: dict[tuple[str, str], _CellAcc],
    spot_cells: dict[tuple[str, str], _SpotAcc],
    check: Mapping[str, Mapping[str, Any]],
    coins: Sequence[str],
    rows: Sequence[str],
) -> Iterator[tuple[str, str, str, dict[str, Any]]]:
    """Fill the tables cell by cell and yield each counts leaf as (section, name, set, leaf), in sorted key order.

    A cell is taken out of its dict before its tables are built, so that its pools are freed once its leaf is written.
    The unranked row keeps no counts and yields no leaf.
    """
    for coin in sorted(coins):
        tables["partD"][coin] = {}
        for name in sorted(SET_NAMES):
            table, leaf = _spot_tables(spot_cells.pop((coin, name)), bool(check[coin]["usable"]))
            tables["partD"][coin][name] = table
            yield "partD", coin, name, leaf
            del leaf
    for row in sorted(rows):
        for section in ("partA", "partB", "b2"):
            tables[section][row] = {}
        if row != UNRANKED:
            tables["hourly"][row] = {}
        for name in sorted(SET_NAMES):
            part_a, part_b, b2, hourly, leaf = _cell_tables(cells.pop((row, name)))
            tables["partA"][row][name] = part_a
            tables["partB"][row][name] = part_b
            tables["b2"][row][name] = b2
            if row != UNRANKED:
                tables["hourly"][row][name] = hourly
                yield "rows", row, name, leaf
            del leaf


def _write_counts(path: Path, leaves: Iterable[tuple[str, str, str, dict[str, Any]]]) -> None:
    """Write counts.json one leaf at a time under a temporary name and rename it when complete.

    The layout is `{"partD": {coin: {set: leaf}}, "rows": {row: {set: leaf}}, "schema": ...}`. The keys are sorted at
    every level and each leaf is one line, so the file parses with `json.loads` and its text does not depend on the
    order of work. The leaves must arrive in sorted order of (section, name, set).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    section: str | None = None
    name: str | None = None
    last: tuple[str, str, str] | None = None
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("{")
        for next_section, next_name, set_name, leaf in leaves:
            key = (next_section, next_name, set_name)
            if last is not None and key <= last:
                raise ValueError("the counts leaves are not in sorted order")
            last = key
            if (next_section, next_name) == (section, name):
                handle.write(",")
            else:
                if name is not None:
                    handle.write("\n}")
                if next_section != section:
                    if section is not None:
                        handle.write("\n},")
                    handle.write("\n" + json.dumps(next_section) + ":{")
                else:
                    handle.write(",")
                handle.write("\n" + json.dumps(next_name) + ":{")
            handle.write("\n" + json.dumps(set_name) + ":")
            handle.write(json.dumps(leaf, sort_keys=True, separators=(",", ":")))
            section, name = next_section, next_name
            del leaf
        if name is not None:
            handle.write("\n}\n},")
        handle.write("\n" + json.dumps("schema") + ":" + json.dumps(SCHEMA) + "\n}\n")
    os.replace(temporary, path)


def _stage_tables(out: Path, setup: Setup, check: Mapping[str, Mapping[str, Any]], started: float) -> None:
    """Stage 5: the tables and the statement, built from the stored files only."""
    flags = _read_hour_flags(out / "hours.csv")
    buckets = _read_buckets(out / "ranks.csv")
    masks, calm_of_stressed_days = _day_masks(flags, setup.days)
    coin_set = frozenset(setup.coins)
    rows = _row_keys(setup.coins)
    cells = {(row, name): _CellAcc(counts_only=row == UNRANKED) for row in rows for name in SET_NAMES}
    row_counts = {row: dict.fromkeys((*COUNT_NAMES, OTHER_ORDERS), 0) for row in rows}
    hourly_lines = ["symbol,day,hour,bucket,set,group,spreadMedian,walkMedian,orders,secondsInForce"]

    for day, symbol in setup.symbol_days:
        record = load_day(out / "days" / day / f"{symbol}.npz")
        bucket = buckets.get((day, symbol), UNRANKED)
        members = [UNRANKED if bucket == UNRANKED else f"rank:{bucket}"]
        if symbol in coin_set:
            members.append(f"coin:{symbol}")
        for row in members:
            for name in COUNT_NAMES:
                row_counts[row][name] += record.counts[name]
            row_counts[row][OTHER_ORDERS] += int(record.part_b.other_orders.sum())
        for name in SET_NAMES:
            view = _view(record, masks[day][name])
            if view is None:
                continue
            for row in members:
                cells[(row, name)].add(symbol, view)
            for hour in np.flatnonzero(masks[day][name]).tolist():
                seconds = int(record.part_a.state_counts[hour, 0])
                spread = record.part_a.spread_median[hour]
                for g, group_key in enumerate(GROUP_KEYS):
                    hourly_lines.append(
                        f"{symbol},{day},{hour},{bucket},{name},{group_key},{_csv_number(spread)},"
                        f"{_csv_number(record.part_b.walk_median[hour, g])},"
                        f"{int(record.part_b.orders[hour, g])},{seconds}"
                    )

    spot_cells = {(coin, name): _SpotAcc() for coin in setup.coins for name in SET_NAMES}
    for day in setup.days:
        for coin in setup.coins:
            record = load_spot(out / "spot" / day / f"{coin}.npz")
            for name in SET_NAMES:
                hours = np.flatnonzero(masks[day][name])
                if hours.shape[0] == 0:
                    continue
                acc = spot_cells[(coin, name)]
                listed = hours.tolist()
                for j in range(cm1_stats.GROUPS):
                    acc.orders[j] += int(record.part_b.orders[hours, j].sum())
                    acc.walked[j] += int(record.part_b.walked[hours, j].sum())
                    acc.notional[j].add(cm1_stats.merge_counts(record.part_b.notional_counts[h][j] for h in listed))
                    acc.walk[j].add(cm1_stats.merge_counts(record.part_b.walk_counts[h][j] for h in listed))
                if record.estimates is not None:
                    merged = cm1_stats.merge_counts(record.estimates[h] for h in listed)
                    acc.estimate.add(merged)
                    acc.pairs += int(merged[1].sum())

    tables: dict[str, Any] = {
        "schema": SCHEMA,
        "sets": {
            **{name: sum(int(masks[day][name].sum()) for day in setup.days) for name in SET_NAMES},
            "calmHoursOfStressedDays": calm_of_stressed_days,
        },
        "partA": {},
        "partB": {},
        "partBCounts": {row: row_counts[row] for row in rows},
        "b2": {},
        "hourly": {},
        "partD": {},
        "partDCheck": check,
    }
    # Each cell is turned into its tables and its counts leaf one at a time. The leaf goes to counts.json at once and
    # the cell is dropped, so that no more than one leaf exists as Python lists at any time.
    _write_counts(out / "counts.json", _count_leaves(tables, cells, spot_cells, check, setup.coins, rows))
    _write_text(out / "tables.json", _json_text(tables))
    _write_text(out / "hourly.csv", "\n".join(hourly_lines) + "\n")
    _write_text(out / "tables.md", _tables_md(tables, setup.coins))
    _write_text(out / "statement.md", _statement_text(tables, setup.coins))
    print(f"stage tables: done, {time.monotonic() - started:.0f} s", file=sys.stderr)


# ---------------------------------------------------------------------------------------------------------------------
# The Markdown files
# ---------------------------------------------------------------------------------------------------------------------


def _fmt(value: object) -> str:
    """A table cell: whole numbers as they are, other numbers with three decimals, a missing value as n/a."""
    if value is None:
        return "n/a"
    if isinstance(value, (bool, np.bool_)):
        return "yes" if value else "no"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    number = float(value)  # type: ignore[arg-type]
    return f"{number:.3f}" if math.isfinite(number) else "n/a"


def _get(*path: str) -> Callable[[Any], str]:
    def getter(cell: Any) -> str:
        value = cell
        for key in path:
            value = value[key]
        return _fmt(value)

    return getter


def _cost_get(group: str, level: str) -> Callable[[Any], str]:
    def getter(cell: Any) -> str:
        entry = cell[group]
        return TOO_FEW_TEXT if entry["tooFew"] else _fmt(entry["cost"][level])

    return getter


def _estimate_get(level: str) -> Callable[[Any], str]:
    def getter(cell: Any) -> str:
        return NOT_USABLE_TEXT if cell["estimate"] is None else _fmt(cell["estimate"][level])

    return getter


def _pairs_get() -> Callable[[Any], str]:
    def getter(cell: Any) -> str:
        return NOT_USABLE_TEXT if cell["pairs"] is None else _fmt(cell["pairs"])

    return getter


def _row(label: str, per_set: Mapping[str, Any], getter: Callable[[Any], str]) -> list[str]:
    return [label, *(getter(per_set[name]) for name in SET_NAMES)]


def _table(
    lines: list[str], title: str, header: Sequence[str], rows: Sequence[Sequence[str]], notes: Sequence[str]
) -> None:
    lines.extend([f"### {title}", "", SANDBOX_LINE, ""])
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join([":---", *(["---:"] * (len(header) - 1))]) + " |")
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    lines.append("")
    for note in notes:
        lines.extend([note, ""])


def _row_label(row: str) -> str:
    if row.startswith("rank:"):
        return f"Ranks {row[len('rank:') :]}"
    if row.startswith("coin:"):
        return f"Coin {row[len('coin:') :]}"
    return "Unranked"


def _tables_md(tables: Mapping[str, Any], coins: Sequence[str]) -> str:
    set_header = ["Measure", *SET_NAMES]
    lines: list[str] = []
    for row in _row_keys(coins):
        label = _row_label(row)
        part_a = tables["partA"][row]
        part_b = tables["partB"][row]
        b2 = tables["b2"][row]
        rows_a = [
            _row("Symbols", part_a, _get("symbols")),
            _row("Symbol-days", part_a, _get("symbolDays")),
        ]
        rows_a += [
            _row(f"Seconds {text}", part_a, _get("seconds", key))
            for text, key in zip(STATE_TEXTS, STATE_KEYS, strict=True)
        ]
        if row != UNRANKED:
            rows_a += [_row(f"Half-spread {key} (bp)", part_a, _get("halfSpread", key)) for key in LEVEL_KEYS]
            rows_a.append(_row("Median of symbol medians (bp)", part_a, _get("medianOfMedians")))
            rows_a += [
                _row(f"Room share at {name} USD", part_a, _get("room", key))
                for name, key in zip(cm1_stats.GROUP_NAMES, GROUP_KEYS, strict=True)
            ]
        _table(lines, f"Part A, {label}", set_header, rows_a, [NOTE_PART_A, NOTE_STRESSED])

        rows_b = []
        if row == UNRANKED:
            rows_b.append(_row("Orders", part_b, _get("orders")))
            rows_b.append(_row("Orders in no group", part_b, _get("otherOrders")))
        else:
            for name, key in zip(cm1_stats.GROUP_NAMES, GROUP_KEYS, strict=True):
                rows_b.append(_row(f"{name} USD: orders", part_b, _get(key, "orders")))
                rows_b.append(_row(f"{name} USD: median notional (USD)", part_b, _get(key, "medianNotionalUsd")))
                rows_b.append(_row(f"{name} USD: share with two or more fills", part_b, _get(key, "shareWalked")))
                rows_b += [_row(f"{name} USD: walk {lv} (bp)", part_b, _get(key, "walk", lv)) for lv in LEVEL_KEYS]
            rows_b.append(_row("Orders in no group", part_b, _get("otherOrders")))
        _table(lines, f"Part B, {label}", set_header, rows_b, [NOTE_BIAS, NOTE_STRESSED])
        count_rows = [[name, _fmt(tables["partBCounts"][row][name])] for name in (*COUNT_NAMES, OTHER_ORDERS)]
        _table(lines, f"Part B counts, {label}", ["Count over all hours", "Value"], count_rows, [NOTE_BIAS])

        rows_c = []
        if row == UNRANKED:
            rows_c += [
                _row(f"Orders {text}", b2, _get("orders", key))
                for text, key in zip(STATE_TEXTS, STATE_KEYS, strict=True)
            ]
        else:
            for name, key in zip(cm1_stats.GROUP_NAMES, GROUP_KEYS, strict=True):
                rows_c += [
                    _row(f"{name} USD: orders {text}", b2, _get(key, "orders", state))
                    for text, state in zip(STATE_TEXTS, STATE_KEYS, strict=True)
                ]
                rows_c += [_row(f"{name} USD: effective cost {lv} (bp)", b2, _cost_get(key, lv)) for lv in LEVEL_KEYS]
                rows_c.append(_row(f"{name} USD: symbols with an order in force", b2, _get(key, "symbols")))
                rows_c.append(_row(f"{name} USD: median of symbol medians (bp)", b2, _get(key, "medianOfMedians")))
                rows_c.append(_row(f"{name} USD: too few", b2, _get(key, "tooFew")))
        _table(lines, f"Part B2, {label}", set_header, rows_c, [NOTE_BIAS, NOTE_STRESSED])

        if row != UNRANKED:
            hourly = tables["hourly"][row]
            rows_h = []
            for name, key in zip(cm1_stats.GROUP_NAMES, GROUP_KEYS, strict=True):
                rows_h.append(_row(f"{name} USD: symbol-hours entered", hourly, _get(key, "entered")))
                rows_h.append(_row(f"{name} USD: left out, no order of the group", hourly, _get(key, "noOrder")))
                rows_h.append(_row(f"{name} USD: left out, no second in force", hourly, _get(key, "noSecondInForce")))
                rows_h.append(_row(f"{name} USD: share left out", hourly, _get(key, "shareLeftOut")))
                rows_h += [_row(f"{name} USD: sum {lv} (bp)", hourly, _get(key, "sum", lv)) for lv in LEVEL_KEYS]
            _table(lines, f"Hourly view, {label}", set_header, rows_h, [NOTE_HOURLY, NOTE_STRESSED])

    for coin in coins:
        part_d = tables["partD"][coin]
        rows_d = [_row("Pairs", part_d, _pairs_get())]
        rows_d += [_row(f"Estimate {lv} (bp)", part_d, _estimate_get(lv)) for lv in LEVEL_KEYS]
        for name, key in zip(cm1_stats.GROUP_NAMES, GROUP_KEYS, strict=True):
            rows_d.append(_row(f"{name} USD spot: orders", part_d, _get("spotWalk", key, "orders")))
            rows_d.append(
                _row(f"{name} USD spot: median notional (USD)", part_d, _get("spotWalk", key, "medianNotionalUsd"))
            )
            rows_d.append(
                _row(f"{name} USD spot: share with two or more fills", part_d, _get("spotWalk", key, "shareWalked"))
            )
            rows_d += [
                _row(f"{name} USD spot: walk {lv} (bp)", part_d, _get("spotWalk", key, "walk", lv)) for lv in LEVEL_KEYS
            ]
        _table(lines, f"Part D, {coin}", set_header, rows_d, [NOTE_PART_D, NOTE_STRESSED])

    check_header = [
        "Coin",
        "Pairs",
        "Left out, no quote",
        "Left out, bid at or above ask",
        "Left out, stale",
        "Estimate median (bp)",
        "True median (bp)",
        "Tolerance (bp)",
        "Usable",
    ]
    check_rows = []
    for coin in coins:
        entry = tables["partDCheck"][coin]
        check_rows.append(
            [
                coin,
                _fmt(entry["pairs"]),
                *(_fmt(entry["leftOut"][key]) for key in LEFT_OUT_KEYS),
                _fmt(entry["estimateMedian"]),
                _fmt(entry["trueMedian"]),
                _fmt(entry["tolerance"]),
                _fmt(entry["usable"]),
            ]
        )
    _table(lines, "Part D, the check before any spot file", check_header, check_rows, [NOTE_PART_D])
    return "\n".join(lines).rstrip("\n") + "\n"


def _statement_line(tables: Mapping[str, Any], row: str, set_name: str, charged: str) -> str:
    group = GROUP_KEYS[STATEMENT_GROUP]
    b2 = tables["b2"][row][set_name][group]
    hourly = tables["hourly"][row][set_name][group]["sum"]
    if b2["tooFew"]:
        median = p90 = TOO_FEW_TEXT
    else:
        median, p90 = _fmt(b2["cost"]["p50"]), _fmt(b2["cost"]["p90"])
    return (
        f"{_row_label(row)}, {set_name} hours: per-order cost at 1,000 USD median {median} bp, p90 {p90} bp "
        f"({b2['symbols']} symbols, {b2['orders']['inForce']} orders). "
        f"Hourly view median {_fmt(hourly['p50'])} bp, p90 {_fmt(hourly['p90'])} bp. "
        f"Charged today: {charged} bp. {SENTENCE}"
    )


def _statement_text(tables: Mapping[str, Any], coins: Sequence[str]) -> str:
    lines: list[str] = []
    for index, name in enumerate(cm1_stats.BUCKET_NAMES):
        charged = _plain(costs.SLIPPAGE_TIERS[index][1]) if index < len(costs.SLIPPAGE_TIERS) else BEYOND_TIERS
        lines.extend(_statement_line(tables, f"rank:{name}", set_name, charged) for set_name in STATEMENT_SETS)
    for coin in coins:
        charged = _plain(costs.coin_slippage_bps(coin))
        lines.extend(_statement_line(tables, f"coin:{coin}", set_name, charged) for set_name in STATEMENT_SETS)
    sets = tables["sets"]
    lines.append(f"Stressed hours from the calendar days: {sets['stressedCalendar']}.")
    # The two day lists of `quotes` share no day, so the hours of the stressed days are the rest of the stressed set.
    lines.append(f"Stressed hours from the stressed days: {sets['stressed'] - sets['stressedCalendar']}.")
    lines.append(f"Calm hours of the stressed days that entered no set: {sets['calmHoursOfStressedDays']}.")
    lines.append(STATEMENT_LAST_LINE)
    return "\n\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.cm1_costs")
    parser.add_argument("--pulls", required=True, help="a folder that holds the five pull folders by their ids")
    parser.add_argument("--out", required=True, help="the run folder")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--resume", action="store_true", help="continue an interrupted run of this command")
    return parser


def _futures_tasks(out: Path, setup: Setup) -> list[dict[str, Any]]:
    coin_set = frozenset(setup.coins)
    return [
        {
            "quote": setup.quote_files[key],
            "trade": setup.trade_files[key],
            "coin": key[1] in coin_set,
            "path": str(out / "days" / key[0] / f"{key[1]}.npz"),
        }
        for key in setup.symbol_days
    ]


def _spot_tasks(out: Path, setup: Setup, check: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "file": setup.spot_files[(day, coin)],
            "usable": bool(check[coin]["usable"]),
            "path": str(out / "spot" / day / f"{coin}.npz"),
        }
        for day in setup.days
        for coin in setup.coins
    ]


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    out = Path(args.out)
    try:
        setup, _commit = _build_setup(args)
        _write_setup(setup, out)
    except BadInput as exc:
        print(f"bad input: {_one_line(exc)}", file=sys.stderr)
        return EXIT_BAD_INPUT
    except (
        ValueError,
        OSError,
        KeyError,
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        ArithmeticError,
        RuntimeError,
    ) as exc:
        print(f"bad input: {type(exc).__name__}: {_one_line(exc)}", file=sys.stderr)
        return EXIT_BAD_INPUT
    try:
        failures = _run_stage("futures", _futures_task, _futures_tasks(out, setup), args.workers, started)
        if failures:
            return _stop(failures)
        check = _stage_check(out, setup, started)
        failures = _run_stage("spot", _spot_task, _spot_tasks(out, setup, check), args.workers, started)
        if failures:
            return _stop(failures)
        _stage_tables(out, setup, check, started)
    except Exception as exc:
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return EXIT_UNREADABLE
    print("\n".join(str(out / name) for name in OUTPUT_NAMES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
