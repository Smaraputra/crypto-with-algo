"""horizon-f1 pipeline stages: the wiring of fits, nulls, simulations and verdicts against direct calls of the
modules it wires (each of which has its own reference test)."""

from __future__ import annotations

import ast
import datetime as dt
import json
import math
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
    assert same(res["subsets"]["F-10"]["without_busiest_3"], report.summary(report.select_days(t10, keep1)))
    assert res["subsets"]["F-10"]["without_busiest_3"]["counts"]["trades"] == 0  # two model days, three dropped
    keep = np.array([kept[d] for d in md])
    assert same(res["subsets"]["F-10"]["kept_coverage"], report.summary(report.select_days(t10, keep)))
    assert not keep.any()  # neither model day is itself a kept training day in this synthetic span
    with pytest.raises(KeyError):
        pipeline.assemble(fits, out, kept, {}, days=DAYS)


def test_model_days(kept):
    assert pipeline.model_days(kept, DAYS) == DAYS[:2]
    all_days = pipeline.model_days(kept)
    assert all_days == [d for d in gate.judged_days() if gate.training_days(kept, d) is not None]
    assert math.isfinite(len(all_days))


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
    assert seen <= {"__future__", "collections.abc", "dataclasses", "datetime", "math", "numpy", "typing"}, seen
    assert "open(" not in text and "print(" not in text
