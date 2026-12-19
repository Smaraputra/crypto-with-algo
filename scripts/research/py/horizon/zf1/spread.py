"""The command `spread` of horizon-zf1 (lock draft 4, rule 4 items 2 to 6, check C11).

This module reads prices only from the per-minute fold, whose columns are the six of `data.FOLD_COLUMNS` (no account
id, no fee column), so nothing it computes can be a difference between fee classes. The trade archive's prices are read
by `prices.py` alone.

For every perp market and ISO week (Monday 00:00 UTC to the next Monday) of the fold days: over the minutes whose fold
row has both `last_buy_px` and `last_sell_px` and `|last_buy_ts - last_sell_ts| <= 2,000` ms,
`y = 10,000 x (last_buy_px - last_sell_px) / ((last_buy_px + last_sell_px) / 2)`. With at least SPREAD_MIN_MINUTES such
minutes `S_kv` is the median of `y`, otherwise the market-week has no measured spread. `S_ref` is the median of `S_kv`
over the market-weeks of the perp markets with symbol exactly BTC, ETH or SOL in the judged weeks (from `span_first`
to the last week that ends on or before the last judged Sunday, 2026-06-28 for the full span). `SHARE = 0.10 / S_ref`
and `S*_kv = min(max(S_kv, 0.5 S_ref), 10 S_ref)`.

A week with a day in one of the months given as the argument `excluded_months` (rule 2 item 2, the months of checks C4
and C7, `NONE` being the empty tuple) is not a judged week, so `S_ref`, the floor and cap counts and `judged_week` use
the other weeks only. The months are a required keyword argument of `build_spread_record` and `run_spread` with no
default, and this module holds no module constant of them: the caller passes `()` or the months, and `None` (an unfilled
`lock.EXCLUDED_MONTHS`) is refused with a DataError. The 500-minute threshold counts DISTINCT minutes of a market-week:
a fold row repeating a (market, minute) pair counts once, and two rows of one pair with different spreads stop the
command.

STOPS (no record is written): the fold manifest hash differs from the pinned one, a fold day file differs from its
manifest line, a fold day of the range is missing, a price at or below zero in a fold row, a minute outside its file's
UTC day, `span_first` is not a Monday or is outside the archive's dates, the days are not a run of distinct consecutive
dates that starts on or before `span_first` and has all seven days of every judged week, or `S_ref` is missing, not
finite or at or below zero.

MEMORY: one ISO week of minutes of the perp markets is held at a time (at most 10,080 minutes per market).
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from horizon.zf1 import data
from horizon.zf1.data import DataError, DayListError

SPREAD_MIN_MINUTES = 500
MAX_TS_GAP_MS = 2_000
SIZE_LINE_BPS = 0.10
FLOOR_FACTOR = 0.5
CAP_FACTOR = 10.0
REFERENCE_SYMBOLS = ("BTC", "ETH", "SOL")
_MONTH_TEXT = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def week_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def last_judged_sunday(last_day: dt.date) -> dt.date:
    """The last Sunday on or before `last_day`: the end of the last full ISO week of the range."""
    return last_day - dt.timedelta(days=(last_day.weekday() + 1) % 7)


def _minute_spreads(table: Any, perp_ids: np.ndarray, day: dt.date) -> dict[int, np.ndarray]:
    """y in basis points per perp market for the qualifying DISTINCT minutes of one fold day."""
    label = f"fold day {day.isoformat()}"
    mid_col = table.column("market_id")
    minute_col = table.column("minute")
    if mid_col.null_count or minute_col.null_count:
        raise DataError(f"{label}: a fold row has a null market id or minute, the command stops")
    mid = np.asarray(mid_col.to_numpy(zero_copy_only=False), dtype=np.int64)
    minute = np.asarray(minute_col.to_numpy(zero_copy_only=False), dtype=np.int64)
    start, end = data.day_bounds_ms(day)
    if len(minute) and (int(minute.min()) < start or int(minute.max()) >= end):
        raise DataError(f"{label}: a fold row holds a minute outside its file's UTC day, the command stops")
    buy_px = table.column("last_buy_px")
    sell_px = table.column("last_sell_px")
    buy_ts = table.column("last_buy_ts")
    sell_ts = table.column("last_sell_ts")
    present = ~np.asarray(buy_px.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    present &= ~np.asarray(sell_px.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    present &= ~np.asarray(buy_ts.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    present &= ~np.asarray(sell_ts.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    bp = np.asarray(buy_px.fill_null(0).to_numpy(zero_copy_only=False), dtype=np.float64)
    sp = np.asarray(sell_px.fill_null(0).to_numpy(zero_copy_only=False), dtype=np.float64)
    bt = np.asarray(buy_ts.fill_null(0).to_numpy(zero_copy_only=False), dtype=np.int64)
    st = np.asarray(sell_ts.fill_null(0).to_numpy(zero_copy_only=False), dtype=np.int64)
    if (present & ((bp <= 0) | (sp <= 0))).any():
        raise DataError(f"{label}: a fold row holds a price at or below zero, the command stops")
    ok = present & (np.abs(bt - st) <= MAX_TS_GAP_MS) & np.isin(mid, perp_ids)
    y = np.zeros(len(mid), dtype=np.float64)
    y[ok] = 10_000.0 * (bp[ok] - sp[ok]) / ((bp[ok] + sp[ok]) / 2.0)
    index = np.flatnonzero(ok)
    order = index[np.lexsort((minute[index], mid[index]))]
    same = (mid[order][1:] == mid[order][:-1]) & (minute[order][1:] == minute[order][:-1])
    if same.any():
        if (y[order][1:][same] != y[order][:-1][same]).any():
            raise DataError(f"{label}: two fold rows of one market and minute disagree, the command stops")
        order = order[np.concatenate([[True], ~same])]
    out: dict[int, np.ndarray] = {}
    for market in np.unique(mid[order]).tolist():
        out[int(market)] = y[order][mid[order] == market]
    return out


def _check_days(days: Sequence[dt.date], span_first: dt.date, judged_end: dt.date) -> None:
    """The days must be distinct and consecutive, start on or before `span_first`, and hold all seven days of every
    judged week. The unjudged weeks at either end may be partial. No date is written into an error."""
    for day in days:
        data.check_date(day)
    if len(set(days)) != len(days):
        raise DayListError("a fold day is given more than once")
    for earlier, later in zip(days, days[1:], strict=False):
        if later != earlier + dt.timedelta(days=1):
            raise DayListError("the fold days are not consecutive dates in order, a day lies outside its week")
    if days[0] > span_first:
        raise DayListError("the fold days start after --span-first, its first judged week is not whole")
    have = set(days)
    monday = span_first
    while monday + dt.timedelta(days=6) <= judged_end:
        if any(monday + dt.timedelta(days=k) not in have for k in range(7)):
            raise DayListError("a judged week does not have all seven days")
        monday += dt.timedelta(days=7)


def _excluded(months: Sequence[str] | None) -> tuple[str, ...]:
    if months is None:
        raise DataError("EXCLUDED_MONTHS is not filled (None), the command stops")
    out = tuple(months)
    if any(not isinstance(m, str) or not _MONTH_TEXT.match(m) for m in out):
        raise DataError("EXCLUDED_MONTHS holds a value that is not a YYYY-MM month")
    return out


def week_has_excluded_month(monday: dt.date, excluded: Sequence[str]) -> bool:
    """True when any of the seven days of the week lies in a month of `excluded`."""
    return any(
        f"{(monday + dt.timedelta(days=k)).year:04d}-{(monday + dt.timedelta(days=k)).month:02d}" in excluded
        for k in range(7)
    )


def week_rows(
    monday: dt.date, bucket: Mapping[int, Sequence[np.ndarray]], symbols: Mapping[int, str]
) -> dict[tuple[int, dt.date], dict[str, Any]]:
    """The rows of one ISO week: per market of `bucket` (its arrays of `y`, one per day, in the bucket's order) the row
    `{market_id, symbol, week_start, minutes, S_kv}`, keyed `(market id, Monday)`. `S_kv` is the median of `y` with at
    least SPREAD_MIN_MINUTES minutes, else None. No `y` array is kept. This is the body of the per-week step of
    `build_spread_record`, and Part C's synthetic spread record calls it too."""
    rows: dict[tuple[int, dt.date], dict[str, Any]] = {}
    for market, parts in bucket.items():
        y = np.concatenate(parts)
        measured = len(y) >= SPREAD_MIN_MINUTES
        rows[(market, monday)] = {
            "market_id": market,
            "symbol": symbols.get(market, ""),
            "week_start": monday.isoformat(),
            "minutes": int(len(y)),
            "S_kv": float(np.median(y)) if measured else None,
        }
    return rows


def finish_record(
    weeks: Mapping[tuple[int, dt.date], Mapping[str, Any]],
    *,
    span_first: dt.date,
    judged_end: dt.date,
    excluded: Sequence[str],
) -> dict[str, Any]:
    """The part of the spread record that follows the weeks: `S_ref`, `SHARE`, `S_ref_market_weeks`, the four floor and
    cap counts and the `market_weeks` rows (sorted by market and week, each with `judged_week` and `S_star_kv`). Raises
    DataError when `S_ref` is undefined, not finite or at or below zero. `excluded` is the checked tuple of months."""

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
        "S_ref": s_ref,
        "SHARE": share,
        "S_ref_market_weeks": len(reference),
        "market_weeks_at_floor_judged": at_floor,
        "market_weeks_at_cap_judged": at_cap,
        "market_weeks_at_floor_all": at_floor_all,
        "market_weeks_at_cap_all": at_cap_all,
        "market_weeks": rows,
    }


def build_spread_record(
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
    for day in days:
        table = data.read_fold_day(fold_root, manifest, day)
        monday = week_start(day)
        if monday != current:
            if current is not None:
                weeks.update(week_rows(current, bucket, symbols))
            current, bucket = monday, {}
        for market, y in _minute_spreads(table, perp_ids, day).items():
            bucket.setdefault(market, []).append(y)
    if current is not None:
        weeks.update(week_rows(current, bucket, symbols))
    tail = finish_record(weeks, span_first=span_first, judged_end=judged_end, excluded=excluded)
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
        **tail,
    }


def run_spread(
    fold_root: Path | str,
    manifest_path: Path | str,
    markets_path: Path | str,
    out: Path | str,
    *,
    manifest_sha256: str,
    span_first: dt.date,
    days: Sequence[dt.date],
    excluded_months: Sequence[str],
) -> tuple[Path, str]:
    """Build the record and write it atomically. Returns its path and sha256. Nothing is written on a stop.
    `excluded_months` is required, as for `build_spread_record`."""
    record = build_spread_record(
        fold_root,
        manifest_path,
        markets_path,
        manifest_sha256=manifest_sha256,
        span_first=span_first,
        days=days,
        excluded_months=excluded_months,
    )
    digest = data.write_json_atomic(out, record)
    return Path(out), digest
