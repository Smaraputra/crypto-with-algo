"""horizon-f1 pipeline stages: the wiring of fits, nulls, simulations and verdicts against direct calls of the
modules it wires (each of which has its own reference test)."""

from __future__ import annotations

import ast
import dataclasses
import datetime as dt
import json
import math
import shutil
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, fills, gate, grid, lock, pipeline, readings, report, stats, trade, verdict

S = lock.DAY_S
N = grid.N_TICKS
FIRST = lock.READ_FIRST_DATE
J0 = lock.JUDGE_FIRST_DATE
KEPT_INDEX = {1, 3, 5, 8}
DAYS = [J0, J0 + dt.timedelta(days=2), J0 + dt.timedelta(days=4)]  # the third has no model


def block(day: dt.date, coin: str) -> gate.CoinDay:
    """A deterministic synthetic block with a link from one Lighter and one Binance feature to every target."""
    i, c = (day - FIRST).days, lock.COINS.index(coin)
    rng = np.random.default_rng([11, i, c])
    x = rng.normal(0.0, 1.0, (S, lock.FEATURES))
    lighter_ok = rng.random(S) < (0.95 if (i in KEPT_INDEX or coin != "SOL") else 0.80)
    binance_ok = rng.random(S) < 0.95
    usable = lighter_ok & binance_ok & (rng.random(S) >= 0.01)
    base = 0.3 * x[:, 0] + 0.25 * x[:, 20]
    y = np.empty((S, 6))
    for col in range(6):
        y[:, col] = (1.0 + c) * (base + rng.normal(0.0, 1.0, S))
    y[rng.random(S) < 0.03] = np.nan
    y[-61:] = np.nan
    x[~lighter_ok, : lock.LIGHTER_FEATURES] = np.nan
    x[~binance_ok, lock.LIGHTER_FEATURES :] = np.nan
    return gate.CoinDay(x=x, y=y, usable=usable, lighter_ok=lighter_ok, binance_ok=binance_ok)


def flat_grid(day: dt.date) -> grid.VenueGrid:
    """The Lighter rows of a day and the next: one book 0.2 bps wide, frames 120 ms old."""
    start = data.day_start_ms(day)
    n = 2 * N
    t = start + 100 * np.arange(n, dtype=np.int64)
    return grid.VenueGrid(
        start_ms=start,
        claimed=np.ones(n, dtype=bool),
        present=np.ones(n, dtype=bool),
        st=t + 5,
        exch=t - 120,
        recv=t - 10,
        bid=np.full(n, 100.0),
        ask=np.full(n, 100.002),
        bid_sz=np.full(n, 5.0),
        ask_sz=np.full(n, 5.0),
        rt100=np.full(n, 1.0),
        duplicates=0,
    )


SPREAD = 10_000.0 * 0.002 / 100.001


def decisions(day: dt.date, coin: str):
    b = block(day, coin)
    st = np.where(b.usable, data.day_start_ms(day) + 1_000 * np.arange(S, dtype=np.int64) + 5, data.MISSING_TIME)
    return st, np.where(b.usable, SPREAD, np.nan), b.usable


@pytest.fixture(scope="module")
def kept():
    return {FIRST + dt.timedelta(days=i): i in KEPT_INDEX for i in range(readings.SPAN_DAYS)}


@pytest.fixture(scope="module")
def fits(kept):
    return pipeline.fit_all(block, kept, draws=1, days=DAYS, horizons=lock.HORIZONS_S)


@pytest.fixture(scope="module")
def sims(fits):
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    calls = []

    def counted(day, coin):
        calls.append((day, coin))
        return decisions(day, coin)

    out = pipeline.simulate_all(real, counted, ((d, {c: flat_grid(d) for c in lock.COINS}) for d in DAYS))
    return out, calls


# ---------------------------------------------------------------- specs


def test_sim_specs():
    specs = pipeline.sim_specs()
    names = [s.name for s in specs]
    assert len(specs) == 39 and len(set(names)) == 39
    assert names[:13] == [
        "F-5",
        "F-5/late",
        "F-5/delay-300",
        "F-5/delay-400",
        "F-5/delay-500",
        "F-5/delay-700",
        "F-5/delay-1000",
        "F-5/delay-1500",
        "F-5/threshold-0.5",
        "F-5/threshold-1.5",
        "F-5/threshold-2.0",
        "F-5/baseline",
        "F-5/placebo",
    ]
    by = {s.name: s for s in specs}
    assert by["F-10"] == pipeline.SimSpec("F-10", 10, lock.FILL_DELAY_MS, 1.0, "full")
    assert by["F-30/late"] == pipeline.SimSpec("F-30/late", 30, lock.LATE_FILL_MS, 1.0, "full")
    assert by["F-30/delay-1500"].delay_ms == 1_500 and by["F-10/threshold-2.0"].threshold == 2.0
    assert by["F-5/baseline"].model == "baseline" and by["F-5/placebo"].model == "placebo"
    assert {s.horizon_s for s in specs} == set(lock.HORIZONS_S)
    assert tuple(s.name for s in specs if "/" not in s.name) == lock.TRIAL_IDS


# ---------------------------------------------------------------- fits and nulls


def test_fit_all_is_the_gate_runs(kept, fits):
    assert list(fits) == list(lock.HORIZONS_S)
    f = fits[10]
    real = gate.run_fit(block, 10, kept=kept, days=DAYS)
    assert f.real.sse_full == real.sse_full and f.real.sst == real.sst and [r.day for r in f.real.days] == DAYS[:2]
    zero = np.zeros(readings.SPAN_DAYS, dtype=np.int64)
    b0 = gate.run_fit(block, 10, "binance_null", zero, kept=kept, days=DAYS, keep_days=False)
    assert f.binance_real.sse_full == b0.sse_full and f.binance_real.rows == b0.rows and f.binance_real.days == []
    full1 = gate.null_run(block, 10, "full_null", 1, kept=kept, days=DAYS)
    bnc1 = gate.null_run(block, 10, "binance_null", 1, kept=kept, days=DAYS)
    assert f.full_null.shape == (1, 3) and f.binance_null.shape == (1,)
    assert f.full_null[0].tolist() == [full1.r2_full, full1.r2_base, full1.increment]
    assert f.binance_null[0] == bnc1.increment
    assert f.real.r2_full > 0.1 > abs(f.full_null[0, 0])


def test_checkpoints_are_used_and_written(kept):
    saved: dict[str, list[float]] = {}
    asked: list[str] = []

    def load(key: str):
        asked.append(key)
        return {"full_null/10/1": [9.0, 8.0, 7.0], "binance_null/10/2": [6.0]}.get(key)

    out = pipeline.fit_all(block, kept, draws=2, days=DAYS[:1], horizons=(10,), load=load, save=saved.__setitem__)[10]
    assert asked == ["full_null/10/1", "binance_null/10/1", "full_null/10/2", "binance_null/10/2"] or sorted(
        asked
    ) == sorted(["full_null/10/1", "binance_null/10/1", "full_null/10/2", "binance_null/10/2"])
    assert out.full_null[0].tolist() == [9.0, 8.0, 7.0] and out.binance_null[1] == 6.0
    assert sorted(saved) == ["binance_null/10/1", "full_null/10/2"]
    full2 = gate.null_run(block, 10, "full_null", 2, kept=kept, days=DAYS[:1])
    bnc1 = gate.null_run(block, 10, "binance_null", 1, kept=kept, days=DAYS[:1])
    assert saved["full_null/10/2"] == [full2.r2_full, full2.r2_base, full2.increment] == out.full_null[1].tolist()
    assert saved["binance_null/10/1"] == [bnc1.increment] and out.binance_null[0] == bnc1.increment
    json.dumps(saved)
    for bad in (-1, lock.FIT_NULL_DRAWS + 1):
        with pytest.raises(ValueError):
            pipeline.fit_all(block, kept, draws=bad, days=DAYS[:1], horizons=(10,))
    none = pipeline.fit_all(block, kept, draws=0, days=DAYS[2:], horizons=(10,))[10]
    assert none.full_null.shape == (0, 3) and none.binance_null.shape == (0,) and none.real.rows == 0


def test_gate_table(fits):
    table = pipeline.gate_table(fits)
    assert list(table) == ["5", "10", "30"]
    g, f = table["10"], fits[10]
    assert g["r2"] == f.real.r2_full and g["r2_baseline"] == f.real.r2_base and g["increment"] == f.real.increment
    assert g["rows"] == f.real.rows and g["rows_without_forecast"] == 0 and g["draws"] == 1
    assert g["p_fit"] == stats.null_p(f.real.r2_full, f.full_null[:, 0]) == 0.5
    assert g["p_baseline"] == stats.null_p(f.real.r2_base, f.full_null[:, 1])
    assert g["p_increment"] == stats.null_p(f.real.increment, f.full_null[:, 2])
    assert g["binance_increment"] == f.binance_real.increment and g["binance_rows"] == f.binance_real.rows
    assert g["p_binance"] == stats.null_p(f.binance_real.increment, f.binance_null) == 0.5
    assert g["gate"] is False  # one draw cannot give p <= 0.05
    assert g["k_full"] == {r.day.isoformat(): r.models["full"].k for r in f.real.days}
    assert g["k_baseline"] == {r.day.isoformat(): r.models["baseline"].k for r in f.real.days}
    json.dumps(table)


# ---------------------------------------------------------------- forecasts


def test_forecast_bps_places_each_model(fits):
    day = fits[10].real.days[0]
    for coin in lock.COINS:
        sec = day.forecasts[coin]["seconds"]
        for model in ("full", "baseline"):
            f = pipeline.forecast_bps(day, coin, model)
            assert f.shape == (S,) and f.dtype == np.float64
            assert np.array_equal(f[sec], day.forecasts[coin][model] * day.s_coin[coin])
            assert np.isnan(np.delete(f, sec)).all()
        src = readings.PLACEBO_SOURCE[coin]
        p = pipeline.forecast_bps(day, coin, "placebo")
        ssec = day.forecasts[src]["seconds"]
        assert np.array_equal(p[ssec], day.forecasts[src]["full"] * day.s_coin[coin])
        assert np.isnan(np.delete(p, ssec)).all()
    assert day.s_coin["SOL"] > 2.0 * day.s_coin["BTC"]  # so the placebo's rescaling is visible
    thin = gate.DayResult(
        day=day.day,
        train_days=day.train_days,
        models=day.models,
        forecasts={"BTC": day.forecasts["BTC"]},
        s_coin={"BTC": day.s_coin["BTC"]},
        sse_full=0.0,
        sse_base=0.0,
        sst=0.0,
        rows=0,
        rows_without_forecast=0,
    )
    assert pipeline.forecast_bps(thin, "ETH", "full") is None
    assert pipeline.forecast_bps(thin, "ETH", "placebo") is None  # ETH trades BTC's forecast but has no s_coin
    assert pipeline.forecast_bps(thin, "BTC", "placebo") is None  # BTC's source, SOL, has no forecast


# ---------------------------------------------------------------- simulations


def test_simulate_all_is_simulate_day_with_a_state_per_simulation_and_coin(fits, sims):
    out, calls = sims
    assert set(out) == {s.name for s in pipeline.sim_specs()}
    assert sorted(calls) == sorted((d, c) for d in DAYS[:2] for c in lock.COINS)  # once a coin and day, model days only
    by = {s.name: s for s in pipeline.sim_specs()}
    for name in ("F-10", "F-10/late", "F-5/delay-300", "F-30/threshold-2.0", "F-10/baseline", "F-5/placebo"):
        spec = by[name]
        assert set(out[name]) == {(d, c) for d in DAYS[:2] for c in lock.COINS}
        days = {r.day: r for r in fits[spec.horizon_s].real.days}
        for coin in lock.COINS:
            state = trade.CoinState()
            for d in DAYS[:2]:
                f = pipeline.forecast_bps(days[d], coin, spec.model)
                st, spread, usable = decisions(d, coin)
                want = trade.simulate_day(
                    flat_grid(d),
                    d,
                    f,
                    spread,
                    st,
                    usable,
                    trade.Settings(spec.horizon_s, spec.delay_ms, spec.threshold),
                    state,
                )
                got = out[name][(d, coin)]
                assert got.signals == want.signals and np.array_equal(got.k, want.k), (name, coin, d)
                assert np.array_equal(got.net_bps, want.net_bps, equal_nan=True)
                assert np.array_equal(got.free_ms, want.free_ms) and np.array_equal(got.side, want.side)
    assert sum(len(v.k) for v in out["F-10"].values()) > 200
    assert sum(v.signals for v in out["F-10/threshold-2.0"].values()) < sum(v.signals for v in out["F-10"].values())
    lost = fills.KINDS.index("lost")
    assert all((v.entry_kind != lost).all() for v in out["F-10"].values())


def test_a_day_without_a_model_is_not_simulated(fits):
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    spec = [pipeline.SimSpec("F-10", 10, lock.FILL_DELAY_MS, 1.0, "full")]
    out = pipeline.simulate_all(real, decisions, [(DAYS[2], {c: flat_grid(DAYS[2]) for c in lock.COINS})], spec)
    assert out == {"F-10": {}}


# ---------------------------------------------------------------- assembly


def test_assemble_judges_the_three_trials(kept, fits, sims):
    out, _ = sims
    usable_counts = {(d, c): int(block(d, c).usable.sum()) for d in DAYS[:2] for c in lock.COINS}
    res = pipeline.assemble(fits, out, kept, usable_counts, days=DAYS)
    json.dumps(res)
    md = DAYS[:2]
    assert res["model_days"] == [d.isoformat() for d in md] == [d.isoformat() for d in pipeline.model_days(kept, DAYS)]
    assert res["kept_days"] == [(FIRST + dt.timedelta(days=i)).isoformat() for i in sorted(KEPT_INDEX)]
    assert res["usable_seconds"] == sum(usable_counts.values())
    gates = pipeline.gate_table(fits)
    assert res["gates"] == gates
    inputs = []
    for h, tid in zip(lock.HORIZONS_S, lock.TRIAL_IDS, strict=True):
        table = report.build_table(out[tid], md)
        late = report.build_table(out[f"{tid}/late"], md)
        inputs.append(
            report.trial_input(tid, table, late, res["usable_seconds"], fits[h].real.r2_full, gates[str(h)]["p_fit"])
        )
    want = verdict.judge(inputs)
    assert list(res["trials"]) == list(lock.TRIAL_IDS)
    for v in want:
        got = res["trials"][v.trial_id]
        assert got["verdict"] == v.verdict == verdict.INCONCLUSIVE  # two days are far below the data clause (x)
        assert got["clauses"] == v.clauses and got["trades"] == v.trades and got["counts_as_fail"] == v.counts_as_fail
        assert got["mean_net_bps"] == v.mean_net_bps and got["bound"]["bootstrap"] == v.bound["bootstrap"]
        assert got["clauses"]["x"] is False and got["clauses"]["d"] is False
    assert res["route_closed"] == verdict.route_closed(want)
    assert set(res["simulations"]) == set(out)

    def same(a, b) -> bool:  # summaries of an empty subset hold NaN, which never equals itself
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)

    assert same(res["simulations"]["F-10"], report.summary(report.build_table(out["F-10"], md)))
    assert set(res["subsets"]) == set(lock.TRIAL_IDS)
    t10 = report.build_table(out["F-10"], md)
    keep1 = report.without_busiest_days(t10, 3)
    assert same(res["subsets"]["F-10"]["without_busiest_3"], report.summary(report.select_days(t10, keep1), keep1))
    assert res["subsets"]["F-10"]["without_busiest_3"]["counts"]["trades"] == 0  # two model days, three dropped
    keep = np.array([kept[d] for d in md])
    assert same(res["subsets"]["F-10"]["kept_coverage"], report.summary(report.select_days(t10, keep), keep))
    assert res["subsets"]["F-10"]["kept_coverage"]["days"] == 0
    for tid in lock.TRIAL_IDS:  # R4.6 beside the verdict
        assert res["trials"][tid]["rows_without_forecast"] == res["gates"][tid[2:]]["rows_without_forecast"]
    for spec in pipeline.sim_specs():  # R8.2
        early = spec.delay_ms < readings.EARLIEST_MATCH_MS
        assert (res["simulations"][spec.name].get("label") == pipeline.EARLY_LABEL) == early
        assert early == spec.name.endswith(("/delay-300", "/delay-400"))  # 300 and 400 are below 429 ms
    assert not keep.any()  # neither model day is itself a kept training day in this synthetic span
    with pytest.raises(KeyError):
        pipeline.assemble(fits, out, kept, {}, days=DAYS)


def _hand_fit(h: int, r2_full: float, r2_base: float, days: list | None = None) -> gate.HorizonFit:
    return gate.HorizonFit(
        horizon_s=h,
        mode="usable",
        r2_full=r2_full,
        r2_base=r2_base,
        increment=r2_full - r2_base,
        sse_full=0.0,
        sse_base=0.0,
        sst=0.0,
        rows=100,
        rows_without_forecast=h,
        days=[] if days is None else days,
    )


def test_the_gate_and_clause_d_read_the_full_model():
    # the full model holds its gate (p 1/20), the baseline does not (R2 below zero, p 1): every swap shows
    draws = 19
    null = np.column_stack([np.zeros(draws), np.full(draws, 0.5), np.full(draws, 0.9)])
    fits = {
        h: pipeline.HorizonFits(
            real=_hand_fit(h, 0.02, -0.01),
            full_null=null,
            binance_null=np.zeros(draws),
            binance_real=_hand_fit(h, 0.0, 0.0),
        )
        for h in readings.NULL_HORIZONS_S
    }
    g = pipeline.gate_table(fits)
    for h in readings.NULL_HORIZONS_S:
        row = g[str(h)]
        assert row["p_fit"] == pytest.approx(1 / 20) and row["p_baseline"] == 1.0 and row["p_increment"] == 1.0
        assert row["gate"] is True and row["r2"] == 0.02 and row["r2_baseline"] == -0.01
    kept = {d: False for d in data.span_dates()}  # no model day: the trials are INCONCLUSIVE, clause d still read
    sims = {spec.name: {} for spec in pipeline.sim_specs()}
    res = pipeline.assemble(fits, sims, kept, {})
    for tid in lock.TRIAL_IDS:
        assert res["trials"][tid]["clauses"]["d"] is True
        assert res["trials"][tid]["rows_without_forecast"] == int(tid[2:])
    # a full model that misses its own null fails d although the baseline's numbers would pass
    fits[10] = pipeline.HorizonFits(
        real=_hand_fit(10, -0.01, 0.02),
        full_null=null[:, ::-1].copy(),
        binance_null=np.zeros(draws),
        binance_real=_hand_fit(10, 0.0, 0.0),
    )
    res = pipeline.assemble(fits, sims, kept, {})
    assert res["trials"]["F-10"]["clauses"]["d"] is False and res["gates"]["10"]["gate"] is False


def test_one_coin_state_lives_across_consecutive_days(monkeypatch):
    first = lock.JUDGE_FIRST_DATE
    days = [first, first + dt.timedelta(days=1)]
    sec = np.arange(10, dtype=np.int64)

    def day_result(d: dt.date) -> gate.DayResult:
        fc = {c: {"seconds": sec, "full": np.ones(10), "baseline": np.ones(10)} for c in lock.COINS}
        return gate.DayResult(d, (), {}, fc, {c: 1.0 for c in lock.COINS}, 0.0, 0.0, 0.0, 0, 0)

    real = {h: _hand_fit(h, 0.0, 0.0, [day_result(d) for d in days]) for h in lock.HORIZONS_S}
    ids: list[int] = []

    def fake(g, d, f, spread, st, usable, settings, state):
        assert isinstance(state, trade.CoinState)
        ids.append(id(state))
        return "orders"

    monkeypatch.setattr(pipeline.trade, "simulate_day", fake)
    flat = np.zeros(lock.DAY_S)
    out = pipeline.simulate_all(
        real,
        lambda d, c: (flat, flat, flat.astype(bool)),
        ((d, {c: None for c in lock.COINS}) for d in days),
        specs=[pipeline.SimSpec("F-10", 10, lock.FILL_DELAY_MS, 1.0, "full")],
    )
    assert out["F-10"][(days[1], "BTC")] == "orders"
    assert len(ids) == 2 * len(lock.COINS)  # day by day, the coins in order
    per_coin = [ids[i :: len(lock.COINS)] for i in range(len(lock.COINS))]
    assert all(a == b for a, b in per_coin)  # the same state object on both days for each coin
    assert len({a for a, _ in per_coin}) == len(lock.COINS)  # and one per coin


def test_forecast_scale():
    first = lock.JUDGE_FIRST_DATE
    sec = np.array([3, 7, 11], dtype=np.int64)
    fc = {"BTC": {"seconds": sec, "full": np.array([1.0, -1.0, 3.0]), "baseline": np.zeros(3)}}
    dr = gate.DayResult(first, (), {}, fc, {"BTC": 2.0}, 0.0, 0.0, 0.0, 0, 0)
    calls: list[tuple] = []
    spread = np.zeros(lock.DAY_S)
    spread[sec] = [1.0, 2.0, 6.0]

    def decisions(d, c):
        calls.append((d, c))
        return np.zeros(lock.DAY_S), spread, np.ones(lock.DAY_S, dtype=bool)

    out = pipeline.forecast_scale({5: _hand_fit(5, 0.0, 0.0, [dr]), 10: _hand_fit(10, 0.0, 0.0, [dr])}, decisions)
    f = np.array([2.0, -2.0, 6.0])  # forecasts in bps: f* times s_coin
    want_std = float(np.sqrt(np.mean(f**2) - np.mean(f) ** 2))
    for h in ("5", "10"):
        b = out[h]["BTC"]
        assert b["n"] == 3 and b["forecast_std_bps"] == pytest.approx(want_std)
        assert b["spread_mean_bps"] == pytest.approx(3.0) and b["ratio"] == pytest.approx(want_std / 3.0)
        assert out[h]["ETH"]["n"] == 0 and math.isnan(out[h]["ETH"]["ratio"])
    assert calls == [(first, "BTC")]  # once per day and coin, whatever the number of horizons
    json.dumps(out)


def test_model_days(kept):
    assert pipeline.model_days(kept, DAYS) == DAYS[:2]
    all_days = pipeline.model_days(kept)
    assert all_days == [d for d in gate.judged_days() if gate.training_days(kept, d) is not None]
    assert math.isfinite(len(all_days))


def _assert_tables_equal(a: report.Table, b: report.Table) -> None:
    assert a.n_days == b.n_days and a.signals == b.signals
    for name in (
        "day",
        "coin",
        "k",
        "side",
        "lost",
        "entry_kind",
        "exit_kind",
        "net",
        "gross",
        "crossed",
        "entry_sized",
        "exit_sized",
        "entry_send_ms",
        "exit_send_ms",
    ):
        x, y = getattr(a, name), getattr(b, name)
        assert x.dtype == y.dtype, name
        assert np.array_equal(x, y, equal_nan=True), name


def test_simulate_all_with_store_dir_matches_the_in_memory_result(fits, sims, tmp_path):
    # the key test: the disk store gives bit-identical tables and the identical assemble result
    mem, _ = sims
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    stored = pipeline.simulate_all(
        real,
        decisions,
        ((d, {c: flat_grid(d) for c in lock.COINS}) for d in DAYS),
        store_dir=tmp_path / "sims",
    )
    assert set(stored) == set(mem)
    assert all(isinstance(v, pipeline.SimStore) for v in stored.values())

    md = pipeline.model_days({FIRST + dt.timedelta(days=i): i in KEPT_INDEX for i in range(readings.SPAN_DAYS)}, DAYS)
    for name in mem:
        assert set(stored[name].keys()) == set(mem[name].keys())
        _assert_tables_equal(report.build_table(stored[name], md), report.build_table(mem[name], md))

    kept = {FIRST + dt.timedelta(days=i): i in KEPT_INDEX for i in range(readings.SPAN_DAYS)}
    usable_counts = {(d, c): int(np.count_nonzero(block(d, c).usable)) for d in md for c in lock.COINS}
    res_mem = pipeline.assemble(fits, mem, kept, usable_counts, days=DAYS)
    res_disk = pipeline.assemble(fits, stored, kept, usable_counts, days=DAYS)
    assert json.dumps(res_disk, sort_keys=True, allow_nan=True) == json.dumps(res_mem, sort_keys=True, allow_nan=True)


def test_simstore_keys_lookup_and_files(fits, sims, tmp_path):
    mem, _ = sims
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    store_dir = tmp_path / "sims"
    stored = pipeline.simulate_all(
        real,
        decisions,
        ((d, {c: flat_grid(d) for c in lock.COINS}) for d in DAYS),
        store_dir=store_dir,
    )
    first = next(iter(stored.values()))
    key = next(iter(first))
    assert key in first and len(first) == len(first.keys()) == len(set(first))
    rows = first[key]
    assert isinstance(rows, report.OrderRows)
    with pytest.raises(KeyError):
        first[(dt.date(1999, 1, 1), "BTC")]

    # the file of a key holds exactly the 11 arrays and signals, with the DayOrders dtypes
    spec_name = next(name for name in stored if len(stored[name]) > 0)
    spec_index = [spec.name for spec in pipeline.sim_specs()].index(spec_name)
    spec_dir = store_dir / f"{spec_index:02d}"
    day, coin = next(k for k in stored[spec_name] if len(stored[spec_name][k].k) > 0)
    file = spec_dir / f"{day.isoformat()}_{coin}.npz"
    want_names = {
        "k",
        "side",
        "entry_kind",
        "exit_kind",
        "net_bps",
        "gross_bps",
        "crossed",
        "entry_sized",
        "exit_sized",
        "entry_send_ms",
        "exit_send_ms",
        "signals",
    }
    with np.load(file) as fdata:
        assert set(fdata.files) == want_names
        want_dtypes = {
            "k": np.int32,
            "side": np.int8,
            "entry_kind": np.int8,
            "exit_kind": np.int8,
            "net_bps": np.float64,
            "gross_bps": np.float64,
            "crossed": np.bool_,
            "entry_sized": np.bool_,
            "exit_sized": np.bool_,
            "entry_send_ms": np.int64,
            "exit_send_ms": np.int64,
        }
        for name, dtype in want_dtypes.items():
            assert fdata[name].dtype == np.dtype(dtype), name
        # the file rows equal the in-memory rows of the same spec, day and coin
        do = mem[spec_name][(day, coin)]
        for name in want_dtypes:
            assert np.array_equal(fdata[name], getattr(do, name), equal_nan=True), name


def test_simstore_membership_reads_no_file(fits, tmp_path):
    # "key in store" must answer from the recorded key set, never through __getitem__'s np.load,
    # or build_table's "in" check would read every file twice
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    stored = pipeline.simulate_all(
        real,
        decisions,
        ((d, {c: flat_grid(d) for c in lock.COINS}) for d in DAYS[:1]),
        store_dir=tmp_path / "sims",
    )
    name = next(iter(stored))
    store = stored[name]
    key = next(iter(store))
    shutil.rmtree(tmp_path / "sims" / "00")

    assert key in store
    assert (dt.date(1999, 1, 1), "BTC") not in store
    assert "not a tuple" not in store
    with pytest.raises(OSError):
        store[key]


def test_simulate_all_store_dir_must_not_exist(fits, tmp_path):
    store_dir = tmp_path / "sims"
    store_dir.mkdir()
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    with pytest.raises(ValueError, match="store_dir"):
        pipeline.simulate_all(
            real,
            decisions,
            ((d, {c: flat_grid(d) for c in lock.COINS}) for d in DAYS[:1]),
            store_dir=store_dir,
        )
    assert store_dir.is_dir()  # never deleted here


def test_a_simulation_file_is_written_once(fits, tmp_path):
    real = {h: fits[h].real for h in lock.HORIZONS_S}
    stored = pipeline.simulate_all(
        real,
        decisions,
        ((d, {c: flat_grid(d) for c in lock.COINS}) for d in DAYS[:1]),
        store_dir=tmp_path / "sims",
    )
    name = next(iter(stored))
    store = stored[name]
    day, coin = next(iter(store))
    spec_dir = tmp_path / "sims" / "00"
    rows = store[(day, coin)]
    with pytest.raises(ValueError, match="already exists"):
        pipeline._save_order_rows(spec_dir, day, coin, rows)


def _distinct_day_orders(n: int = 8) -> trade.DayOrders:
    assert n == 8, "n must be 8"
    return trade.DayOrders(
        k=np.array([100, 250, 400, 550, 700, 850, 1000, 1150], dtype=np.int32),
        side=np.array([1, -1, 1, -1, 1, -1, 1, -1], dtype=np.int8),
        forecast=np.array([2.5, -1.8, 0.5, 3.2, -4.1, 1.0, 2.2, -0.9], dtype=np.float64),
        cost=np.full(8, 1.2, dtype=np.float64),
        entry_send_ms=np.array(
            [1_000_100, 1_010_100, 1_020_100, 1_030_100, 1_040_100, 1_050_100, 1_060_100, 1_070_100],
            dtype=np.int64,
        ),
        exit_send_ms=np.array(
            [1_005_100, 1_015_100, -1, 1_035_100, 1_045_100, -1, 1_065_100, 1_075_100],
            dtype=np.int64,
        ),
        entry_kind=np.array([0, 1, 4, 2, 3, 4, 0, 1], dtype=np.int8),
        exit_kind=np.array([1, 2, -1, 3, 0, -1, 2, 3], dtype=np.int8),
        entry_idx=np.array([10, 20, -1, 40, 50, -1, 70, 80], dtype=np.int64),
        exit_idx=np.array([15, 25, -1, 45, 55, -1, 75, 85], dtype=np.int64),
        entry_price=np.array([100.0, 102.0, np.nan, 104.0, 106.0, np.nan, 108.0, 110.0], dtype=np.float64),
        exit_price=np.array([101.0, 103.0, np.nan, 105.0, 107.0, np.nan, 109.0, 111.0], dtype=np.float64),
        entry_mid=np.array([100.05, 102.05, np.nan, 104.05, 106.05, np.nan, 108.05, 110.05], dtype=np.float64),
        exit_mid=np.array([101.05, 103.05, np.nan, 105.05, 107.05, np.nan, 109.05, 111.05], dtype=np.float64),
        entry_sized=np.array([True, True, False, False, True, False, False, True], dtype=bool),
        exit_sized=np.array([False, True, True, False, False, False, True, True], dtype=bool),
        net_bps=np.array([1.5, -3.2, np.nan, 5.0, -1.1, np.nan, 4.4, 8.0], dtype=np.float64),
        gross_bps=np.array([2.0, -2.8, np.nan, 6.2, -0.5, np.nan, 5.1, 9.5], dtype=np.float64),
        crossed=np.array([True, False, False, True, False, False, True, False], dtype=bool),
        free_ms=np.array(
            [1_006_000, 1_016_000, 1_020_100, 1_036_000, 1_046_000, 1_050_100, 1_066_000, 1_076_000],
            dtype=np.int64,
        ),
        signals=37,
    )


def test_simstore_round_trip_keeps_every_field_distinct(tmp_path):
    do = _distinct_day_orders()
    assert np.all(do.entry_kind != do.exit_kind)
    assert not np.array_equal(do.crossed, do.entry_sized)
    assert not np.array_equal(do.crossed, do.exit_sized)
    assert not np.array_equal(do.entry_sized, do.exit_sized)
    assert np.any(np.isnan(do.net_bps))
    assert do.signals != 0

    day = dt.date(2026, 11, 22)
    coin = lock.COINS[0]
    spec_dir = tmp_path / "00"

    rows = report.order_rows(do)
    pipeline._save_order_rows(spec_dir, day, coin, rows)

    store = pipeline.SimStore(spec_dir, [(day, coin)])
    back = store[(day, coin)]

    for field in dataclasses.fields(report.OrderRows):
        name = field.name
        if name == "signals":
            continue
        back_val = getattr(back, name)
        rows_val = getattr(rows, name)
        do_val = getattr(do, name)
        assert np.asarray(back_val).dtype == np.asarray(rows_val).dtype, name
        if np.issubdtype(np.asarray(back_val).dtype, np.floating):
            assert np.array_equal(back_val, do_val, equal_nan=True), name
        else:
            assert np.array_equal(back_val, do_val), name

    assert back.signals == do.signals
    assert isinstance(back.signals, int)

    _assert_tables_equal(report.build_table({(day, coin): do}, [day]), report.build_table(store, [day]))


def test_save_order_rows_writes_through_a_temporary_name(tmp_path, monkeypatch):
    recorded: list[str] = []
    real_savez = pipeline.np.savez

    def wrapper(first_arg, *args, **kwargs):
        recorded.append(Path(first_arg).name)
        return real_savez(first_arg, *args, **kwargs)

    monkeypatch.setattr(pipeline.np, "savez", wrapper)

    day = dt.date(2026, 11, 22)
    coin = lock.COINS[0]
    spec_dir = tmp_path / "00"
    rows = report.order_rows(_distinct_day_orders())

    pipeline._save_order_rows(spec_dir, day, coin, rows)

    assert len(recorded) == 1
    assert recorded[0].startswith(".tmp_")
    assert (spec_dir / f"{day.isoformat()}_{coin}.npz").exists()
    assert not any(p.name.startswith(".tmp_") for p in spec_dir.iterdir())


def test_save_order_rows_leaves_nothing_when_the_write_fails(tmp_path, monkeypatch):
    def fake_savez(first_arg, *args, **kwargs):
        p = Path(first_arg)
        if not p.name.endswith(".npz"):
            p = p.with_name(p.name + ".npz")
        p.write_bytes(b"fail")
        raise OSError("disk full")

    monkeypatch.setattr(pipeline.np, "savez", fake_savez)

    day = dt.date(2026, 11, 22)
    coin = lock.COINS[0]
    spec_dir = tmp_path / "00"
    rows = report.order_rows(_distinct_day_orders())

    with pytest.raises(OSError):
        pipeline._save_order_rows(spec_dir, day, coin, rows)

    assert not (spec_dir / f"{day.isoformat()}_{coin}.npz").exists()
    assert not any(p.name.startswith(".tmp_") for p in spec_dir.iterdir())
    assert list(spec_dir.iterdir()) == []


def test_imports_stay_inside_the_package():
    text = Path(pipeline.__file__).read_text(encoding="utf-8")
    tree = ast.parse(text)
    seen = set()
    allowed = {"fit", "gate", "grid", "lock", "readings", "report", "stats", "trade", "verdict"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= allowed
            else:
                seen.add(node.module)
    assert seen <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "datetime",
        "math",
        "numpy",
        "pathlib",
        "typing",
    }, seen
    assert "open(" not in text and "print(" not in text
