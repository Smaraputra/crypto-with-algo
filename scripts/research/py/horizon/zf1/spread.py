"""The command `spread` of horizon-zf1 (lock draft 4, rule 4 items 2 to 6, check C11).

This is the one module of the package that reads prices, and it reads them only from the per-minute fold, whose columns
are the six of `data.FOLD_COLUMNS` (no account id, no fee column), so nothing it computes can be a difference between
fee classes.

For every perp market and ISO week (Monday 00:00 UTC to the next Monday) of the fold days: over the minutes whose fold
row has both `last_buy_px` and `last_sell_px` and `|last_buy_ts - last_sell_ts| <= 2,000` ms,
`y = 10,000 x (last_buy_px - last_sell_px) / ((last_buy_px + last_sell_px) / 2)`. With at least SPREAD_MIN_MINUTES such
minutes `S_kv` is the median of `y`, otherwise the market-week has no measured spread. `S_ref` is the median of `S_kv`
over the market-weeks of the perp markets with symbol exactly BTC, ETH or SOL in the judged weeks (from `span_first`
to the last week that ends on or before the last judged Sunday, 2026-06-28 for the full span). `SHARE = 0.10 / S_ref`
and `S*_kv = min(max(S_kv, 0.5 S_ref), 10 S_ref)`.

STOPS (no record is written): the fold manifest hash differs from the pinned one, a fold day file differs from its
manifest line, a fold day of the range is missing, a price at or below zero in a fold row, `span_first` is not a Monday,
or `S_ref` is missing, not finite or at or below zero.

MEMORY: one ISO week of minutes of the perp markets is held at a time (at most 10,080 minutes per market).
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from horizon.zf1 import data
from horizon.zf1.data import DataError

SPREAD_MIN_MINUTES = 500
MAX_TS_GAP_MS = 2_000
SIZE_LINE_BPS = 0.10
FLOOR_FACTOR = 0.5
CAP_FACTOR = 10.0
REFERENCE_SYMBOLS = ("BTC", "ETH", "SOL")


def week_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def last_judged_sunday(last_day: dt.date) -> dt.date:
    """The last Sunday on or before `last_day`: the end of the last full ISO week of the range."""
    return last_day - dt.timedelta(days=(last_day.weekday() + 1) % 7)


def _minute_spreads(table: Any, perp_ids: np.ndarray, label: str) -> dict[int, np.ndarray]:
    """y in basis points per perp market for the qualifying minutes of one fold day."""
    mid = table.column("market_id").to_numpy(zero_copy_only=False)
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
    out: dict[int, np.ndarray] = {}
    for market in np.unique(mid[ok]).tolist():
        out[int(market)] = y[ok & (mid == market)]
    return out


def build_spread_record(
    fold_root: Path | str,
    manifest_path: Path | str,
    markets_path: Path | str,
    *,
    manifest_sha256: str,
    span_first: dt.date,
    days: Sequence[dt.date],
) -> dict[str, Any]:
    """Compute the spread record. Raises DataError on every stop listed in the module docstring."""
    if span_first.weekday() != 0:
        raise DataError(f"--span-first {span_first.isoformat()} is not a Monday")
    if not days:
        raise DataError("no fold days requested")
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
        for market, y in _minute_spreads(table, perp_ids, f"fold day {day.isoformat()}").items():
            bucket.setdefault(market, []).append(y)
    flush()

    def judged(monday: dt.date) -> bool:
        return monday >= span_first and monday + dt.timedelta(days=6) <= judged_end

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


def run_spread(
    fold_root: Path | str,
    manifest_path: Path | str,
    markets_path: Path | str,
    out: Path | str,
    *,
    manifest_sha256: str,
    span_first: dt.date,
    days: Sequence[dt.date],
) -> tuple[Path, str]:
    """Build the record and write it atomically. Returns its path and sha256. Nothing is written on a stop."""
    record = build_spread_record(
        fold_root, manifest_path, markets_path, manifest_sha256=manifest_sha256, span_first=span_first, days=days
    )
    digest = data.write_json_atomic(out, record)
    return Path(out), digest
