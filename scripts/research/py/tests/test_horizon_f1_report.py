"""Tests for horizon-f1 report.py (rules 7 and 8)."""

from __future__ import annotations

import ast
import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import fills, lock, report, trade, verdict

K = fills.KINDS


def orders(rows: list[dict], signals: int | None = None) -> trade.DayOrders:
    """rows: list of dicts with k, side, net (None = lost), and optional gross, crossed, entry_kind, exit_kind,
    entry_sized, exit_sized, entry_send_ms, exit_send_ms.
    """
    n = len(rows)
    lost = [r["net"] is None for r in rows]

    def col(name: str, default: object, dtype: np.dtype | type) -> np.ndarray:
        return np.array([r.get(name, default) for r in rows], dtype=dtype)

    exit_send = [-1 if lo else r.get("exit_send_ms", 0) for r, lo in zip(rows, lost, strict=True)]
    entry_k = [
        K.index("lost") if lo else K.index(r.get("entry_kind", "fill")) for r, lo in zip(rows, lost, strict=True)
    ]
    exit_k = [-1 if lo else K.index(r.get("exit_kind", "fill")) for r, lo in zip(rows, lost, strict=True)]
    net_vals = [np.nan if lo else r["net"] for r, lo in zip(rows, lost, strict=True)]
    gross_vals = [np.nan if lo else r.get("gross", 0.0) for r, lo in zip(rows, lost, strict=True)]

    return trade.DayOrders(
        k=col("k", 0, np.int32),
        side=col("side", 1, np.int8),
        forecast=np.zeros(n),
        cost=np.zeros(n),
        entry_send_ms=col("entry_send_ms", 0, np.int64),
        exit_send_ms=np.array(exit_send, dtype=np.int64),
        entry_kind=np.array(entry_k, dtype=np.int8),
        exit_kind=np.array(exit_k, dtype=np.int8),
        entry_idx=np.zeros(n, np.int64),
        exit_idx=np.zeros(n, np.int64),
        entry_price=np.ones(n),
        exit_price=np.ones(n),
        entry_mid=np.ones(n),
        exit_mid=np.ones(n),
        entry_sized=col("entry_sized", False, bool),
        exit_sized=col("exit_sized", False, bool),
        net_bps=np.array(net_vals, dtype=np.float64),
        gross_bps=np.array(gross_vals, dtype=np.float64),
        crossed=col("crossed", False, bool),
        free_ms=np.zeros(n, np.int64),
        signals=n if signals is None else signals,
    )


D = [lock.JUDGE_FIRST_DATE + dt.timedelta(days=i) for i in range(4)]
BOOK = {
    (D[0], "ETH"): orders(
        [
            {"k": 10, "side": 1, "net": 1.5, "gross": 2.0},
            {"k": 3_700, "side": -1, "net": None},
        ],
        signals=5,
    ),
    (D[0], "BTC"): orders(
        [
            {
                "k": 20,
                "side": -1,
                "net": -0.5,
                "gross": 0.25,
                "crossed": True,
                "exit_kind": "moved",
                "exit_sized": True,
            }
        ],
        signals=2,
    ),
    (D[2], "SOL"): orders(
        [
            {
                "k": 30,
                "side": 1,
                "net": 2.0,
                "gross": 2.5,
                "entry_kind": "fallback",
                "entry_sized": True,
            },
            {"k": 40, "side": 1, "net": 0.25, "gross": 0.5, "exit_kind": "alone"},
        ],
        signals=2,
    ),
}


def test_build_table_order_and_fields() -> None:
    t = report.build_table(BOOK, D)
    assert t.n_days == 4
    assert t.day.tolist() == [0, 0, 0, 2, 2]
    assert t.coin.tolist() == [0, 1, 1, 2, 2]
    assert t.k.tolist() == [20, 10, 3_700, 30, 40]
    assert t.lost.tolist() == [False, False, True, False, False]
    assert t.signals == 9
    assert math.isnan(t.net[2])
    assert t.day.dtype == np.int32
    assert t.coin.dtype == np.int8
    assert t.lost.dtype == bool
    assert t.net.dtype == np.float64

    with pytest.raises(ValueError):
        report.build_table({(D[0] - dt.timedelta(days=1), "BTC"): orders([])}, D)

    empty_t = report.build_table({}, D)
    assert len(empty_t.day) == 0
    assert empty_t.n_days == 4
    assert empty_t.signals == 0


def test_day_values_sum_the_three_coins() -> None:
    t = report.build_table(BOOK, D)
    assert report.day_values(t).tolist() == [1.0, 0.0, 2.25, 0.0]
    assert report.day_values(t).dtype == np.float64

    empty_t = report.build_table({}, D)
    assert report.day_values(empty_t).tolist() == [0.0, 0.0, 0.0, 0.0]
    assert report.day_values(empty_t).dtype == np.float64


def test_trial_input_feeds_the_verdict() -> None:
    t = report.build_table(BOOK, D)
    late = report.build_table({(D[0], "BTC"): orders([{"k": 20, "side": -1, "net": -0.75}])}, D)
    ti = report.trial_input("F-10", t, late, 123, 0.004, 0.02)
    assert isinstance(ti, verdict.TrialInput)
    assert ti.day_values.tolist() == [1.0, 0.0, 2.25, 0.0]
    assert ti.net_bps.tolist() == [-0.5, 1.5, 2.0, 0.25]
    assert ti.late_net_bps.tolist() == [-0.75]
    assert ti.entry_orders == 5
    assert ti.lost_orders == 1
    assert (ti.usable_seconds, ti.r2, ti.p_fit) == (123, 0.004, 0.02)

    with pytest.raises(ValueError):
        report.trial_input(
            "F-10",
            t,
            report.build_table({(D[0], "BTC"): orders([{"k": 20, "side": -1, "net": -0.75}])}, D[:3]),
            123,
            0.004,
            0.02,
        )


def test_counts() -> None:
    t = report.build_table(BOOK, D)
    c = report.counts(t)
    assert c["signals"] == 9
    assert c["entry_orders"] == 5
    assert c["lost"] == 1
    assert c["trades"] == 4
    assert c["crossed"] == 1
    assert c["entry"] == {"fill": 3, "moved": 0, "fallback": 1, "lost": 1}
    assert c["exit"] == {"fill": 2, "moved": 1, "fallback": 0, "alone": 1}
    assert c["sized_entries"] == 1
    assert c["sized_exits"] == 1
    assert isinstance(json.dumps(c), str)


def test_summary() -> None:
    t = report.build_table(BOOK, D)
    s = report.summary(t)
    assert isinstance(json.dumps(s), str)
    assert s["net"]["n"] == 4 and s["net"]["mean"] == pytest.approx(0.8125)
    assert s["gross"]["mean"] == pytest.approx(1.3125)
    assert s["spread_paid_mean"] == pytest.approx(0.5)
    assert s["v"] == [1.0, 0.0, 2.25, 0.0]
    assert s["v_mean"] == pytest.approx(0.8125)
    assert s["trades_by_day"] == [2, 0, 2, 0]
    assert s["by_coin"]["SOL"]["n"] == 2 and s["by_coin"]["SOL"]["mean"] == pytest.approx(1.125)
    assert s["by_coin"]["BTC"]["mean"] == pytest.approx(-0.5)
    assert s["by_side"]["long"]["n"] == 3 and s["by_side"]["short"]["n"] == 1
    assert len(s["by_hour"]) == 24
    assert s["by_hour"][0]["n"] == 4 and s["by_hour"][1]["n"] == 0

    empty_s = report.summary(report.build_table({}, D))
    assert empty_s["net"]["n"] == 0
    assert math.isnan(empty_s["spread_paid_mean"])
    assert empty_s["v"] == [0.0] * 4


def test_a_subset_summary_averages_over_its_own_days() -> None:
    t = report.build_table(BOOK, D)
    keep = np.array([True, False, True, False])
    s = report.summary(report.select_days(t, keep), keep)
    assert s["v"] == [1.0, 0.0, 2.25, 0.0] and s["days"] == 2
    assert s["v_mean"] == pytest.approx((1.0 + 2.25) / 2)  # not over all four days
    full = report.summary(t)
    assert full["days"] == 4 and full["v_mean"] == pytest.approx(0.8125)
    assert [d["n"] for d in full["by_day"]] == [2, 0, 2, 0]
    assert full["by_day"][2]["mean"] == pytest.approx(2.25 / 2)
    none = np.zeros(4, dtype=bool)
    assert math.isnan(report.summary(report.select_days(t, none), none)["v_mean"])
    with pytest.raises(ValueError):
        report.summary(t, np.ones(3, dtype=bool))


def test_max_orders_per_minute() -> None:
    test_orders = orders(
        [
            {"k": 1, "net": 1.0, "entry_send_ms": 1_000, "exit_send_ms": 30_000},
            {"k": 2, "net": 1.0, "entry_send_ms": 59_999, "exit_send_ms": 61_000},
            {"k": 3, "net": None, "entry_send_ms": 60_000},
        ]
    )
    tbl = report.build_table({(D[0], "BTC"): test_orders}, D[:1])
    assert report.max_orders_per_minute(tbl) == 3

    empty_tbl = report.build_table({}, D)
    assert report.max_orders_per_minute(empty_tbl) == 0


def test_lost_orders_count_as_sent_entries_and_have_no_exit() -> None:
    # three lost entries in one minute outnumber a trade whose entry and exit fall in two other minutes
    rows = [
        {"k": 1, "net": None, "entry_send_ms": 120_000},
        {"k": 2, "net": None, "entry_send_ms": 120_001},
        {"k": 3, "net": None, "entry_send_ms": 179_999},
        {"k": 4, "net": 1.0, "entry_send_ms": 240_000, "exit_send_ms": 300_000},
    ]
    assert report.max_orders_per_minute(report.build_table({(D[0], "BTC"): orders(rows)}, D)) == 3
    # three lost entries in three minutes: their missing exits (-1) must not pile up in a minute of their own
    rows = [
        {"k": 1, "net": None, "entry_send_ms": 0},
        {"k": 2, "net": None, "entry_send_ms": 60_000},
        {"k": 3, "net": None, "entry_send_ms": 120_000},
        {"k": 4, "net": 1.0, "entry_send_ms": 240_000, "exit_send_ms": 240_500},
    ]
    assert report.max_orders_per_minute(report.build_table({(D[0], "BTC"): orders(rows)}, D)) == 2


def test_select_days_and_busiest() -> None:
    t = report.build_table(BOOK, D)
    keep = report.without_busiest_days(t, drop=1)
    assert keep.tolist() == [False, True, True, True]
    assert report.without_busiest_days(t, drop=2).tolist() == [False, True, False, True]
    assert report.without_busiest_days(t, drop=4).tolist() == [False] * 4

    sub = report.select_days(t, keep)
    assert sub.day.tolist() == [2, 2]
    assert sub.n_days == 4
    assert sub.signals == -1
    assert report.day_values(sub).tolist() == [0.0, 0.0, 2.25, 0.0]


def test_split_by_median() -> None:
    above, below, med = report.split_by_median([3.0, None, 1.0, 2.0, 2.0])
    assert med == 2.0
    assert above.tolist() == [True, False, False, False, False]
    assert below.tolist() == [False, False, True, True, True]

    above_none, below_none, med_none = report.split_by_median([None, None, None])
    assert math.isnan(med_none)
    assert above_none.tolist() == [False, False, False]
    assert below_none.tolist() == [False, False, False]


def test_imports_stay_inside_the_package() -> None:
    tree = ast.parse(Path(report.__file__).read_text(encoding="utf-8"))
    allowed_modules = {
        "__future__",
        "collections.abc",
        "dataclasses",
        "datetime",
        "math",
        "numpy",
        "typing",
    }
    allowed_f1 = {"fills", "lock", "stats", "trade", "verdict"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name in allowed_modules, alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                for alias in node.names:
                    assert alias.name in allowed_f1, alias.name
            else:
                assert node.module in allowed_modules, node.module
