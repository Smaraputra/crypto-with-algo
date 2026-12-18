"""horizon-f1 run wiring and dry-run driver: the helpers by hand, the wiring on a small tape (too thin for any model,
which is the point: every stage must run and report an empty result), the oracle against a direct computation."""

from __future__ import annotations

import ast
import datetime as dt
import gzip
import json
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import (
    data,
    describe,
    dry,
    features,
    gate,
    grid,
    lock,
    pattern,
    pipeline,
    readings,
    runner,
    store,
    synth,
    tapecheck,
)

N = grid.N_TICKS
S = lock.DAY_S
FIRST = lock.READ_FIRST_DATE
SPAN = [FIRST + dt.timedelta(days=i) for i in range(8)]  # the seven training days and the first judged day
JUDGED = [lock.JUDGE_FIRST_DATE]
WINDOW = 1_200  # ticks with rows at the start of each day: two minutes
BASE = {"BTC": 60_000.0, "ETH": 1_800.0, "SOL": 75.0}


def build_tape(tape: Path, days: list[dt.date]) -> dict[str, str]:
    rng = np.random.default_rng(5)
    for day in days:
        d0 = data.day_start_ms(day)
        for stream in ("lighter-100ms", "binance-100ms"):
            lines = []
            for coin in lock.COINS:
                mid = BASE[coin] * np.exp(np.cumsum(rng.normal(0.0, 2e-5, WINDOW)))
                for i in range(WINDOW):
                    t = d0 + 100 * i
                    half = BASE[coin] * 2e-5
                    lines.append(
                        json.dumps(
                            {
                                "t": t,
                                "st": t + 5,
                                "coin": coin,
                                "exch": t - 140,
                                "recv": t - 15,
                                "ok": True,
                                "bid": float(mid[i] - half),
                                "ask": float(mid[i] + half),
                                "bidSz": 1.5,
                                "askSz": 2.5,
                                "rt100": 1.0,
                            }
                        )
                    )
            path = tape / day.isoformat() / f"{stream}-00.jsonl.gz"
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt") as fh:
                fh.write("".join(line + "\n" for line in lines))
        prints = [
            json.dumps(
                {
                    "t": d0 + 1_000 * k + 300,
                    "recv": d0 + 1_000 * k + 420,
                    "coin": "BTC",
                    "px": 6e4,
                    "sz": 0.01,
                    "usd": 600.0,
                    "buy": k % 2 == 0,
                    "type": "trade",
                }
            )
            for k in range(100)
        ]
        with gzip.open(tape / day.isoformat() / "lighter-trades-00.jsonl.gz", "wt") as fh:
            fh.write("".join(line + "\n" for line in prints))
    return {f.rel: data.sha256_file(f.path) for d in days for s in lock.STREAMS for f in data.stream_files(tape, d, s)}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("f1runner")
    tape, work = root / "tape", root / "work"
    expect = build_tape(tape, SPAN)
    stages: list[str] = []
    res, fits = runner.execute(tape, expect, [], work, draws=1, span=SPAN, judged=JUDGED, progress=stages.append)
    return {"root": root, "tape": tape, "work": work, "expect": expect, "res": res, "fits": fits, "stages": stages}


# ---------------------------------------------------------------- helpers


def test_checkpoint_io(tmp_path):
    load, save = runner.checkpoint_io(tmp_path / "null")
    assert load("full_null/10/3") is None
    save("full_null/10/3", [0.25, float("nan"), -1.5])
    save("binance_null/5/200", [0.125])
    got = load("full_null/10/3")
    assert got[0] == 0.25 and math.isnan(got[1]) and got[2] == -1.5 and load("binance_null/5/200") == [0.125]
    names = sorted(p.name for p in (tmp_path / "null").iterdir())
    assert names == ["binance_null_5_200.json", "full_null_10_3.json"]  # no temporary file is left behind
    load2, _ = runner.checkpoint_io(tmp_path / "null")
    assert load2("binance_null/5/200") == [0.125] and load2("binance_null/5/199") is None


def _clock(spread_sum, spread_n, move_sum, move_n):
    return {"spread_sum": spread_sum, "spread_n": spread_n, "move_sum": move_sum, "move_n": move_n}


def test_clock_totals_and_btc_range():
    sat = dt.date(2026, 12, 5)
    mon = dt.date(2026, 12, 7)
    assert sat.weekday() == 5 and mon.weekday() == 0
    groups = ("all", "mark", "rest", "h21", "not_h21")

    def coin(scale, rng_bps):
        return {"range_bps": rng_bps, "clock": {g: _clock(10.0 * scale, 5, 4.0 * scale, 2) for g in groups}}

    notes = {
        sat.isoformat(): {c: coin(1.0, 100.0 if c == "BTC" else 1.0) for c in lock.COINS},
        mon.isoformat(): {c: coin(3.0, 300.0 if c == "BTC" else 1.0) for c in lock.COINS},
    }
    out = runner.clock_totals(notes, [sat, mon, dt.date(2026, 12, 8)])  # the third day has no notes
    assert set(out) == set(lock.COINS) and set(out["BTC"]) == {*groups, "weekend", "weekday"}
    assert out["ETH"]["mark"] == {"spread_mean": 4.0, "move_mean": 4.0, "spread_n": 10, "move_n": 4}
    assert out["ETH"]["weekend"] == {"spread_mean": 2.0, "move_mean": 2.0, "spread_n": 5, "move_n": 2}
    assert out["ETH"]["weekday"] == {"spread_mean": 6.0, "move_mean": 6.0, "spread_n": 5, "move_n": 2}
    empty = runner.clock_totals({}, [sat])
    assert empty["SOL"]["all"]["spread_n"] == 0 and math.isnan(empty["SOL"]["all"]["spread_mean"])
    json.dumps(out)
    above, below, med = runner.btc_range_subsets(notes, [sat, mon])
    assert med == 200.0 and above.tolist() == [False, True] and below.tolist() == [True, False]
    notes[sat.isoformat()]["BTC"]["range_bps"] = None
    above, below, med = runner.btc_range_subsets(notes, [sat, mon])
    assert med == 300.0 and above.tolist() == [False, False] and below.tolist() == [False, True]


# ---------------------------------------------------------------- the wiring on a thin tape


def test_execute_runs_every_stage_and_reports_no_model(world):
    res = world["res"]
    assert world["stages"] == ["ingest", "rows", "kept", "fits", "trades", "assemble"]
    json.dumps(res)
    assert res["model_days"] == [] and res["kept_days"] == [] and res["usable_seconds"] == 0 and res["draws"] == 1
    assert list(res["trials"]) == list(lock.TRIAL_IDS)
    for tid in lock.TRIAL_IDS:
        t = res["trials"][tid]
        assert t["verdict"] == "INCONCLUSIVE" and t["trades"] == 0 and t["counts_as_fail"] is True
        assert set(res["subsets"][tid]) == {"kept_coverage", "without_busiest_3", "btc_range_above", "btc_range_below"}
    assert res["route_closed"] is True
    assert set(res["simulations"]) == {s.name for s in pipeline.sim_specs()}
    assert sorted(res["notes"]) == [d.isoformat() for d in SPAN]
    assert set(res["notes"][FIRST.isoformat()]) == set(lock.COINS)
    assert res["read"]["files"] == 3 * len(SPAN) and res["read"]["truncated"] == []
    assert set(res["clock"]) == set(lock.COINS) and math.isnan(res["btc_range_median"])  # no model day, no median
    assert set(res["move10"]) == set(res["fee_delay"]) == set(lock.COINS)
    # R8.7 and R8.10 are taken over the judged days, not the whole span
    assert json.dumps(res["move10"]) == json.dumps(runner.move10_totals(res["notes"], JUDGED))
    assert json.dumps(res["move10"]) != json.dumps(runner.move10_totals(res["notes"], SPAN))
    assert json.dumps(res["fee_delay"]) == json.dumps(runner.fee_totals(world["work"] / "fee", JUDGED))
    assert json.dumps(res["fee_delay"]) != json.dumps(runner.fee_totals(world["work"] / "fee", SPAN))
    assert all(v["n"] == 0 for v in res["forecast_scale"]["10"].values())
    assert sorted(world["fits"]) == sorted(readings.NULL_HORIZONS_S)
    g = res["gates"]["10"]
    assert g["rows"] == 0 and math.isnan(g["r2"]) and g["gate"] is False


def test_the_work_folder_holds_the_run(world):
    work = world["work"]
    assert (work / "ingest.done").is_file() and (work / "notes.json").is_file()
    saved = json.loads((work / "notes.json").read_text())
    assert sorted(saved["notes"]) == [d.isoformat() for d in SPAN] and saved["read"]["files"] == 3 * len(SPAN)
    blocks = sorted(p.name for p in (work / "features").iterdir())
    assert blocks == sorted(f"{d.isoformat()}_{c}.npz" for d in SPAN for c in lock.COINS)
    fee = sorted(p.name for p in (work / "fee").iterdir())
    assert fee == blocks
    with np.load(work / "fee" / f"{FIRST.isoformat()}_BTC.npz") as f:
        assert set(f.files) == {"c0", "c1", "c2"} and len(f["c0"]) > 50
    # the features in the store are the features of the tape
    b = store.load_block(work, SPAN[1], "ETH")
    assert b.usable.sum() == 0 and b.lighter_ok[:100].any()
    assert world["res"]["notes"][SPAN[1].isoformat()]["ETH"]["usable"] == 0


def test_a_second_start_resumes_without_reading_the_days_again(world, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the ingest ran again")

    monkeypatch.setattr(store, "ingest", refuse)
    stages: list[str] = []
    res, _ = runner.execute(
        world["tape"], world["expect"], [], world["work"], draws=1, span=SPAN, judged=JUDGED, progress=stages.append
    )
    assert json.dumps(res, sort_keys=True) == json.dumps(world["res"], sort_keys=True)
    assert "kept" in stages and "assemble" in stages


def test_each_btc_range_subset_gets_its_own_days(world, monkeypatch):
    # the thin tape has no model day, so both masks are empty and equal: tell them apart by identity
    above, below = np.zeros(0, dtype=bool), np.zeros(0, dtype=bool)
    real_select, real_summary = runner.report.select_days, runner.report.summary

    def select(table, mask):
        if mask is above:
            return "above"
        if mask is below:
            return "below"
        return real_select(table, mask)

    def summary(table, keep=None):
        return {"days_of": table, "keep": keep is above} if isinstance(table, str) else real_summary(table, keep)

    monkeypatch.setattr(runner, "btc_range_subsets", lambda notes, md: (above, below, 7.0))
    monkeypatch.setattr(runner.report, "select_days", select)
    monkeypatch.setattr(runner.report, "summary", summary)
    res, _ = runner.execute(world["tape"], world["expect"], [], world["work"], draws=1, span=SPAN, judged=JUDGED)
    for tid in lock.TRIAL_IDS:
        assert res["subsets"][tid]["btc_range_above"] == {"days_of": "above", "keep": True}
        assert res["subsets"][tid]["btc_range_below"] == {"days_of": "below", "keep": False}
    assert res["btc_range_median"] == 7.0


class _Stop(Exception):
    pass


def test_the_run_hands_on_the_real_fits_and_the_usable_counts(world, monkeypatch):
    seen: dict = {}
    real_sim = pipeline.simulate_all

    def sim(real, decisions, grids, specs=None, store_dir=None):
        seen["real"] = real
        seen["store_dir"] = store_dir
        return real_sim(real, decisions, grids, specs, store_dir=store_dir)

    def stop(fits, sims, kept, usable_counts, days=None):
        seen["fits"], seen["usable"] = fits, usable_counts
        raise _Stop

    monkeypatch.setattr(runner.pipeline, "simulate_all", sim)
    monkeypatch.setattr(runner.pipeline, "model_days", lambda kept, days=None: list(JUDGED))
    monkeypatch.setattr(runner.pipeline, "assemble", stop)
    with pytest.raises(_Stop):
        runner.execute(world["tape"], world["expect"], [], world["work"], draws=1, span=SPAN, judged=JUDGED)
    assert seen["store_dir"] == world["work"] / "sims"
    for h in lock.HORIZONS_S:
        assert seen["real"][h] is seen["fits"][h].real
    notes = world["res"]["notes"]
    assert seen["usable"] == {(d, c): int(notes[d.isoformat()][c]["usable"]) for d in JUDGED for c in lock.COINS}


def test_a_stale_sims_folder_of_a_killed_attempt_is_redone(world):
    # a run killed during the trades stage leaves work/sims; the next start removes it and computes from day one
    stale = world["work"] / "sims"
    assert stale.is_dir()  # the first run wrote its simulations here
    (stale / "stale.txt").write_text("leftover")
    res, _ = runner.execute(world["tape"], world["expect"], [], world["work"], draws=1, span=SPAN, judged=JUDGED)
    assert not (stale / "stale.txt").exists()
    assert stale.is_dir()  # the trades stage restarted on a fresh sims folder
    assert json.dumps(res, sort_keys=True, allow_nan=True) == json.dumps(world["res"], sort_keys=True, allow_nan=True)


def test_a_work_folder_serves_one_run(world, tmp_path):
    # R1.13: another number of draws (or code, or tape) never continues this folder's work
    before = sorted(p.relative_to(world["work"]) for p in world["work"].rglob("*"))
    with pytest.raises(data.GuardError, match="draws"):
        runner.execute(world["tape"], world["expect"], [], world["work"], draws=2, span=SPAN, judged=JUDGED)
    other = dict(world["expect"])
    other[next(iter(other))] = "0" * 64
    with pytest.raises(data.GuardError, match="files_sha256"):
        runner.execute(world["tape"], other, [], world["work"], draws=1, span=SPAN, judged=JUDGED)
    with pytest.raises(data.GuardError, match="gaps_sha256"):
        runner.execute(
            world["tape"], world["expect"], [{"from": 1, "to": 2}], world["work"], draws=1, span=SPAN, judged=JUDGED
        )
    with pytest.raises(data.GuardError, match="manifest_sha256"):
        runner.execute(
            world["tape"], world["expect"], [], world["work"], draws=1, span=SPAN, judged=JUDGED, manifest={"files": []}
        )
    assert sorted(p.relative_to(world["work"]) for p in world["work"].rglob("*")) == before
    ident = json.loads((world["work"] / runner.IDENTITY_FILE).read_text())
    assert ident["lock_digest"] == lock.lock_digest() and ident["draws"] == 1

    w = tmp_path / "w"
    wanted = {"lock_digest": "a", "draws": 1}
    w.mkdir()
    (w / runner.ATTEMPTS_FILE).write_text("{}\n")
    (w / f".tmp_{runner.IDENTITY_FILE}").write_text("half")  # left by a crash before its rename
    runner.bind_work(w, wanted)  # an attempts log alone is allowed, and the crash's temporary file
    runner.bind_work(w, dict(wanted))
    with pytest.raises(data.GuardError, match="lock_digest"):
        runner.bind_work(w, {**wanted, "lock_digest": "b"})
    with pytest.raises(data.GuardError, match="extra"):
        runner.bind_work(w, {**wanted, "extra": 1})
    (w / runner.IDENTITY_FILE).write_text("not json")
    with pytest.raises(data.GuardError):
        runner.bind_work(w, wanted)
    stray = tmp_path / "stray"
    stray.mkdir()
    (stray / "features").mkdir()
    with pytest.raises(data.GuardError):
        runner.bind_work(stray, wanted)


def test_an_ingest_that_stopped_starts_again_on_a_clean_folder(tmp_path, monkeypatch):
    tape = tmp_path / "tape"
    expect = build_tape(tape, SPAN[:2])
    work = tmp_path / "work"
    real_ingest = store.ingest

    def half(tape_, expect_, gaps_, work_, log_, on_day=None, days=None):
        real_ingest(tape_, expect_, gaps_, work_, log_, on_day=on_day, days=list(days)[:1])
        raise _Stop  # the server restarted in the middle of the second day

    monkeypatch.setattr(store, "ingest", half)
    with pytest.raises(_Stop):
        runner.execute(tape, expect, [], work, draws=0, span=SPAN[:2], judged=JUDGED)
    assert (work / "features").is_dir() and not (work / "ingest.done").exists()
    monkeypatch.setattr(store, "ingest", real_ingest)
    res, _ = runner.execute(tape, expect, [], work, draws=0, span=SPAN[:2], judged=JUDGED)
    assert (work / "ingest.done").is_file() and sorted(res["notes"]) == [d.isoformat() for d in SPAN[:2]]
    assert len(list((work / "features").iterdir())) == 2 * len(lock.COINS)


def test_move10_and_fee_totals(tmp_path):
    d1, d2 = SPAN[0], SPAN[1]
    notes = {
        d1.isoformat(): {
            c: {"move10": {"usable": {"sum": 6.0, "n": 3}, "other": {"sum": 0.0, "n": 0}}} for c in lock.COINS
        },
        d2.isoformat(): {
            c: {"move10": {"usable": {"sum": 2.0, "n": 1}, "other": {"sum": 5.0, "n": 2}}} for c in lock.COINS
        },
    }
    out = runner.move10_totals(notes, [d1, d2, SPAN[2]])
    assert out["BTC"]["usable"] == {"mean": 2.0, "n": 4} and out["SOL"]["other"] == {"mean": 2.5, "n": 2}
    assert math.isnan(runner.move10_totals(notes, [d1])["ETH"]["other"]["mean"])
    fee = tmp_path / "fee"
    fee.mkdir()
    for d, c0 in ((d1, [1.0, 3.0]), (d2, [5.0])):
        for coin in lock.COINS:
            np.savez(fee / f"{d.isoformat()}_{coin}.npz", c0=np.array(c0), c1=np.zeros(0), c2=np.array([-1.0]))
    got = runner.fee_totals(fee, [d1, d2])
    assert got["ETH"]["no_tfee"] == {"mean": 3.0, "median": 3.0, "n": 3}
    assert got["ETH"]["tfee_positive"] == {"mean": -1.0, "median": -1.0, "n": 2}
    assert got["ETH"]["tfee_zero"]["n"] == 0 and math.isnan(got["ETH"]["tfee_zero"]["median"])
    assert runner.FEE_CLASS_NAMES == ("no_tfee", "tfee_zero", "tfee_positive") and describe.FEE_CLASSES == (0, 1, 2)


def test_the_row_count_check_stops_the_run_before_the_marker(world, tmp_path):
    tape = tmp_path / "tape"  # one day only, so that the ingest is short
    expect = build_tape(tape, SPAN[:1])
    manifest = tapecheck.build_manifest(tape, tapecheck.MANIFEST_NOT_BEFORE)
    assert len(manifest["files"]) == 3
    ok_work = tmp_path / "ok"
    res, _ = runner.execute(tape, expect, [], ok_work, draws=0, manifest=manifest, span=SPAN[:1], judged=JUDGED)
    assert (ok_work / "ingest.done").is_file() and res["draws"] == 0 and res["read"]["files"] == 3
    manifest["files"][0]["rows"] += 1
    bad_work = tmp_path / "bad"
    with pytest.raises(data.GuardError):
        runner.execute(tape, expect, [], bad_work, draws=0, manifest=manifest, span=SPAN[:1], judged=JUDGED)
    assert not (bad_work / "ingest.done").exists() and not (bad_work / "notes.json").exists()


# ---------------------------------------------------------------- the dry-run driver


def tiny_pattern(seed: int) -> synth.PatternDay:
    rng = np.random.default_rng(seed)
    lighter, binance, prints = {}, {}, {}
    for coin in lock.COINS:
        for target in (lighter, binance):
            claimed = np.zeros(N, dtype=bool)
            claimed[:600] = True
            target[coin] = synth.QuotePattern(
                claimed=claimed,
                present=claimed & (rng.random(N) > 0.05),
                dst=np.full(N, 6, dtype=np.int32),
                dexch=np.full(N, -150, dtype=np.int32),
                drecv=np.full(N, -12, dtype=np.int32),
            )
        t_rel = np.sort(rng.integers(0, 60_000, 40)).astype(np.int64)
        prints[coin] = synth.PrintPattern(
            t_rel=t_rel, recv_rel=t_rel + 90, liq=np.zeros(40, dtype=bool), has_tfee=np.zeros(40, dtype=bool)
        )
    return synth.PatternDay(
        lighter=lighter,
        binance=binance,
        prints=prints,
        gaps=[{"venue": "tape", "coin": None, "reason": "x", "from": 1_000, "to": 2_000}],
    )


@pytest.fixture(scope="module")
def pattern_dir(tmp_path_factory):
    folder = tmp_path_factory.mktemp("f1pattern")
    for i, name in enumerate(dry.PATTERN_FILES):
        pattern.save_day(folder / name, tiny_pattern(100 + i))
    return folder


def test_pattern_file_names():
    assert dry.PATTERN_FILES == tuple(f"pattern_{i}.npz" for i in range(7)) and len(readings.PATTERN_DAYS) == 7


def test_write_tape_lays_the_pattern_days_end_to_end(pattern_dir, tmp_path):
    root = tmp_path / "planted"
    days = [FIRST + dt.timedelta(days=i) for i in (0, 1, 7)]  # day 7 uses pattern 0 again
    expect, gaps = dry.write_tape(pattern_dir, root, True, span=days)
    assert sorted(p.name for p in (root / "tape").iterdir()) == [d.isoformat() for d in days]
    assert set(expect) == {f.rel for d in days for s in lock.STREAMS for f in data.stream_files(root / "tape", d, s)}
    assert all(data.sha256_file(root / "tape" / rel) == sha for rel, sha in expect.items())
    assert [g["from"] for g in gaps] == [data.day_start_ms(d) + 1_000 for d in days]
    assert data.read_gap_lines(root / "gaps.jsonl", data.ReadLog()) == gaps
    # each day continues the latent mid of the day before it in the list, and its oracle file holds its z
    end = {c: 0.0 for c in lock.COINS}
    for d in days:
        i = (d - FIRST).days
        pat = pattern.load_day(pattern_dir / dry.PATTERN_FILES[i % 7])
        with np.load(root / "oracle" / f"{d.isoformat()}.npz") as f:
            rows = data.read_quote_day(root / "tape", d, "lighter-100ms", data.ReadLog(), expect)
            for c in lock.COINS:
                want = synth.build_coin_day(d, c, pat, True, start_log_mid=end[c])
                end[c] = want.end_log_mid
                assert np.array_equal(f[f"{c}_z"], want.z) and float(f[f"{c}_beta"]) == synth.beta_bps()
                got = grid.build_grid(rows[c], d)
                assert np.array_equal(got.bid, want.lighter.bid, equal_nan=True)
    with pytest.raises(data.GuardError):
        dry.write_tape(pattern_dir, root, True, span=days)  # the folder exists
    rep_root = tmp_path / "repeat"
    dry.write_tape(pattern_dir, rep_root, True, span=days[:1], seed=synth.SEED + 1)
    with np.load(rep_root / "oracle" / f"{FIRST.isoformat()}.npz") as f:
        pat0 = pattern.load_day(pattern_dir / dry.PATTERN_FILES[0])
        want = synth.build_coin_day(FIRST, "SOL", pat0, True, seed=synth.SEED + 1)
        assert np.array_equal(f["SOL_z"], want.z)
    off_root = tmp_path / "unplanted"
    dry.write_tape(pattern_dir, off_root, False, span=days[:1])
    with np.load(off_root / "oracle" / f"{FIRST.isoformat()}.npz") as f:
        assert float(f["BTC_beta"]) == 0.0


def test_oracle_r2_is_the_r2_of_the_generators_mean(tmp_path):
    work, oracle_dir = tmp_path / "work", tmp_path / "oracle"
    oracle_dir.mkdir()
    day = lock.JUDGE_FIRST_DATE
    rng = np.random.default_rng(8)
    col = readings.NULL_HORIZONS_S.index(10)
    beta = 0.6
    forecasts, s_coin, parts, arrays = {}, {}, [], {}
    for ci, coin in enumerate(("BTC", "ETH")):
        z = rng.uniform(-0.9, 0.9, S)
        y = np.full((S, 6), np.nan)
        y[:, col] = (beta * z + rng.normal(0.0, 3.0, S)) * (1.0 + ci)
        y[rng.random(S) < 0.1, col] = np.nan
        usable = rng.random(S) < 0.7
        feats = features.DayFeatures(
            day=day,
            x=np.zeros((S, 25)),
            usable=usable,
            reason=np.zeros(S, dtype=np.int8),
            lighter_ok=usable,
            binance_ok=usable,
            st=np.zeros(S, dtype=np.int64),
            spread=np.zeros(S),
            y=y,
        )
        store.save_features(work, feats, coin)
        sec = np.flatnonzero(usable)
        s = float(1.0 + ci) * 3.0
        forecasts[coin] = {"seconds": sec, "full": np.zeros(len(sec)), "baseline": np.zeros(len(sec))}
        s_coin[coin] = s
        arrays[f"{coin}_z"], arrays[f"{coin}_beta"] = z, beta * (1.0 + ci)
        arrays[f"{coin}_c"] = rng.uniform(-0.9, 0.9, S)  # the oracle reads z, never a trap
        arrays[f"{coin}_q"] = rng.uniform(-0.9, 0.9, S)
        ok = np.isfinite(y[sec, col])
        ystar = y[sec, col][ok] / s
        parts.append((ystar, beta * (1.0 + ci) * z[sec][ok] / s))
    np.savez(oracle_dir / f"{day.isoformat()}.npz", **arrays)
    result = gate.DayResult(
        day=day,
        train_days=(),
        models={},
        forecasts=forecasts,
        s_coin=s_coin,
        sse_full=0.0,
        sse_base=0.0,
        sst=0.0,
        rows=0,
        rows_without_forecast=0,
    )
    real = gate.HorizonFit(
        horizon_s=10,
        mode="usable",
        r2_full=0.0,
        r2_base=0.0,
        increment=0.0,
        sse_full=0.0,
        sse_base=0.0,
        sst=0.0,
        rows=0,
        rows_without_forecast=0,
        days=[result],
    )
    ystar = np.concatenate([p[0] for p in parts])
    fstar = np.concatenate([p[1] for p in parts])
    want = 1.0 - float(np.sum((ystar - fstar) ** 2)) / float(np.sum(ystar**2))
    got = dry.oracle_r2(real, work, oracle_dir)
    assert got == pytest.approx(want, rel=1e-10) and 0.005 < got < 0.02
    empty = gate.HorizonFit(
        horizon_s=10,
        mode="usable",
        r2_full=0.0,
        r2_base=0.0,
        increment=0.0,
        sse_full=0.0,
        sse_base=0.0,
        sst=0.0,
        rows=0,
        rows_without_forecast=0,
        days=[],
    )
    assert math.isnan(dry.oracle_r2(empty, work, oracle_dir))


def _result(r2_10=0.0098, gate_10=True, gross=0.3, others=None):
    gates = {str(h): {"r2": 0.0, "gate": False, "p_fit": 0.5} for h in readings.NULL_HORIZONS_S}
    gates["10"] = {"r2": r2_10, "gate": gate_10, "p_fit": 1 / 201}
    for k, v in (others or {}).items():
        gates[k].update(v)
    return {"gates": gates, "simulations": {"F-10": {"gross": {"mean": gross}}}}


def test_verdict_of_the_dry_run():
    off = _result(r2_10=-0.00002, gate_10=False)
    v = dry.verdict_of(_result(), 0.0100, off)
    assert v["pass"] is True and all(v["checks"].values()) and len(v["checks"]) == 6
    assert v["oracle"] == 0.0100 and v["r2"] == 0.0098 and v["other_gates_without_link"] == []
    json.dumps(v)
    cases = {
        "gate_with_link": (_result(gate_10=False), off),
        "r2_not_below_oracle": (_result(r2_10=0.0089), off),  # the slack is max(0.001, 0.1 x 0.01) = 0.001
        "r2_not_above_oracle": (_result(r2_10=0.0106), off),  # more than 0.0005 above: a look-ahead
        "gross_above_zero": (_result(gross=0.0), off),
        "no_gate_without_link": (_result(), _result(r2_10=0.0001, gate_10=True)),
        "no_fit_without_link": (_result(), _result(r2_10=-0.00002, gate_10=False, others={"60": {"r2": 0.0006}})),
    }
    for name, (on, without) in cases.items():
        v = dry.verdict_of(on, 0.0100, without)
        assert v["pass"] is False and v["checks"][name] is False, name
        assert sum(not ok for ok in v["checks"].values()) == 1, name
    assert dry.verdict_of(_result(r2_10=0.00901), 0.0100, off)["checks"]["r2_not_below_oracle"] is True
    assert dry.verdict_of(_result(r2_10=0.01049), 0.0100, off)["checks"]["r2_not_above_oracle"] is True
    nan = dry.verdict_of(_result(r2_10=float("nan")), 0.0100, off)
    assert nan["checks"]["r2_not_below_oracle"] is False and nan["checks"]["r2_not_above_oracle"] is False
    assert dry.verdict_of(_result(), float("nan"), off)["pass"] is False
    chance = dry.verdict_of(_result(), 0.0100, _result(r2_10=-0.00002, gate_10=False, others={"5": {"gate": True}}))
    assert chance["pass"] is True and chance["other_gates_without_link"] == ["5"]  # reported, not a failure


def test_dry_run_refuses_an_existing_folder(pattern_dir, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(data.GuardError):
        dry.dry_run(pattern_dir, out, draws=0)


def test_imports_and_silence():
    allowed = {
        "runner": {"data", "describe", "gate", "lock", "pipeline", "readings", "report", "store", "tapecheck"},
        "dry": {"data", "gate", "lock", "pattern", "readings", "runner", "store", "synth"},
    }
    for module in (runner, dry):
        text = Path(module.__file__).read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= allowed[module.__name__.rsplit(".", 1)[-1]]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0 and not (node.module or "").startswith("horizon")
        assert "print(" not in text


def test_dry_run_judges_against_the_oracle_and_marks_a_smoke_run(tmp_path, monkeypatch):
    pat = tmp_path / "pattern"
    pat.mkdir()
    for name in dry.PATTERN_FILES:
        (pat / name).write_bytes(name.encode())
    written: list = []

    def fake_tape(pattern_dir, root, planted, span=None, seed=synth.SEED):
        (root / "tape").mkdir(parents=True)
        written.append((planted, seed))
        return {}, []

    def fake_execute(tape, expect, gaps, work, *, draws, progress=None):
        (work / "features").mkdir(parents=True)
        (work / "sims").mkdir(parents=True)
        planted = written[-1][0]
        return (_result(r2_10=0.0098) if planted else _result(r2_10=0.0, gate_10=False)), {
            h: type("F", (), {"real": h})() for h in readings.NULL_HORIZONS_S
        }

    monkeypatch.setattr(dry, "write_tape", fake_tape)
    monkeypatch.setattr(dry.runner, "execute", fake_execute)
    monkeypatch.setattr(dry, "oracle_r2", lambda real, work, odir: 0.01 if real == 10 else 0.0)
    res = dry.dry_run(pat, tmp_path / "a", draws=1)
    assert res["registered"] is False and res["draws"] == 1 and res["seed"] == synth.SEED
    assert res["oracle"]["10"] == 0.01 and res["verdict"]["pass"] is True
    assert written == [(True, synth.SEED), (False, synth.SEED)]
    for name in ("planted", "unplanted"):  # tape, features and sims are gone after each run
        assert not (tmp_path / "a" / name / "tape").exists()
        assert not (tmp_path / "a" / f"work_{name}" / "features").exists()
        assert not (tmp_path / "a" / f"work_{name}" / "sims").exists()
    assert dry.dry_run(pat, tmp_path / "b", draws=lock.FIT_NULL_DRAWS)["registered"] is True
    # an oracle far above the pipeline's R2 fails the dry run: the oracle, not the pipeline's own R2, is the bar
    monkeypatch.setattr(dry, "oracle_r2", lambda real, work, odir: 0.03)
    assert dry.dry_run(pat, tmp_path / "c", draws=1)["verdict"]["checks"]["r2_not_below_oracle"] is False
    written.clear()
    assert dry.dry_run(pat, tmp_path / "d", draws=1, seed=synth.SEED + 1)["seed"] == synth.SEED + 1
    assert {w[1] for w in written} == {synth.SEED + 1}
    for bad in ({"draws": lock.FIT_NULL_DRAWS + 1}, {"draws": True}, {"seed": synth.SEED + 2}):
        with pytest.raises(data.GuardError):
            dry.dry_run(pat, tmp_path / "e", **{"draws": 1, **bad})
        assert not (tmp_path / "e").exists()  # refused before anything is written

    # a pattern file that changes while the dry run reads it is refused at the end
    def changing(tape, expect, gaps, work, *, draws, progress=None):
        (pat / dry.PATTERN_FILES[3]).write_bytes(b"changed")
        return fake_execute(tape, expect, gaps, work, draws=draws, progress=progress)

    monkeypatch.setattr(dry.runner, "execute", changing)
    with pytest.raises(data.GuardError, match="pattern"):
        dry.dry_run(pat, tmp_path / "g", draws=1)
    (pat / dry.PATTERN_FILES[3]).write_bytes(dry.PATTERN_FILES[3].encode())

    # a run that fails still frees its tape, features and sims
    def broken(tape, expect, gaps, work, *, draws, progress=None):
        (work / "features").mkdir(parents=True)
        (work / "sims").mkdir(parents=True)
        raise RuntimeError("boom")

    monkeypatch.setattr(dry.runner, "execute", broken)
    with pytest.raises(RuntimeError):
        dry.dry_run(pat, tmp_path / "f", draws=1)
    assert not (tmp_path / "f" / "planted" / "tape").exists()
    assert not (tmp_path / "f" / "work_planted" / "features").exists()
    assert not (tmp_path / "f" / "work_planted" / "sims").exists()
