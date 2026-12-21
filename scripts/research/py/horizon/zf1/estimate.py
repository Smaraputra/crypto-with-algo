"""The estimator, the data clauses, the verdict and the view helpers of horizon-zf1 (lock draft 16, rules 7 to 10), as
functions on numbers and numpy arrays.

This module reads no file, no price and no account id. Its inputs are the sums that a later part (the accumulator of
Part A1) builds per spec, week and market: a `Sums` (one row per eligible market-week) and a `Hist` (the histogram of
the clipped values of one spec and one class, by week).

IMPORTS: the standard library, numpy, scipy and `horizon.zf1.lock`, nothing else. This module defines no number of
rules 7 to 10: every one comes from `lock`. Only 0, 1, 2, 0.0, 0.5, 1.0 and 2.0 appear as literals (a test reads this
file's syntax tree and asserts it).

ORDER OF ROWS: every function orders the rows by (week, market) before it adds anything up, so any row order gives the
same result to the last bit.

N/A: a figure that cannot be formed is the marker `NA` with a reason word in a `reasons` mapping, never a fabricated
zero and never an exception, for the reported views of rule 10. The judged leg is the exception: `judge_leg` raises
`NonFiniteStop` (rule 9 item 3) before any clause or verdict is computed.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

import numpy as np
from scipy import stats

from horizon.zf1 import lock

# ---------------------------------------------------------------- markers and words


class _NotAvailable:
    """The type of the one n/a marker."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NA"


NA = _NotAvailable()
Figure = float | _NotAvailable

REASON_TOO_FEW_WEEKS = "too few weeks"
REASON_NOT_FINITE = "not finite"
REASON_EMPTY = "empty"

KIND_DIFFERENCE = "difference"
KIND_EQUAL_WEIGHT = "equal_weight"
KIND_LEVEL = "level"
KINDS = (KIND_DIFFERENCE, KIND_EQUAL_WEIGHT, KIND_LEVEL)

OUTCOME_PASS = "PASS"
OUTCOME_FAIL = "FAIL"
OUTCOME_UNDECIDED = "CANNOT BE DECIDED"
FORM_MEASURED_COST = "with a measured cost"
FORM_TOO_WIDE = "too wide"
FORM_SIZE_UNRESOLVED = "shown, size unresolved"
FORM_DATA_CLAUSE = "data clause"

FIGURE_NAMES = ("theta", "sd", "r", "r_plus", "se", "lo", "hi", "h", "h_lo", "h_hi")


class NonFiniteStop(RuntimeError):
    """A value of U_v, theta, r or SE of a registered leg is not finite (rule 9 item 3). The text is a fixed sentence
    that names the quantity and holds no digit and no value. It is not a `DataError`: this module imports no `data`."""


def _stop_text(name: str) -> str:
    return f"a figure of a registered leg is not finite: {name}"


# ---------------------------------------------------------------- inputs

_SUMS_INT_FIELDS = ("week", "market", "cells", "n_def_a", "n_def_b", "n_undef_a", "n_undef_b")
_SUMS_FLOAT_FIELDS = ("sum_wd", "sum_w", "s_star", "sum_clip_a", "sum_clip_b")


@dataclass(frozen=True, eq=False)
class Sums:
    """The per-week, per-market sums of one spec, as parallel arrays, one row per eligible (week, market) that has any
    unit. `a` and `b` are the two class slots (judged legs: a = Z, b = P). A level view leaves slot `b` at 0."""

    week: np.ndarray
    market: np.ndarray
    sum_wd: np.ndarray
    sum_w: np.ndarray
    cells: np.ndarray
    s_star: np.ndarray
    n_def_a: np.ndarray
    n_def_b: np.ndarray
    n_undef_a: np.ndarray
    n_undef_b: np.ndarray
    sum_clip_a: np.ndarray
    sum_clip_b: np.ndarray

    def __post_init__(self) -> None:
        # CHOICE: the refusals hold the field name and no digit and no value, so a refused input leaks nothing.
        for name in _SUMS_INT_FIELDS:
            _check_array("Sums", name, getattr(self, name), np.int64)
        for name in _SUMS_FLOAT_FIELDS:
            _check_array("Sums", name, getattr(self, name), np.float64)
        for name in _SUMS_INT_FIELDS[1:] + _SUMS_FLOAT_FIELDS:
            if getattr(self, name).size != self.week.size:
                raise ValueError(f"Sums.{name} differs in length from Sums.week")
        for name in ("cells", "n_def_a", "n_def_b", "n_undef_a", "n_undef_b"):
            if (getattr(self, name) < 0).any():
                raise ValueError(f"Sums.{name} holds a negative count")
        for name in ("sum_wd", "sum_w", "sum_clip_a", "sum_clip_b"):
            if not np.isfinite(getattr(self, name)).all():
                raise ValueError(f"Sums.{name} holds a value that is not finite")
        if not (np.isfinite(self.s_star) & (self.s_star > 0)).all():
            raise ValueError("Sums.s_star holds a value that is not finite or not above zero")
        if ((self.cells > 0) & (self.sum_w <= 0)).any():
            raise ValueError("Sums.sum_w is not above zero in a row with usable cells")
        empty = self.cells == 0
        if (empty & (self.sum_wd != 0)).any():
            raise ValueError("Sums.sum_wd is not zero in a row without usable cells")
        if (empty & (self.sum_w != 0)).any():
            raise ValueError("Sums.sum_w is not zero in a row without usable cells")
        if self.week.size:
            pairs = np.stack([self.week, self.market], axis=1)
            if np.unique(pairs, axis=0).shape[0] != self.week.size:
                raise ValueError("Sums holds a duplicate row of week and market")


@dataclass(frozen=True, eq=False)
class Hist:
    """The histogram of the clipped values of the defined units of one spec and one class slot, by week (pooled over
    the spec's markets): `week` one row per week, `counts` weeks by `bin_count()`."""

    week: np.ndarray
    counts: np.ndarray

    def __post_init__(self) -> None:
        _check_array("Hist", "week", self.week, np.int64)
        if not isinstance(self.counts, np.ndarray) or self.counts.dtype != np.int64 or self.counts.ndim != 2:
            raise ValueError("Hist.counts must be a two-dimensional array of integer counts")
        if self.counts.shape[0] != self.week.size:
            raise ValueError("Hist.counts differs in length from Hist.week")
        if self.counts.shape[1] != bin_count():
            raise ValueError("Hist.counts does not hold the bin count of the lock")
        if (self.counts < 0).any():
            raise ValueError("Hist.counts holds a negative count")
        if np.unique(self.week).size != self.week.size:
            raise ValueError("Hist.week holds a duplicate week")


def _check_array(owner: str, name: str, arr: Any, dtype: type) -> None:
    if not isinstance(arr, np.ndarray) or arr.dtype != dtype or arr.ndim != 1:
        raise ValueError(f"{owner}.{name} must be a one-dimensional array of its declared type")


# ---------------------------------------------------------------- results


@dataclass(frozen=True, eq=False)
class WeekSeries:
    """The weeks used (date order), their week values `U_v`, and the kept weeks given but not used."""

    weeks: np.ndarray
    u: np.ndarray
    left_out: np.ndarray


@dataclass(frozen=True)
class Estimate:
    n: int
    theta: float
    sd: float
    r: float
    r_plus: float
    se: float
    t: float
    lo: float
    hi: float


@dataclass(frozen=True)
class Harm:
    leg: str
    h: float
    h_lo: float
    h_hi: float


@dataclass(frozen=True)
class Clause:
    """One data clause. `figure` is the kept weeks for (x), the tuple (share a, share b, gap) of `Fraction`s or None
    for (y), and the recovery for (z). `held` is None when the clause is not applied."""

    figure: Any
    held: bool | None
    applied: bool


@dataclass(frozen=True)
class ClauseResult:
    x: Clause
    y: Clause
    z: Clause
    failed: tuple[str, ...]


@dataclass(frozen=True)
class Verdict:
    kill_line_contains_zero: bool
    outcome: str
    form: str | None
    failed_clauses: tuple[str, ...]


@dataclass(frozen=True)
class LegResult:
    leg: str
    registered: bool
    series: WeekSeries | None
    estimate: Estimate | None
    harm: Harm | None
    clauses: ClauseResult | None
    verdict: Verdict | None


@dataclass(frozen=True)
class ViewResult:
    weeks_used: int
    left_out: int
    x_held: bool
    theta: Figure
    sd: Figure
    r: Figure
    r_plus: Figure
    se: Figure
    lo: Figure
    hi: Figure
    h: Figure
    h_lo: Figure
    h_hi: Figure
    reasons: Mapping[str, str]


@dataclass(frozen=True)
class LeaveOneOut:
    lowest: Figure
    highest: Figure
    markets: int
    na_count: int
    reasons: Mapping[str, str]


@dataclass(frozen=True)
class MarketEstimate:
    market: int
    weeks_used: int
    h: Figure
    h_lo: Figure
    h_hi: Figure
    h_part: Figure
    h_lo_part: Figure
    h_hi_part: Figure
    h_plain: Figure
    reasons: Mapping[str, str]


@dataclass(frozen=True)
class LineCount:
    at_or_above: int
    na_count: int


@dataclass(frozen=True, eq=False)
class WeekShares:
    weeks: np.ndarray
    share: np.ndarray


@dataclass(frozen=True)
class FloorCap:
    at_floor: int
    at_cap: int
    weight_floor: float
    weight_cap: float
    share_floor: Figure
    share_cap: Figure


@dataclass(frozen=True)
class Median:
    """A median read from a histogram, or n/a with its reason word."""

    value: Figure
    reason: str | None


# ---------------------------------------------------------------- helpers


def _check_s_ref(s_ref: float) -> None:
    if not math.isfinite(s_ref) or not s_ref > 0:
        raise ValueError("s_ref must be finite and above zero")


def _check_leg(leg: str) -> None:
    if leg not in lock.LEGS:
        raise ValueError("the leg is not one of the legs of the lock")


def _week_set(weeks: Iterable[int]) -> np.ndarray:
    """The distinct weeks of any iterable, in date order, as int64."""
    return np.unique(np.fromiter(weeks, dtype=np.int64))


def _ordered(sums: Sums, markets: Iterable[int] | None = None) -> Sums:
    """The rows of `sums` (only those of `markets` when given) ordered by (week, market)."""
    if markets is not None:
        keep = np.isin(sums.market, np.fromiter(markets, dtype=np.int64))
        sums = Sums(**{f.name: getattr(sums, f.name)[keep] for f in dataclasses.fields(sums)})
    order = np.lexsort((sums.market, sums.week))
    return Sums(**{f.name: getattr(sums, f.name)[order] for f in dataclasses.fields(sums)})


def _scaled_rows(sums: Sums, s_ref: float) -> np.ndarray:
    return sums.sum_wd * s_ref / sums.s_star


def _weekly(sums: Sums, columns: Sequence[np.ndarray]) -> tuple[np.ndarray, list[np.ndarray]]:
    """The weeks (date order) and the per-week sums of float64 columns of the rows of `sums`, which must be ordered."""
    weeks, inverse = np.unique(sums.week, return_inverse=True)
    if weeks.size == 0:
        return weeks, [np.zeros(0) for _ in columns]
    inverse = inverse.reshape(-1)
    return weeks, [np.bincount(inverse, weights=col, minlength=weeks.size) for col in columns]


def _select(weeks: np.ndarray, num: np.ndarray, den: np.ndarray, has: np.ndarray, kept: np.ndarray) -> WeekSeries:
    """The kept weeks in which the view has a unit, with their value `num / den`, and the kept weeks left out."""
    used = np.isin(weeks, kept) & has
    used_weeks = weeks[used]
    return WeekSeries(
        weeks=used_weeks,
        u=num[used] / den[used],
        left_out=kept[~np.isin(kept, used_weeks)],
    )


def _figure(value: float, name: str, reasons: dict[str, str]) -> Figure:
    if math.isfinite(value):
        return float(value)
    reasons[name] = REASON_NOT_FINITE
    return NA


# ---------------------------------------------------------------- rule 7: cells, scaling, week values, estimate


def cell_values(
    n_z: np.ndarray, sum_z: np.ndarray, n_p: np.ndarray, sum_p: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Rule 7 item 1: per usable cell `d = sum_z / n_z - sum_p / n_p` and `w = n_z x n_p / (n_z + n_p)`.

    A cell with `n_z < 1` or `n_p < 1` is not usable and is a ValueError. Part A1 calls this, so the formula has one
    definition.
    """
    nz = np.asarray(n_z, dtype=np.float64)
    np_ = np.asarray(n_p, dtype=np.float64)
    if (nz < 1).any() or (np_ < 1).any():
        raise ValueError("a cell with no unit of a class is not usable")
    d = np.asarray(sum_z, dtype=np.float64) / nz - np.asarray(sum_p, dtype=np.float64) / np_
    return d, nz * np_ / (nz + np_)


def scaled_week_market(sums: Sums, s_ref: float) -> np.ndarray:
    """Rule 7 item 2: `sum(w x e)` per row, as `sum_wd x s_ref / s_star`. Applied per market-week, never per cell. The
    result is aligned to the rows of `sums` as given."""
    _check_s_ref(s_ref)
    return _scaled_rows(sums, s_ref)


def week_values(sums: Sums, s_ref: float, kept_weeks: Iterable[int] | None = None) -> WeekSeries:
    """Rule 7 item 3: per week `U_v = sum of scaled sums / sum of sum_w` over the rows of the week.

    With `kept_weeks=None` (a judged leg) a week is kept when its usable cells number at least `MIN_CELLS_WEEK`. With
    a given set (a view of rule 10) the view uses those weeks in which it has a usable cell, and the others are
    counted as left out.
    """
    _check_s_ref(s_ref)
    ordered = _ordered(sums)
    weeks, (scaled, sum_w, cells) = _weekly(
        ordered, [_scaled_rows(ordered, s_ref), ordered.sum_w, ordered.cells.astype(np.float64)]
    )
    if kept_weeks is None:
        keep = cells >= lock.MIN_CELLS_WEEK
        return WeekSeries(weeks=weeks[keep], u=scaled[keep] / sum_w[keep], left_out=np.zeros(0, dtype=np.int64))
    return _select(weeks, scaled, sum_w, cells > 0, _week_set(kept_weeks))


def estimate(u: Sequence[float] | np.ndarray) -> Estimate:
    """Rule 7 items 4 and 5 on the week values in date order. A value that cannot be formed is NaN, no exception."""
    arr = np.asarray(u, dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError("the week values must be one-dimensional")
    n = int(arr.size)
    nan = math.nan
    # numpy.mean on float64, never an exact mean: a series of equal values that are not exact in float64 then keeps a
    # nonzero denominator of r, as the text writes it.
    theta = float(np.mean(arr)) if n >= 1 else nan
    sd = float(np.std(arr, ddof=1)) if n >= 2 else nan
    r = nan
    if n >= 2:
        dev = arr - theta
        den = float(np.sum(dev * dev))
        num = float(np.sum(dev[1:] * dev[:-1]))
        if den > 0:
            r = num / den
    # Not max(0, r): that returns 0 for a NaN r.
    r_plus = nan if math.isnan(r) else min(max(r, 0.0), lock.R_PLUS_MAX)
    se = nan
    if n >= 2 and math.isfinite(sd) and math.isfinite(r_plus):
        se = sd / math.sqrt(n) * math.sqrt((1 + r_plus) / (1 - r_plus))
    t = float(stats.t.ppf(1 - lock.FAMILY_ALPHA / lock.INTERVAL_SPLIT, n - 1)) if n >= 2 else nan
    return Estimate(n=n, theta=theta, sd=sd, r=r, r_plus=r_plus, se=se, t=t, lo=theta - t * se, hi=theta + t * se)


def harm(leg: str, est: Estimate) -> Harm:
    """Rule 7 item 7: `h_M = -theta` with the interval ends swapped and negated, `h_T = theta` with its own ends."""
    _check_leg(leg)
    if leg == "M":
        return Harm(leg=leg, h=-est.theta, h_lo=-est.hi, h_hi=-est.lo)
    return Harm(leg=leg, h=est.theta, h_lo=est.lo, h_hi=est.hi)


# ---------------------------------------------------------------- rules 8 and 9: clauses, verdict, the judged leg


def clauses(sums: Sums, kept_weeks: Iterable[int], recovery: float | None) -> ClauseResult:
    """Rule 9 item 1: (x) kept weeks, (y) the shares of undefined references over the rows of kept weeks, (z) the
    recovery factor of the dry run (None: not applied, the dry run itself, rule 11 item 3)."""
    kept = _week_set(kept_weeks)
    n_kept = int(kept.size)
    x = Clause(figure=n_kept, held=n_kept >= lock.MIN_WEEKS, applied=True)

    rows = np.isin(sums.week, kept)
    shares: list[Fraction | None] = []
    for n_def, n_undef in (
        (sums.n_def_a[rows].sum(), sums.n_undef_a[rows].sum()),
        (sums.n_def_b[rows].sum(), sums.n_undef_b[rows].sum()),
    ):
        total = int(n_def) + int(n_undef)
        shares.append(Fraction(int(n_undef), total) if total > 0 else None)
    share_a, share_b = shares
    if share_a is None or share_b is None:
        # CHOICE: a class with no unit in the kept weeks has no share and fails (y), with no gap.
        # CHOICE: the figure of (y) is the tuple (share a, share b, gap), each a `Fraction` or None.
        y = Clause(figure=(share_a, share_b, None), held=False, applied=True)
    else:
        gap = abs(share_a - share_b)
        held = share_a <= lock.UNDEFINED_SHARE_MAX and share_b <= lock.UNDEFINED_SHARE_MAX
        y = Clause(figure=(share_a, share_b, gap), held=held and gap <= lock.UNDEFINED_GAP_MAX, applied=True)

    if recovery is None:
        z = Clause(figure=None, held=None, applied=False)
    else:
        z = Clause(figure=recovery, held=bool(recovery >= lock.RECOVERY_MIN), applied=True)

    failed = tuple(name for name, c in (("x", x), ("y", y), ("z", z)) if c.applied and c.held is False)
    return ClauseResult(x=x, y=y, z=z, failed=failed)


def verdict(harm: Harm, clause_result: ClauseResult) -> Verdict:
    """Rule 8 items 1 to 5. `harm` is the leg's `Harm` (the parameter shadows the function `harm` inside this body,
    which does not call it)."""
    if not all(math.isfinite(v) for v in (harm.h, harm.h_lo, harm.h_hi)):
        raise ValueError("the harm and its interval must be finite")
    if not harm.h_lo <= harm.h <= harm.h_hi:
        raise ValueError("the harm must lie inside its interval")
    contains_zero = harm.h_lo <= 0 <= harm.h_hi
    failed = clause_result.failed
    if failed:
        return Verdict(contains_zero, OUTCOME_UNDECIDED, FORM_DATA_CLAUSE, failed)
    if harm.h_hi < lock.LINE:
        return Verdict(contains_zero, OUTCOME_PASS, FORM_MEASURED_COST if harm.h_lo > 0 else None, failed)
    if harm.h_lo > 0 and harm.h >= lock.LINE:
        return Verdict(contains_zero, OUTCOME_FAIL, None, failed)
    if harm.h_lo <= 0:
        return Verdict(contains_zero, OUTCOME_UNDECIDED, FORM_TOO_WIDE, failed)
    return Verdict(contains_zero, OUTCOME_UNDECIDED, FORM_SIZE_UNRESOLVED, failed)


def judge_leg(
    leg: str,
    sums: Sums,
    s_ref: float,
    recovery: float | None,
    registered_legs: Iterable[str],
) -> LegResult:
    """Rules 8 item 6 and 9 item 3: the judged leg. A leg that is not registered computes nothing. A registered leg
    raises `NonFiniteStop` when `U_v`, `theta`, `r` or `SE` is not finite, before the clauses and the verdict."""
    _check_leg(leg)
    registered = tuple(registered_legs)
    for member in registered:
        _check_leg(member)
    if not registered:
        raise ValueError("no leg is registered, the study is not registered")
    if leg not in registered:
        return LegResult(leg=leg, registered=False, series=None, estimate=None, harm=None, clauses=None, verdict=None)
    series = week_values(sums, s_ref)
    if not np.isfinite(series.u).all():
        raise NonFiniteStop(_stop_text("U_v"))
    est = estimate(series.u)
    for name, value in (("theta", est.theta), ("r", est.r), ("SE", est.se)):
        if not math.isfinite(value):
            raise NonFiniteStop(_stop_text(name))
    leg_harm = harm(leg, est)
    clause_result = clauses(sums, series.weeks, recovery)
    return LegResult(
        leg=leg,
        registered=True,
        series=series,
        estimate=est,
        harm=leg_harm,
        clauses=clause_result,
        verdict=verdict(leg_harm, clause_result),
    )


# ---------------------------------------------------------------- rule 10: the views


def _view_series(
    sums: Sums,
    s_ref: float,
    kept: np.ndarray,
    kind: str,
    plain_bps: bool,
    markets: Iterable[int] | None,
) -> WeekSeries:
    ordered = _ordered(sums, markets)
    has_cells = ordered.cells > 0
    scaled = _scaled_rows(ordered, s_ref)
    # A row without usable cells adds nothing to an equal-weight week: its ratio is set to 0 and it is not counted.
    ratio = np.where(has_cells, scaled / np.where(has_cells, ordered.sum_w, 1.0), 0.0)
    weeks, (w_scaled, w_plain, w_sum_w, w_cells, w_def, w_clip, w_ratio, w_count) = _weekly(
        ordered,
        [
            scaled,
            ordered.sum_wd,
            ordered.sum_w,
            ordered.cells.astype(np.float64),
            ordered.n_def_a.astype(np.float64),
            ordered.sum_clip_a,
            ratio,
            has_cells.astype(np.float64),
        ],
    )
    if kind == KIND_DIFFERENCE:
        return _select(weeks, w_plain if plain_bps else w_scaled, w_sum_w, w_cells > 0, kept)
    if kind == KIND_EQUAL_WEIGHT:
        return _select(weeks, w_ratio, w_count, w_count > 0, kept)
    return _select(weeks, w_clip, w_def, w_def > 0, kept)


def view(
    sums: Sums,
    s_ref: float,
    kept_weeks: Iterable[int],
    leg: str,
    kind: str,
    *,
    markets: Iterable[int] | None = None,
    plain_bps: bool = False,
) -> ViewResult:
    """Rule 10 "How the reported figures are computed". Never raises for the data: a figure that is not finite is n/a
    "not finite", and with fewer than two weeks used every figure is n/a "too few weeks".

    Kinds: `difference` (rule 7 on the view's own sums, harm sign of `leg`, scaled bps, or plain bps with
    `plain_bps=True`), `equal_weight` (the week value is the mean over the markets with a usable cell of each market's
    scaled sum over its weight, harm sign), `level` (one class, slot `a`: `sum_clip_a / n_def_a`, plain bps, not in
    harm sign, so `h`, `h_lo` and `h_hi` equal `theta`, `lo` and `hi`).
    """
    _check_leg(leg)
    if kind not in KINDS:
        raise ValueError("the kind of the view is not known")
    if plain_bps and kind != KIND_DIFFERENCE:
        raise ValueError("plain_bps applies to a difference view only")
    _check_s_ref(s_ref)
    kept = _week_set(kept_weeks)
    series = _view_series(sums, s_ref, kept, kind, plain_bps, markets)
    used = int(series.u.size)
    # CHOICE: clause (x) of a view counts the weeks the view used, not the leg's kept weeks (rule 10: reported, not
    # applied). `left_out` is the count of kept weeks left out, not the weeks themselves.
    x_held = used >= lock.MIN_WEEKS
    reasons: dict[str, str] = {}
    if used < 2:
        reasons = dict.fromkeys(FIGURE_NAMES, REASON_TOO_FEW_WEEKS)
        values: dict[str, Figure] = dict.fromkeys(FIGURE_NAMES, NA)
    else:
        est = estimate(series.u)
        if kind == KIND_LEVEL:
            h, h_lo, h_hi = est.theta, est.lo, est.hi
        else:
            leg_harm = harm(leg, est)
            h, h_lo, h_hi = leg_harm.h, leg_harm.h_lo, leg_harm.h_hi
        raw = {
            "theta": est.theta,
            "sd": est.sd,
            "r": est.r,
            "r_plus": est.r_plus,
            "se": est.se,
            "lo": est.lo,
            "hi": est.hi,
            "h": h,
            "h_lo": h_lo,
            "h_hi": h_hi,
        }
        values = {name: _figure(raw[name], name, reasons) for name in FIGURE_NAMES}
    return ViewResult(
        weeks_used=used,
        left_out=int(series.left_out.size),
        x_held=x_held,
        reasons=reasons,
        **values,
    )


def leave_one_market_out(sums: Sums, s_ref: float, kept_weeks: Iterable[int], leg: str) -> LeaveOneOut:
    """Rule 10: the difference view with each market left out in turn. The lowest and the highest finite `h`, the
    number of markets and the number of left-out views that were n/a. It never says which market gave which value."""
    kept = _week_set(kept_weeks)
    ids = np.unique(sums.market).tolist()
    finite: list[float] = []
    na_count = 0
    for market in ids:
        others = [m for m in ids if m != market]
        v = view(sums, s_ref, kept, leg, KIND_DIFFERENCE, markets=others)
        if isinstance(v.h, float):
            finite.append(v.h)
        else:
            na_count += 1
    if finite:
        return LeaveOneOut(lowest=min(finite), highest=max(finite), markets=len(ids), na_count=na_count, reasons={})
    return LeaveOneOut(
        lowest=NA,
        highest=NA,
        markets=len(ids),
        na_count=na_count,
        reasons={"lowest": REASON_TOO_FEW_WEEKS, "highest": REASON_TOO_FEW_WEEKS},
    )


def _part(value: Figure, reason: str | None, s_ref: float) -> tuple[Figure, str | None]:
    if isinstance(value, float):
        return value / s_ref, None
    return NA, reason


def market_estimates(sums: Sums, s_ref: float, kept_weeks: Iterable[int], leg: str) -> tuple[MarketEstimate, ...]:
    """Rule 10 (f): per market (ordered by market id) its own difference view: scaled `h` and ends, the same divided
    by `s_ref`, and its plain-bps `h`."""
    kept = _week_set(kept_weeks)
    out: list[MarketEstimate] = []
    for market in np.unique(sums.market).tolist():
        scaled = view(sums, s_ref, kept, leg, KIND_DIFFERENCE, markets=[market])
        plain = view(sums, s_ref, kept, leg, KIND_DIFFERENCE, markets=[market], plain_bps=True)
        reasons: dict[str, str] = {}
        cells: dict[str, Figure] = {}
        for name, source, reason_key in (
            ("h", scaled.h, "h"),
            ("h_lo", scaled.h_lo, "h_lo"),
            ("h_hi", scaled.h_hi, "h_hi"),
            ("h_plain", plain.h, "h"),
        ):
            cells[name] = source
            if not isinstance(source, float):
                reasons[name] = (plain if name == "h_plain" else scaled).reasons[reason_key]
        for name, source in (("h_part", scaled.h), ("h_lo_part", scaled.h_lo), ("h_hi_part", scaled.h_hi)):
            cells[name], reason = _part(source, scaled.reasons.get(name.removesuffix("_part")), s_ref)
            if reason is not None:
                reasons[name] = reason
        out.append(MarketEstimate(market=int(market), weeks_used=scaled.weeks_used, reasons=reasons, **cells))
    return tuple(out)


def at_or_above_line(market_results: Iterable[MarketEstimate]) -> LineCount:
    """Rule 10: the markets whose view used at least two weeks and whose scaled `h` is at or above `LINE`, and beside
    it the markets whose scaled `h` is n/a."""
    # Rule 10 of lock draft 21: the n/a count is the markets of the judged sums whose scaled `h` is n/a (fewer than
    # two weeks, or not finite). An eligible market with no judged `Z` or `P` unit is in neither count.
    at_or_above = 0
    na_count = 0
    for m in market_results:
        if not isinstance(m.h, float):
            na_count += 1
        elif m.weeks_used >= 2 and m.h >= lock.LINE:
            at_or_above += 1
    return LineCount(at_or_above=at_or_above, na_count=na_count)


def most_weight(sums: Sums, kept_weeks: Iterable[int], top: int) -> tuple[tuple[int, float], ...]:
    """Rule 10 (g): per market its share of the pooled `sum_w` over the kept weeks, the `top` markets in descending
    share. Ties go to the smaller market id (CHOICE: the same tie rule as rule 10 (h))."""
    if top < 0:
        raise ValueError("top must not be negative")
    ordered = _ordered(sums)
    rows = np.isin(ordered.week, _week_set(kept_weeks))
    markets, inverse = np.unique(ordered.market[rows], return_inverse=True)
    if markets.size == 0:
        return ()
    weight = np.bincount(inverse.reshape(-1), weights=ordered.sum_w[rows], minlength=markets.size)
    total = float(weight.sum())
    if not total > 0:
        return ()
    pairs = sorted(zip(markets.tolist(), weight.tolist(), strict=True), key=lambda p: (-p[1], p[0]))
    return tuple((int(m), w / total) for m, w in pairs[:top])


def weight_shares_by_week(sums: Sums, kept_weeks: Iterable[int], markets: Iterable[int]) -> WeekShares:
    """Rule 10: per kept week the share of that week's `sum_w` held by the given markets.

    CHOICE: only kept weeks that hold some weight are listed, since a share of no weight is undefined.
    """
    ordered = _ordered(sums)
    rows = np.isin(ordered.week, _week_set(kept_weeks))
    weeks, inverse = np.unique(ordered.week[rows], return_inverse=True)
    if weeks.size == 0:
        return WeekShares(weeks=weeks, share=np.zeros(0))
    inverse = inverse.reshape(-1)
    weight = ordered.sum_w[rows]
    held_mask = np.isin(ordered.market[rows], np.fromiter(markets, dtype=np.int64))
    total = np.bincount(inverse, weights=weight, minlength=weeks.size)
    held = np.bincount(inverse, weights=np.where(held_mask, weight, 0.0), minlength=weeks.size)
    positive = total > 0
    return WeekShares(weeks=weeks[positive], share=held[positive] / total[positive])


def mean_week_shares(sums: Sums, kept_weeks: Iterable[int]) -> tuple[tuple[int, float], ...]:
    """Rule 10 of lock draft 25: for every market whose weight `W` is above 0 in at least one kept week, the mean over
    the kept weeks of `W_kv / sum_k W_kv` (its share of that week's weight), with zero in a kept week where it has no
    row, as `(market, share)` pairs sorted by share descending and then by market id ascending. The sort key is the
    exact sum of the market's week shares, each the `Fraction` of its float weight over the float week total, so two
    markets whose shares are equal in mathematics on the stored weights are a tie and fall to the market id, whatever
    the order of the float sum (Codex 4). The share that is returned is the float mean. A kept
    week whose total weight is not above zero (no row of it, or rows of no weight) is a ValueError, since its shares are
    not defined. No kept week gives no pair."""
    ordered = _ordered(sums)
    kept = _week_set(kept_weeks)
    if kept.size == 0:
        return ()
    rows = np.isin(ordered.week, kept)
    in_week = np.searchsorted(kept, ordered.week[rows])
    weight = ordered.sum_w[rows]
    total = np.bincount(in_week, weights=weight, minlength=kept.size)
    if not bool((total > 0).all()):
        raise ValueError("a kept week holds no weight, its shares of the week weight are not defined")
    markets, in_market = np.unique(ordered.market[rows], return_inverse=True)
    in_market = in_market.reshape(-1)
    mean = np.bincount(in_market, weights=weight / total[in_week], minlength=markets.size) / kept.size
    exact = [Fraction(0)] * markets.size
    for position, w, t in zip(in_market.tolist(), weight.tolist(), total[in_week].tolist(), strict=True):
        exact[position] += Fraction(w) / Fraction(t)
    pairs = [(int(m), float(s), e) for m, s, e in zip(markets.tolist(), mean.tolist(), exact, strict=True) if s > 0]
    return tuple((m, s) for m, s, _e in sorted(pairs, key=lambda p: (-p[2], p[0])))


def market_line_bps(s_star_values: Sequence[float] | np.ndarray, share: float) -> float:
    """Rule 10 (g): `share x` the median of the market's `S*_kv` over its eligible market-weeks of kept weeks."""
    values = np.asarray(s_star_values, dtype=np.float64)
    if values.ndim != 1 or values.size == 0:
        raise ValueError("the market line needs at least one spread value")
    return float(share * np.median(values))


def floor_and_cap(s_kv: Sequence[float] | np.ndarray, s_ref: float, weight: Sequence[float] | np.ndarray) -> FloorCap:
    """Rule 10 and rule 4 item 5, as `spread.py` counts them: at the floor is `S_kv <= FLOOR_FACTOR x S_ref`, at the
    cap `S_kv >= CAP_FACTOR x S_ref`, a value exactly at a bound in its group. Counts, the weight each group holds and
    its share of the total weight (n/a when the total is zero)."""
    _check_s_ref(s_ref)
    s = np.asarray(s_kv, dtype=np.float64)
    w = np.asarray(weight, dtype=np.float64)
    if s.ndim != 1 or w.shape != s.shape:
        raise ValueError("the spreads and the weights must be one-dimensional and of one length")
    if not np.isfinite(s).all() or not np.isfinite(w).all() or (w < 0).any():
        raise ValueError("the spreads must be finite and the weights finite and not negative")
    floor, cap = lock.FLOOR_FACTOR * s_ref, lock.CAP_FACTOR * s_ref
    low, high = s <= floor, s >= cap
    total = float(w.sum())
    weight_floor, weight_cap = float(w[low].sum()), float(w[high].sum())
    return FloorCap(
        at_floor=int(low.sum()),
        at_cap=int(high.sum()),
        weight_floor=weight_floor,
        weight_cap=weight_cap,
        share_floor=weight_floor / total if total > 0 else NA,
        share_cap=weight_cap / total if total > 0 else NA,
    )


# ---------------------------------------------------------------- histograms and medians


def bin_count() -> int:
    """The number of bins of a histogram: `2 x CLIP / MEDIAN_BIN_BPS`."""
    return int(2 * lock.CLIP / lock.MEDIAN_BIN_BPS)


def bin_index(values: Sequence[float] | np.ndarray) -> np.ndarray:
    """The bin of clipped values: bin `i` holds `[-CLIP + i x 0.01, -CLIP + (i + 1) x 0.01)`, `CLIP` in the top bin and
    `-CLIP` in the bottom bin. A value outside `[-CLIP, CLIP]` or not finite is a ValueError (no value in the text)."""
    v = np.asarray(values, dtype=np.float64)
    if not np.isfinite(v).all() or (np.abs(v) > lock.CLIP).any():
        raise ValueError("a value to bin is not finite or lies outside the clip")
    # CHOICE: the index is computed in float64 as floor((v + CLIP) / bin width), so a value within float rounding of an
    # edge may fall in the neighbouring bin. A value of exactly CLIP is clamped into the top bin.
    index = np.floor((v + lock.CLIP) / float(lock.MEDIAN_BIN_BPS)).astype(np.int64)
    return np.minimum(index, bin_count() - 1)


def median_from_histogram(hist: Hist, kept_weeks: Iterable[int]) -> Median:
    """Rule 10: the median pooled over the weeks of `hist` that are in `kept_weeks`: the first bin where twice the
    cumulative count reaches the total, reported as the bin centre. A total of zero is n/a "empty"."""
    rows = np.isin(hist.week, _week_set(kept_weeks))
    pooled = hist.counts[rows].sum(axis=0)
    total = int(pooled.sum())
    if total == 0:
        return Median(value=NA, reason=REASON_EMPTY)
    first = int(np.argmax(2 * np.cumsum(pooled) >= total))
    return Median(value=-lock.CLIP + (first + 0.5) * float(lock.MEDIAN_BIN_BPS), reason=None)
