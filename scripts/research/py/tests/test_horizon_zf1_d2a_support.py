"""Shared helpers of the Part D2a tests of horizon.zf1 (`report.py`): synthetic sums, histograms, account counts and a
whole input set for `build_views`. No test lives here and nothing reads a file or a pass.

Every spec of a set gets its OWN sums (a different shift of every value), so a view that is read from the wrong spec
gives a different number. Account counts are small arrays; the leak tests build long ones with sentinel positions.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Mapping
from typing import Any

import numpy as np

from horizon.zf1 import accumulate, estimate, fields, lock, report
from tests.test_horizon_zf1_b_support import make_sums, row

D_Z = 300_000
D_P = 140_000
D_P_KEY = "200"  # the one taker fee key of class P of these tests (the report reads the hold map, not the sets file)
D_P_BY_FEE = ((D_P_KEY, D_P),)
SPAN_FIRST = dt.date(2025, 1, 20)  # a Monday
S_REF = 1.5
SHARE = 0.10 / S_REF
WEEKS = 6
MONDAY0 = fields.day_number(SPAN_FIRST)
# the markets that hold judged rows, and one more that is eligible in the first week but holds no row
SUMS_MARKETS = (1, 2, 3, 4, 5)
EXTRA_MARKET = 6
SYMBOLS = {1: "BTC", 2: "ETH", 3: "SOL", 4: "DOGE", 5: "EURUSD", 6: "XRP"}
NON_CRYPTO = {5: "EURUSD"}
# the unfloored spread of each market: at the floor (0.5 x S_REF = 0.75), in between, and at or above the cap (15.0)
S_KV_OF_MARKET = {1: 0.5, 2: 1.0, 3: 5.0, 4: 15.0, 5: 20.0, 6: 0.25}
LEGS = ("M", "T")


def monday(k: int) -> int:
    """The day number of the k-th Monday of the synthetic data."""
    return MONDAY0 + 7 * k


def cells_of(market: int) -> int:
    return 5000 + 100 * market


def sums_for(shift: float) -> estimate.Sums:
    """Six weeks, five markets, week values that vary from week to week, every value moved by `shift`."""
    rows: list[dict[str, Any]] = []
    for k in range(WEEKS):
        for market in SUMS_MARKETS:
            cells = cells_of(market)
            value = 0.1 * ((7 * k) % 5) + 0.02 * market + shift
            clip = 0.3 * ((3 * k) % 4) + 0.1 * market + shift
            rows.append(
                row(
                    monday(k),
                    market,
                    sum_wd=cells * value,
                    sum_w=float(cells),
                    cells=cells,
                    s_star=1.0 + market,
                    n_def_a=cells,
                    n_def_b=cells - 10,
                    n_undef_a=market,
                    n_undef_b=1,
                    sum_clip_a=cells * clip,
                )
            )
    return make_sums(rows)


def hist_for(index: int) -> estimate.Hist:
    """One bin per week, the bin and its count depend on the spec's position in the list."""
    counts = np.zeros((WEEKS, estimate.bin_count()), dtype=np.int64)
    for k in range(WEEKS):
        counts[k, 5000 + 10 * index + k] = 2 + k
    return estimate.Hist(week=np.array([monday(k) for k in range(WEEKS)], dtype=np.int64), counts=counts)


def independent_median(index: int) -> float:
    """The median of `hist_for(index)` over all its weeks by a plain loop: the first bin where twice the cumulative
    count reaches the total, as the bin centre."""
    per_bin = {5000 + 10 * index + k: 2 + k for k in range(WEEKS)}
    total = sum(per_bin.values())
    running = 0
    for position in sorted(per_bin):
        running += per_bin[position]
        if 2 * running >= total:
            return -50 + (position + 0.5) * 0.01
    raise AssertionError("no bin reached half of the total")


def make_view_sums(specs: tuple[accumulate.ViewSpec, ...]) -> dict[str, accumulate.SpecSums]:
    out: dict[str, accumulate.SpecSums] = {}
    for index, spec in enumerate(specs):
        hist = tuple(hist_for(index) if spec.hist else None for _ in spec.classes)
        out[spec.name] = accumulate.SpecSums(
            name=spec.name,
            sums=sums_for(0.01 * (index + 1)),
            hist=hist,
            no_usd=7 if ".band." in spec.name else 3,
            usd_not_finite=2,
        )
    return out


def make_counts(length: int = 20) -> accumulate.AccountCounts:
    """Small counts for both legs and the five counted classes: class Z of each leg has its largest count at position
    3 (tied with position 5), class P at position 2, the rest is spread thin."""
    counts: dict[str, dict[str, np.ndarray]] = {}
    for leg in LEGS:
        per_class = {label: np.zeros(length, dtype=np.int64) for label in report.COUNTED_LABELS}
        per_class["Z"][[1, 3, 5]] = (4, 9, 9)
        per_class["P"][[2, 4]] = (6, 1)
        per_class["PLUS"][0] = 1
        counts[leg] = per_class
    return accumulate.AccountCounts(counts=counts)


def make_judged(legs: tuple[str, ...]) -> dict[str, estimate.LegResult]:
    kept = np.array([monday(k) for k in range(WEEKS)], dtype=np.int64)
    series = estimate.WeekSeries(weeks=kept, u=np.zeros(WEEKS), left_out=np.zeros(0, dtype=np.int64))
    return {
        leg: estimate.LegResult(
            leg=leg, registered=True, series=series, estimate=None, harm=None, clauses=None, verdict=None
        )
        for leg in legs
    }


def make_eligible() -> tuple[dict[tuple[int, int], float], dict[tuple[int, int], float]]:
    """`(eligible, s_kv)`: S*_kv of every pair is 1 + the market id (the line of a market is SHARE times that), S_kv is
    the market's entry of `S_KV_OF_MARKET`. Market 6 has one pair, in the first week, and no row of sums."""
    eligible = {(m, monday(k)): 1.0 + m for m in SUMS_MARKETS for k in range(WEEKS)}
    eligible[(EXTRA_MARKET, monday(0))] = 1.0 + EXTRA_MARKET
    s_kv = {key: S_KV_OF_MARKET[key[0]] for key in eligible}
    return eligible, s_kv


@dataclasses.dataclass
class Setup:
    legs: tuple[str, ...]
    counts: accumulate.AccountCounts
    specs: tuple[accumulate.ViewSpec, ...]
    judged: dict[str, estimate.LegResult]
    judged_sums: dict[str, estimate.Sums]
    view_sums: dict[str, accumulate.SpecSums]
    eligible: dict[tuple[int, int], float]
    s_kv: dict[tuple[int, int], float]
    holds: dict[str, Any]
    d_p_by_fee: tuple[tuple[str, int], ...]

    @property
    def kept(self) -> np.ndarray:
        series = self.judged[self.legs[0]].series
        assert series is not None
        return series.weeks

    def arguments(self, **override: Any) -> dict[str, Any]:
        args: dict[str, Any] = {
            "registered_legs": self.legs,
            "specs": self.specs,
            "judged": self.judged,
            "judged_sums": self.judged_sums,
            "view_sums": self.view_sums,
            "eligible": self.eligible,
            "s_kv": self.s_kv,
            "s_ref": S_REF,
            "share": SHARE,
            "symbols": SYMBOLS,
            "non_crypto": NON_CRYPTO,
            "account_counts": self.counts,
            "holds": self.holds,
            "d_p_by_fee": self.d_p_by_fee,
            "excluded_months": (),
        }
        args.update(override)
        return args

    def views(self, **override: Any) -> dict[str, Any]:
        return report.build_views(**self.arguments(**override))


def make_setup(
    legs: tuple[str, ...] = LEGS,
    *,
    counts: accumulate.AccountCounts | None = None,
    d_z: int = D_Z,
    d_p: int = D_P,
) -> Setup:
    held = counts if counts is not None else make_counts()
    specs = report.build_specs(
        registered_legs=legs,
        d_z_us=d_z,
        d_p_by_fee=((D_P_KEY, d_p),),
        span_first=SPAN_FIRST,
        excluded_codes={leg: report.largest_codes(held, leg) for leg in legs},
    )
    eligible, s_kv = make_eligible()
    return Setup(
        legs=legs,
        counts=held,
        specs=specs,
        judged=make_judged(legs),
        judged_sums={leg: sums_for(0.0) for leg in legs},
        view_sums=make_view_sums(specs),
        eligible=eligible,
        s_kv=s_kv,
        holds={"D_Z": d_z, "D_P": {D_P_KEY: d_p}, "OTHER": lock.OTHER_CLASS_HOLD_US},
        d_p_by_fee=((D_P_KEY, d_p),),
    )


def assert_matches(record: Mapping[str, Any], view: estimate.ViewResult) -> None:
    """A record written by `build_views` is the `estimate.view` result: ten figures (a float, or "n/a"), the three
    counts and the reasons."""
    for name in estimate.FIGURE_NAMES:
        expected = getattr(view, name)
        if isinstance(expected, float):
            assert record[name] == expected, name
        else:
            assert record[name] == "n/a", name
    assert record["weeks_used"] == view.weeks_used
    assert record["left_out"] == view.left_out
    assert record["x_held"] is view.x_held
    assert record["reasons"] == dict(view.reasons)
