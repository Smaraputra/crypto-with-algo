"""The views of rule 10 of horizon-zf1 (lock draft 25, rule 10 "Reported, not judged", Part D2a): the list of view specs
that the priced pass computes, and the JSON-ready record that is built from their sums. Pure functions on numbers,
arrays, the `estimate` and `accumulate` result objects and plain mappings.

This module reads no file, no price, no environment variable and no clock. It writes nothing and prints nothing.

IMPORTS: of the package only `estimate`, `accumulate`, `fields` and `lock`, from outside only the standard library and
numpy. It never imports `prices`, `f1facts`, `skeleton`, `data`, `spread`, `density`, `dryrun`, `run` or `run_study`.

NO NUMBER OF THE TEXT: every hold, horizon, band, day, top count and the clip comes from `lock`. Only 0, 1, 2 and 12
(months in a year) appear as numeric literals (a test reads this file's syntax tree). The last month of the span is that
of `lock.HARD_LAST`. A clock in microseconds is `fields.day_number(date) x fields.US_PER_DAY`, in UTC. Milliseconds are
microseconds over `fields.MS_TO_US`, seconds are milliseconds over `fields.MS_TO_US`.

NO ACCOUNT CODE: a code reaches this module only inside the arrays of an `accumulate.AccountCounts`. `largest_codes`
returns it inside a mapping whose `repr` names none, to be passed on into `build_specs` and so into
`UnitMask.excluded_codes` (already out of `repr`). No dict this module returns, no `repr` of an object it returns and no
error text holds a code. No error text holds a value computed from the data other than a count: names of specs,
classes, legs and fields may appear.

N/A: a figure that cannot be formed is the string "n/a" with its reason word in a sibling `reasons` object, never a
fabricated zero.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import numpy as np

from horizon.zf1 import accumulate, estimate, fields, lock

NA_WORD = "n/a"
REASON_EXCLUDED_MONTH = "excluded month"

LEG_M = "M"
LEG_T = "T"
# the two classes whose view of the judged legs is `Z` against `P`
JUDGED_CLASSES = (fields.Z, fields.P)
# the five classes that are counted and reported, by code and by label
COUNTED_CLASSES = tuple(accumulate.COUNTED_CLASSES)
COUNTED_LABELS = tuple(fields.CLASS_LABELS[code] for code in COUNTED_CLASSES)
# rule 10 (e) and the "share of BTC and ETH together by week": the two symbols of the text
BTC_ETH_SYMBOLS = ("BTC", "ETH")

# the keys of the `holds` mapping of `build_views`
HOLD_Z = "D_Z"
HOLD_P = "D_P"
HOLD_OTHER = "OTHER"
# the sentence beside `hold_us_by_fee` in the record of class P (rule 6 of lock draft 25)
HOLD_P_NOTE = "class P is taken at the hold of its first-match taker fee value"

# The sentences that the result must say (rule 10, "What the result must say beside every number", (i) to (vii),
# copied word for word from the text of `lock.py` with their numerals, and the closing sentence). Caveat (vii) was
# added in lock draft 30 on the owner's answer "Hold, add point B to text" of 2026-12-21.
CAVEATS = (
    "(i) the reference is a proxy from prints. The dry run measures how much of a planted move it recovers under "
    "synthetic prices, so a line read with that factor is a plant-equivalent size under setting N and not a true size, "
    "and real stale-print error can differ by class and move a difference either way, more so on thinner markets",
    "(ii) the classes are fills labelled by their fee value and are different traders, so a difference is a fact about "
    "those fills and not proof of what the hold alone costs",
    "(iii) the holds on the dates of the span are taken from copies of the venue's documentation in the Internet "
    "Archive, dated by the pages' edit stamps, the launch time the page announced and the archive's capture times, "
    "not by a record of the venue's deployment (section 5)",
    "(iv) inside a week the verdict weights two-class minutes by fills, mostly of the largest markets, the weeks count "
    "equally, and it is no market's own verdict",
    "(v) the spread is a proxy from trades whose level against a quoted spread was never checked, and the line is a "
    "share of that proxy bounded by the floor and the cap",
    "(vi) the verdict covers the clipped units in usable two-class minutes. A unit with no defined reference is left "
    "out, and if missing or stale references relate to harm differently in the two classes, the sign of a difference "
    "can change, even with every week complete.",
    "(vii) one leg's cost moves the other leg's estimate. On synthetic prices in the dry run a taker-side plant "
    "moved leg M by about 0.56 of its effect on leg T, and a maker-side plant moved leg T by about -0.07 of its "
    "effect on leg M. A FAIL in both legs does not tell maker-side from taker-side cost, and a maker cost pulls leg T "
    "toward PASS. On that ratio an M FAIL beside a T PASS is not explained by this leak, which would need `h_T` of "
    "about 0.18 or more.",
    "No figure here is the return of a trading rule.",
)

# Rule 10 (a) of lock draft 25: what the result says beside the views weighted by USD and the size bands (the clause
# "view (a) and the size bands use `usdc_amount` as recorded", with the sentence before it, word for word).
USD_NOTE = (
    "C1 found rows whose `usdc_amount` differs from size times price: 30,672 rows on 155 days to 2026-06-30, 23,779 of "
    "them on 2025-10-10 (0.38% of that day), and 1,885 rows on 70 days inside the judged weeks (fold manifest "
    "`rows_size_price_mismatch`). The run reads no size and cannot tell those rows apart, so view (a) and the size "
    "bands use `usdc_amount` as recorded"
)


# ---------------------------------------------------------------- words


def _whole_ms(us: int) -> int:
    ms, rest = divmod(us, fields.MS_TO_US)
    if rest:
        raise ValueError("a duration is not a whole number of milliseconds")
    return ms


def duration_word(us: int) -> str:
    """The word of a duration in a key: seconds when it is a whole number of seconds, else milliseconds ("5 s",
    "300 ms")."""
    ms = _whole_ms(us)
    seconds, rest = divmod(ms, fields.MS_TO_US)
    return f"{seconds} s" if rest == 0 else f"{ms} ms"


def _week_start(week: int) -> str:
    return (fields.EPOCH + dt.timedelta(days=int(week))).isoformat()


def _month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _first_us(day: dt.date) -> int:
    """The first microsecond of a UTC day."""
    return fields.day_number(day) * fields.US_PER_DAY


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _months(first: dt.date, last: dt.date) -> Iterator[tuple[int, int]]:
    """Every calendar month from the month of `first` to the month of `last`, inclusive."""
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        year, month = _next_month(year, month)


def _band_edges() -> list[tuple[float, float]]:
    """The size bands as `[lo, hi)` pairs: 0 to the first edge, between edges, and the last edge to infinity."""
    edges = tuple(lock.SIZE_BANDS_USD)
    if not edges:
        raise ValueError("the size bands of the lock hold no edge")
    return list(zip((0, *edges), (*edges, math.inf), strict=True))


def _band_word(lo: float, hi: float) -> str:
    """The key word of a size band, from its edges with a thousands comma."""
    if lo == 0:
        return f"under {int(hi):,} USD"
    if math.isinf(hi):
        return f"{int(lo):,} USD and above"
    return f"{int(lo):,} to {int(hi):,} USD"


# ---------------------------------------------------------------- the spec list


class WithheldCodes(Mapping[int, frozenset[int]]):
    """A read-only mapping from a class code to a set of account codes whose `repr` and `str` name no code. It is the
    value of `largest_codes`, passed only into `build_specs` and on into `UnitMask.excluded_codes`."""

    __slots__ = ("_codes",)

    def __init__(self, codes: Mapping[int, frozenset[int]]) -> None:
        self._codes = {int(key): frozenset(int(code) for code in value) for key, value in codes.items()}

    def __getitem__(self, key: int) -> frozenset[int]:
        return self._codes[key]

    def __iter__(self) -> Iterator[int]:
        return iter(self._codes)

    def __len__(self) -> int:
        return len(self._codes)

    def __repr__(self) -> str:
        return "<codes withheld>"


def _check_legs(registered_legs: Sequence[str]) -> tuple[str, ...]:
    legs = tuple(registered_legs)
    if not legs:
        raise ValueError("no leg is registered, no view is built")
    for leg in legs:
        if leg not in lock.LEGS:
            raise ValueError("a registered leg is not one of the legs of the lock")
    if len(set(legs)) != len(legs):
        raise ValueError("a registered leg is named twice")
    # CHOICE: the legs are taken in the order of `lock.LEGS`, whatever order the caller names them in.
    return tuple(leg for leg in lock.LEGS if leg in legs)


def _judged_offsets(leg: str, d_z_us: int) -> tuple[int | accumulate.HoldOffset, int | accumulate.HoldOffset]:
    """The judged offsets of a leg for the classes `(Z, P)`: leg M at `+H`, leg T at `-D_Z` and, for `P`, at the hold of
    each unit's own taker fee value (rule 6 of lock draft 25)."""
    if leg == LEG_M:
        return (lock.H_US, lock.H_US)
    return (-d_z_us, accumulate.OWN_P_HOLD)


def _level_spec(
    leg: str, code: int, offset: int | accumulate.HoldOffset, *, hist: bool, name: str | None = None
) -> accumulate.ViewSpec:
    return accumulate.ViewSpec(
        name=name if name is not None else f"{leg}.level.{fields.CLASS_LABELS[code]}",
        leg=leg,
        kind=estimate.KIND_LEVEL,
        classes=(code,),
        value=accumulate.VALUE_OWN,
        offsets=(offset,),
        weight=accumulate.WEIGHT_FILL,
        hist=hist,
    )


def _difference_spec(
    name: str,
    leg: str,
    classes: tuple[int, int],
    offsets: tuple[int | accumulate.HoldOffset, int | accumulate.HoldOffset]
    | tuple[tuple[int | accumulate.HoldOffset, int | accumulate.HoldOffset], ...],
    *,
    value: str = accumulate.VALUE_OWN,
    weight: str = accumulate.WEIGHT_FILL,
    mask: accumulate.UnitMask | None = None,
) -> accumulate.ViewSpec:
    return accumulate.ViewSpec(
        name=name,
        leg=leg,
        kind=estimate.KIND_DIFFERENCE,
        classes=classes,
        value=value,
        offsets=offsets,
        weight=weight,
        mask=mask if mask is not None else accumulate.UnitMask(),
        hist=False,
    )


def _leg_specs(
    leg: str,
    d_z_us: int,
    d_p_by_fee: Sequence[tuple[str, int]],
    span_first: dt.date,
    codes: Mapping[int, frozenset[int]],
) -> list[accumulate.ViewSpec]:
    if len(d_p_by_fee) == 0:
        raise ValueError("d_p_by_fee holds no premium hold")
    judged = _judged_offsets(leg, d_z_us)
    out: list[accumulate.ViewSpec] = []
    if leg == LEG_M:
        # CHOICE: Levels of `m` for PLUS, ADV and OTHER: rule 10 lists "the level of `m` and `g` by class (mean and
        # median). The classes `PLUS`, `ADV` and `OTHER`." The lead reads that as both legs for all five classes, each
        # with its level and its unit count (rule 3 item 5: "The other classes are counted and reported"). Leg M has
        # one horizon, so the hold of (e) applies to `g` only.
        out.extend(_level_spec(leg, code, lock.H_US, hist=True) for code in COUNTED_CLASSES)
    else:
        # CHOICE: "Class `Z` alone against zero" is the level view `T.level.Z` (rule 10: "A level view (one class, or
        # class `Z` against zero)"). No second spec: the record shows it under its own name from the same sums (item
        # 2).
        # Rule 6 of lock draft 25: class `P` is taken at the hold of each unit's own first-match taker fee value.
        holds: dict[int, int | accumulate.HoldOffset] = {fields.Z: -d_z_us, fields.P: accumulate.OWN_P_HOLD}
        out.extend(
            _level_spec(leg, code, holds.get(code, -lock.OTHER_CLASS_HOLD_US), hist=True) for code in COUNTED_CLASSES
        )
    # CHOICE: `L.plus_against_z`: rule 10 says "(same hold, different fee ...)" and names no leg. Both legs are
    # computed. In leg T each class is taken at its own hold (PLUS at `OTHER_CLASS_HOLD_US`, item (e), Z at `D_Z`),
    # which is the same hold while both stay at the documented 300 ms. The record states both holds and whether they
    # are equal (item 2).
    plus_offsets = (lock.H_US, lock.H_US) if leg == LEG_M else (-lock.OTHER_CLASS_HOLD_US, -d_z_us)
    out.append(_difference_spec(f"{leg}.plus_against_z", leg, (fields.PLUS, fields.Z), plus_offsets))
    if leg == LEG_T:
        for hold in lock.VIEW_T_HOLDS_US:
            out.append(_difference_spec(f"{leg}.both.{_whole_ms(hold)}", leg, (fields.Z, fields.P), (-hold, -hold)))
        out.append(_level_spec(leg, fields.Z, -lock.Z_LONG_HOLD_US, hist=False, name=f"{leg}.z_600"))
        edge = lock.DRIFT_EDGE_US
        out.append(
            _difference_spec(
                f"{leg}.drift",
                leg,
                (fields.Z, fields.P),
                ((-edge, -d_z_us), (-edge, accumulate.OWN_P_HOLD)),
                value=accumulate.VALUE_TWO_REF,
            )
        )
        out.append(
            _difference_spec(
                f"{leg}.before_hold",
                leg,
                (fields.Z, fields.P),
                ((-d_z_us, -2 * d_z_us), (accumulate.OWN_P_HOLD, accumulate.OWN_P_HOLD_TWICE)),
                value=accumulate.VALUE_TWO_REF,
            )
        )
    else:
        for horizon in lock.M_VIEW_HORIZONS_US:
            out.append(_difference_spec(f"{leg}.horizon.{horizon}", leg, (fields.Z, fields.P), (horizon, horizon)))
        for code in JUDGED_CLASSES:
            out.append(
                _difference_spec(
                    f"{leg}.taker.{fields.CLASS_LABELS[code]}",
                    leg,
                    (fields.Z, fields.P),
                    (lock.H_US, lock.H_US),
                    mask=accumulate.UnitMask(counter_classes=frozenset({code})),
                )
            )
    pair = (fields.Z, fields.P)
    # CHOICE: A month in `lock.EXCLUDED_MONTHS` keeps its spec. It holds no judged unit (rule 2 item 2), so its view is
    # written as n/a with the fixed reason word `"excluded month"` in place of the estimator's reason (D2b also writes
    # `lock.EXCLUDED_MONTHS` into the result).
    for year, month in _months(span_first, lock.HARD_LAST):
        following = _next_month(year, month)
        window = (_first_us(dt.date(year, month, 1)), _first_us(dt.date(following[0], following[1], 1)))
        out.append(
            _difference_spec(
                f"{leg}.month.{_month_key(year, month)}",
                leg,
                pair,
                judged,
                mask=accumulate.UnitMask(x_ranges=(window,)),
            )
        )
    # CHOICE: The band edges: the bands of rule 10 are "under 1,000, 1,000 to 10,000, 10,000 to 100,000, 100,000 USD
    # and above", read as half-open `[lo, hi)` (`accumulate.UnitMask.usd_band`), the top band `hi = math.inf`.
    for index, (lo, hi) in enumerate(_band_edges()):
        out.append(
            _difference_spec(
                f"{leg}.band.{index}", leg, pair, judged, mask=accumulate.UnitMask(usd_band=(float(lo), float(hi)))
            )
        )
    out.append(_difference_spec(f"{leg}.usd", leg, pair, judged, weight=accumulate.WEIGHT_USD))
    day = lock.VIEW_DROPPED_DAY
    window = (_first_us(day), _first_us(day + dt.timedelta(days=1)))
    out.append(
        _difference_spec(f"{leg}.without_day", leg, pair, judged, mask=accumulate.UnitMask(x_excluded=(window,)))
    )
    out.append(
        _difference_spec(f"{leg}.without_largest", leg, pair, judged, mask=accumulate.UnitMask(excluded_codes=codes))
    )
    return out


def build_specs(
    *,
    registered_legs: Sequence[str],
    d_z_us: int,
    d_p_by_fee: Sequence[tuple[str, int]],
    span_first: dt.date,
    excluded_codes: Mapping[str, Mapping[int, frozenset[int]]],
) -> tuple[accumulate.ViewSpec, ...]:
    """The view specs of rule 10 for the registered legs (rule 8 item 6: a leg that is not registered gets none).

    `d_p_by_fee` is the pairs `(fee key, hold in microseconds)` of `SkeletonConfig.d_p_by_fee`: leg T's class `P` is a
    `HoldOffset` of each unit's own hold, and the pairs say which holds the offsets of the specs can reach.

    `excluded_codes` maps each registered leg to the mapping of `largest_codes` (class `Z` and class `P` each to the
    set of the one account code to leave out, empty when the class has no unit). The specs are listed leg by leg in the
    order of `lock.LEGS`. Their offsets that the skeleton does not build by itself are `view_offsets`'.
    """
    legs = _check_legs(registered_legs)
    specs: list[accumulate.ViewSpec] = []
    for leg in legs:
        codes = excluded_codes.get(leg) if isinstance(excluded_codes, Mapping) else None
        if not isinstance(codes, Mapping) or fields.Z not in codes or fields.P not in codes:
            raise ValueError("excluded_codes must map each registered leg to the codes of class Z and class P")
        specs.extend(_leg_specs(leg, d_z_us, d_p_by_fee, span_first, codes))
    return tuple(specs)


def _spec_offsets(spec: accumulate.ViewSpec, d_p_by_fee: Sequence[tuple[str, int]]) -> Iterator[int]:
    """Every concrete offset that a spec can reach: both ends of a pair, and a `HoldOffset` expanded into the offset of
    each distinct hold of `d_p_by_fee` (`accumulate.reachable_offsets`)."""
    for entry in spec.offsets:
        for offset in entry if isinstance(entry, tuple) else (entry,):
            yield from accumulate.reachable_offsets(offset, d_p_by_fee)


def default_offsets(leg: str, *, d_z_us: int, d_p_by_fee: Sequence[tuple[str, int]]) -> tuple[int, ...]:
    """The offsets that the skeleton builds for a leg with empty extras, as `accumulate.built_offsets` writes them for
    such a config (a test equals the two): leg M the judged `+H` and the coverage hold `-D_Z`, leg T `-D_Z` and the
    minus of every distinct premium hold of `d_p_by_fee`."""
    if leg == LEG_M:
        return (lock.H_US, -d_z_us)
    return (-d_z_us, *sorted({-hold for _key, hold in d_p_by_fee}))


def view_offsets(
    specs: Sequence[accumulate.ViewSpec], *, d_z_us: int, d_p_by_fee: Sequence[tuple[str, int]]
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """`(extra_m_offsets_us, extra_t_offsets_us)` for the `SkeletonConfig` of the pass that computes `specs`: every
    offset that a spec names (both ends of a two-reference pair, a `HoldOffset` expanded into the offset of every
    distinct hold, so the extras of the pass hold every `-2 x hold` that `T.before_hold` needs) and that the skeleton
    does not already build for the leg, without repeats, ascending."""
    wanted: dict[str, set[int]] = {LEG_M: set(), LEG_T: set()}
    for spec in specs:
        if spec.leg not in wanted:
            raise ValueError("a spec names a leg that is not one of the legs of the lock")
        wanted[spec.leg].update(_spec_offsets(spec, d_p_by_fee))
    built_m = set(default_offsets(LEG_M, d_z_us=d_z_us, d_p_by_fee=d_p_by_fee))
    built_t = set(default_offsets(LEG_T, d_z_us=d_z_us, d_p_by_fee=d_p_by_fee))
    return tuple(sorted(wanted[LEG_M] - built_m)), tuple(sorted(wanted[LEG_T] - built_t))


# ---------------------------------------------------------------- the accounts


def _counts(account_counts: accumulate.AccountCounts, leg: str, label: str) -> np.ndarray:
    try:
        counts = account_counts.counts[leg][label]
    except (KeyError, TypeError):
        raise ValueError("the account counts lack a leg or a class that the record needs") from None
    if not isinstance(counts, np.ndarray) or counts.ndim != 1 or counts.dtype != np.int64:
        raise ValueError("an account count must be a one-dimensional array of integers")
    return counts


def largest_codes(account_counts: accumulate.AccountCounts, leg: str) -> WithheldCodes:
    """Rule 10 (h): for class `Z` and class `P` of a leg, the account code with the largest count, ties to the smaller
    position (`np.argmax` gives the first), an empty set when the largest count is 0. The result names no code in its
    `repr` or `str`, and goes only into `build_specs`."""
    found: dict[int, frozenset[int]] = {}
    for code in JUDGED_CLASSES:
        counts = _counts(account_counts, leg, fields.CLASS_LABELS[code])
        if counts.size == 0 or int(counts.max()) == 0:
            found[code] = frozenset()
        else:
            found[code] = frozenset({int(np.argmax(counts))})
    return WithheldCodes(found)


def top_shares(account_counts: accumulate.AccountCounts, leg: str) -> dict[str, float | str]:
    """Rule 10 (h): for each counted class, the units held by its `lock.TOP_ACCOUNTS` largest accounts over all its
    units, or "n/a" when the class has none. It returns the shares only, no code and no count."""
    shares: dict[str, float | str] = {}
    for label in COUNTED_LABELS:
        counts = _counts(account_counts, leg, label)
        total = int(counts.sum())
        if total == 0:
            shares[label] = NA_WORD
            continue
        top = int(np.sort(counts)[::-1][: lock.TOP_ACCOUNTS].sum())
        shares[label] = top / total
    return shares


# ---------------------------------------------------------------- figures


def _fig(value: Any) -> float | str:
    """A figure as a JSON number, or the word "n/a" for the marker. Anything else is refused."""
    if value is estimate.NA:
        return NA_WORD
    if isinstance(value, float) and math.isfinite(value):
        return float(value)
    raise ValueError("a figure of the record is neither a finite number nor n/a")


def _view_record(result: estimate.ViewResult) -> dict[str, Any]:
    record: dict[str, Any] = {name: _fig(getattr(result, name)) for name in estimate.FIGURE_NAMES}
    record["weeks_used"] = int(result.weeks_used)
    record["left_out"] = int(result.left_out)
    record["x_held"] = bool(result.x_held)
    record["reasons"] = {str(name): str(reason) for name, reason in result.reasons.items()}
    return record


def _excluded_record(kept: np.ndarray) -> dict[str, Any]:
    record: dict[str, Any] = dict.fromkeys(estimate.FIGURE_NAMES, NA_WORD)
    record["weeks_used"] = 0
    record["left_out"] = int(kept.size)
    record["x_held"] = False
    record["reasons"] = dict.fromkeys(estimate.FIGURE_NAMES, REASON_EXCLUDED_MONTH)
    return record


def _line_figure(values: Sequence[float], share: float) -> tuple[float | str, str | None]:
    if not values:
        return NA_WORD, estimate.REASON_EMPTY
    return float(estimate.market_line_bps(values, share)), None


class _Inputs:
    """The inputs of `build_views` that every leg block reads."""

    def __init__(
        self,
        *,
        s_ref: float,
        share: float,
        symbols: Mapping[int, str],
        non_crypto: Mapping[int, Any],
        eligible: Mapping[tuple[int, int], float],
        s_kv: Mapping[tuple[int, int], float],
        holds: Mapping[str, Any],
        excluded_months: frozenset[str],
        view_sums: Mapping[str, accumulate.SpecSums],
        specs: Sequence[accumulate.ViewSpec],
        account_counts: accumulate.AccountCounts,
    ) -> None:
        self.s_ref = s_ref
        self.share = share
        self.symbols = symbols
        self.non_crypto = non_crypto
        self.eligible = eligible
        self.s_kv = s_kv
        self.holds = holds
        self.excluded_months = excluded_months
        self.view_sums = view_sums
        self.specs = tuple(specs)
        self.account_counts = account_counts

    def spec(self, name: str) -> accumulate.SpecSums:
        found = self.view_sums.get(name)
        if found is None:
            raise ValueError(f"the record needs a view that the spec list does not hold: {name}")
        return found

    def spec_of(self, name: str) -> accumulate.ViewSpec:
        for spec in self.specs:
            if spec.name == name:
                return spec
        raise ValueError(f"the record needs a view that the spec list does not hold: {name}")

    def symbol(self, market: int) -> str:
        found = self.symbols.get(market)
        if not isinstance(found, str):
            raise ValueError("a market of the judged sums has no symbol in the symbols mapping")
        return found

    def view(self, name: str, leg: str, kept: np.ndarray, kind: str) -> dict[str, Any]:
        return _view_record(estimate.view(self.spec(name).sums, self.s_ref, kept, leg, kind))

    def leg_specs(self, leg: str, stem: str) -> list[accumulate.ViewSpec]:
        prefix = f"{leg}.{stem}."
        return [spec for spec in self.specs if spec.leg == leg and spec.name.startswith(prefix)]


# ---------------------------------------------------------------- the paragraph "Markets"


def _market_row(
    inputs: _Inputs, market: int, weight_share: float, own: estimate.MarketEstimate, kept: list[int]
) -> dict[str, Any]:
    row: dict[str, Any] = {"market_id": int(market), "symbol": inputs.symbol(market), "share": float(weight_share)}
    reasons: dict[str, str] = {}
    for key, source, reason_key in (
        ("h_bps", own.h_plain, "h_plain"),
        ("h_part", own.h_part, "h_part"),
        ("h_lo_part", own.h_lo_part, "h_lo_part"),
        ("h_hi_part", own.h_hi_part, "h_hi_part"),
        ("h", own.h, "h"),
        ("h_lo", own.h_lo, "h_lo"),
        ("h_hi", own.h_hi, "h_hi"),
    ):
        row[key] = _fig(source)
        if not isinstance(source, float):
            reasons[key] = own.reasons.get(reason_key, estimate.REASON_NOT_FINITE)
    values = [float(inputs.eligible[(market, week)]) for week in kept if (market, week) in inputs.eligible]
    row["line_bps"], line_reason = _line_figure(values, inputs.share)
    if line_reason is not None:
        reasons["line_bps"] = line_reason
    if isinstance(own.h, float):
        row["at_or_above_line"] = bool(own.h >= lock.LINE)
    else:
        row["at_or_above_line"] = NA_WORD
        reasons["at_or_above_line"] = reasons["h"]
    row["reasons"] = reasons
    return row


def _markets(inputs: _Inputs, leg: str, kept: np.ndarray, sums: estimate.Sums) -> dict[str, Any]:
    kept_list = [int(week) for week in kept.tolist()]
    kept_set = set(kept_list)
    ids = [int(market) for market in np.unique(sums.market).tolist()]
    reference = [market for market in ids if inputs.symbols.get(market) in lock.REFERENCE_SYMBOLS]
    reference_set = set(reference)

    def difference(**options: Any) -> dict[str, Any]:
        return _view_record(estimate.view(sums, inputs.s_ref, kept, leg, estimate.KIND_DIFFERENCE, **options))

    per_week: dict[int, int] = {}
    for _market, week in inputs.eligible:
        per_week[int(week)] = per_week.get(int(week), 0) + 1
    weekly = estimate.weight_shares_by_week(
        sums, kept, [market for market, symbol in inputs.symbols.items() if symbol in BTC_ETH_SYMBOLS]
    )
    market_results = estimate.market_estimates(sums, inputs.s_ref, kept, leg)
    by_market = {result.market: result for result in market_results}

    pairs = sorted((int(week), int(market)) for market, week in inputs.eligible if int(week) in kept_set)
    weight_of = dict(zip(zip(sums.week.tolist(), sums.market.tolist(), strict=True), sums.sum_w.tolist(), strict=True))
    spreads: list[float] = []
    weights: list[float] = []
    for week, market in pairs:
        if (market, week) not in inputs.s_kv:
            raise ValueError("an eligible market-week has no spread in the spread record")
        spreads.append(float(inputs.s_kv[(market, week)]))
        weights.append(float(weight_of.get((week, market), 0)))
    cap = estimate.floor_and_cap(spreads, inputs.s_ref, weights)
    cap_reasons = {
        name: estimate.REASON_EMPTY
        for name in ("share_floor", "share_cap")
        if not isinstance(getattr(cap, name), float)
    }
    line_count = estimate.at_or_above_line(market_results)
    left_out = estimate.leave_one_market_out(sums, inputs.s_ref, kept, leg)

    twenty = []
    for market, weight_share in estimate.most_weight(sums, kept, lock.LINE_MARKETS):
        values = [float(inputs.eligible[(market, week)]) for week in kept_list if (market, week) in inputs.eligible]
        figure, reason = _line_figure(values, inputs.share)
        entry: dict[str, Any] = {
            "market_id": int(market),
            "symbol": inputs.symbol(market),
            "share": float(weight_share),
            "line_bps": figure,
            "reasons": {} if reason is None else {"line_bps": reason},
        }
        twenty.append(entry)

    return {
        "eligible markets by week": [
            {"week_start": _week_start(week), "markets": per_week.get(week, 0)} for week in kept_list
        ],
        "share of the pooled weight by market": [
            {"market_id": int(market), "symbol": inputs.symbol(market), "share": float(weight_share)}
            for market, weight_share in estimate.most_weight(sums, kept, len(ids))
        ],
        "mean share of the week weight by market": [
            {"market_id": int(market), "symbol": inputs.symbol(market), "share": float(mean_share)}
            for market, mean_share in estimate.mean_week_shares(sums, kept)
        ],
        "share of BTC and ETH together by week": [
            {"week_start": _week_start(week), "share": float(value)}
            for week, value in zip(weekly.weeks.tolist(), weekly.share.tolist(), strict=True)
        ],
        "in plain basis points": difference(plain_bps=True),
        "BTC, ETH and SOL alone": {
            "scaled bps": difference(markets=reference),
            "bps": difference(markets=reference, plain_bps=True),
        },
        "all other eligible markets alone": difference(markets=[m for m in ids if m not in reference_set]),
        "crypto perps": difference(markets=[m for m in ids if m not in inputs.non_crypto]),
        "all other perps": difference(markets=[m for m in ids if m in inputs.non_crypto]),
        "ten markets with the most weight": [
            _market_row(inputs, market, weight_share, by_market[market], kept_list)
            for market, weight_share in estimate.most_weight(sums, kept, lock.TOP_MARKETS)
        ],
        "line in bps of the twenty markets with the most weight": twenty,
        "equal weight per market": _view_record(
            estimate.view(sums, inputs.s_ref, kept, leg, estimate.KIND_EQUAL_WEIGHT)
        ),
        "one market left out": {
            "lowest": _fig(left_out.lowest),
            "highest": _fig(left_out.highest),
            "markets": int(left_out.markets),
            "na_count": int(left_out.na_count),
            "reasons": {str(name): str(reason) for name, reason in left_out.reasons.items()},
        },
        "markets at or above their own line": {
            "at_or_above": int(line_count.at_or_above),
            "na_count": int(line_count.na_count),
        },
        "market-weeks at the floor and at the cap": {
            "at_floor": int(cap.at_floor),
            "at_cap": int(cap.at_cap),
            "weight_floor": float(cap.weight_floor),
            "weight_cap": float(cap.weight_cap),
            "share_floor": _fig(cap.share_floor),
            "share_cap": _fig(cap.share_cap),
            "reasons": cap_reasons,
        },
    }


# ---------------------------------------------------------------- the paragraph "Classes and windows"


def _hold_key(code: int) -> str:
    if code == fields.Z:
        return HOLD_Z
    if code == fields.P:
        return HOLD_P
    return HOLD_OTHER


def _windows(inputs: _Inputs, leg: str, kept: np.ndarray) -> dict[str, Any]:
    levels: dict[str, Any] = {}
    for code in COUNTED_CLASSES:
        label = fields.CLASS_LABELS[code]
        spec = inputs.spec(f"{leg}.level.{label}")
        hist = spec.hist[0] if spec.hist else None
        if hist is None:
            raise ValueError("a level view of the record has no histogram")
        median = estimate.median_from_histogram(hist, kept)
        rows = np.isin(spec.sums.week, kept)
        entry: dict[str, Any] = {
            "mean": _view_record(estimate.view(spec.sums, inputs.s_ref, kept, leg, estimate.KIND_LEVEL)),
            "median": _fig(median.value),
            "units": int((spec.sums.n_def_a[rows] + spec.sums.n_undef_a[rows]).sum()),
            "reasons": {} if median.reason is None else {"median": median.reason},
        }
        if leg == LEG_T and code == fields.P:
            # Rule 6 of lock draft 25: class P is read at the hold of each unit's first-match taker fee value, so the
            # record states the map of fee key to hold and no single hold.
            if inputs.spec_of(f"{leg}.level.{label}").offsets != (accumulate.OWN_P_HOLD,):
                raise ValueError(f"holds differs from the hold of the spec {leg}.level.{label}")
            entry["hold_us_by_fee"] = {str(key): int(value) for key, value in inputs.holds[HOLD_P].items()}
            entry["hold_note"] = HOLD_P_NOTE
        elif leg == LEG_T:
            hold = int(inputs.holds[_hold_key(code)])
            if inputs.spec_of(f"{leg}.level.{label}").offsets != (-hold,):
                raise ValueError(f"holds differs from the hold of the spec {leg}.level.{label}")
            entry["hold_us"] = hold
        levels[label] = entry
    block: dict[str, Any] = {"level by class": levels}
    plus = inputs.view(f"{leg}.plus_against_z", leg, kept, estimate.KIND_DIFFERENCE)
    if leg == LEG_T:
        plus_holds = (-int(inputs.holds[HOLD_OTHER]), -int(inputs.holds[HOLD_Z]))
        if inputs.spec_of(f"{leg}.plus_against_z").offsets != plus_holds:
            raise ValueError(f"holds differs from the holds of the spec {leg}.plus_against_z")
        plus["holds_us"] = {"PLUS": int(inputs.holds[HOLD_OTHER]), "Z": int(inputs.holds[HOLD_Z])}
        plus["same_hold"] = bool(inputs.holds[HOLD_OTHER] == inputs.holds[HOLD_Z])
    block["PLUS against Z"] = plus
    if leg == LEG_T:
        for hold in lock.VIEW_T_HOLDS_US:
            block[f"both classes at {duration_word(hold)}"] = inputs.view(
                f"{leg}.both.{_whole_ms(hold)}", leg, kept, estimate.KIND_DIFFERENCE
            )
        block["class Z alone against zero"] = inputs.view(f"{leg}.level.Z", leg, kept, estimate.KIND_LEVEL)
        block[f"class Z at {duration_word(lock.Z_LONG_HOLD_US)}"] = inputs.view(
            f"{leg}.z_600", leg, kept, estimate.KIND_LEVEL
        )
        block["spread-free drift"] = inputs.view(f"{leg}.drift", leg, kept, estimate.KIND_DIFFERENCE)
        block["window before the hold"] = inputs.view(f"{leg}.before_hold", leg, kept, estimate.KIND_DIFFERENCE)
    else:
        for horizon in lock.M_VIEW_HORIZONS_US:
            block[f"leg M at {duration_word(horizon)}"] = inputs.view(
                f"{leg}.horizon.{horizon}", leg, kept, estimate.KIND_DIFFERENCE
            )
        block["by maker class crossed with taker class"] = {
            f"taker class {fields.CLASS_LABELS[code]}": inputs.view(
                f"{leg}.taker.{fields.CLASS_LABELS[code]}", leg, kept, estimate.KIND_DIFFERENCE
            )
            for code in JUDGED_CLASSES
        }
    return block


# ---------------------------------------------------------------- the paragraph "Cuts"


def _cuts(inputs: _Inputs, leg: str, kept: np.ndarray) -> dict[str, Any]:
    months: dict[str, Any] = {}
    month_prefix = f"{leg}.month."
    for spec in sorted(inputs.leg_specs(leg, "month"), key=lambda s: s.name):
        key = spec.name[len(month_prefix) :]
        if key in inputs.excluded_months:
            months[key] = _excluded_record(kept)
        else:
            months[key] = inputs.view(spec.name, leg, kept, estimate.KIND_DIFFERENCE)

    bands = sorted(inputs.leg_specs(leg, "band"), key=lambda s: s.mask.usd_band or (0, 0))
    if not bands:
        raise ValueError("the spec list holds no size band of the leg")
    by_band: dict[str, Any] = {}
    for spec in bands:
        if spec.mask.usd_band is None:
            raise ValueError("a size band spec holds no band")
        lo, hi = spec.mask.usd_band
        by_band[_band_word(lo, hi)] = inputs.view(spec.name, leg, kept, estimate.KIND_DIFFERENCE)
    by_band["no_usd"] = int(inputs.spec(bands[0].name).no_usd)

    usd_name = f"{leg}.usd"
    usd = inputs.view(usd_name, leg, kept, estimate.KIND_DIFFERENCE)
    usd["no_usd"] = int(inputs.spec(usd_name).no_usd)
    usd["usd_not_finite"] = int(inputs.spec(usd_name).usd_not_finite)

    shares = top_shares(inputs.account_counts, leg)
    share_record: dict[str, Any] = dict(shares)
    share_record["reasons"] = {label: estimate.REASON_EMPTY for label, value in shares.items() if value == NA_WORD}
    return {
        "by month": months,
        "by size band": by_band,
        "weighted by USD": usd,
        "usd_note": USD_NOTE,
        f"without {lock.VIEW_DROPPED_DAY.isoformat()}": inputs.view(
            f"{leg}.without_day", leg, kept, estimate.KIND_DIFFERENCE
        ),
        "without the largest account of each class": inputs.view(
            f"{leg}.without_largest", leg, kept, estimate.KIND_DIFFERENCE
        ),
        "share of units held by the ten largest accounts": share_record,
    }


# ---------------------------------------------------------------- the views


def _check_inputs(
    legs: tuple[str, ...],
    specs: Sequence[accumulate.ViewSpec],
    judged: Mapping[str, estimate.LegResult],
    judged_sums: Mapping[str, estimate.Sums],
    view_sums: Mapping[str, accumulate.SpecSums],
    holds: Mapping[str, Any],
) -> None:
    for leg in legs:
        result = judged.get(leg)
        if result is None or result.series is None:
            raise ValueError("a registered leg has no judged result with a week series")
        if leg not in judged_sums:
            raise ValueError("a registered leg has no judged sums")
    names = [spec.name for spec in specs]
    if len(set(names)) != len(names):
        raise ValueError("the spec list names a view twice")
    for spec in specs:
        if spec.leg not in legs:
            raise ValueError("a spec names a leg that is not registered")
    missing = sorted(set(names) - set(view_sums))
    extra = sorted(set(view_sums) - set(names))
    if missing:
        raise ValueError(f"view_sums lacks {len(missing)} view(s) of the spec list, the first is {missing[0]}")
    if extra:
        raise ValueError(f"view_sums holds {len(extra)} view(s) that are not in the spec list, the first is {extra[0]}")
    for key in (HOLD_Z, HOLD_P, HOLD_OTHER):
        if key not in holds:
            raise ValueError(f"holds lacks the key {key}")
    by_fee = holds[HOLD_P]
    # An empty map passes `all` vacuously and would write `"hold_us_by_fee": {}`, so it is refused (gate 275 EDIT 1).
    if (
        not isinstance(by_fee, Mapping)
        or not by_fee
        or not all(
            isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool) and value > 0
            for key, value in by_fee.items()
        )
    ):
        raise ValueError(f"holds[{HOLD_P}] must be a mapping of fee key to a positive whole number of microseconds")


def build_views(
    *,
    registered_legs: Sequence[str],
    specs: Sequence[accumulate.ViewSpec],
    judged: Mapping[str, estimate.LegResult],
    judged_sums: Mapping[str, estimate.Sums],
    view_sums: Mapping[str, accumulate.SpecSums],
    eligible: Mapping[tuple[int, int], float],
    s_kv: Mapping[tuple[int, int], float],
    s_ref: float,
    share: float,
    symbols: Mapping[int, str],
    non_crypto: Mapping[int, Any],
    account_counts: accumulate.AccountCounts,
    holds: Mapping[str, Any],
    d_p_by_fee: Sequence[tuple[str, int]],
    excluded_months: Sequence[str],
) -> dict[str, Any]:
    """The record of rule 10: `{"legs": {leg: {...}}, "caveats": [...], "not_registered": [...]}`.

    One block per registered leg, with the keys of the text's own words. A figure is a JSON number or the string "n/a"
    with its reason word in a sibling `reasons` object. Every view is read with `estimate.view` over the kept weeks of
    its leg (`judged[leg].series.weeks`), clause (x) of rule 9 reported and not applied. The refusals (ValueError) hold
    no value of the data. `d_p_by_fee` is the pairs of `SkeletonConfig.d_p_by_fee` the sums were accumulated with:
    `holds[HOLD_P]`, which the record states, must equal them (gate 275 note 4).
    """
    legs = _check_legs(registered_legs)
    _check_inputs(legs, specs, judged, judged_sums, view_sums, holds)
    if dict(d_p_by_fee) != dict(holds[HOLD_P]):
        raise ValueError("holds[D_P] differs from the premium holds the sums were accumulated with")
    # The months of `lock.EXCLUDED_MONTHS` come in as an argument (gate 236 note 4): D2b passes the filled bracket of
    # the lock, checked equal to the config's, and an unfilled bracket (None) is refused here, never read as no month.
    if excluded_months is None or isinstance(excluded_months, str):
        raise ValueError("excluded_months must be a sequence of month words, the filled bracket of the lock")
    if not all(isinstance(month, str) for month in excluded_months):
        raise ValueError("excluded_months holds an entry that is not a month word")
    excluded = frozenset(excluded_months)
    inputs = _Inputs(
        s_ref=s_ref,
        share=share,
        symbols=symbols,
        non_crypto=non_crypto,
        eligible=eligible,
        s_kv=s_kv,
        holds=holds,
        excluded_months=excluded,
        view_sums=view_sums,
        specs=specs,
        account_counts=account_counts,
    )
    blocks: dict[str, Any] = {}
    for leg in legs:
        series = judged[leg].series
        assert series is not None
        kept = np.asarray(series.weeks, dtype=np.int64)
        block: dict[str, Any] = {}
        block.update(_markets(inputs, leg, kept, judged_sums[leg]))
        block.update(_windows(inputs, leg, kept))
        block.update(_cuts(inputs, leg, kept))
        blocks[leg] = block
    return {
        "legs": blocks,
        "caveats": list(CAVEATS),
        "not_registered": [leg for leg in lock.LEGS if leg not in legs],
    }
