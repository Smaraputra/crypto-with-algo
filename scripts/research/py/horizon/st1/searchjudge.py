"""Search judge (steps C and E) and its trial on made-up ideas under the exact rules of the search.

WHAT IT DOES
- Defines `Ledger`, `Grid`, `PartSpec`, `Condition`, and `Verdict` for judging settings on `LOOK` (step C) and
  `CHECK` (step E) under sections 3, 4, 5, 7, and 8 of the exact rules of the search.
- Computes `mean`, `lower_end` (10,000-row 10-day piece bootstrap, 5th percentile linear), and `chance`
  (10,000-path 9-piece replay) on `plain`, `no_rise`, or `excess` (NaN entries omitted from `excess`).
- Applies the section 5 item 6 twin-missingness stop (`stop_twins`, no condition number) in step E: fails when
  `missing * 50 > n_total`.
- Accelerates `chance` by folding each day into an associative monoid `(P, M, m, q)` and combining 10 consecutive
  days into piece summaries once per starting day, then joining nine pieces per path in whole arrays. Any path
  whose mean return, lowest month return, or worst account-to-peak ratio falls within `1e-9` of its border (or is
  non-finite) is decided again trade by trade in `(end_ms, fill_ms, coin)` order.
- Generates made-up ideas (`made_up`) per section 8 items 1 and 2 and runs the full trial (`run_trial` and CLI
  `python -m horizon.st1.searchjudge trial [--ideas-scale F]`) without reading any market data. Scaled runs
  (`--ideas-scale` below 1) refuse seeds in 68,800 to 68,899 and print only timing and peak memory.
- `Grid.from_idea` reads choice sizes from `horizon.st1.searchsignals.IDEAS`; idea 8 accepts `sources` of 1 or 2.

SEEDS
`LOWER_END_SEED = 68802`, `CHANCE_SEED = 68803`, and `TRIAL_SEED = 68804` are for registered use only and are used
nowhere else. `TIME_TRIAL_SEED = 68960`, `TIME_CHANCE_SEED = 68961`, and `TIME_LOWER_SEED = 68962` are used when
`--ideas-scale` is below 1. Every function that draws takes its seed as an explicit argument.
"""

import argparse
import math
import resource
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from horizon.st1.searchsignals import IDEAS

REGISTERED_SEED_FIRST = 68_800
REGISTERED_SEED_LAST = 68_899
LOWER_END_SEED = 68802
CHANCE_SEED = 68803
TRIAL_SEED = 68804
TIME_TRIAL_SEED = 68960
TIME_CHANCE_SEED = 68961
TIME_LOWER_SEED = 68962

SIDE_BUY = 1
SIDE_SELL = -1

BLOCK_DAYS = 10
N_PATH_PIECES = 9
N_PATH_MONTHS = 3
PIECES_PER_MONTH = 3

DEFAULT_ROWS = 10_000
DEFAULT_PATHS = 10_000
TRIAL_ROWS = 1_000
TRIAL_PATHS = 1_000

START_ACCOUNT = 100.0
LEVERAGE = 10.0
LEVERAGE_DIVISOR = 1.007
ACCOUNT_FACTOR = LEVERAGE / LEVERAGE_DIVISOR
BP_DENOM = 10_000.0

MIN_MONTH_TRADES = 100
# Ruling of the owner, 2026-12-25.
MIN_CHANCE = 0.30
MIN_MEAN_MONTHLY_RETURN = 0.20
MIN_MONTHLY_RETURN = 0.0
DRAWDOWN_FLOOR = 0.5
BORDER_BAND = 1e-9

TRIAL_MONTHS_C = 14
TRIAL_MONTHS_E = 9
TRIAL_MONTHS_TOTAL = TRIAL_MONTHS_C + TRIAL_MONTHS_E
TRIAL_DAYS_PER_MONTH = 30
TRIAL_DAY_S = 86_400
TRIAL_MONTH_S = TRIAL_DAYS_PER_MONTH * TRIAL_DAY_S
TRIAL_DAYS_C = TRIAL_MONTHS_C * TRIAL_DAYS_PER_MONTH
TRIAL_DAYS_E = TRIAL_MONTHS_E * TRIAL_DAYS_PER_MONTH
TRIAL_DAYS_TOTAL = TRIAL_MONTHS_TOTAL * TRIAL_DAYS_PER_MONTH
TRIAL_POOL_PER_MONTH = 190
TRIAL_KEEP_CHANCE = 0.8
TRIAL_BUY_CHANCE = 0.6
TRIAL_N_COINS = 10
TRIAL_WIN_BP = 30.0
TRIAL_LOSS_BP = -30.0
TRIAL_WIN_COST_BP = 4.0
TRIAL_LOSS_COST_BP = 7.0
TRIAL_DAY_SPREAD = 0.10
TRIAL_RISE_BP = 1.5
TRIAL_EXCESS_SHIFT_BP = 7.1
TRIAL_EXCESS_SPREAD_BP = 6.7
TRIAL_N_SETTINGS = 8

COSTS_ONLY_EDGE_BP = 330.0 / 63.0
# Tuple of (edge_bp, idea_count, fixed_seed_group_number).
TRIAL_GROUPS: tuple[tuple[float, int, int], ...] = (
    (0.0, 1_000, 0),
    (COSTS_ONLY_EDGE_BP, 1_000, 1),
    (6.0, 200, 2),
    (7.0, 200, 6),
    (8.0, 200, 3),
    (10.0, 200, 4),
    (12.0, 200, 5),
)
BAR_EDGE_10_MIN = 0.50
BAR_COSTS_ONLY_MAX = 0.05

LOOK_PIECES: tuple[tuple[int, ...], ...] = (
    (0, 1),
    (2, 3, 4),
    (5, 6, 7),
    (8, 9, 10),
    (11, 12, 13),
)

_RESULT_NAMES = ("plain", "no_rise", "excess")
_STEP_C_COND_KEYS: tuple[str, ...] = ("1", "2", "3", "4", "5")
_STEP_E_COND_SPECS: tuple[tuple[str, int], ...] = (
    ("1", 1),
    ("2_plain", 2),
    ("2_no_rise", 2),
    ("3_plain", 3),
    ("3_no_rise", 3),
    ("3_excess", 3),
    ("4_no_best_coin_plain", 4),
    ("4_no_best_coin_no_rise", 4),
    ("4_no_best_month_plain", 4),
    ("4_no_best_month_no_rise", 4),
)
_TRIAL_GRID_NAMES: tuple[str, ...] = ("k", "choice_1", "choice_2")
_TRIAL_GRID_SIZES: tuple[int, ...] = (2, 2, 2)


@dataclass(frozen=True, slots=True)
class PartSpec:
    """Span and piece layout of one part evaluated by step C or step E."""

    name: str
    n_days: int
    n_months: int
    pieces: tuple[tuple[int, ...], ...] = ()


LOOK_SPEC = PartSpec(name="LOOK", n_days=425, n_months=14, pieces=LOOK_PIECES)
CHECK_SPEC = PartSpec(name="CHECK", n_days=275, n_months=9)
TRIAL_LOOK_SPEC = PartSpec(name="TRIAL_LOOK", n_days=TRIAL_DAYS_C, n_months=TRIAL_MONTHS_C, pieces=LOOK_PIECES)
TRIAL_CHECK_SPEC = PartSpec(name="TRIAL_CHECK", n_days=TRIAL_DAYS_E, n_months=TRIAL_MONTHS_E)


@dataclass(frozen=True, slots=True)
class Ledger:
    """Trade arrays for one setting over one part of the search.

    All arrays are one-dimensional and share the same length. Results are in bp.
    `day` runs from 0 to `n_days - 1`. `month` runs from 0 to `n_months - 1`. `coin` runs from 0 to 9.
    `side` is `SIDE_BUY` (1) or `SIDE_SELL` (-1). `end_ms` and `fill_ms` are UTC milliseconds.
    `excess` holds `NaN` for any trade without 20 twins.
    """

    day: np.ndarray
    month: np.ndarray
    coin: np.ndarray
    side: np.ndarray
    end_ms: np.ndarray
    fill_ms: np.ndarray
    plain: np.ndarray
    no_rise: np.ndarray
    excess: np.ndarray

    def __post_init__(self) -> None:
        day = np.asarray(self.day, dtype=np.int64)
        month = np.asarray(self.month, dtype=np.int64)
        coin = np.asarray(self.coin, dtype=np.int64)
        side = np.asarray(self.side, dtype=np.int8)
        end_ms = np.asarray(self.end_ms, dtype=np.int64)
        fill_ms = np.asarray(self.fill_ms, dtype=np.int64)
        plain = np.asarray(self.plain, dtype=np.float64)
        no_rise = np.asarray(self.no_rise, dtype=np.float64)
        excess = np.asarray(self.excess, dtype=np.float64)

        n = len(day)
        for name, arr in (
            ("day", day),
            ("month", month),
            ("coin", coin),
            ("side", side),
            ("end_ms", end_ms),
            ("fill_ms", fill_ms),
            ("plain", plain),
            ("no_rise", no_rise),
            ("excess", excess),
        ):
            if arr.ndim != 1:
                raise ValueError(f"{name} must be 1D, got shape {arr.shape}")
            if len(arr) != n:
                raise ValueError(f"{name} has length {len(arr)}, expected {n}")

        object.__setattr__(self, "day", day)
        object.__setattr__(self, "month", month)
        object.__setattr__(self, "coin", coin)
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "end_ms", end_ms)
        object.__setattr__(self, "fill_ms", fill_ms)
        object.__setattr__(self, "plain", plain)
        object.__setattr__(self, "no_rise", no_rise)
        object.__setattr__(self, "excess", excess)


@dataclass(frozen=True, slots=True)
class Grid:
    """Choices and sizes of an idea's setting grid, last choice changing fastest."""

    names: tuple[str, ...]
    sizes: tuple[int, ...]
    no_neighbour_axes: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if len(self.names) == 0 or len(self.names) != len(self.sizes):
            raise ValueError("names and sizes must be non-empty and have equal length")
        for size in self.sizes:
            if not isinstance(size, int) or isinstance(size, bool) or size < 1:
                raise ValueError(f"grid size must be a positive int, got {size!r}")
        for axis in self.no_neighbour_axes:
            if not isinstance(axis, int) or isinstance(axis, bool) or not (0 <= axis < len(self.sizes)):
                raise ValueError(f"invalid no_neighbour axis {axis!r}")

    @classmethod
    def from_idea(cls, idea_no: int, sources: int = 2) -> "Grid":
        """Build the setting grid of idea `idea_no` from `horizon.st1.searchsignals.IDEAS`."""
        if idea_no not in IDEAS:
            raise ValueError(f"unknown idea number {idea_no!r}")
        if idea_no == 8 and (isinstance(sources, bool) or sources not in (1, 2)):
            raise ValueError(f"idea 8 sources must be 1 or 2, got {sources!r}")
        idea = IDEAS[idea_no]
        names: list[str] = []
        sizes: list[int] = []
        if idea.thresholds:
            names.append("k")
            sizes.append(2)
        for choice_name, choice_vals in idea.choices:
            names.append(choice_name)
            if idea_no == 8 and choice_name == "source":
                sizes.append(sources)
            else:
                sizes.append(len(choice_vals))
        no_nb: tuple[int, ...] = (0,) if idea_no == 8 else ()
        return cls(names=tuple(names), sizes=tuple(sizes), no_neighbour_axes=no_nb)

    @property
    def count(self) -> int:
        total = 1
        for size in self.sizes:
            total *= size
        return total

    def _validate_setting(self, setting: tuple[int, ...]) -> None:
        if len(setting) != len(self.sizes):
            raise ValueError(f"setting {setting!r} does not match grid rank {len(self.sizes)}")
        for idx, (pos, size) in enumerate(zip(setting, self.sizes, strict=True)):
            if not isinstance(pos, int) or isinstance(pos, bool) or not (0 <= pos < size):
                raise ValueError(f"setting axis {idx} value {pos!r} outside [0, {size})")

    def number(self, setting: tuple[int, ...]) -> int:
        """Return the 1-based setting number, last choice changing fastest."""
        self._validate_setting(setting)
        num = 0
        for pos, size in zip(setting, self.sizes, strict=True):
            num = num * size + pos
        return num + 1

    def setting_from_number(self, number: int) -> tuple[int, ...]:
        """Return the setting tuple for a 1-based setting number."""
        total = self.count
        if not isinstance(number, int) or isinstance(number, bool) or not (1 <= number <= total):
            raise ValueError(f"setting number {number!r} outside [1, {total}]")
        rem = number - 1
        coords: list[int] = [0] * len(self.sizes)
        for idx in range(len(self.sizes) - 1, -1, -1):
            rem, pos = divmod(rem, self.sizes[idx])
            coords[idx] = pos
        return tuple(coords)

    def all_settings(self) -> tuple[tuple[int, ...], ...]:
        """Return all settings in ascending order of `number(setting)`."""
        return tuple(self.setting_from_number(n) for n in range(1, self.count + 1))

    def neighbours(self, setting: tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
        """Return all neighbour settings differing in one allowed choice by one step."""
        self._validate_setting(setting)
        blocked = set(self.no_neighbour_axes)
        out: list[tuple[int, ...]] = []
        for axis, (pos, size) in enumerate(zip(setting, self.sizes, strict=True)):
            if axis in blocked:
                continue
            if pos - 1 >= 0:
                out.append(setting[:axis] + (pos - 1,) + setting[axis + 1 :])
            if pos + 1 < size:
                out.append(setting[:axis] + (pos + 1,) + setting[axis + 1 :])
        return tuple(out)


@dataclass(frozen=True, slots=True)
class Condition:
    """One condition or stop evaluated by step C or step E."""

    key: str
    number: int | None
    value: float | int | None
    passed: bool


@dataclass(frozen=True, slots=True)
class Verdict:
    """Result of step C or step E with every condition evaluated."""

    step: str
    passed: bool
    conditions: tuple[Condition, ...]
    chosen: tuple[int, ...] | None = None
    chosen_number: int | None = None
    excess_missing_share: float | None = None

    def failed_only(self) -> Condition | None:
        """Return the sole failed condition if exactly one failed, otherwise `None`."""
        failed = [cond for cond in self.conditions if not cond.passed]
        return failed[0] if len(failed) == 1 else None

    def condition(self, key: str) -> Condition:
        """Return the condition with the given key."""
        for cond in self.conditions:
            if cond.key == key:
                return cond
        raise KeyError(f"unknown condition key {key!r}")


@dataclass(frozen=True, slots=True)
class TrialGroupResult:
    """Summary of one edge group in the trial on made-up ideas."""

    edge_bp: float
    ideas: int
    through_c: int
    through_e: int
    share: float


@dataclass(frozen=True, slots=True)
class TrialResult:
    """Complete output of the trial on made-up ideas (section 8)."""

    scaled: bool
    ideas_scale: float
    groups: tuple[TrialGroupResult, ...]
    only_fail_c: dict[str, int]
    only_fail_e: dict[str, int]
    bar_edge_10_share: float
    bar_edge_10_met: bool
    bar_costs_only_share: float
    bar_costs_only_met: bool
    exit_code: int


@dataclass(frozen=True, slots=True)
class _BlockTable:
    """Precomputed 10-day piece summaries for `chance`."""

    cnt: np.ndarray
    prod: np.ndarray
    max_pref: np.ndarray
    min_pref: np.ndarray
    worst_ratio: np.ndarray
    s_day: np.ndarray
    s_res: np.ndarray
    monotonic: bool
    day_starts: np.ndarray | None
    day_ends: np.ndarray | None


def _extract_result(ledger: Ledger, result: str) -> tuple[np.ndarray, np.ndarray]:
    """Return `(valid_mask, result_values)` for the requested result column."""
    if result not in _RESULT_NAMES:
        raise ValueError(f"unknown result {result!r}, expected one of {_RESULT_NAMES}")
    if result == "plain":
        vals = ledger.plain
        if not np.all(np.isfinite(vals)):
            raise ValueError("plain results must be finite")
        return np.ones(len(vals), dtype=np.bool_), vals
    if result == "no_rise":
        vals = ledger.no_rise
        if not np.all(np.isfinite(vals)):
            raise ValueError("no_rise results must be finite")
        return np.ones(len(vals), dtype=np.bool_), vals
    vals = ledger.excess
    if np.any(np.isinf(vals)):
        raise ValueError("excess results must not be infinite")
    return ~np.isnan(vals), vals


def _check_days_in_range(days: np.ndarray, n_days: int) -> None:
    if n_days < BLOCK_DAYS:
        raise ValueError(f"n_days must be at least {BLOCK_DAYS}, got {n_days}")
    if len(days) > 0:
        if int(days.min()) < 0 or int(days.max()) >= n_days:
            raise ValueError(f"trade day outside [0, {n_days})")


def _check_months_in_range(months: np.ndarray, n_months: int) -> None:
    if n_months < 1:
        raise ValueError(f"n_months must be positive, got {n_months}")
    if len(months) > 0:
        if int(months.min()) < 0 or int(months.max()) >= n_months:
            raise ValueError(f"trade month outside [0, {n_months})")


def _safe_mean(vals: np.ndarray) -> float | None:
    n = len(vals)
    if n == 0:
        return None
    return math.fsum(float(x) for x in vals) / n


def mean(ledger: Ledger, result: str = "plain") -> float | None:
    """Return the plain average of `result` over valid trades, or `None` if there is none."""
    mask, vals = _extract_result(ledger, result)
    active = vals[mask]
    return _safe_mean(active)


def _lower_end_with_starts(
    ledger: Ledger,
    n_days: int,
    starts: np.ndarray,
    result: str = "plain",
) -> float | None:
    """Compute section 7 item 2 lower end using pre-drawn piece start indices."""
    mask, vals = _extract_result(ledger, result)
    days = ledger.day[mask]
    active = vals[mask]
    _check_days_in_range(days, n_days)
    if len(active) == 0:
        return None

    day_cnt = np.bincount(days, minlength=n_days).astype(np.int64, copy=False)
    day_sum = np.bincount(days, weights=active, minlength=n_days).astype(np.float64, copy=False)

    csum_cnt = np.empty(n_days + 1, dtype=np.int64)
    csum_cnt[0] = 0
    np.cumsum(day_cnt, out=csum_cnt[1:])
    block_cnt = csum_cnt[BLOCK_DAYS:] - csum_cnt[:-BLOCK_DAYS]
    # Direct sum of 10 consecutive days avoids cumulative cancellation across distant days.
    block_sum = (
        day_sum[:-9]
        + day_sum[1:-8]
        + day_sum[2:-7]
        + day_sum[3:-6]
        + day_sum[4:-5]
        + day_sum[5:-4]
        + day_sum[6:-3]
        + day_sum[7:-2]
        + day_sum[8:-1]
        + day_sum[9:]
    )

    row_cnt = block_cnt[starts].sum(axis=1)
    row_sum = block_sum[starts].sum(axis=1)
    safe_cnt = np.where(row_cnt > 0, row_cnt, 1)
    row_vals = np.where(row_cnt > 0, row_sum / safe_cnt, 0.0)
    return float(np.percentile(row_vals, 5, method="linear"))


def lower_end(
    ledger: Ledger,
    n_days: int,
    seed: int,
    rows: int = DEFAULT_ROWS,
    result: str = "plain",
) -> float | None:
    """Return the one-sided 95% lower end (5th percentile, linear) of 10-day piece resampling."""
    if n_days < BLOCK_DAYS:
        raise ValueError(f"n_days must be at least {BLOCK_DAYS}, got {n_days}")
    if rows < 1:
        raise ValueError(f"rows must be positive, got {rows}")
    n_pieces = n_days // BLOCK_DAYS
    n_starts = n_days - (BLOCK_DAYS - 1)
    starts = np.random.default_rng(seed).integers(0, n_starts, size=(rows, n_pieces))
    return _lower_end_with_starts(ledger, n_days, starts, result=result)


# Why joining piece summaries gives the same answer as running trade by trade:
#
# Each trade i inside a piece multiplies the account by g_i = max(0, 1 + factor * r_i) >= 0.
# For a piece B of k trades with prefix products p_0 = 1 and p_i = g_1 * ... * g_i, store:
#   P_B = p_k                         (total product of the piece)
#   M_B = max_{0 <= j <= k} p_j       (highest prefix product, 1 included)
#   m_B = min_{0 <= j <= k} p_j       (lowest prefix product, 1 included)
#   q_B = min_{1 <= i <= k} (p_i / max_{0 <= j <= i} p_j)  (deepest internal fall from a peak inside B; 1 if k = 0)
#
# If a path enters piece B with account A_in > 0, running peak H_in >= A_in, ratio r_in = A_in / H_in in (0, 1],
# and worst ratio seen so far w_in <= r_in, then after trade i in B:
#   A_i = A_in * p_i
#   H_i = max(H_in, A_in * max_{0 <= j <= i} p_j)
#   A_i / H_i = min((A_in / H_in) * p_i, p_i / max_{0 <= j <= i} p_j)
# Taking the minimum over all i in 1..k gives:
#   w_out = min(w_in, r_in * m_B, q_B)
# because w_in <= r_in * 1 makes including p_0 = 1 in m_B harmless. And the account-to-peak ratio exiting B is:
#   r_out = (A_in * P_B) / max(H_in, A_in * M_B) = (r_in * P_B) / max(1, r_in * M_B)
# If r_in == 0, the account was already wiped out, so w_in == 0 and r_out == 0 stay exact.
#
# The same four-tuple (P, M, m, q) forms an associative monoid under concatenation of adjacent trade lists A then B:
#   P_AB = P_A * P_B
#   M_AB = max(M_A, P_A * M_B)
#   m_AB = min(m_A, P_A * m_B)
#   q_AB = min(q_A, (P_A / M_A) * m_B, q_B)
# A single trade with multiplier g maps to (g, max(1, g), min(1, g), min(1, g)), and an empty piece maps to the
# identity (1, 1, 1, 1). Thus folding each day via Hillis-Steele doubling and combining ten consecutive days yields
# exact (up to float64 rounding) summaries for every starting day. Any path whose mean return, lowest month return,
# or worst ratio lands within BORDER_BAND (1e-9) of its border (or is non-finite) is re-run trade by trade.
def _join_monoid(
    lp: np.ndarray,
    lmx: np.ndarray,
    lmn: np.ndarray,
    lq: np.ndarray,
    rp: np.ndarray,
    rmx: np.ndarray,
    rmn: np.ndarray,
    rq: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        p = lp * rp
        mx = np.maximum(lmx, lp * rmx)
        mn = np.minimum(lmn, lp * rmn)
        l_ratio = np.where(lmx > 0.0, lp / lmx, 0.0)
        q = np.minimum(lq, np.minimum(l_ratio * rmn, rq))
    return p, mx, mn, q


def _monoid_from_trades(res: np.ndarray, factor: float) -> tuple[int, float, float, float, float]:
    n = len(res)
    if n == 0:
        return 0, 1.0, 1.0, 1.0, 1.0
    p = 1.0
    mx = 1.0
    mn = 1.0
    q = 1.0
    for r in res:
        g = 1.0 + factor * float(r)
        if g < 0.0:
            g = 0.0
        p *= g
        if p > mx:
            mx = p
        if p < mn:
            mn = p
        if mx > 0.0:
            ratio = p / mx
            if ratio < q:
                q = ratio
    return n, p, mx, mn, q


def _build_block_table(ledger: Ledger, n_days: int, result: str, factor: float) -> _BlockTable:
    mask, vals = _extract_result(ledger, result)
    days = ledger.day[mask]
    ends = ledger.end_ms[mask]
    fills = ledger.fill_ms[mask]
    coins = ledger.coin[mask]
    active = vals[mask]
    _check_days_in_range(days, n_days)

    n_starts = n_days - (BLOCK_DAYS - 1)
    if len(active) == 0:
        ones = np.ones(n_starts, dtype=np.float64)
        return _BlockTable(
            cnt=np.zeros(n_starts, dtype=np.int64),
            prod=ones,
            max_pref=ones,
            min_pref=ones,
            worst_ratio=ones,
            s_day=days,
            s_res=active,
            monotonic=True,
            day_starts=np.zeros(n_days, dtype=np.int64),
            day_ends=np.zeros(n_days, dtype=np.int64),
        )

    order = np.lexsort((coins, fills, ends))
    s_day = days[order]
    s_res = active[order]
    k = len(s_res)
    monotonic = k <= 1 or bool(np.all(s_day[1:] >= s_day[:-1]))

    if not monotonic:
        b_cnt = np.zeros(n_starts, dtype=np.int64)
        b_p = np.ones(n_starts, dtype=np.float64)
        b_mx = np.ones(n_starts, dtype=np.float64)
        b_mn = np.ones(n_starts, dtype=np.float64)
        b_q = np.ones(n_starts, dtype=np.float64)
        for s in range(n_starts):
            piece_mask = (s_day >= s) & (s_day < s + BLOCK_DAYS)
            if np.any(piece_mask):
                cnt_i, p_i, mx_i, mn_i, q_i = _monoid_from_trades(s_res[piece_mask], factor)
                b_cnt[s] = cnt_i
                b_p[s] = p_i
                b_mx[s] = mx_i
                b_mn[s] = mn_i
                b_q[s] = q_i
        return _BlockTable(
            cnt=b_cnt,
            prod=b_p,
            max_pref=b_mx,
            min_pref=b_mn,
            worst_ratio=b_q,
            s_day=s_day,
            s_res=s_res,
            monotonic=False,
            day_starts=None,
            day_ends=None,
        )

    # Locate contiguous day runs inside the (end_ms, fill_ms, coin)-sorted trades.
    seg_end = np.empty(k, dtype=np.bool_)
    if k > 1:
        seg_end[:-1] = s_day[:-1] != s_day[1:]
    seg_end[-1] = True
    end_idx = np.flatnonzero(seg_end)
    uniq_days = s_day[end_idx]
    start_idx = np.empty_like(end_idx)
    start_idx[0] = 0
    if len(end_idx) > 1:
        start_idx[1:] = end_idx[:-1] + 1
    day_lens = end_idx - start_idx + 1
    max_day_len = int(day_lens.max())

    # Fold each day's trades in exact order using segmented Hillis-Steele doubling.
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        g = np.maximum(0.0, 1.0 + factor * s_res)
        p = g.copy()
        mx = np.maximum(1.0, g)
        mn = np.minimum(1.0, g)
        q = mn.copy()

        step = 1
        while step < max_day_len:
            same = s_day[step:] == s_day[:-step]
            if not np.any(same):
                break
            lp = p[:-step]
            lmx = mx[:-step]
            lmn = mn[:-step]
            lq = q[:-step]
            rp = p[step:]
            rmx = mx[step:]
            rmn = mn[step:]
            rq = q[step:]
            new_p = np.where(same, lp * rp, rp)
            new_mx = np.where(same, np.maximum(lmx, lp * rmx), rmx)
            new_mn = np.where(same, np.minimum(lmn, lp * rmn), rmn)
            l_ratio = np.where(lmx > 0.0, lp / lmx, 0.0)
            new_q = np.where(same, np.minimum(lq, np.minimum(l_ratio * rmn, rq)), rq)
            p[step:] = new_p
            mx[step:] = new_mx
            mn[step:] = new_mn
            q[step:] = new_q
            step <<= 1

    day_starts = np.zeros(n_days, dtype=np.int64)
    day_ends = np.zeros(n_days, dtype=np.int64)
    day_starts[uniq_days] = start_idx
    day_ends[uniq_days] = end_idx + 1

    d_cnt = np.zeros(n_days, dtype=np.int64)
    d_p = np.ones(n_days, dtype=np.float64)
    d_mx = np.ones(n_days, dtype=np.float64)
    d_mn = np.ones(n_days, dtype=np.float64)
    d_q = np.ones(n_days, dtype=np.float64)
    d_cnt[uniq_days] = day_lens
    d_p[uniq_days] = p[end_idx]
    d_mx[uniq_days] = mx[end_idx]
    d_mn[uniq_days] = mn[end_idx]
    d_q[uniq_days] = q[end_idx]

    csum_cnt = np.empty(n_days + 1, dtype=np.int64)
    csum_cnt[0] = 0
    np.cumsum(d_cnt, out=csum_cnt[1:])
    b_cnt = csum_cnt[BLOCK_DAYS:] - csum_cnt[:-BLOCK_DAYS]

    # Combine 10 consecutive days with 4 vectorized joins: 1+1=2, 2+2=4, 4+4=8, 8+2=10.
    b2 = _join_monoid(d_p[:-1], d_mx[:-1], d_mn[:-1], d_q[:-1], d_p[1:], d_mx[1:], d_mn[1:], d_q[1:])
    b4 = _join_monoid(b2[0][:-2], b2[1][:-2], b2[2][:-2], b2[3][:-2], b2[0][2:], b2[1][2:], b2[2][2:], b2[3][2:])
    b8 = _join_monoid(b4[0][:-4], b4[1][:-4], b4[2][:-4], b4[3][:-4], b4[0][4:], b4[1][4:], b4[2][4:], b4[3][4:])
    b10 = _join_monoid(b8[0][:-2], b8[1][:-2], b8[2][:-2], b8[3][:-2], b2[0][8:], b2[1][8:], b2[2][8:], b2[3][8:])

    return _BlockTable(
        cnt=b_cnt,
        prod=b10[0],
        max_pref=b10[1],
        min_pref=b10[2],
        worst_ratio=b10[3],
        s_day=s_day,
        s_res=s_res,
        monotonic=True,
        day_starts=day_starts,
        day_ends=day_ends,
    )


def _path_passes_exact(
    table: _BlockTable,
    piece_starts: np.ndarray,
    factor: float,
    dd_floor: float,
    min_trades: int,
) -> bool:
    """Decide one 9-piece path trade by trade in exact `(end_ms, fill_ms, coin)` order."""
    account = START_ACCOUNT
    peak = START_ACCOUNT
    month_returns: list[float] = []
    s_day = table.s_day
    s_res = table.s_res
    day_starts = table.day_starts
    day_ends = table.day_ends

    for m in range(N_PATH_MONTHS):
        month_start = account
        month_trades = 0
        for j in range(PIECES_PER_MONTH):
            s = int(piece_starts[m * PIECES_PER_MONTH + j])
            if table.monotonic and day_starts is not None and day_ends is not None:
                # Handle empty leading or trailing days inside [s, s + BLOCK_DAYS).
                slice_start = -1
                slice_end = 0
                for d in range(s, s + BLOCK_DAYS):
                    ds = int(day_starts[d])
                    de = int(day_ends[d])
                    if de > ds:
                        if slice_start < 0:
                            slice_start = ds
                        slice_end = de
                if slice_start >= 0:
                    piece_res = s_res[slice_start:slice_end]
                else:
                    continue
            else:
                piece_res = s_res[(s_day >= s) & (s_day < s + BLOCK_DAYS)]
            for r in piece_res:
                g = 1.0 + factor * float(r)
                if g < 0.0:
                    g = 0.0
                account *= g
                if account > peak:
                    peak = account
                if not (account > dd_floor * peak):
                    return False
                month_trades += 1
        if month_trades < min_trades:
            return False
        if month_start <= 0.0:
            return False
        month_returns.append(account / month_start - 1.0)

    if min(month_returns) < MIN_MONTHLY_RETURN:
        return False
    mean_ret = (month_returns[0] + month_returns[1] + month_returns[2]) / N_PATH_MONTHS
    return mean_ret >= MIN_MEAN_MONTHLY_RETURN


def _chance_with_starts(
    ledger: Ledger,
    n_days: int,
    starts: np.ndarray,
    result: str = "plain",
) -> float:
    """Compute section 7 item 3 chance to pass using pre-drawn `(paths, 9)` piece starts."""
    # Read module constants dynamically so monkeypatch changes take effect immediately.
    factor = ACCOUNT_FACTOR / BP_DENOM
    dd_floor = DRAWDOWN_FLOOR
    min_trades = MIN_MONTH_TRADES

    n_paths = starts.shape[0]
    table = _build_block_table(ledger, n_days, result, factor)
    if len(table.s_res) == 0:
        return 0.0 if min_trades > 0 else (1.0 if MIN_MEAN_MONTHLY_RETURN <= 0.0 else 0.0)

    cnt = table.cnt[starts]
    month_cnt = cnt.reshape(n_paths, N_PATH_MONTHS, PIECES_PER_MONTH).sum(axis=2)
    ok_cnt = np.all(month_cnt >= min_trades, axis=1)

    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        p_mat = table.prod[starts]
        month_ret = p_mat[:, 0::3] * p_mat[:, 1::3] * p_mat[:, 2::3] - 1.0
        mean_ret = month_ret.mean(axis=1)
        min_ret = month_ret.min(axis=1)

        r_ratio = np.ones(n_paths, dtype=np.float64)
        w_ratio = np.ones(n_paths, dtype=np.float64)
        for j in range(N_PATH_PIECES):
            idx = starts[:, j]
            bj_p = table.prod[idx]
            bj_mx = table.max_pref[idx]
            bj_mn = table.min_pref[idx]
            bj_q = table.worst_ratio[idx]
            w_ratio = np.minimum(w_ratio, np.minimum(r_ratio * bj_mn, bj_q))
            r_ratio = (r_ratio * bj_p) / np.maximum(1.0, r_ratio * bj_mx)

    passed = ok_cnt & (mean_ret >= MIN_MEAN_MONTHLY_RETURN) & (min_ret >= MIN_MONTHLY_RETURN) & (w_ratio > dd_floor)

    near_mean = np.abs(mean_ret - MIN_MEAN_MONTHLY_RETURN) <= BORDER_BAND
    near_low = np.abs(min_ret - MIN_MONTHLY_RETURN) <= BORDER_BAND
    near_dd = np.abs(w_ratio - dd_floor) <= BORDER_BAND
    non_finite = (~np.isfinite(mean_ret)) | (~np.isfinite(min_ret)) | (~np.isfinite(w_ratio))
    recheck = ok_cnt & (near_mean | near_low | near_dd | non_finite)

    if np.any(recheck):
        for row in np.flatnonzero(recheck):
            passed[row] = _path_passes_exact(table, starts[row], factor, dd_floor, min_trades)

    return float(np.count_nonzero(passed)) / n_paths


def chance(
    ledger: Ledger,
    n_days: int,
    seed: int,
    paths: int = DEFAULT_PATHS,
    result: str = "plain",
) -> float:
    """Return the share of random 9-piece paths passing all four rules of section 7 item 3."""
    if n_days < BLOCK_DAYS:
        raise ValueError(f"n_days must be at least {BLOCK_DAYS}, got {n_days}")
    if paths < 1:
        raise ValueError(f"paths must be positive, got {paths}")
    n_starts = n_days - (BLOCK_DAYS - 1)
    starts = np.random.default_rng(seed).integers(0, n_starts, size=(paths, N_PATH_PIECES))
    return _chance_with_starts(ledger, n_days, starts, result=result)


def _normalize_ledgers(
    ledgers: Mapping[tuple[int, ...], Ledger] | Sequence[Ledger],
    grid: Grid,
) -> dict[tuple[int, ...], Ledger]:
    all_settings = grid.all_settings()
    if isinstance(ledgers, Mapping):
        expected = set(all_settings)
        got = set(ledgers.keys())
        if got != expected:
            missing = expected - got
            extra = got - expected
            raise ValueError(f"ledgers keys mismatch: missing={sorted(missing)}, extra={sorted(extra)}")
        return {setting: ledgers[setting] for setting in all_settings}
    if len(ledgers) != len(all_settings):
        raise ValueError(f"expected {len(all_settings)} ledgers for grid, got {len(ledgers)}")
    return {setting: ledgers[idx] for idx, setting in enumerate(all_settings)}


def _mean_without_best(groups: np.ndarray, vals: np.ndarray, n_groups: int) -> float | None:
    """Return mean of `vals` after dropping the group with the largest sum among non-empty groups."""
    if len(vals) == 0:
        return None
    counts = np.bincount(groups, minlength=n_groups)
    present = np.flatnonzero(counts > 0)
    if len(present) <= 1:
        return None
    best_group = int(present[0])
    best_sum = math.fsum(float(x) for x in vals[groups == best_group])
    for g in present[1:]:
        g_int = int(g)
        g_sum = math.fsum(float(x) for x in vals[groups == g_int])
        if g_sum > best_sum:
            best_sum = g_sum
            best_group = g_int
    kept = vals[groups != best_group]
    return _safe_mean(kept)


def _step_c_with_starts(
    ledgers: Mapping[tuple[int, ...], Ledger] | Sequence[Ledger],
    grid: Grid,
    part: PartSpec,
    chance_starts: np.ndarray,
) -> Verdict:
    ledger_map = _normalize_ledgers(ledgers, grid)
    if len(part.pieces) == 0:
        raise ValueError("step C part spec must define pieces for condition 3")
    min_trades = MIN_MONTH_TRADES

    all_settings = grid.all_settings()
    own_chance: dict[tuple[int, ...], float] = {}
    for setting in all_settings:
        led = ledger_map[setting]
        _check_months_in_range(led.month, part.n_months)
        own_chance[setting] = _chance_with_starts(led, part.n_days, chance_starts, result="plain")

    best_setting = all_settings[0]
    best_key: tuple[float, float, int] | None = None
    for setting in all_settings:
        nbs = grid.neighbours(setting)
        low_nb = min([own_chance[setting], *(own_chance[nb] for nb in nbs)])
        key = (low_nb, own_chance[setting], -grid.number(setting))
        if best_key is None or key > best_key:
            best_key = key
            best_setting = setting

    chosen_led = ledger_map[best_setting]
    chosen_num = grid.number(best_setting)

    # Condition 1: at least 100 trades in each month of the part.
    month_counts = np.bincount(chosen_led.month, minlength=part.n_months)
    min_month_cnt = int(month_counts.min())
    c1 = Condition(key="1", number=1, value=min_month_cnt, passed=(min_month_cnt >= min_trades))

    # Condition 2: chosen setting's own chance is at least 0.30.
    chosen_chance = own_chance[best_setting]
    c2 = Condition(key="2", number=2, value=chosen_chance, passed=(chosen_chance >= MIN_CHANCE))

    # Condition 3: mean above zero in at least four of five pieces.
    positive_pieces = 0
    for piece_months in part.pieces:
        in_piece = np.isin(chosen_led.month, piece_months)
        p_mean = _safe_mean(chosen_led.plain[in_piece])
        if p_mean is not None and p_mean > 0.0:
            positive_pieces += 1
    needed_pieces = len(part.pieces) - 1
    c3 = Condition(key="3", number=3, value=positive_pieces, passed=(positive_pieces >= needed_pieces))

    # Condition 4: mean of every neighbour is above zero.
    nb_means: list[float | None] = [mean(ledger_map[nb], result="plain") for nb in grid.neighbours(best_setting)]
    if not nb_means:
        c4 = Condition(key="4", number=4, value=None, passed=True)
    elif any(m is None for m in nb_means):
        c4 = Condition(key="4", number=4, value=None, passed=False)
    else:
        min_nb_mean = min(m for m in nb_means if m is not None)
        c4 = Condition(key="4", number=4, value=min_nb_mean, passed=(min_nb_mean > 0.0))

    # Condition 5: mean without the rise is above zero.
    no_rise_mean = mean(chosen_led, result="no_rise")
    c5 = Condition(
        key="5",
        number=5,
        value=no_rise_mean,
        passed=(no_rise_mean is not None and no_rise_mean > 0.0),
    )

    conds = (c1, c2, c3, c4, c5)
    return Verdict(
        step="C",
        passed=all(c.passed for c in conds),
        conditions=conds,
        chosen=best_setting,
        chosen_number=chosen_num,
    )


def step_c(
    ledgers: Mapping[tuple[int, ...], Ledger] | Sequence[Ledger],
    grid: Grid,
    part: PartSpec = LOOK_SPEC,
    *,
    chance_seed: int = CHANCE_SEED,
    paths: int = DEFAULT_PATHS,
) -> Verdict:
    """Evaluate step C (section 7) over all settings of `grid` and return the `Verdict`."""
    if part.n_days < BLOCK_DAYS:
        raise ValueError(f"part.n_days must be at least {BLOCK_DAYS}, got {part.n_days}")
    if paths < 1:
        raise ValueError(f"paths must be positive, got {paths}")
    n_starts = part.n_days - (BLOCK_DAYS - 1)
    chance_starts = np.random.default_rng(chance_seed).integers(0, n_starts, size=(paths, N_PATH_PIECES))
    return _step_c_with_starts(ledgers, grid, part, chance_starts)


def _step_e_with_starts(
    ledger: Ledger,
    part: PartSpec,
    chance_starts: np.ndarray,
    lower_starts: np.ndarray,
) -> Verdict:
    _check_months_in_range(ledger.month, part.n_months)
    if len(ledger.coin) > 0:
        if int(ledger.coin.min()) < 0 or int(ledger.coin.max()) >= TRIAL_N_COINS:
            raise ValueError(f"trade coin outside [0, {TRIAL_N_COINS})")
    min_trades = MIN_MONTH_TRADES

    n_total = len(ledger.plain)
    missing_twins = int(np.count_nonzero(np.isnan(ledger.excess)))
    excess_missing_share: float | None = None
    if n_total > 0:
        excess_missing_share = float(missing_twins) / n_total
    stop_twins = Condition(
        key="stop_twins",
        number=None,
        value=excess_missing_share,
        passed=(missing_twins * 50 <= n_total),
    )

    # Condition 1: at least 100 trades in each month of the part.
    month_counts = np.bincount(ledger.month, minlength=part.n_months)
    min_month_cnt = int(month_counts.min())
    c1 = Condition(key="1", number=1, value=min_month_cnt, passed=(min_month_cnt >= min_trades))

    # Condition 2: chance at least 0.30, plain and without the rise.
    ch_plain = _chance_with_starts(ledger, part.n_days, chance_starts, result="plain")
    ch_no_rise = _chance_with_starts(ledger, part.n_days, chance_starts, result="no_rise")
    c2_plain = Condition(key="2_plain", number=2, value=ch_plain, passed=(ch_plain >= MIN_CHANCE))
    c2_no_rise = Condition(key="2_no_rise", number=2, value=ch_no_rise, passed=(ch_no_rise >= MIN_CHANCE))

    # Condition 3: lower end above zero, plain, without the rise, and as excess.
    lo_plain = _lower_end_with_starts(ledger, part.n_days, lower_starts, result="plain")
    lo_no_rise = _lower_end_with_starts(ledger, part.n_days, lower_starts, result="no_rise")
    lo_excess = _lower_end_with_starts(ledger, part.n_days, lower_starts, result="excess")
    c3_plain = Condition(key="3_plain", number=3, value=lo_plain, passed=(lo_plain is not None and lo_plain > 0.0))
    c3_no_rise = Condition(
        key="3_no_rise",
        number=3,
        value=lo_no_rise,
        passed=(lo_no_rise is not None and lo_no_rise > 0.0),
    )
    c3_excess = Condition(
        key="3_excess",
        number=3,
        value=lo_excess,
        passed=(lo_excess is not None and lo_excess > 0.0),
    )

    # Condition 4: mean above zero without best coin and without best month, plain and without the rise.
    m_coin_plain = _mean_without_best(ledger.coin, ledger.plain, TRIAL_N_COINS)
    m_coin_no_rise = _mean_without_best(ledger.coin, ledger.no_rise, TRIAL_N_COINS)
    m_month_plain = _mean_without_best(ledger.month, ledger.plain, part.n_months)
    m_month_no_rise = _mean_without_best(ledger.month, ledger.no_rise, part.n_months)
    c4_cp = Condition(
        key="4_no_best_coin_plain",
        number=4,
        value=m_coin_plain,
        passed=(m_coin_plain is not None and m_coin_plain > 0.0),
    )
    c4_cn = Condition(
        key="4_no_best_coin_no_rise",
        number=4,
        value=m_coin_no_rise,
        passed=(m_coin_no_rise is not None and m_coin_no_rise > 0.0),
    )
    c4_mp = Condition(
        key="4_no_best_month_plain",
        number=4,
        value=m_month_plain,
        passed=(m_month_plain is not None and m_month_plain > 0.0),
    )
    c4_mn = Condition(
        key="4_no_best_month_no_rise",
        number=4,
        value=m_month_no_rise,
        passed=(m_month_no_rise is not None and m_month_no_rise > 0.0),
    )

    conds = (c1, c2_plain, c2_no_rise, c3_plain, c3_no_rise, c3_excess, c4_cp, c4_cn, c4_mp, c4_mn, stop_twins)
    return Verdict(
        step="E",
        passed=all(c.passed for c in conds),
        conditions=conds,
        excess_missing_share=excess_missing_share,
    )


def step_e(
    ledger: Ledger,
    part: PartSpec = CHECK_SPEC,
    *,
    chance_seed: int = CHANCE_SEED,
    lower_seed: int = LOWER_END_SEED,
    paths: int = DEFAULT_PATHS,
    rows: int = DEFAULT_ROWS,
) -> Verdict:
    """Evaluate step E (section 7) on one setting's ledger and return the `Verdict`."""
    if part.n_days < BLOCK_DAYS:
        raise ValueError(f"part.n_days must be at least {BLOCK_DAYS}, got {part.n_days}")
    if paths < 1:
        raise ValueError(f"paths must be positive, got {paths}")
    if rows < 1:
        raise ValueError(f"rows must be positive, got {rows}")
    n_starts = part.n_days - (BLOCK_DAYS - 1)
    n_pieces = part.n_days // BLOCK_DAYS
    chance_starts = np.random.default_rng(chance_seed).integers(0, n_starts, size=(paths, N_PATH_PIECES))
    lower_starts = np.random.default_rng(lower_seed).integers(0, n_starts, size=(rows, n_pieces))
    return _step_e_with_starts(ledger, part, chance_starts, lower_starts)


def made_up(
    edge_bp: float,
    seed_parts: int | Sequence[int] | np.random.Generator,
    *,
    months_c: int = TRIAL_MONTHS_C,
    months_e: int = TRIAL_MONTHS_E,
    days_per_month: int = TRIAL_DAYS_PER_MONTH,
    pool_per_month: int = TRIAL_POOL_PER_MONTH,
    keep_chance: float = TRIAL_KEEP_CHANCE,
    buy_chance: float = TRIAL_BUY_CHANCE,
    n_settings: int = TRIAL_N_SETTINGS,
) -> tuple[tuple[Ledger, ...], tuple[Ledger, ...]]:
    """Generate one made-up idea's step C and step E ledgers per section 8 items 1 and 2."""
    if isinstance(seed_parts, np.random.Generator):
        rng = seed_parts
    else:
        rng = np.random.default_rng(seed_parts)

    total_months = months_c + months_e
    total_days = total_months * days_per_month
    days_c = months_c * days_per_month
    month_s = days_per_month * TRIAL_DAY_S
    n_pool = total_months * pool_per_month

    month_arr = np.repeat(np.arange(total_months, dtype=np.int64), pool_per_month)
    sec_in_month = rng.integers(0, month_s, size=n_pool, dtype=np.int64)
    day_arr = month_arr * days_per_month + (sec_in_month // TRIAL_DAY_S)
    end_ms = (month_arr * month_s + sec_in_month) * 1000
    fill_ms = end_ms
    coin_arr = rng.integers(0, TRIAL_N_COINS, size=n_pool, dtype=np.int64)
    is_buy = rng.random(n_pool) < buy_chance
    side_arr = np.where(is_buy, SIDE_BUY, SIDE_SELL).astype(np.int8)

    # Sort pool once by (end_ms, fill_ms, coin) so every setting subset stays ordered.
    order = np.lexsort((coin_arr, fill_ms, end_ms))
    month_arr = month_arr[order]
    day_arr = day_arr[order]
    end_ms = end_ms[order]
    fill_ms = fill_ms[order]
    coin_arr = coin_arr[order]
    is_buy = is_buy[order]
    side_arr = side_arr[order]

    # One normal draw per day shared by all coins and settings, clipped to [0, 1].
    p_day = np.clip(0.5 + edge_bp / 60.0 + rng.normal(0.0, TRIAL_DAY_SPREAD, size=total_days), 0.0, 1.0)
    win = rng.random(n_pool) < p_day[day_arr]
    no_rise = np.where(win, TRIAL_WIN_BP - TRIAL_WIN_COST_BP, TRIAL_LOSS_BP - TRIAL_LOSS_COST_BP)
    rise = np.where(is_buy, TRIAL_RISE_BP, -TRIAL_RISE_BP)
    plain = no_rise + rise
    excess = plain - rise + TRIAL_EXCESS_SHIFT_BP + rng.normal(0.0, TRIAL_EXCESS_SPREAD_BP, size=n_pool)

    keep = rng.random((n_settings, n_pool)) < keep_chance
    in_c = month_arr < months_c
    in_e = ~in_c

    c_ledgers: list[Ledger] = []
    e_ledgers: list[Ledger] = []
    for s_idx in range(n_settings):
        k_c = keep[s_idx] & in_c
        k_e = keep[s_idx] & in_e
        c_ledgers.append(
            Ledger(
                day=day_arr[k_c],
                month=month_arr[k_c],
                coin=coin_arr[k_c],
                side=side_arr[k_c],
                end_ms=end_ms[k_c],
                fill_ms=fill_ms[k_c],
                plain=plain[k_c],
                no_rise=no_rise[k_c],
                excess=excess[k_c],
            )
        )
        e_ledgers.append(
            Ledger(
                day=day_arr[k_e] - days_c,
                month=month_arr[k_e] - months_c,
                coin=coin_arr[k_e],
                side=side_arr[k_e],
                end_ms=end_ms[k_e],
                fill_ms=fill_ms[k_e],
                plain=plain[k_e],
                no_rise=no_rise[k_e],
                excess=excess[k_e],
            )
        )

    return tuple(c_ledgers), tuple(e_ledgers)


def run_trial(
    *,
    ideas_scale: float = 1.0,
    trial_seed: int = TRIAL_SEED,
    chance_seed: int = CHANCE_SEED,
    lower_seed: int = LOWER_END_SEED,
    paths: int = TRIAL_PATHS,
    rows: int = TRIAL_ROWS,
) -> TrialResult:
    """Run the full trial of section 8 on made-up ideas without reading market data."""
    if not math.isfinite(ideas_scale) or ideas_scale <= 0.0 or ideas_scale > 1.0:
        raise ValueError(f"ideas_scale must be in (0, 1], got {ideas_scale!r}")
    if paths < 1:
        raise ValueError(f"paths must be positive, got {paths}")
    if rows < 1:
        raise ValueError(f"rows must be positive, got {rows}")

    scaled = ideas_scale < 1.0
    if scaled:
        for name, seed_val in (
            ("trial_seed", trial_seed),
            ("chance_seed", chance_seed),
            ("lower_seed", lower_seed),
        ):
            if REGISTERED_SEED_FIRST <= seed_val <= REGISTERED_SEED_LAST:
                raise ValueError(
                    f"{name}={seed_val} lies in registered seed block "
                    f"{REGISTERED_SEED_FIRST}..{REGISTERED_SEED_LAST} and is refused when ideas_scale < 1"
                )
    grid = Grid(names=_TRIAL_GRID_NAMES, sizes=_TRIAL_GRID_SIZES)

    n_starts_c = TRIAL_LOOK_SPEC.n_days - (BLOCK_DAYS - 1)
    n_starts_e = TRIAL_CHECK_SPEC.n_days - (BLOCK_DAYS - 1)
    n_pieces_e = TRIAL_CHECK_SPEC.n_days // BLOCK_DAYS
    chance_starts_c = np.random.default_rng(chance_seed).integers(0, n_starts_c, size=(paths, N_PATH_PIECES))
    chance_starts_e = np.random.default_rng(chance_seed).integers(0, n_starts_e, size=(paths, N_PATH_PIECES))
    lower_starts_e = np.random.default_rng(lower_seed).integers(0, n_starts_e, size=(rows, n_pieces_e))

    only_fail_c: dict[str, int] = dict.fromkeys(_STEP_C_COND_KEYS, 0)
    only_fail_e: dict[str, int] = {key: 0 for key, _ in _STEP_E_COND_SPECS}
    group_results: list[TrialGroupResult] = []

    for edge_bp, base_count, g_seed in TRIAL_GROUPS:
        n_ideas = max(1, round(base_count * ideas_scale)) if scaled else base_count
        through_c = 0
        through_e = 0
        for i_idx in range(n_ideas):
            c_ledgers, e_ledgers = made_up(edge_bp, [trial_seed, g_seed, i_idx])
            v_c = _step_c_with_starts(c_ledgers, grid, TRIAL_LOOK_SPEC, chance_starts_c)
            if v_c.passed:
                through_c += 1
                chosen_num = v_c.chosen_number
                if chosen_num is None:
                    raise RuntimeError("step C passed without a chosen setting")
                v_e = _step_e_with_starts(e_ledgers[chosen_num - 1], TRIAL_CHECK_SPEC, chance_starts_e, lower_starts_e)
                if v_e.passed:
                    through_e += 1
                else:
                    sole_e = v_e.failed_only()
                    if sole_e is not None and sole_e.key in only_fail_e:
                        only_fail_e[sole_e.key] += 1
            else:
                sole_c = v_c.failed_only()
                if sole_c is not None:
                    only_fail_c[sole_c.key] += 1

        share = through_e / n_ideas
        group_results.append(
            TrialGroupResult(
                edge_bp=edge_bp,
                ideas=n_ideas,
                through_c=through_c,
                through_e=through_e,
                share=share,
            )
        )

    by_edge = {grp.edge_bp: grp.share for grp in group_results}
    costs_only_share = by_edge[COSTS_ONLY_EDGE_BP]
    edge_10_share = by_edge[10.0]
    bar_edge_10_met = edge_10_share >= BAR_EDGE_10_MIN
    bar_costs_only_met = costs_only_share <= BAR_COSTS_ONLY_MAX
    exit_code = 0 if (scaled or (bar_edge_10_met and bar_costs_only_met)) else 3

    return TrialResult(
        scaled=scaled,
        ideas_scale=ideas_scale,
        groups=tuple(group_results),
        only_fail_c=only_fail_c,
        only_fail_e=only_fail_e,
        bar_edge_10_share=edge_10_share,
        bar_edge_10_met=bar_edge_10_met,
        bar_costs_only_share=costs_only_share,
        bar_costs_only_met=bar_costs_only_met,
        exit_code=exit_code,
    )


def _format_trial_report(result: TrialResult) -> list[str]:
    lines: list[str] = []
    if result.scaled:
        lines.append(f"SCALED {result.ideas_scale}")
    for grp in result.groups:
        lines.append(
            f"GROUP edge {grp.edge_bp:.2f} bp ideas {grp.ideas} "
            f"through_C {grp.through_c} through_E {grp.through_e} share {grp.share:.4f}"
        )
    for key in _STEP_C_COND_KEYS:
        lines.append(f"ONLY_FAIL C {key} {result.only_fail_c[key]}")
    for key, _ in _STEP_E_COND_SPECS:
        lines.append(f"ONLY_FAIL E {key} {result.only_fail_e[key]}")
    edge_word = "met" if result.bar_edge_10_met else "missed"
    costs_word = "met" if result.bar_costs_only_met else "missed"
    lines.append(f"BAR edge 10 bp share {result.bar_edge_10_share:.4f} at least 0.50 {edge_word}")
    lines.append(f"BAR costs only share {result.bar_costs_only_share:.4f} at most 0.05 {costs_word}")
    lines.append(f"TRIAL_DONE {result.exit_code}")
    return lines


def _max_rss_mib() -> int:
    rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if sys.platform == "darwin":
        return round(rss / (1024 * 1024))
    return round(rss / 1024)


def _format_scaled_report(result: TrialResult, seconds: float, mib: int) -> list[str]:
    total_ideas = sum(grp.ideas for grp in result.groups)
    return [
        f"SCALED {result.ideas_scale}",
        f"IDEAS {total_ideas}",
        f"SECONDS {seconds:.1f}",
        f"MIB {mib}",
        "TRIAL_TIME_DONE 0",
    ]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m horizon.st1.searchjudge")
    sub = parser.add_subparsers(dest="command", required=True)
    trial_parser = sub.add_parser("trial", help="Run the made-up idea trial of section 8.")
    trial_parser.add_argument(
        "--ideas-scale",
        type=float,
        default=1.0,
        help="Scale factor in (0, 1] applied to each group's idea count for a quick look.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for `python -m horizon.st1.searchjudge trial [--ideas-scale F]`."""
    args = _build_parser().parse_args(argv)
    if args.command == "trial":
        is_scaled = args.ideas_scale < 1.0
        if args.ideas_scale == 1.0:
            trial_seed = TRIAL_SEED
            chance_seed = CHANCE_SEED
            lower_seed = LOWER_END_SEED
        else:
            trial_seed = TIME_TRIAL_SEED
            chance_seed = TIME_CHANCE_SEED
            lower_seed = TIME_LOWER_SEED
        t0 = time.perf_counter()
        try:
            res = run_trial(
                ideas_scale=args.ideas_scale,
                trial_seed=trial_seed,
                chance_seed=chance_seed,
                lower_seed=lower_seed,
                paths=TRIAL_PATHS,
                rows=TRIAL_ROWS,
            )
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        elapsed = time.perf_counter() - t0
        if is_scaled:
            for line in _format_scaled_report(res, elapsed, _max_rss_mib()):
                print(line)
            return 0
        for line in _format_trial_report(res):
            print(line)
        return res.exit_code
    print(f"REFUSED: unknown command {args.command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
