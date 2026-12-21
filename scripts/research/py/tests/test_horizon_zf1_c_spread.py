"""Tests of the spread side of Part C: the synthetic minute rule and the sink (`dryrun.fold_minutes`,
`dryrun.SpreadSink`, `dryrun.synthetic_spread_record`), tests 10 and 11 of the brief, and the refactor of
`spread.build_spread_record` into `week_rows` and `finish_record`.

TEST 11 compares the refactored `spread.build_spread_record` with a pinned verbatim copy of the function as it stood at
commit `09baf1d6` (`git show 09baf1d6:scripts/research/py/horizon/zf1/spread.py | sed -n 143,264p`, 5,039 bytes). The
copy is a string, its sha256 is asserted first, then it is executed in a copy of the namespace of `horizon.zf1.spread`
and run on three folds beside the new function. The records must be equal as JSON text with the keys in their written
order (`sort_keys=False`), so a change of the order of a key is a failure too."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import dryrun, lock, spread
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_spread import (
    W2_MON,
    W_A,
    blocks,
    by_week,
    standard_week,
    three_weeks,
    week_of,
)

OLD_BYTES = 5039
OLD_SHA256 = "76fd197778071911febb3897b1afb07a58c3f98210799b15f0355be0466fca62"

_OLD_BUILD_SPREAD_RECORD = '''def build_spread_record(
    fold_root: Path | str,
    manifest_path: Path | str,
    markets_path: Path | str,
    *,
    manifest_sha256: str,
    span_first: dt.date,
    days: Sequence[dt.date],
    excluded_months: Sequence[str],
) -> dict[str, Any]:
    """Compute the spread record. Raises DataError on every stop listed in the module docstring, and on
    `excluded_months=None`. `excluded_months` has no default: the caller names the months or passes `()`."""
    data.check_date(span_first)
    if span_first.weekday() != 0:
        raise DataError(f"--span-first {span_first.isoformat()} is not a Monday")
    if not days:
        raise DataError("no fold days requested")
    excluded = _excluded(excluded_months)
    _check_days(days, span_first, last_judged_sunday(days[-1]))
    manifest = data.read_fold_manifest(manifest_path)
    if manifest.sha256 != manifest_sha256.strip().lower():
        raise DataError("the fold manifest's sha256 differs from the pinned --manifest-sha256")
    markets, markets_sha = data.read_markets(markets_path)
    types = data.market_types(markets)
    symbols = data.market_symbols(markets)
    perp_ids = np.array(sorted(i for i, kind in types.items() if kind == data.PERP), dtype=np.int64)
    first_day, last_day = days[0], days[-1]
    judged_end = last_judged_sunday(last_day)
    weeks: dict[tuple[int, dt.date], dict[str, Any]] = {}
    current: dt.date | None = None
    bucket: dict[int, list[np.ndarray]] = {}

    def flush() -> None:
        if current is None:
            return
        for market, parts in bucket.items():
            y = np.concatenate(parts)
            measured = len(y) >= SPREAD_MIN_MINUTES
            weeks[(market, current)] = {
                "market_id": market,
                "symbol": symbols.get(market, ""),
                "week_start": current.isoformat(),
                "minutes": int(len(y)),
                "S_kv": float(np.median(y)) if measured else None,
            }

    for day in days:
        table = data.read_fold_day(fold_root, manifest, day)
        monday = week_start(day)
        if monday != current:
            flush()
            current, bucket = monday, {}
        for market, y in _minute_spreads(table, perp_ids, day).items():
            bucket.setdefault(market, []).append(y)
    flush()

    def judged(monday: dt.date) -> bool:
        return (
            monday >= span_first
            and monday + dt.timedelta(days=6) <= judged_end
            and not week_has_excluded_month(monday, excluded)
        )

    reference = [
        w["S_kv"]
        for (_market, monday), w in weeks.items()
        if w["S_kv"] is not None and w["symbol"] in REFERENCE_SYMBOLS and judged(monday)
    ]
    if not reference:
        raise DataError("no measured spread for BTC, ETH or SOL in a judged week, S_ref is undefined")
    s_ref = float(np.median(reference))
    if not math.isfinite(s_ref) or s_ref <= 0:
        raise DataError("S_ref is not finite or at or below zero, the study is not registered")
    share = SIZE_LINE_BPS / s_ref
    floor, cap = FLOOR_FACTOR * s_ref, CAP_FACTOR * s_ref
    rows: list[dict[str, Any]] = []
    at_floor = at_cap = at_floor_all = at_cap_all = 0
    for key in sorted(weeks, key=lambda k: (k[0], k[1])):
        w = dict(weeks[key])
        is_judged = judged(key[1])
        w["judged_week"] = is_judged
        if w["S_kv"] is None:
            w["S_star_kv"] = None
        else:
            w["S_star_kv"] = float(min(max(w["S_kv"], floor), cap))
            low, high = w["S_kv"] <= floor, w["S_kv"] >= cap
            at_floor_all += int(low)
            at_cap_all += int(high)
            if is_judged:
                at_floor += int(low)
                at_cap += int(high)
        rows.append(w)
    return {
        "record": "horizon-zf1 spread record",
        "arguments": {
            "span_first": span_first.isoformat(),
            "first_day": first_day.isoformat(),
            "last_day": last_day.isoformat(),
            "last_judged_sunday": judged_end.isoformat(),
            "excluded_months": list(excluded),
            "manifest_sha256": manifest_sha256.strip().lower(),
            "manifest_file": Path(manifest_path).name,
            "markets_file": Path(markets_path).name,
            "spread_min_minutes": SPREAD_MIN_MINUTES,
            "max_ts_gap_ms": MAX_TS_GAP_MS,
            "size_line_bps": SIZE_LINE_BPS,
            "floor_factor": FLOOR_FACTOR,
            "cap_factor": CAP_FACTOR,
            "reference_symbols": list(REFERENCE_SYMBOLS),
            "fold_columns": list(data.FOLD_COLUMNS),
        },
        "fold_manifest_sha256": manifest.sha256,
        "markets_sha256": markets_sha,
        "S_ref": s_ref,
        "SHARE": share,
        "S_ref_market_weeks": len(reference),
        "market_weeks_at_floor_judged": at_floor,
        "market_weeks_at_cap_judged": at_cap,
        "market_weeks_at_floor_all": at_floor_all,
        "market_weeks_at_cap_all": at_cap_all,
        "market_weeks": rows,
    }
'''


# ---------------------------------------------------------------- 10: the synthetic minute rule


def prints_of(rows: list[tuple[int, int, int, int, float]]) -> tuple[dryrun.FilePrints, np.ndarray]:
    """`(market, id, block_ms, side, price)` rows, in the order given, as the prints and the prices of one file."""
    prints = dryrun.FilePrints(
        market=np.array([r[0] for r in rows], dtype=np.int64),
        id=np.array([r[1] for r in rows], dtype=np.int64),
        block_ms=np.array([r[2] for r in rows], dtype=np.int64),
        side=np.array([r[3] for r in rows], dtype=np.int8),
    )
    return prints, np.array([r[4] for r in rows], dtype=np.float64)


def test_the_synthetic_minute_is_the_last_buy_and_the_last_sell_within_2000_ms() -> None:
    rows = [
        # market 1, minute 0: the last buy is id 2 (5,000 ms), the last sell ties on 4,000 ms and the larger id 4 wins
        (1, 4, 4_000, -1, 99.0),
        (1, 2, 5_000, 1, 102.0),
        (1, 1, 1_000, 1, 101.0),
        (1, 3, 4_000, -1, 100.0),
        # minute 1: the gap is exactly 2,000 ms, so the minute counts
        (1, 6, 62_500, -1, 108.0),
        (1, 5, 60_500, 1, 110.0),
        # minute 2: the gap is 2,001 ms, so it does not
        (1, 7, 120_000, 1, 100.0),
        (1, 8, 122_001, -1, 100.0),
        # minutes 3 and 4: one side only
        (1, 9, 180_000, 1, 100.0),
        (1, 10, 181_000, 1, 100.0),
        (1, 11, 240_000, -1, 100.0),
        # market 2, minute 0: a negative spread is still a value
        (2, 21, 2_000, 1, 50.0),
        (2, 22, 1_000, -1, 51.0),
    ]
    prints, values = prints_of(rows)
    market, minute, y = dryrun.fold_minutes(prints, values)
    assert market.tolist() == [1, 1, 2]
    assert minute.tolist() == [0, 1, 0]
    expected = [
        10_000.0 * (102.0 - 99.0) / ((102.0 + 99.0) / 2.0),
        10_000.0 * (110.0 - 108.0) / ((110.0 + 108.0) / 2.0),
        10_000.0 * (50.0 - 51.0) / ((50.0 + 51.0) / 2.0),
    ]
    assert y.tolist() == expected
    assert lock.MAX_TS_GAP_MS == 2_000


def test_a_file_with_no_print_of_one_side_has_no_minute() -> None:
    prints, values = prints_of([(1, 1, 1_000, 1, 100.0), (1, 2, 2_000, 1, 101.0)])
    market, minute, y = dryrun.fold_minutes(prints, values)
    assert (market.tolist(), minute.tolist(), y.tolist()) == ([], [], [])
    empty, none = prints_of([])
    assert [a.tolist() for a in dryrun.fold_minutes(empty, none)] == [[], [], []]


def test_a_market_and_minute_in_two_files_of_one_week_raise_and_two_weeks_do_not() -> None:
    prints, values = prints_of([(1, 1, 1_000, 1, 101.0), (1, 2, 1_500, -1, 100.0)])
    sink = dryrun.SpreadSink({1: "BTC"})
    sink(dt.date(2025, 1, 20), prints, values)
    with pytest.raises(DataError, match="occur in two day files of one week"):
        sink(dt.date(2025, 1, 21), prints, values)
    other_week = dryrun.SpreadSink({1: "BTC"})
    other_week(dt.date(2025, 1, 20), prints, values)
    other_week(dt.date(2025, 1, 27), prints, values)  # the next ISO week keeps its own minutes


def minute_rows(count: int) -> tuple[dryrun.FilePrints, np.ndarray]:
    """`count` qualifying minutes of market 1: a buy at +1,000 ms at 101 and a sell at +1,500 ms at 100."""
    rows = []
    for m in range(count):
        rows.append((1, 2 * m + 1, 60_000 * m + 1_000, 1, 101.0))
        rows.append((1, 2 * m + 2, 60_000 * m + 1_500, -1, 100.0))
    return prints_of(rows)


def test_the_synthetic_record_measures_500_minutes_and_not_499() -> None:
    days = [dt.date(2025, 1, 20) + dt.timedelta(days=i) for i in range(7)]
    y_const = 10_000.0 * (101.0 - 100.0) / ((101.0 + 100.0) / 2.0)
    sink = dryrun.SpreadSink({1: "BTC"})
    sink(days[0], *minute_rows(500))
    record = dryrun.synthetic_spread_record(sink, span_first=days[0], days=days, excluded=())
    (row,) = record["market_weeks"]
    assert row["minutes"] == 500 and row["S_kv"] == y_const and row["judged_week"] is True
    assert record["S_ref"] == y_const and record["SHARE"] == spread.SIZE_LINE_BPS / y_const
    assert row["S_star_kv"] == y_const
    short = dryrun.SpreadSink({1: "BTC"})
    short(days[0], *minute_rows(499))
    with pytest.raises(DataError, match="S_ref is undefined"):
        dryrun.synthetic_spread_record(short, span_first=days[0], days=days, excluded=())


# ---------------------------------------------------------------- 11: the pinned old function


def old_build_spread_record() -> Any:
    namespace = dict(vars(spread))
    exec(compile(_OLD_BUILD_SPREAD_RECORD, "<build_spread_record at 09baf1d6>", "exec"), namespace)
    return namespace["build_spread_record"]


def test_the_pinned_text_is_the_function_of_09baf1d6() -> None:
    raw = _OLD_BUILD_SPREAD_RECORD.encode("utf-8")
    assert len(raw) == OLD_BYTES
    assert hashlib.sha256(raw).hexdigest() == OLD_SHA256
    assert old_build_spread_record() is not spread.build_spread_record


def fold_cases(tmp_path: Path) -> list[tuple[Path, Path, Path, dict[str, Any]]]:
    """The three folds: three weeks with February excluded, the standard week (a market at the floor and one at the cap
    and a market below 500 minutes), and a week whose second market has 499 minutes."""
    cases = []
    one = tmp_path / "one"
    days, manifest, sha, markets = three_weeks(one)
    cases.append(
        (
            one,
            manifest,
            markets,
            {"manifest_sha256": sha, "span_first": W_A, "days": days, "excluded_months": ("2025-02",)},
        )
    )
    two = tmp_path / "two"
    days, manifest, sha, markets = standard_week(two)
    cases.append(
        (two, manifest, markets, {"manifest_sha256": sha, "span_first": W2_MON, "days": days, "excluded_months": ()})
    )
    three = tmp_path / "three"
    days, manifest, sha, markets = week_of(three, {1: blocks((1440, 100, 0)), 2: blocks((499, 100, 0))})
    cases.append(
        (three, manifest, markets, {"manifest_sha256": sha, "span_first": W2_MON, "days": days, "excluded_months": ()})
    )
    return cases


def test_the_refactored_function_writes_the_bytes_of_the_old_one_on_three_folds(tmp_path: Path) -> None:
    old = old_build_spread_record()
    for root, manifest, markets, kwargs in fold_cases(tmp_path):
        new_record = spread.build_spread_record(root, manifest, markets, **kwargs)
        old_record = old(root, manifest, markets, **kwargs)
        assert list(new_record) == list(old_record)
        assert json.dumps(new_record, sort_keys=False) == json.dumps(old_record, sort_keys=False)
        assert json.dumps(new_record, sort_keys=True) == json.dumps(old_record, sort_keys=True)
    # the three folds do hold what they are chosen for
    cases = fold_cases(tmp_path / "again")
    feb = spread.build_spread_record(cases[0][0], cases[0][1], cases[0][2], **cases[0][3])
    assert [w["judged_week"] for w in feb["market_weeks"]] == [True, False, False]
    standard = spread.build_spread_record(cases[1][0], cases[1][1], cases[1][2], **cases[1][3])
    assert standard["market_weeks_at_floor_judged"] == 1 and standard["market_weeks_at_cap_judged"] == 1
    assert standard["market_weeks_at_cap_all"] == 2
    short = spread.build_spread_record(cases[2][0], cases[2][1], cases[2][2], **cases[2][3])
    assert by_week(short)[(2, "2025-01-20")]["minutes"] == 499 and by_week(short)[(2, "2025-01-20")]["S_kv"] is None
