"""The calibration of the two nulls of study C1m, on synthetic panels: the design, its hash, the computation of one
panel and the lines of the verdict. SANDBOX, calibration on synthetic data, no market data read, nothing charged.

The specification is the study brief `briefs/C1m-carry-positioning-draft5.md` ("The registered calibration for C1m",
"Candidates and the stale-score twin", "Funding as an input and as a cost" and "Corrections found at the build
reviews", items 1 to 8) and build brief 31f. The registered seed is `c1m_declaration.CALIBRATION_SEED`. The module reads
no file and no market data, prints nothing, and charges nothing. `compute_combo`, `synthetic_inputs` and `compute_view`
refuse the registered seed unless `registered=True`.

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

import hashlib
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import book, c1m_declaration, calibrate_x1, synth
from sandbox.c1m_declaration import C1mCell
from sandbox.c1m_features import RATIO_COLUMNS, DailyInputs, Scores, scores_from_daily, signal_matrix
from sandbox.calibrate_x1 import (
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
    REGISTERED_DRAWS,
    REGISTERED_PANELS,
    TOLERANCE,
    VIEW_PANELS,
    CalibrationError,
    combos,
    count_at_most,
    scaled_line,
)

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
        "lookbacks": [1, 7, 30],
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
    lookbacks = (1, 7, 30)
    return ScoreSet(
        base=scores_from_daily(si.daily[0], lookbacks=lookbacks),
        stressed=scores_from_daily(si.daily[1], lookbacks=lookbacks, names=("fdelta",)),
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
