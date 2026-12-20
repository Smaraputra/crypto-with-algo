"""The dry run of horizon-zf1 (lock draft 16, rule 11, Part C): the whole judged pipeline (rules 3 to 9) on the real
print pattern of the span with synthetic prices, before the signature.

It shows three things. The null runs: with no planted harm, the intervals exclude zero about as often as they should.
The planted runs: a known harm is found (leg M and leg T read FAIL). The recovery factor: how much of a planted harm the
print-based reference recovers (a factor below `lock.RECOVERY_MIN` strikes the leg by clause (z) of rule 9).

This module reads no real price and has no mode that reads one. The archive is read only through `skeleton.walk`, which
reads the return-free columns (`skeleton.read_columns`), and every price is made by the `Generator` below. The module
reads no file and opens no path. No account id reaches a record: a record holds counts, figures and the names of legs.

IMPORTS: the standard library, numpy and, of the package, `accumulate`, `density`, `estimate`, `fields`, `lock`,
`skeleton` and `spread`. No `data`, `checks`, `run`, `run_pattern`, pyarrow or pandas. `DataError` is
`skeleton.DataError`, as in `accumulate`.

THE LOCK READS of this module are exactly `DRY_SETTINGS`, `DRY_MARKET_MOD`, `DRY_PRICE_SCALE`, `NULL_MAX_EXCLUDING`,
`PLANT_SIZE`, `PLANT_M_DELAY_US`, `PLANT_T_LEAD_US`, `RECOVERY_MIN`, `LINE` and `MAX_TS_GAP_MS` (a test reads this
file's syntax tree). It reads no bracket of `lock.BRACKETS` and no seed list: the seed, its setting and its plant leg
come in the `SeedTask`, and `build_result` takes the seed lists as arguments.

THE GENERATOR (`Generator`) is the `visit` of a `skeleton.walk` of the scope `"perp"`. It gives each print a price,
once, in the global `(x, id)` order of its market whatever the day file the print sits in (see its docstring). A seed's
draws are those of `numpy.random.default_rng([seed, market id])`, so they do not depend on the plant, and a plant is
added to the latent value and never to the draws.

THE PASSES OF A SEED. The same deterministic generation runs more than once and its prices are never stored: a spread
walk (the synthetic spread record), for a planted seed a first spread walk without the plant (the plant's size), a
producer walk that feeds the priced pass through a bounded queue, and the priced pass itself. A digest of the prices of
the spread walk and of the producer walk must be equal ("generation differs" otherwise), the tally of the priced pass
must equal the shared tally ("tally differs") and the skeleton counts of every walk must equal the shared pass's
("counts differ").

MEMORY AND TIME (estimates traced from the code, not measurements).
- Worker peak: about two skeleton walks at once (the producer's and the priced pass's), so about 2 x the perp-pass peak
  of Part A2's `density`, plus the generator's standing bytes (the priced and unhanded prints of at most three files, 8
  bytes a price and the market, id, block time and side of each print, plus 16 bytes per plant whose start is not yet
  passed, plus a few hundred bytes per market), plus the queue (at most `QUEUE_DAYS` files of 34 bytes a print).
- Container peak: about the parent's (the shared pass and the shared tally, which every task also holds) plus workers x
  the worker peak.
- Lock draft 25 (rule 6 per-fee holds, rule 11 items 2 and 5) changes the figures of `skeleton`'s docstring that the
  worker peak is built from: a print is 68 bytes (+1, the taker fee position), a taker event 48 bytes (+5, the fee
  position and the hold) and leg T asks for the reference at `-D_Z` and at the minus of each of the 8 distinct
  premium holds, so 9 query offsets with no extras instead of 2 (+119 bytes per event, 17 bytes a query; a run pass
  with views asks for 18 instead of 5, +221 bytes per event). These increases (+1 byte per print, +124 bytes per taker
  event) reach every worker: up to 6 workers hold them at once, so the container peak grows by 6 times the worker's
  increase, on top of the parent's.
- Wall time: about `T_walk x (1 + (30 x 2 + 6 x 3) / workers)` when the producer and priced walks overlap fully, and up
  to `T_walk x (1 + 114 / workers)` when they do not (the shared pass runs alone in the parent before the pool).
  `T_walk` is the wall time of Part A2's perp pass.
- Arrow's CPU pool: two walks run per worker, so the launch command sets `OMP_NUM_THREADS`, which the record writes.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import queue
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from horizon.zf1 import accumulate, density, estimate, fields, lock, skeleton, spread

DataError = skeleton.DataError

# CHOICE: the brief lists `lock.MIN_CELLS_WEEK` among the lock names of this module, but nothing here applies the
# usable-cell floor of a week (`estimate.judge_leg` does), so the module reads the other ten and the static test asserts
# that it reads a subset of the brief's eleven.

# the files the producer may run ahead of the priced pass
QUEUE_DAYS = 4
PLANT_LEGS = ("M", "T")
INT64_MIN = int(np.iinfo(np.int64).min)
INT64_MAX = int(np.iinfo(np.int64).max)
MS_PER_MINUTE = 60_000
# the key of a (market, minute) pair is `market x MINUTE_KEY_SPAN + minute` (a market id is below 2^31, a minute
# below 2^32)
MINUTE_KEY_SPAN = 1 << 32
BES_SYMBOLS = spread.REFERENCE_SYMBOLS

ITEM_8_NULL = "null runs did not pass: the lock is not registered as written, the cause goes to the owner"
ITEM_8_RECOVERY = (
    "recovery factor below 0.5: the leg is CANNOT BE DECIDED by clause (z), the owner is told before signing"
)
ITEM_8_PLANTED = (
    "planted runs did not pass with a factor of 0.5 or more: the lock is not registered as written, the cause goes to "
    "the owner"
)
ITEM_8_PASSED = "null runs passed and planted runs passed"


# ---------------------------------------------------------------- the rows a generator hands on


@dataclass(frozen=True, eq=False)
class FilePrints:
    """The prints of one day file, in the file's own `(market, x, id)` order: market and id (int64), block time in
    milliseconds (int64) and side (int8, +1 when the taker bought)."""

    market: np.ndarray
    id: np.ndarray
    block_ms: np.ndarray
    side: np.ndarray

    def __len__(self) -> int:
        return len(self.id)


Sink = Callable[[dt.date, FilePrints, np.ndarray], None]


@dataclass(frozen=True, eq=False)
class PlantSpec:
    """A planted harm of leg `leg`. `s_star` is the unplanted spread record's `{(market id, week day number): S*_kv}`
    of its measured market-weeks, `s_ref` that record's `S_ref`. The plant of a unit is
    `side x lock.PLANT_SIZE x s_star[(market, week)] / s_ref`."""

    leg: str
    s_star: Mapping[tuple[int, int], float]
    s_ref: float

    def __post_init__(self) -> None:
        if self.leg not in PLANT_LEGS:
            raise ValueError("a plant is of leg M or leg T")
        if not self.s_ref > 0:
            raise ValueError("a plant needs an s_ref above zero")


# ---------------------------------------------------------------- the generator


def advance_latent(
    rng: np.random.Generator, vol: float, x: np.ndarray, last_x: int | None, last_l: float | None
) -> np.ndarray:
    """The latent value `L` of each print of one batch of a market, the prints in `(x, id)` order.

    Between two consecutive prints of the market, with `dx` the difference of their `x` in microseconds: `dx > 0` draws
    one standard normal `z` and adds `vol x sqrt(dx / 1,000,000) x z` to `L`, `dx == 0` draws nothing and keeps `L`. The
    first print of a market (`last_x` None) starts `L` at 0.0 with no draw. The `z` of all the positive steps of the
    batch come from one call, and the carried `L` is prepended to a cumulative sum, so each `L` is the same sequence of
    additions however the prints fall into batches."""
    previous = np.concatenate(([x[0] if last_x is None else last_x], x[:-1]))
    dx = x - previous
    if (dx < 0).any():
        raise DataError("the prints of a market are not in clock order")
    step = dx > 0
    z = rng.standard_normal(int(step.sum()))
    increments = np.zeros(len(x), dtype=np.float64)
    increments[step] = vol * np.sqrt(dx[step] / 1_000_000) * z
    start = 0.0 if last_l is None else last_l
    return np.cumsum(np.concatenate(([start], increments)))[1:]


@dataclass(eq=False)
class _MarketState:
    rng: np.random.Generator
    vol: float
    half: float
    last_x: int | None = None
    last_l: float | None = None
    offset: float = 0.0
    plant_start: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    plant_shift: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))


@dataclass(eq=False)
class _FileState:
    total: int
    priced: int = 0
    handed: bool = False
    chunks: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = field(default_factory=list)


class Generator:
    """The `visit` of a `skeleton.walk` of the scope `"perp"` that gives every print a synthetic price (rule 11 item 2).

    PER MARKET it holds its generator (made at the market's first print), `L`, the last priced `x`, the cumulative plant
    offset and the plants not yet passed. For market `k`, `VOL_k = VOL x (1 + k mod lock.DRY_MARKET_MOD)` and `HALF_k`
    likewise, `VOL, HALF = lock.DRY_SETTINGS[setting]`. The price of a print is
    `rint(lock.DRY_PRICE_SCALE x exp((L + P + s x HALF_k) / 10,000))` as float64, `s` its side and `P` its plant offset
    (0.0 with no plant).

    ORDER ACROSS DAY FILES. At the visit of window `w` the bound is `b_w = units_settled_us - lock.PLANT_T_LEAD_US`, and
    the generator prices exactly the window's prints with `b_{w-1} <= x < b_w` (`b_{-1}` is the smallest int64), per
    market in the window's `(market, x, id)` order. The skeleton's SETTLED BOUNDS paragraph shows that every print below
    `b_w` is held at window `w` and that no unit of a later window starts a plant below `b_w`, so each print is priced
    once, in the global `(x, id)` order of its market, and every plant that can move it is registered. Two guards
    raise a `DataError` that names no value: a priced print lies in the file of the window's day or the day before it,
    and a newly registered plant starts at or above `b_{w-1}`.

    PLANTS (rule 11 items 4 and 5). With a `PlantSpec`, at each window, before pricing, the plants of the centre file's
    units are registered: leg M the `m_units` of class Z that are judged and whose `(market, week)` has a measured
    spread in the spec, starting at `x + lock.PLANT_M_DELAY_US`, leg T the `t_units` of class Z likewise, starting at
    `x - lock.PLANT_T_LEAD_US`. A plant shifts the latent value from its start on: `P` of a print is the sum of the
    shifts of the plants of its market with `start <= x`. After a batch, every plant with `start < b_w` is added to the
    market's cumulative offset and dropped. The bits of `P` depend on where the windows cut, so the spread walk and the
    producer walk use the same day list.

    FILES. A day file is complete when all its prints have a price. A complete file is handed to
    `sink(day, prints, values)` only after every earlier file of the day list has been handed (an empty file included),
    so files go out strictly in day order. `finish()` raises when a file was left or the last window of the day list
    (`units_settled_us` = INT64_MAX) was not visited. `hexdigest()` is a sha256 over
    `(day ISO date, values.tobytes())` of every file handed, in order, and `min_price` the smallest price made."""

    def __init__(
        self,
        seed: int,
        setting: str,
        *,
        perp_ids: Sequence[int],
        plants: PlantSpec | None = None,
        sink: Sink,
    ) -> None:
        if setting not in lock.DRY_SETTINGS:
            raise ValueError("the setting is not one of the dry-run settings")
        self.seed = int(seed)
        self.min_price: float | None = None
        self._vol, self._half = lock.DRY_SETTINGS[setting]
        self._perp = np.array(sorted({int(i) for i in perp_ids}), dtype=np.int64)
        self._plants = plants
        self._sink = sink
        self._state: dict[int, _MarketState] = {}
        self._files: dict[int, _FileState] = {}
        self._bound = INT64_MIN
        self._next_day = 0
        self._visited = 0
        self._handed = 0
        self._closed = False
        self._digest = hashlib.sha256()

    def hexdigest(self) -> str:
        return self._digest.hexdigest()

    def __call__(self, window: skeleton.Window) -> None:
        centre = fields.day_number(window.centre)
        if self._visited == 0:
            self._next_day = centre
        self._visited += 1
        lower = self._bound
        upper = int(window.units_settled_us) - lock.PLANT_T_LEAD_US
        self._note_files(window, centre)
        if self._plants is not None:
            self._register(window, lower)
        self._price(window, centre, lower, upper)
        self._absorb(upper)
        self._bound = upper
        self._hand_ready()
        # The skeleton gives the last window of the day list `units_settled_us` = INT64_MAX (SETTLED BOUNDS). A walk
        # that never reached it is truncated (gate 188 finding 1).
        self._closed = int(window.units_settled_us) == INT64_MAX

    def finish(self) -> None:
        """After the walk: the last window of the day list was visited and every file was handed on."""
        if (
            self._visited == 0
            or not self._closed
            or self._handed != self._visited
            or any(not f.handed for f in self._files.values())
        ):
            raise DataError("a day file was not handed on, the generation is incomplete")

    # ---------------------------------------------------------------- the files

    def _note_files(self, window: skeleton.Window, centre: int) -> None:
        days, counts = np.unique(window.prints.file_day, return_counts=True)
        for day, count in zip(days.tolist(), counts.tolist(), strict=True):
            known = self._files.get(day)
            if known is None:
                self._files[day] = _FileState(total=int(count))
            elif known.total != count:
                raise DataError("a day file changed its print count between two windows")
        if centre not in self._files:
            self._files[centre] = _FileState(total=0)

    def _hand_ready(self) -> None:
        while True:
            state = self._files.get(self._next_day)
            if state is None or state.priced != state.total:
                return
            self._hand(self._next_day, state)
            self._next_day += 1

    def _hand(self, number: int, state: _FileState) -> None:
        day = fields.EPOCH + dt.timedelta(days=number)
        if state.chunks:
            market, ids, block, side, value = (np.concatenate([c[i] for c in state.chunks]) for i in range(5))
            # the chunks are disjoint ascending time ranges, so a stable sort by market is the `(market, x, id)` order
            order = np.argsort(market, kind="stable")
            rows = FilePrints(market=market[order], id=ids[order], block_ms=block[order], side=side[order])
            values = np.ascontiguousarray(value[order], dtype=np.float64)
        else:
            rows = FilePrints(
                market=np.zeros(0, dtype=np.int64),
                id=np.zeros(0, dtype=np.int64),
                block_ms=np.zeros(0, dtype=np.int64),
                side=np.zeros(0, dtype=np.int8),
            )
            values = np.zeros(0, dtype=np.float64)
        state.chunks = []
        self._digest.update(day.isoformat().encode("ascii"))
        self._digest.update(values.tobytes())
        self._sink(day, rows, values)
        state.handed = True
        self._handed += 1

    # ---------------------------------------------------------------- the markets

    def _market(self, market: int) -> _MarketState:
        state = self._state.get(market)
        if state is None:
            if market < 0:
                raise DataError("a market id is negative, no generator is made for it")
            factor = 1 + market % lock.DRY_MARKET_MOD
            state = _MarketState(
                rng=np.random.default_rng([self.seed, market]), vol=self._vol * factor, half=self._half * factor
            )
            self._state[market] = state
        return state

    def _price(self, window: skeleton.Window, centre: int, lower: int, upper: int) -> None:
        prints = window.prints
        index = np.flatnonzero((prints.x >= lower) & (prints.x < upper))
        if len(index) == 0:
            return
        market = prints.market[index]
        if (market < 0).any():
            raise DataError("a print holds a negative market id")
        if not np.isin(market, self._perp).all():
            raise DataError("a print holds a market that is not a perp market of the pass")
        file_day = prints.file_day[index]
        if ((file_day != centre) & (file_day != centre - 1)).any():
            raise DataError("a print is priced in a window that is not its file's day or the day after it")
        values = np.zeros(len(index), dtype=np.float64)
        starts = np.flatnonzero(np.concatenate(([True], market[1:] != market[:-1])))
        ends = np.append(starts[1:], len(index))
        for start, end in zip(starts.tolist(), ends.tolist(), strict=True):
            state = self._market(int(market[start]))
            rows = index[start:end]
            x = prints.x[rows]
            latent = advance_latent(state.rng, state.vol, x, state.last_x, state.last_l)
            state.last_x, state.last_l = int(x[-1]), float(latent[-1])
            plant = self._plant_offsets(state, x)
            side = prints.side[rows].astype(np.float64)
            price = np.rint(lock.DRY_PRICE_SCALE * np.exp((latent + plant + side * state.half) / 10_000))
            self._check_prices(price)
            values[start:end] = price
        for day in np.unique(file_day).tolist():
            pick = file_day == day
            rows = index[pick]
            state_of_file = self._files[day]
            state_of_file.priced += len(rows)
            if state_of_file.priced > state_of_file.total:
                raise DataError("a print of a day file was priced twice")
            state_of_file.chunks.append(
                (
                    prints.market[rows].astype(np.int64),
                    prints.id[rows],
                    prints.block_ms[rows],
                    prints.side[rows],
                    values[pick],
                )
            )

    def _check_prices(self, price: np.ndarray) -> None:
        if not np.isfinite(price).all():
            raise DataError("synthetic price is not finite")
        smallest = float(price.min())
        if self.min_price is None or smallest < self.min_price:
            self.min_price = smallest
        if smallest <= 0:
            raise DataError("synthetic price at or below zero")

    # ---------------------------------------------------------------- the plants

    @staticmethod
    def _plant_offsets(state: _MarketState, x: np.ndarray) -> np.ndarray:
        offsets = np.full(len(x), state.offset, dtype=np.float64)
        if len(state.plant_start):
            cumulative = np.cumsum(state.plant_shift)
            count = np.searchsorted(state.plant_start, x, side="right")
            has = count > 0
            offsets[has] = state.offset + cumulative[count[has] - 1]
        return offsets

    def _register(self, window: skeleton.Window, lower: int) -> None:
        spec = self._plants
        assert spec is not None
        maker = spec.leg == "M"
        units = window.m_units if maker else window.t_units
        chosen = np.flatnonzero((units.cls == fields.Z) & units.judged)
        if len(chosen) == 0:
            return
        market = units.market[chosen].astype(np.int64)
        week = units.week[chosen].astype(np.int64)
        side = units.side[chosen].astype(np.float64)
        shift = np.zeros(len(chosen), dtype=np.float64)
        known = np.zeros(len(chosen), dtype=bool)
        for pair_market, pair_week in np.unique(np.stack([market, week], axis=1), axis=0).tolist():
            s_star = spec.s_star.get((pair_market, pair_week))
            if s_star is None:
                continue
            mine = (market == pair_market) & (week == pair_week)
            shift[mine] = side[mine] * lock.PLANT_SIZE * s_star / spec.s_ref
            known |= mine
        if not known.any():
            return
        x = units.x[chosen]
        start = (x + lock.PLANT_M_DELAY_US) if maker else (x - lock.PLANT_T_LEAD_US)
        start, shift, market = start[known], shift[known], market[known]
        if int(start.min()) < lower:
            raise DataError("a plant starts before the settled bound of the earlier windows")
        for k in np.unique(market).tolist():
            state = self._market(int(k))
            mine = market == k
            starts = np.concatenate([state.plant_start, start[mine]])
            shifts = np.concatenate([state.plant_shift, shift[mine]])
            order = np.argsort(starts, kind="stable")
            state.plant_start, state.plant_shift = starts[order], shifts[order]

    def _absorb(self, upper: int) -> None:
        """Add every plant with `start < upper` to its market's cumulative offset, in order, and drop it."""
        for state in self._state.values():
            if len(state.plant_start) == 0:
                continue
            passed = int(np.searchsorted(state.plant_start, upper, side="left"))
            if passed:
                state.offset = float(np.cumsum(np.concatenate(([state.offset], state.plant_shift[:passed])))[-1])
                state.plant_start = state.plant_start[passed:]
                state.plant_shift = state.plant_shift[passed:]


# ---------------------------------------------------------------- the synthetic spread record


def fold_minutes(prints: FilePrints, values: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The qualifying minutes of one file, from its prints only, as the fold does (`lighter/fold_trades.py`). The minute
    is `block_ms // 60,000`. Over the prints of a market in a minute, the last buy is the print with side +1 and the
    largest `(block_ms, id)`, the last sell the same for side -1. Where both exist and their block times differ by at
    most `lock.MAX_TS_GAP_MS`, `y = 10,000 x (p_buy - p_sell) / ((p_buy + p_sell) / 2)` in float64. Returns the market,
    the minute and `y` of each qualifying minute (one entry per `(market, minute)`)."""
    minute = prints.block_ms // MS_PER_MINUTE
    last: list[np.ndarray] = []
    for sign in (1, -1):
        pick = np.flatnonzero(prints.side == sign)
        order = pick[np.lexsort((prints.id[pick], prints.block_ms[pick], minute[pick], prints.market[pick]))]
        end = np.ones(len(order), dtype=bool)
        end[:-1] = (prints.market[order][1:] != prints.market[order][:-1]) | (minute[order][1:] != minute[order][:-1])
        last.append(order[end])
    both = np.concatenate(last)
    flag = np.concatenate([np.zeros(len(last[0]), dtype=np.int8), np.ones(len(last[1]), dtype=np.int8)])
    arrange = np.lexsort((flag, minute[both], prints.market[both]))
    both, flag = both[arrange], flag[arrange]
    same = (prints.market[both][1:] == prints.market[both][:-1]) & (minute[both][1:] == minute[both][:-1])
    buy, sell = both[:-1][same], both[1:][same]
    near = np.abs(prints.block_ms[buy] - prints.block_ms[sell]) <= lock.MAX_TS_GAP_MS
    buy, sell = buy[near], sell[near]
    p_buy, p_sell = values[buy], values[sell]
    y = 10_000.0 * (p_buy - p_sell) / ((p_buy + p_sell) / 2.0)
    return prints.market[buy], minute[buy], y


class SpreadSink:
    """The sink of a spread pass. It folds each handed file into minutes (`fold_minutes`) and keeps ONE ISO week of
    minutes at a time, as `spread.build_spread_record` does. A (market, minute) pair that two files of one week both
    hold stops with a DataError. `record(...)` closes the last week and returns the synthetic spread record."""

    def __init__(self, symbols: Mapping[int, str]) -> None:
        self._symbols = symbols
        self._weeks: dict[tuple[int, dt.date], dict[str, Any]] = {}
        self._current: dt.date | None = None
        self._bucket: dict[int, list[np.ndarray]] = {}
        self._keys = np.zeros(0, dtype=np.int64)

    def __call__(self, day: dt.date, prints: FilePrints, values: np.ndarray) -> None:
        monday = spread.week_start(day)
        if monday != self._current:
            self._close()
            self._current = monday
        market, minute, y = fold_minutes(prints, values)
        keys = market.astype(np.int64) * MINUTE_KEY_SPAN + minute
        if np.isin(keys, self._keys).any():
            raise DataError("a market and minute occur in two day files of one week")
        self._keys = np.concatenate([self._keys, keys])
        for k in np.unique(market).tolist():
            self._bucket.setdefault(int(k), []).append(y[market == k])

    def _close(self) -> None:
        if self._current is not None:
            self._weeks.update(spread.week_rows(self._current, self._bucket, self._symbols))
        self._current = None
        self._bucket = {}
        self._keys = np.zeros(0, dtype=np.int64)

    def record(self, *, span_first: dt.date, judged_end: dt.date, excluded: Sequence[str]) -> dict[str, Any]:
        self._close()
        return spread.finish_record(self._weeks, span_first=span_first, judged_end=judged_end, excluded=excluded)


def synthetic_spread_record(
    sink: SpreadSink, *, span_first: dt.date, days: Sequence[dt.date], excluded: Sequence[str]
) -> dict[str, Any]:
    """The synthetic spread record of a spread pass: `S_ref`, `SHARE`, `S_ref_market_weeks`, the four floor and cap
    counts and the `market_weeks` rows (`finish_record` over the weeks of `week_rows`). `judged_end` is the last Sunday
    on or before the last day. It has no fold manifest, no file name and no sha256 of a fold."""
    return sink.record(span_first=span_first, judged_end=spread.last_judged_sunday(days[-1]), excluded=excluded)


def _week_number(row: Mapping[str, Any]) -> int:
    return fields.day_number(dt.date.fromisoformat(row["week_start"]))


def measured_minutes(record: Mapping[str, Any]) -> dict[tuple[int, int], int]:
    """`{(market, week day number): minutes}` of the rows with `judged_week` true and `S_kv` not None, as
    `run.read_spread_minutes` keeps them."""
    return {
        (int(row["market_id"]), _week_number(row)): int(row["minutes"])
        for row in record["market_weeks"]
        if row["judged_week"] and row["S_kv"] is not None
    }


def starred(record: Mapping[str, Any]) -> dict[tuple[int, int], float]:
    """`{(market, week day number): S*_kv}` of the rows that have a measured spread."""
    return {
        (int(row["market_id"]), _week_number(row)): float(row["S_star_kv"])
        for row in record["market_weeks"]
        if row["S_kv"] is not None
    }


# ---------------------------------------------------------------- the shared pass and the pattern check


@dataclass(frozen=True, eq=False)
class SharedPass:
    """The return-free tally of the span and its `SkeletonCounts.as_dict()`. It reads no price, so it is the same for
    every seed and travels in every task."""

    tally: accumulate.Tally
    counts: dict[str, Any]


def shared_pass(
    archive_root: Any, types: Mapping[int, str], days: Sequence[dt.date], config: skeleton.SkeletonConfig
) -> SharedPass:
    """ONE return-free pass, `accumulate.run_pass(archive, types, days, config)` with `source=None`. It must be complete
    (the day list is `skeleton.study_days(span_first)`), else it is refused."""
    result = accumulate.run_pass(archive_root, types, list(days), config)
    if not result.complete:
        raise DataError("the shared pass did not cover the whole study, refused")
    return SharedPass(tally=result.tally, counts=result.skeleton_counts.as_dict())


def _iso(week: int) -> str:
    return (fields.EPOCH + dt.timedelta(days=week)).isoformat()


def check_pattern(shared: SharedPass, real_record: Mapping[str, Any]) -> None:
    """Rule 11 item 1: the shared tally must give, entry by entry, the counts of the real density record (`result` of
    its envelope): market, week, `judged_prints`, `covered` and, per leg, `n_def_z`, `n_def_p`, `n_undef_z`,
    `n_undef_p`, `cells`, `units_by_class` and `W`. Both are return-free on one day list with the same parameters, so
    they are equal when the dry run read the same pattern. Else `DataError("pattern differs from the density
    record")`."""
    problem = DataError("pattern differs from the density record")
    try:
        entries = real_record["entries"]
        tally = shared.tally
        if len(entries) != len(tally.week):
            raise problem
        columns = {
            "market_id": tally.market.tolist(),
            "week_start": [_iso(w) for w in tally.week.tolist()],
            "judged_prints": tally.judged_prints.tolist(),
            "covered": tally.covered.tolist(),
        }
        legs = {
            leg: {
                "n_def_z": part.n_def_a.tolist(),
                "n_def_p": part.n_def_b.tolist(),
                "n_undef_z": part.n_undef_a.tolist(),
                "n_undef_p": part.n_undef_b.tolist(),
                "cells": part.cells.tolist(),
                "units_by_class": part.units_by_class.tolist(),
                "W": part.w_sum.tolist(),
            }
            for leg, part in tally.legs.items()
        }
        for i, entry in enumerate(entries):
            if any(entry[name] != column[i] for name, column in columns.items()):
                raise problem
            if set(entry["legs"]) != set(legs):
                raise problem
            for leg, figures in legs.items():
                theirs = entry["legs"][leg]
                for name, column in figures.items():
                    mine = column[i]
                    if name == "units_by_class":
                        mine = dict(zip(fields.CLASS_LABELS, mine, strict=True))
                    if theirs[name] != mine:
                        raise problem
    except (KeyError, TypeError, IndexError):
        raise problem from None


def eligible_difference(
    dry: frozenset[tuple[int, int]] | set[tuple[int, int]], real: frozenset[tuple[int, int]] | set[tuple[int, int]]
) -> tuple[int, int]:
    """The market-weeks eligible in the dry run only and in the real record only."""
    return len(set(dry) - set(real)), len(set(real) - set(dry))


# ---------------------------------------------------------------- the task of one seed


@dataclass(frozen=True, eq=False)
class SeedTask:
    """Everything one seed needs, picklable, at module level so that a spawned worker unpickles it without importing
    `run_pattern`. `brackets` is the plain-JSON dict of the bracket values of the run (carried so a task says which
    values produced it, `run_seed` reads none of them). `plant` is None (a null seed), `"M"` or `"T"`."""

    archive_root: Any
    types: dict[int, str]
    symbols: dict[int, str]
    days: tuple[dt.date, ...]
    config: skeleton.SkeletonConfig
    brackets: dict[str, Any]
    package_digest: str
    markets_sha256: str
    registered_legs: tuple[str, ...]
    shared: SharedPass
    real_eligible: frozenset[tuple[int, int]]
    seed: int
    setting: str
    plant: str | None


def perp_ids(types: Mapping[int, str]) -> list[int]:
    return sorted(i for i, kind in types.items() if kind == density.PERP)


@dataclass(frozen=True, eq=False)
class _SpreadPass:
    record: dict[str, Any]
    digest: str
    min_price: float | None


def spread_pass(task: SeedTask, plants: PlantSpec | None) -> _SpreadPass:
    """A walk with the generator and the spread sink: the synthetic spread record of the seed."""
    sink = SpreadSink(task.symbols)
    generator = Generator(task.seed, task.setting, perp_ids=perp_ids(task.types), plants=plants, sink=sink)
    counts = skeleton.walk(task.archive_root, task.types, list(task.days), task.config, generator)
    generator.finish()
    if counts.as_dict() != task.shared.counts:
        raise DataError("counts differ")
    record = synthetic_spread_record(
        sink, span_first=task.config.setup.span_first, days=task.days, excluded=task.config.excluded_months
    )
    return _SpreadPass(record=record, digest=generator.hexdigest(), min_price=generator.min_price)


# ---------------------------------------------------------------- the priced pass and its producer


class _Stopped(Exception):
    """Raised inside the producer's walk when the consumer asked it to stop."""


@dataclass(frozen=True, eq=False)
class _FileItem:
    day: dt.date
    prices: accumulate.FilePrices


@dataclass(frozen=True)
class _EndItem:
    pass


@dataclass(frozen=True)
class _FailItem:
    name: str


class _Feed:
    """The bounded queue between the producer thread and the priced pass, and what the producer leaves behind."""

    def __init__(self) -> None:
        self.queue: queue.Queue[Any] = queue.Queue(maxsize=QUEUE_DAYS)
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.digest: str | None = None
        self.min_price: float | None = None
        self.counts: dict[str, Any] | None = None

    def put(self, item: Any) -> None:
        """Put with a timeout of one second in a loop, raising `_Stopped` when the stop event is set."""
        while True:
            if self.stop.is_set():
                raise _Stopped
            try:
                self.queue.put(item, timeout=1.0)
            except queue.Full:
                continue
            return

    def put_file(self, day: dt.date, rows: FilePrints, values: np.ndarray) -> None:
        count = len(rows)
        prices = accumulate.FilePrices(
            market=rows.market.astype(np.int64),
            id=rows.id.astype(np.int64),
            value=values.astype(np.float64),
            value_null=np.zeros(count, dtype=bool),
            # CHOICE: the amounts are null (zero and flagged), since the dry run has no amount and the accumulator drops
            # the amounts of `FilePrices` before it uses them (Part A1c brings them back, with its own source)
            amount=np.zeros(count, dtype=np.float64),
            amount_null=np.ones(count, dtype=bool),
        )
        self.put(_FileItem(day=day, prices=prices))

    def take(self) -> Any:
        """The next item. With the queue empty and the thread no longer alive: `DataError("generation stopped")`."""
        while True:
            try:
                return self.queue.get(timeout=1.0)
            except queue.Empty:
                if self.thread is not None and self.thread.is_alive():
                    continue
            # the thread is gone: an item it put just before it ended is already in the queue
            try:
                return self.queue.get_nowait()
            except queue.Empty:
                raise DataError("generation stopped") from None

    def source(self, day: dt.date) -> accumulate.FilePrices:
        """The `PriceSource` of the priced pass."""
        item = self.take()
        if isinstance(item, _FailItem):
            raise DataError(f"generation stopped: {item.name}")
        if not isinstance(item, _FileItem) or item.day != day:
            raise DataError("generation out of step")
        return item.prices


def _produce(task: SeedTask, plants: PlantSpec | None, feed: _Feed) -> None:
    """The producer thread: the same generation walk as the spread pass, its sink a put on the queue."""
    try:
        generator = Generator(task.seed, task.setting, perp_ids=perp_ids(task.types), plants=plants, sink=feed.put_file)
        counts = skeleton.walk(task.archive_root, task.types, list(task.days), task.config, generator)
        generator.finish()
        feed.digest, feed.min_price, feed.counts = generator.hexdigest(), generator.min_price, counts.as_dict()
        feed.put(_EndItem())
    except _Stopped:
        return
    except BaseException as exc:
        try:
            feed.put(_FailItem(type(exc).__name__))
        except _Stopped:
            return


def same_tally(left: accumulate.Tally, right: accumulate.Tally) -> bool:
    """Equality of two tallies: the scope, the keys of the legs and `numpy.array_equal` on every array."""
    if left.market_scope != right.market_scope or set(left.legs) != set(right.legs):
        return False
    for name in ("week", "market", "judged_prints", "covered"):
        if not np.array_equal(getattr(left, name), getattr(right, name)):
            return False
    for leg, mine in left.legs.items():
        theirs = right.legs[leg]
        for item in dataclasses.fields(mine):
            if not np.array_equal(getattr(mine, item.name), getattr(theirs, item.name)):
                return False
    return True


@dataclass(frozen=True, eq=False)
class PricedPass:
    result: accumulate.PassResult
    digest: str
    min_price: float | None


# CHOICE: a thread rather than a process, so no array crosses a pickle. The lead reads the time this costs from the
# measured run.
def priced_pass(task: SeedTask, eligible: Mapping[tuple[int, int], float], plants: PlantSpec | None) -> PricedPass:
    """The priced pass, fed by a second generation walk that runs ahead of it in a daemon thread. `run_pass` runs inside
    `try` / `finally`: the `finally` sets the stop event for any exception, `BaseException` included, and joins the
    thread. After a clean `run_pass` the next item must be the end marker. Checks after the pass: the tally must equal
    the shared tally ("tally differs") and the counts of both walks the shared counts ("counts differ")."""
    feed = _Feed()
    thread = threading.Thread(target=_produce, args=(task, plants, feed), daemon=True, name="zf1-dryrun-producer")
    feed.thread = thread
    thread.start()
    try:
        result = accumulate.run_pass(
            task.archive_root, task.types, list(task.days), task.config, eligible=eligible, source=feed.source
        )
        last = feed.take()
        if isinstance(last, _FailItem):
            raise DataError(f"generation stopped: {last.name}")
        if not isinstance(last, _EndItem):
            raise DataError("generation out of step")
    finally:
        feed.stop.set()
        thread.join()
    if not same_tally(result.tally, task.shared.tally):
        raise DataError("tally differs")
    if result.skeleton_counts.as_dict() != task.shared.counts or feed.counts != task.shared.counts:
        raise DataError("counts differ")
    assert feed.digest is not None
    return PricedPass(result=result, digest=feed.digest, min_price=feed.min_price)


# ---------------------------------------------------------------- the runs of a seed


def _share_text(value: Any) -> str | None:
    return None if value is None else f"{value.numerator}/{value.denominator}"


def _leg_record(leg: str, result: estimate.LegResult, priced: accumulate.PassResult) -> dict[str, Any]:
    """What a seed records of a registered leg (rule 11 item 3). The figures of the clauses: (x) as an int, (y) as
    `n/d` strings for the two shares and the gap, as `cover_min` is written."""
    est, harm, clauses, verdict = result.estimate, result.harm, result.clauses, result.verdict
    assert est is not None and harm is not None and clauses is not None and verdict is not None
    assert priced.clipped is not None and priced.outside_eligible is not None
    share_a, share_b, gap = clauses.y.figure
    return {
        "verdict": verdict.outcome,
        "form": verdict.form,
        "theta": float(est.theta),
        "lo": float(est.lo),
        "hi": float(est.hi),
        "h": float(harm.h),
        "h_lo": float(harm.h_lo),
        "h_hi": float(harm.h_hi),
        "sd": float(est.sd),
        "n": int(est.n),
        "excludes_zero": bool(est.lo > 0 or est.hi < 0),
        "clause_x": int(clauses.x.figure),
        "clause_x_held": bool(clauses.x.held),
        "clause_y": {
            "share_a": _share_text(share_a),
            "share_b": _share_text(share_b),
            "gap": _share_text(gap),
            "held": bool(clauses.y.held),
        },
        "clipped": {
            "Z": int(priced.clipped[(leg, fields.CLASS_LABELS[fields.Z])]),
            "P": int(priced.clipped[(leg, fields.CLASS_LABELS[fields.P])]),
        },
        "outside_eligible": int(priced.outside_eligible[leg]),
    }


def _spread_summary(task: SeedTask, spreads: _SpreadPass, unplanted: _SpreadPass | None) -> dict[str, Any]:
    """The measured spread summary of a seed. The ratios are `S_kv / (2 x HALF_k)` over the measured market-weeks of
    judged weeks."""
    _vol, half = lock.DRY_SETTINGS[task.setting]
    rows = spreads.record["market_weeks"]
    measured = [r for r in rows if r["S_kv"] is not None]
    judged = [r for r in measured if r["judged_week"]]
    ratios = [float(r["S_kv"] / (2 * half * (1 + int(r["market_id"]) % lock.DRY_MARKET_MOD))) for r in judged]
    summary: dict[str, Any] = {
        "S_ref": float(spreads.record["S_ref"]),
        "market_weeks_measured": len(measured),
        "market_weeks_measured_judged": len(judged),
        "ratio_median": None,
        "ratio_p05": None,
        "ratio_p95": None,
        "ratio_reason": None if ratios else "no measured market-week of a judged week",
        "ratios": ratios,
        "min_price": {"spread": spreads.min_price},
    }
    if ratios:
        low, middle, high = np.percentile(np.array(ratios, dtype=np.float64), [5, 50, 95])
        summary["ratio_median"], summary["ratio_p05"], summary["ratio_p95"] = float(middle), float(low), float(high)
    if unplanted is not None:
        before = starred(unplanted.record)
        # Over the market-weeks measured in both records, judged or not, as brief item 6 says (gate 188 finding 5).
        after = starred(spreads.record)
        both = sorted(set(before) & set(after))
        summary["unplanted_S_ref"] = float(unplanted.record["S_ref"])
        summary["star_ratio_median"] = (
            float(np.median(np.array([after[k] / before[k] for k in both], dtype=np.float64))) if both else None
        )
        summary["star_ratio_reason"] = None if both else "no market-week measured in both records"
        summary["min_price"]["spread_unplanted"] = unplanted.min_price
    return summary


def run_seed(task: SeedTask) -> dict[str, Any]:
    """The part of the record that one seed gives (rule 11 items 3 to 6). It reads no bracket of `lock` and no seed
    list. A planted seed of a leg that is not registered is `{"seed": n, "not_run": "leg not registered"}`.

    A null seed: a spread pass, the density record and `eligible`, the priced pass, `judge_leg` per registered leg with
    `recovery=None` (clause (z) is not applied). A planted seed: first a spread pass WITHOUT the plant gives `S*_kv` and
    `S_ref` for the plant's size, a second spread pass WITH the plant, and the density record, `eligible` and the priced
    pass all use the planted spread record. A `NonFiniteStop` stops the command."""
    registered = tuple(task.registered_legs)
    if task.plant is not None and task.plant not in registered:
        return {"seed": int(task.seed), "not_run": "leg not registered"}
    unplanted: _SpreadPass | None = None
    plants: PlantSpec | None = None
    if task.plant is not None:
        unplanted = spread_pass(task, None)
        plants = PlantSpec(task.plant, starred(unplanted.record), float(unplanted.record["S_ref"]))
    spreads = spread_pass(task, plants)
    record = spreads.record
    spread_sha = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    ids = perp_ids(task.types)
    config = task.config
    parameters = density.build_parameters(
        span_first=config.setup.span_first,
        excluded_months=config.excluded_months,
        days=task.days,
        event_rule=config.event_rule,
        d_z_us=config.d_z_us,
        d_p_by_fee=dict(config.d_p_by_fee),
        clock_column=config.columns.clock,
        clock_unit=config.setup.clock_unit,
        maker_fee_column=config.columns.maker_fee,
        taker_fee_column=config.columns.taker_fee,
        sets=config.setup.sets,
        sets_sha256=config.setup.sets_sha256,
        markets_sha256=task.markets_sha256,
        spread_record_sha256=spread_sha,
        package_digest=task.package_digest,
    )
    dry_record = density.build_density(
        task.shared.tally,
        measured_minutes(record),
        perp_symbols={i: task.symbols[i] for i in ids},
        parameters=parameters,
        counts=task.shared.counts,
    )
    star = starred(record)
    pairs = density.eligible_market_weeks(dry_record)
    eligible = {pair: star[pair] for pair in pairs}
    priced = priced_pass(task, eligible, plants)
    if priced.digest != spreads.digest:
        raise DataError("generation differs")
    sums = priced.result.sums
    assert sums is not None
    s_ref = float(record["S_ref"])
    judged = {leg: estimate.judge_leg(leg, sums[leg], s_ref, None, registered) for leg in registered}
    summary = _spread_summary(task, spreads, unplanted)
    summary["min_price"]["priced"] = priced.min_price
    dry_only, real_only = eligible_difference(pairs, task.real_eligible)
    part: dict[str, Any] = {
        "seed": int(task.seed),
        "setting": task.setting,
        "plant": task.plant,
        "spread": summary,
        "eligible_count": int(dry_record["eligible_count"]),
        "dry_only": dry_only,
        "real_only": real_only,
        "legs": {leg: _leg_record(leg, judged[leg], priced.result) for leg in registered},
    }
    if task.plant is not None:
        series = judged[task.plant].series
        assert series is not None
        reference_ids = [i for i in ids if task.symbols.get(i) in BES_SYMBOLS]
        view = estimate.view(
            sums[task.plant],
            s_ref,
            series.weeks,
            task.plant,
            estimate.KIND_DIFFERENCE,
            markets=reference_ids,
        )
        part["bes"] = {
            "h": float(view.h) if isinstance(view.h, float) else None,
            "n": int(view.weeks_used),
            "reason": view.reasons.get("h"),
        }
    return part


def run_seed_timed(task: SeedTask) -> tuple[dict[str, Any], float]:
    """`run_seed` and its wall seconds, the function a worker process runs."""
    started = time.perf_counter()
    part = run_seed(task)
    return part, time.perf_counter() - started


# ---------------------------------------------------------------- the record


def _mean(values: Sequence[float]) -> float | None:
    return float(np.mean(np.array(values, dtype=np.float64))) if len(values) else None


def _quantiles(values: Sequence[float]) -> dict[str, Any]:
    if not len(values):
        return {"count": 0, "median": None, "p05": None, "p95": None}
    low, middle, high = np.percentile(np.array(values, dtype=np.float64), [5, 50, 95])
    return {"count": len(values), "median": float(middle), "p05": float(low), "p95": float(high)}


def _null_block(
    parts: Sequence[Mapping[str, Any]], leg: str, null_seeds: Mapping[str, Sequence[int]]
) -> dict[str, Any]:
    block: dict[str, Any] = {}
    for setting, seeds in null_seeds.items():
        mine = [p for p in parts if p["plant"] is None and p["setting"] == setting]
        excluding = sum(1 for p in mine if p["legs"][leg]["excludes_zero"])
        failed = sum(1 for p in mine if p["legs"][leg]["verdict"] == estimate.OUTCOME_FAIL)
        sds = [p["legs"][leg]["sd"] for p in mine]
        most = lock.NULL_MAX_EXCLUDING[setting]
        # CHOICE: a setting also fails when it holds fewer null seeds than the lock lists (a null run that did not run
        # cannot pass), and the same holds for the planted seeds of a leg.
        block[setting] = {
            "seeds": [int(p["seed"]) for p in mine],
            "excluding_zero": excluding,
            "fail": failed,
            "max_excluding": most,
            "passed": bool(len(mine) > 0 and len(mine) == len(seeds) and excluding <= most and failed == 0),
            "sd": sds,
            "sd_mean": _mean(sds),
        }
    block["passed"] = all(block[setting]["passed"] for setting in null_seeds)
    return block


def _factor(values: Sequence[float | None]) -> float | None:
    """The mean of `h / PLANT_SIZE` over the seeds, None when there is no seed or one `h` is n/a."""
    if not values or any(v is None for v in values):
        return None
    return _mean([v / lock.PLANT_SIZE for v in values if v is not None])


def _planted_block(parts: Sequence[Mapping[str, Any]], leg: str, listed: Sequence[int]) -> dict[str, Any]:
    mine = [p for p in parts if p["plant"] == leg]
    factor = _factor([p["legs"][leg]["h"] for p in mine])
    factor_bes = _factor([p["bes"]["h"] for p in mine])
    return {
        "seeds": [int(p["seed"]) for p in mine],
        "passed": bool(
            len(mine) > 0
            and len(mine) == len(listed)
            and all(p["legs"][leg]["verdict"] == estimate.OUTCOME_FAIL for p in mine)
        ),
        "factor": factor,
        "line_over_factor": lock.LINE / factor if factor is not None and factor > 0 else None,
        "below_min": None if factor is None else bool(factor < lock.RECOVERY_MIN),
        "factor_bes": factor_bes,
        "line_over_factor_bes": lock.LINE / factor_bes if factor_bes is not None and factor_bes > 0 else None,
        "below_min_bes": None if factor_bes is None else bool(factor_bes < lock.RECOVERY_MIN),
    }


def _item_8(null: Mapping[str, Any], planted: Mapping[str, Any]) -> str:
    """Rule 11 item 8, decided in this order."""
    if not null["passed"]:
        return ITEM_8_NULL
    # Clause (z) of rule 9 reads the leg's pooled factor only. The BTC, ETH and SOL factor (`RECOVERY_M_BES`,
    # `RECOVERY_T_BES`) is "reported beside the pooled values" and decides nothing (lead's ruling at the code check).
    if planted["below_min"]:
        return ITEM_8_RECOVERY
    if not planted["passed"]:
        return ITEM_8_PLANTED
    return ITEM_8_PASSED


def build_result(
    seed_parts: Sequence[Mapping[str, Any]],
    *,
    null_seeds: Mapping[str, Sequence[int]],
    plant_m_seeds: Sequence[int],
    plant_t_seeds: Sequence[int],
    brackets: Mapping[str, Any],
    package_digest: str,
) -> dict[str, Any]:
    """The result of the dry run (rule 11 items 3 to 6 and 8). Every key is a string and the result holds plain JSON
    types only. `seed_parts` are the parts `run_seed` gave, in the order N nulls, W nulls, M plants, T plants. The
    registered legs are those the parts that ran hold. The seed lists are arguments (the parent reads them from
    `lock` once). `brackets` are the values the run used, as plain JSON, and `package_digest` is
    `run.package_digest()`.

    Per seed: its part. `null` per leg and setting: the count of intervals that exclude zero, the count of FAIL, and
    `passed` (the count at most `lock.NULL_MAX_EXCLUDING[setting]` and no FAIL), with each null seed's `sd` of `U_v` and
    their mean. A leg's null runs pass only when both settings pass. `planted` per leg: `passed` (FAIL in all its
    seeds), the recovery factor (the mean of `h / lock.PLANT_SIZE`), the same for BTC, ETH and SOL alone,
    `lock.LINE / factor` beside each and `below_min`. `spread_distance` per setting: the median, 5th and 95th
    percentile of `S_kv / (2 x HALF_k)` pooled over the null seeds of the setting. `item_8` per registered leg."""
    parts = [dict(p) for p in seed_parts]
    ran = [p for p in parts if "not_run" not in p]
    legs: list[str] = []
    for part in ran:
        legs.extend(leg for leg in part["legs"] if leg not in legs)
    null = {leg: _null_block(ran, leg, null_seeds) for leg in legs}
    listed = {"M": plant_m_seeds, "T": plant_t_seeds}
    planted = {leg: _planted_block(ran, leg, listed[leg]) for leg in legs}
    distance = {
        setting: _quantiles(
            [r for p in ran if p["plant"] is None and p["setting"] == setting for r in p["spread"]["ratios"]]
        )
        for setting in null_seeds
    }
    return {
        "seed_lists": {
            "null": {setting: [int(s) for s in seeds] for setting, seeds in null_seeds.items()},
            "plant_m": [int(s) for s in plant_m_seeds],
            "plant_t": [int(s) for s in plant_t_seeds],
        },
        "brackets": dict(brackets),
        "package_digest": package_digest,
        "seeds": parts,
        "null": null,
        "planted": planted,
        "spread_distance": distance,
        "item_8": {leg: _item_8(null[leg], planted[leg]) for leg in legs},
    }
