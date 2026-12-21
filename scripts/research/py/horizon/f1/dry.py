"""Synthetic dry-run driver for the horizon-f1 lock (rule 9, R9.2 to R9.6)."""

from __future__ import annotations

import datetime as dt
import gc
import math
import resource
import shutil
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from horizon.f1 import data, gate, lock, pattern, readings, runner, store, synth

__all__ = [
    "PATTERN_FILES",
    "dry_run",
    "oracle_r2",
    "verdict_of",
    "write_tape",
]

PATTERN_FILES = tuple(f"pattern_{i}.npz" for i in range(len(readings.PATTERN_DAYS)))


def write_tape(
    pattern_dir: Path,
    root: Path,
    planted: bool,
    span: Sequence[dt.date] | None = None,
    seed: int = synth.SEED,
) -> tuple[dict[str, str], list[dict]]:
    """R9.2, R9.3. `root` must NOT exist (data.GuardError) and is created. The tape goes to root / "tape", the
    oracle files to root / "oracle" / f"{day.isoformat()}.npz", the gap lines to root / "gaps.jsonl". For the i-th
    day of the span (default data.span_dates(); i counts from lock.READ_FIRST_DATE: i = (day -
    lock.READ_FIRST_DATE).days): pat = pattern.load_day(pattern_dir / PATTERN_FILES[i % 7]); for each coin of
    lock.COINS: synth.build_coin_day(day, coin, pat, planted, start_log_mid=the coin's end_log_mid of the previous
    day (0.0 on the first)); expect.update(synth.write_day(root / "tape", day, coins)); synth.write_oracle(...);
    gap lines += synth.shift_gaps(pat.gaps, day). At the end synth.write_gaps(root / "gaps.jsonl", all gap lines).
    Returns (expect, gap lines). One day at a time in memory.
    """
    pattern_path = Path(pattern_dir)
    root_path = Path(root)

    if root_path.exists():
        raise data.GuardError(f"root directory already exists: {root_path}")
    root_path.mkdir(parents=True, exist_ok=False)

    tape_dir = root_path / "tape"
    oracle_dir = root_path / "oracle"
    oracle_dir.mkdir(parents=True, exist_ok=True)
    gaps_file = root_path / "gaps.jsonl"

    span_dates = data.span_dates() if span is None else tuple(span)

    expect: dict[str, str] = {}
    all_gap_lines: list[dict] = []
    last_end_log_mid: dict[str, float] = {coin: 0.0 for coin in lock.COINS}

    for day in span_dates:
        i = (day - lock.READ_FIRST_DATE).days
        pat = pattern.load_day(pattern_path / PATTERN_FILES[i % 7])
        coins: dict[str, synth.SynthCoinDay] = {}
        for coin in lock.COINS:
            scd = synth.build_coin_day(
                day,
                coin,
                pat,
                planted,
                start_log_mid=last_end_log_mid[coin],
                seed=seed,
            )
            last_end_log_mid[coin] = scd.end_log_mid
            coins[coin] = scd

        day_expect = synth.write_day(tape_dir, day, coins)
        expect.update(day_expect)

        synth.write_oracle(oracle_dir / f"{day.isoformat()}.npz", coins)
        all_gap_lines.extend(synth.shift_gaps(pat.gaps, day))

        del coins, pat

    synth.write_gaps(gaps_file, all_gap_lines)
    return expect, all_gap_lines


def oracle_r2(real: gate.HorizonFit, work: Path, oracle_dir: Path) -> float:
    """R9.6, THE ORACLE of one horizon: the R2 of rule 5 with the forecast beta_coin x z(t) on the same seconds with
    the same s_coin. column = readings.NULL_HORIZONS_S.index(real.horizon_s). For each DayResult r of real.days and
    each coin in r.forecasts: sec = r.forecasts[coin]["seconds"]; y = store.load_block(work, r.day, coin).y[sec,
    column]; with np.load(oracle_dir / f"{r.day.isoformat()}.npz"): z = f[f"{coin}_z"][sec], beta =
    float(f[f"{coin}_beta"]); s = r.s_coin[coin]; over the seconds with a finite y: ystar = y / s, fstar = beta *
    z / s; sse += sum((ystar - fstar) ** 2); sst += sum(ystar ** 2). Returns 1 - sse / sst, NaN when sst is not
    above zero.
    """
    work_path = Path(work)
    oracle_path = Path(oracle_dir)
    column = readings.NULL_HORIZONS_S.index(real.horizon_s)

    sse = 0.0
    sst = 0.0

    for r in real.days:
        oracle_file_path = oracle_path / f"{r.day.isoformat()}.npz"
        with np.load(oracle_file_path) as f:
            for coin in r.forecasts:
                sec = r.forecasts[coin]["seconds"]
                block = store.load_block(work_path, r.day, coin)
                y = block.y[sec, column]
                z = f[f"{coin}_z"][sec]
                beta = float(f[f"{coin}_beta"])
                s = float(r.s_coin[coin])

                finite_mask = np.isfinite(y)
                if not np.any(finite_mask):
                    continue

                y_fin = y[finite_mask]
                z_fin = z[finite_mask]
                ystar = y_fin / s
                fstar = (beta * z_fin) / s

                sse += float(np.sum((ystar - fstar) ** 2))
                sst += float(np.sum(ystar**2))

    if sst <= 0.0 or math.isnan(sst):
        return float("nan")
    return float(1.0 - sse / sst)


def verdict_of(planted: dict, oracle: float, unplanted: dict) -> dict:
    """R9.6. `planted` and `unplanted` are the result dicts of runner.execute. With h = str(readings.
    PLANTED_HORIZON_S), tid = f"F-{readings.PLANTED_HORIZON_S}", g = planted["gates"][h]:
    checks = {
      "gate_with_link": g["gate"] is True,
      "r2_not_below_oracle": g["r2"] >= oracle - max(readings.DRY_R2_SLACK_ABS, readings.DRY_R2_SLACK_REL * oracle),
      "r2_not_above_oracle": g["r2"] <= oracle + readings.DRY_R2_ABOVE,
      "gross_above_zero": planted["simulations"][tid]["gross"]["mean"] > 0.0,
      "no_gate_without_link": unplanted["gates"][h]["gate"] is False,
      "no_fit_without_link": every unplanted["gates"][k]["r2"] (all six horizons) <= readings.DRY_R2_ABOVE,
    }
    A NaN on either side of a comparison makes that check False. Returns {"pass": all six, "checks": checks,
    "oracle": oracle, "r2": g["r2"], "p_fit": g["p_fit"], "other_gates_without_link": [the horizons k != h whose
    unplanted gate holds]}.
    """
    h = str(readings.PLANTED_HORIZON_S)
    tid = f"F-{readings.PLANTED_HORIZON_S}"
    g = planted["gates"][h]

    gate_with_link = bool(g.get("gate") is True)

    r2_val = float(g["r2"])
    oracle_val = float(oracle)
    slack = max(readings.DRY_R2_SLACK_ABS, readings.DRY_R2_SLACK_REL * oracle_val)
    lower_bound = oracle_val - slack
    if math.isnan(r2_val) or math.isnan(oracle_val) or math.isnan(lower_bound):
        r2_not_below_oracle = False
    else:
        r2_not_below_oracle = bool(r2_val >= lower_bound)

    upper_bound = oracle_val + readings.DRY_R2_ABOVE
    if math.isnan(r2_val) or math.isnan(oracle_val) or math.isnan(upper_bound):
        r2_not_above_oracle = False
    else:
        r2_not_above_oracle = bool(r2_val <= upper_bound)

    gross_mean = float(planted["simulations"][tid]["gross"]["mean"])
    if math.isnan(gross_mean):
        gross_above_zero = False
    else:
        gross_above_zero = bool(gross_mean > 0.0)

    no_gate_without_link = bool(unplanted["gates"][h].get("gate") is False)

    no_fit_without_link = True
    for kh in readings.NULL_HORIZONS_S:
        k_str = str(kh)
        u_r2 = float(unplanted["gates"][k_str]["r2"])
        if math.isnan(u_r2) or not (u_r2 <= readings.DRY_R2_ABOVE):
            no_fit_without_link = False
            break

    checks = {
        "gate_with_link": gate_with_link,
        "r2_not_below_oracle": r2_not_below_oracle,
        "r2_not_above_oracle": r2_not_above_oracle,
        "gross_above_zero": gross_above_zero,
        "no_gate_without_link": no_gate_without_link,
        "no_fit_without_link": no_fit_without_link,
    }

    all_pass = bool(all(checks.values()))

    other_gates = [
        str(kh) for kh in readings.NULL_HORIZONS_S if str(kh) != h and unplanted["gates"][str(kh)].get("gate") is True
    ]

    return {
        "pass": all_pass,
        "checks": checks,
        "oracle": oracle_val,
        "r2": r2_val,
        "p_fit": float(g["p_fit"]),
        "other_gates_without_link": other_gates,
    }


def dry_run(
    pattern_dir: Path,
    out_dir: Path,
    *,
    draws: int = lock.FIT_NULL_DRAWS,
    seed: int = synth.SEED,
    progress: Callable[[str], None] | None = None,
) -> dict:
    """The command dry-run. out_dir must NOT exist (data.GuardError) and is created. For planted in (True, False),
    with name = "planted" or "unplanted": root = out_dir / name; expect, gaps = write_tape(pattern_dir, root,
    planted); res, fits = runner.execute(root / "tape", expect, gaps, out_dir / f"work_{name}", draws=draws,
    progress=...); for the planted run: oracle = {str(h): oracle_r2(fits[h].real, work, root / "oracle") for h in
    readings.NULL_HORIZONS_S}; then shutil.rmtree of root / "tape", work / "features" and work / "sims" (the
    tape, the feature store and the simulations are large and fully derived; notes, null draws and the oracle
    stay). Returns {"draws": draws, "registered": draws == lock.FIT_NULL_DRAWS, "pattern_sha256": {name:
    data.sha256_file(pattern_dir / name) for name in PATTERN_FILES}, "oracle": oracle, "verdict":
    verdict_of(planted_res, oracle[str(readings.PLANTED_HORIZON_S)], unplanted_res), "planted": planted_res,
    "unplanted": unplanted_res, "seconds": wall time of the whole call, "peak_rss_mb":
    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}. Call progress with f"{name}:tape" before each
    write_tape and pass on the stage names of execute as f"{name}:{stage}".
    """
    pattern_path = Path(pattern_dir)
    out_path = Path(out_dir)

    # refused before anything is written (a tape takes hours and several GB)
    if isinstance(draws, bool) or not isinstance(draws, int) or not (0 <= draws <= lock.FIT_NULL_DRAWS):
        raise data.GuardError(f"draws must be between 0 and {lock.FIT_NULL_DRAWS}")
    if seed not in synth.SEEDS:
        raise data.GuardError(f"seed must be one of {synth.SEEDS} (R9.6)")
    if out_path.exists():
        raise data.GuardError(f"out_dir already exists: {out_path}")
    # the sha256 of the pattern files is taken before they are read, and checked again at the end
    pattern_sha256 = {name: data.sha256_file(pattern_path / name) for name in PATTERN_FILES}
    out_path.mkdir(parents=True, exist_ok=False)

    t0 = time.time()

    planted_res: dict | None = None
    unplanted_res: dict | None = None
    oracle: dict[str, float] = {}

    for planted in (True, False):
        name = "planted" if planted else "unplanted"
        root = out_path / name
        work = out_path / f"work_{name}"

        if progress is not None:
            progress(f"{name}:tape")

        def make_stage_progress(run_name: str) -> Callable[[str], None]:
            return lambda stage: progress(f"{run_name}:{stage}")

        stage_progress = make_stage_progress(name) if progress is not None else None

        try:
            expect, gaps = write_tape(pattern_path, root, planted, seed=seed)
            res, fits = runner.execute(
                root / "tape",
                expect,
                gaps,
                work,
                draws=draws,
                progress=stage_progress,
            )

            if planted:
                planted_res = res
                oracle = {str(h): oracle_r2(fits[h].real, work, root / "oracle") for h in readings.NULL_HORIZONS_S}
            else:
                unplanted_res = res
            # The fits of a run (the kept forecasts of every horizon, about 1 GB) and its tape bookkeeping are not
            # needed once its oracle is computed. Bound to these names they lived on through the next run's
            # execute, which is where smoke2 (2026-11-22) was killed by the 3 GB cap in unplanted:fits after the
            # same stage had fitted under it in the planted run. Released before the next tape is written.
            del res, fits, expect, gaps
        finally:
            # the synthetic tape (about 4.5 GB), the feature store (about 2.2 GB) and the simulations of a run are
            # not needed after its oracle is computed, and not at all after a failure: freed before the next tape
            # is written or the error goes on. Notes, null draws and the oracle stay.
            for spent in (root / "tape", work / "features", work / "sims"):
                if spent.exists():
                    shutil.rmtree(spent)
        gc.collect()

    assert planted_res is not None
    assert unplanted_res is not None

    planted_h_str = str(readings.PLANTED_HORIZON_S)
    verdict = verdict_of(planted_res, oracle[planted_h_str], unplanted_res)

    seconds = float(time.time() - t0)
    peak_rss_mb = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)

    if {name: data.sha256_file(pattern_path / name) for name in PATTERN_FILES} != pattern_sha256:
        raise data.GuardError("a pattern file changed during the dry run")

    return {
        "draws": int(draws),
        "seed": int(seed),
        "registered": bool(draws == lock.FIT_NULL_DRAWS),
        "pattern_sha256": pattern_sha256,
        "oracle": oracle,
        "verdict": verdict,
        "planted": planted_res,
        "unplanted": unplanted_res,
        "seconds": seconds,
        "peak_rss_mb": peak_rss_mb,
    }
