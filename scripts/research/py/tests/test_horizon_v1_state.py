"""Tests for horizon-v1 data reader and volatility state (rules 1, 3, 4 and 5)."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.v1 import data as data_mod
from horizon.v1 import state as state_mod

_EPOCH_DT = dt.datetime(1970, 1, 1, 0, 0, 0, tzinfo=dt.UTC)


def _day_num(year: int, month: int, day: int) -> int:
    cur = dt.datetime(year, month, day, 0, 0, 0, tzinfo=dt.UTC)
    return int((cur - _EPOCH_DT).total_seconds()) // state_mod.SECONDS_PER_DAY


def _write_jsonl_gz(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8")
    path.write_bytes(gzip.compress(content))


def _make_day_bars_arrays(
    day: int,
    *,
    first_open: float = 100.0,
    r1: float = 0.0,
    r2: float = 0.0,
    volume: float = 10.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    t0 = day * state_mod.MS_PER_DAY
    n = state_mod.BARS_PER_DAY
    t = t0 + np.arange(n, dtype=np.int64) * state_mod.BAR_INTERVAL_MS
    c1 = first_open * math.exp(r1)
    c2 = c1 * math.exp(r2)
    o = np.full(n, c1, dtype=np.float64)
    o[0] = first_open
    c = np.full(n, c2, dtype=np.float64)
    c[0] = c1
    h = np.maximum(o, c) * 1.001
    low = np.minimum(o, c) * 0.999
    v = np.full(n, volume, dtype=np.float64)
    return t, o, h, low, c, v


# ---------------------------------------------------------------------------
# Rule 1: data.py (load_bars, load_settlements, HARD_END_MS, malformed/missing)
# ---------------------------------------------------------------------------


def test_load_bars_sort_dedup_and_extra_keys(tmp_path: Path) -> None:
    p = tmp_path / "perp" / "BTCUSDT" / "5m.jsonl.gz"
    t0 = _day_num(2024, 1, 1) * data_mod.MS_PER_DAY
    rows: list[dict[str, object]] = [
        {"t": t0 + 300_000, "o": 102.0, "h": 103.0, "l": 101.0, "c": 102.5, "v": 5.0, "qv": 500.0, "n": 10},
        {"t": t0, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5, "v": 3.0, "tbv": 1.5, "extra": "ignored"},
        {"t": t0 + 300_000, "o": 999.0, "h": 999.0, "l": 999.0, "c": 999.0, "v": 999.0},
    ]
    _write_jsonl_gz(p, rows)

    bars = data_mod.load_bars(p)
    assert len(bars) == 2
    assert bars.t.dtype == np.int64
    assert bars.o.dtype == np.float64
    assert list(bars.t) == [t0, t0 + 300_000]
    # Duplicate t keeps first occurrence in file order.
    assert list(bars.o) == [100.0, 102.0]
    assert list(bars.c) == [100.5, 102.5]
    assert list(bars.v) == [3.0, 5.0]


def test_load_bars_empty_file(tmp_path: Path) -> None:
    p = tmp_path / "empty.jsonl.gz"
    p.write_bytes(gzip.compress(b""))
    bars = data_mod.load_bars(p)
    assert len(bars) == 0


def test_load_bars_missing_and_malformed(tmp_path: Path) -> None:
    with pytest.raises(data_mod.DataError, match="missing"):
        data_mod.load_bars(tmp_path / "does_not_exist.jsonl.gz")

    bad_gz = tmp_path / "bad.jsonl.gz"
    bad_gz.write_bytes(b"not-gzip")
    with pytest.raises(data_mod.DataError):
        data_mod.load_bars(bad_gz)

    bad_json = tmp_path / "bad_json.jsonl.gz"
    bad_json.write_bytes(gzip.compress(b"{broken\n"))
    with pytest.raises(data_mod.DataError):
        data_mod.load_bars(bad_json)

    nan_json = tmp_path / "nan_json.jsonl.gz"
    nan_json.write_bytes(gzip.compress(b'{"t": 1000, "o": NaN, "h": 1, "l": 1, "c": 1, "v": 1}\n'))
    with pytest.raises(data_mod.DataError):
        data_mod.load_bars(nan_json)

    missing_key = tmp_path / "missing_key.jsonl.gz"
    _write_jsonl_gz(missing_key, [{"t": 1000, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0}])
    with pytest.raises(data_mod.DataError, match="missing key"):
        data_mod.load_bars(missing_key)

    bool_field = tmp_path / "bool_field.jsonl.gz"
    _write_jsonl_gz(bool_field, [{"t": True, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0}])
    with pytest.raises(data_mod.DataError):
        data_mod.load_bars(bool_field)


def test_load_bars_hard_guard_boundary(tmp_path: Path) -> None:
    hard_ms = int(dt.datetime(2026, 7, 1, 0, 0, 0, tzinfo=dt.UTC).timestamp() * 1000)
    assert data_mod.HARD_END_MS == hard_ms

    ok_path = tmp_path / "ok.jsonl.gz"
    _write_jsonl_gz(ok_path, [{"t": hard_ms - 1, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0}])
    bars = data_mod.load_bars(ok_path)
    assert len(bars) == 1
    assert bars.t[0] == hard_ms - 1

    at_guard = tmp_path / "at_guard.jsonl.gz"
    _write_jsonl_gz(at_guard, [{"t": hard_ms, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0}])
    with pytest.raises(data_mod.DataError, match="hard guard"):
        data_mod.load_bars(at_guard)

    after_guard = tmp_path / "after_guard.jsonl.gz"
    _write_jsonl_gz(after_guard, [{"t": hard_ms + 300_000, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0}])
    with pytest.raises(data_mod.DataError, match="hard guard"):
        data_mod.load_bars(after_guard)


def test_load_settlements_roundtrip_and_guards(tmp_path: Path) -> None:
    p = tmp_path / "funding" / "BTCUSDT" / "settlements.jsonl.gz"
    t0 = _day_num(2024, 1, 1) * data_mod.MS_PER_DAY
    _write_jsonl_gz(
        p,
        [
            {"t": t0 + 28_800_000, "rate": 0.0002, "intervalHours": None, "extra": 1},
            {"t": t0, "rate": 0.0001, "intervalHours": 8},
            {"t": t0 + 28_800_000, "rate": 0.9999, "intervalHours": 4},
        ],
    )
    sett = data_mod.load_settlements(p)
    assert len(sett) == 2
    assert list(sett.t) == [t0, t0 + 28_800_000]
    assert list(sett.rate) == [0.0001, 0.0002]
    assert sett.interval_hours[0] == 8.0
    assert math.isnan(sett.interval_hours[1])

    with pytest.raises(data_mod.DataError):
        data_mod.load_settlements(tmp_path / "missing_sett.jsonl.gz")

    bad_sett = tmp_path / "bad_sett.jsonl.gz"
    _write_jsonl_gz(bad_sett, [{"t": data_mod.HARD_END_MS, "rate": 0.0001, "intervalHours": 8}])
    with pytest.raises(data_mod.DataError, match="hard guard"):
        data_mod.load_settlements(bad_sett)


# ---------------------------------------------------------------------------
# Rule 4a: day_rv
# ---------------------------------------------------------------------------


def test_day_rv_exact_hand_computed() -> None:
    d = 19_000
    t, o, h, low, c, v = _make_day_bars_arrays(d, first_open=100.0, r1=0.01, r2=-0.02, volume=5.0)
    bars = data_mod.Bars(t=t, o=o, h=h, l=low, c=c, v=v)
    rv = state_mod.day_rv(bars)
    expected = 0.01**2 + (-0.02) ** 2
    assert set(rv.keys()) == {d}
    assert rv[d] == pytest.approx(expected, rel=1e-12, abs=1e-15)


def test_day_rv_unsorted_and_duplicate_t_keeps_first() -> None:
    d = 19_000
    t, o, h, low, c, v = _make_day_bars_arrays(d, first_open=100.0, r1=0.03, r2=0.0, volume=2.0)
    # Prepend a reversed order and append a conflicting duplicate for bar 0.
    t_dup = np.concatenate([t[::-1], [t[0]]])
    o_dup = np.concatenate([o[::-1], [100.0]])
    h_dup = np.concatenate([h[::-1], [200.0]])
    l_dup = np.concatenate([low[::-1], [50.0]])
    c_dup = np.concatenate([c[::-1], [999.0]])
    v_dup = np.concatenate([v[::-1], [1.0]])

    rv = state_mod.day_rv(data_mod.Bars(t=t_dup, o=o_dup, h=h_dup, l=l_dup, c=c_dup, v=v_dup))
    assert rv[d] == pytest.approx(0.03**2, rel=1e-12, abs=1e-15)


def test_day_rv_rejects_invalid_days() -> None:
    valid_day = 19_000
    vt, vo, vh, vl, vc, vv = _make_day_bars_arrays(valid_day, r1=0.01)

    # 1. Missing bar (287 bars, e.g. listing day)
    t1, o1, h1, l1, c1, v1 = _make_day_bars_arrays(19_001, r1=0.01)
    # 2. Zero volume on one bar
    t2, o2, h2, l2, c2, v2 = _make_day_bars_arrays(19_002, r1=0.01)
    v2[10] = 0.0
    # 3. Non-positive price on one bar
    t3, o3, h3, l3, c3, v3 = _make_day_bars_arrays(19_003, r1=0.01)
    l3[5] = 0.0
    # 4. NaN close on one bar
    t4, o4, h4, l4, c4, v4 = _make_day_bars_arrays(19_004, r1=0.01)
    c4[20] = float("nan")
    # 5. Off-grid timestamp (288 bars, but one shifted by 1000 ms)
    t5, o5, h5, l5, c5, v5 = _make_day_bars_arrays(19_005, r1=0.01)
    t5[100] += 1000
    # 6. Extra unique bar (289 bars)
    t6, o6, h6, l6, c6, v6 = _make_day_bars_arrays(19_006, r1=0.01)

    bars = data_mod.Bars(
        t=np.concatenate([vt, t1[1:], t2, t3, t4, t5, t6, [t6[0] + 1000]]),
        o=np.concatenate([vo, o1[1:], o2, o3, o4, o5, o6, [100.0]]),
        h=np.concatenate([vh, h1[1:], h2, h3, h4, h5, h6, [100.0]]),
        l=np.concatenate([vl, l1[1:], l2, l3, l4, l5, l6, [100.0]]),
        c=np.concatenate([vc, c1[1:], c2, c3, c4, c5, c6, [100.0]]),
        v=np.concatenate([vv, v1[1:], v2, v3, v4, v5, v6, [1.0]]),
    )
    rv = state_mod.day_rv(bars)
    assert set(rv.keys()) == {valid_day}


# ---------------------------------------------------------------------------
# Rules 4b, 4c, 4d: coin_forecasts
# ---------------------------------------------------------------------------


def test_coin_forecasts_component_boundaries_week_and_month() -> None:
    # Build > 220 valid days up to 2024-08-01 so the 2024-08 refit has >= 180 training days.
    start = _day_num(2023, 12, 1)
    aug1 = _day_num(2024, 8, 1)
    rv = {d: 0.001 for d in range(start, aug1)}

    # Test days inside 2024-08 (after refit R = 2024-08-01):
    # The days from aug1 on are added by the loop below, which leaves out three of them:
    # aug1 + 10 so that aug1 + 11 has no PREV = RV(D - 1),
    d_prev_miss = aug1 + 11
    # and two days in [d_week_5 - 7, d_week_5 - 1] (neither is d_week_5 - 1), so only 5 of 7 remain.
    d_week_5 = aug1 + 20
    sep1 = _day_num(2024, 9, 1)
    for d in range(aug1, sep1 + 30):
        if d not in (d_prev_miss - 1, d_week_5 - 3, d_week_5 - 4):
            rv[d] = 0.001
    # A day in 2024-09 with exactly 6 of 7 in the week (1 missing, not D - 1) is valid.
    d_week_6 = sep1 + 10
    del rv[d_week_6 - 5]

    # In 2024-10, create a day with 25 of 30 in month (fails) and another with 26 of 30 (passes).
    oct1 = _day_num(2024, 10, 1)
    for d in range(sep1 + 30, oct1 + 60):
        rv[d] = 0.001
    d_month_25 = oct1 + 15
    for offset in (10, 12, 14, 16, 18):
        del rv[d_month_25 - offset]
    # Also test 26 of 30 in 2024-11: remove 4 days from [D - 30, D - 8] so week still has 7/7.
    nov1 = _day_num(2024, 11, 1)
    for d in range(oct1 + 60, nov1 + 20):
        rv[d] = 0.001
    d_month_26 = nov1 + 10
    for offset in (10, 12, 14, 16):
        del rv[d_month_26 - offset]

    fc = state_mod.coin_forecasts(rv)
    assert d_prev_miss not in fc
    assert d_week_5 not in fc
    assert d_week_6 in fc
    assert d_month_25 not in fc
    assert d_month_26 in fc


def test_coin_forecasts_min_180_and_strict_refit_cutoff() -> None:
    # Target refit R = 2024-03-01.
    r_day = _day_num(2024, 3, 1)
    # Rule 4b needs 26 valid RV days in the month window, so x(D) exists from first_x = first_rv + 26.
    # Want x(D) & RV(D) on exactly 179 days strictly before R - 1: [r_day - 180, r_day - 2],
    # plus RV(r_day - 1) present so (r_day - 1) would be the 180th if T(D)+24h <= R were used.
    first_x = r_day - 180
    first_rv = first_x - state_mod.MONTH_MIN_DAYS
    rv_179 = {d: 0.002 for d in range(first_rv, r_day)}  # includes r_day - 1; train_days = 179
    fc_179 = state_mod.coin_forecasts(rv_179)
    assert r_day not in fc_179

    # Add 1 earlier day so train_days in [first_x - 1, r_day - 2] == 180.
    rv_180 = {d: 0.002 for d in range(first_rv - 1, r_day)}
    fc_180 = state_mod.coin_forecasts(rv_180)
    assert r_day in fc_180
    assert fc_180[r_day] == pytest.approx(0.002, rel=1e-9)


def test_coin_forecasts_24_month_lookback_boundary() -> None:
    # Target refit R = 2024-03-01 -> lookback starts at 2022-03-01 (inclusive).
    r_day = _day_num(2024, 3, 1)
    lb_day = _day_num(2022, 3, 1)
    # Rule 4b needs 26 valid RV days in the month window, so x(D) exists from the 27th day of a block on
    # (the 26 days before D plus D itself). x(2022-02-28) exists but lies before the lookback start.
    warmup = state_mod.MONTH_MIN_DAYS
    rv = {d: 0.001 for d in range(lb_day - 1 - warmup, lb_day)}
    # A block with 26 warmup days + 179 training days, far from lb_day so no window reaches back to it.
    block_start = lb_day + 40
    for d in range(block_start, block_start + warmup + 179):
        rv[d] = 0.001
    # The last 26 RV days [r_day - 26, r_day - 1] give x(r_day) at 2024-03-01 but x(D) for no
    # earlier day (D = r_day - 1 would need 26 valid days in [D - 30, D - 1], it has 25), so no
    # training day is added before r_day - 1.
    for d in range(r_day - warmup, r_day):
        rv[d] = 0.001

    # 179 training days inside [2022-03-01, 2024-02-28] (+ 2022-02-28 excluded) -> no fit.
    fc_out = state_mod.coin_forecasts(rv)
    assert r_day not in fc_out

    # Adding 2022-03-01 (exact R - 24 calendar months boundary) gives 180 training days -> fit succeeds.
    rv[lb_day] = 0.001
    fc_in = state_mod.coin_forecasts(rv)
    assert r_day in fc_in


def test_coin_forecasts_ols_s2_floor_and_never_recomputed() -> None:
    # Zero RV uses LOG_FLOOR = 1e-12 cleanly without NaN.
    start = _day_num(2023, 1, 1)
    r1 = _day_num(2023, 8, 1)
    rv_zero = {d: 0.0 for d in range(start, r1 + 5)}
    fc_zero = state_mod.coin_forecasts(rv_zero)
    assert fc_zero[r1] == pytest.approx(state_mod.LOG_FLOOR, rel=1e-9)

    # Varying RV across two refit months (2023-08 and 2023-09) with s2 > 0.
    r2 = _day_num(2023, 9, 1)
    r3 = _day_num(2023, 10, 1)
    rv = {d: 0.001 * (1.2 + 0.5 * math.sin(d * 0.7)) for d in range(start, r3)}
    fc = state_mod.coin_forecasts(rv)

    # Verify 2023-08 forecast matches lstsq + s2 / 2 on the training days of rule 4c: x(D) exists from
    # start + 26 (rule 4b: week needs 6 of 7, month needs 26 of 30, the mean is over the valid days), and
    # T(D) + 24 h must be strictly before R = 2023-08-01, so the last training day is r1 - 2.
    train_days = [d for d in range(start + state_mod.MONTH_MIN_DAYS, r1 - 1)]
    assert len(train_days) >= state_mod.MIN_TRAIN_DAYS
    x_rows = []
    y_vals = []
    for d in train_days:
        w = sum(rv[j] for j in range(d - 7, d)) / 7.0
        month_vals = [rv[j] for j in range(d - 30, d) if j in rv]
        m = sum(month_vals) / len(month_vals)
        x_rows.append([1.0, math.log(rv[d - 1]), math.log(w), math.log(m)])
        y_vals.append(math.log(rv[d]))
    x_mat = np.array(x_rows, dtype=np.float64)
    y_vec = np.array(y_vals, dtype=np.float64)
    beta, _, _, _ = np.linalg.lstsq(x_mat, y_vec, rcond=None)
    resid = y_vec - x_mat @ beta
    s2 = float(np.dot(resid, resid)) / (len(train_days) - 4)
    assert s2 > 0.0

    w_r1 = sum(rv[j] for j in range(r1 - 7, r1)) / 7.0
    m_r1 = sum(rv[j] for j in range(r1 - 30, r1)) / 30.0
    x_r1 = np.array([1.0, math.log(rv[r1 - 1]), math.log(w_r1), math.log(m_r1)], dtype=np.float64)
    expected_fc_r1 = math.exp(float(np.dot(x_r1, beta)) + s2 / 2.0)
    assert fc[r1] == pytest.approx(expected_fc_r1, rel=1e-12)
    assert fc[r1] > math.exp(float(np.dot(x_r1, beta)))

    # Rule 4d: changing data in 2023-09+ never recomputes 2023-08 forecasts.
    rv_perturbed = dict(rv)
    for d in range(r2, r3):
        rv_perturbed[d] = 0.05
    fc_perturbed = state_mod.coin_forecasts(rv_perturbed)
    for d in range(r1, r2):
        assert fc_perturbed[d] == fc[d]


# ---------------------------------------------------------------------------
# Rule 5a: coin_ranks
# ---------------------------------------------------------------------------


def test_coin_ranks_365_window_330_min_and_strict_lt() -> None:
    # First forecast at day 1000.
    fc: dict[int, float] = {}
    # Put 329 forecasts inside [1000, 1364] (100 at 1.0, 100 at 2.0, 129 at 3.0).
    for i in range(100):
        fc[1000 + i] = 1.0
    for i in range(100):
        fc[1100 + i] = 2.0
    for i in range(129):
        fc[1200 + i] = 3.0
    fc[1364] = 5.0
    fc[1365] = 2.0

    # At day 1364: D - 365 = 999 < 1000 (first_forecast_day) -> no rank.
    # At day 1365: window [1000, 1364] has 330 forecasts (329 + day 1364!).
    # Wait: let's test 329 first by removing day 1364.
    fc_329 = {k: v for k, v in fc.items() if k != 1364}
    ranks_329 = state_mod.coin_ranks(fc_329)
    assert 1365 not in ranks_329

    # Now with 330 forecasts (day 1364 = 5.0 included), D = 1365 has f = 2.0:
    # Strictly < 2.0: only the 100 values of 1.0 (the 100 ties at 2.0 do NOT count).
    ranks_330 = state_mod.coin_ranks(fc)
    assert 1364 not in ranks_330
    assert ranks_330[1365] == pytest.approx(100 / 330, rel=1e-12)

    # Check ties at minimum (0 / 330) and above maximum (330 / 330).
    fc_low = dict(fc)
    fc_low[1365] = 1.0
    assert state_mod.coin_ranks(fc_low)[1365] == 0.0

    fc_high = dict(fc)
    fc_high[1365] = 6.0
    assert state_mod.coin_ranks(fc_high)[1365] == 1.0


# ---------------------------------------------------------------------------
# Rule 5b: median_reading
# ---------------------------------------------------------------------------


def test_median_reading_k7_k8_k9_k10() -> None:
    coins = [f"C{i}" for i in range(10)]
    ranks_by_coin: dict[str, dict[int, float]] = {c: {} for c in coins}

    # Day 1: k = 7 -> absent
    for i in range(7):
        ranks_by_coin[coins[i]][1] = float(i) / 10.0

    # Day 2: k = 8 -> (v_4 + v_5)/2 = (0.4 + 0.6)/2 = 0.5
    vals_8 = [0.9, 0.2, 0.8, 0.1, 0.6, 0.3, 0.7, 0.4]
    for i, val in enumerate(vals_8):
        ranks_by_coin[coins[i]][2] = val

    # Day 3: k = 9 -> v_5 = 0.5
    vals_9 = [0.9, 0.2, 0.8, 0.1, 0.6, 0.3, 0.7, 0.4, 0.5]
    for i, val in enumerate(vals_9):
        ranks_by_coin[coins[i]][3] = val

    # Day 4: k = 10 -> (v_5 + v_6)/2 = (0.4 + 0.8)/2 = 0.6
    vals_10 = [0.0, 0.1, 0.2, 0.3, 0.4, 0.8, 0.85, 0.9, 0.95, 1.0]
    for i, val in enumerate(vals_10):
        ranks_by_coin[coins[i]][4] = val

    readings = state_mod.median_reading(ranks_by_coin)
    assert 1 not in readings
    assert readings[2] == pytest.approx(0.5, rel=1e-12)
    assert readings[3] == pytest.approx(0.5, rel=1e-12)
    assert readings[4] == pytest.approx(0.6, rel=1e-12)


# ---------------------------------------------------------------------------
# Rule 5c: judge_first and JUDGE_LAST_DAY
# ---------------------------------------------------------------------------


def test_judge_last_day_and_judge_first() -> None:
    assert state_mod.JUDGE_LAST_DAY == _day_num(2026, 6, 29)

    coins = [f"C{i}" for i in range(10)]
    ranks: dict[str, dict[int, float]] = {c: {501: 0.5, 502: 0.6} for c in coins}
    # Day 500 has only 9 coins.
    for c in coins[:9]:
        ranks[c][500] = 0.4
    assert state_mod.judge_first(ranks) == 501

    # No common day -> raises ValueError.
    no_common = {c: {i: 0.5} for i, c in enumerate(coins)}
    with pytest.raises(ValueError):
        state_mod.judge_first(no_common)

    # Fewer than 10 coins -> raises ValueError.
    with pytest.raises(ValueError):
        state_mod.judge_first({c: {100: 0.5} for c in coins[:9]})


def test_judge_first_exact_signal_coins_checks_the_ten_names() -> None:
    names = list(data_mod.SIGNAL_COINS)
    day = {501: 0.5, 502: 0.6}
    exact = {c: dict(day) for c in names}
    assert state_mod.judge_first(exact, exact_signal_coins=True) == 501
    # Nine names, eleven names, and ten names with one other name are refused with the flag.
    with pytest.raises(ValueError):
        state_mod.judge_first({c: dict(day) for c in names[:9]}, exact_signal_coins=True)
    with pytest.raises(ValueError):
        state_mod.judge_first({**exact, "XYZUSDT": dict(day)}, exact_signal_coins=True)
    swapped = {c: dict(day) for c in names[:9]} | {"XYZUSDT": dict(day)}
    with pytest.raises(ValueError, match="signal coins"):
        state_mod.judge_first(swapped, exact_signal_coins=True)
    # The default keeps counting only: ten other names are accepted as before.
    assert state_mod.judge_first(swapped) == 501


# ---------------------------------------------------------------------------
# Rules 5d & 5e: state_series and spells
# ---------------------------------------------------------------------------


def test_state_series_initial_thresholds() -> None:
    assert state_mod.state_series({10: 0.799999}, 10, 10) == {10: 0}
    assert state_mod.state_series({10: 0.80}, 10, 10) == {10: 1}


def test_state_series_dwell_hysteresis_and_missing_readings() -> None:
    readings: dict[int, float] = {
        100: 0.50,  # NORMAL, run_start = 100
        101: 0.95,  # dwell 1 < 5 -> NORMAL
        102: 0.95,  # dwell 2 < 5 -> NORMAL
        103: 0.95,  # dwell 3 < 5 -> NORMAL
        104: 0.95,  # dwell 4 < 5 -> NORMAL (5th day of NORMAL)
        105: 0.80,  # dwell 5 >= 5 and m >= 0.80 -> HIGH, run_start = 105
        106: 0.10,  # dwell 1 < 5 -> HIGH
        107: 0.10,  # dwell 2 < 5 -> HIGH
        108: 0.10,  # dwell 3 < 5 -> HIGH
        109: 0.10,  # dwell 4 < 5 -> HIGH (5th day of HIGH)
        110: 0.60,  # dwell 5 >= 5, but 0.60 is NOT < 0.60 -> stays HIGH
        # 111 missing reading -> keeps HIGH
        112: 0.5999,  # dwell 7 >= 5 and m < 0.60 -> NORMAL, run_start = 112
        113: 0.90,  # dwell 1 < 5 -> NORMAL
        114: 0.90,  # dwell 2 < 5 -> NORMAL
        115: 0.90,  # dwell 3 < 5 -> NORMAL
        116: 0.90,  # dwell 4 < 5 -> NORMAL (cut by end of span)
    }
    states = state_mod.state_series(readings, 100, 116)
    expected = {
        100: 0,
        101: 0,
        102: 0,
        103: 0,
        104: 0,
        105: 1,
        106: 1,
        107: 1,
        108: 1,
        109: 1,
        110: 1,
        111: 1,
        112: 0,
        113: 0,
        114: 0,
        115: 0,
        116: 0,
    }
    assert states == expected
    assert state_mod.spells(states) == [(105, 7)]


def test_state_series_missing_reading_after_dwell_and_short_end_run() -> None:
    readings = {
        0: 0.20,
        1: 0.20,
        2: 0.20,
        3: 0.20,
        4: 0.20,
        # Day 5 missing -> holds NORMAL
        6: 0.80,  # switches to HIGH on day 6
        7: 0.85,  # cut by end of span -> HIGH spell of length 2
    }
    states = state_mod.state_series(readings, 0, 7)
    assert states == {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 1, 7: 1}
    assert state_mod.spells(states) == [(6, 2)]

    with pytest.raises(ValueError):
        state_mod.state_series(readings, 10, 9)


def test_spells_separate_runs_and_empty() -> None:
    assert state_mod.spells({}) == []
    assert state_mod.spells({1: 0, 2: 0, 3: 0}) == []
    states = {
        10: 1,
        11: 1,
        12: 1,
        13: 1,
        14: 1,
        15: 0,
        16: 1,
        17: 1,
        18: 1,
        19: 1,
        20: 1,
        21: 1,
    }
    assert state_mod.spells(states) == [(10, 5), (16, 6)]
    assert state_mod.spells({1: 1, 2: 1, 4: 1}) == [(1, 2), (4, 1)]


# ---------------------------------------------------------------------------
# End-to-end synthetic pipeline
# ---------------------------------------------------------------------------


def test_end_to_end_synthetic_pipeline(tmp_path: Path) -> None:
    # Part 1: load_bars -> day_rv on a gzipped synthetic 5m file.
    d0 = _day_num(2024, 1, 1)
    t, o, h, low, c, v = _make_day_bars_arrays(d0, first_open=100.0, r1=0.02, r2=-0.01, volume=5.0)
    bar_rows = [
        {"t": int(t[i]), "o": float(o[i]), "h": float(h[i]), "l": float(low[i]), "c": float(c[i]), "v": float(v[i])}
        for i in range(len(t))
    ]
    gz_path = tmp_path / "perp" / "BTCUSDT" / "5m.jsonl.gz"
    _write_jsonl_gz(gz_path, bar_rows)
    loaded = data_mod.load_bars(gz_path)
    rv_loaded = state_mod.day_rv(loaded)
    assert rv_loaded[d0] == pytest.approx(0.02**2 + (-0.01) ** 2, rel=1e-12)

    # Part 2: full 10-coin pipeline from synthetic Bars -> spells.
    start = _day_num(2023, 1, 1)
    n_days = 620
    ranks_by_coin: dict[str, dict[int, float]] = {}
    # Persistent log-volatility (AR(1), a market factor plus a coin factor) with a level shift in the last
    # 40 days. A deterministic sine would make the HAR regressors collinear and the fitted slopes huge, so
    # the forecast would fall on a spike. The generator is seeded, so the series is the same on every run.
    rng = np.random.default_rng(20261201)
    common = np.zeros(n_days)
    for k in range(1, n_days):
        common[k] = 0.9 * common[k - 1] + 0.15 * rng.standard_normal()
    for idx, coin in enumerate(data_mod.SIGNAL_COINS):
        own = np.zeros(n_days)
        for k in range(1, n_days):
            own[k] = 0.9 * own[k - 1] + 0.05 * rng.standard_normal()
        log_amp = math.log(0.005 + 0.0005 * idx) + common + own
        log_amp[n_days - 40 :] += 1.2
        t_parts, o_parts, h_parts, l_parts, c_parts, v_parts = [], [], [], [], [], []
        for offset in range(n_days):
            d = start + offset
            amp = math.exp(float(log_amp[offset]))
            dt_a, do_a, dh_a, dl_a, dc_a, dv_a = _make_day_bars_arrays(d, r1=amp, r2=-0.5 * amp)
            t_parts.append(dt_a)
            o_parts.append(do_a)
            h_parts.append(dh_a)
            l_parts.append(dl_a)
            c_parts.append(dc_a)
            v_parts.append(dv_a)
        bars = data_mod.Bars(
            t=np.concatenate(t_parts),
            o=np.concatenate(o_parts),
            h=np.concatenate(h_parts),
            l=np.concatenate(l_parts),
            c=np.concatenate(c_parts),
            v=np.concatenate(v_parts),
        )
        rv = state_mod.day_rv(bars)
        fc = state_mod.coin_forecasts(rv)
        ranks_by_coin[coin] = state_mod.coin_ranks(fc)

    readings = state_mod.median_reading(ranks_by_coin)
    first = state_mod.judge_first(ranks_by_coin)
    last = max(readings)
    assert last >= first + 10
    states = state_mod.state_series(readings, first, last)
    assert set(states.keys()) == set(range(first, last + 1))
    assert all(val in (0, 1) for val in states.values())
    found_spells = state_mod.spells(states)
    assert len(found_spells) >= 1
    assert all(length >= 1 and start_d >= first for start_d, length in found_spells)
    # The level shift lifts the median rank above 0.80 near the end, and the state is HIGH from there.
    assert states[last] == state_mod.STATE_HIGH
    assert max(readings[d] for d in range(last - 30, last + 1)) >= state_mod.HIGH_ENTER_THRESHOLD


# ---------------------------------------------------------------------------
# Rule 4d: absent forecasts and fit diagnostics
# ---------------------------------------------------------------------------


def test_forecast_value_overflow_and_underflow_are_absent_without_error() -> None:
    x_row = (1.0, 0.0, 0.0, 0.0)
    ok = state_mod._forecast_value(x_row, np.array([1.0, 0.0, 0.0, 0.0]), 0.0)
    assert ok == pytest.approx(math.e, rel=1e-15)
    # Exponent 709.78 is the first that overflows math.exp.
    assert state_mod._forecast_value(x_row, np.array([709.0, 0.0, 0.0, 0.0]), 0.0) is not None
    assert state_mod._forecast_value(x_row, np.array([710.0, 0.0, 0.0, 0.0]), 0.0) is None
    assert state_mod._forecast_value(x_row, np.array([1.0, 0.0, 0.0, 0.0]), 1500.0) is None
    # Underflow gives 0.0, which is not above zero.
    assert state_mod._forecast_value(x_row, np.array([-800.0, 0.0, 0.0, 0.0]), 0.0) is None
    # Not finite exponents.
    assert state_mod._forecast_value(x_row, np.array([float("nan"), 0.0, 0.0, 0.0]), 0.0) is None
    assert state_mod._forecast_value(x_row, np.array([float("inf"), 0.0, 0.0, 0.0]), 0.0) is None
    assert state_mod._forecast_value(x_row, np.array([-float("inf"), 0.0, 0.0, 0.0]), 0.0) is None


def test_coin_forecasts_overflow_gives_no_forecast_and_counts_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    d0 = _day_num(2022, 1, 1)
    rv = {d0 + i: 1e100 for i in range(500)}

    def fake_lstsq(a: np.ndarray, b: np.ndarray, rcond: object = None) -> tuple[np.ndarray, None, None, None]:
        return np.array([0.0, 4.0, 0.0, 0.0]), None, None, None

    monkeypatch.setattr(np.linalg, "lstsq", fake_lstsq)
    forecasts, diag = state_mod.coin_forecasts_with_diagnostics(rv)
    assert forecasts == {}
    assert state_mod.coin_forecasts(rv) == {}
    assert len(diag.refits) > 0
    assert diag.n_forecasts_above_100x_median == 0
    x_days = set(state_mod._build_components(rv))
    for refit in diag.refits:
        assert refit.min_forecast is None
        assert refit.max_forecast is None
        assert refit.n_absent_forecasts > 0
    # Every x day on or after the first refit is absent: the counts add up exactly.
    assert sum(r.n_absent_forecasts for r in diag.refits) == len([d for d in x_days if d >= diag.refits[0].refit_day])


def _seeded_rv(n_days: int, seed: int, first_day: int) -> dict[int, float]:
    gen = np.random.default_rng(seed)
    return {first_day + i: float(math.exp(gen.normal(-8.0, 0.6))) for i in range(n_days)}


def test_coin_forecasts_diagnostics_on_small_synthetic_coin() -> None:
    d0 = _day_num(2022, 1, 1)
    rv = _seeded_rv(500, 11, d0)
    forecasts, diag = state_mod.coin_forecasts_with_diagnostics(rv)

    # The wrapper keeps coin_forecasts's return type and value.
    assert state_mod.coin_forecasts(rv) == forecasts
    assert len(forecasts) > 0
    assert len(diag.refits) > 0
    assert diag.n_forecasts_above_100x_median == 0

    refit_days = [r.refit_day for r in diag.refits]
    assert refit_days == sorted(refit_days)
    for i, refit in enumerate(diag.refits):
        # x(D) exists from d0 + 26 on (26 of the 30 month days present), and a training day D needs
        # (D + 1) * MS < R * MS, so the training days are d0 + 26 to R - 2.
        assert refit.n_train_days == refit.refit_day - d0 - 27
        assert refit.n_train_days >= state_mod.MIN_TRAIN_DAYS
        assert math.isfinite(refit.condition_number)
        assert refit.condition_number >= 1.0
        assert len(refit.beta) == 4
        assert refit.s2 > 0.0
        assert refit.n_absent_forecasts == 0
        assert refit.min_forecast is not None and refit.max_forecast is not None
        assert 0.0 < refit.min_forecast <= refit.max_forecast
        next_refit = diag.refits[i + 1].refit_day if i + 1 < len(diag.refits) else max(forecasts) + 1
        in_month = [v for d, v in forecasts.items() if refit.refit_day <= d < next_refit]
        assert len(in_month) > 0
        assert refit.min_forecast == min(in_month)
        assert refit.max_forecast == max(in_month)


def test_coin_forecasts_counts_absent_and_outsized_forecasts(monkeypatch: pytest.MonkeyPatch) -> None:
    d0 = _day_num(2022, 1, 1)
    rv = _seeded_rv(500, 12, d0)
    calls = {"n": 0}

    def fake_forecast(x_row: tuple[float, float, float, float], beta: np.ndarray, s2: float) -> float | None:
        calls["n"] += 1
        i = calls["n"]
        if i in (100, 101, 102):
            return 1000.0
        if i == 103:
            return 100.0  # exactly 100 times the median: not above it
        if i == 104:
            return None
        return 1.0

    monkeypatch.setattr(state_mod, "_forecast_value", fake_forecast)
    forecasts, diag = state_mod.coin_forecasts_with_diagnostics(rv)
    assert diag.n_forecasts_above_100x_median == 3
    assert sum(r.n_absent_forecasts for r in diag.refits) == 1
    assert len(forecasts) == calls["n"] - 1
    month_with_absent = [r for r in diag.refits if r.n_absent_forecasts == 1]
    assert len(month_with_absent) == 1


# ---------------------------------------------------------------------------
# Rule 5f: flag_ranks, flag_series
# ---------------------------------------------------------------------------


def _rv_for_rank_case() -> dict[int, float]:
    # D = 400, RV(D - 1) = rv[399] = 5.0. The 365 window values are rv[34..398].
    rv: dict[int, float] = {}
    for j in range(34, 399):
        k = j - 34
        if k < 100:
            rv[j] = 5.0  # ties with RV(D - 1): not counted (strict)
        elif k < 200:
            rv[j] = 1.0  # below: counted
        else:
            rv[j] = 9.0  # above
    rv[399] = 5.0
    return rv


def test_flag_ranks_hand_computed_with_strict_tie() -> None:
    rv = _rv_for_rank_case()
    ranks = state_mod.flag_ranks(rv)
    assert ranks[400] == pytest.approx(100 / 365, rel=1e-15)
    # Window values exist from day 34: D = 364 has 329 of them, D = 365 has 330.
    assert 364 not in ranks
    assert 365 in ranks
    assert 401 not in ranks  # RV(400) is absent


def test_flag_ranks_329_versus_330_present_values() -> None:
    rv = _rv_for_rank_case()
    # 365 window values rv[34..398]: drop 35 of them (all 9.0 ones) leaves 330.
    dropped_35 = {d: v for d, v in rv.items() if not (34 + 200 <= d < 34 + 235)}
    ranks_330 = state_mod.flag_ranks(dropped_35)
    assert ranks_330[400] == pytest.approx(100 / 330, rel=1e-15)
    dropped_36 = {d: v for d, v in rv.items() if not (34 + 200 <= d < 34 + 236)}
    assert 400 not in state_mod.flag_ranks(dropped_36)


def test_flag_ranks_missing_previous_day_and_causality() -> None:
    rv = _rv_for_rank_case()
    without_prev = {d: v for d, v in rv.items() if d != 399}
    assert 400 not in state_mod.flag_ranks(without_prev)

    base = state_mod.flag_ranks(rv)[400]
    changed = dict(rv)
    changed[400] = 1e9
    for d in range(401, 420):
        changed[d] = 1e-9
    assert state_mod.flag_ranks(changed)[400] == base
    # RV(400) feeds u(401) and later days only.
    assert 401 in state_mod.flag_ranks(changed)


def test_flag_series_thresholds_missing_reading_and_one_day_runs() -> None:
    assert state_mod.FLAG_THRESHOLD == 0.80
    series = state_mod.flag_series({10: 0.80, 11: 0.7999999, 12: 0.80, 13: 0.0}, 10, 13)
    assert series == {10: 1, 11: 0, 12: 1, 13: 0}  # one-day HIGH runs are possible, no dwell

    # A day without a reading keeps the state of the day before, including HIGH and NORMAL.
    kept = state_mod.flag_series({10: 0.9, 12: 0.1, 14: 0.95}, 10, 15)
    assert kept == {10: 1, 11: 1, 12: 0, 13: 0, 14: 1, 15: 1}

    with pytest.raises(ValueError):
        state_mod.flag_series({11: 0.9}, 10, 12)
    with pytest.raises(ValueError):
        state_mod.flag_series({10: 0.9}, 12, 10)


def _slow_flag_u(rv: dict[int, float], d: int) -> float | None:
    """Literal rule 5f: u(D) = #(j in D-365..D-1 with RV(j-1) < RV(D-1)) / #(j in that range with RV(j-1))."""
    if (d - 1) not in rv:
        return None
    present = 0
    below = 0
    for j in range(d - 365, d):
        if (j - 1) in rv:
            present += 1
            if rv[j - 1] < rv[d - 1]:
                below += 1
    if present < 330:
        return None
    return below / present


def test_flag_ranks_and_series_match_literal_slow_rule_on_ten_seeded_coins() -> None:
    gen = np.random.default_rng(2026)
    n_days = 1250
    coins = [f"C{i}" for i in range(10)]
    rv_by_coin: dict[str, dict[int, float]] = {}
    for idx, coin in enumerate(coins):
        vals = np.exp(gen.normal(-8.0, 0.7, size=n_days))
        # Rounding creates exact ties between days, which the strict rule must not count.
        vals = np.round(vals, 5)
        vals[vals == 0.0] = 1e-5
        missing = set(gen.choice(n_days, size=30, replace=False).tolist())
        if idx >= 7:
            missing |= set(range(900, 925))  # three coins lose D - 1 for 25 days: fewer than 8 ranks then
        rv_by_coin[coin] = {i: float(vals[i]) for i in range(n_days) if i not in missing}

    ranks_by_coin = {c: state_mod.flag_ranks(rv) for c, rv in rv_by_coin.items()}
    for c, rv in rv_by_coin.items():
        expected = {d: u for d in range(n_days + 1) if (u := _slow_flag_u(rv, d)) is not None}
        assert ranks_by_coin[c] == expected

    readings = state_mod.median_reading(ranks_by_coin)
    # Literal rule 5b median.
    slow_readings: dict[int, float] = {}
    for d in range(n_days + 1):
        vals_d = sorted(r[d] for r in ranks_by_coin.values() if d in r)
        k = len(vals_d)
        if k >= 8:
            slow_readings[d] = vals_d[(k + 1) // 2 - 1] if k % 2 == 1 else (vals_d[k // 2 - 1] + vals_d[k // 2]) / 2
    assert readings == slow_readings

    first, last = min(readings), max(readings)
    assert last - first >= 800
    assert any(d not in readings for d in range(first, last + 1))  # the gap exists, so "keeps state" is exercised
    series = state_mod.flag_series(readings, first, last)
    state = 1 if readings[first] >= 0.80 else 0
    for d in range(first, last + 1):
        if d in readings:
            state = 1 if readings[d] >= 0.80 else 0
        assert series[d] == state
    assert set(series.values()) == {0, 1}
