"""The density record of rule 2 item 6, check C5's row counts and the share table of check C8 (lock draft 16, Part A2):
pure functions from the return-free tally of Part A1b to records of plain JSON types.

This module reads no file and opens no path. It reads no price, size or amount: every number it sees is a count of the
tally, the weight `W` of the tally (a sum of `n_Z n_P / (n_Z + n_P)` over cells, so a function of counts alone) or the
count of minutes of a market-week that has a measured spread. A spread value, `S*_kv`, `S_ref` and `SHARE` never reach
it: the spread record is read by `run.read_spread_minutes`, which hands over `{(market id, week): minutes}` and nothing
else (the text's last paragraph after the C11 row: "No step before the run holds both").

IMPORTS: the standard library, numpy and, of the package, `accumulate`, `estimate`, `fields`, `lock` and `skeleton`. No
`data`, `checks`, `spread`, pyarrow or json. The numbers of the text come from `lock` (`COVER_MIN`, `MIN_CELLS_WEEK`,
`MIN_WEEKS`, `SPREAD_MIN_MINUTES`, `STALE_US`, `H_US`, `MINUTE_US`). The numeric literals are 0, 1, 2 and 100 (the
percentage test of check C5) and the one constant `C8_TOP_MARKETS` (a test reads this file's syntax tree).

JSON TYPES. `build_density`, `build_share_table`, `c5_counts` and `build_parameters` return dicts with string keys,
lists, Python ints and floats, strings, bools and None, no tuple, no int key and no numpy scalar, so a frozen record
loaded from JSON equals one built in memory. `eligible_market_weeks` returns a frozenset of `(market id, week)` pairs
and `density_problems` a tuple of strings. A week is written as the ISO date of its Monday in a record and as the day
number of that Monday (`fields.day_number`) in a pair or a mapping key, as `accumulate` has it.

THE RECORDS
- `build_density(tally, spread_minutes, ...)`: one entry per row of the tally, eligible or not, in `(week, market)`
  order (rule 2 item 6: clause (a) coverage, clause (b) a measured spread). Its inner record is the `result` of the
  envelope that `run.py density` writes, with the C5 section added after it as `result["c5"]`.
- `eligible_market_weeks(record)`: the pairs of the eligible entries. Parts C and D2 build the priced pass's `eligible`
  mapping from it, so the definition lives in one place.
- `build_share_table(record, non_crypto=...)`: check C8 from the density record alone. Each leg also holds
  `mean_week_share` (lock draft 25, rule 10): `[market id, share]` pairs, each market's mean over the kept weeks of its
  share of the week's `W` (`estimate.mean_week_shares`), null when the leg has no kept week.
- `c5_counts(perp_counts, other_result, types)`: check C5's row counts by market type and clause (a) for the other
  markets. Clause (b) is not testable for them: the spread record holds perp markets only.
- `density_problems(frozen, recomputed)`: what Part D2 calls to compare a frozen record with a recount. It ignores the
  key `c5` (D2 makes no "other" pass) and the parameters `package_digest`, `sets_sha256` and `spread_record_sha256`
  (informational: D2 takes the sets from `lock.FEE_SETS` and checks the spread record's sha256 against the anchor on its
  own, and filling the brackets changes `lock.py` after this record is frozen). Floats are compared by exact value, so
  `W` must be bit-equal (see `accumulate`'s CHOICE on partial sums: it holds for one day list, which both use).

MEMORY. `run.py density` makes two full passes over the study's day files, one after the other: the scope `"perp"`
and then the scope `"other"`. Their peaks do not add: the peak of the command is the larger of the two passes' peaks,
and each pass's peak is the skeleton's peak plus `accumulate`'s on top of it, as both docstrings state. This module's
own memory is small: the tally and the record hold one row per (market, week), at most markets x weeks, a few hundred
bytes each. The wall time is not estimated here: the `run` block of the envelope measures it.
"""

from __future__ import annotations

import copy
import datetime as dt
import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from horizon.zf1 import accumulate, estimate, fields, lock, skeleton

# Check C8: "the five largest markets". `estimate.most_weight` ranks them, for C8 and for the run's view (g) alike.
C8_TOP_MARKETS = 5
PERP = "perp"
UNLISTED = "unlisted"
NULL_KEY = "null"
BTC_SYMBOL = "BTC"
ETH_SYMBOL = "ETH"
NO_WEIGHT = "no weight"
CLAUSE_B_TEXT = "not testable: the spread record holds perp markets only"
NON_CRYPTO_SOURCE = "argument"
IGNORED_PARAMETERS = frozenset({"package_digest", "sets_sha256", "spread_record_sha256"})
IGNORED_FIELDS = frozenset({"c5"})
_MISSING = object()


# ---------------------------------------------------------------- small helpers


def _is_int(value: object) -> bool:
    return isinstance(value, int | np.integer) and not isinstance(value, bool)


def _iso(week: int) -> str:
    """The ISO date of the Monday whose day number is `week`."""
    return (fields.EPOCH + dt.timedelta(days=week)).isoformat()


def _week_number(week_start: str) -> int:
    return fields.day_number(dt.date.fromisoformat(week_start))


def _coverage_ok(judged_prints: int, covered: int) -> bool:
    """Clause (a) of rule 2 item 6, exact integer arithmetic with `COVER_MIN` as a fraction: `covered / judged_prints`
    is at least `COVER_MIN`. A row with no judged print fails."""
    return judged_prints > 0 and covered * lock.COVER_MIN.denominator >= judged_prints * lock.COVER_MIN.numerator


def _above_one_percent(count: int, total: int) -> bool:
    """More than 1% of `total`, exact: `count x 100 > total`, so exactly 1% is not above."""
    return count * 100 > total


def _share(part: float, total: float) -> float | None:
    """`part / total`, None when `total` is not above zero (the reason is written beside it: `NO_WEIGHT`)."""
    return part / total if total > 0 else None


def _same(left: Any, right: Any) -> bool:
    """Equality of two JSON values by type and exact value (a float is compared bit for bit, an int is never a
    float)."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right, strict=True))
    return type(left) is type(right) and bool(left == right)


# ---------------------------------------------------------------- the measured spreads, as density takes them


def check_spread_minutes(spread_minutes: Mapping[tuple[int, int], int]) -> dict[tuple[int, int], int]:
    """The measured spreads as `{(market id, week): minutes}` (week: the day number of a Monday), checked: every key an
    integer pair, every week a Monday, every count an int of at least `lock.SPREAD_MIN_MINUTES`. Else a ValueError
    whose text holds no value. Returns a plain dict of Python ints."""
    checked: dict[tuple[int, int], int] = {}
    for key, minutes in spread_minutes.items():
        if not (isinstance(key, tuple) and len(key) == 2 and all(_is_int(k) for k in key)):
            raise ValueError("spread_minutes must map (market id, week) pairs of integers to counts of minutes")
        market, week = int(key[0]), int(key[1])
        if not _is_int(minutes) or int(minutes) < lock.SPREAD_MIN_MINUTES:
            raise ValueError(
                "spread_minutes holds a count that is not an int of at least the minutes of a measured spread"
            )
        try:
            monday = fields.EPOCH + dt.timedelta(days=week)
        except OverflowError:
            raise ValueError("spread_minutes holds a week that is not the day number of a Monday") from None
        if monday.weekday() != 0:
            raise ValueError("spread_minutes holds a week that is not the day number of a Monday")
        checked[(market, week)] = int(minutes)
    return checked


def _check_symbols(perp_symbols: Mapping[int, str]) -> dict[int, str]:
    out: dict[int, str] = {}
    for market, symbol in perp_symbols.items():
        if not _is_int(market) or not isinstance(symbol, str):
            raise ValueError("perp_symbols must map market ids of integers to symbols")
        out[int(market)] = symbol
    return out


# ---------------------------------------------------------------- the parameters


def build_parameters(
    *,
    span_first: dt.date,
    excluded_months: Sequence[str],
    days: Sequence[dt.date],
    event_rule: str,
    d_z_us: int,
    d_p_by_fee: Mapping[str, int],
    clock_column: str,
    clock_unit: str,
    maker_fee_column: str,
    taker_fee_column: str,
    sets: fields.FeeSets,
    sets_sha256: str,
    markets_sha256: str,
    spread_record_sha256: str,
    package_digest: str,
) -> dict[str, Any]:
    """The `parameters` of the density record: every value the record used. `package_digest`, `sets_sha256` and
    `spread_record_sha256` are for information (`density_problems` ignores them). `days` is the day list of the passes
    (`skeleton.study_days(span_first)`), of which the first and the last day are written."""
    return {
        "span_first": span_first.isoformat(),
        "excluded_months": sorted(excluded_months),
        "first_day": days[0].isoformat(),
        "last_day": days[-1].isoformat(),
        "event_rule": event_rule,
        "d_z_us": int(d_z_us),
        "d_p_by_fee": {str(key): int(hold) for key, hold in sorted(d_p_by_fee.items())},
        "stale_us": lock.STALE_US,
        "h_us": lock.H_US,
        "minute_us": lock.MINUTE_US,
        "cover_min": f"{lock.COVER_MIN.numerator}/{lock.COVER_MIN.denominator}",
        "spread_min_minutes": lock.SPREAD_MIN_MINUTES,
        "clock_column": clock_column,
        "clock_unit": clock_unit,
        "maker_fee_column": maker_fee_column,
        "taker_fee_column": taker_fee_column,
        "fee_sets": {
            role: {label: sorted(keys) for label, keys in sets.members[role].items()} for role in fields.ROLES
        },
        "sets_sha256": sets_sha256,
        "markets_sha256": markets_sha256,
        "spread_record_sha256": spread_record_sha256,
        "package_digest": package_digest,
    }


# ---------------------------------------------------------------- the density record


def _leg_rows(leg: accumulate.LegTally) -> dict[str, list[Any]]:
    """The columns of one leg of the tally as lists of Python numbers (slot a is class Z, slot b is class P)."""
    return {
        "n_def_z": leg.n_def_a.tolist(),
        "n_def_p": leg.n_def_b.tolist(),
        "n_undef_z": leg.n_undef_a.tolist(),
        "n_undef_p": leg.n_undef_b.tolist(),
        "cells": leg.cells.tolist(),
        "units_by_class": leg.units_by_class.tolist(),
        "W": leg.w_sum.tolist(),
    }


def build_density(
    tally: accumulate.Tally,
    spread_minutes: Mapping[tuple[int, int], int],
    *,
    perp_symbols: Mapping[int, str],
    parameters: Mapping[str, Any],
    counts: Mapping[str, Any],
) -> dict[str, Any]:
    """The inner density record (rule 2 item 6). `tally` is that of a return-free pass of the scope `"perp"` (another
    scope is a ValueError, and so is a market of the tally that is not a key of `perp_symbols`), `spread_minutes` the
    measured spreads (`check_spread_minutes`), `perp_symbols` `{market id: symbol}` for every perp of `markets.json`,
    `parameters` the dict of `build_parameters` and `counts` the pass's `SkeletonCounts.as_dict()`.

    An entry per row of the tally. ELIGIBLE is clause (a) (`_coverage_ok` on leg M's `judged_prints` and `covered`)
    and clause (b) (the market-week is a key of `spread_minutes`). A key of `spread_minutes` with no row of the tally is
    counted in `spread_without_prints` and is no error."""
    if tally.market_scope != "perp":
        raise ValueError("the density record needs the tally of the scope perp")
    measured = check_spread_minutes(spread_minutes)
    symbols = _check_symbols(perp_symbols)
    weeks, markets = tally.week.tolist(), tally.market.tolist()
    judged, covered = tally.judged_prints.tolist(), tally.covered.tolist()
    if any(market not in symbols for market in markets):
        raise ValueError("the tally holds a market that is not a perp market of perp_symbols")
    # CHOICE: the record is `{"entries": [...]}` in the tally's (week, market) order, each entry holds the coverage
    # figures and a `legs` object with the leg letters as keys (so a leg's field names are the same in both), and the
    # `units_by_class` of a leg is a dict by class label, not a list by position.
    columns = {name: _leg_rows(tally.legs[name]) for name in lock.LEGS}
    entries: list[dict[str, Any]] = []
    for i, (week, market) in enumerate(zip(weeks, markets, strict=True)):
        ok = _coverage_ok(judged[i], covered[i])
        minutes = measured.get((market, week))
        legs = {
            name: {
                "n_def_z": columns[name]["n_def_z"][i],
                "n_def_p": columns[name]["n_def_p"][i],
                "n_undef_z": columns[name]["n_undef_z"][i],
                "n_undef_p": columns[name]["n_undef_p"][i],
                "cells": columns[name]["cells"][i],
                "units_by_class": dict(zip(fields.CLASS_LABELS, columns[name]["units_by_class"][i], strict=True)),
                "W": columns[name]["W"][i],
            }
            for name in lock.LEGS
        }
        entries.append(
            {
                "market_id": market,
                "symbol": symbols[market],
                "week_start": _iso(week),
                "judged_prints": judged[i],
                "covered": covered[i],
                "coverage_ok": ok,
                "spread_minutes": minutes,
                "eligible": ok and minutes is not None,
                "legs": legs,
            }
        )
    seen = set(zip(markets, weeks, strict=True))
    return {
        "parameters": copy.deepcopy(dict(parameters)),
        "perp_markets": [[market, symbols[market]] for market in sorted(symbols)],
        "eligible_count": sum(1 for entry in entries if entry["eligible"]),
        "spread_without_prints": sum(1 for key in measured if key not in seen),
        "skeleton_counts": copy.deepcopy(dict(counts)),
        "entries": entries,
    }


def eligible_market_weeks(record: Mapping[str, Any]) -> frozenset[tuple[int, int]]:
    """The `(market id, week)` pairs of the eligible entries of an inner density record (week: the day number of the
    Monday). Parts C and D2 build the priced pass's `eligible` mapping from this set and the spread record."""
    return frozenset(
        (int(entry["market_id"]), _week_number(entry["week_start"])) for entry in record["entries"] if entry["eligible"]
    )


# ---------------------------------------------------------------- check C8, the share table


def check_non_crypto(non_crypto: Mapping[int, str], perp: Mapping[int, str]) -> dict[int, str]:
    """Check `non_crypto` (`{market id: symbol}`) against the record's perp markets (`{market id: symbol}`): every id
    must be a perp market with that symbol, else a ValueError whose text holds no value. Returns the ids as ints."""
    out: dict[int, str] = {}
    for market, symbol in non_crypto.items():
        if not _is_int(market) or int(market) not in perp:
            raise ValueError("non_crypto holds a market id that is not a perp market of the density record")
        if perp[int(market)] != symbol:
            raise ValueError("non_crypto holds a symbol that differs from the symbol of its perp market")
        out[int(market)] = symbol
    return out


def _leg_of(entry: Mapping[str, Any], leg: str) -> Mapping[str, Any]:
    legs: Mapping[str, Mapping[str, Any]] = entry["legs"]
    return legs[leg]


def _has_units(row: Mapping[str, Any]) -> bool:
    """A judged unit of class Z or P, defined or not (the rows that `accumulate`'s `Sums` keeps)."""
    return row["n_def_z"] + row["n_def_p"] + row["n_undef_z"] + row["n_undef_p"] > 0


def _units_by_class(entries: Sequence[Mapping[str, Any]], leg: str) -> dict[str, int]:
    return {label: sum(_leg_of(e, leg)["units_by_class"][label] for e in entries) for label in fields.CLASS_LABELS}


def _sums(entries: Sequence[Mapping[str, Any]], leg: str) -> estimate.Sums:
    """The rows of `entries` that hold a unit of class Z or P of `leg`, as the `Sums` that C8 and the run's view (g)
    both rank by. Only the columns that `estimate.most_weight` reads carry a value of the record, the others are 0 and
    `s_star` is 1."""
    rows = [e for e in entries if _has_units(_leg_of(e, leg))]

    def ints(values: list[int]) -> np.ndarray:
        return np.array(values, dtype=np.int64)

    def floats(values: list[float]) -> np.ndarray:
        return np.array(values, dtype=np.float64)

    zeros = [0.0] * len(rows)
    return estimate.Sums(
        week=ints([_week_number(e["week_start"]) for e in rows]),
        market=ints([e["market_id"] for e in rows]),
        sum_wd=floats(zeros),
        sum_w=floats([_leg_of(e, leg)["W"] for e in rows]),
        cells=ints([_leg_of(e, leg)["cells"] for e in rows]),
        s_star=floats([1.0] * len(rows)),
        n_def_a=ints([_leg_of(e, leg)["n_def_z"] for e in rows]),
        n_def_b=ints([_leg_of(e, leg)["n_def_p"] for e in rows]),
        n_undef_a=ints([_leg_of(e, leg)["n_undef_z"] for e in rows]),
        n_undef_b=ints([_leg_of(e, leg)["n_undef_p"] for e in rows]),
        sum_clip_a=floats(zeros),
        sum_clip_b=floats(zeros),
    )


# CHOICE: the table holds per leg, per week, `weight` (the sum of the week's `W`) and `share_reason` ("no weight" when
# the weight is not above zero, the shares are then null), and per leg `markets_ever_eligible` over both legs' entries
# alike. The share of the five largest markets together is not a field: it is the sum of `largest_markets`.
def _week_table(week_start: str, entries: Sequence[Mapping[str, Any]], leg: str) -> dict[str, Any]:
    weight = math.fsum(_leg_of(e, leg)["W"] for e in entries)
    cells = sum(_leg_of(e, leg)["cells"] for e in entries)
    pair = math.fsum(_leg_of(e, leg)["W"] for e in entries if e["symbol"] in (BTC_SYMBOL, ETH_SYMBOL))
    return {
        "week_start": week_start,
        "eligible_markets": {"count": len(entries), "ids": [e["market_id"] for e in entries]},
        "usable_cells": cells,
        "kept": cells >= lock.MIN_CELLS_WEEK,
        "weight": weight,
        "market_shares": [[e["market_id"], _share(_leg_of(e, leg)["W"], weight)] for e in entries],
        "btc_eth_share": _share(pair, weight),
        "share_reason": None if weight > 0 else NO_WEIGHT,
    }


def _leg_table(
    leg: str, by_week: Mapping[str, Sequence[Mapping[str, Any]]], non_crypto: Mapping[int, str]
) -> dict[str, Any]:
    weeks = [_week_table(week_start, entries, leg) for week_start, entries in by_week.items()]
    kept_weeks = [week["week_start"] for week in weeks if week["kept"]]
    everyone = [e for entries in by_week.values() for e in entries]
    kept = [e for week_start in kept_weeks for e in by_week[week_start]]
    total = math.fsum(_leg_of(e, leg)["W"] for e in kept)

    def held(wanted: Any) -> float | None:
        return _share(math.fsum(_leg_of(e, leg)["W"] for e in kept if wanted(e)), total)

    kept_numbers = [_week_number(w) for w in kept_weeks]
    largest = estimate.most_weight(_sums(kept, leg), kept_numbers, C8_TOP_MARKETS)
    # Rule 10 of lock draft 25: each market's mean share of the week weight over the kept weeks (section 4), null when
    # the leg has no kept week.
    mean_share = (
        [[market, share] for market, share in estimate.mean_week_shares(_sums(kept, leg), kept_numbers)]
        if kept_numbers
        else None
    )
    return {
        "weeks": weeks,
        "kept_weeks": kept_weeks,
        "kept_week_count": len(kept_weeks),
        "meets_min_weeks": len(kept_weeks) >= lock.MIN_WEEKS,
        "markets_ever_eligible": sorted({e["market_id"] for e in everyone}),
        "units_by_class": {
            "kept_weeks": _units_by_class(kept, leg),
            "all_eligible": _units_by_class(everyone, leg),
        },
        "kept_weight": total,
        "share_reason": None if total > 0 else NO_WEIGHT,
        "share_btc": held(lambda e: e["symbol"] == BTC_SYMBOL),
        "share_eth": held(lambda e: e["symbol"] == ETH_SYMBOL),
        "share_non_crypto": held(lambda e: e["market_id"] in non_crypto),
        "largest_markets": [[market, share] for market, share in largest],
        "mean_week_share": mean_share,
    }


def build_share_table(record: Mapping[str, Any], *, non_crypto: Mapping[int, str]) -> dict[str, Any]:
    """Check C8 from an inner density record alone: per leg and per week with any eligible entry, the eligible markets,
    the usable cells, `kept` (at least `lock.MIN_CELLS_WEEK`), each market's share of the week's `W` and the share of
    BTC and ETH together. Over the span, per leg, the kept weeks and whether they number at least `lock.MIN_WEEKS`, the
    markets ever eligible, the units per class (over the eligible entries of the kept weeks and, apart, over all
    eligible entries) and the share of the total `W` of the kept weeks held by BTC, by ETH, by the five largest markets
    (what `estimate.most_weight` returns, as `[id, share]` pairs) and by `non_crypto`.

    `non_crypto` is `{market id: symbol}`, required and possibly empty: every id must be a perp of the record with that
    symbol, else a ValueError whose text holds no value. The table records it with `"non_crypto_source": "argument"`
    and says whether `lock.NON_CRYPTO` is unfilled, equal to it or different from it, so a provisional table cannot
    pass as the filled one. No spread value enters: the table is a function of the record."""
    perp = {int(market): symbol for market, symbol in record["perp_markets"]}
    checked = check_non_crypto(non_crypto, perp)
    # CHOICE: the eligible entries are ordered by (ISO week, market id), which is the `(week, market)` order of the
    # record and of `accumulate`, so every `math.fsum` below adds in that order.
    eligible = sorted((e for e in record["entries"] if e["eligible"]), key=lambda e: (e["week_start"], e["market_id"]))
    by_week: dict[str, list[Mapping[str, Any]]] = {}
    for entry in eligible:
        by_week.setdefault(entry["week_start"], []).append(entry)
    if lock.NON_CRYPTO is None:
        lock_state = "unfilled"
    elif dict(lock.NON_CRYPTO) == checked:
        lock_state = "equal"
    else:
        lock_state = "differs"
    return {
        "non_crypto": {str(market): checked[market] for market in sorted(checked)},
        "non_crypto_source": NON_CRYPTO_SOURCE,
        "lock_non_crypto": lock_state,
        "min_cells_week": lock.MIN_CELLS_WEEK,
        "min_weeks": lock.MIN_WEEKS,
        "legs": {leg: _leg_table(leg, by_week, checked) for leg in lock.LEGS},
    }


# ---------------------------------------------------------------- check C5, the other markets


def _market_id(key: str) -> int:
    try:
        return int(key)
    except ValueError:
        raise ValueError("trade_rows_by_market holds a key that is not a market id or null") from None


def _type_block(ids: Sequence[int], rows: Mapping[int, int], total: int) -> dict[str, Any]:
    """The rows of a group of markets that is not the perps: their sum, each market's count, whether the sum holds more
    than 1% of the span's trade rows and the markets that hold more than 1% on their own."""
    count = sum(rows[i] for i in ids)
    return {
        "rows": count,
        "markets": {str(i): rows[i] for i in ids},
        "above_one_percent": _above_one_percent(count, total),
        "markets_above_one_percent": [i for i in ids if _above_one_percent(rows[i], total)],
    }


def _other_pass(other_result: accumulate.Tally | skeleton.DataError, types: Mapping[int, str]) -> dict[str, Any]:
    if isinstance(other_result, skeleton.DataError):
        return {"stopped": True, "text": str(other_result)}
    if not isinstance(other_result, accumulate.Tally):
        raise ValueError("other_result must be the tally of the scope other or the DataError it raised")
    if other_result.market_scope != "other":
        raise ValueError("the tally of the other markets must be of the scope other")
    weeks, markets = other_result.week.tolist(), other_result.market.tolist()
    judged, covered = other_result.judged_prints.tolist(), other_result.covered.tolist()
    rows: list[dict[str, Any]] = []
    meeting: set[int] = set()
    for week, market, j, c in zip(weeks, markets, judged, covered, strict=True):
        kind = types.get(market, UNLISTED)
        if kind == PERP:
            raise ValueError("the tally of the other markets holds a perp market")
        ok = _coverage_ok(j, c)
        if ok:
            meeting.add(market)
        rows.append(
            {
                "market_id": market,
                "market_type": kind,
                "week_start": _iso(week),
                "judged_prints": j,
                "covered": c,
                "coverage_ok": ok,
            }
        )
    return {"stopped": False, "market_weeks": rows, "markets_meeting_clause_a": sorted(meeting)}


def c5_counts(
    perp_counts: Mapping[str, Any],
    other_result: accumulate.Tally | skeleton.DataError,
    types: Mapping[int, str],
    fee_rows_by_day: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Check C5's row counts and clause (a) for the other markets, and the launch counts of lock draft 25
    (`fee_rows_by_day`, the result of `checks.check_fee_days` over the 15 launch days, written as given under that key
    and left out when it is None). `density_problems` ignores the whole section.

    `perp_counts` is the perp pass's `SkeletonCounts.as_dict()`, whose `trade_rows_by_market` counts the trade rows of
    every market id (and of the null key) in the files dated on or after `span_first`, in both scopes. `types` is
    `{market id: market_type}` of every listed entry of `markets.json`. The section writes the count of every listed id
    under its type (`perp`, or each other type by its name), every unlisted id that has rows, and the rows of the null
    key. The denominator is every trade row of every key, the null key included. `above_one_percent` is
    `count x 100 > total`, written for each non-perp type on the sum of its markets, for all unlisted ids together, and,
    as `markets_above_one_percent`, for each listed non-perp market and each unlisted id on its own count.

    `other_result` is the `Tally` of the return-free pass of the scope `"other"` or the DataError it raised: for a
    Tally, per market-week the judged prints, the covered prints and whether clause (a) holds, and the markets with at
    least one week that meets it. For a DataError, `{"stopped": true, "text": ...}`, whose text names the file label,
    the stage, the field and a count and holds no value. Clause (b) is not testable for the other markets."""
    # CHOICE: the section keeps `perp`, `other_types`, `unlisted` and `null_rows` as separate keys, so a market type
    # named like one of them cannot collide with it. Every listed id is written, zeros included. The null key is in the
    # denominator and is written apart.
    trade_rows = perp_counts["trade_rows_by_market"]
    listed = {int(market): str(kind) for market, kind in types.items()}
    per_id = dict.fromkeys(listed, 0)
    unlisted: dict[int, int] = {}
    null_rows = 0
    for key, count in trade_rows.items():
        if key == NULL_KEY:
            null_rows += int(count)
            continue
        market = _market_id(key)
        if market in listed:
            per_id[market] += int(count)
        else:
            unlisted[market] = unlisted.get(market, 0) + int(count)
    total = sum(per_id.values()) + sum(unlisted.values()) + null_rows
    perp_ids = sorted(market for market, kind in listed.items() if kind == PERP)
    other_types = {
        kind: _type_block(sorted(market for market, k in listed.items() if k == kind), per_id, total)
        for kind in sorted({kind for kind in listed.values() if kind != PERP})
    }
    section: dict[str, Any] = {
        "trade_rows": total,
        "perp": {"rows": sum(per_id[i] for i in perp_ids), "markets": {str(i): per_id[i] for i in perp_ids}},
        "other_types": other_types,
        "unlisted": _type_block(sorted(unlisted), unlisted, total),
        "null_rows": null_rows,
        "other_pass": _other_pass(other_result, listed),
        "clause_b": CLAUSE_B_TEXT,
    }
    if fee_rows_by_day is not None:
        section["fee_rows_by_day"] = copy.deepcopy(dict(fee_rows_by_day))
    return section


# ---------------------------------------------------------------- the comparison Part D2 makes


def _entry_differences(frozen: Mapping[str, Any], recomputed: Mapping[str, Any]) -> list[str]:
    """The names of the fields of one entry that differ (a leg's field as `legs.<leg>.<field>`), never a value."""
    names: list[str] = []
    for name in sorted((set(frozen) | set(recomputed)) - {"legs"}):
        if not _same(frozen.get(name, _MISSING), recomputed.get(name, _MISSING)):
            names.append(name)
    old, new = frozen.get("legs", {}), recomputed.get("legs", {})
    for leg in sorted(set(old) | set(new)):
        a, b = old.get(leg), new.get(leg)
        if not (isinstance(a, dict) and isinstance(b, dict)):
            if not _same(a, b):
                names.append(f"legs.{leg}")
            continue
        for name in sorted(set(a) | set(b)):
            if not _same(a.get(name, _MISSING), b.get(name, _MISSING)):
                names.append(f"legs.{leg}.{name}")
    return names


def density_problems(frozen: Mapping[str, Any], recomputed: Mapping[str, Any]) -> tuple[str, ...]:
    """The differences between a frozen inner density record and a recomputed one, as texts. Empty when they agree.

    Compared: every field of every entry, `perp_markets`, `skeleton_counts`, `eligible_count`, `spread_without_prints`
    and every parameter but `package_digest`, `sets_sha256` and `spread_record_sha256`. Ignored: the key `c5`. Floats
    are compared by exact value. A difference in an entry names the field and the market-week (id and ISO date), a
    difference elsewhere names only the top-level field or the parameter. No text holds a count, a weight, a month key,
    a fee key or the value of a parameter. Entries are matched by `(market id, week_start)`: a key twice in one record
    reads "entry duplicated" with the market id and the date, and the same keys in another order read "entries order
    differs"."""
    problems: list[str] = []
    skipped = IGNORED_FIELDS | {"parameters", "entries"}
    for name in sorted((set(frozen) | set(recomputed)) - skipped):
        if not _same(frozen.get(name, _MISSING), recomputed.get(name, _MISSING)):
            problems.append(f"{name} differs")
    old_parameters, new_parameters = frozen.get("parameters", {}), recomputed.get("parameters", {})
    for name in sorted((set(old_parameters) | set(new_parameters)) - IGNORED_PARAMETERS):
        if not _same(old_parameters.get(name, _MISSING), new_parameters.get(name, _MISSING)):
            problems.append(f"parameter {name} differs")
    keys = {
        "frozen": [(e["market_id"], e["week_start"]) for e in frozen.get("entries", [])],
        "recomputed": [(e["market_id"], e["week_start"]) for e in recomputed.get("entries", [])],
    }
    for which, listed in keys.items():
        seen_keys: set[tuple[Any, Any]] = set()
        repeated: set[tuple[Any, Any]] = set()
        for key in listed:
            if key in seen_keys:
                repeated.add(key)
            seen_keys.add(key)
        for market, week_start in sorted(repeated, key=lambda k: (k[1], k[0])):
            problems.append(f"entry duplicated in the {which} record: market {market} week {week_start}")
    if (
        all(len(set(listed)) == len(listed) for listed in keys.values())
        and set(keys["frozen"]) == set(keys["recomputed"])
        and keys["frozen"] != keys["recomputed"]
    ):
        problems.append("entries order differs")
    before = {(e["market_id"], e["week_start"]): e for e in frozen.get("entries", [])}
    after = {(e["market_id"], e["week_start"]): e for e in recomputed.get("entries", [])}
    for market, week_start in sorted(before.keys() | after.keys(), key=lambda key: (key[1], key[0])):
        where = f"market {market} week {week_start}"
        if (market, week_start) not in after:
            problems.append(f"entry of {where} is missing from the recomputed record")
        elif (market, week_start) not in before:
            problems.append(f"entry of {where} is not in the frozen record")
        else:
            for name in _entry_differences(before[market, week_start], after[market, week_start]):
                problems.append(f"entry of {where}: {name} differs")
    return tuple(problems)
