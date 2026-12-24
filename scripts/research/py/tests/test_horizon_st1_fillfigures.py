"""Tests for horizon.st1.fillfigures: validation, 495-cell aggregation, decision, bootstrap, and withholding."""

import hashlib
import json
import math
import platform
import struct
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from horizon.st1 import fillfigures
from horizon.st1.aggtrades import (
    CSV_COLUMNS,
    DESIGN_END_MS,
    DESIGN_FIRST_MS,
    reduce_zip,
)
from horizon.st1.fillfigures import (
    BOOT_SEED,
    Decision,
    InputError,
    Measurement,
    check_posting_times,
    decide,
    measure,
    month_interval,
)
from horizon.st1.fillorders import (
    CoinOrders,
    LongestInterval,
    RtDiffDistribution,
    StreamSummary,
    posting_times,
    score_coin,
)

HOUR_MS = 3_600_000
REST_WINDOWS_S = (10, 60, 300)
MARK_MINUTES = (1, 5, 15, 60)
PERIODS = ("2023H1", "2023H2", "2024H1", "2024H2")
INVALID_STATUSES = ("seller_print", "buyer_print", "crossed", "gap")
VALID_STATUSES = ("cut_off", "coverage_unknown", "filled", "unfilled")
ALL_STATUSES = INVALID_STATUSES + VALID_STATUSES

ORDERS_SCHEMA = pa.schema(
    [
        ("coin", pa.int8()),
        ("t", pa.int64()),
        ("side", pa.string()),
        ("window_s", pa.int16()),
        ("status", pa.string()),
        ("price", pa.float64()),
        ("touch_through", pa.bool_()),
        ("touch_at", pa.bool_()),
        ("fill_rt", pa.int64()),
        ("ref_1", pa.float64()),
        ("age_1", pa.int64()),
        ("gap_1", pa.bool_()),
        ("loss_1", pa.float64()),
        ("ref_5", pa.float64()),
        ("age_5", pa.int64()),
        ("gap_5", pa.bool_()),
        ("loss_5", pa.float64()),
        ("ref_15", pa.float64()),
        ("age_15", pa.int64()),
        ("gap_15", pa.bool_()),
        ("loss_15", pa.float64()),
        ("ref_60", pa.float64()),
        ("age_60", pa.int64()),
        ("gap_60", pa.bool_()),
        ("loss_60", pa.float64()),
    ]
)

MONTH_NAMES = tuple(f"{y:04d}-{m:02d}" for y in (2023, 2024) for m in range(1, 13))
MONTH_STARTS_MS = tuple(
    int(datetime(y, m, 1, tzinfo=UTC).timestamp() * 1000) for y in (2023, 2024) for m in range(1, 13)
) + (DESIGN_END_MS,)

SYMBOLS_10 = tuple(f"COIN{chr(ord('A') + i)}USDT" for i in range(10))


def _loss_formula(side: str, price: float, ref: float) -> float:
    return (price - ref) / price * 10000 if side == "buy" else (ref - price) / price * 10000


def _dummy_stream(rows: int = 100) -> StreamSummary:
    return StreamSummary(
        rows=rows,
        gap_rows=1,
        missing_ids=2,
        rows_rt_above_t=3,
        dt_distribution=RtDiffDistribution(
            count=max(0, rows - 1),
            p50=10,
            p90=50,
            p99=100,
            p99_9=200,
            p99_99=300,
            longest=(LongestInterval(dt_ms=500, end_rt=DESIGN_FIRST_MS + 10_000),),
        ),
    )


def _make_row(
    *,
    coin: int,
    t: int,
    side: str,
    window_s: int,
    status: str,
    price: float | None,
    touch_through: bool | None = None,
    touch_at: bool | None = None,
    fill_rt: int | None = None,
    marks: dict[int, tuple[float, int, bool, float]] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "coin": coin,
        "t": t,
        "side": side,
        "window_s": window_s,
        "status": status,
        "price": price,
        "touch_through": touch_through,
        "touch_at": touch_at,
        "fill_rt": fill_rt,
    }
    for m in MARK_MINUTES:
        if marks is not None and m in marks:
            ref_p, age, gap_b, loss = marks[m]
            row[f"ref_{m}"] = ref_p
            row[f"age_{m}"] = age
            row[f"gap_{m}"] = gap_b
            row[f"loss_{m}"] = loss
        else:
            row[f"ref_{m}"] = None
            row[f"age_{m}"] = None
            row[f"gap_{m}"] = None
            row[f"loss_{m}"] = None
    return row


def _rows_to_table(rows: list[dict[str, Any]]) -> pa.Table:
    cols = {field.name: [r[field.name] for r in rows] for field in ORDERS_SCHEMA}
    arrays = [pa.array(cols[field.name], type=field.type) for field in ORDERS_SCHEMA]
    return pa.Table.from_arrays(arrays, schema=ORDERS_SCHEMA)


def _make_filled_block(
    *,
    coin: int,
    t: int,
    buy_price: float = 100.0,
    sell_price: float = 102.0,
    buy_ref_60: float = 99.98,
    sell_ref_60: float = 102.0204,
    fill_windows: tuple[tuple[str, int], ...] = (("buy", 60),),
    age_60: int = 1_000,
    gap_60: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for side in ("buy", "sell"):
        price = buy_price if side == "buy" else sell_price
        ref_60 = buy_ref_60 if side == "buy" else sell_ref_60
        for w in REST_WINDOWS_S:
            if (side, w) in fill_windows:
                marks = {
                    1: (ref_60, min(60_000, age_60), gap_60, _loss_formula(side, price, ref_60)),
                    5: (ref_60, min(300_000, age_60), gap_60, _loss_formula(side, price, ref_60)),
                    15: (ref_60, min(900_000, age_60), gap_60, _loss_formula(side, price, ref_60)),
                    60: (ref_60, age_60, gap_60, _loss_formula(side, price, ref_60)),
                }
                rows.append(
                    _make_row(
                        coin=coin,
                        t=t,
                        side=side,
                        window_s=w,
                        status="filled",
                        price=price,
                        touch_through=True,
                        touch_at=False,
                        fill_rt=t + 1_000,
                        marks=marks,
                    )
                )
            else:
                rows.append(
                    _make_row(
                        coin=coin,
                        t=t,
                        side=side,
                        window_s=w,
                        status="unfilled",
                        price=price,
                        touch_through=False,
                        touch_at=False,
                    )
                )
    return rows


def _make_24_month_coins(
    *,
    buy_price: float = 100.0,
    sell_price: float = 102.0,
    buy_ref_60: float = 99.98,
    sell_ref_60: float = 102.0204,
    extra_per_month: int = 0,
) -> list[tuple[str, CoinOrders]]:
    """Build 10 coins with 1+ filled 60s order in every one of the 24 months."""
    coins: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows: list[dict[str, Any]] = []
        for m in range(24):
            base_t = MONTH_STARTS_MS[m] + 10_000
            for k in range(1 + extra_per_month):
                rows.extend(
                    _make_filled_block(
                        coin=c_idx,
                        t=base_t + k * 500_000,
                        buy_price=buy_price,
                        sell_price=sell_price,
                        buy_ref_60=buy_ref_60,
                        sell_ref_60=sell_ref_60,
                    )
                )
        coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream(100 + c_idx))))
    return coins


def _utc_month_index(t_ms: int) -> int:
    for m in range(24):
        if MONTH_STARTS_MS[m] <= t_ms < MONTH_STARTS_MS[m + 1]:
            return m
    raise AssertionError(f"Timestamp outside 2023-2024: {t_ms}")


def _ref_round_half_even_from_fraction(val: Fraction, digits: int) -> str:
    sign = "-" if val < 0 else ""
    aval = abs(val)
    scale = 10**digits
    q, r = divmod(aval.numerator * scale, aval.denominator)
    twice_r = 2 * r
    if twice_r > aval.denominator or (twice_r == aval.denominator and q % 2 == 1):
        q += 1
    if q == 0:
        sign = ""
    int_part, frac_part = divmod(q, scale)
    return f"{sign}{int_part}.{frac_part:0{digits}d}"


def _ref_decide(
    prices_by_coin: list[list[float]],
    refs_by_coin: list[list[float]],
    is_buy_by_coin: list[list[bool]],
) -> tuple[dict[str, Any], Fraction]:
    """Slow reference decision written from brief 04 alone without importing fillfigures."""
    price_min_failed = False
    loss_size_failed = False
    float_err_failed = False
    losses_by_coin: list[list[float]] = []

    for c_idx in range(10):
        c_losses: list[float] = []
        for p, r, is_buy in zip(prices_by_coin[c_idx], refs_by_coin[c_idx], is_buy_by_coin[c_idx], strict=True):
            if p < 1e-8 or r < 1e-8:
                price_min_failed = True
            try:
                loss = (p - r) / p * 10000 if is_buy else (r - p) / p * 10000
            except (ArithmeticError, ValueError):
                float_err_failed = True
                loss = math.nan
            else:
                if not math.isfinite(loss) or abs(loss) >= 10_000.0:
                    loss_size_failed = True
            c_losses.append(loss)
        losses_by_coin.append(c_losses)

    binary64_val: float | None = None
    if not price_min_failed and not loss_size_failed and not float_err_failed:
        try:
            coin_means = [math.fsum(cl) / len(cl) for cl in losses_by_coin]
            cand = math.fsum(coin_means) / 10
            if not math.isfinite(cand):
                float_err_failed = True
            else:
                binary64_val = cand
        except (ArithmeticError, ValueError):
            float_err_failed = True

    failed_checks: list[str] = []
    if price_min_failed:
        failed_checks.append("price_minimum")
    if loss_size_failed:
        failed_checks.append("loss_size")
    if float_err_failed:
        failed_checks.append("float_error")

    binary64_note = "There is no binary64 figure because a check failed." if failed_checks else None
    if binary64_val is not None and abs(Fraction(binary64_val) - 2) > Fraction(1, 1_000_000):
        return (
            {
                "line_met": binary64_val <= 2.0,
                "decided_by": "binary64",
                "binary64": binary64_val,
                "binary64_note": None,
                "exact": None,
                "failed_checks": failed_checks,
            },
            Fraction(binary64_val),
        )

    coin_exact_means: list[Fraction] = []
    for c_idx in range(10):
        terms: list[Fraction] = []
        for p, r, is_buy in zip(prices_by_coin[c_idx], refs_by_coin[c_idx], is_buy_by_coin[c_idx], strict=True):
            fp = Fraction(Decimal(repr(p)))
            fr = Fraction(Decimal(repr(r)))
            terms.append((fp - fr) / fp * 10000 if is_buy else (fr - fp) / fp * 10000)
        coin_exact_means.append(_ref_tree_sum(terms) / len(terms))

    exact_fig = _ref_tree_sum(coin_exact_means) / 10
    return (
        {
            "line_met": exact_fig <= 2,
            "decided_by": "exact",
            "binary64": binary64_val,
            "binary64_note": binary64_note,
            "exact": {
                "fraction": f"{Decimal(exact_fig.numerator)}/{Decimal(exact_fig.denominator)}",
                "decimal": _ref_round_half_even_from_fraction(exact_fig, 15),
            },
            "failed_checks": failed_checks,
        },
        exact_fig,
    )


def _ref_month_interval(
    sums: list[list[float]],
    counts: list[list[int]],
    seed: int,
) -> tuple[tuple[float, float] | None, str | None]:
    for c in range(10):
        for m in range(24):
            if not math.isfinite(sums[c][m]):
                return (None, "a sum is not finite")
    draws = np.random.default_rng([seed]).integers(0, 24, size=(10000, 24)).tolist()
    values: list[float] = []
    for draw in draws:
        coin_means: list[float] = []
        for c in range(10):
            cnt = 0
            for m in draw:
                cnt += counts[c][m]
            if cnt == 0:
                return (None, "a coin has no fill in a draw")
            try:
                c_sum = math.fsum(sums[c][m] for m in draw)
            except (OverflowError, ValueError):
                return (None, "a sum is not finite")
            c_mean = c_sum / cnt
            if not math.isfinite(c_mean):
                return (None, "a sum is not finite")
            coin_means.append(c_mean)
        try:
            d_mean = math.fsum(coin_means) / 10
        except (OverflowError, ValueError):
            return (None, "a sum is not finite")
        if not math.isfinite(d_mean):
            return (None, "a sum is not finite")
        values.append(d_mean)
    lo, hi = np.percentile(values, [2.5, 97.5])
    lo_f, hi_f = float(lo), float(hi)
    if not (math.isfinite(lo_f) and math.isfinite(hi_f)):
        return (None, "a sum is not finite")
    return ((lo_f, hi_f), None)


def _ref_measure(
    coins: list[tuple[str, CoinOrders]],
    *,
    boot_seed: int,
    min_fills: int = 20_000,
) -> dict[str, Any]:
    """Slow literal reference from the brief alone using plain Python lists and loops."""
    symbols = [sym for sym, _ in coins]
    all_rows_by_coin = [co.orders.to_pylist() for _, co in coins]

    fills_a_month: dict[str, dict[str, dict[str, int]]] = {}
    for w in REST_WINDOWS_S:
        fills_a_month[str(w)] = {}
        for c_idx, sym in enumerate(symbols):
            counts_m = [0] * 24
            for row in all_rows_by_coin[c_idx]:
                if row["window_s"] == w and row["status"] == "filled":
                    counts_m[_utc_month_index(row["t"])] += 1
            fills_a_month[str(w)][sym] = {MONTH_NAMES[m]: counts_m[m] for m in range(24)}

    # Cells: window (10,60,300), coin (A..Z, all), side (buy, sell, both), period (2023H1..2024H2, all)
    cells: list[dict[str, Any]] = []
    for w in REST_WINDOWS_S:
        for coin_label in [*symbols, "all"]:
            for side_label in ("buy", "sell", "both"):
                for period_label in [*PERIODS, "all"]:
                    if coin_label == "all":
                        coin_indices = list(range(10))
                    else:
                        coin_indices = [symbols.index(coin_label)]

                    matching_rows_by_coin: dict[int, list[dict[str, Any]]] = {ci: [] for ci in coin_indices}
                    matching_rows: list[dict[str, Any]] = []
                    for ci in coin_indices:
                        for row in all_rows_by_coin[ci]:
                            if row["window_s"] != w:
                                continue
                            if side_label != "both" and row["side"] != side_label:
                                continue
                            m_idx = _utc_month_index(row["t"])
                            p_str = PERIODS[m_idx // 6]
                            if period_label != "all" and p_str != period_label:
                                continue
                            matching_rows.append(row)
                            matching_rows_by_coin[ci].append(row)

                    counts = {s: 0 for s in ALL_STATUSES}
                    touch_through_fu = 0
                    touch_at_fu = 0
                    cut_off_tt = 0
                    cut_off_ta = 0
                    cov_unk_tt = 0
                    cov_unk_ta = 0
                    filled_rows: list[dict[str, Any]] = []

                    for row in matching_rows:
                        st = row["status"]
                        counts[st] += 1
                        if st in ("filled", "unfilled"):
                            if row["touch_through"]:
                                touch_through_fu += 1
                            if row["touch_at"]:
                                touch_at_fu += 1
                        elif st == "cut_off":
                            if row["touch_through"]:
                                cut_off_tt += 1
                            if row["touch_at"]:
                                cut_off_ta += 1
                        elif st == "coverage_unknown":
                            if row["touch_through"]:
                                cov_unk_tt += 1
                            if row["touch_at"]:
                                cov_unk_ta += 1
                        if st == "filled":
                            filled_rows.append(row)

                    scheduled = len(matching_rows)
                    valid_cnt = counts["cut_off"] + counts["coverage_unknown"] + counts["filled"] + counts["unfilled"]
                    fu_cnt = counts["filled"] + counts["unfilled"]
                    fill_rate = counts["filled"] / fu_cnt if fu_cnt > 0 else None
                    fill_of_valid = counts["filled"] / valid_cnt if valid_cnt > 0 else None
                    tt_rate = touch_through_fu / fu_cnt if fu_cnt > 0 else None
                    ta_rate = touch_at_fu / fu_cnt if fu_cnt > 0 else None

                    marks_out: dict[str, dict[str, Any]] = {}
                    for m in MARK_MINUTES:
                        if not filled_rows:
                            mark_dict: dict[str, Any] = {
                                "pooled_mean": None,
                                "age_median": None,
                                "age_p99": None,
                                "stale": 0,
                                "gap": 0,
                                "clean_count": 0,
                                "clean_mean": None,
                            }
                            if coin_label == "all":
                                mark_dict["mean_of_coin_means"] = None
                                mark_dict["clean_mean_of_coin_means"] = None
                        else:
                            losses = [r[f"loss_{m}"] for r in filled_rows]
                            try:
                                p_mean: float | None = math.fsum(losses) / len(losses)
                                if not math.isfinite(p_mean):
                                    p_mean = None
                            except (OverflowError, ValueError):
                                p_mean = None

                            ages = [r[f"age_{m}"] for r in filled_rows]
                            age_med = float(np.percentile(ages, 50))
                            age_p99 = float(np.percentile(ages, 99))
                            stale_cnt = sum(1 for a in ages if a > 60_000)
                            gap_cnt = sum(1 for r in filled_rows if r[f"gap_{m}"])
                            clean_losses = [
                                r[f"loss_{m}"] for r in filled_rows if r[f"age_{m}"] <= 60_000 and not r[f"gap_{m}"]
                            ]
                            clean_cnt = len(clean_losses)
                            if clean_cnt == 0:
                                c_mean: float | None = None
                            else:
                                try:
                                    c_mean = math.fsum(clean_losses) / clean_cnt
                                    if not math.isfinite(c_mean):
                                        c_mean = None
                                except (OverflowError, ValueError):
                                    c_mean = None

                            mark_dict = {
                                "pooled_mean": p_mean,
                                "age_median": age_med,
                                "age_p99": age_p99,
                                "stale": stale_cnt,
                                "gap": gap_cnt,
                                "clean_count": clean_cnt,
                                "clean_mean": c_mean,
                            }
                            if coin_label == "all":
                                c_means: list[float] = []
                                ok = True
                                c_clean_means: list[float] = []
                                clean_ok = True
                                for ci in range(10):
                                    ci_rows = [r for r in matching_rows_by_coin[ci] if r["status"] == "filled"]
                                    ci_losses = [r[f"loss_{m}"] for r in ci_rows]
                                    if not ci_losses:
                                        ok = False
                                    elif ok:
                                        try:
                                            cm = math.fsum(ci_losses) / len(ci_losses)
                                        except (OverflowError, ValueError):
                                            ok = False
                                        else:
                                            if not math.isfinite(cm):
                                                ok = False
                                            else:
                                                c_means.append(cm)

                                    ci_clean_losses = [
                                        r[f"loss_{m}"] for r in ci_rows if r[f"age_{m}"] <= 60_000 and not r[f"gap_{m}"]
                                    ]
                                    if not ci_clean_losses:
                                        clean_ok = False
                                    elif clean_ok:
                                        try:
                                            c_cm = math.fsum(ci_clean_losses) / len(ci_clean_losses)
                                        except (OverflowError, ValueError):
                                            clean_ok = False
                                        else:
                                            if not math.isfinite(c_cm):
                                                clean_ok = False
                                            else:
                                                c_clean_means.append(c_cm)

                                if not ok:
                                    mark_dict["mean_of_coin_means"] = None
                                else:
                                    try:
                                        mom = math.fsum(c_means) / 10
                                        mark_dict["mean_of_coin_means"] = mom if math.isfinite(mom) else None
                                    except (OverflowError, ValueError):
                                        mark_dict["mean_of_coin_means"] = None

                                if not clean_ok:
                                    mark_dict["clean_mean_of_coin_means"] = None
                                else:
                                    try:
                                        clean_mom = math.fsum(c_clean_means) / 10
                                        mark_dict["clean_mean_of_coin_means"] = (
                                            clean_mom if math.isfinite(clean_mom) else None
                                        )
                                    except (OverflowError, ValueError):
                                        mark_dict["clean_mean_of_coin_means"] = None

                        marks_out[str(m)] = mark_dict

                    cells.append(
                        {
                            "window_s": w,
                            "coin": coin_label,
                            "side": side_label,
                            "period": period_label,
                            "scheduled": scheduled,
                            "seller_print": counts["seller_print"],
                            "buyer_print": counts["buyer_print"],
                            "crossed": counts["crossed"],
                            "gap": counts["gap"],
                            "valid": valid_cnt,
                            "cut_off": counts["cut_off"],
                            "coverage_unknown": counts["coverage_unknown"],
                            "filled": counts["filled"],
                            "unfilled": counts["unfilled"],
                            "fill_rate": fill_rate,
                            "fill_of_valid": fill_of_valid,
                            "touch_through": touch_through_fu,
                            "touch_at": touch_at_fu,
                            "touch_through_rate": tt_rate,
                            "touch_at_rate": ta_rate,
                            "cut_off_touch_through": cut_off_tt,
                            "cut_off_touch_at": cut_off_ta,
                            "coverage_unknown_touch_through": cov_unk_tt,
                            "coverage_unknown_touch_at": cov_unk_ta,
                            "marks": marks_out,
                        }
                    )

    # Validity check (60s window)
    coins_below: list[dict[str, Any]] = []
    empty_months: list[dict[str, Any]] = []
    for sym in symbols:
        m_counts = [fills_a_month["60"][sym][MONTH_NAMES[m]] for m in range(24)]
        total_60 = sum(m_counts)
        if total_60 < min_fills:
            coins_below.append({"coin": sym, "filled": total_60, "min_fills": min_fills})
        for m in range(24):
            if m_counts[m] == 0:
                empty_months.append({"coin": sym, "month": MONTH_NAMES[m], "month_index": m, "filled": 0})
    is_valid = not coins_below and not empty_months

    # Registered figure (window 60, mark 60, both sides, all 24 months)
    sums_2d = [[0.0] * 24 for _ in range(10)]
    counts_2d = [[0] * 24 for _ in range(10)]
    coin_means_out: list[dict[str, Any]] = []
    prices_by_coin: list[list[float]] = []
    refs_by_coin: list[list[float]] = []
    is_buy_by_coin: list[list[bool]] = []
    any_coin_no_fill = False

    for c_idx, sym in enumerate(symbols):
        c_prices: list[float] = []
        c_refs: list[float] = []
        c_buys: list[bool] = []
        c_losses: list[float] = []
        month_losses: list[list[float]] = [[] for _ in range(24)]
        for row in all_rows_by_coin[c_idx]:
            if row["window_s"] == 60 and row["status"] == "filled":
                m_idx = _utc_month_index(row["t"])
                c_prices.append(row["price"])
                c_refs.append(row["ref_60"])
                c_buys.append(row["side"] == "buy")
                c_losses.append(row["loss_60"])
                month_losses[m_idx].append(row["loss_60"])
                counts_2d[c_idx][m_idx] += 1
        for m in range(24):
            if month_losses[m]:
                try:
                    sums_2d[c_idx][m] = math.fsum(month_losses[m])
                except (OverflowError, ValueError):
                    sums_2d[c_idx][m] = math.nan
        prices_by_coin.append(c_prices)
        refs_by_coin.append(c_refs)
        is_buy_by_coin.append(c_buys)
        if not c_losses:
            any_coin_no_fill = True
            coin_means_out.append({"coin": sym, "filled": 0, "mean": None})
        else:
            try:
                cm: float | None = math.fsum(c_losses) / len(c_losses)
                if not math.isfinite(cm):
                    cm = None
            except (OverflowError, ValueError):
                cm = None
            coin_means_out.append({"coin": sym, "filled": len(c_losses), "mean": cm})

    interval, interval_null_reason = _ref_month_interval(sums_2d, counts_2d, boot_seed)
    holds_line = None if interval is None else (interval[0] <= 2.0 <= interval[1])

    if any_coin_no_fill:
        registered = {
            "line_met": None,
            "decided_by": None,
            "binary64": None,
            "binary64_note": None,
            "exact": None,
            "failed_checks": None,
            "figure_null_reason": "a coin has no fill",
            "interval": list(interval) if interval is not None else None,
            "interval_null_reason": interval_null_reason,
            "holds_line": holds_line,
            "coin_means": coin_means_out,
        }
        decision_sentence = "there is no figure."
    else:
        dec, fig_frac = _ref_decide(prices_by_coin, refs_by_coin, is_buy_by_coin)
        fig_6 = _ref_round_half_even_from_fraction(fig_frac, 6)
        dec_text = "decided by binary64." if dec["decided_by"] == "binary64" else "decided by exact arithmetic."
        prefix = "Line met: " if dec["line_met"] else "Line not met: "
        suffix = " The 95% month interval holds 2.0 bp." if holds_line else ""
        decision_sentence = f"{prefix}{fig_6} bp against 2.0 bp, {dec_text}{suffix}"
        registered = {
            "line_met": dec["line_met"],
            "decided_by": dec["decided_by"],
            "binary64": dec["binary64"],
            "binary64_note": dec["binary64_note"],
            "exact": dec["exact"],
            "failed_checks": dec["failed_checks"],
            "figure_null_reason": None,
            "interval": list(interval) if interval is not None else None,
            "interval_null_reason": interval_null_reason,
            "holds_line": holds_line,
            "coin_means": coin_means_out,
        }

    first_line = decision_sentence if is_valid else f"Not valid, withheld until the owner asks: {decision_sentence}"
    return {
        "first_line": first_line,
        "valid": is_valid,
        "validity_failures": {"coins_below_min_fills": coins_below, "empty_coin_months": empty_months},
        "registered": registered,
        "cells": cells,
        "fills_a_month": fills_a_month,
        "stream": {sym: asdict(co.stream) for sym, co in coins},
        "inputs": {
            "boot_seed": boot_seed,
            "min_fills": min_fills,
            "numpy_version": np.__version__,
            "python_version": platform.python_version(),
        },
    }


def _make_random_coins(seed: int, *, min_blocks_per_month: int = 1) -> list[tuple[str, CoinOrders]]:
    """Build 10 random coin tables covering all 8 statuses, stale/gap marks, and unequal fills."""
    rng = np.random.default_rng(seed)
    coins: list[tuple[str, CoinOrders]] = []

    for c_idx, sym in enumerate(SYMBOLS_10):
        rows: list[dict[str, Any]] = []
        # Very unequal numbers of blocks/fills across coins
        n_blocks_per_month = min_blocks_per_month + (c_idx % 4)
        for m in range(24):
            m_start = MONTH_STARTS_MS[m]
            m_end = MONTH_STARTS_MS[m + 1]
            # Pick strictly rising posting times inside month m
            offsets = sorted(
                int(x)
                for x in rng.choice((m_end - m_start - 4_000_000) // 1000, size=n_blocks_per_month + 2, replace=False)
            )
            for b_i, off_s in enumerate(offsets):
                t_post = m_start + 15_000 + off_s * 1000
                # Decide whether block is invalid or valid
                roll = int(rng.integers(0, 20))
                if b_i > 0 and roll < 4:
                    inv = INVALID_STATUSES[roll]
                    buy_p = None if inv == "seller_print" else float(round(100.0 + rng.random() * 10, 4))
                    if inv == "buyer_print":
                        sell_p = None
                    elif inv == "crossed":
                        assert buy_p is not None
                        sell_p = buy_p - 0.1
                    else:
                        sell_p = float(round(115.0 + rng.random() * 10, 4))
                    for side in ("buy", "sell"):
                        p = buy_p if side == "buy" else sell_p
                        for w in REST_WINDOWS_S:
                            rows.append(
                                _make_row(
                                    coin=c_idx,
                                    t=t_post,
                                    side=side,
                                    window_s=w,
                                    status=inv,
                                    price=p,
                                )
                            )
                else:
                    buy_p = float(round(50.0 + c_idx * 10 + rng.random(), 4))
                    sell_p = float(round(buy_p + 0.5 + rng.random(), 4))
                    for side in ("buy", "sell"):
                        p = buy_p if side == "buy" else sell_p
                        for w in REST_WINDOWS_S:
                            # Force plenty of fills, especially in 60s, plus other valid statuses
                            if b_i == 0:
                                st = "filled"
                            else:
                                st = VALID_STATUSES[int(rng.integers(0, 4))]
                            if st == "filled":
                                tt = True
                                ta = bool(rng.integers(0, 2))
                                fill_rt = t_post + int(rng.integers(1, w * 1000 + 1))
                                marks: dict[int, tuple[float, int, bool, float]] = {}
                                for mk in MARK_MINUTES:
                                    # Introduce unequal coin means via c_idx
                                    delta = (c_idx - 4) * 0.001 * p + (rng.random() - 0.5) * 0.002 * p
                                    ref_p = max(1.0, float(round(p + delta, 6)))
                                    age = int(rng.integers(0, mk * 60_000 + 1))
                                    if rng.random() < 0.25:
                                        age = min(
                                            mk * 60_000,
                                            60_001 + int(rng.integers(0, 10_000)),
                                        )
                                    gap_b = bool(rng.random() < 0.2)
                                    marks[mk] = (ref_p, age, gap_b, _loss_formula(side, p, ref_p))
                                rows.append(
                                    _make_row(
                                        coin=c_idx,
                                        t=t_post,
                                        side=side,
                                        window_s=w,
                                        status="filled",
                                        price=p,
                                        touch_through=tt,
                                        touch_at=ta,
                                        fill_rt=fill_rt,
                                        marks=marks,
                                    )
                                )
                            else:
                                tt = bool(rng.integers(0, 2))
                                ta = bool(rng.integers(0, 2)) if tt else False
                                rows.append(
                                    _make_row(
                                        coin=c_idx,
                                        t=t_post,
                                        side=side,
                                        window_s=w,
                                        status=st,
                                        price=p,
                                        touch_through=tt,
                                        touch_at=ta,
                                    )
                                )
        coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream(500 + c_idx * 17))))
    return coins


def _assert_cell_matches_ref(actual: dict[str, Any], expected: dict[str, Any]) -> None:
    keys_exact = (
        "window_s",
        "coin",
        "side",
        "period",
        "scheduled",
        "seller_print",
        "buyer_print",
        "crossed",
        "gap",
        "valid",
        "cut_off",
        "coverage_unknown",
        "filled",
        "unfilled",
        "touch_through",
        "touch_at",
        "cut_off_touch_through",
        "cut_off_touch_at",
        "coverage_unknown_touch_through",
        "coverage_unknown_touch_at",
    )
    for k in keys_exact:
        assert actual[k] == expected[k], f"Mismatch on {k} in cell {expected['window_s']}/{expected['coin']}"
    for k in ("fill_rate", "fill_of_valid", "touch_through_rate", "touch_at_rate"):
        assert actual[k] == expected[k]
    for m in ("1", "5", "15", "60"):
        am = actual["marks"][m]
        em = expected["marks"][m]
        assert set(am.keys()) == set(em.keys())
        for mk_key, em_val in em.items():
            if isinstance(em_val, float):
                assert am[mk_key] == pytest.approx(em_val, rel=0, abs=0), (
                    f"Mismatch {mk_key} in {expected['window_s']}/{expected['coin']} mark {m}"
                )
            else:
                assert am[mk_key] == em_val


def test_boot_seed_constant() -> None:
    assert BOOT_SEED == 20270402


@pytest.mark.parametrize("seed", [68000, 68011])
def test_random_tables_match_slow_reference_and_mean_differs_from_pooled(seed: int) -> None:
    coins = _make_random_coins(seed, min_blocks_per_month=3)
    # Ensure all 8 statuses appear in the random set.
    seen_statuses: set[str] = set()
    for _, co in coins:
        seen_statuses.update(co.orders.column("status").to_pylist())
    assert seen_statuses == set(ALL_STATUSES)

    meas = measure(coins, boot_seed=seed, min_fills=10)
    assert isinstance(meas, Measurement)
    assert meas.withheld is None
    res = meas.result
    assert res["valid"] is True

    ref = _ref_measure(coins, boot_seed=seed, min_fills=10)
    assert len(res["cells"]) == 495
    assert len(ref["cells"]) == 495
    for a_cell, e_cell in zip(res["cells"], ref["cells"], strict=True):
        _assert_cell_matches_ref(a_cell, e_cell)

    assert res["validity_failures"] == ref["validity_failures"]
    assert res["fills_a_month"] == ref["fills_a_month"]
    assert res["registered"] == ref["registered"]
    assert res["first_line"] == ref["first_line"]
    assert res["stream"] == ref["stream"]
    assert res["inputs"] == ref["inputs"]

    # Test 2: mean_of_coin_means differs from pooled_mean, and registered figure is mean_of_coin_means.
    # Also at least one all-coin cell has clean_mean_of_coin_means != clean_mean.
    all_60_both = [
        c
        for c in res["cells"]
        if c["window_s"] == 60 and c["coin"] == "all" and c["side"] == "both" and c["period"] == "all"
    ][0]
    m60 = all_60_both["marks"]["60"]
    assert m60["mean_of_coin_means"] != m60["pooled_mean"]
    assert any(
        c["marks"][mk]["clean_mean_of_coin_means"] is not None
        and c["marks"][mk]["clean_mean_of_coin_means"] != c["marks"][mk]["clean_mean"]
        for c in res["cells"]
        if c["coin"] == "all"
        for mk in ("1", "5", "15", "60")
    )
    reg_fig = res["registered"]["binary64"]
    assert reg_fig is not None
    assert reg_fig == m60["mean_of_coin_means"]


def test_decision_boundaries_and_checks() -> None:
    def _uniform_inputs(price: float, ref: float, *, is_buy: bool = True) -> tuple[list, list, list]:
        return ([[price] for _ in range(10)], [[ref] for _ in range(10)], [[is_buy] for _ in range(10)])

    # Exactly 2.0: distance from 2.0 is 0 (<= 1e-6), so exact decides and line is met.
    d_exact_2 = decide(*_uniform_inputs(10000.0, 9998.0))
    assert isinstance(d_exact_2, Decision)
    assert d_exact_2.decided_by == "exact"
    assert d_exact_2.binary64 == 2.0
    assert d_exact_2.line_met is True
    assert d_exact_2.exact == {"fraction": "2/1", "decimal": "2.000000000000000"}
    assert d_exact_2.failed_checks == []

    # Clearly outside on both sides.
    d_low = decide(*_uniform_inputs(100.0, 99.99))  # 1.0 bp
    assert d_low.decided_by == "binary64" and d_low.line_met is True
    d_high = decide(*_uniform_inputs(100.0, 99.97))  # 3.0 bp
    assert d_high.decided_by == "binary64" and d_high.line_met is False

    # Construct inputs whose binary64 mean equals the exact target binary64 float.
    def _from_exact_binary64_target(target: float) -> Decision:
        n_c9 = 4096
        r_guess = 9998.0 + n_c9 * 10 * (2.0 - target)
        # Walk a few ULPs around r_guess to hit `target` bit-for-bit.
        best_r = r_guess
        cur_r = r_guess
        for _ in range(40):
            cur_r = math.nextafter(cur_r, -math.inf)
        for _ in range(80):
            loss_special = (10000.0 - cur_r) / 10000.0 * 10000.0
            c9_mean = math.fsum([2.0] * (n_c9 - 1) + [loss_special]) / n_c9
            fig = math.fsum([2.0] * 9 + [c9_mean]) / 10
            if fig == target:
                best_r = cur_r
                break
            cur_r = math.nextafter(cur_r, math.inf)
        else:
            raise AssertionError(f"Could not hit exact binary64 target {target!r}")
        prices = [[10000.0] for _ in range(9)] + [[10000.0] * n_c9]
        refs = [[9998.0] for _ in range(9)] + [[9998.0] * (n_c9 - 1) + [best_r]]
        buys = [[True] for _ in range(9)] + [[True] * n_c9]
        dec = decide(prices, refs, buys)
        assert dec.binary64 == target
        return dec

    # 2.0 - 0.000001 in float has distance < 1e-6 from 2 -> exact decides.
    d_minus_1e6 = _from_exact_binary64_target(2.0 - 0.000001)
    assert d_minus_1e6.decided_by == "exact"
    assert d_minus_1e6.line_met is True

    # 2.0 + 0.000001 in float has distance > 1e-6 from 2 -> binary64 decides.
    d_plus_1e6 = _from_exact_binary64_target(2.0 + 0.000001)
    assert d_plus_1e6.decided_by == "binary64"
    assert d_plus_1e6.line_met is False

    # 2.0 +/- 0.0000005 -> exact decides.
    d_m_half = _from_exact_binary64_target(2.0 - 0.0000005)
    assert d_m_half.decided_by == "exact" and d_m_half.line_met is True
    d_p_half = _from_exact_binary64_target(2.0 + 0.0000005)
    assert d_p_half.decided_by == "exact" and d_p_half.line_met is False

    # Binary64 > 2.0 while exact == 2.0 (for price=0.1, ref=0.09998: float > 2.0, exact = 2).
    d_split_eq = decide(*_uniform_inputs(0.1, 0.09998))
    assert d_split_eq.binary64 is not None and d_split_eq.binary64 > 2.0
    assert d_split_eq.decided_by == "exact"
    assert d_split_eq.exact == {"fraction": "2/1", "decimal": "2.000000000000000"}
    assert d_split_eq.line_met is True

    # Binary64 < 2.0 while exact > 2.0: 9 coins at (100.0, 99.98) + 1 coin at (100.0, 99.97999999999998).
    prices_opp = [[100.0] for _ in range(10)]
    refs_opp = [[99.98] for _ in range(9)] + [[99.97999999999998]]
    buys_opp = [[True] for _ in range(10)]
    d_opp = decide(prices_opp, refs_opp, buys_opp)
    assert d_opp.binary64 is not None and d_opp.binary64 < 2.0
    assert d_opp.decided_by == "exact"
    assert d_opp.line_met is False

    # Price minimum checks: 0.000000001 fails, 0.00000001 passes.
    d_low_p = decide(*_uniform_inputs(0.000000001, 0.000000001))
    assert "price_minimum" in d_low_p.failed_checks
    assert d_low_p.binary64 is None
    assert d_low_p.binary64_note == "There is no binary64 figure because a check failed."
    assert d_low_p.decided_by == "exact" and d_low_p.line_met is True

    d_low_r = decide(*_uniform_inputs(1.0, 0.000000001))
    assert "price_minimum" in d_low_r.failed_checks
    assert d_low_r.decided_by == "exact"

    d_min_ok = decide(*_uniform_inputs(0.00000001, 0.00000001))
    assert d_min_ok.failed_checks == []
    assert d_min_ok.decided_by == "binary64"

    # Loss size checks: exactly 10_000, -10_000, -15_000 fail; exact still decides.
    # Buy with ref=0.0 is invalid; sell with price=1.0, ref=2.0 -> loss = +10000.0.
    d_pos_10k = decide(*_uniform_inputs(1.0, 2.0, is_buy=False))
    assert d_pos_10k.failed_checks == ["loss_size"]
    assert d_pos_10k.decided_by == "exact" and d_pos_10k.line_met is False

    # Buy with price=1.0, ref=2.0 -> loss = -10000.0.
    d_neg_10k = decide(*_uniform_inputs(1.0, 2.0, is_buy=True))
    assert d_neg_10k.failed_checks == ["loss_size"]
    assert d_neg_10k.decided_by == "exact" and d_neg_10k.line_met is True

    # Buy with price=1.0, ref=2.5 -> loss = -15000.0.
    d_neg_15k = decide(*_uniform_inputs(1.0, 2.5, is_buy=True))
    assert d_neg_15k.failed_checks == ["loss_size"]
    assert d_neg_15k.decided_by == "exact" and d_neg_15k.line_met is True

    # Invalid inputs raise InputError.
    for bad in (0.0, -1.0, math.inf, -math.inf, math.nan):
        with pytest.raises(InputError, match=r"price must be finite and above 0"):
            decide(*_uniform_inputs(bad, 1.0))
        with pytest.raises(InputError, match=r"reference must be finite and above 0"):
            decide(*_uniform_inputs(1.0, bad))

    # Empty coin or wrong coin count raises InputError.
    with pytest.raises(InputError, match=r"coin has no filled orders"):
        decide([[1.0]] * 9 + [[]], [[1.0]] * 10, [[True]] * 10)
    with pytest.raises(InputError, match=r"must be a sequence of length 10"):
        decide([[1.0]] * 9, [[1.0]] * 9, [[True]] * 9)


def test_hand_fraction_and_15_digit_half_even_ties() -> None:
    # Prices such as 0.1 and 82.06 where Fraction(p) != Fraction(Decimal(repr(p))).
    assert Fraction(0.1) != Fraction(Decimal("0.1"))
    assert Fraction(82.06) != Fraction(Decimal("82.06"))

    prices = [
        [0.1, 82.06],
        [0.1],
        [82.06],
        [0.1],
        [82.06],
        [0.1],
        [82.06],
        [0.1],
        [82.06],
        [0.1],
    ]
    refs = [
        [0.09998, 82.043588],
        [0.09998],
        [82.043588],
        [0.09998],
        [82.043588],
        [0.09998],
        [82.043588],
        [0.09998],
        [82.043588],
        [0.10002],
    ]
    buys = [
        [True, True],
        [True],
        [True],
        [True],
        [True],
        [True],
        [True],
        [True],
        [True],
        [False],
    ]
    # Compute expected exact Fraction directly from Decimal(repr(...))
    coin_means = []
    for ps, rs, bs in zip(prices, refs, buys, strict=True):
        s = Fraction(0)
        for p, r, b in zip(ps, rs, bs, strict=True):
            fp = Fraction(Decimal(repr(p)))
            fr = Fraction(Decimal(repr(r)))
            s += (fp - fr) / fp * 10000 if b else (fr - fp) / fp * 10000
        coin_means.append(s / len(ps))
    expected_fig = sum(coin_means) / 10
    assert expected_fig == Fraction(2, 1)

    d = decide(prices, refs, buys)
    assert d.decided_by == "exact"
    assert d.exact == {"fraction": "2/1", "decimal": "2.000000000000000"}
    assert d.line_met is True

    # Exact tie at 15th decimal digit:
    # Coin 0..8 have loss = 2.0; coin 9 has 1000 orders with p_big = 2e15 (< 2^53, exact in float64).
    # One order at r_plus_1 gives loss = 2 + 1 / 2e11, so coin 9 mean = 2 + 1 / 2e14,
    # and the 10-coin average = 2 + 1 / 2e15 = 2.0000000000000005 (rounds DOWN to even digit 0).
    # Three orders at r_plus_1 give 2 + 3 / 2e15 = 2.0000000000000015 (rounds UP to even digit 2).
    p_big = 2_000_000_000_000_000.0
    r_exact_2 = 1_999_600_000_000_000.0
    r_plus_1 = 1_999_599_999_999_999.0
    assert p_big - r_plus_1 == 400_000_000_001.0

    d_tie_down = decide(
        [[100.0]] * 9 + [[p_big] * 1000],
        [[99.98]] * 9 + [[r_plus_1] + [r_exact_2] * 999],
        [[True]] * 9 + [[True] * 1000],
    )
    assert d_tie_down.decided_by == "exact"
    assert d_tie_down.exact == {
        "fraction": "4000000000000001/2000000000000000",
        "decimal": "2.000000000000000",
    }

    d_tie_up = decide(
        [[100.0]] * 9 + [[p_big] * 1000],
        [[99.98]] * 9 + [[r_plus_1] * 3 + [r_exact_2] * 997],
        [[True]] * 9 + [[True] * 1000],
    )
    assert d_tie_up.decided_by == "exact"
    assert d_tie_up.exact == {
        "fraction": "4000000000000003/2000000000000000",
        "decimal": "2.000000000000002",
    }


def test_first_line_all_forms() -> None:
    # 1. Valid, met, binary64, holds_line=True
    # Mix months: half at 1.0, half at 3.0 -> mean ~ 2.0, interval holds 2.0!
    coins_mix: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows: list[dict[str, Any]] = []
        for m in range(24):
            ref_p = 99.99 if m % 2 == 0 else 99.97  # 1.0 bp or 3.0 bp
            if m == 0 and c_idx == 0:
                ref_p = 99.995  # shift mean slightly below 2.0 so binary64 decides (mean = 2 - 0.5/240 = 1.99791667)
            rows.extend(
                _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[m] + 10_000, buy_price=100.0, buy_ref_60=ref_p)
            )
        coins_mix.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))

    m_met_hold = measure(coins_mix, boot_seed=68020, min_fills=1)
    assert m_met_hold.result["registered"]["line_met"] is True
    assert m_met_hold.result["registered"]["decided_by"] == "binary64"
    assert m_met_hold.result["registered"]["holds_line"] is True
    assert m_met_hold.result["first_line"] == (
        "Line met: 1.997917 bp against 2.0 bp, decided by binary64. The 95% month interval holds 2.0 bp."
    )

    # 2. Valid, met, binary64, holds_line=False
    coins_met_no_hold = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    m_met_no = measure(coins_met_no_hold, boot_seed=68021, min_fills=1)
    assert m_met_no.result["first_line"] == "Line met: 1.000000 bp against 2.0 bp, decided by binary64."

    # 3. Valid, not met, binary64, holds_line=False
    coins_not_met = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.97)
    m_not = measure(coins_not_met, boot_seed=68022, min_fills=1)
    assert m_not.result["first_line"] == "Line not met: 3.000000 bp against 2.0 bp, decided by binary64."

    # 4. Figure of 2.0000004 -> Line not met: 2.000000 bp against 2.0 bp, decided by exact arithmetic.
    coins_20000004 = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.979999996)
    m_exact_not = measure(coins_20000004, boot_seed=68023, min_fills=1)
    assert m_exact_not.result["registered"]["decided_by"] == "exact"
    assert m_exact_not.result["registered"]["line_met"] is False
    assert m_exact_not.result["registered"]["holds_line"] is False
    assert m_exact_not.result["first_line"] == "Line not met: 2.000000 bp against 2.0 bp, decided by exact arithmetic."

    # 4b. Valid, exact and met, holds_line=False (1.9999996 rounds to 2.000000, < 2.0, within 1e-6)
    coins_exact_met = _make_24_month_coins(buy_price=10000.0, buy_ref_60=9998.0000004)
    m_exact_met = measure(coins_exact_met, boot_seed=68025, min_fills=1)
    assert m_exact_met.result["registered"]["decided_by"] == "exact"
    assert m_exact_met.result["registered"]["line_met"] is True
    assert m_exact_met.result["registered"]["holds_line"] is False
    assert m_exact_met.result["first_line"] == "Line met: 2.000000 bp against 2.0 bp, decided by exact arithmetic."

    # 4c. Valid, exact and met, holds_line=True (interval sentence)
    coins_exact_hold: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows = []
        for m in range(24):
            ref_p = 9999.0 if m % 2 == 0 else 9997.0
            rows.extend(
                _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[m] + 10_000, buy_price=10000.0, buy_ref_60=ref_p)
            )
        coins_exact_hold.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))
    m_exact_hold = measure(coins_exact_hold, boot_seed=68026, min_fills=1)
    assert m_exact_hold.result["registered"]["decided_by"] == "exact"
    assert m_exact_hold.result["registered"]["line_met"] is True
    assert m_exact_hold.result["registered"]["holds_line"] is True
    assert m_exact_hold.result["first_line"] == (
        "Line met: 2.000000 bp against 2.0 bp, decided by exact arithmetic. The 95% month interval holds 2.0 bp."
    )

    # 4d. Valid, not met by binary64 with interval sentence (holds_line=True)
    coins_not_met_hold: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows = []
        for m in range(24):
            ref_p = 9999.0 if m % 2 == 0 else 9997.0
            if m == 0 and c_idx == 0:
                ref_p = 9989.0  # 11.0 bp instead of 1.0 bp -> mean = 2 + 10/240 = 2.041667
            rows.extend(
                _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[m] + 10_000, buy_price=10000.0, buy_ref_60=ref_p)
            )
        coins_not_met_hold.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))
    m_not_hold = measure(coins_not_met_hold, boot_seed=68027, min_fills=1)
    assert m_not_hold.result["registered"]["decided_by"] == "binary64"
    assert m_not_hold.result["registered"]["line_met"] is False
    assert m_not_hold.result["registered"]["holds_line"] is True
    assert m_not_hold.result["first_line"] == (
        "Line not met: 2.041667 bp against 2.0 bp, decided by binary64. The 95% month interval holds 2.0 bp."
    )

    # 5. Not valid in result & withheld (with figure and without figure).
    m_invalid = measure(coins_20000004, boot_seed=68023, min_fills=100)
    assert (
        m_invalid.result["first_line"]
        == "Not valid: the measurement does not meet its own size rule. The losses are withheld."
    )
    assert m_invalid.withheld is not None
    assert m_invalid.withheld["first_line"] == (
        "Not valid, withheld until the owner asks: "
        "Line not met: 2.000000 bp against 2.0 bp, decided by exact arithmetic."
    )

    # Coin 0 has no fill in 60s window (only unfilled in 60s, filled in 10s).
    coins_no_fill = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    no_fill_rows = _make_filled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000, fill_windows=(("buy", 10),))
    coins_no_fill[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(no_fill_rows), stream=_dummy_stream()))
    m_no_fig = measure(coins_no_fill, boot_seed=68024, min_fills=1)
    assert m_no_fig.withheld is not None
    assert m_no_fig.withheld["first_line"] == "Not valid, withheld until the owner asks: there is no figure."


def test_empty_odd_cells_and_overflow_infinities() -> None:
    # Coin 0 has 1 filled 10s order (no 60s fill), coin 1 has stale+gap 60s fill (no clean fill).
    coins = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    coins[0] = (
        SYMBOLS_10[0],
        CoinOrders(
            orders=_rows_to_table(
                _make_filled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000, fill_windows=(("buy", 10),))
            ),
            stream=_dummy_stream(),
        ),
    )
    coins[1] = (
        SYMBOLS_10[1],
        CoinOrders(
            orders=_rows_to_table(
                _make_filled_block(
                    coin=1, t=MONTH_STARTS_MS[0] + 10_000, fill_windows=(("buy", 60),), age_60=60_001, gap_60=True
                )
            ),
            stream=_dummy_stream(),
        ),
    )
    m = measure(coins, boot_seed=68030, min_fills=1)
    assert m.withheld is not None
    cells = m.withheld["cells"]

    # No fill cell: coin 0, window 300, both, all
    c0_300 = [
        c
        for c in cells
        if c["window_s"] == 300 and c["coin"] == SYMBOLS_10[0] and c["side"] == "both" and c["period"] == "all"
    ][0]
    m60_empty = c0_300["marks"]["60"]
    assert m60_empty == {
        "pooled_mean": None,
        "age_median": None,
        "age_p99": None,
        "stale": 0,
        "gap": 0,
        "clean_count": 0,
        "clean_mean": None,
    }

    # Fills but no clean fill: coin 1, window 60, buy, 2023H1
    c1_60 = [
        c
        for c in cells
        if c["window_s"] == 60 and c["coin"] == SYMBOLS_10[1] and c["side"] == "buy" and c["period"] == "2023H1"
    ][0]
    assert c1_60["filled"] == 1
    assert c1_60["marks"]["60"]["clean_count"] == 0
    assert c1_60["marks"]["60"]["clean_mean"] is None
    assert c1_60["marks"]["60"]["stale"] == 1
    assert c1_60["marks"]["60"]["gap"] == 1

    # One coin of ten without a fill in an all-coin cell (window 60 -> coin 0 has 0 fills)
    # Also coin 1 has 1 filled 60s order that is stale+gap, so no clean fill for coin 1.
    all_60 = [
        c for c in cells if c["window_s"] == 60 and c["coin"] == "all" and c["side"] == "both" and c["period"] == "all"
    ][0]
    assert all_60["marks"]["60"]["pooled_mean"] is not None
    assert all_60["marks"]["60"]["mean_of_coin_means"] is None
    assert all_60["marks"]["60"]["clean_mean"] is not None
    assert all_60["marks"]["60"]["clean_mean_of_coin_means"] is None

    # All 10 coins have fills in 60s, but coin 1 has only stale/gap fills -> mean_of_coin_means is set,
    # while clean_mean_of_coin_means is None.
    coins_no_clean = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    coins_no_clean[1] = (
        SYMBOLS_10[1],
        CoinOrders(
            orders=_rows_to_table(
                _make_filled_block(
                    coin=1, t=MONTH_STARTS_MS[0] + 10_000, fill_windows=(("buy", 60),), age_60=60_001, gap_60=True
                )
            ),
            stream=_dummy_stream(),
        ),
    )
    m_nc = measure(coins_no_clean, boot_seed=68033, min_fills=1)
    assert m_nc.withheld is not None
    all_60_nc = [
        c
        for c in m_nc.withheld["cells"]
        if c["window_s"] == 60 and c["coin"] == "all" and c["side"] == "both" and c["period"] == "all"
    ][0]
    assert all_60_nc["marks"]["60"]["mean_of_coin_means"] is not None
    assert all_60_nc["marks"]["60"]["clean_mean"] is not None
    assert all_60_nc["marks"]["60"]["clean_mean_of_coin_means"] is None

    # Non-finite loss: price 0.00000001 against ref 1e308 (sell).
    coins_inf = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    inf_rows: list[dict[str, Any]] = []
    for mo in range(24):
        inf_rows.extend(
            _make_filled_block(
                coin=0,
                t=MONTH_STARTS_MS[mo] + 10_000,
                sell_price=1e-8,
                sell_ref_60=1e308 if mo == 0 else 1e-8,
                fill_windows=(("sell", 60),),
            )
        )
    coins_inf[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(inf_rows), stream=_dummy_stream()))
    m_inf = measure(coins_inf, boot_seed=68031, min_fills=1)
    assert m_inf.result["valid"] is True
    reg_inf = m_inf.result["registered"]
    assert reg_inf["decided_by"] == "exact"
    assert reg_inf["failed_checks"] == ["loss_size"]
    assert reg_inf["coin_means"][0]["mean"] is None
    assert reg_inf["interval"] is None
    assert reg_inf["interval_null_reason"] == "a sum is not finite"
    assert reg_inf["holds_line"] is None
    assert json.dumps(m_inf.result, allow_nan=False)

    # Monthly sum finite (1e308) that overflows only when a draw takes its month many times.
    sums = np.zeros((10, 24), dtype=np.float64)
    sums[0, 0] = 1e308
    counts = np.ones((10, 24), dtype=np.int64)
    iv, reason = month_interval(sums, counts, seed=68032)
    assert iv is None
    assert reason == "a sum is not finite"

    # Same via measure: price=1e-8, ref=1e296 -> loss = 1e308 (finite!).
    coins_ovf = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    ovf_rows: list[dict[str, Any]] = []
    for mo in range(24):
        ovf_rows.extend(
            _make_filled_block(
                coin=0,
                t=MONTH_STARTS_MS[mo] + 10_000,
                sell_price=1e-8,
                sell_ref_60=1e296 if mo == 0 else 1e-8,
                fill_windows=(("sell", 60),),
            )
        )
    coins_ovf[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(ovf_rows), stream=_dummy_stream()))
    m_ovf = measure(coins_ovf, boot_seed=68032, min_fills=1)
    assert m_ovf.result["registered"]["interval"] is None
    assert m_ovf.result["registered"]["interval_null_reason"] == "a sum is not finite"
    assert m_ovf.result["registered"]["holds_line"] is None
    assert json.dumps(m_ovf.result, allow_nan=False)


def test_interval_reference_and_properties() -> None:
    rng = np.random.default_rng(68040)
    sums = rng.uniform(-5.0, 10.0, size=(10, 24))
    counts = rng.integers(1, 50, size=(10, 24))
    for seed in (68041, 68042):
        got = month_interval(sums, counts, seed=seed)
        want = _ref_month_interval(sums.tolist(), counts.tolist(), seed)
        assert got == want

    # A month drawn twice counts twice & all coins move together:
    # One month carries all the loss (say 24.0) in every coin, all other 23 months carry 0.0.
    # For counts=1 everywhere, each draw's value is exactly (number of times month 0 was drawn) / 24 * 24.0 = k_0.
    sums_one = np.zeros((10, 24), dtype=np.float64)
    sums_one[:, 0] = 24.0
    counts_one = np.ones((10, 24), dtype=np.int64)
    iv_one, reason_one = month_interval(sums_one, counts_one, seed=68043)
    assert reason_one is None
    assert iv_one is not None
    # With p=1/24, n=24, Binomial(24, 1/24): 2.5th percentile is 0.0 and 97.5th is 3.0.
    assert iv_one == (0.0, 3.0)

    # Loss > 10_000 bp fails size check, exact figure decides, and interval is STILL computed!
    coins_big = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.98)
    # Replace first order of coin 0 with a sell loss of 20,000 bp (price=100, ref=300)
    c0_rows = coins_big[0][1].orders.to_pylist()
    big_block = _make_filled_block(
        coin=0, t=MONTH_STARTS_MS[0] + 10_000, sell_price=100.0, sell_ref_60=300.0, fill_windows=(("sell", 60),)
    )
    c0_rows[:6] = big_block
    coins_big[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(c0_rows), stream=_dummy_stream()))
    m_big = measure(coins_big, boot_seed=68044, min_fills=1)
    reg = m_big.result["registered"]
    assert reg["decided_by"] == "exact"
    assert reg["failed_checks"] == ["loss_size"]
    assert reg["interval"] is not None
    assert reg["interval_null_reason"] is None


def test_holds_line_exact_endpoint_two() -> None:
    # Build tables where every month's figure is one of two exact binary64 values (2.0 and 18.0, or 2.0 and -14.0).
    # With seed 68043, month 0 count at 2.5th percentile is 0 and at 97.5th percentile is 3.
    # Lower end == 2.0:
    coins_lo: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows: list[dict[str, Any]] = []
        for mo in range(24):
            ref_60 = 9982.0 if mo == 0 else 9998.0
            rows.extend(
                _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[mo] + 10_000, buy_price=10000.0, buy_ref_60=ref_60)
            )
        coins_lo.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))
    m_lo = measure(coins_lo, boot_seed=68043, min_fills=1)
    assert m_lo.result["registered"]["interval"] == [2.0, 4.0]
    assert m_lo.result["registered"]["holds_line"] is True

    # Upper end == 2.0:
    coins_hi: list[tuple[str, CoinOrders]] = []
    for c_idx, sym in enumerate(SYMBOLS_10):
        rows = []
        for mo in range(24):
            ref_60 = 10014.0 if mo == 0 else 9998.0
            rows.extend(
                _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[mo] + 10_000, buy_price=10000.0, buy_ref_60=ref_60)
            )
        coins_hi.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))
    m_hi = measure(coins_hi, boot_seed=68043, min_fills=1)
    assert m_hi.result["registered"]["interval"] == [0.0, 2.0]
    assert m_hi.result["registered"]["holds_line"] is True


def test_posting_month_boundary_235959() -> None:
    # Posting at 2023-01-31T23:59:59Z, fill_rt in 2023-02-01. Must belong to month 0 (2023-01), 2023H1.
    coins = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    t_jan_end = MONTH_STARTS_MS[1] - 1_000  # 2023-01-31 23:59:59 UTC
    c0_rows = coins[0][1].orders.to_pylist()
    # Replace month 0 block (t = Jan 1 + 10_000) with t_jan_end and fill_rt in Feb (t + 5_000)
    jan_end_block = _make_filled_block(coin=0, t=t_jan_end, buy_price=100.0, buy_ref_60=99.95)
    jan_end_block[1]["fill_rt"] = t_jan_end + 5_000  # 2023-02-01 00:00:04 UTC
    c0_rows[:6] = jan_end_block
    coins[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(c0_rows), stream=_dummy_stream()))
    m = measure(coins, boot_seed=68050, min_fills=1)
    assert m.result["fills_a_month"]["60"][SYMBOLS_10[0]]["2023-01"] == 1
    assert m.result["fills_a_month"]["60"][SYMBOLS_10[0]]["2023-02"] == 1

    # Posting at 2023-06-30T23:59:59Z with fill_rt in 2023-07-01 -> belongs to 2023H1, not 2023H2.
    t_jun_end = MONTH_STARTS_MS[6] - 1_000
    c1_rows = coins[1][1].orders.to_pylist()
    # Month 5 (index 5 = 2023-06) starts at row 5 * 6 = 30
    jun_end_block = _make_filled_block(coin=1, t=t_jun_end, buy_price=100.0, buy_ref_60=99.95)
    jun_end_block[1]["fill_rt"] = t_jun_end + 5_000
    c1_rows[30:36] = jun_end_block
    coins[1] = (SYMBOLS_10[1], CoinOrders(orders=_rows_to_table(c1_rows), stream=_dummy_stream()))
    m2 = measure(coins, boot_seed=68051, min_fills=1)
    c1_h1 = [
        c
        for c in m2.result["cells"]
        if c["window_s"] == 60 and c["coin"] == SYMBOLS_10[1] and c["side"] == "both" and c["period"] == "2023H1"
    ][0]
    c1_h2 = [
        c
        for c in m2.result["cells"]
        if c["window_s"] == 60 and c["coin"] == SYMBOLS_10[1] and c["side"] == "both" and c["period"] == "2023H2"
    ][0]
    assert c1_h1["filled"] == 6
    assert c1_h2["filled"] == 6


def test_fixed_numbers_of_the_figures() -> None:
    """The limits written out, so that a changed one is seen here and not only through the module."""
    assert fillfigures._LOSS_ABS_LIMIT == 10_000.0
    assert fillfigures._STALE_AGE_MS == 60_000
    assert fillfigures._PRICE_MINIMUM == 1e-8
    assert fillfigures._BAND_DISTANCE == Fraction(1, 1_000_000)
    assert (fillfigures._N_COINS, fillfigures._N_MONTHS) == (10, 24)


def test_posting_month_boundary_first_moment() -> None:
    """A posting at 00:00:00.000 of a month's first day belongs to that month and to its half-year."""
    coins = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.99)
    rows: list[dict[str, Any]] = []
    for mo in range(24):
        rows.extend(_make_filled_block(coin=0, t=MONTH_STARTS_MS[mo], buy_price=100.0, buy_ref_60=99.95))
    coins[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream()))
    m = measure(coins, boot_seed=68052, min_fills=1)
    assert m.result["valid"] is True
    months = [f"{y}-{mo:02d}" for y in (2023, 2024) for mo in range(1, 13)]
    assert m.result["fills_a_month"]["60"][SYMBOLS_10[0]] == dict.fromkeys(months, 1)
    filled = {
        c["period"]: c["filled"]
        for c in m.result["cells"]
        if c["window_s"] == 60 and c["coin"] == SYMBOLS_10[0] and c["side"] == "both"
    }
    assert filled == {"2023H1": 6, "2023H2": 6, "2024H1": 6, "2024H2": 6, "all": 24}


def _collect_loss_and_interval_texts(withheld: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for cell in withheld["cells"]:
        for m in ("1", "5", "15", "60"):
            mk = cell["marks"][m]
            for k in ("pooled_mean", "mean_of_coin_means", "clean_mean", "clean_mean_of_coin_means"):
                val = mk.get(k)
                if isinstance(val, float):
                    texts.append(repr(val))
    for cm in withheld["registered"]["coin_means"]:
        if isinstance(cm["mean"], float):
            texts.append(repr(cm["mean"]))
    if withheld["registered"]["interval"] is not None:
        for end in withheld["registered"]["interval"]:
            texts.append(repr(end))
    if withheld["registered"]["exact"] is not None:
        texts.append(withheld["registered"]["exact"]["decimal"])
    return texts


def _assert_invalid_result_walk(
    meas: Measurement,
    *,
    expected_failures: dict[str, Any],
    expected_stream: dict[str, Any],
    expected_inputs: dict[str, Any],
) -> None:
    inv_res = meas.result
    w = meas.withheld
    assert w is not None

    expected_first_line = "Not valid: the measurement does not meet its own size rule. The losses are withheld."
    expected_reason = (
        "The measurement is not valid. Its losses, their interval and the comparison with 2.0 bp "
        "are withheld until the owner asks for them. "
        "The touches and the counts of the trade stream are withheld as well."
    )
    touch_keys = {
        "touch_through",
        "touch_at",
        "touch_through_rate",
        "touch_at_rate",
        "cut_off_touch_through",
        "cut_off_touch_at",
        "coverage_unknown_touch_through",
        "coverage_unknown_touch_at",
    }
    allowed_top_keys = {
        "first_line",
        "valid",
        "validity_failures",
        "losses_withheld",
        "withheld_reason",
        "registered",
        "cells",
        "fills_a_month",
        "stream",
        "inputs",
    }
    allowed_cell_non_null = {
        "window_s",
        "coin",
        "side",
        "period",
        "scheduled",
        "seller_print",
        "buyer_print",
        "crossed",
        "gap",
        "valid",
        "cut_off",
        "coverage_unknown",
        "filled",
        "unfilled",
        "fill_rate",
        "fill_of_valid",
        "touch_through",
        "touch_at",
        "touch_through_rate",
        "touch_at_rate",
        "cut_off_touch_through",
        "cut_off_touch_at",
        "coverage_unknown_touch_through",
        "coverage_unknown_touch_at",
        "marks",
    }

    assert set(inv_res.keys()) == allowed_top_keys
    assert inv_res["first_line"] == expected_first_line
    assert "met" not in inv_res["first_line"]
    assert "binary64" not in inv_res["first_line"]
    assert "exact" not in inv_res["first_line"]
    assert inv_res["valid"] is False
    assert inv_res["validity_failures"] == expected_failures
    assert inv_res["losses_withheld"] is True
    assert inv_res["withheld_reason"] == expected_reason
    assert inv_res["fills_a_month"] == w["fills_a_month"]
    assert inv_res["stream"] is None
    assert w["stream"] == expected_stream
    assert inv_res["inputs"] == expected_inputs

    for k, val in inv_res["registered"].items():
        assert val is None, f"registered[{k}] must be None when not valid"
    for cell, w_cell in zip(inv_res["cells"], w["cells"], strict=True):
        for ck, cv in cell.items():
            assert ck in allowed_cell_non_null
            if ck in touch_keys:
                assert cv is None, f"cell[{ck}] must be None when not valid"
            elif ck != "marks":
                assert cv == w_cell[ck]
                assert cv is not None
        for m_str, mk_dict in cell["marks"].items():
            for mk_key, mk_val in mk_dict.items():
                assert mk_val is None, f"cell mark {m_str}.{mk_key} must be None when not valid"

    texts = _collect_loss_and_interval_texts(w)
    long_texts = [t for t in texts if len(t.replace(".", "").replace("-", "").lstrip("0")) >= 10]
    assert len(long_texts) >= 100
    haystacks = (
        json.dumps(inv_res, allow_nan=False),
        repr(meas),
        str(meas),
    )
    for txt in long_texts:
        for hs in haystacks:
            assert txt not in hs, f"Leaked withheld figure {txt}"


def test_validity_and_withholding_owner_addition() -> None:
    # Build 10 coins with 24 fills each (1 per month) using prices that yield >= 10 sig digits in means.
    coins = _make_24_month_coins(buy_price=100.1234567, buy_ref_60=100.1034567)
    # Vary per coin & month slightly so every coin/period has distinct high-precision means
    varied_coins: list[tuple[str, CoinOrders]] = []
    for c_idx, (sym, _) in enumerate(coins):
        rows: list[dict[str, Any]] = []
        for mo in range(24):
            bp = 101.1234567 + c_idx * 1.1111111 + mo * 0.0135791
            br = bp * (1.0 - (0.00017 + c_idx * 0.000013 + mo * 0.0000017))
            rows.extend(_make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[mo] + 10_000, buy_price=bp, buy_ref_60=br))
        varied_coins.append((sym, CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream())))

    # Default min_fills is 20_000 -> invalid!
    m_default = measure(varied_coins, boot_seed=68060)
    assert m_default.result["valid"] is False
    assert m_default.result["inputs"]["min_fills"] == 20_000
    assert len(m_default.result["validity_failures"]["coins_below_min_fills"]) == 10

    # One coin one fill below min_fills=25 (each has 24 fills, give 9 coins 25 fills and coin 0 24 fills).
    one_below_coins = list(varied_coins)
    for c_idx in range(1, 10):
        c_rows = one_below_coins[c_idx][1].orders.to_pylist()
        c_rows.extend(
            _make_filled_block(coin=c_idx, t=MONTH_STARTS_MS[23] + 100_000, buy_price=105.0, buy_ref_60=104.98)
        )
        one_below_coins[c_idx] = (
            SYMBOLS_10[c_idx],
            CoinOrders(orders=_rows_to_table(c_rows), stream=_dummy_stream()),
        )
    m_one_below = measure(one_below_coins, boot_seed=68060, min_fills=25)
    assert m_one_below.result["valid"] is False
    assert m_one_below.result["validity_failures"]["coins_below_min_fills"] == [
        {"coin": SYMBOLS_10[0], "filled": 24, "min_fills": 25}
    ]
    assert m_one_below.result["validity_failures"]["empty_coin_months"] == []

    # Valid measurement with lower min_fills=24.
    m_valid = measure(one_below_coins, boot_seed=68060, min_fills=24)
    assert m_valid.result["valid"] is True
    assert m_valid.result["losses_withheld"] is False
    assert m_valid.result["withheld_reason"] is None
    assert m_valid.withheld is None

    # Compare withheld of m_one_below with m_valid.result.
    assert m_one_below.withheld is not None
    w = m_one_below.withheld
    v = m_valid.result
    for k in ("registered", "cells", "fills_a_month", "stream"):
        assert w[k] == v[k]
    assert w["valid"] is False
    assert w["validity_failures"] == m_one_below.result["validity_failures"]

    # Result of invalid measurement holds NO withheld values!
    expected_stream = {sym: asdict(co.stream) for sym, co in one_below_coins}
    expected_inputs = {
        "boot_seed": 68060,
        "min_fills": 25,
        "numpy_version": np.__version__,
        "python_version": platform.python_version(),
    }
    _assert_invalid_result_walk(
        m_one_below,
        expected_failures={
            "coins_below_min_fills": [{"coin": SYMBOLS_10[0], "filled": 24, "min_fills": 25}],
            "empty_coin_months": [],
        },
        expected_stream=expected_stream,
        expected_inputs=expected_inputs,
    )

    # Do the same full-dict walk for a not valid measurement whose withheld figure took the exact path.
    exact_inv_coins = list(one_below_coins)
    c0_exact_rows = exact_inv_coins[0][1].orders.to_pylist()
    # Replace first block of coin 0 with a sell loss >= 10_000 bp so exact decides.
    c0_exact_rows[:6] = _make_filled_block(
        coin=0,
        t=MONTH_STARTS_MS[0] + 10_000,
        sell_price=101.2345678,
        sell_ref_60=305.4321098,
        fill_windows=(("sell", 60),),
    )
    exact_inv_coins[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(c0_exact_rows), stream=_dummy_stream()))
    m_exact_inv = measure(exact_inv_coins, boot_seed=68063, min_fills=25)
    assert m_exact_inv.withheld is not None
    assert m_exact_inv.withheld["registered"]["decided_by"] == "exact"
    _assert_invalid_result_walk(
        m_exact_inv,
        expected_failures={
            "coins_below_min_fills": [{"coin": SYMBOLS_10[0], "filled": 24, "min_fills": 25}],
            "empty_coin_months": [],
        },
        expected_stream={sym: asdict(co.stream) for sym, co in exact_inv_coins},
        expected_inputs={
            "boot_seed": 68063,
            "min_fills": 25,
            "numpy_version": np.__version__,
            "python_version": platform.python_version(),
        },
    )

    # One coin with an empty month (min_fills=1, coin 3 misses month 7).
    empty_m_rows = [
        r for r in one_below_coins[3][1].orders.to_pylist() if not (MONTH_STARTS_MS[7] <= r["t"] < MONTH_STARTS_MS[8])
    ]
    empty_m_coins = list(one_below_coins)
    empty_m_coins[3] = (SYMBOLS_10[3], CoinOrders(orders=_rows_to_table(empty_m_rows), stream=_dummy_stream()))
    m_empty_m = measure(empty_m_coins, boot_seed=68061, min_fills=1)
    assert m_empty_m.result["valid"] is False
    assert m_empty_m.result["validity_failures"]["empty_coin_months"] == [
        {"coin": SYMBOLS_10[3], "month": "2023-08", "month_index": 7, "filled": 0}
    ]

    # A coin with no fill at all gives nulls with reasons and no exception.
    zero_fill_rows = [
        _make_row(
            coin=0,
            t=MONTH_STARTS_MS[0] + 10_000,
            side=side,
            window_s=w_s,
            status="unfilled",
            price=100.0,
            touch_through=False,
            touch_at=False,
        )
        for side in ("buy", "sell")
        for w_s in REST_WINDOWS_S
    ]
    zero_coins = list(one_below_coins)
    zero_coins[0] = (
        SYMBOLS_10[0],
        CoinOrders(orders=_rows_to_table(zero_fill_rows), stream=_dummy_stream()),
    )
    m_zero = measure(zero_coins, boot_seed=68062, min_fills=1)
    assert m_zero.result["valid"] is False
    assert m_zero.withheld is not None
    w_reg = m_zero.withheld["registered"]
    assert w_reg["figure_null_reason"] == "a coin has no fill"
    assert w_reg["interval_null_reason"] == "a coin has no fill in a draw"
    assert w_reg["line_met"] is None and w_reg["interval"] is None and w_reg["holds_line"] is None
    assert w_reg["coin_means"][0] == {"coin": SYMBOLS_10[0], "filled": 0, "mean": None}


def _make_unfilled_block(
    *,
    coin: int,
    t: int,
    buy_price: float = 101.23456,
    sell_price: float = 103.65432,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for side in ("buy", "sell"):
        price = buy_price if side == "buy" else sell_price
        for w in REST_WINDOWS_S:
            rows.append(
                _make_row(
                    coin=coin,
                    t=t,
                    side=side,
                    window_s=w,
                    status="unfilled",
                    price=price,
                    touch_through=False,
                    touch_at=False,
                )
            )
    return rows


def _assert_no_secret_in_error(
    coins: list[tuple[str, CoinOrders]],
    err: BaseException,
    *,
    changed_coin: int = 0,
) -> None:
    err_msg = str(err)
    if not (0 <= changed_coin < len(coins)):
        return
    _, co = coins[changed_coin]
    tbl = co.orders
    secret_cols = [
        c
        for c in ("price", "ref_1", "loss_1", "ref_5", "loss_5", "ref_15", "loss_15", "ref_60", "loss_60")
        if c in tbl.column_names
    ]
    for col in secret_cols:
        for val in tbl.column(col).to_pylist():
            if val is not None:
                assert repr(val) not in err_msg, f"Secret {val!r} leaked in {err_msg!r}"


def test_input_refusals_and_no_secret_in_error() -> None:
    base_coins = _make_24_month_coins(
        buy_price=101.23456,
        sell_price=103.65432,
        buy_ref_60=101.21234,
        sell_ref_60=103.67891,
    )

    def _with_coin0_rows(rows: list[dict[str, Any]]) -> list[tuple[str, CoinOrders]]:
        out = list(base_coins)
        out[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream()))
        return out

    def _refuse(
        coins_in: list[tuple[str, CoinOrders]],
        pattern: str,
        *,
        changed_coin: int = 0,
    ) -> None:
        with pytest.raises(InputError, match=pattern) as exc_info:
            measure(coins_in, boot_seed=68070)
        _assert_no_secret_in_error(coins_in, exc_info.value, changed_coin=changed_coin)

    # 1. Wrong number of coins (9 or 11)
    _refuse(base_coins[:9], r"coins must be a sequence of 10")
    _refuse(base_coins + [("COINZUSDT", base_coins[0][1])], r"coins must be a sequence of 10")

    # 2. Symbols not strictly rising A to Z (swapped symbols only, and duplicate symbol)
    swapped = list(base_coins)
    swapped[0] = (SYMBOLS_10[1], base_coins[0][1])
    swapped[1] = (SYMBOLS_10[0], base_coins[1][1])
    _refuse(swapped, r"coin symbols must strictly rise A to Z", changed_coin=1)

    dup_sym = list(base_coins)
    dup_sym[1] = (SYMBOLS_10[0], dup_sym[1][1])
    _refuse(dup_sym, r"coin symbols must strictly rise A to Z", changed_coin=1)

    # 3. Wrong schema
    bad_tbl = base_coins[0][1].orders.drop(["loss_60"])
    bad_coins = list(base_coins)
    bad_coins[0] = (SYMBOLS_10[0], CoinOrders(orders=bad_tbl, stream=_dummy_stream()))
    _refuse(bad_coins, r"table does not match part 1 schema")

    # 4. Wrong coin number in table
    rows = _make_unfilled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000)
    rows[0]["coin"] = 1
    _refuse(_with_coin0_rows(rows), r"row coin number does not match coin index")

    # 5. Empty table
    _refuse(_with_coin0_rows([]), r"table must have at least one row")

    # 6. Not a multiple of 6 rows
    rows = _make_unfilled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000)
    _refuse(_with_coin0_rows(rows[:-1]), r"row count must be a multiple of 6")

    # 7. Wrong window_s order in block of 6
    rows = _make_unfilled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000)
    rows[0], rows[1] = rows[1], rows[0]
    _refuse(_with_coin0_rows(rows), r"unexpected window_s in block of 6")

    # 8. Side order: buy half and sell half of a block swapped
    rows = _make_unfilled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000)
    _refuse(_with_coin0_rows(rows[3:6] + rows[0:3]), r"unexpected side in block of 6")

    # 9. Posting time mismatch within block (unfilled block)
    rows = _make_unfilled_block(coin=0, t=MONTH_STARTS_MS[0] + 10_000)
    rows[1]["t"] = rows[0]["t"] + 1
    _refuse(_with_coin0_rows(rows), r"posting time differs inside block of 6")

    # 10. Non-rising posting times (equal and falling, blocks without a fill)
    t0 = MONTH_STARTS_MS[0] + 10_000
    rows_eq = _make_unfilled_block(coin=0, t=t0) + _make_unfilled_block(coin=0, t=t0)
    _refuse(_with_coin0_rows(rows_eq), r"posting times must strictly rise")

    rows_fall = _make_unfilled_block(coin=0, t=t0 + 10_000) + _make_unfilled_block(coin=0, t=t0)
    _refuse(_with_coin0_rows(rows_fall), r"posting times must strictly rise")

    # 11. Posting time outside 2023-2024 (blocks without a fill)
    _refuse(
        _with_coin0_rows(_make_unfilled_block(coin=0, t=DESIGN_FIRST_MS - 1)),
        r"posting time outside 2023-2024",
    )
    _refuse(
        _with_coin0_rows(_make_unfilled_block(coin=0, t=DESIGN_END_MS)),
        r"posting time outside 2023-2024",
    )

    # 12. Unknown status
    rows = _make_unfilled_block(coin=0, t=t0)
    rows[0]["status"] = "bogus"
    _refuse(_with_coin0_rows(rows), r"unknown status")

    # 13. Mixed invalid verdict in block of 6
    rows = _make_unfilled_block(coin=0, t=t0)
    for i in range(6):
        rows[i] = _make_row(
            coin=0,
            t=t0,
            side=rows[i]["side"],
            window_s=rows[i]["window_s"],
            status="crossed" if i < 5 else "gap",
            price=101.23456,
        )
    _refuse(_with_coin0_rows(rows), r"all six rows of a posting time must share an invalid verdict")

    # 14. Price differs across 3 rows of same side in a block (unfilled block)
    rows = _make_unfilled_block(coin=0, t=t0)
    rows[2]["price"] = 100.54321
    _refuse(_with_coin0_rows(rows), r"side price differs in posting block")

    # 15. Null price on a valid order (on a side whose three rows are unfilled)
    rows = _make_unfilled_block(coin=0, t=t0)
    for i in range(3):
        rows[i]["price"] = None
    _refuse(_with_coin0_rows(rows), r"valid order cannot have null price")

    # 16. Price of 0, below 0, infinite, and NaN: on unfilled side AND on invalid order
    for bad_val in (0.0, -5.1234, math.inf, -math.inf, math.nan):
        rows_uf = _make_unfilled_block(coin=0, t=t0)
        for i in range(3):
            rows_uf[i]["price"] = bad_val
        _refuse(_with_coin0_rows(rows_uf), r"non-null price must be finite and above 0")

        rows_inv = [
            _make_row(
                coin=0,
                t=t0,
                side=s,
                window_s=w,
                status="gap",
                price=bad_val if s == "buy" else 103.65432,
            )
            for s in ("buy", "sell")
            for w in REST_WINDOWS_S
        ]
        _refuse(_with_coin0_rows(rows_inv), r"non-null price must be finite and above 0")

    # 17. Touch non-null on invalid order, touch null on valid order
    inv_rows = [
        _make_row(
            coin=0,
            t=t0,
            side=s,
            window_s=w,
            status="gap",
            price=101.23456,
            touch_through=False if (s == "buy" and w == 10) else None,
        )
        for s in ("buy", "sell")
        for w in REST_WINDOWS_S
    ]
    _refuse(_with_coin0_rows(inv_rows), r"touch_through nullability must match invalid status")

    rows = _make_unfilled_block(coin=0, t=t0)
    rows[0]["touch_at"] = None
    _refuse(_with_coin0_rows(rows), r"touch_at nullability must match invalid status")

    # 18. fill_rt not null on unfilled order, null on filled order, and ref_1 non-null on unfilled
    rows = _make_unfilled_block(coin=0, t=t0)
    rows[0]["fill_rt"] = t0 + 1_000
    _refuse(_with_coin0_rows(rows), r"fill_rt must be non-null only for filled orders")

    rows = _make_filled_block(coin=0, t=t0, buy_price=101.23456, buy_ref_60=101.21234, fill_windows=(("buy", 60),))
    rows[1]["fill_rt"] = None
    _refuse(_with_coin0_rows(rows), r"fill_rt must be non-null only for filled orders")

    rows = _make_unfilled_block(coin=0, t=t0)
    rows[0]["ref_1"] = 101.21234
    _refuse(_with_coin0_rows(rows), r"ref_1 must be non-null only for filled orders")

    # 19. Reference of 0, below 0, infinite, and NaN, with loss_m set via numpy with errors ignored
    for bad_val in (0.0, -5.1234, math.inf, -math.inf, math.nan):
        rows = _make_filled_block(coin=0, t=t0, buy_price=101.23456, buy_ref_60=101.21234, fill_windows=(("buy", 60),))
        rows[1]["ref_60"] = bad_val
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            p_arr = np.array([rows[1]["price"]], dtype=np.float64)
            r_arr = np.array([bad_val], dtype=np.float64)
            rows[1]["loss_60"] = float(((p_arr - r_arr) / p_arr * 10000.0)[0])
        _refuse(_with_coin0_rows(rows), r"ref_60 must be finite and above 0")

    # 20. fill_rt out of bounds (<= t or > t + window_s * 1000)
    rows = _make_filled_block(coin=0, t=t0, buy_price=101.23456, buy_ref_60=101.21234, fill_windows=(("buy", 60),))
    rows[1]["fill_rt"] = t0
    _refuse(_with_coin0_rows(rows), r"fill_rt outside \(t, t \+ window_s \* 1000\]")
    rows[1]["fill_rt"] = t0 + 60_001
    _refuse(_with_coin0_rows(rows), r"fill_rt outside \(t, t \+ window_s \* 1000\]")

    # 21. age_m out of bounds (< 0 or > m * 60_000)
    rows = _make_filled_block(coin=0, t=t0, buy_price=101.23456, buy_ref_60=101.21234, fill_windows=(("buy", 60),))
    rows[1]["age_5"] = -1
    _refuse(_with_coin0_rows(rows), r"age_5 outside \[0, 300000\]")
    rows[1]["age_5"] = 300_001
    _refuse(_with_coin0_rows(rows), r"age_5 outside \[0, 300000\]")

    # 22. loss_m off by the smallest float step, for EACH of the four marks and both sides
    for side in ("buy", "sell"):
        row_idx = 1 if side == "buy" else 4
        for m in MARK_MINUTES:
            rows = _make_filled_block(
                coin=0,
                t=t0,
                buy_price=123.45678,
                sell_price=125.67891,
                buy_ref_60=987.65432,
                sell_ref_60=987.65432,
                fill_windows=((side, 60),),
            )
            rows[row_idx][f"loss_{m}"] = math.nextafter(rows[row_idx][f"loss_{m}"], math.inf)
            _refuse(_with_coin0_rows(rows), rf"loss_{m} does not match exact float64 loss formula")

    # Also test -0.0 vs +0.0 when price == ref
    rows = _make_filled_block(coin=0, t=t0, buy_price=101.23456, buy_ref_60=101.23456, fill_windows=(("buy", 60),))
    assert struct.pack("<d", rows[1]["loss_60"]) == struct.pack("<d", 0.0)
    rows[1]["loss_60"] = -0.0
    _refuse(_with_coin0_rows(rows), r"loss_60 does not match exact float64 loss formula")


def test_accepted_edge_fill_rt_and_age_bounds() -> None:
    coins = _make_24_month_coins(
        buy_price=101.23456,
        sell_price=103.65432,
        buy_ref_60=101.21234,
        sell_ref_60=103.67891,
    )
    c0_rows = coins[0][1].orders.to_pylist()
    # Replace month 0 block with exact edge fill_rt = t + w*1000 and age_m = m*60_000 on all 3 buy windows.
    t_post = MONTH_STARTS_MS[0] + 10_000
    blk = _make_filled_block(
        coin=0,
        t=t_post,
        buy_price=101.23456,
        buy_ref_60=101.21234,
        fill_windows=(("buy", 10), ("buy", 60), ("buy", 300)),
    )
    for r_idx, w_s in enumerate(REST_WINDOWS_S):
        blk[r_idx]["fill_rt"] = t_post + w_s * 1000
        for m in MARK_MINUTES:
            blk[r_idx][f"age_{m}"] = m * 60_000
    c0_rows[:6] = blk

    coins[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(c0_rows), stream=_dummy_stream()))
    meas = measure(coins, boot_seed=68075, min_fills=1)
    assert meas.result["valid"] is True
    # For coin 0, window 60: block 0 has age_1 = 60_000 (not stale) and age_5/15/60 = m*60_000 (stale).
    c0_60 = [
        c
        for c in meas.result["cells"]
        if c["window_s"] == 60 and c["coin"] == SYMBOLS_10[0] and c["side"] == "buy" and c["period"] == "all"
    ][0]
    assert c0_60["marks"]["1"]["stale"] == 0
    assert c0_60["marks"]["5"]["stale"] == 1
    assert c0_60["marks"]["15"]["stale"] == 1
    assert c0_60["marks"]["60"]["stale"] == 1


def test_check_posting_times() -> None:
    seed = 68080
    coin_idx = 2
    secs_h0 = posting_times(seed, coin_idx, 0)
    secs_h1 = posting_times(seed, coin_idx, 1)
    times_expected = [DESIGN_FIRST_MS + int(s) * 1000 for s in secs_h0] + [
        DESIGN_FIRST_MS + HOUR_MS + int(s) * 1000 for s in secs_h1
    ]
    rows: list[dict[str, Any]] = []
    for t_post in times_expected:
        rows.extend(_make_unfilled_block(coin=coin_idx, t=t_post))
    tbl = _rows_to_table(rows)
    check_posting_times(tbl, seed=seed, coin_index=coin_idx, first_hour=0, last_hour=1)

    # Missing time
    with pytest.raises(InputError, match=r"posting times do not match part 1 posting_times rule"):
        check_posting_times(tbl.slice(6), seed=seed, coin_index=coin_idx, first_hour=0, last_hour=1)

    # Moved time
    moved_rows = tbl.to_pylist()
    for i in range(6):
        moved_rows[i]["t"] += 1000
    with pytest.raises(InputError, match=r"posting times do not match part 1 posting_times rule"):
        check_posting_times(_rows_to_table(moved_rows), seed=seed, coin_index=coin_idx, first_hour=0, last_hour=1)

    # Added time
    added_rows = tbl.to_pylist() + _make_unfilled_block(coin=coin_idx, t=times_expected[-1] + 1000)
    with pytest.raises(InputError, match=r"posting times do not match part 1 posting_times rule"):
        check_posting_times(_rows_to_table(added_rows), seed=seed, coin_index=coin_idx, first_hour=0, last_hour=1)

    # End of design span: hours 17542 and 17543, search seed in [68000, 68999] and coin_index in [0, 9].
    limit = DESIGN_END_MS - 300_000 - 3_600_000
    found_cut: tuple[int, int, list[int], list[int]] | None = None
    found_exact: tuple[int, int, int, list[int]] | None = None

    for s_cand in range(68_000, 69_000):
        for c_cand in range(10):
            kept: list[int] = []
            dropped: list[int] = []
            exact_hit: int | None = None
            for hr in (17542, 17543):
                h_start = DESIGN_FIRST_MS + hr * HOUR_MS
                for sec in posting_times(s_cand, c_cand, hr):
                    t_ms = h_start + int(sec) * 1000
                    if t_ms < limit:
                        kept.append(t_ms)
                    else:
                        dropped.append(t_ms)
                        if t_ms + 3_900_000 == DESIGN_END_MS:
                            exact_hit = t_ms
            if found_cut is None and kept and dropped:
                found_cut = (s_cand, c_cand, kept, dropped)
            if found_exact is None and exact_hit is not None and kept:
                found_exact = (s_cand, c_cand, exact_hit, kept)
            if found_cut is not None and found_exact is not None:
                break
        if found_cut is not None and found_exact is not None:
            break

    assert found_cut is not None
    s_cut, c_cut, kept_cut, dropped_cut = found_cut
    kept_rows = [r for t_p in kept_cut for r in _make_unfilled_block(coin=c_cut, t=t_p)]
    check_posting_times(_rows_to_table(kept_rows), seed=s_cut, coin_index=c_cut, first_hour=17542, last_hour=17543)

    with_dropped = sorted(kept_cut + [dropped_cut[0]])
    with_dropped_rows = [r for t_p in with_dropped for r in _make_unfilled_block(coin=c_cut, t=t_p)]
    with pytest.raises(InputError, match=r"posting times do not match part 1 posting_times rule"):
        check_posting_times(
            _rows_to_table(with_dropped_rows), seed=s_cut, coin_index=c_cut, first_hour=17542, last_hour=17543
        )

    assert found_exact is not None
    s_ex, c_ex, t_exact, kept_ex = found_exact
    assert t_exact not in kept_ex
    assert t_exact + 3_900_000 == DESIGN_END_MS
    kept_ex_rows = [r for t_p in kept_ex for r in _make_unfilled_block(coin=c_ex, t=t_p)]
    check_posting_times(_rows_to_table(kept_ex_rows), seed=s_ex, coin_index=c_ex, first_hour=17542, last_hour=17543)
    with_exact_rows = [r for t_p in sorted(kept_ex + [t_exact]) for r in _make_unfilled_block(coin=c_ex, t=t_p)]
    with pytest.raises(InputError, match=r"posting times do not match part 1 posting_times rule"):
        check_posting_times(
            _rows_to_table(with_exact_rows), seed=s_ex, coin_index=c_ex, first_hour=17542, last_hour=17543
        )


def test_json_determinism() -> None:
    m_valid_1 = measure(_make_24_month_coins(), boot_seed=68090, min_fills=1)
    m_valid_2 = measure(_make_24_month_coins(), boot_seed=68090, min_fills=1)
    assert json.dumps(m_valid_1.result, allow_nan=False) == json.dumps(m_valid_2.result, allow_nan=False)

    m_invalid_1 = measure(_make_24_month_coins(), boot_seed=68090, min_fills=20_000)
    m_invalid_2 = measure(_make_24_month_coins(), boot_seed=68090, min_fills=20_000)
    assert m_invalid_1.withheld is not None and m_invalid_2.withheld is not None
    assert json.dumps(m_invalid_1.result, allow_nan=False) == json.dumps(m_invalid_2.result, allow_nan=False)
    assert json.dumps(m_invalid_1.withheld, allow_nan=False) == json.dumps(m_invalid_2.withheld, allow_nan=False)


def test_end_to_end_score_coin_to_measure(tmp_path: Path) -> None:
    post_seed = 68100
    boot_seed = 68101
    coins: list[tuple[str, CoinOrders]] = []

    for c_idx, sym in enumerate(SYMBOLS_10):
        src_dir = tmp_path / f"src_{sym}"
        out_dir = tmp_path / f"out_{sym}"
        src_dir.mkdir()
        out_dir.mkdir()

        # Build trades covering hours 0..2 with fills and marks.
        trade_rows: list[tuple[int, int, float, float, bool]] = []
        agg_id = 1
        for hour in range(4):
            h_start = DESIGN_FIRST_MS + hour * HOUR_MS
            for sec in range(0, 3600, 30):
                t_ms = h_start + sec * 1000
                trade_rows.append((agg_id, t_ms, 100.0 + c_idx, 1.0, True))
                agg_id += 1
                trade_rows.append((agg_id, t_ms + 500, 101.0 + c_idx, 1.0, False))
                agg_id += 1
                if sec % 60 == 0:
                    trade_rows.append((agg_id, t_ms + 700, 99.5 + c_idx, 1.0, True))
                    agg_id += 1
                    trade_rows.append((agg_id, t_ms + 800, 100.0 + c_idx, 1.0, True))
                    agg_id += 1

        zip_name = f"{sym}-aggTrades-2023-01.zip"
        zip_path = src_dir / zip_name
        lines = [",".join(CSV_COLUMNS)]
        for i, (aid, t_ms, p, q, mk) in enumerate(trade_rows):
            lines.append(f"{aid},{p:.8f},{q:.8f},{1000 + i},{1000 + i},{t_ms},{'true' if mk else 'false'}")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"{zip_path.stem}.csv", ("\n".join(lines) + "\n").encode("ascii"))
        sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        zip_path.with_name(f"{zip_name}.CHECKSUM").write_text(f"{sha}  {zip_name}\n", encoding="ascii")
        manifest = reduce_zip(zip_path, out_dir)
        parquet = out_dir / manifest["output_name"]

        co = score_coin(
            [parquet],
            symbol=sym,
            coin_index=c_idx,
            seed=post_seed,
            first_hour=0,
            last_hour=1,
            partial=True,
        )
        check_posting_times(co.orders, seed=post_seed, coin_index=c_idx, first_hour=0, last_hour=1)
        filled_60_cnt = sum(1 for r in co.orders.to_pylist() if r["window_s"] == 60 and r["status"] == "filled")
        assert filled_60_cnt >= 1, f"Coin {sym} had no filled 60s order"
        coins.append((sym, co))

    meas = measure(coins, boot_seed=boot_seed, min_fills=20_000)
    assert meas.result["valid"] is False
    assert meas.result["losses_withheld"] is True
    assert meas.withheld is not None

    ref = _ref_measure(coins, boot_seed=boot_seed, min_fills=20_000)
    for a_cell, e_cell in zip(meas.withheld["cells"], ref["cells"], strict=True):
        _assert_cell_matches_ref(a_cell, e_cell)
    assert meas.withheld["validity_failures"] == ref["validity_failures"]
    assert meas.withheld["fills_a_month"] == ref["fills_a_month"]
    assert meas.withheld["registered"] == ref["registered"]
    assert meas.withheld["first_line"] == ref["first_line"]
    assert meas.withheld["stream"] == ref["stream"]
    assert meas.withheld["inputs"] == ref["inputs"]


def _first_n_primes_from(start: int, n: int) -> list[int]:
    primes: list[int] = []
    cand = start if start % 2 == 1 else start + 1
    while len(primes) < n:
        is_p = True
        d = 3
        while d * d <= cand:
            if cand % d == 0:
                is_p = False
                break
            d += 2
        if is_p:
            primes.append(cand)
        cand += 2
    return primes


def _ref_tree_sum(items: list[Fraction]) -> Fraction:
    cur = items
    while len(cur) > 1:
        nxt = [cur[i] + cur[i + 1] for i in range(0, len(cur) - 1, 2)]
        if len(cur) % 2 == 1:
            nxt.append(cur[-1])
        cur = nxt
    return cur[0]


def _ref_exact_figure(
    prices_by_coin: list[list[float]],
    refs_by_coin: list[list[float]],
    is_buy_by_coin: list[list[bool]],
) -> Fraction:
    coin_means: list[Fraction] = []
    for ps, rs, bs in zip(prices_by_coin, refs_by_coin, is_buy_by_coin, strict=True):
        terms: list[Fraction] = []
        for p, r, is_buy in zip(ps, rs, bs, strict=True):
            fp = Fraction(Decimal(repr(p)))
            fr = Fraction(Decimal(repr(r)))
            terms.append((fp - fr) / fp * 10000 if is_buy else (fr - fp) / fp * 10000)
        coin_means.append(_ref_tree_sum(terms) / len(terms))
    return _ref_tree_sum(coin_means) / 10


def test_large_exact_fraction_exceeds_4300_digits() -> None:
    primes = _first_n_primes_from(10_007, 2_500)
    c0_prices = [float(p) for p in primes]
    c0_refs_near2 = [float(round(p * 0.9998, 2)) for p in primes]

    # 1. Through decide: figure within 0.000001 of 2.0 and no failed check.
    c0_losses = [(p - r) / p * 10000 for p, r in zip(c0_prices, c0_refs_near2, strict=True)]
    m0 = math.fsum(c0_losses) / len(c0_losses)
    c9_ref = float(round(9996.0 + m0, 6))

    d_prices = [c0_prices] + [[10000.0] for _ in range(8)] + [[10000.0]]
    d_refs = [c0_refs_near2] + [[9998.0] for _ in range(8)] + [[c9_ref]]
    d_buys = [[True] * 2500] + [[True] for _ in range(9)]

    expected_d = _ref_exact_figure(d_prices, d_refs, d_buys)
    dec = decide(d_prices, d_refs, d_buys)
    assert dec.decided_by == "exact"
    assert dec.failed_checks == []
    assert dec.exact is not None
    p_str, q_str = dec.exact["fraction"].split("/")
    assert p_str.isdigit() and q_str.isdigit()
    assert len(p_str) > 4300 or len(q_str) > 4300
    assert int(Decimal(p_str)) == expected_d.numerator
    assert int(Decimal(q_str)) == expected_d.denominator
    assert dec.exact["decimal"] == _ref_round_half_even_from_fraction(expected_d, 15)

    # 2. Through measure: one loss >= 10,000 bp forces the exact path.
    coins = _make_24_month_coins(buy_price=100.0, buy_ref_60=99.98)
    c0_rows: list[dict[str, Any]] = []
    # Put 2,477 blocks in month 0 and 1 block in each of months 1..23 (total 2,500 filled 60s orders).
    for k in range(2_500):
        if k < 2_477:
            t_post = MONTH_STARTS_MS[0] + 10_000 + k * 1_000
        else:
            mo = k - 2_476
            t_post = MONTH_STARTS_MS[mo] + 10_000
        if k == 0:
            c0_rows.extend(
                _make_filled_block(
                    coin=0,
                    t=t_post,
                    sell_price=c0_prices[0],
                    sell_ref_60=3.0 * c0_prices[0],
                    fill_windows=(("sell", 60),),
                )
            )
        else:
            c0_rows.extend(
                _make_filled_block(
                    coin=0,
                    t=t_post,
                    buy_price=c0_prices[k],
                    buy_ref_60=c0_refs_near2[k],
                    fill_windows=(("buy", 60),),
                )
            )
    coins[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(c0_rows), stream=_dummy_stream(2500)))

    m_prices = [c0_prices] + [[100.0] * 24 for _ in range(9)]
    m_refs = [[3.0 * c0_prices[0]] + c0_refs_near2[1:]] + [[99.98] * 24 for _ in range(9)]
    m_buys = [[False] + [True] * 2499] + [[True] * 24 for _ in range(9)]
    expected_m = _ref_exact_figure(m_prices, m_refs, m_buys)

    meas_valid = measure(coins, boot_seed=68110, min_fills=1)
    assert meas_valid.result["valid"] is True
    reg_v = meas_valid.result["registered"]
    assert reg_v["decided_by"] == "exact"
    assert reg_v["failed_checks"] == ["loss_size"]
    assert reg_v["exact"] is not None
    mp_str, mq_str = reg_v["exact"]["fraction"].split("/")
    assert mp_str.isdigit() and mq_str.isdigit()
    assert len(mp_str) > 4300 or len(mq_str) > 4300
    assert int(Decimal(mp_str)) == expected_m.numerator
    assert int(Decimal(mq_str)) == expected_m.denominator
    assert reg_v["exact"]["decimal"] == _ref_round_half_even_from_fraction(expected_m, 15)
    exp_fig6 = _ref_round_half_even_from_fraction(expected_m, 6)
    exp_prefix = "Line met: " if expected_m <= 2 else "Line not met: "
    exp_suffix = " The 95% month interval holds 2.0 bp." if reg_v["holds_line"] else ""
    exp_sentence = f"{exp_prefix}{exp_fig6} bp against 2.0 bp, decided by exact arithmetic.{exp_suffix}"
    assert meas_valid.result["first_line"] == exp_sentence

    # Same through a measurement that is not valid: no exception, and withheld holds the figure.
    meas_invalid = measure(coins, boot_seed=68110, min_fills=20_000)
    assert meas_invalid.result["valid"] is False
    assert meas_invalid.result["registered"]["exact"] is None
    assert meas_invalid.withheld is not None
    w_exact = meas_invalid.withheld["registered"]["exact"]
    assert w_exact == reg_v["exact"]
    assert meas_invalid.withheld["first_line"] == f"Not valid, withheld until the owner asks: {exp_sentence}"
    assert json.dumps(meas_invalid.result, allow_nan=False)
    assert json.dumps(meas_invalid.withheld, allow_nan=False)


def test_additional_measure_input_refusals() -> None:
    base_coins = _make_24_month_coins(
        buy_price=101.23456,
        sell_price=103.65432,
        buy_ref_60=101.21234,
        sell_ref_60=103.67891,
    )
    t0 = MONTH_STARTS_MS[0] + 10_000

    def _with_coin0(rows: list[dict[str, Any]]) -> list[tuple[str, CoinOrders]]:
        out = list(base_coins)
        out[0] = (SYMBOLS_10[0], CoinOrders(orders=_rows_to_table(rows), stream=_dummy_stream()))
        return out

    # 1. A block of six in which three rows are invalid and three are valid.
    mixed_rows = [
        _make_row(
            coin=0,
            t=t0,
            side="buy",
            window_s=w,
            status="seller_print",
            price=None,
        )
        for w in REST_WINDOWS_S
    ] + [
        _make_row(
            coin=0,
            t=t0,
            side="sell",
            window_s=w,
            status="unfilled",
            price=103.65432,
            touch_through=False,
            touch_at=False,
        )
        for w in REST_WINDOWS_S
    ]
    with pytest.raises(InputError, match=r"all six rows of a posting time must share an invalid verdict"):
        measure(_with_coin0(mixed_rows), boot_seed=68120)

    # 2. A side of an invalid order with one null and two prices.
    one_null_rows = [
        _make_row(
            coin=0,
            t=t0,
            side="buy",
            window_s=w,
            status="seller_print",
            price=None if idx == 0 else 101.23456,
        )
        for idx, w in enumerate(REST_WINDOWS_S)
    ] + [
        _make_row(
            coin=0,
            t=t0,
            side="sell",
            window_s=w,
            status="seller_print",
            price=103.65432,
        )
        for w in REST_WINDOWS_S
    ]
    with pytest.raises(InputError, match=r"side price nullability differs"):
        measure(_with_coin0(one_null_rows), boot_seed=68120)

    # 3a. A filled row with a null age_5.
    null_age_rows = _make_filled_block(
        coin=0,
        t=t0,
        buy_price=101.23456,
        buy_ref_60=101.21234,
        fill_windows=(("buy", 60),),
    )
    null_age_rows[1]["age_5"] = None
    with pytest.raises(InputError, match=r"age_5 must be non-null only for filled orders"):
        measure(_with_coin0(null_age_rows), boot_seed=68120)

    # 3b. A filled row with a null gap_5.
    null_gap_rows = _make_filled_block(
        coin=0,
        t=t0,
        buy_price=101.23456,
        buy_ref_60=101.21234,
        fill_windows=(("buy", 60),),
    )
    null_gap_rows[1]["gap_5"] = None
    with pytest.raises(InputError, match=r"gap_5 must be non-null only for filled orders"):
        measure(_with_coin0(null_gap_rows), boot_seed=68120)


def test_item6_invalid_masks_touches_and_stream_against_ref() -> None:
    coins = _make_random_coins(68_501, min_blocks_per_month=1)
    unique_tokens: list[str] = []
    # Give each coin unique stream counts that appear nowhere else in the output.
    tagged_coins: list[tuple[str, CoinOrders]] = []
    for c_idx, (sym, co) in enumerate(coins):
        s_rows = 81726300 + c_idx * 101
        s_gap = 71625200 + c_idx * 103
        s_miss = 61524100 + c_idx * 107
        s_rt = 51423000 + c_idx * 109
        s_cnt = 41322900 + c_idx * 113
        s_long = 31221800 + c_idx * 127
        unique_tokens.extend(str(v) for v in (s_rows, s_gap, s_miss, s_rt, s_cnt, s_long))
        stream = StreamSummary(
            rows=s_rows,
            gap_rows=s_gap,
            missing_ids=s_miss,
            rows_rt_above_t=s_rt,
            dt_distribution=RtDiffDistribution(
                count=s_cnt,
                p50=11,
                p90=51,
                p99=101,
                p99_9=201,
                p99_99=301,
                longest=(LongestInterval(dt_ms=s_long, end_rt=DESIGN_FIRST_MS + 10_000),),
            ),
        )
        tagged_coins.append((sym, CoinOrders(orders=co.orders, stream=stream)))

    ref = _ref_measure(tagged_coins, boot_seed=68_502, min_fills=20_000)
    meas = measure(tagged_coins, boot_seed=68_502, min_fills=20_000)
    assert meas.result["valid"] is False
    assert meas.result["stream"] is None
    assert meas.withheld is not None
    assert meas.withheld["stream"] == ref["stream"]

    touch_keys = (
        "touch_through",
        "touch_at",
        "touch_through_rate",
        "touch_at_rate",
        "cut_off_touch_through",
        "cut_off_touch_at",
        "coverage_unknown_touch_through",
        "coverage_unknown_touch_at",
    )
    assert len(meas.result["cells"]) == len(ref["cells"]) == 495
    for got_cell, ref_cell in zip(meas.result["cells"], ref["cells"], strict=True):
        expected_cell = dict(ref_cell)
        for tk in touch_keys:
            expected_cell[tk] = None
        expected_cell["marks"] = {mk: dict.fromkeys(md, None) for mk, md in ref_cell["marks"].items()}
        assert got_cell == expected_cell

    # Confirm no unique stream token appears in the invalid result JSON, and that touches exist in withheld.
    inv_text = json.dumps(meas.result, allow_nan=False)
    for tok in unique_tokens:
        assert tok not in inv_text
    assert any(c["touch_through"] > 0 for c in meas.withheld["cells"])

    # Valid run still exposes touches and stream.
    m_valid = measure(tagged_coins, boot_seed=68_502, min_fills=1)
    assert m_valid.result["valid"] is True
    assert m_valid.result["stream"] == ref["stream"]
    assert m_valid.result["cells"] == ref["cells"]
