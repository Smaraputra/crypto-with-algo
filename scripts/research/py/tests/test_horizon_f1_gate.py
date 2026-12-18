"""horizon-f1 fit gate and shift nulls: the orchestration against a slow reference written from rules 2, 4 and 5.

The reference (ref_run) decides by itself which days train which judged day, which seconds count in each mode and how
a rotation moves features, with explicit index arithmetic. Both sides use horizon/f1/fit.py for the fit itself, which
has its own independent reference in test_horizon_f1_fit.py.
"""

from __future__ import annotations

import ast
import datetime as dt
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, fit, gate, lock, readings

S = lock.DAY_S
FIRST = lock.READ_FIRST_DATE
J0 = lock.JUDGE_FIRST_DATE
KEPT_INDEX = {1, 3, 5, 8}  # days of the span (by index) on which every coin reaches 80% usable


def day_at(i: int) -> dt.date:
    return FIRST + dt.timedelta(days=i)


class Synth:
    """A provider of deterministic synthetic blocks, generated again on every call (nothing is held)."""

    def __init__(self, seed: int = 7, sol_blind: bool = False, scramble_from: dt.date | None = None):
        self.seed, self.sol_blind, self.scramble_from = seed, sol_blind, scramble_from
        self.calls: list[tuple[dt.date, str]] = []

    def __call__(self, day: dt.date, coin: str) -> gate.CoinDay:
        self.calls.append((day, coin))
        i = (day - FIRST).days
        c = lock.COINS.index(coin)
        salt = 1 if (self.scramble_from is not None and day >= self.scramble_from) else 0
        rng = np.random.default_rng([self.seed, i, c, salt])
        x = rng.normal(0.0, 1.0, (S, lock.FEATURES))
        good_day = i in KEPT_INDEX
        lighter_ok = rng.random(S) < (0.95 if (good_day or coin != "SOL") else 0.80)
        binance_ok = rng.random(S) < 0.95
        usable = lighter_ok & binance_ok & (rng.random(S) >= 0.01)
        base = 0.3 * x[:, 0] + 0.25 * x[:, 20]
        y = np.empty((S, 6))
        for col in range(6):
            y[:, col] = (1.0 + c) * (base + rng.normal(0.0, 1.0, S))
        y[rng.random(S) < 0.03] = np.nan
        y[-61:] = np.nan
        if self.sol_blind and coin == "SOL":
            y[rng.random(S) < 0.97] = np.nan
        x[~lighter_ok, : lock.LIGHTER_FEATURES] = np.nan
        x[~binance_ok, lock.LIGHTER_FEATURES :] = np.nan
        return gate.CoinDay(x=x, y=y, usable=usable, lighter_ok=lighter_ok, binance_ok=binance_ok)


# ---------------------------------------------------------------- the reference


def ref_rows(block: gate.CoinDay, col: int, mode: str, off: int, need_target: bool):
    src = (np.arange(S) - off) % S  # second t takes what second t - off holds
    if mode == "usable":
        x, counts = block.x, block.usable.copy()
    elif mode == "full_null":
        x, counts = block.x[src], block.usable[src]
    else:
        x = np.hstack([block.x[:, :14], block.x[src][:, 14:]])
        counts = block.lighter_ok & block.binance_ok[src]
    y = block.y[:, col]
    if need_target:
        counts = counts & np.isfinite(y)
    sec = np.flatnonzero(counts)
    return sec, x[sec], y[sec]


def ref_kept(provider) -> dict[dt.date, bool]:
    out = {}
    for d in data.span_dates():
        out[d] = all(provider(d, c).usable.sum() / S >= 0.8 for c in lock.COINS)
    return out


def ref_run(provider, h: int, mode: str, offsets, kept, days):
    col = readings.NULL_HORIZONS_S.index(h)
    span = list(data.span_dates())
    off = (lambda d: 0) if offsets is None else (lambda d: int(offsets[span.index(d)]))
    tot = {"sse_full": 0.0, "sse_base": 0.0, "sst": 0.0, "rows": 0, "blind": 0}
    per_day = {}
    for d in sorted(days):
        train = [d - dt.timedelta(days=b) for b in range(7, 0, -1)]
        train = [td for td in train if kept.get(td, False)]
        if len(train) < 3:
            continue
        sets = []
        for td in train:
            rows = {}
            for c in lock.COINS:
                _, x, y = ref_rows(provider(td, c), col, mode, off(td), True)
                if len(y):
                    rows[c] = (x, y)
            sets.append(rows)
        models = fit.fit_models(sets)
        day_sum = {"sse_full": 0.0, "sse_base": 0.0, "sst": 0.0, "rows": 0, "blind": 0, "train": train}
        day_sum["coef"] = models["full"].coef.copy()
        day_sum["k"] = models["full"].k
        day_sum["forecasts"] = {}
        for c in lock.COINS:
            sec, x, y = ref_rows(provider(d, c), col, mode, off(d), False)
            has = np.isfinite(y)
            if c not in models["full"].scaling:
                day_sum["blind"] += int(has.sum())
                continue
            f_full = fit.forecast_star(models["full"], c, x)
            f_base = fit.forecast_star(models["baseline"], c, x)
            ystar = y[has] / models["full"].scaling[c].s_coin
            day_sum["sse_full"] += float(np.sum((ystar - f_full[has]) ** 2))
            day_sum["sse_base"] += float(np.sum((ystar - f_base[has]) ** 2))
            day_sum["sst"] += float(np.sum(ystar**2))
            day_sum["rows"] += int(has.sum())
            day_sum["forecasts"][c] = (sec, f_full, f_base)
        for key in ("sse_full", "sse_base", "sst", "rows", "blind"):
            tot[key] += day_sum[key]
        per_day[d] = day_sum
    tot["r2_full"] = 1.0 - tot["sse_full"] / tot["sst"] if tot["sst"] > 0 else float("nan")
    tot["r2_base"] = 1.0 - tot["sse_base"] / tot["sst"] if tot["sst"] > 0 else float("nan")
    return tot, per_day


def assert_run(got: gate.HorizonFit, ref) -> None:
    tot, per_day = ref
    for name in ("sse_full", "sse_base", "sst", "r2_full", "r2_base"):
        assert getattr(got, name) == pytest.approx(tot[name], rel=1e-10), name
    assert got.increment == pytest.approx(tot["r2_full"] - tot["r2_base"], rel=1e-9, abs=1e-12)
    assert got.rows == tot["rows"] and got.rows_without_forecast == tot["blind"]
    if got.days:
        assert [r.day for r in got.days] == sorted(per_day)
        for r in got.days:
            want = per_day[r.day]
            assert list(r.train_days) == want["train"]
            assert np.array_equal(r.models["full"].coef, want["coef"]) and r.models["full"].k == want["k"]
            assert r.rows == want["rows"] and r.sst == pytest.approx(want["sst"], rel=1e-10)
            assert set(r.forecasts) == set(want["forecasts"]) == set(r.s_coin)
            for c, (sec, f_full, f_base) in want["forecasts"].items():
                assert np.array_equal(r.forecasts[c]["seconds"], sec)
                assert np.array_equal(r.forecasts[c]["full"], f_full)
                assert np.array_equal(r.forecasts[c]["baseline"], f_base)
                assert r.s_coin[c] == r.models["full"].scaling[c].s_coin


DAYS = [J0, J0 + dt.timedelta(days=2), J0 + dt.timedelta(days=4)]  # the last one has only two kept days before it


@pytest.fixture(scope="module")
def kept():
    return gate.kept_training_days(Synth())


# ---------------------------------------------------------------- days


def test_kept_training_days_need_every_coin(kept):
    assert kept == ref_kept(Synth())
    assert [i for i, d in enumerate(data.span_dates()) if kept[d]] == sorted(KEPT_INDEX)
    assert len(kept) == readings.SPAN_DAYS == 35


def test_kept_day_threshold_is_exactly_eighty_percent():
    def provider_with(n_usable: int):
        def provider(day, coin):
            usable = np.zeros(S, dtype=bool)
            usable[: n_usable if coin == "ETH" else S] = True
            return gate.CoinDay(np.zeros((S, 25)), np.zeros((S, 6)), usable, usable, usable)

        return provider

    assert all(gate.kept_training_days(provider_with(69_120)).values())
    assert not any(gate.kept_training_days(provider_with(69_119)).values())
    # asked for some days only: the others are not kept, and the provider is never asked about them
    some = data.span_dates()[:2]
    asked: list = []

    def counting(day, coin):
        asked.append(day)
        return provider_with(69_120)(day, coin)

    part = gate.kept_training_days(counting, some)
    assert set(part) == set(data.span_dates()) and [d for d in part if part[d]] == list(some)
    assert set(asked) == set(some)


def test_training_days_and_judged_days():
    kept = {day_at(i): i in KEPT_INDEX for i in range(35)}
    assert gate.training_days(kept, day_at(7)) == [day_at(1), day_at(3), day_at(5)]
    assert gate.training_days(kept, day_at(9)) == [day_at(3), day_at(5), day_at(8)]
    assert gate.training_days(kept, day_at(11)) is None  # only days 5 and 8 in its seven days
    assert gate.training_days(kept, day_at(8)) == [day_at(1), day_at(3), day_at(5)]  # the day itself never trains
    assert gate.training_days({day_at(i): True for i in range(4, 7)}, day_at(7)) == [day_at(4), day_at(5), day_at(6)]
    assert gate.training_days({day_at(i): True for i in range(0, 35)}, day_at(20)) == [day_at(i) for i in range(13, 20)]
    assert gate.training_days({}, day_at(7)) is None
    j = gate.judged_days()
    assert len(j) == 28 and j[0] == lock.JUDGE_FIRST_DATE and j[-1] == lock.JUDGE_LAST_DATE


# ---------------------------------------------------------------- rotation and rows


def test_null_offsets_are_the_registered_draws():
    for draw in (1, 2, 200):
        want = np.random.default_rng(lock.NULL_SEED + draw).integers(600, 21_601, size=35)
        got = gate.null_offsets(draw)
        assert np.array_equal(got, want) and got.dtype == np.int64 and got.shape == (35,)
        assert got.min() >= lock.SHIFT_MIN_S and got.max() <= lock.SHIFT_MAX_S
    assert not np.array_equal(gate.null_offsets(1), gate.null_offsets(2))
    for bad in (0, 201, -1):
        with pytest.raises(ValueError):
            gate.null_offsets(bad)


def test_rotate_moves_a_value_forward_by_the_offset():
    a = np.arange(S)
    r = gate.rotate(a, 600)
    assert r[600] == 0 and r[0] == S - 600 and r[S - 1] == S - 601
    two = np.stack([a, 10 * a], axis=1)
    assert gate.rotate(two, 7)[7].tolist() == [0, 0] and gate.rotate(two, 7)[8].tolist() == [1, 10]
    assert gate.rotate(a, 0) is a


def marked_block() -> gate.CoinDay:
    """Every feature of second t holds t, so a rotation can be read off the values."""
    x = np.repeat(np.arange(S, dtype=np.float64)[:, None], lock.FEATURES, axis=1)
    y = np.repeat(np.arange(S, dtype=np.float64)[:, None] + 0.5, 6, axis=1)
    y[5] = np.nan
    usable = np.ones(S, dtype=bool)
    usable[0:10] = False
    lighter_ok = np.ones(S, dtype=bool)
    lighter_ok[100:110] = False
    binance_ok = np.ones(S, dtype=bool)
    binance_ok[0:10] = False
    return gate.CoinDay(x, y, usable, lighter_ok, binance_ok)


def test_day_rows_in_each_mode():
    b = marked_block()
    sec, x, y = gate.day_rows(b, 1, "usable", 0, True)
    assert sec[0] == 10 and len(sec) == S - 10 and np.array_equal(x[:, 3], sec) and np.array_equal(y, sec + 0.5)
    sec, x, y = gate.day_rows(b, 1, "usable", 0, False)
    assert len(sec) == S - 10 and sec.dtype == np.int64 and x.shape == (S - 10, 25)

    # full null: features and the usable flag of second t are those of second t - 600; the target stays
    sec, x, y = gate.day_rows(b, 1, "full_null", 600, True)
    assert not set(range(600, 610)) & set(sec.tolist()) and 5 not in sec and 0 in sec and 610 in sec
    assert np.array_equal(x[:, 0], (sec - 600) % S) and np.array_equal(x[:, 24], (sec - 600) % S)
    assert np.array_equal(y, sec + 0.5)
    sec_all, _, y_all = gate.day_rows(b, 1, "full_null", 600, False)
    assert 5 in sec_all and math.isnan(y_all[sec_all.tolist().index(5)]) and len(sec_all) == len(sec) + 1

    # Binance-only null: Lighter columns stay, Binance columns rotate; the three conditions of R5.5 and no other
    sec, x, y = gate.day_rows(b, 1, "binance_null", 600, True)
    gone = set(range(100, 110)) | set(range(600, 610)) | {5}
    assert not gone & set(sec.tolist()) and len(sec) == S - len(gone)
    assert set(range(0, 5)) <= set(sec.tolist())  # the usable flag (False for seconds 0 to 9) is not a condition
    assert np.array_equal(x[:, 13], sec) and np.array_equal(x[:, 14], (sec - 600) % S)
    assert np.array_equal(y, sec + 0.5)
    sec0, x0, _ = gate.day_rows(b, 1, "binance_null", 0, True)
    assert len(sec0) == S - 20 and np.array_equal(x0[:, 14], sec0)  # second 5 is already among 0 to 9


def test_day_rows_refuses_bad_calls():
    b = marked_block()
    with pytest.raises(ValueError):
        gate.day_rows(b, 1, "usable", 600, True)
    with pytest.raises(ValueError):
        gate.day_rows(b, 1, "shuffle", 0, True)
    b.x[50, 3] = np.nan  # a counting second with an undefined feature: the flags and the features disagree
    with pytest.raises(ValueError):
        gate.day_rows(b, 1, "usable", 0, True)


# ---------------------------------------------------------------- runs against the reference


def test_real_run_matches_the_reference(kept):
    got = gate.run_fit(Synth(), 10, kept=kept, days=DAYS)
    assert_run(got, ref_run(Synth(), 10, "usable", None, kept, DAYS))
    assert [r.day for r in got.days] == DAYS[:2] and got.mode == "usable" and got.horizon_s == 10
    assert got.r2_full > 0.1 and got.increment > 0.02 and got.rows > 300_000 and got.rows_without_forecast == 0
    assert set(got.days[0].forecasts) == set(lock.COINS)
    # forecasts are kept for every usable second of the judged day, with a target or not
    b = Synth()(DAYS[0], "BTC")
    assert np.array_equal(got.days[0].forecasts["BTC"]["seconds"], np.flatnonzero(b.usable))
    assert got.rows < sum(len(got.days[i].forecasts[c]["seconds"]) for i in range(2) for c in lock.COINS)


def test_another_horizon_uses_its_own_target_column(kept):
    a = gate.run_fit(Synth(), 5, kept=kept, days=DAYS[:1])
    assert_run(a, ref_run(Synth(), 5, "usable", None, kept, DAYS[:1]))
    b = gate.run_fit(Synth(), 60, kept=kept, days=DAYS[:1])
    assert_run(b, ref_run(Synth(), 60, "usable", None, kept, DAYS[:1]))
    assert a.sst != b.sst


def test_nulls_match_the_reference_and_break_the_link(kept):
    real = gate.run_fit(Synth(), 10, kept=kept, days=DAYS[:1], keep_days=False)
    offsets = gate.null_offsets(3)
    full = gate.run_fit(Synth(), 10, "full_null", offsets, kept=kept, days=DAYS[:1], keep_days=False)
    assert_run(full, ref_run(Synth(), 10, "full_null", offsets, kept, DAYS[:1]))
    assert full.days == [] and abs(full.r2_full) < 0.01 < real.r2_full

    bnc = gate.null_run(Synth(), 10, "binance_null", 3, kept=kept, days=DAYS[:1])
    assert_run(bnc, ref_run(Synth(), 10, "binance_null", offsets, kept, DAYS[:1]))
    zero = np.zeros(readings.SPAN_DAYS, dtype=np.int64)
    bnc0 = gate.run_fit(Synth(), 10, "binance_null", zero, kept=kept, days=DAYS[:1], keep_days=False)
    assert_run(bnc0, ref_run(Synth(), 10, "binance_null", zero, kept, DAYS[:1]))
    # the Lighter part of the link survives the Binance-only rotation, the Binance part does not
    assert bnc.r2_base == pytest.approx(bnc0.r2_base, abs=0.01) and bnc.r2_base > 0.05
    assert abs(bnc.increment) < 0.005 < bnc0.increment
    # with every offset zero the Binance-only rows differ from the usable rows only by the gaps-file seconds
    assert bnc0.rows > real.rows and bnc0.rows < 1.03 * real.rows

    again = gate.null_run(Synth(), 10, "full_null", 3, kept=kept, days=DAYS[:1])
    assert again.sse_full == full.sse_full and again.sst == full.sst and again.mode == "full_null"


def test_a_coin_left_out_of_the_final_fit_is_counted_not_scored(kept):
    blind = Synth(sol_blind=True)
    got = gate.run_fit(blind, 10, kept=kept, days=DAYS[:1])
    assert_run(got, ref_run(Synth(sol_blind=True), 10, "usable", None, kept, DAYS[:1]))
    assert set(got.days[0].forecasts) == {"BTC", "ETH"} and got.rows_without_forecast > 1_000
    assert got.days[0].rows_without_forecast == got.rows_without_forecast


# ---------------------------------------------------------------- nothing from the judged day or later


def test_the_model_of_a_day_sees_only_earlier_days(kept):
    base = gate.run_fit(Synth(), 10, kept=kept, days=DAYS[:2])
    # change every block from the first judged day on (features, flags' draws and targets)
    changed = gate.run_fit(Synth(scramble_from=DAYS[0]), 10, kept=kept, days=DAYS[:2])
    m0, c0 = base.days[0].models["full"], changed.days[0].models["full"]
    assert np.array_equal(m0.coef, c0.coef) and m0.k == c0.k and m0.valid_sse == c0.valid_sse
    assert base.days[0].sst != changed.days[0].sst  # the judged day's own rows did change
    # change only the second judged day on: the first judged day is untouched in every number
    later = gate.run_fit(Synth(scramble_from=DAYS[1]), 10, kept=kept, days=DAYS[:2])
    assert later.days[0].sse_full == base.days[0].sse_full and later.days[0].sst == base.days[0].sst
    assert np.array_equal(later.days[1].models["full"].coef, base.days[1].models["full"].coef)


def test_a_judged_day_that_is_itself_a_kept_day_does_not_train_its_own_model(kept):
    """Day 8 of the span is a kept training day AND a judged day: its model is fitted on days 1, 3 and 5 only."""
    d = day_at(8)
    assert kept[d] and d in gate.judged_days()
    p = Synth()
    got = gate.run_fit(p, 10, kept=kept, days=[d])
    assert_run(got, ref_run(Synth(), 10, "usable", None, kept, [d]))
    assert got.days[0].train_days == (day_at(1), day_at(3), day_at(5))
    # the judged day's block is read once, for its forecasts, and never as a training day
    assert sorted({day for day, _ in p.calls}) == [day_at(1), day_at(3), day_at(5), d]
    changed = gate.run_fit(Synth(scramble_from=d), 10, kept=kept, days=[d])
    assert np.array_equal(changed.days[0].models["full"].coef, got.days[0].models["full"].coef)
    assert changed.days[0].models["full"].valid_sse == got.days[0].models["full"].valid_sse
    assert changed.days[0].sst != got.days[0].sst
    # and under a null as well
    full = gate.null_run(Synth(), 10, "full_null", 5, kept=kept, days=[d])
    full_changed = gate.null_run(Synth(scramble_from=d), 10, "full_null", 5, kept=kept, days=[d])
    assert_run(full, ref_run(Synth(), 10, "full_null", gate.null_offsets(5), kept, [d]))
    assert full.sst != full_changed.sst


def test_the_provider_is_asked_only_for_what_a_day_needs(kept):
    p = Synth()
    got = gate.run_fit(p, 10, kept=kept, days=DAYS)
    asked = set(p.calls)
    want = set()
    for r in got.days:
        want |= {(d, c) for d in (*r.train_days, r.day) for c in lock.COINS}
    assert asked == want
    assert len(p.calls) == len(asked)  # each block fetched once: day 3 and day 5 serve both judged days
    assert max(d for d, _ in asked) == DAYS[1]  # the day without a model is never read
    for r in got.days:
        assert all(td < r.day and kept[td] for td in r.train_days) and len(r.train_days) >= lock.TRAIN_MIN_DAYS


def test_run_fit_refuses_bad_calls(kept):
    p = Synth()
    zero = np.zeros(readings.SPAN_DAYS, dtype=np.int64)
    with pytest.raises(ValueError):
        gate.run_fit(p, 7, kept=kept, days=DAYS[:1])
    with pytest.raises(ValueError):
        gate.run_fit(p, 10, "shuffle", kept=kept, days=DAYS[:1])
    with pytest.raises(ValueError):
        gate.run_fit(p, 10, "usable", zero, kept=kept, days=DAYS[:1])
    with pytest.raises(ValueError):
        gate.run_fit(p, 10, "full_null", None, kept=kept, days=DAYS[:1])
    with pytest.raises(ValueError):
        gate.run_fit(p, 10, "full_null", zero[:-1], kept=kept, days=DAYS[:1])
    with pytest.raises(ValueError):
        gate.run_fit(p, 10, "full_null", zero + S, kept=kept, days=DAYS[:1])
    with pytest.raises(ValueError):
        gate.run_fit(p, 10, kept=kept, days=[lock.READ_FIRST_DATE])
    with pytest.raises(ValueError):
        gate.null_run(p, 10, "usable", 3, kept=kept, days=DAYS[:1])
    assert p.calls == []  # every refusal comes before a block is read
    none = gate.run_fit(p, 10, kept=kept, days=[DAYS[2]])
    assert none.days == [] and none.rows == 0 and math.isnan(none.r2_full) and math.isnan(none.increment)


def test_imports_stay_inside_the_package():
    tree = ast.parse(Path(gate.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= {"data", "fit", "lock", "readings", "stats"}
            else:
                seen.add(node.module)
    assert seen <= {"__future__", "collections.abc", "dataclasses", "datetime", "math", "numpy", "typing"}, seen
