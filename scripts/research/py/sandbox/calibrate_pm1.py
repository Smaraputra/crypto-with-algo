"""The synthetic check of item 1 of study PM1, and its timing run: panels, the registered null, the verdict.

SANDBOX, exploration, no claim.

The specification is build brief 61b (draft 4) and the section "The synthetic check of item 1, before any real figure
exists" of the module brief PM1 (draft 15). PM1's figure is scored against the registered null: the price bars are
block-shuffled while the readings stay on their real calendar, and the book is re-run on every draw. This module checks
that null on synthetic panels before any real figure exists. A plain kind (PZ1's generator), a coupled kind (volatility
tied to the latent through each coin's own noise and through a common factor) and a planted kind (a real fade at lag 2)
are each read through the study's own functions, on the check's two lines: the cell with window 360 and band 0.25 at
delay 0 and at delay 1. Any verdict other than PASS stops PM1 before its study run. The check reads no pull, no export
and no file besides its own sources, and writes only into the folder given by `--out`:

    python -m sandbox.calibrate_pm1 --out DIR --null-panels {100,50}
    python -m sandbox.calibrate_pm1 --timing --out DIR

The first runs the registered check and exits 0 on PASS, 1 on FAIL, 3 on GENERATOR NOT CALIBRATED and 4 on EMPTY BOOK.
The second is a timing run on a panel of the timing seed and writes seconds and projected hours only. A refusal exits 2.

Every generator of this module is `np.random.default_rng` of a list of whole numbers and never arithmetic on a seed. The
kind codes start at 1, so no stream of this module is the stream of the bare integer seed, and a draw stream carries the
code `DRAW_CODE` in second place, which keeps it apart from every panel stream. Nothing here draws on any seed of the
study PM1 or of the study PZ1, and nothing is charged.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from r4 import costs as r4_costs
from r4 import stats as r4_stats
from sandbox import calibrate_pz1 as cpz1
from sandbox import dr2_book, pz1_reading, surrogates, t1_bars
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import pm1_positioning_module as pm1
from sandbox.studies import pz1_positioning_fade_banded as pz1

CHECK_SEED = 20270294  # the registered check
TIMING_SEED = 20270295  # the timing run
DAYS = cpz1.DAYS
DRAWS = pm1.DRAWS
CHECK_D0 = "pm1-acct-w360-b25-4h-d0"
CHECK_D1 = "pm1-acct-w360-b25-4h-d1"
KIND_PLAIN, KIND_COUPLED, KIND_PLANTED, KIND_FIT, KIND_VALIDATE = 1, 2, 3, 4, 5  # the stream codes
DRAW_CODE = 7
MAX_P_COUNT = {100: 4, 50: 3}  # the bound of a (kind, line) pair, by the number of null panels per kind
SIZE_NOTES = {
    100: "100 null panels per kind, bound 4",
    50: "50 null panels per kind, bound 3: the timing run projected more than 24 hours for 100 on six cores",
}
N_PLANTED = 20
MIN_PLANTED = 16
P_LEVEL = 0.01
N_FIT = cpz1.N_FIT
N_VALIDATE = cpz1.N_VALIDATE
TIMING_DRAWS = 5
WORKERS_ENV = "PM1_CHECK_WORKERS"
MAX_WORKERS = 6
CHECK_FILE = "pm1-check.json"
TIMING_FILE = "pm1-timing.json"
MARK = "SANDBOX, exploration, no claim. PM1 synthetic check of item 1, read first and alone by the research lead."
TIMING_MARK = "SANDBOX, exploration, no claim. PM1 synthetic check, timing run, seconds only."

VERDICT_PASS = cpz1.VERDICT_PASS
VERDICT_FAIL = cpz1.VERDICT_FAIL
VERDICT_NOT_CALIBRATED = cpz1.VERDICT_NOT_CALIBRATED
VERDICT_EMPTY_BOOK = cpz1.VERDICT_EMPTY_BOOK
EXIT_CODES = dict(cpz1.EXIT_CODES)
EXIT_REFUSED = cpz1.EXIT_REFUSED

KIND_NAMES = {KIND_PLAIN: "plain", KIND_COUPLED: "coupled", KIND_PLANTED: "planted"}
SQRT_HALF = math.sqrt(0.5)
SCALE_FLOOR = 0.5  # the scale of a coupled bar is c * SIGMA * (SCALE_FLOOR + abs(signal two bars before))
SCALE_LAG_BARS = 2  # the bar whose z the delay-0 position on bar k reads
SECONDS_PER_HOUR = 3600  # the projection is stated in hours

_WORKERS_RE = re.compile(r"[1-9][0-9]*")

RESULT_KEYS = (
    "mark",
    "constants",
    "seed",
    "nNull",
    "sizeNote",
    "draws",
    "days",
    "nPlanted",
    "nFit",
    "nValidate",
    "pairs",
    "nullEmpty",
    "plantedCount",
    "plantedEmpty",
    "plantedPass",
    "evaluations",
    "fitted",
    "fittedBeta",
    "validationSharpe",
    "calibrated",
    "verdict",
    "nullPanels",
    "plantedPanels",
)
TIMING_NAMES = ("tp_plain", "tp_coupled", "tb", "t_real", "t_draw2", "t_draw1", "t_pooled")

__all__ = [
    "CHECK_SEED",
    "RESULT_KEYS",
    "TIMING_SEED",
    "CoupledParts",
    "LineRead",
    "PanelRead",
    "PanelTask",
    "PreparedPanel",
    "check_draw",
    "check_lines",
    "constants",
    "coupled_from_draws",
    "exit_code",
    "main",
    "make_coupled_panel",
    "prepare_panel",
    "projected_hours",
    "read_panel",
    "real_book",
    "real_pass",
    "run_check",
    "run_timing",
    "verdict",
    "worker_count",
]


# 1. The coupled kind (pure)


@dataclass(frozen=True, eq=False)
class CoupledParts:
    """What the coupled kind adds to a `cpz1.SynthPanel`: the shared latent (bars, 1), the common return factor
    (bars,), the scale of every coin-bar (bars, coins) and the constant `c` that makes the mean square of the scale
    `SIGMA**2`."""

    shared: np.ndarray
    f: np.ndarray
    scale: np.ndarray
    c: float


def _check_days(days: int) -> None:
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be a positive integer")


def coupled_from_draws(
    seed: int,
    panel: int,
    days: int,
    zs0: np.ndarray,
    etas: np.ndarray,
    us0: np.ndarray,
    nus: np.ndarray,
    z0: np.ndarray,
    eta: np.ndarray,
    u0: np.ndarray,
    nu: np.ndarray,
    f: np.ndarray,
    e: np.ndarray,
    fr: np.ndarray,
) -> tuple[cpz1.SynthPanel, CoupledParts]:
    """The coupled panel built from its eleven arrays of standard normal draws. Pure: no generator is made here.

    The latent of a coin is `sqrt(0.5)` times a latent shared by all coins plus `sqrt(0.5)` times its own, each drawn as
    PZ1's AR(1) pair with PZ1's mix, so the readings and positions are correlated across coins. The reading is formed
    from the latent as in the plain kind. The scale of bar k and coin i is `c * SIGMA * (0.5 + abs(signal[k - 2, i]))`
    (bars 0 and 1 use bar 0), with `c` one constant per panel that makes the mean of the squared scale over all
    coin-bars `SIGMA**2`. The log return is `s * (sqrt(0.5) * f[k] + sqrt(0.5) * e[k, i]) - s**2 / 2`. The null holds
    by symmetry: one sign flip of every latent maps a reading x to 3 - x, leaves the scale and so the prices unchanged
    and turns the position into its mirror, while the signs of `f` and `e` are independent of every latent.

    # CHOICE: the price path, the bar frames, the funding frames and the metrics frames are written again here from
    # `cpz1.make_panel` (the helpers `cpz1._latent` and `cpz1._bar_frame` are called, not copied), since that function
    # draws its own noise and cannot take the coupled return.
    """
    _check_days(days)
    symbols = dr1.COINS
    n = len(symbols)
    bars = days * cpz1.BARS_PER_DAY
    n_funding = days * 3 + 1
    expected_shapes = {
        "zs0": (zs0, (1,)),
        "etas": (etas, (bars, 1)),
        "us0": (us0, (1,)),
        "nus": (nus, (bars, 1)),
        "z0": (z0, (n,)),
        "eta": (eta, (bars, n)),
        "u0": (u0, (n,)),
        "nu": (nu, (bars, n)),
        "f": (f, (bars,)),
        "e": (e, (bars, n)),
        "fr": (fr, (n_funding, n)),
    }
    for name, (array, shape) in expected_shapes.items():
        if np.shape(array) != shape:
            raise ValueError(f"{name} has shape {np.shape(array)}, expected {shape}")

    shared = cpz1.MIX_1 * cpz1._latent(zs0, etas, cpz1.PHI_1) + cpz1.MIX_U * cpz1._latent(us0, nus, cpz1.PHI_U)
    own = cpz1.MIX_1 * cpz1._latent(z0, eta, cpz1.PHI_1) + cpz1.MIX_U * cpz1._latent(u0, nu, cpz1.PHI_U)
    latent = SQRT_HALF * shared + SQRT_HALF * own
    signal = np.tanh(latent)
    reading = cpz1.RATIO_CENTRE + cpz1.RATIO_HALF * signal

    raw = np.empty_like(signal)
    raw[SCALE_LAG_BARS:] = SCALE_FLOOR + np.abs(signal[:-SCALE_LAG_BARS])
    raw[:SCALE_LAG_BARS] = SCALE_FLOOR + np.abs(signal[0])
    c = 1.0 / math.sqrt(float(np.mean(raw**2)))
    scale = c * cpz1.SIGMA * raw
    log_return = scale * (SQRT_HALF * f[:, None] + SQRT_HALF * e) - scale**2 / 2.0

    factors = np.exp(log_return)
    path = np.empty((bars + 1, n), dtype=np.float64)
    path[0] = cpz1.START_PRICE
    for k in range(bars):
        path[k + 1] = path[k] * factors[k]
    opens = path[:bars]
    closes = path[1:]

    first_open = pz1_reading.FIRST_OPEN_MS
    open_time = first_open + np.arange(bars, dtype=np.int64) * cpz1.BAR_MS
    row_time = open_time + cpz1.ROW_OFFSET_MS
    funding_time = first_open + np.arange(n_funding, dtype=np.int64) * cpz1.FUNDING_STEP_MS
    frames: dict[str, pd.DataFrame] = {}
    funding: dict[str, pd.DataFrame] = {}
    metrics: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(symbols):
        frames[symbol] = cpz1._bar_frame(open_time, opens[:, i], closes[:, i])
        funding[symbol] = pd.DataFrame(
            {
                "time": funding_time,
                "rate": cpz1.FUNDING_MEAN + cpz1.FUNDING_SD * fr[:, i],
                "intervalHours": np.full(n_funding, 8.0),
            }
        )
        metrics[symbol] = pd.DataFrame({"time": row_time, pz1_reading.COLUMN: np.ascontiguousarray(reading[:, i])})
    synth = cpz1.SynthPanel(
        seed=seed,
        stream=KIND_COUPLED,
        panel=panel,
        beta=0.0,
        days=days,
        symbols=tuple(symbols),
        eps=e,
        latent=latent,
        signal=signal,
        reading=reading,
        frames_4h=frames,
        funding=funding,
        metrics=metrics,
    )
    return synth, CoupledParts(shared=shared, f=f, scale=scale, c=c)


def make_coupled_panel(seed: int, panel: int, days: int = DAYS) -> cpz1.SynthPanel:
    """The coupled panel of `(seed, panel)`, from one generator `default_rng([seed, KIND_COUPLED, panel])`.

    The draws come in a fixed order, each in one call: the shared latent's two AR(1) parts (`zs0`, `etas`, `us0`,
    `nus`), each coin's own two parts as `cpz1.make_panel` draws them (`z0`, `eta`, `u0`, `nu`), the common return
    factor `f`, each coin's return noise `e`, and the funding draws `fr`. Then `coupled_from_draws` builds the panel.

    # CHOICE: the function returns the panel alone, as `cpz1.make_panel` does, so that it stands where that function
    # stands in every read. The brief says it "returns `coupled_from_draws(...)`", a pair, and the second part (the
    # shared latent, the factor, the scale and `c`) is reached by calling `coupled_from_draws` on the same arrays.
    """
    _check_days(days)
    n = len(dr1.COINS)
    bars = days * cpz1.BARS_PER_DAY
    n_funding = days * 3 + 1
    rng = np.random.default_rng([seed, KIND_COUPLED, panel])
    zs0 = rng.standard_normal(1)
    etas = rng.standard_normal((bars, 1))
    us0 = rng.standard_normal(1)
    nus = rng.standard_normal((bars, 1))
    z0 = rng.standard_normal(n)
    eta = rng.standard_normal((bars, n))
    u0 = rng.standard_normal(n)
    nu = rng.standard_normal((bars, n))
    f = rng.standard_normal(bars)
    e = rng.standard_normal((bars, n))
    fr = rng.standard_normal((n_funding, n))
    synth, _parts = coupled_from_draws(seed, panel, days, zs0, etas, us0, nus, z0, eta, u0, nu, f, e, fr)
    return synth


# 2. One draw and one panel


def check_lines() -> tuple[pm1.LineSpec, ...]:
    """The check's two lines, delay 0 and delay 1, looked up by id in the study's `line_specs()` at call time."""
    by_id = {spec.line_id: spec for spec in pm1.line_specs()}
    return by_id[CHECK_D0], by_id[CHECK_D1]


def check_draw(
    frames: Mapping[str, pd.DataFrame],
    z_by_line: Mapping[str, np.ndarray],
    bands: Mapping[str, float],
    slippage: Sequence[float],
    *,
    first_open_ms: int,
    end_ms: int,
    real_open_ms: np.ndarray,
    symbols: Sequence[str],
    rng: np.random.Generator,
) -> dict[str, float]:
    """One block-shuffle draw on a synthetic panel: the figure of every line, by line id.

    # CHOICE: a copy of the block branch of `pm1.surrogate_panel` and of `pm1.surrogate_draw` that takes the generator
    # as an argument, since the study's own builds its stream from `pm1.draw_stream` and so cannot take the check's
    # stream (the precedent is `calibrate_t1.draw_frames`). The same two functions, the same block length and the
    # default `from_idx`, the panel rebuilt in the order of `symbols` and checked against the real grid, the book of
    # every line re-run with the line's REAL z and no funding, and the figure read by the study's `line_figure`. A test
    # ties the copy to the study's function on a stream the study can take.
    """
    drawn, _usage = surrogates.joint_surrogates(dict(frames), pm1.LENGTH_MS, pm1.BLOCK_LEN, rng)
    ordered = {symbol: drawn[symbol] for symbol in symbols}
    panel = dr1.build_panel(ordered, pm1.LENGTH_MS, first_open_ms, end_ms)
    if not np.array_equal(panel.open_ms, real_open_ms):
        raise RuntimeError("the grid of a draw is not the real grid")
    figures: dict[str, float] = {}
    for line_id, z_line in z_by_line.items():
        book = dr2_book.run_book(
            panel.open_ms,
            panel.opens,
            panel.closes,
            z_line,
            panel.symbols,
            slippage,
            {},
            pm1.LENGTH_MS,
            bands[line_id],
        )
        figures[line_id] = pm1.line_figure(panel, book, slippage).figure
    return figures


@dataclass(frozen=True, eq=False)
class PreparedPanel:
    """What a read needs once per panel: the bar panel, the REAL z and band of each line, the slippage by coin and the
    frames the draws shuffle."""

    panel: dr1.Panel
    z_by_line: dict[str, np.ndarray]
    bands: dict[str, float]
    slippage: tuple[float, ...]
    frames: dict[str, pd.DataFrame]


def cut_frames(synth: cpz1.SynthPanel) -> dict[str, pd.DataFrame]:
    """The frames the draws shuffle, in the order of the panel's symbols.

    Each coin's bars cut as `pm1.draw_frames` cuts them: the rows with `FIRST_OPEN_MS <= openTime` and
    `openTime + LENGTH_MS <= synth.end_ms`, with every row that `t1_bars.bad_range_mask` marks dropped.

    # CHOICE: the cut is written again here, because `pm1.draw_frames` reads a market object and the span's end from
    # `pz1_reading.END_MS`, and a synthetic panel has its own end.
    """
    out: dict[str, pd.DataFrame] = {}
    for symbol in synth.symbols:
        frame = synth.frames_4h[symbol]
        times = frame["openTime"].to_numpy(dtype=np.int64)
        keep = (times >= pz1_reading.FIRST_OPEN_MS) & (times + pm1.LENGTH_MS <= synth.end_ms)
        cut = frame.loc[keep]
        out[symbol] = cut.loc[~t1_bars.bad_range_mask(cut)].reset_index(drop=True)
    return out


def prepare_panel(synth: cpz1.SynthPanel, lines: Sequence[pm1.LineSpec]) -> PreparedPanel:
    """The bar panel of a synthetic panel, its readings through `cpz1._panel_readings`, the REAL z of each line (the z
    of its window, shifted one bar by `pm1.delay_z` on a delay-1 line), the slippage by coin and the frames to shuffle.

    A RuntimeError is raised unless the panel built from the frames has the real panel's opens and closes.

    # CHOICE: one helper shared by `read_panel` and the timing run, so that the seconds of building a panel are the
    # seconds of the work a read does. The z is made once per window and the lines share it.
    """
    if not lines:
        raise ValueError("lines is empty")
    if len({spec.line_id for spec in lines}) != len(lines):
        raise ValueError("the line ids are not distinct")
    panel = dr1.build_panel(synth.frames_4h, pm1.LENGTH_MS, pz1_reading.FIRST_OPEN_MS, synth.end_ms)
    readings = cpz1._panel_readings(synth, panel)
    has = np.isfinite(panel.opens)
    z_by_window = {window: pz1.window_z(window, panel, readings) for window in sorted({s.window for s in lines})}
    z_by_line: dict[str, np.ndarray] = {}
    for spec in lines:
        z = z_by_window[spec.window]
        if spec.delay == 0:
            z_by_line[spec.line_id] = z
        elif spec.delay == 1:
            z_by_line[spec.line_id] = pm1.delay_z(z, has)
        else:
            raise ValueError(f"{spec.line_id}: the delay must be 0 or 1")
    bands = {spec.line_id: spec.band for spec in lines}
    slippage = tuple(r4_costs.coin_slippage_bps(symbol) for symbol in panel.symbols)
    frames = cut_frames(synth)
    rebuilt = dr1.build_panel(frames, pm1.LENGTH_MS, pz1_reading.FIRST_OPEN_MS, synth.end_ms)
    if not (
        np.array_equal(rebuilt.opens, panel.opens, equal_nan=True)
        and np.array_equal(rebuilt.closes, panel.closes, equal_nan=True)
    ):
        raise RuntimeError("the frames the draws shuffle are not the bars the real pass scores")
    return PreparedPanel(panel=panel, z_by_line=z_by_line, bands=bands, slippage=slippage, frames=frames)


def real_book(prepared: PreparedPanel, line_id: str) -> dr2_book.BookResult:
    """The book of one line on the real (synthetic) panel with its REAL z and no funding."""
    panel = prepared.panel
    return dr2_book.run_book(
        panel.open_ms,
        panel.opens,
        panel.closes,
        prepared.z_by_line[line_id],
        panel.symbols,
        prepared.slippage,
        {},
        pm1.LENGTH_MS,
        prepared.bands[line_id],
    )


def real_pass(prepared: PreparedPanel, line_id: str) -> pm1.LineFigure:
    """The study's tested figure of one line's real book."""
    return pm1.line_figure(prepared.panel, real_book(prepared, line_id), prepared.slippage)


@dataclass(frozen=True)
class LineRead:
    """One line on one panel: the real figure, its fills and coin-bars, its p against the registered null and the
    figures of the draws in draw order."""

    line_id: str
    figure: float
    fills: int
    coin_bars: int
    p: float
    draw_figures: tuple[float, ...]


@dataclass(frozen=True)
class PanelRead:
    """One panel read: its kind code, its index and a `LineRead` per line in the order of the lines."""

    kind: int
    panel: int
    lines: tuple[LineRead, ...]

    def line(self, line_id: str) -> LineRead:
        for entry in self.lines:
            if entry.line_id == line_id:
                return entry
        raise KeyError(line_id)


def read_panel(
    synth: cpz1.SynthPanel,
    lines: Sequence[pm1.LineSpec],
    *,
    seed: int,
    kind: int,
    panel_index: int,
    draws: int,
) -> PanelRead:
    """One panel through the study's own path: the real figure of every line, `draws` block draws shared by the lines,
    and each line's p against its draws by `r4.stats.p_value`.

    Draw `d` runs on `default_rng([seed, DRAW_CODE, kind, panel_index, d])`. No funding enters a figure.
    """
    if draws < 1:
        raise ValueError("draws must be at least 1")
    prepared = prepare_panel(synth, lines)
    panel = prepared.panel
    real = {spec.line_id: real_pass(prepared, spec.line_id) for spec in lines}
    figures: dict[str, list[float]] = {spec.line_id: [] for spec in lines}
    for d in range(draws):
        rng = np.random.default_rng([seed, DRAW_CODE, kind, panel_index, d])
        drawn = check_draw(
            prepared.frames,
            prepared.z_by_line,
            prepared.bands,
            prepared.slippage,
            first_open_ms=pz1_reading.FIRST_OPEN_MS,
            end_ms=synth.end_ms,
            real_open_ms=panel.open_ms,
            symbols=panel.symbols,
            rng=rng,
        )
        for line_id, figure in drawn.items():
            figures[line_id].append(figure)
    reads = []
    for spec in lines:
        scored = real[spec.line_id]
        reads.append(
            LineRead(
                line_id=spec.line_id,
                figure=scored.figure,
                fills=scored.fills,
                coin_bars=scored.coin_bars,
                p=float(r4_stats.p_value(scored.figure, figures[spec.line_id])),
                draw_figures=tuple(figures[spec.line_id]),
            )
        )
    return PanelRead(kind=kind, panel=panel_index, lines=tuple(reads))


# 3. The tasks and the workers


@dataclass(frozen=True)
class PanelTask:
    """One panel to make and read. Every value a worker needs is here, so a worker reads no module constant that a
    test could patch: the seed, the kind, the panel index, the days, the draw count, the lines with their bands and the
    fitted beta (0.0 for a null kind)."""

    kind: int
    panel_index: int
    seed: int
    days: int
    draws: int
    lines: tuple[pm1.LineSpec, ...]
    beta: float


def _make_synth(task: PanelTask) -> cpz1.SynthPanel:
    if task.kind == KIND_PLAIN:
        return cpz1.make_panel(task.seed, KIND_PLAIN, task.panel_index, 0.0, task.days)
    if task.kind == KIND_COUPLED:
        return make_coupled_panel(task.seed, task.panel_index, task.days)
    if task.kind == KIND_PLANTED:
        return cpz1.make_panel(task.seed, KIND_PLANTED, task.panel_index, task.beta, task.days)
    raise ValueError(f"unknown kind code {task.kind!r}")


def _run_task(task: PanelTask) -> PanelRead:
    synth = _make_synth(task)
    return read_panel(synth, task.lines, seed=task.seed, kind=task.kind, panel_index=task.panel_index, draws=task.draws)


def worker_count() -> int:
    """The number of worker processes: the variable `PM1_CHECK_WORKERS` (a positive integer without a sign or a leading
    zero, at most `MAX_WORKERS`), default 1. Anything else is a ValueError. No result depends on it.

    # CHOICE: `pm1.worker_count` written again for this module's own variable, since the study's reads `PM1_WORKERS`.
    """
    raw = os.environ.get(WORKERS_ENV)
    if raw is None:
        return 1
    if not _WORKERS_RE.fullmatch(raw):
        raise ValueError(f"{WORKERS_ENV} must be a positive integer, got {raw!r}")
    count = int(raw)
    if count > MAX_WORKERS:
        raise ValueError(f"{WORKERS_ENV} must be at most {MAX_WORKERS}, got {count}")
    return count


def _run_tasks(tasks: Sequence[PanelTask], workers: int, label: str, started: float) -> list[PanelRead]:
    """Every task in the given order, on this process (`workers` 1) or on a spawn pool. The results keep the order of
    the tasks, and one progress line is printed per `PROGRESS_EVERY` panels (a count and the seconds, no figure).

    # CHOICE: a pool per batch, so that the fit and the validation of beta, which run in the parent between the null
    # panels and the planted panels, never share a pool with them. Spawn, not fork, as `pm1.run_draws`.
    """
    reads: list[PanelRead] = []
    if workers == 1:
        for task in tasks:
            reads.append(_run_task(task))
            cpz1._progress(label, len(reads), len(tasks), started)
        return reads
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        for read in pool.map(_run_task, tasks):
            reads.append(read)
            cpz1._progress(label, len(reads), len(tasks), started)
    return reads


# 4. The verdict (pure)


def verdict(
    pair_counts: Mapping[Any, int],
    null_empty: int,
    calibrated: bool,
    planted_count: int | None,
    planted_empty: int,
    n_null: int,
) -> str:
    """The first line that applies (R10 of build brief 61b):

    1. FAIL if any of the four (kind, line) pairs has more than `MAX_P_COUNT[n_null]` panels with `p <= P_LEVEL`.
    2. EMPTY BOOK if any (null panel, line) entry has a real book with no fill (`null_empty` counts the entries).
    3. GENERATOR NOT CALIBRATED if the generator is not calibrated.
    4. EMPTY BOOK if any planted panel's real delay-0 book has no fill (`planted_empty` counts the panels).
    5. FAIL if fewer than `MIN_PLANTED` planted panels have `p <= P_LEVEL`.
    6. PASS.

    `planted_count` is None (and `planted_empty` 0) when the generator is not calibrated. A calibrated generator without
    a planted count is a ValueError, checked after line 3 and before line 4. `MAX_P_COUNT` and `MIN_PLANTED` are read at
    call time. A panel whose real book never fills has figure 0.0 and draws of 0.0, so its p is 1 and it can never
    count, which would bias a null part toward passing: that is why an empty book stops the check.

    # CHOICE: `pair_counts` is a mapping from a pair key to its count (the run uses `(kind name, line id)`), and only
    # its values are read here.
    """
    limit = MAX_P_COUNT[n_null]
    if any(count > limit for count in pair_counts.values()):
        return VERDICT_FAIL
    if null_empty > 0:
        return VERDICT_EMPTY_BOOK
    if not calibrated:
        return VERDICT_NOT_CALIBRATED
    if planted_count is None:
        raise ValueError("a calibrated generator needs the planted count")
    if planted_empty > 0:
        return VERDICT_EMPTY_BOOK
    if planted_count < MIN_PLANTED:
        return VERDICT_FAIL
    return VERDICT_PASS


def exit_code(verdict_text: str) -> int:
    """0 PASS, 1 FAIL, 3 GENERATOR NOT CALIBRATED, 4 EMPTY BOOK (a refusal is `EXIT_REFUSED`, 2)."""
    return EXIT_CODES[verdict_text]


# 5. The run


def constants() -> dict[str, Any]:
    """Every constant of the brief and the `calibrate_pz1` constants this module uses, for the result file."""
    return {
        "CHECK_SEED": CHECK_SEED,
        "TIMING_SEED": TIMING_SEED,
        "DAYS": DAYS,
        "DRAWS": DRAWS,
        "CHECK_D0": CHECK_D0,
        "CHECK_D1": CHECK_D1,
        "KIND_PLAIN": KIND_PLAIN,
        "KIND_COUPLED": KIND_COUPLED,
        "KIND_PLANTED": KIND_PLANTED,
        "KIND_FIT": KIND_FIT,
        "KIND_VALIDATE": KIND_VALIDATE,
        "DRAW_CODE": DRAW_CODE,
        "MAX_P_COUNT": dict(MAX_P_COUNT),
        "SIZE_NOTES": dict(SIZE_NOTES),
        "N_PLANTED": N_PLANTED,
        "MIN_PLANTED": MIN_PLANTED,
        "P_LEVEL": P_LEVEL,
        "N_FIT": N_FIT,
        "N_VALIDATE": N_VALIDATE,
        "TIMING_DRAWS": TIMING_DRAWS,
        "WORKERS_ENV": WORKERS_ENV,
        "MAX_WORKERS": MAX_WORKERS,
        "CHECK_FILE": CHECK_FILE,
        "TIMING_FILE": TIMING_FILE,
        "MARK": MARK,
        "TIMING_MARK": TIMING_MARK,
        "EXIT_CODES": dict(EXIT_CODES),
        "EXIT_REFUSED": EXIT_REFUSED,
        "BARS_PER_DAY": cpz1.BARS_PER_DAY,
        "SIGMA": cpz1.SIGMA,
        "PHI_1": cpz1.PHI_1,
        "PHI_U": cpz1.PHI_U,
        "MIX_1": cpz1.MIX_1,
        "MIX_U": cpz1.MIX_U,
        "RATIO_CENTRE": cpz1.RATIO_CENTRE,
        "RATIO_HALF": cpz1.RATIO_HALF,
        "FUNDING_MEAN": cpz1.FUNDING_MEAN,
        "FUNDING_SD": cpz1.FUNDING_SD,
        "START_PRICE": cpz1.START_PRICE,
        "TARGET_SHARPE": cpz1.TARGET_SHARPE,
        "FIT_TOLERANCE": cpz1.FIT_TOLERANCE,
        "VALIDATE_LOW": cpz1.VALIDATE_LOW,
        "VALIDATE_HIGH": cpz1.VALIDATE_HIGH,
        "BETA_FIRST": cpz1.BETA_FIRST,
        "MAX_EVALUATIONS": cpz1.MAX_EVALUATIONS,
        "PLANT_LAG_BARS": cpz1.PLANT_LAG_BARS,
        "BAR_MS": cpz1.BAR_MS,
        "DAY_MS": cpz1.DAY_MS,
        "FUNDING_STEP_MS": cpz1.FUNDING_STEP_MS,
        "ROW_OFFSET_MS": cpz1.ROW_OFFSET_MS,
        "PLANTED_CELL": cpz1.PLANTED_CELL,
        "SCALE_FLOOR": SCALE_FLOOR,
        "SCALE_LAG_BARS": SCALE_LAG_BARS,
    }


def _panel_record(read: PanelRead) -> dict[str, Any]:
    """The record of a panel in the result file: per line the real figure, fills, coin-bars and p. No draw figure."""
    return {
        "kind": KIND_NAMES[read.kind],
        "panel": read.panel,
        "lines": {
            entry.line_id: {
                "figure": entry.figure,
                "fills": entry.fills,
                "coinBars": entry.coin_bars,
                "p": entry.p,
            }
            for entry in read.lines
        },
    }


def run_check(
    out_dir: str | Path,
    *,
    seed: int,
    n_null: int,
    days: int = DAYS,
    draws: int = DRAWS,
    n_planted: int = N_PLANTED,
    n_fit: int = N_FIT,
    n_validate: int = N_VALIDATE,
    workers: int = 1,
) -> dict[str, Any]:
    """The check, in order: (a) for each panel index k, the plain panel k and then the coupled panel k, both lines each,
    (b) the fit of beta and its validation, in this process, (c) if the generator is calibrated, the planted panels on
    the delay-0 line only, then the verdict. Writes `pm1-check.json` into `out_dir` once, at the end, and returns the
    same record.

    `n_null` must be a key of `MAX_P_COUNT`, read at call time (else ValueError). The panels are tasks of a spawn pool
    when `workers` is above 1, in a fixed task order, and no figure depends on the worker count.

    # CHOICE: the folder is created only after `n_null` and `workers` are accepted, and a folder that exists and is not
    # empty is refused with `cpz1.CheckError`, as `cpz1.run_check` does.
    # CHOICE: the record has the keys of `RESULT_KEYS`: `pairs` holds one entry per (kind, line) pair in the order
    # plain d0, plain d1, coupled d0, coupled d1 with its count, bound and pass flag, `nullPanels` and `plantedPanels`
    # hold one entry per panel in task order with the real figure, fills, coin-bars and p of each line, and
    # `plantedPass` is whether `plantedCount` reaches `MIN_PLANTED` (None when the planted part did not run).
    """
    if n_null not in MAX_P_COUNT:
        raise ValueError(f"n_null must be one of {sorted(MAX_P_COUNT, reverse=True)}, got {n_null!r}")
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("workers must be a positive integer")
    out = cpz1._check_out_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    specs = check_lines()
    delay_zero = specs[:1]

    null_tasks = [
        PanelTask(kind, k, seed, days, draws, specs, 0.0) for k in range(n_null) for kind in (KIND_PLAIN, KIND_COUPLED)
    ]
    null_reads = _run_tasks(null_tasks, workers, "null panels", started)

    evaluation_count = 0

    def evaluate(beta: float) -> float:
        nonlocal evaluation_count
        sharpe = cpz1.pooled_sharpe(
            beta,
            KIND_FIT,
            n_fit,
            seed=seed,
            days=days,
            on_panel=lambda done: cpz1._progress("fit panels", done, n_fit, started),
        )
        evaluation_count += 1
        print(
            f"fit evaluation {evaluation_count} done, {time.monotonic() - started:.0f} s", file=sys.stderr, flush=True
        )
        return sharpe

    fit = cpz1.fit_beta(evaluate)
    validation_sharpe: float | None = None
    if fit.fitted and fit.beta is not None:
        validation_sharpe = cpz1.pooled_sharpe(
            fit.beta,
            KIND_VALIDATE,
            n_validate,
            seed=seed,
            days=days,
            on_panel=lambda done: cpz1._progress("validation panels", done, n_validate, started),
        )
        print(f"validation done, {time.monotonic() - started:.0f} s", file=sys.stderr, flush=True)
    calibrated = cpz1.generator_calibrated(fit, validation_sharpe)

    planted_reads: list[PanelRead] = []
    planted_count: int | None = None
    planted_empty = 0
    if calibrated and fit.beta is not None:
        planted_tasks = [PanelTask(KIND_PLANTED, k, seed, days, draws, delay_zero, fit.beta) for k in range(n_planted)]
        planted_reads = _run_tasks(planted_tasks, workers, "planted panels", started)
        planted_count = sum(1 for read in planted_reads if read.line(CHECK_D0).p <= P_LEVEL)
        planted_empty = sum(1 for read in planted_reads if read.line(CHECK_D0).fills == 0)

    pair_counts: dict[tuple[str, str], int] = {}
    for kind in (KIND_PLAIN, KIND_COUPLED):
        for spec in specs:
            pair_counts[(KIND_NAMES[kind], spec.line_id)] = sum(
                1 for read in null_reads if read.kind == kind and read.line(spec.line_id).p <= P_LEVEL
            )
    null_empty = sum(1 for read in null_reads for entry in read.lines if entry.fills == 0)
    final = verdict(pair_counts, null_empty, calibrated, planted_count, planted_empty, n_null)

    bound = MAX_P_COUNT[n_null]
    result = cpz1._clean(
        {
            "mark": MARK,
            "constants": constants(),
            "seed": seed,
            "nNull": n_null,
            "sizeNote": SIZE_NOTES[n_null],
            "draws": draws,
            "days": days,
            "nPlanted": n_planted,
            "nFit": n_fit,
            "nValidate": n_validate,
            "pairs": [
                {"kind": kind_name, "line": line_id, "count": count, "bound": bound, "pass": count <= bound}
                for (kind_name, line_id), count in pair_counts.items()
            ],
            "nullEmpty": null_empty,
            "plantedCount": planted_count,
            "plantedEmpty": planted_empty,
            "plantedPass": None if planted_count is None else planted_count >= MIN_PLANTED,
            "evaluations": [{"beta": beta, "sharpe": sharpe} for beta, sharpe in fit.evaluations],
            "fitted": fit.fitted,
            "fittedBeta": fit.beta,
            "validationSharpe": validation_sharpe,
            "calibrated": calibrated,
            "verdict": final,
            "nullPanels": [_panel_record(read) for read in null_reads],
            "plantedPanels": [_panel_record(read) for read in planted_reads],
        }
    )
    (out / CHECK_FILE).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


# 6. The timing run


def projected_hours(timings: Mapping[str, float], n_null: int) -> float:
    """The projected hours of the registered check for `n_null` null panels per kind, from the seconds of a timing run.

    hours = ([n_null * (tp_plain + tb + 2 * t_real + D * t_draw2)
    + n_null * (tp_coupled + tb + 2 * t_real + D * t_draw2)
    + N_PLANTED * (tp_plain + tb + t_real + D * t_draw1)] / 6
    + (MAX_EVALUATIONS * N_FIT + N_VALIDATE) * t_pooled) / 3600, with `D = DRAWS`. The fit and the validation are
    counted at their upper bound and serial in the parent.

    # CHOICE: the 6 of the brief's formula (six cores) is `MAX_WORKERS`, read at call time with the other constants.
    """
    t = timings
    plain = n_null * (t["tp_plain"] + t["tb"] + 2 * t["t_real"] + DRAWS * t["t_draw2"])
    coupled = n_null * (t["tp_coupled"] + t["tb"] + 2 * t["t_real"] + DRAWS * t["t_draw2"])
    planted = N_PLANTED * (t["tp_plain"] + t["tb"] + t["t_real"] + DRAWS * t["t_draw1"])
    serial = (cpz1.MAX_EVALUATIONS * N_FIT + N_VALIDATE) * t["t_pooled"]
    return ((plain + coupled + planted) / MAX_WORKERS + serial) / SECONDS_PER_HOUR


def _mean_draw_seconds(
    prepared: PreparedPanel, end_ms: int, line_ids: Sequence[str], *, seed: int, draws: int
) -> float:
    """The mean seconds of one draw of the given lines on the panel of index 0 of the plain kind, over `draws` draws."""
    panel = prepared.panel
    z_by_line = {line_id: prepared.z_by_line[line_id] for line_id in line_ids}
    total = 0.0
    for d in range(draws):
        rng = np.random.default_rng([seed, DRAW_CODE, KIND_PLAIN, 0, d])
        mark = time.perf_counter()
        check_draw(
            prepared.frames,
            z_by_line,
            prepared.bands,
            prepared.slippage,
            first_open_ms=pz1_reading.FIRST_OPEN_MS,
            end_ms=end_ms,
            real_open_ms=panel.open_ms,
            symbols=panel.symbols,
            rng=rng,
        )
        total += time.perf_counter() - mark
    return total / draws


def run_timing(out_dir: str | Path, *, seed: int, days: int = DAYS, draws: int = TIMING_DRAWS) -> dict[str, Any]:
    """Time the parts of the check on panel 0 of `seed`: making a plain and a coupled panel, building the panel with its
    readings and the z of both lines, one real pass of one line, one draw with both lines and with the delay-0 line
    alone (means over `draws` draws of the plain panel) and one panel of `cpz1.pooled_sharpe`. Writes `pm1-timing.json`
    with seconds and the projected hours for each key of `MAX_P_COUNT`, and nothing else: no figure, no p, no Sharpe.

    # CHOICE: the seconds are keyed by the names of the brief (`tp_plain`, `tp_coupled`, `tb`, `t_real`, `t_draw2`,
    # `t_draw1`, `t_pooled`) under `seconds`, and `projectedHours` is keyed by the text of each count (`"100"`, `"50"`).
    """
    if draws < 1:
        raise ValueError("draws must be at least 1")
    out = cpz1._check_out_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    specs = check_lines()
    clock = time.perf_counter

    mark = clock()
    synth = cpz1.make_panel(seed, KIND_PLAIN, 0, 0.0, days)
    tp_plain = clock() - mark

    mark = clock()
    make_coupled_panel(seed, 0, days)
    tp_coupled = clock() - mark

    mark = clock()
    prepared = prepare_panel(synth, specs)
    tb = clock() - mark

    mark = clock()
    real_pass(prepared, specs[0].line_id)
    t_real = clock() - mark

    t_draw2 = _mean_draw_seconds(prepared, synth.end_ms, [spec.line_id for spec in specs], seed=seed, draws=draws)
    t_draw1 = _mean_draw_seconds(prepared, synth.end_ms, [specs[0].line_id], seed=seed, draws=draws)

    mark = clock()
    cpz1.pooled_sharpe(0.0, KIND_FIT, 1, seed=seed, days=days)
    t_pooled = clock() - mark

    seconds = {
        "tp_plain": tp_plain,
        "tp_coupled": tp_coupled,
        "tb": tb,
        "t_real": t_real,
        "t_draw2": t_draw2,
        "t_draw1": t_draw1,
        "t_pooled": t_pooled,
    }
    result = cpz1._clean(
        {
            "mark": TIMING_MARK,
            "timingSeed": seed,
            "days": days,
            "draws": draws,
            "seconds": seconds,
            "projectedHours": {str(n): projected_hours(seconds, n) for n in sorted(MAX_P_COUNT, reverse=True)},
        }
    )
    (out / TIMING_FILE).write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


# 7. The command line


class _Parser(argparse.ArgumentParser):
    """An argument parser whose refusals are `cpz1.CheckError`, so that `main` returns exit 2 and never raises
    SystemExit.

    # CHOICE: the refusals of argparse (a missing option, text for a count, an option the command does not take) are
    # turned into the module's own refusal, so that every refusal has one path and one exit code.
    """

    def error(self, message: str) -> Any:
        raise cpz1.CheckError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m sandbox.calibrate_pm1", allow_abbrev=False)
    parser.add_argument("--out", required=True, help="the output folder, which must not exist or must be empty")
    parser.add_argument(
        "--null-panels",
        type=int,
        default=None,
        metavar="{100,50}",
        help="null panels per kind of the registered check (100, or 50 when the timing run projects over 24 hours)",
    )
    parser.add_argument("--timing", action="store_true", help="a timing run on one panel of the timing seed")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the registered check (exit 0 PASS, 1 FAIL, 3 GENERATOR NOT CALIBRATED, 4 EMPTY BOOK) or the timing run
    (exit 0). A refusal exits 2: an option the command does not take, `--null-panels` missing or not a key of
    `MAX_P_COUNT`, a folder that is not empty, or a `PM1_CHECK_WORKERS` that `worker_count` refuses (before any panel).

    # CHOICE: the verdict is not printed. The file `pm1-check.json` and the exit code carry it, and the brief allows no
    # print besides the progress lines.
    """
    try:
        args = build_parser().parse_args(argv)
        if args.timing and args.null_panels is not None:
            raise cpz1.CheckError("--null-panels is refused with --timing")
        if not args.timing:
            if args.null_panels is None:
                raise cpz1.CheckError("--null-panels is required for the check")
            if args.null_panels not in MAX_P_COUNT:
                raise cpz1.CheckError(f"--null-panels must be one of {sorted(MAX_P_COUNT, reverse=True)}")
        cpz1._check_out_dir(args.out)
        if args.timing:
            run_timing(args.out, seed=TIMING_SEED)
            return 0
        try:
            workers = worker_count()
        except ValueError as exc:
            raise cpz1.CheckError(str(exc)) from exc
        result = run_check(args.out, seed=CHECK_SEED, n_null=args.null_panels, workers=workers)
    except cpz1.CheckError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_REFUSED
    return exit_code(result["verdict"])


if __name__ == "__main__":
    raise SystemExit(main())
