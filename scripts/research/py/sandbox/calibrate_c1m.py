"""The calibration of the two nulls of study C1m, on synthetic panels: the design, its hash, the computation of one
panel and the lines of the verdict. SANDBOX, calibration on synthetic data, no market data read, nothing charged.

The specification is the study brief `briefs/C1m-carry-positioning-draft5.md` ("The registered calibration for C1m",
"Candidates and the stale-score twin", "Funding as an input and as a cost" and "Corrections found at the build
reviews", items 1 to 8) and build brief 31f. The registered seed is `c1m_declaration.CALIBRATION_SEED`. The module reads
no market data and charges nothing. `compute_combo`, `synthetic_inputs` and `compute_view` refuse the registered seed
unless `registered=True`, which only the registered mode of the command sets, with the registered seed itself.

The registered run is one run. Its seed and its design are fixed in code, the registered mode has no seed, panel, draws
or revision option, and it refuses to start in a directory that holds a shard or a result of another run, and a failed
calibration is never rerun with other seeds. (Nothing here stops a run in a second, fresh directory: a second attempt
is visible only in the handover and in the commit, and the owner and the research lead must not allow one.)

Subcommands: `run --mode registered --shard <i>/<n> --out DIR`, `run --mode trial --seed S --panels P ...`,
`merge --out DIR` and `timing --panels N`. A shard holds the Part A arrays, the Part B arrays and the view arrays of its
panels. The merge recomputes every count from the data files, and the seconds of `ComboResult` never enter a data file.

Two parts on the same panels (kinds `independent` and `stressed`, shapes `explore` and `sealed`):

- Part A (112 settings, cost and funding zero): the study's own signal code (`c1m_features.scores_from_daily`, the
  second layer, on synthetic daily values), the stale-score twin, the book, and both nulls.
- Part B (80 settings, synthetic funding carried in the cell and in the twin through `book.funding_arrays`): 16
  placebo settings under each of two funding kinds (level-checked) and 24 `fdelta` settings under each (printed, no
  line).

A view (independent kind, base funding, one setting, a score that is a noisy copy of the next day's funding) is
printed under "View, no line" and never enters the verdict.

Rulings of the build brief (spec correction 8). R1: in Part B under funding kind k the `fdelta` score is computed from
the funding of kind k, the series that is charged. In Part A every `fdelta` score reads the base funding (kind 0) and
nothing is charged. R2: the timing seed is `TIMING_SEED` (20261213), a constant of this module, and a trial run refuses
every seed in `RESERVED_SEEDS`. R3: the daily arrays of the second layer are built directly from the draws and the
funding that is charged enters through `book.funding_arrays` on one frame per coin.

Order of draws for a panel of kind index k (position in `synth.KINDS`), shape index s and panel index p:

1. Main generator `default_rng([seed, k, s, p])`: the panel (`synth.make_panel`), the placebo scores for L = 1 then
   L = 30 (`synth.placebo_scores`), then for b: the innovations `standard_normal((T, N))` then the starting values
   `standard_normal(N)`, then for ln open interest: the steps `standard_normal((T, N))`, then for each ratio in the
   order of `c1m_features.RATIO_COLUMNS`: the innovations then the starting values. Every draw has the full shape
   whatever the coins' lives.
2. Funding generator `default_rng([seed, k, s, p, 1, funding kind])`, one per funding kind: mu `standard_normal(N)`,
   then the x innovations `standard_normal((T, N))`, then the x starting values `standard_normal(N)`.
3. Null generator `default_rng([seed, k, s, p, 2, part index, funding kind])`: one for Part A (part index 0, funding
   kind 0), one for Part B base (1, 0) and one for Part B stressed (1, 1). In each: the block signs first
   (`random((draws, n_blocks)) < 0.5` gives -1) with n_blocks the number of 5-day blocks the panel's days touch, then
   one bootstrap index matrix per distinct series length of at least `book.MIN_STAT_DAYS` among the settings of that
   part and funding kind, in ascending order of length (`book.bootstrap_indices_fast`, mean block 5).
4. View panel (independent kind, panel index below 500): one generator `default_rng([seed, 9, s, p])`: the panel, the
   base funding (mu, x innovations, x starting values), the score noise `standard_normal((T, N))`, the block signs,
   the bootstrap indices.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import resource
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import book, c1m_declaration, calibrate_x1, synth
from sandbox.c1m_declaration import C1mCell
from sandbox.c1m_features import RATIO_COLUMNS, DailyInputs, Scores, scores_from_daily, signal_matrix
from sandbox.calibrate_x1 import (
    ENVIRONMENT_KEYS,
    JOINT_NAME,
    LEVELS,
    LINES,
    MEAN_BLOCK,
    MEAN_T_BOUND,
    MEAN_T_NAME,
    NO_FIGURE_LINE,
    NO_FIGURE_NAME,
    NULL_NAMES,
    NULLS,
    PRINTED_NO_LINE,
    REGISTERED_DRAWS,
    REGISTERED_PANELS,
    SHARD_NPZ_RE,
    SHARD_RE,
    TOLERANCE,
    TRIAL_BANNER,
    VIEW_PANELS,
    CalibrationError,
    code_digest,
    combo_index,
    combos,
    count_at_most,
    environment,
    expected_panels,
    parse_shard_spec,
    scaled_line,
    shard_paths,
    view_total,
)
from sandbox.runner import REVISION_FILE, RunnerError, read_commit

CALIBRATION_SEED = c1m_declaration.CALIBRATION_SEED
# R2: X1's rule "registered seed plus one" would be C1m's module seed 20261211, so the timing seed is its own constant.
TIMING_SEED = 20_261_213
JOINT_LINE = calibrate_x1.JOINT_LINE
GROSS_JOINT_LINE = calibrate_x1.STRESSED_REAL_JOINT_LINE
# CHOICE: X1's banner has no study name, the brief asks for X1's banner "with the study's name".
BANNER = "SANDBOX, calibration of study C1m on synthetic data, no market data read, nothing charged"
VIEW_TITLE = calibrate_x1.VIEW_TITLE
STUDY = "c1m-calibration"
SCOPE_RULE = (
    "Part A level-checked: kind independent, or kind stressed and the signal is not oipx; "
    "Part A gross-checked: kind stressed and the signal is oipx; "
    "Part B level-checked: the placebo settings under both funding kinds in both kinds; "
    "Part B fdelta settings and the view are printed with no line; "
    "a panel with no figure counts as no rejection"
)
if (REGISTERED_PANELS, VIEW_PANELS, REGISTERED_DRAWS, MEAN_BLOCK) != (3_000, 500, 500, 5.0):
    raise RuntimeError("the registered panels, view panels, draws and mean block are those of the specification")
if LEVELS != (0.01, 0.05) or LINES != {0.01: 74, 0.05: 285}:
    raise RuntimeError("the levels and their lines are those of the specification")
if (JOINT_LINE, GROSS_JOINT_LINE, MEAN_T_BOUND, NO_FIGURE_LINE) != (51, 90, 0.40, 300):
    raise RuntimeError(
        "the joint line, gross joint line, mean t bound and no-figure line are those of the specification"
    )

KINDS = synth.KINDS
SHAPES = synth.SHAPES
SEALED_INDEX = SHAPES.index("sealed")
N_COMBOS = len(KINDS) * len(SHAPES)
PART_A = "A"
PART_B = "B"
PLACEBO_LS = (1, 30)
PLACEBO = "placebo"
BPS = 1e-4
LOOKBACKS = (1, 7, 30)

# 1. The synthetic inputs (the gate's choices, all in the design)


@dataclass(frozen=True)
class Ar1:
    """AR(1) with coefficient `coefficient`, stationary mean `mean` and stationary standard deviation `sd`."""

    coefficient: float
    mean: float
    sd: float


@dataclass(frozen=True)
class FundingKind:
    """One kind of synthetic funding: the daily rate f(d) = mu_i + x_i(d), in basis points of a day (1 bps is 1e-4).

    mu_i is normal with mean `mu_mean_bps` and standard deviation `mu_sd_bps`, x_i is an AR(1) with coefficient
    `x_coefficient`, mean 0 and stationary standard deviation `x_sd_bps`.
    """

    name: str
    mu_mean_bps: float
    mu_sd_bps: float
    x_coefficient: float
    x_sd_bps: float


B_PROCESS = Ar1(0.9, 0.0, 0.003)
OI_START_LOG = 13.8
OI_STEP_SD = 0.05
RATIO_PROCESSES: Mapping[str, Ar1] = MappingProxyType(
    {
        "topTraderPositionRatio": Ar1(0.9, 0.0, 0.3),
        "globalAccountRatio": Ar1(0.9, 0.0, 0.3),
        "takerLongShortRatio": Ar1(0.3, 0.0, 0.1),
    }
)
FUNDING_KINDS = (
    FundingKind("base", 3.0, 3.0, 0.97, 3.0),
    FundingKind("stressed", 3.0, 10.0, 0.97, 30.0),
)
SETTLEMENT_OFFSETS_MS = (0, 8 * 3_600_000, 16 * 3_600_000)
SETTLEMENTS_PER_DAY = len(SETTLEMENT_OFFSETS_MS)
INTERVAL_HOURS = 8.0
VIEW_CORRELATION = 0.5
VIEW_SETTING = {"L": 1, "H": 1, "U": 100, "weights": "q5", "direction": "mom", "delay": 0}
VIEW_STREAM_CODE = 9
if tuple(RATIO_PROCESSES) != RATIO_COLUMNS:
    raise RuntimeError("the ratio processes must follow the order of c1m_features.RATIO_COLUMNS")


def ar1_matrix(rng: np.random.Generator, t_len: int, first: np.ndarray, process: Ar1) -> np.ndarray:
    """A (T, N) AR(1) per coin: the innovations `standard_normal((T, N))` first, then the starting values
    `standard_normal(N)`.

    On the coin's first day `first[i]` the value is the mean plus `sd` times the starting value and the innovation of
    that row is not used. After that x(d) = phi x(d - 1) + sd sqrt(1 - phi^2) z(d). Values before the first day are
    not meaningful (the caller masks them).
    """
    n = len(first)
    innovations = rng.standard_normal((t_len, n))
    starting = rng.standard_normal(n)
    phi = process.coefficient
    step = process.sd * math.sqrt(1.0 - phi * phi)
    out = np.empty((t_len, n))
    cur = np.zeros(n)
    for t in range(t_len):
        cur = np.where(first == t, process.sd * starting, phi * cur + step * innovations[t])
        out[t] = cur
    return process.mean + out


def log_walk_matrix(
    rng: np.random.Generator, t_len: int, first: np.ndarray, start: float, step_sd: float
) -> np.ndarray:
    """A (T, N) random walk per coin: the steps `standard_normal((T, N))`, exactly `start` on the coin's first day, the
    step of that row not used, each later day adding `step_sd` times its step."""
    # CHOICE: the walk is a cumulative sum of the masked steps (`start + cumsum`), not a day-by-day loop. The two differ
    # only in the rounding of the sum.
    steps = rng.standard_normal((t_len, len(first)))
    day = np.arange(t_len)[:, None]
    return start + np.cumsum(np.where(day > first[None, :], step_sd * steps, 0.0), axis=0)


def funding_matrix(rng: np.random.Generator, t_len: int, first: np.ndarray, kind: FundingKind) -> np.ndarray:
    """A (T, N) daily funding rate f(d) = mu_i + x_i(d) (a rate on notional per day): mu `standard_normal(N)` first,
    then x as `ar1_matrix` draws it (innovations, then starting values)."""
    mu = (kind.mu_mean_bps + kind.mu_sd_bps * rng.standard_normal(len(first))) * BPS
    x = ar1_matrix(rng, t_len, first, Ar1(kind.x_coefficient, 0.0, kind.x_sd_bps * BPS))
    return mu[None, :] + x


def settlement_sum(daily_rate: np.ndarray) -> np.ndarray:
    """The sum of a day's three settlements, each a third of the day's rate, added in stamp order (00:00, 08:00,
    16:00)."""
    third = daily_rate / SETTLEMENTS_PER_DAY
    return (third + third) + third


@dataclass(frozen=True, eq=False)
class SyntheticInputs:
    """The synthetic daily inputs of one panel.

    `sp` is the synthetic panel, `bar[d, i]` is true on the days the coin has a bar (`start <= d < end`). `placebo`
    holds the placebo scores of L = 1 and L = 30. `b`, `ln_oi`, `ln_ratio` (per ratio column) and `f_daily` (per funding
    kind) hold the drawn values on the days the coin has a bar and NaN elsewhere. `daily[k]` is the `DailyInputs` of
    the second layer with the funding of kind k (the two differ in `funding_sum` only).
    """

    sp: synth.SynthPanel
    bar: np.ndarray
    placebo: Mapping[int, np.ndarray]
    b: np.ndarray
    ln_oi: np.ndarray
    ln_ratio: Mapping[str, np.ndarray]
    f_daily: tuple[np.ndarray, ...]
    daily: tuple[DailyInputs, ...]


def _check_seed(seed: int, registered: bool) -> None:
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")


def bar_mask(sp: synth.SynthPanel) -> np.ndarray:
    """True on the days a coin has a bar: `start <= d < end`."""
    t_len = sp.panel.open.shape[0]
    day = np.arange(t_len)[:, None]
    return (day >= sp.start[None, :]) & (day < sp.end[None, :])


def synthetic_inputs(
    seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False
) -> SyntheticInputs:
    """The panel and every synthetic input of one panel index, drawn in the order of the module docstring."""
    _check_seed(seed, registered)
    kind, shape = KINDS[kind_index], SHAPES[shape_index]
    rng = np.random.default_rng([seed, kind_index, shape_index, panel_index])
    sp = synth.make_panel(rng, kind, shape)
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in PLACEBO_LS}
    t_len, n = sp.panel.open.shape
    bar = bar_mask(sp)
    nan = np.full((t_len, n), np.nan)
    b = np.where(bar, ar1_matrix(rng, t_len, sp.start, B_PROCESS), nan)
    ln_oi = np.where(bar, log_walk_matrix(rng, t_len, sp.start, OI_START_LOG, OI_STEP_SD), nan)
    ln_ratio = {
        column: np.where(bar, ar1_matrix(rng, t_len, sp.start, RATIO_PROCESSES[column]), nan)
        for column in RATIO_COLUMNS
    }
    f_daily = []
    for k, funding in enumerate(FUNDING_KINDS):
        frng = np.random.default_rng([seed, kind_index, shape_index, panel_index, 1, k])
        f_daily.append(np.where(bar, funding_matrix(frng, t_len, sp.start, funding), nan))
    panel = sp.panel
    rows = c1m_declaration.METRICS_ROWS_PER_DAY
    common: dict[str, Any] = {
        "panel": panel,
        "spot_close": np.where(bar, panel.close * np.exp(-b), np.nan),
        "multiplier": np.ones(n, dtype=np.float64),
        "oi": np.where(bar, np.exp(ln_oi), np.nan),
        "lnsum": {c: np.where(bar, rows * ln_ratio[c], 0.0) for c in RATIO_COLUMNS},
        "lncount": {c: np.where(bar, rows, 0).astype(np.int64) for c in RATIO_COLUMNS},
        # CHOICE: `funding_ok` is True on the days the coin has a bar and False elsewhere (brief 31f, item g of the
        # corrections). `funding_daily` gives True outside a life instead, except on the first day after the life of a
        # coin that ends before the panel's last day; layer 2 reads the flag on bar days only, so the scores are equal.
        "funding_ok": bar.copy(),
    }
    daily = tuple(DailyInputs(funding_sum=np.where(bar, settlement_sum(f), 0.0), **common) for f in f_daily)
    return SyntheticInputs(
        sp=sp,
        bar=bar,
        placebo=MappingProxyType(placebo),
        b=b,
        ln_oi=ln_oi,
        ln_ratio=MappingProxyType(ln_ratio),
        f_daily=tuple(f_daily),
        daily=daily,
    )


def funding_frames(panel: book.Panel, bar: np.ndarray, f_daily: np.ndarray) -> dict[str, pd.DataFrame]:
    """One funding frame per coin: three settlements per bar day at 00:00, 08:00 and 16:00 UTC, each a third of the
    day's rate, with `intervalHours` 8.0 on every row. Columns `time` (ms), `rate`, `intervalHours`."""
    offsets = np.array(SETTLEMENT_OFFSETS_MS, dtype=np.int64)
    frames: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(panel.symbols):
        days = np.flatnonzero(bar[:, i])
        times = (panel.days[days][:, None] + offsets[None, :]).reshape(-1)
        rates = np.repeat(f_daily[days, i] / SETTLEMENTS_PER_DAY, SETTLEMENTS_PER_DAY)
        frames[symbol] = pd.DataFrame(
            {"time": times, "rate": rates, "intervalHours": np.full(len(times), INTERVAL_HOURS)}
        )
    return frames


# 2. Settings


@dataclass(frozen=True)
class Setting:
    """One setting of the calibration. `part` is "A" or "B", `signal` a signal of `c1m_declaration.BOOK_SIGNALS` or
    "placebo", `funding_kind` is None in Part A and 0 (base) or 1 (stressed) in Part B."""

    part: str
    signal: str
    direction: str
    L: int
    H: int
    U: int
    weights: str
    delay: int
    funding_kind: int | None

    @property
    def is_placebo(self) -> bool:
        return self.signal == PLACEBO

    @property
    def c1m_cell(self) -> C1mCell | None:
        """The C1m cell of the setting, None for a placebo setting."""
        if self.is_placebo:
            return None
        return C1mCell(self.signal, self.L, self.direction, self.H, self.U, self.weights, self.delay)

    @property
    def cell(self) -> book.Cell:
        """The `book.Cell` the book runs with: the carrier of the C1m cell (`c1m_declaration.carrier`), or the placebo
        cell of X1's form."""
        cell = self.c1m_cell
        if cell is None:
            return book.Cell(PLACEBO, self.L, 0, self.direction, self.H, self.U, self.weights, self.delay)
        return c1m_declaration.carrier(cell)

    @property
    def mom_cell(self) -> book.Cell:
        """The same cell in the `mom` direction (a `rev` setting mirrors the `mom` books)."""
        return replace(self.cell, direction="mom")

    @property
    def setting_id(self) -> str:
        cell = self.c1m_cell
        base = book.cell_id(self.cell) if cell is None else c1m_declaration.line_id(cell)
        return base if self.funding_kind is None else f"{base}@fund{self.funding_kind}"

    @property
    def stale_lags(self) -> tuple[int, ...]:
        return book.stale_lags(self.cell)

    @property
    def group_key(self) -> tuple[str, int | None, str, int, int, int, str, int]:
        """What the `mom` cell book and its twin books depend on. The key holds the setting's own signal name and its
        own L, never the fields of the carrier, so settings with different score matrices never share a book."""
        return (self.part, self.funding_kind, self.signal, self.L, self.H, self.U, self.weights, self.delay)


def build_settings_a() -> tuple[Setting, ...]:
    """The 112 settings of Part A: 64 `q5`, 16 `rk`, 16 delay 1, 16 placebo."""
    signals = c1m_declaration.BOOK_SIGNALS
    directions = book.DIRECTIONS
    out: list[Setting] = []
    for signal in signals:
        for direction in directions:
            for L in (1, 30):
                for H in (1, 28):
                    out.append(Setting(PART_A, signal, direction, L, H, 100, "q5", 0, None))
    for signal in signals:
        for direction in directions:
            out.append(Setting(PART_A, signal, direction, 30, 28, 100, "rk", 0, None))
    for signal in signals:
        for direction in directions:
            out.append(Setting(PART_A, signal, direction, 1, 1, 100, "q5", 1, None))
    for direction in directions:
        for L in PLACEBO_LS:
            for H in (1, 28):
                for U in (30, 100):
                    out.append(Setting(PART_A, PLACEBO, direction, L, H, U, "q5", 0, None))
    return tuple(out)


def build_settings_b() -> tuple[Setting, ...]:
    """The 80 settings of Part B: 16 placebo under funding kind 0, 16 under kind 1, 24 `fdelta` under kind 0 and 24
    under kind 1."""
    directions = book.DIRECTIONS
    out: list[Setting] = []
    for fk in range(len(FUNDING_KINDS)):
        for direction in directions:
            for L in PLACEBO_LS:
                for H in (1, 28):
                    for U in (30, 100):
                        out.append(Setting(PART_B, PLACEBO, direction, L, H, U, "q5", 0, fk))
    for fk in range(len(FUNDING_KINDS)):
        for direction in directions:
            for L in (1, 7, 30):
                for H in (1, 28):
                    for U in (30, 100):
                        out.append(Setting(PART_B, "fdelta", direction, L, H, U, "q5", 0, fk))
    return tuple(out)


SETTINGS_A = build_settings_a()
SETTINGS_B = build_settings_b()
N_A = len(SETTINGS_A)
N_B = len(SETTINGS_B)


def settings_of(part: str) -> tuple[Setting, ...]:
    if part == PART_A:
        return SETTINGS_A
    if part == PART_B:
        return SETTINGS_B
    raise ValueError("part must be 'A' or 'B'")


def _groups(settings: Sequence[Setting]) -> dict[tuple[str, int | None, str, int, int, int, str, int], list[int]]:
    out: dict[tuple[str, int | None, str, int, int, int, str, int], list[int]] = {}
    for index, setting in enumerate(settings):
        out.setdefault(setting.group_key, []).append(index)
    return out


GROUPS_A = _groups(SETTINGS_A)
GROUPS_B = _groups(SETTINGS_B)


def groups_of(part: str) -> dict[tuple[str, int | None, str, int, int, int, str, int], list[int]]:
    return GROUPS_A if part == PART_A else GROUPS_B


def is_level_checked(kind: str, setting: Setting) -> bool:
    """Part A: every setting of kind `independent`, and every setting of kind `stressed` whose score is independent of
    returns, which is every signal but `oipx`. Part B: the placebo settings, under both funding kinds and in both
    kinds."""
    if kind not in KINDS:
        return False
    if setting.part == PART_A:
        return kind == "independent" or setting.signal != "oipx"
    return setting.is_placebo


def is_gross_checked(kind: str, setting: Setting) -> bool:
    """The `oipx` settings of Part A in kind `stressed`, held to gross bounds only."""
    return setting.part == PART_A and kind == "stressed" and setting.signal == "oipx"


def scope_of(kind: str, setting: Setting) -> str | None:
    if is_level_checked(kind, setting):
        return "level"
    if is_gross_checked(kind, setting):
        return "gross"
    return None


N_LEVEL_SETTINGS_A = sum(is_level_checked(k, s) for k in KINDS for s in SETTINGS_A)
N_GROSS_SETTINGS_A = sum(is_gross_checked(k, s) for k in KINDS for s in SETTINGS_A)
N_LEVEL_SETTINGS_B = sum(is_level_checked(k, s) for k in KINDS for s in SETTINGS_B)
N_LEVEL_CHECKS_A = N_LEVEL_SETTINGS_A * len(SHAPES) * len(NULLS) * len(LEVELS)
N_JOINT_CHECKS_A = N_LEVEL_SETTINGS_A
N_GROSS_JOINT_CHECKS_A = N_GROSS_SETTINGS_A
N_MEAN_T_CHECKS_A = N_GROSS_SETTINGS_A * len(SHAPES)
N_NO_FIGURE_CHECKS_A = len(KINDS) * N_A * len(SHAPES)
N_LEVEL_CHECKS_B = N_LEVEL_SETTINGS_B * len(SHAPES) * len(NULLS) * len(LEVELS)
N_JOINT_CHECKS_B = N_LEVEL_SETTINGS_B
if (N_A, N_LEVEL_CHECKS_A, N_JOINT_CHECKS_A, N_GROSS_JOINT_CHECKS_A, N_MEAN_T_CHECKS_A, N_NO_FIGURE_CHECKS_A) != (
    112,
    1_696,
    212,
    12,
    24,
    448,
):
    raise RuntimeError(
        "Part A must have 112 settings, 1,696 per-null checks, 212 joint checks, 12 gross joint checks, 24 mean t "
        "checks and 448 no figure checks, got "
        f"{N_A}, {N_LEVEL_CHECKS_A}, {N_JOINT_CHECKS_A}, {N_GROSS_JOINT_CHECKS_A}, {N_MEAN_T_CHECKS_A} "
        f"and {N_NO_FIGURE_CHECKS_A}"
    )
if (N_B, N_LEVEL_CHECKS_B, N_JOINT_CHECKS_B) != (80, 512, 64):
    raise RuntimeError(
        f"Part B must have 80 settings, 512 per-null checks and 64 joint checks, got {N_B}, {N_LEVEL_CHECKS_B} "
        f"and {N_JOINT_CHECKS_B}"
    )
if len({s.setting_id for s in (*SETTINGS_A, *SETTINGS_B)}) != N_A + N_B:
    raise RuntimeError("the settings must be distinct")
if (len(GROUPS_A), len(GROUPS_B)) != (56, 40):
    raise RuntimeError("Part A must have 56 groups of settings and Part B 40")

# 3. Seeds

# CHOICE: the seed refusals of R2 are written here (`RESERVED_SEEDS`, `check_trial_seed`) so that a test pins them
# before the command that uses them exists.
RESERVED_SEEDS = (
    CALIBRATION_SEED,
    c1m_declaration.MODULE_SEED,
    c1m_declaration.SIGN_SEED,
    *c1m_declaration.SEEDS_IN_USE,
    TIMING_SEED,
)


def check_trial_seed(seed: int) -> None:
    """Refuse the seeds a trial must not use (R2): the registered seed, C1m's module and sign seeds, every seed in
    use and the timing seed. A CalibrationError names the reason."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("a trial never uses the registered seed")
    if seed == TIMING_SEED:
        raise CalibrationError("a trial never uses the timing seed")
    if seed in (c1m_declaration.MODULE_SEED, c1m_declaration.SIGN_SEED):
        raise CalibrationError("a trial never uses the module seed or the sign seed of C1m")
    if seed in c1m_declaration.SEEDS_IN_USE:
        raise CalibrationError("a trial never uses a seed that is in use")


# 4. The design and its hash


def view_definition() -> dict[str, Any]:
    return {
        "kind": "independent",
        "stream": f"default_rng([seed, {VIEW_STREAM_CODE}, shape index, panel index])",
        "setting": dict(VIEW_SETTING),
        "bookCell": "placebo L=1 S=0 mom H=1 U=100 q5 d0",
        "funding": "base funding carried",
        "score": "rho (f(t + 1) - mean) / sd + sqrt(1 - rho^2) e",
        "rho": VIEW_CORRELATION,
        "scoreMeanBps": FUNDING_KINDS[0].mu_mean_bps,
        "scoreSdBps": math.sqrt(FUNDING_KINDS[0].mu_sd_bps ** 2 + FUNDING_KINDS[0].x_sd_bps ** 2),
        "finite": "the coin has a bar on day t and on day t + 1",
        "drawOrder": [
            "panel",
            "base funding (mu, x innovations, x starting values)",
            "score noise",
            "block signs",
            "bootstrap indices",
        ],
        "line": "none",
    }


def input_table() -> dict[str, Any]:
    table: dict[str, Any] = {
        "b": {"process": "ar1", "coefficient": B_PROCESS.coefficient, "mean": B_PROCESS.mean, "sd": B_PROCESS.sd},
        "lnOpenInterest": {"process": "random walk", "start": OI_START_LOG, "stepSd": OI_STEP_SD},
    }
    for column, process in RATIO_PROCESSES.items():
        table[f"ln {column}"] = {
            "process": "ar1",
            "coefficient": process.coefficient,
            "mean": process.mean,
            "sd": process.sd,
        }
    table["funding"] = [
        {
            "kind": index,
            "name": kind.name,
            "muMeanBps": kind.mu_mean_bps,
            "muSdBps": kind.mu_sd_bps,
            "xCoefficient": kind.x_coefficient,
            "xSdBps": kind.x_sd_bps,
        }
        for index, kind in enumerate(FUNDING_KINDS)
    ]
    table["bps"] = BPS
    table["settlements"] = {
        "offsetsMs": list(SETTLEMENT_OFFSETS_MS),
        "intervalHours": INTERVAL_HOURS,
        "rule": "each a third of the day's rate, on bar days only, funding_ok true on bar days and false elsewhere",
    }
    table["metricsRowsPerDay"] = c1m_declaration.METRICS_ROWS_PER_DAY
    table["multiplier"] = 1.0
    return table


DRAW_ORDER = (
    "main generator [seed, kind, shape, panel]: panel, placebo L=1, placebo L=30, b (innovations, starting values), "
    "ln open interest (steps), then per ratio in the order of RATIO_COLUMNS (innovations, starting values)",
    "funding generator [seed, kind, shape, panel, 1, funding kind]: mu, x innovations, x starting values",
    "null generator [seed, kind, shape, panel, 2, part index, funding kind]: block signs, then one bootstrap index "
    "matrix per distinct series length of at least 30 days in ascending order",
    "view generator [seed, 9, shape, panel]: panel, base funding, score noise, block signs, bootstrap indices",
)
RULINGS = (
    "R1: in Part B under funding kind k the fdelta score reads the funding of kind k, in Part A every fdelta score "
    "reads the base funding and nothing is charged",
    "R2: the timing seed is 20261213 and a trial refuses the registered seed, the module and sign seeds, every seed "
    "in use and the timing seed",
    "R3: the daily arrays of the second layer are built directly from the draws and the charged funding enters through "
    "book.funding_arrays on one frame per coin",
)


def _setting_row(setting: Setting) -> dict[str, Any]:
    return {
        "id": setting.setting_id,
        "part": setting.part,
        "signal": setting.signal,
        "direction": setting.direction,
        "L": setting.L,
        "H": setting.H,
        "U": setting.U,
        "weights": setting.weights,
        "delay": setting.delay,
        "fundingKind": setting.funding_kind,
        "staleLags": list(setting.stale_lags),
    }


def design(draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant of the calibration, the panels', the inputs' and the settings' included (JSON serialisable)."""
    return {
        "study": STUDY,
        "synth": synth.design(),
        "synthHash": synth.design_hash(),
        "settingsA": [_setting_row(s) for s in SETTINGS_A],
        "settingsB": [_setting_row(s) for s in SETTINGS_B],
        "groups": {"A": len(GROUPS_A), "B": len(GROUPS_B)},
        "inputs": input_table(),
        "view": view_definition(),
        "tested": "tested net of book.build_series(cell book, twin books); cost zero; Part A funding zero, Part B "
        "synthetic funding charged",
        "checksA": {
            "level": N_LEVEL_CHECKS_A,
            "joint": N_JOINT_CHECKS_A,
            "grossJoint": N_GROSS_JOINT_CHECKS_A,
            "meanT": N_MEAN_T_CHECKS_A,
            "noFigure": N_NO_FIGURE_CHECKS_A,
        },
        "checksB": {"level": N_LEVEL_CHECKS_B, "joint": N_JOINT_CHECKS_B},
        "scopeRule": SCOPE_RULE,
        "draws": draws,
        "meanBlock": MEAN_BLOCK,
        "signBlockDays": book.SIGN_BLOCK_DAYS,
        "levels": list(LEVELS),
        "lines": {f"{level}": LINES[level] for level in LEVELS},
        "jointLine": JOINT_LINE,
        "grossJointLine": GROSS_JOINT_LINE,
        "meanTBound": MEAN_T_BOUND,
        "noFigureLine": NO_FIGURE_LINE,
        "registeredPanels": REGISTERED_PANELS,
        "viewPanels": VIEW_PANELS,
        "tolerance": TOLERANCE,
        "seed": CALIBRATION_SEED,
        "timingSeed": TIMING_SEED,
        "placeboLs": list(PLACEBO_LS),
        "lookbacks": list(LOOKBACKS),
        "ratioOrder": list(RATIO_COLUMNS),
        "minStatDays": book.MIN_STAT_DAYS,
        "minCandidates": book.MIN_CANDIDATES,
        "lamLags": book.LAM_LAGS,
        "drawOrder": list(DRAW_ORDER),
        "rulings": list(RULINGS),
    }


def design_hash(draws: int = REGISTERED_DRAWS) -> str:
    return hashlib.sha256(synth.canonical_json(design(draws)).encode("ascii")).hexdigest()


# 5. One panel


@dataclass(frozen=True, eq=False)
class PanelContext:
    """What every setting of a panel shares: the panel, its first judged day, the daily returns, the last-bar flags,
    the decision ranks and the cost array (zeros: the calibration charges no cost)."""

    panel: book.Panel
    judge_from: int
    returns: np.ndarray
    last_bar: np.ndarray
    rank: np.ndarray
    cost: np.ndarray


def panel_context(sp: synth.SynthPanel) -> PanelContext:
    returns, last_bar = book.daily_returns(sp.panel)
    return PanelContext(
        panel=sp.panel,
        judge_from=sp.judge_from,
        returns=returns,
        last_bar=last_bar,
        rank=book.decision_ranks(sp.panel),
        cost=book.zero_cost(sp.panel),
    )


@dataclass(frozen=True, eq=False)
class ScoreSet:
    """The study's own scores of a panel: `base` on the base funding (all signal names at lookbacks 1, 7 and 30), and
    `stressed` on the stressed funding with `fdelta` only (R1)."""

    base: Scores
    stressed: Scores


def score_set(si: SyntheticInputs) -> ScoreSet:
    """The second layer of the study, unchanged, on the synthetic daily values."""
    return ScoreSet(
        base=scores_from_daily(si.daily[0], lookbacks=LOOKBACKS),
        stressed=scores_from_daily(si.daily[1], lookbacks=LOOKBACKS, names=("fdelta",)),
    )


def score_of(setting: Setting, si: SyntheticInputs, scores: ScoreSet) -> np.ndarray:
    """The score matrix of a setting: the placebo matrix of its L, the `fdelta` of funding kind 1 under R1 in Part B,
    else `signal_matrix` of the base scores. Settings with the same group key get the same object."""
    if setting.is_placebo:
        return si.placebo[setting.L]
    if setting.part == PART_B and setting.funding_kind == 1:
        return signal_matrix(scores.stressed, setting.signal, setting.L)
    return signal_matrix(scores.base, setting.signal, setting.L)


def group_books(
    ctx: PanelContext, setting: Setting, score: np.ndarray, rate_open: np.ndarray, rate_intraday: np.ndarray
) -> tuple[book.Book, tuple[book.Book, ...]]:
    """The `mom` cell book and its stale-score twin books of a group (the carrier cell, `book.twin_books`)."""
    return book.twin_books(
        ctx.panel,
        ctx.returns,
        ctx.last_bar,
        score,
        ctx.rank,
        ctx.cost,
        rate_open,
        rate_intraday,
        cell=setting.mom_cell,
    )


def part_series(
    ctx: PanelContext,
    settings: Sequence[Setting],
    groups: Mapping[Any, Sequence[int]],
    matrices: Mapping[Any, np.ndarray],
    funding: Mapping[int | None, tuple[np.ndarray, np.ndarray]],
) -> list[book.Series]:
    """The tested series of every setting of a part, one book per group (a `rev` setting mirrors the `mom` books)."""
    # CHOICE: a delay-1 setting's series starts on its own first invested day (`book.build_series` with no `start`),
    # as in X1's calibration, where the study starts a delay-1 line on the start of its delay-0 line (the two are equal
    # in the sealed shape and about one day apart in the explore shape).
    out: list[book.Series | None] = [None] * len(settings)
    for key, members in groups.items():
        first = settings[members[0]]
        rate_open, rate_intraday = funding[first.funding_kind]
        cell_book, twins = group_books(ctx, first, matrices[key], rate_open, rate_intraday)
        for j in members:
            if settings[j].direction == "rev":
                out[j] = book.build_series(
                    book.mirror(cell_book), tuple(book.mirror(b) for b in twins), judge_from=ctx.judge_from
                )
            else:
                out[j] = book.build_series(cell_book, twins, judge_from=ctx.judge_from)
    series = [s for s in out if s is not None]
    if len(series) != len(settings):
        raise RuntimeError("every setting belongs to one group")
    return series


def group_matrices(
    settings: Sequence[Setting], groups: Mapping[Any, Sequence[int]], si: SyntheticInputs, scores: ScoreSet
) -> dict[Any, np.ndarray]:
    """One score matrix per group, the object every member reads."""
    return {key: score_of(settings[members[0]], si, scores) for key, members in groups.items()}


def block_signs(rng: np.random.Generator, panel_days: np.ndarray, draws: int) -> tuple[np.ndarray, np.ndarray, int]:
    """The block signs `where(random((draws, n_blocks)) < 0.5, -1, 1)`, the block index of every day and the first
    block (X1's code)."""
    all_blocks = book.sign_blocks(panel_days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
    return signs, all_blocks, first_block


def run_nulls(
    panel_days: np.ndarray,
    series_list: Sequence[book.Series],
    members: Sequence[int],
    draws: int,
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Both nulls for the settings `members` (indices into `series_list`): the block signs, then one bootstrap index
    matrix per distinct series length of at least `book.MIN_STAT_DAYS`, in ascending order of length. Returns arrays
    of the length of `series_list` with NaN for a setting that is not a member or has no figure (a series shorter than
    30 days, or a tested net with no statistic)."""
    signs, all_blocks, first_block = block_signs(rng, panel_days, draws)
    n = len(series_list)
    p_boot, p_sign, stat = (np.full(n, np.nan) for _ in range(3))
    by_length: dict[int, list[int]] = {}
    for j in members:
        tested = series_list[j].tested_net
        assert tested is not None
        if len(tested) >= book.MIN_STAT_DAYS:
            by_length.setdefault(len(tested), []).append(j)
    for length in sorted(by_length):
        indices = book.bootstrap_indices_fast(length, draws, rng, mean_block=MEAN_BLOCK)
        for j in by_length[length]:
            series = series_list[j]
            assert series.tested_net is not None and series.tested_gross is not None
            assert series.tested_funding is not None
            p_b, t_obs = book.bootstrap_p(series.tested_net, indices)
            if math.isnan(t_obs):
                continue
            blocks = all_blocks[series.start :] - first_block
            p_s, _ = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, blocks, signs)
            p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
    return p_boot, p_sign, stat


# CHOICE: the fields of the result are named `a_*` and `b_*` after their part, and `seconds` (the time of each stage)
# is carried for the timing command of the next part. It is not one of the figures and no test compares it.
@dataclass(frozen=True, eq=False)
class ComboResult:
    """The figures of one panel (NaN for a setting with no figure). Part A: `a_p_boot`, `a_p_sign`, `a_stat` of shape
    (112,) in the order of `SETTINGS_A`. Part B: `b_p_boot`, `b_p_sign`, `b_stat` and, for every setting, `b_t_funding`
    (the t of MINUS the tested funding series) and `b_t_gross` (the t of the tested gross series), of shape (80,) in
    the order of `SETTINGS_B`. `stat` is the observed t of the tested net. `seconds` holds the time of each stage
    (`inputs`, `scores`, `a_books`, `a_nulls`, `b_books`, `b_nulls`) and is not part of the figures."""

    a_p_boot: np.ndarray
    a_p_sign: np.ndarray
    a_stat: np.ndarray
    b_p_boot: np.ndarray
    b_p_sign: np.ndarray
    b_stat: np.ndarray
    b_t_funding: np.ndarray
    b_t_gross: np.ndarray
    seconds: Mapping[str, float]


def compute_combo(
    seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
) -> ComboResult:
    """Run every setting of both parts on one panel of a kind and shape.

    `kind_index` is the position in `synth.KINDS` and `shape_index` that in `synth.SHAPES`. The seed of the registered
    calibration is accepted only with `registered=True`, which the registered mode of the command sets.
    """
    _check_seed(seed, registered)
    if draws < 1:
        raise ValueError("draws must be positive")
    if not 0 <= kind_index < len(KINDS) or not 0 <= shape_index < len(SHAPES):
        raise ValueError("kind_index and shape_index must name a registered kind and shape")
    seconds: dict[str, float] = {}
    clock = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        seconds[name] = now - clock
        clock = now

    si = synthetic_inputs(seed, kind_index, shape_index, panel_index, registered=registered)
    lap("inputs")
    scores = score_set(si)
    lap("scores")
    ctx = panel_context(si.sp)
    panel = ctx.panel
    key = [seed, kind_index, shape_index, panel_index]

    zero = {None: book.zero_funding(panel)}
    series_a = part_series(ctx, SETTINGS_A, GROUPS_A, group_matrices(SETTINGS_A, GROUPS_A, si, scores), zero)
    lap("a_books")
    a_p_boot, a_p_sign, a_stat = run_nulls(
        panel.days,
        series_a,
        range(N_A),
        draws,
        np.random.default_rng([*key, 2, 0, 0]),
    )
    lap("a_nulls")

    charged = {
        fk: book.funding_arrays(panel, funding_frames(panel, si.bar, si.f_daily[fk]))
        for fk in range(len(FUNDING_KINDS))
    }
    series_b = part_series(ctx, SETTINGS_B, GROUPS_B, group_matrices(SETTINGS_B, GROUPS_B, si, scores), charged)
    lap("b_books")
    b_p_boot, b_p_sign, b_stat = (np.full(N_B, np.nan) for _ in range(3))
    for fk in range(len(FUNDING_KINDS)):
        members = [j for j, s in enumerate(SETTINGS_B) if s.funding_kind == fk]
        p_b, p_s, st = run_nulls(panel.days, series_b, members, draws, np.random.default_rng([*key, 2, 1, fk]))
        for j in members:
            b_p_boot[j], b_p_sign[j], b_stat[j] = p_b[j], p_s[j], st[j]
    b_t_funding, b_t_gross = (np.full(N_B, np.nan) for _ in range(2))
    for j, series in enumerate(series_b):
        if math.isnan(b_stat[j]):
            continue
        assert series.tested_funding is not None and series.tested_gross is not None
        b_t_funding[j] = book.t_stat(-series.tested_funding)
        b_t_gross[j] = book.t_stat(series.tested_gross)
    lap("b_nulls")
    return ComboResult(
        a_p_boot=a_p_boot,
        a_p_sign=a_p_sign,
        a_stat=a_stat,
        b_p_boot=b_p_boot,
        b_p_sign=b_p_sign,
        b_stat=b_stat,
        b_t_funding=b_t_funding,
        b_t_gross=b_t_gross,
        seconds=MappingProxyType(seconds),
    )


# 6. The view


def view_moments() -> tuple[float, float]:
    """The mean and the standard deviation of the base funding's daily rate f(d) across coins and days, from the base
    kind's constants: mean `mu_mean`, sd `sqrt(mu_sd^2 + x_sd^2)` (mu and x are independent)."""
    kind = FUNDING_KINDS[0]
    return kind.mu_mean_bps * BPS, math.sqrt(kind.mu_sd_bps**2 + kind.x_sd_bps**2) * BPS


def view_score(f_next: np.ndarray, noise: np.ndarray) -> np.ndarray:
    """The view's score `rho (f(t + 1) - mean) / sd + sqrt(1 - rho^2) e`, whose population correlation with f(t + 1)
    is `rho` (`VIEW_CORRELATION`, 0.5). With the mean and sd of `view_moments`."""
    mean, sd = view_moments()
    return VIEW_CORRELATION * (f_next - mean) / sd + math.sqrt(1.0 - VIEW_CORRELATION**2) * noise


@dataclass(frozen=True)
class ViewResult:
    """The five figures of one view panel (NaN with no figure)."""

    p_boot: float
    p_sign: float
    stat: float
    t_funding: float
    t_gross: float


@dataclass(frozen=True, eq=False)
class ViewPanel:
    """A view panel before its book: the synthetic panel, the days the coins have a bar, the base funding's daily rate
    (NaN without a bar), the score, and the generator positioned after the score noise (it draws the block signs and
    the bootstrap indices next)."""

    sp: synth.SynthPanel
    bar: np.ndarray
    f_daily: np.ndarray
    score: np.ndarray
    rng: np.random.Generator


# CHOICE: the view is split into `view_panel` (panel, funding, score) and `compute_view` (book and nulls) so that a
# test can read the score without running the book. `compute_view` draws in the order of the brief.
def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> ViewPanel:
    """The panel, base funding and score of one view panel from one generator `default_rng([seed, 9, shape index,
    panel index])`, in this order: the panel, the base funding (mu, x innovations, x starting values), the score
    noise `standard_normal((T, N))`.

    The score is `view_score` of f(t + 1) and the noise, finite where the coin has a bar on day t and on day t + 1 (so
    the last day of the panel and the last day of a coin have no score).
    """
    _check_seed(seed, registered)
    if not 0 <= shape_index < len(SHAPES):
        raise ValueError("shape_index must name a registered shape")
    rng = np.random.default_rng([seed, VIEW_STREAM_CODE, shape_index, panel_index])
    sp = synth.make_panel(rng, "independent", SHAPES[shape_index])
    t_len, n = sp.panel.open.shape
    bar = bar_mask(sp)
    f_daily = np.where(bar, funding_matrix(rng, t_len, sp.start, FUNDING_KINDS[0]), np.nan)
    noise = rng.standard_normal((t_len, n))
    f_next = np.full((t_len, n), np.nan)
    f_next[:-1] = f_daily[1:]
    score = np.where(bar & np.isfinite(f_next), view_score(f_next, noise), np.nan)
    return ViewPanel(sp=sp, bar=bar, f_daily=f_daily, score=score, rng=rng)


def compute_view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> ViewResult:
    """One view panel: independent kind, base funding carried, L 1, H 1, U 100, `q5`, `mom`, delay 0, a placebo carrier
    cell, and the score of `view_panel`. One generator draws the panel, the base funding, the score noise, the block
    signs and the bootstrap indices, in that order.

    f(t + 1) holds the three settlements stamped on day t + 1 (00:00, 08:00 and 16:00 UTC, each a third of the day's
    rate). A one-day position decided at D(t), the open of day t + 1, pays the 08:00 and 16:00 settlements of day t + 1
    and the 00:00 settlement of day t + 2, so f(t + 1) is the score's noisy copy of a next day's funding, not exactly
    the position's own charge.
    """
    if draws < 1:
        raise ValueError("draws must be positive")
    vp = view_panel(seed, shape_index, panel_index, registered=registered)
    panel = vp.sp.panel
    ctx = panel_context(vp.sp)
    rate_open, rate_intraday = book.funding_arrays(panel, funding_frames(panel, vp.bar, vp.f_daily))
    cell = book.Cell(
        PLACEBO,
        VIEW_SETTING["L"],
        0,
        VIEW_SETTING["direction"],
        VIEW_SETTING["H"],
        VIEW_SETTING["U"],
        VIEW_SETTING["weights"],
        VIEW_SETTING["delay"],
    )
    cell_book, twins = book.twin_books(
        panel, ctx.returns, ctx.last_bar, vp.score, ctx.rank, ctx.cost, rate_open, rate_intraday, cell=cell
    )
    series = book.build_series(cell_book, twins, judge_from=ctx.judge_from)
    signs, all_blocks, first_block = block_signs(vp.rng, panel.days, draws)
    tested = series.tested_net
    assert tested is not None and series.tested_gross is not None and series.tested_funding is not None
    nan = math.nan
    if len(tested) < book.MIN_STAT_DAYS:
        return ViewResult(nan, nan, nan, nan, nan)
    indices = book.bootstrap_indices_fast(len(tested), draws, vp.rng, mean_block=MEAN_BLOCK)
    p_b, t_obs = book.bootstrap_p(tested, indices)
    if math.isnan(t_obs):
        return ViewResult(nan, nan, nan, nan, nan)
    blocks = all_blocks[series.start :] - first_block
    p_s, _ = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, blocks, signs)
    return ViewResult(
        p_boot=p_b,
        p_sign=p_s,
        stat=t_obs,
        t_funding=book.t_stat(-series.tested_funding),
        t_gross=book.t_stat(series.tested_gross),
    )


# 7. Counts, lines and the verdict


def summarize(
    p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray, n_settings: int | None = None
) -> dict[str, Any]:
    """Every count and summary of the report from arrays of shape (combo, panel, setting). A panel with no figure
    counts as no rejection in every count and is left out of the means."""
    # CHOICE: copy of `calibrate_x1.summarize`, which checks the last axis against X1's own `N_SETTINGS` (100). Here the
    # last axis is checked against `n_settings` (default: the arrays' own). A test calls both on the same arrays.
    width = p_boot.shape[-1] if n_settings is None else n_settings
    for name, arr in (("p_boot", p_boot), ("p_sign", p_sign), ("stat", stat)):
        if arr.ndim != 3 or arr.shape[2] != width or arr.shape != p_boot.shape:
            raise ValueError(f"{name} must have the shape (combos, panels, {width}) of p_boot")
    n_combos = p_boot.shape[0]
    stat64 = stat.astype(np.float64)
    with_figure = np.isfinite(stat64)
    n_figure = with_figure.sum(axis=1)
    p_boot = np.where(with_figure, p_boot, np.nan)
    p_sign = np.where(with_figure, p_sign, np.nan)
    counts = {
        "bootstrap": {level: count_at_most(p_boot, level) for level in LEVELS},
        "sign": {level: count_at_most(p_sign, level) for level in LEVELS},
    }
    with np.errstate(invalid="ignore"):
        both = ((p_boot <= LEVELS[0] + TOLERANCE) & (p_sign <= LEVELS[0] + TOLERANCE)).sum(axis=1).astype(np.int64)
    mean = np.full((n_combos, width), np.nan)
    sd = np.full((n_combos, width), np.nan)
    for c in range(n_combos):
        for j in range(width):
            values = stat64[c, with_figure[c, :, j], j]
            if len(values) >= 1:
                mean[c, j] = values.mean()
            if len(values) >= 2:
                sd[c, j] = values.std(ddof=1)
    return {
        "panels": int(p_boot.shape[1]),
        "combos": n_combos,
        "counts": counts,
        "noFigure": (p_boot.shape[1] - n_figure).astype(np.int64),
        "statMean": mean,
        "statSd": sd,
        "bothAt001": both,
    }


def _entry(
    part: str,
    kind: str,
    shape: str,
    setting: Setting,
    no_figure: int,
    check: str,
    null: str,
    level: float | None,
    count: float | int | None,
    line: float | int,
    reason: str,
) -> dict[str, Any]:
    """One failed check as the report and the result file hold it (the part and the family are named)."""
    return {
        # CHOICE: a failed check carries its part ("A" or "B") beside X1's keys, so the result names failures by part.
        "part": part,
        "kind": kind,
        "shape": shape,
        "setting": setting.setting_id,
        "check": check,
        "null": null,
        "level": level,
        "count": count,
        "line": line,
        "noFigure": no_figure,
        "reasons": [reason],
    }


def checks_above_lines(
    summary: dict[str, Any], part: str, panels: int | None = None, *, scaled: bool = False
) -> list[dict[str, Any]]:
    """The checks of one part that fail their lines, for the registered kinds and shapes.

    The count lines are scaled to `panels` (default: the summary's own count) by `ceil(line * panels / 3000)`, which is
    the registered line itself at 3,000 panels. The mean t bound is never scaled. Families of Part A, with their counts
    at 3,000 panels:

    - "level": one count of one null at one level in a level-checked setting (1,696),
    - "joint": in the sealed shape, the panels where both nulls give p at most 0.01, in a level-checked setting (212),
    - "grossJoint": the same count in a gross-checked setting against `GROSS_JOINT_LINE` (12),
    - "meanT": the mean tested t of a gross-checked setting in absolute value against `MEAN_T_BOUND`, a mean that is not
      a number failing (24),
    - "noFigure": the panels of a setting without a figure against `NO_FIGURE_LINE`, in every setting (448).

    Part B has two families, "level" (512) and "joint" (64), and no no-figure check. The 48 printed settings of Part B
    and the view have no check. With `scaled` (a trial) the reasons read "above the scaled line".
    """
    settings = settings_of(part)
    word = "above the scaled line" if scaled else "above the line"
    gross_word = "above the scaled gross line" if scaled else "above the gross line"
    if summary["combos"] != N_COMBOS:
        raise ValueError(f"the checks cover the {N_COMBOS} combos of the registered kinds and shapes")
    if summary["counts"]["bootstrap"][LEVELS[0]].shape[1] != len(settings):
        raise ValueError(f"the summary does not hold the {len(settings)} settings of Part {part}")
    count_panels = summary["panels"] if panels is None else panels
    out: list[dict[str, Any]] = []
    for c, (k, s) in enumerate(combos()):
        kind, shape = KINDS[k], SHAPES[s]
        sealed = s == SEALED_INDEX
        for j, setting in enumerate(settings):
            no_figure = int(summary["noFigure"][c, j])
            if is_level_checked(kind, setting):
                for null in NULLS:
                    for level in LEVELS:
                        count = int(summary["counts"][null][level][c, j])
                        line = scaled_line(LINES[level], count_panels)
                        if count > line:
                            out.append(
                                _entry(
                                    part,
                                    kind,
                                    shape,
                                    setting,
                                    no_figure,
                                    "level",
                                    NULL_NAMES[null],
                                    level,
                                    count,
                                    line,
                                    f"count {word}",
                                )
                            )
                if sealed:
                    count = int(summary["bothAt001"][c, j])
                    line = scaled_line(JOINT_LINE, count_panels)
                    if count > line:
                        out.append(
                            _entry(
                                part,
                                kind,
                                shape,
                                setting,
                                no_figure,
                                "joint",
                                JOINT_NAME,
                                LEVELS[0],
                                count,
                                line,
                                f"count {word}",
                            )
                        )
            elif is_gross_checked(kind, setting):
                if sealed:
                    count = int(summary["bothAt001"][c, j])
                    line = scaled_line(GROSS_JOINT_LINE, count_panels)
                    if count > line:
                        out.append(
                            _entry(
                                part,
                                kind,
                                shape,
                                setting,
                                no_figure,
                                "grossJoint",
                                JOINT_NAME,
                                LEVELS[0],
                                count,
                                line,
                                f"joint {gross_word}",
                            )
                        )
                mean = float(summary["statMean"][c, j])
                if math.isnan(mean) or abs(mean) > MEAN_T_BOUND + TOLERANCE:
                    shown = None if math.isnan(mean) else mean
                    out.append(
                        _entry(
                            part,
                            kind,
                            shape,
                            setting,
                            no_figure,
                            "meanT",
                            MEAN_T_NAME,
                            None,
                            shown,
                            MEAN_T_BOUND,
                            "mean t above the bound",
                        )
                    )
            if part == PART_A:
                line = scaled_line(NO_FIGURE_LINE, count_panels)
                if no_figure > line:
                    out.append(
                        _entry(
                            part,
                            kind,
                            shape,
                            setting,
                            no_figure,
                            "noFigure",
                            NO_FIGURE_NAME,
                            None,
                            no_figure,
                            line,
                            f"no figure {word}",
                        )
                    )
    return out


def failed_checks(summary_a: dict[str, Any], summary_b: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks that fail, for the summaries of the registered 3,000 panels: Part A's entries, then Part B's. Each
    entry names its part and its family. The verdict of the registered run is PASS only if the list is empty."""
    for name, summary in (("A", summary_a), ("B", summary_b)):
        if summary["panels"] != REGISTERED_PANELS:
            raise ValueError(f"the lines apply to {REGISTERED_PANELS} panels, Part {name} has {summary['panels']}")
    return [*checks_above_lines(summary_a, PART_A), *checks_above_lines(summary_b, PART_B)]


def verdict_of(failed: Sequence[dict[str, Any]]) -> str:
    """ "PASS" when no check is above its line, else "FAIL"."""
    return "PASS" if not failed else "FAIL"


# 8. Files: shards, the merge and the result

SHARD_FORMAT = 1
ARRAYS_A = ("a_p_boot", "a_p_sign", "a_stat")
ARRAYS_B = ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross")
ARRAYS_VIEW = ("view_p_boot", "view_p_sign", "view_stat", "view_t_funding", "view_t_gross")
# CHOICE: the figures that are t statistics are stored as float32 like X1's `stat`, the p values as float64. A p value
# is of the form (1 + count) / (1 + draws) and must keep its exact form for the counts.
FLOAT32_ARRAYS = frozenset(
    {"a_stat", "b_stat", "b_t_funding", "b_t_gross", "view_stat", "view_t_funding", "view_t_gross"}
)
VIEW_WIDTH = 1
HASHED_FILES = (
    "book.py",
    "synth.py",
    "calibrate_x1.py",
    "x1_cells.py",
    "c1m_features.py",
    "c1m_cells.py",
    "c1m_declaration.py",
    "calibrate_c1m.py",
)
PACKAGE_DIR = Path(__file__).resolve().parent
N_ALL_CHECKS_A = N_LEVEL_CHECKS_A + N_JOINT_CHECKS_A + N_GROSS_JOINT_CHECKS_A + N_MEAN_T_CHECKS_A + N_NO_FIGURE_CHECKS_A
N_ALL_CHECKS_B = N_LEVEL_CHECKS_B + N_JOINT_CHECKS_B
N_ALL_CHECKS = N_ALL_CHECKS_A + N_ALL_CHECKS_B
DELISTING_SENTENCE = (
    "By construction of the synthetic inputs (open interest independent of returns and symmetric), this mean tested t "
    "has expected value zero. It shows that the engine adds no lean of its own. It does not measure the lean of a real "
    "score that moves with price, which this calibration cannot represent."
)
PLACEBO_NOTE = (
    "The placebo settings keep the id prefix `x1-` of `book.cell_id`: they are the placebo settings of C1m, of the "
    "form of X1's placebo settings."
)


def file_hashes(package_dir: Path | None = None) -> dict[str, str]:
    """The sha256 of each of the eight source files that the run's code is tied to, by file name."""
    root = PACKAGE_DIR if package_dir is None else Path(package_dir)
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in HASHED_FILES}


def _publish(tmp: Path, final: Path) -> None:
    """Move a finished temporary file to its final name, refusing to overwrite.

    # CHOICE: a copy of `calibrate_x1._publish` (a private name). A test ties the two.
    """
    try:
        os.link(tmp, final)
    except FileExistsError as exc:
        tmp.unlink(missing_ok=True)
        raise CalibrationError(f"{final.name} already exists") from exc
    tmp.unlink()


def _write_bytes_atomic(final: Path, data: bytes) -> None:
    """# CHOICE: a copy of `calibrate_x1._write_bytes_atomic` (a private name). A test ties the two."""
    tmp = final.with_name(f".{final.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _publish(tmp, final)


def _read_json(path: Path) -> dict[str, Any]:
    """# CHOICE: a copy of `calibrate_x1._read_json` (a private name). A test ties the two."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise CalibrationError(f"{path.name} is not a shard record")
    return data


def _canonical_shard_jsons(out: Path) -> list[Path]:
    """The canonical shard record files of a folder, in name order. A file that looks like a shard file but has a
    non-canonical name is refused instead of ignored.

    # CHOICE: a copy of `calibrate_x1._canonical_shard_jsons` (a private name). A test ties the two.
    """
    for path in sorted([*out.glob("shard-*-of-*.json"), *out.glob("shard-*-of-*.npz")]):
        regex = SHARD_RE if path.suffix == ".json" else SHARD_NPZ_RE
        if regex.fullmatch(path.name) is None:
            raise CalibrationError(
                f"{path.name} is not a canonical shard file name (shard-<i>-of-<n>, no leading zeros)"
            )
    return sorted(out.glob("shard-*-of-*.json"))


def _check_p_and_figures(
    name: str, arrays: Mapping[str, np.ndarray], names: Sequence[str], panel_ids: Sequence[int], draws: int
) -> None:
    """A figure is finite if and only if both p values are, and a finite p lies in [1 / (draws + 1), 1]. The code
    checks that interval and no more (it does not check that p has the form (1 + count) / (1 + draws)). An infinity
    is never a stored value.

    # CHOICE: a copy of `calibrate_x1._check_p_and_figures` (a private name). A test ties the two.
    """
    p_boot, p_sign, stat = (np.asarray(arrays[n], dtype=np.float64) for n in names[:3])
    low = 1.0 / (draws + 1)
    fin_stat, fin_boot, fin_sign = np.isfinite(stat), np.isfinite(p_boot), np.isfinite(p_sign)
    bad = (fin_stat != fin_boot) | (fin_stat != fin_sign)
    bad |= np.isinf(stat) | np.isinf(p_boot) | np.isinf(p_sign)
    bad |= fin_boot & ((p_boot < low) | (p_boot > 1.0))
    bad |= fin_sign & ((p_sign < low) | (p_sign > 1.0))
    if bad.any():
        c, a, j = (int(x) for x in np.argwhere(bad)[0])
        view = "view " if names[0].startswith("view_") else ""
        raise CalibrationError(
            f"{name} holds an inconsistent p value or figure at {view}combo {c}, panel {panel_ids[a]}, setting {j}"
        )


def _check_t_values(
    name: str, arrays: Mapping[str, np.ndarray], names: Sequence[str], panel_ids: Sequence[int]
) -> None:
    """`t_funding` and `t_gross` are never infinite and never finite where `stat` is not (they may be NaN where `stat`
    is finite, when the tested funding or gross series is constant)."""
    stat = np.asarray(arrays[names[2]], dtype=np.float64)
    for t_name in names[3:]:
        t = np.asarray(arrays[t_name], dtype=np.float64)
        bad = np.isinf(t) | (np.isfinite(t) & ~np.isfinite(stat))
        if bad.any():
            c, a, j = (int(x) for x in np.argwhere(bad)[0])
            view = "view " if names[0].startswith("view_") else ""
            raise CalibrationError(
                f"{name} holds a {t_name} that is infinite or finite where the figure is missing at {view}combo {c}, "
                f"panel {panel_ids[a]}, setting {j}"
            )


def _placebo_pairs() -> list[tuple[int, int]]:
    """(Part B index, Part A index) of the same placebo setting, for the 32 placebo settings of Part B."""
    by_form = {(s.direction, s.L, s.H, s.U): j for j, s in enumerate(SETTINGS_A) if s.is_placebo}
    return [(jb, by_form[(s.direction, s.L, s.H, s.U)]) for jb, s in enumerate(SETTINGS_B) if s.is_placebo]


PLACEBO_PAIRS = _placebo_pairs()
if len(PLACEBO_PAIRS) != 32 or len({ja for _, ja in PLACEBO_PAIRS}) != 16:
    raise RuntimeError("Part B has 32 placebo settings, two funding kinds of each of the 16 of Part A")


def _check_placebo_agreement(name: str, arrays: Mapping[str, np.ndarray], panel_ids: Sequence[int]) -> None:
    """A Part B placebo setting has a figure exactly when the same Part A placebo setting has one on the same panel
    (the two share the score matrix and the series length)."""
    a_has = np.isfinite(np.asarray(arrays["a_stat"], dtype=np.float64))
    b_has = np.isfinite(np.asarray(arrays["b_stat"], dtype=np.float64))
    for jb, ja in PLACEBO_PAIRS:
        bad = a_has[:, :, ja] != b_has[:, :, jb]
        if bad.any():
            c, a = (int(x) for x in np.argwhere(bad)[0])
            raise CalibrationError(
                f"{name} holds a Part B placebo figure that disagrees with Part A's at combo {c}, "
                f"panel {panel_ids[a]}, setting {jb}"
            )


def _meta(mode: str, seed: int, index: int, count: int, total: int, draws: int, commit: str) -> dict[str, Any]:
    return {
        "format": SHARD_FORMAT,
        "study": STUDY,
        "mode": mode,
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "seed": seed,
        "shard": index,
        "of": count,
        "panelsTotal": total,
        "viewPanelsTotal": view_total(total),
        "draws": draws,
        "designHash": design_hash(draws),
        "commit": commit,
        "codeDigest": code_digest(),
        "fileSha256": file_hashes(),
        "environment": environment(),
    }


META_COMPARED = (
    "format",
    "study",
    "mode",
    "of",
    "designHash",
    "commit",
    "codeDigest",
    "fileSha256",
    "environment",
    "seed",
    "panelsTotal",
    "viewPanelsTotal",
    "draws",
)


def check_directory(out: Path, meta: dict[str, Any]) -> None:
    """Refuse to start a shard when its files or a result exist, or when the shards present do not match."""
    index, count = meta["shard"], meta["of"]
    json_path, npz_path = shard_paths(out, index, count)
    if (out / "calibration.json").exists() or (out / "calibration.md").exists():
        raise CalibrationError("calibration.json exists, the calibration is done and is not rerun")
    if json_path.exists() or npz_path.exists():
        raise CalibrationError(f"{json_path.name} or its data file already exists, nothing is overwritten")
    for other in _canonical_shard_jsons(out):
        record = _read_json(other)
        for key in META_COMPARED:
            if record.get(key) != meta[key]:
                raise CalibrationError(f"{other.name} has another {key}, this directory belongs to another run")


def _array_shape(name: str, n_panels: int, n_views: int) -> tuple[int, int, int]:
    if name in ARRAYS_A:
        return (N_COMBOS, n_panels, N_A)
    if name in ARRAYS_B:
        return (N_COMBOS, n_panels, N_B)
    return (len(SHAPES), n_views, VIEW_WIDTH)


def write_shard(
    out: Path,
    meta: dict[str, Any],
    panels: Sequence[int],
    view_panels: Sequence[int],
    arrays: Mapping[str, np.ndarray],
) -> Path:
    """Write the data file, then the JSON that names it (the JSON is the marker of a complete shard)."""
    json_path, npz_path = shard_paths(out, meta["shard"], meta["of"])
    names = (*ARRAYS_A, *ARRAYS_B, *ARRAYS_VIEW)
    if set(arrays) != set(names):
        raise ValueError("the arrays of a shard are exactly " + ", ".join(names))
    for name in names:
        shape = _array_shape(name, len(panels), len(view_panels))
        if arrays[name].shape != shape:
            raise ValueError(f"{name} must have shape {shape}")
    tmp = npz_path.with_name(f".{npz_path.name}.tmp")
    stored = {name: arrays[name].astype(np.float32 if name in FLOAT32_ARRAYS else np.float64) for name in names}
    with open(tmp, "wb") as handle:
        np.savez(
            handle,
            panels=np.asarray(panels, dtype=np.int64),
            view_panels=np.asarray(view_panels, dtype=np.int64),
            **stored,
        )
        handle.flush()
        os.fsync(handle.fileno())
    sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    _publish(tmp, npz_path)
    record = {
        **meta,
        "panels": [int(p) for p in panels],
        "viewPanels": [int(p) for p in view_panels],
        "npzSha256": sha,
        "settingsA": N_A,
        "settingsB": N_B,
    }
    _write_bytes_atomic(json_path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return json_path


def _run_shard(
    out: Path,
    mode: str,
    seed: int,
    total: int,
    draws: int,
    index: int,
    count: int,
    revision_file: str | os.PathLike[str],
) -> Path:
    registered = mode == "registered"
    if registered and seed != CALIBRATION_SEED:
        raise CalibrationError("the registered mode runs the registered seed only")
    if not registered:
        check_trial_seed(seed)
    commit = read_commit(revision_file)
    meta = _meta(mode, seed, index, count, total, draws, commit)
    out.mkdir(parents=True, exist_ok=True)
    check_directory(out, meta)
    panels = expected_panels(index, count, total)
    views = expected_panels(index, count, view_total(total))
    arrays: dict[str, np.ndarray] = {
        name: np.full(_array_shape(name, len(panels), len(views)), np.nan)
        for name in (*ARRAYS_A, *ARRAYS_B, *ARRAYS_VIEW)
    }
    for a, p in enumerate(panels):
        for k, s in combos():
            c = combo_index(k, s)
            result = compute_combo(seed, k, s, p, draws, registered=registered)
            for name in (*ARRAYS_A, *ARRAYS_B):
                arrays[name][c, a] = getattr(result, name)
    for a, p in enumerate(views):
        for s in range(len(SHAPES)):
            view = compute_view(seed, s, p, draws, registered=registered)
            for name, value in zip(
                ARRAYS_VIEW, (view.p_boot, view.p_sign, view.stat, view.t_funding, view.t_gross), strict=True
            ):
                arrays[name][s, a, 0] = value
    return write_shard(out, meta, panels, views, arrays)


def run_registered(
    out: str | os.PathLike[str],
    shard_index: int,
    shard_count: int,
    *,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The registered mode: the fixed seed, 3,000 panels per kind and shape and 500 view panels per shape, 500 draws.
    No seed, no panel option."""
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(
        Path(out),
        "registered",
        CALIBRATION_SEED,
        REGISTERED_PANELS,
        REGISTERED_DRAWS,
        shard_index,
        shard_count,
        revision_file,
    )


def run_trial(
    out: str | os.PathLike[str],
    seed: int,
    panels: int,
    shard_index: int = 0,
    shard_count: int = 1,
    *,
    draws: int = REGISTERED_DRAWS,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The trial mode, for tests and trials: any seed that `check_trial_seed` allows."""
    check_trial_seed(seed)
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    if draws < 1:
        raise CalibrationError("--draws must be positive")
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(Path(out), "trial", seed, panels, draws, shard_index, shard_count, revision_file)


def _check_provenance_fields(name: str, record: dict[str, Any]) -> None:
    """A shard must carry the digest of the code, the sha256 of the eight files and the environment that made it, in
    the stored form."""
    digest, env, hashes = record.get("codeDigest"), record.get("environment"), record.get("fileSha256")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise CalibrationError(f"{name} has no valid codeDigest, shards made before it was recorded are not merged")
    if (
        not isinstance(env, dict)
        or sorted(env) != sorted(ENVIRONMENT_KEYS)
        or not all(isinstance(v, str) and v for v in env.values())
    ):
        raise CalibrationError(f"{name} has no valid environment, shards made before it was recorded are not merged")
    if (
        not isinstance(hashes, dict)
        or sorted(hashes) != sorted(HASHED_FILES)
        or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in hashes.values())
    ):
        raise CalibrationError(f"{name} has no valid fileSha256, shards made before it was recorded are not merged")


def load_shards(out: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Read every shard of one run, check them against each other, and return (record, arrays by name).

    The arrays have shape (combo, panel, setting) with the panels in ascending order of panel index. The view arrays
    have the shapes of the view (shape, view panel, 1).
    """
    records: dict[int, dict[str, Any]] = {}
    count = None
    for path in _canonical_shard_jsons(out):
        match = SHARD_RE.fullmatch(path.name)
        assert match is not None
        index, of = int(match.group(1)), int(match.group(2))
        record = _read_json(path)
        if record.get("format") != SHARD_FORMAT:
            raise CalibrationError(
                f"{path.name} has format {record.get('format')}, this code reads format {SHARD_FORMAT} only"
            )
        if record.get("study") != STUDY:
            raise CalibrationError(f"{path.name} belongs to another study than {STUDY}")
        _check_provenance_fields(path.name, record)
        if record.get("shard") != index or record.get("of") != of:
            raise CalibrationError(f"{path.name} names another shard than its file")
        if count is None:
            count = of
        if of != count:
            raise CalibrationError("the shards in the directory have different n")
        records[index] = record
    if count is None:
        raise CalibrationError("no shard in the directory")
    missing = [i for i in range(count) if i not in records]
    if missing:
        raise CalibrationError(f"missing shards {missing} of {count}")
    first = records[0]
    for index, record in records.items():
        for key in META_COMPARED:
            if record.get(key) != first.get(key):
                raise CalibrationError(f"shard {index} differs from shard 0 in {key}")
    mode, seed, total, draws = first["mode"], first["seed"], first["panelsTotal"], first["draws"]
    if mode not in ("registered", "trial"):
        raise CalibrationError("unknown mode")
    if first["designHash"] != design_hash(draws):
        raise CalibrationError("the design hash of the shards is not the design of this code")
    if first["codeDigest"] != code_digest():
        raise CalibrationError("the code that made the shards is not the code that merges them")
    if first["fileSha256"] != file_hashes():
        raise CalibrationError("the files that made the shards are not the files that merge them")
    if first["viewPanelsTotal"] != view_total(total):
        raise CalibrationError("the view panels of the shards are not those of this code")
    if mode == "registered" and (seed != CALIBRATION_SEED or total != REGISTERED_PANELS or draws != REGISTERED_DRAWS):
        raise CalibrationError("registered shards must carry the registered seed, panels and draws")
    if mode == "trial":
        check_trial_seed(seed)
    names = (*ARRAYS_A, *ARRAYS_B, *ARRAYS_VIEW)
    parts: dict[str, list[np.ndarray]] = {name: [] for name in names}
    panels: list[np.ndarray] = []
    view_panels: list[np.ndarray] = []
    for index in range(count):
        record = records[index]
        _, npz_path = shard_paths(out, index, count)
        try:
            raw = npz_path.read_bytes()
        except OSError as exc:
            raise CalibrationError(f"cannot read {npz_path.name}") from exc
        if hashlib.sha256(raw).hexdigest() != record.get("npzSha256"):
            raise CalibrationError(f"{npz_path.name} does not match its record")
        with np.load(npz_path) as data:
            shard_panels = np.asarray(data["panels"], dtype=np.int64)
            shard_views = np.asarray(data["view_panels"], dtype=np.int64)
            arrays = {name: np.asarray(data[name]) for name in names}
        want = expected_panels(index, count, total)
        want_views = expected_panels(index, count, view_total(total))
        if shard_panels.tolist() != want or record.get("panels") != want:
            raise CalibrationError(f"shard {index} does not hold exactly its panels")
        if shard_views.tolist() != want_views or record.get("viewPanels") != want_views:
            raise CalibrationError(f"shard {index} does not hold exactly its view panels")
        for name, arr in arrays.items():
            if arr.shape != _array_shape(name, len(want), len(want_views)):
                raise CalibrationError(f"{name} of shard {index} has the wrong shape")
            parts[name].append(arr)
        _check_p_and_figures(npz_path.name, arrays, ARRAYS_VIEW, want_views, draws)
        _check_p_and_figures(npz_path.name, arrays, ARRAYS_A, want, draws)
        _check_p_and_figures(npz_path.name, arrays, ARRAYS_B, want, draws)
        _check_t_values(npz_path.name, arrays, ARRAYS_VIEW, want_views)
        _check_t_values(npz_path.name, arrays, ARRAYS_B, want)
        _check_placebo_agreement(npz_path.name, arrays, want)
        panels.append(shard_panels)
        view_panels.append(shard_views)
    merged: dict[str, np.ndarray] = {}
    for label, found, group, wanted in (
        ("panel", panels, (*ARRAYS_A, *ARRAYS_B), total),
        ("view panel", view_panels, ARRAYS_VIEW, view_total(total)),
    ):
        every = np.concatenate(found)
        if len(np.unique(every)) != len(every) or sorted(every.tolist()) != list(range(wanted)):
            raise CalibrationError(f"every {label} index must be present exactly once")
        order = np.argsort(every, kind="stable")
        for name in group:
            merged[name] = np.concatenate(parts[name], axis=1)[:, order, :]
    return first, merged


def _num(x: float) -> float | None:
    """# CHOICE: a copy of `calibrate_x1._num` (a private name). A test ties the two."""
    return None if not math.isfinite(x) else float(x)


def mean_over_panels_with_a_figure(stat: np.ndarray, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The NaN-excluding mean of `values` and the count of panels it is over, per (combo, setting): the panels that
    have a figure (`stat` finite) and a finite value. Arrays of shape (combo, panel, setting)."""
    stat64, values64 = stat.astype(np.float64), values.astype(np.float64)
    usable = np.isfinite(stat64) & np.isfinite(values64)
    n_combos, _, width = stat64.shape
    mean = np.full((n_combos, width), np.nan)
    n = usable.sum(axis=1).astype(np.int64)
    for c in range(n_combos):
        for j in range(width):
            if n[c, j] >= 1:
                mean[c, j] = values64[c, usable[c, :, j], j].mean()
    return mean, n


def _setting_rows(
    summary: dict[str, Any],
    part: str,
    c: int,
    kind: str,
    shape: str,
    extra: Mapping[str, tuple[np.ndarray, np.ndarray]] | None,
) -> list[dict[str, Any]]:
    rows = []
    sealed = shape == "sealed"
    for j, setting in enumerate(settings_of(part)):
        row: dict[str, Any] = {
            "id": setting.setting_id,
            "noFigure": int(summary["noFigure"][c, j]),
            "panelsWithFigure": int(summary["panels"] - summary["noFigure"][c, j]),
            "counts": {
                NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][c, j]) for level in LEVELS}
                for null in NULLS
            },
            "statMean": _num(summary["statMean"][c, j]),
            "statSd": _num(summary["statSd"][c, j]),
            "scope": scope_of(kind, setting),
        }
        if sealed:
            row["bothNullsAt0.01"] = int(summary["bothAt001"][c, j])
        if extra is not None:
            for key, (mean, n) in extra.items():
                row[f"{key}Mean"] = _num(mean[c, j])
                row[f"{key}N"] = int(n[c, j])
        rows.append(row)
    return rows


def _pooled(summary: dict[str, Any], c: int, kind: str, shape: str, width: int) -> list[dict[str, Any]]:
    out = []
    n_cells = int(summary["panels"] * width)
    with_figure = n_cells - int(summary["noFigure"][c].sum())
    for null in NULLS:
        out.append(
            {
                "kind": kind,
                "shape": shape,
                "null": NULL_NAMES[null],
                **{f"count{level}": int(summary["counts"][null][level][c].sum()) for level in LEVELS},
                "panelSettings": n_cells,
                "panelSettingsWithFigure": with_figure,
            }
        )
    if shape == "sealed":
        out.append(
            {
                "kind": kind,
                "shape": shape,
                "null": JOINT_NAME,
                "count0.01": int(summary["bothAt001"][c].sum()),
                "panelSettings": n_cells,
                "panelSettingsWithFigure": with_figure,
            }
        )
    return out


def _lean_rows(summary_a: dict[str, Any]) -> list[dict[str, Any]]:
    """The mean tested t of the Part A `oipx` settings of kind `stressed`, per shape (the delisting lean), with the
    mean of those over the six `mom` settings. Each `rev` setting is the mirror of its `mom` setting (minus the same
    figure, panel by panel), so a mean over all twelve settings is zero by construction and says nothing."""
    out = []
    for c, (k, s) in enumerate(combos()):
        if KINDS[k] != "stressed":
            continue
        checked = [(j, setting) for j, setting in enumerate(SETTINGS_A) if is_gross_checked("stressed", setting)]
        rows = [{"id": setting.setting_id, "statMean": _num(summary_a["statMean"][c, j])} for j, setting in checked]
        mom_values = [
            row["statMean"]
            for row, (_, setting) in zip(rows, checked, strict=True)
            if setting.direction == "mom" and row["statMean"] is not None
        ]
        out.append(
            {
                "shape": SHAPES[s],
                "settings": rows,
                "meanOverMomSettings": _num(float(np.mean(mom_values))) if mom_values else None,
            }
        )
    return out


def build_result(record: dict[str, Any], arrays: dict[str, np.ndarray]) -> dict[str, Any]:
    """The content of `calibration.json` from the shard record and the merged arrays. Every count is computed here from
    the data arrays."""
    mode, draws, total = record["mode"], record["draws"], record["panelsTotal"]
    summary_a = summarize(arrays["a_p_boot"], arrays["a_p_sign"], arrays["a_stat"], N_A)
    summary_b = summarize(arrays["b_p_boot"], arrays["b_p_sign"], arrays["b_stat"], N_B)
    summary_v = summarize(arrays["view_p_boot"], arrays["view_p_sign"], arrays["view_stat"], VIEW_WIDTH)
    t_extra = {
        "tFunding": mean_over_panels_with_a_figure(arrays["b_stat"], arrays["b_t_funding"]),
        "tGross": mean_over_panels_with_a_figure(arrays["b_stat"], arrays["b_t_gross"]),
    }
    view_extra = {
        "tFunding": mean_over_panels_with_a_figure(arrays["view_stat"], arrays["view_t_funding"]),
        "tGross": mean_over_panels_with_a_figure(arrays["view_stat"], arrays["view_t_gross"]),
    }
    part_a: dict[str, Any] = {"pooled": [], "combos": []}
    part_b: dict[str, Any] = {"combos": []}
    for c, (k, s) in enumerate(combos()):
        kind, shape = KINDS[k], SHAPES[s]
        part_a["pooled"] += _pooled(summary_a, c, kind, shape, N_A)
        part_a["combos"].append(
            {"kind": kind, "shape": shape, "settings": _setting_rows(summary_a, PART_A, c, kind, shape, None)}
        )
        part_b["combos"].append(
            {"kind": kind, "shape": shape, "settings": _setting_rows(summary_b, PART_B, c, kind, shape, t_extra)}
        )
    view_rows = []
    for s, shape in enumerate(SHAPES):
        row = _setting_rows_view(summary_v, s, shape, view_extra)
        view_rows.append(row)
    result: dict[str, Any] = {
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "study": STUDY,
        "mode": mode,
        "design": design(draws),
        "designHash": record["designHash"],
        "commit": record["commit"],
        "codeDigest": record["codeDigest"],
        "fileSha256": record["fileSha256"],
        "environment": record["environment"],
        "seed": record["seed"],
        "panels": total,
        "viewPanels": record["viewPanelsTotal"],
        "draws": draws,
        "checksA": {
            "level": N_LEVEL_CHECKS_A,
            "joint": N_JOINT_CHECKS_A,
            "grossJoint": N_GROSS_JOINT_CHECKS_A,
            "meanT": N_MEAN_T_CHECKS_A,
            "noFigure": N_NO_FIGURE_CHECKS_A,
            "all": N_ALL_CHECKS_A,
        },
        "checksB": {"level": N_LEVEL_CHECKS_B, "joint": N_JOINT_CHECKS_B, "all": N_ALL_CHECKS_B},
        "allChecks": N_ALL_CHECKS,
        "lines": {f"{level}": LINES[level] for level in LEVELS}
        | {"joint": JOINT_LINE, "grossJoint": GROSS_JOINT_LINE, "meanT": MEAN_T_BOUND, "noFigure": NO_FIGURE_LINE},
        "partA": part_a,
        "partB": part_b,
        "view": {
            "title": VIEW_TITLE,
            "note": "never part of the verdict",
            "panels": record["viewPanelsTotal"],
            "combos": view_rows,
        },
        "delistingLean": _lean_rows(summary_a),
        "delistingNote": DELISTING_SENTENCE,
        "placeboNote": PLACEBO_NOTE,
    }
    if mode == "registered":
        failed = failed_checks(summary_a, summary_b)
        result["failedChecks"] = failed
        result["verdict"] = verdict_of(failed)
    else:
        result["scaledLines"] = {f"{level}": scaled_line(LINES[level], total) for level in LEVELS} | {
            "joint": scaled_line(JOINT_LINE, total),
            "grossJoint": scaled_line(GROSS_JOINT_LINE, total),
            "noFigure": scaled_line(NO_FIGURE_LINE, total),
        }
        result["aboveScaledLine"] = [
            *checks_above_lines(summary_a, PART_A, scaled=True),
            *checks_above_lines(summary_b, PART_B, scaled=True),
        ]
        result["verdict"] = "trial"
    return result


def _setting_rows_view(
    summary: dict[str, Any], s: int, shape: str, extra: Mapping[str, tuple[np.ndarray, np.ndarray]]
) -> dict[str, Any]:
    """The one row of the view of a shape (kind independent, the one view setting)."""
    row: dict[str, Any] = {
        "kind": "independent",
        "shape": shape,
        "noFigure": int(summary["noFigure"][s, 0]),
        "panelsWithFigure": int(summary["panels"] - summary["noFigure"][s, 0]),
        "counts": {
            NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][s, 0]) for level in LEVELS}
            for null in NULLS
        },
        "statMean": _num(summary["statMean"][s, 0]),
        "statSd": _num(summary["statSd"][s, 0]),
        "bothNullsAt0.01": int(summary["bothAt001"][s, 0]),
    }
    for key, (mean, n) in extra.items():
        row[f"{key}Mean"] = _num(mean[s, 0])
        row[f"{key}N"] = int(n[s, 0])
    return row


def _fmt(x: float | None, digits: int = 3) -> str:
    """# CHOICE: a copy of `calibrate_x1._fmt` (a private name). A test ties the two."""
    return "n/a" if x is None else f"{x:.{digits}f}"


def _fmt_with_n(mean: float | None, n: int) -> str:
    return f"{_fmt(mean)} (n {n})"


def _fmt_check_value(x: float | int | None) -> str:
    """# CHOICE: a copy of `calibrate_x1._fmt_check_value` (a private name). A test ties the two."""
    if x is None:
        return "n/a"
    return f"{x:.3f}" if isinstance(x, float) else str(x)


def _render_check_table(rows: Sequence[dict[str, Any]], line_name: str) -> list[str]:
    lines = [
        f"| Part | Kind | Shape | Setting | Check | Null | Level | Count | {line_name} | noFigure | Reason |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |",
    ]
    for f in rows:
        level = "n/a" if f["level"] is None else f["level"]
        lines.append(
            f"| {f['part']} | {f['kind']} | {f['shape']} | {f['setting']} | {f['check']} | {f['null']} | {level} "
            f"| {_fmt_check_value(f['count'])} | {_fmt_check_value(f['line'])} | {f['noFigure']} "
            f"| {', '.join(f['reasons'])} |"
        )
    lines.append("")
    return lines


def _family_table(result: dict[str, Any]) -> list[str]:
    """The checks by family, with the number of checks, the line and the number of failing checks."""
    trial = result["mode"] == "trial"
    marked = result["aboveScaledLine"] if trial else result["failedChecks"]
    scaled = result["scaledLines"] if trial else None

    def line(key: str) -> str:
        return str(scaled[key]) if scaled is not None else str(result["lines"][key])

    rows = [
        ("A", "level", result["checksA"]["level"], f"{line('0.01')} at 0.01 and {line('0.05')} at 0.05, per null"),
        ("A", "joint", result["checksA"]["joint"], f"{line('joint')}, both nulls at 0.01, sealed shape"),
        (
            "A",
            "grossJoint",
            result["checksA"]["grossJoint"],
            f"{line('grossJoint')}, both nulls at 0.01, sealed shape, oipx in kind stressed",
        ),
        ("A", "meanT", result["checksA"]["meanT"], f"{MEAN_T_BOUND:.2f} in absolute value, oipx in kind stressed"),
        ("A", "noFigure", result["checksA"]["noFigure"], f"{line('noFigure')} panels without a figure"),
        ("B", "level", result["checksB"]["level"], f"{line('0.01')} at 0.01 and {line('0.05')} at 0.05, per null"),
        ("B", "joint", result["checksB"]["joint"], f"{line('joint')}, both nulls at 0.01, sealed shape"),
    ]
    head = "Above the scaled line" if trial else "Failing"
    lines = [f"| Part | Family | Checks | Line | {head} |", "| :--- | :--- | ---: | :--- | ---: |"]
    for part, family, n_checks, text in rows:
        failing = sum(1 for f in marked if f["part"] == part and f["check"] == family)
        lines.append(f"| {part} | {family} | {n_checks:,} | {text} | {failing} |")
    lines.append("")
    return lines


def _render_part_a_combo(combo: dict[str, Any], heading: str, gross_line: int) -> list[str]:
    sealed = combo["shape"] == "sealed"
    lines = [
        f"{heading} {combo['kind']}, {combo['shape']}",
        "",
        "Panels with a figure, counts of panels per null and level, mean and standard deviation of the tested t over "
        "panels with a figure" + (", and panels in which both nulls give p at most 0.01." if sealed else "."),
        "",
    ]
    head = (
        "| Setting | Panels with a figure | Bootstrap 0.01 | Bootstrap 0.05 | Sign 0.01 | Sign 0.05 | t mean | t sd |"
    )
    align = "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    if sealed:
        head += " Both at 0.01 |"
        align += " ---: |"
    lines += [head + " Per-null counts |", align + " :--- |"]
    for row in combo["settings"]:
        boot = row["counts"][NULL_NAMES["bootstrap"]]
        sign = row["counts"][NULL_NAMES["sign"]]
        gross = row["scope"] == "gross"
        t_mean = _fmt(row["statMean"]) + (f" (bound {MEAN_T_BOUND:.2f})" if gross else "")
        both = row.get("bothNullsAt0.01")
        if gross and sealed:
            both = f"{both} (line {gross_line})"
        text = (
            f"| {row['id']} | {row['panelsWithFigure']} | {boot['0.01']} | {boot['0.05']} "
            f"| {sign['0.01']} | {sign['0.05']} | {t_mean} | {_fmt(row['statSd'])} |"
        )
        if sealed:
            text += f" {both} |"
        lines.append(text + f" {PRINTED_NO_LINE if gross else 'held'} |")
    lines.append("")
    return lines


def _held_sentence(lines_of_run: Mapping[str, Any], sealed: bool) -> str:
    """The sentence above the level-checked settings of Part B: the lines the rows are held to, with the numbers of the
    run (the registered lines, or the lines scaled to the panel count of a trial)."""
    text = (
        f"The rows are held to {lines_of_run['0.01']} at 0.01 and {lines_of_run['0.05']} at 0.05, per null"
        + (f", and to {lines_of_run['joint']} for both nulls at 0.01 in the sealed shape" if sealed else "")
        + (
            f" (lines scaled to {lines_of_run['panels']} panels, a trial)."
            if lines_of_run["scaled"]
            else " (the registered lines)."
        )
    )
    return text


def _render_part_b_combo(
    combo: dict[str, Any], gross_line: int | None = None, lines_of_run: Mapping[str, Any] | None = None
) -> list[str]:
    sealed = combo["shape"] == "sealed"
    out = [f"### {combo['kind']}, {combo['shape']}", ""]
    for title, wanted in (("Level-checked settings", "level"), ("Printed settings", None)):
        rows = [r for r in combo["settings"] if r["scope"] == wanted]
        out += [
            f"{title} ({len(rows)}): panels with a figure, counts of panels per null and level, mean tested t, mean t "
            "of minus the tested funding series (t funding) and mean t of the tested gross series (t gross), each over "
            "the panels with a figure and a finite value, with the number of those panels."
            + (" Held to the lines." if wanted else " No line."),
            "",
        ]
        if wanted and lines_of_run is not None:
            out += [_held_sentence(lines_of_run, sealed), ""]
        head = (
            "| Setting | Panels with a figure | Bootstrap 0.01 | Bootstrap 0.05 | Sign 0.01 | Sign 0.05 | t mean "
            "| t funding | t gross |"
        )
        align = "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
        if sealed:
            head += " Both at 0.01 |"
            align += " ---: |"
        out += [head + " Per-null counts |", align + " :--- |"]
        for row in rows:
            boot = row["counts"][NULL_NAMES["bootstrap"]]
            sign = row["counts"][NULL_NAMES["sign"]]
            text = (
                f"| {row['id']} | {row['panelsWithFigure']} | {boot['0.01']} | {boot['0.05']} | {sign['0.01']} "
                f"| {sign['0.05']} | {_fmt(row['statMean'])} | {_fmt_with_n(row['tFundingMean'], row['tFundingN'])} "
                f"| {_fmt_with_n(row['tGrossMean'], row['tGrossN'])} |"
            )
            if sealed:
                text += f" {row['bothNullsAt0.01']} |"
            out.append(text + f" {'held' if wanted else PRINTED_NO_LINE} |")
        out.append("")
    return out


def _render_pooled(rows: Sequence[dict[str, Any]]) -> list[str]:
    """# CHOICE: a copy of `calibrate_x1._render_pooled` (a private name). A test ties the two."""
    lines = [
        "| Kind | Shape | Null | At 0.01 | At 0.05 | Panel-settings with a figure | Panel-settings |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        at_05 = row.get("count0.05", "n/a")
        lines.append(
            f"| {row['kind']} | {row['shape']} | {row['null']} | {row['count0.01']} | {at_05} "
            f"| {row['panelSettingsWithFigure']} | {row['panelSettings']} |"
        )
    lines.append("")
    return lines


def render_markdown(result: dict[str, Any]) -> str:
    """The tables and the verdict in plain words."""
    trial = result["mode"] == "trial"
    lines = [f"# {BANNER}", ""]
    if trial:
        lines += [
            f"{TRIAL_BANNER}. The counts below come from {result['panels']} panels per kind and shape and are "
            "tested against no registered line. A count above a line scaled to the panel count is marked "
            '"above the scaled line", which is a mark and no verdict.',
            "",
        ]
    lines += [
        f"Commit: {result['commit']}",
        "",
        f"Code digest: {result['codeDigest']}",
        "",
        "Environment: " + ", ".join(f"{key} {result['environment'][key]}" for key in ENVIRONMENT_KEYS),
        "",
        f"Design hash: {result['designHash']}",
        "",
        f"Seed: {result['seed']}. Panels per kind and shape: {result['panels']}. View panels per shape: "
        f"{result['viewPanels']}. Draws per null: {result['draws']}.",
        "",
        "Source files that made the shards (sha256 read from disk at the start of each shard and again at the merge):",
        "",
        "| File | sha256 |",
        "| :--- | :--- |",
        *(f"| {name} | {result['fileSha256'][name]} |" for name in HASHED_FILES),
        "",
    ]
    if trial:
        scaled = result["scaledLines"]
        above = result["aboveScaledLine"]
        lines += [
            "Verdict: none, this is a trial.",
            "",
            f"Lines scaled to {result['panels']} panels: {scaled['0.01']} at 0.01 and {scaled['0.05']} at 0.05 for "
            f"each null alone and {scaled['joint']} for both nulls at 0.01 in the sealed shape (settings held to the "
            f"level of the nulls), {scaled['grossJoint']} for both nulls at 0.01 in the sealed shape in the "
            f"gross-checked settings, {scaled['noFigure']} panels without a figure. The mean tested t of a "
            f"gross-checked setting is held to {MEAN_T_BOUND:.2f} in absolute value at any panel count.",
            "",
            f"Checks above the scaled line: {len(above)} of {result['allChecks']:,}.",
            "",
        ]
        gross_line = scaled["grossJoint"]
    else:
        above = result["failedChecks"]
        gross_line = result["lines"]["grossJoint"]
        if not above:
            lines += [
                f"Verdict: PASS. All {result['allChecks']:,} checks keep their lines: Part A "
                f"{result['checksA']['level']:,} per-null checks, {result['checksA']['joint']:,} joint checks, "
                f"{result['checksA']['grossJoint']:,} gross joint checks, {result['checksA']['meanT']:,} mean t "
                f"checks and {result['checksA']['noFigure']:,} no figure checks, and Part B "
                f"{result['checksB']['level']:,} per-null checks and {result['checksB']['joint']:,} joint checks.",
                "",
            ]
        else:
            lines += [f"Verdict: FAIL. {len(above)} of {result['allChecks']:,} checks fail their lines.", ""]
    lines += ["## Checks by family", ""] + _family_table(result)
    if above:
        lines += ["## Checks that " + ("are above the scaled line" if trial else "fail"), ""]
        lines += _render_check_table(above, "Scaled line" if trial else "Line")
    lines += [
        "## Part A",
        "",
        PLACEBO_NOTE,
        "",
        f"Counts of panels with p at most the level, summed over the {N_A} settings. The joint rows count the panels "
        "in which both nulls give p at most 0.01.",
        "",
    ]
    lines += _render_pooled(result["partA"]["pooled"])
    for combo in result["partA"]["combos"]:
        lines += _render_part_a_combo(combo, "###", gross_line)
    lines += ["## Part B", "", "Synthetic funding is carried in the cell and in the twin books. " + PLACEBO_NOTE, ""]
    lines_of_run = (
        {**result["scaledLines"], "panels": result["panels"], "scaled": True}
        if trial
        else {**result["lines"], "panels": result["panels"], "scaled": False}
    )
    for combo in result["partB"]["combos"]:
        lines += _render_part_b_combo(combo, lines_of_run=lines_of_run)
    view = result["view"]
    lines += [
        f"## {VIEW_TITLE}",
        "",
        "One setting (kind independent, base funding, L 1, H 1, U 100, `q5`, `mom`, delay 0) with a score that is a "
        f"noisy copy of the next day's funding, on {view['panels']} panels per shape. It has no line and never enters "
        "the verdict.",
        "",
        "The t of minus funding column is the mean t of minus the tested funding series and the t gross column the "
        "mean t of the tested gross series, each over the panels with a figure and a finite value, with the number of "
        "those "
        "panels in brackets, as in Part B.",
        "",
        "| Shape | Panels with a figure | Bootstrap 0.01 | Bootstrap 0.05 | Sign 0.01 | Sign 0.05 | Both at 0.01 "
        "| t mean | t of minus funding | t gross |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in view["combos"]:
        boot = row["counts"][NULL_NAMES["bootstrap"]]
        sign = row["counts"][NULL_NAMES["sign"]]
        lines.append(
            f"| {row['shape']} | {row['panelsWithFigure']} | {boot['0.01']} | {boot['0.05']} | {sign['0.01']} "
            f"| {sign['0.05']} | {row['bothNullsAt0.01']} | {_fmt(row['statMean'])} "
            f"| {_fmt_with_n(row['tFundingMean'], row['tFundingN'])} "
            f"| {_fmt_with_n(row['tGrossMean'], row['tGrossN'])} |"
        )
    lines.append("")
    lines += ["## Size of the delisting lean", ""]
    lines += [
        "The mean tested t of the `oipx` settings of Part A in the kind stressed, per shape, over the panels with a "
        "figure.",
        "",
        DELISTING_SENTENCE,
        "",
        "| Shape | Setting | t mean |",
        "| :--- | :--- | ---: |",
    ]
    for entry in result["delistingLean"]:
        for row in entry["settings"]:
            lines.append(f"| {entry['shape']} | {row['id']} | {_fmt(row['statMean'])} |")
        lines.append(
            f"| {entry['shape']} | mean over the six `mom` settings (each `rev` setting is its mirror, with minus the "
            f"same figure) | {_fmt(entry['meanOverMomSettings'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def merge(out: str | os.PathLike[str]) -> dict[str, Any]:
    """Merge the shards of a directory into `calibration.json` and `calibration.md`. Refuses to overwrite."""
    out_dir = Path(out)
    json_path, md_path = out_dir / "calibration.json", out_dir / "calibration.md"
    if json_path.exists() or md_path.exists():
        raise CalibrationError("calibration.json or calibration.md exists, nothing is overwritten")
    record, arrays = load_shards(out_dir)
    result = build_result(record, arrays)
    # Both texts are built before either file is written, so a failure leaves nothing that blocks the next merge.
    md_bytes = render_markdown(result).encode("utf-8")
    json_bytes = (json.dumps(result, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes_atomic(md_path, md_bytes)
    _write_bytes_atomic(json_path, json_bytes)
    return result


# 9. Timing


def _peak_memory_mb() -> float:
    """# CHOICE: the peak resident memory of this process in MB (bytes on macOS, KB on Linux), as `calibrate_t1` copies
    the study's own."""
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


TIMING_PROCESSES = 6


def timing_lines(panels: int) -> list[str]:
    """Run `panels` panels of each kind and shape and `panels` view panels per shape on `TIMING_SEED` and describe the
    seconds only. The projection is for the registered design: 3,000 panels of each of the 4 kind and shape pairs and
    500 view panels of each of the 2 shapes. It prints no count and no p value."""
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    lines = [f"timing, panels per kind and shape: {panels}"]
    core_seconds = 0.0
    stages = ("inputs", "scores", "a_books", "a_nulls", "b_books", "b_nulls")
    for k, s in combos():
        totals = dict.fromkeys(stages, 0.0)
        began = time.perf_counter()
        for p in range(panels):
            result = compute_combo(TIMING_SEED, k, s, p, REGISTERED_DRAWS)
            for name in stages:
                totals[name] += result.seconds[name]
        per_panel = (time.perf_counter() - began) / panels
        core_seconds += per_panel * REGISTERED_PANELS
        lines.append(
            f"{KINDS[k]} {SHAPES[s]}: {per_panel:.2f} s per panel, of which inputs and scores "
            f"{(totals['inputs'] + totals['scores']) / panels:.2f}, Part A books {totals['a_books'] / panels:.2f}, "
            f"Part A nulls {totals['a_nulls'] / panels:.2f}, Part B books and nulls "
            f"{(totals['b_books'] + totals['b_nulls']) / panels:.2f}"
        )
    for s, shape in enumerate(SHAPES):
        began = time.perf_counter()
        for p in range(panels):
            compute_view(TIMING_SEED, s, p, REGISTERED_DRAWS)
        per_panel = (time.perf_counter() - began) / panels
        core_seconds += per_panel * VIEW_PANELS
        lines.append(f"view {shape}: {per_panel:.2f} s per panel")
    lines.append(f"peak memory: {_peak_memory_mb():.0f} MB in this process")
    core_hours = core_seconds / 3600.0
    lines.append(f"projected core-hours of the registered design: {core_hours:.1f}")
    # CHOICE: the hours on six processes are the core-hours divided by six, with no allowance for the slower cores of
    # the research server or for processes that slow each other.
    lines.append(f"projected hours on {TIMING_PROCESSES} processes: {core_hours / TIMING_PROCESSES:.1f}")
    return lines


# 10. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_c1m")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="compute the panels of one shard")
    run.add_argument("--mode", choices=("registered", "trial"), required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--shard", default=None, help="<i>/<n>, required in the registered mode")
    run.add_argument("--seed", type=int, default=None, help="trial mode only")
    run.add_argument("--panels", type=int, default=None, help="trial mode only")
    run.add_argument("--draws", type=int, default=None, help="trial mode only")
    run.add_argument("--revision-file", default=None, help="trial mode only")
    merge_parser = sub.add_parser("merge", help="merge the shards of a directory")
    merge_parser.add_argument("--out", required=True)
    timing = sub.add_parser("timing", help="print seconds per panel, no count")
    timing.add_argument("--panels", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            if args.mode == "registered":
                extras = [n for n in ("seed", "panels", "draws", "revision_file") if getattr(args, n) is not None]
                if extras:
                    raise CalibrationError(
                        "the registered mode has no "
                        + ", no ".join(f"--{n.replace('_', '-')}" for n in extras)
                        + " option"
                    )
                if args.shard is None:
                    raise CalibrationError("--shard <i>/<n> is required in the registered mode")
                index, count = parse_shard_spec(args.shard)
                path = run_registered(args.out, index, count)
            else:
                if args.seed is None or args.panels is None:
                    raise CalibrationError("the trial mode needs --seed and --panels")
                index, count = parse_shard_spec(args.shard) if args.shard else (0, 1)
                path = run_trial(
                    args.out,
                    args.seed,
                    args.panels,
                    index,
                    count,
                    draws=args.draws if args.draws is not None else REGISTERED_DRAWS,
                    revision_file=args.revision_file if args.revision_file is not None else REVISION_FILE,
                )
            print(f"shard written: {path}")
        elif args.command == "merge":
            result = merge(args.out)
            print(f"merged: {Path(args.out) / 'calibration.json'} (verdict {result['verdict']})")
        else:
            for line in timing_lines(args.panels):
                print(line)
    except (CalibrationError, RunnerError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    # `-m` runs this file as `__main__`. The module imported elsewhere is the same code, so call the entry point here.
    raise SystemExit(main())
