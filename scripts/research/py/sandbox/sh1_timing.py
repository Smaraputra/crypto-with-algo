"""The timing command of study SH1 (brief 57f). SANDBOX, exploration, no claim.

One pass of every line, one draw of each null and the files of the study, on made-up bars of the real panel's shape (ten
coins, about five million 5-minute bars at 1,827 days, a synthetic taker-buy share and short-lag dependence). It
projects the whole registered run to six workers and prints the stop lines of the study brief ("Timing run and the stop
rule"). It reads no pull and no file of real bars, prints no figure of a line or of a draw, and keeps no file: both
artifacts are written under `--out` (an empty folder or one that does not exist), read back, measured and deleted.

    python -m sandbox.sh1_timing --out DIR --cap-gib G [--days D]

`--cap-gib` is the cap, in GiB, planned for the container of the registered study run (not the timing container's own
cap), stated by the server lead. `--days` is the number of UTC dates of the panel, 1,827 by default (the real panel).
Exit 0 when no STOP line was printed, 1 when one was, 2 for a bad argument or a failure of the run (a fixed message that
holds no value). A failure of any kind removes every file the command made. Every line goes through the study's
`guarded_writer`.

The real pass is `sh1_short_holds._real_pass`, the loop that `run` of the study calls (ruling T2), so the timing runs
exactly what `run` runs, with a callable that receives the seconds of each line. The study never imports this module or
`scan_t1`. Every seed here is `sh1_declaration.TIMING_SEED`, read at call time, and every stream starts with it.
"""

from __future__ import annotations

import argparse
import contextlib
import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from sandbox import EXPLORE_END_MS, scan, scan_t1, sh1_declaration, sh1_frames, sh1_scoring
from sandbox.bars import BAR_COLUMNS, DAY_MS
from sandbox.studies import sh1_short_holds, t1_time_series

STEP_MS = sh1_scoring.STEP_MS
SLOTS = sh1_scoring.SLOTS
# The number of UTC dates of the real panel (Stage 0: 2020-01-01 to 2024-12-31) and the start of its first day.
TIMING_DAYS = 1_827
TIMING_START_MS = 1_577_836_800_000  # 2020-01-01 00:00 UTC
# The first 5-minute open of each coin in the real panel (Stage 0's segment starts, counts and open times only, read by
# the lead on 2026-12-15), as epoch milliseconds. At 1,827 days the ten bar counts are 526,176 for BTC and ETH, then
# 524,636, 521,472, 517,440, 514,560, 471,060, 458,700, 452,076 and 449,484, 4,961,780 in all.
TIMING_FIRST_OPENS = MappingProxyType(
    {
        "BTCUSDT": 1_577_836_800_000,  # 2020-01-01 00:00
        "ETHUSDT": 1_577_836_800_000,  # 2020-01-01 00:00
        "XRPUSDT": 1_578_298_800_000,  # 2020-01-06 08:20
        "LINKUSDT": 1_579_248_000_000,  # 2020-01-17 08:00
        "ADAUSDT": 1_580_457_600_000,  # 2020-01-31 08:00
        "BNBUSDT": 1_581_321_600_000,  # 2020-02-10 08:00
        "DOGEUSDT": 1_594_371_600_000,  # 2020-07-10 09:00
        "DOTUSDT": 1_598_079_600_000,  # 2020-08-22 07:00
        "SOLUSDT": 1_600_066_800_000,  # 2020-09-14 07:00
        "AVAXUSDT": 1_600_844_400_000,  # 2020-09-23 07:00
    }
)
REAL_PANEL_BARS = 4_961_780
REAL_TREATED_MISSING = 993
# The bars of the real panel after the bars that Stage 0 treated as missing, the numerator of `factor`.
REAL_BARS = REAL_PANEL_BARS - REAL_TREATED_MISSING
DROPPED_BARS = 99
TIMING_WORKERS = 6
HOURS_LIMIT = 24.0
PROGRESS_EVERY = 10
MIB = 1024.0 * 1024.0

# CHOICE (the lead's, for timing only, brief 57f T3): every constant of the made-up bars below. They are the lead's
# numbers, made up for the run time, and none is tuned on a real value: the daily pattern of volatility p(k) = 1 + 0.4 *
# sin(2 * pi * (k - 96) / 288), Student t innovations with 4 degrees of freedom scaled to unit variance, an AR(1)
# coefficient of -0.05 on them, a GARCH(1,1) variance with alpha 0.06 and beta 0.93 around s = 0.0015 (omega is 1% of
# s squared), high and low excursions of half the bar's standard deviation, a log volume of N(5, 0.3) times
# (1 + 2 |e|), a taker-buy share of 0.5 + 0.1 tanh(e) plus an AR(1) term with 0.5 and N(0, 0.03), clipped to 0.02 to
# 0.98, 99 dropped bars a coin, and funding of N(0.00005, 0.0002) at each 8-hour bar open.
DAILY_AMPLITUDE = 0.4
DAILY_PEAK_SLOT = 96
T_DEGREES = 4
E_PHI = -0.05
GARCH_ALPHA = 0.06
GARCH_BETA = 0.93
GARCH_SCALE = 0.0015
GARCH_OMEGA_SHARE = 0.01
EXCURSION_SCALE = 0.5
VOLUME_LOG_MEAN = 5.0
VOLUME_LOG_SD = 0.3
TAKER_CENTRE = 0.5
TAKER_SKEW = 0.1
TAKER_PHI = 0.5
TAKER_SD = 0.03
TAKER_LOW = 0.02
TAKER_HIGH = 0.98
FUNDING_MEAN = 0.00005
FUNDING_SD = 0.0002
FUNDING_PERIOD_MS = 8 * 3_600_000
START_PRICE = 10.0

CATEGORY_TIME = "time-stop lines"
CATEGORY_DYNAMIC = "dynamic lines"
CATEGORY_BASELINE = "baseline"
CATEGORIES = (CATEGORY_TIME, CATEGORY_DYNAMIC, CATEGORY_BASELINE)

__all__ = [
    "CATEGORIES",
    "HOURS_LIMIT",
    "REAL_BARS",
    "TIMING_DAYS",
    "TIMING_FIRST_OPENS",
    "TIMING_START_MS",
    "TIMING_WORKERS",
    "LineTiming",
    "build_parser",
    "category_of",
    "main",
    "projection",
    "run_timing",
    "timing_bar_counts",
    "timing_market",
]


# 1. The synthetic panel


def _check_days(n_days: int) -> None:
    lowest = sh1_short_holds.SHIFT_COUNT + 3
    if (
        isinstance(n_days, bool)
        or not isinstance(n_days, int)
        or n_days < lowest
        or n_days > TIMING_DAYS
        or TIMING_START_MS + n_days * DAY_MS > EXPLORE_END_MS
    ):
        raise ValueError(
            f"--days must be a whole number from {lowest} to {TIMING_DAYS}: the panel ends at or before the end of "
            "exploration (`EXPLORE_END`, exclusive)"
        )


def _start_bars(n_days: int) -> dict[str, int]:
    """Each coin's distance from `TIMING_START_MS` in bars, scaled by `n_days / TIMING_DAYS` and rounded to the nearest
    bar (as T1 scales its starts), for the coins of `sh1_short_holds.COINS` read now."""
    starts: dict[str, int] = {}
    for symbol in sh1_short_holds.COINS:
        try:
            first = TIMING_FIRST_OPENS[symbol]
        except KeyError:
            raise ValueError(f"{symbol}: the timing panel holds no first open for this coin") from None
        distance, rest = divmod(first - TIMING_START_MS, STEP_MS)
        if rest:
            raise ValueError(f"{symbol}: the first open of the timing panel is off the 5-minute grid")
        starts[symbol] = round(distance * n_days / TIMING_DAYS)
    return starts


def timing_bar_counts(n_days: int) -> dict[str, int]:
    """Each coin's number of bars on the 5-minute grid from its own first open to the end of the panel, before any bar
    is dropped, without building the panel. At 1,827 days the ten counts are those of Stage 0 (4,961,780 in all)."""
    return {symbol: n_days * SLOTS - start for symbol, start in _start_bars(n_days).items()}


def _simulate(index: int, first_open_ms: int, count: int) -> dict[str, np.ndarray]:
    """The bars of coin `index` of `COINS` before the drops: arrays of one length.

    # CHOICE: the order of the draws of the generator `[TIMING_SEED, 2, index]` (the implementer's choice, written
    # down): first `standard_t` (the innovations z of the bar), then four calls of `standard_normal` of the length of
    # the coin, in this order: the taker-buy share's innovations a (scaled by `TAKER_SD`), the high excursion, the low
    # excursion and the log volume. Every other quantity is computed from these five arrays.
    """
    rng = np.random.default_rng([sh1_declaration.TIMING_SEED, 2, index])
    open_time = first_open_ms + np.arange(count, dtype=np.int64) * STEP_MS
    slot = (open_time % DAY_MS) // STEP_MS
    pattern = 1.0 + DAILY_AMPLITUDE * np.sin(2.0 * np.pi * (slot - DAILY_PEAK_SLOT) / SLOTS)
    innovations = rng.standard_t(T_DEGREES, count) / math.sqrt(T_DEGREES / (T_DEGREES - 2.0))
    taker_innovations = TAKER_SD * rng.standard_normal(count)
    high_normal = rng.standard_normal(count)
    low_normal = rng.standard_normal(count)
    volume_normal = rng.standard_normal(count)
    # One plain Python loop over the bars of the coin, on Python floats: the AR(1) error e, the GARCH variance h, the
    # shock x and the taker-buy share's AR(1) term a.
    z_list = innovations.tolist()
    a_list = taker_innovations.tolist()
    innovation_scale = math.sqrt(1.0 - E_PHI**2)
    omega = GARCH_OMEGA_SHARE * GARCH_SCALE**2
    h = GARCH_SCALE**2
    e = 0.0
    x = 0.0
    a = 0.0
    h_out = [0.0] * count
    e_out = [0.0] * count
    x_out = [0.0] * count
    a_out = [0.0] * count
    for t in range(count):
        if t:
            h = omega + GARCH_ALPHA * x * x + GARCH_BETA * h
        e = E_PHI * e + innovation_scale * z_list[t]
        x = math.sqrt(h) * e
        a = TAKER_PHI * a + a_list[t]
        h_out[t] = h
        e_out[t] = e
        x_out[t] = x
        a_out[t] = a
    variance = np.array(h_out)
    error = np.array(e_out)
    log_return = np.array(x_out) * pattern
    price = START_PRICE * (index + 1)
    close = price * np.exp(np.cumsum(log_return))
    open_ = np.empty(count, dtype=np.float64)
    open_[0] = price
    open_[1:] = close[:-1]
    spread = EXCURSION_SCALE * np.sqrt(variance) * pattern
    high = np.maximum(open_, close) * np.exp(np.abs(spread * high_normal))
    low = np.minimum(open_, close) * np.exp(-np.abs(spread * low_normal))
    volume = np.exp(VOLUME_LOG_MEAN + VOLUME_LOG_SD * volume_normal) * (1.0 + 2.0 * np.abs(error))
    share = np.clip(TAKER_CENTRE + TAKER_SKEW * np.tanh(error) + np.array(a_out), TAKER_LOW, TAKER_HIGH)
    return {
        "openTime": open_time,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "quoteVolume": volume * close,
        "trades": np.full(count, 100.0),
        "takerBuyVolume": share * volume,
    }


def _coin(index: int, symbol: str, first_open_ms: int, count: int) -> sh1_short_holds.Coin:
    """One coin of the panel: its bars with `DROPPED_BARS` bars removed, and its funding."""
    if count < DROPPED_BARS + 3:
        raise ValueError(f"{symbol}: the panel is too short for {DROPPED_BARS} dropped bars")
    arrays = _simulate(index, first_open_ms, count)
    # The dropped bars: positions from the second bar to the last but one, without replacement, as the study's frames
    # drop a bar treated as missing (the row is removed).
    rng = np.random.default_rng([sh1_declaration.TIMING_SEED, 3, index])
    dropped = rng.choice(np.arange(1, count - 1), size=DROPPED_BARS, replace=False)
    keep = np.ones(count, dtype=bool)
    keep[dropped] = False
    frame = pd.DataFrame({name: arrays[name][keep] for name in BAR_COLUMNS})
    # The funding: one settlement at each 00:00, 08:00 and 16:00 bar open that is still in the frame.
    rng = np.random.default_rng([sh1_declaration.TIMING_SEED, 4, index])
    times = frame["openTime"].to_numpy(dtype=np.int64)
    settle = times[times % FUNDING_PERIOD_MS == 0]
    funding = pd.DataFrame(
        {
            "time": settle,
            "rate": FUNDING_MEAN + FUNDING_SD * rng.standard_normal(len(settle)),
            "intervalHours": np.full(len(settle), 8.0),
        }
    )
    # CHOICE: the counts of the loader are those of a frame with nothing dropped by a reason (the bars that are not
    # there were never made), and `missing_steps` is the number of bars that are not there.
    coin_frame = sh1_frames.CoinFrame(
        symbol=symbol,
        frame=frame,
        raw_rows=len(frame),
        cut_rows=0,
        dropped=MappingProxyType(dict.fromkeys(sh1_frames.REASONS, 0)),
        dropped_rows=0,
        missing_steps=DROPPED_BARS,
        first_open=int(times[0]),
        last_open=int(times[-1]),
    )
    return sh1_short_holds.Coin(frame=coin_frame, funding=funding)


def timing_market(n_days: int) -> dict[str, sh1_short_holds.Coin]:
    """The made-up panel of `n_days` days as `Coin`s in the order of `sh1_short_holds.COINS` (read now), each refused by
    `sh1_short_holds._check_coin` as `plan` refuses a coin. Made-up bars only, no real value is read."""
    starts = _start_bars(n_days)
    counts = timing_bar_counts(n_days)
    market: dict[str, sh1_short_holds.Coin] = {}
    for index, symbol in enumerate(sh1_short_holds.COINS):
        market[symbol] = _coin(index, symbol, TIMING_START_MS + starts[symbol] * STEP_MS, counts[symbol])
    for symbol, coin in market.items():
        sh1_short_holds._check_coin(symbol, coin)
    return market


# 2. Categories, the projection, memory


def category_of(record_id: str) -> str:
    """`baseline`, `time-stop lines` or `dynamic lines`, by the exit of the record id."""
    if record_id == sh1_declaration.BASELINE_ID:
        return CATEGORY_BASELINE
    exit_id = sh1_declaration.parse_cell_id(record_id).exit
    return CATEGORY_TIME if exit_id in sh1_declaration.TIME_EXITS else CATEGORY_DYNAMIC


def projection(
    t_reg: float, t_sign: float, t_pass: float, t_check: float, factor: float, draws: int, workers: int
) -> tuple[float, float, float]:
    """`(draw_core, serial, hours)`: the draws in core-seconds, the real pass and its check in seconds, and the hours of
    the whole run on `workers` workers (the draws shared, the rest in one process)."""
    draw_core = factor * draws * (t_reg + t_sign)
    serial = factor * (t_pass + t_check)
    hours = (draw_core / workers + serial) / 3600.0
    return draw_core, serial, hours


def _peak_mib() -> float:
    """The peak resident memory of this process in MiB, as T1's `_peak_memory_mb` reads it (own process only)."""
    return t1_time_series._peak_memory_mb()[0]


@dataclass(frozen=True)
class LineTiming:
    """What the timing keeps of a line of the real pass: seconds, counts, no figure."""

    record_id: str
    category: str
    scoring_seconds: float
    table_seconds: float
    trades: int
    trade_rows: int
    daily_rows: int


# 3. The run


def check_arguments(out: Path, n_days: int, cap_gib: float) -> None:
    """Refuse an `--out` that is a file or a folder that holds anything, a `cap_gib` that is not a finite number above
    0, and a `n_days` outside `SHIFT_COUNT + 3` to `TIMING_DAYS`, each with a `ValueError` whose text holds no value of
    the data."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    if isinstance(cap_gib, bool) or not isinstance(cap_gib, (int, float)) or not math.isfinite(cap_gib) or cap_gib <= 0:
        raise ValueError("--cap-gib must be a finite number above 0")
    _check_days(n_days)


def run_timing(out: Path, n_days: int, cap_gib: float, write: Callable[[str], None]) -> int:
    """Time the real pass, one draw of each null and the artifacts on a made-up panel, and project the registered run.

    Refused first, before anything is built: an `--out` that is a file or a folder that holds anything, a `cap_gib`
    that is not a finite number above 0, and a `n_days` outside `SHIFT_COUNT + 3` to `TIMING_DAYS`. One worker.
    Returns 1 when a STOP line was printed. On any exception, of any kind, `trades.parquet.partial`,
    `daily.parquet.partial`, `trades.parquet` and `daily.parquet` of `out` are removed (missing ones ignored) and the
    exception is raised again.
    """
    check_arguments(out, n_days, cap_gib)
    emit = sh1_short_holds.guarded_writer(write)
    out.mkdir(parents=True, exist_ok=True)
    partial = {name: out / f"{name}{sh1_short_holds.PARTIAL_SUFFIX}" for name in sh1_short_holds.ARTIFACT_FILES}
    final = {name: out / name for name in sh1_short_holds.ARTIFACT_FILES}
    try:
        return _measure(n_days, cap_gib, emit, partial)
    except BaseException:
        for path in (*partial.values(), *final.values()):
            path.unlink(missing_ok=True)
        raise


def _sum_trades(lines: dict[str, tuple[float, int]]) -> int:
    return sum(count for _, count in lines.values())


def _measure(n_days: int, cap_gib: float, emit: Callable[[str], None], partial: dict[str, Path]) -> int:
    begun = time.perf_counter()
    coins = sh1_short_holds.COINS
    lines = tuple(sh1_short_holds.TRIAL_LINES)
    draws = sh1_short_holds.DRAWS
    emit(f"{sh1_scoring.MARKING}.")
    emit(
        f"Timing of study {sh1_short_holds.STUDY_ID} on made-up bars. It prints seconds, counts, bytes, MiB and "
        "projections, never a figure, a net, a p, a view or a return of a line or of a draw, and it keeps no file."
    )

    # Step 1. The panel, then P_base.
    market = timing_market(n_days)
    panel_bars = sum(len(coin.frame.frame) for coin in market.values())
    factor = REAL_BARS / panel_bars
    p_base = _peak_mib()
    emit(
        f"panel: {len(market)} made-up coins, {n_days} days, {panel_bars} bars after {DROPPED_BARS} dropped a coin "
        f"(the real panel: {REAL_BARS} bars after the {REAL_TREATED_MISSING} that Stage 0 treated as missing), "
        f"factor {factor:.3f}, 1 worker. Every stream starts with the timing seed {sh1_declaration.TIMING_SEED}."
    )

    # Step 2. One draw of each null with every trial line re-run, each timed apart, then P_draw.
    inputs = sh1_scoring.DrawInput(
        bars={symbol: market[symbol].frame.frame for symbol in coins},
        costs={symbol: sh1_short_holds.cost_of(symbol) for symbol in coins},
        lines=lines,
    )
    started = time.perf_counter()
    registered = sh1_scoring.surrogate_draw(
        inputs,
        sh1_declaration.TIMING_SEED,
        sh1_declaration.TIMING_SEED,
        sh1_scoring.DrawTask(sh1_scoring.REGISTERED_NULL, 0),
    )
    t_reg = time.perf_counter() - started
    emit(f"progress: draw of {sh1_scoring.REGISTERED_NULL} done, {time.perf_counter() - begun:.0f} s elapsed")
    started = time.perf_counter()
    signed = sh1_scoring.surrogate_draw(
        inputs,
        sh1_declaration.TIMING_SEED,
        sh1_declaration.TIMING_SEED,
        sh1_scoring.DrawTask(sh1_scoring.SIGN_NULL, 1),
    )
    t_sign = time.perf_counter() - started
    emit(f"progress: draw of {sh1_scoring.SIGN_NULL} done, {time.perf_counter() - begun:.0f} s elapsed")
    p_draw = _peak_mib()
    emit(
        f"one draw, every trial line re-run: {sh1_scoring.REGISTERED_NULL} {t_reg:.2f} s "
        f"({sum(registered.trades.values())} trades), {sh1_scoring.SIGN_NULL} {t_sign:.2f} s "
        f"({sum(signed.trades.values())} trades)"
    )

    # Step 3. The split of a draw: the same surrogate frames, the time-stop lines only, then the dynamic lines only.
    time_lines = [line for line in lines if category_of(line) == CATEGORY_TIME]
    dynamic_lines = [line for line in lines if category_of(line) == CATEGORY_DYNAMIC]
    started = time.perf_counter()
    frames = sh1_scoring.surrogate_frames(inputs.bars, sh1_scoring.REGISTERED_NULL, sh1_declaration.TIMING_SEED, 0)
    t_frames = time.perf_counter() - started
    started = time.perf_counter()
    time_figures = sh1_scoring.draw_figures(frames, inputs.costs, time_lines)
    t_sub_time = time.perf_counter() - started
    started = time.perf_counter()
    dynamic_figures = sh1_scoring.draw_figures(frames, inputs.costs, dynamic_lines)
    t_sub_dynamic = time.perf_counter() - started
    del frames
    emit(f"progress: split of a draw done, {time.perf_counter() - begun:.0f} s elapsed")
    emit(
        f"split of one draw of {sh1_scoring.REGISTERED_NULL}: surrogate frames {t_frames:.2f} s, the {len(time_lines)} "
        f"time-stop lines only {t_sub_time:.2f} s ({_sum_trades(time_figures)} trades), the {len(dynamic_lines)} "
        f"dynamic lines only {t_sub_dynamic:.2f} s ({_sum_trades(dynamic_figures)} trades). Each subset builds its own "
        "entry signals, so the sum of the two subsets is an upper bound of one draw, not a measure of it."
    )

    # Step 4. The real pass through the helper of the study, both files written as `run` writes them, then
    # `check_files`, then P_all.
    started = time.perf_counter()
    prep = sh1_short_holds.prepare(market)
    basis = sh1_short_holds.basis_of(market)
    t_prepare = time.perf_counter() - started
    offsets = sh1_scoring.shift_offsets(
        prep.calendar_length,
        np.random.default_rng([sh1_declaration.TIMING_SEED, 5]),
        count=sh1_short_holds.SHIFT_COUNT,
    )
    expected = [*lines, sh1_declaration.BASELINE_ID]
    mark = {b"mark": sh1_scoring.MARKING.encode("utf-8")}
    rows = dict.fromkeys(sh1_short_holds.ARTIFACT_FILES, 0)
    summaries: list[sh1_short_holds.Summary] = []
    records: list[LineTiming] = []

    def on_line(
        record_id: str,
        scoring: float,
        tables: float,
        summary: sh1_short_holds.Summary,
        trade_rows: int,
        daily_rows: int,
    ) -> None:
        records.append(
            LineTiming(record_id, category_of(record_id), scoring, tables, summary.trades_count, trade_rows, daily_rows)
        )
        if len(records) % PROGRESS_EVERY == 0:
            emit(f"progress: real pass {len(records)} lines done, {time.perf_counter() - begun:.0f} s elapsed")

    trades_path = partial[sh1_short_holds.TRADES_FILE]
    daily_path = partial[sh1_short_holds.DAILY_FILE]
    with contextlib.ExitStack() as writers:
        # CHOICE: the two writers are made as `run` makes them (`_run` of the study), the same schemas, mark and codec.
        trades_writer = writers.enter_context(
            pq.ParquetWriter(
                trades_path,
                sh1_short_holds.TRADES_SCHEMA.with_metadata(mark),
                compression=sh1_short_holds.PARQUET_COMPRESSION,
            )
        )
        daily_writer = writers.enter_context(
            pq.ParquetWriter(
                daily_path,
                sh1_short_holds.DAILY_SCHEMA.with_metadata(mark),
                compression=sh1_short_holds.PARQUET_COMPRESSION,
            )
        )
        sh1_short_holds._real_pass(
            prep, basis, offsets, expected, trades_writer, daily_writer, rows, summaries, on_line
        )
    figures = {summary.record_id: summary.figure for summary in summaries}
    started = time.perf_counter()
    checked = sh1_short_holds.check_files(basis, expected, trades_path, daily_path, figures)
    t_check = time.perf_counter() - started
    del prep, basis, figures
    p_all = _peak_mib()
    t_pass = math.fsum(r.scoring_seconds + r.table_seconds for r in records)
    emit(
        f"real pass of {len(lines)} trial lines and the baseline, one process: scoring "
        f"{math.fsum(r.scoring_seconds for r in records):.1f} s, tables, check and writing "
        f"{math.fsum(r.table_seconds for r in records):.1f} s ({t_prepare:.1f} s of `prepare` and `basis_of` not "
        f"counted); then `check_files` of both files {t_check:.1f} s ({checked} lines rebuilt)"
    )

    by_category: dict[str, tuple[int, float, int]] = {}
    for category in CATEGORIES:
        mine = [r for r in records if r.category == category]
        by_category[category] = (
            len(mine),
            math.fsum(r.scoring_seconds + r.table_seconds for r in mine),
            sum(r.trades for r in mine),
        )
        count, seconds, trades = by_category[category]
        per_line = f", {seconds / count:.3f} s a line" if count else ""
        emit(f"  {category}: {count} lines, {seconds:.1f} s{per_line}, {trades} trades made")
    most = max(records, key=lambda r: r.trades)
    emit(
        f"trades made in all: {sum(r.trades for r in records)}; the most of one line: {most.trades} ({most.record_id})"
    )

    # Step 5. The files.
    sizes = {name: path.stat().st_size for name, path in partial.items()}
    widest = max(records, key=lambda r: r.trade_rows)
    groups = 0
    if widest.trade_rows:
        with pq.ParquetFile(trades_path) as handle:
            groups = len(dict(sh1_short_holds._runs(handle))[widest.record_id])
    emit(
        f"files: {sh1_short_holds.TRADES_FILE} {rows[sh1_short_holds.TRADES_FILE]} rows, "
        f"{sizes[sh1_short_holds.TRADES_FILE]} bytes; {sh1_short_holds.DAILY_FILE} "
        f"{rows[sh1_short_holds.DAILY_FILE]} rows, {sizes[sh1_short_holds.DAILY_FILE]} bytes; the line with the most "
        f"trade rows is {widest.record_id} with {widest.trade_rows} rows in {groups} row groups"
    )

    # Step 6. The scan reader's per-bar rebuild, on the functions it is expected to call.
    t_build, t_recheck, refused = _reader_rebuild(market, trades_path, lines, emit)
    t_reader = t_check + t_recheck
    emit(
        "scan reader, per-bar rebuild: the seconds of the functions that the reader (brief 57e) is expected to call, "
        "not of the reader itself, and 57e states the cost of anything its reader adds. It is a lower bound: the "
        "reader also forms the centered series of A6.2, matches the funding per trade and builds the gap days. "
        f"`check_files` {t_check:.1f} s, the exit recheck of every trial line and coin {t_recheck:.1f} s "
        f"({t_build:.1f} s of `scan_t1._bars_of`, built once a coin, not counted), together {t_reader:.1f} s, "
        f"times factor {factor * t_reader:.1f} s. The reader seconds are not added to the projection below (the scan "
        "is not the study run), and the `check_files` seconds enter it once, as the study run's own check."
    )

    # Step 7. Both files deleted, `--out` left empty.
    for path in partial.values():
        path.unlink()

    # Memory.
    cap_mib = cap_gib * 1024.0
    projected = p_all + TIMING_WORKERS * p_draw
    emit(
        f"peak resident memory of this process (MiB): P_base {p_base:.0f}, P_draw {p_draw:.0f}, P_all {p_all:.0f}. "
        f"The draw phase of the registered run on {TIMING_WORKERS} workers is projected at P_all + {TIMING_WORKERS} * "
        f"P_draw = {projected:.0f} MiB, against the cap of {cap_mib:.0f} MiB ({cap_gib:g} GiB) planned for the "
        "container of the registered run (the parent has run the real pass, each worker holds its own copy of the "
        "bars and its own draw)."
    )
    if n_days < TIMING_DAYS:
        emit(f"The memory figures are of a panel of {n_days} days, not of the real panel, and are not scaled.")

    # The projection.
    draw_core, serial, hours = projection(t_reg, t_sign, t_pass, t_check, factor, draws, TIMING_WORKERS)
    emit(
        f"projection of {draws} draws of each null on {TIMING_WORKERS} workers (factor {factor:.3f}): the draws "
        f"{draw_core / 3600.0:.2f} core-hours, {draw_core / TIMING_WORKERS / 3600.0:.2f} hours on {TIMING_WORKERS} "
        f"workers; the real pass and its check, one process, {serial / 3600.0:.2f} hours; the whole run "
        f"{hours:.2f} hours (limit {HOURS_LIMIT:g})"
    )
    emit("The parts apart, by the study brief:")
    for category in CATEGORIES:
        count, seconds, _ = by_category[category]
        emit(f"  real pass, {category}: {count} lines, {factor * seconds / 3600.0:.2f} hours")
    for category, seconds in ((CATEGORY_TIME, t_sub_time), (CATEGORY_DYNAMIC, t_sub_dynamic)):
        core = factor * draws * 2 * seconds
        emit(
            f"  draws, {category}: {core / 3600.0:.2f} core-hours, {core / TIMING_WORKERS / 3600.0:.2f} hours on "
            f"{TIMING_WORKERS} workers (the subset time of {sh1_scoring.REGISTERED_NULL} stands for both nulls)"
        )
    slowest = math.ceil(2 * draws / TIMING_WORKERS)
    emit(
        f"The projection assumes that the {TIMING_WORKERS} workers do not slow each other, as T1's does. It leaves out "
        "the load of the real bars, `plan`, `prepare`, the runner's look-ahead cases, the hashing of the artifacts and "
        f"the report. {2 * draws} draws on {TIMING_WORKERS} workers put {slowest} draws on the slowest worker "
        "(`draw_core / workers` is used as it stands), and the three are small against the limit."
    )
    emit(
        f"projected artifacts (factor times the measured): {sh1_short_holds.TRADES_FILE} "
        f"{round(factor * rows[sh1_short_holds.TRADES_FILE])} rows, "
        f"{round(factor * sizes[sh1_short_holds.TRADES_FILE])} bytes; {sh1_short_holds.DAILY_FILE} "
        f"{round(factor * rows[sh1_short_holds.DAILY_FILE])} rows, "
        f"{round(factor * sizes[sh1_short_holds.DAILY_FILE])} bytes. No stop rule holds for the size: the lead reads "
        "it against the server's free disk before a start."
    )

    # The stop lines.
    stop = False
    if hours > HOURS_LIMIT:
        emit(
            f"STOP: the projection exceeds {HOURS_LIMIT:g} hours on {TIMING_WORKERS} cores with T1's engine. By the "
            "study brief, a second engine is built for the time-stop lines and the whole is timed again before "
            "anything starts."
        )
        stop = True
    if projected > cap_mib:
        emit("STOP: the projected memory exceeds the stated cap. Nothing starts until the research lead decides.")
        stop = True
    if refused:
        emit(
            f"STOP: the exit recheck refused {refused} line and coin pairs. Nothing starts until the research lead "
            "decides."
        )
        stop = True
    return 1 if stop else 0


def _reader_rebuild(
    market: dict[str, sh1_short_holds.Coin], trades_path: Path, lines: tuple[str, ...], emit: Callable[[str], None]
) -> tuple[float, float, int]:
    """The exit recheck that `check_files` does not make: for every trial line and coin, the line's trade rows read
    back from `trades_path` one line at a time (the reading rule of `check_files`), then `scan_t1.recheck_exits` with
    the exit rule and the delay of the line and the coin's `scan_t1._bars_of` bars. The baseline is not rechecked (T1's
    recheck reads a baseline of M1's form). Returns the seconds of the bars' build (apart), the seconds of the loop and
    the number of line and coin pairs that the recheck refused (each printed as a RECHECK line, and the timing goes
    on)."""
    started = time.perf_counter()
    bars = {symbol: scan_t1._bars_of(market[symbol].frame.frame, STEP_MS) for symbol in sh1_short_holds.COINS}
    t_build = time.perf_counter() - started
    refused = 0
    started = time.perf_counter()
    with pq.ParquetFile(trades_path) as handle:
        runs = dict(sh1_short_holds._runs(handle))
        for record_id in lines:
            groups = runs.get(record_id)
            if not groups:
                continue
            frame = handle.read_row_groups(groups).to_pandas()
            parts = sh1_declaration.parse_cell_id(record_id)
            rule = sh1_declaration.exit_rule(parts.exit)
            for symbol in sh1_short_holds.COINS:
                mine = frame[frame["symbol"] == symbol].reset_index(drop=True)
                try:
                    scan_t1.recheck_exits(f"{record_id} {symbol}", bars[symbol], mine, rule, parts.delay)
                except scan.ScanError as exc:
                    refused += 1
                    emit(f"RECHECK {record_id} {symbol} {exc}")
            del frame
    return t_build, time.perf_counter() - started, refused


# 4. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.sh1_timing")
    parser.add_argument("--out", required=True)
    parser.add_argument("--cap-gib", type=float, required=True)
    parser.add_argument("--days", type=int, default=TIMING_DAYS)
    return parser


def main(argv: list[str] | None = None) -> int:
    """`--out DIR --cap-gib G [--days D]`. Exit 0 when no STOP line was printed, 1 when one was (everything is printed
    first), 2 for a bad argument (argparse raises `SystemExit(2)`) or a failure of the run. A scoring or artifact error
    ends the run with a fixed message that holds no value."""
    args = build_parser().parse_args(argv)
    out = Path(args.out)
    try:
        check_arguments(out, args.days, args.cap_gib)
    except (OSError, ValueError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    try:
        return run_timing(out, args.days, args.cap_gib, print)
    except (sh1_scoring.ScoringError, sh1_short_holds.ArtifactError):
        # Not a bad argument: the message of the error can hold a figure of a line, so none is printed.
        print("scoring or artifact consistency check failed", file=sys.stderr)
        return 2
    except Exception as exc:
        # Gate 102 (rule A hunt): any other failure of the run prints its class only, never its text, which could
        # hold a value of the data.
        print(f"the timing run failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox import sh1_timing

    raise SystemExit(sh1_timing.main())
