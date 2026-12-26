"""Tests for horizon.st1.searchjudge (steps C and E, draft 10 rules).

All tests draw with seeds in 68100 to 68799 or 68900 to 68999. No test draws with 68800 to 68899.
"""

import math
import re
from fractions import Fraction

import numpy as np
import pytest

import horizon.st1.searchjudge as sj
from horizon.st1.searchjudge import (
    BLOCK_DAYS,
    COSTS_ONLY_EDGE_BP,
    SIDE_BUY,
    SIDE_SELL,
    TRIAL_CHECK_SPEC,
    TRIAL_LOOK_SPEC,
    Grid,
    Ledger,
    _chance_with_starts,
    chance,
    lower_end,
    made_up,
    main,
    mean,
    run_trial,
    step_c,
    step_e,
)

TEST_CHANCE_SEED = 68101
TEST_LOWER_SEED = 68102
TEST_TRIAL_SEED = 68103
DAY_MS = 86_400_000
FACTOR = (10.0 / 1.007) / 10_000.0


def _result_for_multiplier(target_g: float) -> float:
    """Return a float64 trade result in bp whose exact multiplier `1 + FACTOR * r` hits `target_g`."""
    r = (target_g - 1.0) / FACTOR
    for _ in range(20):
        g = 1.0 + FACTOR * r
        if g == target_g:
            break
        if g < target_g:
            r = math.nextafter(r, math.inf)
        else:
            r = math.nextafter(r, -math.inf)
    return r


def _slow_lower_end_with_starts(
    ledger: Ledger,
    n_days: int,
    starts: np.ndarray,
    result: str = "plain",
) -> float | None:
    """Reference loop implementation of section 7 item 2."""
    raw = getattr(ledger, result)
    trades: list[tuple[int, float]] = []
    for i in range(len(raw)):
        val = float(raw[i])
        if result == "excess" and math.isnan(val):
            continue
        trades.append((int(ledger.day[i]), val))
    if not trades:
        return None

    row_vals: list[float] = []
    for row in range(starts.shape[0]):
        total = 0.0
        cnt = 0
        for col in range(starts.shape[1]):
            s = int(starts[row, col])
            for day_i, val in trades:
                if s <= day_i < s + 10:
                    total += val
                    cnt += 1
        row_vals.append(total / cnt if cnt > 0 else 0.0)
    return float(np.percentile(row_vals, 5, method="linear"))


def _slow_lower_end(
    ledger: Ledger,
    n_days: int,
    seed: int,
    rows: int,
    result: str = "plain",
) -> float | None:
    m = n_days // 10
    starts = np.random.default_rng(seed).integers(0, n_days - 9, size=(rows, m))
    return _slow_lower_end_with_starts(ledger, n_days, starts, result=result)


def _slow_chance_with_starts(
    ledger: Ledger,
    n_days: int,
    starts: np.ndarray,
    result: str = "plain",
) -> float:
    """Reference loop implementation of section 7 item 3, trade by trade."""
    raw = getattr(ledger, result)
    trades: list[tuple[int, int, int, int, float]] = []
    for i in range(len(raw)):
        val = float(raw[i])
        if result == "excess" and math.isnan(val):
            continue
        trades.append((int(ledger.end_ms[i]), int(ledger.fill_ms[i]), int(ledger.coin[i]), int(ledger.day[i]), val))
    trades.sort(key=lambda item: (item[0], item[1], item[2]))

    pieces: list[list[float]] = []
    for s in range(n_days - 9):
        p_vals = [item[4] for item in trades if s <= item[3] < s + 10]
        pieces.append(p_vals)

    passed = 0
    for row in range(starts.shape[0]):
        account = 100.0
        peak = 100.0
        ok = True
        month_rets: list[float] = []
        for m in range(3):
            month_start = account
            month_cnt = 0
            for j in range(3):
                s = int(starts[row, 3 * m + j])
                for res_bp in pieces[s]:
                    step = 1.0 + (10.0 / 1.007 / 10_000.0) * res_bp
                    if step < 0.0:
                        step = 0.0
                    account = account * step
                    if account > peak:
                        peak = account
                    if not (account > 0.5 * peak):
                        ok = False
                    month_cnt += 1
            if month_cnt < 100:
                ok = False
            if month_start <= 0.0:
                ok = False
            else:
                month_rets.append(account / month_start - 1.0)
        if ok:
            if min(month_rets) < 0.0:
                ok = False
            elif (month_rets[0] + month_rets[1] + month_rets[2]) / 3.0 < 0.20:
                ok = False
        if ok:
            passed += 1
    return passed / starts.shape[0]


def _slow_chance(
    ledger: Ledger,
    n_days: int,
    seed: int,
    paths: int,
    result: str = "plain",
) -> float:
    starts = np.random.default_rng(seed).integers(0, n_days - 9, size=(paths, 9))
    return _slow_chance_with_starts(ledger, n_days, starts, result=result)


def _make_even_ledger(
    n_months: int,
    days_per_month: int = 30,
    trades_per_day: int = 4,
    plain_bp: float = 25.0,
    no_rise_bp: float | None = None,
    excess_bp: float | None = None,
) -> Ledger:
    """Build a uniform deterministic ledger with `trades_per_day` trades on every day."""
    n_days = n_months * days_per_month
    n = n_days * trades_per_day
    days = np.repeat(np.arange(n_days, dtype=np.int64), trades_per_day)
    months = days // days_per_month
    coins = np.arange(n, dtype=np.int64) % 10
    sides = np.where((np.arange(n) % 2) == 0, SIDE_BUY, SIDE_SELL).astype(np.int8)
    slot = np.tile(np.arange(trades_per_day, dtype=np.int64), n_days)
    end_ms = days * DAY_MS + (slot + 1) * 10_000
    fill_ms = end_ms - 1_000
    plain = np.full(n, plain_bp, dtype=np.float64)
    no_rise = np.full(n, plain_bp if no_rise_bp is None else no_rise_bp, dtype=np.float64)
    excess = np.full(n, plain_bp if excess_bp is None else excess_bp, dtype=np.float64)
    return Ledger(
        day=days,
        month=months,
        coin=coins,
        side=sides,
        end_ms=end_ms,
        fill_ms=fill_ms,
        plain=plain,
        no_rise=no_rise,
        excess=excess,
    )


def _clone_ledger(
    ledger: Ledger,
    *,
    plain: np.ndarray | None = None,
    no_rise: np.ndarray | None = None,
    excess: np.ndarray | None = None,
) -> Ledger:
    return Ledger(
        day=ledger.day.copy(),
        month=ledger.month.copy(),
        coin=ledger.coin.copy(),
        side=ledger.side.copy(),
        end_ms=ledger.end_ms.copy(),
        fill_ms=ledger.fill_ms.copy(),
        plain=ledger.plain.copy() if plain is None else plain.copy(),
        no_rise=ledger.no_rise.copy() if no_rise is None else no_rise.copy(),
        excess=ledger.excess.copy() if excess is None else excess.copy(),
    )


def _make_month_counts_ledger(
    counts: list[int],
    days_per_month: int = 30,
    bp: float = 25.0,
) -> Ledger:
    """Build a ledger where month `m` has exactly `counts[m]` trades spread over its days."""
    day_parts: list[np.ndarray] = []
    month_parts: list[np.ndarray] = []
    end_parts: list[np.ndarray] = []
    fill_parts: list[np.ndarray] = []
    for m, cnt in enumerate(counts):
        base_d = m * days_per_month
        idx = np.arange(cnt, dtype=np.int64)
        d = base_d + (idx * days_per_month) // max(cnt, 1)
        order = np.argsort(d, kind="mergesort")
        d = d[order]
        ms = d * DAY_MS + (idx + 1) * 1_000
        day_parts.append(d)
        month_parts.append(np.full(cnt, m, dtype=np.int64))
        end_parts.append(ms)
        fill_parts.append(ms - 500)
    days = np.concatenate(day_parts) if day_parts else np.empty(0, dtype=np.int64)
    months = np.concatenate(month_parts) if month_parts else np.empty(0, dtype=np.int64)
    end_ms = np.concatenate(end_parts) if end_parts else np.empty(0, dtype=np.int64)
    fill_ms = np.concatenate(fill_parts) if fill_parts else np.empty(0, dtype=np.int64)
    n = len(days)
    vals = np.full(n, bp, dtype=np.float64)
    return Ledger(
        day=days,
        month=months,
        coin=np.arange(n, dtype=np.int64) % 10,
        side=np.where((np.arange(n) % 2) == 0, SIDE_BUY, SIDE_SELL).astype(np.int8),
        end_ms=end_ms,
        fill_ms=fill_ms,
        plain=vals,
        no_rise=vals.copy(),
        excess=vals.copy(),
    )


def _make_special_random_ledgers() -> list[tuple[Ledger, int, str, int]]:
    """Build 40 ledgers covering random cases and every boundary condition."""
    cases: list[tuple[Ledger, int, str, int]] = []

    # 30 random ledgers including sparse days, empty 10-day stretches, NaNs in excess, and ties.
    for i in range(30):
        rng = np.random.default_rng(68200 + i)
        n_days = int(rng.choice([30, 45, 60]))
        n_trades = int(rng.integers(0, 600))
        if i % 6 == 0:
            # Leave at least one empty 10-day stretch.
            valid_days = np.concatenate([np.arange(0, 10), np.arange(20, n_days)])
            days = rng.choice(valid_days, size=n_trades)
        else:
            days = rng.integers(0, n_days, size=n_trades)
        months = days // 30
        coins = rng.integers(0, 10, size=n_trades)
        sides = rng.choice(np.array([SIDE_BUY, SIDE_SELL], dtype=np.int8), size=n_trades)
        if i % 5 == 0 and n_trades > 0:
            # Force heavy timestamp ties so (end_ms, fill_ms, coin) ordering matters.
            end_ms = days * DAY_MS + rng.integers(0, 3, size=n_trades) * 1_000
            fill_ms = end_ms - rng.integers(0, 2, size=n_trades) * 500
        else:
            end_ms = days * DAY_MS + rng.integers(0, DAY_MS, size=n_trades)
            fill_ms = end_ms - rng.integers(0, 10_000, size=n_trades)
        spread = float(rng.choice([20.0, 80.0, 350.0]))
        plain = rng.normal(15.0, spread, size=n_trades)
        no_rise = plain - np.where(sides == SIDE_BUY, 1.5, -1.5)
        excess = no_rise + rng.normal(0.0, 10.0, size=n_trades)
        if i % 3 == 0 and n_trades > 0:
            nan_mask = rng.random(n_trades) < 0.15
            excess[nan_mask] = np.nan
        res_name = ("plain", "no_rise", "excess")[i % 3]
        led = Ledger(
            day=days,
            month=months,
            coin=coins,
            side=sides,
            end_ms=end_ms,
            fill_ms=fill_ms,
            plain=plain,
            no_rise=no_rise,
            excess=excess,
        )
        cases.append((led, n_days, res_name, 68300 + i))

    # 31: Fall to exactly half of peak (must fail drawdown).
    r_double = _result_for_multiplier(2.0)
    r_half = _result_for_multiplier(0.5)
    n_t = 34 * 3
    days_31 = np.repeat(np.arange(10, dtype=np.int64), 10)[:n_t]
    if len(days_31) < n_t:
        days_31 = np.concatenate([days_31, np.full(n_t - len(days_31), 9, dtype=np.int64)])
    vals_31 = np.tile(np.array([r_double, r_half, r_double], dtype=np.float64), 34)
    cases.append(
        (
            Ledger(
                day=days_31,
                month=np.zeros(n_t, dtype=np.int64),
                coin=np.arange(n_t, dtype=np.int64) % 10,
                side=np.full(n_t, SIDE_BUY, dtype=np.int8),
                end_ms=days_31 * DAY_MS + np.arange(n_t, dtype=np.int64) * 1_000,
                fill_ms=days_31 * DAY_MS + np.arange(n_t, dtype=np.int64) * 1_000,
                plain=vals_31,
                no_rise=vals_31.copy(),
                excess=vals_31.copy(),
            ),
            10,
            "plain",
            68331,
        )
    )

    # 32: Month return of exactly 0.0 (all zero results, 102 trades/month).
    cases.append((_make_even_ledger(1, days_per_month=30, trades_per_day=4, plain_bp=0.0), 30, "plain", 68332))

    # 33: Loss larger than the account (-20,000 bp).
    led_33 = _make_even_ledger(1, days_per_month=30, trades_per_day=4, plain_bp=30.0)
    plain_33 = led_33.plain.copy()
    plain_33[20] = -20_000.0
    cases.append((_clone_ledger(led_33, plain=plain_33), 30, "plain", 68333))

    # 34: Non-monotonic day vs end_ms (exercises the general fallback block builder).
    rng_34 = np.random.default_rng(68334)
    n_34 = 180
    days_34 = rng_34.integers(0, 30, size=n_34)
    end_34 = rng_34.integers(0, 30 * DAY_MS, size=n_34)
    vals_34 = rng_34.normal(20.0, 40.0, size=n_34)
    cases.append(
        (
            Ledger(
                day=days_34,
                month=np.zeros(n_34, dtype=np.int64),
                coin=rng_34.integers(0, 10, size=n_34),
                side=np.full(n_34, SIDE_BUY, dtype=np.int8),
                end_ms=end_34,
                fill_ms=end_34 - 100,
                plain=vals_34,
                no_rise=vals_34.copy(),
                excess=vals_34.copy(),
            ),
            30,
            "plain",
            68334,
        )
    )

    # 35: All trades on one day, empty everywhere else.
    n_35 = 35
    d_35 = np.full(n_35, 12, dtype=np.int64)
    vals_35 = np.full(n_35, 40.0, dtype=np.float64)
    cases.append(
        (
            Ledger(
                day=d_35,
                month=np.zeros(n_35, dtype=np.int64),
                coin=np.arange(n_35, dtype=np.int64) % 10,
                side=np.full(n_35, SIDE_BUY, dtype=np.int8),
                end_ms=d_35 * DAY_MS + np.arange(n_35, dtype=np.int64) * 1_000,
                fill_ms=d_35 * DAY_MS + np.arange(n_35, dtype=np.int64) * 1_000,
                plain=vals_35,
                no_rise=vals_35.copy(),
                excess=vals_35.copy(),
            ),
            30,
            "plain",
            68335,
        )
    )

    # 36: Exactly 99 trades in a 3-piece month when starting at (1, 10, 20).
    d_36 = np.concatenate([np.repeat(np.arange(30, dtype=np.int64), 3), np.arange(10, dtype=np.int64)])
    d_36.sort()
    n_36 = len(d_36)
    vals_36 = np.full(n_36, 40.0, dtype=np.float64)
    cases.append(
        (
            Ledger(
                day=d_36,
                month=np.zeros(n_36, dtype=np.int64),
                coin=np.arange(n_36, dtype=np.int64) % 10,
                side=np.full(n_36, SIDE_BUY, dtype=np.int8),
                end_ms=d_36 * DAY_MS + np.arange(n_36, dtype=np.int64) * 1_000,
                fill_ms=d_36 * DAY_MS + np.arange(n_36, dtype=np.int64) * 1_000,
                plain=vals_36,
                no_rise=vals_36.copy(),
                excess=vals_36.copy(),
            ),
            30,
            "plain",
            68336,
        )
    )

    # 37: Empty ledger (0 trades).
    empty_i = np.empty(0, dtype=np.int64)
    empty_f = np.empty(0, dtype=np.float64)
    cases.append(
        (
            Ledger(
                day=empty_i,
                month=empty_i,
                coin=empty_i,
                side=np.empty(0, dtype=np.int8),
                end_ms=empty_i,
                fill_ms=empty_i,
                plain=empty_f,
                no_rise=empty_f,
                excess=empty_f,
            ),
            30,
            "plain",
            68337,
        )
    )

    # 38: Tie-breaking ledger where coin order flips a drawdown failure.
    # Order: 100 -> 70 (coin 0, 0.7), then tied (end_ms, fill_ms): coin 1 (2.0) and coin 5 (0.6).
    # In coin order: 70 -> 140 -> 84 (ratio 0.60 > 0.50, passes). Wrong order: 70 -> 42 (0.42 <= 0.50, fails).
    n_38 = 102
    days_38 = np.repeat(np.arange(10, dtype=np.int64), 11)[:n_38]
    coins_38 = np.zeros(n_38, dtype=np.int64)
    vals_38 = np.full(n_38, 10.0, dtype=np.float64)
    vals_38[0] = _result_for_multiplier(0.7)
    coins_38[1] = 5
    vals_38[1] = _result_for_multiplier(0.6)
    coins_38[2] = 1
    vals_38[2] = _result_for_multiplier(2.0)
    ends_38 = days_38 * DAY_MS + np.arange(n_38, dtype=np.int64) * 1_000
    ends_38[2] = ends_38[1]
    fills_38 = ends_38.copy()
    cases.append(
        (
            Ledger(
                day=days_38,
                month=np.zeros(n_38, dtype=np.int64),
                coin=coins_38,
                side=np.full(n_38, SIDE_BUY, dtype=np.int8),
                end_ms=ends_38,
                fill_ms=fills_38,
                plain=vals_38,
                no_rise=vals_38.copy(),
                excess=vals_38.copy(),
            ),
            10,
            "plain",
            68338,
        )
    )

    # 39: Mean monthly return right at 0.20 (border band re-check).
    # Note: previously n_days=10 meant start=0 was drawn 3 times per month (1.20**3 - 1 = 0.728, not 0.20).
    # With n_days=20, piece 0 (day 0) carries r_120 and piece 10 (day 10) carries 0.0.
    r_120 = _result_for_multiplier(1.20)
    n_39 = 105
    days_39 = np.zeros(n_39, dtype=np.int64)
    days_39[35:] = 10
    vals_39 = np.zeros(n_39, dtype=np.float64)
    vals_39[0] = r_120
    ends_39 = days_39 * DAY_MS + np.arange(n_39, dtype=np.int64) * 1_000
    cases.append(
        (
            Ledger(
                day=days_39,
                month=np.zeros(n_39, dtype=np.int64),
                coin=np.arange(n_39, dtype=np.int64) % 10,
                side=np.full(n_39, SIDE_BUY, dtype=np.int8),
                end_ms=ends_39,
                fill_ms=ends_39,
                plain=vals_39,
                no_rise=vals_39.copy(),
                excess=vals_39.copy(),
            ),
            20,
            "plain",
            68339,
        )
    )

    # 40: Ledger where every excess value is NaN.
    led_40 = _make_even_ledger(1, days_per_month=30, trades_per_day=4, plain_bp=25.0)
    cases.append((_clone_ledger(led_40, excess=np.full(len(led_40.plain), np.nan)), 30, "excess", 68340))

    assert len(cases) == 40
    return cases


def test_slow_second_way_matches_on_40_ledgers() -> None:
    for led, n_days, res_name, seed in _make_special_random_ledgers():
        fast_c = chance(led, n_days, seed=seed, paths=120, result=res_name)
        slow_c = _slow_chance(led, n_days, seed=seed, paths=120, result=res_name)
        assert fast_c == slow_c, f"chance mismatch for seed={seed}, result={res_name}"

        fast_l = lower_end(led, n_days, seed=seed + 100, rows=120, result=res_name)
        slow_l = _slow_lower_end(led, n_days, seed=seed + 100, rows=120, result=res_name)
        if slow_l is None:
            assert fast_l is None
        else:
            assert fast_l is not None
            assert fast_l == pytest.approx(slow_l, rel=1e-12, abs=1e-12)


def test_chance_exact_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    # Exact half drawdown must fail.
    r_double = _result_for_multiplier(2.0)
    r_half = _result_for_multiplier(0.5)
    vals = np.tile(np.array([r_double, r_half, r_double], dtype=np.float64), 34)
    n = len(vals)
    days = np.zeros(n, dtype=np.int64)
    led_half = Ledger(
        day=days,
        month=days,
        coin=np.zeros(n, dtype=np.int64),
        side=np.full(n, SIDE_BUY, dtype=np.int8),
        end_ms=np.arange(n, dtype=np.int64) * 1_000,
        fill_ms=np.arange(n, dtype=np.int64) * 1_000,
        plain=vals,
        no_rise=vals.copy(),
        excess=vals.copy(),
    )
    assert chance(led_half, 10, seed=68400, paths=20) == 0.0
    assert _slow_chance(led_half, 10, seed=68400, paths=20) == 0.0

    # Exact 1007.0 and -503.5 give multipliers 2 and 1/2 in exact arithmetic (half of the peak is refused).
    # In floats the second multiplier is 0.4999999999999999, just below 1/2, so led_half above tests the float
    # border, while the exact fractions show what the rule asks and the float calculation refuses it as well.
    exact_results = (1007.0, -503.5, 1007.0)
    account_frac = Fraction(100)
    peak_frac = Fraction(100)
    ratios_frac: list[Fraction] = []
    for r in exact_results:
        account_frac *= 1 + Fraction(str(r)) / 1007
        if account_frac > peak_frac:
            peak_frac = account_frac
        ratios_frac.append(account_frac / peak_frac)
    assert ratios_frac[0] == Fraction(1)
    assert ratios_frac[1] == Fraction(1, 2)
    assert account_frac == Fraction(200)
    assert not (ratios_frac[1] > Fraction(1, 2))
    vals_exact = np.tile(np.array(exact_results, dtype=np.float64), 34)
    n_exact = len(vals_exact)
    days_exact = np.zeros(n_exact, dtype=np.int64)
    led_exact = Ledger(
        day=days_exact,
        month=days_exact,
        coin=np.zeros(n_exact, dtype=np.int64),
        side=np.full(n_exact, SIDE_BUY, dtype=np.int8),
        end_ms=np.arange(n_exact, dtype=np.int64) * 1_000,
        fill_ms=np.arange(n_exact, dtype=np.int64) * 1_000,
        plain=vals_exact,
        no_rise=vals_exact.copy(),
        excess=vals_exact.copy(),
    )
    assert chance(led_exact, 10, seed=68400, paths=20) == 0.0
    assert _slow_chance(led_exact, 10, seed=68400, paths=20) == 0.0

    # Exact 99 vs 100 trades in a month (with exact 0.20 mean and exact 0.0 month return).
    d_cnt = np.concatenate([np.repeat(np.arange(30, dtype=np.int64), 3), np.arange(10, dtype=np.int64)])
    d_cnt.sort()
    n_cnt = len(d_cnt)
    r_160 = _result_for_multiplier(1.60)
    v_cnt = np.zeros(n_cnt, dtype=np.float64)
    # Place r_160 on day 10 so month 0 gets 0.0, month 1 gets 0.0, month 2 gets 0.60 -> mean == 0.20.
    day10_idx = int(np.flatnonzero(d_cnt == 10)[0])
    v_cnt[day10_idx] = r_160
    led_cnt = Ledger(
        day=d_cnt,
        month=np.zeros(n_cnt, dtype=np.int64),
        coin=np.zeros(n_cnt, dtype=np.int64),
        side=np.full(n_cnt, SIDE_BUY, dtype=np.int8),
        end_ms=d_cnt * DAY_MS + np.arange(n_cnt, dtype=np.int64) * 1_000,
        fill_ms=d_cnt * DAY_MS + np.arange(n_cnt, dtype=np.int64) * 1_000,
        plain=v_cnt,
        no_rise=v_cnt.copy(),
        excess=v_cnt.copy(),
    )
    # Pieces [0, 10, 20] give 40+30+30=100 trades; [1, 10, 20] gives 39+30+30=99 trades.
    starts_100 = np.array([[0, 20, 20, 0, 20, 20, 0, 10, 20]], dtype=np.int64)
    starts_99 = np.array([[1, 20, 20, 0, 20, 20, 0, 10, 20]], dtype=np.int64)
    assert _chance_with_starts(led_cnt, 30, starts_100) == _slow_chance_with_starts(led_cnt, 30, starts_100)
    assert _chance_with_starts(led_cnt, 30, starts_99) == _slow_chance_with_starts(led_cnt, 30, starts_99)
    assert _chance_with_starts(led_cnt, 30, starts_100) == 1.0
    assert _chance_with_starts(led_cnt, 30, starts_99) == 0.0

    # Exact 20% mean monthly return passes; next float above it fails (both fast and exact paths).
    exact_g160 = 1.0 + FACTOR * r_160
    exact_mean_100 = (0.0 + 0.0 + (exact_g160 - 1.0)) / 3.0
    table_cnt = sj._build_block_table(led_cnt, 30, "plain", FACTOR)
    with monkeypatch.context() as mp:
        mp.setattr(sj, "MIN_MEAN_MONTHLY_RETURN", exact_mean_100)
        mp.setattr(sj, "BORDER_BAND", 0.0)
        assert _chance_with_starts(led_cnt, 30, starts_100) == 1.0
        assert sj._path_passes_exact(table_cnt, starts_100[0], FACTOR, sj.DRAWDOWN_FLOOR, sj.MIN_MONTH_TRADES) is True
        mp.setattr(sj, "MIN_MEAN_MONTHLY_RETURN", math.nextafter(exact_mean_100, math.inf))
        assert _chance_with_starts(led_cnt, 30, starts_100) == 0.0
        assert sj._path_passes_exact(table_cnt, starts_100[0], FACTOR, sj.DRAWDOWN_FLOOR, sj.MIN_MONTH_TRADES) is False

    # Same boundary check on case 39's shape (every month has multiplier 1.20 * 1.0 * 1.0).
    r_120 = _result_for_multiplier(1.20)
    d_39 = np.zeros(105, dtype=np.int64)
    d_39[35:] = 10
    v_39 = np.zeros(105, dtype=np.float64)
    v_39[0] = r_120
    ends_39 = d_39 * DAY_MS + np.arange(105, dtype=np.int64) * 1_000
    led_39 = Ledger(
        day=d_39,
        month=np.zeros(105, dtype=np.int64),
        coin=np.arange(105, dtype=np.int64) % 10,
        side=np.full(105, SIDE_BUY, dtype=np.int8),
        end_ms=ends_39,
        fill_ms=ends_39,
        plain=v_39,
        no_rise=v_39.copy(),
        excess=v_39.copy(),
    )
    starts_39 = np.array([[0, 10, 10, 0, 10, 10, 0, 10, 10]], dtype=np.int64)
    exact_ret_39 = (1.0 + FACTOR * r_120) - 1.0
    exact_mean_39 = (exact_ret_39 + exact_ret_39 + exact_ret_39) / 3.0
    table_39 = sj._build_block_table(led_39, 20, "plain", FACTOR)
    with monkeypatch.context() as mp:
        mp.setattr(sj, "MIN_MEAN_MONTHLY_RETURN", exact_mean_39)
        mp.setattr(sj, "BORDER_BAND", 0.0)
        assert _chance_with_starts(led_39, 20, starts_39) == 1.0
        assert sj._path_passes_exact(table_39, starts_39[0], FACTOR, sj.DRAWDOWN_FLOOR, sj.MIN_MONTH_TRADES) is True
        mp.setattr(sj, "MIN_MEAN_MONTHLY_RETURN", math.nextafter(exact_mean_39, math.inf))
        assert _chance_with_starts(led_39, 20, starts_39) == 0.0
        assert sj._path_passes_exact(table_39, starts_39[0], FACTOR, sj.DRAWDOWN_FLOOR, sj.MIN_MONTH_TRADES) is False

    # Loss larger than the account clamps account to 0 and fails.
    led_wipe = _make_even_ledger(1, days_per_month=10, trades_per_day=4, plain_bp=30.0)
    p_wipe = led_wipe.plain.copy()
    p_wipe[0] = -20_000.0
    led_wipe = _clone_ledger(led_wipe, plain=p_wipe)
    assert chance(led_wipe, 10, seed=68401, paths=20) == 0.0
    assert _slow_chance(led_wipe, 10, seed=68401, paths=20) == 0.0


def test_one_month_below_zero_fails_the_path() -> None:
    """A month at -0.5% fails even when mean return is 23.2%, trades are 102/month, and drawdown is 0.995."""
    days = np.repeat(np.array([0, 10, 20], dtype=np.int64), 34)
    n = len(days)
    vals = np.zeros(n, dtype=np.float64)
    vals[0] = _result_for_multiplier(1.7)
    vals[34] = _result_for_multiplier(0.995)
    ends = days * DAY_MS + np.arange(n, dtype=np.int64) * 1_000
    led = Ledger(
        day=days,
        month=np.zeros(n, dtype=np.int64),
        coin=np.zeros(n, dtype=np.int64),
        side=np.full(n, SIDE_BUY, dtype=np.int8),
        end_ms=ends,
        fill_ms=ends,
        plain=vals,
        no_rise=vals.copy(),
        excess=vals.copy(),
    )
    table = sj._build_block_table(led, 30, "plain", FACTOR)

    # Months: +70%, -0.5%, 0% -> mean 23.2%, 102 trades each, lowest account 0.995 of peak -> fails.
    starts_fail = np.array([[0, 20, 20, 10, 20, 20, 20, 20, 20]], dtype=np.int64)
    assert _chance_with_starts(led, 30, starts_fail) == 0.0
    assert _slow_chance_with_starts(led, 30, starts_fail) == 0.0
    assert sj._path_passes_exact(table, starts_fail[0], FACTOR, sj.DRAWDOWN_FLOOR, sj.MIN_MONTH_TRADES) is False

    # Months: +70%, 0%, 0% -> mean 23.3%, 102 trades each, lowest account 1.0 of peak -> passes.
    starts_pass = np.array([[0, 20, 20, 20, 20, 20, 20, 20, 20]], dtype=np.int64)
    assert _chance_with_starts(led, 30, starts_pass) == 1.0
    assert _slow_chance_with_starts(led, 30, starts_pass) == 1.0
    assert sj._path_passes_exact(table, starts_pass[0], FACTOR, sj.DRAWDOWN_FLOOR, sj.MIN_MONTH_TRADES) is True


def test_step_c_each_condition_only_failure_and_pass() -> None:
    grid = Grid(names=("k", "a", "c"), sizes=(2, 2, 2))
    base = _make_even_ledger(14, plain_bp=25.0)

    # All pass.
    v_ok = step_c([base] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68410, paths=1_000)
    assert v_ok.passed is True
    assert v_ok.failed_only() is None
    assert all(c.passed for c in v_ok.conditions)

    # C1 only: month 5 has 99 trades, all other months have 150 trades.
    counts_c1 = [150] * 14
    counts_c1[5] = 99
    led_c1 = _make_month_counts_ledger(counts_c1, bp=25.0)
    v_c1 = step_c([led_c1] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68411, paths=1_000)
    assert v_c1.passed is False
    sole_c1 = v_c1.failed_only()
    assert sole_c1 is not None and sole_c1.key == "1"

    # C2 only: +1.0 bp gives positive mean everywhere, chance 0.0 < 0.30.
    led_c2 = _make_even_ledger(14, plain_bp=1.0)
    v_c2 = step_c([led_c2] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68412, paths=1_000)
    assert v_c2.passed is False
    sole_c2 = v_c2.failed_only()
    assert sole_c2 is not None and sole_c2.key == "2"

    # C3 only: first two pieces (months 0..4) lose slightly (-1.0 bp), last three pieces win (+60.0 bp).
    p_c3 = np.where(base.month < 5, -1.0, 60.0)
    led_c3 = _clone_ledger(base, plain=p_c3, no_rise=p_c3)
    v_c3 = step_c([led_c3] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68413, paths=1_000)
    assert v_c3.passed is False
    sole_c3 = v_c3.failed_only()
    assert sole_c3 is not None and sole_c3.key == "3"

    # C3 boundary: exactly four of five pieces above zero (only piece 0, months 0..1, loses -1.0 bp).
    p_c3_4 = np.where(base.month < 2, -1.0, 35.0)
    led_c3_4 = _clone_ledger(base, plain=p_c3_4, no_rise=p_c3_4)
    v_c3_4 = step_c([led_c3_4] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68413, paths=1_000)
    assert v_c3_4.passed is True
    assert v_c3_4.condition("3").value == 4
    assert v_c3_4.condition("3").passed is True

    # C4 only: (0,0,0) wins tie-break on min_nb=0.0 with own_chance=1.0, but neighbour (1,0,0) loses.
    bad = _make_even_ledger(14, plain_bp=-1.0)
    led_map_c4 = {s: bad for s in grid.all_settings()}
    led_map_c4[(0, 0, 0)] = base
    led_map_c4[(0, 0, 1)] = base
    led_map_c4[(0, 1, 0)] = base
    v_c4 = step_c(led_map_c4, grid, TRIAL_LOOK_SPEC, chance_seed=68414, paths=1_000)
    assert v_c4.chosen == (0, 0, 0)
    assert v_c4.passed is False
    sole_c4 = v_c4.failed_only()
    assert sole_c4 is not None and sole_c4.key == "4"

    # C5 only: gain is only the rise (`plain = +25.0`, `no_rise = 0.0`).
    led_c5 = _make_even_ledger(14, plain_bp=25.0, no_rise_bp=0.0)
    v_c5 = step_c([led_c5] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68415, paths=1_000)
    assert v_c5.passed is False
    sole_c5 = v_c5.failed_only()
    assert sole_c5 is not None and sole_c5.key == "5"


def test_step_e_each_condition_only_failure_and_pass() -> None:
    base = _make_even_ledger(9, plain_bp=25.0)

    # All pass.
    v_ok = step_e(base, TRIAL_CHECK_SPEC, chance_seed=68420, lower_seed=68421, paths=1_000, rows=10_000)
    assert v_ok.passed is True
    assert v_ok.failed_only() is None
    assert all(c.passed for c in v_ok.conditions)

    # E1 only: month 4 has 99 trades, all other months have 150 trades.
    counts_e1 = [150] * 9
    counts_e1[4] = 99
    led_e1 = _make_month_counts_ledger(counts_e1, bp=25.0)
    v_e1 = step_e(led_e1, TRIAL_CHECK_SPEC, chance_seed=68422, lower_seed=68423, paths=1_000, rows=10_000)
    assert v_e1.passed is False
    sole_e1 = v_e1.failed_only()
    assert sole_e1 is not None and sole_e1.key == "1"

    # E2_plain only.
    led_e2p = _make_even_ledger(9, plain_bp=1.0, no_rise_bp=25.0, excess_bp=25.0)
    v_e2p = step_e(led_e2p, TRIAL_CHECK_SPEC, chance_seed=68424, lower_seed=68425, paths=1_000, rows=10_000)
    assert v_e2p.passed is False
    sole_e2p = v_e2p.failed_only()
    assert sole_e2p is not None and sole_e2p.key == "2_plain"

    # E2_no_rise only.
    led_e2n = _make_even_ledger(9, plain_bp=25.0, no_rise_bp=1.0, excess_bp=25.0)
    v_e2n = step_e(led_e2n, TRIAL_CHECK_SPEC, chance_seed=68426, lower_seed=68427, paths=1_000, rows=10_000)
    assert v_e2n.passed is False
    sole_e2n = v_e2n.failed_only()
    assert sole_e2n is not None and sole_e2n.key == "2_no_rise"

    # E3_plain only: one -10,000 bp trade on day 15 hits ~3.8% of pieces -> 5th pct < 0, chance ~0.70.
    p_e3p = base.plain.copy()
    p_e3p[15 * 4] = -10_000.0
    led_e3p = _clone_ledger(base, plain=p_e3p)
    v_e3p = step_e(led_e3p, TRIAL_CHECK_SPEC, chance_seed=68428, lower_seed=68429, paths=1_000, rows=10_000)
    assert v_e3p.passed is False
    sole_e3p = v_e3p.failed_only()
    assert sole_e3p is not None and sole_e3p.key == "3_plain"

    # E3_no_rise only.
    n_e3n = base.no_rise.copy()
    n_e3n[15 * 4] = -10_000.0
    led_e3n = _clone_ledger(base, no_rise=n_e3n)
    v_e3n = step_e(led_e3n, TRIAL_CHECK_SPEC, chance_seed=68430, lower_seed=68431, paths=1_000, rows=10_000)
    assert v_e3n.passed is False
    sole_e3n = v_e3n.failed_only()
    assert sole_e3n is not None and sole_e3n.key == "3_no_rise"

    # E3_excess only.
    led_e3x = _make_even_ledger(9, plain_bp=25.0, no_rise_bp=25.0, excess_bp=0.0)
    v_e3x = step_e(led_e3x, TRIAL_CHECK_SPEC, chance_seed=68432, lower_seed=68433, paths=1_000, rows=10_000)
    assert v_e3x.passed is False
    sole_e3x = v_e3x.failed_only()
    assert sole_e3x is not None and sole_e3x.key == "3_excess"

    # E4_no_best_coin_plain only: coin 0 carries the whole gain.
    p_e4cp = np.where(base.coin == 0, 250.0, -0.5)
    led_e4cp = _clone_ledger(base, plain=p_e4cp)
    v_e4cp = step_e(led_e4cp, TRIAL_CHECK_SPEC, chance_seed=68434, lower_seed=68435, paths=1_000, rows=10_000)
    assert v_e4cp.passed is False
    sole_e4cp = v_e4cp.failed_only()
    assert sole_e4cp is not None and sole_e4cp.key == "4_no_best_coin_plain"

    # E4_no_best_coin_no_rise only: plant the carrier at coin 3 (away from tie-break index 0).
    n_e4cn = np.where(base.coin == 3, 250.0, -0.5)
    led_e4cn = _clone_ledger(base, no_rise=n_e4cn)
    v_e4cn = step_e(led_e4cn, TRIAL_CHECK_SPEC, chance_seed=68436, lower_seed=68437, paths=1_000, rows=10_000)
    assert v_e4cn.passed is False
    sole_e4cn = v_e4cn.failed_only()
    assert sole_e4cn is not None and sole_e4cn.key == "4_no_best_coin_no_rise"

    # E4_no_best_month_plain only: month 4 is best (+50 bp), day 269 loss makes months without 4 sum negative
    # while day 269 appears in only 1 of 261 starting days so chance and lower_end both stay positive.
    p_e4mp = np.where(base.month == 4, 50.0, 25.0)
    p_e4mp[269 * 4] = -24_000.0
    led_e4mp = _clone_ledger(base, plain=p_e4mp)
    v_e4mp = step_e(led_e4mp, TRIAL_CHECK_SPEC, chance_seed=68438, lower_seed=68439, paths=1_000, rows=10_000)
    assert v_e4mp.passed is False
    sole_e4mp = v_e4mp.failed_only()
    assert sole_e4mp is not None and sole_e4mp.key == "4_no_best_month_plain"

    # E4_no_best_month_no_rise only: plant the carrier at month 4 (away from tie-break index 0).
    n_e4mn = np.where(base.month == 4, 50.0, 25.0)
    n_e4mn[269 * 4] = -24_000.0
    led_e4mn = _clone_ledger(base, no_rise=n_e4mn)
    v_e4mn = step_e(led_e4mn, TRIAL_CHECK_SPEC, chance_seed=68440, lower_seed=68441, paths=1_000, rows=10_000)
    assert v_e4mn.passed is False
    sole_e4mn = v_e4mn.failed_only()
    assert sole_e4mn is not None and sole_e4mn.key == "4_no_best_month_no_rise"

    # D4 stop_twins: exactly 2% missing (21 / 1050) passes; just above 2% (22 / 1080) fails.
    led_1050 = _make_month_counts_ledger([117, 117, 117, 117, 117, 117, 116, 116, 116], bp=25.0)
    assert len(led_1050.plain) == 1050
    ex_2pct = led_1050.excess.copy()
    ex_2pct[:21] = np.nan
    v_2pct = step_e(
        _clone_ledger(led_1050, excess=ex_2pct),
        TRIAL_CHECK_SPEC,
        chance_seed=68442,
        lower_seed=68443,
        paths=1_000,
        rows=10_000,
    )
    assert v_2pct.passed is True
    assert v_2pct.condition("stop_twins").number is None
    assert v_2pct.condition("stop_twins").passed is True

    ex_over = base.excess.copy()
    ex_over[:22] = np.nan
    v_over = step_e(
        _clone_ledger(base, excess=ex_over),
        TRIAL_CHECK_SPEC,
        chance_seed=68444,
        lower_seed=68445,
        paths=1_000,
        rows=10_000,
    )
    assert v_over.passed is False
    sole_twins = v_over.failed_only()
    assert sole_twins is not None and sole_twins.key == "stop_twins" and sole_twins.number is None


def test_chance_line_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chance line at 0.30: below fails, above passes, exact computed chance passes."""
    assert sj.MIN_CHANCE == 0.30
    r_half = _result_for_multiplier(0.5)
    base = _make_even_ledger(9, plain_bp=25.0)

    # 35 bad starting days out of 261 -> (226/261)**9 ~ 0.274 < 0.30.
    p_below = base.plain.copy()
    for d in (10, 100, 190, 265):
        p_below[d * 4] = r_half
    led_below = _clone_ledger(base, plain=p_below, no_rise=p_below)
    v_below = step_e(led_below, TRIAL_CHECK_SPEC, chance_seed=68520, lower_seed=68521, paths=10_000, rows=1_000)
    c_below = sj.chance(led_below, TRIAL_CHECK_SPEC.n_days, seed=68520, paths=10_000)
    assert 0.20 < c_below < 0.30
    assert v_below.passed is False
    assert v_below.condition("2_plain").passed is False

    # 30 bad starting days out of 261 -> (231/261)**9 ~ 0.333 > 0.30.
    p_above = base.plain.copy()
    for d in (10, 100, 190):
        p_above[d * 4] = r_half
    led_above = _clone_ledger(base, plain=p_above, no_rise=p_above)
    v_above = step_e(led_above, TRIAL_CHECK_SPEC, chance_seed=68522, lower_seed=68523, paths=10_000, rows=1_000)
    c_above = sj.chance(led_above, TRIAL_CHECK_SPEC.n_days, seed=68522, paths=10_000)
    assert 0.30 < c_above < 0.40
    assert v_above.passed is True
    assert v_above.condition("2_plain").passed is True

    # Line set to exactly the computed chance passes; next float above it fails.
    with monkeypatch.context() as mp:
        mp.setattr(sj, "MIN_CHANCE", c_above)
        v_exact = step_e(led_above, TRIAL_CHECK_SPEC, chance_seed=68522, lower_seed=68523, paths=10_000, rows=1_000)
        assert v_exact.condition("2_plain").passed is True
        assert v_exact.passed is True
        mp.setattr(sj, "MIN_CHANCE", math.nextafter(c_above, math.inf))
        v_just_over = step_e(led_above, TRIAL_CHECK_SPEC, chance_seed=68522, lower_seed=68523, paths=10_000, rows=1_000)
        assert v_just_over.condition("2_plain").passed is False
        assert v_just_over.passed is False


def test_monkeypatch_account_size_drawdown_and_count(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) Doubling ACCOUNT_FACTOR turns a passing verdict into a failing verdict.
    base = _make_even_ledger(9, plain_bp=25.0)
    p_size = base.plain.copy()
    for m in range(9):
        for off in (1, 11, 21):
            d = m * 30 + off
            p_size[d * 4] = 1_000.0
            p_size[d * 4 + 1] = -400.0
    led_size = _clone_ledger(base, plain=p_size, no_rise=p_size)
    v_before = step_e(led_size, TRIAL_CHECK_SPEC, chance_seed=68500, lower_seed=68501, paths=300, rows=300)
    assert v_before.passed is True
    with monkeypatch.context() as mp:
        mp.setattr(sj, "ACCOUNT_FACTOR", sj.ACCOUNT_FACTOR * 2.0)
        v_after = step_e(led_size, TRIAL_CHECK_SPEC, chance_seed=68500, lower_seed=68501, paths=300, rows=300)
    assert v_after.passed is False
    assert v_after.condition("2_plain").passed is False

    # 2) Removing the fall-to-half check turns an exact-half drawdown ledger from fail to pass.
    r_double = _result_for_multiplier(2.0)
    r_half = _result_for_multiplier(0.5)
    vals_dd = np.tile(np.array([r_double, r_half, r_double], dtype=np.float64), 34)
    n_dd = len(vals_dd)
    led_dd = Ledger(
        day=np.zeros(n_dd, dtype=np.int64),
        month=np.zeros(n_dd, dtype=np.int64),
        coin=np.zeros(n_dd, dtype=np.int64),
        side=np.full(n_dd, SIDE_BUY, dtype=np.int8),
        end_ms=np.arange(n_dd, dtype=np.int64) * 1_000,
        fill_ms=np.arange(n_dd, dtype=np.int64) * 1_000,
        plain=vals_dd,
        no_rise=vals_dd.copy(),
        excess=vals_dd.copy(),
    )
    assert chance(led_dd, 10, seed=68502, paths=50) == 0.0
    with monkeypatch.context() as mp:
        mp.setattr(sj, "DRAWDOWN_FLOOR", 0.0)
        assert chance(led_dd, 10, seed=68502, paths=50) == 1.0

    # 3) Leaving out the count of 100 turns a 90-trades-per-month ledger from fail to pass.
    led_90 = _make_even_ledger(9, plain_bp=50.0, trades_per_day=3)
    v_cnt_before = step_e(led_90, TRIAL_CHECK_SPEC, chance_seed=68503, lower_seed=68504, paths=200, rows=200)
    assert v_cnt_before.passed is False
    with monkeypatch.context() as mp:
        mp.setattr(sj, "MIN_MONTH_TRADES", 0)
        v_cnt_after = step_e(led_90, TRIAL_CHECK_SPEC, chance_seed=68503, lower_seed=68504, paths=200, rows=200)
    assert v_cnt_after.passed is True


def test_step_c_selection_ties_edge_and_idea8_sources() -> None:
    grid = Grid(names=("k", "a", "c"), sizes=(2, 2, 2))
    high = _make_even_ledger(14, plain_bp=25.0)
    low = _make_even_ledger(14, plain_bp=-1.0)
    mid = _make_even_ledger(14, plain_bp=25.0)
    # Weakest neighbour decides: (0,0,0) has own=1.0 but bad neighbour (1,0,0);
    # (0,0,1), (0,1,0), (0,1,1), and (1,1,1) all tie at 1.0 and lowest number wins: (0,0,1) (#2).
    led_weak = {s: high for s in grid.all_settings()}
    led_weak[(1, 0, 0)] = low
    v_weak = step_c(led_weak, grid, TRIAL_LOOK_SPEC, chance_seed=68510, paths=100)
    assert v_weak.chosen == (0, 0, 1)
    assert v_weak.chosen_number == 2

    # Weakest neighbour vs own chance with a middling setting (chance in (0.30, 1.0)):
    # (0,0,0) has own=1.0 but bad neighbour (1,0,0); (0,0,1) (#2) wins on weakest neighbour and passes.
    middling_vals = high.plain.copy()
    for bad_day in (100, 200, 300):
        middling_vals[bad_day * 4] = -1_100.0
    middling = _clone_ledger(high, plain=middling_vals, no_rise=middling_vals, excess=middling_vals)
    mid_chance = chance(middling, TRIAL_LOOK_SPEC.n_days, seed=68515, paths=1_000)
    assert 0.30 < mid_chance < 1.0
    led_nb = {s: middling for s in grid.all_settings()}
    led_nb[(0, 0, 0)] = high
    led_nb[(1, 0, 0)] = low
    v_nb = step_c(led_nb, grid, TRIAL_LOOK_SPEC, chance_seed=68515, paths=1_000)
    assert v_nb.chosen == (0, 0, 1)
    assert v_nb.chosen_number == 2
    assert v_nb.chosen != (0, 0, 0)
    assert v_nb.passed is True

    # Tie 1: equal lowest neighbour chance (0.0), higher own chance wins.
    led_tie1 = {s: low for s in grid.all_settings()}
    led_tie1[(1, 1, 1)] = high
    v_tie1 = step_c(led_tie1, grid, TRIAL_LOOK_SPEC, chance_seed=68511, paths=100)
    assert v_tie1.chosen == (1, 1, 1)
    assert v_tie1.chosen_number == 8

    # Tie 2: equal lowest neighbour chance and equal own chance, lower setting number wins.
    v_tie2 = step_c([mid] * 8, grid, TRIAL_LOOK_SPEC, chance_seed=68512, paths=100)
    assert v_tie2.chosen == (0, 0, 0)
    assert v_tie2.chosen_number == 1

    # Idea 8: edge of target grid and independence between its two sources.
    grid8 = Grid.from_idea(8)
    led8 = {s: (low if s[0] == 0 else high) for s in grid8.all_settings()}
    v8 = step_c(led8, grid8, TRIAL_LOOK_SPEC, chance_seed=68513, paths=100)
    # Source 0 has chance 0.0; source 1 has no neighbour in source 0, so (1, 0, 0) (#9) wins and passes C4.
    assert v8.chosen == (1, 0, 0)
    assert v8.chosen_number == 9
    assert v8.passed is True

    # Non-neighbour at target index 2 does not spoil edge setting (0, 0, 0).
    led8_edge = {s: (high if s[0] == 0 else low) for s in grid8.all_settings()}
    led8_edge[(0, 2, 0)] = low
    led8_edge[(0, 2, 1)] = low
    led8_edge[(0, 3, 0)] = low
    led8_edge[(0, 3, 1)] = low
    v8_edge = step_c(led8_edge, grid8, TRIAL_LOOK_SPEC, chance_seed=68514, paths=100)
    assert v8_edge.chosen == (0, 0, 0)
    assert v8_edge.chosen_number == 1
    assert v8_edge.passed is True


def test_made_up_statistics_and_shared_day_draw() -> None:
    edge_bp = 8.0
    n_ideas = 200
    all_plain_buys: list[float] = []
    all_no_rise_buys: list[float] = []
    all_plain_sells: list[float] = []
    all_no_rise_sells: list[float] = []
    all_excess_noise: list[float] = []
    all_excess_noise_buys: list[float] = []
    all_excess_noise_sells: list[float] = []
    month_counts: list[int] = []
    buy_cnt = 0
    total_cnt = 0
    coin_counts = np.zeros(10, dtype=np.int64)
    same_day_cov_terms: list[float] = []
    p_expected = 0.5 + edge_bp / 60.0

    for i in range(n_ideas):
        c_leds, e_leds = made_up(edge_bp, [68600, i])
        assert len(c_leds) == 8
        assert len(e_leds) == 8
        for s_idx in range(8):
            c_led = c_leds[s_idx]
            e_led = e_leds[s_idx]
            assert int(c_led.month.min()) >= 0 and int(c_led.month.max()) <= 13
            assert int(c_led.day.min()) >= 0 and int(c_led.day.max()) < 420
            assert int(e_led.month.min()) >= 0 and int(e_led.month.max()) <= 8
            assert int(e_led.day.min()) >= 0 and int(e_led.day.max()) < 270
            month_counts.extend(np.bincount(c_led.month, minlength=14).tolist())
            month_counts.extend(np.bincount(e_led.month, minlength=9).tolist())

        # Check one setting for trade-level distributions.
        l0 = c_leds[0]
        buys = l0.side == SIDE_BUY
        sells = ~buys
        buy_cnt += int(np.count_nonzero(buys))
        total_cnt += len(l0.plain)
        coin_counts += np.bincount(l0.coin, minlength=10)
        assert np.allclose(l0.plain[buys] - l0.no_rise[buys], 1.5, atol=0.0)
        assert np.allclose(l0.plain[sells] - l0.no_rise[sells], -1.5, atol=0.0)
        all_plain_buys.append(float(l0.plain[buys].mean()))
        all_no_rise_buys.append(float(l0.no_rise[buys].mean()))
        all_plain_sells.append(float(l0.plain[sells].mean()))
        all_no_rise_sells.append(float(l0.no_rise[sells].mean()))
        noise = l0.excess - (l0.no_rise + 7.1)
        all_excess_noise.append(float(noise.std()))
        all_excess_noise_buys.append(float(noise[buys].mean()))
        all_excess_noise_sells.append(float(noise[sells].mean()))

        # Shared pool trades match exactly across settings 0 and 1 (matched by unique excess draw).
        l1 = c_leds[1]
        by_excess0: dict[float, tuple[int, int, int, float, float]] = {}
        for j in range(len(l0.plain)):
            ex = float(l0.excess[j])
            assert ex not in by_excess0
            by_excess0[ex] = (
                int(l0.end_ms[j]),
                int(l0.coin[j]),
                int(l0.side[j]),
                float(l0.plain[j]),
                float(l0.no_rise[j]),
            )
        shared_cnt = 0
        seen_excess1: set[float] = set()
        for j in range(len(l1.plain)):
            ex = float(l1.excess[j])
            assert ex not in seen_excess1
            seen_excess1.add(ex)
            if ex in by_excess0:
                shared_cnt += 1
                assert by_excess0[ex] == (
                    int(l1.end_ms[j]),
                    int(l1.coin[j]),
                    int(l1.side[j]),
                    float(l1.plain[j]),
                    float(l1.no_rise[j]),
                )
        assert 1_500 <= shared_cnt <= 1_900

        # Same-day cross-coin covariance estimator for shared normal day draw (expected ~0.010).
        wins = (l0.no_rise > 0.0).astype(np.float64)
        for d in np.unique(l0.day):
            idx = np.flatnonzero(l0.day == d)
            if len(idx) >= 2:
                # Only compare pairs of different coins.
                w_d = wins[idx]
                c_d = l0.coin[idx]
                for a in range(len(idx)):
                    for b in range(a + 1, len(idx)):
                        if c_d[a] != c_d[b]:
                            same_day_cov_terms.append(float((w_d[a] - p_expected) * (w_d[b] - p_expected)))

    exp_no_rise = 63.0 * p_expected - 37.0
    assert abs(float(np.mean(all_no_rise_buys)) - exp_no_rise) < 0.35
    assert abs(float(np.mean(all_no_rise_sells)) - exp_no_rise) < 0.35
    assert abs(float(np.mean(all_plain_buys)) - (exp_no_rise + 1.5)) < 0.35
    assert abs(float(np.mean(all_plain_sells)) - (exp_no_rise - 1.5)) < 0.35
    assert 6.0 < float(np.mean(all_excess_noise)) < 7.4
    assert abs(float(np.mean(all_excess_noise_buys))) < 0.35
    assert abs(float(np.mean(all_excess_noise_sells))) < 0.35
    assert 148.0 < float(np.mean(month_counts)) < 156.0
    assert 0.58 < (buy_cnt / total_cnt) < 0.62
    coin_shares = coin_counts / coin_counts.sum()
    assert bool(np.all((coin_shares > 0.08) & (coin_shares < 0.12)))
    assert float(np.mean(same_day_cov_terms)) > 0.005

    # Check zero edge and costs-only edge expectations on no_rise.
    zero_means = [mean(made_up(0.0, [68700, i])[0][0], result="no_rise") for i in range(60)]
    costs_means = [mean(made_up(COSTS_ONLY_EDGE_BP, [68750, i])[0][0], result="no_rise") for i in range(60)]
    zero_vals = [v for v in zero_means if v is not None]
    costs_vals = [v for v in costs_means if v is not None]
    assert abs(float(np.mean(zero_vals)) - (-5.5)) < 0.8
    assert abs(float(np.mean(costs_vals)) - 0.0) < 0.8


def test_grid_numbers_and_neighbours_hand_written() -> None:
    expected_222_nums: dict[tuple[int, int, int], int] = {
        (0, 0, 0): 1,
        (0, 0, 1): 2,
        (0, 1, 0): 3,
        (0, 1, 1): 4,
        (1, 0, 0): 5,
        (1, 0, 1): 6,
        (1, 1, 0): 7,
        (1, 1, 1): 8,
    }
    expected_222_nbs: dict[tuple[int, int, int], set[tuple[int, int, int]]] = {
        (0, 0, 0): {(1, 0, 0), (0, 1, 0), (0, 0, 1)},
        (0, 0, 1): {(1, 0, 1), (0, 1, 1), (0, 0, 0)},
        (0, 1, 0): {(1, 1, 0), (0, 0, 0), (0, 1, 1)},
        (0, 1, 1): {(1, 1, 1), (0, 0, 1), (0, 1, 0)},
        (1, 0, 0): {(0, 0, 0), (1, 1, 0), (1, 0, 1)},
        (1, 0, 1): {(0, 0, 1), (1, 1, 1), (1, 0, 0)},
        (1, 1, 0): {(0, 1, 0), (1, 0, 0), (1, 1, 1)},
        (1, 1, 1): {(0, 1, 1), (1, 0, 1), (1, 1, 0)},
    }
    for idea_no in range(1, 8):
        g = Grid.from_idea(idea_no)
        assert g.sizes == (2, 2, 2)
        assert g.count == 8
        assert g.names[0] == "k"
        for setting, num in expected_222_nums.items():
            assert g.number(setting) == num
            assert g.setting_from_number(num) == setting
            assert set(g.neighbours(setting)) == expected_222_nbs[setting]

    expected_8_nums: dict[tuple[int, int, int], int] = {
        (0, 0, 0): 1,
        (0, 0, 1): 2,
        (0, 1, 0): 3,
        (0, 1, 1): 4,
        (0, 2, 0): 5,
        (0, 2, 1): 6,
        (0, 3, 0): 7,
        (0, 3, 1): 8,
        (1, 0, 0): 9,
        (1, 0, 1): 10,
        (1, 1, 0): 11,
        (1, 1, 1): 12,
        (1, 2, 0): 13,
        (1, 2, 1): 14,
        (1, 3, 0): 15,
        (1, 3, 1): 16,
    }
    expected_8_nbs: dict[tuple[int, int, int], set[tuple[int, int, int]]] = {
        (0, 0, 0): {(0, 1, 0), (0, 0, 1)},
        (0, 0, 1): {(0, 1, 1), (0, 0, 0)},
        (0, 1, 0): {(0, 0, 0), (0, 2, 0), (0, 1, 1)},
        (0, 1, 1): {(0, 0, 1), (0, 2, 1), (0, 1, 0)},
        (0, 2, 0): {(0, 1, 0), (0, 3, 0), (0, 2, 1)},
        (0, 2, 1): {(0, 1, 1), (0, 3, 1), (0, 2, 0)},
        (0, 3, 0): {(0, 2, 0), (0, 3, 1)},
        (0, 3, 1): {(0, 2, 1), (0, 3, 0)},
        (1, 0, 0): {(1, 1, 0), (1, 0, 1)},
        (1, 0, 1): {(1, 1, 1), (1, 0, 0)},
        (1, 1, 0): {(1, 0, 0), (1, 2, 0), (1, 1, 1)},
        (1, 1, 1): {(1, 0, 1), (1, 2, 1), (1, 1, 0)},
        (1, 2, 0): {(1, 1, 0), (1, 3, 0), (1, 2, 1)},
        (1, 2, 1): {(1, 1, 1), (1, 3, 1), (1, 2, 0)},
        (1, 3, 0): {(1, 2, 0), (1, 3, 1)},
        (1, 3, 1): {(1, 2, 1), (1, 3, 0)},
    }
    g8 = Grid.from_idea(8)
    assert g8.sizes == (2, 4, 2)
    assert g8.count == 16
    assert g8.names[0] == "source"
    for setting, num in expected_8_nums.items():
        assert g8.number(setting) == num
        assert g8.setting_from_number(num) == setting
        assert set(g8.neighbours(setting)) == expected_8_nbs[setting]

    expected_8_1_nums: dict[tuple[int, int, int], int] = {
        (0, 0, 0): 1,
        (0, 0, 1): 2,
        (0, 1, 0): 3,
        (0, 1, 1): 4,
        (0, 2, 0): 5,
        (0, 2, 1): 6,
        (0, 3, 0): 7,
        (0, 3, 1): 8,
    }
    expected_8_1_nbs: dict[tuple[int, int, int], set[tuple[int, int, int]]] = {
        (0, 0, 0): {(0, 1, 0), (0, 0, 1)},
        (0, 0, 1): {(0, 1, 1), (0, 0, 0)},
        (0, 1, 0): {(0, 0, 0), (0, 2, 0), (0, 1, 1)},
        (0, 1, 1): {(0, 0, 1), (0, 2, 1), (0, 1, 0)},
        (0, 2, 0): {(0, 1, 0), (0, 3, 0), (0, 2, 1)},
        (0, 2, 1): {(0, 1, 1), (0, 3, 1), (0, 2, 0)},
        (0, 3, 0): {(0, 2, 0), (0, 3, 1)},
        (0, 3, 1): {(0, 2, 1), (0, 3, 0)},
    }
    g8_1 = Grid.from_idea(8, sources=1)
    assert g8_1.sizes == (1, 4, 2)
    assert g8_1.count == 8
    assert g8_1.names[0] == "source"
    for setting, num in expected_8_1_nums.items():
        assert g8_1.number(setting) == num
        assert g8_1.setting_from_number(num) == setting
        assert set(g8_1.neighbours(setting)) == expected_8_1_nbs[setting]
    with pytest.raises(ValueError):
        Grid.from_idea(8, sources=3)


def test_trial_cli_scaled_output_and_constants(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert sj.LOWER_END_SEED == 68802
    assert sj.CHANCE_SEED == 68803
    assert sj.TRIAL_SEED == 68804
    assert sj.TIME_TRIAL_SEED == 68960
    assert sj.TIME_CHANCE_SEED == 68961
    assert sj.TIME_LOWER_SEED == 68962
    assert BLOCK_DAYS == 10

    # Refusal of any registered seed when ideas_scale < 1 (checked before any draw).
    draw_calls = 0

    def _no_draw(*_args: object, **_kwargs: object) -> None:
        nonlocal draw_calls
        draw_calls += 1
        raise AssertionError("default_rng must not be called for refused seed")

    with monkeypatch.context() as mp:
        mp.setattr(sj.np.random, "default_rng", _no_draw)
        for bad_kwargs in (
            {"trial_seed": sj.TRIAL_SEED, "chance_seed": TEST_CHANCE_SEED, "lower_seed": TEST_LOWER_SEED},
            {"trial_seed": TEST_TRIAL_SEED, "chance_seed": sj.CHANCE_SEED, "lower_seed": TEST_LOWER_SEED},
            {"trial_seed": TEST_TRIAL_SEED, "chance_seed": TEST_CHANCE_SEED, "lower_seed": sj.LOWER_END_SEED},
        ):
            with pytest.raises(ValueError, match="registered seed"):
                run_trial(ideas_scale=0.5, paths=10, rows=10, **bad_kwargs)
    assert draw_calls == 0

    res = run_trial(
        ideas_scale=0.01,
        trial_seed=TEST_TRIAL_SEED,
        chance_seed=TEST_CHANCE_SEED,
        lower_seed=TEST_LOWER_SEED,
        paths=30,
        rows=30,
    )
    assert res.scaled is True
    assert len(res.groups) == 7
    by_edge = {grp.edge_bp: grp for grp in res.groups}
    assert set(by_edge.keys()) == {0.0, COSTS_ONLY_EDGE_BP, 6.0, 7.0, 8.0, 10.0, 12.0}
    assert res.bar_edge_10_share == by_edge[10.0].share
    assert res.bar_costs_only_share == by_edge[COSTS_ONLY_EDGE_BP].share
    assert {edge: g_seed for edge, _cnt, g_seed in sj.TRIAL_GROUPS} == {
        0.0: 0,
        COSTS_ONLY_EDGE_BP: 1,
        6.0: 2,
        8.0: 3,
        10.0: 4,
        12.0: 5,
        7.0: 6,
    }
    with monkeypatch.context() as mp:
        mp.setattr(sj, "TRIAL_GROUPS", tuple(reversed(sj.TRIAL_GROUPS)))
        res_rev = run_trial(
            ideas_scale=0.01,
            trial_seed=TEST_TRIAL_SEED,
            chance_seed=TEST_CHANCE_SEED,
            lower_seed=TEST_LOWER_SEED,
            paths=30,
            rows=30,
        )
    assert res_rev.bar_edge_10_share == res.bar_edge_10_share
    assert res_rev.bar_costs_only_share == res.bar_costs_only_share
    assert res.exit_code == 0

    # Scaled CLI run prints time and memory only, with exit code 0 and no results.
    monkeypatch.setattr(sj, "TIME_TRIAL_SEED", 68900)
    monkeypatch.setattr(sj, "TIME_CHANCE_SEED", 68901)
    monkeypatch.setattr(sj, "TIME_LOWER_SEED", 68902)
    monkeypatch.setattr(sj, "TRIAL_PATHS", 20)
    monkeypatch.setattr(sj, "TRIAL_ROWS", 20)
    code = main(["trial", "--ideas-scale", "0.005"])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert len(lines) == 5
    assert lines[0] == "SCALED 0.005"
    assert lines[1] == "IDEAS 15"
    assert re.fullmatch(r"SECONDS [0-9]+\.[0-9]", lines[2]) is not None
    assert re.fullmatch(r"MIB [0-9]+", lines[3]) is not None
    assert lines[4] == "TRIAL_TIME_DONE 0"
    for forbidden in ("GROUP", "ONLY_FAIL", "BAR"):
        assert all(forbidden not in line for line in lines)

    # Full trial report format tested on a hand-built result, and scale=1 passes registered seeds.
    hand_groups = tuple(
        sj.TrialGroupResult(
            edge_bp=edge,
            ideas=cnt,
            through_c=10,
            through_e=5 if edge != 10.0 else 120,
            share=(5 if edge != 10.0 else 120) / cnt,
        )
        for edge, cnt, _gs in sj.TRIAL_GROUPS
    )
    hand_result = sj.TrialResult(
        scaled=False,
        ideas_scale=1.0,
        groups=hand_groups,
        only_fail_c=dict.fromkeys(sj._STEP_C_COND_KEYS, 1),
        only_fail_e={key: 2 for key, _num in sj._STEP_E_COND_SPECS},
        bar_edge_10_share=0.60,
        bar_edge_10_met=True,
        bar_costs_only_share=0.005,
        bar_costs_only_met=True,
        exit_code=0,
    )
    report_lines = sj._format_trial_report(hand_result)
    assert len([line for line in report_lines if line.startswith("GROUP ")]) == 7
    assert len([line for line in report_lines if line.startswith("ONLY_FAIL ")]) == 15
    assert report_lines[-3] == "BAR edge 10 bp share 0.6000 at least 0.50 met"
    assert report_lines[-2] == "BAR costs only share 0.0050 at most 0.05 met"
    assert report_lines[-1] == "TRIAL_DONE 0"

    recorded: list[dict[str, object]] = []

    def _fake_run_trial(**kwargs: object) -> sj.TrialResult:
        recorded.append(dict(kwargs))
        return hand_result

    with monkeypatch.context() as mp:
        mp.setattr(sj, "run_trial", _fake_run_trial)
        code_full = main(["trial"])
    captured_full = capsys.readouterr()
    assert code_full == 0
    assert captured_full.err == ""
    assert len(recorded) == 1
    assert recorded[0] == {
        "ideas_scale": 1.0,
        "trial_seed": sj.TRIAL_SEED,
        "chance_seed": sj.CHANCE_SEED,
        "lower_seed": sj.LOWER_END_SEED,
        "paths": sj.TRIAL_PATHS,
        "rows": sj.TRIAL_ROWS,
    }
    assert captured_full.out.splitlines() == report_lines
